const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'sentry-viewer.py'), 'utf8');

function fn(name) {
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

// 0. Source must not re-introduce centered "此时段无画面" overlay in playback UI
assert.equal(source.includes('此时段无画面'), false, 'centered "此时段无画面" overlay must be removed');

function makeElement(tag) {
  const classes = new Set();
  const children = [];
  const el = {
    tagName: tag.toUpperCase(),
    className: '',
    dataset: {},
    textContent: '',
    hidden: false,
    children,
    classList: {
      add: (...cs) => cs.forEach(c => classes.add(c)),
      remove: (...cs) => cs.forEach(c => classes.delete(c)),
      contains: c => classes.has(c),
    },
    append(...nodes) { children.push(...nodes); },
    prepend(...nodes) { children.unshift(...nodes); },
    addEventListener() {},
    removeEventListener() {},
    setAttribute() {},
    getAttribute() { return ''; },
  };
  return el;
}

// 1. mountCell with missing file or offset >= duration must NOT display overlay or text
{
  const ctx = vm.createContext({
    document: { createElement: makeElement },
    camSel: 'all',
    camLabel: c => c,
    setCam() {},
    console,
  });
  vm.runInContext(fn('mountCell'), ctx);

  const missingCell = ctx.mountCell('left_repeater', null, null, 12, 1);
  const status1 = missingCell.children.find(c => c.className === 'cload');
  assert.equal(status1.hidden, true, 'missing camera cell must keep .cload hidden');
  assert.equal(status1.textContent, '', 'missing camera cell must not render centered prompt');

  const pastCell = ctx.mountCell('front', { url: '/v/f.mp4', duration: 55 }, null, 58, 1);
  const status2 = pastCell.children.find(c => c.className === 'cload');
  assert.equal(status2.hidden, true, 'past-duration cell must keep .cload hidden');
  assert.equal(status2.textContent, '', 'past-duration cell must not render centered prompt');
}

// 2. Single-cam early onended immediately skips missing tail to next playable clip (skipping clips lacking camSel)
{
  const shown = [];
  let clip0Front = null;
  const ctx = vm.createContext({
    document: { createElement: makeElement },
    curClips: [
      { key: 'c0', start: 0, length: 60, vids: [{ cam: 'front', url: '/0-f.mp4', duration: 54 }, { cam: 'back', url: '/0-b.mp4', duration: 60 }] },
      { key: 'c1', start: 60, length: 60, vids: [{ cam: 'back', url: '/1-b.mp4', duration: 60 }] }, // front missing!
      { key: 'c2', start: 120, length: 60, vids: [{ cam: 'front', url: '/2-f.mp4', duration: 60 }, { cam: 'back', url: '/2-b.mp4', duration: 60 }] },
    ],
    curClipIx: 0,
    camSel: 'front',
    curQ: 'orig',
    watchId: 'w1',
    baseRate: 1,
    renderId: 1,
    wantedPlay: true,
    editingSeek: false,
    liveMode: false,
    followLatest: false,
    atEnd: false,
    clipOffset: 54,
    lastTick: 0,
    clockVideo: null,
    videoTimes: new WeakMap(),
    AbortController,
    clipRequest: new AbortController(),
    performance: { now: () => 1000 },
    camLabel: c => c,
    currentClip: () => ctx.curClips[ctx.curClipIx],
    activeVideos: () => clip0Front ? [clip0Front] : [],
    makeVideo() {
      const v = makeElement('video');
      v.duration = 54;
      v.currentTime = 54;
      v.ended = false;
      v.paused = false;
      v.readyState = 4;
      v.pause = () => { v.paused = true; };
      return v;
    },
    setTimeout: () => 1,
    clearTimeout() {},
    updateBufferedTimeline() {},
    updateControls() {},
    updateHud() {},
    prepareNext() {},
    syncOverview: () => true,
    tryPlay() {},
    showClip(ix, offset, continuous) {
      shown.push({ ix, offset, continuous });
      ctx.curClipIx = ix;
      ctx.clipOffset = offset;
    },
    console,
  });
  vm.runInContext(`
    ${source.match(/^const videoDuration = .+;$/m)[0]}
    ${['clipPlayableFiles', 'clipPlayableEnd', 'findPlayableClip', 'resolvePlayableTarget', 'mountCell', 'advanceClip', 'tick'].map(fn).join('\n')}
  `, ctx);

  const cell = ctx.mountCell('front', ctx.curClips[0].vids[0], null, 50, 1);
  clip0Front = cell.children.find(c => c.tagName === 'VIDEO');
  const status = cell.children.find(c => c.className === 'cload');
  status.hidden = false;
  status.textContent = '缓冲中…';

  // Camera ends early at 54s inside a 60s clip -> must hide status and skip clip 1 (missing front) directly to clip 2!
  clip0Front.ended = true;
  clip0Front.onended();

  assert.equal(status.hidden, true, 'early onended must hide .cload instead of darkening screen');
  assert.notEqual(status.textContent, '此时段无画面');
  assert.deepEqual(shown, [{ ix: 2, offset: 0, continuous: true }], 'must immediately skip tail and missing clip 1 straight to clip 2');
}

// 3. 4-cam overview early onended on 1 camera keeps quiet without advancing while peers still play
{
  const shown = [];
  const vFront = { dataset: { cam: 'front' }, duration: 54, currentTime: 54, ended: true, paused: true, readyState: 4, playbackRate: 1 };
  const vBack = { dataset: { cam: 'back' }, duration: 60, currentTime: 54.2, ended: false, paused: false, readyState: 4, playbackRate: 1 };
  const vt = new WeakMap([[vBack, 54.1]]);
  const ctx = vm.createContext({
    curClips: [
      { key: 'c0', start: 0, length: 60, vids: [{ cam: 'front', duration: 54 }, { cam: 'back', duration: 60 }] },
      { key: 'c1', start: 60, length: 60, vids: [{ cam: 'front', duration: 60 }, { cam: 'back', duration: 60 }] },
    ],
    curClipIx: 0,
    camSel: 'all',
    baseRate: 1,
    wantedPlay: true,
    editingSeek: false,
    liveMode: false,
    followLatest: false,
    atEnd: false,
    clipOffset: 54.1,
    lastTick: 900,
    clockVideo: vBack,
    videoTimes: vt,
    performance: { now: () => 1000 },
    currentClip: () => ctx.curClips[ctx.curClipIx],
    activeVideos: () => [vFront, vBack],
    syncOverview: () => true,
    tryPlay() {},
    prepareNext() {},
    updateControls() {},
    updateHud() {},
    showClip(ix, offset, continuous) { shown.push({ ix, offset, continuous }); },
    console,
  });
  vm.runInContext(`
    ${source.match(/^const videoDuration = .+;$/m)[0]}
    ${['clipPlayableFiles', 'clipPlayableEnd', 'findPlayableClip', 'resolvePlayableTarget', 'advanceClip', 'tick'].map(fn).join('\n')}
  `, ctx);

  ctx.tick();
  assert.equal(shown.length, 0, 'overview must keep playing remaining cameras when only 1 camera ended early');

  // Once back also finishes at 59.4s (< 60s), tick() must advance immediately without waiting 0.6s
  vBack.ended = true;
  vBack.currentTime = 59.4;
  ctx.tick();
  assert.deepEqual(shown, [{ ix: 1, offset: 0, continuous: true }], 'overview advances immediately once all cameras end');
}

// 4. resolvePlayableTarget skips missing clips forward and backward cleanly
{
  const ctx = vm.createContext({
    curClips: [
      { key: 'c0', start: 0, length: 60, vids: [{ cam: 'front', duration: 55 }, { cam: 'back', duration: 60 }] },
      { key: 'c1', start: 60, length: 60, vids: [{ cam: 'back', duration: 60 }] },
      { key: 'c2', start: 120, length: 60, vids: [{ cam: 'front', duration: 60 }, { cam: 'back', duration: 60 }] },
    ],
    camSel: 'front',
    console,
  });
  vm.runInContext(`
    ${source.match(/^const videoDuration = .+;$/m)[0]}
    ${['clipPlayableFiles', 'clipPlayableEnd', 'findPlayableClip', 'resolvePlayableTarget'].map(fn).join('\n')}
  `, ctx);

  // Seeking forward into clip 0's dead tail (57s >= 55s) skips clip 1 and lands on clip 2 @ 0s
  assert.deepEqual({ ...ctx.resolvePlayableTarget(0, 57, 1) }, { ix: 2, offset: 0 });
  // Seeking forward into missing clip 1 lands on clip 2 @ 0s
  assert.deepEqual({ ...ctx.resolvePlayableTarget(1, 20, 1) }, { ix: 2, offset: 0 });
  // Seeking backward into missing clip 1 lands on clip 0's playable tail (54.9s)
  assert.deepEqual({ ...ctx.resolvePlayableTarget(1, 20, -1) }, { ix: 0, offset: 54.9 });
  // Seeking backward into clip 0's dead tail (57s >= 55s) clamps to 54.9s
  assert.deepEqual({ ...ctx.resolvePlayableTarget(0, 57, -1) }, { ix: 0, offset: 54.9 });
}

// 5. Live mode waiting for an arriving camera (videos=[]) must NOT prematurely mark atEnd when no newer clip exists
{
  let advanced = false;
  const ctx = vm.createContext({
    curClips: [{ key: 'c0', start: 0, length: 60, vids: [{ cam: 'front', duration: 60 }] }],
    curClipIx: 0,
    camSel: 'back',
    baseRate: 1,
    wantedPlay: true,
    editingSeek: false,
    liveMode: true,
    followLatest: true,
    atEnd: false,
    clipOffset: 0,
    lastTick: 900,
    clockVideo: null,
    videoTimes: new WeakMap(),
    performance: { now: () => 1000 },
    currentClip: () => ctx.curClips[0],
    activeVideos: () => [],
    syncOverview: () => true,
    tryPlay() {},
    prepareNext() {},
    updateControls() {},
    updateHud() {},
    advanceClip() { advanced = true; },
    console,
  });
  vm.runInContext(`
    ${source.match(/^const videoDuration = .+;$/m)[0]}
    ${['clipPlayableFiles', 'clipPlayableEnd', 'findPlayableClip', 'resolvePlayableTarget', 'tick'].map(fn).join('\n')}
  `, ctx);

  ctx.tick();
  assert.equal(advanced, false, 'live mode must wait quietly for pending camera when on latest clip');
}

console.log('PASS: missing video auto-skip and black overlay removal');
