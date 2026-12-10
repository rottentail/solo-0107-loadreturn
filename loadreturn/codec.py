from hashlib import sha256
from . import blocks, compact, envelope, plain, rules
from .model import Record, Verified

REPRESENTATIONS = {1: plain, 2: compact}


def _encode(record, version):
    return envelope.wrap(version, record.fixture, record.interval_ms, len(record.cycles),
                         blocks.write(record.cycles, REPRESENTATIONS[version]))


def encode(record, version):
    rules.integer(version, 1, 2, '谱代')
    rules.record(record)
    return _encode(record, version)


def decode(raw):
    version, fixture, interval, count, payload = envelope.open_envelope(raw)
    value = Record(fixture, interval, blocks.read(payload, count, REPRESENTATIONS[version]))
    canonical = raw if version == 1 else _encode(value, 1)
    return Verified(value, version, raw, sha256(raw).hexdigest(), sha256(canonical).hexdigest())
