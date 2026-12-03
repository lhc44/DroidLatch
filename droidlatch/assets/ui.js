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
  copy.textContent = '复制链接';
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(input.value);
      copy.textContent = '已复制';
      setTimeout(() => { copy.textContent = '复制链接'; }, 1400);
    } catch {
      input.focus();
      input.select();
    }
  });
  input.parentElement.insertAdjacentElement('afterend', copy);
}
for (const form of document.querySelectorAll('form[data-confirm]')) {
  form.addEventListener('submit', event => {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
}

const total = document.querySelector('[data-total]');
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
  } catch {
    // The last verified values remain visible during a short network outage.
  } finally { checking = false; }
}, 5000);
