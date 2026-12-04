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
  const quality = panel.querySelector('[data-video-quality]');
  const custom = panel.querySelector('[data-custom-quality]');
  const bitrate = panel.querySelector('[data-video-bitrate]');
  const applyBitrate = panel.querySelector('[data-apply-bitrate]');
  let customValue = 300;
  function selectedBitrate() {
    const value = Math.round(bitrate.valueAsNumber * 1000);
    return bitrate.validity.valid && value >= 10 && value <= 600 ? value : null;
  }
  try {
    const remembered = localStorage.getItem('droidlatch-video-quality');
    if (Array.from(quality.options).some(o => o.value === remembered)) quality.value = remembered;
    const saved = Number(localStorage.getItem('droidlatch-custom-kbps'));
    if (Number.isInteger(saved) && saved >= 10 && saved <= 600 && saved % 10 === 0) {
      customValue = saved;
      bitrate.value = (saved / 1000).toFixed(2);
    }
  } catch { /* private browsing may deny storage */ }
  custom.hidden = quality.value !== 'custom';
  const resume = panel.querySelector('[data-resume-video]');
  const input = panel.querySelector('[data-phone-input]');
  let feedbackTimer;
  function inputFeedback(message, quiet = false) {
    clearTimeout(feedbackTimer);
    input.textContent = message;
    input.hidden = !message;
    if (quiet) feedbackTimer = setTimeout(() => { input.hidden = true; }, 1500);
  }
  const movie = panel.querySelector('[data-live-video]');
  const clipboard = panel.querySelector('[data-live-clipboard]');
  const clipboardText = panel.querySelector('[data-clipboard-text]');
  const screenTitle = panel.querySelector('[data-screen-title]');
  const screenCaption = panel.querySelector('[data-screen-caption]');
  const mediaAvailable = typeof MediaSource !== 'undefined' &&
    ['avc1.42e01e', 'avc1.4d401f', 'avc1.640028'].some(codec =>
      MediaSource.isTypeSupported('video/mp4; codecs="' + codec + '"'));
  const videoSupported = panel.dataset.videoEnabled === '1' && mediaAvailable;
  let objectURL, pictured, start, busy = false, screenshotRequest;
  let videoOn = false, heartbeat, view, resumeDevice, retries = 0, pendingStop;
  if (!videoSupported) {
    status.textContent = panel.dataset.videoEnabled === '1'
      ? '此浏览器不能播放实时视频，可用 Chrome、Edge 或改用截图。'
      : '服务端未启用实时画面，仍可使用截图。';
  }

  function leaseRequest(current, operation) {
    return fetch('/control/video/lease', {
      method: 'POST', credentials: 'same-origin', keepalive: operation === 'stop',
      body: new URLSearchParams({csrf: panel.dataset.csrf, device: current.device, view: current.id, operation}),
    });
  }

  function stopVideo() {
    clearInterval(heartbeat);
    if (screenshotRequest) screenshotRequest.abort();
    const previous = view;
    view = undefined;
    videoOn = false;
    if (previous) {
      clearTimeout(previous.deadline);
      clearTimeout(previous.frameCheck);
      if (previous.frameCallback !== undefined) movie.cancelVideoFrameCallback(previous.frameCallback);
      previous.abort.abort();
      movie.pause();
      movie.removeAttribute('src');
      movie.load();
      if (previous.url) URL.revokeObjectURL(previous.url);
      pendingStop = leaseRequest(previous, 'stop').catch(() => {});
    }
    movie.hidden = true;
    movie.playbackRate = 1;
    resume.hidden = true;
    inputFeedback("");
    clipboard.hidden = true;
    clipboard.open = false;
    clipboardText.value = '';
    start = undefined;
    panel.classList.remove('is-streaming');
    screenTitle.textContent = '尚未显示手机画面';
    screenCaption.textContent = '点「开启实时画面」或「刷新截图」。';
    mode.textContent = '按需截图';
    video.textContent = '开启实时画面';
    video.setAttribute('aria-pressed', 'false');
  }

  function mediaEvent(target, type, signal) {
    return new Promise((resolve, reject) => {
      if (signal.aborted) { reject(new Error('已停止')); return; }
      function finish(ok) {
        target.removeEventListener(type, done);
        target.removeEventListener('error', fail);
        signal.removeEventListener('abort', fail);
        if (ok) resolve();
        else reject(new Error('浏览器无法播放实时画面'));
      }
      const done = () => finish(true), fail = () => finish(false);
      target.addEventListener(type, done, {once:true});
      target.addEventListener('error', fail, {once:true});
      signal.addEventListener('abort', fail, {once:true});
    });
  }

  function avcMime(bytes) {
    for (let i = 4; i + 8 < bytes.length; i++) {
      if (bytes[i] === 97 && bytes[i+1] === 118 && bytes[i+2] === 99 &&
          bytes[i+3] === 67 && bytes[i+4] === 1) {
        const profile = Array.from(bytes.subarray(i+5, i+8), n => n.toString(16).padStart(2, '0')).join('');
        return 'video/mp4; codecs="avc1.' + profile + '"';
      }
    }
    return null;
  }

  function failVideo(current, message) {
    if (view !== current) return;
    stopVideo();
    status.textContent = message + ' 正在改用截图…';
    screenTitle.textContent = '实时画面暂不可用';
    screenCaption.textContent = '正在读取手机截图…';
    const id = current.device;
    capture(id, message + ' 已切换到截图。').catch(error => {
      if (select.value !== id || videoOn) return;
      screenTitle.textContent = '手机没有返回画面';
      screenCaption.textContent = error.message + ' 可以点「刷新截图」再试。';
      status.textContent = message + ' 截图失败：' + error.message;
    });
  }

  function recoverVideo(current, message, reconnect = false) {
    if (view !== current) return;
    if (reconnect && current.ready && !document.hidden && retries < 1) {
      retries++;
      startVideo();
      status.textContent = message + ' 正在重连；刚才的操作不会自动重发。';
    } else {
      failVideo(current, message);
    }
  }

  async function receiveVideo(current) {
    const signal = current.abort.signal;
    const media = new MediaSource();
    current.url = URL.createObjectURL(media);
    const opened = mediaEvent(media, 'sourceopen', signal);
    // In case the fetch fails first, do not lose the abort event as an unhandled rejection.
    opened.catch(() => {});
    movie.src = current.url;
    const query = new URLSearchParams({device:current.device, view:current.id, profile:current.profile});
    if (current.profile === 'custom') query.set('kbps', String(current.kbps));
    const response = await fetch('/control/video?' + query, {
      credentials: 'same-origin', cache: 'no-store', signal,
    });
    if (!response.ok) throw await errorFor(response);
    if (!response.body) throw new Error('浏览器不支持实时视频');
    if (!response.headers.get('Content-Type')?.startsWith('video/mp4'))
      throw new Error('没有收到视频，请刷新控制页后重新登录。');
    const reader = response.body.getReader();
    let init = new Uint8Array(), mime = null;
    while (!mime) {
      const part = await reader.read();
      if (part.done || init.length + part.value.length > 1048576) throw new Error('实时视频头无效');
      const merged = new Uint8Array(init.length + part.value.length);
      merged.set(init); merged.set(part.value, init.length);
      init = merged; mime = avcMime(init);
    }
    await opened;
    if (!MediaSource.isTypeSupported(mime)) throw new Error('这个浏览器无法解码手机的 H.264 视频');
    const buffer = media.addSourceBuffer(mime);
    async function append(bytes) {
      const update = mediaEvent(buffer, 'updateend', signal);
      update.catch(() => {});
      buffer.appendBuffer(bytes);
      await update;
    }
    await append(init);
    const ready = mediaEvent(movie, 'playing', signal);
    ready.then(() => {
      if (view === current) {
        clearTimeout(current.deadline);
        current.ready = true;
        if (typeof movie.requestVideoFrameCallback === 'function') {
          const observe = (_now, info) => {
            if (view !== current) return;
            current.presented = info.presentedFrames;
            current.frameCallback = movie.requestVideoFrameCallback(observe);
          };
          current.frameCallback = movie.requestVideoFrameCallback(observe);
        }
        movie.hidden = false;
        movie.controls = false;
        resume.hidden = true;
        panel.classList.add('is-streaming');
        mode.textContent = '实时 · 静音';
        status.textContent = '实时画面已连接（静音），可直接点击或滑动。';
        clipboard.hidden = false;
      }
    }).catch(() => {});
    movie.hidden = false;
    movie.play().catch(() => {
      if (view === current) {
        movie.hidden = false;
        panel.classList.add('is-streaming');
        resume.hidden = false;
        status.textContent = '请点上方「播放实时画面」。';
      }
    });
    while (!signal.aborted) {
      const part = await reader.read();
      if (part.done) throw new Error('实时画面已结束，可重新打开。');
      await append(part.value);
      if (buffer.buffered.length) {
        const position = movie.currentTime;
        const latest = buffer.buffered.end(buffer.buffered.length - 1);
        const edgeGap = latest - position;
        const rangeStart = buffer.buffered.start(buffer.buffered.length - 1);
        const pastGap = buffer.buffered.length > 1 && position + .08 < rangeStart;
        const now = performance.now();
        if (!movie.paused && (pastGap || edgeGap > .85) &&
            (!movie.seeking || now - (current.lastSeek || 0) > 750)) {
          movie.currentTime = Math.max(rangeStart, latest - .25);
          current.lastSeek = now;
        }
        if (current.ready && movie.paused && resume.hidden && now - (current.lastResume || 0) > 1200) {
          current.lastResume = now;
          movie.play().catch(() => { if (view === current) resume.hidden = false; });
        }
        movie.playbackRate = !pastGap && edgeGap > .48 && edgeGap <= .85 ? 1.12 : 1;
        if (movie.currentTime > 6 && buffer.buffered.start(0) < movie.currentTime - 4) {
          const update = mediaEvent(buffer, 'updateend', signal);
          update.catch(() => {});
          buffer.remove(0, movie.currentTime - 3);
          await update;
        }
      }
    }
  }

  async function startVideo() {
    if (!videoSupported) {
      status.textContent = panel.dataset.videoEnabled === '1'
        ? '此浏览器不能播放实时视频，可用 Chrome、Edge 或改用截图。'
        : '服务端未启用实时画面，仍可使用截图。';
      return;
    }
    if (!select.value || document.hidden) return;
    stopVideo();
    clearScreen();
    videoOn = true;
    auto.checked = false;
    movie.controls = false;
    movie.muted = true;
    mode.textContent = '连接中';
    screenTitle.textContent = '正在连接手机';
    screenCaption.textContent = '等待第一帧画面。超时后会自动尝试截图。';
    video.textContent = '停止实时画面';
    video.setAttribute('aria-pressed', 'true');
    status.textContent = '正在打开手机实时画面…';
    const current = view = {
      device: select.value, profile: quality.value, kbps: customValue,
      id: Date.now().toString(36) + '_' + Math.random().toString(36).slice(2),
      abort: new AbortController(),
    };
    if (pendingStop) {
      let timer;
      try {
        await Promise.race([pendingStop, new Promise(resolve => { timer = setTimeout(resolve, 650); })]);
      } finally { clearTimeout(timer); }
    }
    if (view !== current || document.hidden) return;
    current.deadline = setTimeout(() => failVideo(current, '实时画面启动超时。'), 44000);
    receiveVideo(current).catch(error => recoverVideo(current, error.message, true));
    heartbeat = setInterval(async () => {
      if (view !== current || document.hidden) return;
      try {
        const res = await leaseRequest(current, 'renew');
        if (view === current && res.status === 409 && current.ready)
          recoverVideo(current, '实时连接已释放。', true);
      } catch (_error) { /* backend idle deadline closes the capture on network loss */ }
    }, 3000);
  }

  async function liveInput(operation, extra={}) {
    const current = view;
    if (!current?.ready || !movie.videoWidth) return;
    const touch = operation === 'live-tap' || operation === 'live-swipe';
    if (touch && current.touchPending) {
      inputFeedback('上一条操作还在等待响应。');
      return;
    }
    const request = new AbortController();
    const onStop = () => request.abort();
    const timeout = setTimeout(onStop, 5000);
    current.abort.signal.addEventListener('abort', onStop, {once:true});
    if (touch) {
      current.touchPending = true;
      inputFeedback('正在发送操作…');
    }
    try {
      const res = await fetch('/control/input', {
        method: 'POST', credentials: 'same-origin',
        body: new URLSearchParams({device:current.device, view:current.id, csrf:panel.dataset.csrf, operation, ...extra}),
        signal:request.signal,
      });
      if (res.status === 409) {
        recoverVideo(current, '触控连接已断开。', true);
        return;
      }
      if (!res.ok) throw await errorFor(res);
      const result = await res.json();
      if (view === current && operation === 'clipboard-read') {
        clipboardText.value = result.text || '';
        clipboardText.focus();
        clipboardText.select();
        status.textContent = '文字已放到输入框，可按 Ctrl+C 或长按复制。';
      } else if (view === current && operation === 'clipboard-write') {
        status.textContent = '已发送粘贴；请确认手机光标位于输入框。';
      } else if (view === current && touch) {
        inputFeedback('操作已送达控制通道', true);
        if (!current.frameCheck && !document.hidden && resume.hidden) {
          const reference = current.presented ?? movie.currentTime;
          current.frameCheck = setTimeout(() => {
            current.frameCheck = undefined;
            if (view !== current || document.hidden || !resume.hidden) return;
            if ((current.presented ?? movie.currentTime) <= reference)
              recoverVideo(current, '点按已发送，但画面没有继续更新。', true);
          }, current.profile === 'custom' && current.kbps <= 30 ? 4800 : 2600);
        }
      }
    } catch (error) {
      const message = request.signal.aborted ? '操作响应超时，没有重发；请查看手机画面后再试。' : error.message;
      if (view === current && touch) inputFeedback(message);
      else if (view === current) status.textContent = message;
    } finally {
      clearTimeout(timeout);
      current.abort.signal.removeEventListener('abort', onStop);
      if (touch) current.touchPending = false;
    }
  }

  resume.addEventListener('click', async () => {
    if (!view) return;
    try { await movie.play(); resume.hidden = true; }
    catch { status.textContent = '暂时无法播放，请重开实时画面或改用截图。'; }
  });

  panel.querySelector('[data-clipboard-read]').addEventListener('click', () => liveInput('clipboard-read'));
  panel.querySelector('[data-clipboard-write]').addEventListener('click', () => liveInput('clipboard-write', {text:clipboardText.value}));

  let gesture;
  function pointInVideo(event) {
    const r = movie.getBoundingClientRect(), w = movie.videoWidth, h = movie.videoHeight;
    // CSS may contain letterboxing on phones. Only map coordinates inside the real frame.
    const scale = Math.min(r.width / w, r.height / h);
    const x = (event.clientX - r.left - (r.width - w*scale)/2) / scale;
    const y = (event.clientY - r.top - (r.height - h*scale)/2) / scale;
    if (!Number.isFinite(x+y) || x < 0 || x >= w || y < 0 || y >= h) return null;
    return {x: Math.floor(x), y: Math.floor(y), width:w, height:h};
  }
  movie.addEventListener('pointerdown', event => {
    if (!view?.ready || !event.isPrimary || event.button !== 0) return;
    const point = pointInVideo(event);
    if (!point) return;
    event.preventDefault();
    gesture = {point, view, id:event.pointerId, time:performance.now(), px:event.clientX, py:event.clientY};
    movie.setPointerCapture(event.pointerId);
  });
  movie.addEventListener('pointerup', event => {
    const a = gesture;
    gesture = null;
    if (!a || a.view !== view || a.id !== event.pointerId) return;
    const b = pointInVideo(event);
    if (!b || a.point.width !== b.width || a.point.height !== b.height) return;
    if (Math.hypot(event.clientX-a.px,event.clientY-a.py) < 12) liveInput('live-tap', a.point);
    else liveInput('live-swipe', {...a.point, x2:b.x, y2:b.y,
      duration:Math.min(600, Math.max(80, Math.round(performance.now()-a.time)))});
  });
  movie.addEventListener('pointercancel', () => { gesture = null; });
  quality.addEventListener('change', () => {
    custom.hidden = quality.value !== 'custom';
    try { localStorage.setItem('droidlatch-video-quality', quality.value); } catch {}
    if (quality.value === 'custom') { bitrate.focus(); return; }
    if (view && !document.hidden) {
      retries = 0;
      startVideo();
      status.textContent = '正在切换实时码率…';
    }
  });
  applyBitrate.addEventListener('click', () => {
    const value = selectedBitrate();
    if (value === null) { bitrate.reportValidity(); return; }
    customValue = value;
    try { localStorage.setItem('droidlatch-custom-kbps', String(value)); } catch {}
    if (view && !document.hidden) {
      retries = 0;
      startVideo();
      status.textContent = '正在切换自定义码率…';
    } else {
      status.textContent = '已设置自定义码率，开启实时画面后生效。';
    }
  });
  video.addEventListener('click', () => {
    resumeDevice = undefined;
    retries = 0;
    if (videoOn) {
      stopVideo();
      status.textContent = '已停止实时画面。';
    } else if (!select.value) {
      status.textContent = '请先选择一台手机。';
    } else {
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
  async function capture(id, feedback = '已刷新，可以在画面上点击或滑动。') {
    if (screenshotRequest) screenshotRequest.abort();
    const request = screenshotRequest = new AbortController();
    const timer = setTimeout(() => request.abort(), 15000);
    try {
      const response = await fetch('/control/screen?device=' + encodeURIComponent(id), {
        credentials: 'same-origin', cache: 'no-store', signal: request.signal,
      });
      if (!response.ok) throw await errorFor(response);
      const blob = await response.blob();
      if (!blob.type.startsWith('image/') || !blob.size) throw new Error('服务器未返回有效截图');
      if (select.value !== id || videoOn || screenshotRequest !== request) return;
      clearScreen();
      objectURL = URL.createObjectURL(blob);
      pictured = id;
      img.src = objectURL;
      img.hidden = false;
      status.textContent = feedback;
    } catch (error) {
      if (screenshotRequest !== request || select.value !== id || videoOn) return;
      if (request.signal.aborted) throw new Error('读取截图超时，请检查手机的 ADB 连接。');
      throw error;
    } finally {
      clearTimeout(timer);
      if (screenshotRequest === request) screenshotRequest = undefined;
    }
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
    resumeDevice = undefined;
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
    resumeDevice = undefined;
    auto.checked = false;
    updateAuthorizationButton();
    stopVideo();
    clearScreen();
    status.textContent = '已切换手机，请选择实时画面或截图。';
  });
  auto.addEventListener('change', () => {
    if (!auto.checked) return;
    resumeDevice = undefined;
    stopVideo();
    perform(null);
  });
  setInterval(() => {
    if (auto.checked && !document.hidden && select.value) perform(null);
  }, 4000);
  updateAuthorizationButton();
  auto.checked = false;
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && view) {
      resumeDevice = view.device;
      stopVideo();
      status.textContent = '页面转到后台，已释放实时画面。';
    } else if (!document.hidden && resumeDevice === select.value) {
      resumeDevice = undefined;
      retries = 0;
      startVideo();
    }
  });
  window.addEventListener('pagehide', () => {
    resumeDevice = undefined;
    auto.checked = false;
    stopVideo();
    clearScreen();
  });
}
