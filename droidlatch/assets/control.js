'use strict';

const panel = document.querySelector('[data-phone-control]');
if (panel) {
  const img = panel.querySelector('[data-phone-image]');
  const select = panel.querySelector('[data-phone-device]');
  const status = panel.querySelector('[data-phone-status]');
  const refresh = panel.querySelector('[data-refresh-screen]');
  const auto = panel.querySelector('[data-auto-screen]');
  const authorize = panel.querySelector('[data-request-authorization]');
  const pairing = panel.querySelector('[data-native-pair]');
  const pairingCode = panel.querySelector('[data-pairing-code]');
  const pair = panel.querySelector('[data-pair-adb]');
  const video = panel.querySelector('[data-toggle-video]');
  const mode = panel.querySelector('[data-phone-mode]');
  const videoSupported = panel.dataset.videoEnabled === '1';
  let objectURL, pictured, start, busy = false;
  let videoOn = false, wantVideo = videoSupported, renew, heartbeat, view;
  video.hidden = !videoSupported;

  function leaseRequest(current, operation) {
    return fetch('/control/video/lease', {
      method: 'POST', credentials: 'same-origin', keepalive: operation === 'stop',
      body: new URLSearchParams({csrf: panel.dataset.csrf, device: current.device, view: current.id, operation}),
    });
  }

  function stopVideo() {
    clearTimeout(renew);
    clearInterval(heartbeat);
    const previous = view;
    view = undefined;
    if (previous) leaseRequest(previous, 'stop').catch(() => {});
    if (videoOn) clearScreen();
    videoOn = false;
    panel.classList.remove('is-streaming');
    mode.textContent = '按需截图';
    video.textContent = '开启实时画面';
    video.setAttribute('aria-pressed', 'false');
  }

  function startVideo() {
    if (!videoSupported || !select.value || document.hidden) return;
    stopVideo();
    clearScreen();
    videoOn = true;
    panel.classList.add('is-streaming');
    auto.checked = false;
    mode.textContent = '实时 · 静音';
    video.textContent = '停止实时画面';
    video.setAttribute('aria-pressed', 'true');
    status.textContent = '正在打开手机实时画面…';
    img.hidden = false;
    const current = view = {
      device: select.value, id: Date.now().toString(36) + '_' + Math.random().toString(36).slice(2),
    };
    img.src = '/control/video?' + new URLSearchParams({device: current.device, view: current.id});
    heartbeat = setInterval(async () => {
      if (view !== current || document.hidden) return;
      try {
        const res = await leaseRequest(current, 'renew');
        // Avoid a late response turning off a new stream after a device switch.
        if (view === current && res.status === 409) {
          wantVideo = false;
          stopVideo();
          status.textContent = '实时画面已释放；需要时可重新开启。';
        }
      } catch (_error) { /* backend idle deadline closes the capture on network loss */ }
    }, 4000);
    // Android screenrecord runs for a bounded interval. Start a fresh session only while visible.
    renew = setTimeout(() => { if (wantVideo) startVideo(); }, 122000);
  }

  img.addEventListener('load', () => {
    if (videoOn && status.textContent === '正在打开手机实时画面…') {
      status.textContent = '正在显示实时画面（静音）。要在画面上点按，请切换到截图。';
    }
  });
  img.addEventListener('error', () => {
    if (!videoOn) return;
    wantVideo = false;
    stopVideo();
    status.textContent = '手机未返回实时画面，可重试或使用「刷新截图」。';
  });
  video.addEventListener('click', () => {
    if (videoOn) {
      wantVideo = false;
      stopVideo();
      status.textContent = '已停止实时画面。';
    } else if (!select.value) {
      status.textContent = '请先选择一台手机。';
    } else {
      wantVideo = true;
      startVideo();
    }
  });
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
    if (select.value !== id || videoOn) return;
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
    if (!id) {
      status.textContent = '请先选择一台手机。';
      return;
    }
    busy = true;
    status.textContent = op === 'pair-adb' ? '正在与手机配对…' :
      (op === 'request-authorization' ? '正在向手机请求授权…' : (op ? '正在操作…' : '正在截图…'));
    let paired = false;
    try {
      if (op) {
        const response = await fetch('/control/input', {
          method: 'POST', credentials: 'same-origin',
          body: new URLSearchParams({device: id, operation: op, csrf: panel.dataset.csrf, ...extra}),
        });
        if (!response.ok) throw await errorFor(response);
        if (op === 'request-authorization') {
          const result = await response.json();
          if (!result.authorized && select.value === id) {
            auto.checked = false;
            status.textContent = '请解锁手机，在「允许 USB 调试」弹窗点允许，然后刷新截图。';
            return;
          }
        }
        if (op === 'pair-adb') paired = (await response.json()).paired === true;
        await new Promise(resolve => setTimeout(resolve, 260));
      }
      if (select.value === id && !videoOn) await capture(id);
      else if (select.value === id && videoOn) status.textContent = '操作已发送，实时画面继续播放。';
    } catch (error) {
      if (select.value === id) {
        auto.checked = false;
        if (!videoOn) clearScreen();
        status.textContent = paired ? '配对已成功，截图还未就绪。请等手机桥接恢复后再点「刷新截图」。' : error.message;
      }
    } finally {
      busy = false;

    }
  }
  refresh.addEventListener('click', () => {
    wantVideo = false;
    stopVideo();
    perform(null);
  });
  authorize.addEventListener('click', () => perform('request-authorization'));
  function submitPair() {
    if (busy || pairing.hidden) return;
    const code = pairingCode.value.trim();
    if (!/^[0-9]{6}$/.test(code)) {
      status.textContent = '请输入手机弹窗里的 6 位配对码。';
      pairingCode.focus();
      return;
    }
    pairingCode.value = '';
    perform('pair-adb', {pairing_code: code});
  }
  pair.addEventListener('click', submitPair);
  pairingCode.addEventListener('keydown', event => {
    if (event.key === 'Enter') { event.preventDefault(); submitPair(); }
  });
  function updateAuthorizationButton() {
    const option = select.selectedOptions[0];
    authorize.hidden = option?.dataset.legacy !== '1';
    pairing.hidden = option?.dataset.pair !== '1';
    pairingCode.value = '';
    pairing.open = !pairing.hidden && location.hash === '#pair';
  }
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
    if (videoOn || busy || !event.isPrimary || !img.naturalWidth || pictured !== select.value) return;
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
  select.addEventListener('change', () => {
    auto.checked = false;
    updateAuthorizationButton();
    stopVideo();
    clearScreen();
    if (wantVideo) startVideo();
    else status.textContent = '已切换手机。按「刷新截图」读取新画面。';
  });
  auto.addEventListener('change', () => {
    if (!auto.checked) return;
    wantVideo = false;
    stopVideo();
    perform(null);
  });
  setInterval(() => {
    if (auto.checked && !document.hidden && select.value) perform(null);
  }, 4000);
  updateAuthorizationButton();
  auto.checked = false;
  if (wantVideo) startVideo();
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) stopVideo();
    else if (wantVideo) startVideo();
  });
  window.addEventListener('pagehide', () => {
    auto.checked = false;
    stopVideo();
    clearScreen();
  });
}
