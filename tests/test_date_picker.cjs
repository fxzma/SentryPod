// Verify built-in cross-platform calendar picker modal (#dpick-modal):
// works without showPicker()/hidden input[type=date] hacks on iOS/WeChat WebViews,
// highlights days with recordings, disables future dates, navigates months, and updates dateFilter.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
const cssSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.css'), 'utf8');

function fn(name) {
  const start = source.indexOf(`function ${name}(`);
  assert(start >= 0, `missing function ${name}`);
  const end = source.indexOf('\n}', start) + 2;
  assert(end > start + 2, `unterminated function ${name}`);
  return source.slice(start, end);
}

class FakeEl {
  constructor(tag = 'div', id = '') {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.textContent = '';
    this.className = '';
    this.dataset = {};
    this.attributes = {};
    this.children = [];
    this.disabled = false;
    this.title = '';
    const classes = new Set();
    this.classList = {
      add: (...cs) => cs.forEach(c => classes.add(c)),
      remove: (...cs) => cs.forEach(c => classes.delete(c)),
      contains: c => classes.has(c),
    };
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  replaceChildren(...nodes) { this.children = nodes; }
}

function makeHarness() {
  const nodes = new Map();
  for (const id of ['dpick-modal', 'dpick-month', 'dpick-days', 'dpick-next', 'dpick-prev', 'dpick-wk', 'dpick-all', 'dpick-today', 'dpick-cancel']) {
    nodes.set(id, new FakeEl('div', id));
  }
  const setDateCalls = [];
  const RealDate = Date;
  // Freeze "today" to 2026-11-27 13:45 local time.
  class FixedDate extends RealDate {
    constructor(...args) {
      if (args.length === 0) super(2026, 10, 27, 13, 45, 0);
      else super(...args);
    }
  }
  const ctx = vm.createContext({
    Date: FixedDate,
    Intl,
    LANG: 'zh',
    t: s => s,
    currentCat: 'SentryClips',
    dateFilter: 'all',
    dpickYear: 0,
    dpickMonth: 0,
    data: {
      SentryClips: [
        {name: '2026-11-25_12-52-28', reason: 'aware'},
        {name: '2026-11-26_21-18-52', reason: 'aware'},
        {name: '2026-11-24_10-19-48', reason: 'door'},
        {name: '2026-10-15_09-00-00', reason: 'aware'},
      ],
    },
    dateOf: ev => ev.name.slice(0, 10),
    matchReason: (_cat, ev) => ev.reason === 'aware',
    setDate(k) { setDateCalls.push(k); ctx.dateFilter = k; },
    document: {
      getElementById: id => nodes.get(id) || null,
      createElement: tag => new FakeEl(tag),
    },
    console,
  });
  vm.runInContext([
    fn('localDayKey'),
    fn('renderDatePicker'),
    fn('pickDate'),
    fn('closeDatePicker'),
    fn('stepDatePicker'),
    fn('selectPickedDate'),
  ].join('\n'), ctx);
  return {ctx, nodes, setDateCalls};
}

// 1. Opening pickDate() shows modal on current month (2026年11月), marks recordings, disables future dates & next button.
{
  const {ctx, nodes, setDateCalls} = makeHarness();
  ctx.pickDate();
  assert.equal(nodes.get('dpick-modal').classList.contains('open'), true, 'pickDate must open #dpick-modal');
  assert.equal(nodes.get('dpick-month').textContent, '2026年11月');
  assert.equal(nodes.get('dpick-next').disabled, true, 'next-month button must be disabled at current month');

  const dayBtns = nodes.get('dpick-days').children.filter(n => n.tagName === 'BUTTON');
  assert.equal(dayBtns.length, 30, 'Nov 2026 has 30 days');
  const byDay = Object.fromEntries(dayBtns.map(b => [b.dataset.day, b]));
  assert.equal(byDay['2026-11-25'].classList.contains('has-rec'), true, 'matched recording day gets .has-rec dot');
  assert.equal(byDay['2026-11-24'].classList.contains('has-other'), true, 'other-reason recording day gets .has-other dot');
  assert.equal(byDay['2026-11-27'].classList.contains('today'), true, 'today gets .today outline');
  assert.equal(byDay['2026-11-27'].disabled, false, 'today is selectable');
  assert.equal(byDay['2026-11-28'].disabled, true, 'future dates must be disabled');
  assert.equal(byDay['2026-11-30'].disabled, true, 'future dates must be disabled');

  // 2. Step back one month -> 2026年10月, next button enabled, Oct 15 marked has-rec.
  ctx.stepDatePicker(-1);
  assert.equal(nodes.get('dpick-month').textContent, '2026年10月');
  assert.equal(nodes.get('dpick-next').disabled, false, 'previous month enables next-month button');
  const octBtns = Object.fromEntries(
    nodes.get('dpick-days').children.filter(n => n.tagName === 'BUTTON').map(b => [b.dataset.day, b])
  );
  assert.equal(octBtns['2026-10-15'].classList.contains('has-rec'), true);
  assert.equal(octBtns['2026-10-31'].disabled, false);

  // Clicking Oct 15 sets dateFilter and closes modal.
  octBtns['2026-10-15'].onclick();
  assert.deepEqual(setDateCalls, ['2026-10-15']);
  assert.equal(nodes.get('dpick-modal').classList.contains('open'), false);

  // 3. Re-opening pickDate() while dateFilter='2026-10-15' opens directly on 2026年10月 with Oct 15 selected!
  ctx.pickDate();
  assert.equal(nodes.get('dpick-month').textContent, '2026年10月');
  const octReopen = Object.fromEntries(
    nodes.get('dpick-days').children.filter(n => n.tagName === 'BUTTON').map(b => [b.dataset.day, b])
  );
  assert.equal(octReopen['2026-10-15'].classList.contains('selected'), true);
  assert.equal(octReopen['2026-10-15'].attributes['aria-pressed'], 'true');

  // Stepping forward clamps at current month (cannot advance into Dec 2026).
  ctx.stepDatePicker(1);
  assert.equal(nodes.get('dpick-month').textContent, '2026年11月');
  ctx.stepDatePicker(1);
  assert.equal(nodes.get('dpick-month').textContent, '2026年11月', 'cannot step past current month');

  // 4. Quick actions: 'today' and 'all'.
  ctx.selectPickedDate('today');
  assert.equal(setDateCalls.at(-1), '2026-11-27');
  assert.equal(nodes.get('dpick-modal').classList.contains('open'), false);
  ctx.pickDate();
  ctx.selectPickedDate('all');
  assert.equal(setDateCalls.at(-1), 'all');
  assert.equal(nodes.get('dpick-modal').classList.contains('open'), false);
}

// 5. CSS regression guard: mobile <= 640px -webkit-mask-image must be cleared on .library-filters .filters
//    so the right chevron of date/reason <select> is never faded out on iOS WebKit.
assert.match(
  cssSource,
  /\.library-filters \.filters \{[^}]*-webkit-mask-image:none;\s*mask-image:none;/,
  '.library-filters .filters must clear -webkit-mask-image for iOS WebKit'
);

console.log('PASS: built-in calendar picker modal, recording dots, future-date guard, month stepping, and iOS mask reset');
