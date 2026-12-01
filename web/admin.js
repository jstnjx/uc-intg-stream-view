(() => {
  const streamsEl = document.getElementById('streams');
  const dialog = document.getElementById('editor');
  const form = document.getElementById('streamForm');
  const editorStatus = document.getElementById('editorStatus');
  const health = document.getElementById('health');
  const streamCount = document.getElementById('streamCount');
  let streams = [];
  let editing = null;
  const performanceRows = new Map();
  const settingsDialog = document.getElementById('settingsDialog');
  const settingsForm = document.getElementById('settingsForm');
  const settingsStatus = document.getElementById('settingsStatus');
  const publicBase = document.getElementById('publicBase');
  const saveSettings = document.getElementById('saveSettings');
  let savedBase = '';
  const continuousStreaming = document.getElementById('continuousStreaming');
  let savedContinuous = false;
  let returnToSettings = false;
  const coreDialog = document.getElementById('coreDialog');
  const coreForm = document.getElementById('coreForm');
  const coreState = document.getElementById('coreState');
  const coreNotice = document.getElementById('coreNotice');
  const coreFormStatus = document.getElementById('coreFormStatus');
  const corePin = document.getElementById('corePin');
  let coreReady = false;
  let performanceBusy = false;
  let recommendation = null;
  let analysisGeneration = 0;
  const analysisResult = document.getElementById('analysisResult');
  const applyRecommendation = document.getElementById('applyRecommendation');
  const analyzeButton = document.getElementById('analyzeSource');
  const modeSelect = document.getElementById('sourceMode');
  const protocolSelect = document.getElementById('sourceProtocol');
  const backgroundColor = document.getElementById('backgroundColor');
  const backgroundHex = document.getElementById('backgroundHex');
  function updateBackgroundPicker() {
    backgroundHex.textContent = backgroundColor.value.toUpperCase();
  }
  backgroundColor.addEventListener('input', updateBackgroundPicker);
  const supportedProtocols = new Set(['rtsp', 'rtsps', 'http', 'https', 'udp', 'tcp']);

  const escapeHtml = (text) => String(text ?? '').replace(/[&<>'"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;' })[c]);

  const api = async (url, options = {}) => {
    const headers = { ...(options.headers || {}) };
    const adminToken = localStorage.getItem('streamViewAdminToken');
    if (adminToken) headers.Authorization = `Bearer ${adminToken}`;
    if (options.body && typeof options.body !== 'string') { headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(options.body); }
    const response = await fetch(url, { ...options, headers });
    if (!response.ok) {
      const raw = await response.text();
      let message = raw;
      try { message = JSON.parse(raw).error || raw; } catch (_) {}
      if (response.status === 401 && message === 'Admin token required' && !adminToken) {
        const token = prompt('Admin token');
        if (token) { localStorage.setItem('streamViewAdminToken', token); return api(url, options); }
      }
      if (response.status === 401 && url !== '/api/core/connect' && message !== 'Admin token required') {
        setCoreReady(false);
        if (settingsDialog.open) {
          returnToSettings = true;
          settingsDialog.close();
        }
        openCore();
      }
      throw new Error(message || `HTTP ${response.status}`);
    }
    if (response.status === 204) return null;
    return response.json();
  };

  const setEditorStatus = (message = '', state = '') => { editorStatus.textContent = message; if (state) editorStatus.dataset.state = state; else delete editorStatus.dataset.state; };

  function setCoreReady(ready) {
    coreReady = ready;
    coreState.textContent = ready ? 'Connected' : 'Not connected';
    coreState.className = ready ? 'status status--ok' : 'status';
    document.getElementById('connectCore').textContent = ready ? 'Reconnect' : 'Connect';
    document.getElementById('newStream').disabled = !ready;
    publicBase.disabled = !ready;
    continuousStreaming.disabled = !ready;
    saveSettings.disabled = !ready;
    health.textContent = ready ? 'Connected' : 'Not connected';
    health.className = ready ? 'status status--ok' : 'status';
  }

  function openCore() {
    if (coreDialog.open) return;
    coreForm.reset();
    coreFormStatus.textContent = '';
    coreDialog.showModal();
    corePin.focus();
  }

  function openSettings() {
    if (settingsDialog.open || coreDialog.open || dialog.open) return;
    settingsStatus.textContent = '';
    publicBase.value = savedBase;
    continuousStreaming.value = savedContinuous ? 'on' : 'off';
    settingsDialog.showModal();
  }
  document.getElementById('openSettings').onclick = openSettings;
  document.getElementById('closeSettings').onclick = () => settingsDialog.close();
  document.getElementById('connectCore').onclick = () => {
    returnToSettings = true;
    settingsDialog.close();
    openCore();
  };
  document.getElementById('closeCore').onclick = () => coreDialog.close();
  coreDialog.addEventListener('close', () => {
    corePin.value = '';
    if (returnToSettings) {
      returnToSettings = false;
      openSettings();
    }
  });
  coreForm.onsubmit = async event => {
    event.preventDefault();
    if (!coreForm.reportValidity()) return;
    const button = document.getElementById('submitCore');
    button.disabled = true;
    coreFormStatus.textContent = 'Connecting…';
    const pin = corePin.value;
    corePin.value = '';
    try {
      const result = await api('/api/core/connect', {method:'POST', body:{pin}});
      setCoreReady(result.configured && result.authorized);
      await refresh();
      coreDialog.close();
    } catch (error) { coreFormStatus.textContent = error.message; }
    finally { button.disabled = false; }
  };

  async function initialize() {
    const status = await api('/api/core/status');
    setCoreReady(status.configured && status.authorized);
    if (!coreReady) {
      openCore();
      return;
    }
    await refresh();
  }

  async function refresh() {
    const [settings, items] = await Promise.all([api('/api/settings'), api('/api/streams')]);
    savedBase = settings.public_base_url;
    savedContinuous = settings.continuous_streaming === true;
    if (!settingsDialog.open) { publicBase.value = savedBase; continuousStreaming.value = savedContinuous ? 'on' : 'off'; }
    health.textContent = coreReady ? 'Connected' : 'Not connected';
    health.className = coreReady ? 'status status--ok' : 'status';
    streams = items;
    streamCount.textContent = String(streams.length);
    render();
  }

  function render() {
    streamsEl.replaceChildren();
    performanceRows.clear();
    if (!streams.length) { streamsEl.innerHTML = `<div class="card empty-state"><i class="fa" aria-hidden="true">&#xf03d;</i><span class="empty-state__title">No streams yet</span><span class="uc-body-s uc-text-secondary">Add a video source.</span></div>`; return; }
    const list = document.createElement('div'); list.className = 'list';
    for (const stream of streams) {
      const row = document.createElement('div'); row.className = 'list-row';
      row.innerHTML = `<span class="list-row__icon"><i class="fa" aria-hidden="true">&#xf03d;</i></span><span class="list-row__text"><span class="list-row__title">${escapeHtml(stream.name)} <span class="badge">${escapeHtml(stream.id)}</span></span><span class="list-row__meta">${escapeHtml(stream.source_url)} · ${Number(stream.fps)} fps · ${stream.source_mode === "mjpeg" ? "MJPEG passthrough · source size" : `${Number(stream.max_width)} px · Software`}</span><span class="list-row__meta" data-entity-state>${stream.entity_added ? "Entity added" : "Entity not confirmed"}</span><span class="list-row__meta sv-performance" data-performance>Collecting performance…</span></span><span class="list-row__actions">${stream.entity_added ? "" : '<button class="button button--secondary button--small" data-action="add-entity">Add entity</button>'}<a class="button button--secondary button--small" href="${escapeHtml(stream.browser_viewer_url)}" target="_blank" rel="noopener noreferrer"><i class="fa" aria-hidden="true">&#xf35d;</i>Open</a><button class="button button--secondary button--small" data-action="test"><i class="fa" aria-hidden="true">&#xf04b;</i>Test</button><button class="button button--blank button--icon" data-action="edit" aria-label="Edit ${escapeHtml(stream.name)}" title="Edit"><i class="fa" aria-hidden="true">&#xf304;</i></button><button class="button button--danger button--icon" data-action="delete" aria-label="Delete ${escapeHtml(stream.name)}" title="Delete"><i class="fa" aria-hidden="true">&#xf2ed;</i></button></span>`;
      row.querySelector('[data-action="test"]').onclick = async () => {
        const button = row.querySelector('[data-action="test"]'); button.disabled = true; button.innerHTML = '<i class="fa" aria-hidden="true">&#xf110;</i> Testing…';
        try { const result = await api(`/api/streams/${encodeURIComponent(stream.id)}/probe`, { method: 'POST' }); button.innerHTML = `<i class="fa" aria-hidden="true">&#xf00c;</i> ${Number(result.bytes).toLocaleString()} B`; }
        catch (error) { button.innerHTML = '<i class="fa" aria-hidden="true">&#xf12a;</i> Failed'; alert(error.message); }
        finally { button.disabled = false; }
      };
      row.querySelector('[data-action="edit"]').onclick = () => openEditor(stream);
      const addEntity = row.querySelector('[data-action="add-entity"]');
      if (addEntity) addEntity.onclick = async () => {
        addEntity.disabled = true;
        try {
          await api(`/api/streams/${encodeURIComponent(stream.id)}/add-entity`, {method:'POST'});
          coreNotice.textContent = 'Entity added.';
          await refresh();
        } catch (error) { coreNotice.textContent = error.message; }
        finally { addEntity.disabled = false; }
      };
      row.querySelector('[data-action="delete"]').onclick = async () => {
        if (!confirm(`Delete ${stream.name}? Its Web View entity and references on the Remote will also be removed.`)) return;
        const button = row.querySelector('[data-action="delete"]');
        button.disabled = true;
        try {
          await api(`/api/streams/${encodeURIComponent(stream.id)}`, {method:'DELETE'});
          coreNotice.textContent = 'Stream and entity removed.';
          await refresh();
        } catch (error) { coreNotice.textContent = error.message; }
        finally { button.disabled = false; }
      };
      performanceRows.set(stream.id, row.querySelector('[data-performance]'));
      list.append(row);
    }
    streamsEl.append(list);
  }

  function openEditor(stream = null) {
    editing = stream; form.reset(); setEditorStatus(); document.getElementById('editorTitle').textContent = stream ? 'Edit stream' : 'Add stream';
    const idInput = form.elements.id; idInput.disabled = Boolean(stream);
    if (stream) for (const [key, value] of Object.entries(stream)) if (form.elements[key]) form.elements[key].value = value ?? '';
    const savedBackground = stream?.background_color || '#000000';
    backgroundColor.value = /^#[0-9a-f]{6}$/i.test(savedBackground) ? savedBackground : '#000000';
    updateBackgroundPicker();
    syncProtocolFromUrl();
    invalidateAnalysis();
    updateMode();
    dialog.showModal();
  }

  function updateTransportVisibility() {
    const isRtsp = protocolSelect.value === 'rtsp' || protocolSelect.value === 'rtsps';
    for (const el of form.querySelectorAll('[data-rtsp-only]')) el.hidden = !isRtsp;
    // Retain the saved RTSP preference in the form. It is ignored for other protocols.
  }

  function syncProtocolFromUrl() {
    const input = form.elements.source_url;
    const value = input.value.trim();
    const match = /^([a-z][a-z0-9+.-]*):\/\//i.exec(value);
    if (match && supportedProtocols.has(match[1].toLowerCase())) protocolSelect.value = match[1].toLowerCase();
    input.setCustomValidity(match && !supportedProtocols.has(match[1].toLowerCase()) ? 'Unsupported protocol.' : '');
    updateTransportVisibility();
  }

  function sourceAddress() {
    const value = form.elements.source_url.value.trim();
    if (!value) return value;
    return /^[a-z][a-z0-9+.-]*:\/\//i.test(value) ? value : protocolSelect.value + '://' + value;
  }

  protocolSelect.addEventListener('change', () => {
    const input = form.elements.source_url;
    const value = input.value.trim();
    if (value) input.value = protocolSelect.value + '://' + value.replace(/^[a-z][a-z0-9+.-]*:\/\//i, '');
    input.setCustomValidity('');
    updateTransportVisibility();
    invalidateAnalysis();
  });

  function updateMode() {
    const passthrough = modeSelect.value === 'mjpeg';
    for (const el of form.querySelectorAll('[data-transcode-only]')) el.hidden = passthrough;
    for (const el of form.querySelectorAll('[data-mjpeg-only]')) el.hidden = !passthrough;
  }
  function invalidateAnalysis() {
    analysisGeneration += 1;
    recommendation = null;
    applyRecommendation.hidden = true;
    analyzeButton.disabled = false;
    analysisResult.textContent = 'Analyze for recommended settings. Skip analysis for single-client sources.';
  }
  modeSelect.addEventListener('change', updateMode);
  form.elements.source_url.addEventListener('input', () => { syncProtocolFromUrl(); invalidateAnalysis(); });
  form.elements.rtsp_transport.addEventListener('change', invalidateAnalysis);
  dialog.addEventListener('close', invalidateAnalysis);
  analyzeButton.onclick = async () => {
    if (!form.elements.source_url.reportValidity()) return;
    const generation = ++analysisGeneration;
    recommendation = null;
    applyRecommendation.hidden = true;
    analyzeButton.disabled = true;
    analysisResult.textContent = 'Analyzing source…';
    try {
      const report = await api('/api/analyze-source', {method: 'POST', body: {
        source_url: sourceAddress(),
        rtsp_transport: form.elements.rtsp_transport.value
      }});
      if (generation !== analysisGeneration || !dialog.open) return;
      const s = report.source, rec = report.recommendation;
      recommendation = rec;
      const bitrate = s.bitrate_bps == null ? 'Bitrate not reported' : `${(s.bitrate_bps / 1000000).toFixed(2)} Mbps (${s.bitrate_kind})`;
      analysisResult.textContent = `${s.codec.toUpperCase()} · ${s.width} × ${s.height} · ${s.fps ?? 'Unknown'} FPS · ${bitrate}${s.megapixels_per_second == null ? '' : ' · ' + s.megapixels_per_second + ' MP/s'}\nRecommended: ${rec.mjpeg_passthrough ? `MJPEG passthrough · ${rec.fps} FPS limit` : `${rec.max_width} px · ${rec.fps} FPS · JPEG quality ${rec.jpeg_quality}`}\n${rec.explanation}\n${report.disclaimer}`;
      applyRecommendation.hidden = false;
    } catch (error) {
      if (generation === analysisGeneration) analysisResult.textContent = error.message;
    } finally {
      if (generation === analysisGeneration) analyzeButton.disabled = false;
    }
  };
  applyRecommendation.onclick = () => {
    if (!recommendation) return;
    for (const key of ['max_width', 'fps', 'jpeg_quality']) form.elements[key].value = recommendation[key];
    if (recommendation.mjpeg_passthrough) modeSelect.value = 'mjpeg';
    else modeSelect.value = 'transcode';
    updateMode();
    setEditorStatus('Applied. Save to use.', 'ok');
  };

  form.onsubmit = async (event) => {
    event.preventDefault(); if (!form.reportValidity()) return;
    const body = Object.fromEntries(new FormData(form)); for (const key of ['fps', 'max_width', 'jpeg_quality', 'idle_timeout']) body[key] = Number(body[key]);
    body.source_url = sourceAddress();
    body.background_color = backgroundColor.value;
    setEditorStatus('Saving…');
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    try {
      const result = editing ? await api(`/api/streams/${encodeURIComponent(editing.id)}`, {method:'PUT',body}) : await api('/api/streams', {method:'POST',body});
      coreNotice.textContent = result.entity_error ? 'Stream saved, but entity not added: ' + result.entity_error + ' Use Add entity to retry.' : 'Stream saved.';
      setEditorStatus('Saved.', 'ok');
      dialog.close();
      await refresh();
    }
    catch (error) { setEditorStatus(error.message, 'error'); }
    finally { button.disabled = false; }
  };

  document.getElementById('probe').onclick = async () => {
    if (!editing) { setEditorStatus('Save before testing.', 'error'); return; }
    setEditorStatus('Waiting for a frame…');
    try { const result = await api(`/api/streams/${encodeURIComponent(editing.id)}/probe`, { method: 'POST' }); setEditorStatus(`Received frame ${result.sequence} (${Number(result.bytes).toLocaleString()} bytes).`, 'ok'); }
    catch (error) { setEditorStatus(error.message, 'error'); }
  };
  document.getElementById('newStream').onclick = () => openEditor();
  document.getElementById('closeEditor').onclick = () => {
    invalidateAnalysis();
    setEditorStatus();
    dialog.close();
  };
  settingsForm.onsubmit = async event => {
    event.preventDefault();
    if (!coreReady || !settingsForm.reportValidity()) return;
    saveSettings.disabled = true;
    settingsStatus.textContent = 'Saving…';
    try {
      const result = await api('/api/settings', { method: 'PUT', body: { public_base_url: publicBase.value, continuous_streaming: continuousStreaming.value === 'on' } });
      savedBase = result.public_base_url;
      await refresh();
      settingsDialog.close();
    } catch (error) { settingsStatus.textContent = error.message; }
    finally { saveSettings.disabled = !coreReady; }
  };
  const number = (value, digits = 1) => value == null ? '—' : Number(value).toFixed(digits);
  const mib = value => value == null ? '—' : number(value / 1048576);
  async function refreshPerformance() {
    if (!coreReady || performanceBusy || document.hidden) return;
    performanceBusy = true;
    try {
      const report = await api('/api/performance');
      for (const [id, el] of performanceRows) {
        if (!el) continue;
        const s = report.streams[id];
        if (!s) { el.textContent = 'No performance data'; continue; }
        if (!s.running) { el.textContent = s.error ? `Idle · ${s.error}` : 'Idle · open a viewer to start decoding'; continue; }
        el.textContent = [
          s.source_video || 'Probing source',
          s.decoder_mode,
          `${number(s.encoded_fps)} output FPS / ${number(s.delivered_fps)} total viewer FPS`,
          `${s.viewers} viewers`,
          `${number(s.average_jpeg_bytes / 1024)} KiB/frame · ${number(s.delivery_mbps, 2)} Mbps`,
          `FFmpeg ${number(s.ffmpeg_cpu_percent)}% CPU · ${mib(s.ffmpeg_rss_bytes)} MiB · speed ${s.ffmpeg_speed || '—'}`,
          `Frame age ${number(s.frame_age_ms, 0)} ms`,
          `Skipped: pipeline ${s.pipeline_drops}, viewers ${s.viewer_drops} · failed attempts ${s.decoder_errors}`,
          s.last_fallback ? `Fallback: ${s.last_fallback}` : '',
          s.decoder_error_detail ? `Decoder error: ${s.decoder_error_detail}` : ''
        ].filter(Boolean).join(' · ');
      }
    } catch (_) {
      for (const el of performanceRows.values()) el.textContent = 'Performance data temporarily unavailable';
    } finally { performanceBusy = false; }
  }
  setInterval(refreshPerformance, 2000);
  document.addEventListener('visibilitychange', refreshPerformance);
  initialize().then(refreshPerformance).catch((error) => { health.textContent = 'Unavailable'; health.className = 'status status--error'; streamsEl.innerHTML = `<div class="card empty-state"><i class="fa" aria-hidden="true">&#xf12a;</i><span class="empty-state__title">Could not load Stream View</span><span class="uc-body-s uc-text-secondary">${escapeHtml(error.message)}</span></div>`; });
})();
