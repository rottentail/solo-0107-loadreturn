from .cycles import one
from .fault import Rejection


def compare(left, right, ordinal):
    if (left.fixture, left.interval_ms) != (right.fixture, right.interval_ms):
        raise Rejection('incompatible', '对读要求同一台架及停稳条件')
    a = one(left, ordinal)
    b = one(right, ordinal)
    right_loads = {point.load: point for point in b.points}
    rows = []
    for point in a.points:
        other = right_loads.get(point.load)
        if other is not None:
            rows.append({'load': point.load, 'rise_delta': other.rise - point.rise,
                         'fall_delta': other.fall - point.fall})
    return {'ordinal': ordinal, 'common_count': len(rows), 'left_count': len(a.points),
            'right_count': len(b.points), 'common': rows}
