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
  get('substitute').onsubmit = run(async () => {
    const leftFile = get('sub-left').files[0];
    const rightFile = get('sub-right').files[0];
    const left = leftFile ? await selectedFile(leftFile) : desk.content();
    const right = rightFile ? await selectedFile(rightFile) : await sample('arbor-repeat.lrq');
    const loads = get('sub-loads').value.split(',').map(text => Number(text.trim()));
    const result = await call('substitute', {
      left, right, ordinal: numeric('sub-ordinal'), loads,
      span_limit: numeric('sub-span'), rise_limit: numeric('sub-rise'), fall_limit: numeric('sub-fall'),
    });
    const reason = {out_of_range: '超出测量范围', span_exceeded: '超过允许夹档跨度',
      rise_over_limit: '加载超上限', fall_over_limit: '卸载超上限'};
    const mode = {measured: '实测', interpolated: '内插', none: '未覆盖'};
    const rows = result.orders.map(order => {
      const [l, r] = order.evidence;
      return [order.load, order.status === 'issued' ? '发出' : '留待补测',
        mode[l.mode], l.rise ?? '—', l.fall ?? '—', mode[r.mode], r.rise ?? '—', r.fall ?? '—',
        order.reasons.map(code => reason[code] || code).join('、') || '通过'];
    });
    const segments = result.coverage.segments.map(segment =>
      `${segment.first_load}–${segment.last_load}（${segment.load_count} 档）`).join('；') || '无可替代区间';
    report(
      node('p', `临时代用单 · ${result.fixture} · 周期 ${result.ordinal} · 发出 ${result.issued_count} 档 / 留待 ${result.pending_count} 档`),
      node('p', `共同可替代载荷区间：${segments}`, 'muted'),
      node('p', `留证原件：${result.originals.map(item => item.original_id.slice(0, 12)).join(' / ')}`, 'muted'),
      table(['载荷', '裁决', '左谱方式', '左加载', '左卸载', '右谱方式', '右加载', '右卸载', '依据'], rows));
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
