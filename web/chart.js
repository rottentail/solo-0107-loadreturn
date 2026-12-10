export function graph(canvas) {
  const context = canvas.getContext('2d');
  let rows = [];
  function paint() {
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scale);
    canvas.height = Math.round(height * scale);
    context.scale(scale, scale);
    const left = 58, right = width - 22, top = 13, bottom = height - 30;
    if (!rows.length) {
      context.fillStyle = '#575f50';
      context.font = '14px sans-serif';
      context.textAlign = 'center';
      context.fillText('载入通过核验的原件后显示读数', width / 2, height / 2);
      return;
    }
    const readings = rows.flatMap(row => row.slice(1));
    const low = Math.floor(Math.min(...readings) / 10) * 10;
    const high = Math.max(low + 10, Math.ceil(Math.max(...readings) / 10) * 10);
    const end = rows.at(-1)[0];
    const x = load => left + load / end * (right - left);
    const y = reading => bottom - (reading - low) / (high - low) * (bottom - top);
    context.font = '11px monospace';
    context.fillStyle = '#535c4c';
    context.strokeStyle = '#dce0d2';
    for (let i = 0; i <= 4; i++) {
      const value = Math.round(low + (high - low) * i / 4);
      context.beginPath(); context.moveTo(left, y(value)); context.lineTo(right, y(value)); context.stroke();
      context.textAlign = 'right'; context.fillText(String(value), left - 8, y(value) + 4);
    }
    for (let i = 0; i <= 4; i++) {
      const load = Math.round(end * i / 4);
      context.textAlign = 'center'; context.fillText(String(load), x(load), bottom + 16);
    }
    for (const [column, color] of [[1, '#406749'], [2, '#b5522c']]) {
      context.strokeStyle = color; context.lineWidth = 2;
      context.setLineDash(column === 2 ? [6, 3] : []);
      context.beginPath();
      rows.forEach((row, index) => {
        if (index === 0) context.moveTo(x(row[0]), y(row[column]));
        else context.lineTo(x(row[0]), y(row[column]));
      });
      context.stroke();
    }
    context.setLineDash([]);
  }
  new ResizeObserver(paint).observe(canvas);
  return next => {
    rows = next;
    canvas.setAttribute('aria-label', rows.length ? `载荷从 0 到 ${rows.at(-1)[0]}，共 ${rows.length} 档` : '尚无已核验周期');
    paint();
  };
}
