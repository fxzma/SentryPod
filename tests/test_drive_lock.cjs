// Verify Tesla non-P gear browser video render lockout detection:
// pauses playback immediately, stops timeline progress, shows "请挂入P档后观看",
// hides buffering/HUD overlays cleanly, and never false-triggers in P gear or on non-Tesla platforms.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const appJs = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
const indexHtml = fs.readFileSync(path.join(__dirname, '..', 'static', 'index.html'), 'utf8');
const appCss = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.css'), 'utf8');

function fn(name) {
  let start = appJs.indexOf(`async function ${name}(`);
  if (start < 0) start = appJs.indexOf(`function ${name}(`);
  assert(start >= 0, `missing function ${name}`);
  const end = appJs.indexOf('\n}', start) + 2;
  assert(end > start + 2, `unterminated function ${name}`);
  return appJs.slice(start, end);
}

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add(...cs) { cs.forEach(c => set.add(c)); },
    remove(...cs) { cs.forEach(c => set.delete(c)); },
    contains(c) { return set.has(c); },
    toggle(c, force) {
      const on = force === undefined ? !set.has(c) : !!force;
      if (on) set.add(c); else set.delete(c);
      return on;
    },
  };
}

function makeVideo(opts = {}) {
  const cload = {
    hidden: opts.cloadHidden ?? false,
    classList: makeClassList(['buffering']),
  };
  let tot = opts.tot ?? 0;
  let drp = opts.drp ?? 0;
  return {
    dataset: {...(opts.dataset || {})},
    paused: opts.paused ?? false,
    ended: opts.ended ?? false,
    seeking: opts.seeking ?? false,
    error: opts.error ?? null,
    readyState: opts.readyState ?? 4,
    currentTime: opts.currentTime ?? 0,
    duration: opts.duration ?? 60,
    playbackRate: 1,
    _cload: cload,
    parentElement: {querySelector: sel => sel === '.cload' ? cload : null},
    setQuality(t, d) { tot = t; drp = d; },
    getVideoPlaybackQuality() { return {totalVideoFrames: tot, droppedVideoFrames: drp}; },
    pause() { this.paused = true; },
  };
}

function makeHarness({
  ua = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
  platform = 'Linux x86_64',
  videos = [],
  hidden = false,
} = {}) {
  const startmask = {classList: makeClassList()};
  const parkmask = {classList: makeClassList()};
  const vgrid = {classList: makeClassList(), querySelectorAll: () => []};
  const vwrap = {classList: makeClassList()};
  const vloadPill = {hidden: false};
  const pauseCalls = [];
  const revealCalls = [];
  const updateCalls = [];
  const diagLogs = [];
  let now = 10000;

  const ctx = vm.createContext({
    navigator: {userAgent: ua, platform},
    document: {hidden},
    window: {__sentryDiag: {log: (...args) => diagLogs.push(args)}},
    performance: {now: () => now},
    wantedPlay: true,
    atEnd: false,
    curClips: [{length: 60, start: 0}],
    curClipIx: 0,
    clipOffset: 0,
    overviewPosition: null,
    camSel: 'all',
    clockVideo: null,
    baseRate: 1,
    lastTick: 9900,
    videoTimes: new WeakMap(),
    currentClip: () => ({length: 60, start: 0}),
    activeVideos: () => videos,
    byId(id) {
      if (id === 'startmask') return startmask;
      if (id === 'parkmask') return parkmask;
      if (id === 'vgrid') return vgrid;
      if (id === 'vwrap') return vwrap;
      if (id === 'vload-pill') return vloadPill;
      return null;
    },
    revealOverviewCurtain() { revealCalls.push(now); },
    pauseAll(keepFollow = false) {
      pauseCalls.push(keepFollow);
      ctx.wantedPlay = false;
      videos.forEach(v => v.pause());
    },
    cameraBar() {},
    syncStageBuffering() {},
    updateControls() { updateCalls.push(ctx.clipOffset); },
    updateHud() {},
    prepareNext() {},
    syncOverview: () => true,
  });

  vm.runInContext([
    fn('isTeslaRenderLockPlatform'),
    fn('resetVideoRenderGuard'),
    fn('clearDriveVideoLock'),
    fn('showDriveVideoLock'),
    fn('checkDriveVideoLock'),
    fn('tick'),
  ].join('\n\n'), ctx);

  return {
    ctx,
    startmask,
    parkmask,
    pauseCalls,
    revealCalls,
    updateCalls,
    diagLogs,
    step(ms) { now += ms; },
  };
}

// 0. Static HTML & CSS contract check
assert(indexHtml.includes('id="parkmask"') && indexHtml.includes('请挂入P档后观看'),
  'index.html must include #parkmask with exact prompt text "请挂入P档后观看"');
assert(appCss.includes('.parkmask.show') && appCss.includes('.parkmask-pill'),
  'app.css must style .parkmask and .parkmask-pill');
assert(appCss.includes('.parkmask.show) #tpanel'),
  'app.css must hide #tpanel while .parkmask.show is active');

// 1. Tesla Chrome 148 in D gear (orig 36fps: ~10 initial frames queued, then 100% dropped with +-1 jitter)
{
  const v = makeVideo({currentTime: 0, tot: 0, drp: 0});
  const h = makeHarness({videos: [v]});
  // Seed previous videoTimes
  v.currentTime = 0.05;
  v.setQuality(4, 0);
  h.ctx.tick();
  // First 0.3s: 10 frames enter queue (ren climbs to 10)
  for (let i = 1; i <= 3; i++) {
    h.step(100);
    v.currentTime = 0.05 + i * 0.1;
    v.setQuality(4 + i * 2, 0);
    h.ctx.tick();
  }
  assert.equal(h.parkmask.classList.contains('show'), false, 'must not trigger during initial 0.3s');
  // Next 1.3s: total climbs at 36fps, dropped matches with +-1 jitter (ren oscillates 9..10)
  for (let i = 1; i <= 13; i++) {
    h.step(100);
    if (!v.paused) v.currentTime += 0.1;
    const tot = 10 + Math.round(i * 3.6);
    const drp = tot - (i % 2 === 0 ? 10 : 9);
    v.setQuality(tot, drp);
    h.ctx.tick();
  }
  assert.equal(h.parkmask.classList.contains('show'), true, 'must show parkmask in D gear');
  assert.deepEqual(h.pauseCalls, [false], 'must call pauseAll(false) so live follow also stops');
  assert.equal(h.ctx.wantedPlay, false, 'wantedPlay must become false');
  assert.equal(v.paused, true, 'video must be paused');
  assert.equal(v._cload.hidden, true, 'buffering label must hide');
  assert.equal(h.diagLogs.length, 1, 'must log park_lock diagnostic event');

  // Verify timeline progress bar is completely frozen on subsequent ticks
  const frozenOffset = h.ctx.clipOffset;
  for (let i = 0; i < 10; i++) {
    h.step(100);
    h.ctx.tick();
  }
  assert.equal(h.ctx.clipOffset, frozenOffset, 'clipOffset must NOT advance after park lock');
}

// 2. Tesla Chrome 148 in D gear on 360p/720p (24fps MSE)
{
  const v1 = makeVideo({currentTime: 20.0, tot: 10, drp: 0, dataset: {mse: '1'}});
  const v2 = makeVideo({currentTime: 20.0, tot: 10, drp: 0, dataset: {mse: '1'}});
  const h = makeHarness({videos: [v1, v2]});
  h.ctx.clipOffset = 20.0;
  for (let i = 1; i <= 15; i++) {
    h.step(100);
    if (!v1.paused) {
      v1.currentTime += 0.1;
      v2.currentTime += 0.1;
    }
    const tot = 10 + Math.round(i * 2.4);
    v1.setQuality(tot, tot - 10);
    v2.setQuality(tot, tot - 10);
    h.ctx.tick();
  }
  assert.equal(h.parkmask.classList.contains('show'), true, 'must trigger on 24fps MSE preview in D gear');
  assert.equal(h.ctx.wantedPlay, false);
}

// 3. Tesla Chrome 148 in P gear (smooth 24fps with occasional 10% dropped frames) -> NEVER triggers
{
  const v = makeVideo({currentTime: 37.0, tot: 30, drp: 5});
  const h = makeHarness({videos: [v]});
  h.ctx.clipOffset = 37.0;
  for (let i = 1; i <= 40; i++) {
    h.step(100);
    v.currentTime += 0.1;
    const tot = 30 + Math.round(i * 2.4);
    const drp = 5 + Math.floor(i / 5); // ~8% dropped, ~92% rendered
    v.setQuality(tot, drp);
    h.ctx.tick();
  }
  assert.equal(h.parkmask.classList.contains('show'), false, 'must NOT trigger in P gear');
  assert.equal(h.ctx.wantedPlay, true);
  assert.equal(h.pauseCalls.length, 0);
}

// 4. Brief 0.6s frame-drop hiccup followed by recovery -> NEVER triggers
{
  const v = makeVideo({currentTime: 5.0, tot: 50, drp: 0});
  const h = makeHarness({videos: [v]});
  h.ctx.clipOffset = 5.0;
  for (let i = 1; i <= 6; i++) {
    h.step(100);
    v.currentTime += 0.1;
    v.setQuality(50 + i * 4, i * 4); // 100% dropped for 600ms
    h.ctx.tick();
  }
  assert.equal(h.parkmask.classList.contains('show'), false);
  // Recovers and renders 10 frames
  for (let i = 1; i <= 10; i++) {
    h.step(100);
    v.currentTime += 0.1;
    v.setQuality(74 + i * 4, 24);
    h.ctx.tick();
  }
  assert.equal(h.parkmask.classList.contains('show'), false, 'brief hiccup must not false-trigger');
}

// 5. Non-Tesla platforms (Windows, macOS, iOS, Android) -> NEVER triggers
for (const [ua, platform] of [
  ['Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/148.0.0.0', 'Win32'],
  ['Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/148.0.0.0', 'MacIntel'],
  ['Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari/604.1', 'iPhone'],
  ['Mozilla/5.0 (Linux; Android 15; Pixel 9) Chrome/148.0.0.0', 'Linux armv8l'],
]) {
  const v = makeVideo({currentTime: 0, tot: 0, drp: 0});
  const h = makeHarness({ua, platform, videos: [v]});
  for (let i = 1; i <= 20; i++) {
    h.step(100);
    v.currentTime += 0.1;
    v.setQuality(i * 4, i * 4);
    h.ctx.tick();
  }
  assert.equal(h.parkmask.classList.contains('show'), false, `must not trigger on ${platform}`);
  assert.equal(h.pauseCalls.length, 0);
}

// 6. Forward seek jump resets guard cleanly and does not immediately false-trigger
{
  const v = makeVideo({currentTime: 5.0, tot: 20, drp: 10});
  const h = makeHarness({videos: [v]});
  h.ctx.clipOffset = 5.0;
  h.step(100);
  v.currentTime = 5.1;
  v.setQuality(24, 14);
  h.ctx.tick();
  // User jumps forward 25s
  h.step(100);
  v.currentTime = 30.0;
  v.setQuality(48, 38);
  h.ctx.tick();
  assert.equal(h.parkmask.classList.contains('show'), false, 'forward seek jump must reset guard');
}

// 7. clearDriveVideoLock hides parkmask and clears _renderGuard for clean resume in P gear
{
  const v = makeVideo({currentTime: 10.0, tot: 100, drp: 90});
  const h = makeHarness({videos: [v]});
  h.ctx.showDriveVideoLock();
  assert.equal(h.parkmask.classList.contains('show'), true);
  h.ctx.clearDriveVideoLock();
  assert.equal(h.parkmask.classList.contains('show'), false);
  assert.equal(v._renderGuard, null);
}

console.log('test_drive_lock: ALL PASSED (7/7)');
