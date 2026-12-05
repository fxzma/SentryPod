// Exercise the playback telemetry state with real shipped functions and pending fetches.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
const cssSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.css'), 'utf8');
const htmlSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'index.html'), 'utf8');

function fn(name) {
  const start = source.indexOf(`function ${name}(`);
  assert(start >= 0, name);
  const end = source.indexOf('\n}', start) + 2;
  assert(end > 1, `${name} end`);
  return source.slice(start, end);
}

class Element {
  constructor(id = '') {
    this.id = id;
    this.textContent = '';
    this.title = '';
    this.style = {};
    this.children = [];
    this.attributes = {};
    const values = new Set();
    this.classList = {
      add: (...names) => names.forEach(name => values.add(name)),
      remove: (...names) => names.forEach(name => values.delete(name)),
      contains: name => values.has(name),
      toggle: (name, force) => {
        const enabled = force === undefined ? !values.has(name) : !!force;
        if (enabled) values.add(name); else values.delete(name);
        return enabled;
      }
    };
  }
  set textContent(value) { this._textContent = String(value); }
  get textContent() { return this._textContent || ''; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  replaceChildren(...children) { this.children = children; }
  append(...children) { this.children.push(...children); }
  querySelector(selector) { return selector === 'svg' ? (this.svg ||= new Element('svg')) : null; }
  focus() {}
}

const frame = [0, 'D', 42, 5, 4, 1, 1, 2, 0, 0, 0, 0.1, 0.2, 0.3];
const telemetry = {ok:true, frames:[frame], brake_ratio:8, count:120, fps:30};

function player(category = 'SavedClips') {
  const nodes = new Map();
  const ids = ['tp-spd','tp-gear','tp-thr-n','tp-brk-n','tp-sig-n','tp-ap-n','tp-brk','tp-bl','tp-br','tp-st',
    'sxh-spd-arc','sxh-ped-arc','sxh-ped-lbl','sxh-rpin','sxh-ang','sxh-cam-sep','sxh-loc','sxh-gps',
    'tp-rows','tpanel','tp-details','tp-details-shade','tp-fold','player','seek','cambar','track-bands','ic-rows',
    'clipbar','ptime','track-end','ic-fold','startmask','ppbtn'];
  ids.forEach(id => nodes.set(id, new Element(id)));
  const requests = [];
  const ctx = vm.createContext({
    document: {
      getElementById: id => nodes.get(id),
      createElement: tag => new Element(tag),
      createTextNode: text => ({textContent:String(text)})
    },
    fetch: url => new Promise(resolve => requests.push({url, resolve})),
    byId: id => nodes.get(id), t: value => value,
    reasonLabel: value => value, isSentryEv: () => false, camLabel: value => value,
    CAM_IDX: {}, layoutPlayer() {},
    clearInterval() {}, releaseDemand() {}, resetPlaybackClock() {}, activeVideos: () => [],
    releaseVideo() {}, dropPrefetch() {}, updateRecordingActions() {}, updateControls() {},
    setInterval() {}, syncTimer:null, liveTimer:null, liveStream:null, indexRequest:null,
    clipRequest:null, gapRequest:null, gapSignature:'', gapEvidence:new Map(), prefetch:null,
    sessionId:0, renderId:0, seekPointerStart:null, cur:null, curClips:[], curClipIx:0,
    libraryCat:category, TEL:null, TEL_META:{}, TEL_KEY:'', telRequestId:0, telT0:null,
    triggerTime:null, triggerSource:null, playerRecording:null, wantedPlay:false, clipOffset:0, clockVideo:null, atEnd:false,
    liveDirty:false, liveSignature:'', liveReading:false, editingSeek:false, overviewPosition:null
  });
  vm.runInContext([
    'function currentClip() { return curClips[curClipIx]; }',
    fn('fmtTelDate'), fn('fmtHudGps'), fn('hudClockDate'), fn('syncHudClock'), fn('renderHudMeta'), fn('renderTelDetails'), fn('resetHud'), fn('loadTelemetry'), fn('renderHud'),
    fn('playbackOffset'), fn('updateHud'), fn('telFrameAt'), fn('closeTelDetails'), fn('closePlayback')
  ].join('\n'), ctx);
  return {ctx, nodes, requests};
}

function setClip(ctx, {key, url, revision = '1:100', event = 'clip-a'}) {
  ctx.curClips = [{key, vids:[{cam:'front', url, revision}], event:{name:event}, length:60}];
  ctx.curClipIx = 0;
  ctx.cur = {name:event};
}

function respond(request, value = telemetry) {
  request.resolve({json:async()=>value});
}

async function flush() {
  for (let i = 0; i < 6; i++) await Promise.resolve();
}

(async () => {
  const same = player();
  setClip(same.ctx, {key:'clip-a', url:'/media/front-2026-11-23_10-00-00.mp4'});
  same.ctx.loadTelemetry('/media/front-2026-11-23_10-00-00.mp4', {});
  assert.equal(same.nodes.get('tpanel').classList.contains('show'), true, 'ordinary categories show the placeholder while loading');
  same.ctx.loadTelemetry('/media/back-2026-11-23_10-00-00.mp4', {});
  assert.equal(same.requests.length, 1, 'pending telemetry is reused when switching cameras');
  same.nodes.get('tp-details').classList.add('open');
  respond(same.requests[0]); await flush();
  assert.equal(vm.runInContext('TEL.frames.length', same.ctx), 1);
  const detailText = same.nodes.get('tp-rows').children.map(row => row.children.map(child => child.textContent).join('')).join('\n');
  assert.match(detailText, /车速42 km\/h/);
  assert.match(detailText, /刹车占比8%/);
  same.ctx.updateHud(1);
  const refreshedDetails = same.nodes.get('tp-rows').children.map(row => row.children.map(child => child.textContent).join('')).join('\n');
  assert.match(refreshedDetails, /刹车占比8%/, 'frame refresh retains the clip statistics');
  same.ctx.loadTelemetry('/media/back-2026-11-23_10-00-00.mp4', {});
  assert.equal(same.requests.length, 1, 'completed telemetry is reused when switching cameras');

  const stale = player();
  setClip(stale.ctx, {key:'clip-a', url:'/media/front-2026-11-23_10-00-00.mp4'});
  stale.ctx.loadTelemetry('/media/front-2026-11-23_10-00-00.mp4', {});
  const first = stale.requests[0];
  setClip(stale.ctx, {key:'clip-b', url:'/media/front-2026-11-23_10-01-00.mp4', event:'clip-b'});
  stale.nodes.get('tp-details').classList.add('open');
  stale.ctx.loadTelemetry('/media/front-2026-11-23_10-01-00.mp4', {});
  assert.equal(stale.nodes.get('tp-details').classList.contains('open'), true, 'open details stay open across clips');
  assert.equal(stale.nodes.get('tp-spd').textContent, '—', 'new clips clear the previous HUD immediately');
  respond(first); await flush();
  assert.equal(vm.runInContext('TEL', stale.ctx), null, 'old clip response cannot repopulate the HUD');
  assert.equal(stale.nodes.get('tp-gear').textContent, '—');
  respond(stale.requests[1]); await flush();
  assert.equal(stale.nodes.get('tp-spd').textContent, '42');

  const revised = player();
  setClip(revised.ctx, {key:'clip-a', url:'/media/front-2026-11-23_10-00-00.mp4', revision:'1:100'});
  revised.ctx.loadTelemetry('/media/front-2026-11-23_10-00-00.mp4', {});
  setClip(revised.ctx, {key:'clip-a', url:'/media/front-2026-11-23_10-00-00.mp4', revision:'2:200'});
  revised.ctx.loadTelemetry('/media/front-2026-11-23_10-00-00.mp4', {});
  assert.equal(revised.requests.length, 2, 'source revision invalidates same-URL telemetry');

  const sentry = player('SentryClips');
  setClip(sentry.ctx, {key:'sentry-a', url:'/media/front-2026-11-23_10-00-00.mp4'});
  sentry.ctx.loadTelemetry('/media/front-2026-11-23_10-00-00.mp4', {});
  assert.equal(sentry.nodes.get('tpanel').classList.contains('show'), false, 'SentryClips does not reserve a status bar');
  respond(sentry.requests[0]); await flush();
  assert.equal(vm.runInContext('telFrameAt(0)[1]', sentry.ctx), 'D', 'Sentry telemetry remains available to the watermark');

  const closed = player();
  setClip(closed.ctx, {key:'clip-a', url:'/media/front-2026-11-23_10-00-00.mp4'});
  closed.ctx.loadTelemetry('/media/front-2026-11-23_10-00-00.mp4', {});
  const pending = closed.requests[0];
  closed.ctx.closePlayback();
  respond(pending); await flush();
  assert.equal(vm.runInContext('TEL', closed.ctx), null, 'closing playback invalidates pending telemetry');
  assert.equal(closed.nodes.get('tp-spd').textContent, '—');

  // SpaceX S2 dual-edge-mist HUD markup, zero-shift fixed-slot CSS locks, and runtime state sync
  assert(htmlSource.includes('<div class="tpanel sxh" id="tpanel"'), '#tpanel must be SpaceX S2 dual-mist HUD');
  assert(htmlSource.indexOf('id="vwrap"') < htmlSource.indexOf('id="tpanel"'), '#tpanel must reside inside #vwrap');
  assert(cssSource.includes('grid-template-columns:minmax(0,1fr) auto minmax(0,1fr)'), 'bottom strip must lock center slot via 3-column grid');
  for (const rule of ['.sxh-cam { display:inline-block; width:46px;', '.sxh-sep[hidden] { display:none; }',
    'width:38px; height:19px;',
    '.sxh-ang { display:inline-block; width:36px;', '.sxh-gnums b { display:inline-block; width:36px;',
    '-webkit-text-size-adjust:100%', '.timeline { position:relative; height:20px;']) {
    assert(cssSource.includes(rule), `missing fixed-width/polish CSS rule: ${rule}`);
  }
  assert(!htmlSource.includes('id="sxh-time"'), 'top-left #sxh-time must be removed to avoid duplicating bottom timeline clock');
  assert(!cssSource.includes('.sxh-time'), 'obsolete .sxh-time CSS must be cleaned up');
  assert(!htmlSource.includes('id="sxh-gtog"'), 'top-right #sxh-gtog must be removed to avoid duplicating bottom-right #sxh-gbox');
  assert(!htmlSource.includes('id="sxh-all-sep"'), 'obsolete #sxh-all-sep must be removed with #sxh-gtog');
  assert(!cssSource.includes('.sxh-gtog'), 'obsolete .sxh-gtog CSS must be cleaned up');
  assert(htmlSource.includes('<text class="arc-v" id="tp-spd"'), 'speed arc must use proportional SVG text to prevent mobile font clamp collision');
  assert(htmlSource.includes('<text class="arc-u" id="sxh-ped-lbl"'), 'pedal unit must use proportional SVG text to prevent arc overlap');
  const s2 = player();
  setClip(s2.ctx, {key:'clip-s2', url:'/media/front-2026-12-04_19-30-18.mp4'});
  s2.ctx.loadTelemetry('/media/front-2026-12-04_19-30-18.mp4', {city:'朝阳区', street:'建国路', est_lat:39.9087, est_lon:116.4612});
  assert.equal(s2.nodes.get('sxh-loc').textContent, '朝阳区 · 建国路');
  assert.equal(s2.nodes.get('sxh-gps').textContent, '39.9087°N 116.4612°E');
  assert.equal(s2.nodes.get('sxh-cam-sep').hidden, false, 'camera separator shows when location/GPS is present');
  assert.equal(s2.nodes.get('sxh-spd-arc').style.strokeDashoffset, '100');
  // Brake frame -> ON / BRAKE + crimson arc + AP + steering ruler
  s2.ctx.renderHud([5, 'D', 94, 0, -14, 1, 1, 1, 39.91, 116.47, 0, -1.0, 3.0, 0]);
  assert.equal(s2.nodes.get('tp-spd').textContent, '94');
  assert.equal(s2.nodes.get('tp-thr-n').textContent, 'ON');
  assert.equal(s2.nodes.get('sxh-ped-lbl').textContent, 'BRAKE');
  assert.equal(s2.nodes.get('sxh-ped-arc').classList.contains('brake'), true);
  assert.equal(s2.nodes.get('tp-ap-n').textContent, 'FSD');
  assert.equal(s2.nodes.get('sxh-ang').textContent, '-14°');
  // Cruise frame -> numeric throttle + THR % + MAN when AP off
  s2.ctx.renderHud([9, 'D', 62, 38, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0]);
  assert.equal(s2.nodes.get('tp-thr-n').textContent, '38');
  assert.equal(s2.nodes.get('sxh-ped-lbl').textContent, 'THR %');
  assert.equal(s2.nodes.get('sxh-ped-arc').classList.contains('brake'), false);
  assert.equal(s2.nodes.get('tp-ap-n').textContent, 'MAN');
  assert.equal(s2.nodes.get('sxh-ang').textContent, '+4°');

  // Wave 1: renderTelDetails reuses DOM row nodes in-place (zero allocations & keeps text selection)
  //         and loadTelemetry serves repeat visits from its in-memory LRU cache.
  s2.nodes.get('tp-details').classList.add('open');
  s2.ctx.renderTelDetails([1, 'D', 50, 10, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0], telemetry);
  const firstRowNode = s2.nodes.get('tp-rows').children[5];
  s2.ctx.renderTelDetails([2, 'D', 75, 20, 4, 0, 0, 0, 0, 0, 0, 0, 0, 0], telemetry);
  assert.strictEqual(s2.nodes.get('tp-rows').children[5], firstRowNode, 'renderTelDetails must patch existing DOM rows in-place');
  assert.equal(firstRowNode.children[1].textContent, '75 km/h');

  const lru = player();
  setClip(lru.ctx, {key:'clip-1', url:'/media/front-2026-11-23_10-00-00.mp4'});
  lru.ctx.loadTelemetry('/media/front-2026-11-23_10-00-00.mp4', {});
  respond(lru.requests[0]); await flush();
  assert.equal(lru.requests.length, 1);
  setClip(lru.ctx, {key:'clip-2', url:'/media/front-2026-11-23_10-01-00.mp4', event:'clip-2'});
  lru.ctx.loadTelemetry('/media/front-2026-11-23_10-01-00.mp4', {});
  respond(lru.requests[1]); await flush();
  assert.equal(lru.requests.length, 2);
  // Returning to clip-1 hits LRU cache with 0 network requests
  setClip(lru.ctx, {key:'clip-1', url:'/media/front-2026-11-23_10-00-00.mp4', event:'clip-a'});
  lru.ctx.loadTelemetry('/media/front-2026-11-23_10-00-00.mp4', {});
  assert.equal(lru.requests.length, 2, 'returning to cached clip hits telemetry LRU cache');
  assert.equal(lru.nodes.get('tp-spd').textContent, '42');

  // Regression: inspector time row must ALWAYS match clip wall time (sourceStart + offset),
  // never stuck on static event.json md.timestamp even without SEI frames or with sparse frames;
  // and #sxh-cam-sep hides cleanly when neither location nor GPS is present.
  const clk = player();
  const baseStart = new Date(2026, 11, 5, 17, 30, 50).getTime() / 1000;
  clk.ctx.curClips = [{
    key: '2026-12-05_17-30-50',
    sourceStart: baseStart,
    start: baseStart,
    vids: [{cam: 'front', url: '/media/2026-12-05_17-30-50-front.mp4', revision: '1:1'}],
    event: {name: '2026-12-05_17-30-48'},
    length: 60,
  }];
  clk.ctx.curClipIx = 0;
  clk.ctx.cur = {name: '2026-12-05_17-30-48'};
  clk.ctx.clipOffset = 24;
  clk.nodes.get('tp-details').classList.add('open');
  clk.ctx.loadTelemetry('/media/2026-12-05_17-30-50-front.mp4', {timestamp: '2026-12-05T17:30:48'});
  assert.equal(clk.nodes.get('sxh-cam-sep').hidden, true, 'camera separator hides when location and GPS are both empty');
  assert.equal(clk.nodes.get('tp-rows').children[0].children[1].textContent, '2026/12/05 17:31:14', 'inspector time must use clip wall time, not static event.json trigger timestamp');
  // Without SEI telemetry, playback tick must still advance inspector time
  respond(clk.requests[0], {ok: true, frames: []}); await flush();
  clk.ctx.clipOffset = 25;
  clk.ctx.updateHud(25);
  assert.equal(clk.nodes.get('tp-rows').children[0].children[1].textContent, '2026/12/05 17:31:15', 'inspector time row must advance without SEI frames');
  // Sparse SEI telemetry (only 1 frame at t=0): playback advancing past t=0 must still advance inspector time
  clk.ctx.TEL = {ok: true, frames: [[0, 'P', 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]], brake_ratio: 0, count: 1, fps: 1};
  clk.ctx.updateHud(29);
  assert.equal(clk.nodes.get('tp-rows').children[0].children[1].textContent, '2026/12/05 17:31:19', 'inspector time must not freeze when SEI frame reference is unchanged');
  // Closing playback clears stale TEL_META and resets inspector time
  clk.ctx.closePlayback();
  assert.equal(clk.nodes.get('tp-rows').children[0].children[1].textContent, '—', 'closePlayback resets inspector time without falling back to stale event timestamp');

  console.log('PASS: telemetry reuse, stale-response guards, revisions, Sentry watermark data, and SpaceX S2 zero-shift HUD');
})().catch(error => { console.error(error); process.exitCode = 1; });
