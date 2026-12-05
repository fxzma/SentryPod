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

  console.log('PASS: live preview auto-follow, wait-poll, manual-play resume, SSE lifecycle, 6-cam SSE relief, gaps=only, and fresh liveTick');
})();
