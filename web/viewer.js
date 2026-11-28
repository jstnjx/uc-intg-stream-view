(() => {
  const canvas = document.getElementById('frame');
  const ctx = canvas.getContext('2d', { alpha: false, desynchronized: true });
  const status = document.getElementById('status');
  const streamId = decodeURIComponent(location.pathname.split('/').pop());
  let queryToken = new URLSearchParams(location.search).get('token');
  const viewerUrl = (path) => {
    if (!queryToken) return path;
    const url = new URL(path, location.origin);
    url.searchParams.set('token', queryToken);
    return url.pathname + url.search;
  };
  let reconnect = null;
  let suspended = false;
  let pageHidden = false;
  let wakeReloadPending = false;
  let reloading = false;
  let configController = null;
  let lastFrameAt = Date.now();
  let frameTimeoutMs = 25000;
  const host = window.deviceHost;
  let generation = 0;
  let sourceMode = 'transcode';
  let httpController = null;
  let sequence = -1;
  const viewerId = Math.random().toString(36).slice(2);
  let latest = null;
  let fit = 'contain';

  const showStatus = (text) => {
    status.textContent = text || '';
    status.classList.toggle('show', Boolean(text));
  };

  const resize = () => {
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.floor(innerWidth * dpr));
    const h = Math.max(1, Math.floor(innerHeight * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
      draw();
    }
  };

  const draw = () => {
    if (!latest) return;
    const cw = canvas.width, ch = canvas.height;
    const iw = latest.width, ih = latest.height;
    ctx.fillStyle = '#000';
    ctx.fillRect(0, 0, cw, ch);
    if (fit === 'stretch') {
      ctx.drawImage(latest, 0, 0, cw, ch);
      return;
    }
    const scale = fit === 'cover' ? Math.max(cw / iw, ch / ih) : Math.min(cw / iw, ch / ih);
    const w = iw * scale, h = ih * scale;
    ctx.drawImage(latest, (cw - w) / 2, (ch - h) / 2, w, h);
  };

  async function decode(blob) {
    if ('createImageBitmap' in window) return createImageBitmap(blob);
    const url = URL.createObjectURL(blob);
    try {
      const img = new Image();
      const loaded = new Promise((resolve, reject) => {
        img.onload = resolve;
        img.onerror = () => reject(new Error('JPEG decode failed'));
      });
      img.src = url;
      if (typeof img.decode === 'function') await img.decode();
      else await loaded;
      return img;
    } finally {
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  }

  // deviceHost events and document lifecycle events are delivered in pairs.
  // Read the initial display state as well; events only report changes.
  function active() {
    return !reloading && !suspended && !pageHidden && !document.hidden && (!host || host.screen !== 'off');
  }

  function disconnect() {
    generation += 1;
    clearTimeout(reconnect);
    reconnect = null;
    if (configController) configController.abort();
    configController = null;
    if (httpController) httpController.abort();
    httpController = null;
  }

  function resetImage() {
    sequence = -1;
    if (latest && latest.close) latest.close();
    latest = null;
    // Reset the drawing buffer, including after a suspended graphics context.
    canvas.width = canvas.width;
    resize();
    lastFrameAt = Date.now();
  }

  function scheduleReconnect(delay = 1000) {
    if (!active() || reconnect !== null || httpController || configController) return;
    reconnect = setTimeout(() => { reconnect = null; connect(); }, delay);
  }

  async function timedFetch(url, controller, timeout) {
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const response = await fetch(url, { cache: 'no-store', signal: controller.signal });
      // Consume the body within the timeout as well; a stalled JPEG transfer
      // can otherwise keep an old connection alive after waking.
      if (response.status !== 204) {
        return { response, body: await response.blob() };
      }
      return { response, body: null };
    } finally {
      clearTimeout(timer);
    }
  }

  async function loadConfig(controller) {
    const { response, body } = await timedFetch(
      viewerUrl(`/api/view/${encodeURIComponent(streamId)}/config`), controller, 5000);
    if (!response.ok || !body) throw new Error('Waiting for stream');
    return JSON.parse(await body.text());
  }

  function applyConfig(cfg) {
    fit = cfg.fit || 'contain';
    sourceMode = cfg.source_mode === 'mjpeg' ? 'mjpeg' : 'transcode';
    queryToken = cfg.token || queryToken;
    document.title = cfg.name || 'Stream View';
  }

  function renderFrame(bitmap) {
    const old = latest;
    latest = bitmap;
    if (old && old.close) old.close();
    draw();
    lastFrameAt = Date.now();
    showStatus('');
  }

  async function normalLoop() {
    if (!active() || httpController) return;
    const controller = new AbortController();
    httpController = controller;
    const current = ++generation;
    const valid = () => active() && httpController === controller && current === generation;
    try {
      while (valid()) {
        const { response, body } = await timedFetch(
          viewerUrl(`/api/frame/${encodeURIComponent(streamId)}?after=${sequence}&viewer=${viewerId}`),
          controller, 15000);
        if (!valid()) return;
        if (response.status === 204) continue;
        if (!response.ok || !body) {
          let reason = 'Waiting for stream…';
          if (response.status === 502 && body) {
            try { reason = JSON.parse(await body.text()).error || reason; } catch (_) {}
          }
          throw new Error(reason);
        }
        const next = Number(response.headers.get('X-Frame-Sequence'));
        const bitmap = await decode(body);
        if (!valid()) { if (bitmap.close) bitmap.close(); return; }
        if (Number.isFinite(next)) sequence = next;
        renderFrame(bitmap);
      }
    } catch (error) {
      if (valid()) showStatus(error.message || 'Waiting for stream…');
    } finally {
      if (httpController === controller) {
        httpController = null;
        scheduleReconnect();
      }
    }
  }

  async function connect() {
    if (!active() || httpController || configController) return;
    const controller = new AbortController();
    configController = controller;
    const current = generation;
    try {
      const cfg = await loadConfig(controller);
      if (!active() || configController !== controller || generation !== current) return;
      applyConfig(cfg);
      if (wakeReloadPending) {
        // Resume may precede Wi-Fi recovery. Only navigate once our own origin
        // answers, otherwise a network error page could replace the viewer.
        wakeReloadPending = false;
        reloading = true;
        disconnect();
        location.reload();
        return;
      }
      lastFrameAt = Date.now();
      normalLoop();
    } catch (_) {
      if (active() && configController === controller) showStatus('Waiting for connection…');
    } finally {
      if (configController === controller) {
        configController = null;
        scheduleReconnect();
      }
    }
  }

  function reconcile() {
    if (!active()) {
      disconnect();
      resetImage();
      return;
    }
    scheduleReconnect(0);
  }

  function suspend() {
    suspended = true;
    disconnect();
    resetImage();
  }

  function resume() {
    suspended = false;
    // Both document.resume and deviceHost.resume report the same wake.
    // Coalesce them, even if screenchange/visibilitychange arrives later.
    if (!wakeReloadPending && !reloading) {
      wakeReloadPending = true;
      disconnect();
      resetImage();
      showStatus('Reconnecting…');
    }
    reconcile();
  }

  addEventListener('resize', resize);
  document.addEventListener('visibilitychange', reconcile);
  document.addEventListener('freeze', suspend);
  document.addEventListener('resume', resume);
  addEventListener('pagehide', () => { pageHidden = true; reconcile(); });
  addEventListener('pageshow', () => { pageHidden = false; reconcile(); });
  addEventListener('online', () => {
    if (active() && !httpController) scheduleReconnect(0);
  });
  if (host && typeof host.addEventListener === 'function') {
    host.addEventListener('suspend', suspend);
    host.addEventListener('resume', resume);
    host.addEventListener('screenchange', reconcile);
  }

  // Recover from missed lifecycle events and dead connections, including a
  // server restart resetting its frame sequence. Date.now advances in standby.
  setInterval(() => {
    if (!active()) return;
    if ((httpController) && Date.now() - lastFrameAt > frameTimeoutMs) {
      disconnect();
      resetImage();
      showStatus('Reconnecting…');
    }
    if (!httpController) scheduleReconnect(0);
  }, 2000);

  // Keep live mode/fit changes without overlapping config requests.
  setInterval(async () => {
    if (!active() || configController || (!httpController)) return;
    const controller = new AbortController();
    configController = controller;
    const current = generation;
    try {
      const cfg = await loadConfig(controller);
      if (!active() || configController !== controller || generation !== current) return;
      const previousMode = sourceMode;
      const previousFit = fit;
      applyConfig(cfg);
      if (sourceMode !== previousMode) {
        disconnect();
        resetImage();
        scheduleReconnect(0);
      } else if (fit !== previousFit) draw();
    } catch (_) {
      // Frame transport has its own timeout and retry policy.
    } finally {
      if (configController === controller) configController = null;
      if (active() && !httpController) scheduleReconnect();
    }
  }, 5000);

  resize();
  reconcile();
})();
