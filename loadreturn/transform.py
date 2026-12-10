from dataclasses import replace
from .codec import decode, encode
from .cycles import contiguous


def trim(source, first, last, version):
    part = replace(source.record, cycles=contiguous(source.record, first, last))
    return decode(encode(part, version))


def transcode(source, version):
    return decode(encode(source.record, version))
