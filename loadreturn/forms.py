import base64
import binascii
from .fault import Rejection
from .limits import MAX_CYCLES, MAX_ROWS_PER_CYCLE, MAX_ROWS, MAX_STREAM
from .model import Cycle, Point, Record
from .rules import integer


def fields(value, *names):
    if not isinstance(value, dict) or set(value) != set(names):
        raise Rejection('fields', '请求须提供字段 ' + '、'.join(names), status=400)
    return tuple(value[name] for name in names)


def blob(text):
    if not isinstance(text, str):
        raise Rejection('base64', '原件字段须为 Base64 文本', status=400)
    if len(text) > ((MAX_STREAM + 2) // 3) * 4:
        raise Rejection('stream_limit', '原件超过 320 KiB', status=413)
    try:
        return base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as error:
        raise Rejection('base64', '原件 Base64 格式错误', status=400) from error


def source(document):
    fixture, interval, cycles = fields(document, 'fixture', 'interval_ms', 'cycles')
    if not isinstance(cycles, list):
        raise Rejection('shape', '周期须为数组')
    integer(len(cycles), 1, MAX_CYCLES, '周期数')
    result = []
    total = 0
    for item in cycles:
        ordinal, rows = fields(item, 'ordinal', 'rows')
        if not isinstance(rows, list):
            raise Rejection('shape', '档位须为数组')
        integer(len(rows), 2, MAX_ROWS_PER_CYCLE, '周期档位数')
        total += len(rows)
        integer(total, 1, MAX_ROWS, '整谱档位总数')
        points = []
        for row in rows:
            if not isinstance(row, list) or len(row) != 3:
                raise Rejection('shape', '每档须有载荷、加载和卸载三列')
            points.append(Point(*row))
        result.append(Cycle(ordinal, tuple(points)))
    return Record(fixture, interval, tuple(result))
