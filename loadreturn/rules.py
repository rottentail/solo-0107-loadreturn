import re
from .fault import Rejection
from .limits import MAX_CYCLES, MAX_ROWS_PER_CYCLE, MAX_ROWS, MIN_READING, MAX_READING

FIXTURE = re.compile(r'[A-Z][A-Z0-9-]{0,7}\Z', re.ASCII)


def integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise Rejection('range', f'{label}须为 {low} 至 {high} 的整数')
    return value


def metadata(fixture, interval_ms):
    if not isinstance(fixture, str) or not FIXTURE.fullmatch(fixture):
        raise Rejection('fixture', '台架代号限 1 至 8 位大写字母、数字及短横线，并以字母起头')
    integer(interval_ms, 1, 60000, '停稳毫秒')


def points(values):
    integer(len(values), 2, MAX_ROWS_PER_CYCLE, '周期档位数')
    if values[0].load != 0:
        raise Rejection('zero_load', '每个周期从零载档起录')
    previous = -1
    for point in values:
        integer(point.load, 0, 65535, '载荷档')
        integer(point.rise, MIN_READING, MAX_READING, '加载读数')
        integer(point.fall, MIN_READING, MAX_READING, '卸载读数')
        if point.load <= previous:
            raise Rejection('load_order', '同周期载荷档必须严格上升')
        previous = point.load


def record(value):
    metadata(value.fixture, value.interval_ms)
    integer(len(value.cycles), 1, MAX_CYCLES, '周期数')
    previous = 0
    total = 0
    for cycle in value.cycles:
        integer(cycle.ordinal, 1, 2**32 - 1, '周期号')
        if cycle.ordinal <= previous:
            raise Rejection('cycle_order', '周期号必须严格上升')
        previous = cycle.ordinal
        total += len(cycle.points)
        integer(total, 1, MAX_ROWS, '整谱档位总数')
        points(cycle.points)
