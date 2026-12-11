import {call, sample, selectedFile} from './wire.js';
import {facts, get, metrics, node, notice, report, table} from './views.js';
import {graph} from './chart.js';
import {connect} from './actions.js';
import {connectCountersign} from './countersign.js';

const plot = graph(get('chart'));
let serial = 0;
let readingSerial = 0;
let active;

async function read() {
  if (!active) return;
  const ticket = ++readingSerial;
  const snapshot = active;
  const ordinal = Number(get('cycle').value);
  const result = await call('read', {content: snapshot.content, ordinal});
  if (ticket !== readingSerial || snapshot !== active) return;
  plot(result.points);
  metrics(snapshot.inspection.cycles.find(cycle => cycle.ordinal === ordinal));
  const details = node('details');
  details.append(node('summary', `周期 ${ordinal} · 原始档位`), table(['载荷', '加载', '卸载'], result.points));
  report(details);
}

const desk = {
  busy: false,
  content() {
    if (!active) throw new Error('请先载入通过核验的谱件');
    return active.content;
  },
  async load(data, label) {
    const ticket = ++serial;
    active = null;
    get('cycle').disabled = true;
    get('cycle').replaceChildren();
    plot([]);
    metrics();
    facts();
    report(node('p', '正在读取原件', 'muted'));
    notice('正在核验…');
    try {
      const content = await data;
      const inspection = await call('inspect', {content});
      if (ticket !== serial) return;
      active = {content, inspection};
      facts(inspection);
      for (const cycle of inspection.cycles) {
        const option = node('option', cycle.ordinal);
        option.value = cycle.ordinal;
        get('cycle').append(option);
      }
      get('cycle').disabled = false;
      notice(`${label} · 已核验 ${inspection.cycles.length} 个周期`);
      await read();
    } catch (error) {
      if (ticket !== serial) return;
      notice(error.message, true);
      report(node('p', error.message, 'error'));
    }
  },
};
connect(desk);
connectCountersign();
get('example').onclick = () => desk.load(sample(get('sample').value), '合成原件');
get('original').onchange = event => {
  const file = event.target.files[0];
  if (file) desk.load(selectedFile(file), file.name);
  event.target.value = '';
};
get('cycle').onchange = () => read().catch(error => report(node('p', error.message, 'error')));
fetch('examples/arbor-main.json').then(response => {
  if (!response.ok) throw new Error('源表暂不可读');
  return response.text();
}).then(text => { if (!get('source').value) get('source').value = text; }).catch(() => {});
desk.load(sample('arbor-r2.lrq'), '合成原件');
