from . import codec, forms, overlay, qualification, receipts, substitute, transform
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


def issue_substitute(vault, data):
    fields = forms.fields(data, 'left', 'right', 'ordinal', 'loads',
                          'span_limit', 'rise_limit', 'fall_limit')
    left_raw, right_raw, ordinal, loads, span_limit, rise_limit, fall_limit = fields
    memo = {}

    def once(raw):
        # 同一张单内同一原件只做一次全件解码，后续严格复读缓存结果。
        if raw not in memo:
            memo[raw] = codec.decode(forms.blob(raw))
        return memo[raw]

    return substitute.build(once(left_raw), once(right_raw), ordinal, loads,
                            span_limit, rise_limit, fall_limit)


OPERATIONS = {'mint': mint, 'inspect': inspect, 'read': read_cycle, 'compare': compare,
              'trim': trim, 'transcode': transcode, 'qualify': qualify, 'stamp': stamp,
              'recall': recall, 'catalog': catalog, 'substitute': issue_substitute}
