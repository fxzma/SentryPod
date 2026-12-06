/* ---------- 详细日志录制与浏览器诊断黑匣子 ---------- */
(function () {
  const MAX_CLIENT_EVENTS = 250;
  const SS_KEY = 'tsf_diag_client_events_v1';
  let clientEvents = [];
  let droppedEvents = 0;
  let diagState = { recording: false, level: 'INFO', started_ts: 0, elapsed_sec: 0, max_sec: 1800, note: '', bundle: null };
  let diagAnchorMono = 0;
  let diagAnchorElapsed = 0;
  let diagTickTimer = null;
  let diagNoteTimer = null;
  let diagBusy = false;

  function _nowIso() {
    const d = new Date();
    const p = n => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' +
      p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()) + '.' +
      String(d.getMilliseconds()).padStart(3, '0');
  }

  function _scrubUrl(raw) {
    try {
      const u = new URL(String(raw || ''), location.origin);
      const q = new URLSearchParams(u.search);
      for (const k of Array.from(q.keys())) {
        if (/token|key|secret|pass|auth|cookie|sig/i.test(k)) q.set(k, '***');
      }
      const qs = q.toString();
      return u.pathname + (qs ? '?' + qs : '');
    } catch (e) {
      return String(raw || '').split('#')[0].slice(0, 160);
    }
  }

  function _saveSessionEvents() {
    if (!diagState.recording) return;
    try {
      sessionStorage.setItem(SS_KEY, JSON.stringify({ events: clientEvents.slice(-MAX_CLIENT_EVENTS), dropped: droppedEvents }));
    } catch (e) {}
  }

  function _restoreSessionEvents() {
    try {
      const raw = sessionStorage.getItem(SS_KEY);
      if (!raw) return;
      const obj = JSON.parse(raw);
      if (obj && Array.isArray(obj.events)) {
        clientEvents = obj.events.slice(-MAX_CLIENT_EVENTS);
        droppedEvents = Number(obj.dropped || 0);
      }
    } catch (e) {}
  }

  function _clearSessionEvents() {
    try { sessionStorage.removeItem(SS_KEY); } catch (e) {}
  }

  function diagPushClient(lvl, tag, detail) {
    const entry = {
      t: _nowIso(),
      lvl: String(lvl || 'INFO').toUpperCase(),
      tag: String(tag || 'ui').slice(0, 48),
      msg: String(detail || '').slice(0, 300)
    };
    clientEvents.push(entry);
    if (clientEvents.length > MAX_CLIENT_EVENTS) {
      clientEvents.shift();
      droppedEvents++;
    }
    if (diagState.recording) _saveSessionEvents();
  }
  window.diagMark = function (tag, detail, lvl) {
    const lv = lvl ? String(lvl).toUpperCase() : 'DEBUG';
    if (lv === 'ERROR' || lv === 'WARN' || diagState.recording) {
      diagPushClient(lv, tag, detail);
    }
  };

  _restoreSessionEvents();

  // Always capture fatal JS errors & unhandled promise rejections (zero network cost)
  window.addEventListener('error', ev => {
    const tgt = ev && ev.target;
    if (tgt && tgt.tagName === 'VIDEO') {
      const err = tgt.error;
      diagPushClient('ERROR', 'video_error', 'code=' + (err ? err.code : '?') + ' msg=' + (err ? (err.message || '') : '') + ' src=' + _scrubUrl(tgt.currentSrc || tgt.src || ''));
      return;
    }
    if (ev && ev.message) {
      diagPushClient('ERROR', 'js_error', String(ev.message) + ' @ ' + _scrubUrl(ev.filename || '') + ':' + (ev.lineno || 0));
    }
  }, true);

  window.addEventListener('unhandledrejection', ev => {
    const r = ev && ev.reason;
    const msg = r && r.message ? r.message : String(r || 'rejected');
    diagPushClient('ERROR', 'promise_reject', msg);
  });

  // Capture video stalls/waiting only when recording DEBUG
  document.addEventListener('stalled', ev => {
    if (diagState.recording && ev && ev.target && ev.target.tagName === 'VIDEO') {
      const v = ev.target;
      diagPushClient('WARN', 'video_stalled', 't=' + (v.currentTime || 0).toFixed(2) + ' rs=' + v.readyState + ' ns=' + v.networkState);
    }
  }, true);

  // Lightweight fetch observer: INFO mode only records errors/slow(>=2.5s); DEBUG records API/HLS timings
  if (typeof window.fetch === 'function' && !window.fetch.__tsfDiagWrapped) {
    const origFetch = window.fetch.bind(window);
    const wrappedFetch = function (input, init) {
      const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : '');
      const cleanPath = _scrubUrl(urlStr);
      if (cleanPath.startsWith('/api/diag/')) return origFetch(input, init);
      const t0 = performance.now();
      return origFetch(input, init).then(resp => {
        const ms = Math.round(performance.now() - t0);
        const st = resp ? resp.status : 0;
        if (st >= 500 || (st >= 400 && st !== 401)) {
          diagPushClient('WARN', 'fetch_http', st + ' ' + ms + 'ms ' + cleanPath);
        } else if (ms >= 2500) {
          diagPushClient('WARN', 'fetch_slow', st + ' ' + ms + 'ms ' + cleanPath);
        } else if (diagState.recording && cleanPath !== '/api/system-status' && (cleanPath.startsWith('/api/') || cleanPath.includes('index.m3u8') || cleanPath.includes('init.mp4'))) {
          diagPushClient('DEBUG', 'fetch', st + ' ' + ms + 'ms ' + cleanPath);
        }
        return resp;
      }, err => {
        const ms = Math.round(performance.now() - t0);
        if (!err || err.name !== 'AbortError') {
          diagPushClient('ERROR', 'fetch_fail', ms + 'ms ' + cleanPath + ' ' + (err && err.message ? err.message : String(err || '')));
        }
        throw err;
      });
    };
    wrappedFetch.__tsfDiagWrapped = true;
    window.fetch = wrappedFetch;
  }

  function _samplePlayerVideos() {
    try {
      const pl = document.getElementById('player');
      if (!pl || !pl.classList.contains('open')) return null;
      const grid = document.getElementById('vgrid');
      const vids = grid ? [...grid.querySelectorAll('video')].filter(v => !v._parked) : [];
      const fmtBuf = v => {
        try {
          const out = [];
          for (let i = 0; i < (v.buffered ? v.buffered.length : 0); i++) {
            out.push(v.buffered.start(i).toFixed(1) + '-' + v.buffered.end(i).toFixed(1));
          }
          return out.join(',') || '-';
        } catch (e) { return '?'; }
      };
      const items = vids.map(v => {
        const q = typeof v.getVideoPlaybackQuality === 'function' ? v.getVideoPlaybackQuality() : null;
        return {
          cam: v.dataset.cam || '',
          q: v.dataset.quality || '',
          rs: v.readyState,
          ns: v.networkState,
          t: Number((v.currentTime || 0).toFixed(2)),
          dur: Number.isFinite(v.duration) ? Number(v.duration.toFixed(1)) : -1,
          p: v.paused ? 1 : 0,
          sk: v.seeking ? 1 : 0,
          vw: v.videoWidth || 0,
          vh: v.videoHeight || 0,
          vf: q ? (q.totalVideoFrames + '/' + q.droppedVideoFrames) : '-',
          buf: fmtBuf(v),
          sb: v.dataset.startBuffer ? 1 : 0,
          pos: v.dataset.positioning ? 1 : 0,
          fr: v.dataset.frameReady ? 1 : 0,
          mse: v.dataset.mse ? 1 : 0,
          err: v.error ? v.error.code : 0
        };
      });
      return {
        q: typeof curQ !== 'undefined' ? curQ : '',
        camSel: typeof camSel !== 'undefined' ? camSel : '',
        wp: typeof wantedPlay !== 'undefined' ? (wantedPlay ? 1 : 0) : -1,
        ov: typeof overviewPosition !== 'undefined' && overviewPosition !== null ? Number(overviewPosition.toFixed(2)) : null,
        curtain: !!(grid && grid.classList.contains('curtain')),
        vids: items
      };
    } catch (e) { return null; }
  }

  function _collectClientPayload() {
    const nav = navigator || {};
    const conn = nav.connection || nav.mozConnection || nav.webkitConnection;
    const htmlEl = document.documentElement;
    return {
      env: {
        ua: nav.userAgent || '',
        platform: nav.platform || '',
        lang: (typeof LANG !== 'undefined' ? LANG : (nav.language || '')),
        viewport: window.innerWidth + 'x' + window.innerHeight,
        screen: (window.screen ? (screen.width + 'x' + screen.height) : ''),
        dpr: window.devicePixelRatio || 1,
        online: nav.onLine,
        connection: conn ? { type: conn.effectiveType || conn.type || '', downlink: conn.downlink, rtt: conn.rtt } : null,
        tz: (typeof Intl !== 'undefined' && Intl.DateTimeFormat) ? (Intl.DateTimeFormat().resolvedOptions().timeZone || '') : '',
        client_ts: Math.floor(Date.now() / 1000),
        theme: htmlEl ? (htmlEl.getAttribute('data-theme') || '') : '',
        ui_style: htmlEl ? (htmlEl.getAttribute('data-style') || '') : '',
        quality: (typeof curQ !== 'undefined' ? curQ : ''),
        view_mode: (typeof viewMode !== 'undefined' ? viewMode : ''),
        page_url_path: location.pathname || '/'
      },
      player_snapshot: _samplePlayerVideos(),
      events: clientEvents.slice(-MAX_CLIENT_EVENTS),
      dropped_events: droppedEvents
    };
  }

  function _fmtMMSS(sec) {
    const s = Math.max(0, Math.floor(Number(sec || 0)));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return String(m).padStart(2, '0') + ':' + String(r).padStart(2, '0');
  }

  function _fmtBytes(b) {
    const n = Number(b || 0);
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(2) + ' MB';
  }

  function _currentElapsed() {
    if (!diagState.recording) return 0;
    const dt = (performance.now() - diagAnchorMono) / 1000;
    return Math.min(diagState.max_sec || 1800, Math.max(0, diagAnchorElapsed + dt));
  }

  function _triggerAutoDownload(url, filename) {
    if (!url) return;
    try {
      const a = document.createElement('a');
      a.href = url;
      if (filename) a.download = filename;
      a.rel = 'noopener';
      a.style.display = 'none';
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { try { a.remove(); } catch (e) {} }, 1000);
    } catch (e) {}
  }

  function _renderDiagUI() {
    const toggle = document.getElementById('diag-toggle');
    const badge = document.getElementById('diag-badge');
    const liveBar = document.getElementById('diag-live-bar');
    const liveTxt = document.getElementById('diag-live-txt');
    const noteEl = document.getElementById('diag-note');
    const dlBar = document.getElementById('diag-dl-bar');
    const dlTitle = document.getElementById('diag-dl-title');
    const dlMeta = document.getElementById('diag-dl-meta');
    const dlLink = document.getElementById('diag-dl-link');
    const nowBtn = document.getElementById('diag-now-btn');

    const rec = !!diagState.recording;
    const maxSec = Number(diagState.max_sec || 1800);
    const elapsed = _currentElapsed();
    const b = diagState.bundle;

    if (toggle) {
      toggle.checked = rec;
      toggle.disabled = diagBusy;
    }
    if (nowBtn) nowBtn.disabled = diagBusy;

    if (badge) {
      badge.className = 'policy-lock-tag diag-badge' + (rec ? ' rec' : '');
      badge.textContent = rec ? t('录制中 · DEBUG') : t('待机 · INFO');
    }

    if (liveBar && liveTxt) {
      const isTimeoutBundle = !rec && b && b.auto_stopped;
      liveBar.className = 'diag-live-bar' + (rec ? ' rec' : (isTimeoutBundle ? ' timeout' : ''));
      if (rec) {
        const s = t('正在录制 · 已录 ') + _fmtMMSS(elapsed) + ' / ' + t('最长 ') + _fmtMMSS(maxSec);
        liveTxt.textContent = s;
        liveTxt.title = s;
      } else if (isTimeoutBundle) {
        const s = t('上次录制已满 30:00 自动切回 INFO，下方可直接下载诊断包');
        liveTxt.textContent = s;
        liveTxt.title = s;
      } else {
        const s = t('当前为标准模式（INFO），平时零额外写卡；开启后零重启热切为详细录制');
        liveTxt.textContent = s;
        liveTxt.title = s;
      }
    }

    if (noteEl && rec && diagState.note && document.activeElement !== noteEl && !noteEl.value) {
      noteEl.value = diagState.note;
    }

    if (dlBar && dlTitle && dlMeta && dlLink) {
      if (b && b.download_url) {
        dlBar.className = 'diag-dl-bar ready';
        dlTitle.textContent = b.auto_stopped
          ? t('上次录制已满 30:00 自动打包完成，可随时下载')
          : t('诊断包已生成（如未自动弹出下载，请点击右侧按钮）');
        const metaParts = [b.filename || 'sentrypod-diag.tar.gz', _fmtBytes(b.size)];
        if (b.duration_sec > 0) metaParts.push(t('录制 ') + _fmtMMSS(b.duration_sec));
        if (b.created_at) metaParts.push(b.created_at);
        dlMeta.textContent = metaParts.join(' · ');
        dlMeta.title = dlMeta.textContent;
        dlLink.href = b.download_url;
        dlLink.setAttribute('download', b.filename || 'sentrypod-diag.tar.gz');
        dlLink.textContent = t('若未自动弹出下载，请点此手动下载诊断包');
        dlLink.hidden = false;
      } else {
        dlBar.className = 'diag-dl-bar';
        dlTitle.textContent = t('暂无待下载的诊断包');
        dlMeta.textContent = t('关闭录制开关或点击右上角按钮后，此处会常驻原生手动下载链接（兼容 iOS Safari / 车载浏览器）');
        dlMeta.title = dlMeta.textContent;
        dlLink.href = '#';
        dlLink.hidden = true;
      }
    }
  }

  function _syncTimer() {
    if (diagTickTimer) {
      clearInterval(diagTickTimer);
      diagTickTimer = null;
    }
    if (diagState.recording) {
      let tickN = 0;
      diagTickTimer = setInterval(() => {
        if (!diagState.recording) {
          clearInterval(diagTickTimer);
          diagTickTimer = null;
          return;
        }
        tickN += 1;
        if (tickN % 2 === 1) {
          const snap = _samplePlayerVideos();
          if (snap && snap.vids.length) {
            const summary = snap.vids.map(v =>
              v.cam[0] + ':rs=' + v.rs + ',ns=' + v.ns + ',t=' + v.t + ',p=' + v.p + ',sk=' + v.sk +
              ',sb=' + v.sb + ',fr=' + v.fr + ',wh=' + v.vw + 'x' + v.vh + ',vf=' + v.vf + ',b=' + v.buf + (v.err ? ',e=' + v.err : '')
            ).join(' | ');
            diagPushClient('DEBUG', 'vstate', 'q=' + snap.q + ' cam=' + snap.camSel + ' wp=' + snap.wp + ' ov=' + snap.ov + ' curt=' + (snap.curtain ? 1 : 0) + ' ' + summary);
          }
        }
        const el = _currentElapsed();
        _renderDiagUI();
        // Auto-refresh once backend 30-min timeout expires
        if (el >= Number(diagState.max_sec || 1800)) {
          diagLoad();
        }
      }, 1000);
    }
  }

  function _applyServerState(j) {
    if (!j || typeof j !== 'object') return;
    diagState = {
      recording: !!j.recording,
      level: j.level || (j.recording ? 'DEBUG' : 'INFO'),
      started_ts: Number(j.started_ts || 0),
      elapsed_sec: Number(j.elapsed_sec || 0),
      max_sec: Number(j.max_sec || 1800),
      note: j.note || '',
      bundle: j.bundle || null
    };
    diagAnchorMono = performance.now();
    diagAnchorElapsed = diagState.elapsed_sec;
    _renderDiagUI();
    _syncTimer();
  }

  window.diagLoad = async function () {
    try {
      const r = await fetch('/api/diag/status', { cache: 'no-store' });
      if (!r.ok) return;
      const j = await r.json();
      _applyServerState(j);
    } catch (e) {}
  };

  window.diagBootSync = function () {
    window.diagLoad();
  };

  window.diagToggle = async function (checked) {
    if (diagBusy) return;
    const noteEl = document.getElementById('diag-note');
    const noteVal = noteEl ? noteEl.value.trim() : '';
    diagBusy = true;
    _renderDiagUI();
    try {
      if (checked) {
        clientEvents = [];
        droppedEvents = 0;
        _clearSessionEvents();
        const r = await fetch('/api/diag/start', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ note: noteVal })
        });
        const j = await r.json();
        _applyServerState(j);
        diagPushClient('INFO', 'diag_start', 'note=' + (noteVal || '-'));
        toast(t('已开启详细日志录制（DEBUG），请去复现问题后关闭开关'));
      } else {
        diagPushClient('INFO', 'diag_stop', 'user_stop');
        const payload = { note: noteVal, client_log: _collectClientPayload() };
        const r = await fetch('/api/diag/stop', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        const j = await r.json();
        _clearSessionEvents();
        _applyServerState(j);
        if (j && j.bundle && j.bundle.download_url) {
          _triggerAutoDownload(j.bundle.download_url, j.bundle.filename);
          toast(t('已切回 INFO 并生成诊断包，如未自动下载请点绿色按钮'));
        }
      }
    } catch (e) {
      toast('❌ ' + t('操作失败，请重试'));
      await window.diagLoad();
    } finally {
      diagBusy = false;
      _renderDiagUI();
    }
  };

  window.diagSnapshotNow = async function () {
    if (diagBusy) return;
    const noteEl = document.getElementById('diag-note');
    const noteVal = noteEl ? noteEl.value.trim() : '';
    diagBusy = true;
    _renderDiagUI();
    try {
      const r = await fetch('/api/diag/snapshot', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note: noteVal, client_log: _collectClientPayload() })
      });
      const j = await r.json();
      _applyServerState(j);
      if (j && j.bundle && j.bundle.download_url) {
        _triggerAutoDownload(j.bundle.download_url, j.bundle.filename);
        toast(t('诊断包已生成，如未自动下载请点绿色按钮'));
      }
    } catch (e) {
      toast('❌ ' + t('生成诊断包失败，请重试'));
    } finally {
      diagBusy = false;
      _renderDiagUI();
    }
  };

  window.diagNoteInput = function (val) {
    if (!diagState.recording) return;
    if (diagNoteTimer) clearTimeout(diagNoteTimer);
    diagNoteTimer = setTimeout(() => {
      fetch('/api/diag/note', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note: String(val || '').trim() })
      }).catch(() => {});
    }, 500);
  };
})();
