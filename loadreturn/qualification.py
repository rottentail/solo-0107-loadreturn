from .rules import integer
from .statistics import cycle_metrics


def qualify(record, gap_limit, zero_limit):
    integer(gap_limit, 0, 65535, '回差上限')
    integer(zero_limit, 0, 65535, '回零差上限')
    results = []
    for cycle in record.cycles:
        result = cycle_metrics(cycle)
        flags = []
        if result['peak_gap'] > gap_limit:
            flags.append('gap')
        if abs(result['zero_delta']) > zero_limit:
            flags.append('zero')
        results.append({**result, 'flags': flags})
    return {'accepted': all(not result['flags'] for result in results), 'cycles': results}
