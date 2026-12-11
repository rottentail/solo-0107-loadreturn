"""Import an existing file-based vault into the SQLite vault.

Every candidate file in ``<home>/impressions`` is classified on its own:

* ``migrated``  - decoded cleanly and its content hash equals the file name;
                  the bytes are now in the database.
* ``present``   - a clean file whose identical bytes were already in the
                  database (for example after an interrupted, replayed run).
* ``bad``       - the file name is a valid 64-digit lowercase hash but the
                  bytes did not decode, or decoded bytes hash differently
                  from the name.  ``reason`` and ``detail`` say which, and
                  ``observed_id`` carries the actual hash when one is known.
* ``ignored``   - the entry cannot be an original at all (wrong suffix, a
                  non-file, or a name that is not a 64-digit lowercase hash).

Bad and ignored entries are reported, never imported, and never remove the
source file.  The import is additive and idempotent: rerunning it against the
same directory only marks already-stored bytes as ``present`` and does not
duplicate originals.  Bytes are stored verbatim, so recall after the move
returns the exact same bytes as the old file.
"""
import argparse
import json
import os
import stat
import sys
import time
from hashlib import sha256
from pathlib import Path
from .codec import decode
from .fault import Rejection
from .limits import MAX_STREAM
from .vault import KEY, Vault


def classify(path):
    """Return ``(verified, fields)`` for one directory entry."""
    name = path.name
    if not name.endswith('.lrq'):
        return None, {'name': name, 'outcome': 'ignored', 'reason': 'name',
                      'detail': '文件名不以 .lrq 结尾'}
    stem = name[:-4]
    if not KEY.fullmatch(stem):
        return None, {'name': name, 'outcome': 'ignored', 'reason': 'name',
                      'detail': '文件名不是 64 位小写十六进制原件指纹'}
    try:
        entry = path.stat(follow_symlinks=False)
    except OSError as error:
        return None, {'name': name, 'outcome': 'ignored', 'reason': 'entry',
                      'detail': f'无法读取目录项：{error.strerror}'}
    if not stat.S_ISREG(entry.st_mode):
        return None, {'name': name, 'outcome': 'ignored', 'reason': 'entry',
                      'detail': '不是普通文件'}
    if entry.st_size > MAX_STREAM:
        return None, {'name': name, 'outcome': 'bad', 'reason': 'stream_limit',
                      'detail': '文件超过 320 KiB', 'original_id': stem,
                      'bytes': entry.st_size}
    try:
        with path.open('rb') as source:
            raw = source.read(MAX_STREAM + 1)
    except OSError as error:
        return None, {'name': name, 'outcome': 'bad', 'reason': 'unreadable',
                      'detail': f'无法读取文件：{error.strerror}', 'original_id': stem}
    observed = sha256(raw).hexdigest()
    common = {'name': name, 'original_id': stem, 'observed_id': observed,
              'bytes': len(raw)}
    if len(raw) > MAX_STREAM:
        return None, {**common, 'outcome': 'bad', 'reason': 'stream_limit',
                      'detail': '文件超过 320 KiB'}
    try:
        verified = decode(raw)
    except Rejection as error:
        return None, {**common, 'outcome': 'bad', 'reason': error.code,
                      'detail': str(error), 'offset': error.offset}
    if verified.raw_id != stem:
        return None, {**common, 'outcome': 'bad', 'reason': 'digest_mismatch',
                      'detail': '文件名与原件指纹不同', 'version': verified.version,
                      'fixture': verified.record.fixture}
    return verified, {**common, 'outcome': 'migrated', 'version': verified.version,
                      'fixture': verified.record.fixture,
                      'bytes': len(verified.raw)}


def candidates(directory):
    if not directory.is_dir():
        return []
    with os.scandir(directory) as entries:
        return sorted(Path(directory) / entry.name for entry in entries)


def verify_database(vault):
    """Re-read every database row and confirm the hash still matches its key."""
    problems = []
    with vault._connect() as connection:
        rows = connection.execute(
            'SELECT raw_id, byte_length, content FROM originals ORDER BY raw_id').fetchall()
    for row in rows:
        raw = bytes(row['content'])
        if len(raw) != row['byte_length']:
            problems.append({'original_id': row['raw_id'], 'reason': 'length',
                             'detail': f"库内长度 {len(raw)} 与登记 {row['byte_length']} 不同"})
            continue
        if sha256(raw).hexdigest() != row['raw_id']:
            problems.append({'original_id': row['raw_id'], 'reason': 'digest_mismatch',
                             'detail': '库内字节与原件指纹不同'})
            continue
        try:
            decode(raw)
        except Rejection as error:
            problems.append({'original_id': row['raw_id'], 'reason': error.code,
                             'detail': str(error)})
    return {'checked': len(rows), 'problems': problems}


def migrate(vault, source=None, log=None):
    directory = Path(source) if source is not None else vault.legacy_directory
    run_id = vault.begin_migration(directory)
    started = time.monotonic()
    counts = {'scanned': 0, 'migrated': 0, 'present': 0, 'bad': 0, 'ignored': 0}
    seen = set()
    try:
        for path in candidates(directory):
            verified, fields = classify(path)
            outcome = vault.record_item(run_id, fields, verified)
            counts[outcome] += 1
            if log is not None:
                log({'run_id': run_id, 'name': fields['name'], 'outcome': outcome,
                     'reason': fields.get('reason')})
            delay = os.environ.get('LOADRETURN_MIGRATE_DELAY_MS')
            if delay:
                time.sleep(int(delay) / 1000)
    except BaseException as error:
        vault.finish_migration(run_id, 'interrupted', f'{type(error).__name__}: {error}')
        raise
    check = verify_database(vault)
    status = 'complete' if not check['problems'] else 'attention'
    vault.finish_migration(
        run_id, status,
        f'duration_ms={int((time.monotonic() - started) * 1000)}; '
        f'ignored={counts["ignored"]}')
    report = vault.migration_report()
    report.update({'run_id': run_id, 'status': status, 'elapsed_seconds':
                   round(time.monotonic() - started, 3), 'verification': check})
    return report


def main():
    parser = argparse.ArgumentParser(description='把文件留证目录导入 SQLite 留证库')
    parser.add_argument('--home', type=Path, default=Path('.loadreturn'))
    parser.add_argument('--source', type=Path, default=None,
                        help='旧留证目录，默认为 <home>/impressions')
    parser.add_argument('--database', type=Path, default=None,
                        help='目标 SQLite 文件，默认为 <home>/vault.sqlite3')
    parser.add_argument('--report', action='store_true', help='输出迁移清单')
    parser.add_argument('--check', action='store_true', help='只复核库内原件，不导入')
    args = parser.parse_args()
    vault = Vault(args.home, args.database)
    try:
        if args.check:
            result = verify_database(vault)
            result.update({'originals': vault.original_count()})
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if not result['problems'] else 1
        report = migrate(vault, args.source)
        if args.report:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            summary = {key: report[key] for key in
                       ('status', 'run_id', 'counts', 'bad_reasons',
                        'elapsed_seconds', 'verification')}
            summary['originals'] = report['counts']['originals']
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if report['status'] == 'complete' else 1
    finally:
        vault.close()


if __name__ == '__main__':
    sys.exit(main())
