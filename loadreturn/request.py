import json
from .fault import Rejection
from .limits import MAX_REQUEST


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise Rejection('json_duplicate', 'JSON 有重复字段', status=400)
        value[key] = item
    return value


def invalid_number(value):
    raise Rejection('json_number', 'JSON 数字须为有限值', status=400)


def body(headers, source):
    if headers.get_content_type() != 'application/json':
        raise Rejection('media_type', '请求类型须为 application/json', status=415)
    if headers.get_all('Transfer-Encoding'):
        raise Rejection('length', '工位只接收固定长度请求', status=400)
    lengths = headers.get_all('Content-Length', [])
    if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
        raise Rejection('length', '请求须声明唯一固定长度', status=400)
    if len(lengths[0]) > 12 or int(lengths[0]) > MAX_REQUEST:
        raise Rejection('request_limit', '请求正文超过 2 MiB', status=413)
    length = int(lengths[0])
    try:
        raw = source.read(length)
    except TimeoutError as error:
        raise Rejection('request_timeout', '接收请求超时', status=408) from error
    if len(raw) != length:
        raise Rejection('request_truncated', '请求正文不完整', status=400)
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=invalid_number)
    except (ValueError, RecursionError) as error:
        if isinstance(error, Rejection):
            raise
        raise Rejection('json', '请求正文不是可读的 UTF-8 JSON', status=400) from error
