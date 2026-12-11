"""Run a local workstation action using the shipped synthetic originals."""
import argparse
import base64
import json
import tempfile
import threading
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


def observe(action):
    """Return the normal and contrasting observations for one workflow."""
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
            return {'action': action, 'observations': outcomes}
        finally:
            server.shutdown()
            runner.join()


ACTIONS = ['mint', 'inspect', 'read', 'compare', 'trim', 'transcode', 'qualify',
           'stamp', 'recall', 'catalog']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=ACTIONS + ['migration'])
    action = parser.parse_args().action
    if action == 'migration':
        from .migration_drill import main as drill
        return drill([])
    print(json.dumps(observe(action), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
