// Verify two-zone direct-manipulation draggable storage bar UI:
// 1. Clean 2-zone draggable bar (USB | Archive | Natural Reserve) with 0.1 GB precision (no Sentry/Saved sub-split, no policy switches!).
// 2. Dragging Handle 2 to 100% allocates entire 113.4 GB card (free=0.0 GB) with lossless primary Apply button.
// 3. Dragging Handle 1 adjusts USB directly on the bar, anchoring Handle 2 and switching button to danger atomic Apply+Resize.
// 4. Pushing Handle 1 right keeps Archive >= 1 GB cleanly; locked usage readout & over-quota warnings display clearly.
// 5. Fill-archive button fills 100% of remaining space with 0.1 GB precision while preserving USB size.
// 6. Clearing an input dims #storage-plan (.is-invalid) without hiding it and disables Apply.
// 7. Internal 256G Storage Edition locks 8 GB OS reserve end-cap; Split Hybrid renders independent USB & Archive bars.
// 8. TF-card standby setup states (no_card / needs_format / ready / internal / hybrid) stay intact.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.js'), 'utf8');
const cssSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'app.css'), 'utf8');
const htmlSource = fs.readFileSync(path.join(__dirname, '..', 'static', 'index.html'), 'utf8');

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
    'sb-handle-usb', 'sb-handle-archive', 'sb-handle-husb',
    'sb-float-usb', 'sb-float-archive', 'sb-float-husb',
    'storage-free-val', 'storage-used-free', 'sb-card-usb', 'sb-card-archive',
    'storage-used-usb', 'storage-used-archive',
    'storage-meter-usb', 'storage-meter-archive',
    'storage-est-usb', 'storage-est-archive',
    'storage-usb-impact', 'storage-archive-note',
    'storage-fill-archive',
    'storage-change-summary', 'storage-save', 'storage-reset',
  ]) make(id);

  make('storage-usb', {value: '64'});
  make('storage-archive', {value: '39'});

  const segs = {}, lbls = {}, usedSegs = {};
  for (const k of ['usb', 'archive', 'free', 'h-usb', 'h-usb-free']) {
    segs[k] = new FakeEl();
    lbls[k] = new FakeEl();
    usedSegs[k] = new FakeEl();
  }
  const usbChips = [16, 32, 64, 128].map(gb => new FakeEl('', {dataset: {usbGb: String(gb)}}));
  const msgs = [];

  const ctx = vm.createContext({
    STORAGE_DRIVE_GB_PER_HOUR: 8.5,
    STORAGE_MAX_USB_GIB: 2047,
    storageBusyFlag: false,
    storageData: {
      usb_gib: 64,
      values: {archive_gib: 39, drive_gib: 39, free_target_gib: 0, free_min_gib: 0},
      disk: {
        storage_mode: 'card',
        os_reserve_gib: 0,
        total_bytes: Math.round(114.6 * GiB),
        budget_bytes: Math.round(113.4 * GiB),
        cache_gib: 0,
        usb_used_bytes: 7.6 * GiB,
        archive_bytes: 16.7 * GiB,
        drive_bytes: 14.1 * GiB,
        locked_bytes: 2.6 * GiB,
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
    fn('storageFillArchive'),
    fn('storagePickUsb'),
    fn('storageResetDraft'),
    fn('storageFmtHours'),
    fn('storageMoveHandle'),
    fn('storageRenderAllocation'),
  ].join('\n'), ctx);

  return {ctx, byId, segs, lbls, usedSegs, usbChips, msgs};
}

// 1. Live 114.6G/113.4G TF card initial render: 2 zones (USB + Archive + natural 10.4 GB reserve), locked readout, Apply disabled
{
  const {ctx, byId, segs, lbls, usbChips} = makeHarness();
  ctx.storageRenderAllocation();

  assert.equal(byId.get('storage-available').textContent, '113.4');
  assert.equal(byId.get('storage-free-val').textContent, '10.4', 'natural leftover = 113.4 - 64 - 39 = 10.4 GB');
  assert.equal(byId.get('storage-os-lock').hidden, true, 'TF card has NO 8 GB OS lock');
  assert.equal(segs.archive.classList.contains('is-over'), false);
  assert.match(byId.get('storage-est-archive').textContent, /含已锁定 2\.6 GB/);
  assert.equal(byId.get('storage-save').disabled, true, 'Apply disabled when unchanged');
  assert.equal(byId.get('storage-reset').disabled, true, 'Reset disabled when unchanged');
  assert.equal(usbChips[2].classList.contains('on'), true, '64G chip active');
  assert.equal(usbChips[3].disabled, true, '128G chip disabled on 113.4 GB card');
  assert.match(lbls.usb.textContent, /U 盘 64 GB/);
  assert.match(lbls.archive.textContent, /归档区 39 GB/);
}

// 2. Drag Handle 2 all the way right -> 100% allocated (49.4 GB Archive, 0.0 GB leftover -> NO stranded MB!)
{
  const {ctx, byId} = makeHarness();
  ctx.storageRenderAllocation();
  ctx.storageMoveHandle('archive', 113.0, true); // magnetic snap to 113.4 edge
  assert.equal(byId.get('storage-usb').value, '64');
  assert.equal(byId.get('storage-archive').value, '49.4');
  assert.equal(byId.get('storage-free-val').textContent, '0.0', '0.4 GB is completely usable');
  assert.equal(byId.get('storage-fill-archive').classList.contains('on'), true);
  assert.equal(byId.get('storage-save').disabled, false);
  assert.equal(byId.get('storage-save').textContent, '应用分配');
  assert.equal(byId.get('storage-save').classList.contains('primary'), true);
  assert.match(byId.get('storage-change-summary').textContent, /无损保存.*归档区 39→49\.4 GB/);
}

// 3. Drag Handle 1 left (64 -> 32): Archive expands to 71 GB (c2 anchored at 103), Apply switches to danger atomic mode!
{
  const {ctx, byId} = makeHarness();
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-usb-impact').hidden, false, 'fixed note slot stays visible');
  assert.equal(byId.get('storage-archive-note').hidden, false, 'fixed archive note slot stays visible');
  ctx.storageMoveHandle('usb', 32, false);
  assert.equal(byId.get('storage-usb').value, '32');
  assert.equal(byId.get('storage-archive').value, '71');
  assert.equal(byId.get('storage-free-val').textContent, '10.4');
  assert.equal(byId.get('storage-save').disabled, false);
  assert.equal(byId.get('storage-save').textContent, '清空 U 盘并应用分配');
  assert.equal(byId.get('storage-save').classList.contains('danger-solid'), true);
  assert.match(byId.get('storage-usb-impact').textContent, /缩小 32 GB.*未锁定 U 盘录像将被删除/);

  // Pushing Handle 1 far right keeps Archive >= 1 GB and stays valid
  ctx.storageMoveHandle('usb', 110, false);
  assert.equal(byId.get('storage-usb').value, '110');
  assert.equal(byId.get('storage-archive').value, '1');
  assert.equal(byId.get('storage-budget').dataset.error, 'false');

  // Reset restores server state cleanly
  ctx.storageResetDraft();
  assert.equal(byId.get('storage-usb').value, '64');
  assert.equal(byId.get('storage-archive').value, '39');
  assert.equal(byId.get('storage-save').disabled, true);
}

// 4. Shrinking Archive below actual usage triggers over-quota red warning; shrinking below locked_bytes warns specifically
{
  const {ctx, byId, segs} = makeHarness();
  ctx.storageRenderAllocation();
  ctx.storageMoveHandle('archive', 74, false); // archive = 10 GB < 16.7 GB used
  assert.equal(byId.get('storage-archive').value, '10');
  assert.equal(segs.archive.classList.contains('is-over'), true);
  assert.equal(byId.get('sb-card-archive').classList.contains('is-warn'), true);
  assert.match(byId.get('storage-archive-note').textContent, /已用超出配额 6\.7 GB/);

  ctx.storageMoveHandle('archive', 66, false); // archive = 2 GB < 2.6 GB locked
  assert.equal(byId.get('storage-archive').value, '2');
  assert.match(byId.get('storage-archive-note').textContent, /已锁定录像占 2\.6 GB 超过上限/);
}

// 5. Fill-archive button fills 100% of remaining space; USB chip trims overflow cleanly
{
  const {ctx, byId} = makeHarness();
  ctx.storageFillArchive();
  assert.equal(byId.get('storage-usb').value, '64');
  assert.equal(byId.get('storage-archive').value, '49.4');
  assert.equal(byId.get('storage-free-val').textContent, '0.0');

  ctx.storagePickUsb(32);
  ctx.storageFillArchive();
  assert.equal(byId.get('storage-archive').value, '81.4');
  ctx.storagePickUsb(64);
  assert.equal(byId.get('storage-budget').dataset.error, 'false');
  assert.equal(byId.get('storage-usb').value, '64');
  assert.equal(byId.get('storage-archive').value, '49.4');
}

// 6. Clearing an input dims #storage-plan (.is-invalid) WITHOUT hiding it and disables Apply
{
  const {ctx, byId} = makeHarness();
  byId.get('storage-archive').value = '';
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
    values: {archive_gib: 128, drive_gib: 128, free_target_gib: 0, free_min_gib: 0},
    disk: {
      storage_mode: 'internal', os_reserve_gib: 8,
      total_bytes: 207 * GiB, budget_bytes: 192 * GiB,
      usb_used_bytes: 10 * GiB, archive_bytes: 20 * GiB, drive_bytes: 10 * GiB, locked_bytes: 0, free_bytes: 170 * GiB,
    },
  };
  ctx.storageSetDraft(64, 128);
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-os-lock').hidden, false, 'internal eMMC must display locked 8 GB OS reserve');
  assert.equal(byId.get('storage-os-gb').textContent, '8');
  assert.equal(usbChips[3].disabled, false, '128G chip enabled on 192 GB internal pool');

  // Split hybrid: USB on internal (192G + 8G OS lock), Archive on TF card (118.4G, no OS lock)
  ctx.storageData = {
    usb_gib: 64,
    values: {archive_gib: 100, drive_gib: 100, free_target_gib: 0, free_min_gib: 0},
    disk: {
      storage_mode: 'hybrid',
      roles: {img: 'internal', archive: 'card', cache: 'internal'},
      split_img_archive: true,
      os_reserve_gib: 8,
      total_bytes: 120 * GiB, budget_bytes: Math.round(118.4 * GiB),
      usb_used_bytes: 10 * GiB, archive_bytes: 20 * GiB, drive_bytes: 10 * GiB, locked_bytes: 0, free_bytes: 98 * GiB,
      pools: {
        internal: {budget_bytes: 192 * GiB, os_reserve_gib: 8, cache_gib: 0},
        card: {budget_bytes: Math.round(118.4 * GiB), os_reserve_gib: 0, cache_gib: 0},
      },
    },
  };
  ctx.storageSetDraft(128, 118.4);
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-usb-pool-wrap').hidden, false, 'split hybrid shows independent USB bar');
  assert.equal(byId.get('storage-usb-os-lock').hidden, false, 'internal USB pool shows 8 GB OS lock');
  assert.equal(byId.get('storage-os-lock').hidden, true, 'TF card archive pool has no OS lock');
  assert.equal(byId.get('sb-handle-usb').hidden, true, 'main bar hides USB handle in split hybrid');
  assert.equal(byId.get('storage-budget').dataset.error, 'false');
  ctx.storageMoveHandle('husb', 96, false);
  assert.equal(byId.get('storage-usb').value, '96');
  assert.equal(byId.get('storage-archive').value, '118.4', 'moving independent USB handle does not disturb archive bar');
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

// 9. Zero-layout-shift & mobile layout guardrails (iPhone 17 Pro 402px) + legacy removal
{
  assert.match(cssSource, /\.sb-pool-label\[hidden\][^{]*\{[^}]*display:none/);
  assert.match(cssSource, /\.sb-zone-note\s*\{[^}]*height:20px/);
  assert.match(cssSource, /\.sb-budget-row\s*\{[^}]*height:20px/);
  assert.match(cssSource, /\.sb-change-summary\s*\{[^}]*height:20px/);
  assert.match(cssSource, /\.sb-action-info #storage-msg\s*\{[^}]*height:18px/);
  assert.match(cssSource, /\.storage-help\s*\{[^}]*display:inline-flex/);
  assert.match(cssSource, /\.sb-action-info\s*\{[^}]*flex:none;[^}]*width:100%/);
  assert.match(cssSource, /\.sb-scale-row\s*\{[^}]*display:grid;[^}]*grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/);
  assert.equal(htmlSource.includes('id="storage-policy"'), false, 'legacy policy switches must be removed');
  assert.equal(htmlSource.includes('id="sb-card-sentry"'), false, 'legacy sentry storage zone card must be removed');
  assert.equal(htmlSource.includes('data-sb-seg="sentry"'), false, 'legacy sentry bar segment must be removed');

  // Narrow mobile track (352px): 16G renders compact "16G" instead of truncating "U ...", tiny 3.4G reserve hides cleanly
  const {ctx, segs, lbls} = makeHarness();
  for (const s of Object.values(segs)) s.parentElement = {clientWidth: 352};
  ctx.storageSetDraft(16, 94);
  ctx.storageRenderAllocation();
  assert.equal(lbls.usb.textContent, '16G', '16G on 352px track uses compact non-truncating label');
  assert.equal(lbls.archive.textContent, '归档区 94 GB', 'wide archive segment keeps full label');
  assert.equal(lbls.free.textContent, '', 'narrow 3.4G reserve strip stays empty instead of colliding with handle');
}

// 10. Large 512G / 1TB cards unlock >128G USB capacity and adapt 4-slot quick chips with zero layout shift
{
  const {ctx, byId, usbChips} = makeHarness();
  ctx.storageData = {
    usb_gib: 64,
    values: {archive_gib: 400, drive_gib: 400, free_target_gib: 0, free_min_gib: 0},
    disk: {
      storage_mode: 'card', os_reserve_gib: 0,
      total_bytes: 476 * GiB, budget_bytes: 465 * GiB,
      usb_used_bytes: 12 * GiB, archive_bytes: 80 * GiB, drive_bytes: 80 * GiB, locked_bytes: 0, free_bytes: 380 * GiB,
    },
  };
  ctx.storageSetDraft(256, 200);
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-budget').dataset.error, 'false', '256G USB on 465G card must be valid');
  assert.equal(byId.get('storage-usb').max, '464', 'input max tracks real disk headroom up to 464 GB');
  assert.deepEqual(usbChips.map(c => c.dataset.usbGb), ['32', '64', '128', '256'], '512G card adapts chips to 32/64/128/256G');
  assert.equal(usbChips[3].classList.contains('on'), true, '256G chip highlighted');
  assert.equal(usbChips[3].disabled, false, '256G chip enabled on 465G card');

  // 1TB card unlocks up to 929 GB USB and scales 4 chips to 64/128/256/512G
  ctx.storageData.disk.total_bytes = 953 * GiB;
  ctx.storageData.disk.budget_bytes = 930 * GiB;
  ctx.storageSetDraft(512, 400);
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-budget').dataset.error, 'false', '512G USB on 930G card must be valid');
  assert.deepEqual(usbChips.map(c => c.dataset.usbGb), ['64', '128', '256', '512'], '1TB card adapts chips to 64/128/256/512G');
  assert.equal(usbChips[3].classList.contains('on'), true, '512G chip highlighted');
}

console.log('PASS: two-zone draggable bar, 0.1 GB precision, locked usage readout, handle physics, fill-archive, atomic USB apply, internal 8G OS lock, split hybrid, zero-layout-shift slots, and policy removal');
