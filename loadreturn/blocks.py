from struct import Struct
from .fault import Rejection
from .limits import MAX_ROWS_PER_CYCLE, MAX_ROWS
from .model import Cycle
from .rules import points

CYCLE = Struct('>IHI')


def write(cycles, representation):
    output = bytearray()
    for cycle in cycles:
        block = representation.encode(cycle.points)
        output.extend(CYCLE.pack(cycle.ordinal, len(cycle.points), len(block)))
        output.extend(block)
    return bytes(output)


def read(stream, count, representation):
    cycles = []
    previous = 0
    total = 0
    for _ in range(count):
        start = stream.offset
        ordinal, size, length = stream.read(CYCLE)
        if ordinal <= previous:
            raise Rejection('cycle_order', '周期号必须严格上升', start)
        if not 2 <= size <= MAX_ROWS_PER_CYCLE or total + size > MAX_ROWS:
            raise Rejection('point_count', '档位数超出边界', start + 4)
        part = stream.part(length)
        first_row = part.offset
        decoded = representation.decode(part, size)
        part.finish()
        try:
            points(decoded)
        except Rejection as error:
            raise Rejection(error.code, str(error), first_row) from error
        cycles.append(Cycle(ordinal, decoded))
        previous, total = ordinal, total + size
    stream.finish()
    return tuple(cycles)
