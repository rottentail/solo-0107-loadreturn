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
  get('release').onsubmit = run(async () => {
    const files = Array.from(get('retest-files').files);
    const ordinals = get('retest-ordinals').value.split(',').map(value => Number(value.trim())).filter(value => value);
    if (!files.length) throw new Error('请选择至少一份复测原件');
    if (files.length !== ordinals.length || ordinals.some(value => !Number.isInteger(value) || value < 1)) {
      throw new Error('复测原件份数与周期号数量必须一致，且周期号为正整数');
    }
    let permits;
    try { permits = JSON.parse(get('permit-list').value); }
    catch { throw new Error('许可清单无法按 JSON 读取'); }
    const confirmed = get('leader-confirmed').checked;
    const retests = await Promise.all(files.map(async (file, index) =>
      ({content: await selectedFile(file), ordinal: ordinals[index], confirmed})));
    const result = await call('release', {content: desk.content(), gap_limit: numeric('gap'),
      zero_limit: numeric('zero'), work_order: get('work-order').value.trim(), retests, permits});
    const reasonLabels = {formal: '正式合格', retest: '复测放行', missing_retest: '缺复测',
      retest_outside: '复测仍超差', no_permit: '无可用许可'};
    const heading = node('p',
      `工单 ${result.work_order} · 放行 ${result.released_cycles.length} 条，留验 ${result.held_cycles.length} 条 · 消费许可 ${result.permit_consumed}/${result.permit_total}`,
      result.accepted ? '' : 'fail');
    const releaseTable = table(['周期', '去向', '依据', '许可号', '超差项'], result.dispositions.map(row =>
      [row.ordinal, row.status === 'released' ? '可放行' : '留验', reasonLabels[row.reason],
       row.permit_id ?? '—', row.flags.join('、') || '—']));
    const ledger = table(['许可号', '覆盖周期', '本单消费', '剩余额度'], result.permits.map(item =>
      [item.permit_id, item.covers.join('、'), item.consumed ? '已消费' : '未消费', item.remaining]));
    const audit = table(['复测周期', '复测原件指纹', '同限差判读', '消费许可'], result.retests.map(item =>
      [item.ordinal, node('code', item.original_id), item.within_limit ? '合格' : '超差', item.permit ?? '—']));
    report(heading, node('h3', '装箱放行单'), releaseTable, node('h3', '设备组额度核对'), ledger,
      node('h3', '投入复测原件'), audit);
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
  get('inventory').replaceChildren(node('p', '刷新清单可复核留存原件', 'muted'));
}
