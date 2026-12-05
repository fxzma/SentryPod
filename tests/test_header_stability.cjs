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

// 3b. Mobile portrait status strip aligns flush with header/card edges and tightens fixed slots without layout shift.
for (const rule of [
  '.app-header #gear { margin-inline-end:-8px; }',
  '.player .pscroll { padding:8px 12px max(14px,env(safe-area-inset-bottom)); gap:8px; }',
  'justify-content:space-between; gap:2px 8px;',
  '.system-readings { --number-width:3.05ch; --fraction-width:1.3ch; --compact-digits:2; }',
  '.play-traffic { --number-width:3.85ch; --fraction-width:2.25ch; --compact-digits:1.85; gap:2px 7px; }',
  '.system-status strong.is-empty > :first-child { text-align:center; margin-inline-start:0; }',
  '.system-readings,.play-traffic { width:100%; justify-content:space-between; }',
]) {
  assert(cssAll.includes(rule), `missing mobile status alignment/slot CSS rule: ${rule}`);
}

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

console.log('PASS: overlay-open scrollbar gutter preservation, fixed traffic column width, and single-pass live tab switch');
