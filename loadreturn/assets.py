from pathlib import Path
from .fault import Rejection

ROOT = Path(__file__).resolve().parent.parent
ASSETS = {'': ('index.html', 'text/html'), 'style.css': ('style.css', 'text/css'),
          **{name + '.js': (name + '.js', 'text/javascript')
             for name in ('desk', 'wire', 'views', 'chart', 'actions', 'countersign')}}
SAMPLES = ('arbor-main.json', 'arbor-r2.lrq', 'arbor-r1.lrq', 'arbor-repeat.lrq',
           'arbor-spaced.lrq', 'arbor-edge.lrq', 'arbor-fault.lrq', 'arbor-short.lrq',
           'r007-round1.json', 'r007-round2.json', 'r007-128.json',
           'r007-parallel-a.json', 'r007-parallel-b.json')


def asset(path):
    if path in ASSETS:
        name, content_type = ASSETS[path]
        return content_type + '; charset=utf-8', (ROOT / 'web' / name).read_bytes()
    folder, separator, name = path.partition('/')
    if folder == 'examples' and separator and name in SAMPLES:
        content_type = 'application/json' if name.endswith('.json') else 'application/octet-stream'
        return content_type, (ROOT / folder / name).read_bytes()
    raise Rejection('route', '工位没有这个入口', status=404)
