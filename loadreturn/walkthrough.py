"""Run a local workstation action using the shipped synthetic originals."""
import argparse
import base64
import json
import tempfile
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from . import codec, forms
from .assets import ROOT
from .server import PREFIX, Workstation


def example(name):
    return base64.b64encode((ROOT / 'examples' / f'arbor-{name}.lrq').read_bytes()).decode('ascii')


def minted(source):
    return base64.b64encode(codec.encode(forms.source(source), 2)).decode('ascii')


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
    if action == 'substitute':
        # 同一台架、同一停稳的两份复测，相邻档 30；span_limit 40 允许一档内插。
        left_cycles = [{'ordinal': 41, 'rows': [[0, 0, 1], [30, 30, 33], [60, 62, 64],
                                                [90, 95, 97], [120, 126, 128]]}]
        right_cycles = [{'ordinal': 41, 'rows': [[0, 1, 2], [30, 31, 34], [60, 63, 65],
                                                 [90, 96, 98], [120, 127, 129]]}]
        base = {'left': minted({'fixture': 'ARBOR7', 'interval_ms': 200, 'cycles': left_cycles}),
                'right': minted({'fixture': 'ARBOR7', 'interval_ms': 200, 'cycles': right_cycles}),
                'ordinal': 41, 'loads': [0, 15, 30, 45, 60, 90, 105, 120],
                'span_limit': 40, 'rise_limit': 130, 'fall_limit': 130}
        spaced = dict(base)
        # 90 落在 60→120 的 60 宽夹档内，超出允许跨度，必须在那里断开。
        spaced['left'] = minted({'fixture': 'ARBOR7', 'interval_ms': 200,
                                 'cycles': [{'ordinal': 41,
                                             'rows': [[0, 0, 1], [30, 30, 33], [60, 62, 64],
                                                      [120, 126, 128]]}]})
        spaced['right'] = minted({'fixture': 'ARBOR7', 'interval_ms': 200,
                                  'cycles': [{'ordinal': 41,
                                              'rows': [[0, 1, 2], [30, 31, 34], [60, 63, 65],
                                                       [120, 127, 129]]}]})
        return base, spaced
    post(port, 'stamp', plain)
    return {}, {'unknown': True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['mint', 'inspect', 'read', 'compare', 'trim', 'transcode', 'qualify', 'stamp', 'recall', 'catalog', 'substitute'])
    action = parser.parse_args().action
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
