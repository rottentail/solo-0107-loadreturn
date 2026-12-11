"""patrol 纯函数与边界核验：不启 HTTP，直接驱动编排模块。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loadreturn.codec import decode
from loadreturn.fault import Rejection
from loadreturn import patrol

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / 'examples' if (ROOT / 'examples' / 'arbor-patrol.lrq').exists() else Path('/tmp/patrol-data')
R1 = ROOT / 'examples' / 'arbor-r1.lrq'


def verified(path):
    return decode(Path(path).read_bytes())


def cyc_map(v, ordinals):
    return {o: patrol.cycle_trace(v.record, next(c for c in v.record.cycles if c.ordinal == o))
            for o in ordinals}


def make_ticket(app, v, ordinals, shift='day'):
    cm = cyc_map(v, ordinals)
    return {'application': app, 'shift': shift, 'trace_id': v.trace_id,
            'original_id': v.raw_id,
            'cycles': [{'ordinal': o, 'trace_id': cm[o]} for o in ordinals]}


def expect_reject(fn, code):
    try:
        fn()
    except Rejection as error:
        assert error.code == code, (error.code, code)
        return
    raise AssertionError(f'应当拒收 {code}')


def main():
    cur = verified(DATA / 'arbor-patrol.lrq')
    r1 = verified(R1)

    # ticket 校验：字段缺失、班次非法、指纹格式、周期乱序。
    good = make_ticket('T1', r1, [31, 32])
    expect_reject(lambda: patrol.ticket({**good, 'shift': 'evening'}), 'shift')
    expect_reject(lambda: patrol.ticket({**good, 'trace_id': 'z' * 64}), 'identity')
    expect_reject(lambda: patrol.ticket({**good, 'cycles': [
        {'ordinal': 32, 'trace_id': list(cyc_map(r1, [32]).values())[0]},
        {'ordinal': 31, 'trace_id': list(cyc_map(r1, [31]).values())[0]}]}), 'cycle_order')
    expect_reject(lambda: patrol.ticket({k: v for k, v in good.items() if k != 'shift'}), 'fields')
    expect_reject(lambda: patrol.ticket({**good, 'cycles': []}), 'shape')

    # request 校验。
    assert patrol.request({'application': 'R1', 'cycles': [34, 35]})['cycles'] == (34, 35)
    expect_reject(lambda: patrol.request({'application': 'R1', 'cycles': [35, 34]}), 'cycle_order')
    expect_reject(lambda: patrol.request({'application': '', 'cycles': [34]}), 'application')

    tickets = [make_ticket('A-100', r1, [31, 32]), make_ticket('A-101', r1, [32, 33])]
    requests = [{'application': f'A-2{i}', 'cycles': [o]}
                for i, o in enumerate((34, 35, 36))]

    # 名额边界：1 只排重检 31；6 排满全部，无欠验。
    one = patrol.plan(cur, tickets, requests, 1, 2)
    assert [q['ordinal'] for q in one['queue']] == [31]
    assert one['allocated'] == 1
    full = patrol.plan(cur, tickets, requests, 6, 2)
    assert [q['ordinal'] for q in full['queue']] == [31, 34, 35, 36]
    assert full['owed'] == []

    # 名额 0 与 257 越界。
    expect_reject(lambda: patrol.plan(cur, tickets, requests, 0, 2), 'range')
    expect_reject(lambda: patrol.plan(cur, tickets, requests, 257, 2), 'range')
    # 谱代越界。
    expect_reject(lambda: patrol.plan(cur, tickets, requests, 3, 3), 'range')

    # 申请号去重：两张旧单同申请号拒收。
    dup = [make_ticket('A-100', r1, [31]), make_ticket('A-100', r1, [32])]
    expect_reject(lambda: patrol.plan(cur, dup, requests, 3, 2), 'application')

    # 续单申请漏报 / 错报未检周期。
    expect_reject(lambda: patrol.plan(cur, tickets, requests[:2], 3, 2), 'request_gap')
    bad_req = [{'application': 'X', 'cycles': [99]}] + requests
    expect_reject(lambda: patrol.plan(cur, tickets, bad_req, 3, 2), 'unknown_cycle')
    # 把已检周期当新申请拒收。
    expect_reject(
        lambda: patrol.plan(cur, tickets,
                            [{'application': 'X', 'cycles': [31]}] + requests, 3, 2),
        'already_inspected')

    # 申请号排序：打乱申请排列，未检周期按申请号顺序入队。
    shuffled = [requests[2], requests[0], requests[1]]  # 36,34,35 的申请顺序
    p = patrol.plan(cur, tickets, shuffled, 4, 2)
    # 重检 31 始终最前；其后未检周期按提交的申请号顺序 36、34、35。
    assert [q['ordinal'] for q in p['queue']] == [31, 36, 34, 35], p['queue']

    # 重叠去重：多张单覆盖同周期，分类与名额只按不同周期计。
    overlap = [make_ticket(f'T{i}', r1, [32, 33]) for i in range(5)]
    overlap_requests = [{'application': f'N{i}', 'cycles': [o]}
                        for i, o in enumerate((31, 34, 35, 36))]
    po = patrol.plan(cur, overlap, overlap_requests, 3, 2)
    ords = [q['ordinal'] for q in po['queue']]
    assert len(ords) == len(set(ords)) == 3
    # 32、33 被多单覆盖但只产生两条沿用覆盖，不占名额。
    assert {c['ordinal'] for c in po['coverage']} == {32, 33}
    assert all(c['status'] == 'carried' for c in po['coverage'])

    # 改谱判定：把 31 的旧指纹篡改成错误值 -> 31 变 superseded 并进重检队首。
    tampered = [dict(make_ticket('A-100', r1, [31, 32]))]
    tampered[0]['cycles'][0] = {'ordinal': 31, 'trace_id': 'a' * 64}
    pt = patrol.plan(cur, tampered,
                     [{'application': f'N{i}', 'cycles': [o]}
                      for i, o in enumerate((33, 34, 35, 36))], 3, 1)
    assert pt['queue'][0] == {'ordinal': 31, 'source': 'recheck'}
    assert next(c for c in pt['coverage'] if c['ordinal'] == 31)['status'] == 'superseded'

    # 旧单覆盖当前谱没有的周期 -> 欠验并带旧单出处。
    ghost = [make_ticket('G1', r1, [31, 32, 33])]
    ghost[0]['cycles'].append({'ordinal': 40, 'trace_id': 'b' * 64})
    pg = patrol.plan(cur, ghost,
                     [{'application': f'N{i}', 'cycles': [o]}
                      for i, o in enumerate((34, 35, 36))], 2, 2)
    missing = {row['ordinal']: row for row in pg['owed']}
    assert 40 in missing and missing[40]['application'] == 'G1'
    assert missing[40]['status'] == 'owed'

    # 输出谱代与复读：version=1 成品为原样代且可再解码。
    pv1 = patrol.plan(cur, tickets, requests, 3, 1)
    art = decode(pv1['artifact'].raw)
    assert art.version == 1
    assert [c.ordinal for c in art.record.cycles] == [31, 34, 35]

    print('patrol 边界与拒收分支全部通过')


if __name__ == '__main__':
    main()
