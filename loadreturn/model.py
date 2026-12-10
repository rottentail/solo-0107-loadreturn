from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Point:
    load: int
    rise: int
    fall: int


@dataclass(frozen=True, slots=True)
class Cycle:
    ordinal: int
    points: tuple[Point, ...]


@dataclass(frozen=True, slots=True)
class Record:
    fixture: str
    interval_ms: int
    cycles: tuple[Cycle, ...]


@dataclass(frozen=True, slots=True)
class Verified:
    record: Record
    version: int
    raw: bytes
    raw_id: str
    trace_id: str
