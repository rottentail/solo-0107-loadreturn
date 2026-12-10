from struct import Struct
from zlib import crc32
from .cursor import Cursor
from .fault import Rejection
from .limits import MAX_STREAM, MAX_CYCLES
from .rules import metadata

HEADER = Struct('>4sB8sHHI')
TRAILER = Struct('>I')
MAGIC = b'LRQF'


def wrap(version, fixture, interval, count, payload):
    header = HEADER.pack(MAGIC, version, fixture.encode('ascii'), interval, count, len(payload))
    content = header + payload
    return content + TRAILER.pack(crc32(content))


def open_envelope(raw):
    if len(raw) > MAX_STREAM:
        raise Rejection('stream_limit', '原件超过 320 KiB', status=413)
    cursor = Cursor(raw)
    magic, version, name, interval, count, size = cursor.read(HEADER)
    if magic != MAGIC:
        raise Rejection('magic', '不是载回谱原件', 0)
    if version not in (1, 2):
        raise Rejection('version', '无法识别谱代', 4)
    try:
        fixture = name.rstrip(b'\0').decode('ascii')
    except UnicodeDecodeError as error:
        raise Rejection('fixture', '台架代号不是 ASCII', 5 + error.start) from error
    metadata(fixture, interval)
    if not 1 <= count <= MAX_CYCLES:
        raise Rejection('cycle_count', '周期数超出边界', 15)
    payload = cursor.part(size)
    end = cursor.offset
    checksum, = cursor.read(TRAILER)
    cursor.finish()
    if crc32(memoryview(raw)[:end]) != checksum:
        raise Rejection('checksum', '整谱校验值不符', end)
    return version, fixture, interval, count, payload
