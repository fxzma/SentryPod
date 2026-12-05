/* ---------- 设置面板 ---------- */
let toastTimer = null;
function toast(msg, type) {
  const box = document.getElementById('toast');
  const text = t(msg);
  let kind = type;
  if (!kind) {
    if (/^❌|失败|无法|不能|请先|请至少|未确认/.test(text)) kind = 'error';
    else if (/^✅|已保存|已锁定|已解锁|已删除|已恢复|已应用|已设为/.test(text)) kind = 'success';
    else kind = 'info';
  }
  box.textContent = text;
  box.className = 'toast' + (kind === 'success' ? ' is-success' : kind === 'error' ? ' is-error' : '');
  box.style.display = 'block';
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.style.display = 'none'; }, kind === 'error' ? 4000 : 3000);
}
function uiConfirm(opts) {
  const o = typeof opts === 'string' ? { message: opts } : (opts || {});
  const dlg = document.getElementById('app-dialog');
  if (!dlg || typeof dlg.showModal !== 'function') return Promise.resolve(confirm(o.message || ''));
  return new Promise(resolve => {
    const title = document.getElementById('app-dialog-title');
    const msg = document.getElementById('app-dialog-msg');
    const inp = document.getElementById('app-dialog-input');
    const chkRow = document.getElementById('app-dialog-check-row');
    const chk = document.getElementById('app-dialog-check');
    const chkTxt = document.getElementById('app-dialog-check-text');
    const cancelBtn = document.getElementById('app-dialog-cancel');
    const okBtn = document.getElementById('app-dialog-ok');
    title.textContent = o.title || t('请确认');
    msg.textContent = o.message || '';
    inp.hidden = true;
    okBtn.textContent = o.okText || t('确定');
    okBtn.className = o.danger ? 'danger' : 'primary';
    cancelBtn.textContent = o.cancelText || t('取消');
    if (o.checkText) {
      chkRow.hidden = false; chk.checked = false; chkTxt.textContent = o.checkText;
      okBtn.disabled = true;
      chk.onchange = () => { okBtn.disabled = !chk.checked; };
    } else {
      chkRow.hidden = true; chk.onchange = null; okBtn.disabled = false;
    }
    let settled = false;
    const finish = val => {
      if (settled) return;
      settled = true;
      dlg.onclose = null; cancelBtn.onclick = null; okBtn.onclick = null;
      if (dlg.open) dlg.close();
      resolve(val);
    };
    cancelBtn.onclick = () => finish(false);
    okBtn.onclick = e => { e.preventDefault(); finish(true); };
    dlg.onclose = () => finish(false);
    dlg.showModal();
  });
}
function uiPrompt(opts) {
  const o = typeof opts === 'string' ? { message: opts } : (opts || {});
  const dlg = document.getElementById('app-dialog');
  if (!dlg || typeof dlg.showModal !== 'function') return Promise.resolve(prompt(o.message || '', o.value || ''));
  return new Promise(resolve => {
    const title = document.getElementById('app-dialog-title');
    const msg = document.getElementById('app-dialog-msg');
    const inp = document.getElementById('app-dialog-input');
    const chkRow = document.getElementById('app-dialog-check-row');
    const cancelBtn = document.getElementById('app-dialog-cancel');
    const okBtn = document.getElementById('app-dialog-ok');
    title.textContent = o.title || t('请输入');
    msg.textContent = o.message || '';
    chkRow.hidden = true;
    inp.hidden = false; inp.value = o.value || ''; inp.placeholder = o.placeholder || '';
    okBtn.textContent = o.okText || t('确定');
    okBtn.className = 'primary'; okBtn.disabled = false;
    cancelBtn.textContent = o.cancelText || t('取消');
    let settled = false;
    const finish = val => {
      if (settled) return;
      settled = true;
      dlg.onclose = null; cancelBtn.onclick = null; okBtn.onclick = null;
      if (dlg.open) dlg.close();
      resolve(val);
    };
    cancelBtn.onclick = () => finish(null);
    okBtn.onclick = e => { e.preventDefault(); finish(inp.value); };
    dlg.onclose = () => finish(null);
    dlg.showModal();
    inp.focus(); inp.select();
  });
}
async function doLogout() {
  if (!await uiConfirm({ title: t('退出登录'), message: t('确定要退出登录吗？'), okText: t('退出登录'), danger: true })) return;
  location.href = '/logout';
}
function stab(which) {
  storageHelpClose();
  document.getElementById('panel').classList.add('settings-detail');
  document.getElementById('st-archive').classList.remove('active');
  ['files', 'storage', 'audio', 'wraps', 'video', 'notify', 'auth', 'adb', 'lang', 'skin', 'brand', 'update', 'diag'].forEach(k => {
    const b = document.getElementById('st-' + k), t = document.getElementById('tab-' + k);
    if (b) b.classList.toggle('active', k === which);
    if (t) t.style.display = k === which ? '' : 'none';
  });
  document.getElementById('settings-title').textContent = document.getElementById('st-' + which).textContent;
  document.querySelector('.settings-content').scrollTop = 0;
  if (which === 'audio') refreshAudio();
  if (which === 'video') vcLoad(false);
  if (which === 'update') { otaCheck(false); autoLoad(); }
  if (which === 'diag' && typeof diagLoad === 'function') diagLoad();
  if (which === 'notify') ntLoad();
  if (which === 'auth') pwLoad();
  if (which === 'adb') adbLoad();
  if (which === 'wraps') refreshWraps();
  if (which === 'brand') refreshBrand();
  if (which === 'skin') refreshSkins();
  if (which === 'storage') { positionStorageBudget(null); storageLoad(); }
}

const STORAGE_HELP = {
  total: '设备识别到的文件系统容量，按 1 GB = 1024 MB 计算。外置 TF 卡分为「车机 U 盘」与「归档区」两部分，右侧留白自动作为预留空间（后台内置 512 MB 防写爆保护）；F50 存储版机身内部固定锁定 8 GB 系统保留空间。',
  usb: '车机可用的录像 U 盘容量，支持整数 GB（最高受当前存储可用空间限制，单盘上限 2047 GB）。存放最近 1 小时、哨兵与手动保存录像（均只读直读，不占归档空间）。调整 U 盘容量会重建镜像，未锁定、仅存在 U 盘中的录像会被删除，重要录像请先锁定；归档区内容保留。',
  archive: '盒子归档区总容量上限（步进 0.1 GB），存放自动提取的行车记录与手动锁定的录像。空间用满时按时间从旧到新循环覆盖未锁定录像，已锁定录像永久保留不参与覆盖。'
};
let storageData = null, storageTimer = null, storageHelpButton = null, storageRequest = 0, storageBusyFlag = false;
function storageHelpClose() {
  document.getElementById('storage-tip').hidden = true;
  if (storageHelpButton) storageHelpButton.setAttribute('aria-expanded', 'false');
  storageHelpButton = null;
}
document.querySelectorAll('.storage-help').forEach(button => button.addEventListener('click', () => {
  const wasOpen = storageHelpButton === button;
  storageHelpClose();
  if (wasOpen) return;
  const tip = document.getElementById('storage-tip');
  tip.textContent = STORAGE_HELP[button.dataset.help] || '';
  tip.hidden = false;
  const rect = button.getBoundingClientRect();
  const cy = rect.top + rect.height / 2;
  tip.style.left = Math.max(12, Math.min(rect.right - tip.offsetWidth, innerWidth - tip.offsetWidth - 12)) + 'px';
  tip.style.top = Math.max(12, cy + 14 + tip.offsetHeight + 12 < innerHeight ? cy + 14 : cy - 14 - tip.offsetHeight) + 'px';
  button.setAttribute('aria-expanded', 'true');
  storageHelpButton = button;
}));
document.addEventListener('click', event => {
  if (!event.target.closest('.storage-help') && !document.getElementById('storage-tip').contains(event.target)) storageHelpClose();
});
window.addEventListener('resize', storageHelpClose);
document.querySelector('.settings-content').addEventListener('scroll', storageHelpClose);
function storageDisable(disabled) {
  storageBusyFlag = !!disabled;
  document.querySelectorAll('#tab-storage input:not([data-locked]), #storage-save, #storage-reset, .sb-preset, .sb-chip').forEach(element => element.disabled = !!disabled);
  document.querySelectorAll('#tab-storage .sb-handle').forEach(el => el.classList.toggle('is-disabled', !!disabled));
  if (!disabled && storageData) storageRenderAllocation();
}
function storageMessage(message) {
  const output = document.getElementById('storage-msg');
  if (output) {
    output.textContent = message || '';
    output.title = message || '';
  }
}
async function storageFetch(path, body) {
  const options = body ? {method:'POST', headers:{'Content-Type':'application/json', 'X-TSF-Storage':'1'}, body:JSON.stringify(body)} : {cache:'no-store'};
  const response = await fetch(path, options);
  const result = await response.json();
  if (!result.ok && !result.confirm) throw new Error(result.msg || '操作失败');
  return result;
}
const STORAGE_DRIVE_GB_PER_HOUR = 8.5;
const STORAGE_MAX_USB_GIB = 2047;

function storageRound1(v) {
  return Math.round(Number(v) * 10) / 10;
}
function storageFmtGb(v) {
  const n = storageRound1(v);
  return Math.abs(n - Math.round(n)) < 1e-6 ? String(Math.round(n)) : n.toFixed(1);
}
function storageBudgetTenths(bytes) {
  return Math.floor(Math.max(0, Number(bytes) || 0) * 10 / 1073741824) / 10;
}
function storagePoolInfo() {
  if (!storageData || !storageData.disk) return null;
  const disk = storageData.disk;
  const splitHybrid = !!(disk.pools && disk.roles && disk.roles.img !== disk.roles.archive);
  const arcPool = splitHybrid ? disk.pools[disk.roles.archive] : disk;
  const usbPool = splitHybrid ? disk.pools[disk.roles.img] : disk;
  const arcBudget = storageBudgetTenths(arcPool.budget_bytes);
  const usbBudget = storageBudgetTenths(usbPool.budget_bytes);
  const maxUsb = splitHybrid
    ? Math.max(1, Math.min(STORAGE_MAX_USB_GIB, Math.floor(usbBudget)))
    : Math.max(1, Math.min(STORAGE_MAX_USB_GIB, Math.floor(arcBudget - 1)));
  return {
    disk, splitHybrid, arcPool, usbPool,
    arcBudget, usbBudget, maxUsb,
    arcOsReserve: Number(arcPool.os_reserve_gib || 0),
    usbOsReserve: Number(usbPool.os_reserve_gib || 0),
  };
}
function storageReadDraft() {
  const usbEl = document.getElementById('storage-usb');
  const arcEl = document.getElementById('storage-archive');
  const parseNum = el => {
    if (!el) return NaN;
    const raw = String(el.value).trim();
    if (raw === '') return NaN;
    const n = Number(raw);
    return Number.isFinite(n) ? n : NaN;
  };
  return {
    usb: parseNum(usbEl),
    archive: parseNum(arcEl),
  };
}
function storageSetDraft(usb, archive) {
  const usbEl = document.getElementById('storage-usb');
  const arcEl = document.getElementById('storage-archive');
  if (usbEl) usbEl.value = String(Math.round(usb));
  if (arcEl) arcEl.value = storageFmtGb(archive);
}
function storageFillArchive() {
  const info = storagePoolInfo();
  if (!info || storageBusyFlag) return;
  const draft = storageReadDraft();
  const curUsb = Number.isInteger(draft.usb) && draft.usb >= 1 && draft.usb <= info.maxUsb
    ? draft.usb : Math.round(storageData.usb_gib);
  const maxArchive = storageRound1(Math.max(1, info.arcBudget - (info.splitHybrid ? 0 : curUsb)));
  storageSetDraft(curUsb, maxArchive);
  storageRenderAllocation();
  storageMessage('已将剩余空间全部分配给归档区，点「应用分配」生效');
}
function storagePickUsb(gb) {
  const info = storagePoolInfo();
  const inp = document.getElementById('storage-usb');
  if (!info || !inp || inp.disabled) return;
  const nextUsb = Math.max(1, Math.min(info.maxUsb, Math.round(gb)));
  const draft = storageReadDraft();
  let archive = Number.isFinite(draft.archive) && draft.archive >= 1 ? storageRound1(draft.archive) : storageRound1(storageData.values.archive_gib);
  if (!info.splitHybrid) {
    const availForArchive = storageRound1(Math.max(1, info.arcBudget - nextUsb));
    if (archive > availForArchive + 1e-6) archive = availForArchive;
  }
  storageSetDraft(nextUsb, archive);
  storageMessage('');
  storageRenderAllocation();
}
function storageResetDraft() {
  if (!storageData) return;
  const vals = storageData.values || {};
  const archive = storageRound1(vals.archive_gib || 1);
  storageSetDraft(Math.round(storageData.usb_gib), archive);
  storageRenderAllocation();
  storageMessage('已恢复为当前设备配置');
}
function storageFmtHours(gb) {
  if (!(gb > 0)) return '0 分钟';
  const hours = gb / STORAGE_DRIVE_GB_PER_HOUR;
  if (hours < 1) return Math.max(5, Math.round(hours * 60)) + ' 分钟';
  return hours.toFixed(1).replace(/\.0$/, '') + ' 小时';
}
function storageMoveHandle(handle, targetGb, snapEdge = false) {
  const info = storagePoolInfo();
  if (!info || storageBusyFlag) return;
  const draft = storageReadDraft();
  const baseUsb = Number.isInteger(draft.usb) && draft.usb >= 1 ? draft.usb : Math.round(storageData.usb_gib);
  const baseArchive = Number.isFinite(draft.archive) && draft.archive >= 1 ? storageRound1(draft.archive) : storageRound1(storageData.values.archive_gib);

  if (handle === 'husb') {
    const nextUsb = Math.max(1, Math.min(info.maxUsb, Math.round(targetGb)));
    storageSetDraft(nextUsb, baseArchive);
    storageMessage('');
    storageRenderAllocation();
    return;
  }

  const budget = info.arcBudget;
  const snap = v => (snapEdge && Math.abs(budget - v) <= Math.max(0.5, budget * 0.012)) ? budget : storageRound1(v);
  if (info.splitHybrid) {
    const nextArc = Math.max(1, Math.min(budget, snap(targetGb)));
    storageSetDraft(baseUsb, nextArc);
    storageMessage('');
    storageRenderAllocation();
    return;
  }

  let c1 = Math.max(1, Math.min(info.maxUsb, baseUsb));
  let c2 = Math.max(c1 + 1, Math.min(budget, storageRound1(c1 + baseArchive)));
  if (handle === 'usb') {
    c1 = Math.max(1, Math.min(info.maxUsb, Math.round(targetGb)));
    if (c2 < c1 + 1) c2 = Math.min(budget, storageRound1(c1 + 1));
  } else if (handle === 'archive') {
    c2 = Math.max(c1 + 1, Math.min(budget, snap(targetGb)));
  }
  storageSetDraft(c1, storageRound1(Math.max(1, c2 - c1)));
  storageMessage('');
  storageRenderAllocation();
}

function storageRenderAllocation() {
  const plan = document.getElementById('storage-plan');
  const budgetText = document.getElementById('storage-budget');
  if (!plan || !budgetText) return;
  plan.hidden = !storageData;
  plan.classList.remove('is-invalid');
  budgetText.textContent = '';
  budgetText.dataset.error = 'false';
  if (!storageData) return;

  const info = storagePoolInfo();
  const { disk, splitHybrid, arcBudget, usbBudget, maxUsb, arcOsReserve, usbOsReserve } = info;
  const draft = storageReadDraft();
  const serverUsb = Math.round(storageData.usb_gib);
  const serverArchive = storageRound1(storageData.values.archive_gib);

  const availEl = document.getElementById('storage-available');
  if (availEl) availEl.textContent = arcBudget.toFixed(1);
  const totalLbl = document.getElementById('storage-total-label');
  const sumLbl = document.getElementById('storage-summary-label');
  const hybSum = document.getElementById('storage-hybrid-summary');
  const usbPoolWrap = document.getElementById('storage-usb-pool-wrap');
  const mainPoolHead = document.getElementById('storage-main-pool-head');
  const pName = p => p === 'internal' ? '机身内部存储' : '外置 TF 卡';

  if (splitHybrid) {
    if (totalLbl) totalLbl.textContent = '双存储空间分配（归档：' + pName(disk.roles.archive) + '）';
    if (sumLbl) sumLbl.textContent = '上方横条拖动调整车机 U 盘，下方横条拖动调整归档区容量';
    if (hybSum) {
      hybSum.textContent = '分工：车机 U 盘位于' + pName(disk.roles.img) + '，归档区位于' + pName(disk.roles.archive) + '，缓存位于' + pName(disk.roles.cache) + '（各自独立核算容量）。';
      hybSum.hidden = false;
    }
    if (usbPoolWrap) usbPoolWrap.hidden = false;
    if (mainPoolHead) mainPoolHead.hidden = false;
    const ut = document.getElementById('storage-usb-pool-title');
    const um = document.getElementById('storage-usb-pool-meta');
    const mt = document.getElementById('storage-main-pool-title');
    const mm = document.getElementById('storage-main-pool-meta');
    if (ut) ut.textContent = '车机 U 盘所在存储 · ' + pName(disk.roles.img);
    if (um) um.textContent = '可分配 ' + usbBudget.toFixed(1) + ' GB' + (usbOsReserve ? '（已锁定 ' + usbOsReserve + ' GB 系统保留）' : '');
    if (mt) mt.textContent = '归档区所在存储 · ' + pName(disk.roles.archive);
    if (mm) mm.textContent = '可分配 ' + arcBudget.toFixed(1) + ' GB' + (arcOsReserve ? '（已锁定 ' + arcOsReserve + ' GB 系统保留）' : '');
  } else {
    if (usbPoolWrap) usbPoolWrap.hidden = true;
    if (mainPoolHead) mainPoolHead.hidden = true;
    if (totalLbl) totalLbl.textContent = disk.storage_mode === 'internal' ? '机身内部存储分配' : '外置 TF 卡空间分配';
    if (sumLbl) sumLbl.textContent = arcOsReserve
      ? '拖动分隔滑块分配车机 U 盘与归档区，右侧留白自动预留；最右侧 ' + arcOsReserve + ' GB 为机身系统固定保留'
      : '直接拖动分隔滑块分配车机 U 盘与归档区，右侧留白自动作为预留空间';
    if (hybSum) {
      if (disk.storage_mode === 'hybrid' && disk.roles) {
        hybSum.textContent = '双存储分工：U 盘与归档区位于' + pName(disk.roles.archive) + '，转码/缩略图缓存位于' + pName(disk.roles.cache) + '。';
        hybSum.hidden = false;
      } else {
        hybSum.hidden = true;
      }
    }
  }

  // OS lock end-cap visibility (internal eMMC 8 GB non-draggable zone)
  const osLock = document.getElementById('storage-os-lock');
  const osGb = document.getElementById('storage-os-gb');
  if (osLock) {
    osLock.hidden = !(arcOsReserve > 0);
    if (osGb) osGb.textContent = String(arcOsReserve);
    if (arcOsReserve > 0) {
      const ratio = Math.max(8, Math.min(22, (arcOsReserve / (arcBudget + arcOsReserve)) * 100));
      osLock.style.flexBasis = ratio.toFixed(1) + '%';
    }
  }
  const usbOsLock = document.getElementById('storage-usb-os-lock');
  const usbOsGb = document.getElementById('storage-usb-os-gb');
  if (usbOsLock) {
    usbOsLock.hidden = !(splitHybrid && usbOsReserve > 0);
    if (usbOsGb) usbOsGb.textContent = String(usbOsReserve);
    if (splitHybrid && usbOsReserve > 0) {
      const ratio = Math.max(8, Math.min(22, (usbOsReserve / (usbBudget + usbOsReserve)) * 100));
      usbOsLock.style.flexBasis = ratio.toFixed(1) + '%';
    }
  }

  // Validate numeric inputs
  const usbInp = document.getElementById('storage-usb');
  if (usbInp) usbInp.max = String(maxUsb);
  const isTenth = v => Number.isFinite(v) && Math.abs(Math.round(v * 10) - v * 10) <= 1e-6;
  let errorMsg = '';
  if (!Number.isInteger(draft.usb) || draft.usb < 1 || draft.usb > STORAGE_MAX_USB_GIB) errorMsg = '车机 U 盘容量须为 1～' + STORAGE_MAX_USB_GIB + ' 之间的整数 GB';
  else if (draft.usb > maxUsb) errorMsg = '车机 U 盘容量超出上限（当前最高可设 ' + maxUsb + ' GB）';
  else if (!isTenth(draft.archive) || draft.archive < 1) errorMsg = '归档区容量须 ≥ 1 GB（最小步进 0.1 GB）';
  else {
    const needed = splitHybrid ? storageRound1(draft.archive) : storageRound1(draft.usb + draft.archive);
    if (needed > arcBudget + 1e-6) errorMsg = '分配总计 ' + needed.toFixed(1) + ' GB，超出可分配容量 ' + (needed - arcBudget).toFixed(1) + ' GB';
  }

  const usb = Number.isInteger(draft.usb) && draft.usb >= 1 ? draft.usb : serverUsb;
  const archive = Number.isFinite(draft.archive) && draft.archive >= 1 ? storageRound1(draft.archive) : serverArchive;
  const allocated = splitHybrid ? archive : storageRound1(usb + archive);
  const free = storageRound1(Math.max(0, arcBudget - allocated));

  // Used bytes
  const usedUsb = disk.usb_used_bytes == null ? null : disk.usb_used_bytes / 1073741824;
  const usedArchive = disk.archive_bytes == null ? null : disk.archive_bytes / 1073741824;
  const usedLocked = disk.locked_bytes == null ? 0 : disk.locked_bytes / 1073741824;

  const setSeg = (key, widthPct, labelText, usedVal, capVal, overWarn, shortText = '') => {
    const seg = document.querySelector('[data-sb-seg="' + key + '"]');
    if (!seg) return;
    const vis = widthPct > 0.05;
    seg.hidden = !vis;
    seg.style.width = Math.max(0, widthPct).toFixed(3) + '%';
    seg.classList.toggle('is-over', !!overWarn);
    const lbl = document.querySelector('[data-sb-lbl="' + key + '"]');
    if (lbl) {
      const trackPx = (seg.parentElement && seg.parentElement.clientWidth) || 560;
      const segPx = trackPx * widthPct / 100;
      const fullNeed = Math.max(96, labelText.length * 10 + 28);
      const shortNeed = shortText ? Math.max(42, shortText.length * 8 + 20) : 999;
      if (segPx >= fullNeed && widthPct >= 7.5) lbl.textContent = labelText;
      else if (shortText && segPx >= shortNeed && widthPct >= 7.5) lbl.textContent = shortText;
      else lbl.textContent = '';
    }
    const ubar = document.querySelector('[data-sb-used="' + key + '"]');
    if (ubar) {
      const pct = usedVal != null && capVal > 0 ? Math.min(100, usedVal / capVal * 100) : 0;
      ubar.style.width = pct.toFixed(1) + '%';
      ubar.style.minWidth = usedVal != null && usedVal > 0.05 && capVal > 0 ? '2px' : '';
    }
    seg.title = labelText + (usedVal != null ? '（已用 ' + usedVal.toFixed(1) + ' GB）' : '');
  };

  // Render bar segments + handle positions
  const hUsb = document.getElementById('sb-handle-usb');
  const hArchive = document.getElementById('sb-handle-archive');
  const hHusb = document.getElementById('sb-handle-husb');
  const fUsb = document.getElementById('sb-float-usb');
  const fArchive = document.getElementById('sb-float-archive');
  const fHusb = document.getElementById('sb-float-husb');

  if (splitHybrid) {
    const usbPct = usbBudget > 0 ? Math.min(100, usb / usbBudget * 100) : 0;
    const usbFree = storageRound1(Math.max(0, usbBudget - usb));
    setSeg('h-usb', usbPct, 'U 盘 ' + usb + ' GB', usedUsb, usb, false, usb + 'G');
    setSeg('h-usb-free', Math.max(0, 100 - usbPct), '剩余 ' + storageFmtGb(usbFree) + ' GB', null, 0, false, storageFmtGb(usbFree) + 'G');
    if (hHusb) {
      hHusb.hidden = false;
      hHusb.style.left = usbPct.toFixed(3) + '%';
      hHusb.setAttribute('aria-valuemin', '1');
      hHusb.setAttribute('aria-valuemax', String(maxUsb));
      hHusb.setAttribute('aria-valuenow', String(usb));
    }
    if (fHusb) fHusb.textContent = 'U 盘 ' + usb + ' GB';
  }

  const denom = Math.max(arcBudget, allocated, 1);
  const pUsb = splitHybrid ? 0 : (usb / denom * 100);
  const pArchive = archive / denom * 100;
  const pFree = Math.max(0, 100 - pUsb - pArchive);

  const archiveOver = usedArchive != null && usedArchive > archive + 0.05;
  const lockedOver = usedLocked > archive + 0.05;
  setSeg('usb', pUsb, 'U 盘 ' + usb + ' GB', usedUsb, usb, false, usb + 'G');
  setSeg('archive', pArchive, '归档区 ' + storageFmtGb(archive) + ' GB', usedArchive, archive, archiveOver, storageFmtGb(archive) + 'G');
  setSeg('free', pFree, '预留 ' + storageFmtGb(free) + ' GB', null, 0, false, storageFmtGb(free) + 'G');

  const pct1 = pUsb;
  const pct2 = Math.min(100, pUsb + pArchive);
  const setHandlePos = (el, pct, minV, maxV, nowV, hide) => {
    if (!el) return;
    el.hidden = !!hide;
    el.style.left = pct.toFixed(3) + '%';
    el.classList.toggle('near-left', pct < 18);
    el.classList.toggle('near-right', pct > 82);
    el.setAttribute('aria-valuemin', String(minV));
    el.setAttribute('aria-valuemax', String(maxV));
    el.setAttribute('aria-valuenow', String(nowV));
  };
  if (splitHybrid && hHusb) {
    const usbPct = usbBudget > 0 ? Math.min(100, usb / usbBudget * 100) : 0;
    setHandlePos(hHusb, usbPct, 1, maxUsb, usb, false);
  }
  setHandlePos(hUsb, pct1, 1, maxUsb, usb, splitHybrid);
  setHandlePos(hArchive, pct2, 1, arcBudget, storageFmtGb(archive), false);
  if (fUsb) fUsb.textContent = 'U 盘 ' + usb + ' GB';
  if (fArchive) fArchive.textContent = '归档区 ' + storageFmtGb(archive) + ' GB · 预留 ' + storageFmtGb(free) + ' GB';

  const freeValEl = document.getElementById('storage-free-val');
  if (freeValEl) freeValEl.textContent = free.toFixed(1);
  const diskFreeEl = document.getElementById('storage-used-free');
  if (diskFreeEl) diskFreeEl.textContent = (disk.free_bytes / 1073741824).toFixed(1) + ' GB';

  // USB quick chips (keep 4-slot grid with zero layout shift; scale presets on large 512G/1TB+ disks)
  const chipSizes = maxUsb >= 512 ? [64, 128, 256, 512] : (maxUsb >= 256 ? [32, 64, 128, 256] : [16, 32, 64, 128]);
  document.querySelectorAll('#storage-usb-presets .sb-chip').forEach((btn, idx) => {
    const gb = chipSizes[idx] != null ? chipSizes[idx] : Number(btn.dataset.usbGb);
    btn.dataset.usbGb = String(gb);
    btn.textContent = gb + 'G';
    btn.disabled = storageBusyFlag || gb > maxUsb;
    btn.classList.toggle('on', Number.isInteger(draft.usb) && draft.usb === gb);
  });

  // Update 2 zone cards: meters, usage readouts, estimates & inline warnings
  const usbChanged = Number.isInteger(draft.usb) && draft.usb !== serverUsb;
  const archiveChanged = Number.isFinite(draft.archive) && Math.abs(draft.archive - serverArchive) > 0.01;

  const updateZone = (id, used, cap, dirty, estText, noteText, noteTone, isOver) => {
    const card = document.getElementById('sb-card-' + id);
    if (card) {
      card.classList.toggle('is-dirty', !!dirty);
      card.classList.toggle('is-warn', !!isOver || noteTone === 'warn');
    }
    const uEl = document.getElementById('storage-used-' + id);
    if (uEl) uEl.textContent = '已用 ' + (used == null ? '—' : used.toFixed(1)) + ' / ' + storageFmtGb(cap) + ' GB';
    const mEl = document.getElementById('storage-meter-' + id);
    if (mEl) {
      const pct = used != null && cap > 0 ? Math.min(100, used / cap * 100) : (used != null && used > 0.05 && cap <= 0 ? 100 : 0);
      mEl.style.width = pct.toFixed(1) + '%';
      mEl.classList.toggle('is-over', !!isOver);
    }
    const eEl = document.getElementById('storage-est-' + id);
    if (eEl) eEl.textContent = estText;
    const nEl = document.getElementById(id === 'usb' ? 'storage-usb-impact' : ('storage-' + id + '-note'));
    if (nEl) {
      nEl.hidden = false;
      nEl.textContent = noteText || '';
      nEl.title = noteText || '';
      nEl.dataset.tone = noteTone || '';
    }
  };

  let usbNote = '直读最近1小时/哨兵/手动 · 调容将清空 U 盘', usbTone = '';
  if (usbChanged) {
    const delta = draft.usb - serverUsb;
    usbNote = (delta > 0 ? '扩大 +' + delta : '缩小 ' + (-delta)) + ' GB（' + serverUsb + ' → ' + draft.usb + ' GB）· 未锁定 U 盘录像将被删除';
    usbTone = 'warn';
  }
  updateZone('usb', usedUsb, usb, usbChanged, '原生约循环 ' + storageFmtHours(usb), usbNote, usbTone, false);

  let arcNote = '行车记录自动循环 · 已锁定录像永久保留', arcTone = '';
  if (lockedOver) {
    arcNote = '已锁定录像占 ' + usedLocked.toFixed(1) + ' GB 超过上限 · 请解锁删除或调大归档';
    arcTone = 'warn';
  } else if (archiveOver) {
    arcNote = '已用超出配额 ' + (usedArchive - archive).toFixed(1) + ' GB · 后台按最旧顺序清理未锁定录像';
    arcTone = 'warn';
  } else if (archiveChanged) {
    arcNote = storageFmtGb(serverArchive) + ' → ' + storageFmtGb(archive) + ' GB · 保存后无损更新配额';
    arcTone = 'good';
  }
  const lockedLabel = usedLocked > 0.005
    ? '含已锁定 ' + (usedLocked < 0.1 ? Math.max(1, Math.round(usedLocked * 1024)) + ' MB' : usedLocked.toFixed(1) + ' GB')
    : '约存 ' + storageFmtHours(archive) + ' 四路录像';
  updateZone('archive', usedArchive, archive, archiveChanged, lockedLabel, arcNote, arcTone, archiveOver || lockedOver);

  // Fill archive button highlight
  const fillBtn = document.getElementById('storage-fill-archive');
  if (fillBtn) fillBtn.classList.toggle('on', free < 0.05);

  const dirty = usbChanged || archiveChanged;

  if (errorMsg) {
    plan.classList.add('is-invalid');
    budgetText.dataset.error = 'true';
    budgetText.textContent = errorMsg;
  } else {
    budgetText.dataset.error = 'false';
    const resNote = free < 0.05
      ? (arcOsReserve > 0 ? '已全部分配可分配空间（机身另已锁定 ' + arcOsReserve + ' GB 系统保留）' : '已 100% 分配（后台仍内置 512 MB 防写爆兜底）')
      : ('右侧已自然预留 ' + free.toFixed(1) + ' GB 空间' + (arcOsReserve > 0 ? '（另含 ' + arcOsReserve + ' GB 机身系统保留）' : ''));
    budgetText.textContent = resNote;
  }

  // Unified action footer summary & button gating
  const summaryEl = document.getElementById('storage-change-summary');
  const saveBtn = document.getElementById('storage-save');
  const resetBtn = document.getElementById('storage-reset');
  if (summaryEl) {
    if (errorMsg) {
      summaryEl.dataset.tone = 'danger';
      summaryEl.textContent = errorMsg;
    } else if (!dirty) {
      summaryEl.dataset.tone = '';
      summaryEl.textContent = '当前未修改，拖动滑块可调整 U 盘与归档区';
    } else if (usbChanged) {
      const parts = ['U 盘 ' + serverUsb + '→' + usb + ' GB（清空）'];
      if (archiveChanged) parts.push('归档区 ' + storageFmtGb(serverArchive) + '→' + storageFmtGb(archive) + ' GB');
      summaryEl.dataset.tone = 'danger';
      summaryEl.textContent = '待应用：' + parts.join(' · ');
    } else {
      summaryEl.dataset.tone = 'ready';
      summaryEl.textContent = '无损保存（不清空 U 盘）：归档区 ' + storageFmtGb(serverArchive) + '→' + storageFmtGb(archive) + ' GB';
    }
    summaryEl.title = summaryEl.textContent;
  }
  if (resetBtn) resetBtn.disabled = storageBusyFlag || !dirty;
  if (saveBtn) {
    saveBtn.disabled = storageBusyFlag || Boolean(errorMsg) || !dirty;
    if (usbChanged) {
      saveBtn.textContent = '清空 U 盘并应用分配';
      saveBtn.classList.remove('primary');
      saveBtn.classList.add('danger-solid');
    } else {
      saveBtn.textContent = '应用分配';
      saveBtn.classList.remove('danger-solid');
      saveBtn.classList.add('primary');
    }
  }
}
function positionStorageBudget() {}

// Bind direct pointer drag + keyboard control on the bar handles
function storageBindHandles() {
  document.querySelectorAll('#tab-storage .sb-handle').forEach(el => {
    const handle = el.dataset.handle;
    const track = el.closest('.sb-track');
    if (!track || !handle) return;
    const valueFromClientX = clientX => {
      const info = storagePoolInfo();
      if (!info) return 0;
      const rect = track.getBoundingClientRect();
      if (!(rect.width > 0)) return 0;
      const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
      const total = handle === 'husb' ? info.usbBudget : info.arcBudget;
      return ratio * total;
    };
    el.addEventListener('pointerdown', ev => {
      if (storageBusyFlag || !storageData) return;
      ev.preventDefault();
      el.classList.add('dragging');
      if (el.setPointerCapture) el.setPointerCapture(ev.pointerId);
      const onMove = me => {
        me.preventDefault();
        storageMoveHandle(handle, valueFromClientX(me.clientX), true);
      };
      const onUp = () => {
        el.classList.remove('dragging');
        el.removeEventListener('pointermove', onMove);
        el.removeEventListener('pointerup', onUp);
        el.removeEventListener('pointercancel', onUp);
      };
      el.addEventListener('pointermove', onMove);
      el.addEventListener('pointerup', onUp);
      el.addEventListener('pointercancel', onUp);
    });
    el.addEventListener('keydown', ev => {
      if (storageBusyFlag || !storageData) return;
      const info = storagePoolInfo();
      if (!info) return;
      const draft = storageReadDraft();
      const big = ev.shiftKey;
      const step = (handle === 'usb' || handle === 'husb') ? (big ? 8 : 1) : (big ? 5 : 0.5);
      let cur = 0;
      if (handle === 'usb' || handle === 'husb') cur = draft.usb;
      else if (handle === 'archive') cur = info.splitHybrid ? draft.archive : (draft.usb + draft.archive);
      if (ev.key === 'ArrowLeft') { ev.preventDefault(); storageMoveHandle(handle, cur - step, false); }
      else if (ev.key === 'ArrowRight') { ev.preventDefault(); storageMoveHandle(handle, cur + step, false); }
      else if (ev.key === 'Home') { ev.preventDefault(); storageMoveHandle(handle, 1, false); }
      else if (ev.key === 'End') { ev.preventDefault(); storageMoveHandle(handle, handle === 'husb' ? info.maxUsb : info.arcBudget, true); }
    });
  });
}
storageBindHandles();

document.querySelectorAll('#storage-usb, #storage-archive').forEach(input => {
  input.addEventListener('input', () => { storageMessage(''); storageRenderAllocation(); });
});
let storageCardPresets = {};
function storageRenderCardBar(card) {
  const bar = document.getElementById('storage-card-bar');
  const titleEl = document.getElementById('storage-card-bar-title');
  const txt = document.getElementById('storage-card-bar-text');
  const btn = document.getElementById('storage-card-bar-btn');
  if (!bar || !txt) return;
  if (!card || !card.ready) { bar.hidden = true; return; }
  const mode = card.storage_mode || 'card';
  if (mode === 'internal') {
    if (titleEl) titleEl.textContent = '机身内部存储';
    if (btn) btn.textContent = '刷新状态';
    const parts = ['F50 存储版'];
    if (card.size_gib) parts.push(card.size_gib + ' GB');
    parts.push(card.fstype || 'ext4');
    if (card.mountpoint) parts.push(card.mountpoint);
    parts.push('系统保留 ' + (card.os_reserve_gib || 8) + ' GB');
    txt.textContent = parts.join(' · ');
    bar.hidden = false;
    return;
  }
  if (!card.device) { bar.hidden = true; return; }
  if (mode === 'hybrid' && card.roles) {
    const pl = p => p === 'internal' ? '机身' : 'TF卡';
    if (titleEl) titleEl.textContent = '双存储分工';
    if (btn) btn.textContent = '刷新状态';
    const parts = [
      'U盘:' + pl(card.roles.img) + ' / 归档:' + pl(card.roles.archive) + ' / 缓存:' + pl(card.roles.cache),
      'TF卡 ' + card.device + (card.size_gib ? ' (' + card.size_gib + ' GB)' : ''),
    ];
    if (card.internal && card.internal.total_gib) {
      parts.push('机身 ' + card.internal.total_gib + ' GB（系统保留 ' + (card.internal.os_reserve_gib || 8) + ' GB）');
    }
    txt.textContent = parts.join(' · ');
    bar.hidden = false;
    return;
  }
  if (titleEl) titleEl.textContent = '外置 TF 卡';
  if (btn) btn.textContent = '刷新卡状态';
  const parts = [card.device];
  if (card.size_gib) parts.push(card.size_gib + ' GB');
  parts.push(card.fstype || 'ext4');
  if (card.mountpoint) parts.push('挂载于 ' + card.mountpoint);
  if (card.uuid) parts.push('UUID\u00a0' + String(card.uuid).slice(0, 8) + '…');
  txt.textContent = parts.join(' · ');
  bar.hidden = false;
}
function storagePresetHtml(diskKey, alloc) {
  if (!alloc || !alloc.compatible || !alloc.presets) return '';
  const selected = storageCardPresets[diskKey] || 'balanced';
  const labels = [['balanced', '均衡推荐'], ['drive_first', '行车优先'], ['sentry_first', '哨兵优先']];
  return '<div class="scs-presets">' + labels.map(([k, title]) => {
    const p = alloc.presets[k];
    if (!p) return '';
    return `<button type="button" class="scs-preset${selected === k ? ' on' : ''}" onclick="storagePickCardPreset('${esc(diskKey)}','${k}',this)"><strong>${title}</strong><small>U盘 ${p.size_gb}G · 归档 ${p.archive_gb}G</small></button>`;
  }).join('') + '</div>';
}
function storagePickCardPreset(diskKey, preset, btn) {
  storageCardPresets[diskKey] = preset;
  const wrap = btn && btn.closest('.scs-presets');
  if (wrap) wrap.querySelectorAll('.scs-preset').forEach(el => el.classList.remove('on'));
  if (btn) btn.classList.add('on');
}
function storageRenderCardSetup(data) {
  const setup = document.getElementById('storage-card-setup');
  const readyBody = document.getElementById('storage-ready-body');
  const plan = document.getElementById('storage-plan');
  const bar = document.getElementById('storage-card-bar');
  const jobEl = document.getElementById('scs-job');
  const busy = data && data.job && ['running', 'recovery'].includes(data.job.state);
  if (!data || data.ready !== false) {
    if (setup) setup.hidden = true;
    if (readyBody) readyBody.hidden = false;
    storageRenderCardBar(data && data.card);
    return false;
  }
  if (plan) plan.hidden = true;
  if (readyBody) readyBody.hidden = true;
  if (bar) bar.hidden = true;
  if (!setup) return true;
  setup.hidden = false;
  const card = data.card || {};
  const state = card.state || 'no_card';
  const head = document.getElementById('scs-heading');
  const desc = document.getElementById('scs-desc');
  const list = document.getElementById('scs-list');
  const titles = {
    no_card: '未检测到外置 TF 存储卡',
    needs_format: '检测到未初始化的外置 TF 存储卡',
    mountable_ext4: '检测到已有 ext4 外置 TF 存储卡',
    card_mounted_no_image: '外置 TF 卡已挂载，待创建车机虚拟 U 盘',
  };
  const descs = {
    no_card: '程序本体及账号、通知、主题、品牌等配置均保存在 F50 机身内部，拔卡或换卡不会丢失配置。请插入 ≥16 GB 外置 TF 卡后点击「重新扫描 TF 卡」。',
    needs_format: '机身内置闪存已被硬件护栏自动锁定屏蔽。选择下方外置 TF 卡与容量方案，输入设备名二次确认即可格式化为 ext4 并自动启用车机 U 盘与录像归档（不影响机身已有配置）。',
    mountable_ext4: '检测到外置 TF 卡已有 ext4 分区。若该卡之前在 SentryPod 中使用过，点「直接挂载使用」即可无损恢复全部录像；如需清空重来也可展开重新格式化。',
    card_mounted_no_image: '外置 TF 卡已以 ext4 挂载到 ' + (card.mountpoint || '/mnt/mmc') + '，但尚未创建车机虚拟 U 盘镜像。选择推荐配额后点下方按钮即可初始化并自动启动录制与同步。',
  };
  if (head) head.textContent = titles[state] || titles.no_card;
  if (desc) desc.textContent = descs[state] || descs.no_card;
  if (list) {
    list.innerHTML = '';
    if (state === 'card_mounted_no_image') {
      const dev = card.device || card.mountpoint || '';
      const box = document.createElement('div');
      box.className = 'scs-item';
      box.innerHTML = `<div class="scs-head"><span class="scs-title">${esc(dev)} <span class="scs-badge ok">ext4 已挂载</span></span><span class="hint">${esc(String(card.size_gib || '—'))} GB（可用 ${esc(String(card.free_gib || '—'))} GB）</span></div>`
        + storagePresetHtml('__mounted__', card.allocation)
        + `<div class="scs-actions"><button type="button" class="mini primary" ${busy ? 'disabled' : ''} onclick="storageMountCard('${esc(dev)}', true)">初始化车机 U 盘并启用</button></div>`;
      list.appendChild(box);
    } else {
      const cards = Array.isArray(card.cards) ? card.cards : [];
      if (!cards.length) {
        list.innerHTML = '<div class="hint">当前未扫描到可用的外置 TF 卡（要求 ≥16 GB 且非机身内置闪存）。插入存储卡后稍等 2 秒再点「重新扫描 TF 卡」。</div>';
      } else {
        for (const c of cards) {
          const box = document.createElement('div');
          box.className = 'scs-item';
          const isExt4 = c.status === 'mountable_ext4' && c.ext4_device;
          const badge = isExt4
            ? (c.has_tesla_sentry ? '<span class="scs-badge ok">含已有 SentryPod 数据</span>' : '<span class="scs-badge ok">已有 ext4 分区</span>')
            : `<span class="scs-badge warn">当前 ${esc(c.primary_fstype || '未分区')} · 需格式化为 ext4</span>`;
          let body = `<div class="scs-head"><span class="scs-title">${esc(c.device)} (${esc(c.size_gib + ' GB')}) ${badge}</span><span class="hint">${esc(c.model || c.type || '外置 TF 卡')}</span></div>`;
          if (isExt4) {
            body += `<div class="scs-actions"><button type="button" class="mini primary" ${busy ? 'disabled' : ''} onclick="storageMountCard('${esc(c.ext4_device)}', false)">直接挂载使用（保留卡内录像）</button></div>`;
            body += `<details style="margin-top:10px"><summary class="hint" style="cursor:pointer">或者清空此卡并重新格式化为 ext4…</summary>`
              + storagePresetHtml(c.name, c.allocation)
              + `<div class="scs-confirm-row"><input class="ninput" id="scs-confirm-${esc(c.name)}" placeholder="输入 ${esc(c.name)} 确认清空" autocomplete="off"><button type="button" class="mini danger" ${busy ? 'disabled' : ''} onclick="storageFormatCard('${esc(c.name)}')">清空并格式化为 ext4</button></div></details>`;
          } else {
            body += storagePresetHtml(c.name, c.allocation);
            if (card.has_mkfs === false) {
              body += '<div class="hint" style="color:var(--danger-text)">设备缺少 mkfs.ext4 工具，请先安装 e2fsprogs（apk add e2fsprogs）后再格式化。</div>';
            } else {
              body += `<div class="scs-confirm-row"><input class="ninput" id="scs-confirm-${esc(c.name)}" placeholder="输入 ${esc(c.name)} 确认格式化" autocomplete="off"><button type="button" class="mini primary" ${busy ? 'disabled' : ''} onclick="storageFormatCard('${esc(c.name)}')">格式化为 ext4 并启用</button></div>`;
            }
          }
          box.innerHTML = body;
          list.appendChild(box);
        }
      }
    }
  }
  const scanBtn = document.getElementById('scs-scan-btn');
  if (scanBtn) scanBtn.disabled = !!busy;
  if (jobEl) {
    if (data.job && data.job.state === 'running') {
      jobEl.textContent = (data.job.message || '正在处理存储卡…') + ' ' + (data.job.percent || 0) + '%';
    } else if (data.job && data.job.state === 'error' && data.job.message) {
      jobEl.textContent = '上次操作失败：' + data.job.message;
    } else {
      jobEl.textContent = '';
    }
  }
  if (data.job && data.job.state === 'running') storageTimer = setTimeout(storagePoll, 1500);
  return true;
}
async function storageScanCards() {
  const jobEl = document.getElementById('scs-job');
  if (jobEl) jobEl.textContent = '正在扫描外置 TF 卡…';
  try {
    const data = await storageFetch('/api/storage/card/scan', {});
    storageData = data.ready === false ? null : data;
    if (!storageRenderCardSetup(data)) {
      await storageLoad();
      toast('TF 存储卡状态已刷新');
    } else if (jobEl && (!data.job || data.job.state !== 'running')) {
      jobEl.textContent = '扫描完成';
    }
  } catch (error) {
    if (jobEl) jobEl.textContent = error.message;
    toast('❌ ' + error.message);
  }
}
async function storageMountCard(device, isInitMounted) {
  const jobEl = document.getElementById('scs-job');
  const presetKey = isInitMounted ? '__mounted__' : device;
  const preset = storageCardPresets[presetKey] || 'balanced';
  if (jobEl) jobEl.textContent = isInitMounted ? '正在初始化虚拟 U 盘并启动服务…' : '正在挂载外置 TF 卡…';
  try {
    const res = await storageFetch('/api/storage/card/mount', { device, preset });
    toast('✅ TF 存储卡已就绪');
    await storageLoad();
    refreshLive();
    load();
  } catch (error) {
    if (jobEl) jobEl.textContent = '操作失败：' + error.message;
    toast('❌ ' + error.message);
  }
}
async function storageFormatCard(diskName) {
  const inp = document.getElementById('scs-confirm-' + diskName);
  const confirm = (inp ? inp.value : '').trim();
  if (confirm !== diskName) {
    toast('请输入完整设备名 ' + diskName + ' 以确认清空并格式化');
    if (inp) inp.focus();
    return;
  }
  const preset = storageCardPresets[diskName] || 'balanced';
  if (!await uiConfirm({
    title: '格式化外置 TF 卡为 ext4',
    message: '即将清空外置 TF 卡 /dev/' + diskName + ' 上的全部数据并创建 MBR 单分区 ext4，随后自动建立车机虚拟 U 盘与归档目录。\n\n• F50 机身内的账号密码、推送、主题等配置不受影响\n• 操作过程请保持设备供电，约需 10~30 秒',
    okText: '确认格式化并启用',
    danger: true
  })) return;
  const jobEl = document.getElementById('scs-job');
  if (jobEl) jobEl.textContent = '正在提交格式化任务…';
  try {
    const res = await storageFetch('/api/storage/card/format', { disk: diskName, confirm, preset });
    if (res.job && res.job.state === 'running') {
      if (jobEl) jobEl.textContent = (res.job.message || '正在格式化…') + ' ' + (res.job.percent || 0) + '%';
      storageTimer = setTimeout(storagePoll, 1500);
    } else {
      await storageLoad();
      refreshLive();
      load();
    }
  } catch (error) {
    if (jobEl) jobEl.textContent = '格式化失败：' + error.message;
    toast('❌ ' + error.message);
  }
}
async function storageLoad() {
  const request = ++storageRequest;
  clearTimeout(storageTimer);
  storageDisable(true);
  storageMessage('正在读取存储分配…');
  try {
    const data = await storageFetch('/api/storage');
    if (request !== storageRequest) return;
    if (data.ready === false) {
      storageData = null;
      storageRenderCardSetup(data);
      return;
    }
    storageData = data;
    storageRenderCardSetup(data);
    document.getElementById('storage-total').textContent = (data.disk.total_bytes / 1073741824).toFixed(1);
    const maxCap = Math.max(1, Math.ceil((data.disk.budget_bytes || data.disk.total_bytes || 0) / 1073741824));
    const arcEl = document.getElementById('storage-archive');
    if (arcEl) arcEl.max = String(maxCap);
    const archiveVal = storageRound1(data.values.archive_gib);
    storageSetDraft(Math.round(data.usb_gib), archiveVal);
    storageShowJob(data.job);
    storageRenderAllocation();
    if (data.legacy_notice && !['running', 'recovery'].includes(data.job.state)) {
      storageMessage(data.legacy_notice);
    }
  } catch (error) { if (request === storageRequest) { storageData = null; storageRenderAllocation(); storageMessage(error.message); } }
}
function storageShowJob(job) {
  const busy = ['running', 'recovery'].includes(job.state);
  storageDisable(busy || !storageData);
  storageMessage(job.state === 'running' ? job.message + ' ' + job.percent + '%' : job.message || '');
  if (job.state === 'running') storageTimer = setTimeout(storagePoll, 1500);
}
async function storagePoll() {
  if (!document.getElementById('panel').classList.contains('open') || !document.getElementById('st-storage').classList.contains('active')) return;
  try {
    const data = await storageFetch('/api/storage/job');
    if (data.job.state === 'running') {
      const setup = document.getElementById('storage-card-setup');
      const jobEl = document.getElementById('scs-job');
      if (setup && !setup.hidden && jobEl) {
        jobEl.textContent = (data.job.message || '正在处理存储卡…') + ' ' + (data.job.percent || 0) + '%';
        storageTimer = setTimeout(storagePoll, 1500);
      } else {
        storageShowJob(data.job);
      }
    } else {
      await storageLoad();
      refreshLive();
      load();
    }
  } catch (error) { storageMessage(error.message); storageTimer = setTimeout(storagePoll, 3000); }
}
async function storageApplyAll() {
  if (!storageData) return;
  const draft = storageReadDraft();
  const archive = storageRound1(draft.archive);
  const usb = Math.round(draft.usb);
  const serverUsb = Math.round(storageData.usb_gib);
  const usbChanged = usb !== serverUsb;
  const values = { archive_gib: archive, drive_gib: archive, free_min_gib: 0, free_target_gib: 0 };

  if (usbChanged) {
    const lines = [
      '• 车机 U 盘：' + serverUsb + ' GB → ' + usb + ' GB（将清空车机 U 盘全部内容，未锁定、仅存在 U 盘中的录像会被删除，重要录像请先锁定；归档区保留）',
      '• 归档区：上限 ' + storageFmtGb(archive) + ' GB（行车记录 + 已锁定录像）',
      '• 安全窗口：自动等待车机进入 55 秒无写入干净窗（VolumeDirty=0，约 2 秒～1 分钟）后再短断重连，绝不在写盘中途强断。',
      '调整期间请保持设备供电。'
    ];
    if (!await uiConfirm({
      title: t('清空 U 盘并应用存储分配'),
      message: lines.join('\n'),
      okText: t('等待安全窗并应用'),
      danger: true
    })) return;
    storageDisable(true);
    storageMessage('正在监测车机 55 秒无写入安全窗…');
    try {
      const result = await storageFetch('/api/storage/resize', {
        usb_gib: usb, values, revision: storageData.revision, clear_confirmed: true
      });
      storageShowJob(result.job);
    } catch (error) { storageMessage(error.message); storageDisable(false); }
    return;
  }

  storageDisable(true);
  storageMessage('正在保存存储分配…');
  try {
    const body = { values, revision: storageData.revision };
    let result = await storageFetch('/api/storage', body);
    if (result.confirm) {
      let message = result.msg;
      if (result.archive_over_gib > 0) {
        message += '\n归档区已用超出新上限 ' + result.archive_over_gib + ' GB，保存后后台将按时间从旧到新清理未锁定录像（已锁定录像保留）。';
      }
      if (!await uiConfirm({ title: t('确认调整容量上限'), message, okText: t('保存设置'), danger: true })) { storageMessage('已取消'); return; }
      result = await storageFetch('/api/storage', {...body, confirmed: true});
    }
    storageData = result;
    storageSetDraft(Math.round(result.usb_gib), storageRound1(result.values.archive_gib));
    storageRenderAllocation();
    storageMessage('存储分配已无损保存');
    toast('✅ 存储分配已保存');
  } catch (error) { storageMessage(error.message); }
  finally { storageDisable(false); }
}
