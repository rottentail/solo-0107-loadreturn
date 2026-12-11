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


def selected(record, ordinals):
    """按给定周期号集合取出完整周期，保留原周期号与原排列顺序。

    与闭区间截谱不同，抽检续单的待检队列可以跨过未排检或已沿用的周期；这里只
    组装被点名的完整周期，不要求周期号连续，但每个点名周期都必须真实存在。
    """
    if not ordinals:
        raise Rejection('empty_selection', '至少选择一个周期')
    wanted = set(ordinals)
    integer(len(wanted), 1, MAX_CYCLES, '选段周期数')
    chosen = tuple(cycle for cycle in record.cycles if cycle.ordinal in wanted)
    if len(chosen) != len(wanted):
        raise Rejection('missing_cycle', '待检队列含原件中不存在的周期，无法截谱')
    return chosen
