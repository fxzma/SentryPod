// Verify four-view failure isolation, healthy buffering synchronization, single-cell retry, and video reuse.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '..', 'static', 'app.js'), 'utf8');

function fn(name) {
  let start = source.indexOf(`async function ${name}(`);
  if (start < 0) start = source.indexOf(`function ${name}(`);
  assert(start >= 0, name);
  const end = source.indexOf('\n}', start) + 2;
  return source.slice(start, end);
}

function makeVideoStub(cam, opts = {}) {
  const listeners = new Map();
  return {
    dataset: {
      cam,
      fileUrl: opts.fileUrl || `/media/SentryClips/ev/clip-${cam}.mp4`,
      quality: opts.quality || '480p',
      ...(opts.mse ? {mse: '1'} : {}),
      ...(opts.loadFailed ? {loadFailed: '1'} : {}),
      ...(opts.positioning ? {positioning: '1'} : {}),
      ...(opts.startBuffer ? {startBuffer: '1'} : {}),
      ...(opts.outside ? {outside: '1'} : {}),
    },
    currentTime: opts.currentTime ?? 10,
    duration: opts.duration ?? 60,
    readyState: opts.readyState ?? 4,
    paused: opts.paused ?? false,
    ended: opts.ended ?? false,
    seeking: opts.seeking ?? false,
    error: opts.error ? {} : null,
    playbackRate: 1,
    _src: opts.src || 'blob:mock',
    _streamAbort: opts.abortController || new AbortController(),
    pause() { this.paused = true; },
    play() { this.paused = false; return Promise.resolve(); },
    getAttribute(k) { return k === 'src' ? this._src : null; },
    removeAttribute(k) { if (k === 'src') this._src = null; },
    load() {},
    addEventListener(type, cb) { listeners.set(type, cb); },
    removeEventListener(type) { listeners.delete(type); },
    parentElement: {querySelector: () => ({hidden: false})},
  };
}

// 1. Test syncOverview: healthy buffering waits together; terminal loadFailed/error is excluded from barrier.
{
  const played = [];
  const ctx = vm.createContext({
    camSel: 'all',
    wantedPlay: true,
    overviewPosition: null,
    clipOffset: 10,
    curQ: '480p',
    PREVIEW_HD_RECOVERY_SECONDS: 2,
    activeVideos: () => ctx._videos,
    resetPlaybackClock() {},
    bufferedPosition: (_v, t) => t,
    hasPreviewLead: v => !v._needsLead,
    previewReadyToPlay: v => v.readyState >= 2 && !v._needsLead,
    tryPlay(v, sync) { played.push([v.dataset.cam, sync]); v.paused = false; },
    console,
  });
  vm.runInContext([fn('holdOverview'), fn('syncOverview')].join('\n'), ctx);

  // Case A: one healthy camera is buffering (readyState=2) -> must hold and return false.
  ctx._videos = [
    makeVideoStub('front', {currentTime: 10}),
    makeVideoStub('back', {currentTime: 10, readyState: 2}),
    makeVideoStub('left_repeater', {currentTime: 10}),
    makeVideoStub('right_repeater', {currentTime: 10}),
  ];
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), false,
    'healthy buffering camera must still pause overview to stay synchronized');
  assert.equal(ctx._videos[0].paused, true);
  assert.equal(ctx.overviewPosition, 10);

  // Case B: back camera becomes terminally loadFailed while the other 3 are ready -> 3 healthy cameras resume!
  ctx._videos[1].dataset.loadFailed = '1';
  played.length = 0;
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true,
    'terminal failure must be excluded so remaining healthy cameras resume');
  assert.equal(ctx.overviewPosition, null);
  assert.deepEqual(played, [['front', true], ['left_repeater', true], ['right_repeater', true]]);

  // Case C: rate-scaled drift tolerance (max(0.45, 0.35 * baseRate)) lets tick() smooth minor drift
  // without pause/seek stutter at 1x/2x/4x, while larger drift still holds to realign.
  ctx.baseRate = 1;
  ctx._videos = [
    makeVideoStub('front', {currentTime: 12.0}),
    makeVideoStub('back', {currentTime: 12.25}),
  ];
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true,
    'drift <= 0.45s at 1x should be smoothed by playbackRate instead of pausing');
  ctx._videos[1].currentTime = 12.55;
  ctx._videos[1]._needsLead = true;
  ctx._videos[1].dataset.mse = '1';
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), false,
    'drift > 0.45s at 1x still pauses overview to realign');
  ctx.overviewPosition = null;
  ctx.baseRate = 4;
  ctx._videos = [
    makeVideoStub('front', {currentTime: 12.0}),
    makeVideoStub('back', {currentTime: 13.0}),
  ];
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true,
    '1.0s drift at 4x (<= 1.40s cap) should stay smooth without pause storm');
  ctx._videos[1].currentTime = 13.6;
  ctx._videos[1]._needsLead = true;
  ctx._videos[1].dataset.mse = '1';
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), false,
    'drift > 1.40s at 4x still pauses overview to realign');
  ctx.baseRate = 1;

  // Case D: all cameras failed -> syncOverview returns true without throwing or locking.
  ctx._videos = [
    makeVideoStub('front', {loadFailed: true}),
    makeVideoStub('back', {error: true}),
  ];
  ctx.overviewPosition = null;
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true);
}

// 2. Test retryCamera: only rebuilds the failed cell, leaving the other 3 healthy videos untouched.
{
  const released = [];
  const mounted = [];
  const makeCellDom = (cam, video) => {
    const cell = {
      dataset: {cam},
      _video: video,
      querySelector: sel => sel === 'video' ? cell._video : null,
      replaceWith(next) {
        const ix = gridChildren.indexOf(cell);
        if (ix >= 0) gridChildren[ix] = next;
      },
    };
    return cell;
  };
  const vFront = makeVideoStub('front', {currentTime: 15});
  const vBack = makeVideoStub('back', {currentTime: 0, loadFailed: true});
  const vLeft = makeVideoStub('left_repeater', {currentTime: 15});
  const vRight = makeVideoStub('right_repeater', {currentTime: 15});
  const gridChildren = [
    makeCellDom('front', vFront),
    makeCellDom('back', vBack),
    makeCellDom('left_repeater', vLeft),
    makeCellDom('right_repeater', vRight),
  ];
  const ctx = vm.createContext({
    curClips: [{vids: ['front', 'back', 'left_repeater', 'right_repeater'].map(cam => ({cam, url: `/m/${cam}.mp4`, duration: 60}))}],
    curClipIx: 0,
    camSel: 'all',
    renderId: 7,
    wantedPlay: true,
    overviewPosition: null,
    byId: id => id === 'vgrid' ? {children: gridChildren} : null,
    currentClip: () => ctx.curClips[0],
    playbackOffset: () => 15.2,
    activeVideos: () => gridChildren.map(c => c._video).filter(Boolean),
    releaseVideo(v) { released.push(v.dataset.cam); },
    mountCell(cam, file, _p, offset, gen, seekStartup) {
      mounted.push({cam, url: file.url, offset, gen, seekStartup});
      return makeCellDom(cam, makeVideoStub(cam, {currentTime: offset, readyState: 1}));
    },
    showClip() { throw new Error('single-cell retry in overview must not call full showClip'); },
    updateBufferedTimeline() {},
    layoutPlayer() {},
    updateDemand() {},
    console,
  });
  vm.runInContext(fn('retryCamera'), ctx);
  vm.runInContext("retryCamera('back')", ctx);
  assert.deepEqual(released, ['back'], 'only the failed camera video may be released');
  assert.equal(mounted.length, 1);
  assert.equal(mounted[0].cam, 'back');
  assert.equal(mounted[0].offset, 15.2);
  assert.strictEqual(gridChildren[0]._video, vFront, 'healthy front video instance must stay intact');
  assert.strictEqual(gridChildren[2]._video, vLeft, 'healthy left video instance must stay intact');
  assert.strictEqual(gridChildren[3]._video, vRight, 'healthy right video instance must stay intact');
  assert.equal(ctx.overviewPosition, 15.2, 'overview aligns to current offset while retrying the failed cell');
}

// 3. Test setCam -> showClip reuse: preserves healthy ready video when toggling single <-> overview.
{
  const frontAbort = new AbortController();
  const vFront = makeVideoStub('front', {currentTime: 18, readyState: 4, abortController: frontAbort});
  const released = [];
  const mountedArgs = [];
  const grid = {
    children: [],
    classList: {remove() {}, toggle() {}},
    replaceChildren(...cells) { this.children = cells; },
  };
  const ctx = vm.createContext({
    clipRequest: null,
    renderId: 1,
    curClipIx: 0,
    curClips: [{
      key: 'k0', length: 60, event: {name: 'ev1', meta: {}},
      vids: ['front', 'back'].map(cam => ({cam, url: `/media/SentryClips/ev/clip-${cam}.mp4`, duration: 60})),
    }],
    cur: {name: 'ev1', meta: {}},
    allCameras: ['front', 'back'],
    camSel: 'all',
    curQ: '480p',
    clipOffset: 18,
    atEnd: false,
    overviewPosition: null,
    lastTick: 0,
    prefetch: null,
    AbortController,
    performance: {now: () => 1000},
    byId: id => id === 'vgrid' ? grid : {querySelectorAll: () => [], classList: {remove() {}}},
    activeVideos: () => [vFront],
    resetPlaybackClock() {},
    updateDemand() {},
    dropPrefetch() {},
    releaseVideo(v) { released.push(v.dataset.cam); if (v._streamAbort) v._streamAbort.abort(); },
    mountCell(cam, _file, _prep, _off, _gen, _seek, reused) {
      mountedArgs.push({cam, reused});
      return {dataset: {cam}, querySelector: () => reused || makeVideoStub(cam)};
    },
    layoutPlayer() {}, cameraBar() {}, renderInfo() {}, drawTimeline() {}, updateControls() {}, loadTelemetry() {},
    console,
  });
  vm.runInContext(fn('showClip'), ctx);
  vm.runInContext('showClip(0, 18, false, false, true)', ctx);
  assert.strictEqual(mountedArgs[0].reused, vFront, 'ready front video must be reused when switching to overview');
  assert.strictEqual(mountedArgs[1].reused, null, 'missing back video must be freshly mounted');
  assert.deepEqual(released, [], 'reused video must not be released');
  assert.equal(frontAbort.signal.aborted, false, 'reused video stream abort controller must stay active');

  // Quality change (reuseExisting=false or different curQ) must NOT reuse.
  mountedArgs.length = 0;
  ctx.curQ = '720p';
  vm.runInContext('showClip(0, 18, false, false, true)', ctx);
  assert.strictEqual(mountedArgs[0].reused, null, 'different quality must not reuse old video');
  assert.deepEqual(released, ['front']);
  assert.equal(frontAbort.signal.aborted, true, 'discarded video stream must be aborted on release');
}

// 4. Test tick() tail advance with 1 loadFailed camera + 3 ended cameras.
{
  let advanced = false;
  const ctx = vm.createContext({
    curClips: [{length: 60}],
    curClipIx: 0,
    atEnd: false,
    lastTick: 0,
    wantedPlay: true,
    camSel: 'all',
    clipOffset: 59.95,
    baseRate: 1,
    clockVideo: null,
    videoTimes: new WeakMap(),
    editingSeek: false,
    performance: {now: () => 200},
    currentClip: () => ctx.curClips[0],
    activeVideos: () => [
      makeVideoStub('front', {ended: true, currentTime: 59.95}),
      makeVideoStub('back', {loadFailed: true, currentTime: 0, readyState: 0}),
      makeVideoStub('left_repeater', {ended: true, currentTime: 59.95}),
      makeVideoStub('right_repeater', {ended: true, currentTime: 59.95}),
    ],
    syncOverview: () => true,
    tryPlay() {},
    advanceClip() { advanced = true; },
    prepareNext() {},
    updateControls() {},
    updateHud() {},
    console,
  });
  vm.runInContext(fn('tick') + '\ntick();', ctx);
  assert.equal(advanced, true, 'clip must advance to next minute when 3 cameras end and 1 is loadFailed');
}

// 5. Test syncOverview background-tab guard & MSE readyState=2 symmetry (prevents hold/play ping-pong).
{
  const played = [];
  const ctx = vm.createContext({
    camSel: 'all',
    wantedPlay: true,
    overviewPosition: null,
    clipOffset: 12,
    curQ: '480p',
    PREVIEW_HD_RECOVERY_SECONDS: 2,
    document: {hidden: true},
    activeVideos: () => ctx._videos,
    resetPlaybackClock() {},
    bufferedPosition: (_v, t) => t,
    hasPreviewLead: v => !v._needsLead,
    previewReadyToPlay: v => v.readyState >= 2 && !v._needsLead,
    tryPlay(v, sync) { played.push([v.dataset.cam, sync]); v.paused = false; },
    console,
  });
  vm.runInContext([fn('holdOverview'), fn('syncOverview')].join('\n'), ctx);

  // While tab is hidden, syncOverview must not thrash holdOverview() even if readyState drops to 2 or clocks drift.
  ctx._videos = [
    makeVideoStub('front', {mse: true, currentTime: 12.0, readyState: 2}),
    makeVideoStub('back', {mse: true, currentTime: 12.4, readyState: 2}),
  ];
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true,
    'hidden tab must not enter holdOverview() thrash loop');
  assert.equal(ctx.overviewPosition, null);

  // When tab becomes visible with MSE readyState=2 and healthy preview lead (no drift), it must not hold.
  ctx.document.hidden = false;
  ctx._videos[1].currentTime = 12.02;
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true,
    'visible MSE video at readyState=2 with sufficient preview lead must not ping-pong into holdOverview');
  assert.equal(ctx.overviewPosition, null);

  // If preview lead actually drops below threshold at readyState=2, it must hold.
  ctx._videos[1]._needsLead = true;
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), false,
    'MSE video at readyState=2 without preview lead must hold overview');
  assert.notEqual(ctx.overviewPosition, null);
}

// 6. Test iOS ManagedMediaSource support (disableRemotePlayback, startstreaming, QuotaExceededError recovery)
//    and desktop visibilitychange wake-up in previewStream().
{
  let now = 1000, tickFn, media, failures = 0;
  const requests = [], removed = [], docListeners = new Map(), mediaListeners = new Map();
  const ranges = [[0, 30]];
  let failQuotaOnce = true;
  const buffer = {
    updating: false,
    buffered: {get length() { return ranges.length; }, start: i => ranges[i][0], end: i => ranges[i][1]},
    appendBuffer() {
      if (failQuotaOnce) {
        failQuotaOnce = false;
        const err = new Error('quota');
        err.name = 'QuotaExceededError';
        throw err;
      }
      ranges[0][1] += 1;
    },
    remove(s, e) { removed.push([s, e]); ranges[0][0] = e; },
    addEventListener() {},
  };
  const video = {dataset: {}, currentTime: 26, seeking: false, disableRemotePlayback: false,
    addEventListener() {}, buffered: buffer.buffered};
  class FakeManagedMediaSource {
    static isTypeSupported() { return true; }
    constructor() { media = this; this.readyState = 'open'; this.streaming = false; }
    addEventListener(type, cb) { mediaListeners.set(type, cb); }
    addSourceBuffer() { return buffer; }
  }
  const ctx = vm.createContext({
    AbortController, URLSearchParams, video, buffer,
    window: {MediaSource: undefined, ManagedMediaSource: FakeManagedMediaSource},
    document: {
      hidden: false,
      addEventListener(type, cb) { docListeners.set(type, cb); },
    },
    URL: {createObjectURL: () => 'blob:ios', revokeObjectURL() {}},
    performance: {now: () => now},
    setTimeout: () => 1, clearTimeout() {},
    setInterval: cb => { tickFn = cb; return 1; }, clearInterval() {},
    fetch: (url, {signal}) => new Promise((resolve, reject) => {
      const req = {url, resolve, reject, aborted: false};
      requests.push(req);
      signal.addEventListener('abort', () => { req.aborted = true; reject(Error('aborted')); });
    }),
    previewMime: () => 'video/mp4; codecs="avc1.42C01E"',
    hasPreviewLead: () => true,
    bufferedPosition: (_v, at) => at,
    updateBufferedTimeline() {},
    PREVIEW_START_SECONDS: 1.5, PREVIEW_HD_START_SECONDS: 2, PREVIEW_HD_READ_AHEAD_SECONDS: 18,
    editingSeek: false, wantedPlay: true, baseRate: 1, camSel: 'front',
    overviewPosition: null, watchId: 'b'.repeat(32), onFailure: () => { failures++; },
  });
  vm.runInContext([fn('supportsPreviewMse'), fn('previewStream')].join('\n'), ctx);
  assert.equal(vm.runInContext("supportsPreviewMse('480p')", ctx), true,
    'iOS ManagedMediaSource must be detected as MSE-capable');
  const url = vm.runInContext("previewStream(video,{url:'clip',duration:60},1,'480p',new AbortController().signal,onFailure)", ctx);
  assert.equal(url, 'blob:ios');
  assert.equal(video.disableRemotePlayback, true,
    'ManagedMediaSource must set video.disableRemotePlayback=true before attaching blob URL');
  delete video.dataset.startBuffer;
  mediaListeners.get('sourceopen')();
  // First fill prunes [0, 16] since at(26) - start(0) > 25.
  assert.deepEqual(removed, [[0, 16]], 'ManagedMediaSource should proactively prune far-behind frames');
  // Because media.streaming === false and bufferedLead (4s) >= 3.5s, ordinary read-ahead pauses until startstreaming.
  tickFn();
  assert.equal(requests.length, 0, 'ManagedMediaSource respects streaming=false once runway >= 3.5s');
  // WebKit fires startstreaming -> immediately resumes fetching!
  media.streaming = true;
  mediaListeners.get('startstreaming')();
  assert.equal(requests.length, 1, 'startstreaming must immediately resume read-ahead');
  // Resolve with QuotaExceededError -> must evict & back off instead of failing camera.
  requests[0].resolve({status: 200, ok: true, arrayBuffer: async () => new ArrayBuffer(16)});
  setTimeout(() => {
    assert.equal(failures, 0, 'QuotaExceededError must recover via eviction instead of terminal failure');
    assert(removed.length >= 2, 'QuotaExceededError must trim played range behind playhead');
    // Returning to foreground via visibilitychange clears retryAt backoff and fetches immediately!
    ctx.document.hidden = false;
    docListeners.get('visibilitychange')();
    assert.equal(requests.length, 2, 'visibilitychange to visible must clear backoff and resume buffering');
    console.log('PASS: overview failure isolation, single-cell retry, video reuse, tail advance, bg-tab sync, and iOS ManagedMediaSource');
  }, 20);
}

// 7. Test 4-view orig prepareNext prefetches all 4 cameras and showClip consumes them.
{
  const created = [];
  const nextVids = ['front', 'back', 'left_repeater', 'right_repeater'].map(cam => ({cam, url: `/media/DriveClips/ev/next-${cam}.mp4`, duration: 60}));
  const ctx = vm.createContext({
    curClips: [
      {key: 'c0', length: 60, vids: [{cam: 'front', url: '/media/DriveClips/ev/c0-front.mp4', duration: 60}]},
      {key: 'c1', length: 60, vids: nextVids},
    ],
    curClipIx: 0,
    clipOffset: 48,
    camSel: 'all',
    curQ: 'orig',
    baseRate: 1,
    wantedPlay: true,
    editingSeek: false,
    prefetch: null,
    clipRequest: new AbortController(),
    currentClip: () => ctx.curClips[0],
    usesPreviewParts: () => false,
    readySource: async file => file.url + '?watch=test',
    makeVideo() { const v = {src: '', loaded: false, load() { this.loaded = true; }}; created.push(v); return v; },
    updateDemand() {},
    console,
  });
  vm.runInContext(fn('prepareNext') + '\nprepareNext();', ctx);
  setTimeout(() => {
    assert.equal(created.length, 4, 'four-view orig prepareNext must prefetch all 4 cameras before clip boundary');
    assert.equal(ctx.prefetch.videos.size, 4);
    assert(created.every(v => v.loaded && v.src.includes('?watch=test')));
  }, 15);
}

// 8. Test synchronized 4-camera curtain reveal: holds all views until all healthy cameras decode,
//    then reveals & removes hold canvases in one synchronous step (including failure exclusion & paused seek).
{
  const classes = new Set();
  let holds = [{removed: false, remove() { this.removed = true; }}, {removed: false, remove() { this.removed = true; }}];
  const grid = {
    classList: {
      add: c => classes.add(c),
      remove: c => classes.delete(c),
      contains: c => classes.has(c),
    },
    querySelectorAll: sel => sel === 'canvas.hold' ? holds.filter(h => !h.removed) : [],
  };
  let now = 1000;
  const ctx = vm.createContext({
    camSel: 'all',
    wantedPlay: true,
    overviewPosition: 10,
    overviewCurtainSince: 0,
    performance: {now: () => now},
    byId: id => id === 'vgrid' ? grid : null,
    activeVideos: () => ctx._videos,
    resetPlaybackClock() {},
    bufferedPosition: (_v, t) => t,
    hasPreviewLead: v => !v._needsLead,
    tryPlay(v) { v.paused = false; },
    console,
  });
  vm.runInContext([fn('armOverviewCurtain'), fn('revealOverviewCurtain'), fn('maybeRevealOverview'), fn('holdOverview'), fn('syncOverview')].join('\n'), ctx);
  ctx._videos = [
    makeVideoStub('front', {mse: true, readyState: 4, paused: true}),
    makeVideoStub('back', {mse: true, readyState: 4, paused: true}),
    makeVideoStub('left_repeater', {mse: true, readyState: 1, paused: true, _needsLead: true}),
    makeVideoStub('right_repeater', {mse: true, readyState: 1, paused: true, _needsLead: true}),
  ];
  ctx._videos[2]._needsLead = true;
  ctx._videos[3]._needsLead = true;
  vm.runInContext('armOverviewCurtain(byId("vgrid"))', ctx);
  assert.equal(classes.has('curtain'), true);
  // Only 2 of 4 cameras ready -> curtain & hold canvases MUST stay up.
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), false);
  assert.equal(classes.has('curtain'), true, 'curtain must wait until all 4 healthy cameras are ready');
  assert.equal(holds.every(h => !h.removed), true);
  // 3rd ready, 4th fails terminally -> remaining 3 healthy cameras reveal & play immediately!
  ctx._videos[2].readyState = 4; ctx._videos[2]._needsLead = false;
  ctx._videos[3].dataset.loadFailed = '1';
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true);
  assert.equal(classes.has('curtain'), false, 'curtain must lift immediately once all healthy cameras are ready');
  assert.equal(holds.every(h => h.removed), true, 'all hold canvases must be removed synchronously on reveal');

  // Paused seek: lifts as soon as all healthy cameras decode (readyState >= 2 && !seeking).
  ctx.wantedPlay = false;
  holds = [{removed: false, remove() { this.removed = true; }}];
  ctx._videos[0].seeking = true;
  vm.runInContext('armOverviewCurtain(byId("vgrid"))', ctx);
  vm.runInContext('maybeRevealOverview(_videos)', ctx);
  assert.equal(classes.has('curtain'), true, 'paused seek waits while a camera is still seeking');
  ctx._videos[0].seeking = false;
  vm.runInContext('maybeRevealOverview(_videos)', ctx);
  assert.equal(classes.has('curtain'), false, 'paused seek lifts curtain once all healthy cameras finish seeking');
  assert.equal(holds[0].removed, true);
}

// 9. Test single-cam armSingleHold is completely decoupled from revealOverviewCurtain
//    (fixing the regression where single-cam cross-minute/seek flashed black).
{
  const holds = [];
  const grid = {
    classList: {add() {}, remove() {}, contains: () => false},
    querySelectorAll: sel => sel === 'canvas.hold' ? holds.filter(h => !h.removed) : [],
  };
  const listeners = {};
  const video = {
    videoWidth: 480,
    videoHeight: 352,
    readyState: 1,
    seeking: false,
    paused: false,
    dataset: {},
    after(el) { holds.push(el); },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    removeEventListener(ev, fn) { listeners[ev] = (listeners[ev] || []).filter(f => f !== fn); },
  };
  const cell = {
    querySelector: sel => sel === 'video' ? video : (sel === 'canvas.hold' ? holds.find(h => !h.removed) || null : null),
    append(el) { holds.push(el); },
  };
  const ctx = vm.createContext({
    overviewCurtainSince: 0,
    byId: id => id === 'vgrid' ? grid : null,
    document: {
      createElement: tag => ({
        tag,
        className: '',
        dataset: {},
        removed: false,
        getContext: () => ({drawImage() {}}),
        remove() { this.removed = true; },
      }),
    },
    requestAnimationFrame: cb => cb(),
    setTimeout,
    clearTimeout,
    console,
  });
  vm.runInContext([fn('captureHoldCanvas'), fn('armSingleHold'), fn('revealOverviewCurtain')].join('\n'), ctx);
  ctx._cell = cell;
  ctx._v = video;
  vm.runInContext('armSingleHold(_cell, _v, _v)', ctx);
  assert.equal(holds.length, 1);
  assert.equal(holds[0].dataset.holdScope, 'single');
  // Calling revealOverviewCurtain() MUST NOT remove a single-cam hold canvas!
  vm.runInContext('revealOverviewCurtain()', ctx);
  assert.equal(holds[0].removed, false, 'revealOverviewCurtain must preserve single-cam hold canvas');
  // Once loadeddata fires with readyState >= 2, armSingleHold removes it cleanly.
  video.readyState = 3;
  for (const h of [...(listeners.loadeddata || [])]) h();
  assert.equal(holds[0].removed, true, 'single-cam hold canvas removes after first decoded frame');
}

// 10. Test previewStream hls.js integration: loadSource, attachMedia, xhrSetup live seekGen/priority, and destroy.
{
  const created = [];
  class FakeHls {
    static isSupported() { return true; }
    static Events = {FRAG_BUFFERED: 'hlsFragBuffered', ERROR: 'hlsError'};
    static ErrorTypes = {NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError'};
    constructor(cfg) {
      this.cfg = cfg;
      this.handlers = {};
      this.destroyed = false;
      this.loadedUrl = null;
      this.attached = null;
      created.push(this);
    }
    on(ev, cb) { this.handlers[ev] = cb; }
    loadSource(url) { this.loadedUrl = url; }
    attachMedia(v) { this.attached = v; }
    destroy() { this.destroyed = true; }
  }
  const ac = new AbortController();
  const video = {dataset: {seekTarget: '20.5'}, currentTime: 20.5, seeking: false};
  let timelineUpdates = 0;
  const ctx = vm.createContext({
    Hls: FakeHls,
    window: {Hls: FakeHls, MediaSource: {isTypeSupported: () => true}},
    location: {origin: 'http://10.10.1.240:8080'},
    URL,
    URLSearchParams,
    watchId: 'w99',
    seekGen: 5,
    clipOffset: 20.5,
    wantedPlay: false,
    camSel: 'front',
    PREVIEW_START_SECONDS: 0.55,
    PREVIEW_360_START_SECONDS: 0.55,
    PREVIEW_480_START_SECONDS: 0.55,
    PREVIEW_HD_START_SECONDS: 0.55,
    PREVIEW_READ_AHEAD_SECONDS: 35,
    PREVIEW_HD_READ_AHEAD_SECONDS: 24,
    updateBufferedTimeline() { timelineUpdates += 1; },
    activeVideos: () => [video],
    console,
  });
  vm.runInContext([
    fn('previewMime'), fn('supportsPreviewMse'), fn('usesHlsJs'), fn('previewLeadForQuality'), fn('hlsBufferedLead'), fn('previewStream'),
  ].join('\n'), ctx);
  ctx._v = video;
  ctx._sig = ac.signal;
  const ret = vm.runInContext("previewStream(_v, {url:'/media/RecentClips/e/f.mp4', duration:60}, 2, '360p', _sig, () => {}, 'h265')", ctx);
  assert.equal(ret, '__hls__');
  assert.equal(created.length, 1);
  assert.equal(created[0].attached, video);
  assert.equal(created[0].cfg.startPosition, 20.5);
  assert.equal(created[0].cfg.enableWorker, false, 'pure CMAF fMP4 must disable 389KB Blob worker');
  assert.ok(created[0].loadedUrl.includes('/api/playback-preview/index.m3u8?'));
  assert.ok(created[0].loadedUrl.includes('codec=h265'));
  assert.ok(created[0].loadedUrl.includes('hdr=1'), 'hls.js requests canonical header-hint m3u8');
  assert.ok(created[0].loadedUrl.includes('g=5'));
  // Test xhrSetup strips volatile query params for HTTP cache hits and sends X-TSF-* headers instead.
  ctx.seekGen = 9;
  const opened = [];
  const makeFakeXhr = () => {
    const rec = {method: '', url: '', headers: {}};
    opened.push(rec);
    return {
      open(m, u) { rec.method = m; rec.url = u; },
      setRequestHeader(k, v) { rec.headers[k] = v; },
    };
  };
  video.buffered = {length: 1, start: () => 20, end: () => 28};
  created[0].cfg.xhrSetup(makeFakeXhr(), 'http://10.10.1.240:8080/api/playback-preview/part.m4s?file=x&part=10&g=5&watch=old');
  assert.ok(!opened[0].url.includes('g=') && !opened[0].url.includes('watch=') && !opened[0].url.includes('pri='),
    'segment URL must stay canonical without volatile query params');
  assert.equal(opened[0].headers['X-TSF-Gen'], '9');
  assert.equal(opened[0].headers['X-TSF-Pri'], '0', 'target segment gets X-TSF-Pri: 0');
  assert.equal(opened[0].headers['X-TSF-Ahead'], '0');
  created[0].cfg.xhrSetup(makeFakeXhr(), 'http://10.10.1.240:8080/api/playback-preview/part.m4s?file=x&part=20&g=5');
  assert.ok(!opened[1].url.includes('g=') && !opened[1].url.includes('pri='), 'far-ahead URL stays canonical');
  assert.equal(opened[1].headers['X-TSF-Gen'], '9');
  assert.equal(opened[1].headers['X-TSF-Pri'], '2', 'far-ahead segment with healthy lead gets X-TSF-Pri: 2');
  assert.equal(opened[1].headers['X-TSF-Ahead'], '1');
  // Low-water buffer (<3.5s) promotes far-ahead segment to X-TSF-Pri: 1
  video.buffered = {length: 1, start: () => 20, end: () => 22};
  created[0].cfg.xhrSetup(makeFakeXhr(), 'http://10.10.1.240:8080/api/playback-preview/part.m4s?file=x&part=20&g=5');
  assert.equal(opened[2].headers['X-TSF-Pri'], '1', 'low-water lead promotes ahead segment to X-TSF-Pri: 1');
  // Shared immutable init.mp4 (no file= param) MUST NOT be rewritten so Chrome HTTP cache hits at 0ms.
  const initXhr = makeFakeXhr();
  created[0].cfg.xhrSetup(initXhr, 'http://10.10.1.240:8080/api/playback-preview/init.mp4?q=360p&codec=h265&m=hw&v=6-2');
  assert.equal(opened[3].url, '', 'shared immutable init.mp4 URL must stay untouched for browser cache hit');
  // Cold per-file init.mp4 (with file= param) strips g= from URL and sends X-TSF-Gen.
  created[0].cfg.xhrSetup(makeFakeXhr(), 'http://10.10.1.240:8080/api/playback-preview/init.mp4?file=x&q=360p&at=10&g=5');
  assert.ok(!opened[4].url.includes('g='), 'per-file init.mp4 URL stays canonical');
  assert.equal(opened[4].headers['X-TSF-Gen'], '9', 'cold per-file init.mp4 gets live X-TSF-Gen header');
  created[0].handlers.hlsFragBuffered();
  assert.equal(timelineUpdates, 1);
  // Pitfall 2 regression: non-fatal HTTP 409 / X-TSF-Fallback: sw immediately destroys HW hls
  // and reloads a fresh SW hls instance at the current position (without waiting for 6 retries).
  video.currentTime = 24.25;
  created[0].handlers.hlsError('hlsError', {
    fatal: false,
    type: 'networkError',
    response: {code: 409},
    networkDetails: {status: 409, getResponseHeader: h => (h === 'X-TSF-Fallback' ? 'sw' : null)},
  });
  assert.equal(created[0].destroyed, true, '409 fallback immediately destroys HW hls instance');
  assert.equal(created.length, 2, '409 fallback creates a fresh SW hls instance');
  assert.equal(video._hls, created[1]);
  assert.equal(created[1].attached, video);
  assert.equal(created[1].cfg.startPosition, 24.25);
  assert.ok(created[1].loadedUrl.includes('m=sw'), 'fallback playlist requests m=sw');
  assert.ok(created[1].loadedUrl.includes('codec=h264'), 'SW fallback forces fast h264 instead of CPU libx265');
  assert.ok(created[1].loadedUrl.includes('at=24.25'), 'fallback playlist resumes at current position');
  assert.equal(video.dataset.startBuffer, '1', 'fallback re-arms startBuffer for sync interlock');
  // A second 409 on the SW instance must NOT loop infinitely.
  created[1].handlers.hlsError('hlsError', {
    fatal: false,
    type: 'networkError',
    response: {code: 409},
    networkDetails: {status: 409, getResponseHeader: () => 'sw'},
  });
  assert.equal(created.length, 2, 'one-shot SW fallback never loops infinitely');
  ac.abort();
  assert.equal(created[1].destroyed, true, 'abort signal destroys active SW fallback hls instance');
}

// 11. Guardrail 2: readySource() skips /api/playback-source for SentryClips at 360p via _partsSpecCache,
//     but NEVER bypasses prewarm_loop's 480p whole-file variant cache on SentryClips/SavedClips.
{
  const fetches = [];
  const opened = [];
  const ctx = vm.createContext({
    AbortController, URLSearchParams, performance: {now: () => 5000},
    watchId: 'w_guard',
    _partsSpecCache: {quality: '360p', hevc: true, seconds: 1, codec: 'h265', mime: 'video/mp4; codecs="hvc1.1.6.L120.B0"', at: 4500},
    supportsHevcMse: () => true,
    setTimeout, clearTimeout,
    fetch: async url => {
      fetches.push(url);
      return {status: 200, ok: true, json: async () => ({state: 'ready'})};
    },
    console,
  });
  vm.runInContext(fn('readySource'), ctx);
  ctx._open = (s, q, c) => { opened.push([s, q, c]); return '__hls__'; };
  ctx._sig = new AbortController().signal;
  (async () => {
    const r360 = await vm.runInContext("readySource({url:'/media/SentryClips/ev/a.mp4'}, '360p', _sig, _open)", ctx);
    assert.equal(r360, '__hls__');
    assert.equal(fetches.length, 0, 'SentryClips 360p must skip /api/playback-source via _partsSpecCache');
    ctx._partsSpecCache = {quality: '480p', hevc: true, seconds: 1, codec: 'h265', mime: 'video/mp4; codecs="hvc1.1.6.L120.B0"', at: 4500};
    const r480 = await vm.runInContext("readySource({url:'/media/SentryClips/ev/a.mp4'}, '480p', _sig, _open)", ctx);
    assert.equal(fetches.length, 1, 'SentryClips 480p must still probe /api/playback-source to use prewarmed 480p variant');
    assert.ok(r480.includes('q=480p&exact=1'));
  })();
}

// 12. Orig playback optimizations: clean cacheable URL (no &g=), smart prepareNext, no black curtain,
//     fast fresh-start syncOverview at rs=2 with >=0.6s lead, deferred loadGapEvidence, and releaseDemand watch cancel.
{
  const created = [];
  let activeList = [];
  const ctx = vm.createContext({
    AbortController, URLSearchParams, performance: {now: () => 5000},
    watchId: 'w_orig',
    seekGen: 7,
    curClipIx: 0,
    curClips: [
      {key: 'c0', length: 60, vids: [{cam: 'front', url: '/media/c0-f.mp4'}, {cam: 'back', url: '/media/c0-b.mp4'}]},
      {key: 'c1', length: 60, vids: [
        {cam: 'front', url: '/media/c1-f.mp4'},
        {cam: 'back', url: '/media/c1-b.mp4'},
        {cam: 'left_repeater', url: '/media/c1-l.mp4'},
        {cam: 'right_repeater', url: '/media/c1-r.mp4'},
      ]},
    ],
    clipOffset: 50,
    prefetch: null,
    editingSeek: false,
    camSel: 'all',
    curQ: 'orig',
    baseRate: 1,
    wantedPlay: true,
    clipRequest: {signal: {aborted: false}},
    currentClip() { return ctx.curClips[0]; },
    usesPreviewParts: () => false,
    updateDemand() {},
    activeVideos: () => activeList,
    makeVideo() { const v = {src: '', loaded: false, load() { this.loaded = true; }}; created.push(v); return v; },
    setTimeout, clearTimeout, console,
  });
  vm.runInContext([fn('nativeBufferedLead'), fn('nativeBufferedToEnd'), fn('readySource'), fn('prepareNext')].join('\n'), ctx);
  (async () => {
    const uOrig = await vm.runInContext("readySource({url:'/media/ev/a.mp4'}, 'orig', {aborted:false})", ctx);
    assert.equal(uOrig, '/media/ev/a.mp4?watch=w_orig', 'orig URL must omit &g= so in-session HTTP cache hits');

    // Current orig video still downloading (buffered only to 54s of 60s): prepareNext must defer!
    activeList = [{
      currentTime: 50, duration: 60, paused: false, ended: false, readyState: 3, dataset: {},
      buffered: {length: 1, start: () => 0, end: () => 54},
    }];
    await vm.runInContext('prepareNext()', ctx);
    assert.equal(created.length, 0, 'orig prepareNext must not steal bandwidth while current orig clip is still downloading');
    assert.equal(ctx.prefetch, null);

    // Once remaining tail is buffered (e.g. clip length 60s, buffered to 59.8s even if file duration is 60.5s), prefetch proceeds.
    activeList = [{
      currentTime: 50, duration: 60.5, paused: false, ended: false, readyState: 3, dataset: {},
      buffered: {length: 1, start: () => 0, end: () => 59.8},
    }];
    await vm.runInContext('prepareNext()', ctx);
    assert.equal(created.length, 4, 'orig prepareNext prefetches next 4 cameras once current clip tail is buffered');
    assert(created.every(v => v.loaded && !v.src.includes('&g=')));

    // Confirm showClip explicitly skips overview black curtain when curQ === 'orig'.
    assert.match(fn('showClip'), /const needCurtain = camSel === 'all' && curQ !== 'orig'/, '4-view orig must skip black curtain');
  })();
}

// 13. Fresh 4-cam orig startup releases syncOverview at rs=2 with >=0.6s buffered lead (no 4-5s stall wait),
//     holds grace window for 2s without ping-pong, and falls back to recoverNativeStall if stuck past grace.
{
  let now = 1000;
  const played = [], nudged = [];
  const mkBuf = (s, e) => ({length: 1, start: () => s, end: () => e});
  const ctx = vm.createContext({
    camSel: 'all',
    wantedPlay: true,
    overviewPosition: 0,
    clipOffset: 0,
    curQ: 'orig',
    performance: {now: () => now},
    activeVideos: () => ctx._videos,
    resetPlaybackClock() {},
    bufferedPosition: (_v, t) => t,
    hasPreviewLead: () => true,
    videoDuration: v => v.duration,
    setVideoTime(v, t) { nudged.push([v.dataset.cam, t]); v.currentTime = t; },
    tryPlay(v, sync) { played.push([v.dataset.cam, sync]); v.paused = false; },
    console,
  });
  vm.runInContext([
    fn('nativeBufferedLead'), fn('nativeBufferedToEnd'), fn('recoverNativeStall'),
    fn('holdOverview'), fn('syncOverview'),
  ].join('\n'), ctx);

  ctx._videos = [
    Object.assign(makeVideoStub('front', {currentTime: 0, readyState: 3, paused: true}), {buffered: mkBuf(0, 3), _nativeFresh: true, _nativeFreshUntil: 0}),
    Object.assign(makeVideoStub('back', {currentTime: 0, readyState: 2, paused: true}), {buffered: mkBuf(0, 0.3), _nativeFresh: true, _nativeFreshUntil: 0}),
  ];
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), false, 'fresh orig with <0.6s buffered still waits');
  ctx._videos[1].buffered = mkBuf(0, 0.7);
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true, 'fresh orig at rs=2 with >=0.6s buffered starts immediately');
  assert.equal(ctx.overviewPosition, null);
  assert.equal(nudged.length, 0, 'fresh orig start must not inject spurious 5ms seek nudge');
  assert.deepEqual(played, [['front', true], ['back', true]]);
  // Next tick 200ms later while back is still playing at rs=2 with >=0.3s lead must NOT ping-pong into holdOverview.
  now = 1200;
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), true, 'fresh grace window prevents rs=2 ping-pong');
  // Once grace expires (now >= 3000) and back is STILL stuck at rs=2, syncOverview holds and falls back to recoverNativeStall.
  now = 3100;
  assert.equal(vm.runInContext('syncOverview(_videos)', ctx), false, 'expired grace falls back to holdOverview + recoverNativeStall');
  assert.equal(ctx._videos[1]._nativeFresh, false);
}

// 14. updateDemand/releaseDemand skip empty POST on pure orig, cancel immediately when leaving 480p/360p,
//     and scheduleGapEvidence()/scheduleTelemetry() defer off the critical 4-cam startup burst.
{
  const posted = [];
  let gapLoads = 0, telLoads = 0, timers = [];
  const ctx = vm.createContext({
    demandClient: 'a'.repeat(32),
    demandRevision: 0,
    demandTimer: null,
    activeDemand: null,
    demandPreviewWatch: '',
    watchId: 'b'.repeat(32),
    seekGen: 4,
    cur: {name: 'ev1'},
    curClips: [{key: 'k1', vids: [{cam: 'front', url: '/media/DriveClips/ev1/c-front.mp4', revision: '1:1'}]}],
    curClipIx: 0,
    camSel: 'all',
    curQ: 'orig',
    libraryCat: 'SentryClips',
    sessionId: 1,
    renderId: 1,
    editingSeek: false,
    gapTimer: null,
    telTimer: null,
    TEL_KEY: '',
    gapSignature: '',
    gapEvidence: new Map(),
    document: {getElementById: () => ({classList: {toggle() {}}})},
    currentClip: () => ctx.curClips[0],
    curVids: () => ctx.curClips[0].vids,
    usesPreviewParts: () => false,
    postDemand(body, closing) { posted.push({body, closing: !!closing}); },
    setInterval: () => 1,
    clearInterval() {},
    setTimeout(cb, ms) { const id = timers.length + 1; timers.push({id, cb, ms, cleared: false}); return id; },
    clearTimeout(id) { const t = timers.find(x => x.id === id); if (t) t.cleared = true; },
    performance: {now: () => ctx._now},
    _now: 1000,
    activeVideos: () => ctx._vids,
    _vids: [{ended: false, error: null, readyState: 1, dataset: {positioning: '1'}}],
    drawTimeline() {},
    resetHud() {},
    loadGapEvidence() { gapLoads++; },
    loadTelemetry() { telLoads++; },
    console,
  });
  vm.runInContext([
    fn('releaseDemand'), fn('updateDemand'),
    fn('cancelGapEvidenceTimer'), fn('scheduleGapEvidence'),
    fn('cancelTelemetryTimer'), fn('scheduleTelemetry'),
  ].join('\n'), ctx);

  // Pure orig open & close: ZERO pointless /api/live/demand POSTs competing for Chrome 6-conn pool!
  vm.runInContext('updateDemand()', ctx);
  assert.equal(posted.length, 0, 'pure orig open must not waste a connection on empty /api/live/demand');
  vm.runInContext('releaseDemand()', ctx);
  assert.equal(posted.length, 0, 'closing pure orig must not send empty /api/live/demand');

  // Playing 480p -> switching to orig MUST send cancel with watch & gen, then stop heartbeat.
  ctx.curQ = '480p';
  vm.runInContext('updateDemand()', ctx);
  assert.equal(posted.length, 1);
  assert.equal(posted[0].body.watch, 'b'.repeat(32));
  ctx.curQ = 'orig';
  vm.runInContext('updateDemand()', ctx);
  assert.equal(posted.length, 2, 'switching from 480p to orig must send cancel demand');
  assert.equal(posted[1].body.q, 'orig');
  assert.equal(posted[1].body.watch, 'b'.repeat(32));
  assert.equal(posted[1].body.gen, 4);

  // Playing 480p -> closePlayback/releaseDemand MUST send closed=true with old watchId.
  ctx.curQ = '480p';
  vm.runInContext('updateDemand()', ctx);
  vm.runInContext('releaseDemand()', ctx);
  const lastPost = posted[posted.length - 1];
  assert.equal(lastPost.body.closed, true);
  assert.equal(lastPost.body.watch, 'b'.repeat(32));
  assert.equal(lastPost.closing, true);

  // scheduleGapEvidence defers gaps=1 until videos decode.
  vm.runInContext('scheduleGapEvidence(1200, 4500)', ctx);
  assert.equal(gapLoads, 0, 'gaps=1 must NOT fire synchronously on openPlayer');
  const t0 = timers[timers.length - 1];
  ctx._now = 2300;
  t0.cb();
  assert.equal(gapLoads, 0, 'gaps=1 keeps waiting while videos are still positioning/rs<2');
  ctx._vids[0].readyState = 2;
  delete ctx._vids[0].dataset.positioning;
  const t1 = timers[timers.length - 1];
  ctx._now = 2700;
  t1.cb();
  assert.equal(gapLoads, 1, 'gaps=1 fires once videos reach readyState>=2 after minDelay');

  // scheduleTelemetry defers in 4-cam overview until videos reach readyState>=2 (or maxWait), immediate in single-cam.
  ctx._vids[0].readyState = 1;
  ctx._vids[0].dataset.positioning = '1';
  vm.runInContext("scheduleTelemetry('/media/x.mp4', {})", ctx);
  assert.equal(telLoads, 0, '4-cam overview must defer /api/telemetry off initial 4-video burst');
  assert.equal(timers[timers.length - 1].ms, 900);
  ctx._now += 900;
  timers[timers.length - 1].cb();
  assert.equal(telLoads, 0, 'scheduleTelemetry keeps waiting while videos are still positioning/rs<2');
  ctx._vids[0].readyState = 2;
  delete ctx._vids[0].dataset.positioning;
  timers[timers.length - 1].cb();
  assert.equal(telLoads, 1, 'scheduleTelemetry fires once videos decode first frame');
  ctx.camSel = 'front';
  vm.runInContext("scheduleTelemetry('/media/x.mp4', {})", ctx);
  assert.equal(telLoads, 2, 'single-cam calls loadTelemetry immediately');
}

// 16. snapPreviewOffset avoids 2-segment cold-seek dead zone (.38~.99), and readySource deduplicates
//     4 concurrent /api/playback-source probes into 1 shared HTTP request.
{
  const ctx = vm.createContext({
    AbortController, URLSearchParams, performance: {now: () => 1000},
    setTimeout: (cb) => { cb(); return 1; }, clearTimeout() {},
    supportsHevcMse: () => true,
    _partsSpecCache: null,
    _partsSpecInflight: null,
    watchId: 'w'.repeat(32),
    seekGen: 1,
    fetches: 0,
    fetch: () => {
      ctx.fetches += 1;
      return Promise.resolve({
        status: 200, ok: true,
        json: async () => ({state: 'parts', seconds: 1, codec: 'h265', mime: 'video/mp4; codecs="hvc1.1.6.L120.B0"'}),
      });
    },
  });
  const asyncFn = name => {
    const start = source.indexOf(`async function ${name}(`);
    assert(start >= 0, name);
    const end = source.indexOf('\n}', start) + 2;
    return source.slice(start, end);
  };
  vm.runInContext([fn('snapPreviewOffset'), asyncFn('readySource')].join('\n'), ctx);
  assert.equal(ctx.snapPreviewOffset(0, 60), 0);
  assert.equal(ctx.snapPreviewOffset(25.2, 60), 25.2, 'early fraction keeps exact offset (1 segment sufficient)');
  assert.equal(ctx.snapPreviewOffset(25.5, 60), 25, 'mid fraction snaps to floor so 1 segment covers >=0.55s');
  assert.equal(ctx.snapPreviewOffset(40.82, 60), 41, 'tail sliver snaps forward to avoid wasting 1 VPU segment');
  assert.equal(ctx.snapPreviewOffset(59.4, 60), 59.4, 'near-EOF offset is preserved');

  const sig = new AbortController().signal;
  const cams = ['front', 'back', 'left_repeater', 'right_repeater'];
  Promise.all(cams.map(c => ctx.readySource(
    {url: `/media/DriveClips/ev1/2026-12-02_10-00-00-${c}.mp4`}, '480p', sig,
    (sec, q, codec) => `${c}:${sec}:${q}:${codec}`
  ))).then(res => {
    assert.equal(ctx.fetches, 1, '4 concurrent cold-start cameras must share 1 /api/playback-source probe');
    assert.deepEqual(res, cams.map(c => `${c}:1:480p:h265`));
  });
}

// 15. mountCell v.onwaiting ignores Chromium's spec waiting event during _nativeFresh grace when buffered >=0.25s,
//     and immediately holds + shows buffering when buffer actually runs dry (<0.25s).
{
  let holds = 0, now = 1000;
  const mkEl = tag => {
    const el = {
      tagName: tag.toUpperCase(), className: '', dataset: {}, textContent: '', hidden: false, children: [],
      classList: {add() {}, remove() {}},
      append(...a) { this.children.push(...a); },
      prepend(...a) { this.children.unshift(...a); },
      addEventListener() {}, removeEventListener() {},
    };
    return el;
  };
  let mountedV = null;
  const ctx = vm.createContext({
    document: {createElement: mkEl},
    AbortController,
    clipRequest: new AbortController(),
    camSel: 'all', curQ: 'orig', watchId: 'w1', renderId: 1, wantedPlay: true, baseRate: 1,
    camLabel: c => c, setCam() {},
    performance: {now: () => now},
    setTimeout: () => 1, clearTimeout() {},
    updateBufferedTimeline() {}, layoutPlayer() {},
    holdOverview() { holds++; },
    makeVideo() {
      const v = mkEl('video');
      v.readyState = 2; v.currentTime = 0; v.duration = 60; v.paused = false; v.ended = false; v.error = null;
      v.buffered = {length: 1, start: () => 0, end: () => 0.7};
      mountedV = v;
      return v;
    },
    console,
  });
  vm.runInContext([fn('nativeBufferedLead'), fn('nativeBufferedToEnd'), fn('mountCell')].join('\n'), ctx);
  const cell = ctx.mountCell('back', {url: '/media/ev/b.mp4', duration: 60}, null, 0, 1);
  const status = cell.children.find(c => c.className === 'cload');
  assert.equal(status.hidden, true, 'fresh orig hides buffering badge during 800ms grace');
  mountedV._nativeFreshUntil = 3000;
  // Spec waiting event fires right after play() at rs=2 with 0.7s buffered -> must NOT hold or flash buffering!
  mountedV.onwaiting();
  assert.equal(holds, 0, 'fresh orig with >=0.25s buffered must ignore startup waiting event');
  assert.equal(status.hidden, true, 'must not flash buffering badge during fresh grace with buffer ahead');
  assert.equal(mountedV._nativeFresh, true);
  // Real buffer underrun (lead drops to 0.1s) -> MUST hold overview and show buffering!
  mountedV.buffered = {length: 1, start: () => 0, end: () => 0.1};
  mountedV.onwaiting();
  assert.equal(holds, 1, 'real buffer underrun (<0.25s) must trigger holdOverview');
  assert.equal(status.hidden, false, 'real buffer underrun must show buffering badge');
  assert.equal(mountedV._nativeFresh, false);
}

// 16. Timeline preview_spec + prewarm hints eliminate 4x /api/playback-source probes on SentryClips/SavedClips
//     480p (both non-prewarmed -> HLS parts and prewarmed -> exact=1) and across quality switches.
{
  const fetches = [];
  const opened = [];
  const ctx = vm.createContext({
    AbortController, URLSearchParams, performance: {now: () => 5000},
    watchId: 'w_tl', curQ: '480p', seekGen: 3,
    _partsSpecCache: null, _partsSpecInflight: null,
    supportsHevcMse: () => true,
    timelineOf: evs => evs,
    setTimeout, clearTimeout,
    fetch: async url => {
      fetches.push(url);
      if (url.startsWith('/api/timeline?')) {
        return {
          status: 200, ok: true,
          json: async () => [{
            name: 'ev1',
            preview_spec: {
              seconds: 1, codec: 'h265', engine: 'hw', hevc: true,
              mimes: {
                '360p': 'video/mp4; codecs="hvc1.1.6.L120.B0"',
                '480p': 'video/mp4; codecs="hvc1.1.6.L120.B0"',
                '720p': 'video/mp4; codecs="hvc1.1.6.L120.B0"',
              },
            },
            videos: [
              {url: '/media/SentryClips/ev1/a-front.mp4', prewarm: []},
              {url: '/media/SentryClips/ev1/b-front.mp4', prewarm: ['480p']},
            ],
          }],
        };
      }
      return {status: 200, ok: true, json: async () => ({state: 'parts', seconds: 1, codec: 'h264', mime: 'video/mp4; codecs="avc1.42C01E"'})};
    },
    console,
  });
  vm.runInContext([fn('fetchTimeline'), fn('readySource')].join('\n'), ctx);
  ctx._open = (s, q, c, m) => { opened.push([s, q, c, m]); return '__hls__'; };
  ctx._sig = new AbortController().signal;
  (async () => {
    const evs = await ctx.fetchTimeline('SentryClips', 'ev1', ctx._sig);
    assert.equal(fetches.length, 1);
    assert.ok(fetches[0].includes('hevc=1'), 'fetchTimeline must advertise hevc=1 when HEVC MSE supported');
    assert.ok(ctx._partsSpecCache && ctx._partsSpecCache.mimes['720p'], 'fetchTimeline must hydrate multi-quality _partsSpecCache');

    // Non-prewarmed SentryClips 480p -> 0 /api/playback-source probes, straight to HLS parts!
    const rUnwarmed = await ctx.readySource(evs[0].videos[0], '480p', ctx._sig, ctx._open);
    assert.equal(rUnwarmed, '__hls__');
    assert.equal(fetches.length, 1, 'non-prewarmed SentryClips 480p with timeline hint must skip /api/playback-source');

    // Prewarmed SentryClips 480p -> 0 /api/playback-source probes, straight to exact=1 whole-file MP4!
    const rWarmed = await ctx.readySource(evs[0].videos[1], '480p', ctx._sig, ctx._open);
    assert.ok(rWarmed.includes('q=480p&exact=1'), 'prewarmed SentryClips 480p must jump straight to exact=1');
    assert.equal(fetches.length, 1, 'prewarmed SentryClips 480p must skip /api/playback-source');

    // Quality switch to 720p -> 0 /api/playback-source probes via multi-quality mimes map!
    const r720 = await ctx.readySource(evs[0].videos[1], '720p', ctx._sig, ctx._open);
    assert.equal(r720, '__hls__');
    assert.equal(fetches.length, 1, 'quality switch to 720p must skip /api/playback-source via mimes cache');

    // After settings change clears _partsSpecCache = null -> safely falls back to probing /api/playback-source!
    ctx._partsSpecCache = null;
    const rAfterReset = await ctx.readySource(evs[0].videos[1], '480p', ctx._sig, ctx._open);
    assert.equal(rAfterReset, '__hls__');
    assert.equal(fetches.length, 2, 'cleared _partsSpecCache must re-probe /api/playback-source instead of trusting stale prewarm');
  })();
}

// 17. refreshSystemStatus() yields during playback cold-start/sync window (<=2.5s cap) so all 6 browser
//     HTTP/1.1 connection slots serve video first-frames, then resumes normally once startup finishes.
{
  let now = 1000;
  const fetches = [];
  const scheduled = [];
  const ctx = vm.createContext({
    AbortController,
    document: {hidden: false},
    performance: {now: () => now},
    watchId: 'w_sys', trafficSample: null, systemTimer: null, systemRequest: null, _sysDeferSince: 0,
    curClips: [{key: 'c0'}], wantedPlay: true, overviewPosition: 0,
    activeVideos: () => [{ended: false, dataset: {startBuffer: '1'}, error: null, readyState: 1}],
    updateSystemStatus() {}, setTrafficValue() {},
    setTimeout: (_cb, ms) => { scheduled.push(ms); return scheduled.length; },
    clearTimeout() {},
    fetch: async url => {
      fetches.push(url);
      return {ok: true, json: async () => ({sys: {}, video_bytes: 123})};
    },
    console,
  });
  vm.runInContext([fn('isPlaybackStartupBusy'), fn('refreshSystemStatus')].join('\n'), ctx);
  (async () => {
    // During startup (t=1000ms): must defer 600ms without fetching /api/system-status
    await ctx.refreshSystemStatus();
    assert.equal(fetches.length, 0, 'must not fetch /api/system-status while overviewPosition is held');
    assert.equal(scheduled[scheduled.length - 1], 600, 'startup yield must reschedule in 600ms');

    // Still busy at t=2200ms (<2500ms cap): still defers
    now = 2200;
    await ctx.refreshSystemStatus();
    assert.equal(fetches.length, 0, 'still within 2.5s startup yield window');

    // Past 2.5s safety cap (t=3600ms): MUST run so header status never freezes on slow networks
    now = 3600;
    await ctx.refreshSystemStatus();
    assert.equal(fetches.length, 1, 'must resume after 2.5s safety cap');
    assert.equal(ctx._sysDeferSince, 0, 'defer timestamp resets after running');

    // Startup completes (overviewPosition=null & video readyState=3, no startBuffer): runs immediately
    now = 6000;
    ctx.overviewPosition = null;
    ctx.activeVideos = () => [{ended: false, dataset: {}, error: null, readyState: 3}];
    await ctx.refreshSystemStatus();
    assert.equal(fetches.length, 2, 'must run normally once startup finishes');
  })();
}

// 18. Desktop 4-cam orig Chromium DEMUXER_UNDERFLOW recovery: after onwaiting pauses all 4 cams,
//     Chromium often caps paused progressive preload at 1.0-2.1s with readyState=2.
//     recoverNativeStall() + nativeReady() must nudge at 700ms and unlock playback within 1.6s (never deadlock).
{
  let now = 10000;
  let nudges = 0, playCalls = 0;
  const mkBuf = (s, e) => ({length: 1, start: () => s, end: () => e});
  const ctx = vm.createContext({
    IS_IOS: false,
    camSel: 'all',
    wantedPlay: true,
    overviewPosition: 35.0,
    clipOffset: 35.0,
    baseRate: 1,
    performance: {now: () => now},
    document: {hidden: false},
    resetPlaybackClock() {},
    revealOverviewCurtain() {},
    maybeRevealOverview() {},
    clearPlayWatch() {},
    bufferedPosition: (_v, t) => t,
    videoDuration: v => v.duration,
    setVideoTime(v, t) { v.currentTime = t; nudges += 1; },
    tryPlay(v) { v.paused = false; playCalls += 1; },
    console,
  });
  vm.runInContext([
    fn('nativeBufferedLead'), fn('nativeBufferedToEnd'), fn('recoverNativeStall'),
    fn('holdOverview'), fn('syncOverview'),
  ].join('\n'), ctx);
  const mkV = (cam, rs, lead) => ({
    dataset: {cam}, readyState: rs, paused: true, seeking: false, ended: false, error: null,
    currentTime: 35.0, duration: 60.0, _nativeFresh: false, _nativeFreshUntil: 0,
    buffered: mkBuf(35.0, 35.0 + lead), pause() { this.paused = true; },
  });
  const vids = [mkV('front', 3, 6), mkV('back', 3, 6), mkV('left', 3, 6), mkV('right', 2, 1.4)];
  ctx.activeVideos = () => vids;
  let unlockedAt = null;
  for (let step = 0; step < 30; step++) {
    now += 100;
    if (ctx.syncOverview(vids)) { unlockedAt = step * 100; break; }
  }
  assert.notEqual(unlockedAt, null, '4-cam orig at rs=2 with 1.4s paused buffer must recover instead of deadlocking');
  assert(unlockedAt <= 2000, 'recovery must unlock within 2s, got ' + unlockedAt + 'ms');
  assert.equal(nudges, 1, 'must perform one 5ms nudge to wake Chromium decoder');
  assert.equal(playCalls, 4, 'must resume all 4 overview cameras once recovered');
}

// 19. showClip() must release old non-reused streams & unused prefetch BEFORE updateDemand() and mountCell()
//     so rapid 480P -> orig switches free all 6 browser HTTP/1.1 sockets before new orig requests queue.
{
  const order = [];
  const oldV = {
    dataset: {cam: 'front', fileUrl: '/media/ev/a.mp4', quality: '480p'},
    readyState: 3, videoWidth: 640, videoHeight: 480,
    onerror: null, onended: null,
  };
  const gridEl = {
    children: [],
    classList: {remove() {}, toggle() {}, add() {}},
    replaceChildren(...els) { this.children = els; },
  };
  const ctx = vm.createContext({
    AbortController,
    clipRequest: null, renderId: 1, seekGen: 5, curClipIx: 0, curQ: 'orig', camSel: 'all',
    allCameras: ['front'], liveMode: false, cur: null, clipOffset: 0, atEnd: false,
    overviewPosition: null, lastTick: 0, prefetch: {quality: '480p', nextKey: 'k1', done: false},
    curClips: [{key: 'k0', length: 60, event: {name: 'ev0', meta: {}}, vids: [{cam: 'front', url: '/media/ev/a.mp4', duration: 60}]}],
    performance: {now: () => 1000},
    byId: id => id === 'vgrid' ? gridEl : {querySelectorAll: () => [], classList: {remove() {}}},
    activeVideos: () => [oldV],
    resetPlaybackClock() {},
    dropPrefetch() { order.push('dropPrefetch'); ctx.prefetch = null; },
    releaseVideo() { order.push('releaseVideo'); },
    updateDemand() { order.push('updateDemand'); },
    mountCell(cam) { order.push('mountCell:' + cam); return {querySelector: () => ({dataset: {cam}, readyState: 0})}; },
    layoutPlayer() {}, cameraBar() {}, renderInfo() {}, drawTimeline() {}, updateControls() {},
    scheduleTelemetry() {}, revealOverviewCurtain() {},
    console,
  });
  vm.runInContext(fn('showClip'), ctx);
  ctx.showClip(0, 20.0);
  const iDrop = order.indexOf('dropPrefetch');
  const iRel = order.indexOf('releaseVideo');
  const iDem = order.indexOf('updateDemand');
  const iMnt = order.indexOf('mountCell:front');
  assert(iDrop >= 0 && iRel >= 0 && iDem >= 0 && iMnt >= 0, 'all lifecycle steps must run: ' + JSON.stringify(order));
  assert(iDrop < iDem && iRel < iDem && iDem < iMnt,
    'dropPrefetch & releaseVideo must run BEFORE updateDemand & mountCell: ' + JSON.stringify(order));
}

// 20. Wave 1: pauseHlsLoads() & syncHlsFairness() stop background traffic when paused and throttle runaway cameras in overview.
{
  const mkHlsVideo = (cam, ct, bufEnd, extra = {}) => {
    const ops = [];
    return {
      ops,
      currentTime: ct,
      duration: 60,
      readyState: 4,
      ended: false,
      error: null,
      seeking: false,
      dataset: {cam, ...extra},
      buffered: {length: bufEnd > ct ? 1 : 0, start: () => ct, end: () => bufEnd},
      _hls: {
        stopLoad() { ops.push('stop'); },
        startLoad() { ops.push('start'); },
      },
      _hlsPausedLoad: false,
    };
  };
  const vFast = mkHlsVideo('front', 10, 22); // 12s lead
  const vSlow = mkHlsVideo('back', 10, 12);  // 2s lead
  const ctx = vm.createContext({
    wantedPlay: false, editingSeek: false, camSel: 'all', overviewPosition: null, baseRate: 1,
    activeVideos: () => [vFast, vSlow],
    hasPreviewLead: v => (v.buffered.length ? v.buffered.end(0) - v.currentTime >= 2 : false),
    console,
  });
  vm.runInContext([fn('hlsBufferedLead'), fn('setHlsLoading'), fn('pauseHlsLoads'), fn('syncHlsFairness')].join('\n'), ctx);
  // Paused -> both stop loading immediately
  ctx.syncHlsFairness();
  assert.equal(vFast._hlsPausedLoad, true, 'paused video stops hls.js loading');
  assert.equal(vSlow._hlsPausedLoad, true, 'paused video stops hls.js loading');
  // Resume playing in overview: vFast (12s lead) is 10s ahead of vSlow (2s lead) >= 6s -> vFast stays paused, vSlow loads!
  ctx.wantedPlay = true;
  ctx.syncHlsFairness();
  assert.equal(vSlow._hlsPausedLoad, false, 'lagging camera resumes hls.js loading');
  assert.equal(vFast._hlsPausedLoad, true, 'runaway camera yields bandwidth/VPU to lagging peer');
  // Once vSlow catches up to 10s lead (delta=2s <= 2.5s hysteresis), vFast resumes loading!
  vSlow.buffered = {length: 1, start: () => 10, end: () => 20};
  ctx.syncHlsFairness();
  assert.equal(vFast._hlsPausedLoad, false, 'fast camera resumes once peer catches up');
}

// 21. Parked sibling reuse: 6-cam -> 1-cam -> 6-cam on same clip & quality reuses all 6 buffered <video>
//     elements (0ms switch, 0 traffic while parked, 0 buffer-bar reset) and releases them on clip/quality change.
{
  const cams = ['front', 'back', 'left_pillar', 'right_pillar', 'left_repeater', 'right_repeater'];
  const mkCamV = cam => {
    const ops = [];
    return {
      ops,
      dataset: {cam, fileUrl: `/media/ev/c0-${cam}.mp4`, quality: '360p', mse: '1', hls: '1'},
      readyState: 4, currentTime: 12, duration: 60, paused: false, seeking: false,
      videoWidth: 640, videoHeight: 480, error: null, onerror: null, onended: null,
      buffered: {length: 1, start: () => 0, end: () => 30},
      pause() { this.paused = true; ops.push('pause'); },
      _hls: {
        config: {maxBufferLength: 16, maxMaxBufferLength: 24, maxBufferSize: 12000000},
        stopLoad() { ops.push('stopLoad'); },
        startLoad(pos, skipSeek) { ops.push(['startLoad', pos, !!skipSeek]); },
      },
      _hlsPausedLoad: false,
    };
  };
  let liveVideos = cams.map(mkCamV);
  const released = [];
  const mounted = [];
  const syncedCalls = [];
  const clearedWatch = [];
  let curtainArmed = 0;
  let timers = [];
  const gridEl = {
    children: [],
    classList: {remove() {}, toggle() {}, add() {}},
    replaceChildren(...els) { this.children = els; liveVideos = els.map(c => c._v); liveVideos.forEach(v => { v._attached = true; }); },
  };
  const clip0 = {
    key: 'k0', length: 60, event: {name: 'ev0', meta: {}},
    vids: cams.map(cam => ({cam, url: `/media/ev/c0-${cam}.mp4`, duration: 60})),
  };
  const clip1 = {
    key: 'k1', length: 60, event: {name: 'ev1', meta: {}},
    vids: cams.map(cam => ({cam, url: `/media/ev/c1-${cam}.mp4`, duration: 60})),
  };
  const ctx = vm.createContext({
    AbortController,
    clipRequest: null, renderId: 1, seekGen: 1, curClipIx: 0, curQ: '360p', camSel: 'front',
    allCameras: cams, liveMode: false, cur: clip0.event, clipOffset: 12, atEnd: false, wantedPlay: true,
    overviewPosition: null, lastTick: 0, prefetch: null, curClips: [clip0, clip1],
    performance: {now: () => 1000},
    setTimeout: cb => { timers.push(cb); return timers.length; },
    byId: id => id === 'vgrid' ? gridEl : {querySelectorAll: () => [], classList: {remove() {}}},
    activeVideos: () => liveVideos,
    clearPlayWatch(v) { clearedWatch.push(v.dataset.cam); },
    hasPreviewLead: () => true,
    setVideoTime(v, t) { assert.equal(v._attached, true, 'unparked seek must happen AFTER DOM attach'); v.currentTime = t; },
    syncOverview(vs) { syncedCalls.push(vs.length); return true; },
    resetPlaybackClock() {}, dropPrefetch() {}, updateDemand() {},
    releaseVideo(v) { released.push(v.dataset.cam); },
    mountCell(cam, _file, _prep, _off, _gen, _seek, reused) {
      mounted.push([cam, !!reused]);
      return {_v: reused || mkCamV(cam), querySelector: () => reused || mkCamV(cam)};
    },
    armOverviewCurtain() { curtainArmed++; },
    revealOverviewCurtain() {},
    layoutPlayer() {}, cameraBar() {}, renderInfo() {}, drawTimeline() {}, updateControls() {},
    scheduleTelemetry() {}, console,
  });
  vm.runInContext([fn('clearParkedVideos'), fn('showClip')].join('\n'), ctx);
  // Step 1: 6-cam -> 1-cam (front): front reused, 5 siblings parked (paused + stopLoad + clearPlayWatch, 0 released!)
  ctx.camSel = 'front';
  ctx.showClip(0, 12, false, false, true);
  assert.equal(released.length, 0, '6-cam -> 1-cam must park healthy siblings instead of releasing them');
  assert.equal(clearedWatch.length, 5, 'parking must clear stale playPending/watch on all 5 siblings');
  assert.equal(mounted.length, 1);
  assert.deepEqual(mounted[0], ['front', true]);
  assert.equal(ctx.showClip._parked.videos.size, 5, '5 sibling cameras parked in memory');
  for (const [cam, v] of ctx.showClip._parked.videos) {
    v._attached = false;
    assert.equal(v._parked, true, `${cam} marked _parked`);
    assert.equal(v.paused, true, `${cam} paused while parked`);
    assert.equal(v._hlsPausedLoad, true, `${cam} hls.js load stopped while parked`);
  }
  // Step 2: 1-cam (front at t=22s) -> 6-cam: ALL 6 cameras reused, sought AFTER attach, startLoad(..., true), auto-resumed!
  mounted.length = 0; timers.length = 0; syncedCalls.length = 0;
  ctx.camSel = 'all';
  ctx.showClip(0, 22, false, false, true);
  assert.equal(released.length, 0, '1-cam -> 6-cam reuses all 6 cameras with 0 releases');
  assert.equal(mounted.length, 6);
  assert.ok(mounted.every(([, isReused]) => isReused), 'all 6 cameras must be reused from live + parked pool');
  assert.equal(curtainArmed, 0, 'all 6 ready cameras must skip overview loading curtain');
  assert.equal(ctx.showClip._parked, null, 'parked pool drained cleanly');
  for (const v of liveVideos) {
    if (v.dataset.cam !== 'front') {
      assert.equal(v.currentTime, 22, `${v.dataset.cam} sought to 22s after attach`);
      const lastStart = v.ops.find(op => Array.isArray(op) && op[0] === 'startLoad');
      assert.deepEqual(lastStart, ['startLoad', 22, true], `${v.dataset.cam} startLoad must pass skipSeekToStartPosition=true`);
    }
  }
  assert.equal(timers.length, 1, 'schedules post-attach syncOverview auto-resume');
  timers[0]();
  assert.deepEqual(syncedCalls, [6], 'post-attach syncOverview resumes all 6 cameras');
  // Step 3: 6-cam -> 1-cam again, then switch to next clip (ix=1) -> all 5 parked cameras immediately released!
  ctx.camSel = 'front';
  ctx.showClip(0, 22, false, false, true);
  assert.equal(ctx.showClip._parked.videos.size, 5);
  ctx.showClip(1, 0, false, false, false);
  assert.equal(ctx.showClip._parked, null, 'clip change clears parked pool');
  assert.equal(released.length, 6, 'clip change releases both active front and all 5 parked siblings');
}

// 22. iOS WebKit stuck-seeking self-heal: a re-attached native <video> stuck with seeking=true
//     while readyState=4 and currentTime==target must nudge at >=350ms and auto-resume by >=750ms.
{
  let now = 1000;
  const nudges = [];
  const played = [];
  const mkReady = (cam, extra = {}) => ({
    dataset: {cam, mse: extra.mse ? '1' : ''},
    readyState: 4, paused: true, seeking: false, ended: false, error: null,
    currentTime: 7.66, duration: 60,
    buffered: {length: 1, start: () => 0, end: () => 59.99},
    pause() { this.paused = true; },
    ...extra,
  });
  const vFront = mkReady('front', {mse: false, seeking: true});
  const vBack = mkReady('back', {mse: true, seeking: false});
  const ctx = vm.createContext({
    camSel: 'all', wantedPlay: true, overviewPosition: 7.66, clipOffset: 7.66, baseRate: 1, IS_IOS: true,
    performance: {now: () => now},
    activeVideos: () => [vFront, vBack],
    bufferedPosition: (_v, t) => t,
    hasPreviewLead: () => true,
    hasBufferedTime: () => true,
    setVideoTime(v, t) { nudges.push([v.dataset.cam, +t.toFixed(3)]); v.currentTime = t; },
    resetPlaybackClock() {},
    revealOverviewCurtain() {},
    maybeRevealOverview() {},
    tryPlay(v, sync) { played.push([v.dataset.cam, !!sync]); v.paused = false; },
    console,
  });
  vm.runInContext([fn('holdOverview'), fn('syncOverview')].join('\n'), ctx);
  // t=1000ms: seeking just started -> waits cleanly
  assert.equal(ctx.syncOverview([vFront, vBack]), false);
  assert.equal(nudges.length, 0);
  // t=1400ms (400ms stuck with readyState=4 & ct==target): nudges +10ms once to cancel wedged AVPlayer seek
  now = 1400;
  assert.equal(ctx.syncOverview([vFront, vBack]), false);
  assert.deepEqual(nudges, [['front', 7.67]], 'stuck seeking must nudge +10ms after 350ms');
  // t=1800ms (800ms still stuck seeking=true): phantomSeeking bypasses limbo and resumes all cameras!
  now = 1800;
  assert.equal(ctx.syncOverview([vFront, vBack]), true, 'phantom stuck-seeking must auto-resume by 750ms');
  assert.equal(ctx.overviewPosition, null);
  assert.deepEqual(played, [['front', true], ['back', true]]);
}

// 23. Zero-detach in-place .is-parked switching: 6-cam <-> 1-cam (both native MP4 and hls.js)
//     keeps ALL 6 .vcell & <video> elements connected in #vgrid with 0 replaceChildren / 0 detach.
{
  const cams = ['front', 'back', 'left_pillar', 'right_pillar', 'left_repeater', 'right_repeater'];
  const mkClassList = () => {
    const s = new Set();
    return {
      add: (...ns) => ns.forEach(n => s.add(n)),
      remove: (...ns) => ns.forEach(n => s.delete(n)),
      contains: n => s.has(n),
      toggle: (n, f) => { const on = f === undefined ? !s.has(n) : !!f; if (on) s.add(n); else s.delete(n); return on; },
    };
  };
  const mkCell = (cam, isNative) => {
    const ops = [];
    const v = {
      ops,
      dataset: {cam, fileUrl: `/media/ev/c0-${cam}.mp4`, quality: '480p', ...(isNative ? {} : {mse: '1', hls: '1'})},
      readyState: 4, currentTime: 10, duration: 60, paused: false, seeking: false,
      videoWidth: 640, videoHeight: 480, error: null, onerror: null, onended: null,
      buffered: {length: 1, start: () => 0, end: () => isNative ? 59.99 : 28},
      pause() { this.paused = true; ops.push('pause'); },
      ...(isNative ? {} : {
        _hls: {
          config: {maxBufferLength: 16, maxMaxBufferLength: 24, maxBufferSize: 12000000},
          stopLoad() { ops.push('stopLoad'); },
          startLoad(pos, skip) { ops.push(['startLoad', pos, !!skip]); },
        },
        _hlsPausedLoad: false,
      }),
    };
    return {
      dataset: {cam},
      classList: mkClassList(),
      style: {order: ''},
      _v: v,
      querySelector: sel => sel === 'video' ? v : null,
      remove() { const ix = gridEl.children.indexOf(this); if (ix >= 0) gridEl.children.splice(ix, 1); },
    };
  };
  let replaceCount = 0;
  let mountCount = 0;
  const released = [];
  const gridEl = {
    children: cams.map(c => mkCell(c, c === 'front')),
    classList: mkClassList(),
    append(el) { this.children.push(el); },
    replaceChildren(...els) { replaceCount++; this.children = els; },
    querySelectorAll: sel => sel === 'video' ? gridEl.children.map(c => c._v) : [],
  };
  const clip0 = {
    key: 'k0', length: 60, event: {name: 'ev0', meta: {}},
    vids: cams.map(cam => ({cam, url: `/media/ev/c0-${cam}.mp4`, duration: 60})),
  };
  const clip1 = {
    key: 'k1', length: 60, event: {name: 'ev1', meta: {}},
    vids: cams.map(cam => ({cam, url: `/media/ev/c1-${cam}.mp4`, duration: 60})),
  };
  const ctx = vm.createContext({
    AbortController,
    clipRequest: null, renderId: 1, seekGen: 1, curClipIx: 0, curQ: '480p', camSel: 'all', baseRate: 1,
    allCameras: cams, liveMode: false, cur: clip0.event, clipOffset: 10, atEnd: false, wantedPlay: true,
    overviewPosition: null, lastTick: 0, prefetch: null, curClips: [clip0, clip1],
    performance: {now: () => 2000},
    setTimeout: () => 1,
    byId: id => id === 'vgrid' ? gridEl : {querySelectorAll: () => [], classList: mkClassList()},
    allGridVideos: () => gridEl.children.map(c => c._v),
    activeVideos: () => gridEl.children.map(c => c._v).filter(v => !v._parked),
    clearPlayWatch() {},
    hasPreviewLead: () => true,
    hasBufferedTime: () => true,
    setVideoTime(v, t) { v.currentTime = t; },
    syncOverview: () => true,
    resetPlaybackClock() {}, dropPrefetch() {}, updateDemand() {},
    releaseVideo(v) { released.push(v.dataset.cam); },
    mountCell(cam) { mountCount++; return mkCell(cam, false); },
    armOverviewCurtain() {}, revealOverviewCurtain() {},
    layoutPlayer() {}, cameraBar() {}, renderInfo() {}, drawTimeline() {}, updateControls() {},
    scheduleTelemetry() {}, console,
  });
  vm.runInContext([fn('clearParkedVideos'), fn('showClip')].join('\n'), ctx);
  // 1. 6-cam -> 1-cam (left_repeater): parks native MP4 front + 4 HLS siblings IN-PLACE in #vgrid!
  ctx.camSel = 'left_repeater';
  ctx.showClip(0, 10, false, false, true);
  assert.equal(replaceCount, 0, 'in-place zoom must NEVER call grid.replaceChildren');
  assert.equal(mountCount, 0, 'in-place zoom must NEVER recreate cells');
  assert.equal(released.length, 0, 'in-place zoom must NEVER release healthy siblings');
  assert.equal(gridEl.children.length, 6, 'all 6 cells remain connected in #vgrid');
  const lrCell = gridEl.children.find(c => c.dataset.cam === 'left_repeater');
  const frontCell = gridEl.children.find(c => c.dataset.cam === 'front');
  assert.equal(lrCell.classList.contains('is-parked'), false);
  assert.equal(lrCell._v.paused, false, 'zoomed camera keeps playing without a single pause');
  assert.equal(frontCell.classList.contains('is-parked'), true, 'native MP4 front parked in-place via .is-parked');
  assert.equal(frontCell._v._parked, true);
  assert.equal(frontCell._v.paused, true);
  assert.equal(ctx.activeVideos().length, 1, 'activeVideos() exposes only the 1 visible camera');
  // 2. 1-cam -> 6-cam at t=18s: unparks all 5 IN-PLACE (0 replaceChildren, 0 mountCell, 0 detach)!
  ctx.camSel = 'all';
  ctx.showClip(0, 18, false, false, true);
  assert.equal(replaceCount, 0, 'returning to 6-cam must NEVER call grid.replaceChildren');
  assert.equal(mountCount, 0, 'returning to 6-cam must NEVER recreate cells');
  assert.equal(ctx.activeVideos().length, 6, 'all 6 cameras active again');
  assert.equal(frontCell.classList.contains('is-parked'), false);
  assert.equal(frontCell._v.currentTime, 18, 'in-place native MP4 front sought cleanly to 18s');
  // 3. Clip change releases ALL 6 videos (including any parked in-place)!
  ctx.camSel = 'front';
  ctx.showClip(0, 18, false, false, true);
  assert.equal(ctx.activeVideos().length, 1);
  ctx.showClip(1, 0, false, false, false);
  assert.equal(released.length, 6, 'clip change releases visible + all 5 in-place parked videos');
}

// 24. iPhone Safari multi-cam origHls stutter fix:
//     (a) syncHlsFairness uses graceful pauseBuffering/resumeBuffering (0 stopLoad aborts / 0 m3u8 refetch)
//         and never self-throttles 6-cam origHls cameras while building initial 1.2s-3.5s buffer;
//     (b) explicit pause / seek drag still escalates to hard stopLoad (zero idle traffic);
//     (c) syncOverview playing hysteresis keeps readyState>=3 MSE playing down to 0.12s without holdOverview ping-pong.
{
  const mkOrigV = (cam, ct, bufEnd) => {
    const ops = [];
    return {
      ops,
      currentTime: ct,
      duration: 60,
      readyState: 4,
      paused: false,
      ended: false,
      error: null,
      seeking: false,
      dataset: {cam, mse: '1', hls: '1', origHls: '1', previewLead: '1.8'},
      buffered: {length: bufEnd > ct ? 1 : 0, start: () => ct, end: () => bufEnd},
      pause() { this.paused = true; },
      _hls: {
        stopLoad() { ops.push('stopLoad'); },
        startLoad(pos, skip) { ops.push(['startLoad', pos, !!skip]); },
        pauseBuffering() { ops.push('pauseBuf'); },
        resumeBuffering() { ops.push('resumeBuf'); },
      },
      _hlsPausedLoad: false,
      _hlsSoftPaused: false,
    };
  };
  const cams6 = [
    mkOrigV('front', 12.8, 14.0),         // 1.2s lead
    mkOrigV('back', 12.8, 14.0),          // 1.2s lead
    mkOrigV('left_repeater', 12.8, 14.0), // 1.2s lead
    mkOrigV('right_repeater', 12.8, 14.0),// 1.2s lead
    mkOrigV('left_pillar', 12.8, 14.0),   // 1.2s lead
    mkOrigV('right_pillar', 12.8, 13.1),  // 0.3s lead (lagging peer)
  ];
  const hasBuffered = (v, s, e = s) => {
    if (!v.buffered || !v.buffered.length) return false;
    return v.buffered.start(0) <= s + 0.05 && v.buffered.end(0) >= e - 0.05;
  };
  const ctx = vm.createContext({
    wantedPlay: true, editingSeek: false, camSel: 'all', curQ: 'orig',
    overviewPosition: 12.8, clipOffset: 12.8, baseRate: 1,
    PREVIEW_START_SECONDS: 0.55, PREVIEW_360_START_SECONDS: 0.55,
    PREVIEW_480_START_SECONDS: 0.55, PREVIEW_HD_START_SECONDS: 0.55,
    currentClip: () => ({length: 60}),
    videoDuration: v => v.duration,
    hasBufferedTime: hasBuffered,
    bufferedPosition: (_v, t) => t,
    activeVideos: () => cams6,
    resetPlaybackClock() {}, revealOverviewCurtain() {}, maybeRevealOverview() {},
    clearPlayWatch() {}, tryPlay(v) { v.paused = false; },
    console,
  });
  vm.runInContext([
    fn('hasPreviewLead'), fn('previewLeadForQuality'),
    fn('hlsBufferedLead'), fn('setHlsLoading'), fn('pauseHlsLoads'), fn('syncHlsFairness'),
    fn('holdOverview'), fn('syncOverview'),
  ].join('\n'), ctx);
  assert.equal(ctx.previewLeadForQuality('orig'), 1.8, 'multi-cam orig uses 1.8s startup/recovery cushion');
  // (a) Mid-clip switch during inHold (5 cams at 1.2s, 1 cam at 0.3s): ZERO throttling, ZERO stopLoad aborts!
  ctx.syncHlsFairness(cams6);
  for (const v of cams6) {
    assert.equal(v._hlsPausedLoad, false, `${v.dataset.cam} must keep downloading initial orig buffer`);
    assert.deepEqual(v.ops, [], `${v.dataset.cam} must not abort in-flight orig segment`);
  }
  // When front races far ahead (7.5s lead) while right_pillar is at 1.0s: uses soft pauseBuffering (NEVER stopLoad)!
  cams6[0].buffered = {length: 1, start: () => 12.8, end: () => 20.3};
  cams6[5].buffered = {length: 1, start: () => 12.8, end: () => 13.8};
  ctx.overviewPosition = null;
  ctx.syncHlsFairness(cams6);
  assert.equal(cams6[0]._hlsPausedLoad, true);
  assert.equal(cams6[0]._hlsSoftPaused, true);
  assert.deepEqual(cams6[0].ops, ['pauseBuf'], 'fairness throttle must use graceful pauseBuffering, never stopLoad');
  // All peers catch up to 6.0s lead -> resumes via resumeBuffering (0 startLoad / 0 m3u8 refetch)!
  for (let i = 1; i < cams6.length; i++) {
    cams6[i].buffered = {length: 1, start: () => 12.8, end: () => 18.8};
  }
  ctx.syncHlsFairness(cams6);
  assert.equal(cams6[0]._hlsPausedLoad, false);
  assert.deepEqual(cams6[0].ops, ['pauseBuf', 'resumeBuf']);
  // (b) Explicit user pause escalates soft-paused camera to hard stopLoad immediately (0 idle traffic)
  cams6[0].buffered = {length: 1, start: () => 12.8, end: () => 20.3};
  cams6[5].buffered = {length: 1, start: () => 12.8, end: () => 13.8};
  ctx.syncHlsFairness(cams6);
  assert.equal(cams6[0]._hlsSoftPaused, true);
  ctx.pauseHlsLoads();
  assert.equal(cams6[0]._hlsSoftPaused, false);
  assert.equal(cams6[0].ops.at(-1), 'stopLoad', 'explicit pauseHlsLoads must hard-stop soft-paused stream');
  // (c) syncOverview playing hysteresis: at overviewPosition===null and readyState===4, a temporary dip to 0.40s
  //     (< 1.8s recovery cushion, >= 0.12s floor) must NOT trigger holdOverview() / backward seek stutter!
  cams6.forEach(v => { v.paused = false; v.readyState = 4; v.currentTime = 14.0; v.buffered = {length: 1, start: () => 12.8, end: () => 17.0}; });
  cams6[5].buffered = {length: 1, start: () => 12.8, end: () => 14.40}; // 0.40s forward buffer left
  ctx.overviewPosition = null;
  assert.equal(ctx.syncOverview(cams6), true, 'readyState=4 with 0.40s buffered must keep playing smoothly without holdOverview');
  assert.equal(ctx.overviewPosition, null);
  // Only when forward buffer truly runs dry (< 0.12s) does holdOverview engage, requiring 1.8s cushion to resume!
  cams6[5].buffered = {length: 1, start: () => 12.8, end: () => 14.05}; // 0.05s left -> starved
  assert.equal(ctx.syncOverview(cams6), false, 'truly starved camera (<0.12s) must hold overview');
  assert.notEqual(ctx.overviewPosition, null);
  // While holding, 1.0s (< 1.8s cushion) is not enough to resume; 1.9s resumes cleanly!
  cams6[5].buffered = {length: 1, start: () => 12.8, end: () => 15.0};
  assert.equal(ctx.syncOverview(cams6), false, 'orig overview recovery waits for 1.8s cushion before resuming');
  cams6[5].buffered = {length: 1, start: () => 12.8, end: () => 16.0};
  assert.equal(ctx.syncOverview(cams6), true, 'orig overview resumes smoothly once 1.8s cushion is built');
  assert.equal(ctx.overviewPosition, null);
}

// 21. FFmpeg capability gating in Video Settings UI (vcRender/vcSetDisabled) + hls_err diagMark reporting
{
  const makeEl = id => ({
    id, disabled: false, hidden: false, textContent: '', innerHTML: '', title: '', className: '',
    attrs: {}, style: {},
    classes: new Set(),
    classList: {
      toggle(c, on) { if (on) this._s.add(c); else this._s.delete(c); },
      contains(c) { return this._s.has(c); },
      _s: null,
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
  });
  const els = {};
  for (const id of [
    'vc-mode-perf', 'vc-mode-bal', 'vc-mode-cool', 'vc-mode-sw',
    'vc-codec-h264', 'vc-codec-h265', 'vc-mode-badge', 'vc-mode-desc',
    'vc-codec-badge', 'vc-st-eff', 'vc-st-hw', 'vc-st-ffmpeg', 'vc-st-browser',
    'vc-refresh', 'vc-ff-upg', 'vc-ff-upload-btn', 'vc-msg',
  ]) {
    const e = makeEl(id);
    e.classList._s = e.classes;
    els[id] = e;
  }
  els['vc-ff-upg'].hidden = true;
  els['vc-ff-upload-btn'].hidden = true;
  const codecJs = fs.readFileSync(require('path').join(__dirname, '..', 'web', 'js', '70-notify-codec-adb.js'), 'utf8');
  const startIdx = codecJs.indexOf('let vcState = null;');
  const endIdx = codecJs.indexOf('/* ---------- USB ADB');
  let scheduledPolls = 0;
  const ctx = vm.createContext({
    document: { getElementById: id => els[id] || null },
    esc: s => String(s || ''),
    supportsHevcMse: () => true,
    toast: () => {},
    uiConfirm: async () => true,
    setTimeout: () => { scheduledPolls++; return scheduledPolls; },
    clearTimeout: () => {},
    fetch: async () => ({ json: async () => ({ state: 'running', msg: '正在从 ghfast.top 下载… 50%' }) }),
    console,
  });
  vm.runInContext(codecJs.slice(startIdx, endIdx), ctx);

  // Legacy FFmpeg 4.x with persisted profile='performance' -> locks perf & bal, highlights cool, shows FFmpeg upgrade buttons
  ctx.vcRender({
    ok: true, mode: 'hw', profile: 'performance', effective_profile: 'cool',
    hybrid_supported: false, profile_restricted: true, codec: 'h265',
    effective_mode: 'hw', hw_available: true, fallback_active: false,
    ffmpeg_present: true, ffmpeg_version: '4.4.4',
    ffmpeg_version_line: 'ffmpeg version 4.4.4 Copyright',
    ffmpeg_hls_segment_options: false,
  });
  assert.equal(els['vc-mode-perf'].disabled, true, 'perf button disabled on legacy FFmpeg');
  assert.equal(els['vc-mode-bal'].disabled, true, 'balanced button disabled on legacy FFmpeg');
  assert.equal(els['vc-mode-cool'].disabled, false, 'cool button remains enabled on legacy FFmpeg');
  assert.equal(els['vc-mode-sw'].disabled, false, 'sw button remains enabled on legacy FFmpeg');
  assert.equal(els['vc-mode-cool'].classes.has('on'), true, 'cool button highlighted as effective profile');
  assert.equal(els['vc-mode-perf'].classes.has('on'), false, 'perf button not highlighted when restricted');
  assert.equal(els['vc-ff-upg'].hidden, false, 'online FFmpeg upgrade button shown on legacy FFmpeg');
  assert.equal(els['vc-ff-upload-btn'].hidden, false, 'offline FFmpeg upload button shown on legacy FFmpeg');
  assert.ok(els['vc-st-ffmpeg'].textContent.includes('4.4.4'), 'FFmpeg status line shows version');
  assert.ok(els['vc-st-ffmpeg'].textContent.includes('不支持混合加速'), 'FFmpeg status line explains restriction');
  assert.ok(els['vc-mode-desc'].textContent.includes('温度最低'), 'mode desc explains automatic cool restriction');

  // Re-enabling after vcSetDisabled(false) MUST keep perf & bal locked, and restore upgrade buttons
  ctx.vcSetDisabled(true);
  assert.equal(els['vc-ff-upg'].disabled, true, 'upgrade button disabled while busy');
  assert.equal(els['vc-ff-upload-btn'].disabled, true, 'upload button disabled while busy');
  ctx.vcSetDisabled(false);
  assert.equal(els['vc-mode-perf'].disabled, true, 'perf stays locked after busy cycle');
  assert.equal(els['vc-mode-bal'].disabled, true, 'bal stays locked after busy cycle');
  assert.equal(els['vc-mode-cool'].disabled, false, 'cool unlocked after busy cycle');
  assert.equal(els['vc-ff-upg'].disabled, false, 'upgrade button re-enabled after busy cycle');
  assert.equal(els['vc-ff-upload-btn'].disabled, false, 'upload button re-enabled after busy cycle');

  // After upgrading FFmpeg to 7.0.2 -> perf & bal immediately unlock and upgrade buttons hide cleanly!
  ctx.vcRender({
    ok: true, mode: 'hw', profile: 'balanced', effective_profile: 'balanced',
    hybrid_supported: true, profile_restricted: false, codec: 'h265',
    effective_mode: 'hw', hw_available: true, fallback_active: false,
    ffmpeg_present: true, ffmpeg_version: '7.0.2-static',
    ffmpeg_version_line: 'ffmpeg version 7.0.2-static',
    ffmpeg_hls_segment_options: true,
  });
  assert.equal(els['vc-mode-perf'].disabled, false, 'perf unlocked on FFmpeg 7.0.2');
  assert.equal(els['vc-mode-bal'].disabled, false, 'bal unlocked on FFmpeg 7.0.2');
  assert.equal(els['vc-mode-bal'].classes.has('on'), true, 'bal highlighted when unlocked');
  assert.equal(els['vc-ff-upg'].hidden, true, 'online FFmpeg upgrade button hidden once FFmpeg 7.0.2 is ready');
  assert.equal(els['vc-ff-upload-btn'].hidden, true, 'offline FFmpeg upload button hidden once FFmpeg 7.0.2 is ready');
  assert.ok(els['vc-st-ffmpeg'].textContent.includes('7.0.2-static') && els['vc-st-ffmpeg'].textContent.includes('支持混合加速'));

  // Missing FFmpeg also reveals both upgrade buttons, and running upgrade state disables controls + resumes status text
  ctx.vcRender({
    ok: true, mode: 'hw', profile: 'balanced', effective_profile: 'cool',
    hybrid_supported: false, profile_restricted: true, codec: 'h265',
    effective_mode: 'hw', hw_available: true, fallback_active: false,
    ffmpeg_present: false, ffmpeg_version: '',
    ffmpeg_upgrade: { state: 'running', phase: 'download', msg: '正在从 ghfast.top 下载… 45%' },
  });
  assert.equal(els['vc-ff-upg'].hidden, false, 'upgrade button shown when FFmpeg is missing');
  assert.equal(els['vc-ff-upload-btn'].hidden, false, 'upload button shown when FFmpeg is missing');
  assert.equal(els['vc-ff-upg'].disabled, true, 'upgrade button disabled while upgrade is running');
  assert.equal(els['vc-refresh'].disabled, true, 'refresh disabled while upgrade is running');
  assert.ok(els['vc-msg'].textContent.includes('ghfast.top'), 'running upgrade status shown in fixed #vc-msg slot');

  // hls.on(ERROR) reports WARN on 409 HW->SW fallback and ERROR on fatal media/network errors
  const marks = [];
  const created = [];
  class FakeHlsDiag {
    constructor(cfg) { this.cfg = cfg; this.handlers = {}; created.push(this); }
    on(ev, cb) { this.handlers[ev] = cb; }
    loadSource() {}
    attachMedia() {}
    destroy() {}
    startLoad() {}
    recoverMediaError() {}
  }
  FakeHlsDiag.Events = { FRAG_BUFFERED: 'fb', ERROR: 'err' };
  FakeHlsDiag.ErrorTypes = { NETWORK_ERROR: 'net', MEDIA_ERROR: 'media' };
  const hlsCtx = vm.createContext({
    AbortController, URL, URLSearchParams, location: { origin: 'http://127.0.0.1' },
    window: { Hls: FakeHlsDiag, diagMark: (tag, detail, lvl) => marks.push({ tag, detail, lvl }) },
    Hls: FakeHlsDiag,
    usesHlsJs: () => true,
    previewMime: () => 'video/mp4',
    PREVIEW_START_SECONDS: 2, PREVIEW_HD_START_SECONDS: 2, PREVIEW_READ_AHEAD_SECONDS: 35, PREVIEW_HD_READ_AHEAD_SECONDS: 24,
    camSel: 'all', clipOffset: 0,
    updateBufferedTimeline: () => {},
    console,
  });
  vm.runInContext(fn('previewStream'), hlsCtx);
  const vDiag = { dataset: { cam: 'left_repeater' }, currentTime: 10 };
  const acDiag = new AbortController();
  hlsCtx.previewStream(vDiag, { url: '/media/a.mp4', duration: 60 }, 1, '360p', acDiag.signal, () => {}, 'h265');
  created[0].handlers.err('err', {
    fatal: false, type: 'net', details: 'fragLoadError',
    response: { code: 409 },
    networkDetails: { status: 409, getResponseHeader: h => (h === 'X-TSF-Fallback' ? 'sw' : '') },
  });
  created[1].handlers.err('err', { fatal: true, type: 'media', details: 'bufferStalledError' });
  assert.ok(marks.some(m => m.tag === 'hls_err' && m.lvl === 'WARN' && m.detail.includes('hw_fallback_sw') && m.detail.includes('left_repeater')));
  assert.ok(marks.some(m => m.tag === 'hls_err' && m.lvl === 'ERROR' && m.detail.includes('bufferStalledError')));
  acDiag.abort();
}

// 27. MSE/HLS readyState=2 startup waiting guard prevents infinite syncOverview -> play -> onwaiting -> holdOverview livelock
//     (real Tesla Chrome 148 trace: 10s buffered ahead at t=20.2 while back cam stayed rs=2, sb=1, paused).
{
  let holds = 0, now = 5000, pauses = 0, nudgedTo = null;
  const mkEl = tag => ({
    tagName: tag.toUpperCase(), className: '', dataset: {}, textContent: '', hidden: false, children: [],
    classList: {add() {}, remove() {}, contains: () => false},
    append(...a) { this.children.push(...a); },
    prepend(...a) { this.children.unshift(...a); },
    querySelector(sel) { return sel === '.cload' ? this.children.find(c => c.className === 'cload') : null; },
    addEventListener() {}, removeEventListener() {},
  });
  let mountedV = null;
  const ctx = vm.createContext({
    document: {createElement: mkEl, hidden: false},
    AbortController,
    clipRequest: new AbortController(),
    camSel: 'all', curQ: '720p', watchId: 'w_mse', renderId: 1, wantedPlay: true, baseRate: 1,
    overviewPosition: 20.2,
    PREVIEW_HD_RECOVERY_SECONDS: 0.55,
    camLabel: c => c, setCam() {},
    performance: {now: () => now},
    setTimeout: () => 1, clearTimeout() {},
    updateBufferedTimeline() {}, layoutPlayer() {}, syncStageBuffering() {},
    revealOverviewCurtain() {}, maybeRevealOverview() {}, resetPlaybackClock() {},
    holdOverview() { holds++; ctx.overviewPosition = 20.2; },
    bufferedPosition: (_v, t) => t,
    hlsBufferedLead: v => (v.buffered && v.buffered.length ? Math.max(0, v.buffered.end(0) - v.currentTime) : 0),
    hasPreviewLead: v => (v.buffered && v.buffered.length ? v.buffered.end(0) - v.currentTime >= 0.55 : false),
    previewReadyToPlay: v => v.readyState >= 2 && !v.seeking && !v.dataset.positioning && ctx.hasPreviewLead(v),
    setVideoTime(v, t) { nudgedTo = t; v.currentTime = t; },
    makeVideo() {
      const v = mkEl('video');
      v.readyState = 2; v.currentTime = 20.2; v.duration = 60; v.paused = true; v.ended = false; v.error = null;
      v.seeking = false; v.isConnected = true; v._hls = {};
      v.dataset = {cam: 'back', mse: '1', startBuffer: '1'};
      v.buffered = {length: 1, start: () => 20.0, end: () => 30.0};
      v.getAttribute = () => '';
      v.play = () => { v.paused = false; return Promise.resolve(); };
      v.pause = () => { v.paused = true; pauses++; };
      mountedV = v;
      return v;
    },
    console,
  });
  vm.runInContext([fn('clearPlayWatch'), fn('tryPlay'), fn('syncOverview'), fn('mountCell')].join('\n'), ctx);
  const cell = ctx.mountCell('back', {url: '/media/ev/b.mp4', duration: 60}, null, 20.2, 1, false, ctx.makeVideo());
  mountedV.parentElement = cell;
  delete mountedV.dataset.positioning;
  mountedV.dataset.mse = '1';
  mountedV.dataset.startBuffer = '1';
  const status = cell.children.find(c => c.className === 'cload');
  status.hidden = true;
  // syncOverview releases playback -> tryPlay arms _mseWakeUntil and calls play()
  assert.equal(ctx.syncOverview([mountedV]), true);
  assert.equal(mountedV.paused, false);
  assert.ok(mountedV._mseWakeUntil > now, 'tryPlay arms _mseWakeUntil for rs=2 MSE video with buffer ahead');
  holds = 0; pauses = 0;
  // Chromium immediately fires spec waiting at rs=2 despite 9.8s buffered -> MUST NOT hold or re-pause!
  mountedV.onwaiting();
  assert.equal(holds, 0, 'transient startup waiting with 9.8s buffered must not trigger holdOverview');
  assert.equal(pauses, 0, 'transient startup waiting must not re-pause video');
  assert.equal(mountedV.dataset.startBuffer, undefined, 'must not re-arm startBuffer during wake grace');
  // Real buffer underrun even during grace -> MUST hold and pause!
  mountedV.buffered = {length: 1, start: () => 20.0, end: () => 20.3};
  mountedV.onwaiting();
  assert.equal(holds, 1, 'real buffer underrun (<0.55s) must holdOverview');
  assert.equal(pauses, 1, 'real buffer underrun must pause MSE video');
  assert.equal(mountedV.dataset.startBuffer, '1');
  // After wake window expires and buffer is abundant again, syncOverview nudges currentTime +0.015s to unstick rs=2
  mountedV.buffered = {length: 1, start: () => 20.0, end: () => 30.0};
  now = mountedV._mseWakeUntil + 50;
  ctx.syncOverview([mountedV]);
  assert.ok(nudgedTo !== null && Math.abs(nudgedTo - 20.215) < 1e-4, 'expired wake window nudges stuck rs=2 MSE video +0.015s');
  // Playing event resets wake and nudge state cleanly
  mountedV.onplaying();
  assert.equal(mountedV._mseWakeUntil, 0);
  assert.equal(mountedV._mseNudgeAt, 0);
}
