"""Run a local workstation action using the shipped synthetic originals."""
import argparse
import base64
import json
import os
import tempfile
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from .assets import ROOT
from .server import PREFIX, Workstation


def example(name):
    return base64.b64encode((ROOT / 'examples' / f'arbor-{name}.lrq').read_bytes()).decode('ascii')


def post(port, action, data):
    url = f'http://127.0.0.1:{port}{PREFIX}api/{action}'
    request = Request(url, json.dumps(data).encode(), {'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=8) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        with error:
            return error.code, json.load(error)


def inputs(action, port):
    good = example('r2')
    malformed = example('fault')
    native = json.loads((ROOT / 'examples' / 'arbor-main.json').read_text())
    plain = {'content': good}
    invalid = {'content': malformed}
    if action == 'mint':
        return {'source': native, 'version': 2}, {'source': native, 'version': 3}
    if action in ('inspect', 'stamp'):
        return plain, invalid
    if action == 'read':
        return {**plain, 'ordinal': 31}, {**plain, 'ordinal': 35}
    if action == 'compare':
        compare = {'left': good, 'right': example('repeat'), 'ordinal': 31}
        return compare, {**compare, 'right': malformed}
    if action == 'trim':
        params = {'first': 31, 'last': 33, 'version': 1}
        return {**plain, **params}, {'content': example('spaced'), **params}
    if action == 'transcode':
        return {**plain, 'version': 1}, {**invalid, 'version': 1}
    if action == 'qualify':
        return {**plain, 'gap_limit': 7, 'zero_limit': 2}, {**plain, 'gap_limit': 6, 'zero_limit': 2}
    if action == 'recall':
        _, entry = post(port, 'stamp', plain)
        return {'original_id': entry['original_id']}, {'original_id': '0' * 64}
    post(port, 'stamp', plain)
    return {}, {'unknown': True}


def wait_inbox_empty(inbox, timeout=5):
    deadline = threading.Event()
    for _ in range(int(timeout / 0.05)):
        if not any(entry.name.endswith('.lrq') and not entry.name.startswith('.')
                   for entry in os.scandir(inbox)):
            return True
        deadline.wait(0.05)
    return False


def delivery_demo(home, port):
    """Land good and faulty originals through the real inbox directory."""
    inbox = Path(home) / 'inbox'
    good = (ROOT / 'examples' / 'arbor-r2.lrq').read_bytes()
    faulty = (ROOT / 'examples' / 'arbor-fault.lrq').read_bytes()
    observations = []

    # A half-written stream must never be claimed or acknowledged: while the
    # bench is still writing its temporary name, no receipt or pending item
    # exists yet.
    staging = inbox / '.writing-arbor-r2.lrq'
    staging.write_bytes(good[: len(good) // 2])
    threading.Event().wait(0.4)
    _, ledger = post(port, 'deliveries', {})
    observations.append({'half_written_claimed': bool(ledger['receipts']),
                         'half_written_pending': ledger['pending']})

    # Real delivery protocol: finish each file under a separate name, then
    # atomically rename it to the final .lrq name — that rename is the
    # completion instant the sender can rely on.
    finished = Path(home) / 'arbor-r2.finished'
    finished.write_bytes(good)
    os.replace(finished, inbox / 'arbor-r2.lrq')
    second = Path(home) / 'arbor-r2-redeliver.finished'
    second.write_bytes(good)
    os.replace(second, inbox / 'arbor-r2-redeliver.lrq')
    bad = Path(home) / 'arbor-fault.finished'
    bad.write_bytes(faulty)
    os.replace(bad, inbox / 'arbor-fault.lrq')
    if not wait_inbox_empty(inbox):
        raise RuntimeError('接收目录仍有未处理的落地件')
    _, ledger = post(port, 'deliveries', {})
    _, catalog = post(port, 'catalog', {})
    accepted = next(item for item in ledger['receipts'] if item['source_file'] == 'arbor-r2.lrq')
    reused = next(item for item in ledger['receipts']
                  if item['source_file'] == 'arbor-r2-redeliver.lrq')
    rejected = next(item for item in ledger['receipts']
                    if item['source_file'] == 'arbor-fault.lrq')
    catalog_ids = {item['original_id'] for item in catalog['originals']}
    observations.append({'accepted': {key: accepted[key] for key in
                                      ('delivery_id', 'state', 'original_id', 'registered')}})
    observations.append({'redelivered': {key: reused[key] for key in
                                         ('delivery_id', 'state', 'original_id', 'registered')}})
    observations.append({'reused_identity': reused['original_id'] == accepted['original_id']})
    observations.append({'rejected': {key: rejected[key] for key in
                                      ('delivery_id', 'state', 'reason', 'quarantined_as')}})
    observations.append({'fault_kept_out_of_catalog':
                         rejected.get('original_id') not in catalog_ids,
                         'good_visible_in_catalog': accepted['original_id'] in catalog_ids})
    return observations


def main():
    choices = ['mint', 'inspect', 'read', 'compare', 'trim', 'transcode', 'qualify',
               'stamp', 'recall', 'catalog', 'deliveries']
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=choices)
    action = parser.parse_args().action
    with tempfile.TemporaryDirectory(prefix='loadreturn-') as home, Workstation(0, home) as server:
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            if action == 'deliveries':
                result = {'action': action,
                          'observations': delivery_demo(home, server.server_port)}
            else:
                normal, alternative = inputs(action, server.server_port)
                outcomes = []
                for data in (normal, alternative):
                    status, result = post(server.server_port, action, data)
                    result.pop('content', None)
                    outcomes.append({'http': status, 'result': result})
                result = {'action': action, 'observations': outcomes}
            print(json.dumps(result, ensure_ascii=False, indent=2))
        finally:
            server.shutdown()
            runner.join()


if __name__ == '__main__':
    main()
