from .rules import integer
from .statistics import cycle_metrics


def integer_limits(gap_limit, zero_limit):
    integer(gap_limit, 0, 65535, '回差上限')
    integer(zero_limit, 0, 65535, '回零差上限')


def cycle_verdict(cycle, gap_limit, zero_limit):
    result = cycle_metrics(cycle)
    flags = []
    if result['peak_gap'] > gap_limit:
        flags.append('gap')
    if abs(result['zero_delta']) > zero_limit:
        flags.append('zero')
    return {**result, 'flags': flags}


def qualify(record, gap_limit, zero_limit):
    integer_limits(gap_limit, zero_limit)
    results = [cycle_verdict(cycle, gap_limit, zero_limit) for cycle in record.cycles]
    return {'accepted': all(not result['flags'] for result in results), 'cycles': results}
