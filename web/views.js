export const get = id => document.getElementById(id);
export const numeric = id => get(id).valueAsNumber;

export function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

export function table(headers, rows) {
  const grid = node('table');
  const header = grid.createTHead().insertRow();
  for (const text of headers) {
    const cell = node('th', text);
    cell.scope = 'col';
    header.append(cell);
  }
  const body = grid.createTBody();
  for (const row of rows) {
    const target = body.insertRow();
    for (const cell of row) target.insertCell().append(cell instanceof Node ? cell : String(cell));
  }
  return grid;
}

export function facts(inspection) {
  const data = inspection ? [inspection.fixture, inspection.version === 1 ? '原样代' : '短差代', `${inspection.interval_ms} ms`] : ['—', '—', '—'];
  const labels = ['台架代号', '谱代', '停稳时间'];
  get('facts').replaceChildren(...data.map((value, index) => {
    const row = node('div');
    row.append(node('dt', labels[index]), node('dd', value));
    return row;
  }));
}

export function metrics(cycle) {
  const rows = cycle ? [['记录档数', cycle.points], ['最大回差', cycle.peak_gap], ['回零差', cycle.zero_delta]] : [['记录档数', '—'], ['最大回差', '—'], ['回零差', '—']];
  get('metrics').replaceChildren(...rows.map(([label, value]) => {
    const entry = node('div');
    entry.append(node('small', label), node('b', value));
    return entry;
  }));
}

export function report(...elements) {
  const section = node('div', undefined, 'report-inner');
  section.append(...elements);
  get('report').replaceChildren(section);
}

export function notice(text, failed = false) {
  const message = get('notice');
  message.textContent = text;
  message.classList.toggle('failed', failed);
}
