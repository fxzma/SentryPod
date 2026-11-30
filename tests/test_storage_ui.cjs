// Verify v26.0.43 intuitive storage allocation UI:
// 1. Dual-layer panorama segments (USB + Drive + Sentry/Other + Reserve + Cache + Free) & inner used fills.
// 2. Clearing an input dims #storage-plan (.is-invalid) instead of hiding it (no page jump).
// 3. Decoupling: changing #storage-usb updates #storage-usb-impact without distorting the top archive plan.
// 4. Scenario presets (balanced / drive / sentry) compute exact clamped quotas & active highlight.
// 5. Slider bounds, used-space tick markers, duration/event estimates, and below-used cleanup warnings.
// 6. Collapsible protection summary & USB quick-size chips capacity gating.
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
    this.max = opts.max ?? '2048';
    this.min = opts.min ?? '1';
    this.textContent = '';
    this.innerHTML = '';
    this.hidden = false;
    this.disabled = false;
    this.title = '';
    this.dataset = {...(opts.dataset || {})};
    this.attributes = {};
    this._styles = {};
    this.style = {
      setProperty: (k, v) => { this._styles[k] = String(v); },
      get width() { return this._w || ''; },
      set width(v) { this._w = String(v); },
      get left() { return this._l || ''; },
      set left(v) { this._l = String(v); },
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
  get validity() {
    const v = String(this.value).trim();
    const n = Number(v);
    const valid = v !== '' && Number.isInteger(n) && n >= Number(this.min) && n <= Number(this.max);
    return {valid};
  }
  setAttribute(k, v) { this.attributes[k] = String(v); }
}

const GiB = 1073741824;

function makeHarness() {
  const byId = new Map();
  const make = (id, opts) => { const el = new FakeEl(id, opts); byId.set(id, el); return el; };
  make('storage-plan');
  make('storage-budget');
  make('storage-available');
  make('storage-cache-legend');
  make('storage-bar');
  make('storage-archive', {value: '39'});
  make('storage-drive', {value: '28'});
  make('storage-reserve', {value: '4'});
  make('storage-minimum', {value: '2'});
  make('storage-usb', {value: '64', max: '128'});
  make('storage-archive-range');
  make('storage-drive-range');
  make('storage-archive-used-mark');
  make('storage-drive-used-mark');
  make('storage-archive-est');
  make('storage-drive-est');
  make('storage-protect-summary');
  make('storage-usb-impact');
  make('storage-used-usb');
  make('storage-used-archive');
  make('storage-used-drive');
  make('storage-used-other');
  make('storage-used-free');
  make('storage-meter-usb');
  make('storage-meter-archive');
  make('storage-meter-drive');
  make('storage-meter-other');

  const segs = {};
  const vals = {};
  const usedSegs = {};
  for (const name of ['usb', 'drive', 'other', 'reserve', 'cache', 'free']) {
    segs[name] = new FakeEl();
    vals[name] = new FakeEl();
  }
  for (const name of ['usb', 'drive', 'other']) usedSegs[name] = new FakeEl();

  const presetBtns = ['balanced', 'drive', 'sentry'].map(p => new FakeEl('', {dataset: {preset: p}}));
  const usbChips = [16, 32, 64, 128].map(gb => new FakeEl('', {dataset: {usbGb: String(gb)}}));
  const msgs = [];

  const ctx = vm.createContext({
    STORAGE_DRIVE_GB_PER_HOUR: 8.5,
    STORAGE_SENTRY_GB_PER_EVENT: 1.1,
    STORAGE_PRESET_RATIOS: {balanced: 0.70, drive: 0.85, sentry: 0.40},
    storageData: {
      usb_gib: 64,
      values: {archive_gib: 39, drive_gib: 28, free_target_gib: 4, free_min_gib: 2},
      disk: {
        total_bytes: 112 * GiB,
        budget_bytes: 108 * GiB,
        cache_gib: 0,
        usb_used_bytes: 7.6 * GiB,
        archive_bytes: 17.8 * GiB,
        drive_bytes: 9.4 * GiB,
        free_bytes: 28 * GiB,
      },
    },
    t: s => s,
    storageMessage(msg) { msgs.push(msg); },
    document: {
      getElementById: id => byId.get(id) || null,
      querySelector(sel) {
        let m = /^\[data-storage-segment="([^"]+)"\]$/.exec(sel);
        if (m) return segs[m[1]] || null;
        m = /^\[data-storage-value="([^"]+)"\]$/.exec(sel);
        if (m) return vals[m[1]] || null;
        m = /^\[data-storage-used-seg="([^"]+)"\]$/.exec(sel);
        if (m) return usedSegs[m[1]] || null;
        return null;
      },
      querySelectorAll(sel) {
        if (sel === '#storage-presets .storage-preset-btn') return presetBtns;
        if (sel === '#storage-usb-presets .storage-usb-chip') return usbChips;
        return [];
      },
    },
    console,
  });

  vm.runInContext([
    fn('storagePresetValues'),
    fn('storageApplyPreset'),
    fn('storagePickUsb'),
    fn('storageFmtHours'),
    fn('storageSyncRange'),
    fn('storageRenderUsbPreview'),
    fn('storageRenderAllocation'),
    fn('storageRenderUsage'),
  ].join('\n'), ctx);

  return {ctx, byId, segs, vals, usedSegs, presetBtns, usbChips, msgs};
}

// 1. Initial render: dual-layer panorama bar splits Archive (39) into Drive (28) + Sentry/Other (11)
//    with inner used bars, real-time estimates, and collapsed protection summary.
{
  const {ctx, byId, segs, vals, usedSegs, usbChips} = makeHarness();
  ctx.storageRenderAllocation();
  ctx.storageRenderUsage();

  assert.equal(byId.get('storage-plan').hidden, false);
  assert.equal(vals.usb.textContent, '64.0 GB');
  assert.equal(vals.drive.textContent, '28.0 GB');
  assert.equal(vals.other.textContent, '11.0 GB');
  assert.equal(vals.reserve.textContent, '4.0 GB');
  assert.equal(vals.free.textContent, '1.0 GB');
  assert.equal(usedSegs.drive.style.width, '33.6%', 'drive inner used bar = 9.4/28 = 33.6%');
  assert.equal(usedSegs.other.style.width, '76.4%', 'sentry/other inner used bar = 8.4/11 = 76.4%');
  assert.equal(byId.get('storage-protect-summary').textContent, '安全预留 4 GB · 暂停线 2 GB');
  assert.match(byId.get('storage-drive-est').innerHTML, /3\.3 小时/, 'drive estimate uses ~8.5 GB/h');
  assert.match(byId.get('storage-archive-est').innerHTML, /10 条哨兵事件/, 'sentry estimate uses ~1.1 GB/event');
  assert.equal(byId.get('storage-used-other').textContent, '8.4 / 11 GB');

  // 128 GB USB chip exceeds 108 - 4 - 1 = 103 GB max -> disabled; 64 GB chip active!
  assert.equal(usbChips[2].classList.contains('on'), true, '64 GB chip active');
  assert.equal(usbChips[3].disabled, true, '128 GB chip disabled on 108 GB budget card');
}

// 2. Decoupling: changing #storage-usb draft (64 -> 32) updates #storage-usb-impact with +32 GB gain
//    WITHOUT altering top #storage-plan (which reflects current live 64 GB USB!).
{
  const {ctx, byId, vals, usbChips} = makeHarness();
  ctx.storageRenderAllocation();
  ctx.storagePickUsb(32);
  assert.equal(byId.get('storage-usb').value, '32');
  assert.equal(usbChips[1].classList.contains('on'), true);
  assert.equal(byId.get('storage-usb-impact').dataset.tone, 'good');
  assert.match(byId.get('storage-usb-impact').textContent, /缩小 32 GB.*腾出约 \+32 GB.*最高可调至约 72 GB/);
  assert.equal(vals.usb.textContent, '64.0 GB', 'top panorama bar stays anchored to real live USB size');
}

// 3. Clearing #storage-archive shows validation message WITHOUT hiding #storage-plan!
{
  const {ctx, byId} = makeHarness();
  ctx.storageRenderAllocation();
  byId.get('storage-archive').value = '';
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-plan').hidden, false, 'clearing input must NOT hide #storage-plan');
  assert.equal(byId.get('storage-plan').classList.contains('is-invalid'), true);
  assert.equal(byId.get('storage-budget').dataset.error, 'true');
  assert.match(byId.get('storage-budget').textContent, /有效的整数容量/);
}

// 4. Scenario presets: balanced (40/28), drive (40/34), sentry (40/16) clamp cleanly & toggle .on.
{
  const {ctx, byId, presetBtns, msgs} = makeHarness();
  ctx.storageApplyPreset('balanced');
  assert.equal(byId.get('storage-archive').value, '40');
  assert.equal(byId.get('storage-drive').value, '28');
  assert.equal(presetBtns[0].classList.contains('on'), true);
  assert.equal(presetBtns[1].classList.contains('on'), false);
  assert.match(msgs.at(-1), /均衡推荐/);

  ctx.storageApplyPreset('drive');
  assert.equal(byId.get('storage-archive').value, '40');
  assert.equal(byId.get('storage-drive').value, '34');
  assert.equal(presetBtns[1].classList.contains('on'), true);

  ctx.storageApplyPreset('sentry');
  assert.equal(byId.get('storage-archive').value, '40');
  assert.equal(byId.get('storage-drive').value, '16');
  assert.equal(presetBtns[2].classList.contains('on'), true);
}

// 5. Setting archive or drive below current used bytes displays immediate inline cleanup warning!
{
  const {ctx, byId} = makeHarness();
  byId.get('storage-archive').value = '15';
  byId.get('storage-drive').value = '6';
  ctx.storageRenderAllocation();
  assert.match(byId.get('storage-archive-est').innerHTML, /低于当前已用 17\.8 GB.*清理 2\.8 GB/);
  assert.match(byId.get('storage-drive-est').innerHTML, /低于当前已用 9\.4 GB.*清理 3\.4 GB/);
}

// 6. No-TF-card & unformatted TF-card standby states render #storage-card-setup and hide quota/resize panels.
{
  const byId = new Map();
  const make = (id) => {
    const el = new FakeEl(id);
    el.children = [];
    el.appendChild = c => el.children.push(c);
    byId.set(id, el);
    return el;
  };
  for (const id of ['storage-card-setup', 'storage-ready-body', 'storage-plan', 'storage-card-bar',
    'storage-card-bar-text', 'scs-heading', 'scs-desc', 'scs-list', 'scs-scan-btn', 'scs-job']) make(id);
  const ctx = vm.createContext({
    storageCardPresets: {},
    storageTimer: null,
    esc: s => String(s == null ? '' : s).replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c])),
    setTimeout: () => 1,
    storagePoll: () => {},
    document: {
      getElementById: id => byId.get(id) || null,
      createElement: () => new FakeEl(),
    },
  });
  vm.runInContext([
    fn('storageRenderCardBar'),
    fn('storagePresetHtml'),
    fn('storageRenderCardSetup'),
  ].join('\n'), ctx);

  // no_card
  assert.equal(ctx.storageRenderCardSetup({
    ready: false,
    job: {state: 'idle'},
    card: {state: 'no_card', cards: [], mountpoint: '/mnt/mmc'},
  }), true);
  assert.equal(byId.get('storage-card-setup').hidden, false);
  assert.equal(byId.get('storage-ready-body').hidden, true);
  assert.equal(byId.get('storage-plan').hidden, true);
  assert.match(byId.get('scs-heading').textContent, /未检测到外置 TF 存储卡/);

  // needs_format with detected external card
  assert.equal(ctx.storageRenderCardSetup({
    ready: false,
    job: {state: 'idle'},
    card: {
      state: 'needs_format',
      has_mkfs: true,
      cards: [{
        name: 'mmcblk1', device: '/dev/mmcblk1', size_gib: 119.1, primary_fstype: 'exfat',
        status: 'needs_format', model: 'SD128',
        allocation: {compatible: true, presets: {balanced: {size_gb: 64, archive_gb: 34, drive_gb: 12}}},
      }],
    },
  }), true);
  assert.equal(byId.get('scs-list').children.length, 1);
  assert.match(byId.get('scs-list').children[0].innerHTML, /格式化为 ext4 并启用/);

  // ready state restores normal UI & populates card bar
  assert.equal(ctx.storageRenderCardSetup({
    ready: true,
    job: {state: 'idle'},
    card: {ready: true, device: '/dev/mmcblk1p1', size_gib: 114.6, fstype: 'ext4', mountpoint: '/mnt/mmc', uuid: 'abcd1234-5678'},
  }), false);
  assert.equal(byId.get('storage-card-setup').hidden, true);
  assert.equal(byId.get('storage-ready-body').hidden, false);
  assert.equal(byId.get('storage-card-bar').hidden, false);
  assert.match(byId.get('storage-card-bar-text').textContent, /\/dev\/mmcblk1p1.*114\.6 GB.*ext4/);

  // 7. Internal Storage Edition & Hybrid Dual-Storage status bar + independent split USB/Archive budgets
  const titleEl = make('storage-card-bar-title');
  const btnEl = make('storage-card-bar-btn');
  ctx.storageRenderCardBar({
    ready: true, storage_mode: 'internal', size_gib: 207.0, fstype: 'ext4',
    mountpoint: '/opt/tesla-sentry/data', os_reserve_gib: 8,
  });
  assert.equal(byId.get('storage-card-bar').hidden, false);
  assert.equal(titleEl.textContent, '机身内部存储');
  assert.match(byId.get('storage-card-bar-text').textContent, /F50 存储版.*207 GB.*系统保留 8 GB/);

  ctx.storageRenderCardBar({
    ready: true, storage_mode: 'hybrid', device: '/dev/mmcblk1p1', size_gib: 114.6,
    roles: {img: 'internal', archive: 'card', cache: 'internal'},
    internal: {total_gib: 207.0, os_reserve_gib: 8},
  });
  assert.equal(titleEl.textContent, '双存储分工');
  assert.match(byId.get('storage-card-bar-text').textContent, /U盘:机身.*归档:TF卡.*缓存:机身/);
  assert.equal(btnEl.textContent, '刷新状态');
}

// 8. Split hybrid panorama: USB on internal (192G), Archive on TF card (118G) -> independent maxArchive & maxUsb!
{
  const {ctx, byId, usbChips} = makeHarness();
  byId.set('storage-total-label', new FakeEl('storage-total-label'));
  byId.set('storage-summary-label', new FakeEl('storage-summary-label'));
  byId.set('storage-hybrid-summary', new FakeEl('storage-hybrid-summary'));
  ctx.storageData = {
    usb_gib: 64,
    values: {archive_gib: 100, drive_gib: 60, free_target_gib: 10, free_min_gib: 4},
    disk: {
      storage_mode: 'hybrid',
      roles: {img: 'internal', archive: 'card', cache: 'internal'},
      split_img_archive: true,
      os_reserve_gib: 8,
      total_bytes: 118 * GiB,
      budget_bytes: 118 * GiB,
      cache_gib: 0,
      usb_used_bytes: 10 * GiB,
      archive_bytes: 20 * GiB,
      drive_bytes: 10 * GiB,
      free_bytes: 98 * GiB,
      pools: {
        internal: {budget_bytes: 192 * GiB, os_reserve_gib: 8, cache_gib: 4},
        card: {budget_bytes: 118 * GiB, os_reserve_gib: 0, cache_gib: 0},
      },
    },
  };
  byId.get('storage-archive').value = '108';
  byId.get('storage-drive').value = '60';
  byId.get('storage-reserve').value = '10';
  byId.get('storage-minimum').value = '4';
  byId.get('storage-usb').value = '128';
  ctx.storageRenderAllocation();
  assert.equal(byId.get('storage-budget').dataset.error, 'false', '108 + 10 = 118 GiB on TF card must pass without subtracting internal USB!');
  assert.equal(usbChips[3].disabled, false, '128 GB USB chip must be enabled on 192 GiB internal pool!');
  assert.match(byId.get('storage-hybrid-summary').textContent, /机身内部存储.*192\.0 GB.*8 GB 系统保留/);
}

console.log('PASS: storage panorama dual-layer bar, presets, sliders, duration estimates, used warnings, USB decoupling, TF-card standby, internal and hybrid states');
