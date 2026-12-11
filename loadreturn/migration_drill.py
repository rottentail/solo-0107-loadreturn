"""Rehearse the file-directory to SQLite vault migration end to end.

Two scenarios share one isolated temporary home each:

* an uninterrupted import of 24 legal 256-level originals (12 two-generation
  synonym pairs) plus one file with corrupt bytes under a valid name and one
  valid file whose content does not match its name, all inside 5 seconds;
* a hard stop (SIGKILL) partway through, a stamp of a new original and a recall
  of an already imported one while the run is stopped, then a rerun, an
  idempotent third run, and a workstation restarted against a copy of the new
  database in a fresh location.
"""
import argparse
import base64
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from hashlib import sha256
from pathlib import Path

from .assets import ROOT
from .codec import decode, encode
from .example_records import workload
from .migrate import migrate, verify_database
from .model import Cycle, Point, Record
from .server import Workstation
from .vault import Vault
from .walkthrough import post

LIMIT_SECONDS = 5.0


def stock_record(index, cycles=8, points=32):
    """One legal record of ``cycles * points`` levels, unique per ``index``."""
    cycles_out = []
    for cycle in range(cycles):
        rows = []
        for level in range(points):
            rise = level * 7 - index * 3 + cycle
            rows.append(Point(level * 3, rise, rise + ((level + index + cycle) % 9) - 4))
        cycles_out.append(Cycle(31 + cycle, tuple(rows)))
    return Record('ARBOR7', 200, tuple(cycles_out))


def build_stock(directory, pairs=12, cycles=8, points=32):
    """Write the legal and bad files; return metadata for later checks."""
    directory.mkdir(parents=True, exist_ok=True)
    legal = []
    for index in range(pairs):
        record = stock_record(index, cycles, points)
        versions = {}
        for version in (1, 2):
            verified = decode(encode(record, version))
            versions[version] = verified
        assert versions[1].trace_id == versions[2].trace_id
        assert versions[1].raw_id != versions[2].raw_id
        legal.append({'index': index, 'points': sum(len(c.points) for c in record.cycles),
                      'trace_id': versions[1].trace_id,
                      'ids': [versions[1].raw_id, versions[2].raw_id],
                      'raws': {versions[1].raw_id: versions[1].raw,
                               versions[2].raw_id: versions[2].raw}})
        for verified in versions.values():
            (directory / (verified.raw_id + '.lrq')).write_bytes(verified.raw)

    source = legal[0]
    victim_id = source['ids'][0]
    damaged = bytearray(source['raws'][victim_id])
    damaged[-1] ^= 0xFF
    damaged_id = sha256(damaged).hexdigest()
    (directory / (damaged_id + '.lrq')).write_bytes(bytes(damaged))

    valid = legal[1]['raws'][legal[1]['ids'][0]]
    wrong_name = sha256(b'mismatched-name-probe').hexdigest()
    (directory / (wrong_name + '.lrq')).write_bytes(valid)
    bad = {
        'checksum': {'name': damaged_id + '.lrq', 'original_id': damaged_id},
        'digest_mismatch': {'name': wrong_name + '.lrq', 'original_id': wrong_name},
    }
    return {'legal': legal, 'bad': bad}


def start(port, home, database=None):
    server = Workstation(port, home, database)
    runner = threading.Thread(target=server.serve_forever, daemon=True)
    runner.start()
    return server, runner


def stop(server, runner):
    server.shutdown()
    runner.join()
    server.server_close()


def recall_http(port, original_id):
    status, result = post(port, 'recall', {'original_id': original_id})
    if status != 200:
        raise RuntimeError(f'取回 {original_id} 失败：{status} {result}')
    return base64.b64decode(result['content'])


def assert_same(actual, expected, label):
    if actual != expected:
        raise RuntimeError(f'{label} 字节不一致（{len(actual)} 对 {len(expected)}）')


def scenario_uninterrupted(work):
    home = work / 'steady'
    source = home / 'impressions'
    stock = build_stock(source)
    started = time.monotonic()
    vault = Vault(home)
    try:
        report = migrate(vault)
    finally:
        vault.close()
    server, runner = start(0, home)
    try:
        port = server.server_port
        for entry in stock['legal']:
            for original_id, raw in entry['raws'].items():
                assert_same(recall_http(port, original_id), raw, f"原件 {original_id[:12]}")
        _, catalog = post(port, 'catalog', {})
        ids = [item['original_id'] for item in catalog['originals']]
        if len(ids) != len(set(ids)) or len(ids) != 24:
            raise RuntimeError(f'清单数量或唯一性不符：{len(ids)} / {len(set(ids))}')
        if any(item['state'] != 'available' for item in catalog['originals']):
            raise RuntimeError('清单中有不可用原件')
    finally:
        stop(server, runner)
    elapsed = time.monotonic() - started
    if elapsed >= LIMIT_SECONDS:
        raise RuntimeError(f'未中断迁移与逐件核对耗时 {elapsed:.2f}s，超过 {LIMIT_SECONDS}s')
    if report['counts']['migrated'] != 24 or report['counts']['bad'] != 2:
        raise RuntimeError(f"迁移计数不符：{report['counts']}")
    if report['counts']['originals'] != 24:
        raise RuntimeError('同义两代没有各自保留原件号')
    if report['bad_reasons'].get('checksum') != 1 or report['bad_reasons'].get('digest_mismatch') != 1:
        raise RuntimeError(f"坏存量原因不符：{report['bad_reasons']}")
    pairs = [(entry['ids'][0], entry['ids'][1]) for entry in stock['legal']]
    if len({pair[0] for pair in pairs} | {pair[1] for pair in pairs}) != 24:
        raise RuntimeError('同义谱原件号没有全部保留')
    return {'elapsed_seconds': round(elapsed, 3), 'counts': report['counts'],
            'bad_reasons': report['bad_reasons'], 'pairs': len(pairs),
            'distinct_originals': report['counts']['originals']}


def scenario_interrupted(work):
    home = work / 'recovery'
    source = home / 'impressions'
    stock = build_stock(source)
    edge = decode((ROOT / 'examples' / 'arbor-edge.lrq').read_bytes())
    server, runner = start(0, home)
    outcomes = {}
    try:
        port = server.server_port
        environment = {**os.environ, 'LOADRETURN_MIGRATE_DELAY_MS': '40'}
        command = [sys.executable, '-m', 'loadreturn.migrate', '--home', str(home),
                   '--report']
        process = subprocess.Popen(command, cwd=str(ROOT), env=environment,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        deadline = time.monotonic() + 5
        partial = 0
        database = home / 'vault.sqlite3'
        while time.monotonic() < deadline:
            try:
                with sqlite3.connect(database, timeout=1) as connection:
                    partial = connection.execute(
                        'SELECT count(*) FROM originals').fetchone()[0]
                    scanned = connection.execute(
                        'SELECT scanned FROM migration_runs ORDER BY run_id DESC LIMIT 1'
                    ).fetchone()
            except sqlite3.Error:
                scanned = None
            if partial >= 2 or (scanned is not None and scanned[0] >= 3):
                break
            time.sleep(0.01)
        if process.poll() is not None:
            raise RuntimeError('迁移在强停前已结束，无法演练中断')
        process.kill()
        process.wait(timeout=5)
        if partial <= 0:
            raise RuntimeError('强停前没有完成任何原件，无法验证部分状态')
        outcomes['stopped_after_originals'] = partial

        with sqlite3.connect(database, timeout=5) as connection:
            run = connection.execute(
                'SELECT status, finished_at FROM migration_runs ORDER BY run_id DESC LIMIT 1'
            ).fetchone()
        if run[0] != 'running' or run[1] is not None:
            raise RuntimeError(f'强停后运行状态不符：{run}')

        _, stamped = post(port, 'stamp', {'content': base64.b64encode(edge.raw).decode('ascii')})
        if stamped['original_id'] != edge.raw_id or not stamped['registered']:
            raise RuntimeError('中断期间登记新原件失败')
        assert_same(recall_http(port, edge.raw_id), edge.raw, '中断期间新登记原件')

        with sqlite3.connect(database, timeout=5) as connection:
            migrated_ids = [row[0] for row in connection.execute(
                'SELECT raw_id FROM originals WHERE raw_id != ? ORDER BY raw_id',
                (edge.raw_id,)).fetchall()]
        if not migrated_ids:
            raise RuntimeError('中断前没有可复核的旧原件')
        old_id = migrated_ids[0]
        expected = next(raw for entry in stock['legal'] for key, raw in entry['raws'].items()
                        if key == old_id)
        assert_same(recall_http(port, old_id), expected, '中断期间取回旧原件')
        outcomes['recalled_old'] = old_id
        outcomes['stamped_new'] = edge.raw_id

        vault = Vault(home)
        try:
            first = migrate(vault)
            second = migrate(vault)
            check = verify_database(vault)
        finally:
            vault.close()
        if first['counts']['migrated'] + first['counts']['present'] != 24:
            raise RuntimeError(f"恢复迁移计数不符：{first['counts']}")
        if first['counts']['bad'] != 2:
            raise RuntimeError(f"恢复迁移坏件计数不符：{first['counts']}")
        if second['counts']['migrated'] != 0 or second['counts']['present'] != 24:
            raise RuntimeError(f"再次迁移不是幂等：{second['counts']}")
        if second['counts']['bad'] != 2:
            raise RuntimeError(f"再次迁移坏件重复：{second['counts']}")
        if second['counts']['originals'] != 25:
            raise RuntimeError(f"原器件数不符：{second['counts']}")
        if check['problems']:
            raise RuntimeError(f'库内复核失败：{check["problems"]}')
        with sqlite3.connect(database, timeout=5) as connection:
            names = [row[0] for row in connection.execute(
                'SELECT name FROM legacy_items ORDER BY name').fetchall()]
            duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise RuntimeError(f'坏件处置记录重复：{duplicates}')
        if len(names) != 26:
            raise RuntimeError(f'迁移清单件数不符：{len(names)}')
        _, catalog = post(port, 'catalog', {})
        ids = [item['original_id'] for item in catalog['originals']]
        if len(ids) != len(set(ids)) or len(ids) != 25:
            raise RuntimeError(f'恢复后清单重复：{len(ids)} / {len(set(ids))}')
        for entry in stock['legal']:
            for original_id, raw in entry['raws'].items():
                assert_same(recall_http(port, original_id), raw, f"恢复原件 {original_id[:12]}")
        assert_same(recall_http(port, edge.raw_id), edge.raw, '恢复后新原件')
        runs = first['runs']
        outcomes['runs'] = [{'run_id': run['run_id'], 'status': run['status']}
                            for run in sorted(runs, key=lambda item: item['run_id'])
                            if run['run_id'] >= first['run_id'] - 2]

        # Restart the workstation against a copy of the new database only.
        restarted_home = work / 'restarted'
        restarted_home.mkdir()
        database_copy = restarted_home / 'vault.sqlite3'
        shutil.copy2(database, database_copy)
        restarted, restarted_runner = start(0, restarted_home)
        try:
            restarted_port = restarted.server_port
            _, catalog = post(restarted_port, 'catalog', {})
            restarted_ids = [item['original_id'] for item in catalog['originals']]
            if len(restarted_ids) != len(set(restarted_ids)) or len(restarted_ids) != 25:
                raise RuntimeError(f'重启后清单不符：{len(restarted_ids)}')
            for entry in stock['legal']:
                for original_id, raw in entry['raws'].items():
                    assert_same(recall_http(restarted_port, original_id), raw,
                                f'重启后原件 {original_id[:12]}')
            assert_same(recall_http(restarted_port, edge.raw_id), edge.raw, '重启后新原件')
            status, migrated = post(restarted_port, 'migration', {})
            if status != 200 or migrated['counts']['bad'] != 2 or len(migrated['items']) != 26:
                raise RuntimeError(f'重启后迁移清单不符：{status} {migrated.get("counts")}')
            outcomes['restarted_originals'] = len(restarted_ids)
            outcomes['restarted_bad'] = migrated['bad_reasons']
            stuck = [item for item in migrated['items'] if item['outcome'] == 'ignored']
            if stuck:
                outcomes['ignored'] = len(stuck)
        finally:
            stop(restarted, restarted_runner)
    finally:
        stop(server, runner)
    return outcomes


def main(argv=None):
    parser = argparse.ArgumentParser(description='演练文件留证迁移到 SQLite')
    parser.add_argument('--keep', action='store_true', help='保留演练临时目录')
    args = parser.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix='loadreturn-migration-'))
    try:
        steady = scenario_uninterrupted(work)
        recovery = scenario_interrupted(work)
        print(json.dumps({'uninterrupted': steady, 'interrupted': recovery},
                         ensure_ascii=False, indent=2))
    finally:
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f'temporary={work}', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
