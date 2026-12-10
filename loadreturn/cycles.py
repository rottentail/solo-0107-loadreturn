from .fault import Rejection
from .limits import MAX_CYCLES
from .rules import integer


def one(record, ordinal):
    integer(ordinal, 1, 2**32 - 1, '周期号')
    for cycle in record.cycles:
        if cycle.ordinal == ordinal:
            return cycle
    raise Rejection('unknown_cycle', '原件中没有该周期')


def contiguous(record, first, last):
    integer(first, 1, 2**32 - 1, '起始周期')
    integer(last, first, min(first + MAX_CYCLES - 1, 2**32 - 1), '末周期')
    selected = tuple(cycle for cycle in record.cycles if first <= cycle.ordinal <= last)
    if len(selected) != last - first + 1:
        raise Rejection('missing_cycle', '范围内有缺失周期，无法截谱')
    return selected
