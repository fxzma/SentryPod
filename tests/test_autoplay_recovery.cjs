// Verify iOS WeChat (MicroMessenger) autoplay unlock, hanging play() watchdog,
// parts-mode NotAllowedError .cload cleanup, AbortError recovery, and user-gesture playAll().
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'sentry-viewer.py'), 'utf8');

function fn(name) {
  let start = source.indexOf(`async function ${name}(`);
  if (start < 0) start = source.indexOf(`function ${name}(`);
  assert(start >= 0, `missing function ${name}`);
  const end = source.indexOf('\n}', start) + 2;
  assert(end > start + 2, `unterminated function ${name}`);
  return source.slice(start, end);
}

function makeFakeTimers() {
  let now = 1000;
  let nextId = 1;
  const timers = new Map();
  return {
    now: () => now,
    setTimeout(cb, ms = 0) {
      const id = nextId++;
      timers.set(id, {at: now + ms, cb});
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
    advance(ms) {
      const target = now + ms;
      while (true) {
        let earliestId = null;
        let earliest = null;
        for (const [id, entry] of timers.entries()) {
          if (entry.at <= target && (!earliest || entry.at < earliest.at)) {
            earliest = entry;
            earliestId = id;
          }
        }
        if (!earliest) break;
        timers.delete(earliestId);
        now = earliest.at;
        earliest.cb();
      }
      now = target;
    },
    pendingCount: () => timers.size,
  };
}

function makeVideo(opts = {}) {
  const cload = {
    hidden: opts.cloadHidden ?? false,
    textContent: '缓冲中…',
    classList: {
      _set: new Set(['buffering']),
      add(c) { this._set.add(c); },
      remove(c) { this._set.delete(c); },
    },
  };
  return {
    dataset: {
      ...(opts.mse ? {mse: '1'} : {}),
      ...(opts.startBuffer ? {startBuffer: '1'} : {}),
      ...(opts.outside ? {outside: '1'} : {}),
      ...(opts.loadFailed ? {loadFailed: '1'} : {}),
      ...(opts.positioning ? {positioning: '1'} : {}),
    },
    isConnected: opts.isConnected ?? true,
    paused: opts.paused ?? true,
    ended: opts.ended ?? false,
    seeking: opts.seeking ?? false,
    error: opts.error ?? null,
    readyState: opts.readyState ?? 4,
    networkState: opts.networkState ?? 1,
    currentTime: opts.currentTime ?? 10,
    duration: opts.duration ?? 60,
    _src: opts.src ?? 'blob:mock',
    _playCalls: 0,
    _loadCalls: 0,
    _cload: cload,
    parentElement: {querySelector: sel => sel === '.cload' ? cload : null},
    getAttribute(k) { return k === 'src' ? this._src : null; },
    removeAttribute(k) { if (k === 'src') this._src = null; },
    pause() { this.paused = true; },
    load() { this._loadCalls++; },
    play() {
      this._playCalls++;
      return opts.onPlay ? opts.onPlay(this) : Promise.resolve();
    },
  };
}

function makeHarness({ua = 'Mozilla/5.0 Edge/130', bridge = null, videos = [], camSel = 'front'} = {}) {
  const clock = makeFakeTimers();
  const maskClasses = new Set();
  const docListeners = new Map();
  const syncCalls = [];
  const startmask = {
    classList: {
      add: c => maskClasses.add(c),
      remove: c => maskClasses.delete(c),
      contains: c => maskClasses.has(c),
    },
  };
  const ctx = vm.createContext({
    navigator: {userAgent: ua},
    window: bridge ? {WeixinJSBridge: bridge} : {},
    document: {
      createElement(tag) {
        const attrs = {};
        return {
          tagName: tag.toUpperCase(),
          attributes: attrs,
          setAttribute(k, v) { attrs[k] = String(v); },
          getAttribute(k) { return attrs[k] ?? null; },
        };
      },
      addEventListener(type, cb) { docListeners.set(type, cb); },
    },
    performance: {now: clock.now},
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    camSel,
    curQ: '480p',
    curClips: [{length: 60}],
    clipOffset: 10,
    wantedPlay: true,
    atEnd: false,
    liveMode: false,
    followLatest: false,
    PREVIEW_HD_RECOVERY_SECONDS: 2,
    byId: id => id === 'startmask' ? startmask : null,
    activeVideos: () => ctx._videos,
    hasPreviewLead: v => !v._noLead,
    previewReadyToPlay: v => v.readyState >= 2 && !v.seeking && !v.dataset.positioning && !v._noLead,
    playbackOffset: () => ctx.clipOffset,
    dropPrefetch() {},
    updateDemand() {},
    updateControls() {},
    isImmersivePlayer: () => false,
    bumpFullscreenControls() {},
    syncOverview(vids) { syncCalls.push(vids.length); return true; },
    console,
    _videos: videos,
  });
  vm.runInContext([
    fn('makeVideo'),
    fn('releaseVideo'),
    fn('isWeChatBrowser'),
    fn('wechatKickPlay'),
    fn('clearPlayWatch'),
    fn('showAutoplayFallback'),
    fn('tryPlay'),
    fn('playAll'),
    fn('pauseAll'),
  ].join('\n'), ctx);
  return {ctx, clock, maskClasses, docListeners, syncCalls};
}

async function flush() {
  for (let i = 0; i < 8; i++) await Promise.resolve();
}

(async () => {
  // 1. makeVideo() sets explicit HTML attributes required by iOS WeChat WKWebView.
  {
    const {ctx} = makeHarness();
    const v = vm.runInContext('makeVideo()', ctx);
    assert.equal(v.muted, true);
    assert.equal(v.defaultMuted, true);
    assert.equal(v.playsInline, true);
    assert.equal(v.preload, 'auto');
    assert.equal(v.attributes.muted, '');
    assert.equal(v.attributes.playsinline, '');
    assert.equal(v.attributes['webkit-playsinline'], 'true');
    assert.equal(v.attributes['x5-playsinline'], 'true');
  }

  // 2. Parts mode + NotAllowedError (live Run 4 bug): must hide 缓冲中… when showing ▶ 轻触播放.
  {
    const v = makeVideo({
      mse: true,
      startBuffer: true,
      readyState: 4,
      onPlay: () => {
        const err = new Error('Not allowed');
        err.name = 'NotAllowedError';
        return Promise.reject(err);
      },
    });
    const {ctx, maskClasses, clock} = makeHarness({videos: [v]});
    ctx.tryPlay(v);
    await flush();
    assert.equal(ctx.wantedPlay, false, 'NotAllowedError must pause playback');
    assert.equal(maskClasses.has('show'), true, 'NotAllowedError must display startmask');
    assert.equal(v._cload.hidden, true, 'parts-mode NotAllowedError must NOT leave 缓冲中… stuck visible');
    assert.equal(clock.pendingCount(), 0, 'no dangling watchdog timers after fallback');
  }

  // 3. Hanging play() promise in iOS WeChat: auto-wakes via WeixinJSBridge.invoke('getNetworkType'),
  //    and plays with ZERO taps once unlocked!
  {
    const bridgeCalls = [];
    const bridge = {
      invoke(name, _args, cb) {
        bridgeCalls.push(name);
        cb();
      },
    };
    const v = makeVideo({
      mse: true,
      startBuffer: true,
      readyState: 4,
      onPlay: vid => {
        if (vid._playCalls === 1) return new Promise(() => {}); // Hang indefinitely on initial gestureless call
        vid.paused = false;
        return Promise.resolve();
      },
    });
    const {ctx, clock, maskClasses} = makeHarness({
      ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 MicroMessenger/8.0.54',
      bridge,
      videos: [v],
    });
    ctx.tryPlay(v);
    assert.equal(v._playCalls, 1);
    clock.advance(1200);
    await flush();
    assert.deepEqual(bridgeCalls, ['getNetworkType'], 'WeChat hanging play() must invoke WeixinJSBridge unlock');
    assert.equal(v._playCalls, 2, 'bridge unlock must retry play()');
    assert.equal(v.paused, false, 'video must play cleanly after bridge unlock');
    assert.equal(v._cload.hidden, true, '缓冲中… must hide once bridge-unlocked play succeeds');
    assert.equal(maskClasses.has('show'), false, 'startmask must stay hidden when bridge unlock succeeds');
  }

  // 4. Hanging play() promise when WeChat strictly blocks even after WeixinJSBridge:
  //    must transition cleanly to ▶ 轻触播放 with 缓冲中… hidden (never stuck forever).
  {
    const bridge = {invoke: (_name, _args, cb) => cb()};
    const v = makeVideo({
      mse: true,
      startBuffer: true,
      readyState: 4,
      onPlay: () => new Promise(() => {}), // Always hangs (e.g. iOS Low Power Mode)
    });
    const {ctx, clock, maskClasses} = makeHarness({
      ua: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_2 like Mac OS X) MicroMessenger/8.0.54',
      bridge,
      videos: [v],
    });
    ctx.tryPlay(v);
    clock.advance(1200); // First hang -> WeixinJSBridge retry
    assert.equal(v._playCalls, 2);
    assert.equal(maskClasses.has('show'), false);
    clock.advance(1200); // Second hang -> clean fallback
    assert.equal(ctx.wantedPlay, false);
    assert.equal(maskClasses.has('show'), true, 'persistent hanging play() must reveal ▶ 轻触播放');
    assert.equal(v._cload.hidden, true, '缓冲中… must be hidden when ▶ 轻触播放 is displayed');
  }

  // 5. Slow 4G active loading (readyState < 2, networkState === 2 NETWORK_LOADING):
  //    must NOT false-trigger startmask while downloading bytes!
  {
    const v = makeVideo({
      readyState: 1,
      networkState: 2,
      onPlay: () => new Promise(() => {}),
    });
    const {ctx, clock, maskClasses} = makeHarness({videos: [v]});
    ctx.tryPlay(v);
    clock.advance(4000);
    assert.equal(ctx.wantedPlay, true, 'Slow 4G active download must keep wantedPlay=true');
    assert.equal(maskClasses.has('show'), false, 'Slow 4G active download must not false-trigger startmask');
    // Once browser drops to NETWORK_IDLE (1) without frames, fallback triggers cleanly.
    v.networkState = 1;
    clock.advance(2000);
    assert.equal(maskClasses.has('show'), true, 'suspended idle preload must fall back to startmask');
    assert.equal(v._cload.hidden, true);
  }

  // 6. Transient AbortError on MSE parts mode must restore startBuffer='1' so tick() retries instead of deadlocking.
  {
    const v = makeVideo({
      mse: true,
      startBuffer: true,
      readyState: 4,
      onPlay: () => {
        const err = new Error('The play() request was interrupted');
        err.name = 'AbortError';
        return Promise.reject(err);
      },
    });
    const {ctx, maskClasses} = makeHarness({videos: [v]});
    ctx.tryPlay(v);
    await flush();
    assert.equal(v.dataset.startBuffer, '1', 'MSE AbortError must restore startBuffer for next tick retry');
    assert.equal(ctx.wantedPlay, true);
    assert.equal(maskClasses.has('show'), false);
  }

  // 7. MSE readyState=1 with sufficient preview lead (WebKit decoder waiting for play()):
  //    stays buffering under 1.2s, then breaks deadlock by calling play() at >= 1.2s.
  {
    const v = makeVideo({
      mse: true,
      startBuffer: true,
      readyState: 1,
      onPlay: vid => { vid.paused = false; vid.readyState = 3; return Promise.resolve(); },
    });
    const {ctx, clock} = makeHarness({videos: [v]});
    ctx.tryPlay(v);
    assert.equal(v._playCalls, 0, 'under 1.2s keeps waiting for decoder');
    clock.advance(800);
    ctx.tryPlay(v);
    assert.equal(v._playCalls, 0);
    clock.advance(450);
    ctx.tryPlay(v);
    await flush();
    assert.equal(v._playCalls, 1, 'after 1.2s with preview lead ready, breaks readyState=1 stall');
    assert.equal(v.paused, false);
    assert.equal(v._cload.hidden, true);
  }

  // 8. playAll() preserves synchronous user gesture for single-view AND 4-view, and releaseVideo() clears timers.
  {
    const vSingle = makeVideo({
      readyState: 0,
      onPlay: vid => { vid.paused = false; return Promise.resolve(); },
    });
    vSingle.dataset.wxRetried = '1';
    const single = makeHarness({videos: [vSingle], camSel: 'front'});
    single.ctx.wantedPlay = false;
    single.maskClasses.add('show');
    single.ctx.playAll();
    assert.equal(single.maskClasses.has('show'), false);
    assert.equal(vSingle.dataset.wxRetried, undefined, 'manual playAll resets wxRetried');
    assert.equal(vSingle._loadCalls, 1, 'playAll wakes suspended readyState=0 non-MSE video');
    assert.equal(vSingle._playCalls, 1, 'playAll calls play() synchronously inside user gesture');
    assert.equal(vSingle._cload.hidden, false, 'readyState < 2 restores 缓冲中… while loading');

    const overview = makeHarness({videos: [makeVideo(), makeVideo()], camSel: 'all'});
    overview.ctx.wantedPlay = false;
    overview.ctx.playAll();
    assert.deepEqual(overview.syncCalls, [2], '4-view playAll must invoke syncOverview synchronously inside tap');

    const vHang = makeVideo({onPlay: () => new Promise(() => {})});
    const rel = makeHarness({videos: [vHang]});
    rel.ctx.tryPlay(vHang);
    assert.equal(rel.clock.pendingCount(), 1);
    rel.ctx.releaseVideo(vHang);
    assert.equal(rel.clock.pendingCount(), 0, 'releaseVideo must clear pending play watchdog timer');
    assert.equal(vHang.dataset.playPending, undefined);
  }

  console.log('PASS: WeChat autoplay unlock, hanging play() watchdog, parts-mode NotAllowedError cleanup, AbortError recovery, and gesture playAll');
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});
