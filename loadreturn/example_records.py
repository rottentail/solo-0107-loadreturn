"""Reproducible synthetic metrology inputs for the local workstation."""
import argparse
import json


MAIN = [[0, -9, -7], [30, 21, 25], [60, 52, 57], [90, 83, 85], [120, 113, 113]]
SECOND = [[0, -8, -6], [30, 22, 27], [60, 53, 60], [90, 84, 87], [120, 115, 115]]
REPEAT = [[0, -9, -7], [20, 12, 17], [60, 52, 57], [90, 84, 88], [120, 113, 113]]
EDGE = [[0, 32767, -32768], [25, 32640, -32640], [50, -32768, 32767]]


def small(which='main'):
    grids = {'main': [(31, MAIN), (32, SECOND), (33, MAIN)],
             'repeat': [(31, REPEAT), (32, SECOND), (33, MAIN)],
             'spaced': [(31, MAIN), (33, MAIN)], 'edge': [(31, EDGE)]}
    return {'fixture': 'ARBOR7', 'interval_ms': 200,
            'cycles': [{'ordinal': number, 'rows': rows} for number, rows in grids[which]]}


def workload(cycles=128, points=256, jump=False):
    if not 1 <= cycles <= 128 or not 2 <= points <= 256:
        raise ValueError('合成输入支持 1–128 周期及 2–256 档')
    result = []
    for index in range(cycles):
        rows = []
        for level in range(points):
            rise = level * 4 - index if not jump or level % 2 == 0 else 20000 - level
            rows.append([level * 2, rise, rise + ((level + index) % 8)])
        result.append({'ordinal': index + 31, 'rows': rows})
    return {'fixture': 'ARBOR7', 'interval_ms': 200, 'cycles': result}


def main():
    parser = argparse.ArgumentParser(description='输出合成载荷源表 JSON')
    parser.add_argument('--cycles', type=int, default=128)
    parser.add_argument('--points', type=int, default=256)
    parser.add_argument('--jump', action='store_true')
    args = parser.parse_args()
    try:
        document = workload(args.cycles, args.points, args.jump)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(document, separators=(',', ':')))


if __name__ == '__main__':
    main()
