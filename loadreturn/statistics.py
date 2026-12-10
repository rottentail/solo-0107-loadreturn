def cycle_metrics(cycle):
    zero = cycle.points[0]
    peak = max(cycle.points, key=lambda point: abs(point.fall - point.rise))
    return {'ordinal': cycle.ordinal, 'points': len(cycle.points),
            'max_load': cycle.points[-1].load, 'peak_gap': abs(peak.fall - peak.rise),
            'peak_load': peak.load, 'zero_delta': zero.fall - zero.rise}


def describe(record):
    return {'fixture': record.fixture, 'interval_ms': record.interval_ms,
            'cycles': [cycle_metrics(cycle) for cycle in record.cycles]}
