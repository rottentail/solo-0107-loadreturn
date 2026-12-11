"""r007 验收剧本：跨换班零点校正会签的完整业务路径。

运行：

    python3 -m loadreturn.r007            # 隔离临时目录 + 真实 HTTP 工位跑完全部四幕
    python3 -m loadreturn.r007 --emit-examples examples

剧本严格对应任务叙述：

1. 用 31/32/33 做首轮：4 份按实测顺序登记的参考夹合三周期；32 的加载零点
   漂移 7 超过上限 3，只出 31、33 的校正谱与凭据；
2. 迟到一件实测时刻在 32 之后、原后参考之前的合法参考，再开一张会签单，
   32 按新相邻参考通过；第一张单的成品字节与凭据摘要保持原决策；
3. 128 周期待校谱安排 4 个参考分界（3 个参考时段），外加一个同字节参考的
   重复登记；逐周期逐列核对校正读数与凭据，重复登记不增加参考时段；
4. 并行提交两份同名台架（ARBOR7）但参考清单不同的会签，各自按本清单出件；
5. 附带溢出边界、同台架/同停稳、漂移等于上限、坏参考拒收等规则核对。

任何断言失败都会让进程以非零状态退出。
"""
import argparse
import base64
import json
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import codec, correction, example_records, forms
from .server import PREFIX, Workstation

LOAD_LIMIT = 3
UNLOAD_LIMIT = 3


# ---------------------------------------------------------------- 数据生成

def b64(raw):
    return base64.b64encode(raw).decode('ascii')


def mint_document(document, version=2):
    return b64(codec.encode(forms.source(document), version))


def main_document():
    """31/32/33 三轮的合成待校谱（与 examples/arbor-main.json 同形）。"""
    return {'fixture': 'ARBOR7', 'interval_ms': 200, 'cycles': [
        {'ordinal': 31, 'rows': [[0, -9, -7], [30, 21, 25], [60, 52, 57],
                                 [90, 83, 85], [120, 113, 113]]},
        {'ordinal': 32, 'rows': [[0, -8, -6], [30, 22, 27], [60, 53, 60],
                                 [90, 84, 87], [120, 115, 115]]},
        {'ordinal': 33, 'rows': [[0, -9, -7], [30, 21, 25], [60, 52, 57],
                                 [90, 83, 85], [120, 113, 113]]}]}


def reference_document(zero_rise, zero_fall, ordinal):
    # 协议要求每周期至少 2 档；零载档即首档，其余档不参与零点资格。
    return {'fixture': 'ARBOR7', 'interval_ms': 200, 'cycles': [
        {'ordinal': ordinal,
         'rows': [[0, zero_rise, zero_fall], [10, zero_rise + 1, zero_fall + 1]]}]}


def reference_b64(zero_rise, zero_fall, ordinal, version=1):
    return mint_document(reference_document(zero_rise, zero_fall, ordinal), version)


def build_payloads():
    """构造四幕所用的全部请求体（同时供网页剧本按钮导出示例）。"""
    main_b64 = mint_document(main_document(), version=1)

    r0 = reference_b64(0, 0, 901)
    r1 = reference_b64(1, 1, 902)
    r2 = reference_b64(8, 2, 903)   # 与 r1 的加载零点差 7，首轮 32 超限
    r3 = reference_b64(9, 4, 904)
    rnew = reference_b64(2, 2, 905)  # 迟到的合法参考，落在 32 与 r2 之间

    round1 = {'content': main_b64,
              'references': [r0, r1, r2, r3],
              'load_drift_limit': LOAD_LIMIT,
              'unload_drift_limit': UNLOAD_LIMIT, 'version': 1}

    round2 = {'content': main_b64,
              'load_drift_limit': LOAD_LIMIT,
              'unload_drift_limit': UNLOAD_LIMIT, 'version': 1,
              'references': [
                  {'content': r0, 'position': 0},
                  {'content': r1, 'after_ordinal': 31},
                  {'content': rnew, 'after_ordinal': 32},
                  {'content': r2, 'after_ordinal': 32},
                  {'content': r3, 'position': 3}]}

    big_document = example_records.workload(128, 256)
    big_b64 = mint_document(big_document, version=2)
    b0 = reference_b64(0, 0, 910, version=2)
    b1 = reference_b64(2, 1, 911, version=2)
    b2 = reference_b64(3, 3, 912, version=2)
    b3 = reference_b64(5, 4, 913, version=2)
    round128 = {'content': big_b64,
                'load_drift_limit': 10, 'unload_drift_limit': 10, 'version': 2,
                'references': [
                    {'content': b0, 'position': 0},
                    {'content': b1, 'position': 43},
                    {'content': b2, 'position': 86},
                    {'content': b3, 'position': 128},
                    {'content': b2, 'position': 86}]}  # 同字节重复登记

    q0 = reference_b64(5, 5, 920)
    q1 = reference_b64(5, 6, 921)
    q2 = reference_b64(6, 7, 922)
    q3 = reference_b64(7, 8, 923)
    parallel_a = dict(round1, version=2)
    parallel_b = {'content': main_b64,
                 'references': [q0, q1, q2, q3],
                 'load_drift_limit': LOAD_LIMIT,
                 'unload_drift_limit': UNLOAD_LIMIT, 'version': 1}

    refs = {'R0': r0, 'R1': r1, 'R2': r2, 'R3': r3, 'RN': rnew,
            'B0': b0, 'B1': b1, 'B2': b2, 'B3': b3,
            'Q0': q0, 'Q1': q1, 'Q2': q2, 'Q3': q3}
    return {'round1': round1, 'round2': round2, 'round128': round128,
            'parallel_a': parallel_a, 'parallel_b': parallel_b,
            'main_b64': main_b64, 'big_b64': big_b64, 'refs': refs,
            'big_document': big_document}


# ---------------------------------------------------------------- HTTP 助手

def post(port, action, data, timeout=60):
    url = f'http://127.0.0.1:{port}{PREFIX}api/{action}'
    request = Request(url, json.dumps(data).encode('utf-8'),
                      {'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=timeout) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            try:
                return error.code, json.load(error)
            except json.JSONDecodeError:
                return error.code, {'error': {'code': 'http', 'message': error.read().decode()}}


def decode_response_content(result):
    return codec.decode(base64.b64decode(result['content'], validate=True))


def rows_of(verified, ordinal):
    for cycle in verified.record.cycles:
        if cycle.ordinal == ordinal:
            return [[p.load, p.rise, p.fall] for p in cycle.points]
    raise KeyError(ordinal)


def corrected_rows(original_rows, zero_rise, zero_fall):
    return [[load, rise - zero_rise, fall - zero_fall]
            for load, rise, fall in original_rows]


# ---------------------------------------------------------------- 检查记录

class Recorder:
    def __init__(self):
        self.checks = []
        self.acts = {}

    def check(self, name, condition, detail=None):
        item = {'name': name, 'ok': bool(condition)}
        if detail is not None:
            item['detail'] = detail
        self.checks.append(item)
        return bool(condition)

    def act(self, name, summary):
        self.acts[name] = summary

    @property
    def passed(self):
        return all(item['ok'] for item in self.checks)

    def report(self):
        return {'scenario': 'loadreturn-r007-countersign',
                'passed': self.passed,
                'check_total': len(self.checks),
                'check_failed': sum(not item['ok'] for item in self.checks),
                'acts': self.acts, 'checks': self.checks}


# ---------------------------------------------------------------- 各幕

def act_round1(rec, port, payloads, home):
    p = payloads['round1']
    status, result = post(port, 'countersign', p)
    rec.check('首轮 HTTP 200', status == 200, {'http': status, 'error': result.get('error')})
    if status != 200:
        return None
    rec.check('首轮只会签 31、33', result['signed_ordinals'] == [31, 33],
              result['signed_ordinals'])
    by_ord = {c['ordinal']: c for c in result['cycles']}
    c32 = by_ord[32]
    rec.check('32 暂缓原因恰为加载零点漂移', c32['decision'] == 'suspended'
              and c32['reasons'] == ['load_drift_exceeded'], c32['reasons'])
    rec.check('32 加载漂移 7 且上限 3', c32['load']['drift'] == 7
              and c32['load']['limit'] == 3 and not c32['load']['within'], c32['load'])
    rec.check('32 卸载漂移合格（两列独立）', c32['unload']['drift'] == 1
              and c32['unload']['within'], c32['unload'])
    rec.check('31、33 均会签', by_ord[31]['decision'] == 'signed'
              and by_ord[33]['decision'] == 'signed')

    out = decode_response_content(result)
    rec.check('校正谱可直接复读且仅含 31、33',
              [c.ordinal for c in out.record.cycles] == [31, 33])
    main_doc = main_document()
    input_rows = {c['ordinal']: c['rows'] for c in main_doc['cycles']}
    out_rows = {c.ordinal: [[p.load, p.rise, p.fall] for p in c.points]
                for c in out.record.cycles}
    rec.check('31 采用前参考 R0(0,0) 校正',
              out_rows[31] == corrected_rows(input_rows[31], 0, 0))
    rec.check('33 采用前参考 R2(8,2) 两列独立校正',
              out_rows[33] == corrected_rows(input_rows[33], 8, 2))
    rec.check('成品原件指纹与返回字节一致',
              result['original_id'] == sha256(base64.b64decode(result['content'])).hexdigest())

    status, recalled = post(port, 'recall', {'original_id': result['original_id']})
    rec.check('成品可经留证精确取回', status == 200 and recalled.get('content') == result['content'],
              {'http': status})

    status, verified = post(port, 'countersign_verify', {'credential': result['credential']})
    rec.check('首轮凭据可重做资格判断（含留证整单）',
              status == 200 and verified['ok'] and verified['digest_ok']
              and verified['vault_ok'] and verified['full_recompute_ok'],
              verified.get('mismatches'))

    status, sheet = post(port, 'sheet', {'sheet_id': result['sheet_id']})
    rec.check('会签单可按编号取回', status == 200
              and sheet['credential']['sheet_id'] == result['sheet_id'])

    cred_path = Path(home) / 'signings' / 'sheets' / result['sheet_id'] / 'credential.json'
    digest_before = sha256(cred_path.read_bytes()).hexdigest()
    rec.act('round1', {'sheet_id': result['sheet_id'],
                       'artifact_id': result['original_id'],
                       'credential_digest': digest_before,
                       'signed': result['signed_ordinals'],
                       'suspended': result['suspended']})
    return {'result': result, 'credential_digest': digest_before}


def act_round2(rec, port, payloads, home, first):
    p = payloads['round2']
    status, result = post(port, 'countersign', p)
    rec.check('二轮 HTTP 200', status == 200, {'http': status, 'error': result.get('error')})
    if status != 200:
        return None
    rec.check('新单会签 31、32、33', result['signed_ordinals'] == [31, 32, 33],
              result['signed_ordinals'])
    by_ord = {c['ordinal']: c for c in result['cycles']}
    c32 = by_ord[32]
    rec.check('32 改用新相邻参考（前 R1、后迟到参考 RN）',
              c32['before']['zero_rise'] == 1 and c32['before']['zero_fall'] == 1
              and c32['after']['zero_rise'] == 2 and c32['after']['zero_fall'] == 2
              and c32['load']['drift'] == 1 and c32['unload']['drift'] == 1
              and c32['decision'] == 'signed', c32)
    out = decode_response_content(result)
    out_rows = {c.ordinal: [[p.load, p.rise, p.fall] for p in c.points]
                for c in out.record.cycles}
    input_rows = {c['ordinal']: c['rows'] for c in main_document()['cycles']}
    rec.check('二轮 32 按前参考 R1(1,1) 校正',
              out_rows[32] == corrected_rows(input_rows[32], 1, 1))
    first_out = decode_response_content(first['result'])
    first_rows = {c.ordinal: [[p.load, p.rise, p.fall] for p in c.points]
                  for c in first_out.record.cycles}
    rec.check('二轮 31/33 校正结果与首轮成品逐字节读数一致',
              out_rows[31] == first_rows[31] and out_rows[33] == first_rows[33])
    rec.check('两张会签单与成品身份均不同',
              result['sheet_id'] != first['result']['sheet_id']
              and result['original_id'] != first['result']['original_id'])

    # 旧凭据文件字节不变。
    old_cred = Path(home) / 'signings' / 'sheets' / first['result']['sheet_id'] / 'credential.json'
    rec.check('首张凭据文件保持原决策（字节未改写）',
              sha256(old_cred.read_bytes()).hexdigest() == first['credential_digest'])
    status, old_sheet = post(port, 'sheet', {'sheet_id': first['result']['sheet_id']})
    old32 = {c['ordinal']: c for c in old_sheet['sheet']['cycles']}[32]
    rec.check('首张单仍记录 32 因 R1/R2 加载漂移暂缓',
              old_sheet['sheet']['signed_ordinals'] == [31, 33]
              and old32['reasons'] == ['load_drift_exceeded']
              and old32['after']['zero_rise'] == 8, old32['reasons'])
    status, recalled = post(port, 'recall',
                            {'original_id': first['result']['original_id']})
    rec.check('首轮成品仍可按原身份取回且字节不变',
              status == 200 and recalled.get('content') == first['result']['content'])
    status, verified = post(port, 'countersign_verify',
                            {'sheet_id': result['sheet_id']})
    rec.check('二轮凭据可重做整单判断', status == 200 and verified['ok']
              and verified['full_recompute_ok'], verified.get('mismatches'))
    status, listing = post(port, 'sheets', {})
    ids = [item['sheet_id'] for item in listing['sheets']]
    rec.check('台账按开单顺序保留两张单', status == 200
              and ids[:2] == [first['result']['sheet_id'], result['sheet_id']], ids)
    rec.act('round2', {'sheet_id': result['sheet_id'],
                       'artifact_id': result['original_id'],
                       'signed': result['signed_ordinals']})
    return result


def act_round128(rec, port, payloads, home):
    p = payloads['round128']
    status, result = post(port, 'countersign', p, timeout=90)
    rec.check('128 周期会签 HTTP 200', status == 200,
              {'http': status, 'error': result.get('error')})
    if status != 200:
        return None
    rec.check('清单 5 条登记去重为 4 份参考',
              result['submitted_entries'] == 5 and result['unique_references'] == 4,
              {'submitted': result['submitted_entries'],
               'unique': result['unique_references'], 'duplicates': result['duplicates']})
    dup = result['duplicates']
    b2_id = sha256(codec.decode(base64.b64decode(payloads['refs']['B2'])).raw).hexdigest()
    rec.check('同字节重复登记被识别且指向首次登记',
              len(dup) == 1 and dup[0]['ref_id'] == b2_id
              and dup[0]['entry_index'] == 4 and dup[0]['kept_entry_index'] == 2, dup)
    expected_ordinals = list(range(31, 159))
    rec.check('128 周期全部会签', result['signed_ordinals'] == expected_ordinals
              and len(result['cycles']) == 128
              and all(c['decision'] == 'signed' for c in result['cycles']))

    # 三个参考时段的分界、校正零点与两列漂移期望值。
    def segment(index):
        # 返回 (前参考校正零点加载, 卸载, 本时段对加载漂移, 卸载漂移, 前, 后)
        if index <= 42:
            return (0, 0, 2, 1, 'B0', 'B1')
        if index <= 85:
            return (2, 1, 1, 2, 'B1', 'B2')
        return (3, 3, 2, 1, 'B2', 'B3')

    ref_ids = {name: sha256(codec.decode(base64.b64decode(payloads['refs'][name])).raw).hexdigest()
               for name in ('B0', 'B1', 'B2', 'B3')}
    credential_ok = True
    detail = []
    for index, cycle in enumerate(result['cycles']):
        off_r, off_f, exp_load_drift, exp_unload_drift, before_name, after_name = segment(index)
        if (cycle['before']['ref_id'] != ref_ids[before_name]
                or cycle['after']['ref_id'] != ref_ids[after_name]
                or cycle['correction']['load_zero'] != off_r
                or cycle['correction']['unload_zero'] != off_f
                or cycle['load']['drift'] != exp_load_drift
                or cycle['unload']['drift'] != exp_unload_drift
                or not cycle['load']['within'] or not cycle['unload']['within']):
            credential_ok = False
            detail.append({'ordinal': cycle['ordinal'],
                           'load': cycle['load'], 'unload': cycle['unload']})
            if len(detail) >= 3:
                break
    rec.check('逐周期前后参考、校正零点与两列漂移凭据正确', credential_ok, detail[:1])

    # 逐周期、逐档位、两列独立核对校正谱。
    out = decode_response_content(result)
    rec.check('128 校正谱复读出 128 个原编号周期',
              [c.ordinal for c in out.record.cycles] == expected_ordinals)
    input_by_ord = {cycle.ordinal: cycle for cycle in
                    codec.decode(base64.b64decode(payloads['big_b64'])).record.cycles}
    rows_ok = True
    bad = None
    for index, cycle in enumerate(out.record.cycles):
        _, _, _, _, _, _ = segment(index)
        off_r, off_f = segment(index)[:2]
        original = input_by_ord[cycle.ordinal]
        for p_out, p_in in zip(cycle.points, original.points):
            if (p_out.load != p_in.load or p_out.rise != p_in.rise - off_r
                    or p_out.fall != p_in.fall - off_f):
                rows_ok = False
                bad = {'ordinal': cycle.ordinal, 'load': p_out.load,
                       'out': (p_out.rise, p_out.fall),
                       'expect': (p_in.rise - off_r, p_in.fall - off_f)}
                break
        if not rows_ok:
            break
    rec.check('128 周期全部档位的加载/卸载两列校正值正确', rows_ok, bad)
    rec.check('128 成品未超 320 KiB 协议边界', len(base64.b64decode(result['content'])) <= 320 * 1024,
              {'bytes': result['bytes']})

    status, verified = post(port, 'countersign_verify', {'credential': result['credential']},
                            timeout=90)
    rec.check('128 凭据重做整单判断通过', status == 200 and verified['ok']
              and verified['full_recompute_ok'], verified.get('mismatches')[:3])

    # 同字节参考在留证目录中只有一个指纹文件；再次 stamp 幂等复用。
    impression = Path(home) / 'impressions' / f'{b2_id}.lrq'
    rec.check('重复登记不产生第二个参考原件文件', impression.is_file())
    status, stamped = post(port, 'stamp', {'content': payloads['refs']['B2']})
    rec.check('同字节参考重复登记返回已有身份且不新鲜',
              status == 200 and stamped['original_id'] == b2_id and stamped['registered'] is False,
              {'http': status, 'registered': stamped.get('registered')})
    rec.act('round128', {'sheet_id': result['sheet_id'],
                         'artifact_id': result['original_id'],
                         'cycles': len(result['cycles']),
                         'output_bytes': result['bytes'],
                         'duplicates': result['duplicates']})
    return result


def act_vault_references(rec, port, payloads, first):
    """参考先送留证、清单只交指纹时，工位仍按各自清单出同样的件。"""
    def ref_id(name):
        return sha256(codec.decode(base64.b64decode(payloads['refs'][name])).raw).hexdigest()

    # 二轮布局改用 original_id 引用已留证的五份参考。
    req_by_id = {'content': payloads['main_b64'],
                 'load_drift_limit': LOAD_LIMIT, 'unload_drift_limit': UNLOAD_LIMIT,
                 'version': 1,
                 'references': [
                     {'original_id': ref_id('R0'), 'position': 0},
                     {'original_id': ref_id('R1'), 'after_ordinal': 31},
                     {'original_id': ref_id('RN'), 'after_ordinal': 32},
                     {'original_id': ref_id('R2'), 'after_ordinal': 32},
                     {'original_id': ref_id('R3'), 'position': 3}]}
    status, result = post(port, 'countersign', req_by_id)
    rec.check('指纹引用的迟到参考清单可会签', status == 200
              and result.get('signed_ordinals') == [31, 32, 33],
              {'http': status, 'error': result.get('error')})
    if status == 200:
        out = decode_response_content(result)
        rows = {c.ordinal: [[p.load, p.rise, p.fall] for p in c.points]
                for c in out.record.cycles}
        input_rows = {c['ordinal']: c['rows'] for c in main_document()['cycles']}
        rec.check('指纹清单校正结果与内联二轮一致',
                  rows[32] == corrected_rows(input_rows[32], 1, 1)
                  and rows[33] == corrected_rows(input_rows[33], 8, 2))
        verified = post(port, 'countersign_verify', {'credential': result['credential']})[1]
        rec.check('指纹清单凭据可重做整单', verified.get('ok') and verified.get('full_recompute_ok'),
                  verified.get('mismatches')[:2])

    # 首轮四份参考以 64 位指纹裸串按实测顺序提交（无分界 → 拉链），
    # 与首轮内联请求同输入同规则同谱代，成品字节身份必须相同。
    req_bare_ids = {'content': payloads['main_b64'],
                    'references': [ref_id('R0'), ref_id('R1'), ref_id('R2'), ref_id('R3')],
                    'load_drift_limit': LOAD_LIMIT,
                    'unload_drift_limit': UNLOAD_LIMIT, 'version': 1}
    status, result2 = post(port, 'countersign', req_bare_ids)
    rec.check('裸指纹参考清单走拉链并只签 31、33', status == 200
              and result2.get('signed_ordinals') == [31, 33],
              {'http': status, 'error': result2.get('error')})
    rec.check('指纹清单复现首轮成品字节身份',
              status == 200 and result2.get('original_id') == first['result']['original_id'])

    # 引用留证中不存在的指纹应被拒收，不开单。
    status, listing = post(port, 'sheets', {})
    before = len(listing['sheets'])
    status, bad = post(port, 'countersign',
                       {'content': payloads['main_b64'],
                        'references': [{'original_id': '0' * 64, 'position': 0},
                                        {'original_id': '1' * 64, 'position': 1}],
                        'load_drift_limit': 3, 'unload_drift_limit': 3})
    status2, listing2 = post(port, 'sheets', {})
    rec.check('引用缺失留证参考被拒收且不开单',
              status == 409 and bad.get('error', {}).get('code') == 'reference_missing'
              and len(listing2['sheets']) == before,
              {'http': status, 'error': bad.get('error')})


def act_parallel(rec, port, payloads):
    barrier = threading.Barrier(2)

    def submit(key):
        barrier.wait()
        status, result = post(port, 'countersign', payloads[key], timeout=90)
        return key, status, result

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, 'parallel_a'), pool.submit(submit, 'parallel_b')]
        outcomes = [future.result() for future in futures]
    by_key = {key: (status, result) for key, status, result in outcomes}
    sa, ra = by_key['parallel_a']
    sb, rb = by_key['parallel_b']
    rec.check('两份同名台架会签并行均 HTTP 200', sa == 200 and sb == 200,
              {'a': (sa, ra.get('error')), 'b': (sb, rb.get('error'))})
    if sa != 200 or sb != 200:
        return

    rec.check('清单 A 只出 31、33', ra['signed_ordinals'] == [31, 33], ra['signed_ordinals'])
    rec.check('清单 B 出 31、32、33', rb['signed_ordinals'] == [31, 32, 33], rb['signed_ordinals'])
    rec.check('两张会签单与成品身份互不相同',
              ra['sheet_id'] != rb['sheet_id'] and ra['original_id'] != rb['original_id'])

    input_rows = {c['ordinal']: c['rows'] for c in main_document()['cycles']}
    oa = decode_response_content(ra)
    ra_rows = {c.ordinal: [[p.load, p.rise, p.fall] for p in c.points] for c in oa.record.cycles}
    rec.check('A 件按 A 清单 R0(0,0)/R2(8,2) 出件',
              ra_rows[31] == corrected_rows(input_rows[31], 0, 0)
              and ra_rows[33] == corrected_rows(input_rows[33], 8, 2))
    ob = decode_response_content(rb)
    rb_rows = {c.ordinal: [[p.load, p.rise, p.fall] for p in c.points] for c in ob.record.cycles}
    rec.check('B 件按 B 清单 Q0(5,5)/Q1(5,6)/Q2(6,7) 出件',
              rb_rows[31] == corrected_rows(input_rows[31], 5, 5)
              and rb_rows[32] == corrected_rows(input_rows[32], 5, 6)
              and rb_rows[33] == corrected_rows(input_rows[33], 6, 7))
    a_ids = {v['ref_id'] for v in ra['references']}
    b_ids = {v['ref_id'] for v in rb['references']}
    rec.check('两份凭据引用各自清单的参考，无交叉', a_ids.isdisjoint(b_ids)
              and len(a_ids) == 4 and len(b_ids) == 4)
    for label, result in (('A', ra), ('B', rb)):
        status, verified = post(port, 'countersign_verify',
                                {'credential': result['credential']})
        rec.check(f'并行 {label} 凭据可重做判断', status == 200 and verified['ok']
                  and verified['full_recompute_ok'], verified.get('mismatches')[:2])
    rec.act('parallel', {'a_sheet': ra['sheet_id'], 'a_artifact': ra['original_id'],
                          'b_sheet': rb['sheet_id'], 'b_artifact': rb['original_id']})


def act_edge_rules(rec, port):
    # 溢出：校正后越过 i16 上界 → 暂缓且不产出该周期。
    from .model import Cycle, Point, Record
    from .correction import PlacedRef, RefZero, judge, OVERFLOW_LOAD, OVERFLOW_UNLOAD

    def ref(ref_id, zr, zf):
        return PlacedRef(RefZero(ref_id, 'ARBOR7', 200, zr, zf), 0, 0)

    record = Record('ARBOR7', 200, (Cycle(1, (
        Point(0, 32767, 100), Point(5, 32760, 101))),))
    placed = [PlacedRef(RefZero('a' * 64, 'ARBOR7', 200, -5, 0), 0, 0),
              PlacedRef(RefZero('b' * 64, 'ARBOR7', 200, -4, 0), 1, 1)]
    verdicts, signed = judge(record, placed, 3, 3)
    v = verdicts[0]
    rec.check('校正溢出上界时周期暂缓且给出越界行',
              v.decision == 'suspended' and OVERFLOW_LOAD in v.reasons
              and v.overflow and v.overflow[0].corrected == 32772 and signed == (),
              [r.to_credential() for r in v.overflow])

    # 溢出下界：卸载列 -32768 减去前参考卸载零点 1 → -32769。
    record_low = Record('ARBOR7', 200, (Cycle(2, (
        Point(0, 10, -32768), Point(5, 100, 100))),))
    placed_low = [PlacedRef(RefZero('a1' + '0' * 62, 'ARBOR7', 200, 0, 1), 0, 0),
                  PlacedRef(RefZero('b1' + '0' * 62, 'ARBOR7', 200, 0, 2), 1, 1)]
    verdicts_low, signed_low = judge(record_low, placed_low, 3, 3)
    v_low = verdicts_low[0]
    rec.check('校正溢出下界时卸载列暂缓',
              v_low.decision == 'suspended' and OVERFLOW_UNLOAD in v_low.reasons
              and any(row.corrected == -32769 for row in v_low.overflow)
              and signed_low == (), [r.to_credential() for r in v_low.overflow])

    # 校正后恰在原读数边界（32767 / -32768）内 → 会签。
    record_edge = Record('ARBOR7', 200, (Cycle(3, (
        Point(0, 32767, -32768), Point(5, 100, 100))),))
    placed_edge = [PlacedRef(RefZero('c' * 64, 'ARBOR7', 200, 0, 0), 0, 0),
                   PlacedRef(RefZero('d' * 64, 'ARBOR7', 200, 0, 0), 1, 1)]
    verdicts, signed = judge(record_edge, placed_edge, 3, 3)
    rec.check('校正后恰在原读数边界内可会签',
              verdicts[0].decision == 'signed' and len(signed) == 1
              and signed[0].points[0].rise == 32767
              and signed[0].points[0].fall == -32768,
              verdicts[0].reasons)

    # 缺前后参考、台架/停稳不一致、漂移等于上限。
    v_missing, _ = judge(record, [], 3, 3)
    rec.check('无参考时前后缺失原因齐全',
              set(v_missing[0].reasons) == {'missing_before_reference',
                                            'missing_after_reference'},
              v_missing[0].reasons)
    placed_bad = [PlacedRef(RefZero('e' * 64, 'OTHER', 200, 0, 0), 0, 0),
                  PlacedRef(RefZero('f' * 64, 'ARBOR7', 400, 1, 1), 1, 1)]
    verdicts_bad, _ = judge(record, placed_bad, 3, 3)
    v_bad = verdicts_bad[0]
    rec.check('台架与停稳间隔不一致分别裁决',
              'fixture_mismatch' in v_bad.reasons
              and 'interval_mismatch' in v_bad.reasons, v_bad.reasons)
    placed_eq = [PlacedRef(RefZero('1' * 64, 'ARBOR7', 200, 0, 0), 0, 0),
                 PlacedRef(RefZero('2' * 64, 'ARBOR7', 200, 7, 0), 1, 1)]
    verdicts_eq, signed_eq = judge(record, placed_eq, 7, 7)
    v_eq = verdicts_eq[0]
    rec.check('漂移等于上限按通过处理', v_eq.decision == 'signed' and len(signed_eq) == 1,
              v_eq.reasons)

    # 坏参考字节经 HTTP 拒收，且不产生会签单。
    status, listing_before = post(port, 'sheets', {})
    before_count = len(listing_before['sheets'])
    main_b64 = build_payloads()['main_b64']
    status, result = post(port, 'countersign',
                          {'content': main_b64,
                           'references': ['@@not-base64@@'],
                           'load_drift_limit': 3, 'unload_drift_limit': 3})
    status2, listing_after = post(port, 'sheets', {})
    rec.check('非法参考整单拒收且不新增会签单',
              status == 422 and result.get('error', {}).get('code') == 'reference_invalid'
              and len(listing_after['sheets']) == before_count,
              {'http': status, 'error': result.get('error')})


# ---------------------------------------------------------------- 入口

def run_scenario(port=None, home=None):
    rec = Recorder()
    owns_server = port is None
    temp_home = None
    server = None
    if owns_server:
        temp_home = tempfile.TemporaryDirectory(prefix='loadreturn-r007-')
        home = temp_home.name
        server = Workstation(0, home)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_port
    try:
        payloads = build_payloads()
        first = act_round1(rec, port, payloads, home)
        if first is not None:
            act_round2(rec, port, payloads, home, first)
            act_vault_references(rec, port, payloads, first)
        act_round128(rec, port, payloads, home)
        act_parallel(rec, port, payloads)
        act_edge_rules(rec, port)
        status, listing = post(port, 'sheets', {})
        rec.act('ledger_final', {'sheet_count': len(listing['sheets'])})
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()
        if temp_home is not None:
            temp_home.cleanup()
    return rec.report()


def emit_examples(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    payloads = build_payloads()
    names = {'round1': 'r007-round1.json', 'round2': 'r007-round2.json',
             'round128': 'r007-128.json', 'parallel_a': 'r007-parallel-a.json',
             'parallel_b': 'r007-parallel-b.json'}
    for key, name in names.items():
        (directory / name).write_text(
            json.dumps(payloads[key], ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'wrote {len(names)} r007 request manifests to {directory}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--emit-examples', metavar='DIR',
                        help='把四幕请求体导出为网页可用的 JSON 剧本后退出')
    args = parser.parse_args(argv)
    if args.emit_examples:
        emit_examples(args.emit_examples)
        return 0
    report = run_scenario()
    # stdout 只输出一份完整 JSON 报告，便于核验程序直接解析；
    # 人类可读的结论与失败明细走 stderr。
    print(json.dumps(report, ensure_ascii=False, indent=2))
    failed = [item for item in report['checks'] if not item['ok']]
    if failed:
        print(f"\n[r007] {len(failed)} 项核对失败：", file=sys.stderr)
        for item in failed:
            print(f"  - {item['name']}: {json.dumps(item.get('detail'), ensure_ascii=False)[:400]}",
                  file=sys.stderr)
        return 1
    print(f"[r007] 全部 {report['check_total']} 项核对通过", file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
