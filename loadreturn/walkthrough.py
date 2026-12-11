"""Run a local workstation action using the shipped synthetic originals."""
import argparse
import base64
import json
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from .assets import ROOT
from .example_records import drift32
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
    native = json.loads((ROOT / 'examples/arbor-main.json').read_text())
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


def compact(result):
    plan = result.get('plan', {})
    return {'work_order_id': result.get('work_order_id'), 'registered': result.get('registered'),
            'left_id': (result.get('left') or {}).get('original_id'),
            'right_id': (result.get('right') or {}).get('original_id'),
            'samples': plan.get('samples'),
            'orders': [{'order_id': order['order_id'],
                        'samples': [[sample['ordinal'], sample['load']] for sample in order['samples']],
                        'reason': order['reason']} for order in plan.get('orders', [])]}


def minted(source, version=2):
    with tempfile.TemporaryDirectory(prefix='loadreturn-') as home, Workstation(0, home) as server:
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            return post(server.server_port, 'mint', {'source': source, 'version': version})[1]
        finally:
            server.shutdown()
            runner.join()


def retest():
    params = {'first': 41, 'last': 46, 'key_loads': [60], 'rise_limit': 3, 'fall_limit': 3,
              'min_run': 3}
    with tempfile.TemporaryDirectory(prefix='loadreturn-') as home, Workstation(0, home) as server:
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            def run(left, right, extra=None):
                return post(server.server_port, 'retest', {'left': left, 'right': right,
                                                           **params, **(extra or {})})

            first_status, first = run(example('drift-left'), example('drift-right'))
            second_status, second = run(example('drift-left'), example('drift-filled'))
            recall_status, recalled = post(server.server_port, 'retest_recall',
                                           {'work_order_id': first['work_order_id']})
            wide = drift32()
            wide_left = minted(wide['left'])['content']
            wide_right = minted(wide['right'])['content']
            wide_clean = minted(wide['clean'])['content']
            wide_params = {'first': 51, 'last': 82, 'key_loads': [60, 90, 120],
                           'rise_limit': 3, 'fall_limit': 3, 'min_run': 3}
            wide_status, wide_result = post(server.server_port, 'retest',
                                            {'left': wide_left, 'right': wide_right, **wide_params})
            wide_filled_status, wide_filled = post(server.server_port, 'retest',
                                                   {'left': wide_left, 'right': wide_clean,
                                                    **wide_params})
            print(json.dumps({'action': 'retest', 'observations': [
                {'http': first_status, **compact(first)},
                {'http': second_status, **compact(second)},
                {'http': recall_status, **compact(recalled)},
                {'http': wide_status, **compact(wide_result)},
                {'http': wide_filled_status, **compact(wide_filled),
                 'audit': wide_filled['plan']['audit']},
            ]}, ensure_ascii=False, indent=2))
        finally:
            server.shutdown()
            runner.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['mint', 'inspect', 'read', 'compare', 'trim', 'transcode',
                                           'qualify', 'stamp', 'recall', 'catalog', 'retest'])
    action = parser.parse_args().action
    if action == 'retest':
        return retest()
    with tempfile.TemporaryDirectory(prefix='loadreturn-') as home, Workstation(0, home) as server:
        runner = threading.Thread(target=server.serve_forever, daemon=True)
        runner.start()
        try:
            normal, alternative = inputs(action, server.server_port)
            outcomes = []
            for data in (normal, alternative):
                status, result = post(server.server_port, action, data)
                result.pop('content', None)
                outcomes.append({'http': status, 'result': result})
            print(json.dumps({'action': action, 'observations': outcomes}, ensure_ascii=False, indent=2))
        finally:
            server.shutdown()
            runner.join()


if __name__ == '__main__':
    main()
