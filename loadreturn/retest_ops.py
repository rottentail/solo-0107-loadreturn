import base64
from . import codec, retest
from .forms import blob, fields


def _upload(value):
    return codec.decode(blob(value))


def _side(value):
    return {'original_id': value.raw_id, 'version': value.version,
            'fixture': value.record.fixture, 'interval_ms': value.record.interval_ms,
            'bytes': len(value.raw),
            'content': base64.b64encode(value.raw).decode('ascii')}


def retest_plan(work_orders, data):
    left_raw, right_raw, first, last, loads, rise_limit, fall_limit, min_run = fields(
        data, 'left', 'right', 'first', 'last', 'key_loads', 'rise_limit', 'fall_limit', 'min_run')
    left, right = _upload(left_raw), _upload(right_raw)
    plan = retest.plan(left.record, right.record, first, last, loads,
                       rise_limit, fall_limit, min_run)
    identity = retest.identity_inputs(left.raw_id, right.raw_id, first, last, loads,
                                      rise_limit, fall_limit, min_run)
    work_order_id = retest.identify(identity)
    plan, fresh = work_orders.register(work_order_id, identity, plan, left, right)
    return {'work_order_id': work_order_id, 'registered': fresh, 'identity': identity,
            'left': _side(left), 'right': _side(right), 'plan': plan}


def retest_recall(work_orders, data):
    key, = fields(data, 'work_order_id')
    record = work_orders.read(key)
    return {'work_order_id': record['work_order_id'], 'identity': record['identity'],
            'registered': False, 'left': _side(record['left']), 'right': _side(record['right']),
            'plan': record['plan']}
