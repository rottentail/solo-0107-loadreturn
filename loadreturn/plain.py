from struct import Struct
from .model import Point

TRIPLE = Struct('>Hhh')


def encode(points):
    return b''.join(TRIPLE.pack(point.load, point.rise, point.fall) for point in points)


def decode(cursor, count):
    return tuple(Point(*cursor.read(TRIPLE)) for _ in range(count))
