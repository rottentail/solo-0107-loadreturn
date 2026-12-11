import {call, download, downloadOrder, orderFileText, sample, selectedFile} from './wire.js';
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
  get('order-repeat').onchange = () => { get('order-repeat-file').value = ''; };
  get('apply-base').onchange = () => { get('apply-base-file').value = ''; };
  get('order-issue').onsubmit = run(async () => {
    const ordinal = numeric('order-ordinal');
    if (!Number.isInteger(ordinal) || ordinal < 1 || ordinal > 4294967295) {
      throw new Error('更换周期号须为 1 至 4294967295 的整数');
    }
    const baseChoice = get('order-base').value;
    const base = baseChoice === 'current' ? desk.content() : await sample(baseChoice);
    const repeatFile = get('order-repeat-file').files[0];
    const remeasure = repeatFile ? await selectedFile(repeatFile) : await sample(get('order-repeat').value);
    const result = await call('issue_order', {base, remeasure, ordinal});
    const filename = `ARBOR7-cycle${ordinal}-change.lrco`;
    downloadOrder(result.order_b64, filename);
    const redownload = node('button', '再次下载更改单');
    redownload.type = 'button';
    redownload.addEventListener('click', () => downloadOrder(result.order_b64, filename));
    const replacements = result.replacements.map(item => `周期 ${item.ordinal}（${item.points} 档）`).join('、');
    report(node('p', `更改单已出并开始下载：${replacements} · 单据 ${result.order_bytes} 字节（上限 ${result.size_limit}）`),
      node('p', `锁定基谱读数指纹 ${result.base_trace_id}`, 'muted'),
      node('code', result.order_id), node('br'), redownload,
      node('p', '把 .lrco 转给另一工位，在下方「应用」选择同读数的 arbor-r1 或 arbor-r2 即可出成品。', 'muted'));
  });
  get('order-apply').onsubmit = run(async () => {
    const file = get('order-file').files[0];
    if (!file) throw new Error('请先选择 .lrco 周期更改单文件');
    let order;
    try { order = JSON.parse(await orderFileText(file)); }
    catch { throw new Error('更改单不是可读的 JSON 单据，请确认文件未损坏'); }
    const baseFile = get('apply-base-file').files[0];
    const baseChoice = get('apply-base').value;
    const base = baseFile ? await selectedFile(baseFile)
      : baseChoice === 'current' ? desk.content() : await sample(baseChoice);
    const payload = {order, base};
    const version = get('apply-version').value;
    if (version) payload.version = Number(version);
    const result = await call('apply_order', payload);
    await desk.load(Promise.resolve(result.content), '更改单应用成品');
    prepared(result, `更改单核对通过 · 已替换 ${result.replaced.map(value => `周期 ${value}`).join('、')}`);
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
