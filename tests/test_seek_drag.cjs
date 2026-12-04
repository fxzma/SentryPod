const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
const cssSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.css'), 'utf8');

function extractFunction(name) {
  const start = source.indexOf(`function ${name}(`);
  assert.notEqual(start, -1, `missing function ${name}`);
  let depth = 0, inBody = false;
  for (let i = start; i < source.length; i++) {
    const ch = source[i];
    if (ch === '{') { depth++; inBody = true; }
    else if (ch === '}') {
      depth--;
      if (inBody && depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error(`unterminated function ${name}`);
}

function extractSeekWiring() {
  const start = source.indexOf("const seekEl = byId('seek');");
  const end = source.indexOf('let fsIdleTimer = null;', start);
  assert.notEqual(start, -1, 'missing seekEl wiring start');
  assert.notEqual(end, -1, 'missing seekEl wiring end');
  return source.slice(start, end);
}

// 1. CSS regression assertions for iOS touch scrubbing & fullscreen safe areas
assert.match(cssSource, /\.timeline\s*\{[^}]*touch-action:none;/, '.timeline must set touch-action:none');
assert.match(cssSource, /#seek\s*\{[^}]*touch-action:none;/, '#seek must set touch-action:none');
assert.match(
  cssSource,
  /\.player\.expanded \.transport\s*\{[^}]*position:absolute;[^}]*env\(safe-area-inset-right\)[^}]*env\(safe-area-inset-bottom\)[^}]*env\(safe-area-inset-left\)/,
  'fullscreen .transport must use position:absolute with safe-area insets'
);
assert.match(
  cssSource,
  /@media \(pointer:coarse\)\s*\{[^}]*\.timeline\s*\{\s*height:44px;\s*\}[^}]*#seek\s*\{\s*height:44px;\s*\}/,
  'coarse pointer devices must enlarge timeline hit area to 44px'
);
assert.match(
  cssSource,
  /\.player\.expanded \.playtools\s*\{\s*grid-template-columns:minmax\(0,1fr\) auto auto;/,
  'landscape fullscreen playtools must stay single-row'
);

// 2. Interactive touch & pointer scrubbing tests in fullscreen mode
function makeSeekHarness() {
  const winListeners = new Map();
  const seekListeners = new Map();
  const seekClasses = new Set();
  const trackStyle = {};
  const seekEl = {
    disabled: false,
    max: '100',
    value: '10',
    attrs: {},
    captured: new Set(),
    classList: {
      add: c => seekClasses.add(c),
      remove: c => seekClasses.delete(c),
      contains: c => seekClasses.has(c),
    },
    setAttribute(k, v) { this.attrs[k] = v; },
    removeAttribute(k) { delete this.attrs[k]; },
    getBoundingClientRect: () => ({ left: 20, right: 320, width: 300 }),
    setPointerCapture(id) { this.captured.add(id); },
    hasPointerCapture(id) { return this.captured.has(id); },
    releasePointerCapture(id) { this.captured.delete(id); },
    addEventListener(type, fn, opts) {
      if (!seekListeners.has(type)) seekListeners.set(type, []);
      seekListeners.get(type).push({ fn, opts });
    },
    dispatch(type, ev) {
      for (const h of seekListeners.get(type) || []) h.fn.call(seekEl, ev);
    },
  };
  const trackBands = {
    style: { setProperty: (k, v) => { trackStyle[k] = v; } },
    getBoundingClientRect: () => ({ left: 28, right: 328, width: 300 }),
  };
  const ptime = { textContent: '' };
  const seeks = [];
  let prefetchesDropped = 0;
  let fsBumps = 0;
  let liveTicks = 0;

  const ctx = vm.createContext({
    curClips: [{ start: 1000, length: 100 }],
    editingSeek: false,
    seekPointerStart: null,
    liveMode: false,
    liveDirty: false,
    isImmersivePlayer: () => true,
    bumpFullscreenControls: () => { fsBumps++; },
    dropPrefetch: () => { prefetchesDropped++; },
    recordingTime: t => t,
    wallLabel: t => 'T=' + t.toFixed(1),
    timelineGapAt: () => null,
    toast: () => {},
    seekWall: t => { seeks.push(t); },
    liveTick: () => { liveTicks++; },
    byId: id => ({ seek: seekEl, 'track-bands': trackBands, ptime }[id]),
    window: {
      addEventListener(type, fn, opts) {
        if (!winListeners.has(type)) winListeners.set(type, []);
        winListeners.get(type).push({ fn, opts });
      },
      dispatch(type, ev) {
        for (const h of winListeners.get(type) || []) h.fn(ev);
      },
    },
    setTimeout: fn => { fn(); return 1; },
  });
  vm.runInContext(extractSeekWiring(), ctx);
  return {
    ctx, seekEl, seekClasses, trackStyle, ptime, seeks, seekListeners, winListeners,
    get prefetchesDropped() { return prefetchesDropped; },
    get fsBumps() { return fsBumps; },
  };
}

{
  const h = makeSeekHarness();
  // Touch handlers MUST be non-passive so iOS Safari preventDefault() works
  const tsHandler = h.seekListeners.get('touchstart')[0];
  const tmHandler = h.winListeners.get('touchmove')[0];
  assert.equal(tsHandler.opts?.passive, false, 'touchstart must be passive:false');
  assert.equal(tmHandler.opts?.passive, false, 'touchmove must be passive:false');

  // Touch down at 25% of track (left=28, width=300 => clientX=103)
  let tsPrevented = false;
  h.seekEl.dispatch('touchstart', {
    changedTouches: [{ identifier: 7, clientX: 103 }],
    touches: [{ identifier: 7, clientX: 103 }],
    preventDefault() { tsPrevented = true; },
  });
  assert.equal(tsPrevented, true, 'touchstart must preventDefault to stop iOS scroll/range hijack');
  assert.equal(h.ctx.editingSeek, true, 'editingSeek must be true during touch drag');
  assert.equal(h.seekClasses.has('dragging'), true);
  assert.equal(Number(h.seekEl.value), 25);
  assert.equal(h.trackStyle['--played'], '25%');
  assert.equal(h.ptime.textContent, 'T=1025.0');

  // WebKit fires pointercancel(pointerType='touch') mid-drag: MUST NOT cancel touch scrub!
  h.ctx.window.dispatch('pointercancel', { pointerType: 'touch', pointerId: 1 });
  assert.equal(h.ctx.editingSeek, true, 'synthetic touch pointercancel must not abort active touch drag');
  assert.equal(h.seeks.length, 0);

  // Drag to 80% of track (28 + 240 = 268)
  let tmPrevented = false;
  h.ctx.window.dispatch('touchmove', {
    changedTouches: [{ identifier: 7, clientX: 268 }],
    touches: [{ identifier: 7, clientX: 268 }],
    preventDefault() { tmPrevented = true; },
  });
  assert.equal(tmPrevented, true, 'touchmove must preventDefault');
  assert.equal(Number(h.seekEl.value), 80);
  assert.equal(h.trackStyle['--played'], '80%');
  assert.equal(h.ptime.textContent, 'T=1080.0');

  // Release finger: commits seekWall(1080) and resets state
  h.ctx.window.dispatch('touchend', {
    changedTouches: [{ identifier: 7, clientX: 268 }],
    touches: [],
  });
  assert.equal(h.ctx.editingSeek, false);
  assert.equal(h.seekClasses.has('dragging'), false);
  assert.deepEqual(h.seeks, [1080]);

  // Even if iOS ends a drag with touchcancel near screen edge, last dragged value MUST commit
  h.seekEl.dispatch('touchstart', {
    changedTouches: [{ identifier: 9, clientX: 178 }], // 50%
    touches: [{ identifier: 9, clientX: 178 }],
    preventDefault() {},
  });
  h.ctx.window.dispatch('touchmove', {
    changedTouches: [{ identifier: 9, clientX: 298 }], // 90%
    touches: [{ identifier: 9, clientX: 298 }],
    preventDefault() {},
  });
  h.ctx.window.dispatch('touchcancel', {
    changedTouches: [{ identifier: 9, clientX: 298 }],
    touches: [],
  });
  assert.deepEqual(h.seeks, [1080, 1090], 'touchcancel must commit dragged value instead of snapping back');

  // Desktop mouse pointer drag + pointer capture works cleanly
  h.seekEl.onpointerdown({ pointerType: 'mouse', pointerId: 42, clientX: 88 }); // 20%
  assert.equal(h.seekEl.captured.has(42), true);
  assert.equal(Number(h.seekEl.value), 20);
  h.seekEl.onpointermove({ pointerType: 'mouse', pointerId: 42, clientX: 208 }); // 60%
  assert.equal(Number(h.seekEl.value), 60);
  h.seekEl.onpointerup({ pointerType: 'mouse', pointerId: 42, clientX: 208 });
  assert.equal(h.seekEl.captured.has(42), false);
  assert.deepEqual(h.seeks, [1080, 1090, 1060]);

  // Keyboard / accessibility onchange still works independently
  h.seekEl.value = '35';
  h.seekEl.onchange();
  assert.deepEqual(h.seeks, [1080, 1090, 1060, 1035]);
}

// 3. iPhone single-cam native fullscreen (webkitEnterFullscreen) + ManagedMediaSource seeking test
(async () => {
  const requestedParts = [];
  const videoListeners = {};
  const ranges = [[0, 10]];
  const buffered = {
    get length() { return ranges.length; },
    start: i => ranges[i][0],
    end: i => ranges[i][1],
  };
  const bufferListeners = [];
  const buffer = {
    updating: false,
    buffered,
    timestampOffset: 0,
    appendBuffer() {
      ranges.push([this.timestampOffset, this.timestampOffset + 1]);
      const cbs = bufferListeners.splice(0);
      cbs.forEach(fn => fn());
    },
    addEventListener(type, fn) { if (type === 'updateend') bufferListeners.push(fn); },
  };
  let sourceOpenCb = null;
  class FakeManagedMediaSource {
    constructor() { this.readyState = 'open'; this.streaming = true; this.duration = 0; }
    addEventListener(type, fn) { if (type === 'sourceopen') sourceOpenCb = fn; }
    addSourceBuffer() { return buffer; }
    endOfStream() { this.readyState = 'ended'; }
  }
  const video = {
    dataset: { seekTarget: '0' },
    currentTime: 2,
    seeking: false,
    disableRemotePlayback: false,
    buffered,
    setAttribute() {},
    addEventListener(type, fn) {
      if (!videoListeners[type]) videoListeners[type] = [];
      videoListeners[type].push(fn);
    },
  };
  let now = 1000;
  const ctx = vm.createContext({
    window: { ManagedMediaSource: FakeManagedMediaSource },
    URL: { createObjectURL: () => 'blob:ios', revokeObjectURL: () => {} },
    URLSearchParams,
    AbortController,
    performance: { now: () => now },
    setInterval: () => 1,
    clearInterval: () => {},
    setTimeout: () => 1,
    clearTimeout: () => {},
    PREVIEW_START_SECONDS: 2,
    PREVIEW_HD_START_SECONDS: 4,
    PREVIEW_HD_READ_AHEAD_SECONDS: 12,
    watchId: 'w1',
    previewMime: () => 'video/mp4; codecs="avc1.42E01E"',
    supportsPreviewMse: () => true,
    editingSeek: false,
    wantedPlay: false,
    baseRate: 1,
    camSel: 'front',
    overviewPosition: null,
    clipOffset: 2,
    bufferedPosition: (_v, t) => t,
    hasPreviewLead: () => true,
    updateBufferedTimeline: () => {},
    fetch: async url => {
      const m = /part=(\d+)/.exec(url);
      if (m) requestedParts.push(Number(m[1]));
      return { ok: true, status: 200, arrayBuffer: async () => new ArrayBuffer(8) };
    },
  });
  vm.runInContext(extractFunction('previewStream'), ctx);
  const ctrl = new AbortController();
  ctx.previewStream(video, { url: '/v/front.mp4', duration: 60 }, 1, '480p', ctrl.signal, () => {
    throw new Error('previewStream failed unexpectedly');
  });
  sourceOpenCb();
  await new Promise(r => setImmediate(r));
  assert.deepEqual(requestedParts, [], 'paused at buffered 2s needs no fetch');

  // Simulate iOS native fullscreen scrubber dragging from 2s to unbuffered 42.5s
  // (video.dataset.seekTarget is still stale '0' and video.dataset.appSeek is undefined!)
  video.seeking = true;
  video.currentTime = 42.5;
  for (const fn of videoListeners.seeking || []) fn();
  await new Promise(r => setImmediate(r));
  assert.equal(video.dataset.seekTarget, '42.5', 'native seeking must sync seekTarget to video.currentTime');
  assert.ok(requestedParts.includes(42), `native fullscreen seek must fetch part 42, got ${requestedParts}`);
  assert.equal(video.currentTime, 42.5, 'updateend must NOT snap native fullscreen currentTime back to stale 0');

  ctrl.abort();
  console.log('PASS: iPhone fullscreen touch scrubber, touchcancel commit, pointer capture, and native ManagedMediaSource seek sync');
})().catch(err => {
  console.error(err);
  process.exit(1);
});
