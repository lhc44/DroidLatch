'use strict';

const panel = document.querySelector('[data-phone-control]');
if (panel) {
  const img = panel.querySelector('[data-phone-image]');
  const select = panel.querySelector('[data-phone-device]');
  const status = panel.querySelector('[data-phone-status]');
  const refresh = panel.querySelector('[data-refresh-screen]');
  let objectURL, pictured, start, busy = false;
  function clearScreen() {
    start = pictured = undefined;
    img.hidden = true;
    img.removeAttribute('src');
    if (objectURL) URL.revokeObjectURL(objectURL);
    objectURL = undefined;
  }
  async function errorFor(response) {
    try { return new Error((await response.json()).error || '请求未完成'); }
    catch { return new Error('请求未完成'); }
  }
  async function capture(id) {
    const response = await fetch('/control/screen?device=' + encodeURIComponent(id), {
      credentials: 'same-origin', cache: 'no-store',
    });
    if (!response.ok) throw await errorFor(response);
    const blob = await response.blob();
    if (select.value !== id) return;
    clearScreen();
    objectURL = URL.createObjectURL(blob);
    pictured = id;
    img.src = objectURL;
    img.hidden = false;
    status.textContent = '已刷新，可以在画面上点击或滑动。';
  }
  async function perform(op, extra = {}) {
    if (busy) return;
    const id = select.value;
    busy = true;
    status.textContent = op ? '正在操作…' : '正在截图…';
    try {
      if (op) {
        const response = await fetch('/control/input', {
          method: 'POST', credentials: 'same-origin',
          body: new URLSearchParams({device: id, operation: op, csrf: panel.dataset.csrf, ...extra}),
        });
        if (!response.ok) throw await errorFor(response);
        await new Promise(resolve => setTimeout(resolve, 260));
      }
      if (select.value === id) await capture(id);
    } catch (error) {
      clearScreen();
      status.textContent = error.message;
    } finally { busy = false; }
  }
  refresh.addEventListener('click', () => perform(null));
  for (const button of panel.querySelectorAll('[data-phone-key]')) {
    button.addEventListener('click', () => perform(button.dataset.phoneKey));
  }
  function point(event) {
    const r = img.getBoundingClientRect();
    const x = Math.min(img.naturalWidth - 1, Math.max(0, Math.round((event.clientX - r.left) * img.naturalWidth / r.width)));
    const y = Math.min(img.naturalHeight - 1, Math.max(0, Math.round((event.clientY - r.top) * img.naturalHeight / r.height)));
    return {x, y};
  }
  img.addEventListener('pointerdown', event => {
    if (busy || !event.isPrimary || !img.naturalWidth || pictured !== select.value) return;
    event.preventDefault();
    start = {...point(event), px: event.clientX, py: event.clientY, id: event.pointerId, time: performance.now()};
    img.setPointerCapture(event.pointerId);
  });
  img.addEventListener('pointerup', event => {
    if (!start || start.id !== event.pointerId || pictured !== select.value) return;
    const a = start;
    start = undefined;
    const b = point(event);
    if (Math.hypot(event.clientX - a.px, event.clientY - a.py) < 12) perform('tap', {x:a.x, y:a.y});
    else perform('swipe', {x:a.x, y:a.y, x2:b.x, y2:b.y,
      duration:Math.min(900, Math.max(80, Math.round(performance.now() - a.time)))});
  });
  img.addEventListener('pointercancel', () => { start = undefined; });
  select.addEventListener('change', () => { clearScreen(); status.textContent = '点击「刷新截图」读取手机画面。'; });
  window.addEventListener('pagehide', clearScreen);
}
