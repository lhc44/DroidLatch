'use strict';

const receiver = document.querySelector('[data-fragment]');
if (receiver && window.location.hash) {
  const raw = window.location.hash.slice(1);
  if (/^[A-Za-z0-9_-]{30,60}$/.test(raw) && !receiver.value) receiver.value = raw;
  history.replaceState(null, '', window.location.pathname);
}

function copyViaSelection(value) {
  const field = document.createElement('textarea');
  field.value = value;
  field.readOnly = true;
  Object.assign(field.style, {position: 'fixed', inset: '0 auto auto 0', opacity: '0'});
  (document.querySelector('dialog[open]') || document.body).append(field);
  try {
    field.focus({preventScroll: true});
    field.select();
    field.setSelectionRange(0, value.length);
    return document.execCommand('copy') === true;
  } catch {
    return false;
  } finally {
    field.remove();
  }
}

async function copyValue(button, value, field) {
  const label = button.dataset.copyOriginal ||= button.textContent;
  if (!button.copyLayout) {
    button.copyLayout = [button.style.inlineSize, button.style.boxSizing, button.style.flexShrink];
    const width = button.getBoundingClientRect().width;
    if (width > 0) {
      button.style.inlineSize = width + 'px';
      button.style.boxSizing = 'border-box';
      button.style.flexShrink = '0';
    }
  }
  let ok = false;
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(value); ok = true; } catch { /* use selection */ }
  }
  if (!ok) ok = copyViaSelection(value);
  if (ok) {
    button.focus({preventScroll: true});
    button.textContent = '已复制';
  } else if (field) {
    field.focus({preventScroll: true});
    field.select();
    button.textContent = '请手动复制';
  } else {
    window.prompt('浏览器不允许自动复制，请手动复制', value);
  }
  clearTimeout(button.copyTimer);
  button.copyTimer = setTimeout(() => {
    button.textContent = label;
    [button.style.inlineSize, button.style.boxSizing, button.style.flexShrink] = button.copyLayout;
    delete button.copyLayout;
  }, 2200);
}
for (const field of document.querySelectorAll('input[data-copy], textarea[data-copy]')) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'ghost copy';
  button.textContent = field.dataset.copyLabel || '复制链接';
  button.addEventListener('click', () => copyValue(button, field.value, field));
  field.parentElement.insertAdjacentElement('afterend', button);
}
for (const button of document.querySelectorAll('button[data-copy-text]')) {
  button.addEventListener('click', () => copyValue(button, button.dataset.copyText));
}
for (const form of document.querySelectorAll('form[data-confirm]')) {
  form.addEventListener('submit', event => {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
}

for (const button of document.querySelectorAll('button[data-refresh-requests]')) {
  button.addEventListener('click', () => {
    history.replaceState(null, '', '/#requests');
    window.location.reload();
  });
}

const total = document.querySelector('[data-total]');
const states = {unknown: '等待首次检查', online: 'ADB 可达', offline: 'ADB 不可达', paused: '已暂停远程访问'};
const deviceRows = document.querySelectorAll('[data-device]');
const date = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeStyle: 'medium'});
const seenText = epoch => epoch ? date.format(new Date(epoch * 1000)) : '无记录';
for (const time of document.querySelectorAll('[data-seen], [data-checked-time]')) time.textContent = seenText(Number(time.dataset.epoch));
function updateDevice(row, info) {
  const check = Number(info.checked_at) || 0;
  if (info.state !== 'paused' && check < Number(row.dataset.checked || 0)) return;
  if (check) row.dataset.checked = check;
  row.dataset.status = info.state;
  const badge = row.querySelector('[data-device-state]');
  badge.textContent = states[info.state];
  badge.classList.toggle('on', info.state === 'online');
  row.querySelector('[data-seen]').textContent = seenText(info.last_seen);
  row.querySelector('[data-checked-time]').textContent = seenText(check / 1000);
  const button = row.querySelector('[data-refresh-device]');
  if (button && !button.dataset.busy) button.disabled = info.state === 'paused';
}
for (const row of deviceRows) {
  row.dataset.checked = Math.round((Number(row.querySelector('[data-checked-time]').dataset.epoch) || 0) * 1000);
  const button = row.querySelector('[data-refresh-device]');
  const message = row.querySelector('[data-probe-message]');
  if (!button) continue;
  button.addEventListener('click', async () => {
    if (button.disabled) return;
    button.dataset.busy = '1';
    button.disabled = true;
    message.textContent = '正在检测…';
    try {
      const rsp = await fetch('/device/probe', {
        method: 'POST', credentials: 'same-origin',
        body: new URLSearchParams({device: row.dataset.device, csrf: button.dataset.csrf}),
      });
      const result = await rsp.json();
      if (!rsp.ok) throw new Error(result.error || '状态检测失败');
      updateDevice(row, result.device);
      message.textContent = '已检测';
    } catch (error) {
      message.textContent = error.message;
    } finally {
      delete button.dataset.busy;
      button.disabled = row.dataset.status === 'paused';
    }
  });
}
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
      updateDevice(row, info);
    }
    const reqSection = document.getElementById('requests');
    const reqAlert = document.querySelector('[data-pending-alert]');
    if (reqSection && reqAlert && typeof live.pending === 'number') {
      const shown = Number(reqSection.dataset.pendingCount || 0);
      if (live.pending > shown) {
        reqAlert.textContent = `收到新的访问申请（当前共 ${live.pending} 条待审批），请点「刷新审批」查看。`;
        reqAlert.hidden = false;
      } else {
        reqAlert.hidden = true;
      }
    }
  } catch {
    // A dashboard outage is not a fresh connectivity observation.
  } finally { checking = false; }
}, 5000);
