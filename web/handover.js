import {call, download, sample, selectedFile} from './wire.js';
import {get, node, table} from './views.js';

const STATUS_TEXT = {
  effective: ['有效', 'adopted'],
  withdrawn: ['已撤回', 'withdrawn'],
  superseded: ['已被替换', 'superseded'],
  applied: ['已生效', 'adopted'],
  awaiting_target: ['撤销先到·待对齐', 'pending'],
  valid: ['有效', 'adopted'],
  stale: ['引用已撤回·停用', 'withdrawn'],
  ready: ['原件依据', 'ready'],
  adopted: ['正式采用', 'adopted'],
  pending: ['悬置待补签', 'pending'],
  corroborating: ['读数相同旁证', 'corroborating'],
  base: ['原始件', 'base'],
};

function badge(value, kind) {
  const [text, cls] = STATUS_TEXT[value] || [value, kind || 'base'];
  return node('span', text, `badge ${cls}`);
}

function shortId(id) {
  return typeof id === 'string' && id.length > 16 ? `${id.slice(0, 12)}…${id.slice(-6)}` : id;
}

function codeCell(id) {
  const code = node('code', shortId(id));
  code.title = id;
  return code;
}

function idList(ids) {
  const wrap = node('span', undefined, 'id-list');
  ids.forEach((id, index) => {
    if (index) wrap.append(document.createTextNode(' '));
    wrap.append(codeCell(id));
  });
  return wrap;
}

function showError(container, message) {
  container.replaceChildren(node('p', message, 'error'));
}

function parsedDisputed() {
  const text = get('ho-disputed').value.trim();
  if (!text) return [];
  const values = text.split(/[,，\s]+/).filter(Boolean).map(Number);
  if (values.some(v => !Number.isInteger(v))) throw new Error('争议周期须为逗号分隔的整数');
  return values;
}

// ------------------------------------------------------------- 原始两份装载
const base = {items: [], names: []};
let retestContent = null;

function renderBaseList() {
  const list = get('ho-base-list');
  if (!base.items.length) {
    list.replaceChildren(node('li', '尚未装入原始两份', 'muted'));
    return;
  }
  list.replaceChildren(...base.names.map((name, index) => {
    const item = node('li');
    item.append(node('span', name));
    const remove = node('button', '移除');
    remove.type = 'button';
    remove.onclick = () => {
      base.items.splice(index, 1);
      base.names.splice(index, 1);
      renderBaseList();
    };
    item.append(remove);
    return item;
  }));
}

async function loadSynonyms() {
  const [r1, r2] = await Promise.all([sample('arbor-r1.lrq'), sample('arbor-r2.lrq')]);
  base.items = [r1, r2];
  base.names = ['arbor-r1.lrq（原样代）', 'arbor-r2.lrq（短差代）'];
  renderBaseList();
}

get('ho-load-synonyms').onclick = () => loadSynonyms().catch(error => showError(get('ho-sheet-view'), error.message));
get('ho-files').onchange = async event => {
  const files = [...event.target.files];
  for (const file of files) {
    base.items.push(await selectedFile(file));
    base.names.push(file.name);
  }
  event.target.value = '';
  renderBaseList();
};
get('ho-retest-file').onchange = async event => {
  const file = event.target.files[0];
  retestContent = file ? await selectedFile(file) : null;
};
get('ho-retest-sample').onchange = () => {
  retestContent = null;
  get('ho-retest-file').value = '';
};
renderBaseList();
loadSynonyms().catch(() => {});

// ------------------------------------------------------------- 视图渲染
function renderSheetView(container, sheet) {
  const rows = sheet.decision.map(d => [
    d.ordinal, badge(d.status), d.source === 'confirmation' ? '替换确认' : (d.source === 'original' ? '原始谱件' : '—'),
    d.confirmation_id ? codeCell(d.confirmation_id) : '—',
    d.original_id ? codeCell(d.original_id) : '—',
    d.reason ? {dispute_unresolved: '争议未决，待班长补签', original_missing: '缺原件'}[d.reason] || d.reason : '通过',
  ]);
  const counts = `合格 ${sheet.counts.ready + sheet.counts.adopted}（原件 ${sheet.counts.ready} · 采用复测 ${sheet.counts.adopted}）· 悬置 ${sheet.counts.pending}`;
  container.replaceChildren(
    node('p', `交接单 ${sheet.sheet_id} · ${sheet.fixture} · ${sheet.interval_ms}ms · 周期 ${sheet.range[0]}–${sheet.range[1]}`, 'muted'),
    node('p', counts),
    table(['周期', '裁决', '依据', '确认', '原件指纹', '说明'], rows),
  );
}

function renderProduct(container, result, title) {
  const handover = result.handover || {};
  const head = [
    node('p', title || '交班谱已复读成形', ''),
  ];
  if (result.issuance) {
    head[0].append(' · 交班单 ');
    head[0].append(result.issuance.issuance_id);
    head[0].append(' ');
    head[0].append(badge(result.issuance.state));
  }
  const included = node('p');
  included.append('收入周期：');
  for (const ordinal of handover.included || []) included.append(node('span', ` ${ordinal} `, 'chip adopted'));
  const blanks = node('p');
  blanks.append('留空周期：');
  if ((handover.blanks || []).length) {
    for (const blank of handover.blanks) blanks.append(node('span', ` ${blank.ordinal}（待补签） `, 'chip pending'));
  } else {
    blanks.append(node('span', ' 无 ', 'muted'));
  }
  const metricRows = (result.cycles || []).map(m => [m.ordinal, m.points, m.peak_gap, m.peak_load, m.zero_delta]);
  const basisRows = Object.values(handover.basis || {}).map(b => [
    b.ordinal, b.source === 'confirmation' ? '班长确认复测' : '原始谱件',
    b.confirmation_id ? codeCell(b.confirmation_id) : '—', codeCell(b.original_id),
  ]);
  const downloadButton = node('button', '下载可复读交班谱 .lrq', 'primary');
  downloadButton.type = 'button';
  downloadButton.onclick = () => download(result);
  container.replaceChildren(
    ...head, included, blanks,
    table(['周期', '档数', '最大回差', '极值载荷', '回零差'], metricRows),
    table(['周期', '成谱依据', '确认号', '原件指纹'], basisRows),
    downloadButton,
  );
}

async function refreshLedger() {
  const view = get('ho-ledger-view');
  const ledger = await call('handover/ledger', {});
  const root = node('div', undefined, 'ledger-grid');

  const gapBox = node('div', undefined, 'ledger-block');
  gapBox.append(node('h4', `待班长补签缺口（${ledger.gaps.length}）`));
  if (!ledger.gaps.length) {
    gapBox.append(node('p', '没有悬而未决的周期', 'muted'));
  } else {
    gapBox.append(table(['交接单', '周期', '原因', '需要动作'],
      ledger.gaps.map(g => [g.sheet_id, g.ordinal,
        g.reason === 'dispute_unresolved' ? '争议未决（确认均已撤回）' : g.reason,
        node('span', '班长补签', 'badge pending')])));
  }
  root.append(gapBox);

  const classBox = node('div', undefined, 'ledger-block');
  classBox.append(node('h4', '证据分类'));
  const classRows = [];
  const pushClass = (label, key, cls) => {
    for (const ref of ledger.classes[key] || []) {
      classRows.push([node('span', label, `badge ${cls}`), ref.sheet_id,
        ref.ordinal ?? '—', codeCell(ref.original_id),
        ref.confirmation_id ? codeCell(ref.confirmation_id) : (ref.issuance_id ? codeCell(ref.issuance_id) : '—')]);
    }
  };
  pushClass('正式采用', 'adopted', 'adopted');
  pushClass('读数相同旁证', 'corroborating', 'corroborating');
  pushClass('已撤回证据', 'withdrawn', 'withdrawn');
  pushClass('已被替换', 'superseded', 'superseded');
  classBox.append(table(['分类', '交接单', '周期', '原件指纹', '确认/单据'], classRows));
  const synBox = node('div', undefined, 'ledger-block');
  synBox.append(node('h4', `同义原件组（读数指纹相同、字节不同）（${ledger.synonym_groups.length}）`));
  synBox.append(table(['读数指纹', '原件指纹', '所属交接单'],
    ledger.synonym_groups.map(g => [codeCell(g.trace_id), idList(g.original_ids), g.sheet_ids.join('、')])));
  root.append(classBox, synBox);

  const docBox = node('div', undefined, 'ledger-block');
  docBox.append(node('h4', '单据状态'));
  const docRows = [
    ...ledger.sheets.map(s => ['交接单', s.sheet_id, `${s.fixture} ${s.range[0]}–${s.range[1]}`, `争议 ${s.disputed.join('、') || '无'}`, badge('valid')]),
    ...ledger.confirmations.map(c => ['替换确认', c.confirmation_id, `${c.sheet_id} · 周期 ${c.ordinal}`, `复测 ${shortId(c.retest_id)}${c.replaces ? ` · 替 ${c.replaces}` : ''}`, badge(c.state)]),
    ...ledger.revocations.map(r => ['撤回单', r.revocation_id, `指向 ${r.target}`, r.reason || '', badge(r.state)]),
    ...ledger.issuances.map(i => ['交班单', i.issuance_id, `${i.sheet_id} · 收入 ${i.included.join('/')}`, `谱件 ${shortId(i.spectrum_id)}`, badge(i.state)]),
  ];
  docBox.append(table(['类型', '单号', '范围/关联', '说明', '状态'], docRows));
  root.append(docBox);

  const origBox = node('div', undefined, 'ledger-block');
  origBox.append(node('h4', `原件台账（${ledger.originals.length} 件，可经留证取回复核）`));
  origBox.append(table(['原件指纹', '读数指纹', '台架/停稳', '周期', '可取回', '角色'],
    ledger.originals.map(o => {
      const roles = node('span', undefined, 'id-list');
      for (const role of o.roles || []) roles.append(badge(role, role === 'base' ? 'corroborating' : role));
      return [
        codeCell(o.original_id),
        o.trace_id ? codeCell(o.trace_id) : '—',
        o.retrievable ? `${o.fixture} / ${o.interval_ms}ms · v${o.version} · ${o.bytes}B` : '不可读',
        o.ordinals ? o.ordinals.join('、') : '—',
        o.retrievable ? node('span', '可查回', 'badge adopted') : node('span', o.error || '不可用', 'badge withdrawn'),
        roles,
      ];
    })));
  root.append(origBox);
  view.replaceChildren(root);
}

// ------------------------------------------------------------- 表单接线
function bindSubmit(formId, viewId, handler) {
  const form = get(formId);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const view = get(viewId);
    const button = form.querySelector('button[type="submit"]') || form.querySelector('button');
    if (button) button.disabled = true;
    try {
      await handler(view);
      await refreshLedger().catch(() => {});
    } catch (error) {
      showError(view, error.message);
    } finally {
      if (button) button.disabled = false;
    }
  });
}

bindSubmit('ho-receive', 'ho-sheet-view', async view => {
  if (!base.items.length) await loadSynonyms();
  const result = await call('handover/receive', {
    sheet_id: get('ho-sheet').value.trim() || undefined,
    first: Number(get('ho-first').value),
    last: Number(get('ho-last').value),
    disputed: parsedDisputed(),
    originals: base.items,
  });
  renderSheetView(view, result.sheet);
  get('ho-c-sheet').value = result.sheet.sheet_id;
  get('ho-a-sheet').value = result.sheet.sheet_id;
});

bindSubmit('ho-confirm', 'ho-confirm-view', async view => {
  const retest = retestContent || await sample(get('ho-retest-sample').value);
  const payload = {
    sheet_id: get('ho-c-sheet').value.trim(),
    ordinal: Number(get('ho-c-ordinal').value),
    retest,
    signer: get('ho-signer').value.trim() || '班长',
  };
  const cid = get('ho-c-id').value.trim();
  const replaces = get('ho-c-replaces').value.trim();
  const reason = get('ho-reason').value.trim();
  if (cid) payload.confirmation_id = cid;
  if (replaces) payload.replaces = replaces;
  if (reason) payload.reason = reason;
  const result = await call('handover/confirm', payload);
  const c = result.confirmation;
  view.replaceChildren(
    node('p', `确认 ${c.confirmation_id} · ${c.sheet_id} · 周期 ${c.ordinal}`, ''),
    node('p', '状态：'), badge(c.state),
    node('p', `采用复测原件 ${shortId(c.retest_id)}（读数指纹 ${shortId(c.retest_trace_id || '')}）`),
    c.replaces ? node('p', `替掉确认 ${c.replaces}`) : node('p', '首次确认，无被替确认'),
    c.conditions_match ? node('p', '台架与停稳条件一致', 'muted') : node('p', '复测台架/停稳与交接单不一致，撤回前请复核', 'error'),
  );
  get('ho-r-target').value = c.confirmation_id;
});

bindSubmit('ho-revoke', 'ho-revoke-view', async view => {
  const payload = {target: get('ho-r-target').value.trim()};
  const wid = get('ho-r-id').value.trim();
  const reason = get('ho-r-reason').value.trim();
  const by = get('ho-r-by').value.trim();
  if (wid) payload.revocation_id = wid;
  if (reason) payload.reason = reason;
  if (by) payload.by = by;
  const result = await call('handover/revoke', payload);
  const r = result.revocation;
  view.replaceChildren(
    node('p', `撤回单 ${r.revocation_id} → ${r.target}`),
    node('p', '接收状态：'), badge(r.state),
    r.confirmation_state ? node('p', `所指确认当前状态：${STATUS_TEXT[r.confirmation_state]?.[0] || r.confirmation_state}`)
      : node('p', '所指确认尚未到达，撤回单已挂起；确认补齐后自动一致裁决。', 'muted'),
  );
});

bindSubmit('ho-use', 'ho-product-view', async view => {
  const result = await call('handover/use', {issuance_id: get('ho-use-id').value.trim()});
  renderProduct(view, result, `旧交班单 ${result.issuance.issuance_id} 核验通过，已精确取回复读`);
});

get('ho-assemble').onclick = async () => {
  const view = get('ho-product-view');
  try {
    const result = await call('handover/assemble', {
      sheet_id: get('ho-a-sheet').value.trim(), version: Number(get('ho-version').value),
    });
    renderProduct(view, result, '当前有效确认裁决形成的交班谱');
  } catch (error) {
    showError(view, error.message);
  }
};

get('ho-issue').onclick = async () => {
  const view = get('ho-product-view');
  try {
    const payload = {sheet_id: get('ho-a-sheet').value.trim(), version: Number(get('ho-version').value)};
    const iid = get('ho-i-id').value.trim();
    if (iid) payload.issuance_id = iid;
    const result = await call('handover/issue', payload);
    renderProduct(view, result, '交班单已签发，谱件已复读并留证');
    get('ho-use-id').value = result.issuance.issuance_id;
  } catch (error) {
    showError(view, error.message);
  }
};

get('ho-ledger-refresh').onclick = () => refreshLedger().catch(error => showError(get('ho-ledger-view'), error.message));
refreshLedger().catch(error => {
  get('ho-ledger-view').replaceChildren(node('p', `台账暂不可读：${error.message}`, 'error'));
});
