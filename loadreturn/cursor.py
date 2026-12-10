from .fault import Rejection


class Cursor:
    def __init__(self, data, origin=0):
        self.data = memoryview(data)
        self.origin = origin
        self.index = 0

    @property
    def offset(self):
        return self.origin + self.index

    def take(self, size):
        start = self.index
        stop = start + size
        if stop > len(self.data):
            raise Rejection('truncated', '字段未完整结束', self.offset)
        self.index = stop
        return self.data[start:stop]

    def read(self, layout):
        return layout.unpack(self.take(layout.size))

    def part(self, size):
        start = self.offset
        return Cursor(self.take(size), start)

    def finish(self):
        if self.index != len(self.data):
            raise Rejection('trailing', '记录末尾仍有未消费字节', self.offset)
