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
  const cameraBtn = panel.querySelector('[data-toggle-camera]');
  const cameraFacing = panel.querySelector('[data-camera-facing]');
  const cameraFlip = panel.querySelector('[data-flip-camera]');
  const cameraRotateBtn = panel.querySelector('[data-camera-rotate]');
  const cameraMirrorBtn = panel.querySelector('[data-camera-mirror]');
  let cameraRotation = 0, cameraMirrored = false;
  function applyCameraTransform() {
    if (!cameraVideo) return;
    const parts = [];
    if (cameraRotation) parts.push(`rotate(${cameraRotation}deg)`);
    if (cameraMirrored) parts.push('scaleX(-1)');
    cameraVideo.style.transform = parts.join(' ');
    if (cameraStage) cameraStage.classList.toggle('is-rotated', cameraRotation % 180 !== 0);
    if (cameraMirrorBtn) cameraMirrorBtn.setAttribute('aria-pressed', cameraMirrored ? 'true' : 'false');
    if (cameraRotateBtn) cameraRotateBtn.textContent = cameraRotation ? `旋转 ${cameraRotation}°` : '旋转 90°';
  }
  const cameraQuality = panel.querySelector('[data-camera-quality]');
  const cameraCustom = panel.querySelector('[data-camera-custom-quality]');
  const cameraBitrate = panel.querySelector('[data-camera-bitrate]');
  const applyCameraBitrate = panel.querySelector('[data-apply-camera-bitrate]');
  const cameraMode = panel.querySelector('[data-camera-mode]');
  const cameraStatus = panel.querySelector('[data-camera-status]');
  const cameraResume = panel.querySelector('[data-resume-camera]');
  const cameraStage = panel.querySelector('[data-camera-stage]');
  const cameraVideo = panel.querySelector('[data-camera-video]');
  let cameraCustomValue = 200;
  function selectedCameraBitrate() {
    if (!cameraBitrate) return null;
    const value = Math.round(cameraBitrate.valueAsNumber * 1000);
    return cameraBitrate.validity.valid && value >= 10 && value <= 600 ? value : null;
  }
  function cameraProfileParams() {
    const val = cameraQuality ? cameraQuality.value : 'preset:300';
    if (val.startsWith('preset:')) return {profile: 'custom', kbps: Number(val.slice(7))};
    if (val === 'custom') return {profile: 'custom', kbps: cameraCustomValue};
    return {profile: val, kbps: ''};
  }
  if (cameraQuality) {
    try {
      const remembered = localStorage.getItem('droidlatch-camera-quality');
      if (Array.from(cameraQuality.options).some(o => o.value === remembered)) cameraQuality.value = remembered;
      const saved = Number(localStorage.getItem('droidlatch-camera-kbps'));
      if (Number.isInteger(saved) && saved >= 10 && saved <= 600) {
        cameraCustomValue = saved;
        if (cameraBitrate) cameraBitrate.value = (saved / 1000).toFixed(2);
      }
    } catch { /* private browsing may deny storage */ }
    if (cameraCustom) cameraCustom.hidden = cameraQuality.value !== 'custom';
  }
  const micBtn = panel.querySelector('[data-toggle-mic]');
  const micMode = panel.querySelector('[data-mic-mode]');
  const micStatus = panel.querySelector('[data-mic-status]');
  const micResume = panel.querySelector('[data-resume-mic]');
  const micAudio = panel.querySelector('[data-mic-audio]');
  const audioMime = 'audio/mp4; codecs="mp4a.40.2"';
  const cameraSupported = panel.dataset.cameraEnabled === '1' && mediaAvailable;
  const micSupported = panel.dataset.micEnabled === '1' &&
    typeof MediaSource !== 'undefined' && MediaSource.isTypeSupported(audioMime);
  let objectURL, pictured, start, busy = false, screenshotRequest;
  let videoOn = false, heartbeat, view, retries = 0, pendingStop;
  let cameraOn = false, cameraHeartbeat, cameraView, cameraPendingStop;
  let micOn = false, micHeartbeat, micView, micPendingStop;
  if (cameraStatus && !cameraSupported) {
    cameraStatus.textContent = panel.dataset.cameraEnabled === '1'
      ? '此浏览器不支持摄像头实时视频播放。'
      : '服务端未启用摄像头预览。';
  }
  if (micStatus && !micSupported) {
    micStatus.textContent = panel.dataset.micEnabled === '1'
      ? '此浏览器不支持 AAC 实时音频播放。'
      : '服务端未启用麦克风收音。';
  }
  if (!videoSupported) {
    status.textContent = panel.dataset.videoEnabled === '1'
      ? '此浏览器不能播放实时视频，可用 Chrome、Edge 或改用截图。'
      : '服务端未启用实时画面，仍可使用截图。';
  }

  function leaseRequest(current, operation, endpoint = '/control/video/lease') {
    return fetch(endpoint, {
      method: 'POST', credentials: 'same-origin', keepalive: operation === 'stop',
      body: new URLSearchParams({csrf: panel.dataset.csrf, device: current.device, view: current.id, operation}),
    });
  }

  const tabButtons = panel.querySelectorAll('[data-control-tab]');
  const tabPanels = panel.querySelectorAll('[data-tab-panel]');
  const screenTabDot = panel.querySelector('[data-tab-dot="screen"]');
  const mediaTabDot = panel.querySelector('[data-tab-dot="media"]');
  const screenWrap = panel.querySelector('[data-screen-wrap]');
  const fsBtn = panel.querySelector('[data-fullscreen-screen]');
  const exitFsBtn = panel.querySelector('[data-exit-fullscreen]');
  const deviceAlert = panel.querySelector('[data-device-alert]');
  let alertTimer;
  function syncDeviceAlert() {
    const missing = !select.value;
    if (deviceAlert) {
      deviceAlert.hidden = !missing;
      if (!missing) deviceAlert.classList.remove('is-urgent');
    }
    select.classList.toggle('is-missing', missing);
  }
  function requireDevice(actionText = '继续操作') {
    if (select.value) {
      syncDeviceAlert();
      return true;
    }
    if (deviceAlert) {
      deviceAlert.textContent = `尚未选择手机：请先在上方「当前手机」下拉框选择一台手机，再${actionText}。`;
      deviceAlert.hidden = false;
      deviceAlert.classList.remove('is-urgent');
      void deviceAlert.offsetWidth;
      deviceAlert.classList.add('is-urgent');
      clearTimeout(alertTimer);
      alertTimer = setTimeout(() => deviceAlert.classList.remove('is-urgent'), 1800);
    }
    select.classList.add('is-missing');
    try { select.scrollIntoView({block: 'center', behavior: 'smooth'}); } catch {}
    select.focus();
    return false;
  }
  function updateTabDots() {
    if (screenTabDot) screenTabDot.classList.toggle('is-live', videoOn);
    if (mediaTabDot) mediaTabDot.classList.toggle('is-live', cameraOn || micOn);
  }
  for (const btn of tabButtons) {
    btn.addEventListener('click', () => {
      const target = btn.dataset.controlTab;
      for (const b of tabButtons) {
        const active = b.dataset.controlTab === target;
        b.classList.toggle('is-active', active);
        b.setAttribute('aria-selected', active ? 'true' : 'false');
      }
      for (const p of tabPanels) {
        p.hidden = p.dataset.tabPanel !== target;
      }
    });
  }
  function syncFullscreen(active) {
    if (screenWrap) screenWrap.classList.toggle('is-fullscreen', active);
    document.body.classList.toggle('has-fullscreen', active);
    if (fsBtn) {
      fsBtn.setAttribute('aria-pressed', active ? 'true' : 'false');
      fsBtn.textContent = active ? '退出全屏' : '全屏';
    }
  }
  function enterFullscreen() {
    if (!screenWrap) return;
    syncFullscreen(true);
    const req = screenWrap.requestFullscreen || screenWrap.webkitRequestFullscreen;
    if (typeof req === 'function') {
      try { Promise.resolve(req.call(screenWrap)).catch(() => {}); } catch {}
    }
  }
  function exitFullscreen() {
    syncFullscreen(false);
    const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
    if (fsEl) {
      const exit = document.exitFullscreen || document.webkitExitFullscreen;
      if (typeof exit === 'function') {
        try { Promise.resolve(exit.call(document)).catch(() => {}); } catch {}
      }
    }
  }
  if (fsBtn) {
    fsBtn.addEventListener('click', () => {
      if (screenWrap?.classList.contains('is-fullscreen')) exitFullscreen();
      else enterFullscreen();
    });
  }
  if (exitFsBtn) exitFsBtn.addEventListener('click', exitFullscreen);
  document.addEventListener('fullscreenchange', () => {
    if (!document.fullscreenElement && screenWrap?.classList.contains('is-fullscreen')) syncFullscreen(false);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && screenWrap?.classList.contains('is-fullscreen')) exitFullscreen();
  });

  function setPill(el, text, state = '') {
    if (!el) return;
    el.textContent = text;
    el.classList.toggle('is-live', state === 'live');
    el.classList.toggle('is-busy', state === 'busy');
    updateTabDots();
  }

  function stopCamera(keepStage = false) {
    clearInterval(cameraHeartbeat);
    const previous = cameraView;
    cameraView = undefined;
    cameraOn = false;
    if (previous) {
      clearTimeout(previous.deadline);
      if (previous.presence) previous.presence.close();
      previous.abort.abort();
      if (!keepStage && cameraVideo) {
        cameraVideo.pause();
        cameraVideo.removeAttribute('src');
        cameraVideo.load();
      }
      if (previous.url) URL.revokeObjectURL(previous.url);
      cameraPendingStop = leaseRequest(previous, 'stop', '/control/camera/lease').catch(() => {});
    }
    if (!keepStage) {
      if (cameraVideo) {
        cameraVideo.hidden = true;
        cameraVideo.playbackRate = 1;
      }
      if (cameraStage) cameraStage.hidden = true;
    }
    if (cameraStage) cameraStage.classList.toggle('is-switching', keepStage);
    if (cameraResume) cameraResume.hidden = true;
    setPill(cameraMode, keepStage ? '切换中' : '已关闭', keepStage ? 'busy' : '');
    if (cameraBtn) {
      cameraBtn.textContent = '开启摄像头预览';
      cameraBtn.setAttribute('aria-pressed', 'false');
    }
  }

  function stopMic() {
    clearInterval(micHeartbeat);
    const previous = micView;
    micView = undefined;
    micOn = false;
    if (previous) {
      clearTimeout(previous.deadline);
      if (previous.presence) previous.presence.close();
      previous.abort.abort();
      if (micAudio) {
        micAudio.pause();
        micAudio.removeAttribute('src');
        micAudio.load();
      }
      if (previous.url) URL.revokeObjectURL(previous.url);
      micPendingStop = leaseRequest(previous, 'stop', '/control/mic/lease').catch(() => {});
    }
    if (micResume) micResume.hidden = true;
    setPill(micMode, '已关闭');
    if (micBtn) {
      micBtn.textContent = '开启麦克风收音';
      micBtn.setAttribute('aria-pressed', 'false');
    }
  }

  async function receiveCamera(current) {
    const signal = current.abort.signal;
    const media = new MediaSource();
    current.url = URL.createObjectURL(media);
    const opened = mediaEvent(media, 'sourceopen', signal);
    opened.catch(() => {});
    cameraVideo.src = current.url;
    const query = new URLSearchParams({
      device: current.device, view: current.id, facing: current.facing, profile: current.profile,
    });
    if (current.profile === 'custom') query.set('kbps', String(current.kbps));
    const response = await fetch('/control/camera?' + query, {
      credentials: 'same-origin', cache: 'no-store', signal,
    });
    if (!response.ok) throw await errorFor(response);
    if (!response.body) throw new Error('浏览器不支持摄像头实时流');
    if (!response.headers.get('Content-Type')?.startsWith('video/mp4'))
      throw new Error('没有收到摄像头视频，请刷新控制页后重试。');
    if (typeof EventSource === 'function' && cameraView === current) {
      const params = new URLSearchParams({device: current.device, view: current.id});
      current.presence = new EventSource('/control/camera/presence?' + params);
    }
    const reader = response.body.getReader();
    let init = new Uint8Array(), mime = null;
    while (!mime) {
      const part = await reader.read();
      if (part.done || init.length + part.value.length > 1048576) throw new Error('摄像头视频头无效');
      const merged = new Uint8Array(init.length + part.value.length);
      merged.set(init); merged.set(part.value, init.length);
      init = merged; mime = avcMime(init);
    }
    await opened;
    if (!MediaSource.isTypeSupported(mime)) throw new Error('这个浏览器无法解码手机摄像头视频');
    const buffer = media.addSourceBuffer(mime);
    async function append(bytes) {
      const update = mediaEvent(buffer, 'updateend', signal);
      update.catch(() => {});
      buffer.appendBuffer(bytes);
      await update;
    }
    await append(init);
    const ready = mediaEvent(cameraVideo, 'playing', signal);
    const label = current.facing === 'front' ? '前置镜头' : '后置镜头';
    ready.then(() => {
      if (cameraView === current) {
        clearTimeout(current.deadline);
        current.ready = true;
        cameraStage.hidden = false;
        cameraStage.classList.remove('is-switching');
        cameraVideo.hidden = false;
        cameraResume.hidden = true;
        setPill(cameraMode, label + ' · 静音', 'live');
        cameraStatus.textContent = `摄像头预览已连接（${label}，仅画面不收音）。`;
      }
    }).catch(() => {});
    cameraStage.hidden = false;
    cameraVideo.hidden = false;
    cameraVideo.play().catch(() => {
      if (cameraView === current) {
        cameraResume.hidden = false;
        cameraStatus.textContent = '请点「播放摄像头画面」。';
      }
    });
    while (!signal.aborted) {
      const part = await reader.read();
      if (part.done) throw new Error('摄像头画面已结束，可重新打开。');
      await append(part.value);
      if (buffer.buffered.length) {
        const position = cameraVideo.currentTime;
        const latest = buffer.buffered.end(buffer.buffered.length - 1);
        const edgeGap = latest - position;
        const rangeStart = buffer.buffered.start(buffer.buffered.length - 1);
        const pastGap = buffer.buffered.length > 1 && position + .08 < rangeStart;
        const now = performance.now();
        if (!cameraVideo.paused && (pastGap || edgeGap > .55) &&
            (!cameraVideo.seeking || now - (current.lastSeek || 0) > 650)) {
          cameraVideo.currentTime = Math.max(rangeStart, latest - .12);
          current.lastSeek = now;
        }
        cameraVideo.playbackRate = !pastGap && edgeGap > .28 && edgeGap <= .55 ? 1.15 : 1;
        if (cameraVideo.currentTime > 6 && buffer.buffered.start(0) < cameraVideo.currentTime - 4) {
          const update = mediaEvent(buffer, 'updateend', signal);
          update.catch(() => {});
          buffer.remove(0, cameraVideo.currentTime - 3);
          await update;
        }
      }
    }
  }

  async function startCamera(keepStage = false) {
    if (!cameraBtn) return;
    if (!cameraSupported) {
      cameraStatus.textContent = panel.dataset.cameraEnabled === '1'
        ? '此浏览器不支持摄像头实时视频播放。'
        : '服务端未启用摄像头预览。';
      return;
    }
    if (!requireDevice('开启摄像头预览')) {
      cameraStatus.textContent = '请先在上方选择一台手机。';
      return;
    }
    stopCamera(keepStage && !cameraVideo?.hidden);
    cameraOn = true;
    const facing = cameraFacing?.value === 'front' ? 'front' : 'back';
    const label = facing === 'front' ? '前置镜头' : '后置镜头';
    cameraVideo.muted = true;
    setPill(cameraMode, keepStage ? '切换中' : '连接中', 'busy');
    cameraBtn.textContent = '关闭摄像头预览';
    cameraBtn.setAttribute('aria-pressed', 'true');
    cameraStatus.textContent = `正在打开手机${label}…`;
    const camParams = cameraProfileParams();
    const current = cameraView = {
      device: select.value, facing, profile: camParams.profile, kbps: camParams.kbps,
      id: Date.now().toString(36) + '_' + Math.random().toString(36).slice(2),
      abort: new AbortController(),
    };
    if (cameraPendingStop) {
      let timer;
      try {
        await Promise.race([cameraPendingStop, new Promise(resolve => { timer = setTimeout(resolve, 650); })]);
      } finally { clearTimeout(timer); }
    }
    if (cameraView !== current) return;
    current.deadline = setTimeout(() => {
      if (cameraView !== current) return;
      stopCamera();
      cameraStatus.textContent = '摄像头预览启动超时，请确认手机为 Android 12+ 且未被其他应用占用。';
    }, 30000);
    receiveCamera(current).catch(error => {
      if (cameraView !== current) return;
      stopCamera();
      cameraStatus.textContent = error.message;
    });
    cameraHeartbeat = setInterval(async () => {
      if (cameraView !== current) return;
      try {
        const res = await leaseRequest(current, 'renew', '/control/camera/lease');
        if (cameraView === current && res.status === 409 && current.ready) {
          stopCamera();
          cameraStatus.textContent = '摄像头会话已释放。';
        }
      } catch (_error) { /* backend idle deadline closes capture on network loss */ }
    }, 3000);
  }

  async function receiveMic(current) {
    const signal = current.abort.signal;
    const media = new MediaSource();
    current.url = URL.createObjectURL(media);
    const opened = mediaEvent(media, 'sourceopen', signal);
    opened.catch(() => {});
    micAudio.src = current.url;
    const query = new URLSearchParams({device: current.device, view: current.id});
    const response = await fetch('/control/mic?' + query, {
      credentials: 'same-origin', cache: 'no-store', signal,
    });
    if (!response.ok) throw await errorFor(response);
    if (!response.body) throw new Error('浏览器不支持实时音频流');
    if (!response.headers.get('Content-Type')?.startsWith('audio/mp4'))
      throw new Error('没有收到麦克风音频，请刷新控制页后重试。');
    if (typeof EventSource === 'function' && micView === current) {
      const params = new URLSearchParams({device: current.device, view: current.id});
      current.presence = new EventSource('/control/mic/presence?' + params);
    }
    const reader = response.body.getReader();
    const first = await reader.read();
    if (first.done || !first.value?.length) throw new Error('手机没有返回麦克风音频');
    await opened;
    const buffer = media.addSourceBuffer(audioMime);
    async function append(bytes) {
      const update = mediaEvent(buffer, 'updateend', signal);
      update.catch(() => {});
      buffer.appendBuffer(bytes);
      await update;
    }
    await append(first.value);
    const ready = mediaEvent(micAudio, 'playing', signal);
    ready.then(() => {
      if (micView === current) {
        clearTimeout(current.deadline);
        current.ready = true;
        micResume.hidden = true;
        setPill(micMode, '收音中', 'live');
        micStatus.textContent = '正在收听手机现场麦克风（不混入系统媒体音频）。';
      }
    }).catch(() => {});
    micAudio.muted = false;
    micAudio.play().catch(() => {
      if (micView === current) {
        micResume.hidden = false;
        setPill(micMode, '等待播放', 'busy');
        micStatus.textContent = '浏览器阻止了自动播放，请点「点击播放音频」。';
      }
    });
    while (!signal.aborted) {
      const part = await reader.read();
      if (part.done) throw new Error('麦克风收音已结束，可重新打开。');
      await append(part.value);
      if (buffer.buffered.length) {
        const position = micAudio.currentTime;
        const latest = buffer.buffered.end(buffer.buffered.length - 1);
        const edgeGap = latest - position;
        const rangeStart = buffer.buffered.start(buffer.buffered.length - 1);
        const pastGap = buffer.buffered.length > 1 && position + .08 < rangeStart;
        const now = performance.now();
        if (!micAudio.paused && (pastGap || edgeGap > .65) &&
            (!micAudio.seeking || now - (current.lastSeek || 0) > 750)) {
          micAudio.currentTime = Math.max(rangeStart, latest - .18);
          current.lastSeek = now;
        }
        if (micAudio.currentTime > 6 && buffer.buffered.start(0) < micAudio.currentTime - 4) {
          const update = mediaEvent(buffer, 'updateend', signal);
          update.catch(() => {});
          buffer.remove(0, micAudio.currentTime - 3);
          await update;
        }
      }
    }
  }

  async function startMic() {
    if (!micBtn) return;
    if (!micSupported) {
      micStatus.textContent = panel.dataset.micEnabled === '1'
        ? '此浏览器不支持 AAC 实时音频播放。'
        : '服务端未启用麦克风收音。';
      return;
    }
    if (!requireDevice('开启麦克风收音')) {
      micStatus.textContent = '请先在上方选择一台手机。';
      return;
    }
    stopMic();
    micOn = true;
    setPill(micMode, '连接中', 'busy');
    micBtn.textContent = '关闭麦克风收音';
    micBtn.setAttribute('aria-pressed', 'true');
    micStatus.textContent = '正在打开手机现场麦克风…';
    const current = micView = {
      device: select.value,
      id: Date.now().toString(36) + '_' + Math.random().toString(36).slice(2),
      abort: new AbortController(),
    };
    if (micPendingStop) {
      let timer;
      try {
        await Promise.race([micPendingStop, new Promise(resolve => { timer = setTimeout(resolve, 650); })]);
      } finally { clearTimeout(timer); }
    }
    if (micView !== current) return;
    current.deadline = setTimeout(() => {
      if (micView !== current) return;
      stopMic();
      micStatus.textContent = '麦克风收音启动超时，请确认手机为 Android 11+ 且未被其他应用占用。';
    }, 30000);
    receiveMic(current).catch(error => {
      if (micView !== current) return;
      stopMic();
      micStatus.textContent = error.message;
    });
    micHeartbeat = setInterval(async () => {
      if (micView !== current) return;
      try {
        const res = await leaseRequest(current, 'renew', '/control/mic/lease');
        if (micView === current && res.status === 409 && current.ready) {
          stopMic();
          micStatus.textContent = '麦克风会话已释放。';
        }
      } catch (_error) { /* backend idle deadline closes capture on network loss */ }
    }, 3000);
  }

  function stopVideo() {
    clearInterval(heartbeat);
    if (screenshotRequest) screenshotRequest.abort();
    const previous = view;
    view = undefined;
    videoOn = false;
    if (previous) {
      clearTimeout(previous.deadline);
      if (previous.presence) previous.presence.close();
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
    setPill(mode, '按需截图');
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
    status.textContent = message + ' 请重试开启实时画面，或手动点「刷新截图」。';
    screenTitle.textContent = '实时画面暂不可用';
    screenCaption.textContent = message;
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
    if (typeof EventSource === 'function' && view === current) {
      const params = new URLSearchParams({device: current.device, view: current.id});
      current.presence = new EventSource('/control/video/presence?' + params);
    }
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
        movie.hidden = false;
        movie.controls = false;
        resume.hidden = true;
        panel.classList.add('is-streaming');
        setPill(mode, '实时 · 静音', 'live');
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
        if (!movie.paused && (pastGap || edgeGap > .55) &&
            (!movie.seeking || now - (current.lastSeek || 0) > 650)) {
          movie.currentTime = Math.max(rangeStart, latest - .12);
          current.lastSeek = now;
        }
        if (current.ready && movie.paused && resume.hidden && now - (current.lastResume || 0) > 1200) {
          current.lastResume = now;
          movie.play().catch(() => { if (view === current) resume.hidden = false; });
        }
        movie.playbackRate = !pastGap && edgeGap > .28 && edgeGap <= .55 ? 1.15 : 1;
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
    if (auto) auto.checked = false;
    movie.controls = false;
    movie.muted = true;
    setPill(mode, '连接中', 'busy');
    screenTitle.textContent = '正在连接手机';
    screenCaption.textContent = '等待第一帧画面。超时后会自动尝试截图。';
    video.textContent = '关闭实时画面';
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
      if (view !== current) return;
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
        // Static screens may not emit frames. Successful input must not restart playback.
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
  function pointInVideo(event, clamp = false) {
    const r = movie.getBoundingClientRect(), w = movie.videoWidth, h = movie.videoHeight;
    // CSS may contain letterboxing on phones. Map coordinates inside the real frame;
    // clamp on pointerup so edge-to-edge swipes never drop when the finger leaves the frame.
    const scale = Math.min(r.width / w, r.height / h);
    let x = (event.clientX - r.left - (r.width - w*scale)/2) / scale;
    let y = (event.clientY - r.top - (r.height - h*scale)/2) / scale;
    if (!Number.isFinite(x+y)) return null;
    if (clamp) {
      x = Math.min(w - 1, Math.max(0, x));
      y = Math.min(h - 1, Math.max(0, y));
    } else if (x < 0 || x >= w || y < 0 || y >= h) {
      return null;
    }
    return {x: Math.floor(x), y: Math.floor(y), width:w, height:h};
  }
  movie.addEventListener('pointerdown', event => {
    if (!view?.ready || !event.isPrimary || event.button !== 0) return;
    const point = pointInVideo(event, false);
    if (!point) return;
    event.preventDefault();
    gesture = {point, view, id:event.pointerId, time:performance.now(), px:event.clientX, py:event.clientY};
    movie.setPointerCapture(event.pointerId);
  });
  movie.addEventListener('pointerup', event => {
    const a = gesture;
    gesture = null;
    if (!a || a.view !== view || a.id !== event.pointerId) return;
    const b = pointInVideo(event, true);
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
    retries = 0;
    if (videoOn) {
      stopVideo();
      status.textContent = '已停止实时画面。';
    } else if (!requireDevice('开启实时画面')) {
      status.textContent = '请先在上方选择一台手机。';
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
    if (!requireDevice(op ? '执行快捷操作' : '刷新截图')) {
      status.textContent = '请先在上方选择一台手机。';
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
            if (auto) auto.checked = false;
            status.textContent = '请解锁手机，在「允许 USB 调试」弹窗点允许，然后刷新截图。';
            return;
          }
        }
        if (op === 'pair-adb') paired = (await response.json()).paired === true;
        await new Promise(resolve => setTimeout(resolve, 260));
      }
      if (!op) {
        if (select.value === id && !videoOn) await capture(id);
      } else if (select.value === id) {
        status.textContent = videoOn
          ? '操作已发送，实时画面继续播放。'
          : (paired ? '配对成功。可开启实时画面或手动点「刷新截图」。' : '操作已发送。');
      }
    } catch (error) {
      if (select.value === id) {
        if (auto) auto.checked = false;
        if (!videoOn) clearScreen();
        status.textContent = paired ? '配对已成功，截图还未就绪。请等手机桥接恢复后再点「刷新截图」。' : error.message;
      }
    } finally {
      busy = false;

    }
  }
  refresh.addEventListener('click', () => {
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
  if (cameraBtn) {
    cameraBtn.addEventListener('click', () => {
      if (cameraOn) {
        stopCamera();
        cameraStatus.textContent = '已停止摄像头预览。';
      } else {
        startCamera();
      }
    });
  }
  if (cameraFacing) {
    cameraFacing.addEventListener('change', () => {
      const label = cameraFacing.value === 'front' ? '前置镜头' : '后置镜头';
      if (cameraOn) {
        startCamera(true);
        cameraStatus.textContent = `正在切换到${label}…`;
      } else {
        cameraStatus.textContent = `已选择${label}，开启摄像头预览后生效。`;
      }
    });
  }
  if (cameraFlip && cameraFacing) {
    cameraFlip.addEventListener('click', () => {
      cameraFacing.value = cameraFacing.value === 'front' ? 'back' : 'front';
      cameraFacing.dispatchEvent(new Event('change'));
    });
  }
  if (cameraRotateBtn) {
    cameraRotateBtn.addEventListener('click', () => {
      cameraRotation = (cameraRotation + 90) % 360;
      applyCameraTransform();
    });
  }
  if (cameraMirrorBtn) {
    cameraMirrorBtn.addEventListener('click', () => {
      cameraMirrored = !cameraMirrored;
      applyCameraTransform();
    });
  }
  if (cameraQuality) {
    cameraQuality.addEventListener('change', () => {
      if (cameraCustom) cameraCustom.hidden = cameraQuality.value !== 'custom';
      try { localStorage.setItem('droidlatch-camera-quality', cameraQuality.value); } catch {}
      if (cameraQuality.value === 'custom') {
        if (cameraBitrate) cameraBitrate.focus();
        return;
      }
      if (cameraOn) {
        startCamera(true);
        cameraStatus.textContent = '正在切换摄像头码率…';
      } else {
        cameraStatus.textContent = '已调整摄像头码率，开启预览后生效。';
      }
    });
  }
  if (applyCameraBitrate) {
    applyCameraBitrate.addEventListener('click', () => {
      const value = selectedCameraBitrate();
      if (value === null) { cameraBitrate.reportValidity(); return; }
      cameraCustomValue = value;
      try { localStorage.setItem('droidlatch-camera-kbps', String(value)); } catch {}
      if (cameraOn) {
        startCamera(true);
        cameraStatus.textContent = '正在切换摄像头自定义码率…';
      } else {
        cameraStatus.textContent = '已设置摄像头自定义码率，开启预览后生效。';
      }
    });
  }
  if (cameraResume) {
    cameraResume.addEventListener('click', async () => {
      if (!cameraView) return;
      try { await cameraVideo.play(); cameraResume.hidden = true; }
      catch { cameraStatus.textContent = '暂时无法播放摄像头画面，请重开预览。'; }
    });
  }
  if (micBtn) {
    micBtn.addEventListener('click', () => {
      if (micOn) {
        stopMic();
        micStatus.textContent = '已停止麦克风收音。';
      } else {
        startMic();
      }
    });
  }
  if (micResume) {
    micResume.addEventListener('click', async () => {
      if (!micView) return;
      try { await micAudio.play(); micResume.hidden = true; }
      catch { micStatus.textContent = '暂时无法播放音频，请重开麦克风收音。'; }
    });
  }
  select.addEventListener('change', () => {
    if (auto) auto.checked = false;
    syncDeviceAlert();
    updateAuthorizationButton();
    stopVideo();
    stopCamera();
    stopMic();
    clearScreen();
    status.textContent = select.value ? '已切换手机，请选择实时画面或截图。' : '请先在上方选择一台手机。';
  });
  if (auto) {
    auto.addEventListener('change', () => {
      if (!auto.checked) return;
      stopVideo();
      perform(null);
    });
    setInterval(() => {
      if (auto.checked && !document.hidden && select.value) perform(null);
    }, 4000);
    auto.checked = false;
  }
  const statusBtn = panel.querySelector('[data-device-status]');
  const statusDialog = panel.querySelector('[data-status-dialog]');
  const statusBody = panel.querySelector('[data-status-body]');
  const statusTitle = panel.querySelector('[data-status-title]');
  const refreshStatusBtn = panel.querySelector('[data-refresh-status]');
  function closeStatusDialog() {
    if (!statusDialog) return;
    if (typeof statusDialog.close === 'function' && statusDialog.open) statusDialog.close();
    else statusDialog.removeAttribute('open');
  }
  function openStatusDialog() {
    if (!statusDialog) return;
    if (typeof statusDialog.showModal === 'function') {
      if (!statusDialog.open) statusDialog.showModal();
    } else {
      statusDialog.setAttribute('open', '');
    }
  }
  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }
  async function fetchDeviceStatus() {
    if (!requireDevice('查看手机状态')) return;
    const id = select.value;
    const label = select.selectedOptions[0]?.textContent || id;
    if (statusTitle) statusTitle.textContent = `${label} · 当前状态`;
    if (statusBody) statusBody.innerHTML = '<p class="hint">正在向手机读取实时状态…</p>';
    openStatusDialog();
    try {
      const res = await fetch('/control/status?device=' + encodeURIComponent(id), {
        credentials: 'same-origin', cache: 'no-store',
      });
      if (!res.ok) throw await errorFor(res);
      const data = (await res.json()).status || {};
      const battery = data.battery_level !== null && data.battery_level !== undefined
        ? `${data.battery_level}%${data.temperature_c != null ? ` · ${data.temperature_c}°C` : ''}`
        : '未知';
      const locked = data.locked === true ? '已锁屏' : (data.locked === false ? '已解锁' : '未知');
      const media = [
        data.active_screen ? '实时投屏' : null,
        data.active_camera ? '摄像头预览' : null,
        data.active_mic ? '麦克风收音' : null,
      ].filter(Boolean).join('、') || '全部关闭';
      const rows = [
        ['设备型号', data.model || '未知'],
        ['Android 版本', data.android ? `Android ${data.android}` : '未知'],
        ['屏幕状态', data.screen || '未知'],
        ['锁屏状态', locked],
        ['当前电量', battery],
        ['充电状态', data.charging || '未知'],
        ['活动媒体流', media],
      ];
      if (statusBody) {
        statusBody.innerHTML = '<dl class="status-list">' + rows.map(([k, v]) =>
          `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`
        ).join('') + '</dl>';
      }
    } catch (error) {
      if (statusBody) statusBody.innerHTML = `<p class="notice error">${escapeHtml(error.message)}</p>`;
    }
  }
  if (statusBtn) statusBtn.addEventListener('click', fetchDeviceStatus);
  if (refreshStatusBtn) refreshStatusBtn.addEventListener('click', fetchDeviceStatus);
  for (const btn of panel.querySelectorAll('[data-close-status]')) {
    btn.addEventListener('click', closeStatusDialog);
  }
  if (statusDialog) {
    statusDialog.addEventListener('click', event => {
      if (event.target === statusDialog) closeStatusDialog();
    });
  }
  syncDeviceAlert();
  updateAuthorizationButton();
  // Visibility changes never stop capture; only an explicit stop, unload or failed link does.
  window.addEventListener('pagehide', () => {
    if (auto) auto.checked = false;
    stopVideo();
    stopCamera();
    stopMic();
    clearScreen();
  });
}
