import base64
from .statistics import describe


def identity(verified):
    return {'original_id': verified.raw_id, 'trace_id': verified.trace_id,
            'version': verified.version, 'bytes': len(verified.raw)}


def inspection(verified):
    return {**identity(verified), **describe(verified.record)}


def artifact(verified):
    return {**inspection(verified), 'content': base64.b64encode(verified.raw).decode('ascii')}
