const maximum = 320 * 1024;

export async function call(operation, data = {}) {
  const response = await fetch(`api/${operation}`, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
  });
  if (response.status === 503) throw new Error('工位正在处理其他原件，请稍候重试');
  const value = await response.json();
  if (!response.ok) {
    const {message, offset} = value.error;
    throw new Error(offset === undefined ? message : `${message}（字节 ${offset}）`);
  }
  return value;
}

function asText(bytes) {
  if (bytes.byteLength > maximum) throw new Error('原件超过 320 KiB');
  let text = '';
  for (let start = 0; start < bytes.length; start += 8192) {
    text += String.fromCharCode(...bytes.subarray(start, start + 8192));
  }
  return btoa(text);
}

export async function sample(name) {
  const response = await fetch(`examples/${name}`);
  if (!response.ok) throw new Error('无法载入合成原件');
  return asText(new Uint8Array(await response.arrayBuffer()));
}

export async function selectedFile(file) {
  if (file.size > maximum) throw new Error('原件超过 320 KiB');
  return asText(new Uint8Array(await file.arrayBuffer()));
}

export function download(value) {
  const bytes = Uint8Array.from(atob(value.content), character => character.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], {type: 'application/octet-stream'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = `${value.fixture}-${value.original_id.slice(0, 12)}.lrq`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function downloadOrder(orderB64, filename) {
  const bytes = Uint8Array.from(atob(orderB64), character => character.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], {type: 'application/json;charset=utf-8'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename || 'cycle-change.lrco';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function orderFileText(file) {
  if (file.size > 64 * 1024) throw new Error('更改单超过 64 KiB，不是合规单据');
  return file.text();
}
