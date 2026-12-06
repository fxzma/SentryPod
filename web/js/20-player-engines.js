
async function openPlayer(ev, live = false, camera = '', clipName = '') {
  const firstOpen = !byId('player').classList.contains('open');
  if (firstOpen) listScroll = window.scrollY;
  closePlayback();
  watchId = newClientId();
  trafficSample = {time:performance.now(), bytes:0};
  setTrafficValue('play-rate', null); setTrafficValue('play-bytes', 0);
  const ticket = sessionId;
  liveMode = live;
  followLatest = live;
  libraryCat = live ? 'RecentClips' : currentCat;
  byId('tpanel').classList.toggle('show', libraryCat !== 'SentryClips');
  resetHud();
  const inArchive = ev ? (typeof ev.in_archive === 'boolean' ? ev.in_archive : (ev.videos || []).some(v => v.source !== 'image')) : false;
  playerRecording = ev ? {cat:libraryCat, name:ev.name, clips:ev.clips || [ev.name], locked:!!ev.locked, lock_unknown:!!ev.lock_unknown, in_archive:inArchive, label:evTime(ev)} : null;
  updateRecordingActions();
  curQ = localStorage.getItem(live ? 'tsfliveq' : 'tsfq3') || (live && localStorage.getItem('tsfq3')) || defaultQuality;
  if (!Q_LIST.some(([q]) => q === curQ)) curQ = defaultQuality;
  renderQSel();
  byId('player').classList.add('open');
  byId('player').classList.toggle('live-mode', live);
  document.body.classList.add('watching');
  syncOverlayScroll();
  byId('livep').hidden = true;
  byId('player').classList.remove('has-live-bar');
  byId('src-badge').hidden = true;
  byId('ptitle').textContent = live ? t('实时预览') : evTime(ev);
  byId('vgrid').textContent = '正在加载录像…';
  byId('vgrid').classList.add('loading');
  byId('trigger-marker').hidden = true;
  byId('seek').disabled = true;
  wantedPlay = true;
  byId('ppbtn').disabled = false;
  updateControls();
  showLibrary(ev);
  indexRequest = new AbortController();
  try {
    const groups = await fetchTimeline(libraryCat, clipName || (ev && ev.name), indexRequest.signal);
    if (ticket !== sessionId) return false;
    curClips = groups;
    if (playerRecording && playerRecording.in_archive === false && curClips.some(g => (playerRecording.cat !== 'RecentClips' || g.event?.name === playerRecording.name) && (g.vids || []).some(v => v.source === 'archive'))) {
      playerRecording.in_archive = true;
      updateRecordingActions();
    }
    if (live) liveRestart();
    if (!curClips.length) {
      byId('vgrid').textContent = live ? '等待新录像' : '暂无录像';
      if (!live) { wantedPlay = false; byId('ppbtn').disabled = true; }
      updateControls();
      return false;
    }
    updateCameras();
    if (typeof window.diagMark === 'function') {
      window.diagMark('player_open', 'cat=' + libraryCat + ' clips=' + curClips.length +
        ' cam_n=' + allCameras.length + ' cams=' + allCameras.join(',') +
        ' q=' + curQ + ' live=' + (live ? 1 : 0));
    }
    if (live) {
      startLivePreview();
    } else {
      const initial = curClips.find(c => c.event.name === (clipName || ev.name)) || curClips[0];
      const stamp = (ev.meta || {}).timestamp;
      const seconds = stamp && clipEpoch(String(stamp).replace('T', '_').slice(0, 19).replace(/:(\d\d)/g, '-$1')) / 1000;
      const matches = seconds ? curClips.filter(c => seconds >= c.sourceStart && seconds < c.sourceStart + c.length) : [];
      triggerSource = matches.length === 1 ? {key:matches[0].key, offset:seconds-matches[0].sourceStart} : null;
      triggerTime = matches.length === 1 ? matches[0].start + seconds - matches[0].sourceStart : null;
      const target = locateWall(triggerTime === null ? initial.start : triggerTime - 5);
      const preferred = camera || triggerCam(ev);
      camSel = preferred === '__all' || preferred === 'all' ? 'all'
        : allCameras.includes(preferred) ? preferred : (curClips[target.ix].vids.find(v => v.cam === 'front') || curClips[target.ix].vids[0]).cam;
      showClip(target.ix, target.offset);
    }
    if (typeof scheduleGapEvidence === 'function') scheduleGapEvidence(1200, 4500);
    else loadGapEvidence();
    syncTimer = setInterval(tick, 100);
    return true;
  } catch (error) {
    if (ticket === sessionId) {
      wantedPlay = false;
      byId('ppbtn').disabled = true;
      updateControls();
      byId('vgrid').textContent = '录像加载失败';
      const retry = document.createElement('button');
      retry.textContent = '重试'; retry.onclick = () => openPlayer(ev, live, camera);
      byId('vgrid').append(retry);
    }
    return false;
  }
}

let cameraBarSignature = '';
function cameraBar() {
  const pill = typeof byId === 'function' ? byId('cam-all-pill') : null;
  const sxhAll = typeof byId === 'function' ? byId('sxh-all-btn') : null;
  const sxhCam = typeof byId === 'function' ? byId('sxh-cam') : null;
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  const mask = typeof byId === 'function' ? byId('startmask') : null;
  const park = typeof byId === 'function' ? byId('parkmask') : null;
  const loading = !!(grid && grid.classList && grid.classList.contains('loading'));
  const maskShown = !!((mask && mask.classList && mask.classList.contains('show')) ||
    (park && park.classList && park.classList.contains('show')));
  const show = !loading && !maskShown && allCameras.length > 1 && camSel !== 'all';
  const n = allCameras.length;
  const allTxt = (typeof LANG === 'undefined' || LANG === 'zh') ? (n + '路全览') : (n + ' ' + t('全览'));
  if (pill) {
    pill.hidden = !show;
    if (show) {
      const txt = typeof byId === 'function' ? byId('cam-all-txt') : null;
      if (txt) txt.textContent = allTxt;
    }
  }
  if (sxhAll) {
    sxhAll.hidden = !show;
    if (show) {
      const stxt = typeof byId === 'function' ? byId('sxh-all-txt') : null;
      if (stxt) stxt.textContent = allTxt;
    }
  }
  if (sxhCam) {
    sxhCam.textContent = camSel === 'all' ? (n > 1 ? allTxt : t('全览')) : (typeof camLabel === 'function' ? camLabel(camSel) : String(camSel || '—'));
  }
  const bar = typeof byId === 'function' ? byId('cambar') : null;
  if (!bar) return;
  const cams = [...allCameras, 'all'];
  const sig = LANG + '|' + cams.join(',');
  bar.classList.toggle('show', allCameras.length > 1);
  if (sig !== cameraBarSignature || bar.children.length !== cams.length) {
    cameraBarSignature = sig;
    bar.replaceChildren();
    for (const cam of cams) {
      const button = document.createElement('button');
      button.dataset.cam = cam;
      button.textContent = cam === 'all' ? t('全览') : camLabel(cam);
      button.onclick = () => setCam(cam);
      bar.append(button);
    }
  }
  for (const button of bar.children) {
    const on = button.dataset.cam === camSel;
    button.classList.toggle('on', on);
    button.setAttribute('aria-pressed', String(on));
  }
}

function setCam(cam) {
  if (!curClips.length || cam === camSel || (cam !== 'all' && !allCameras.includes(cam))) return;
  const position = playbackOffset();
  camSel = cam;
  showClip(curClipIx, position, false, false, true);
}

const hlsPreview = document.createElement('video').canPlayType('application/vnd.apple.mpegurl');
const PREVIEW_START_SECONDS = 0.55;
const PREVIEW_360_START_SECONDS = 0.55;
const PREVIEW_480_START_SECONDS = 0.55;
const PREVIEW_HD_START_SECONDS = 0.55;
const PREVIEW_HD_RECOVERY_SECONDS = 0.55;
const PREVIEW_READ_AHEAD_SECONDS = 35;
const PREVIEW_HD_READ_AHEAD_SECONDS = 24;
let seekGen = 1;
let _partsSpecCache = null;
let _partsSpecInflight = null;
function snapPreviewOffset(offset, maxLen) {
  if (!Number.isFinite(offset) || offset <= 0) return 0;
  const cap = Number.isFinite(maxLen) && maxLen > 0 ? maxLen : Infinity;
  if (offset >= cap - 1.2) return offset;
  const base = Math.floor(offset);
  const frac = offset - base;
  if (frac >= 0.65 && base + 1 < cap - 0.8) return base + 1;
  if (frac >= 0.38) return base;
  return offset;
}
function previewMime(quality, codec, mimeOverride) {
  if (mimeOverride) return mimeOverride;
  if (codec === 'h265' || codec === 'hevc') return 'video/mp4; codecs="hvc1.1.6.L120.B0"';
  return quality === '720p' ? 'video/mp4; codecs="avc1.42C01F"' : 'video/mp4; codecs="avc1.42C01E"';
}
function supportsHevcMse() {
  const Ctor = (typeof window !== 'undefined' && (window.MediaSource || window.ManagedMediaSource)) ||
    (typeof MediaSource !== 'undefined' ? MediaSource : (typeof ManagedMediaSource !== 'undefined' ? ManagedMediaSource : null));
  return !!(Ctor && typeof Ctor.isTypeSupported === 'function' && Ctor.isTypeSupported('video/mp4; codecs="hvc1.1.6.L120.B0"'));
}
function supportsPreviewMse(quality, codec, mimeOverride) {
  const Ctor = (typeof window !== 'undefined' && (window.MediaSource || window.ManagedMediaSource)) ||
    (typeof MediaSource !== 'undefined' ? MediaSource : (typeof ManagedMediaSource !== 'undefined' ? ManagedMediaSource : null));
  return !!(Ctor && typeof Ctor.isTypeSupported === 'function' && Ctor.isTypeSupported(previewMime(quality, codec, mimeOverride)));
}
function usesHlsJs(quality, codec, mimeOverride) {
  const HlsCtor = typeof window !== 'undefined' ? window.Hls : (typeof Hls !== 'undefined' ? Hls : null);
  return !!(HlsCtor && typeof HlsCtor.isSupported === 'function' && HlsCtor.isSupported() &&
    supportsPreviewMse(quality, codec, mimeOverride));
}
function usesPreviewParts(file) {
  return curQ !== 'orig' && videoDuration(file) &&
    (hlsPreview || supportsPreviewMse(curQ));
}

function hasPreviewLead(video, at = video.currentTime) {
  const end = Math.min(videoDuration(video) || Infinity, currentClip().length);
  // At the end of a clip, buffer only as far as playback can actually reach.
  const lead = Number(video.dataset.previewLead) || PREVIEW_START_SECONDS;
  const through = Math.max(at, Math.min(at + lead * baseRate, end - 0.08));
  return hasBufferedTime(video, at, through);
}

function previewLeadForQuality(q = curQ) {
  if (q === 'orig') return (typeof camSel !== 'undefined' && camSel === 'all') ? 1.8 : PREVIEW_START_SECONDS;
  if (q === '720p') return PREVIEW_HD_START_SECONDS;
  if (q === '360p') return PREVIEW_360_START_SECONDS;
  if (q === '480p') return PREVIEW_480_START_SECONDS;
  return PREVIEW_START_SECONDS;
}

function previewReadyToPlay(video) {
  return video.readyState >= 2 && !video.seeking && !video.dataset.positioning && hasPreviewLead(video);
}

async function readySource(file, quality, signal, openParts) {
  if (quality === 'orig') return file.url + '?watch=' + watchId;
  const gPart = (typeof seekGen === 'number' && seekGen > 0) ? '&g=' + seekGen : '';
  const wantHevc = !!(openParts && typeof supportsHevcMse === 'function' && supportsHevcMse());
  // DriveClips/RecentClips never pre-encode whole-file variants; SentryClips/SavedClips only
  // prewarm 480p whole-file variants in prewarm_loop(), and /api/timeline?gaps=0 tags each
  // clip's prewarm status + preview_spec so readySource can skip all 4x /api/playback-source RTTs.
  const hasPrewarmHint = Array.isArray(file && file.prewarm);
  const cachedMime = (typeof _partsSpecCache !== 'undefined' && _partsSpecCache &&
      _partsSpecCache.hevc === wantHevc && performance.now() - _partsSpecCache.at < 180000)
    ? (_partsSpecCache.quality === quality ? _partsSpecCache.mime
      : (_partsSpecCache.mimes && _partsSpecCache.mimes[quality]) || '')
    : '';
  if (hasPrewarmHint && cachedMime && file.prewarm.includes(quality)) {
    if (signal.aborted) return null;
    return file.url + '?q=' + quality + '&exact=1&watch=' + watchId + gPart;
  }
  const canSkipSourceProbe = /^\/media\/(DriveClips|RecentClips)\//.test(file.url || '') ||
    (quality !== '480p' && /^\/media\/(SentryClips|SavedClips)\//.test(file.url || '')) ||
    hasPrewarmHint;
  if (openParts && cachedMime && canSkipSourceProbe) {
    if (signal.aborted) return null;
    return openParts(_partsSpecCache.seconds, quality, _partsSpecCache.codec, cachedMime);
  }
  // Deduplicate concurrent cold-start /api/playback-source probes across all 4 cameras so
  // only 1 HTTP request is sent instead of 4 competing for Chrome's 6-connection pool.
  if (openParts && canSkipSourceProbe && typeof _partsSpecInflight !== 'undefined' &&
      _partsSpecInflight && _partsSpecInflight.quality === quality && _partsSpecInflight.hevc === wantHevc) {
    try {
      const shared = await new Promise((resolve, reject) => {
        if (signal.aborted) { reject(Error('aborted')); return; }
        const onAbort = () => reject(Error('aborted'));
        signal.addEventListener('abort', onAbort, {once: true});
        _partsSpecInflight.promise.then(
          val => { signal.removeEventListener('abort', onAbort); resolve(val); },
          err => { signal.removeEventListener('abort', onAbort); reject(err); }
        );
      });
      if (signal.aborted) return null;
      if (shared && shared.state === 'parts') {
        return openParts(shared.seconds, quality, shared.codec, shared.mime);
      }
    } catch (e) {
      if (signal.aborted) return null;
    }
  }
  const params = new URLSearchParams({file: file.url, q: quality});
  if (openParts) {
    params.set('parts', '1');
    if (wantHevc) params.set('hevc', '1');
  }
  let resolveShared = null, rejectShared = null, ownShared = null;
  if (openParts && canSkipSourceProbe && typeof _partsSpecInflight !== 'undefined' && !_partsSpecInflight) {
    const p = new Promise((res, rej) => { resolveShared = res; rejectShared = rej; });
    p.catch(() => {});
    ownShared = {quality, hevc: wantHevc, promise: p};
    _partsSpecInflight = ownShared;
  }
  const deadline = performance.now() + 30000;
  let info;
  try {
    while (!signal.aborted) {
      const remaining = deadline - performance.now();
      if (remaining <= 0) throw Error('source timeout');
      const request = new AbortController();
      const abort = () => request.abort();
      signal.addEventListener('abort', abort, {once:true});
      const timeout = setTimeout(abort, remaining);
      try {
        const response = await fetch('/api/playback-source?' + params, {signal:request.signal, cache:'no-store'});
        if (response.status !== 503) {
          if (!response.ok) throw Error('source');
          info = await response.json();
          break;
        }
      } catch (e) {
        if (!(e instanceof TypeError) || request.signal.aborted || signal.aborted) throw e;
      } finally {
        clearTimeout(timeout);
        signal.removeEventListener('abort', abort);
      }
      await new Promise(resolve => setTimeout(resolve, Math.min(500, Math.max(0, deadline - performance.now()))));
    }
  } catch (e) {
    if (ownShared) {
      if (_partsSpecInflight === ownShared) _partsSpecInflight = null;
      rejectShared(e);
    }
    throw e;
  }
  if (ownShared) {
    if (_partsSpecInflight === ownShared) _partsSpecInflight = null;
    resolveShared(signal.aborted ? null : info);
  }
  if (signal.aborted) return null;
  const {state, seconds, codec, mime} = info;
  if (state === 'parts' && openParts && !signal.aborted) {
    if (typeof _partsSpecCache !== 'undefined') {
      const prevMimes = (_partsSpecCache && _partsSpecCache.mimes) ? _partsSpecCache.mimes : {};
      _partsSpecCache = {
        quality, hevc: wantHevc, seconds, codec, mime, at: performance.now(),
        mimes: mime ? Object.assign({}, prevMimes, {[quality]: mime}) : prevMimes,
      };
    }
    return openParts(seconds, quality, codec, mime);
  }
  if (state === 'pending' || state === 'cooling') return null;
  if (state !== 'ready') throw Error('quality');
  return file.url + '?q=' + quality + '&exact=1&watch=' + watchId + gPart;
}

function hlsBufferedLead(v) {
  if (!v || !v.buffered || !v.buffered.length) return 0;
  const cur = v.dataset?.positioning
    ? (Number(v.dataset.seekTarget) || 0)
    : (v.seeking ? (Number(v.dataset.seekTarget) || v.currentTime) : v.currentTime);
  const at = typeof bufferedPosition === 'function' ? bufferedPosition(v, cur) : cur;
  for (let i = 0; i < v.buffered.length; i++) {
    const s = v.buffered.start(i), e = v.buffered.end(i);
    if (s <= at + 0.05 && at <= e) return Math.max(0, e - at);
  }
  return 0;
}

function setHlsLoading(v, shouldLoad, startPos, soft = false) {
  if (!v || !v._hls) return;
  if (shouldLoad) {
    if (v._hlsPausedLoad) {
      const wasSoft = !!v._hlsSoftPaused;
      v._hlsPausedLoad = false;
      v._hlsSoftPaused = false;
      if (wasSoft && typeof v._hls.resumeBuffering === 'function') {
        try { v._hls.resumeBuffering(); } catch (e) {}
      } else {
        const pos = startPos !== undefined ? startPos
          : (Number.isFinite(v.currentTime) && v.currentTime >= 0 ? v.currentTime : -1);
        try { v._hls.startLoad(pos, true); } catch (e) {}
      }
    }
  } else if (soft && typeof v._hls.pauseBuffering === 'function') {
    // Graceful fairness throttle during active playback: let the in-flight segment finish cleanly
    // (0 aborted HTTP transfers, 0 wasted Wi-Fi bytes, 0 transmuxer reset, 0 m3u8 refetch on resume).
    if (!v._hlsPausedLoad) {
      v._hlsPausedLoad = true;
      v._hlsSoftPaused = true;
      try { v._hls.pauseBuffering(); } catch (e) {}
    }
  } else if (!v._hlsPausedLoad || v._hlsSoftPaused) {
    // Hard stop (user pause, seek drag, parked off-grid cell): abort in-flight request immediately.
    v._hlsPausedLoad = true;
    v._hlsSoftPaused = false;
    try { v._hls.stopLoad(); } catch (e) {}
  }
}

function pauseHlsLoads() {
  if (typeof activeVideos !== 'function') return;
  for (const v of activeVideos()) {
    if (v._hls) setHlsLoading(v, false);
  }
}

function syncHlsFairness(videos) {
  const list = videos || (typeof activeVideos === 'function' ? activeVideos() : []);
  const hlsVids = list.filter(v => v && v._hls && !v.ended && !v.error && !v.dataset?.loadFailed && !v.dataset?.outside);
  if (!hlsVids.length) return;
  if (typeof editingSeek !== 'undefined' && editingSeek) {
    for (const v of hlsVids) setHlsLoading(v, false);
    return;
  }
  if (typeof wantedPlay !== 'undefined' && !wantedPlay) {
    for (const v of hlsVids) {
      const donePaused = v.readyState >= 2 && !v.seeking && !v.dataset?.positioning &&
        (typeof hasPreviewLead !== 'function' || hasPreviewLead(v));
      if (donePaused) setHlsLoading(v, false);
    }
    return;
  }
  const rate = Math.max(1, typeof baseRate === 'number' ? baseRate : 1);
  if (typeof camSel === 'undefined' || camSel !== 'all' || hlsVids.length <= 1) {
    for (const v of hlsVids) setHlsLoading(v, true);
    return;
  }
  const inHold = typeof overviewPosition !== 'undefined' && overviewPosition !== null;
  let minPeerLead = Infinity;
  const leads = new Map();
  const atClipEnd = v => {
    if (!v.buffered || !v.buffered.length || !Number.isFinite(v.duration) || v.duration <= 0) return false;
    return v.buffered.end(v.buffered.length - 1) >= v.duration - 0.15;
  };
  for (const v of hlsVids) {
    const l = hlsBufferedLead(v);
    leads.set(v, l);
    if (!atClipEnd(v) && l < minPeerLead) minPeerLead = l;
  }
  if (!Number.isFinite(minPeerLead)) {
    for (const v of hlsVids) setHlsLoading(v, true);
    return;
  }
  for (const v of hlsVids) {
    const lead = leads.get(v) || 0;
    const isOrig = !!(v.dataset && v.dataset.origHls);
    // Only soft-throttle a camera that is genuinely well ahead of the lagging peer.
    // Never abort in-flight loads or self-throttle all cameras when everyone is still building initial buffer.
    const holdMinLead = isOrig ? 4.0 : 2.5;
    const holdGap = isOrig ? 2.0 : 1.5;
    const holdPeerLow = isOrig ? 1.5 : 1.2;
    const runGap = (isOrig ? 5 : 6) * rate;
    const runMinLead = 6 * rate;
    if (inHold && lead >= holdMinLead && lead - minPeerLead >= holdGap && minPeerLead < holdPeerLow) {
      setHlsLoading(v, false, undefined, true);
    } else if (lead - minPeerLead >= runGap && lead >= runMinLead) {
      setHlsLoading(v, false, undefined, true);
    } else if (v._hlsPausedLoad && (lead - minPeerLead <= 2.5 * rate || lead < 4 * rate || (!inHold && minPeerLead >= 1.5))) {
      setHlsLoading(v, true);
    }
  }
}

function previewStream(video, file, seconds, quality, signal, failed, codec, mimeOverride) {
  video.dataset.parts = '1';
  const params = new URLSearchParams({file:file.url, q:quality});
  if (codec) params.set('codec', codec);
  const targetVal = Number(video.dataset.seekTarget);
  const baseOffset = typeof clipOffset !== 'undefined' ? (clipOffset || 0) : 0;
  const startPos = Number.isFinite(targetVal) && targetVal >= 0 ? targetVal : baseOffset;
  const mime = previewMime(quality, codec, mimeOverride);
  if (typeof usesHlsJs === 'function' && usesHlsJs(quality, codec, mimeOverride)) {
    const HlsCtor = typeof window !== 'undefined' ? window.Hls : Hls;
    video.dataset.hls = '1';
    video.dataset.mse = '1';
    video.dataset.startBuffer = '1';
    video.dataset.previewLead = String(typeof previewLeadForQuality === 'function'
      ? previewLeadForQuality(quality)
      : (quality === '720p' ? PREVIEW_HD_START_SECONDS : PREVIEW_START_SECONDS));
    const sdReadAhead = typeof PREVIEW_READ_AHEAD_SECONDS === 'number' ? PREVIEW_READ_AHEAD_SECONDS : 35;
    const readAhead = quality === '720p' ? PREVIEW_HD_READ_AHEAD_SECONDS : sdReadAhead;
    const isOverview = typeof camSel !== 'undefined' && camSel === 'all';
    const hlsMaxBuf = isOverview ? (quality === '720p' ? 12 : 16) : readAhead;
    const hlsMaxMaxBuf = isOverview ? 24 : 45;
    const hlsMaxSize = isOverview ? 12 * 1000 * 1000 : 30 * 1000 * 1000;
    let curHls = null, stopped = false, swFallback = false, netRecover = 0, mediaRecover = 0;
    const stop = () => {
      if (stopped) return;
      stopped = true;
      const active = curHls;
      curHls = null;
      video._hlsPausedLoad = false;
      video._hlsSoftPaused = false;
      if (active && video._hls === active) video._hls = null;
      if (active) { try { active.destroy(); } catch (e) {} }
    };
    signal.addEventListener('abort', stop, {once: true});
    const attachHls = (forcedMode, resumeAt) => {
      if (stopped || signal.aborted) return;
      const m3u8Params = new URLSearchParams(params);
      if (typeof watchId !== 'undefined' && watchId) m3u8Params.set('watch', watchId);
      if (typeof seekGen === 'number' && seekGen > 0) m3u8Params.set('g', String(seekGen));
      if (forcedMode) {
        m3u8Params.set('m', forcedMode);
        if (forcedMode === 'sw') m3u8Params.set('codec', 'h264');
      }
      m3u8Params.set('hdr', '1');
      m3u8Params.set('at', String(resumeAt));
      const m3u8Url = '/api/playback-preview/index.m3u8?' + m3u8Params;
      const hls = new HlsCtor({
        enableWorker: false,
        startPosition: resumeAt,
        autoStartLoad: true,
        maxBufferLength: hlsMaxBuf,
        maxMaxBufferLength: hlsMaxMaxBuf,
        maxBufferSize: hlsMaxSize,
        backBufferLength: 15,
        maxBufferHole: 0.5,
        nudgeOffset: 0.05,
        nudgeMaxRetry: 8,
        fragLoadPolicy: {
          default: {
            maxTimeToFirstByteMs: 25000,
            maxLoadTimeMs: 30000,
            timeoutRetry: {maxNumRetry: 3, retryDelayMs: 400, maxRetryDelayMs: 2000},
            errorRetry: {maxNumRetry: 6, retryDelayMs: 500, maxRetryDelayMs: 3000, backoff: 'linear'},
          },
        },
        manifestLoadPolicy: {
          default: {
            maxTimeToFirstByteMs: 15000,
            maxLoadTimeMs: 20000,
            timeoutRetry: {maxNumRetry: 3, retryDelayMs: 400, maxRetryDelayMs: 2000},
            errorRetry: {maxNumRetry: 4, retryDelayMs: 400, maxRetryDelayMs: 2000},
          },
        },
        xhrSetup(xhr, reqUrl) {
          try {
            const baseOrigin = (typeof location !== 'undefined' && location.origin) || 'http://127.0.0.1';
            const u = new URL(reqUrl, baseOrigin);
            const isPart = u.pathname.endsWith('/part.m4s');
            const isPerFileInit = u.pathname.endsWith('/init.mp4') && u.searchParams.has('file');
            if (isPart || isPerFileInit) {
              // Keep segment/init URLs canonical (no volatile watch/g/pri/ahead/lead query params)
              // so browser HTTP cache (max-age=600) hits across seeks, cam toggles & quality switches.
              u.searchParams.delete('watch');
              u.searchParams.delete('g');
              u.searchParams.delete('pri');
              u.searchParams.delete('ahead');
              u.searchParams.delete('lead');
              xhr.open('GET', u.pathname + u.search, true);
              if (typeof xhr.setRequestHeader === 'function') {
                if (typeof watchId !== 'undefined' && watchId) xhr.setRequestHeader('X-TSF-Watch', watchId);
                if (typeof seekGen === 'number' && seekGen > 0) xhr.setRequestHeader('X-TSF-Gen', String(seekGen));
                if (isPart) {
                  const pIdx = Number(u.searchParams.get('part'));
                  const curTarget = video.dataset.positioning
                    ? (Number(video.dataset.seekTarget) || 0)
                    : (video.seeking ? (Number(video.dataset.seekTarget) || video.currentTime) : video.currentTime);
                  const segStart = pIdx * seconds;
                  const dist = segStart - curTarget;
                  const leadSec = typeof hlsBufferedLead === 'function' ? hlsBufferedLead(video) : 0;
                  const rate = Math.max(1, typeof baseRate === 'number' ? baseRate : 1);
                  const isUrgent = Number.isFinite(pIdx) && dist <= seconds * 1.5 && dist >= -seconds;
                  const isLowWater = !isUrgent && leadSec < 3.5 * rate;
                  xhr.setRequestHeader('X-TSF-Pri', isUrgent ? '0' : (isLowWater ? '1' : '2'));
                  xhr.setRequestHeader('X-TSF-Ahead', isUrgent ? '0' : '1');
                  xhr.setRequestHeader('X-TSF-Lead', String(Math.min(999, Math.round(leadSec * 10))));
                }
              }
            }
          } catch (e) {}
        },
      });
      hls.on(HlsCtor.Events.FRAG_BUFFERED, () => {
        if (stopped || signal.aborted || curHls !== hls) return;
        updateBufferedTimeline();
        if (wantedPlay && camSel === 'all' && typeof syncOverview === 'function') {
          syncOverview(activeVideos());
        } else if (wantedPlay && video.dataset.startBuffer && typeof tryPlay === 'function') {
          tryPlay(video);
        } else if (!wantedPlay && video.dataset.startBuffer && typeof hasPreviewLead === 'function' && hasPreviewLead(video)) {
          delete video.dataset.startBuffer;
          const st = video.parentElement?.querySelector?.('.cload');
          if (st && !video.dataset.outside && !video.dataset.loadFailed && !video.error) st.hidden = true;
          if (video.readyState >= 2 && !video.seeking && !video.dataset.positioning && typeof markCellFrameState === 'function') {
            markCellFrameState(video, true);
          }
          if (typeof syncStageBuffering === 'function') syncStageBuffering();
        }
        if (typeof syncHlsFairness === 'function') syncHlsFairness();
      });
      hls.on(HlsCtor.Events.ERROR, (_ev, data) => {
        if (stopped || signal.aborted || curHls !== hls || !data) return;
        const status = data.response?.code || data.networkDetails?.status || 0;
        const fbMode = typeof data.networkDetails?.getResponseHeader === 'function'
          ? (data.networkDetails.getResponseHeader('X-TSF-Fallback') || '')
          : '';
        const dm = (typeof window !== 'undefined' && typeof window.diagMark === 'function') ? window.diagMark : null;
        const camTag = (video.dataset && video.dataset.cam) || '';
        if (!swFallback && (status === 409 || fbMode === 'sw')) {
          if (dm) {
            dm('hls_err', 'hw_fallback_sw cam=' + camTag + ' q=' + quality + ' st=' + status + ' details=' + (data.details || ''), 'WARN');
          }
          // HW VPU failed for this camera/segment; reload cleanly on m=sw with a fresh
          // MediaSource + SW init.mp4 instead of mixing SW .m4s into an HW init.mp4.
          swFallback = true;
          const posTarget = Number(video.dataset.seekTarget);
          const resumePos = video.dataset.positioning
            ? (Number.isFinite(posTarget) && posTarget >= 0 ? posTarget : startPos)
            : (Number.isFinite(video.currentTime) && video.currentTime > 0 ? video.currentTime : startPos);
          video.dataset.startBuffer = '1';
          curHls = null;
          if (video._hls === hls) video._hls = null;
          try { hls.destroy(); } catch (e) {}
          attachHls('sw', resumePos);
          return;
        }
        if (!data.fatal) {
          if (dm) {
            dm('hls_err', 'nonfatal cam=' + camTag + ' q=' + quality + ' type=' + (data.type || '') + ' details=' + (data.details || '') + ' st=' + status);
          }
          return;
        }
        if (dm) {
          dm('hls_err', 'fatal cam=' + camTag + ' q=' + quality + ' type=' + (data.type || '') + ' details=' + (data.details || '') + ' st=' + status + ' netR=' + netRecover + ' medR=' + mediaRecover, 'ERROR');
        }
        if (data.type === HlsCtor.ErrorTypes.NETWORK_ERROR && netRecover < 2) {
          netRecover += 1;
          try { hls.startLoad(); return; } catch (e) {}
        }
        if (data.type === HlsCtor.ErrorTypes.MEDIA_ERROR && mediaRecover < 2) {
          mediaRecover += 1;
          try { hls.recoverMediaError(); return; } catch (e) {}
        }
        stop();
        failed();
      });
      curHls = hls;
      video._hls = hls;
      hls.loadSource(m3u8Url);
      hls.attachMedia(video);
    };
    attachHls(null, startPos);
    return '__hls__';
  }
  if (!supportsPreviewMse(quality, codec, mimeOverride)) {
    params.set('at', String(startPos));
    return '/api/playback-preview/index.m3u8?' + params;
  }
  video.dataset.mse = '1';
  video.dataset.startBuffer = '1';
  video.dataset.previewLead = String(typeof previewLeadForQuality === 'function'
    ? previewLeadForQuality(quality)
    : (quality === '720p' ? PREVIEW_HD_START_SECONDS : PREVIEW_START_SECONDS));
  const hasStdMse = typeof window !== 'undefined' ? !!window.MediaSource : typeof MediaSource !== 'undefined';
  const MediaSourceCtor = (typeof window !== 'undefined' && (window.MediaSource || window.ManagedMediaSource)) ||
    (typeof MediaSource !== 'undefined' ? MediaSource : (typeof ManagedMediaSource !== 'undefined' ? ManagedMediaSource : null));
  const managed = !!(!hasStdMse && MediaSourceCtor);
  const sdReadAhead = typeof PREVIEW_READ_AHEAD_SECONDS === 'number' ? PREVIEW_READ_AHEAD_SECONDS : 35;
  const readAhead = quality === '720p' ? PREVIEW_HD_READ_AHEAD_SECONDS : (managed ? Math.min(25, sdReadAhead) : sdReadAhead);
  // Apple WebKit ManagedMediaSource (iOS 17.1+ Edge/Safari/Chrome) silently refuses to fire
  // sourceopen unless remote playback is disabled before attaching the object URL.
  if (managed) {
    video.disableRemotePlayback = true;
    if (video.setAttribute) video.setAttribute('disableRemotePlayback', '');
  }
  const source = new MediaSourceCtor(), url = URL.createObjectURL(source);
  let buffer, timer, fetching = null, stopped = false, retryAt = 0;
  let fetchingIndex = -1, fetchingPriority = 2, fetchingSeekRevision = 0;
  let waitingIndex = -1, waitingSeekRevision = -1, waitingSince = 0;
  let lastAppendedIndex = -1, lastAppendedRev = -1, samePartAppends = 0;
  let finalPartEnd = 0;
  const total = Math.max(1, Math.ceil((file.duration - .08) / seconds));
  const seekPos = v => {
    if (v.dataset.positioning) return Number(v.dataset.seekTarget) || 0;
    if (v.seeking) {
      const target = Number(v.dataset.seekTarget);
      if (Number.isFinite(target) && Math.abs(target - v.currentTime) <= 0.15) return target;
      return v.currentTime;
    }
    return v.currentTime;
  };
  const position = () => seekPos(video);
  const indexAt = pos => Math.min(total - 1, Math.max(0, Math.floor(pos / seconds)));
  const stop = () => {
    stopped = true;
    clearInterval(timer);
    if (fetching) fetching.abort();
    URL.revokeObjectURL(url);
  };
  signal.addEventListener('abort', stop, {once:true});
  async function fill() {
    if (stopped || !buffer || performance.now() < retryAt) return;
    if (editingSeek || video._parked) {
      waitingIndex = -1;
      if (fetching) fetching.abort();
      return;
    }
    if (buffer.updating || source.readyState === 'closed') return;
    // Appending an earlier part after a seek reopens an ended MediaSource.
    // Restore its end only while the final encoded frames are still buffered.
    if (finalPartEnd && source.readyState === 'open' && buffer.buffered.length &&
        buffer.buffered.end(buffer.buffered.length - 1) >= finalPartEnd - .001) {
      source.endOfStream();
    }
    const at = position();
    // On iOS ManagedMediaSource, proactively evict far-behind played frames to stay inside mobile quota.
    if (managed && buffer.buffered.length && at - buffer.buffered.start(0) > 25 &&
        typeof buffer.remove === 'function') {
      try {
        buffer.remove(0, Math.max(0, at - 10));
        buffer.addEventListener('updateend', () => { if (!signal.aborted) fill(); }, {once:true});
        return;
      } catch (e) {}
    }
    const synchronizing = camSel === 'all' && overviewPosition !== null;
    if (wantedPlay && synchronizing && hasPreviewLead(video, at)) {
      // Let the lagging cameras finish the shared recovery before reading farther.
      waitingIndex = -1;
      if (fetching) fetching.abort();
      return;
    }
    if (finalPartEnd && at >= finalPartEnd && buffer.buffered.length &&
        buffer.buffered.end(buffer.buffered.length - 1) >= finalPartEnd - .001) return;
    const targetAt = bufferedPosition(video, at);
    let index = indexAt(targetAt);
    let bufferedEnd = targetAt;
    let boundaryNext = -1;
    for (let i = 0; i < buffer.buffered.length; ++i) {
      const start = buffer.buffered.start(i);
      const end = buffer.buffered.end(i);
      // Chromium MSE can truncate a buffered part's end slightly below the next integer
      // second (e.g. 36.999999 for part 36). If targetAt lands in that sub-frame tail
      // (e.g. 36.99999976 from epoch float subtraction), advance to the next part instead
      // of re-fetching the already-buffered part from HTTP cache forever.
      if (start <= targetAt && end <= targetAt &&
          Math.round(end / seconds) > index && (index + 1) * seconds - end <= 0.045) {
        boundaryNext = index + 1;
        continue;
      }
      // The buffered end is exclusive. A paused seek onto that boundary needs
      // the next part, even when it is within the normal timestamp tolerance.
      if (start > targetAt || end <= targetAt) continue;
      let mergedEnd = end;
      // Walk past any sub-second seam (<= 0.65s) into an already-buffered next part
      // so a slightly short part can never trap fill() in an infinite refetch loop.
      while (i + 1 < buffer.buffered.length && buffer.buffered.start(i + 1) - mergedEnd <= .65) {
        i += 1;
        mergedEnd = Math.max(mergedEnd, buffer.buffered.end(i));
      }
      bufferedEnd = mergedEnd;
      if (!wantedPlay || mergedEnd - targetAt >= readAhead * baseRate || mergedEnd >= file.duration - .045) {
        waitingIndex = -1;
        if (fetching) fetching.abort();
        return;
      }
      index = Math.max(index, Math.round(mergedEnd / seconds));
      boundaryNext = -1;
      break;
    }
    if (boundaryNext >= 0) index = Math.max(index, boundaryNext);
    // Double-guard: if the chosen part index is already covered in buffer.buffered, advance past it
    // instead of re-fetching the identical part from HTTP cache at 70 req/s forever.
    for (let guard = 0; guard < total && index < total; ++guard) {
      const partStart = index * seconds;
      const partNeedEnd = Math.min(file.duration - .1, (index + 1) * seconds - .15);
      let coveredEnd = -1;
      for (let i = 0; i < buffer.buffered.length; ++i) {
        const s = buffer.buffered.start(i), e = buffer.buffered.end(i);
        if (s <= partStart + .08 && e >= Math.max(partStart + .05, partNeedEnd)) {
          coveredEnd = Math.max(coveredEnd, e);
        }
      }
      if (coveredEnd < 0) break;
      bufferedEnd = Math.max(bufferedEnd, coveredEnd);
      if (!wantedPlay || bufferedEnd - targetAt >= readAhead * baseRate || bufferedEnd >= file.duration - .045) {
        waitingIndex = -1;
        if (fetching) fetching.abort();
        return;
      }
      index = Math.max(index + 1, Math.round(coveredEnd / seconds));
    }
    if (index >= total) return;
    const ahead = boundaryNext < 0 && index > indexAt(targetAt);
    const bufferedLead = Math.max(0, bufferedEnd - targetAt);
    const recovering = !!video.dataset.startBuffer || synchronizing;
    // Respect ManagedMediaSource backpressure once a comfortable runway is already buffered.
    if (managed && source.streaming === false && !recovering && ahead && bufferedLead >= 3.5 * baseRate) {
      if (fetching && fetchingPriority >= 2) fetching.abort();
      return;
    }
    // In four-view playback, let cameras with a noticeable lead pause ordinary read-ahead so
    // the lagging camera always gets the encoder first and the shared buffer grows evenly.
    if (wantedPlay && camSel === 'all' && !synchronizing && ahead && bufferedLead >= 3.5 * baseRate &&
        typeof activeVideos === 'function') {
      const peers = activeVideos().filter(v => v !== video && v.dataset.mse && !v.ended && !v.error && !v.dataset.loadFailed && !v.dataset.outside);
      let minPeerLead = Infinity;
      for (const peer of peers) {
        const pt = seekPos(peer);
        const pDur = Number.isFinite(peer.duration) && peer.duration > 0 ? peer.duration : file.duration;
        if (pDur - pt <= 1) continue;
        let pEnd = pt;
        for (let i = 0; i < peer.buffered.length; ++i) {
          if (peer.buffered.start(i) <= bufferedPosition(peer, pt) && peer.buffered.end(i) > pt) {
            pEnd = peer.buffered.end(i);
            break;
          }
        }
        if (pEnd >= pDur - .5) continue;
        minPeerLead = Math.min(minPeerLead, Math.max(0, pEnd - pt));
      }
      if (minPeerLead < readAhead * baseRate && bufferedLead - minPeerLead >= 5 * baseRate) {
        if (fetching && fetchingPriority >= 2) fetching.abort();
        return;
      }
    }
    const lowWater = wantedPlay && camSel === 'all' && ahead && !synchronizing &&
      bufferedLead < 3.5 * baseRate && bufferedEnd < file.duration - .5;
    const prime = wantedPlay && ((recovering && !hasPreviewLead(video, at)) || lowWater);
    const priority = !ahead ? 0 : prime ? 1 : 2;
    const seekRevision = Number(video.dataset.seekRevision) || 0;
    if (fetching) {
      if (fetchingIndex === index && (seekRevision !== fetchingSeekRevision || recovering || lowWater) && priority < fetchingPriority ||
          fetchingIndex !== index && (fetchingIndex < indexAt(at) || fetchingIndex > indexAt(at) + 1)) fetching.abort();
      return;
    }
    const request = new AbortController();
    fetching = request; fetchingIndex = index; fetchingPriority = priority; fetchingSeekRevision = seekRevision;
    if (waitingIndex !== index || waitingSeekRevision !== seekRevision) {
      waitingIndex = index; waitingSeekRevision = seekRevision; waitingSince = performance.now();
    }
    let timedOut = false;
    let readingPart = true;
    const remaining = Math.max(0, 30000 - (performance.now() - waitingSince));
    const timeout = setTimeout(() => { timedOut = true; request.abort(); }, remaining);
    try {
      const partParams = new URLSearchParams(params);
      partParams.set('part', String(index));
      const hdrs = {'X-TSF-Ahead': ahead ? '1' : '0'};
      if (typeof watchId !== 'undefined' && watchId) hdrs['X-TSF-Watch'] = watchId;
      if (typeof seekGen === 'number' && seekGen > 0) hdrs['X-TSF-Gen'] = String(seekGen);
      if (prime) hdrs['X-TSF-Prime'] = '1';
      if (camSel === 'all' && ahead) hdrs['X-TSF-Lead'] = String(Math.min(999, Math.round(bufferedLead * 10)));
      const response = await fetch('/api/playback-preview/part.mp4?' + partParams, {signal:request.signal, headers:hdrs});
      if (response.status === 503) {
        if (performance.now() - waitingSince > 30000) throw Error('preview timeout');
        retryAt = performance.now() + 500;
        return;
      }
      if (!response.ok) throw Error('preview part');
      const data = await response.arrayBuffer();
      readingPart = false;
      if (request.signal.aborted || signal.aborted) return;
      buffer.timestampOffset = index * seconds;
      try {
        buffer.appendBuffer(data);
      } catch (appendErr) {
        if (appendErr && appendErr.name === 'QuotaExceededError') {
          const trimEnd = Math.max(0, position() - 6);
          if (!buffer.updating && buffer.buffered.length && buffer.buffered.start(0) < trimEnd - 1 &&
              typeof buffer.remove === 'function') {
            try { buffer.remove(0, trimEnd); } catch (e) {}
          }
          retryAt = performance.now() + 250;
          return;
        }
        throw appendErr;
      }
      waitingIndex = -1;
      if (lastAppendedIndex === index && lastAppendedRev === seekRevision) {
        samePartAppends += 1;
        if (samePartAppends >= 2) retryAt = performance.now() + 500;
      } else {
        lastAppendedIndex = index;
        lastAppendedRev = seekRevision;
        samePartAppends = 0;
      }
      buffer.addEventListener('updateend', () => {
        if (signal.aborted) return;
        updateBufferedTimeline();
        const target = position(), playable = bufferedPosition(video, target);
        if (playable > target && !video.dataset.positioning) {
          video.dataset.seekTarget = String(playable);
          video.dataset.appSeek = String(playable);
          video.currentTime = playable;
        }
        if (index + 1 === total && buffer.buffered.length) {
          finalPartEnd = buffer.buffered.end(buffer.buffered.length - 1);
        }
        fill().catch(() => {});
      }, {once:true});
    } catch (e) {
      // A reset while changing cameras is recoverable. Keep the same part's
      // original deadline; decoder/append errors and explicit HTTP errors fail.
      if (readingPart && e instanceof TypeError && !request.signal.aborted && !signal.aborted &&
          performance.now() - waitingSince < 30000) {
        retryAt = performance.now() + 500;
        return;
      }
      if (request.signal.aborted && !timedOut) waitingIndex = -1;
      if ((!request.signal.aborted || timedOut) && !signal.aborted) { stop(); failed(); }
    } finally {
      clearTimeout(timeout);
      if (fetching === request) fetching = null;
    }
  }
  source.addEventListener('sourceopen', () => {
    if (signal.aborted) return;
    try {
      buffer = source.addSourceBuffer(mime);
      source.duration = file.duration;
      video.addEventListener('seeking', () => {
        if (!video.dataset.positioning && video.dataset.appSeek === undefined) {
          video.dataset.seekTarget = String(video.currentTime);
          video.dataset.seekRevision = String((Number(video.dataset.seekRevision) || 0) + 1);
        }
        fill();
      }, {signal});
      video.addEventListener('play', fill, {signal});
      if (managed) {
        source.addEventListener('startstreaming', () => { retryAt = 0; fill(); }, {signal});
        source.addEventListener('endstreaming', () => {}, {signal});
      }
      if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('visibilitychange', () => {
          if (stopped || document.hidden) return;
          retryAt = 0;
          if (fetching) {
            const cur = indexAt(position());
            if (fetchingIndex < cur || fetchingIndex > cur + Math.ceil(readAhead * baseRate / seconds) + 2) {
              fetching.abort();
            }
          }
          fill();
        }, {signal});
      }
      timer = setInterval(() => { fill().catch(() => {}); }, 120);
      fill().catch(() => {});
    } catch (e) { stop(); failed(); }
  }, {once:true});
  return url;
}

function origHlsStream(video, file, offset, signal, failed) {
  const directUrl = file.url + '?watch=' + watchId;
  const targetVal = Number(video.dataset.seekTarget);
  const startPos = Number.isFinite(targetVal) && targetVal >= 0 ? targetVal : (offset || 0);
  const params = new URLSearchParams({file: file.url, watch: watchId});
  if (startPos > 0) params.set('at', String(startPos));
  if (typeof seekGen === 'number' && seekGen > 0) params.set('g', String(seekGen));
  const m3u8Url = '/api/orig-hls/index.m3u8?' + params;
  const HlsCtor = typeof window !== 'undefined' ? window.Hls : (typeof Hls !== 'undefined' ? Hls : null);
  const hasStdMse = typeof window !== 'undefined' ? !!window.MediaSource : typeof MediaSource !== 'undefined';
  const hasManagedMse = typeof window !== 'undefined' ? !!window.ManagedMediaSource : typeof ManagedMediaSource !== 'undefined';
  const canHlsJs = !!(HlsCtor && typeof HlsCtor.isSupported === 'function' && HlsCtor.isSupported() && (hasStdMse || hasManagedMse));
  if (canHlsJs) params.set('hdr', '1');
  const hlsM3u8Url = '/api/orig-hls/index.m3u8?' + params;

  let curHls = null, stopped = false, fellBack = false, metaFired = false, netRecover = 0, mediaRecover = 0;
  video.addEventListener('loadedmetadata', () => { metaFired = true; }, {once: true});
  const stop = () => {
    if (stopped) return;
    stopped = true;
    const active = curHls;
    curHls = null;
    video._hlsPausedLoad = false;
    video._hlsSoftPaused = false;
    if (active && video._hls === active) video._hls = null;
    if (active) { try { active.destroy(); } catch (e) {} }
  };
  signal.addEventListener('abort', stop, {once: true});

  const fallbackDirect = () => {
    if (fellBack || signal.aborted) return;
    fellBack = true;
    const prevErr = video.onerror;
    video.onerror = null;
    stop();
    delete video.dataset.hls;
    delete video.dataset.mse;
    delete video.dataset.origHls;
    delete video.dataset.startBuffer;
    video.dataset.positioning = '1';
    const posVal = Number(video.dataset.seekTarget);
    const resumeAt = Number.isFinite(posVal) && posVal >= 0 ? posVal : startPos;
    if (metaFired) {
      video.addEventListener('loadedmetadata', () => {
        if (signal.aborted) return;
        const dur = videoDuration(video);
        const pos = dur ? Math.min(resumeAt, Math.max(0, dur - 0.001)) : resumeAt;
        if (Math.abs(video.currentTime - pos) > 0.05) setVideoTime(video, pos);
        delete video.dataset.positioning;
        video.playbackRate = baseRate;
        if (wantedPlay) {
          if (camSel === 'all' && typeof syncOverview === 'function') syncOverview(activeVideos());
          else tryPlay(video);
        }
      }, {once: true});
    }
    video.onerror = failed || prevErr;
    video.src = directUrl;
    try { video.load(); } catch (e) {}
  };

  if (canHlsJs) {
    // Apple WebKit ManagedMediaSource (iOS 17.1+) requires disableRemotePlayback before attaching.
    if (!hasStdMse && hasManagedMse) {
      video.disableRemotePlayback = true;
      if (video.setAttribute) video.setAttribute('disableRemotePlayback', '');
    }
    video.dataset.hls = '1';
    video.dataset.mse = '1';
    video.dataset.origHls = '1';
    video.dataset.startBuffer = '1';
    const isOverview = camSel === 'all';
    video.dataset.previewLead = String(isOverview ? 1.8 : PREVIEW_START_SECONDS);
    const hls = new HlsCtor({
      enableWorker: false,
      startPosition: startPos,
      autoStartLoad: true,
      maxBufferLength: isOverview ? 8 : 16,
      maxMaxBufferLength: isOverview ? 14 : 28,
      maxBufferSize: isOverview ? 16 * 1000 * 1000 : 32 * 1000 * 1000,
      backBufferLength: 4,
      maxBufferHole: 0.5,
      nudgeOffset: 0.05,
      nudgeMaxRetry: 8,
      xhrSetup(xhr, reqUrl) {
        try {
          const baseOrigin = (typeof location !== 'undefined' && location.origin) || 'http://127.0.0.1';
          const u = new URL(reqUrl, baseOrigin);
          if (u.pathname.endsWith('/part.m4s') || u.pathname.endsWith('/init.mp4')) {
            u.searchParams.delete('watch');
            xhr.open('GET', u.pathname + u.search, true);
            if (typeof xhr.setRequestHeader === 'function' && typeof watchId !== 'undefined' && watchId) {
              xhr.setRequestHeader('X-TSF-Watch', watchId);
            }
          }
        } catch (e) {}
      },
      fragLoadPolicy: {
        default: {
          maxTimeToFirstByteMs: 15000,
          maxLoadTimeMs: 25000,
          timeoutRetry: {maxNumRetry: 2, retryDelayMs: 300, maxRetryDelayMs: 1500},
          errorRetry: {maxNumRetry: 3, retryDelayMs: 400, maxRetryDelayMs: 2000, backoff: 'linear'},
        },
      },
      manifestLoadPolicy: {
        default: {
          maxTimeToFirstByteMs: 10000,
          maxLoadTimeMs: 15000,
          timeoutRetry: {maxNumRetry: 2, retryDelayMs: 300, maxRetryDelayMs: 1500},
          errorRetry: {maxNumRetry: 2, retryDelayMs: 300, maxRetryDelayMs: 1500},
        },
      },
    });
    hls.on(HlsCtor.Events.FRAG_BUFFERED, () => {
      if (stopped || signal.aborted || curHls !== hls) return;
      updateBufferedTimeline();
      if (wantedPlay && camSel === 'all' && typeof syncOverview === 'function') {
        syncOverview(activeVideos());
      } else if (wantedPlay && video.dataset.startBuffer && typeof tryPlay === 'function') {
        tryPlay(video);
      } else if (!wantedPlay && video.dataset.startBuffer && typeof hasPreviewLead === 'function' && hasPreviewLead(video)) {
        delete video.dataset.startBuffer;
        const st = video.parentElement?.querySelector?.('.cload');
        if (st && !video.dataset.outside && !video.dataset.loadFailed && !video.error) st.hidden = true;
        if (video.readyState >= 2 && !video.seeking && !video.dataset.positioning && typeof markCellFrameState === 'function') {
          markCellFrameState(video, true);
        }
        if (typeof syncStageBuffering === 'function') syncStageBuffering();
        if (camSel === 'all' && typeof maybeRevealOverview === 'function') maybeRevealOverview();
      }
      if (typeof syncHlsFairness === 'function') syncHlsFairness();
    });
    hls.on(HlsCtor.Events.ERROR, (_ev, data) => {
      if (stopped || signal.aborted || curHls !== hls || !data) return;
      const status = data.response?.code || data.networkDetails?.status || 0;
      const dm = (typeof window !== 'undefined' && typeof window.diagMark === 'function') ? window.diagMark : null;
      const camTag = (video.dataset && video.dataset.cam) || '';
      if (status === 415) {
        if (dm) dm('hls_err', 'orig_fallback_direct cam=' + camTag + ' st=415', 'WARN');
        fallbackDirect();
        return;
      }
      if (status === 404) {
        if (dm) dm('hls_err', 'orig_404 cam=' + camTag, 'WARN');
        stop();
        if (typeof failed === 'function') failed();
        return;
      }
      if (!data.fatal) {
        if (dm) dm('hls_err', 'orig_nonfatal cam=' + camTag + ' type=' + (data.type || '') + ' details=' + (data.details || '') + ' st=' + status);
        return;
      }
      if (dm) dm('hls_err', 'orig_fatal cam=' + camTag + ' type=' + (data.type || '') + ' details=' + (data.details || '') + ' st=' + status + ' netR=' + netRecover + ' medR=' + mediaRecover, 'ERROR');
      if (data.type === HlsCtor.ErrorTypes.NETWORK_ERROR && netRecover < 2) {
        netRecover += 1;
        try { hls.startLoad(); return; } catch (e) {}
      }
      if (data.type === HlsCtor.ErrorTypes.MEDIA_ERROR && mediaRecover < 2) {
        mediaRecover += 1;
        try { hls.recoverMediaError(); return; } catch (e) {}
      }
      fallbackDirect();
    });
    curHls = hls;
    video._hls = hls;
    hls.loadSource(hlsM3u8Url);
    hls.attachMedia(video);
    return '__hls__';
  }

  if (typeof hlsPreview !== 'undefined' && hlsPreview) {
    video.dataset.hls = '1';
    video.dataset.origHls = '1';
    video.onerror = () => {
      if (!fellBack && !signal.aborted) {
        fallbackDirect();
        return;
      }
      if (typeof failed === 'function') failed();
    };
    return m3u8Url;
  }

  return directUrl;
}

function setVideoTime(v, target) {
  v.dataset.seekTarget = String(target);
  v.dataset.appSeek = String(target);
  v.currentTime = target;
}

function makeVideo() {
  const v = document.createElement('video');
  v.muted = true; v.defaultMuted = true; v.playsInline = true;
  if (v.setAttribute) {
    v.setAttribute('muted', '');
    v.setAttribute('playsinline', '');
    v.setAttribute('webkit-playsinline', 'true');
    v.setAttribute('x5-playsinline', 'true');
  }
  v.preload = 'auto';
  return v;
}

function clipPlayableFiles(group, offset = 0, cam = camSel) {
  if (!group || !group.vids) return [];
  const shown = cam === 'all' ? group.vids : group.vids.filter(v => v.cam === cam);
  return shown.filter(v => !(videoDuration(v) > 0 && offset >= videoDuration(v)));
}

function clipPlayableEnd(group, cam = camSel) {
  const files = clipPlayableFiles(group, 0, cam);
  if (!files.length) return 0;
  const cap = Math.max(...files.map(v => videoDuration(v) || group.length || 0));
  return Math.min(group.length || cap, cap);
}

function findPlayableClip(startIx, direction = 1, cam = camSel) {
  const step = direction < 0 ? -1 : 1;
  for (let i = startIx; i >= 0 && i < curClips.length; i += step) {
    if (clipPlayableFiles(curClips[i], 0, cam).length) return i;
  }
  return -1;
}

function resolvePlayableTarget(ix, offset, direction = 1, cam = camSel) {
  const curGroup = curClips[ix];
  if (curGroup && clipPlayableFiles(curGroup, offset, cam).length) return {ix, offset};
  const tailFor = i => Math.max(0, clipPlayableEnd(curClips[i], cam) - 0.1);
  if (direction < 0) {
    if (curGroup && clipPlayableFiles(curGroup, 0, cam).length) return {ix, offset: tailFor(ix)};
    const prevIx = findPlayableClip(ix - 1, -1, cam);
    if (prevIx >= 0) return {ix: prevIx, offset: tailFor(prevIx)};
    const nextIx = findPlayableClip(ix + 1, 1, cam);
    if (nextIx >= 0) return {ix: nextIx, offset: 0};
    return null;
  }
  const nextIx = findPlayableClip(ix + 1, 1, cam);
  if (nextIx >= 0) return {ix: nextIx, offset: 0};
  if (curGroup && clipPlayableFiles(curGroup, 0, cam).length) return {ix, offset: tailFor(ix)};
  const prevIx = findPlayableClip(ix - 1, -1, cam);
  if (prevIx >= 0) return {ix: prevIx, offset: tailFor(prevIx)};
  return null;
}

async function prepareNext() {
  const nextIx = typeof findPlayableClip === 'function' ? findPlayableClip(curClipIx + 1, 1) : curClipIx + 1;
  const next = nextIx >= 0 ? curClips[nextIx] : null;
  if (!next || prefetch || editingSeek) return;
  const files = next.vids.filter(v => camSel === 'all' || v.cam === camSel);
  if (!files.length) return;
  if (files.some(usesPreviewParts)) {
    // Low-priority server-side next-minute cache pre-warm (1 lightweight request, ZERO extra
    // hidden <video>/hls.js decoders so iOS/WeChat/tablets stay safely <= 4 HW decoders).
    // Fires ONLY after current clip has buffered to its end and remaining <= 15s.
    const remaining = currentClip().length - clipOffset;
    if (remaining > Math.max(15, baseRate * 8)) return;
    const videos = activeVideos().filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed);
    if (!videos.length || videos.some(v => v.paused || v.readyState < 3)) return;
    const curEnd = currentClip().length;
    const allCurBuffered = videos.every(v => {
      const cap = Math.min(curEnd, videoDuration(v) || curEnd);
      return hasBufferedTime(v, Math.max(0, cap - 1.2), Math.max(0, cap - 0.12));
    });
    if (!allCurBuffered) return;
    const controller = new AbortController();
    const slot = {controller, quality: curQ, nextKey: next.key, nextIx, warmedSec: 0, done: false};
    prefetch = slot;
    const runWarm = async () => {
      try {
        const codec = (typeof _partsSpecCache !== 'undefined' && _partsSpecCache &&
          (_partsSpecCache.quality === slot.quality || (_partsSpecCache.mimes && _partsSpecCache.mimes[slot.quality])))
          ? (_partsSpecCache.codec || '') : '';
        for (const secTarget of [4, 10]) {
          if (slot !== prefetch || !wantedPlay || controller.signal.aborted) return;
          const q = new URLSearchParams({q: slot.quality, watch: watchId, sec: String(secTarget)});
          if (codec) q.set('codec', codec);
          if (typeof seekGen === 'number' && seekGen > 0) q.set('g', String(seekGen));
          files.forEach(f => q.append('file', f.url));
          const resp = await fetch('/api/playback-preview/warm-next?' + q, {signal: controller.signal, cache: 'no-store'});
          if (slot !== prefetch || controller.signal.aborted || !resp.ok) return;
          const info = await resp.json().catch(() => null);
          if (slot !== prefetch || controller.signal.aborted || !info) return;
          const got = Number(info.cached_sec) || 0;
          if (got > slot.warmedSec) {
            slot.warmedSec = got;
            if (typeof updateBufferedTimeline === 'function') updateBufferedTimeline();
          }
          if (got < secTarget) break;
        }
      } catch (e) { /* Seek/clip switch safely aborts warm-next. */ }
      finally {
        slot.done = true;
      }
    };
    runWarm();
    return;
  }
  if (curQ === 'orig' && typeof IS_IOS !== 'undefined' && IS_IOS) return;
  const remaining = currentClip().length - clipOffset;
  if (remaining >= Math.max(curQ === 'orig' ? 15 : 20, baseRate * 6)) return;
  if (curQ === 'orig' && typeof activeVideos === 'function' && typeof nativeBufferedToEnd === 'function') {
    const videos = activeVideos().filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed);
    const origReady = v => {
      if (v.paused || v.readyState < 3) return false;
      if (nativeBufferedToEnd(v)) return true;
      if (typeof nativeBufferedLead === 'function') {
        const lead = nativeBufferedLead(v);
        if (lead >= Math.max(0.5, remaining - 0.25)) return true;
        if (lead >= Math.max(12, baseRate * 10)) return true;
      }
      return false;
    };
    if (!videos.length || videos.some(v => !origReady(v))) return;
  }
  const slot = {file: files[0], video: null, videos: new Map(), quality: curQ, nextKey: next.key, done: false};
  prefetch = slot;
  if (curQ !== 'orig') updateDemand(files[0]);
  try {
    for (const file of files) {
      if (slot !== prefetch || !wantedPlay) return;
      let url;
      while (slot === prefetch && wantedPlay) {
        url = await readySource(file, slot.quality, clipRequest.signal);
        if (url || slot !== prefetch) break;
        await new Promise(resolve => setTimeout(resolve, 1500));
      }
      if (slot !== prefetch || !url) return;
      const v = makeVideo(); v.src = url;
      v.load();
      slot.videos.set(file.url, v);
      if (file === files[0]) slot.video = v;
    }
  } catch (e) { /* 正式切段时重试。 */ }
  finally {
    slot.done = true;
  }
}

async function prepareNextParts(next, files) {
  const videos = activeVideos();
  if (!videos.some(v => !v.paused && v.readyState >= 3)) return;
  const currentFiles = curVids().filter(v => (camSel === 'all' || v.cam === camSel) && usesPreviewParts(v));
  const quality = curQ, controller = new AbortController();
  const slot = {controller, quality, nextKey: next.key, nextPaths: files.map(v => v.url).join(), done: false};
  prefetch = slot;
  try {
    // 补齐当前播放位置到片尾的设备端缓存。镜头落后时，保留它还需要的片段。
    const offset = Math.min(clipOffset, ...videos.filter(v => !v.ended).map(v => v.currentTime));
    await cachePreviewFiles(currentFiles, slot, offset, false);
    await cachePreviewFiles(files, slot, 0, true);
  } catch (e) { /* 播放请求可以独立取片。 */ }
  finally {
    slot.done = true;
    if (prefetch === slot && currentClip()?.key === slot.nextKey) dropPrefetch();
  }
}

async function cachePreviewFiles(files, slot, offset, nextClip) {
  const {quality, controller: {signal}} = slot;
  const transport = supportsPreviewMse(quality) ? 'mp4' : 'ts';
  const jobs = [];
  for (const file of files) {
    if (signal.aborted) return;
    const source = await readySource(file, quality, signal, (seconds, _q, codec) => ({seconds, codec})).catch(() => null);
    if (signal.aborted) return;
    if (typeof source === 'string') {
      if (nextClip && camSel !== 'all' && currentClip()?.key !== slot.nextKey) {
        slot.file = file; slot.video = makeVideo(); slot.video.src = source;
        slot.video.load();
      }
      continue;
    }
    const partSec = typeof source === 'number' ? source : (source && source.seconds);
    const partCodec = (source && typeof source === 'object' && source.codec) || '';
    if (!(partSec > 0)) continue;
    const end = Math.max(1, Math.ceil((file.duration - .08) / partSec));
    const start = Math.min(end, Math.max(1, Math.ceil(previewLeadForQuality() * baseRate / partSec)));
    const index = Math.floor(offset / partSec);
    jobs.push({file, end, start, index, seconds: partSec, codec: partCodec});
  }
  // 先给下一段的每路攒够起播缓存，再轮流补到片尾。
  for (const limit of (nextClip ? ['start', 'end'] : ['end'])) {
    while (!signal.aborted && jobs.some(job => job.index < job[limit])) {
      for (const job of jobs) {
        if (signal.aborted) return;
        if (!nextClip) {
          const floor = Math.floor(playbackOffset() / job.seconds);
          if (job.index < floor) job.index = floor;
        }
        if (job.index >= job[limit]) continue;
        const query = new URLSearchParams({file: job.file.url, q: quality, part: job.index, ahead: '1', cache_only: '1'});
        if (job.codec) query.set('codec', job.codec);
        if (limit === 'start') query.set('warm', '1');
        const response = await fetch('/api/playback-preview/part.' + transport + '?' + query, {signal}).catch(() => null);
        if (signal.aborted) return;
        if (!response || response.status === 503) {
          await new Promise(resolve => setTimeout(resolve, 750));
          continue;
        }
        const nextIndex = Number(response.headers.get('X-Preview-Next-Part'));
        if (response.status !== 204 || nextIndex <= job.index || !Number.isInteger(nextIndex)) {
          job.index = job.end;
          continue;
        }
        job.index = nextIndex;
      }
    }
  }
}

function nativeBufferedLead(v, at = v ? v.currentTime : 0) {
  if (!v || !v.buffered || !v.buffered.length) return 0;
  for (let i = 0; i < v.buffered.length; i++) {
    const s = v.buffered.start(i), e = v.buffered.end(i);
    if (s <= at + 0.15 && e >= at - 0.05) return Math.max(0, e - at);
  }
  return 0;
}

function nativeBufferedToEnd(v, at = v ? v.currentTime : 0) {
  const dur = typeof videoDuration === 'function' ? videoDuration(v) : (Number.isFinite(v?.duration) ? v.duration : 0);
  if (!dur || !v || !v.buffered || !v.buffered.length) return false;
  for (let i = 0; i < v.buffered.length; i++) {
    if (v.buffered.start(i) <= at + 0.15 && v.buffered.end(i) >= dur - 0.25) return true;
  }
  return false;
}

function recoverNativeStall(v, now = (typeof performance !== 'undefined' ? performance.now() : Date.now()), allowPaused = false) {
  if (typeof IS_IOS !== 'undefined' && IS_IOS) {
    if (v) v._nativeStallAt = 0;
    return false;
  }
  if (!v || v.dataset.mse || !wantedPlay || v.ended || v.error || v.dataset.loadFailed ||
      v.seeking || v.dataset.positioning || (!allowPaused && v.paused)) {
    if (v) v._nativeStallAt = 0;
    return false;
  }
  const lead = nativeBufferedLead(v);
  const atEndBuf = nativeBufferedToEnd(v);
  // Chromium progressive MP4 DEMUXER_UNDERFLOW deadlock: after a brief underrun on a high-bitrate
  // orig MP4, readyState can stay stuck at 2 (HAVE_CURRENT_DATA) forever while Chromium caps paused
  // preload around ~1.0-2.1s. A 5ms currentTime nudge cleanly resets the demuxer/renderer state.
  const minLead = allowPaused ? 0.8 : 1.5;
  if (v.readyState === 2 && (lead >= minLead || atEndBuf)) {
    if (!v._nativeStallAt) v._nativeStallAt = now;
    if (now - v._nativeStallAt >= 700 && (!v._nativeNudgeAt || now - v._nativeNudgeAt >= 2200)) {
      v._nativeStallAt = 0;
      v._nativeNudgeAt = now;
      const dur = typeof videoDuration === 'function' ? videoDuration(v) : (Number.isFinite(v.duration) ? v.duration : 0);
      const nudge = dur ? Math.min(Math.max(0, dur - 0.02), v.currentTime + 0.005) : v.currentTime + 0.005;
      if (typeof setVideoTime === 'function') setVideoTime(v, nudge);
      else v.currentTime = nudge;
      if (!allowPaused && camSel !== 'all') tryPlay(v);
      return true;
    }
  } else {
    v._nativeStallAt = 0;
  }
  return false;
}

function holdOverview() {
  if (camSel !== 'all' || !wantedPlay) return;
  const videos = activeVideos();
  if (overviewPosition === null) {
    const times = videos.filter(v => !v.ended && !v.error && !v.dataset.loadFailed && !v.dataset.positioning && v.readyState >= 1).map(v => v.currentTime);
    overviewPosition = times.length ? Math.min(...times) : clipOffset;
    clipOffset = overviewPosition;
    resetPlaybackClock();
  }
  videos.forEach(v => {
    if (typeof clearPlayWatch === 'function') clearPlayWatch(v, true);
    v.pause();
  });
}

let overviewCurtainSince = 0;

function snapshotHoldCanvas(srcVideo, scope = 'overview') {
  if (!srcVideo || !srcVideo.videoWidth || !srcVideo.videoHeight ||
      typeof document === 'undefined' || typeof document.createElement !== 'function') return null;
  try {
    const still = document.createElement('canvas');
    still.className = 'hold';
    if (still.dataset) still.dataset.holdScope = scope;
    const maxW = scope === 'overview' ? 400 : 640;
    still.width = Math.min(maxW, srcVideo.videoWidth);
    still.height = Math.round(still.width * srcVideo.videoHeight / srcVideo.videoWidth);
    still.getContext('2d').drawImage(srcVideo, 0, 0, still.width, still.height);
    return still;
  } catch (e) {
    return null;
  }
}

function markCellFrameState(v, ready, cell = null) {
  if (!v) return;
  const host = cell || v.parentElement;
  if (ready) {
    if (v.dataset) v.dataset.frameReady = '1';
    if (host && host.classList) {
      if (typeof host.classList.add === 'function') host.classList.add('frame-ready');
      if (typeof host.classList.remove === 'function') host.classList.remove('is-cold');
    }
  } else {
    if (v.dataset) delete v.dataset.frameReady;
    if (host && host.classList) {
      if (typeof host.classList.remove === 'function') host.classList.remove('frame-ready');
      const hasHold = !!(host.querySelector && host.querySelector('canvas.hold'));
      const cold = !hasHold && !v.dataset?.loadFailed && !v.error && !v.dataset?.outside;
      if (cold && typeof host.classList.add === 'function') host.classList.add('is-cold');
      else if (!cold && typeof host.classList.remove === 'function') host.classList.remove('is-cold');
    }
  }
}

function syncStageBuffering() {
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  const wrap = (typeof byId === 'function' && byId('vwrap')) || (grid && grid.closest ? grid.closest('.vwrap') : null);
  if (!wrap || !grid) return;
  const mask = typeof byId === 'function' ? byId('startmask') : null;
  const park = typeof byId === 'function' ? byId('parkmask') : null;
  const maskShown = !!((mask && mask.classList && mask.classList.contains && mask.classList.contains('show')) ||
    (park && park.classList && park.classList.contains && park.classList.contains('show')));
  const cells = grid.querySelectorAll
    ? [...grid.querySelectorAll('.vcell')].filter(c => !(c && c.classList && c.classList.contains && c.classList.contains('is-parked')))
    : [];
  let activeBuf = 0;
  let readyCount = 0;
  let totalCams = 0;
  for (const c of cells) {
    const v = c.querySelector ? c.querySelector('video') : null;
    if (v && !v.dataset?.loadFailed && !v.error && !v.dataset?.outside) {
      totalCams += 1;
      if ((c.classList && c.classList.contains && c.classList.contains('frame-ready')) || v.dataset?.frameReady === '1') {
        readyCount += 1;
      }
    }
    const st = c.querySelector ? c.querySelector('.cload') : null;
    if (st && !st.hidden && st.classList && st.classList.contains && st.classList.contains('buffering')) {
      activeBuf += 1;
    }
  }
  const buffering = !maskShown && activeBuf > 0;
  if (wrap.classList) {
    if (buffering && typeof wrap.classList.add === 'function') wrap.classList.add('is-buffering');
    else if (!buffering && typeof wrap.classList.remove === 'function') wrap.classList.remove('is-buffering');
  }
  const pill = typeof byId === 'function' ? byId('vload-pill') : null;
  const multi = grid.classList && grid.classList.contains ? !grid.classList.contains('one') : cells.length > 1;
  if (pill) {
    const showPill = buffering && multi;
    pill.hidden = !showPill;
    if (showPill) {
      const txt = typeof byId === 'function' ? byId('vload-txt') : null;
      if (txt) {
        txt.textContent = (totalCams > 1 && readyCount > 0 && readyCount < totalCams)
          ? (typeof t === 'function' ? t('同步画面') : '同步画面') + ' ' + readyCount + '/' + totalCams
          : (typeof t === 'function' ? t('缓冲中…') : '缓冲中…');
      }
    }
  }
}

function attachHoldCanvas(cell, still) {
  if (!cell || !still) return null;
  if (cell.querySelector && cell.querySelector('canvas.hold')) return null;
  if (cell.classList && typeof cell.classList.remove === 'function') cell.classList.remove('frame-ready', 'is-cold');
  const v = cell.querySelector ? cell.querySelector('video') : null;
  if (v && typeof v.after === 'function') v.after(still);
  else if (typeof cell.append === 'function') cell.append(still);
  return still;
}

function captureHoldCanvas(cell, srcVideo, scope = 'overview') {
  if (!cell || !srcVideo || !srcVideo.videoWidth || !srcVideo.videoHeight ||
      typeof document === 'undefined' || typeof document.createElement !== 'function') return null;
  if (cell.querySelector && cell.querySelector('canvas.hold')) return null;
  try {
    const still = document.createElement('canvas');
    still.className = 'hold';
    if (still.dataset) still.dataset.holdScope = scope;
    const maxW = scope === 'overview' ? 400 : 640;
    still.width = Math.min(maxW, srcVideo.videoWidth);
    still.height = Math.round(still.width * srcVideo.videoHeight / srcVideo.videoWidth);
    still.getContext('2d').drawImage(srcVideo, 0, 0, still.width, still.height);
    if (cell.classList && typeof cell.classList.remove === 'function') cell.classList.remove('frame-ready', 'is-cold');
    const v = cell.querySelector ? cell.querySelector('video') : null;
    if (v && typeof v.after === 'function') v.after(still);
    else if (typeof cell.append === 'function') cell.append(still);
    return still;
  } catch (e) {
    return null;
  }
}

function armSingleHold(cell, srcVideo, targetVideo, preCanvas = null) {
  const still = preCanvas ? attachHoldCanvas(cell, preCanvas) : captureHoldCanvas(cell, srcVideo, 'single');
  if (!still || !targetVideo) return still;
  let cleared = false;
  let timer = null;
  const evs = ['loadeddata', 'canplay', 'seeked', 'playing'];
  const abortSig = targetVideo._streamAbort?.signal || null;
  const clear = () => {
    if (cleared) return;
    cleared = true;
    if (timer) { clearTimeout(timer); timer = null; }
    evs.forEach(ev => targetVideo.removeEventListener(ev, scheduleReveal));
    targetVideo.removeEventListener('error', clear);
    if (abortSig && typeof abortSig.removeEventListener === 'function') abortSig.removeEventListener('abort', clear);
    still.remove();
  };
  if (abortSig && typeof abortSig.addEventListener === 'function') {
    if (abortSig.aborted) { clear(); return still; }
    abortSig.addEventListener('abort', clear, {once: true});
  }
  function scheduleReveal() {
    if (cleared) return;
    if (targetVideo.seeking || targetVideo.dataset.positioning || targetVideo.readyState < 2) return;
    if (typeof markCellFrameState === 'function') markCellFrameState(targetVideo, true, cell);
    if (typeof targetVideo.requestVideoFrameCallback === 'function' && !targetVideo.paused) {
      let rvfcDone = false;
      const done = () => { if (!rvfcDone) { rvfcDone = true; clear(); } };
      try { targetVideo.requestVideoFrameCallback(done); } catch (e) { done(); }
      setTimeout(done, 180);
    } else if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => clear());
    } else {
      clear();
    }
  }
  evs.forEach(ev => targetVideo.addEventListener(ev, scheduleReveal));
  targetVideo.addEventListener('error', clear);
  timer = setTimeout(() => {
    if (targetVideo.readyState >= 2 && !targetVideo.seeking) clear();
  }, 6000);
  return still;
}

function armOverviewCurtain(grid) {
  if (!grid || !grid.classList || typeof grid.classList.add !== 'function') return;
  overviewCurtainSince = typeof performance !== 'undefined' ? performance.now() : Date.now();
  grid.classList.add('curtain');
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
}

function revealOverviewCurtain() {
  overviewCurtainSince = 0;
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  if (grid && grid.classList && typeof grid.classList.remove === 'function') {
    grid.classList.remove('curtain');
  }
  if (grid && typeof grid.querySelectorAll === 'function') {
    grid.querySelectorAll('video').forEach(v => {
      if (v.readyState >= 2 && !v.seeking && !v.dataset?.positioning && typeof markCellFrameState === 'function') {
        markCellFrameState(v, true);
      }
    });
    grid.querySelectorAll('canvas.hold').forEach(el => {
      if (!el.dataset || el.dataset.holdScope !== 'single') el.remove();
    });
  }
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
}

function maybeRevealOverview(videos = null) {
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  if (!grid || !grid.classList || !grid.classList.contains || !grid.classList.contains('curtain')) return;
  if (camSel !== 'all') { revealOverviewCurtain(); return; }
  const list = videos || (typeof activeVideos === 'function' ? activeVideos() : []);
  const healthy = list.filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed);
  if (!healthy.length) { revealOverviewCurtain(); return; }
  const allDecoded = healthy.every(v => !v.seeking && !v.dataset.positioning && v.readyState >= 2);
  if (allDecoded && (!wantedPlay || overviewPosition === null)) {
    revealOverviewCurtain();
    return;
  }
  // Hard safety guard: never keep the curtain up indefinitely if one camera stalls on a slow link.
  const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
  if (overviewCurtainSince && now - overviewCurtainSince > 6000 && healthy.some(v => v.readyState >= 2)) {
    revealOverviewCurtain();
  }
}

