// Verify direct-manipulation draggable storage bar UI:
// 1. Unified full-width draggable bar (USB | Drive | Sentry+Saved | Natural Reserve) with 0.1 GB precision (no 400MB waste!).
// 2. Dragging Handle 3 to 100% allocates entire 113.4 GB card (free=0.0 GB) with lossless primary Apply button.
// 3. Dragging Handle 1 adjusts USB directly on the bar, anchoring Handle 2/3 and switching button to danger atomic Apply+Resize.
// 4. Pushing Handle 1 past Handle 2, Handle 2 past Handle 3, or Handle 3 left past Handle 2 preserves all invariants cleanly.
// 5. Over-quota usage displays immediate red warning state on both segment and card.
// 6. Presets (balanced / drive / sentry) fill 100% of remaining archive space with 0.1 GB precision while preserving USB size.
// 7. Clearing an input dims #storage-plan (.is-invalid) without hiding it and disables Apply.
// 8. Internal 256G Storage Edition locks 8 GB OS reserve end-cap; Split Hybrid renders independent USB & Archive bars.
// 9. TF-card standby setup states (no_card / needs_format / ready / internal / hybrid) stay intact.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'sentry-viewer.py'), 'utf8');

function fn(name) {
  const start = source.indexOf(`function ${name}(`);
  assert(start >= 0, `missing function ${name}`);
  const end = source.indexOf('\n}', start) + 2;
  assert(end > start + 2, `unterminated function ${name}`);
  return source.slice(start, end);
}

class FakeEl {
  constructor(id = '', opts = {}) {
    this.id = id;
    this.value = opts.value ?? '';
    this.checked = !!opts.checked;
    this.textContent = '';
    this.innerHTML = '';
    this.hidden = false;
    this.disabled = false;
    this.title = '';
    this.dataset = {...(opts.dataset || {})};
    this.attributes = {};
    this.style = {
      width: '', left: '', minWidth: '', transform: '', zIndex: '', flexBasis: '',
      setProperty: (k, v) => { this.style[k] = String(v); },
    };
    const classes = new Set();
    this.classList = {
      add: (...cs) => cs.forEach(c => classes.add(c)),
      remove: (...cs) => cs.forEach(c => classes.delete(c)),
      contains: c => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    };
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
}

const GiB = 1073741824;

function makeHarness() {
  const byId = new Map();
  const make = (id, opts) => { const el = new FakeEl(id, opts); byId.set(id, el); return el; };
  for (const id of [
    'storage-plan', 'storage-budget', 'storage-available', 'storage-total-label',
    'storage-summary-label', 'storage-hybrid-summary', 'storage-usb-pool-wrap',
    'storage-main-pool-head', 'storage-usb-pool-title', 'storage-usb-pool-meta',
    'storage-main-pool-title', 'storage-main-pool-meta', 'storage-os-lock',
    'storage-os-gb', 'storage-usb-os-lock', 'storage-usb-os-gb', 'storage-bar',
    'sb-handle-usb', 'sb-handle-drive', 'sb-handle-sentry', 'sb-handle-husb',
    'sb-float-usb', 'sb-float-drive', 'sb-float-sentry', 'sb-float-husb',
    'storage-free-val', 'storage-used-free', 'sb-card-usb', 'sb-card-drive', 'sb-card-sentry',
    'storage-used-usb', 'storage-used-drive', 'storage-used-sentry',
    'storage-meter-usb', 'storage-meter-drive', 'storage-meter-sentry',
    'storage-est-usb', 'storage-est-drive', 'storage-est-sentry',
    'storage-usb-impact', 'storage-drive-note', 'storage-sentry-note',
    'storage-change-summary', 'storage-save', 'storage-reset',
  ]) make(id);

  make('storage-usb', {value: '64'});
  make('storage-drive', {value: '35'});
  make('storage-sentry', {value: '4'});
  make('policy-sentry', {checked: false});
  make('policy-saved', {checked: true});
  make('policy-recent', {checked: false});

  const segs = {}, lbls = {}, usedSegs = {};
  for (const k of ['usb', 'drive', 'sentry', 'free', 'h-usb', 'h-usb-free']) {
    segs[k] = new FakeEl();
    lbls[k] = new FakeEl();
    usedSegs[k] = new FakeEl();
  }
  const presetBtns = ['balanced', 'drive', 'sentry'].map(p => new FakeEl('', {dataset: {preset: p}}));
  const usbChips = [16, 32, 64, 128].map(gb => new FakeEl('', {dataset: {usbGb: String(gb)}}));
  const msgs = [];

  const ctx = vm.createContext({
    STORAGE_DRIVE_GB_PER_HOUR: 8.5,
    STORAGE_SENTRY_GB_PER_EVENT: 1.1,
    STORAGE_PRESET_RATIOS: {balanced: 0.70, drive: 0.85, sentry: 0.40},
    storageBusyFlag: false,
    storageData: {
      usb_gib: 64,
      values: {archive_gib: 39, drive_gib: 35, free_target_gib: 10, free_min_gib: 4},
      policy: {archive_sentry: false, archive_saved: true, archive_recent: false},
      disk: {
        storage_mode: 'card',
        os_reserve_gib: 0,
        total_bytes: Math.round(114.6 * GiB),
        budget_bytes: Math.round(113.4 * GiB),
        cache_gib: 0,
        usb_used_bytes: 7.6 * GiB,
        archive_bytes: 16.7 * GiB,
        drive_bytes: 9.4 * GiB,
        free_bytes: 20.4 * GiB,
      },
    },
    t: s => s,
    storageMessage(msg) { msgs.push(msg); },
    document: {
      getElementById: id => byId.get(id) || null,
      querySelector(sel) {
        let m = /^\[data-sb-seg="([^"]+)"\]$/.exec(sel);
        if (m) return segs[m[1]] || null;
        m = /^\[data-sb-lbl="([^"]+)"\]$/.exec(sel);
        if (m) return lbls[m[1]] || null;
        m = /^\[data-sb-used="([^"]+)"\]$/.exec(sel);
        if (m) return usedSegs[m[1]] || null;
        return null;
      },
      querySelectorAll(sel) {
        if (sel === '#storage-presets .sb-preset') return presetBtns;
        if (sel === '#storage-usb-presets .sb-chip') return usbChips;
        return [];
      },
    },
    console,
  });

  vm.runInContext([
    fn('storageRound1'),
    fn('storageFmtGb'),
    fn('storageBudgetTenths'),
    fn('storagePoolInfo'),
    fn('storageReadDraft'),
    fn('storageSetDraft'),
    fn('storagePresetValues'),
    fn('storageApplyPreset'),
    fn('storagePickUsb'),
    fn('storageResetDraft'),
    fn('storageFmtHours'),
    fn('storageMoveHandle'),
    fn('storageRenderAllocation'),
  ].join('\n'), ctx);

  return {ctx, byId, segs, lbls, usedSegs, presetBtns, usbChips, msgs};
}

// 1. Live 114.6G/113.4G TF card initial render: natural 10.4 GB right-side reserve, over-quota Sentry warning, clean Apply disabled!
{
  const {ctx, byId, segs, lbls, usbChips} = makeHarness();
  ctx.storageRenderAllocation();

  assert.equal(byId.get('storage-available').textContent, '113.4');
  assert.equal(byId.get('storage-free-val').textContent, '10.4', 'natural leftover = 113.4 - 64 - 35 - 4 = 10.4 GB');
  assert.equal(byId.get('storage-os-lock').hidden, true, 'TF card has NO 8 GB OS lock');
  assert.equal(segs.sentry.classList.contains('is-over'), true, '7.3 GB used > 4 GB cap triggers over-quota warning');
  assert.equal(byId.get('sb-card-sentry').classList.contains('is-warn'), true);
  assert.match(byId.get('storage-sentry-note').textContent, /超出配额 3\.3 GB/);
  assert.equal(byId.get('storage-save').disabled, true, 'Apply disabled when unchanged');
  assert.equal(byId.get('storage-reset').disabled, true, 'Reset disabled when unchanged');
  assert.equal(usbChips[2].classList.contains('on'), true, '64G chip active');
  assert.equal(usbChips[3].disabled, true, '128G chip disabled on 113.4 GB card');
  assert.match(lbls.usb.textContent, /U 盘 64 GB/);
}

// 2. Drag Handle 3 all the way right -> 100% allocated (14.4 GB Sentry/Saved, 0.0 GB leftover -> NO 400 MB wasted!)
{
  const {ctx, byId, segs} = makeHarness();
  ctx.storageRenderAllocation();
  ctx.storageMoveHandle('sentry', 113.0, true); // within magnetic snap to 113.4 edge!
  assert.equal(byId.get('storage-usb').value, '64');
  assert.equal(byId.get('storage-drive').value, '35');
  assert.equal(byId.get('storage-sentry').value, '14.4');
  assert.equal(byId.get('storage-free-val').textContent, '0.0', '0.4 GB (400MB) is completely usable!');
  assert.equal(segs.sentry.classList.contains('is-over'), false, '7.3 GB <= 14.4 GB clears warning');
  assert.equal(byId.get('storage-save').disabled, false);
  assert.equal(byId.get('storage-save').textContent, '应用分配');
  assert.equal(byId.get('storage-save').classList.contains('primary'), true);
  assert.match(byId.get('storage-change-summary').textContent, /无损保存.*哨兵\/手动 4→14\.4 GB/);
}

// 3. Drag Handle 1 left (64 -> 32): Drive expands to 67 GB, Handle 2 & 3 stay anchored, Apply switches to danger atomic mode!
{
  const {ctx, byId} = makeHarness();
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-usb-impact').hidden, false, 'fixed note slot must stay visible to avoid vertical layout shift');
  assert.equal(byId.get('storage-drive-note').hidden, false, 'fixed drive note slot must stay visible');
  assert.equal(byId.get('storage-sentry-note').hidden, false, 'fixed sentry note slot must stay visible');
  ctx.storageMoveHandle('usb', 32, false);
  assert.equal(byId.get('storage-usb').value, '32');
  assert.equal(byId.get('storage-drive').value, '67');
  assert.equal(byId.get('storage-sentry').value, '4');
  assert.equal(byId.get('storage-free-val').textContent, '10.4');
  assert.equal(byId.get('storage-save').disabled, false);
  assert.equal(byId.get('storage-save').textContent, '清空 U 盘并应用分配');
  assert.equal(byId.get('storage-save').classList.contains('danger-solid'), true);
  assert.equal(byId.get('storage-usb-impact').hidden, false);
  assert.match(byId.get('storage-usb-impact').textContent, /缩小 32 GB.*清空 U 盘/);

  // Pushing Handle 1 far right past Handle 2 keeps Drive >= 1 GB and stays valid!
  ctx.storageMoveHandle('usb', 110, false);
  assert.equal(byId.get('storage-usb').value, '110');
  assert.equal(byId.get('storage-drive').value, '1');
  assert.equal(byId.get('storage-sentry').value, '0');
  assert.equal(byId.get('storage-budget').dataset.error, 'false');

  // Reset restores server state cleanly
  ctx.storageResetDraft();
  assert.equal(byId.get('storage-usb').value, '64');
  assert.equal(byId.get('storage-drive').value, '35');
  assert.equal(byId.get('storage-sentry').value, '4');
  assert.equal(byId.get('storage-save').disabled, true);
}

// 4. Drag Handle 2 past Handle 3 (expands Drive, collapses Sentry to 0); drag Handle 3 left past Handle 2 (carves reserve)
{
  const {ctx, byId} = makeHarness();
  ctx.storageRenderAllocation();
  ctx.storageMoveHandle('drive', 108.4, false); // c2 = 108.4 > c3 (103) -> c3 pushed to 108.4
  assert.equal(byId.get('storage-drive').value, '44.4');
  assert.equal(byId.get('storage-sentry').value, '0');
  assert.equal(byId.get('storage-free-val').textContent, '5.0');

  ctx.storageMoveHandle('sentry', 90.0, false); // c3 = 90 < c2 (108.4) -> pushes c2 to 90!
  assert.equal(byId.get('storage-drive').value, '26');
  assert.equal(byId.get('storage-sentry').value, '0');
  assert.equal(byId.get('storage-free-val').textContent, '23.4');
}

// 5. Presets fill 100% of remaining archive space with 0.1 GB precision without touching USB; USB chip trims gracefully
{
  const {ctx, byId, presetBtns} = makeHarness();
  ctx.storageApplyPreset('balanced'); // 49.4 archive * 0.70 -> drive 34.5, sentry 14.9
  assert.equal(byId.get('storage-usb').value, '64');
  assert.equal(byId.get('storage-drive').value, '34.5');
  assert.equal(byId.get('storage-sentry').value, '14.9');
  assert.equal(byId.get('storage-free-val').textContent, '0.0');
  assert.equal(presetBtns[0].classList.contains('on'), true);

  // Clicking 32G chip frees 32G; clicking 64G after expanding archive trims overflow cleanly without error
  ctx.storagePickUsb(32);
  ctx.storageApplyPreset('drive');
  ctx.storagePickUsb(64);
  assert.equal(byId.get('storage-budget').dataset.error, 'false');
  assert.equal(byId.get('storage-usb').value, '64');
}

// 6. Clearing an input dims #storage-plan (.is-invalid) WITHOUT hiding it and disables Apply
{
  const {ctx, byId} = makeHarness();
  byId.get('storage-drive').value = '';
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-plan').hidden, false);
  assert.equal(byId.get('storage-plan').classList.contains('is-invalid'), true);
  assert.equal(byId.get('storage-budget').dataset.error, 'true');
  assert.equal(byId.get('storage-save').disabled, true);
}

// 7. Internal 256G Storage Edition locks 8 GB OS reserve end-cap; Split Hybrid renders TWO independent draggable bars!
{
  const {ctx, byId, usbChips} = makeHarness();
  ctx.storageData = {
    usb_gib: 64,
    values: {archive_gib: 128, drive_gib: 80, free_target_gib: 0, free_min_gib: 0},
    policy: {archive_sentry: true, archive_saved: true, archive_recent: false},
    disk: {
      storage_mode: 'internal', os_reserve_gib: 8,
      total_bytes: 207 * GiB, budget_bytes: 192 * GiB,
      usb_used_bytes: 10 * GiB, archive_bytes: 20 * GiB, drive_bytes: 10 * GiB, free_bytes: 170 * GiB,
    },
  };
  ctx.storageSetDraft(64, 80, 48);
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-os-lock').hidden, false, 'internal eMMC must display locked 8 GB OS reserve');
  assert.equal(byId.get('storage-os-gb').textContent, '8');
  assert.equal(usbChips[3].disabled, false, '128G chip enabled on 192 GB internal pool');

  // Split hybrid: USB on internal (192G + 8G OS lock), Archive on TF card (118.4G, no OS lock)
  ctx.storageData = {
    usb_gib: 64,
    values: {archive_gib: 100, drive_gib: 60, free_target_gib: 0, free_min_gib: 0},
    policy: {archive_sentry: true, archive_saved: true, archive_recent: false},
    disk: {
      storage_mode: 'hybrid',
      roles: {img: 'internal', archive: 'card', cache: 'internal'},
      split_img_archive: true,
      os_reserve_gib: 8,
      total_bytes: 120 * GiB, budget_bytes: Math.round(118.4 * GiB),
      usb_used_bytes: 10 * GiB, archive_bytes: 20 * GiB, drive_bytes: 10 * GiB, free_bytes: 98 * GiB,
      pools: {
        internal: {budget_bytes: 192 * GiB, os_reserve_gib: 8, cache_gib: 0},
        card: {budget_bytes: Math.round(118.4 * GiB), os_reserve_gib: 0, cache_gib: 0},
      },
    },
  };
  ctx.storageSetDraft(128, 60, 58.4);
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-usb-pool-wrap').hidden, false, 'split hybrid shows independent USB bar');
  assert.equal(byId.get('storage-usb-os-lock').hidden, false, 'internal USB pool shows 8 GB OS lock');
  assert.equal(byId.get('storage-os-lock').hidden, true, 'TF card archive pool has no OS lock');
  assert.equal(byId.get('sb-handle-usb').hidden, true, 'main bar hides USB handle in split hybrid');
  assert.equal(byId.get('storage-budget').dataset.error, 'false');
  ctx.storageMoveHandle('husb', 96, false);
  assert.equal(byId.get('storage-usb').value, '96');
  assert.equal(byId.get('storage-drive').value, '60', 'moving independent USB handle does not disturb archive bar');
}

// 8. TF-card standby & multi-storage card bar states stay intact
{
  const byId = new Map();
  const make = id => {
    const el = new FakeEl(id);
    el.children = [];
    el.appendChild = c => el.children.push(c);
    byId.set(id, el);
    return el;
  };
  for (const id of ['storage-card-setup', 'storage-ready-body', 'storage-plan', 'storage-card-bar',
    'storage-card-bar-title', 'storage-card-bar-text', 'storage-card-bar-btn',
    'scs-heading', 'scs-desc', 'scs-list', 'scs-scan-btn', 'scs-job']) make(id);
  const ctx = vm.createContext({
    storageCardPresets: {},
    storageTimer: null,
    esc: s => String(s == null ? '' : s).replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c])),
    setTimeout: () => 1,
    storagePoll: () => {},
    document: {getElementById: id => byId.get(id) || null, createElement: () => new FakeEl()},
  });
  vm.runInContext([fn('storageRenderCardBar'), fn('storagePresetHtml'), fn('storageRenderCardSetup')].join('\n'), ctx);

  assert.equal(ctx.storageRenderCardSetup({
    ready: false, job: {state: 'idle'}, card: {state: 'no_card', cards: [], mountpoint: '/mnt/mmc'},
  }), true);
  assert.equal(byId.get('storage-card-setup').hidden, false);
  assert.equal(byId.get('storage-ready-body').hidden, true);

  assert.equal(ctx.storageRenderCardSetup({
    ready: true, job: {state: 'idle'},
    card: {ready: true, storage_mode: 'internal', size_gib: 207.0, fstype: 'ext4', mountpoint: '/opt/tesla-sentry/data', os_reserve_gib: 8},
  }), false);
  assert.equal(byId.get('storage-card-bar-title').textContent, '机身内部存储');
  assert.match(byId.get('storage-card-bar-text').textContent, /系统保留 8 GB/);
}

// 9. Zero-layout-shift CSS guardrails: hidden flex headers stay hidden, note/budget/message slots keep fixed single-line height
{
  assert.match(source, /\.sb-pool-label\[hidden\][^{]*\{[^}]*display:none/);
  assert.match(source, /\.sb-zone-note\s*\{[^}]*height:20px/);
  assert.match(source, /\.sb-budget-row\s*\{[^}]*height:20px/);
  assert.match(source, /\.sb-change-summary\s*\{[^}]*height:20px/);
  assert.match(source, /\.sb-action-info #storage-msg\s*\{[^}]*height:18px/);
}

console.log('PASS: direct-manipulation draggable bar, 0.1 GB precision, handle physics, presets, atomic USB apply, internal 8G OS lock, split hybrid, zero-layout-shift slots, and card standby');
