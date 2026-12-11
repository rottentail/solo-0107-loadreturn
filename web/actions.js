import {call, download, sample, selectedFile} from './wire.js';
import {get, numeric, node, report, table} from './views.js';

export function connect(desk) {
  function run(job) {
    return async event => {
      event.preventDefault();
      if (desk.busy) return;
      desk.busy = true;
      try { await job(event); }
      catch (error) { report(node('p', error.message, 'error')); }
      finally { desk.busy = false; }
    };
  }
  function prepared(value, title) {
    const button = node('button', '下载完整谱件');
    button.addEventListener('click', () => download(value));
    report(node('p', `${title} · ${value.bytes} 字节`), node('code', value.original_id), node('br'), button);
  }
  function span(interval) {
    return interval ? `周期 ${interval.start}–${interval.end}（${interval.length} 期）` : '无可证实区间';
  }
  function showOrders(plan) {
    if (!plan.orders.length) {
      return node('p', `窗口内关键载荷未形成连续超差，也没有缺测档位（最短 ${plan.min_run} 期）`, 'muted');
    }
    return table(['工单', '类型', '关键载荷', '安排取样（周期 · 载荷）', '理由'], plan.orders.map(order => [
      order.order_id, order.kind === 'bench' ? '查台架' : '补该档', order.load,
      order.samples.map(sample => `${sample.ordinal} · ${sample.load}`).join('，'),
      order.reason,
    ]));
  }
  function showEvidence(plan) {
    const rows = [];
    for (const order of plan.orders) {
      if (order.kind !== 'fill') continue;
      for (const sample of order.samples) {
        rows.push([order.load, sample.ordinal, sample.sides.join('、'), span(sample.before), span(sample.after)]);
      }
    }
    if (!rows.length) return document.createDocumentFragment();
    const details = node('details');
    details.append(node('summary', '缺测点两侧可证实的区间'),
      table(['关键载荷', '缺测周期', '缺实测侧', '之前可证实', '之后可证实'], rows));
    return details;
  }
  function showTrace(plan) {
    const rows = [];
    for (const trace of plan.trace) {
      for (const direction of ['rise', 'fall']) {
        const part = trace[direction];
        for (const breakpoint of part.breaks) {
          rows.push([trace.load, direction === 'rise' ? '加载差' : '卸载差',
            breakpoint.ordinal, breakpoint.message,
            `此前连续 ${breakpoint.after_run.length} 期`]);
        }
        if (!part.breaks.length) {
          rows.push([trace.load, direction === 'rise' ? '加载差' : '卸载差', '—', '窗口内没有断开', '—']);
        }
      }
    }
    const details = node('details');
    details.append(node('summary', '跨周期连续段的断开位置'),
      table(['载荷', '方向', '周期', '原因', '此前连续'], rows));
    return details;
  }

  get('compare').onsubmit = run(async () => {
    const left = desk.content();
    const file = get('comparison').files[0];
    const right = file ? await selectedFile(file) : await sample(get('peer').value);
    const result = await call('compare', {left, right, ordinal: Number(get('cycle').value)});
    report(node('p', `共同档 ${result.common_count} · 待核谱 ${result.left_count} 档 · 对照谱 ${result.right_count} 档`),
      table(['载荷', '加载差', '卸载差'], result.common.map(row => [row.load, row.rise_delta, row.fall_delta])));
  });
  get('peer').onchange = () => { get('comparison').value = ''; };
  get('qualify').onsubmit = run(async () => {
    const result = await call('qualify', {content: desk.content(), gap_limit: numeric('gap'), zero_limit: numeric('zero')});
    const labels = {gap: '回差', zero: '回零'};
    report(node('p', result.accepted ? '整谱限差通过' : '有周期超差', result.accepted ? '' : 'fail'),
      table(['周期', '最大回差', '所在载荷', '回零差', '判读'], result.cycles.map(row => [row.ordinal, row.peak_gap, row.peak_load, row.zero_delta, row.flags.map(flag => labels[flag]).join('、') || '通过'])));
  });
  get('export').onsubmit = run(async () => {
    const result = await call('trim', {content: desk.content(), first: numeric('first'), last: numeric('last'), version: Number(get('revision').value)});
    prepared(result, '选段成谱');
  });
  get('transcode').onclick = run(async () => {
    prepared(await call('transcode', {content: desk.content(), version: Number(get('revision').value)}), '整谱换版完成');
  });
  get('mint').onsubmit = run(async () => {
    let source;
    try { source = JSON.parse(get('source').value); }
    catch { throw new Error('载荷源表无法按 JSON 读取'); }
    const result = await call('mint', {source, version: Number(get('revision').value)});
    await desk.load(Promise.resolve(result.content), '新制谱件');
    prepared(result, '制谱完成');
  });
  get('retest').onsubmit = run(async () => {
    const loads = get('retest-loads').value.split(/[\s,，]+/).filter(Boolean).map(Number);
    if (!loads.length || loads.some(load => !Number.isInteger(load) || load < 0 || load > 65535)) {
      throw new Error('关键载荷须为 0 至 65535 的整数，以逗号或空格分隔');
    }
    const file = get('retest-file').files[0];
    const right = file ? await selectedFile(file) : await sample(get('retest-peer').value);
    const result = await call('retest', {
      left: desk.content(), right, first: numeric('retest-first'), last: numeric('retest-last'),
      key_loads: loads, rise_limit: numeric('retest-rise'), fall_limit: numeric('retest-fall'),
      min_run: numeric('retest-run'),
    });
    const order = node('button', '填入工单号');
    order.onclick = () => { get('work-order').value = result.work_order_id; get('work-order').focus(); };
    report(node('p', result.registered ? '已生成复测工单' : '该工单已存在，按原档交接'),
      node('code', result.work_order_id), node('br'), order,
      showOrders(result.plan), showEvidence(result.plan));
  });
  get('retest-peer').onchange = () => { get('retest-file').value = ''; };
  get('retest-recall').onsubmit = run(async () => {
    const result = await call('retest_recall', {work_order_id: get('work-order').value});
    const left = node('button', '下载左原件');
    left.onclick = () => download(result.left);
    const right = node('button', '下载右原件');
    right.onclick = () => download(result.right);
    report(node('p', `工单 ${result.work_order_id.slice(0, 12)} · 窗口 ` +
      `${result.plan.window.first}–${result.plan.window.last} · 最短 ${result.plan.min_run} 期`),
      node('p', `左原件 ${result.left.original_id.slice(0, 12)} · 右原件 ${result.right.original_id.slice(0, 12)}`, 'muted'),
      left, right, showOrders(result.plan), showEvidence(result.plan), showTrace(result.plan));
  });
  get('stamp').onclick = run(async () => {
    const result = await call('stamp', {content: desk.content()});
    report(node('p', result.registered ? '原件已经登记' : '原件已留证'), node('code', result.original_id));
    await showInventory();
  });
  get('recall').onsubmit = run(async () => {
    const result = await call('recall', {original_id: get('fingerprint').value});
    await desk.load(Promise.resolve(result.content), '留证原件');
    prepared(result, '已核验并取回');
  });
  async function showInventory() {
    const result = await call('catalog');
    const inventory = get('inventory');
    if (!result.originals.length) {
      inventory.replaceChildren(node('p', '尚未登记原件', 'muted'));
      return;
    }
    inventory.replaceChildren(table(['原件指纹', '台架', '状态'], result.originals.map(item => {
      const id = node('code', item.original_id);
      if (item.state === 'available') {
        const button = node('button', '填入指纹');
        button.onclick = () => { get('fingerprint').value = item.original_id; get('fingerprint').focus(); };
        return [id, item.fixture, button];
      }
      return [id, '—', '原件不可读'];
    })));
  }
  get('catalog').onclick = run(showInventory);
  get('inventory').replaceChildren(node('p', '刷新清单可复核留存原件', 'muted'));
}
