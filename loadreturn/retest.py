"""复测工单：从两谱对读中收集连续漂移和缺测档位。

工单只使用复核员给出的窗口与关键载荷。周期缺号、关键档任一边缺实测，
或差值回到限差以内，都会结束当前连续段；同方向连续超差达到最短周期数时
才开具查台架工单。缺测档位另开补档工单，并留下该点两侧可证实的区间。
"""
import hashlib
import json
from .fault import Rejection
from .limits import MAX_CYCLES, MAX_ROWS_PER_CYCLE
from .rules import integer

DIRECTIONS = (('rise', '加载差'), ('fall', '卸载差'))
LABELS = dict(DIRECTIONS)
POSITIVE = 1
NEGATIVE = -1
BREAK_TEXT = {
    'missing_cycle': '缺号',
    'missing_measurement': '关键档缺实测',
    'within': '差值回到限差以内',
    'opposite_direction': '出现反向超差',
}


def _index(record):
    return {cycle.ordinal: {point.load: point for point in cycle.points}
            for cycle in record.cycles}


def _observe(left, right, load, first, last):
    observations = []
    present = False
    for ordinal in range(first, last + 1):
        lc = left.get(ordinal)
        rc = right.get(ordinal)
        if lc is None or rc is None:
            absent = [side for side, cycle in (('left', lc), ('right', rc)) if cycle is None]
            observations.append({'ordinal': ordinal, 'measured': False,
                                 'missing': 'missing_cycle', 'load_sides': absent,
                                 'rise': None, 'fall': None, 'values': None})
            continue
        lp, rp = lc.get(load), rc.get(load)
        if lp is None or rp is None:
            absent = [side for side, point in (('left', lp), ('right', rp)) if point is None]
            observations.append({'ordinal': ordinal, 'measured': False,
                                 'missing': 'missing_measurement', 'load_sides': absent,
                                 'rise': None, 'fall': None, 'values': None})
            continue
        present = True
        observations.append({
            'ordinal': ordinal, 'measured': True, 'missing': None, 'load_sides': [],
            'rise': rp.rise - lp.rise, 'fall': rp.fall - lp.fall,
            'values': {'rise': [lp.rise, rp.rise], 'fall': [lp.fall, rp.fall]},
        })
    return observations, present


def _interval(observations, index, step):
    """缺测点一侧紧邻且全部有实测的连续周期，用来证实缺口两侧。"""
    cycles = []
    cursor = index + step
    while 0 <= cursor < len(observations) and observations[cursor]['measured']:
        cycles.append(observations[cursor]['ordinal'])
        cursor += step
    if not cycles:
        return None
    return {'start': min(cycles), 'end': max(cycles), 'length': len(cycles),
            'cycles': sorted(cycles)}


def _evidence(observation, field, delta):
    low, high = observation['values'][field]
    return {'ordinal': observation['ordinal'], 'left': low, 'right': high, 'delta': delta}


def _classify(observation, field, limit):
    if not observation['measured']:
        return observation['missing'], None, 0
    delta = observation[field]
    if delta > limit:
        return 'positive', delta, POSITIVE
    if delta < -limit:
        return 'negative', delta, NEGATIVE
    return 'within', delta, 0


def _walk(observations, field, limit, min_run):
    """逐周期判断方向，记录连续段和每一处断开。"""
    states, runs, breaks = [], [], []
    current = None
    for observation in observations:
        state, delta, sign = _classify(observation, field, limit)
        states.append({'ordinal': observation['ordinal'], 'state': state, 'delta': delta,
                       'missing_sides': observation['load_sides'] or None})
        if current is not None and sign == current['sign']:
            current['cycles'].append(observation['ordinal'])
            current['evidence'].append(_evidence(observation, field, delta))
            continue
        if current is not None:
            current['end'] = current['cycles'][-1]
            current['length'] = len(current['cycles'])
            current['qualified'] = current['length'] >= min_run
            current['ended_by'] = 'break'
            runs.append(current)
            reason = state if state in BREAK_TEXT else 'opposite_direction'
            breaks.append({'ordinal': observation['ordinal'], 'reason': reason,
                           'message': f'周期 {observation["ordinal"]} '
                                      f'{BREAK_TEXT[reason]}，断开连续段',
                           'delta': delta, 'missing_sides': observation['load_sides'] or None,
                           'after_run': {'sign': current['sign'], 'start': current['start'],
                                         'end': current['end'], 'length': current['length']}})
            current = None
        if sign != 0:
            current = {'direction': field, 'sign': sign, 'start': observation['ordinal'],
                       'cycles': [observation['ordinal']],
                       'evidence': [_evidence(observation, field, delta)]}
    if current is not None:
        current['end'] = current['cycles'][-1]
        current['length'] = len(current['cycles'])
        current['qualified'] = current['length'] >= min_run
        current['ended_by'] = 'window_edge'
        runs.append(current)
    return {'direction': field, 'states': states, 'runs': runs, 'breaks': breaks}


def _bench_order(load, qualified, min_run):
    samples = sorted({ordinal for _, run in qualified for ordinal in run['cycles']})
    reasons = []
    for field, run in qualified:
        label = LABELS[field]
        trend = '上升' if run['sign'] == POSITIVE else '下降'
        reasons.append(f'{label}{trend}在周期 {run["start"]}–{run["end"]} '
                       f'连续超差 {run["length"]} 期')
    return {
        'order_id': f'bench-{load}', 'kind': 'bench', 'load': load,
        'directions': sorted({field for field, _ in qualified}),
        'runs': [{'direction': field, 'sign': run['sign'], 'start': run['start'],
                  'end': run['end'], 'length': run['length'],
                  'evidence': run['evidence']} for field, run in qualified],
        'samples': [{'ordinal': ordinal, 'load': load} for ordinal in samples],
        'reason': '；'.join(reasons) + f'，达到最短 {min_run} 期，安排查台架',
    }


def _fill_shell(load, samples):
    cycles = ','.join(str(sample['ordinal']) for sample in samples)
    return {'order_id': f'fill-{load}', 'kind': 'fill', 'load': load, 'samples': samples,
            'reason': f'关键载荷 {load} 在周期 {cycles} 缺实测，安排补该档'}


def _fill_order(load, observations):
    """周期仍在、关键档任一边缺实测时安排补该档；周期缺号单独断开连续段，不派补档单。"""
    samples = []
    for index, observation in enumerate(observations):
        if observation['missing'] != 'missing_measurement':
            continue
        samples.append({'ordinal': observation['ordinal'], 'load': load,
                        'sides': observation['load_sides'],
                        'before': _interval(observations, index, -1),
                        'after': _interval(observations, index, 1)})
    return None if not samples else _fill_shell(load, samples)


def _loads(key_loads):
    if not isinstance(key_loads, list):
        raise Rejection('key_loads', '关键载荷须为数组', status=400)
    integer(len(key_loads), 1, MAX_ROWS_PER_CYCLE, '关键载荷数')
    loads = []
    for load in key_loads:
        integer(load, 0, 65535, '关键载荷')
        if load in loads:
            raise Rejection('key_loads', '关键载荷不得重复', status=400)
        loads.append(load)
    return sorted(loads)


def plan(left, right, first, last, key_loads, rise_limit, fall_limit, min_run):
    if (left.fixture, left.interval_ms) != (right.fixture, right.interval_ms):
        raise Rejection('incompatible', '复测工单要求同一台架及停稳条件')
    integer(first, 1, 2**32 - 1, '起始周期')
    integer(last, first, min(first + MAX_CYCLES - 1, 2**32 - 1), '末周期')
    integer(rise_limit, 0, 65535, '加载差允许值')
    integer(fall_limit, 0, 65535, '卸载差允许值')
    integer(min_run, 1, MAX_CYCLES, '最短连续周期数')
    loads = _loads(key_loads)

    left_index, right_index = _index(left), _index(right)
    limits = {'rise': rise_limit, 'fall': fall_limit}
    traces, bench, fills = [], [], []

    for load in loads:
        observations, present = _observe(left_index, right_index, load, first, last)
        trace = {'load': load}
        qualified = []
        for field, _ in DIRECTIONS:
            trace[field] = _walk(observations, field, limits[field], min_run)
            qualified.extend((field, run) for run in trace[field]['runs'] if run['qualified'])
        if qualified:
            bench.append(_bench_order(load, qualified, min_run))
        fill = _fill_order(load, observations)
        if fill is not None:
            fills.append(fill)
        traces.append({**trace, 'present': present})

    orders = bench + fills
    seen, samples = set(), []
    for order in orders:
        kept = []
        for sample in order['samples']:
            key = (sample['ordinal'], sample['load'])
            if key in seen:
                continue
            seen.add(key)
            kept.append(sample)
            samples.append([sample['ordinal'], sample['load']])
        order['samples'] = kept
    samples.sort()

    return {
        'schema': 1,
        'fixture': left.fixture,
        'interval_ms': left.interval_ms,
        'window': {'first': first, 'last': last},
        'key_loads': loads,
        'limits': limits,
        'min_run': min_run,
        'orders': orders,
        'samples': samples,
        'trace': traces,
        'audit': audit({'window': {'first': first, 'last': last}, 'orders': orders}),
    }


def audit(plan):
    """验收工单：取样不重复，且不越出复核窗口。"""
    window = plan['window']
    seen = set()
    duplicates, outside = [], []
    for order in plan['orders']:
        for sample in order['samples']:
            key = (sample['ordinal'], sample['load'])
            if key in seen:
                duplicates.append({'order_id': order['order_id'], 'ordinal': sample['ordinal'],
                                   'load': sample['load']})
            seen.add(key)
            if not window['first'] <= sample['ordinal'] <= window['last']:
                outside.append({'order_id': order['order_id'], 'ordinal': sample['ordinal'],
                                'load': sample['load']})
    return {'samples': len(seen), 'duplicates': duplicates, 'outside_window': outside,
            'valid': not duplicates and not outside}


def identity_inputs(left_id, right_id, first, last, key_loads, rise_limit, fall_limit, min_run):
    integer(first, 1, 2**32 - 1, '起始周期')
    integer(last, first, min(first + MAX_CYCLES - 1, 2**32 - 1), '末周期')
    integer(rise_limit, 0, 65535, '加载差允许值')
    integer(fall_limit, 0, 65535, '卸载差允许值')
    integer(min_run, 1, MAX_CYCLES, '最短连续周期数')
    return {'schema': 1, 'left_id': left_id, 'right_id': right_id,
            'window': {'first': first, 'last': last},
            'key_loads': _loads(key_loads),
            'limits': {'rise': rise_limit, 'fall': fall_limit},
            'min_run': min_run}


def identify(identity):
    """工单身份只取决于两侧原件和复核参数，旧工单可原样取回。"""
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True,
                           separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(canonical).hexdigest()
