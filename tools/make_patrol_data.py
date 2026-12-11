"""生成抽检续单场景所需的合成 .lrq 原件与已签抽检单。

产物写入独立的临时目录，脚本本身放在仓库 tools/ 下，不解释 examples/ 内的任何
外来字节；所有数据都经 loadreturn 自身的 encode/decode 复读后才落盘。
"""
import json
import sys
from hashlib import sha256
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from loadreturn.codec import decode, encode
from loadreturn.model import Cycle, Point, Record

FIXTURE = 'ARBOR7'
INTERVAL = 200


def cycle(ordinal, rows):
    return Cycle(ordinal, tuple(Point(*row) for row in rows))


# 31 采用 arbor-repeat 的换档版本（载荷档 20 替换 30，90 档读数改变）。
REPEAT_31 = cycle(31, [(0, -9, -7), (20, 12, 17), (60, 52, 57), (90, 84, 88), (120, 113, 113)])
# 32、33 与 arbor-r1/r2 读数完全一致（同义）。
SAME_32 = cycle(32, [(0, -8, -6), (30, 22, 27), (60, 53, 60), (90, 84, 87), (120, 115, 115)])
SAME_33 = cycle(33, [(0, -9, -7), (30, 21, 25), (60, 52, 57), (90, 83, 85), (120, 113, 113)])
# 三个从未检查过的合法周期。
NEW_34 = cycle(34, [(0, -7, -5), (30, 23, 26), (60, 54, 58), (90, 85, 87), (120, 114, 114)])
NEW_35 = cycle(35, [(0, -6, -4), (30, 24, 27), (60, 55, 59), (90, 86, 88), (120, 115, 115)])
NEW_36 = cycle(36, [(0, -5, -3), (30, 25, 28), (60, 56, 60), (90, 87, 89), (120, 116, 116)])


def write_lrq(path, record, version):
    verified = decode(encode(record, version))
    Path(path).write_bytes(verified.raw)
    return verified


def main(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    # 当前续单原件：31 换档 + 32/33 同义 + 34/35/36 三个未检新周期。
    current = Record(FIXTURE, INTERVAL, (REPEAT_31, SAME_32, SAME_33, NEW_34, NEW_35, NEW_36))
    current_v2 = write_lrq(out / 'arbor-patrol.lrq', current, 2)

    # 另一台仍用旧原件的工位：31 仍是 arbor-r1 旧读数，旧结果保持有效。
    legacy = Record(FIXTURE, INTERVAL, (
        cycle(31, [(0, -9, -7), (30, 21, 25), (60, 52, 57), (90, 83, 85), (120, 113, 113)]),
        SAME_32, SAME_33, NEW_34))
    legacy_v1 = write_lrq(out / 'arbor-legacy.lrq', legacy, 1)

    # 白班旧单以 arbor-r1 / arbor-r2 为实检原件，逐周期留存读数指纹。
    r1 = decode(encode(Record(FIXTURE, INTERVAL, (
        cycle(31, [(0, -9, -7), (30, 21, 25), (60, 52, 57), (90, 83, 85), (120, 113, 113)]),
        SAME_32, SAME_33)), 1))
    r2 = decode(encode(r1.record, 2))

    def entries(verified, ordinals):
        result = []
        for cyc in verified.record.cycles:
            if cyc.ordinal in ordinals:
                single = Record(FIXTURE, INTERVAL, (cyc,))
                result.append({'ordinal': cyc.ordinal,
                               'trace_id': sha256(encode(single, 1)).hexdigest()})
        return result

    seed = {
        'tickets': [
            {'application': 'A-100', 'shift': 'day', 'trace_id': r1.trace_id,
             'original_id': r1.raw_id, 'cycles': entries(r1, (31, 32))},
            {'application': 'A-101', 'shift': 'day', 'trace_id': r2.trace_id,
             'original_id': r2.raw_id, 'cycles': entries(r2, (32, 33))},
        ],
        'requests': [
            {'application': 'A-200', 'cycles': [34]},
            {'application': 'A-201', 'cycles': [35]},
            {'application': 'A-202', 'cycles': [36]},
        ],
    }
    (out / 'arbor-patrol-seed.json').write_text(
        json.dumps(seed, ensure_ascii=False, indent=2))

    summary = {
        'current': {'path': str(out / 'arbor-patrol.lrq'), 'raw_id': current_v2.raw_id,
                    'trace_id': current_v2.trace_id, 'version': current_v2.version,
                    'cycles': [c.ordinal for c in current.cycles]},
        'legacy': {'path': str(out / 'arbor-legacy.lrq'), 'raw_id': legacy_v1.raw_id,
                   'trace_id': legacy_v1.trace_id, 'version': legacy_v1.version,
                   'cycles': [c.ordinal for c in legacy.cycles]},
        'seed': str(out / 'arbor-patrol-seed.json'),
    }
    (out / 'generated.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else '/tmp/patrol-data')
