// Exercise F1 floating G-Force HUD math, sign calibration, interpolation, dynamic scale, and UI state.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');

function extractRange(startMarker, endMarker) {
  const s = source.indexOf(startMarker);
  assert(s >= 0, `missing start marker: ${startMarker}`);
  const e = source.indexOf(endMarker, s);
  assert(e > s, `missing end marker: ${endMarker}`);
  return source.slice(s, e);
}

const gforceCode = extractRange(
  '/* ---------- F1 悬浮三轴加速度 HUD',
  'const _ghudWrapEl = document.getElementById'
);

class FakeElement {
  constructor(id = '') {
    this.id = id;
    this.hidden = false;
    this.textContent = '';
    this.style = {};
    this.dataset = {};
    this.clientWidth = id === 'ghud-canvas' ? 124 : 152;
    this.clientHeight = id === 'ghud-canvas' ? 98 : 20;
    this.width = 0;
    this.height = 0;
    this._classes = new Set();
    this._attrs = {};
    this.classList = {
      add: (...names) => names.forEach(n => this._classes.add(n)),
      remove: (...names) => names.forEach(n => this._classes.delete(n)),
      toggle: (name, force) => {
        const on = force === undefined ? !this._classes.has(name) : !!force;
        if (on) this._classes.add(name); else this._classes.delete(name);
        return on;
      },
      contains: name => this._classes.has(name)
    };
  }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getContext() {
    const noop = () => {};
    return {
      save: noop, restore: noop, scale: noop, clearRect: noop,
      beginPath: noop, closePath: noop, arc: noop, stroke: noop, fill: noop,
      moveTo: noop, lineTo: noop, setLineDash: noop, fillRect: noop, rect: noop,
      roundRect: noop, fillText: noop,
      createRadialGradient: () => ({ addColorStop: noop })
    };
  }
}

function makeHarness(category = 'DriveClips') {
  const store = new Map();
  const ids = [
    'ghud-wrap', 'ghud', 'ghud-pill', 'ghud-pill-dot', 'ghud-pill-val',
    'ghud-dot', 'ghud-total', 'ghud-unit', 'ghud-ay', 'ghud-ax', 'ghud-az',
    'ghud-pk', 'ghud-zpk', 'ghud-canvas', 'ghud-wave',
    'sxh-gtog', 'sxh-gdot', 'sxh-glbl', 'sxh-gval', 'sxh-gbox',
    'sxh-gline', 'sxh-gball', 'sxh-ax', 'sxh-ay', 'sxh-az', 'sxh-bump-cv', 'sxh-zpk'
  ];
  const nodes = new Map(ids.map(id => [id, new FakeElement(id)]));
  let rafCount = 0;
  let cancelled = 0;
  const ctx = vm.createContext({
    document: {
      hidden: false,
      getElementById: id => nodes.get(id) || null
    },
    window: { devicePixelRatio: 2 },
    localStorage: {
      getItem: k => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v))
    },
    matchMedia: () => ({ matches: false }),
    performance: { now: () => 1000 },
    requestAnimationFrame: () => ++rafCount,
    cancelAnimationFrame: () => { cancelled++; },
    t: s => s,
    TEL: null,
    libraryCat: category,
    wantedPlay: false,
    atEnd: false,
    playbackOffset: () => 0
  });
  vm.runInContext(gforceCode, ctx);
  return { ctx, nodes, store, stats: () => ({ rafCount, cancelled }) };
}

// 1. Empirical Tesla SEI sign calibration checks (Porsche/F1 inertial "ball in a bowl" convention)
{
  const { ctx } = makeHarness();
  // Hard brake: ay > 0 -> ball pitches forward/up (gy > 0)
  const brake = ctx.gforceVector([1, 'D', 40, 0, 0, 1, 0, 0, 0, 0, 0, 0, 3.92266, 0]);
  assert(Math.abs(brake.gy - 0.4) < 1e-4, 'braking ay>0 maps to +gy (up)');
  assert(Math.abs(brake.total - 0.4) < 1e-4);

  // Acceleration: ay < 0 -> ball pushes rearward/down (gy < 0)
  const accel = ctx.gforceVector([2, 'D', 50, 60, 0, 0, 0, 0, 0, 0, 0, 0, -2.941995, 0]);
  assert(Math.abs(accel.gy + 0.3) < 1e-4, 'accel ay<0 maps to -gy (down)');

  // Left turn (steer < 0, ax < 0) -> inertial centrifugal force pushes right (+gx)
  const leftTurn = ctx.gforceVector([3, 'D', 30, 10, -180, 0, 0, 0, 0, 0, 0, -4.11, 1.22, 0]);
  assert(leftTurn.gx > 0.41, 'left turn ax<0 maps to +gx (right)');
  assert(leftTurn.gy > 0.12, 'trail braking ay>0 maps to +gy (up)');

  // Right turn (steer > 0, ax > 0) -> inertial centrifugal force pushes left (-gx)
  const rightTurn = ctx.gforceVector([4, 'D', 30, 10, 150, 0, 0, 0, 0, 0, 0, 3.58, -1.13, 0]);
  assert(rightTurn.gx < -0.36, 'right turn ax>0 maps to -gx (left)');

  // Vertical bump (gravity already removed)
  const bump = ctx.gforceVector([5, 'D', 66, 15, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3.38]);
  assert(Math.abs(bump.gz - 3.38 / 9.80665) < 1e-4);
}

// 2. Linear interpolation, comet trail, 5s Z-wave, deterministic peaks on seek, and auto-scale
{
  const { ctx } = makeHarness();
  const frames = [
    [0.0, 'D', 30, 0, 0, 0, 0, 0, 0, 0, 0, 0.0, 0.0, 0.0],
    [1.0, 'D', 30, 0, 0, 0, 0, 0, 0, 0, 0, 0.0, 0.0, 2.5],     // bump at t=1
    [4.0, 'D', 40, 20, 0, 0, 0, 0, 0, 0, 0, -2.0, 1.0, -0.5],
    [4.2, 'D', 38, 0, 0, 1, 0, 0, 0, 0, 0, -4.0, 3.0, 0.5]
  ];
  const slice = ctx.gforceSlice(frames, 4.1);
  // Interpolated midpoint between t=4.0 (-2, 1, -0.5) and t=4.2 (-4, 3, 0.5) -> (-3, 2, 0)
  assert(Math.abs(slice.current.ax + 3.0) < 1e-4, 'ax linearly interpolated at midpoint');
  assert(Math.abs(slice.current.ay - 2.0) < 1e-4, 'ay linearly interpolated at midpoint');
  assert(Math.abs(slice.current.az) < 1e-4, 'az linearly interpolated at midpoint');
  assert.equal(slice.scaleG, 0.5, 'everyday driving stays in 0.5G high-sensitivity ring');
  assert(slice.zWave.length >= 3, '5s Z-wave retains earlier bump at t=1.0');
  assert(Math.abs(slice.peaks.zPos - 2.5 / 9.80665) < 1e-4, 'clip peak +Z preserved');
  assert(slice.trail.length === 2, '1.6s comet trail includes recent corner points + live point');

  // Extreme braking > 0.5G automatically expands outer scale to 1.0G
  const hardFrames = [
    [0.0, 'D', 90, 0, 0, 1, 0, 0, 0, 0, 0, 0, 7.5, 0]
  ];
  const hardSlice = ctx.gforceSlice(hardFrames, 0.0);
  assert.equal(hardSlice.scaleG, 1.0, 'hard >0.46G expands scale to 1.0G');
  assert.equal(ctx.gforceZoneColor(hardSlice.current.total), '#f43f5e');
}

// 3. UI lifecycle, SentryClips suppression, collapse/unit/corner toggles, and rAF gating
{
  const h = makeHarness('DriveClips');
  h.ctx.TEL = {
    frames: [
      [0.0, 'D', 40, 0, 0, 1, 0, 0, 0, 0, 0, -2.0, 2.5, 1.9],
      [0.2, 'D', 36, 0, 0, 1, 0, 0, 0, 0, 0, -2.4, 3.0, 0.4]
    ]
  };
  h.ctx.wantedPlay = true;
  let bumpDraws = 0;
  const origBumpCtx = h.nodes.get('sxh-bump-cv').getContext;
  h.nodes.get('sxh-bump-cv').getContext = () => { bumpDraws++; return origBumpCtx.call(h.nodes.get('sxh-bump-cv')); };
  h.ctx.syncGforceHud(0.1);
  // Plan C default: compact bottom-right S2 G-ball + 5s Z bump waveform (zero obstruction), floating #ghud-wrap hidden & no 60fps rAF
  assert.equal(h.nodes.get('ghud-wrap').hidden, true, 'Plan C defaults to compact bottom strip with floating card hidden');
  assert.equal(h.nodes.get('ghud').hidden, true);
  assert.equal(h.nodes.get('ghud-pill').hidden, true);
  assert.equal(h.nodes.get('sxh-gtog').hidden, false, 'S2 top G toggle shown when telemetry active');
  assert.equal(h.nodes.get('sxh-gbox').classList.contains('collapsed'), false, 'S2 compact G-ball + bump wave shown by default');
  assert.match(h.nodes.get('sxh-ax').textContent, /^[+-]\d+\.\d{2}$/, 'S2 inline LAT value formatted cleanly');
  assert.match(h.nodes.get('sxh-zpk').textContent, /^\d+\.\d{2}$/, 'S2 inline Z bump readout updated');
  assert(h.nodes.get('sxh-gball')._attrs.cx, 'S2 vector G-ball coordinates updated');
  assert(bumpDraws >= 1, 'S2 inline 5s Z bump canvas drawn in default compact mode');
  assert.equal(h.stats().rafCount, 0, 'compact mode avoids 60fps rAF overhead');

  // Expand to full F1 floating card (click #sxh-gbox or #sxh-gtog) -> hides duplicate bottom strip, starts 60fps rAF
  h.ctx.toggleGforceHud(true);
  assert.equal(h.nodes.get('ghud-wrap').hidden, false, 'expanding Plan C reveals full floating F1 card');
  assert.equal(h.nodes.get('ghud').hidden, false);
  assert.equal(h.nodes.get('sxh-gbox').classList.contains('collapsed'), true, 'compact bottom strip hides while floating card is open');
  assert.equal(h.store.get('tsf_ghud_s2_panel'), 'on');
  assert.match(h.nodes.get('ghud-total').textContent, /^\d+\.\d{2}$/, 'total value has no duplicate unit suffix');
  assert.equal(h.nodes.get('ghud-unit').textContent, 'G', 'unit button acts as the sole unit indicator');
  assert.equal(h.stats().rafCount, 1, 'starts 60fps rAF loop while expanded card is playing and visible');

  // Unit switch G -> m/s²
  h.ctx.toggleGforceUnit();
  assert.equal(h.store.get('tsf_ghud_unit'), 'mps2');
  assert.match(h.nodes.get('ghud-total').textContent, /^\d+\.\d$/, 'mps2 total value stays pure number without duplicate suffix');
  assert.equal(h.nodes.get('ghud-unit').textContent, 'm/s²');

  // Corner cycle br -> bl -> tr -> br
  assert.equal(h.nodes.get('ghud-wrap').dataset.pos, 'br');
  h.ctx.cycleGforcePos();
  assert.equal(h.nodes.get('ghud-wrap').dataset.pos, 'bl');
  h.ctx.cycleGforcePos();
  assert.equal(h.nodes.get('ghud-wrap').dataset.pos, 'tr');
  h.ctx.cycleGforcePos();
  assert.equal(h.nodes.get('ghud-wrap').dataset.pos, 'br');

  // Collapse back -> hides floating card, restores compact bottom strip immediately, stops rAF loop
  h.ctx.toggleGforceHud(false);
  assert.equal(h.nodes.get('ghud-wrap').hidden, true);
  assert.equal(h.nodes.get('ghud').hidden, true);
  assert.equal(h.nodes.get('sxh-gbox').classList.contains('collapsed'), false, 'collapsing floating card restores compact bottom strip');
  assert.equal(h.store.get('tsf_ghud_s2_panel'), 'off');
  assert(h.stats().cancelled >= 1, 'stops rAF loop when collapsed back to compact strip');

  // SentryClips suppresses HUD completely
  const sentry = makeHarness('SentryClips');
  sentry.ctx.TEL = h.ctx.TEL;
  sentry.ctx.syncGforceHud(0.1);
  assert.equal(sentry.nodes.get('ghud-wrap').hidden, true, 'SentryClips hides G-Force HUD');
  assert.equal(sentry.nodes.get('sxh-gtog').hidden, true, 'SentryClips hides S2 top G toggle');
  assert.equal(sentry.nodes.get('sxh-gbox').classList.contains('collapsed'), true, 'SentryClips collapses S2 G-meter');

  // 4. Hidden-canvas fast path (offsetParent === null) skips 2D canvas & 60fps rAF
  //    while keeping O(1) prefix peaks identical and updating inline S2 readout cleanly.
  const s2h = makeHarness('DriveClips');
  let ctxDraws = 0;
  s2h.nodes.get('ghud-wrap').offsetParent = null;
  s2h.nodes.get('sxh-bump-cv').offsetParent = null;
  s2h.nodes.get('ghud-canvas').getContext = () => { ctxDraws++; return null; };
  s2h.nodes.get('ghud-wave').getContext = () => { ctxDraws++; return null; };
  s2h.nodes.get('sxh-bump-cv').getContext = () => { ctxDraws++; return null; };
  s2h.ctx.TEL = {
    frames: [
      [0.0, 'D', 40, 0, 0, 1, 0, 0, 0, 0, 0, -2.0, 2.5, 1.9],
      [0.2, 'D', 36, 0, 0, 1, 0, 0, 0, 0, 0, -2.4, 3.0, 0.4]
    ]
  };
  const fullSlice = s2h.ctx.gforceSlice(s2h.ctx.TEL.frames, 0.1, 5.0, 1.6, true);
  const lightSlice = s2h.ctx.gforceSlice(s2h.ctx.TEL.frames, 0.1, 5.0, 1.6, false);
  assert.deepEqual(lightSlice.peaks, fullSlice.peaks, 'needHistory=false preserves exact O(1) prefix peaks');
  assert.equal(lightSlice.scaleG, fullSlice.scaleG);
  assert.equal(lightSlice.trail.length, 0, 'needHistory=false skips trail allocation');
  assert.equal(lightSlice.zWave.length, 0, 'needHistory=false skips zWave allocation');
  s2h.ctx.wantedPlay = true;
  s2h.ctx.syncGforceHud(0.1);
  assert.equal(ctxDraws, 0, 'hidden canvases must not draw 2D context');
  assert.equal(s2h.stats().rafCount, 0, 'hidden canvases must not start 60fps rAF loop');
  assert.match(s2h.nodes.get('sxh-ax').textContent, /^[+-]\d+\.\d{2}$/, 'S2 inline LAT still updates when canvas hidden');
  assert(s2h.nodes.get('sxh-gball')._attrs.cx, 'S2 inline vector dot still updates when canvas hidden');
}

console.log('PASS: F1 floating G-Force HUD calibration, interpolation, peaks, auto-scale and lifecycle');
