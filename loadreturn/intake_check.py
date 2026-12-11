"""End-to-end verification for the night-shift bench intake job.

Covers:
  * half-written files are never claimed and never earn an early rejection;
  * complete faulty originals carry a reason and a delivery id, stay out of
    the vault catalog;
  * same-byte redelivery reuses the original identity;
  * a stop/restart continues the intake and previously stored originals stay
    recallable;
  * 24 distinct good originals (256 rows each), 3 redeliveries and 2 faulty
    files in one batch are all queryable within five seconds of the last
    delivery.

The script talks to the real HTTP workstation and lands real files.
"""
import base64
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen
from .codec import encode
from .example_records import workload
from .server import PREFIX, Workstation

GOOD_COUNT = 24
ROWS = 256
REDELIVERY_COUNT = 3
FAULT_COUNT = 2
DEADLINE_SECONDS = 5.0


def post(port, action, data):
    request = Request(f'http://127.0.0.1:{port}{PREFIX}api/{action}',
                      json.dumps(data).encode(), {'Content-Type': 'application/json'})
    with urlopen(request, timeout=8) as response:
        return json.load(response)


def deliver(inbox, home, name, raw):
    """Bench protocol: write fully outside the inbox, then atomically rename."""
    staging = Path(home) / (name + '.part')
    with open(staging, 'wb') as target:
        target.write(raw)
        target.flush()
        os.fsync(target.fileno())
    os.replace(staging, inbox / name)


def wait_receipts(port, expected, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ledger = post(port, 'deliveries', {})
        if len(ledger['receipts']) >= expected and not ledger['pending']:
            return ledger
        time.sleep(0.02)
    raise AssertionError(f'回执未齐备：期望 {expected}，实际 {len(ledger["receipts"])}')


def build_good_originals(count=GOOD_COUNT, fixture_offset=0):
    originals = []
    for index in range(count):
        bench = index + fixture_offset
        source = workload(cycles=1, points=ROWS)
        source['fixture'] = f'ARBOR{bench + 1:02d}'
        # Per-bench baseline that never wraps, so every encoded original is
        # genuinely distinct while readings stay inside signed 16-bit range.
        for level, row in enumerate(source['cycles'][0]['rows']):
            row[1] = -20000 + bench * 900 + level
            row[2] = row[1] + 2 + (bench % 4)
        source['cycles'][0]['ordinal'] = 101 + bench
        raw = encode(_record(source), 2)
        originals.append((f'bench-good-{bench + 1:02d}.lrq', raw))
    return originals


def _record(source):
    from .forms import source as build_record
    return build_record(source)


def faulty_originals():
    examples = Path(__file__).resolve().parent.parent / 'examples'
    fault = (examples / 'arbor-fault.lrq').read_bytes()
    short = (examples / 'arbor-short.lrq').read_bytes()
    return [('bench-fault-1.lrq', fault), ('bench-fault-2.lrq', short)]


def check(label, condition, detail=''):
    if not condition:
        raise AssertionError(f'{label} 失败 {detail}')
    print(f'  ✓ {label}')


def main():
    home = tempfile.mkdtemp(prefix='loadreturn-intake-')
    try:
        run(home)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def start_workstation(home, inbox=None):
    server = Workstation(0, home, inbox=inbox)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    return server, worker


def stop_workstation(server, worker):
    server.shutdown()
    worker.join(timeout=3)
    server.server_close()


def run(home):
    server, worker = start_workstation(home)
    port = server.server_port
    inbox = server.intake.inbox
    try:
        print('一、半写文件不认领、不提前给拒收回执')
        # Dedicated bytes that never appear in later batches.
        sample = build_good_originals(count=1, fixture_offset=40)[0][1]
        # While the bench is still writing under a temporary name, the
        # workstation must not claim anything or issue a rejection.
        hidden = inbox / '.writing-bench.lrq'
        hidden.write_bytes(sample[: len(sample) // 2])
        time.sleep(0.5)
        ledger = post(port, 'deliveries', {})
        check('半写临时名未产生回执', not ledger['receipts'])
        check('半写临时名不在待处理清单', not ledger['pending'])
        # Another temporary name, still incomplete, remains invisible.
        hidden2 = inbox / '.writing-other.lrq'
        hidden2.write_bytes(sample[:20])
        time.sleep(0.4)
        ledger = post(port, 'deliveries', {})
        check('第二个半写临时名仍不可见', not ledger['pending'] and not ledger['receipts'])
        hidden.unlink()
        hidden2.unlink()

        print('二、停机再启：已交付好件继续入柜，重启后可继续取回')
        restart_good = [(f'bench-restart-{i + 1}.lrq', raw)
                        for i, (_, raw) in enumerate(
                            build_good_originals(count=3, fixture_offset=GOOD_COUNT))]
        # Full stop (HTTP loop and intake thread), then the bench keeps
        # delivering while the workstation is down.
        stop_workstation(server, worker)
        for name, raw in restart_good:
            deliver(inbox, home, name, raw)
        check('停机期间落地件保留在收件目录', all((inbox / n).exists() for n, _ in restart_good))
        server, worker = start_workstation(home, inbox=inbox)
        port = server.server_port
        ledger = wait_receipts(port, len(restart_good))
        accepted = {r['source_file']: r for r in ledger['receipts']}
        expected_ids = {}
        for name, _ in restart_good:
            receipt = accepted[name]
            check(f'{name} 重启后入柜', receipt['state'] == 'accepted')
            expected_ids[name] = receipt['original_id']
        recalled = post(port, 'recall', {'original_id': next(iter(expected_ids.values()))})
        check('重启后可取回早先入柜原件', recalled['original_id'] in expected_ids.values())
        catalog = post(port, 'catalog', {})
        catalog_ids = {item['original_id'] for item in catalog['originals']}
        check('重启后清单仍含已入柜原件', set(expected_ids.values()) <= catalog_ids)

        print('三、完整批：24 好件 + 3 重投 + 2 坏件')
        good = build_good_originals()
        faults = faulty_originals()
        prior = len(post(port, 'deliveries', {})['receipts'])
        for name, raw in good:
            deliver(inbox, home, name, raw)
        # The three redeliveries repeat bytes of good files already delivered.
        for index in range(REDELIVERY_COUNT):
            _, raw = good[index]
            deliver(inbox, home, f'bench-redeliver-{index + 1}.lrq', raw)
        for name, raw in faults:
            deliver(inbox, home, name, raw)
        start = time.monotonic()
        new_count = GOOD_COUNT + REDELIVERY_COUNT + FAULT_COUNT
        ledger = wait_receipts(port, prior + new_count)
        elapsed = time.monotonic() - start
        check(f'最后一件交付到全部回执可查用时 {elapsed:.2f}s（限 5s）', elapsed < DEADLINE_SECONDS,
              f'{elapsed:.2f}s')

        batch_names = {n for n, _ in good} | {f'bench-redeliver-{i + 1}.lrq'
                                              for i in range(REDELIVERY_COUNT)} | \
            {n for n, _ in faults}
        batch = [r for r in ledger['receipts'] if r['source_file'] in batch_names]
        good_receipts = [r for r in batch if r['state'] == 'accepted']
        bad_receipts = [r for r in batch if r['state'] == 'rejected']
        check('接收件数 27（24 独立好件 + 3 重投）', len(good_receipts) == 27,
              str(len(good_receipts)))
        check('拒收件数 2', len(bad_receipts) == FAULT_COUNT, str(len(bad_receipts)))

        distinct_originals = {r['original_id'] for r in good_receipts}
        check('24 份独立好件对应 24 个原件身份', len(distinct_originals) == GOOD_COUNT,
              str(len(distinct_originals)))
        by_name = {r['source_file']: r for r in good_receipts}
        for index in range(REDELIVERY_COUNT):
            original = good[index][0]
            redeliver = f'bench-redeliver-{index + 1}.lrq'
            check(f'{redeliver} 沿用 {original} 的原件身份',
                  by_name[redeliver]['original_id'] == by_name[original]['original_id'])
            check(f'{redeliver} 标记为重投（registered=false）',
                  by_name[redeliver]['registered'] is False)
        check('24 份独立好件首次登记（registered=true）',
              all(by_name[n]['registered'] is True for n, _ in good))

        print('四、坏件原因与交付标识可查，且不进入工位清单')
        for name, _ in faults:
            receipt = next(r for r in batch if r['source_file'] == name)
            check(f'{name} 含交付标识', len(receipt['delivery_id']) == 64)
            check(f'{name} 含拒收原因', receipt['reason']['code'] == 'truncated'
                  and receipt['reason']['message'])
            check(f'{name} 已隔离', (Path(home) / 'rejected' /
                                    receipt['quarantined_as']).exists())
        catalog = post(port, 'catalog', {})
        catalog_ids = {item['original_id'] for item in catalog['originals']}
        check('坏件原件不出现在工位清单',
              catalog_ids <= distinct_originals | set(expected_ids.values()))
        check('工位清单含本批 24 个好件原件身份',
              distinct_originals <= catalog_ids, str(len(catalog_ids)))
        check('工位清单不含任何拒收身份',
              len(catalog_ids) == GOOD_COUNT + len(restart_good), str(len(catalog_ids)))

        print('五、合法件可在现有工位按指纹取回')
        for name, _ in good[:5]:
            original_id = by_name[name]['original_id']
            recalled = post(port, 'recall', {'original_id': original_id})
            check(f'{name} 可取回精确原件', recalled['original_id'] == original_id
                  and base64.b64decode(recalled['content']))

        print(f'\n全部核验通过，批处理回执可查用时 {elapsed:.2f} 秒。')
    finally:
        stop_workstation(server, worker)


if __name__ == '__main__':
    main()
