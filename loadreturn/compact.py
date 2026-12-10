from struct import Struct
from .fault import Rejection
from .limits import MIN_READING, MAX_READING
from .model import Point
from .plain import TRIPLE

LOAD = Struct('>H')
CHANGE = Struct('>b')
READING = Struct('>h')
ESCAPE = -128


def step(value, previous):
    delta = value - previous
    if -127 <= delta <= 127:
        return CHANGE.pack(delta)
    return CHANGE.pack(ESCAPE) + READING.pack(value)


def encode(points):
    previous = points[0]
    output = bytearray(TRIPLE.pack(previous.load, previous.rise, previous.fall))
    for point in points[1:]:
        output.extend(LOAD.pack(point.load))
        output.extend(step(point.rise, previous.rise))
        output.extend(step(point.fall, previous.fall))
        previous = point
    return bytes(output)


def read_change(cursor, previous):
    start = cursor.offset
    change, = cursor.read(CHANGE)
    if change == ESCAPE:
        value, = cursor.read(READING)
        if -127 <= value - previous <= 127:
            raise Rejection('noncanonical', '此读数应使用短差值表示', start)
        return value
    value = previous + change
    if not MIN_READING <= value <= MAX_READING:
        raise Rejection('reading_overflow', '还原读数超出有符号 16 位范围', start)
    return value


def decode(cursor, count):
    points = [Point(*cursor.read(TRIPLE))]
    for _ in range(1, count):
        previous = points[-1]
        load, = cursor.read(LOAD)
        points.append(Point(load, read_change(cursor, previous.rise), read_change(cursor, previous.fall)))
    return tuple(points)
