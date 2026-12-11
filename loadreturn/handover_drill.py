"""r006 交班接收流程的可重复核验。

用随仓合成原件完整走一遍任务叙述：

* ``arbor-r1.lrq`` / ``arbor-r2.lrq`` 字节不同而读数指纹相同（同义原件/旁证）；
* ``arbor-repeat.lrq`` 作为 31 号周期复测；
* 为 31 号签两次确认（第二次沿用同一复测并替掉第一次），再撤回第一次；
* 引用第一次确认的旧交班单被拒用，即使当前复读结果字节相同；
* 再撤回第二次确认后，31 号回到争议待补签，交班谱只含 32、33；
* 撤销单先于确认到达时挂起，材料补齐后两种到达顺序裁决一致；
* 64 个周期、其中两个同类争议，撤销只让对应周期待复核；
* 另一张交接单复用同一份复测原件时，只按它自己的确认处理；
* 同一条主线再经真实 HTTP 入口与结构化拒收对照验证。

运行：``python3 -m loadreturn.handover_drill``
"""
from __future__ import annotations

import base64
import copy
import json
import sys
import tempfile
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import codec
from .assets import ROOT
from .example_records import workload
from .fault import Rejection
from .forms import source as source_document
from .handover import ACTION_COUNTERSIGN, REASON_DISPUTE, HandoverDesk
from .qualification import qualify
from .server import PREFIX, Workstation

EXAMPLES = ROOT / 'examples'

R1_ID = '862e49b3837acde1de0b8cb4675f89c67e36f7e1121ddfb4bbe9ea87e7db82c3'
R2_ID = '4d7937a6ff61cabc406db6946b3b7dcdc3734cdc40677e9f16351cd9e9a9fe65'
MAIN_TRACE = '862e49b3837acde1de0b8cb4675f89c67e36f7e1121ddfb4bbe9ea87e7db82c3'
REPEAT_ID = '90224fb055b16fd87e509a69756c14256524ebeeb7e1a79d5519f588dbe95311'
REPEAT_TRACE = '392798454e94fc2b3fc5d70490e1f3a1612932ff75d23bbe5d4c442d0c1d1253'


class Checks:
    def __init__(self, verbose=True):
        self.items = []
        self.verbose = verbose

    def check(self, name, ok, detail=''):
        self.items.append({'name': name, 'ok': bool(ok), 'detail': str(detail)})
        if self.verbose:
            print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f' — {detail}' if detail else ''),
                  flush=True)

    def expect_rejection(self, name, fn, code):
        try:
            fn()
        except Rejection as error:
            self.check(name, error.code == code,
                       f'code={error.code} status={error.status}：{error}')
            return error
        except Exception as error:  # noqa: BLE001 - 核验脚本需要把意外异常记为失败
            self.check(name, False, f'意外异常 {type(error).__name__}: {error}')
            return None
        self.check(name, False, f'预期拒收 {code}，但操作成功')
        return None

    @property
    def ok(self):
        return all(item['ok'] for item in self.items)


def raw(name):
    return (EXAMPLES / name).read_bytes()


def b64(name):
    return base64.b64encode(raw(name)).decode('ascii')


def cycle_rows(verified, ordinal):
    cycle = next(c for c in verified.record.cycles if c.ordinal == ordinal)
    return [[point.load, point.rise, point.fall] for point in cycle.points]


def class_usages(ledger, classification, **filters):
    result = []
    for usage in ledger['classes'][classification]:
        if all(usage.get(key) == value for key, value in filters.items()):
            result.append(usage)
    return result


# ---------------------------------------------------------------- 主线叙事
def scenario_core(c: Checks, home: Path):
    desk = HandoverDesk(home / 'core')
    r1, r2, repeat = raw('arbor-r1.lrq'), raw('arbor-r2.lrq'), raw('arbor-repeat.lrq')
    v1, v2, vr = codec.decode(r1), codec.decode(r2), codec.decode(repeat)

    c.check('同义原件：r1 与 r2 字节不同', r1 != r2 and len(r1) != len(r2),
            f'{len(r1)}B vs {len(r2)}B')
    c.check('同义原件：两份原件指纹不同', v1.raw_id == R1_ID and v2.raw_id == R2_ID,
            f'{v1.raw_id[:12]} / {v2.raw_id[:12]}')
    c.check('同义原件：读数指纹相同', v1.trace_id == v2.trace_id == MAIN_TRACE,
            v1.trace_id[:16])
    c.check('复测件身份独立且读数不同', vr.raw_id == REPEAT_ID and vr.trace_id == REPEAT_TRACE,
            vr.trace_id[:16])
    c.check('31 号复测含新增 20 档与改读 90 档',
            cycle_rows(vr, 31) == [[0, -9, -7], [20, 12, 17], [60, 52, 57],
                                   [90, 84, 88], [120, 113, 113]],
            str(cycle_rows(vr, 31)))

    received = desk.receive_sheet(sheet_id='HO-3133', first=31, last=33,
                                  originals=[r1, r2], disputed=[31],
                                  note='ARBOR7 31-33 交班')
    sheet = received['sheet']
    c.check('交接单整单接收并登记两份原件', received['reused'] is False
            and [o['original_id'] for o in sheet['base_originals']] == [R1_ID, R2_ID])
    decisions = {d['ordinal']: d for d in sheet['decision']}
    c.check('接收时 31 争议悬置、32/33 有原件依据',
            decisions[31]['status'] == 'pending' and decisions[31]['reason'] == 'dispute_unresolved'
            and decisions[32]['status'] == 'ready' and decisions[33]['status'] == 'ready',
            str({o: d['status'] for o, d in decisions.items()}))
    c.check('台账先列出 31 号待班长补签缺口',
            [g['ordinal'] for g in sheet['gaps']] == [31]
            and sheet['gaps'][0]['action'] == 'leader_countersign')

    # 第一次确认：采用 repeat 复测
    c1 = desk.sign_confirmation(confirmation_id='CF-31-1', sheet_id='HO-3133',
                                ordinal=31, retest=repeat, signer='班长',
                                reason='31 号争议采用局部复测')
    c.check('第一次确认生效并绑定复测原件',
            c1['confirmation']['state'] == 'effective'
            and c1['confirmation']['retest_id'] == REPEAT_ID
            and c1['confirmation']['conditions_match'] is True)
    ledger = desk.ledger()
    adopted_c1 = class_usages(ledger, 'adopted', sheet_id='HO-3133',
                              confirmation_id='CF-31-1')
    c.check('台账把 C1 的复测记为正式采用', len(adopted_c1) == 1
            and adopted_c1[0]['original_id'] == REPEAT_ID)
    corr = class_usages(ledger, 'corroborating', sheet_id='HO-3133')
    c.check('台账把 r1/r2 辨认为读数相同的旁证',
            {u['original_id'] for u in corr} == {R1_ID, R2_ID}
            and any(g['trace_id'] == MAIN_TRACE and set(g['original_ids']) == {R1_ID, R2_ID}
                    for g in ledger['synonym_groups']))

    # 第一次确认下签发旧交班单 JP-1，成品含 31(复测)/32/33 且可复读
    j1 = desk.issue('HO-3133', issuance_id='JP-31-1', version=2, title='第一次确认交班谱')
    s1_id = j1['original_id']
    read1 = codec.decode(base64.b64decode(j1['content']))
    c.check('JP-1 交班谱可完整复读且含 31/32/33',
            [c.ordinal for c in read1.record.cycles] == [31, 32, 33])
    c.check('JP-1 的 31 号采用复测读数', cycle_rows(read1, 31) == cycle_rows(vr, 31))
    c.check('JP-1 的 32/33 沿用原始两份读数',
            cycle_rows(read1, 32) == cycle_rows(v2, 32)
            and cycle_rows(read1, 33) == cycle_rows(v1, 33))
    used1 = desk.use_issuance('JP-31-1')
    c.check('撤回前旧交班单可核验取回', used1['original_id'] == s1_id
            and used1['issuance']['state'] == 'valid')

    # 第二次确认：沿用同一复测读数，明确替掉第一次
    c2 = desk.sign_confirmation(confirmation_id='CF-31-2', sheet_id='HO-3133',
                                  ordinal=31, retest=repeat, replaces='CF-31-1',
                                  signer='班长', reason='换发确认，复测读数不变')
    c1_view = desk.confirmation_view(desk.state['confirmations']['CF-31-1'])
    c.check('第二次确认沿用同一份复测原件（同一指纹）',
            c2['confirmation']['retest_id'] == REPEAT_ID
            and c2['confirmation']['replaces'] == 'CF-31-1')
    c.check('C2 生效而 C1 已被替换', c2['confirmation']['state'] == 'effective'
            and c1_view['state'] == 'superseded'
            and c1_view['superseded_by'] == 'CF-31-2')
    ledger = desk.ledger()
    repeat_links = sorted((u.get('confirmation_id'), u['classification'])
                          for o in ledger['originals'] if o['original_id'] == REPEAT_ID
                          for u in o['usages'] if u['kind'] == 'retest')
    c.check('同一复测原件在台账中同时挂着 C1/C2 两条使用关系（C1 已被替换、C2 有效）',
            repeat_links == [('CF-31-1', 'superseded'), ('CF-31-2', 'adopted')],
            str(repeat_links))
    c1_replay = desk.sign_confirmation(confirmation_id='CF-31-1', sheet_id='HO-3133',
                                       ordinal=31, retest=repeat, signer='班长',
                                       reason='31 号争议采用局部复测')
    c.check('同一确认号重复投递按幂等回放，不产生第二份确认',
            c1_replay['reused'] is True
            and c1_replay['confirmation']['confirmation_id'] == 'CF-31-1'
            and len(desk.state['confirmations']) == 2
            and c1_replay['confirmation']['state'] == 'superseded')

    # 撤回第一次确认
    w1 = desk.revoke(revocation_id='W-31-1', target='CF-31-1',
                     reason='第一次确认所依复测台架异议，单独撤回', by='班长')
    c.check('撤回单 W1 到达并作用于 C1', w1['revocation']['state'] == 'applied'
            and desk.confirmation_state('CF-31-1') == 'withdrawn')

    # 引用 C1 的旧交接单不能继续用——即便当前复读结果一样
    c.expect_rejection('引用第一次确认的旧交班单 JP-1 被拒用',
                       lambda: desk.use_issuance('JP-31-1'), 'issuance_stale')
    old_bytes = desk.vault.recall(s1_id)  # 台账/留证仍能独立查回旧谱字节
    current = desk.assemble('HO-3133', version=2)  # 当前有效头是 C2，读数相同
    c.check('旧谱字节仍可独立查回复读', old_bytes.raw_id == s1_id
            and [c.ordinal for c in old_bytes.record.cycles] == [31, 32, 33])
    c.check('C2 下重新成谱与 JP-1 复读结果（含成品指纹）完全一致',
            current['original_id'] == s1_id
            and cycle_rows(codec.decode(base64.b64decode(current['content'])), 31)
            == cycle_rows(old_bytes, 31))
    c.check('台账区分：C1 复测关系为已撤回证据，C2 复测关系为正式采用',
            {(u['confirmation_id'], u['classification'])
             for u in desk.ledger()['classes']['withdrawn']
             if u['sheet_id'] == 'HO-3133'} >= {('CF-31-1', 'withdrawn')}
            and {(u['confirmation_id'], u['classification'])
                 for u in desk.ledger()['classes']['adopted']
                 if u['sheet_id'] == 'HO-3133'} >= {('CF-31-2', 'adopted')})

    # 按 C2 重新签发的交班单可用
    j2 = desk.issue('HO-3133', issuance_id='JP-31-2', version=2)
    c.check('按第二次确认签发新交班单 JP-2 有效且谱件与旧单同读',
            j2['issuance']['state'] == 'valid' and j2['original_id'] == s1_id
            and desk.use_issuance('JP-31-2')['original_id'] == s1_id)

    # 再撤回第二次确认：原始两份对 31 仍处争议，成品只剩 32、33
    w2 = desk.revoke(revocation_id='W-31-2', target='CF-31-2',
                     reason='复测确认一并撤回，31 号争议未决', by='班长')
    c.check('撤回单 W2 作用于 C2', w2['revocation']['state'] == 'applied'
            and desk.confirmation_state('CF-31-2') == 'withdrawn')
    c.expect_rejection('JP-2 引用的 C2 撤回后同样不得使用',
                       lambda: desk.use_issuance('JP-31-2'), 'issuance_stale')
    final = desk.assemble('HO-3133', version=2)
    final_verified = codec.decode(base64.b64decode(final['content']))
    c.check('两次确认均撤回后成品只含 32、33',
            final['handover']['included'] == [32, 33]
            and [cycle.ordinal for cycle in final_verified.record.cycles] == [32, 33]
            and [b['ordinal'] for b in final['handover']['blanks']] == [31])
    c.check('留空的 31 号原因是争议未决且需要班长补签',
            final['handover']['blanks'][0]['reason'] == REASON_DISPUTE
            and final['handover']['blanks'][0]['action'] == ACTION_COUNTERSIGN)
    c.check('成品 32/33 读数与原始两份一致',
            cycle_rows(final_verified, 32) == cycle_rows(v2, 32)
            and cycle_rows(final_verified, 33) == cycle_rows(v1, 33))
    gaps = desk.ledger()['gaps']
    c.check('台账缺口清单只剩 HO-3133 的 31 号待补签',
            [g for g in gaps if g['sheet_id'] == 'HO-3133']
            == [{'sheet_id': 'HO-3133', 'ordinal': 31,
                 'reason': REASON_DISPUTE, 'action': ACTION_COUNTERSIGN, 'needs': '班长补签'}])
    c.check('台账中两份同义原件均可独立查回',
            {o['original_id']: o['retrievable']
             for o in desk.ledger()['originals']
             if o['original_id'] in (R1_ID, R2_ID)} == {R1_ID: True, R2_ID: True})
    # 既有计量限差仍作用于成品：上限 7 整谱通过，上限 6 时 32 回差 7 超差
    q7 = qualify(final_verified.record, 7, 2)
    q6 = qualify(final_verified.record, 6, 2)
    c.check('交班谱仍是普通 .lrq：回差上限 7/回零 2 判读通过', q7['accepted'] is True)
    c.check('回差上限 6 时 32 号最大回差 7 被标 gap（证据裁决与限差判读相互独立）',
            q6['accepted'] is False
            and next(r for r in q6['cycles'] if r['ordinal'] == 32)['flags'] == ['gap'])
    return desk


# ------------------------------------------------------------- 乱序到达一致性
def scenario_ordering(c: Checks, home: Path):
    root = home / 'order'
    ordered = HandoverDesk(root / 'ordered')
    early = HandoverDesk(root / 'early')
    for desk, early_arrival in ((ordered, False), (early, True)):
        desk.receive_sheet(sheet_id='HO-ORDER', first=31, last=33,
                           originals=[raw('arbor-r1.lrq'), raw('arbor-r2.lrq')], disputed=[31])
    if not early_arrival:
        ordered.sign_confirmation(confirmation_id='CF-SAME', sheet_id='HO-ORDER',
                                   ordinal=31, retest=raw('arbor-repeat.lrq'))
        ordered.revoke(revocation_id='W-SAME', target='CF-SAME')
    # 撤销单先到
    w_early = early.revoke(revocation_id='W-SAME', target='CF-SAME',
                           reason='撤销先于确认送达')
    c.check('撤销单先到：接收端挂起为 awaiting_target 且不报错',
            w_early['revocation']['state'] == 'awaiting_target'
            and w_early['revocation']['confirmation_state'] is None)
    early_ledger = early.ledger()
    c.check('台账可见先到撤销单及其待对齐状态',
            any(r['revocation_id'] == 'W-SAME' and r['state'] == 'awaiting_target'
                for r in early_ledger['revocations']))
    c_early = early.sign_confirmation(confirmation_id='CF-SAME', sheet_id='HO-ORDER',
                                     ordinal=31, retest=raw('arbor-repeat.lrq'))
    c.check('材料补齐后先到的撤销自动作用于确认（确认即撤回）',
            c_early['confirmation']['state'] == 'withdrawn'
            and c_early['confirmation']['revoked_by'] == ['W-SAME'])
    w_after = early.revocation_view(early.state['revocations']['W-SAME'])
    c.check('补齐后撤销单状态转为 applied', w_after['state'] == 'applied'
            and w_after['confirmation_state'] == 'withdrawn')
    snap_o = ordered.decision_snapshot('HO-ORDER')
    snap_e = early.decision_snapshot('HO-ORDER')
    c.check('两种到达顺序的周期裁决快照一致', snap_o == snap_e,
            json.dumps(snap_e['included']) + ' vs ' + json.dumps(snap_o['included']))
    art_o = ordered.assemble('HO-ORDER', version=2)
    art_e = early.assemble('HO-ORDER', version=2)
    c.check('两种顺序产出的交班谱指纹一致（均只含 32、33）',
            art_o['original_id'] == art_e['original_id']
            and art_e['handover']['included'] == [32, 33])
    # 永远等不到确认的撤销单只保持挂起，不影响其他裁决
    ghost = early.revoke(revocation_id='W-GHOST', target='CF-GHOST')
    c.check('指向不存在确认的撤销单保持挂起且不阻断流程',
            ghost['revocation']['state'] == 'awaiting_target'
            and early.assemble('HO-ORDER')['handover']['included'] == [32, 33])


# ------------------------------------------------------------- 64 周期规模
def _retest64_bytes():
    source = workload(cycles=64, points=16)
    retest = copy.deepcopy(source)
    for ordinal, tweaks in ((31, (4, 6, 6)), (70, (8, -4, 3))):
        cycle = next(cycle for cycle in retest['cycles'] if cycle['ordinal'] == ordinal)
        index, dr, df = tweaks
        load, rise, fall = cycle['rows'][index]
        cycle['rows'][index] = [load, rise + dr, fall + df]
    base = codec.encode(source_document(source), 2)
    changed = codec.encode(source_document(retest), 2)
    return source, retest, base, changed


def scenario_scale(c: Checks, home: Path):
    desk = HandoverDesk(home / 'scale')
    source, retest_src, base_bytes, retest_bytes = _retest64_bytes()
    ordinals = [cycle['ordinal'] for cycle in source['cycles']]
    d1, d2 = 31, 70
    c.check('规模样本确为 64 个连续周期（31–94）', len(ordinals) == 64
            and ordinals == list(range(31, 95)))
    desk.receive_sheet(sheet_id='HO-64', first=31, last=94, originals=[base_bytes],
                       disputed=[d1, d2])
    c.check('64 周期交接单接收成功',
            desk.sheet_view('HO-64')['counts']['ready'] == 62
            and desk.sheet_view('HO-64')['counts']['pending'] == 2)
    desk.sign_confirmation(confirmation_id='CF-64-A', sheet_id='HO-64', ordinal=d1,
                           retest=retest_bytes, signer='班长')
    desk.sign_confirmation(confirmation_id='CF-64-B', sheet_id='HO-64', ordinal=d2,
                           retest=retest_bytes, signer='班长')
    assembled = desk.assemble('HO-64', version=2)
    verified = codec.decode(base64.b64decode(assembled['content']))
    c.check('两周期确认后 64 个周期全部成谱', assembled['handover']['included'] == list(range(31, 95))
            and len(verified.record.cycles) == 64)
    retest_v = codec.decode(retest_bytes)
    c.check('两个同类争议周期分别采用同一件复测中的对应周期读数',
            cycle_rows(verified, d1) == cycle_rows(retest_v, d1)
            and cycle_rows(verified, d2) == cycle_rows(retest_v, d2)
            and cycle_rows(verified, 32) == cycle_rows(codec.decode(base_bytes), 32))
    desk.revoke(revocation_id='W-64-A', target='CF-64-A')
    after_a = desk.assemble('HO-64', version=2)
    c.check('只撤回 d1 的确认：仅 d1 待复核，其余 63 周期仍在谱',
            after_a['handover']['included'] == [o for o in range(31, 95) if o != d1]
            and [b['ordinal'] for b in after_a['handover']['blanks']] == [d1])
    gaps = {(g['ordinal']) for g in desk.ledger()['gaps'] if g['sheet_id'] == 'HO-64'}
    c.check('缺口只点名被撤销影响的 d1', gaps == {d1})
    after_a_v = codec.decode(base64.b64decode(after_a['content']))
    c.check('d2 的确认与复测读数不受 d1 撤销影响',
            cycle_rows(after_a_v, d2) == cycle_rows(retest_v, d2)
            and desk.confirmation_state('CF-64-B') == 'effective')
    desk.revoke(revocation_id='W-64-B', target='CF-64-B')
    after_b = desk.assemble('HO-64', version=2)
    c.check('两个争议确认都撤回后两个周期留空，成品 62 周期',
            after_b['handover']['included'] == [o for o in range(31, 95) if o not in (d1, d2)]
            and sorted(b['ordinal'] for b in after_b['handover']['blanks']) == [d1, d2])
    # 台账状态跨重新打开持久化（重启后裁决一致）
    reopened = HandoverDesk(home / 'scale')
    c.check('台账落盘后重新打开，裁决快照一致',
            reopened.decision_snapshot('HO-64') == desk.decision_snapshot('HO-64'))


# ------------------------------------------------------------- 跨交接单复用原件
def scenario_sharing(c: Checks, home: Path):
    desk = HandoverDesk(home / 'sharing')
    r1, r2, repeat = raw('arbor-r1.lrq'), raw('arbor-r2.lrq'), raw('arbor-repeat.lrq')
    desk.receive_sheet(sheet_id='HO-A', first=31, last=33, originals=[r1, r2], disputed=[31])
    desk.receive_sheet(sheet_id='HO-B', first=31, last=33, originals=[r1, r2], disputed=[31])
    desk.sign_confirmation(confirmation_id='CF-A1', sheet_id='HO-A', ordinal=31, retest=repeat)
    # 第二张交接单即便引用同一复测字节，也必须有它自己的确认
    before_b = desk.assemble('HO-B', version=2)
    c.check('另一张交接单不会因同一份复测已被 HO-A 采用而自动采用',
            before_b['handover']['included'] == [32, 33]
            and [b['ordinal'] for b in before_b['handover']['blanks']] == [31])
    desk.sign_confirmation(confirmation_id='CF-B1', sheet_id='HO-B', ordinal=31, retest=repeat)
    art_a = desk.assemble('HO-A', version=2)
    art_b = desk.assemble('HO-B', version=2)
    rep_v = codec.decode(repeat)
    c.check('两张交接单各自凭自己的确认把同一复测用于 31 号',
            art_a['original_id'] == art_b['original_id']
            and cycle_rows(codec.decode(base64.b64decode(art_a['content'])), 31) == cycle_rows(rep_v, 31)
            and cycle_rows(codec.decode(base64.b64decode(art_b['content'])), 31) == cycle_rows(rep_v, 31),
            '两张单成品读数一致但确认关系各自独立')
    ledger = desk.ledger()
    repeat_item = next(o for o in ledger['originals'] if o['original_id'] == REPEAT_ID)
    links = {(u['sheet_id'], u['confirmation_id'], u['classification'])
             for u in repeat_item['usages'] if u['kind'] == 'retest'}
    c.check('同一份复测原件在台账中按两张单各自的确认分别记账',
            links == {('HO-A', 'CF-A1', 'adopted'), ('HO-B', 'CF-B1', 'adopted')}, str(links))
    desk.revoke(revocation_id='W-A1', target='CF-A1')
    a_after = desk.assemble('HO-A', version=2)
    b_after = desk.assemble('HO-B', version=2)
    c.check('撤回 HO-A 的确认只使 HO-A 的 31 待复核，HO-B 仍按自己的确认成谱',
            a_after['handover']['included'] == [32, 33]
            and b_after['handover']['included'] == [31, 32, 33]
            and cycle_rows(codec.decode(base64.b64decode(b_after['content'])), 31)
            == cycle_rows(rep_v, 31))
    desk.revoke(revocation_id='W-B1', target='CF-B1')
    c.check('再撤回 HO-B 自己的确认后两张单都只剩 32、33',
            desk.assemble('HO-B', version=2)['handover']['included'] == [32, 33]
            and desk.assemble('HO-A', version=2)['handover']['included'] == [32, 33])


# ------------------------------------------------------------- 真实 HTTP 主线
def http_post(port, action, data):
    url = f'http://127.0.0.1:{port}{PREFIX}api/{action}'
    request = Request(url, json.dumps(data).encode('utf-8'),
                      {'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


def scenario_http(c: Checks, home: Path):
    with Workstation(0, home / 'http') as server:
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            port = server.server_port
            r1, r2, repeat = b64('arbor-r1.lrq'), b64('arbor-r2.lrq'), b64('arbor-repeat.lrq')
            status, body = http_post(port, 'handover/receive',
                                     {'sheet_id': 'HTTP-H', 'first': 31, 'last': 33,
                                      'originals': [r1, r2], 'disputed': [31]})
            c.check('HTTP 接收入口 200', status == 200 and body['sheet']['sheet_id'] == 'HTTP-H',
                    f'status={status}')
            status, c1 = http_post(port, 'handover/confirm',
                                   {'sheet_id': 'HTTP-H', 'ordinal': 31,
                                    'confirmation_id': 'CF-H-1', 'retest': repeat})
            c.check('HTTP 签 C1 生效', status == 200 and c1['confirmation']['state'] == 'effective',
                    f'status={status}')
            status, j1 = http_post(port, 'handover/issue',
                                   {'sheet_id': 'HTTP-H', 'issuance_id': 'JP-H-1', 'version': 2})
            j1_id = j1.get('original_id')
            c.check('HTTP 签发交班单 JP-H-1 并返回 Base64 谱件',
                    status == 200 and bool(j1.get('content')) and j1['issuance']['state'] == 'valid',
                    f'status={status}')
            status, c2 = http_post(port, 'handover/confirm',
                                   {'sheet_id': 'HTTP-H', 'ordinal': 31,
                                    'confirmation_id': 'CF-H-2', 'retest': repeat,
                                    'replaces': 'CF-H-1'})
            c.check('HTTP 签 C2 替掉 C1', status == 200
                    and c2['confirmation']['state'] == 'effective'
                    and c2['confirmation']['replaces'] == 'CF-H-1')
            status, w1 = http_post(port, 'handover/revoke',
                                   {'revocation_id': 'W-H-1', 'target': 'CF-H-1'})
            c.check('HTTP 交撤回单 W-H-1', status == 200
                    and w1['revocation']['state'] == 'applied')
            status, old = http_post(port, 'handover/use', {'issuance_id': 'JP-H-1'})
            c.check('HTTP 拒用引用 C1 的旧交班单（409 issuance_stale）',
                    status == 409 and old['error']['code'] == 'issuance_stale',
                    f'status={status} code={old.get("error", {}).get("code")}')
            status, now = http_post(port, 'handover/assemble',
                                    {'sheet_id': 'HTTP-H', 'version': 2})
            c.check('HTTP 当前裁决（C2）成谱与 JP-H-1 同指纹且含 31/32/33',
                    status == 200 and now['original_id'] == j1_id
                    and now['handover']['included'] == [31, 32, 33],
                    f'{now.get("original_id", "")[:12]} vs {str(j1_id)[:12]}')
            status, w2 = http_post(port, 'handover/revoke',
                                   {'revocation_id': 'W-H-2', 'target': 'CF-H-2'})
            c.check('HTTP 撤回 C2', status == 200 and w2['revocation']['state'] == 'applied')
            status, final = http_post(port, 'handover/assemble', {'sheet_id': 'HTTP-H'})
            c.check('HTTP 最终成品只含 32、33', status == 200
                    and final['handover']['included'] == [32, 33])
            status, ledger = http_post(port, 'handover/ledger', {})
            c.check('HTTP 台账可查且含同义组与 31 号缺口',
                    status == 200
                    and any(g['ordinal'] == 31 and g['sheet_id'] == 'HTTP-H' for g in ledger['gaps'])
                    and any(g['trace_id'] == MAIN_TRACE for g in ledger['synonym_groups']))
            # 乱序：撤销先到，确认后补
            status, we = http_post(port, 'handover/revoke',
                                   {'revocation_id': 'W-EARLY', 'target': 'CF-EARLY'})
            c.check('HTTP 撤销先到挂起', status == 200
                    and we['revocation']['state'] == 'awaiting_target')
            status, ce = http_post(port, 'handover/confirm',
                                   {'sheet_id': 'HTTP-H', 'ordinal': 31,
                                    'confirmation_id': 'CF-EARLY', 'retest': repeat})
            c.check('HTTP 补齐确认后撤销一致生效', status == 200
                    and ce['confirmation']['state'] == 'withdrawn')
            # 对照拒收：坏原件整单不收；复测缺周期拒收
            status, bad = http_post(port, 'handover/receive',
                                     {'sheet_id': 'HTTP-BAD', 'first': 31, 'last': 33,
                                      'originals': [b64('arbor-fault.lrq')]})
            c.check('HTTP 坏原件结构化拒收且不产生单据',
                    status >= 400 and 'error' in bad, f'status={status} code={bad.get("error", {}).get("code")}')
            status, missing = http_post(port, 'handover/confirm',
                                        {'sheet_id': 'HTTP-H', 'ordinal': 32,
                                         'retest': b64('arbor-spaced.lrq')})
            c.check('HTTP 复测缺所选周期被拒', status == 422
                    and missing['error']['code'] == 'retest_cycle_missing',
                    f'status={status} code={missing.get("error", {}).get("code")}')
            status, ledger_after = http_post(port, 'handover/ledger', {})
            c.check('拒收后台账没有混入 HTTP-BAD 交接单',
                    all(s['sheet_id'] != 'HTTP-BAD' for s in ledger_after['sheets']))
        finally:
            server.shutdown()
            runner.join(timeout=5)


def run_all(use_http=True, verbose=True):
    checks = Checks(verbose=verbose)
    with tempfile.TemporaryDirectory(prefix='loadreturn-r006-') as tmp:
        home = Path(tmp)
        scenario_core(checks, home)
        scenario_ordering(checks, home)
        scenario_scale(checks, home)
        scenario_sharing(checks, home)
        if use_http:
            scenario_http(checks, home)
    return {'ok': checks.ok, 'checks': checks.items,
            'total': len(checks.items), 'passed': sum(i['ok'] for i in checks.items)}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    as_json = '--json' in argv
    report = run_all(use_http='--no-http' not in argv, verbose=not as_json)
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"\nHANDOVER DRILL {'PASS' if report['ok'] else 'FAIL'}："
              f"{report['passed']}/{report['total']} 项核验通过")
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
