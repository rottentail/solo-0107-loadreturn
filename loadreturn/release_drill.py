"""复测放行演练：用真实 HTTP 请求复核许可配对、优先级与并发交班合同。

三套演练对应交接要求：
1. 日间谱甲乙丙：甲可用 A/B、乙仅 A、丙仅 B；先放行甲乙、留丙复核；甲正式数据
   改到等于上限后三条全过，且甲不耗许可。
2. 32 周期配 8 张部分重叠许可，打乱许可顺序结果一致，且最多消费 8 次。
3. 两名操作员同时给不同工单提交相同许可清单，各按各的交班合同复核。
"""
import json
import random
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from .server import PREFIX, Workstation

GAP_LIMIT = 6
ZERO_LIMIT = 2
LOADS = (0, 30, 60, 90, 120)


def pass_rows(seed):
    # 各档回差不超过 5，回零差保留方向且绝对值不超过 2：满足限差。
    gaps = (1, 3 + seed % 3, 4, 5, 2)
    return [[load, 100 + index * 7 + seed, 100 + index * 7 + seed + gap]
            for index, (load, gap) in enumerate(zip(LOADS, gaps))]


def fail_gap_rows(seed):
    # 第二档回差 8，严格超出回差上限 6。
    rows = pass_rows(seed)
    rows[1][2] = rows[1][1] + 8
    return rows


def fail_zero_rows(seed):
    # 零载卸载减加载为 4，严格超出回零差上限 2，其余档位回差仍合格。
    rows = pass_rows(seed)
    rows[0][2] = rows[0][1] + 4
    return rows


def edge_rows():
    # 最大回差恰好等于上限 6、回零差恰好等于上限 2：等于上限判合格，不耗许可。
    return [[0, -9, -7], [30, 21, 27], [60, 52, 57], [90, 83, 85], [120, 113, 113]]


def source(ordinal_rows):
    return {'fixture': 'ARBOR7', 'interval_ms': 200,
            'cycles': [{'ordinal': ordinal, 'rows': rows} for ordinal, rows in ordinal_rows]}


def post(port, action, data):
    request = Request(f'http://127.0.0.1:{port}{PREFIX}api/{action}',
                      json.dumps(data).encode(), {'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


def mint(port, ordinal_rows, version=2):
    status, result = post(port, 'mint', {'source': source(ordinal_rows), 'version': version})
    assert status == 200, result
    return result['content'], result['original_id']


def retest_entry(content, ordinal, confirmed=True):
    return {'content': content, 'ordinal': ordinal, 'confirmed': confirmed}


def permit(permit_id, ordinals):
    return {'permit_id': permit_id, 'cycles': list(ordinals)}


def release(port, content, work, retests, permits):
    return post(port, 'release', {'content': content, 'gap_limit': GAP_LIMIT,
                                  'zero_limit': ZERO_LIMIT, 'work_order': work,
                                  'retests': retests, 'permits': permits})


class Checks:
    def __init__(self):
        self.items = []

    def expect(self, name, condition, detail):
        self.items.append({'name': name, 'ok': bool(condition), 'detail': detail})
        return condition


def drill_abc(port, checks):
    # 正式谱：甲=31、乙=32、丙=33，三条严格超差。
    formal, formal_id = mint(port, [(31, fail_gap_rows(1)), (32, fail_zero_rows(2)),
                                    (33, fail_gap_rows(3))])
    retests = []
    retest_ids = {}
    for ordinal, seed in ((31, 4), (32, 5), (33, 6)):
        content, original_id = mint(port, [(ordinal, pass_rows(seed))])
        retests.append(retest_entry(content, ordinal))
        retest_ids[ordinal] = original_id
    permit_a = permit('A', (31, 32))   # 甲、乙
    permit_b = permit('B', (31, 33))   # 甲、丙

    status, note = release(port, formal, 'WO-DAY-1', retests, [permit_a, permit_b])
    checks.expect('d1-http', status == 200, f'http={status}')
    checks.expect('d1-放行甲乙', note['released_cycles'] == [31, 32], note['released_cycles'])
    checks.expect('d1-留丙复核', note['held_cycles'] == [33], note['held_cycles'])
    checks.expect('d1-消费两张', note['permit_consumed'] == 2, note['permit_consumed'])
    pairing = {d['ordinal']: d['permit_id'] for d in note['dispositions'] if d['reason'] == 'retest'}
    checks.expect('d1-配对A乙B甲', pairing == {31: 'B', 32: 'A'}, pairing)
    checks.expect('d1-整谱暂不放行', note['accepted'] is False, note['accepted'])
    audit = {r['ordinal']: r['original_id'] for r in note['retests']}
    checks.expect('d1-复测原件可核对', audit == retest_ids, audit)
    ledger = {p['permit_id']: p['remaining'] for p in note['permits']}
    checks.expect('d1-剩余额度', ledger == {'A': 0, 'B': 0}, ledger)

    # 打乱许可顺序：裁决与配对必须完全一致。
    status, shuffled = release(port, formal, 'WO-DAY-1', retests, [permit_b, permit_a])
    same = (shuffled['released_cycles'] == note['released_cycles']
            and shuffled['held_cycles'] == note['held_cycles']
            and shuffled['permit_consumed'] == note['permit_consumed'])
    shuffled_pairing = {d['ordinal']: d['permit_id'] for d in shuffled['dispositions']
                        if d['reason'] == 'retest'}
    checks.expect('d1-乱序同结果', same and shuffled_pairing == pairing,
                  {'ordered': pairing, 'shuffled': shuffled_pairing})

    # 班长确认缺失必须拒收，不能悄悄放行。
    status, rejected = release(port, formal, 'WO-DAY-1',
                               [retest_entry(retests[0]['content'], 31, confirmed=False)],
                               [permit_a])
    checks.expect('d1-未确认拒收', status == 422 and rejected['error']['code'] == 'unconfirmed',
                  {'http': status, 'error': rejected.get('error')})

    # 甲正式数据改到等于上限：正式判合格，三条全过且甲不耗许可。
    formal_edge, _ = mint(port, [(31, edge_rows()), (32, fail_zero_rows(2)),
                                 (33, fail_gap_rows(3))])
    status, review = release(port, formal_edge, 'WO-DAY-2', retests, [permit_a, permit_b])
    checks.expect('d2-http', status == 200, f'http={status}')
    checks.expect('d2-三条全过', review['accepted'] is True
                  and review['released_cycles'] == [31, 32, 33]
                  and review['held_cycles'] == [], review['released_cycles'])
    edge_disposition = next(item for item in review['dispositions'] if item['ordinal'] == 31)
    checks.expect('d2-甲不耗许可', edge_disposition['reason'] == 'formal'
                  and edge_disposition['permit_id'] is None, edge_disposition)
    checks.expect('d2-仍只耗两张', review['permit_consumed'] == 2, review['permit_consumed'])
    edge_pairing = {d['ordinal']: d['permit_id'] for d in review['dispositions']
                    if d['reason'] == 'retest'}
    checks.expect('d2-乙A丙B', edge_pairing == {32: 'A', 33: 'B'}, edge_pairing)
    unused_retest = next(r for r in review['retests'] if r['ordinal'] == 31)
    checks.expect('d2-甲复测未投用', unused_retest['permit'] is None
                  and unused_retest['within_limit'] is True, unused_retest)
    return formal_id


def drill_batch(port, checks):
    ordinals = list(range(31, 63))  # 32 个周期
    formal, _ = mint(port, [(ordinal, fail_gap_rows(index))
                            for index, ordinal in enumerate(ordinals)])
    retests = []
    for index, ordinal in enumerate(ordinals):
        content, _ = mint(port, [(ordinal, pass_rows(index + 9))])
        retests.append(retest_entry(content, ordinal))
    # 8 张部分重叠许可：滑动窗口在 35/39/.../59 处相邻重叠。
    permits = [permit(f'P{index}', range(31 + index * 4, min(31 + index * 4 + 5, 63)))
               for index in range(8)]
    status, ordered = release(port, formal, 'WO-BATCH-1', retests, permits)
    checks.expect('b-http', status == 200, f'http={status}')
    checks.expect('b-最多消费8次', ordered['permit_consumed'] == 8, ordered['permit_consumed'])
    checks.expect('b-八张均一次', sum(1 for p in ordered['permits'] if p['consumed']) == 8
                  and all(p['remaining'] in (0, 1) for p in ordered['permits']),
                  ordered['permits'])
    checks.expect('b-放行8留24', len(ordered['released_cycles']) == 8
                  and len(ordered['held_cycles']) == 24,
                  {'released': len(ordered['released_cycles']),
                   'held': len(ordered['held_cycles'])})
    checks.expect('b-最高优先周期放行', ordered['released_cycles'][0] == 31,
                  ordered['released_cycles'])
    # 每张许可在同一张放行单上最多消费一次：没有许可被两个周期共用。
    used = [d['permit_id'] for d in ordered['dispositions'] if d['reason'] == 'retest']
    checks.expect('b-许可单用一次', len(used) == len(set(used)) == 8, used)

    rng = random.Random(20261211)
    shuffled_permits = permits[::-1]
    rng.shuffle(shuffled_permits)
    shuffled_retests = retests[::-1]
    rng.shuffle(shuffled_retests)
    status, shuffled = release(port, formal, 'WO-BATCH-1', shuffled_retests, shuffled_permits)
    same = (shuffled['released_cycles'] == ordered['released_cycles']
            and shuffled['held_cycles'] == ordered['held_cycles']
            and shuffled['permit_consumed'] == ordered['permit_consumed'])
    ordered_pairing = {d['ordinal']: d['permit_id'] for d in ordered['dispositions']
                       if d['reason'] == 'retest'}
    shuffled_pairing = {d['ordinal']: d['permit_id'] for d in shuffled['dispositions']
                        if d['reason'] == 'retest'}
    checks.expect('b-乱序同裁决', same and shuffled_pairing == ordered_pairing,
                  {'ordered': ordered_pairing, 'shuffled': shuffled_pairing})


def drill_concurrent(port, checks):
    formal, _ = mint(port, [(31, fail_gap_rows(1)), (32, fail_zero_rows(2)),
                            (33, fail_gap_rows(3))])
    retests = []
    for ordinal, seed in ((31, 4), (32, 5), (33, 6)):
        content, _ = mint(port, [(ordinal, pass_rows(seed))])
        retests.append(retest_entry(content, ordinal))
    permits = [permit('A', (31, 32)), permit('B', (31, 33))]
    outcomes = {}
    barrier = threading.Barrier(2)

    def worker(work):
        barrier.wait()
        outcomes[work] = release(port, formal, work, retests, permits)

    threads = [threading.Thread(target=worker, args=(work,)) for work in ('WO-SHIFT-甲', 'WO-SHIFT-乙')]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    notes = {}
    for work, (status, note) in outcomes.items():
        checks.expect(f'c-{work}-http', status == 200, f'http={status}')
        notes[work] = note
    first, second = notes.values()
    independent = (first['released_cycles'] == [31, 32] and second['released_cycles'] == [31, 32]
                   and first['held_cycles'] == [33] and second['held_cycles'] == [33]
                   and first['permit_consumed'] == second['permit_consumed'] == 2)
    checks.expect('c-各自合同同裁决', independent,
                  {work: {'released': note['released_cycles'], 'held': note['held_cycles'],
                          'consumed': note['permit_consumed']} for work, note in notes.items()})
    checks.expect('c-工单各自标记', [n['work_order'] for n in notes.values()]
                  == ['WO-SHIFT-甲', 'WO-SHIFT-乙'] or
                  set(n['work_order'] for n in notes.values()) == {'WO-SHIFT-甲', 'WO-SHIFT-乙'},
                  [n['work_order'] for n in notes.values()])
    first_ledger = [(p['permit_id'], p['remaining'], p['consumed']) for p in first['permits']]
    second_ledger = [(p['permit_id'], p['remaining'], p['consumed']) for p in second['permits']]
    checks.expect('c-额度互不串单', first_ledger == second_ledger, first_ledger)


def run():
    with tempfile.TemporaryDirectory(prefix='loadreturn-release-') as home, \
            Workstation(0, home) as server:
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            checks = Checks()
            drill_abc(server.server_port, checks)
            drill_batch(server.server_port, checks)
            drill_concurrent(server.server_port, checks)
        finally:
            server.shutdown()
            runner.join()
    summary = {'action': 'release',
               'passed': sum(1 for item in checks.items if item['ok']),
               'failed': sum(1 for item in checks.items if not item['ok']),
               'checks': checks.items}
    return summary


def main():
    summary = run()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary['failed']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
