const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');

function fn(name) {
  let start = source.indexOf(`async function ${name}(`);
  if (start < 0) start = source.indexOf(`function ${name}(`);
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

function makeHarness(overrides = {}) {
  const shown = [];
  const liveTickCalls = [];
  let waitPollStarts = 0, waitPollStops = 0;
  const maskClasses = new Set();
  const startmask = {
    classList: {
      add: c => maskClasses.add(c),
      remove: c => maskClasses.delete(c),
      contains: c => maskClasses.has(c),
    },
  };
  const ctx = vm.createContext({
    curClips: [
      { key: '2026-11-28_08-15-00', start: 0, sourceStart: 0, length: 60, event: { name: 'c0', meta: {} }, vids: [{ cam: 'front', url: '/0.mp4', duration: 60 }] },
      { key: '2026-11-28_08-16-00', start: 60, sourceStart: 60, length: 60, event: { name: 'c1', meta: {} }, vids: [{ cam: 'front', url: '/1.mp4', duration: 60 }] },
      { key: '2026-11-28_08-17-00', start: 120, sourceStart: 120, length: 60, event: { name: 'c2', meta: {} }, vids: [{ cam: 'front', url: '/2.mp4', duration: 60 }] },
    ],
    curClipIx: 2,
    camSel: 'front',
    curQ: '480p',
    liveMode: true,
    followLatest: true,
    wantedPlay: true,
    atEnd: false,
    editingSeek: false,
    clipOffset: 60,
    lastTick: 0,
    baseRate: 1,
    performance: { now: () => 1000 },
    byId: id => id === 'startmask' ? startmask : { style: {}, classList: { toggle() {}, add() {}, remove() {} } },
    currentClip: () => ctx.curClips[ctx.curClipIx],
    activeVideos: () => ctx._videos || [],
    playbackOffset: () => ctx.clipOffset,
    clearPlayWatch() {},
    dropPrefetch() {},
    updateDemand() {},
    updateControls() {},
    isImmersivePlayer: () => false,
    bumpFullscreenControls() {},
    syncOverview: () => true,
    tryPlay() {},
    scheduleLiveWaitPoll() { waitPollStarts++; },
    stopLiveWaitPoll() { waitPollStops++; },
    liveTick(force) { liveTickCalls.push(force); },
    showClip(ix, offset, continuous) {
      shown.push({ ix, offset, continuous });
      ctx.curClipIx = ix;
      ctx.clipOffset = offset;
      ctx.atEnd = false;
    },
    console,
    ...overrides,
  });
  vm.runInContext(`
    ${source.match(/^const videoDuration = .+;$/m)[0]}
    ${['clipPlayableFiles', 'findPlayableClip', 'showAutoplayFallback', 'advanceClip', 'playAll', 'pauseAll'].map(fn).join('\n')}
  `, ctx);
  return {
    ctx, shown, liveTickCalls, maskClasses,
    get waitPollStarts() { return waitPollStarts; },
    get waitPollStops() { return waitPollStops; },
  };
}

// 1. Autoplay fallback in live mode must NOT clear followLatest
{
  const v = { paused: false, readyState: 4, dataset: {}, pause() { this.paused = true; }, parentElement: null };
  const h = makeHarness({ _videos: [v], liveMode: true, followLatest: true, wantedPlay: true });
  h.ctx.showAutoplayFallback();
  assert.equal(h.ctx.wantedPlay, false);
  assert.equal(h.ctx.followLatest, true, 'autoplay fallback must preserve followLatest in liveMode');
  assert.equal(h.maskClasses.has('show'), true);
}

// 2. Manual pause in live mode STILL clears followLatest (for reviewing older clip cleanly)
{
  const v = { paused: false, readyState: 4, dataset: {}, pause() { this.paused = true; }, parentElement: null };
  const h = makeHarness({ _videos: [v], curClipIx: 0, liveMode: true, followLatest: true, wantedPlay: true });
  h.ctx.pauseAll();
  assert.equal(h.ctx.wantedPlay, false);
  assert.equal(h.ctx.followLatest, false, 'manual pause must clear followLatest');
  assert.equal(h.waitPollStops, 1);
}

// 3. Playing past a prior scrub/pause and catching up to end of latest clip re-engages followLatest & checks for new clip
{
  const h = makeHarness({ curClipIx: 2, liveMode: true, followLatest: false, wantedPlay: true, atEnd: false });
  h.ctx.advanceClip();
  assert.equal(h.ctx.atEnd, true);
  assert.equal(h.ctx.followLatest, true, 'catching up to latest clip while playing must re-engage followLatest');
  assert.equal(h.ctx.wantedPlay, true, 'must keep wantedPlay=true while waiting for next live clip');
  assert.equal(h.waitPollStarts, 1, 'must start fast wait poll when hitting live edge');
  assert.deepEqual(h.liveTickCalls, [true], 'must immediately probe server once when hitting live edge');
}

// 4. Advancing into the newest clip (e.g. from clip 1 -> clip 2) while playing re-engages followLatest
{
  const h = makeHarness({ curClipIx: 1, liveMode: true, followLatest: false, wantedPlay: true, atEnd: false });
  h.ctx.advanceClip();
  assert.equal(h.ctx.followLatest, true, 'entering latest clip while playing must re-engage followLatest');
  assert.deepEqual(h.shown, [{ ix: 2, offset: 0, continuous: true }]);
}

// 5. Clicking manual Play at atEnd in live mode when a newer clip has ALREADY arrived must play THAT newer clip (NEVER clip 0!)
{
  const h = makeHarness({
    curClipIx: 1, // clip 2 arrived while paused at end of clip 1
    liveMode: true,
    followLatest: false,
    wantedPlay: false,
    atEnd: true,
  });
  h.ctx.playAll();
  assert.equal(h.ctx.followLatest, true);
  assert.equal(h.ctx.wantedPlay, true);
  assert.deepEqual(h.shown, [{ ix: 2, offset: 0, continuous: true }], 'manual play at atEnd must play newly arrived clip instead of jumping to clip 0');
}

// 6. Clicking manual Play at atEnd in live mode when NO newer clip has arrived yet must check server & wait (NEVER jump to clip 0!)
{
  const h = makeHarness({
    curClipIx: 2,
    liveMode: true,
    followLatest: false,
    wantedPlay: false,
    atEnd: true,
  });
  h.ctx.playAll();
  assert.equal(h.ctx.followLatest, true);
  assert.equal(h.ctx.wantedPlay, true);
  assert.deepEqual(h.shown, [], 'must NOT jump back to clip 0 when at latest live edge');
  assert.equal(h.waitPollStarts, 1);
  assert.deepEqual(h.liveTickCalls, [true]);
}

// 7. Clicking manual Play at atEnd in NON-live mode still replays from clip 0
{
  const h = makeHarness({
    curClipIx: 2,
    liveMode: false,
    followLatest: false,
    wantedPlay: false,
    atEnd: true,
  });
  h.ctx.playAll();
  assert.deepEqual(h.shown, [{ ix: 0, offset: 0, continuous: undefined }]);
}

// 8. Resuming mid-clip on the latest clip in liveMode restores followLatest
{
  const v = { paused: true, readyState: 4, dataset: {}, parentElement: null, getAttribute: () => '/2.mp4' };
  const h = makeHarness({
    _videos: [v],
    curClipIx: 2,
    liveMode: true,
    followLatest: false,
    wantedPlay: false,
    atEnd: false,
  });
  h.ctx.playAll();
  assert.equal(h.ctx.followLatest, true, 'resuming playback on latest clip must restore followLatest');
}

// 9. liveTick() with fresh=1 & atEnd && followLatest automatically advances to newly arrived clip
(async () => {
  const advanced = [];
  const fetchedUrls = [];
  const oldClip = { key: '2026-11-28_08-17-00', start: 0, sourceStart: 1000, length: 60, event: { name: 'c1', meta: {} }, vids: [{ cam: 'front', url: '/1.mp4', duration: 60 }] };
  const newClip = { key: '2026-11-28_08-18-00', start: 60, sourceStart: 1060, length: 60, event: { name: 'c2', meta: {} }, vids: [{ cam: 'front', url: '/2.mp4', duration: 60 }] };
  const ctx = vm.createContext({
    liveMode: true,
    editingSeek: false,
    liveReading: false,
    liveDirty: false,
    liveSignature: '["2026-11-28_08-17-00","2026-11-28_08-15-00",["front"],[["2026-11-28_08-17-00",1]]]',
    sessionId: 1,
    indexRequest: new AbortController(),
    curClips: [oldClip],
    curClipIx: 0,
    cur: oldClip.event,
    camSel: 'front',
    allCameras: ['front'],
    atEnd: true,
    followLatest: true,
    wantedPlay: true,
    prefetch: null,
    data: { RecentClips: [] },
    byId: () => ({ textContent: '' }),
    currentClip: () => ctx.curClips[ctx.curClipIx],
    fetch: async url => {
      fetchedUrls.push(url);
      return {
        ok: true,
        json: async () => ({
          folder: '2026-11-28_08-18-00',
          oldest: '2026-11-28_08-15-00',
          latest_cameras: ['front'],
          clips: [{ name: '2026-11-28_08-18-00', videos: [{ cam: 'front' }] }],
        }),
      };
    },
    fetchTimeline: async () => [oldClip, newClip],
    showLibrary() {},
    updateCameras() {},
    drawTimeline() {},
    cameraBar() {},
    updateControls() {},
    renderSegmentButtons() {},
    loadGapEvidence() {},
    usesPreviewParts: () => false,
    advanceClip() { advanced.push(ctx.curClipIx + '->' + (ctx.curClips.length - 1)); },
    prepareNext() {},
    console,
  });
  vm.runInContext(`
    ${source.match(/^const videoDuration = .+;$/m)[0]}
    ${['clipPlayableFiles', 'findPlayableClip', 'liveTick'].map(fn).join('\n')}
  `, ctx);

  await ctx.liveTick(false);
  assert.equal(fetchedUrls[0], '/api/live/status?fresh=1', 'waiting at live edge must pass fresh=1');
  assert.deepEqual(advanced, ['0->1'], 'liveTick must auto-advance as soon as newer clip arrives');

  // 10. syncLiveStream() holds SSE only when liveMode && followLatest, releasing socket when viewing history
  const esOpened = [];
  const esClosed = [];
  class FakeEventSource {
    constructor(url) { this.url = url; this.readyState = 1; esOpened.push(url); }
    addEventListener() {}
    close() { this.readyState = 2; esClosed.push(this.url); }
  }
  const sCtx = vm.createContext({
    liveMode: true,
    followLatest: true,
    liveStream: null,
    window: { EventSource: FakeEventSource },
    EventSource: FakeEventSource,
    liveTick() {},
  });
  vm.runInContext(fn('syncLiveStream'), sCtx);
  sCtx.syncLiveStream();
  assert.equal(esOpened.length, 1, 'opens SSE when liveMode && followLatest');
  assert.equal(esClosed.length, 0);
  sCtx.followLatest = false;
  sCtx.syncLiveStream();
  assert.equal(esClosed.length, 1, 'closes SSE when leaving live edge (!followLatest)');
  assert.equal(sCtx.liveStream, null);
  sCtx.followLatest = true;
  sCtx.syncLiveStream();
  assert.equal(esOpened.length, 2, 'reopens SSE when returning to live edge');

  // 11. 6-cam overview mid-clip defers SSE to preserve all 6 HTTP/1.1 slots; reopens near clip end, on 1-cam, or atEnd
  const es6Opened = [];
  const es6Closed = [];
  class FakeES6 {
    constructor(url) { this.url = url; this.readyState = 1; es6Opened.push(url); }
    addEventListener() {}
    close() { this.readyState = 2; es6Closed.push(this.url); }
  }
  const mCtx = vm.createContext({
    liveMode: true,
    followLatest: true,
    wantedPlay: true,
    atEnd: false,
    camSel: 'all',
    allCameras: ['front', 'back', 'left_repeater', 'right_repeater', 'left_pillar', 'right_pillar'],
    curClips: [{ key: '2026-11-28_08-18-00', start: 0, length: 60 }],
    curClipIx: 0,
    clipOffset: 10,
    liveStream: null,
    document: { hidden: false },
    window: { EventSource: FakeES6 },
    EventSource: FakeES6,
    liveTick() {},
  });
  vm.runInContext(fn('syncLiveStream'), mCtx);
  mCtx.syncLiveStream();
  assert.equal(es6Opened.length, 0, '6-cam mid-clip (>12s left) must defer SSE to avoid HTTP/1.1 6-socket contention');
  // Reaching final 12s of clip reopens SSE in time for next clip arrival
  mCtx.clipOffset = 50;
  mCtx.syncLiveStream();
  assert.equal(es6Opened.length, 1, '6-cam within final 12s must reopen SSE');
  // Switching back to start of next 60s clip in 6-cam closes SSE again
  mCtx.clipOffset = 2;
  mCtx.syncLiveStream();
  assert.equal(es6Closed.length, 1, 'starting new 60s clip in 6-cam releases SSE slot');
  assert.equal(mCtx.liveStream, null);
  // Switching to single-cam opens SSE immediately even at clipOffset=2
  mCtx.camSel = 'front';
  mCtx.syncLiveStream();
  assert.equal(es6Opened.length, 2, 'single-cam live preview keeps SSE open');
  // Hiding tab closes SSE immediately so background tabs never pin server slots
  mCtx.document.hidden = true;
  mCtx.syncLiveStream();
  assert.equal(es6Closed.length, 2, 'hidden tab must close SSE immediately');
  assert.equal(mCtx.liveStream, null);

  // 12. loadGapEvidence() uses compact gaps=only and parses { gaps: { key: val } }
  const gapUrls = [];
  const gClips = [{
    key: 'c1', start: 0, length: 60,
    vids: [{ cam: 'front', url: '/media/DriveClips/c1/c1-front.mp4', revision: '100:200' }],
  }];
  const gCtx = vm.createContext({
    curClips: gClips,
    cur: { name: 'c1' },
    libraryCat: 'DriveClips',
    gapEvidence: new Map(),
    gapSignature: '',
    gapRequest: null,
    editingSeek: false,
    sessionId: 1,
    URLSearchParams,
    AbortController,
    drawTimeline() {},
    fetch: async url => {
      gapUrls.push(url);
      return {
        ok: true,
        status: 200,
        json: async () => ({
          gaps: {
            '/media/DriveClips/c1/c1-front.mp4|100:200': { basis: 'clock', seconds: 3.0, minimum: 2.0 },
          },
        }),
      };
    },
  });
  vm.runInContext(fn('loadGapEvidence'), gCtx);
  await gCtx.loadGapEvidence();
  assert.equal(gapUrls.length, 1);
  assert.ok(gapUrls[0].includes('gaps=only'), 'loadGapEvidence must request gaps=only');
  assert.deepEqual(gClips[0].vids[0].gap_before, { basis: 'clock', seconds: 3.0, minimum: 2.0 });

  // 13. 1-minute delayed live preview (now - 60s): startLivePreview / backToLatest align to
  //     current wall time minus 60s (using server X-TSF-Local-Now clock offset when available),
  //     keep >=10s tail runway near minute boundaries or when parked, cross into N-2 cleanly without
  //     flashing "回看中", and preserve Mode A / incremental addLiveCameras / SSE fast-path behavior.
  {
    const shownCalls = [];
    const t50 = new Date(2026, 11, 5, 18, 50, 0).getTime() / 1000;
    const t51 = new Date(2026, 11, 5, 18, 51, 0).getTime() / 1000;
    const t52 = new Date(2026, 11, 5, 18, 52, 0).getTime() / 1000;
    const clips2 = [
      { key: '2026-12-05_18-50-00', start: t50, sourceStart: t50, length: 60, vids: [{ cam: 'front', url: '/0.mp4', duration: 60 }] },
      { key: '2026-12-05_18-51-00', start: t51, sourceStart: t51, length: 60, vids: [{ cam: 'front', url: '/1.mp4', duration: 60 }] },
    ];
    let fakeNowMs = (t52 + 25) * 1000; // 18:52:25 -> targetWall = 18:51:25
    const lCtx = vm.createContext({
      Date: class FakeDate extends Date {
        static now() { return fakeNowMs; }
      },
      liveClockOffsetSec: 0,
      curClips: clips2,
      curClipIx: 0,
      camSel: 'front',
      curQ: 'orig',
      followLatest: false,
      wantedPlay: false,
      syncLiveStream() {},
      liveTick() {},
      showClip(ix, offset) { shownCalls.push({ ix, offset }); },
    });
    vm.runInContext([
      source.match(/^const LIVE_LOOKBACK_SEC = .+$/m)[0],
      source.match(/^const LIVE_TAIL_LEAD_SEC = .+$/m)[0],
      source.match(/^const LIVE_STALE_GAP_SEC = .+$/m)[0],
      source.match(/^const LIVE_ON_LATEST_LAG_SEC = .+$/m)[0],
      fn('clipEpoch'),
      fn('syncLiveClockFromResponse'),
      fn('liveNowSec'),
      fn('liveClipDuration'),
      fn('liveSnapOffset'),
      fn('liveLatestOffset'),
      fn('liveStartTarget'),
      fn('startLivePreview'),
      fn('backToLatest'),
    ].join('\n'), lCtx);

    assert.equal(lCtx.liveLatestOffset({ length: 60 }), 50, 'tail fallback keeps ~10s runway');
    assert.equal(lCtx.liveLatestOffset({ length: 11 }), 0, 'short live clip (<=12s) starts at 0');

    // (a) Active recording at 18:52:25 -> 1 minute back = 18:51:25 (ix=1, offset=25)
    lCtx.startLivePreview();
    assert.deepEqual(shownCalls[0], { ix: 1, offset: 25 }, 'startLivePreview seeks to now - 60s');
    lCtx.backToLatest();
    assert.deepEqual(shownCalls[1], { ix: 1, offset: 25 }, 'backToLatest seeks to now - 60s');

    // (b) Near minute boundary (18:52:56 -> 18:51:56, only 4s before EOF) clamps to 10s runway (offset=50)
    assert.deepEqual({ ...lCtx.liveStartTarget(clips2, 'front', t52 + 56) }, { ix: 1, offset: 50 },
      'within final 10s of latest clip keeps 10s playable runway');

    // (c) Just past minute boundary with newest clip already flushed (18:52:03 -> 18:51:03 inside ix=1)
    assert.deepEqual({ ...lCtx.liveStartTarget(clips2, 'front', t52 + 3) }, { ix: 1, offset: 3 },
      'at 18:52:03 with 18:51 clip flushed, starts at 18:51:03');

    // (d) Early-flushed newest clip (18:52 already on disk at 18:52:45 -> target 18:51:45 lands in ix=1 of 3)
    const clips3 = [
      ...clips2,
      { key: '2026-12-05_18-52-00', start: t52, sourceStart: t52, length: 60, vids: [{ cam: 'front', url: '/2.mp4', duration: 60 }] },
    ];
    assert.deepEqual({ ...lCtx.liveStartTarget(clips3, 'front', t52 + 45) }, { ix: 1, offset: 45 },
      'when newest clip is ahead of now-60s, lands smoothly in previous clip');

    // (e) Recording gap around now-60s advances to start of next clip after gap
    const clipsGap = [
      clips2[0], // 18:50:00..18:51:00
      { key: '2026-12-05_18-51-20', start: t51 + 20, sourceStart: t51 + 20, length: 60, vids: [{ cam: 'front', url: '/g.mp4', duration: 60 }] },
    ];
    assert.deepEqual({ ...lCtx.liveStartTarget(clipsGap, 'front', t52 + 10) }, { ix: 1, offset: 0 },
      'target falling inside recording gap starts cleanly at 0s of following clip');

    // (f) Parked / stale (>3 min after latest clip end) falls back to tail-10s runway
    assert.deepEqual({ ...lCtx.liveStartTarget(clips2, 'front', t52 + 600) }, { ix: 1, offset: 50 },
      'parked car >3min stale falls back to latest clip tail-10s');

    // (g) Cross-timezone server clock sync via X-TSF-Local-Now cancels 8-hour browser skew
    fakeNowMs = (t52 + 35 - 8 * 3600) * 1000; // browser clock is 8h behind car local time
    lCtx.syncLiveClockFromResponse({ headers: { get: k => (k === 'X-TSF-Local-Now' ? '2026-12-05_18-52-35' : null) } });
    assert.deepEqual({ ...lCtx.liveStartTarget(clips2, 'front') }, { ix: 1, offset: 35 },
      'X-TSF-Local-Now aligns now-60s accurately even across timezones');

    // (h) updateControls keeps onLatest=true while playing N-2 within 80s lag (no false "回看中" flash),
    //     and flips to "回看中" when lagging >80s or when followLatest=false
    const uiEls = {};
    const mkUiEl = () => ({
      textContent: '', hidden: false, disabled: false, value: 0, max: 180,
      style: { setProperty() {} },
      classList: { toggle() {}, add() {}, remove() {} },
      getAttribute() { return ''; },
      setAttribute() {}, querySelector: () => ({ getAttribute() { return ''; }, setAttribute() {} }), querySelectorAll: () => [],
    });
    for (const id of ['ppbtn', 'spd', 'spdmenu', 'seek', 'track-bands', 'ptime', 'lv-status', 'lv-back', 'livep', 'player']) {
      uiEls[id] = mkUiEl();
    }
    const uCtx = vm.createContext({
      LIVE_ON_LATEST_LAG_SEC: 80,
      liveMode: true, followLatest: true, wantedPlay: true, atEnd: false, editingSeek: false,
      baseRate: 1, curClips: clips3, curClipIx: 1, clipOffset: 45, // 15s left in clip 1 + 60s clip 2 = 75s <= 80s
      currentClip: () => uCtx.curClips[uCtx.curClipIx],
      byId: id => uiEls[id] || mkUiEl(),
      wallLabel: () => '18:51:45',
      updateBufferedTimeline() {},
      updatePlayButton() {},
    });
    vm.runInContext(fn('updateControls'), uCtx);
    uCtx.updateControls();
    assert.equal(uiEls['lv-status'].textContent, '跟随最新', 'N-2 within 80s tail lag stays onLatest without flashing 回看中');
    assert.equal(uiEls['livep'].hidden, true);
    uCtx.clipOffset = 10; // 50s + 60s = 110s > 80s -> show 回看中
    uCtx.updateControls();
    assert.equal(uiEls['lv-status'].textContent, '回看中', 'lagging >80s behind newest clip shows 回看中');
    assert.equal(uiEls['lv-back'].hidden, false);
  }
  {
    // addLiveCameras mounts newly flushed cam directly at current playbackOffset() without touching cam 1
    const mounted = [];
    const makeCell = (cam, hasVideo) => ({
      dataset: { cam },
      style: {},
      classList: { contains: () => false },
      querySelector: sel => (sel === 'video' && hasVideo ? {} : null),
      replaceWith(next) {
        const idx = grid.children.indexOf(this);
        if (idx >= 0) grid.children[idx] = next;
      },
    });
    const grid = {
      children: [makeCell('front', true), makeCell('back', false)],
      classList: { toggle() {} },
      append(c) { this.children.push(c); },
    };
    const prevClip = { key: 'k', length: 60, event: { name: 'k' }, vids: [{ cam: 'front', url: '/f.mp4' }] };
    const nextClip = { key: 'k', length: 60, event: { name: 'k' }, vids: [{ cam: 'front', url: '/f.mp4' }, { cam: 'back', url: '/b.mp4' }] };
    const aCtx = vm.createContext({
      curClips: [nextClip],
      curClipIx: 0,
      cur: prevClip.event,
      camSel: 'all',
      allCameras: ['front', 'back'],
      renderId: 7,
      _offset: 3.4,
      currentClip: () => aCtx.curClips[0],
      byId: id => (id === 'vgrid' ? grid : null),
      playbackOffset: () => aCtx._offset,
      mountCell(cam, file, _p, offset) {
        mounted.push({ cam, url: file ? file.url : null, offset });
        return makeCell(cam, !!file);
      },
      cameraBar() {}, updateDemand() {}, renderInfo() {}, layoutPlayer() {}, syncLiveStream() {},
    });
    vm.runInContext(fn('addLiveCameras'), aCtx);
    const frontRef = grid.children[0];
    assert.equal(aCtx.addLiveCameras(prevClip), true);
    assert.strictEqual(grid.children[0], frontRef, 'already-playing front cell must remain untouched');
    assert.deepEqual(mounted, [{ cam: 'back', url: '/b.mp4', offset: 3.4 }], 'late back camera must mount straight at live offset 3.4s');

    // When remaining < 1.5s, late camera must not trigger a wasteful flash mount
    mounted.length = 0;
    grid.children = [makeCell('front', true), makeCell('back', false)];
    aCtx._offset = 59.1;
    assert.equal(aCtx.addLiveCameras(prevClip), true);
    assert.deepEqual(mounted, [{ cam: 'back', url: null, offset: 59.1 }], 'late camera with <1.5s left must skip mounting video');
  }
  {
    // syncLiveStream keeps SSE open during first 12s of a partial live overview clip so incremental cameras arrive immediately
    let opened = 0, closed = 0;
    class PartialES {
      constructor() { this.readyState = 1; opened++; }
      addEventListener() {}
      close() { this.readyState = 2; closed++; }
    }
    const pCtx = vm.createContext({
      liveMode: true, followLatest: true, wantedPlay: true, atEnd: false,
      camSel: 'all', allCameras: ['front', 'back', 'left_repeater', 'right_repeater'],
      curClips: [{ key: 'k', start: 0, length: 60, vids: [{ cam: 'front', url: '/f.mp4' }] }],
      curClipIx: 0, clipOffset: 2, liveStream: null,
      document: { hidden: false }, window: { EventSource: PartialES }, EventSource: PartialES, liveTick() {},
    });
    vm.runInContext(fn('syncLiveStream'), pCtx);
    pCtx.syncLiveStream();
    assert.equal(opened, 1, 'partial live multi-cam clip (<4 cams ready in first 12s) must keep SSE open');
    pCtx.curClips[0].vids.push({ cam: 'back' }, { cam: 'left_repeater' }, { cam: 'right_repeater' });
    pCtx.syncLiveStream();
    assert.equal(closed, 1, 'once all cameras arrive mid-clip, SSE releases slot');
  }
  {
    // SSE fast-path liveTick(true, true) skips /api/live/status round-trip
    const statusHits = [];
    let tlHits = 0;
    const oldC = { key: '2026-12-05_18-50-00', start: 0, sourceStart: 1000, length: 60, event: { name: 'c1', meta: {} }, vids: [{ cam: 'front', url: '/1.mp4', duration: 60 }] };
    const newC = { key: '2026-12-05_18-51-00', start: 60, sourceStart: 1060, length: 60, event: { name: 'c2', meta: {} }, vids: [{ cam: 'front', url: '/2.mp4', duration: 60 }] };
    const adv = [];
    const fCtx = vm.createContext({
      liveMode: true, editingSeek: false, liveReading: false, liveDirty: false, liveSignature: 'old',
      sessionId: 1, indexRequest: new AbortController(), curClips: [oldC], curClipIx: 0, cur: oldC.event,
      camSel: 'front', allCameras: ['front'], atEnd: true, followLatest: true, wantedPlay: true,
      prefetch: null, data: { RecentClips: [] }, byId: () => ({ textContent: '' }),
      currentClip: () => fCtx.curClips[fCtx.curClipIx],
      fetch: async url => { statusHits.push(url); throw new Error('should skip status'); },
      fetchTimeline: async () => { tlHits++; return [oldC, newC]; },
      showLibrary() {}, updateCameras() {}, drawTimeline() {}, cameraBar() {}, updateControls() {},
      renderSegmentButtons() {}, loadGapEvidence() {}, usesPreviewParts: () => false,
      advanceClip() { adv.push(1); }, prepareNext() {}, console,
    });
    vm.runInContext(`${source.match(/^const videoDuration = .+;$/m)[0]}\n${['clipPlayableFiles', 'findPlayableClip', 'liveTick'].map(fn).join('\n')}`, fCtx);
    await fCtx.liveTick(true, true);
    assert.equal(statusHits.length, 0, 'SSE fast path must skip redundant /api/live/status');
    assert.equal(tlHits, 1, 'SSE fast path fetches RecentClips timeline directly');
    assert.deepEqual(adv, [1], 'SSE fast path advances immediately on new clip');
  }

  console.log('PASS: live preview auto-follow, wait-poll, manual-play resume, SSE lifecycle, 6-cam SSE relief, gaps=only, and fresh liveTick');
})();
