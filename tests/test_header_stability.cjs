// Verify top header & viewport stability invariants when switching between Live Preview and library tabs:
// 1. html.overlay-open keeps overflow-y:auto + scrollbar-gutter:stable (prevents 17px Windows scrollbar jump).
// 2. Fullscreen / expanded player still uses overflow:hidden + scrollbar-gutter:auto for edge-to-edge video.
// 3. .system-status strong never collapses grid-template-columns on .is-empty (prevents #play-rate '—' width wobble).
// 4. closePlayer(true) skips redundant old-category render/scroll when switching from Live Preview to another tab.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
const cssAll = fs.readFileSync(path.join(__dirname, '..', 'sentry-viewer.py'), 'utf8')
  + '\n' + fs.readFileSync(path.join(__dirname, '..', 'static', 'app.css'), 'utf8');

function fn(name) {
  const start = source.indexOf(`function ${name}(`);
  assert(start >= 0, `missing function ${name}`);
  const end = source.indexOf('\n}', start) + 2;
  assert(end > start + 2, `unterminated function ${name}`);
  return source.slice(start, end);
}

// 1. html.overlay-open must NOT set overflow:hidden (which drops scrollbar-gutter:stable per CSS Overflow 4).
assert.match(
  cssAll,
  /html\.overlay-open\s*\{\s*overflow-y:auto;\s*scrollbar-gutter:stable;\s*overscroll-behavior:none;\s*\}/,
  'html.overlay-open must preserve overflow-y:auto and scrollbar-gutter:stable'
);
assert.doesNotMatch(
  cssAll,
  /html\.overlay-open\s*\{[^}]*overflow:\s*hidden/,
  'html.overlay-open must not switch html to overflow:hidden'
);

// 2. Fullscreen / expanded mode still hides scrollbar gutter so video fills 100% edge-to-edge.
assert.match(
  cssAll,
  /:is\(:root:fullscreen,:root:-webkit-full-screen,:root:has\(\.player\.expanded\)\)\s*\{\s*overflow:hidden;\s*scrollbar-gutter:auto;\s*\}/,
  'fullscreen/expanded mode must collapse scrollbar-gutter cleanly'
);

// 3. .system-status strong must keep fixed var(--number-width) column even when .is-empty ('—').
assert.match(
  cssAll,
  /\.system-status strong\s*\{\s*display:inline-grid;\s*grid-template-columns:var\(--number-width\) max-content;/,
  '.system-status strong must use fixed var(--number-width) column'
);
assert.doesNotMatch(
  cssAll,
  /\.system-status strong\.is-empty\b[^{]*\{[^}]*grid-template-columns:\s*max-content/,
  '.system-status strong.is-empty must not shrink column width to max-content'
);

// 3b. Mobile portrait status strip uses clean 2-breakpoint architecture, single-line fluid bar, Scheme-B LEDs, and zero layout shift.
for (const rule of [
  '.player .pscroll { padding:8px 12px max(14px,env(safe-area-inset-bottom)); gap:8px; }',
  '.system-readings { --number-width:3.05ch; --fraction-width:1.3ch; --compact-digits:2; }',
  '.play-traffic { --number-width:3.85ch; --fraction-width:2.25ch; --compact-digits:1.85; }',
  '.system-status strong.is-empty > :first-child { text-align:center; margin-inline-start:0; }',
  '.system-status .sr-k { display:none; }',
  '.health-pop[hidden] { display:none; }',
  '@keyframes edgeEmitB {',
  '.stor-sw.is-writing::after {',
]) {
  assert(cssAll.includes(rule), `missing header/status/LED CSS rule: ${rule}`);
}
assert.doesNotMatch(cssAll, /#tab-live\.is-rec::before/, 'Live Preview tab must not show redundant green dot');

// 4. closePlayer(true) skips redundant render/scroll, while closePlayer() still restores list scroll.
{
  const rendered = [];
  const scrolled = [];
  const makeCls = (initial = []) => {
    const s = new Set(initial);
    return {
      add: (...xs) => xs.forEach(x => s.add(x)),
      remove: (...xs) => xs.forEach(x => s.delete(x)),
      contains: x => s.has(x),
    };
  };
  const player = {classList: makeCls(['open', 'live-mode'])};
  const liveTab = {classList: makeCls(['active'])};
  const firstTab = {classList: makeCls()};
  const body = {classList: makeCls(['watching'])};
  const ctx = vm.createContext({
    document: {body},
    window: {scrollTo: (x, y) => scrolled.push([x, y])},
    byId: id => ({
      player,
      vgrid: {replaceChildren() {}},
      livep: {hidden: false},
      'tab-live': liveTab,
      tabs: {children: [firstTab, liveTab]},
    })[id] || null,
    data: {SentryClips: []},
    currentCat: 'SentryClips',
    listScroll: 320,
    watchId: 'abc',
    trafficSample: {},
    liveMode: true,
    fsIdleTimer: 0,
    closeExport() {},
    closeQ() {},
    setTrafficValue() {},
    fullscreenEl: () => null,
    closePlayback() {},
    clearTimeout() {},
    updateFullscreenButton() {},
    syncOverlayScroll() {},
    render: cat => rendered.push(cat),
  });
  vm.runInContext(fn('closePlayer'), ctx);

  // Tab-switch path: closePlayer(true) must NOT trigger redundant render or stale scroll restore.
  ctx.closePlayer(true);
  assert.deepEqual(rendered, [], 'closePlayer(true) must skip redundant old-category render');
  assert.deepEqual(scrolled, [], 'closePlayer(true) must skip stale listScroll restore');
  assert.equal(ctx.liveMode, false);
  assert.equal(body.classList.contains('watching'), false);

  // Back-button path: closePlayer() still restores currentCat and listScroll.
  player.classList.add('open', 'live-mode');
  body.classList.add('watching');
  liveTab.classList.add('active');
  ctx.liveMode = true;
  ctx.closePlayer();
  assert.deepEqual(rendered, ['SentryClips']);
  assert.deepEqual(scrolled, [[0, 320]]);
  assert.equal(firstTab.classList.contains('active'), true);
}

// 5. Scheme 2 Brand lockup (locked official logo + SentryPod subline + green upgrade arrow + Health LED + syncUpdateIndicators).
{
  const htmlAll = fs.readFileSync(path.join(__dirname, '..', 'static', 'index.html'), 'utf8');
  assert.ok(htmlAll.includes('class="brand-lockup__BRAND_DEFAULT_CLS__" id="brand-lockup"'), 'header must wrap brand title in .brand-lockup with SSR default class');
  assert.ok(htmlAll.includes('<span class="bver-brand">SentryPod</span>'), 'Scheme 2 subline must permanently include SentryPod mark');
  assert.ok(htmlAll.includes('id="bver-txt">v__APP_VER__</span>'), 'header must SSR-render version text');
  assert.ok(htmlAll.includes('class="bver-up" id="bver-up"') && htmlAll.includes('hidden><path'), 'green upgrade arrow defaults hidden');
  assert.ok(htmlAll.includes('id="sys-health-led"') && htmlAll.includes('id="health-pop" role="status" hidden'), 'header must include clickable system health LED and hidden heartbeat popover');
  assert.ok(!htmlAll.includes('id="brand-file"'), 'Settings brand tab must not allow uploading custom logo');
  assert.ok(cssAll.includes('.app-header .brand-lockup {') && cssAll.includes('flex-direction:column;'), 'brand lockup must use normal 2-line flex flow (zero absolute float)');
  assert.ok(cssAll.includes('.app-header .brand-lockup.is-default .bver-brand,'), 'default SentryPod name hides duplicate subline brand label');
  assert.ok(cssAll.includes('.app-header .bver-up[hidden] { display:none; }'), 'green upgrade arrow must enforce [hidden]{display:none}');
  assert.ok(cssAll.includes('stroke:#22c55e;') && cssAll.includes('stroke:#16a34a;'), 'upgrade arrow uses green stroke for dark/light themes');

  const mk = (extra = {}) => {
    const cls = new Set();
    return {
      hidden: false, textContent: '', title: '', attrs: {},
      classList: { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)), contains: c => cls.has(c) },
      setAttribute(k, v) { this.attrs[k] = String(v); },
      removeAttribute(k) { delete this.attrs[k]; },
      ...extra,
    };
  };
  const els = {
    gear: mk(),
    bver: mk(),
    'bver-txt': mk({ textContent: 'v26.6.4' }),
    'bver-up': mk({ hidden: true, attrs: { hidden: '' } }),
  };
  const vCtx = vm.createContext({
    document: { getElementById: id => els[id] || null },
    t: s => s,
  });
  vm.runInContext(fn('syncUpdateIndicators'), vCtx);

  vCtx.syncUpdateIndicators({ current: '26.6.4', latest: '26.6.5', has_update: true });
  assert.equal(els['bver-txt'].textContent, 'v26.6.4');
  assert.equal(els['bver-up'].hidden, false, 'green up-arrow appears when has_update=true');
  assert.equal('hidden' in els['bver-up'].attrs, false, 'SVG hidden attribute must be removed for real browsers');
  assert.equal(els.bver.classList.contains('hasupd'), true);
  assert.equal(els.gear.classList.contains('hasupd'), true);
  assert.ok(els.bver.title.includes('v26.6.5'), 'tooltip names new available version');

  vCtx.syncUpdateIndicators({ current: '26.6.5', latest: '26.6.5', has_update: false });
  assert.equal(els['bver-txt'].textContent, 'v26.6.5');
  assert.equal(els['bver-up'].hidden, true, 'green up-arrow hides when already up-to-date');
  assert.equal('hidden' in els['bver-up'].attrs, true, 'SVG hidden attribute restored when up-to-date');
  assert.equal(els.bver.classList.contains('hasupd'), false);
  assert.equal(els.gear.classList.contains('hasupd'), false);
}

console.log('PASS: overlay-open scrollbar gutter preservation, fixed traffic column width, single-pass live tab switch, and brand version badge');
