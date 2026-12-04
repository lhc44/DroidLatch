'use strict';

const receiver = document.querySelector('[data-fragment]');
if (receiver && window.location.hash) {
  const raw = window.location.hash.slice(1);
  if (/^[A-Za-z0-9_-]{30,60}$/.test(raw) && !receiver.value) receiver.value = raw;
  history.replaceState(null, '', window.location.pathname);
}

for (const input of document.querySelectorAll('input[data-copy]')) {
  const copy = document.createElement('button');
  copy.type = 'button';
  copy.className = 'ghost copy';
  const label = input.dataset.copyLabel || '复制链接';
  copy.textContent = label;
  copy.addEventListener('click', async () => {
    let copied = false;
    try {
      await navigator.clipboard.writeText(input.value);
      copied = true;
    } catch {
      input.focus();
      input.select();
      try { copied = document.execCommand('copy'); } catch { /* manual copy still works */ }
    }
    copy.textContent = copied ? '已复制' : '已选中，按 Ctrl+C';
    setTimeout(() => { copy.textContent = label; }, 2000);
  });
  input.parentElement.insertAdjacentElement('afterend', copy);
}
for (const form of document.querySelectorAll('form[data-confirm]')) {
  form.addEventListener('submit', event => {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
}

const total = document.querySelector('[data-total]');
const states = {unknown: '等待首次检查', online: 'ADB 可达', offline: 'ADB 不可达'};
const deviceRows = document.querySelectorAll('[data-device]');
const date = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeStyle: 'short'});
const seenText = epoch => epoch ? date.format(new Date(epoch * 1000)) : '无记录';
for (const time of document.querySelectorAll('[data-seen]')) time.textContent = seenText(Number(time.dataset.epoch));
let checking = false;
if (total) setInterval(async () => {
  if (document.hidden || checking) return;
  checking = true;
  try {
    const rsp = await fetch('/live', {cache: 'no-store', credentials: 'same-origin'});
    if (!rsp.ok) return;
    const live = await rsp.json();
    total.textContent = Object.values(live.connections).reduce((sum, n) => sum + n, 0);
    for (const label of document.querySelectorAll('[data-grant]')) {
      const id = label.dataset.grant;
      const count = live.connections[id];
      label.textContent = count !== undefined ? count + ' 条连接'
        : live.errors.includes(Number(id)) ? '通道错误' : '入口未开';
      label.classList.toggle('on', count > 0);
    }
    for (const row of deviceRows) {
      const info = live.devices[row.dataset.device];
      if (!info) continue;
      const badge = row.querySelector('[data-device-state]');
      badge.textContent = states[info.state];
      badge.classList.toggle('on', info.state === 'online');
      row.querySelector('[data-seen]').textContent = seenText(info.last_seen);
    }
  } catch {
    // A dashboard outage is not a fresh connectivity observation.
  } finally { checking = false; }
}, 5000);
