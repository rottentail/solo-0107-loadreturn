"""临时代用单：用同台架同停稳的两次复测替代缺失的正式工单读数。

裁决对每个待调载荷独立成立：
- 两份复测都覆盖该载荷（实测命中，或落在各自相邻实测档之间）才可能出单；
- 相邻实测档间距不超过工单允许夹档跨度时才允许直线内插；
- 夹档两端（实测命中时为该档本身）的加载、卸载读数都不超过各自安全上限。

读数列按相邻实测档直线取值，半值向远离零的方向取整（对称半数取上）。
缺档导致的断开沿连续载荷轴切分共同可替代区间，后面仍覆盖且合格的档照常出单。
"""
from .cycles import one
from .fault import Rejection
from .limits import MAX_ROWS_PER_CYCLE
from .rules import integer


def half_up(numerator, denominator):
    """线性取值的对称半数取上：正半值进位，负半值远离零。"""
    value, rest = divmod(abs(numerator), denominator)
    if rest * 2 >= denominator:
        value += 1
    return value if numerator >= 0 else -value


def interpolate(low_point, high_point, load, column):
    base = getattr(low_point, column)
    span = high_point.load - low_point.load
    delta = getattr(high_point, column) - base
    return base + half_up(delta * (load - low_point.load), span)


class Grid:
    """一份复测在所选周期上的实测载荷档视图，同一张单内只构建一次。"""

    def __init__(self, record, ordinal, label):
        cycle = one(record, ordinal)
        self.label = label
        self.ordinal = cycle.ordinal
        self.points = cycle.points
        self._loads = {point.load: point for point in cycle.points}

    @property
    def low_load(self):
        return self.points[0].load

    @property
    def high_load(self):
        return self.points[-1].load

    def locate(self, load):
        """返回 (低端点, 高端点)；实测命中时两端点相同，超出测量范围返回 None。"""
        hit = self._loads.get(load)
        if hit is not None:
            return hit, hit
        if load < self.points[0].load or load > self.points[-1].load:
            return None
        upper = 0
        while self.points[upper].load < load:
            upper += 1
        return self.points[upper - 1], self.points[upper]


def validate_controls(span_limit, rise_limit, fall_limit, loads):
    integer(span_limit, 0, 65535, '允许夹档跨度')
    integer(rise_limit, -32768, 32767, '加载安全上限')
    integer(fall_limit, -32768, 32767, '卸载安全上限')
    if not isinstance(loads, list) or not loads:
        raise Rejection('shape', '工单档须为非空载荷数组', status=400)
    integer(len(loads), 1, MAX_ROWS_PER_CYCLE, '工单档数')
    previous = -1
    for load in loads:
        integer(load, 0, 65535, '待调载荷')
        if load <= previous:
            raise Rejection('load_order', '工单载荷必须严格上升', status=400)
        previous = load


def check_grid(grid, located, load, span_limit, rise_limit, fall_limit):
    """对一份复测求值并裁决，返回该份的留证依据块。"""
    if located is None:
        return {'side': grid.label, 'mode': 'none', 'covered': False,
                'reasons': ['out_of_range'], 'bracket': None, 'rise': None,
                'fall': None, 'rise_at_limit': False, 'fall_at_limit': False,
                'rise_ok': False, 'fall_ok': False}
    low_point, high_point = located
    direct = low_point is high_point
    reasons = []
    bracket = {'low_load': low_point.load, 'high_load': high_point.load,
               'low_rise': low_point.rise, 'high_rise': high_point.rise,
               'low_fall': low_point.fall, 'high_fall': high_point.fall}
    if direct:
        mode = 'measured'
        rise, fall = low_point.rise, low_point.fall
    else:
        mode = 'interpolated'
        width = high_point.load - low_point.load
        bracket['span'] = width
        if width > span_limit:
            reasons.append('span_exceeded')
        rise = interpolate(low_point, high_point, load, 'rise')
        fall = interpolate(low_point, high_point, load, 'fall')
    rise_max = max(low_point.rise, high_point.rise)
    fall_max = max(low_point.fall, high_point.fall)
    rise_ok, fall_ok = rise_max <= rise_limit, fall_max <= fall_limit
    if not rise_ok:
        reasons.append('rise_over_limit')
    if not fall_ok:
        reasons.append('fall_over_limit')
    return {'side': grid.label, 'mode': mode, 'covered': True,
            'reasons': reasons, 'bracket': bracket, 'rise': rise, 'fall': fall,
            'rise_at_limit': rise_max == rise_limit, 'fall_at_limit': fall_max == fall_limit,
            'rise_ok': rise_ok, 'fall_ok': fall_ok}


def endpoint_entry(grid, load, rise_limit, fall_limit):
    """共同可替代区间端点的可用性：端点必须是某份谱上的实测档。"""
    point = next((item for item in grid.points if item.load == load), None)
    if point is None:
        return {'side': grid.label, 'measured': False, 'rise': None, 'fall': None,
                'rise_ok': False, 'fall_ok': False, 'rise_at_limit': False,
                'fall_at_limit': False}
    rise_ok, fall_ok = point.rise <= rise_limit, point.fall <= fall_limit
    return {'side': grid.label, 'measured': True, 'rise': point.rise, 'fall': point.fall,
            'rise_ok': rise_ok, 'fall_ok': fall_ok,
            'rise_at_limit': point.rise == rise_limit,
            'fall_at_limit': point.fall == fall_limit}


def issued_runs(decisions):
    """连续可出单工单档组成的极大段，pending 档处断开，其后合格档另起一段。"""
    runs, current = [], []
    for decision in decisions:
        if decision['status'] == 'issued':
            current.append(decision)
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def build_segments(left, right, decisions, rise_limit, fall_limit):
    envelope_low = max(left.low_load, right.low_load)
    envelope_high = min(left.high_load, right.high_load)
    usable = envelope_low <= envelope_high
    segments = []
    for run in issued_runs(decisions):
        first, last = run[0]['load'], run[-1]['load']
        segments.append({
            'first_load': first,
            'last_load': last,
            'load_count': len(run),
            'endpoint_checks': [
                {'load': first,
                 'evidence': [endpoint_entry(left, first, rise_limit, fall_limit),
                              endpoint_entry(right, first, rise_limit, fall_limit)]},
                {'load': last,
                 'evidence': [endpoint_entry(left, last, rise_limit, fall_limit),
                              endpoint_entry(right, last, rise_limit, fall_limit)]}],
        })
    return {'envelope_low': envelope_low, 'envelope_high': envelope_high,
            'envelope_usable': usable, 'segments': segments}


def evidence_header(verified, grid, label):
    return {'side': label, 'original_id': verified.raw_id, 'trace_id': verified.trace_id,
            'version': verified.version, 'points': len(grid.points),
            'low_load': grid.low_load, 'high_load': grid.high_load}


def build(left_verified, right_verified, ordinal, loads, span_limit, rise_limit, fall_limit):
    if (left_verified.record.fixture, left_verified.record.interval_ms) != \
            (right_verified.record.fixture, right_verified.record.interval_ms):
        raise Rejection('incompatible', '代用单要求两次复测同属一台架且停稳时间一致')
    validate_controls(span_limit, rise_limit, fall_limit, loads)
    left = Grid(left_verified.record, ordinal, 'left')
    right = Grid(right_verified.record, ordinal, 'right')
    decisions = []
    for load in loads:
        left_block = check_grid(left, left.locate(load), load, span_limit, rise_limit, fall_limit)
        right_block = check_grid(right, right.locate(load), load, span_limit, rise_limit, fall_limit)
        reasons = sorted(set(left_block['reasons'] + right_block['reasons']))
        issued = not reasons and left_block['covered'] and right_block['covered']
        decisions.append({
            'load': load,
            'status': 'issued' if issued else 'pending',
            'reasons': reasons,
            'rise': (left_block['rise'] if issued else None),
            'fall': (left_block['fall'] if issued else None),
            'evidence': [left_block, right_block],
        })
    coverage = build_segments(left, right, decisions, rise_limit, fall_limit)
    return {
        'sheet': 'temporary_substitute',
        'rounding': 'half_up_away_from_zero',
        'fixture': left_verified.record.fixture,
        'interval_ms': left_verified.record.interval_ms,
        'ordinal': ordinal,
        'controls': {'span_limit': span_limit, 'rise_limit': rise_limit,
                     'fall_limit': fall_limit, 'limit_inclusive': True},
        'originals': [evidence_header(left_verified, left, 'left'),
                      evidence_header(right_verified, right, 'right')],
        'coverage': coverage,
        'orders': decisions,
        'issued_count': sum(1 for item in decisions if item['status'] == 'issued'),
        'pending_count': sum(1 for item in decisions if item['status'] == 'pending'),
    }
