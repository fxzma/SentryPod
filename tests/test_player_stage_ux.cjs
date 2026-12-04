// Verify 360P aspect-ratio anti-jitter, tight-wrapped video stage layout (Plan 2A),
// progressive first-frame reveal, and unified stage buffering indicator.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const jsSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
const cssSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.css'), 'utf8');
const htmlSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'index.html'), 'utf8');

function fn(name) {
  let start = jsSource.indexOf(`function ${name}(`);
  if (start < 0) start = jsSource.indexOf(`async function ${name}(`);
  assert(start >= 0, `missing function ${name}`);
  let depth = 0, inBody = false;
  for (let i = start; i < jsSource.length; i++) {
    const ch = jsSource[i];
    if (ch === '{') { depth++; inBody = true; }
    else if (ch === '}') {
      depth--;
      if (inBody && depth === 0) return jsSource.slice(start, i + 1);
    }
  }
  throw new Error(`unterminated function ${name}`);
}

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add: (...cs) => cs.forEach(c => set.add(c)),
    remove: (...cs) => cs.forEach(c => set.delete(c)),
    contains: c => set.has(c),
    toggle(c, force) {
      const next = force === undefined ? !set.has(c) : !!force;
      if (next) set.add(c); else set.delete(c);
      return next;
    },
  };
}

// 1. Markup & CSS checks for unified stage loader, progressive curtain reveal, and direct click-to-toggle UX
assert(htmlSource.includes('id="vwrap"'), 'index.html must include #vwrap');
assert(htmlSource.includes('id="vload-bar"'), 'index.html must include #vload-bar');
assert(htmlSource.includes('id="vload-pill"'), 'index.html must include #vload-pill');
assert(htmlSource.includes('id="cam-all-pill"'), 'index.html must include #cam-all-pill');
assert(!htmlSource.includes('id="cambar"'), 'fixed #cambar row must be removed from index.html');
assert(!htmlSource.includes('<div class="ptop"'), 'Scheme 2 removes the redundant .ptop row to expand video stage');
assert(htmlSource.indexOf('class="transport"') < htmlSource.indexOf('class="clock-nav"'),
  'Scheme 2 moves list-toggle and back button into .transport .clockline');
assert(htmlSource.indexOf('class="transport"') < htmlSource.indexOf('class="player-extra"'),
  'Scheme 2 moves export and inspector buttons into .transport .playtools');
assert(!jsSource.includes("byId('vgrid').addEventListener('dblclick'"),
  '#vgrid dblclick fullscreen must be removed so single-click overview toggle has zero conflict');
assert(cssSource.includes('.player .vgrid.curtain .vcell video:not([data-frame-ready="1"])'),
  'curtain CSS must allow progressive reveal of individually decoded cameras');
assert(cssSource.includes('.player .vgrid:not(.one) .cload.buffering'),
  'multi-cam must suppress redundant per-cell buffering corner boxes');
assert(!cssSource.includes('body.watching .app-header { display:none; }'),
  'global app-header (traffic/temp/tabs) must remain visible during playback');
assert(cssSource.includes('.player .vwrap,.player .transport,.player .infocard { max-width:none;'),
  'desktop player stage must not cap .vwrap/.transport to 1200px so 6-cam & 2K/4K screens expand cleanly');
assert(cssSource.includes('@media (prefers-reduced-motion: reduce)'),
  'buffering animations must respect prefers-reduced-motion');

// 2. normalizeVideoRatio: 360P (480x352 = 0.7333) normalizes to 0.75; HW4 (1448x938) stays stable across qualities
{
  const ctx = vm.createContext({lastPlayerRatio: 0.75});
  vm.runInContext(fn('normalizeVideoRatio'), ctx);
  assert.equal(ctx.normalizeVideoRatio(480, 352, 0.75), 0.75, '360P 480x352 must normalize to 0.75');
  assert.equal(ctx.normalizeVideoRatio(640, 480, 0.75), 0.75, '480P 640x480 must normalize to 0.75');
  assert.equal(ctx.normalizeVideoRatio(1280, 960, 0.75), 0.75, 'orig 1280x960 must normalize to 0.75');
  assert.equal(ctx.normalizeVideoRatio(0, 0, 0.75), 0.75, 'unloaded video keeps fallback ratio');

  const hw4Orig = ctx.normalizeVideoRatio(1448, 938, 0.75);
  assert(Math.abs(hw4Orig - 938 / 1448) < 1e-6, 'HW4 orig keeps its true ~0.6478 aspect ratio');
  const hw4Low = ctx.normalizeVideoRatio(480, 304, hw4Orig);
  assert.equal(hw4Low, hw4Orig, 'HW4 360P 480x304 preserves session HW4 ratio without jump');
}

// 3. layoutPlayer: 360P seek causes 0px height/width jitter; tight-wrap eliminates desktop pillarboxes & fullscreen gap
{
  function makeLayoutEnv({
    count = 4,
    scrollerWidth = 1288,
    padX = 48,
    innerWidth = 1536,
    innerHeight = 864,
    immersive = false,
    landscapePhone = false,
    videos = [],
  } = {}) {
    const gridClasses = makeClassList(count === 1 ? ['one'] : []);
    const playerClasses = makeClassList(['open']);
    const listToggle = {attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }};
    const scroller = {
      clientWidth: scrollerWidth,
      _padX: padX,
      getBoundingClientRect: () => ({top: landscapePhone ? 76 : 64}),
    };
    const wrap = {
      parentElement: scroller,
      clientWidth: Math.max(0, scrollerWidth - padX),
      style: {width: ''},
      _maxWidth: 'none',
    };
    const transport = {
      offsetHeight: 118,
      style: {width: ''},
    };
    const grid = {
      children: Array.from({length: count}, () => ({})),
      classList: gridClasses,
      clientWidth: Math.max(0, scrollerWidth - padX),
      style: {gridTemplateColumns: '', gridAutoRows: '', width: ''},
      closest: sel => sel === '.vwrap' ? wrap : null,
      querySelectorAll: sel => sel === 'video' ? videos : [],
    };
    const player = {
      classList: playerClasses,
      querySelector: sel => sel === '.list-toggle' ? listToggle : null,
    };
    const ctx = vm.createContext({
      window: {innerWidth},
      innerWidth,
      innerHeight,
      lastPlayerRatio: 0.75,
      byId: id => id === 'vgrid' ? grid : id === 'vwrap' ? wrap : id === 'player' ? player : id === 'tpanel' ? {offsetHeight: 34} : null,
      document: {
        querySelector: sel => {
          if (sel === '.transport') return transport;
          return null;
        },
      },
      matchMedia: q => ({
        matches: q.includes('orientation:landscape') ? landscapePhone : false,
      }),
      getComputedStyle: el => {
        if (el === scroller) return {paddingLeft: (padX / 2) + 'px', paddingRight: (padX / 2) + 'px'};
        if (el === wrap) return {maxWidth: wrap._maxWidth};
        return {};
      },
      isImmersivePlayer: () => immersive,
      console,
    });
    vm.runInContext([fn('gridDims'), fn('normalizeVideoRatio'), fn('layoutPlayer')].join('\n'), ctx);
    return {ctx, wrap, grid, transport};
  }

  // 3a. Desktop 4-cam without .ptop: tight-wraps .vwrap to exact 4:3 width (874px) & aligns .transport flush
  const desktop4 = makeLayoutEnv({count: 4, videos: [{videoWidth: 0, videoHeight: 0}]});
  desktop4.ctx.layoutPlayer();
  const hBefore = desktop4.grid.style.gridAutoRows;
  const wBefore = desktop4.wrap.style.width;
  assert.equal(wBefore, '874px', 'desktop 4-cam without .ptop must tight-wrap .vwrap to expanded 4:3 grid width');
  assert.equal(desktop4.transport.style.width, '874px', 'desktop .transport aligns flush with .vwrap width');
  assert.equal(desktop4.grid.style.width, '', 'desktop mode keeps .vgrid width clear');

  // Simulate 360P loadedmetadata arriving with 480x352 AND simulate wrap.clientWidth now reflecting 874px
  desktop4.wrap.clientWidth = 874;
  desktop4.grid.clientWidth = 874;
  desktop4.ctx.byId('vgrid').querySelectorAll = () => [{videoWidth: 480, videoHeight: 352}];
  desktop4.ctx.layoutPlayer();
  assert.equal(desktop4.grid.style.gridAutoRows, hBefore, '360P loadedmetadata must cause 0px row height jitter');
  assert.equal(desktop4.wrap.style.width, wBefore, '360P loadedmetadata must cause 0px width jitter and zero feedback shrink');

  // Repeated layoutPlayer calls must stay 100% idempotent (no recursive shrinking)
  desktop4.ctx.layoutPlayer();
  assert.equal(desktop4.wrap.style.width, wBefore, 'repeated layoutPlayer must be idempotent');

  // 3b. Desktop 1-cam: tight-wraps to exact expanded 4:3 width (875px) & aligns .transport
  const desktop1 = makeLayoutEnv({count: 1, videos: [{videoWidth: 640, videoHeight: 480}]});
  desktop1.ctx.layoutPlayer();
  assert.equal(desktop1.wrap.style.width, '875px', 'desktop 1-cam must tight-wrap .vwrap to exact expanded 4:3 frame');
  assert.equal(desktop1.transport.style.width, '875px', 'desktop 1-cam .transport aligns flush with video');

  // 3c. Desktop 6-cam (3x2) on 1536x864: fills full inner stage width (1240px, no 1200px cap)
  const desktop6 = makeLayoutEnv({count: 6, videos: [{videoWidth: 640, videoHeight: 480}]});
  desktop6.ctx.CAM_ORDER_6 = ['left_pillar', 'front', 'right_pillar', 'left_repeater', 'back', 'right_repeater'];
  desktop6.ctx.CAM_ORDER_6_PORTRAIT = ['front', 'back', 'left_pillar', 'right_pillar', 'left_repeater', 'right_repeater'];
  desktop6.grid.children = desktop6.ctx.CAM_ORDER_6.map(cam => ({dataset: {cam}, style: {order: ''}}));
  desktop6.ctx.layoutPlayer();
  assert.equal(desktop6.wrap.style.width, '1240px', 'desktop 6-cam 3x2 fills full 1240px inner stage width without 1200px cap');
  assert.equal(desktop6.transport.style.width, '1240px', 'desktop 6-cam .transport matches expanded video width');
  assert.deepEqual(desktop6.grid.children.map(c => Number(c.style.order)), [0, 1, 2, 3, 4, 5],
    'wide 3x2 keeps [left_pillar, front, right_pillar / left_repeater, back, right_repeater]');
  assert.deepEqual(desktop6.grid.children.map(c => c.dataset.hudRow), ['top', 'top', 'top', 'other', 'other', 'other'],
    'wide 3x2 marks first row top for S2 HUD .clabel clearance');

  // 3c2. Multi-resolution desktop scaling (1080p 6-cam HW4, 2K 4-cam, 21:9 ultrawide 6-cam, 1366x768 floor)
  const fhd6 = makeLayoutEnv({
    count: 6, scrollerWidth: 1672, padX: 48, innerWidth: 1920, innerHeight: 950,
    videos: [{videoWidth: 1448, videoHeight: 938}],
  });
  fhd6.ctx.layoutPlayer();
  assert.equal(fhd6.wrap.style.width, '1624px', '1080p HW4 6-cam expands to full 1624px instead of being capped at 1200px');
  assert.equal(fhd6.transport.style.width, '1624px', '1080p HW4 6-cam .transport matches 1624px video');

  const qhd4 = makeLayoutEnv({
    count: 4, scrollerWidth: 2312, padX: 48, innerWidth: 2560, innerHeight: 1310,
    videos: [{videoWidth: 1448, videoHeight: 938}],
  });
  qhd4.ctx.layoutPlayer();
  assert.equal(qhd4.wrap.style.width, '1700px', '2K HW4 4-cam utilizes full available height without 0.84*innerHeight clip');
  assert.equal(qhd4.transport.style.width, '1700px', '2K HW4 4-cam .transport matches 1700px video');

  const uw6 = makeLayoutEnv({
    count: 6, scrollerWidth: 3192, padX: 48, innerWidth: 3440, innerHeight: 1310,
    videos: [{videoWidth: 1448, videoHeight: 938}],
  });
  uw6.ctx.layoutPlayer();
  assert.equal(uw6.wrap.style.width, '2551px', '21:9 ultrawide HW4 6-cam fills full vertical height cleanly');
  assert.equal(uw6.transport.style.width, '2551px', '21:9 ultrawide .transport aligns to video instead of sprawling to 3144px');

  const small4 = makeLayoutEnv({
    count: 4, scrollerWidth: 1134, padX: 48, innerWidth: 1366, innerHeight: 650,
    videos: [{videoWidth: 640, videoHeight: 480}],
  });
  small4.ctx.layoutPlayer();
  assert.equal(small4.wrap.style.width, '588px', '1366x768 4-cam fits cleanly without vertical overflow');
  assert.equal(small4.transport.style.width, '680px', 'narrow desktop .transport keeps 680px minimum width so controls never crowd');

  // Portrait 6-cam (2x3, <=700px): dynamically pairs Front|Back, L-Pillar|R-Pillar, L-Repeater|R-Repeater
  const portrait6 = makeLayoutEnv({
    count: 6, scrollerWidth: 402, padX: 20, innerWidth: 402, innerHeight: 874,
    videos: [{videoWidth: 640, videoHeight: 480}],
  });
  portrait6.ctx.CAM_ORDER_6 = ['left_pillar', 'front', 'right_pillar', 'left_repeater', 'back', 'right_repeater'];
  portrait6.ctx.CAM_ORDER_6_PORTRAIT = ['front', 'back', 'left_pillar', 'right_pillar', 'left_repeater', 'right_repeater'];
  portrait6.grid.children = portrait6.ctx.CAM_ORDER_6.map(cam => ({dataset: {cam}, style: {order: ''}}));
  portrait6.ctx.layoutPlayer();
  assert.equal(portrait6.transport.style.width, '382px', 'mobile portrait .transport fills 100% of inner stage width');
  const orderedPortrait = [...portrait6.grid.children]
    .sort((a, b) => Number(a.style.order) - Number(b.style.order))
    .map(c => c.dataset.cam);
  assert.deepEqual(orderedPortrait, ['front', 'back', 'left_pillar', 'right_pillar', 'left_repeater', 'right_repeater'],
    'portrait 2x3 must pair Front|Back, L-Pillar|R-Pillar, L-Repeater|R-Repeater');
  const topPortraitCams = portrait6.grid.children.filter(c => c.dataset.hudRow === 'top').map(c => c.dataset.cam).sort();
  assert.deepEqual(topPortraitCams, ['back', 'front'], 'portrait 2x3 marks visual top pair (front/back) as hudRow=top');

  // 3d. Fullscreen 4-cam on 1920x1080: keeps .vwrap unstyled (100% black canvas) and tight-wraps .vgrid to 1439px
  const fs4 = makeLayoutEnv({
    count: 4, innerWidth: 1920, innerHeight: 1080, immersive: true,
    videos: [{videoWidth: 640, videoHeight: 480}],
  });
  fs4.ctx.layoutPlayer();
  assert.equal(fs4.wrap.style.width, '', 'fullscreen keeps .vwrap full-bleed');
  assert.equal(fs4.grid.style.width, '1439px', 'fullscreen 4-cam centers tight 4:3 grid with zero center black chasm');
  assert.equal(fs4.transport.style.width, '', 'fullscreen clears .transport inline width for full-bleed overlay');

  // 3e. Landscape phone without .ptop (header bottom = 76px) tight-wraps .vwrap to expanded 415px (0% crop) & stays idempotent
  const lPhone = makeLayoutEnv({
    count: 4, innerWidth: 874, innerHeight: 402, landscapePhone: true,
    videos: [{videoWidth: 480, videoHeight: 352}],
  });
  Object.defineProperty(lPhone.wrap, 'clientWidth', {
    get() { return this.style.width ? parseInt(this.style.width, 10) : 525; },
  });
  lPhone.ctx.layoutPlayer();
  assert.equal(lPhone.wrap.style.width, '415px', 'landscape phone 4-cam without .ptop expands to exact 4:3 width (0% crop)');
  assert.equal(lPhone.grid.style.width, '', 'landscape phone keeps .vgrid inline width clear');
  assert.equal(lPhone.transport.style.width, '', 'landscape phone clears .transport inline width for side-by-side column 2');
  lPhone.ctx.layoutPlayer();
  assert.equal(lPhone.wrap.style.width, '415px', 'landscape phone layoutPlayer must remain idempotent');

  // 3f. Export popover opens upward above bottom-bar .pdl button on desktop
  const expBox = {style: {}};
  const expCtx = vm.createContext({
    window: {innerWidth: 1536, innerHeight: 864},
    matchMedia: () => ({matches: false}),
    byId: id => id === 'expp' ? expBox : null,
    document: {querySelector: sel => sel === '.player .pdl' ? {getBoundingClientRect: () => ({left: 420, right: 460, top: 800, bottom: 836, width: 40})} : null},
  });
  vm.runInContext(fn('positionExportPopover'), expCtx);
  expCtx.positionExportPopover();
  assert.equal(expBox.style.top, 'auto', 'bottom-bar export popover clears top');
  assert.equal(expBox.style.bottom, '72px', 'bottom-bar export popover opens upward 8px above .pdl button');
  assert.equal(expBox.style.left, '420px', 'bottom-bar export popover aligns horizontally with .pdl button');
}

// 4. markCellFrameState + syncStageBuffering: progressive first-frame reveal & unified pill/bar states
{
  function makeCellStub(cam, {buffering = true, hasHold = false, failed = false} = {}) {
    const classes = makeClassList();
    const st = {hidden: !buffering, classList: makeClassList(buffering ? ['buffering'] : [])};
    const v = {dataset: failed ? {loadFailed: '1'} : {}, readyState: 0, error: null};
    const cell = {
      dataset: {cam},
      classList: classes,
      _st: st,
      _v: v,
      _hasHold: hasHold,
      querySelector(sel) {
        if (sel === 'video') return v;
        if (sel === '.cload') return st;
        if (sel === 'canvas.hold') return this._hasHold ? {} : null;
        return null;
      },
    };
    v.parentElement = cell;
    return cell;
  }

  const wrap = {classList: makeClassList()};
  const pill = {hidden: true};
  const pillTxt = {textContent: ''};
  const startmask = {classList: makeClassList()};
  let cells = [
    makeCellStub('front'),
    makeCellStub('back'),
    makeCellStub('left_repeater'),
    makeCellStub('right_repeater'),
  ];
  const grid = {
    classList: makeClassList(),
    querySelectorAll: sel => sel === '.vcell' ? cells : [],
  };
  const ctx = vm.createContext({
    byId: id => ({vgrid: grid, vwrap: wrap, 'vload-pill': pill, 'vload-txt': pillTxt, startmask}[id] || null),
    t: s => s,
    console,
  });
  vm.runInContext([fn('markCellFrameState'), fn('syncStageBuffering')].join('\n'), ctx);

  // Cold start: all 4 unready, no hold canvas -> cells get is-cold, stage buffering + pill says 缓冲中…
  cells.forEach(c => ctx.markCellFrameState(c._v, false, c));
  ctx.syncStageBuffering();
  assert(cells.every(c => c.classList.contains('is-cold') && !c.classList.contains('frame-ready')));
  assert.equal(wrap.classList.contains('is-buffering'), true);
  assert.equal(pill.hidden, false);
  assert.equal(pillTxt.textContent, '缓冲中…');

  // Progressive decode: 2 cameras finish first -> immediately marked frame-ready & pill shows 同步画面 2/4
  ctx.markCellFrameState(cells[0]._v, true, cells[0]);
  ctx.markCellFrameState(cells[1]._v, true, cells[1]);
  ctx.syncStageBuffering();
  assert.equal(cells[0]._v.dataset.frameReady, '1');
  assert.equal(cells[0].classList.contains('frame-ready'), true);
  assert.equal(cells[0].classList.contains('is-cold'), false);
  assert.equal(pill.hidden, false);
  assert.equal(pillTxt.textContent, '同步画面 2/4');

  // Cell with hold canvas does NOT get cold shimmer when marked unready during seek
  cells[0]._hasHold = true;
  ctx.markCellFrameState(cells[0]._v, false, cells[0]);
  assert.equal(cells[0].classList.contains('is-cold'), false, 'hold-canvas cell must not show cold skeleton');
  assert.equal(cells[0].classList.contains('frame-ready'), false);

  // Autoplay fallback mask suppresses stage buffering bar and pill
  startmask.classList.add('show');
  ctx.syncStageBuffering();
  assert.equal(wrap.classList.contains('is-buffering'), false);
  assert.equal(pill.hidden, true);
  startmask.classList.remove('show');

  // All cameras finish buffering -> stage bar & pill clear
  cells.forEach(c => { c._st.hidden = true; ctx.markCellFrameState(c._v, true, c); });
  ctx.syncStageBuffering();
  assert.equal(wrap.classList.contains('is-buffering'), false);
  assert.equal(pill.hidden, true);

  // Single-cam buffering: enables top shimmer bar (.is-buffering) but keeps #vload-pill hidden
  // so single-cam .cload.buffering owns the pill without duplication.
  cells = [makeCellStub('front', {buffering: true})];
  grid.classList.add('one');
  ctx.syncStageBuffering();
  assert.equal(wrap.classList.contains('is-buffering'), true);
  assert.equal(pill.hidden, true, 'single-cam must keep #vload-pill hidden so .cload.buffering renders once');
}

// 5. Direct click-to-toggle camera UX: corner pill visibility, Live front default, and fullscreen fs-idle tap guard
{
  const camAllPill = {hidden: true};
  const camAllTxt = {textContent: ''};
  const grid = {classList: makeClassList()};
  const startmask = {classList: makeClassList()};
  const player = {classList: makeClassList(['open', 'expanded', 'fs-idle'])};
  let now = 5000;
  let shownClips = [];
  const ctx = vm.createContext({
    LANG: 'zh',
    t: s => s,
    allCameras: ['front', 'back', 'left_repeater', 'right_repeater'],
    camSel: 'front',
    cameraBarSignature: '',
    curClips: [{vids: [{cam: 'back'}, {cam: 'front'}, {cam: 'left_repeater'}, {cam: 'right_repeater'}]}],
    wantedPlay: true,
    atEnd: false,
    editingSeek: false,
    fsIdleTimer: null,
    fsWokeAt: 0,
    performance: {now: () => now},
    setTimeout: () => 1,
    clearTimeout() {},
    isImmersivePlayer: () => player.classList.contains('expanded'),
    showClip: (ix, off) => shownClips.push({ix, off, camSel: ctx.camSel}),
    byId: id => ({'cam-all-pill': camAllPill, 'cam-all-txt': camAllTxt, vgrid: grid, startmask, player}[id] || null),
    console,
  });
  vm.runInContext([
    fn('cameraBar'),
    fn('startLivePreview'),
    fn('shouldIgnoreStageToggleClick'),
    fn('bumpFullscreenControls'),
  ].join('\n'), ctx);

  // Corner overview pill shows 4路全览 in single-cam, 6路全览 for 6-cam, hides in overview or startmask
  ctx.cameraBar();
  assert.equal(camAllPill.hidden, false);
  assert.equal(camAllTxt.textContent, '4路全览');
  ctx.allCameras = ['left_pillar', 'front', 'right_pillar', 'left_repeater', 'back', 'right_repeater'];
  ctx.cameraBar();
  assert.equal(camAllTxt.textContent, '6路全览');
  ctx.camSel = 'all';
  ctx.cameraBar();
  assert.equal(camAllPill.hidden, true, 'overview pill must hide while already in overview');
  ctx.camSel = 'front';
  startmask.classList.add('show');
  ctx.cameraBar();
  assert.equal(camAllPill.hidden, true, 'overview pill must hide while startmask is visible');

  // Live preview always defaults to front camera
  ctx.startLivePreview();
  assert.equal(ctx.camSel, 'front', 'live preview must default to front camera');
  assert.equal(shownClips[0].camSel, 'front');

  // Fullscreen tap waking hidden HUD (.fs-idle) must NOT toggle camera view on the same tap
  ctx.bumpFullscreenControls(true);
  assert.equal(player.classList.contains('fs-idle'), false);
  assert.equal(ctx.shouldIgnoreStageToggleClick({target: {closest: () => null}}), true,
    'first tap waking hidden fullscreen HUD must not toggle overview');
  now += 500;
  assert.equal(ctx.shouldIgnoreStageToggleClick({target: {closest: () => null}}), false,
    'subsequent tap while fullscreen HUD is visible toggles overview');

  // Desktop mouse move waking .fs-idle must NOT block an immediate click
  player.classList.add('fs-idle');
  ctx.bumpFullscreenControls(false);
  assert.equal(ctx.shouldIgnoreStageToggleClick({target: {closest: () => null}}), false,
    'mouse pointermove waking HUD must allow immediate click toggle');

  // Clicking inner button or G-force HUD must never toggle camera view
  assert.equal(ctx.shouldIgnoreStageToggleClick({target: {closest: sel => sel.includes('.ghud-wrap') ? {} : null}}), true);
}

console.log('PASS: 360P anti-jitter ratio, tight-wrap video stage, progressive reveal, unified buffering, and direct click-to-toggle camera UX');
