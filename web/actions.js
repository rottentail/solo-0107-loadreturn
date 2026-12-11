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
  get('migration').onclick = run(async () => {
    const result = await call('migration');
    const target = get('migration-report');
    if (!result.runs.length) {
      target.replaceChildren(node('p', '还没有迁移记录', 'muted'));
      return;
    }
    const labels = {complete: '完成', interrupted: '中断', attention: '需复核', running: '进行中'};
    const runs = table(['运行', '状态', '扫描', '迁入', '已在库', '坏件', '忽略'], result.runs.map(row => [
      row.run_id, labels[row.status] || row.status, row.scanned, row.migrated, row.present, row.bad, row.ignored,
    ]));
    const heading = node('p', `留证库原件 ${result.counts.originals} 件 · 源文件 ${result.counts.items} 件 · 坏存量 ${result.counts.bad} 件`);
    const details = [];
    if (result.bad.length) {
      details.push(node('h4', '坏存量逐件原因'));
      details.push(table(['文件名', '原因', '说明', '字节'], result.bad.map(row => [
        node('code', row.name), row.reason, row.detail, row.offset === null ? '—' : row.offset,
      ])));
    }
    if (result.ignored.length) {
      details.push(node('h4', '未参与迁移的目录项'));
      details.push(table(['文件名', '原因', '说明'], result.ignored.map(row => [
        node('code', row.name), row.reason, row.detail,
      ])));
    }
    target.replaceChildren(heading, runs, ...details);
  });
  get('inventory').replaceChildren(node('p', '刷新清单可复核留存原件', 'muted'));
}
