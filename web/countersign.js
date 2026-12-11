import {call} from './wire.js';
import {get, node, table} from './views.js';

let lastCredential = null;

function report(...elements) {
  const section = node('div', undefined, 'report-inner');
  section.append(...elements);
  get('cs-report').replaceChildren(section);
  return section;
}

function errorMessage(error) {
  return node('p', error.message || '会签请求失败', 'error');
}

function downloadBlob(filename, text, mime) {
  const url = URL.createObjectURL(new Blob([text], {type: mime}));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function downloadSpectrum(result) {
  const bytes = Uint8Array.from(atob(result.content), character => character.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], {type: 'application/octet-stream'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = `${result.fixture}-countersign-${result.sheet_id.slice(3, 11)}.lrq`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function refLabel(ref) {
  if (!ref) return '—';
  return `${ref.ref_id.slice(0, 8)}（零 ${ref.zero_rise}/${ref.zero_fall}，分界 ${ref.gap}）`;
}

function renderResult(result) {
  lastCredential = result.credential;
  const summary = node('p');
  summary.append(
    document.createTextNode(`会签单 ${result.sheet_id} · 台架 ${result.fixture} / ${result.interval_ms} ms · `),
    node('strong', `会签 ${result.signed_ordinals.length} 周期`),
    document.createTextNode(`：[${result.signed_ordinals.join(', ')}]；暂缓 ${result.suspended.length} 周期`));
  if (result.duplicates && result.duplicates.length) {
    summary.append(node('br'));
    summary.append(document.createTextNode(
      `同字节重复登记 ${result.duplicates.length} 条，已按原件指纹去重，未产生新参考时段；`
      + `清单 ${result.submitted_entries} 条登记 / ${result.unique_references} 份唯一参考。`));
  }

  const rows = result.cycles.map(cycle => [
    cycle.ordinal,
    cycle.decision === 'signed' ? '会签' : '暂缓',
    cycle.reasons.map(reason => ({
      load_drift_exceeded: '加载零点漂移', unload_drift_exceeded: '卸载零点漂移',
      missing_before_reference: '缺前参考', missing_after_reference: '缺后参考',
      fixture_mismatch: '台架不一致', interval_mismatch: '停稳间隔不一致',
      correction_overflow_load: '加载校正溢出', correction_overflow_unload: '卸载校正溢出',
    }[reason] || reason)).join('、') || '—',
    refLabel(cycle.before),
    refLabel(cycle.after),
    cycle.load ? `${cycle.load.drift}/${cycle.load.limit}${cycle.load.within ? ' ✓' : ' ✗'}` : '—',
    cycle.unload ? `${cycle.unload.drift}/${cycle.unload.limit}${cycle.unload.within ? ' ✓' : ' ✗'}` : '—',
    cycle.correction ? `${cycle.correction.load_zero}/${cycle.correction.unload_zero}` : '—',
  ]);
  const grid = table(['周期', '裁决', '原因', '前参考（加载/卸载零点）', '后参考',
    '加载漂移/上限', '卸载漂移/上限', '校正零点(前参考)'], rows);

  const buttons = node('div', undefined, 'cs-downloads');
  if (result.content) {
    const spectrumButton = node('button', '下载校正谱件 .lrq');
    spectrumButton.type = 'button';
    spectrumButton.addEventListener('click', () => downloadSpectrum(result));
    buttons.append(spectrumButton);
  }
  const credentialButton = node('button', '下载会签凭据 .json');
  credentialButton.type = 'button';
  credentialButton.addEventListener('click', () =>
    downloadBlob(`${result.sheet_id}-credential.json`,
      JSON.stringify(result.credential, null, 2), 'application/json'));
  buttons.append(credentialButton);

  const identity = node('p', undefined, 'muted');
  identity.append(node('code', result.original_id || '（无会签周期，未出谱件）'));

  report(summary, grid, buttons, identity);
}

async function loadScript(name) {
  try {
    const response = await fetch(`examples/${name}`);
    if (!response.ok) throw new Error(`剧本 ${name} 不可读`);
    get('cs-request').value = await response.text();
    report(node('p', `已填入剧本 ${name}，核对后提交会签`, 'muted'));
  } catch (error) {
    report(errorMessage(error));
  }
}

async function submitForm(event) {
  event.preventDefault();
  let payload;
  try {
    payload = JSON.parse(get('cs-request').value);
  } catch {
    report(node('p', '会签请求 JSON 无法解析', 'error'));
    return;
  }
  const button = event.submitter || get('cs-form').querySelector('button.primary');
  if (button) button.disabled = true;
  report(node('p', '正在接收谱件与参考清单并裁决…', 'muted'));
  try {
    const result = await call('countersign', payload);
    renderResult(result);
  } catch (error) {
    report(errorMessage(error));
  } finally {
    if (button) button.disabled = false;
  }
}

async function verifyLast() {
  if (!lastCredential) {
    report(node('p', '请先提交一张会签单，再复核其凭据', 'error'));
    return;
  }
  report(node('p', '正在重做参考资格判断…', 'muted'));
  try {
    const result = await call('countersign_verify', {credential: lastCredential});
    const lines = [
      node('p', result.ok ? '凭据复核通过：摘要一致、参考资格与整单裁决均可重做' : '凭据复核发现差异',
        result.ok ? '' : 'error'),
      node('p', `摘要 ${result.digest_ok ? '一致' : '不符'} · 留证参考字节 ${result.vault_ok ? '全部匹配' : '存在问题'} · 整单重算 ${result.full_recompute_ok === null ? '未执行' : (result.full_recompute_ok ? '一致' : '不一致')}`),
    ];
    if (result.mismatches.length) {
      lines.push(table(['周期', '字段', '凭据', '重算'], result.mismatches.map(m =>
        [m.ordinal ?? '—', m.field, JSON.stringify(m.stored), JSON.stringify(m.recomputed)])));
    }
    report(...lines);
  } catch (error) {
    report(errorMessage(error));
  }
}

async function refreshSheets() {
  report(node('p', '正在读取会签台账…', 'muted'));
  try {
    const result = await call('sheets', {});
    if (!result.sheets.length) {
      report(node('p', '台账中还没有会签单', 'muted'));
      return;
    }
    const grid = table(['会签单', '台架', '停稳', '参考数', '会签周期', '暂缓', '成品指纹'],
      result.sheets.map(item => [
        node('code', item.sheet_id), item.fixture, `${item.interval_ms} ms`, item.reference_count,
        item.signed_ordinals.join(', ') || '—',
        item.suspended.map(s => `${s.ordinal}:${s.reasons.join('+')}`).join('；') || '—',
        item.artifact_id ? node('code', item.artifact_id.slice(0, 12)) : '—']));
    report(node('p', `共 ${result.sheets.length} 张会签单（按开单顺序）`), grid);
  } catch (error) {
    report(errorMessage(error));
  }
}

export function connectCountersign() {
  document.querySelectorAll('.cs-scripts button[data-script]').forEach(button => {
    button.addEventListener('click', () => loadScript(button.dataset.script));
  });
  get('cs-form').addEventListener('submit', submitForm);
  get('cs-verify').addEventListener('click', () => verifyLast().catch(error => report(errorMessage(error))));
  get('cs-sheets').addEventListener('click', () => refreshSheets().catch(error => report(errorMessage(error))));
}
