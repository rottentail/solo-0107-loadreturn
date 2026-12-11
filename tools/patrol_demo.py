"""抽检续单端到端核验：走真实 HTTP 入口，覆盖题目全部约束。

用法：python3 -I tools/patrol_demo.py
脚本不依赖 examples/ 内的外来字节以外的输入，生成的续单原件位于 /tmp 独立目录。
"""
import base64
import json
import sys
import tempfile
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from loadreturn.server import PREFIX, Workstation
from loadreturn.codec import decode
from loadreturn.patrol import cycle_trace

DAY = 'day'


def b64(path):
    return base64.b64encode(Path(path).read_bytes()).decode('ascii')


def post(port, action, data):
    req = Request(f'http://127.0.0.1:{port}{PREFIX}api/{action}',
                  json.dumps(data).encode(), {'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=8) as resp:
            return resp.status, json.load(resp)
    except HTTPError as err:
        with err:
            return err.code, json.load(err)


def ids(port, path):
    _, info = post(port, 'inspect', {'content': b64(path)})
    return info['original_id'], info['trace_id']


def cycle_ids(path, ordinals):
    """从旧原件逐周期计算抽检单留存的读数指纹。"""
    verified = decode(Path(path).read_bytes())
    result = {}
    for cycle in verified.record.cycles:
        if cycle.ordinal in ordinals:
            result[cycle.ordinal] = cycle_trace(verified.record, cycle)
    return result


def ticket(application, shift, trace_id, original_id, cycle_map, ordinals):
    return {'application': application, 'shift': shift, 'trace_id': trace_id,
            'original_id': original_id,
            'cycles': [{'ordinal': o, 'trace_id': cycle_map[o]} for o in ordinals]}


def main():
    data = ROOT / 'examples'
    current = data / 'arbor-patrol.lrq'
    legacy = data / 'arbor-legacy.lrq'
    r1 = ROOT / 'examples' / 'arbor-r1.lrq'
    r2 = ROOT / 'examples' / 'arbor-r2.lrq'
    repeat = ROOT / 'examples' / 'arbor-repeat.lrq'

    with tempfile.TemporaryDirectory(prefix='patrol-') as home, Workstation(0, home) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_port

        r1_raw, r1_trace = ids(port, r1)
        r2_raw, r2_trace = ids(port, r2)
        rep_raw, rep_trace = ids(port, repeat)
        cur_raw, cur_trace = ids(port, current)
        leg_raw, leg_trace = ids(port, legacy)
        assert r1_trace == r2_trace, 'r1 与 r2 必须是同义谱（读数指纹相同）'
        assert rep_trace != r1_trace and cur_trace != r1_trace, '换档件读数指纹必须改变'

        r1_cycles = cycle_ids(r1, (31, 32, 33))
        r2_cycles = cycle_ids(r2, (31, 32, 33))
        # 同义谱逐周期指纹也必须一致。
        assert r1_cycles == r2_cycles

        # 白班两张已签、彼此重叠的抽检单。
        tickets = [
            ticket('A-100', DAY, r1_trace, r1_raw, r1_cycles, [31, 32]),
            ticket('A-101', DAY, r2_trace, r2_raw, r2_cycles, [32, 33]),
        ]
        # 本次续单申请：未检周期 34/35/36 的申请号顺序。
        requests = [
            {'application': 'A-200', 'cycles': [34]},
            {'application': 'A-201', 'cycles': [35]},
            {'application': 'A-202', 'cycles': [36]},
        ]
        payload = {'content': b64(current), 'tickets': tickets, 'requests': requests,
                   'quota': 3, 'version': 2}
        status, plan = post(port, 'patrol', payload)
        print('== 主场景 ==', status)
        print(json.dumps({k: v for k, v in plan.items() if k != 'content'},
                         ensure_ascii=False, indent=2))
        assert status == 200
        assert [row['ordinal'] for row in plan['queue']] == [31, 34, 35], plan['queue']
        assert [row['source'] for row in plan['queue']] == ['recheck', 'fresh', 'fresh']
        assert plan['allocated'] == 3 and plan['quota'] == 3
        # 成品必须复读且只含 31、34、35 三个完整周期。
        _, check = post(port, 'inspect', {'content': plan['content']})
        assert [c['ordinal'] for c in check['cycles']] == [31, 34, 35], check['cycles']
        # 成品是子集谱，整件指纹不同，但每个周期的读数身份必须与当前谱逐周期一致。
        produced = decode(base64.b64decode(plan['content']))
        current_decoded = decode(current.read_bytes())
        for ordinal in (31, 34, 35):
            p_cycle = next(c for c in produced.record.cycles if c.ordinal == ordinal)
            c_cycle = next(c for c in current_decoded.record.cycles if c.ordinal == ordinal)
            assert cycle_trace(produced.record, p_cycle) == \
                cycle_trace(current_decoded.record, c_cycle), ordinal
        # 32 沿用白班实检（同义），33 同样沿用。
        cover = {row['ordinal']: row for row in plan['coverage']}
        assert cover[32]['status'] == 'carried' and cover[32]['application'] == 'A-100'
        assert cover[33]['status'] == 'carried' and cover[33]['application'] == 'A-101'
        # 31 因改谱失效，需要重检。
        assert cover[31]['status'] == 'superseded'
        # 36 名额排不下，覆盖单中仍欠验。
        owed_ordinals = [row['ordinal'] for row in plan['owed']]
        assert 36 in owed_ordinals, plan['owed']
        assert 36 not in [row['ordinal'] for row in plan['queue']]

        # 重叠旧单换个排列（A-101 在前），抽检计划结论保持一致。
        reordered = {'content': b64(current), 'tickets': list(reversed(tickets)),
                     'requests': requests, 'quota': 3, 'version': 2}
        status2, plan2 = post(port, 'patrol', reordered)
        assert status2 == 200
        assert [row['ordinal'] for row in plan2['queue']] == [31, 34, 35]
        assert plan2['content'] == plan['content'], '排列变化不得改变成品'
        carried2 = {row['ordinal']: row['application'] for row in plan2['coverage']
                    if row['status'] == 'carried'}
        assert carried2.get(32) in ('A-100', 'A-101')

        # 32 条有重叠的旧记录压力测试：周期去重后夜班仍只分配 3 个不同周期。
        many = []
        for i in range(32):
            group = [31 + (i % 3), 32 + (i % 2)]
            many.append(ticket(f'B-{i:03d}', DAY, r1_trace, r1_raw, r1_cycles,
                               sorted(set(group))))
        stress = {'content': b64(current), 'tickets': many, 'requests': requests,
                  'quota': 3, 'version': 2}
        status3, plan3 = post(port, 'patrol', stress)
        assert status3 == 200, plan3
        allocated = [row['ordinal'] for row in plan3['queue']]
        assert len(allocated) == 3 and len(set(allocated)) == 3, allocated
        assert allocated == [31, 34, 35], allocated

        # 另一台仍用旧原件的工位：31 旧结果依然有效（carried），不触发重检。
        leg_cycles = cycle_ids(legacy, (31, 32, 33))
        legacy_tickets = [ticket('A-100', DAY, leg_trace, leg_raw, leg_cycles, [31, 32, 33])]
        legacy_requests = [{'application': 'A-200', 'cycles': [34]}]
        status4, plan4 = post(port, 'patrol', {
            'content': b64(legacy), 'tickets': legacy_tickets,
            'requests': legacy_requests, 'quota': 3, 'version': 1})
        assert status4 == 200, plan4
        cover4 = {row['ordinal']: row for row in plan4['coverage']}
        assert cover4[31]['status'] == 'carried', cover4[31]
        assert [row['ordinal'] for row in plan4['queue']] == [34], plan4['queue']

        # 异常分支：名额为 0、坏原件、申请漏报未检周期。
        bad_quota = post(port, 'patrol', {**payload, 'quota': 0})
        assert bad_quota[0] == 422 and bad_quota[1]['error']['code'] == 'range'
        bad_blob = post(port, 'patrol', {**payload, 'content': b64(repeat)[:0] + 'AAAA'})
        assert bad_blob[0] in (400, 422)
        missing_req = post(port, 'patrol', {**payload,
                                            'requests': requests[:2]})
        assert missing_req[0] == 422 and missing_req[1]['error']['code'] == 'request_gap'

        server.shutdown()
        print('\n全部断言通过：31 重检、34/35 新检、32/33 沿用、36 欠验；排列与 32 单压力结论稳定；旧件工位 31 沿用。')


if __name__ == '__main__':
    main()
