import base64
import json
from . import codec, forms, overlay, order as order_flow, qualification, receipts, transform
from .cycles import one
from .fault import Rejection


def mint(vault, data):
    source, version = forms.fields(data, 'source', 'version')
    return receipts.artifact(codec.decode(codec.encode(forms.source(source), version)))


def upload(value):
    return codec.decode(forms.blob(value))


def inspect(vault, data):
    raw, = forms.fields(data, 'content')
    return receipts.inspection(upload(raw))


def read_cycle(vault, data):
    raw, ordinal = forms.fields(data, 'content', 'ordinal')
    verified = upload(raw)
    cycle = one(verified.record, ordinal)
    return {**receipts.identity(verified), 'ordinal': cycle.ordinal,
            'points': [[point.load, point.rise, point.fall] for point in cycle.points]}


def compare(vault, data):
    left, right, ordinal = forms.fields(data, 'left', 'right', 'ordinal')
    a, b = upload(left), upload(right)
    return {**overlay.compare(a.record, b.record, ordinal), 'left_id': a.raw_id, 'right_id': b.raw_id}


def trim(vault, data):
    raw, first, last, version = forms.fields(data, 'content', 'first', 'last', 'version')
    return receipts.artifact(transform.trim(upload(raw), first, last, version))


def transcode(vault, data):
    raw, version = forms.fields(data, 'content', 'version')
    return receipts.artifact(transform.transcode(upload(raw), version))


def qualify(vault, data):
    raw, gap_limit, zero_limit = forms.fields(data, 'content', 'gap_limit', 'zero_limit')
    verified = upload(raw)
    return {**receipts.identity(verified), **qualification.qualify(verified.record, gap_limit, zero_limit)}


def stamp(vault, data):
    raw, = forms.fields(data, 'content')
    verified = upload(raw)
    return {**receipts.inspection(verified), 'registered': vault.stamp(verified)}


def recall(vault, data):
    key, = forms.fields(data, 'original_id')
    return receipts.artifact(vault.recall(key))


def catalog(vault, data):
    forms.fields(data)
    results = []
    for key in vault.index():
        try:
            original = vault.recall(key)
        except Rejection as error:
            results.append({'original_id': key, 'state': 'unavailable', 'reason': error.code})
        else:
            results.append({**receipts.identity(original), 'fixture': original.record.fixture, 'state': 'available'})
    return {'originals': results}


def _pick(data, *names):
    if not isinstance(data, dict):
        raise Rejection('fields', '请求须为 UTF-8 JSON 对象', status=400)
    for name in names:
        if name in data:
            return data[name]
    raise Rejection('fields', '请求须提供字段 ' + '、'.join(names), status=400)


def issue_order(vault, data):
    """用日间基谱与复测谱出一张只替换指定周期的更改单。"""
    base_text = _pick(data, 'base', 'content', 'base_content', 'daytime', 'left')
    repeat_text = _pick(data, 'remeasure', 'repeat', 'remeasure_content',
                        'replacement', 'right', 'patched')
    ordinal = _pick(data, 'ordinal', 'cycle', 'target', 'target_ordinal')
    base = upload(base_text)
    remeasure = upload(repeat_text)
    order, raw = order_flow.issue_order(base, remeasure, ordinal)
    document = json.loads(raw.decode('utf-8'))
    return {
        'ok': True,
        'order': document,
        'order_text': raw.decode('utf-8'),
        'order_b64': base64.b64encode(raw).decode('ascii'),
        'order_id': order.seal,
        'kind': order_flow.ORDER_KIND,
        'format': order_flow.ORDER_FORMAT,
        'order_bytes': len(raw),
        'size_limit': order_flow.ORDER_LIMIT,
        'within_limit': len(raw) <= order_flow.ORDER_LIMIT,
        'fixture': order.fixture,
        'interval_ms': order.interval_ms,
        'base_trace_id': order.base_trace_id,
        'replacements': [{'ordinal': cycle.ordinal, 'points': len(cycle.points)}
                         for cycle in order.replacements],
    }


def apply_order(vault, data):
    """接收方核对更改单身份与替换记录后，把单应用到自己的基谱并复读成品。"""
    base_text = _pick(data, 'base', 'content', 'base_content', 'original', 'left')
    base_raw = forms.blob(base_text)
    if data.get('order_b64') is not None:
        order_value = forms.blob(data['order_b64'])
    elif data.get('order_text') is not None:
        order_value = data['order_text']
    elif data.get('order_content') is not None:
        order_value = data['order_content']
    elif 'order' in data:
        order_value = data['order']
    elif data.get('order_file') is not None:
        order_value = data['order_file']
    elif data.get('change') is not None:
        order_value = data['change']
    elif data.get('patch') is not None:
        order_value = data['patch']
    else:
        raise Rejection('fields', '请求须提供 order 更改单（单据对象、文本或 order_b64）', status=400)
    version = data.get('version')
    outcome = order_flow.apply_order(order_value, base_raw, version)
    result = receipts.artifact(outcome.verified)
    result.update({
        'applied': True,
        'order_id': outcome.order.seal,
        'base_trace_id': outcome.base_trace_id,
        'replaced': list(outcome.replaced),
        'order_replacements': [{'ordinal': cycle.ordinal, 'points': len(cycle.points)}
                               for cycle in outcome.order.replacements],
    })
    return result


def change_order(vault, data):
    """单一入口 ``change_order``：带 action=issue|apply 分派；缺省时按字段形态分派。"""
    if not isinstance(data, dict):
        raise Rejection('fields', '请求须为 UTF-8 JSON 对象', status=400)
    action = data.get('action')
    if action == 'issue':
        return issue_order(vault, data)
    if action == 'apply':
        return apply_order(vault, data)
    if action is not None:
        raise Rejection('fields', 'change_order 的 action 只支持 issue 或 apply', status=400)
    has_remeasure = any(key in data for key in
                        ('remeasure', 'repeat', 'remeasure_content', 'replacement', 'patched', 'right'))
    has_order = any(key in data for key in
                    ('order', 'order_b64', 'order_text', 'order_content', 'order_file', 'change', 'patch'))
    if has_order and not has_remeasure:
        return apply_order(vault, data)
    if has_remeasure or 'ordinal' in data:
        return issue_order(vault, data)
    raise Rejection('fields',
                    'change_order 请求须带 action=issue|apply，或提供出单字段（base、remeasure、ordinal）/应用字段（order、base）',
                    status=400)


OPERATIONS = {'mint': mint, 'inspect': inspect, 'read': read_cycle, 'compare': compare,
              'trim': trim, 'transcode': transcode, 'qualify': qualify, 'stamp': stamp,
              'recall': recall, 'catalog': catalog,
              'issue_order': issue_order, 'apply_order': apply_order,
              'order_issue': issue_order, 'order_apply': apply_order,
              'change_issue': issue_order, 'change_apply': apply_order,
              'issue_change_order': issue_order, 'apply_change_order': apply_order,
              'change_order': change_order, 'cycle_order': change_order}
