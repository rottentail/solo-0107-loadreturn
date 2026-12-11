"""Content-addressed original vault backed by SQLite.

The previous layout stored one file per original under ``<home>/impressions``,
named by the SHA-256 of the exact bytes.  That directory is now an import
source only: ``loadreturn.migrate`` copies every valid file into a single
SQLite database, and registration, recall and catalog all go through the
database.  Bytes are stored verbatim, so an original keeps the same identity
and is recalled byte for byte before and after the move.
"""
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from .codec import decode
from .fault import Rejection
from .limits import MAX_VIEW

KEY = re.compile(r'[0-9a-f]{64}\Z', re.ASCII)

SCHEMA = """
CREATE TABLE IF NOT EXISTS originals (
    raw_id       TEXT PRIMARY KEY,
    trace_id     TEXT NOT NULL,
    version      INTEGER NOT NULL,
    fixture      TEXT NOT NULL,
    interval_ms  INTEGER NOT NULL,
    byte_length  INTEGER NOT NULL,
    content      BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS migration_runs (
    run_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    source       TEXT NOT NULL,
    database     TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL,
    scanned      INTEGER NOT NULL DEFAULT 0,
    migrated     INTEGER NOT NULL DEFAULT 0,
    present      INTEGER NOT NULL DEFAULT 0,
    bad          INTEGER NOT NULL DEFAULT 0,
    ignored      INTEGER NOT NULL DEFAULT 0,
    detail       TEXT
);

CREATE TABLE IF NOT EXISTS legacy_items (
    name          TEXT PRIMARY KEY,
    outcome       TEXT NOT NULL,
    reason        TEXT,
    detail        TEXT,
    byte_offset   INTEGER,
    original_id   TEXT,
    observed_id   TEXT,
    byte_length   INTEGER,
    version       INTEGER,
    fixture       TEXT,
    first_run_id  INTEGER NOT NULL,
    last_run_id   INTEGER NOT NULL,
    first_seen_at TEXT NOT NULL,
    checked_at    TEXT NOT NULL,
    attempts      INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS legacy_items_outcome
    ON legacy_items(outcome, name);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


class Vault:
    """Publish, recall and catalogue originals in one SQLite database.

    ``home`` keeps its previous meaning, the workstation directory.  Its
    ``impressions`` child is read only by the migration command.  ``database``
    defaults to ``<home>/vault.sqlite3`` and may name any local path, so a
    workstation can be restarted against the migrated database alone.
    """

    def __init__(self, home, database=None):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.legacy_directory = self.home / 'impressions'
        self.database = Path(database) if database is not None else self.home / 'vault.sqlite3'
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        try:
            connection = sqlite3.connect(self.database, timeout=15.0, isolation_level=None)
        except sqlite3.Error as error:
            raise Rejection('storage', '留证库暂不可用', status=500) from error
        try:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA busy_timeout = 15000')
            yield connection
        except sqlite3.Error as error:
            raise Rejection('storage', '留证库暂不可用', status=500) from error
        finally:
            connection.close()

    @contextmanager
    def _write(self):
        with self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            try:
                yield connection
            except BaseException:
                try:
                    connection.execute('ROLLBACK')
                except sqlite3.Error:
                    pass
                raise
            else:
                connection.execute('COMMIT')

    def _initialize(self):
        with self._connect() as connection:
            connection.execute('PRAGMA journal_mode = WAL')
            connection.execute('PRAGMA synchronous = FULL')
            connection.executescript(SCHEMA)

    @staticmethod
    def canonical_key(key):
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise Rejection('identity', '原件指纹应为 64 位小写十六进制', status=400)
        return key

    _path = canonical_key  # kept for callers that only need name validation

    @staticmethod
    def _insert(connection, verified):
        cursor = connection.execute(
            'INSERT OR IGNORE INTO originals'
            ' (raw_id, trace_id, version, fixture, interval_ms, byte_length, content)'
            ' VALUES (?, ?, ?, ?, ?, ?, ?)',
            (verified.raw_id, verified.trace_id, verified.version, verified.record.fixture,
             verified.record.interval_ms, len(verified.raw), verified.raw))
        return cursor.rowcount == 1

    def adopt(self, verified):
        """Store an already verified original without re-reading its bytes."""
        with self._write() as connection:
            return self._insert(connection, verified)

    def stamp(self, verified):
        if self.adopt(verified):
            return True
        self.recall(verified.raw_id)
        return False

    def stored_raw(self, key):
        key = self.canonical_key(key)
        with self._connect() as connection:
            row = connection.execute(
                'SELECT content FROM originals WHERE raw_id = ?', (key,)).fetchone()
        return None if row is None else bytes(row['content'])

    def recall(self, key):
        key = self.canonical_key(key)
        raw = self.stored_raw(key)
        if raw is None:
            raise Rejection('missing_original', '留证中没有该原件', status=404)
        try:
            original = decode(raw)
            if original.raw_id != key:
                raise Rejection('digest_mismatch', '留证名称与原件指纹不同')
        except Rejection as error:
            raise Rejection('invalid_original', '留证字节已损坏，暂不可取回', status=409) from error
        return original

    def index(self):
        with self._connect() as connection:
            rows = connection.execute(
                'SELECT raw_id FROM originals ORDER BY raw_id LIMIT ?', (MAX_VIEW,)).fetchall()
        return [row['raw_id'] for row in rows]

    def original_count(self):
        with self._connect() as connection:
            return connection.execute('SELECT count(*) FROM originals').fetchone()[0]

    # --- migration bookkeeping -------------------------------------------------

    def begin_migration(self, source):
        started = now()
        with self._write() as connection:
            connection.execute(
                "UPDATE migration_runs SET status = 'interrupted', finished_at = ?"
                " WHERE status = 'running'", (started,))
            cursor = connection.execute(
                'INSERT INTO migration_runs (source, database, started_at, status)'
                ' VALUES (?, ?, ?, ?)', (str(source), str(self.database), started, 'running'))
            return cursor.lastrowid

    def finish_migration(self, run_id, status, detail=None):
        with self._write() as connection:
            connection.execute(
                'UPDATE migration_runs SET status = ?, finished_at = ?, detail = ?'
                ' WHERE run_id = ?', (status, now(), detail, run_id))

    def record_item(self, run_id, fields, verified=None, scanned=1):
        """Record one imported source file in a single transaction.

        The original bytes (when verified), the per-file disposition, and the
        run counters commit together or not at all.  A hard stop therefore
        leaves either a fully recorded item or none, and replaying the same
        source cannot produce a second row for that file name.
        """
        seen = now()
        with self._write() as connection:
            inserted = self._insert(connection, verified) if verified is not None else False
            outcome = fields.get('outcome')
            if outcome == 'migrated' and not inserted:
                outcome = 'present'
            fields = {**fields, 'outcome': outcome}
            connection.execute(
                'INSERT INTO legacy_items'
                ' (name, outcome, reason, detail, byte_offset, original_id, observed_id,'
                '  byte_length, version, fixture, first_run_id, last_run_id,'
                '  first_seen_at, checked_at, attempts)'
                ' VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)'
                ' ON CONFLICT(name) DO UPDATE SET'
                '  outcome = excluded.outcome, reason = excluded.reason,'
                '  detail = excluded.detail, byte_offset = excluded.byte_offset,'
                '  original_id = excluded.original_id, observed_id = excluded.observed_id,'
                '  byte_length = excluded.byte_length, version = excluded.version,'
                '  fixture = excluded.fixture, last_run_id = excluded.last_run_id,'
                '  checked_at = excluded.checked_at, attempts = legacy_items.attempts + 1',
                (fields.get('name'), outcome, fields.get('reason'), fields.get('detail'),
                 fields.get('offset'), fields.get('original_id'), fields.get('observed_id'),
                 fields.get('bytes'), fields.get('version'), fields.get('fixture'),
                 run_id, run_id, seen, seen))
            connection.execute(
                'UPDATE migration_runs SET scanned = scanned + ?, migrated = migrated + ?,'
                ' present = present + ?, bad = bad + ?, ignored = ignored + ?'
                ' WHERE run_id = ?',
                (scanned, outcome == 'migrated', outcome == 'present', outcome == 'bad',
                 outcome == 'ignored', run_id))
        return outcome

    @staticmethod
    def _item(row):
        return {'name': row['name'], 'outcome': row['outcome'], 'reason': row['reason'],
                'detail': row['detail'], 'offset': row['byte_offset'],
                'original_id': row['original_id'], 'observed_id': row['observed_id'],
                'bytes': row['byte_length'], 'version': row['version'],
                'fixture': row['fixture'], 'first_run_id': row['first_run_id'],
                'last_run_id': row['last_run_id'], 'attempts': row['attempts'],
                'checked_at': row['checked_at']}

    def migration_report(self, runs=10):
        with self._connect() as connection:
            run_rows = connection.execute(
                'SELECT * FROM migration_runs ORDER BY run_id DESC LIMIT ?', (runs,)).fetchall()
            item_rows = connection.execute(
                'SELECT * FROM legacy_items ORDER BY name').fetchall()
            originals = connection.execute('SELECT count(*) FROM originals').fetchone()[0]
        items = [self._item(row) for row in item_rows]
        counts = {'originals': originals, 'items': len(items),
                  'migrated': sum(item['outcome'] == 'migrated' for item in items),
                  'present': sum(item['outcome'] == 'present' for item in items),
                  'bad': sum(item['outcome'] == 'bad' for item in items),
                  'ignored': sum(item['outcome'] == 'ignored' for item in items)}
        bad = [item for item in items if item['outcome'] == 'bad']
        reasons = {}
        for item in bad:
            reasons[item['reason']] = reasons.get(item['reason'], 0) + 1
        return {'database': str(self.database),
                'runs': [dict(row) for row in run_rows],
                'counts': counts, 'bad_reasons': reasons, 'items': items,
                'bad': bad,
                'ignored': [item for item in items if item['outcome'] == 'ignored']}

    def close(self):
        try:
            with self._connect() as connection:
                connection.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        except Rejection:
            pass
