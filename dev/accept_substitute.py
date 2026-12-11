"""端到端验收：临时代用单全部规则（使用隔离临时目录，经真实 HTTP 调用）。"""
import base64
import json
import tempfile
import threading
from urllib.request import Request, urlopen
from loadreturn.server import PREFIX, Workstation


def mint(source):
    from loadreturn import codec, forms
    return base64.b64encode(codec.encode(forms.source(source), 2)).decode('ascii')


def post(port, action, data):
    req = Request(f'http://127.0.0.1:{port}{PREFIX}api/{action}',
                  json.dumps(data).encode(), {'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=8) as resp:
            return resp.status, json.load(resp)
    except Exception as exc:  # noqa: BLE001
        body = getattr(exc, 'read', lambda: b'{}')()
        return getattr(exc, 'code', 500), json.loads(body or b'{}')


def spectrum(fixture, interval, ordinal, rows):
    return mint({'fixture': fixture, 'interval_ms': interval,
                 'cycles': [{'ordinal': ordinal, 'rows': rows}]})


def by_load(sheet):
    return {order['load']: order for order in sheet['orders']}


results = []


def check(name, condition, detail=''):
    results.append((name, condition, detail))
    print(('PASS' if condition else 'FAIL'), name, detail)


with tempfile.TemporaryDirectory(prefix='loadreturn-accept-') as home:
    server = Workstation(0, home)
    runner = threading.Thread(target=server.serve_forever, daemon=True)
    runner.start()
    port = server.server_port

    # ---------- 场景一：同周期夹档内先后达到上限、端点三种形态 ----------
    ordinal = 51
    # 两谱同网格 0/40/80/120，读数各列单调，便于精确放置上限命中。
    left = spectrum('BENCH1', 250, ordinal,
                    [[0, 0, 0], [40, 40, 42], [80, 80, 84], [120, 120, 126]])
    right = spectrum('BENCH1', 250, ordinal,
                     [[0, 2, 1], [40, 42, 43], [80, 82, 85], [120, 122, 127]])
    # 工单档：40 靠近端点(夹档0-40)、80 正好端点(实测档)、60 两谱都能算但只有一份通过。
    # rise_limit=81：在 40→80 夹档内，右谱高端点 rise=82 超界，左谱高端点 rise=80 命中以下。
    # 40 档两谱 rise 最大 42 < 81，且端点 0 也合格 → 40 出单；80 右谱 rise=82 超限 → 80 不发。
    loads = [0, 20, 40, 60, 80]
    status, sheet = post(port, 'substitute', {
        'left': left, 'right': right, 'ordinal': ordinal, 'loads': loads,
        'span_limit': 40, 'rise_limit': 81, 'fall_limit': 200})
    check('场景一 HTTP 200', status == 200, str(status))
    orders = by_load(sheet)
    check('40 档发出', orders[40]['status'] == 'issued')
    check('80 档不发出', orders[80]['status'] == 'pending'
          and 'rise_over_limit' in orders[80]['reasons'])
    check('60 档两份可算仅一份通过→不发', orders[60]['status'] == 'pending'
          and 'rise_over_limit' in orders[60]['reasons'])
    right60 = next(e for e in orders[60]['evidence'] if e['side'] == 'right')
    left60 = next(e for e in orders[60]['evidence'] if e['side'] == 'left')
    check('60 右谱判定超界、左谱合格', (not right60['rise_ok']) and left60['rise_ok'])
    check('60 两谱均为内插', right60['mode'] == 'interpolated' and left60['mode'] == 'interpolated')

    # 端点按等于上限可用：rise_limit 提到 82，80 档右谱正好命中 → 应发出且命中标记为真。
    status2, sheet2 = post(port, 'substitute', {
        'left': left, 'right': right, 'ordinal': ordinal, 'loads': [80],
        'span_limit': 40, 'rise_limit': 82, 'fall_limit': 200})
    o80 = by_load(sheet2)[80]
    check('端点等于上限可用→80 发出', o80['status'] == 'issued')
    right80 = next(e for e in o80['evidence'] if e['side'] == 'right')
    check('命中上限标记 at_limit', right80['rise_at_limit'] is True and right80['rise_ok'] is True)
    # 再严格一档应立刻失效
    _, sheet3 = post(port, 'substitute', {
        'left': left, 'right': right, 'ordinal': ordinal, 'loads': [80],
        'span_limit': 40, 'rise_limit': 81, 'fall_limit': 200})
    check('严格超界即失效', by_load(sheet3)[80]['status'] == 'pending')

    # 夹档内先后达到上限：20 在 0→40 夹档内，两谱各列端点均合格；fall_limit 设为 43，
    # 右谱 40 档 fall=43 正好命中、左谱 42 在内。
    _, sheet4 = post(port, 'substitute', {
        'left': left, 'right': right, 'ordinal': ordinal, 'loads': [20],
        'span_limit': 40, 'rise_limit': 200, 'fall_limit': 43})
    o20 = by_load(sheet4)[20]
    check('夹档内两谱覆盖且列内合格→20 发出', o20['status'] == 'issued')
    rf = next(e for e in o20['evidence'] if e['side'] == 'right')
    check('右谱夹档端点 fall 命中上限', rf['fall_at_limit'] is True)
    check('20 直线取值正确（右谱 fall 1→43 半程半数取上=22）', rf['fall'] == 22, str(rf['fall']))

    # ---------- 场景二：超过允许跨度的缺档断开，其后照常出单 ----------
    left_gap = spectrum('BENCH1', 250, ordinal,
                        [[0, 0, 0], [40, 40, 42], [80, 80, 84], [160, 160, 168]])
    right_gap = spectrum('BENCH1', 250, ordinal,
                         [[0, 2, 1], [40, 42, 43], [80, 82, 85], [160, 162, 169]])
    gap_loads = [0, 40, 120, 160]  # 120 落在 80→160 宽 80 夹档，span_limit=40 → 断开
    status5, sheet5 = post(port, 'substitute', {
        'left': left_gap, 'right': right_gap, 'ordinal': ordinal, 'loads': gap_loads,
        'span_limit': 40, 'rise_limit': 200, 'fall_limit': 200})
    check('场景二 HTTP 200', status5 == 200)
    o = by_load(sheet5)
    check('120 超跨度留待补测', o[120]['status'] == 'pending'
          and 'span_exceeded' in o[120]['reasons'])
    check('120 之后 160 照常出单', o[160]['status'] == 'issued')
    check('40 及之前照常出单', o[0]['status'] == 'issued' and o[40]['status'] == 'issued')
    segs = [(s['first_load'], s['last_load']) for s in sheet5['coverage']['segments']]
    check('有效区间在 120 断开为两段', segs == [(0, 40), (160, 160)], str(segs))

    # ---------- 区间端点可分别核对 ----------
    cov = sheet5['coverage']
    check('共同测量包络为交集', (cov['envelope_low'], cov['envelope_high']) == (0, 160))
    second = next(s for s in cov['segments'] if s['first_load'] == 160)
    endpoint = second['endpoint_checks'][0]
    check('端点 160 附两份原件实测与可用性',
          endpoint['load'] == 160 and len(endpoint['evidence']) == 2
          and all(e['measured'] and e['rise_ok'] and e['fall_ok'] for e in endpoint['evidence']))

    # 共同包络：两谱测量范围不同
    left_short = spectrum('BENCH1', 250, ordinal, [[0, 0, 0], [40, 40, 42], [80, 80, 84]])
    _, sheet6 = post(port, 'substitute', {
        'left': left_short, 'right': right_gap, 'ordinal': ordinal, 'loads': [0, 80, 160],
        'span_limit': 40, 'rise_limit': 200, 'fall_limit': 200})
    check('包络取两谱范围交集 0..80',
          (sheet6['coverage']['envelope_low'], sheet6['coverage']['envelope_high']) == (0, 80))
    check('160 超出左谱范围→out_of_range',
          'out_of_range' in by_load(sheet6)[160]['reasons'])

    # ---------- 32 个分散工单档验收 ----------
    grid_left = [[0, 0, 0]] + [[x, x, x + 2] for x in range(10, 330, 10)]
    grid_right = [[0, 1, 1]] + [[x, x + 1, x + 3] for x in range(10, 330, 10)]
    l32 = spectrum('BENCH2', 300, 62, grid_left)
    r32 = spectrum('BENCH2', 300, 62, grid_right)
    spread = sorted([3, 17, 29, 44, 71, 88, 103, 129, 141, 167, 188, 205, 223, 246, 261, 288,
                     5, 33, 57, 92, 115, 137, 172, 199, 214, 238, 255, 279, 301, 312, 318, 319])
    assert len(spread) == 32 and len(set(spread)) == 32 and max(spread) <= 320
    status7, sheet7 = post(port, 'substitute', {
        'left': l32, 'right': r32, 'ordinal': 62, 'loads': spread,
        'span_limit': 10, 'rise_limit': 400, 'fall_limit': 400})
    check('32 档 HTTP 200', status7 == 200)
    check('返回档数为 32', len(sheet7['orders']) == 32)
    check('32 档全部出单（跨度 10 等于允许跨度）', sheet7['issued_count'] == 32,
          f"issued={sheet7['issued_count']}")
    # 每条决定都带两份读数依据与原件（覆盖档附夹档，超界档明示无夹档）
    ok_evidence = all(len(o['evidence']) == 2
                      and {e['side'] for e in o['evidence']} == {'left', 'right'}
                      and all(('bracket' in e) and (e['bracket'] is not None or not e['covered'])
                              for e in o['evidence'])
                      for o in sheet7['orders'])
    check('每条决定附两份读数依据', ok_evidence)
    check('抬头带两份留证原件指纹',
          [e['original_id'] for e in sheet7['originals']]
          and len({e['original_id'] for e in sheet7['originals']}) == 2)

    # 跨度收紧为 9：所有非实测内插档（间距10）都断开
    _, sheet8 = post(port, 'substitute', {
        'left': l32, 'right': r32, 'ordinal': 62, 'loads': spread,
        'span_limit': 9, 'rise_limit': 400, 'fall_limit': 400})
    measured = [o['load'] for o in sheet8['orders'] if o['status'] == 'issued']
    check('跨度收紧后仅实测命中档可发', all(load % 10 == 0 for load in measured), str(measured))

    # ---------- 同一复测原件对在一张单内只严格复读一次 ----------
    import loadreturn.operations as operations
    calls = {'n': 0}
    original_decode = operations.codec.decode

    def counting_decode(raw):
        calls['n'] += 1
        return original_decode(raw)

    operations.codec.decode = counting_decode
    try:
        post(port, 'substitute', {
            'left': l32, 'right': r32, 'ordinal': 62, 'loads': spread,
            'span_limit': 10, 'rise_limit': 400, 'fall_limit': 400})
    finally:
        operations.codec.decode = original_decode
    check('两张原件各仅解码一次', calls['n'] == 2, f"decode calls={calls['n']}")

    # 同一原件作为左右两份提交时也只解码一次（按字节记忆）
    calls['n'] = 0
    operations.codec.decode = counting_decode
    try:
        post(port, 'substitute', {
            'left': l32, 'right': l32, 'ordinal': 62, 'loads': [10, 20],
            'span_limit': 10, 'rise_limit': 400, 'fall_limit': 400})
    finally:
        operations.codec.decode = original_decode
    check('重复原件整单只解码一次', calls['n'] == 1, f"decode calls={calls['n']}")

    # ---------- 两张工单并行、不同允许跨度，结果独立 ----------
    req_a = {'left': l32, 'right': r32, 'ordinal': 62, 'loads': [15, 25],
             'span_limit': 10, 'rise_limit': 400, 'fall_limit': 400}
    req_b = dict(req_a, span_limit=5)
    sa = post(port, 'substitute', req_a)[1]
    sb = post(port, 'substitute', req_b)[1]
    check('工单A 跨度10 两档发出', sa['issued_count'] == 2)
    check('工单B 跨度5 两档留待', sb['pending_count'] == 2
          and all('span_exceeded' in o['reasons'] for o in sb['orders']))
    check('两单 controls 独立', sa['controls']['span_limit'] == 10
          and sb['controls']['span_limit'] == 5)

    # ---------- 前置校验与拒收分支 ----------
    base = {'left': l32, 'right': r32, 'ordinal': 62, 'loads': [10],
            'span_limit': 10, 'rise_limit': 400, 'fall_limit': 400}
    # 台架/停稳不一致
    other = spectrum('BENCH3', 300, 62, grid_left)
    st, err = post(port, 'substitute', {**base, 'right': other})
    check('不同台架被拒', st == 422 and err['error']['code'] == 'incompatible', str(err))
    other_interval = spectrum('BENCH2', 310, 62, grid_left)
    st, err = post(port, 'substitute', {**base, 'right': other_interval})
    check('不同停稳被拒', st == 422 and err['error']['code'] == 'incompatible')
    # 缺周期
    st, err = post(port, 'substitute', {**base, 'ordinal': 999})
    check('缺周期被拒', st == 422 and err['error']['code'] == 'unknown_cycle')
    # 坏原件
    import os
    fault = base64.b64encode(open('examples/arbor-fault.lrq', 'rb').read()).decode()
    st, err = post(port, 'substitute', {**base, 'left': fault})
    check('坏原件结构化拒收', st == 422 and 'error' in err, str(err))
    # 字段与取值边界
    st, err = post(port, 'substitute', {**base, 'span_limit': -1})
    check('负跨度被拒', st == 422 and err['error']['code'] == 'range')
    st, err = post(port, 'substitute', {**base, 'loads': [10, 10]})
    check('载荷非严格上升被拒', st == 400 and err['error']['code'] == 'load_order')
    st, err = post(port, 'substitute', {**base, 'loads': []})
    check('空工单被拒', st == 400 and err['error']['code'] == 'shape')
    st, err = post(port, 'substitute', {k: v for k, v in base.items() if k != 'loads'})
    check('缺字段被拒', st == 400 and err['error']['code'] == 'fields')
    st, err = post(port, 'substitute', {**base, 'loads': [10], 'extra': 1})
    check('多字段被拒', st == 400 and err['error']['code'] == 'fields')

    # ---------- 实测命中直接采用实测，不做内插 ----------
    _, sheet9 = post(port, 'substitute', {
        'left': l32, 'right': r32, 'ordinal': 62, 'loads': [10, 30],
        'span_limit': 10, 'rise_limit': 400, 'fall_limit': 400})
    o10 = by_load(sheet9)[10]
    check('实测档 mode=measured 且取实测值',
          all(e['mode'] == 'measured' and e['rise'] == next(p[1] for p in grid_left if p[0] == 10)
              for e in o10['evidence'] if e['side'] == 'left'))

    # ---------- 半值取整方向（负数）----------
    neg_l = spectrum('BENCH4', 100, 7, [[0, 0, 0], [10, -10, -8]])
    neg_r = spectrum('BENCH4', 100, 7, [[0, 0, 0], [10, -10, -8]])
    _, sheet10 = post(port, 'substitute', {
        'left': neg_l, 'right': neg_r, 'ordinal': 7, 'loads': [5],
        'span_limit': 10, 'rise_limit': 100, 'fall_limit': 100})
    o5 = by_load(sheet10)[5]
    check('负半值远离零取整 (-10/2=-5)', o5['evidence'][0]['rise'] == -5, str(o5['evidence'][0]['rise']))
    neg_l2 = spectrum('BENCH4', 100, 7, [[0, 0, 0], [10, -11, -8]])
    neg_r2 = spectrum('BENCH4', 100, 7, [[0, 0, 0], [10, -11, -8]])
    _, sheet11 = post(port, 'substitute', {
        'left': neg_l2, 'right': neg_r2, 'ordinal': 7, 'loads': [5],
        'span_limit': 10, 'rise_limit': 100, 'fall_limit': 100})
    check('奇值半值负向取上 (-11*5/10=-5.5→-6)',
          by_load(sheet11)[5]['evidence'][0]['rise'] == -6)

    server.shutdown()

failed = [name for name, ok, _ in results if not ok]
print(f'\n{len(results) - len(failed)}/{len(results)} checks passed')
if failed:
    print('FAILED:', failed)
    raise SystemExit(1)
print('ALL ACCEPTANCE CHECKS PASSED')
