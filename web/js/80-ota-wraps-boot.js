/* ---------- 系统更新 (OTA) ---------- */
let otaInfo = null;
function esc(s) { return String(s == null ? '' : s).replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c])); }
function cmpVer(a, b) {
  const pa = String(a || '').split('.').map(x => parseInt(x, 10) || 0);
  const pb = String(b || '').split('.').map(x => parseInt(x, 10) || 0);
  const n = Math.max(pa.length, pb.length);
  for (let i = 0; i < n; i++) {
    if ((pa[i] || 0) !== (pb[i] || 0)) return (pa[i] || 0) - (pb[i] || 0);
  }
  return 0;
}
function renderOtaHistory(j) {
  const listEl = document.getElementById('upd-hist-list');
  const metaEl = document.getElementById('upd-hist-meta');
  if (!listEl || !metaEl) return;
  let items = Array.isArray(j && j.history) ? j.history.filter(x => x && x.version) : [];
  if (!items.length && j && j.latest && Array.isArray(j.notes) && j.notes.length) {
    items = [{
      version: j.latest,
      date: j.date || '',
      notes: j.notes,
      is_new: !!j.has_update,
      is_current: !j.has_update && cmpVer(j.latest, j.current) === 0
    }];
  }
  if (!items.length) {
    metaEl.className = 'updhist-meta';
    metaEl.textContent = '';
    listEl.innerHTML = '<div class="updhist-empty">' + esc(j && j.error ? t('暂无更新记录（检查失败，可稍后重试）') : t('暂无更新记录')) + '</div>';
    return;
  }
  const cur = j && j.current ? String(j.current) : '';
  const newCount = items.filter(it => (typeof it.is_new === 'boolean') ? it.is_new : (cur ? cmpVer(it.version, cur) > 0 : false)).length;
  metaEl.className = 'updhist-meta' + (newCount > 0 ? ' hasnew' : '');
  if (j && j.error) {
    metaEl.textContent = t('本地记录 · 近 ') + items.length + t(' 个版本');
  } else if (newCount > 1) {
    metaEl.textContent = t('含 ') + newCount + t(' 个待更新版本');
  } else if (newCount === 1) {
    metaEl.textContent = t('1 个新版本待更新');
  } else {
    metaEl.textContent = t('近 ') + items.length + t(' 个版本');
  }
  listEl.innerHTML = items.map((it, idx) => {
    const isNew = (typeof it.is_new === 'boolean') ? it.is_new : (cur ? cmpVer(it.version, cur) > 0 : false);
    const isCur = (typeof it.is_current === 'boolean') ? it.is_current : (cur ? cmpVer(it.version, cur) === 0 : false);
    const isPast = !isNew && !isCur && !!cur && cmpVer(it.version, cur) < 0;
    let badge = '';
    if (isNew) {
      badge = '<span class="updhist-badge new">' + esc(idx === 0 ? t('最新') : t('待更新')) + '</span>';
    } else if (isCur) {
      badge = '<span class="updhist-badge cur">' + esc(t('当前版本')) + '</span>';
    }
    const notes = Array.isArray(it.notes) ? it.notes.filter(x => String(x || '').trim()) : [];
    const ul = notes.length
      ? '<ul class="updhist-ul">' + notes.map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>'
      : '<ul class="updhist-ul"><li>' + esc(t('细节调整')) + '</li></ul>';
    const cls = 'updhist-item' + (isNew ? ' is-new' : (isPast ? ' is-past' : ''));
    return '<div class="' + cls + '">' +
      '<div class="updhist-row"><span class="updhist-ver">v' + esc(it.version) + '</span>' + badge +
      (it.date ? '<span class="updhist-date">' + esc(it.date) + '</span>' : '') + '</div>' +
      ul + '</div>';
  }).join('');
}
async function otaCheck(force) {
  const tag = document.getElementById('upd-tag'), msg = document.getElementById('upd-msg');
  tag.className = 'updtag'; tag.textContent = t('检查中…');
  msg.textContent = t('正在连接 GitHub…'); msg.title = msg.textContent;
  try {
    const j = await (await fetch('/api/ota/check' + (force ? '?force=1' : ''), { cache: 'no-store' })).json();
    otaInfo = j;
    document.getElementById('upd-cur').textContent = 'v' + j.current;
    document.getElementById('upd-new').textContent = j.latest ? 'v' + j.latest : '—';
    tag.className = 'updtag' + (j.has_update ? ' new' : '');
    tag.textContent = j.error ? t('检查失败') : (j.has_update ? t('有新版本') : t('已是最新'));
    renderOtaHistory(j);
    document.getElementById('upd-go').disabled = !j.has_update;
    document.getElementById('upd-rb').hidden = !j.rollback_ready;
    renderAutoUpdate(j);
    msg.textContent = j.error
      ? t('连不上 GitHub') + ': ' + j.error + ' ' + t('(可稍后重试)')
      : (t('来源') + ': ' + (j.source || '-') + (j.date ? ' · ' + j.date : '') + (j.has_update ? '' : ' · ' + t('已是最新')));
    msg.title = msg.textContent;
    syncUpdateIndicators(j);
  } catch (e) {
    tag.className = 'updtag'; tag.textContent = t('检查失败');
    msg.textContent = t('检查失败') + ': ' + e; msg.title = msg.textContent;
    if (!otaInfo) renderOtaHistory({ error: String(e), history: [] });
  }
}
/* 自动更新开关: 勾选即写入 settings.json (默认开启) */
function renderAutoUpdate(j) {
  const cb = document.getElementById('upd-auto'), el = document.getElementById('upd-autohint');
  if (!cb || !el) return;
  cb.checked = !!j.auto;
  let s = j.auto
    ? '已开启: 每 5 分钟检查一次, 发现新版本且没人看视频时自动升级'
    : '已关闭: 只用下方按钮手动升级';
  if (j.auto) {
    const when = j.auto_checked ? new Date(j.auto_checked * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : '';
    if (when || j.auto_msg) s += '<br>上次 ' + (when ? when + ' · ' : '') + (j.auto_msg || '');
  }
  el.innerHTML = s;
}
/* 打开"更新"页时同步一次自动更新开关的真实状态 (不依赖检查结果) */
async function autoLoad() {
  try {
    const s = await (await fetch('/api/settings', { cache: 'no-store' })).json();
    const cb = document.getElementById('upd-auto'), el = document.getElementById('upd-autohint');
    if (!cb || !el) return;
    cb.checked = !!s.auto_update;
    let txt = s.auto_update
      ? '已开启: 每 5 分钟检查一次, 发现新版本且没人看视频时自动升级'
      : '已关闭: 只用下方按钮手动升级';
    const when = s.auto_checked ? new Date(s.auto_checked * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }) : '';
    if (s.auto_update && (when || s.auto_msg)) txt += '<br>上次 ' + (when ? when + ' · ' : '') + (s.auto_msg || '');
    el.innerHTML = txt;
  } catch (e) {}
}
async function setAutoUpdate(on) {
  const cb = document.getElementById('upd-auto'), el = document.getElementById('upd-autohint');
  try {
    const j = await (await fetch('/api/ota/auto', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ on: !!on })
    })).json();
    if (!j.ok) throw new Error(j.msg || '保存失败');
    el.innerHTML = on
      ? '已开启: 每 5 分钟检查一次, 发现新版本且没人看视频时自动升级'
      : '已关闭: 只用下方按钮手动升级';
    if (on) setTimeout(() => otaCheck(false), 800);
  } catch (e) {
    cb.checked = !on;
    toast('❌ 自动更新设置失败: ' + (e.message || e));
  }
}
/* 服务重启期间轮询, 起来后自动刷新页面 */
async function otaWaitBack() {
  for (let i = 0; i < 40; i++) {
    await new Promise(r => setTimeout(r, 1500));
    try {
      const r = await fetch('/api/live', { cache: 'no-store' });
      if (r.ok) { location.reload(); return; }
    } catch (e) {}
  }
  location.reload();
}
async function otaApply() {
  if (!otaInfo || !otaInfo.has_update) return;
  if (!await uiConfirm({ title: t('升级系统'), message: '升级到 v' + otaInfo.latest + ' ?\n程序文件会被覆盖，服务自动重启约 5 秒，期间页面会短暂打不开。', okText: t('立即升级') })) return;
  const btn = document.getElementById('upd-go'), msg = document.getElementById('upd-msg');
  btn.disabled = true;
  msg.textContent = t('正在下载并校验新版本…'); msg.title = msg.textContent;
  try {
    const j = await (await fetch('/api/ota/apply', { method: 'POST' })).json();
    msg.textContent = j.msg; msg.title = msg.textContent;
    if (!j.ok) { btn.disabled = false; return; }
    otaWaitBack();
  } catch (e) {
    msg.textContent = t('升级失败') + ': ' + e; msg.title = msg.textContent;
    btn.disabled = false;
  }
}
async function otaRollback() {
  if (!await uiConfirm({ title: t('回滚版本'), message: '回滚到升级前的版本？\n适合新版本出现问题时使用，服务会自动重启。', okText: t('确认回滚'), danger: true })) return;
  const msg = document.getElementById('upd-msg');
  msg.textContent = '正在回滚…'; msg.title = msg.textContent;
  try {
    const j = await (await fetch('/api/ota/rollback', { method: 'POST' })).json();
    msg.textContent = j.msg; msg.title = msg.textContent;
    if (j.ok) otaWaitBack();
  } catch (e) { msg.textContent = '回滚失败: ' + e; msg.title = msg.textContent; }
}
function otaSetBusy(busy) {
  const chk = document.getElementById('upd-check');
  const go = document.getElementById('upd-go');
  const up = document.getElementById('upd-upload-btn');
  const rb = document.getElementById('upd-rb');
  if (chk) chk.disabled = !!busy;
  if (up) up.disabled = !!busy;
  if (rb) rb.disabled = !!busy;
  if (go) go.disabled = !!busy || !(otaInfo && otaInfo.has_update);
}
function otaPickRun() {
  const inp = document.getElementById('upd-file');
  if (!inp) return;
  inp.value = '';
  inp.click();
}
async function otaUploadRun(inp) {
  const file = inp && inp.files && inp.files[0];
  if (inp) inp.value = '';
  if (!file) return;
  const msg = document.getElementById('upd-msg');
  const low = String(file.name || '').toLowerCase();
  if (!low.endsWith('.run') && !low.endsWith('.tar.gz') && !low.endsWith('.tgz')) {
    const em = '请选择官方发布的 .run 安装包文件';
    if (msg) { msg.textContent = em; msg.title = em; }
    toast('⚠️ ' + em);
    return;
  }
  if (file.size > 16 * 1024 * 1024) {
    const em = '安装包超过 16 MB 上限，请确认是否选错文件';
    if (msg) { msg.textContent = em; msg.title = em; }
    toast('⚠️ ' + em);
    return;
  }
  const szMb = (file.size / (1024 * 1024)).toFixed(2);
  if (!await uiConfirm({
    title: t('离线包升级'),
    message: '使用离线安装包「' + file.name + '」(' + szMb + ' MB) 升级系统？\n设备会强制校验官方数字签名与全部文件完整性，校验通过后覆盖程序并重启服务（约 5 秒），录像、配置与登录信息均保留。',
    okText: t('开始升级')
  })) return;

  otaSetBusy(true);
  if (msg) { msg.textContent = '正在上传离线包… 0%'; msg.title = msg.textContent; }
  try {
    const j = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/ota/upload', true);
      xhr.upload.onprogress = ev => {
        if (ev && ev.lengthComputable && ev.total > 0 && msg) {
          const pct = Math.min(100, Math.round(ev.loaded * 100 / ev.total));
          msg.textContent = pct >= 100 ? '上传完成，正在验签并校验完整性…' : ('正在上传离线包… ' + pct + '%');
          msg.title = msg.textContent;
        }
      };
      xhr.onload = () => {
        try {
          resolve(JSON.parse(xhr.responseText || '{}'));
        } catch (e) {
          reject(new Error('HTTP ' + xhr.status));
        }
      };
      xhr.onerror = () => reject(new Error('网络中断'));
      xhr.ontimeout = () => reject(new Error('上传或校验超时'));
      xhr.timeout = 180000;
      const fd = new FormData();
      fd.append('file', file, file.name);
      xhr.send(fd);
    });
    const txt = (j && j.msg) || (j && j.ok ? '升级成功，服务正在重启…' : '离线升级失败');
    if (msg) { msg.textContent = txt; msg.title = txt; }
    if (!j || !j.ok) {
      toast('❌ ' + txt);
      otaSetBusy(false);
      return;
    }
    toast('✅ ' + txt);
    otaWaitBack();
  } catch (e) {
    const em = '离线升级失败: ' + (e && e.message ? e.message : e);
    if (msg) { msg.textContent = em; msg.title = em; }
    toast('❌ ' + em);
    otaSetBusy(false);
  }
}
function syncUpdateIndicators(j) {
  const hasUpd = !!(j && j.has_update);
  const latest = (j && j.latest) ? String(j.latest).replace(/^v/i, '') : '';
  const curVer = (j && j.current) ? String(j.current).replace(/^v/i, '') : '';
  const g = document.getElementById('gear');
  if (g) {
    g.classList.toggle('hasupd', hasUpd);
    g.title = hasUpd && latest ? ('有新版本 v' + latest + ' · 点开设置可升级') : t('设置');
  }
  const bver = document.getElementById('bver');
  const btxt = document.getElementById('bver-txt');
  const bup = document.getElementById('bver-up');
  if (btxt && curVer) btxt.textContent = 'v' + curVer;
  if (bup) {
    if (hasUpd) bup.removeAttribute && bup.removeAttribute('hidden');
    else bup.setAttribute && bup.setAttribute('hidden', '');
    bup.hidden = !hasUpd;
  }
  if (bver) {
    bver.classList.toggle('hasupd', hasUpd);
    const curLabel = (btxt && btxt.textContent) || (curVer ? ('v' + curVer) : '');
    const tip = hasUpd && latest
      ? ('当前 ' + curLabel + ' · 发现新版本 v' + latest + '，点击升级')
      : ('当前版本 ' + curLabel);
    bver.title = tip;
    bver.setAttribute('aria-label', tip);
  }
}
function autoCheckOtaSilent() {
  if (typeof document !== 'undefined' && document.hidden) return;
  fetch('/api/ota/check', { cache: 'no-store' })
    .then(r => (r && r.ok ? r.json() : null))
    .then(j => { if (j) syncUpdateIndicators(j); })
    .catch(() => {});
}
/* 打开首页后自动静默检查一次（服务端结果缓存 10 分钟），有新版本时在版本号旁显示绿色向上小箭头并点亮设置提示 */
setTimeout(autoCheckOtaSilent, 1500);
setInterval(autoCheckOtaSilent, 10 * 60 * 1000);
function syncOverlayScroll() {
  const locked = document.body.classList.contains('watching') || document.body.classList.contains('settings-open');
  document.documentElement.classList.toggle('overlay-open', locked);
  if (locked) window.scrollTo(0, 0);
}
function openPanel(which) {
  closePlayer();
  document.getElementById('mask').classList.add('open');
  document.getElementById('panel').classList.add('open');
  document.body.classList.add('settings-open');
  syncOverlayScroll();
  document.getElementById('gear').setAttribute('aria-expanded', 'true');
  stab(which || 'storage');
  if (!which && matchMedia('(max-width:600px)').matches) settingsBack();
}
document.getElementById('gear').onclick = () => openPanel();
function settingsBack() {
  storageHelpClose();
  document.getElementById('panel').classList.remove('settings-detail');
}
function closePanel() {
  storageHelpClose();
  clearTimeout(storageTimer);
  ++storageRequest;
  document.getElementById('mask').classList.remove('open');
  document.getElementById('panel').classList.remove('open');
  document.body.classList.remove('settings-open');
  syncOverlayScroll();
  document.getElementById('gear').setAttribute('aria-expanded', 'false');
}

async function uploadFile(input, url, fields) {
  const f = input.files[0]; if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  for (const k in (fields || {})) fd.append(k, fields[k]);
  const r = await fetch(url, { method: 'POST', body: fd });
  const j = await r.json();
  toast(j.ok ? '✅ ' + j.msg : '❌ ' + j.msg);
  input.value = '';
  return j;
}

/* 皮肤 */
async function refreshSkins() {
  const j = await (await fetch('/api/skins')).json();
  const list = document.getElementById('skin-list'); list.innerHTML = '';
  if (!j.skins.length) { list.innerHTML = '<div class="hint">暂无皮肤, 使用默认外观</div>'; return; }
  for (const s of j.skins) {
    const d = document.createElement('div'); d.className = 'item';
    d.innerHTML = `<span class="n">${s}</span>` + (s === j.active ? '<span class="tag">使用中</span>' : '') +
      (s === j.active ? '' : `<button class="primary" onclick="applySkin('${s}')">应用</button>`) +
      `<button class="danger" onclick="delSkin('${s}')">删除</button>`;
    list.appendChild(d);
  }
}
async function applySkin(s) {
  await fetch('/api/skin/activate', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ name: s }) });
  toast('皮肤已应用: ' + s); injectSkin(); refreshSkins();
}
async function delSkin(s) {
  if (!await uiConfirm({ title: t('删除皮肤'), message: '确定删除皮肤 ' + s + ' 吗？', okText: t('删除'), danger: true })) return;
  await fetch('/api/skin/' + encodeURIComponent(s), { method: 'DELETE' });
  toast('已删除', 'success'); injectSkin(); refreshSkins();
}
async function injectSkin() {
  let el = document.getElementById('userskin');
  if (!el) { el = document.createElement('style'); el.id = 'userskin'; document.head.appendChild(el); }
  const r = await fetch('/api/skin');
  el.textContent = r.ok ? await r.text() : '';
}
document.getElementById('skin-file').onchange = async function () {
  const j = await uploadFile(this, '/api/upload/skin');
  if (j && j.ok) { refreshSkins(); if (j.activated) { injectSkin(); } }
};

/* 品牌: 标题栏的图标与名称 (服务端存 settings.json, 所有访客共用一套; 首屏直接由 HTML 内联避免二次请求) */
const BRAND = (typeof window !== 'undefined' && window.__TSF_BOOT__ && window.__TSF_BOOT__.brand) || { custom: '', logo: '', ver: 0 };
const BRAND_DEFAULT_NAME = 'SentryPod';
function brandName() { return BRAND.custom || BRAND_DEFAULT_NAME; }
function brandLogoURL() { return '/api/brand/logo?v=' + (BRAND.ver || 'd'); }
function applyBrand() {
  const nm = brandName();
  const n = document.getElementById('bname');
  if (n) n.textContent = nm;
  const p = document.getElementById('brand-prevname');
  if (p) p.textContent = nm;
  document.title = nm;
  const u = brandLogoURL();
  ['blogo', 'brand-prev'].forEach(id => {
    const el = document.getElementById(id);
    if (el && el.getAttribute('src') !== u) el.src = u;
  });
}
async function refreshBrand() {
  try {
    const j = await (await fetch('/api/settings', { cache: 'no-store' })).json();
    BRAND.custom = (j.brand_name || '').trim();
    BRAND.logo = j.brand_logo || '';
    BRAND.ver = j.brand_logo_v || 0;
  } catch (e) { /* 拿不到就用默认 */ }
  applyBrand();
  const inp = document.getElementById('brand-name');
  if (inp) inp.value = BRAND.custom;
}
async function saveBrandName() {
  const inp = document.getElementById('brand-name');
  const v = ((inp && inp.value) || '').trim();
  const j = await (await fetch('/api/brand/name', { method: 'POST',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: v }) })).json();
  if (!j.ok) { toast('❌ ' + (j.msg || '保存失败')); return; }
  BRAND.custom = v;
  applyBrand();
  toast(v ? '✅ 名称已改为 ' + v : '✅ 已恢复默认名称');
}
document.getElementById('brand-file').onchange = async function () {
  const j = await uploadFile(this, '/api/upload/brand-logo');
  if (j && j.ok) { await refreshBrand(); }
};
async function resetBrand() {
  if (!await uiConfirm({ title: t('恢复默认品牌'), message: '确定恢复默认图标与名称吗？', okText: t('恢复默认') })) return;
  const j = await (await fetch('/api/brand/reset', { method: 'POST' })).json();
  if (!j.ok) { toast('❌ ' + (j.msg || '操作失败')); return; }
  BRAND.custom = ''; BRAND.logo = ''; BRAND.ver = Date.now();
  const inp = document.getElementById('brand-name');
  if (inp) inp.value = '';
  applyBrand();
  toast('✅ 已恢复默认');
}

/* 锁车语音 */
async function refreshAudio() {
  const j = await (await fetch('/api/audio')).json();
  const mk = (arr, elid, isDone) => {
    const list = document.getElementById(elid); list.innerHTML = '';
    if (!arr.length) { list.innerHTML = '<div class="hint" style="margin:0">无</div>'; return; }
    for (const f of arr) {
      const d = document.createElement('div'); d.className = 'item';
      const lockTag = f === 'LockChime.wav' ? '<span class="tag">锁车音</span>' : '';
      d.innerHTML = `<span class="n">${f}</span>${lockTag}` +
        (isDone ? '' : `<button class="primary" onclick="setLock('${f}')">设为锁车音</button>`) +
        `<button class="danger" onclick="delAudio('${f}',${isDone})">删除</button>`;
      list.appendChild(d);
    }
  };
  mk(j.queue, 'audio-list', false);
  mk(j.done, 'audio-done', true);
}
async function setLock(f) {
  const r = await fetch('/api/audio/setlockchime', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ name: f }) });
  const j = await r.json();
  toast(j.ok ? '✅ 已设为锁车音 (LockChime.wav)' : '❌ ' + j.msg);
  refreshAudio();
}
async function delAudio(f, isDone) {
  if (!await uiConfirm({ title: t('删除音频'), message: '确定删除 ' + f + ' 吗？', okText: t('删除'), danger: true })) return;
  await fetch('/api/audio/' + encodeURIComponent(f) + '?done=' + (isDone ? 1 : 0), { method: 'DELETE' });
  refreshAudio();
}
document.getElementById('audio-file').onchange = async function () {
  const j = await uploadFile(this, '/api/upload/audio');
  if (j && j.ok) refreshAudio();
};

/* 文件管理器 */
let curDir = '';
let area = 'usb';  // 'usb' = 车机U盘镜像, 'archive' = 归档区
let fmSel = new Set();      // 已勾选的完整路径
let fmPending = null;       // 等待填目标目录的移动/复制任务
let usbAttached = false;    // 车机U盘是否处于网页管理(已挂载)状态
let browseRequest = 0;
function fmtSize(n) {
  if (n < 1024) return n + ' B';
  if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
  if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
  return (n / 1073741824).toFixed(2) + ' GB';
}
function fmUpdate() {
  const cnt = document.getElementById('fm-count');
  if (!cnt) return;
  cnt.textContent = '已选 ' + fmSel.size + ' 项';
  const all = document.getElementById('fm-all');
  const boxes = Array.from(document.querySelectorAll('#file-list .fm-chk'));
  const on = boxes.filter(b => b.checked).length;
  all.checked = boxes.length > 0 && on === boxes.length;
  all.indeterminate = on > 0 && on < boxes.length;
}
function fmToggle(p, checked, row) {
  if (checked) fmSel.add(p); else fmSel.delete(p);
  if (row) row.classList.toggle('fm-sel', !!checked);
  fmUpdate();
}
function fmAll(checked) {
  fmSel.clear();
  document.querySelectorAll('#file-list .fm-chk').forEach(b => {
    b.checked = checked;
    const row = b.closest('.item');
    if (row) row.classList.toggle('fm-sel', !!checked);
    if (checked) fmSel.add(b.dataset.p);
  });
  fmUpdate();
}
function fmDestCancel() {
  fmPending = null;
  const box = document.getElementById('fm-dest');
  if (box) box.style.display = 'none';
}
async function fmOp(op) {
  if (!fmSel.size) { toast('请先勾选文件或文件夹'); return; }
  const items = Array.from(fmSel);
  if (op === 'rename') {
    if (items.length !== 1) { toast('重命名只能选中一项'); return; }
    const cur = items[0].split('/').pop();
    const nn = await uiPrompt({ title: t('重命名'), message: t('新名称 (可含中文):'), value: cur, okText: t('重命名') });
    if (!nn || nn === cur) return;
    fmSend({ area, op, items, name: nn });
    return;
  }
  if (op === 'delete') {
    const preview = items.slice(0, 3).map(x => x.split('/').pop()).join('、');
    if (!await uiConfirm({
      title: t('删除文件'),
      message: '确定删除选中的 ' + items.length + ' 项吗？\n' + preview + (items.length > 3 ? ' …' : '') + '\n\n文件夹会连同里面所有内容一起删除，且不可恢复。',
      okText: t('删除'),
      danger: true
    })) return;
    fmSend({ area, op, items });
    return;
  }
  fmPending = { area, op, items };
  const box = document.getElementById('fm-dest');
  const inp = document.getElementById('fm-dest-input');
  box.style.display = 'flex';
  inp.value = curDir;
  inp.placeholder = area === 'usb' ? '目标目录, 留空=U盘根目录' : '目标目录, 如 /archive/files';
  inp.focus();
}
async function fmDestGo() {
  if (!fmPending) return;
  const dest = document.getElementById('fm-dest-input').value.trim();
  if (area === 'usb' && dest.startsWith('/')) { toast('车机U盘请填相对路径 (留空=根目录)'); return; }
  if (area === 'archive' && !dest.startsWith('/archive')) { toast('归档区请填 /archive 开头的绝对路径'); return; }
  const b = fmPending;
  fmDestCancel();
  const verb = b.op === 'move' ? '移动' : '复制';
  if (!await uiConfirm({
    title: t(verb + '文件'),
    message: '把选中的 ' + b.items.length + ' 项' + verb + '到\n' + (dest || '(U盘根目录)') + ' ？\n\n同名会被跳过；复制大视频可能占满U盘空间。',
    okText: t('确认' + verb)
  })) return;
  fmSend({ area: b.area, op: b.op, items: b.items, dest });
}
async function fmSend(payload) {
  toast('⏳ 正在处理…');
  let j;
  try {
    const r = await fetch('/api/fm', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    j = await r.json();
  } catch (e) { toast('❌ 请求失败: ' + e); return; }
  let msg = (j.ok ? '✅ ' : '❌ ') + (j.msg || '');
  if (j.failed && j.failed.length) msg += ' | ' + j.failed.slice(0, 2).join('; ');
  toast(msg);
  fmSel.clear();
  fmDestCancel();
  refreshFiles();
}
async function purgeTeslaCam() {
  if (area !== 'usb') { toast('请先切换到「车机U盘」'); return; }
  if (!usbAttached) { toast('请先点「连接车机U盘」, 连上后才能清空录像'); return; }
  if (!await uiConfirm({
    title: t('清空 TeslaCam 全部录像'),
    message: '将永久删除车机U盘 TeslaCam/ 内的全部录像文件与事件文件夹。\n\n• 保留 TeslaCam 及 RecentClips / SavedClips / SentryClips 目录结构\n• 不影响 Boombox、Wraps 等其他根目录\n• 操作期间会临时断开车机读取',
    checkText: t('我已知晓此操作不可撤销，确认清空全部录像'),
    okText: t('清空全部录像'),
    danger: true
  })) return;
  await fmSend({ area: 'usb', op: 'purge_teslacam', items: [] });
}
/* ---------- 涂装 (Wraps) ---------- */
let wrapAttached = false;   // 与文件管理共用同一个 U 盘管理状态
function wrapStatusHtml(attached) {
  return usbStatusHtml(attached, 'wraps');
}
async function wrapAttach() {
  toast('⏳ 正在连接 (车机读取将断开几秒)...');
  const j = await (await fetch('/api/usb/attach', { method: 'POST' })).json();
  toast(j.ok ? '✅ 已连接车机U盘' : '❌ ' + j.msg);
  await refreshWraps();
}
async function wrapDetach() {
  const j = await (await fetch('/api/usb/detach', { method: 'POST' })).json().catch(() => ({}));
  toast(j.ok ? '✅ ' + t('已恢复车机导出') : '❌ ' + t(j.msg || '恢复失败'));
  await refreshWraps();
}
async function refreshWraps() {
  const st = document.getElementById('wraps-status');
  const grid = document.getElementById('wraps-grid');
  let j;
  try {
    j = await (await fetch('/api/usb/browse?dir=' + encodeURIComponent('Wraps'))).json();
  } catch (e) { return; }
  wrapAttached = !!j.attached;
  st.innerHTML = wrapStatusHtml(wrapAttached);
  grid.innerHTML = '';
  if (!j.ok) {
    grid.innerHTML = wrapAttached
      ? '<div class="hint">Wraps 目录不存在, 上传图片会自动创建</div>'
      : '<div class="hint">U盘未连接管理 (车机正常读写中), 点上方「连接车机U盘」后可查看 / 上传图片</div>';
    return;
  }
  const files = j.files || [];
  if (!files.length) { grid.innerHTML = '<div class="hint">Wraps 目录为空, 上传图片即可在车机上选用</div>'; return; }
  for (const f of files) {
    const box = document.createElement('div');
    box.className = 'wrap-file';
    const img = document.createElement('img');
    img.src = '/usbdl?path=' + encodeURIComponent('Wraps/' + f.name);
    img.onclick = () => window.open('/usbdl?path=' + encodeURIComponent('Wraps/' + f.name));
    const cap = document.createElement('div');
    cap.textContent = f.name;
    cap.className = 'wrap-name';
    const btn = document.createElement('button');
    btn.className = 'mini danger'; btn.textContent = t('删除');
    btn.onclick = async () => {
      if (!await uiConfirm({ title: t('删除涂装图片'), message: t('确定删除') + ' Wraps/' + f.name + ' ？', okText: t('删除'), danger: true })) return;
      const r = await fetch('/api/usb?path=' + encodeURIComponent('Wraps/' + f.name), { method: 'DELETE' });
      const rj = await r.json().catch(() => ({}));
      toast(rj.ok ? '✅ ' + t('已删除') : '❌ ' + (rj.msg || t('删除失败')));
      refreshWraps();
    };
    box.append(img, cap, btn);
    grid.appendChild(box);
  }
}
document.getElementById('wraps-file').onchange = async function () {
  if (!this.files || !this.files.length) return;
  if (!wrapAttached) { toast('请先点「连接车机U盘」, 连上后再上传'); this.value = ''; return; }
  for (const f of this.files) {
    const fd = new FormData(); fd.append('file', f); fd.append('path', 'Wraps');
    try {
      const r = await fetch('/api/upload/usb', { method: 'POST', body: fd });
      const j = await r.json();
      toast((j.ok ? '✅ ' : '❌ ') + f.name + ' — ' + (j.msg || ''));
    } catch (e) { toast('❌ ' + f.name + ' — ' + t('上传失败')); }
  }
  this.value = '';
  await refreshWraps();
};
function switchArea(a) {
  area = a;
  document.getElementById('st-files').classList.toggle('active', a === 'usb');
  document.getElementById('st-archive').classList.toggle('active', a === 'archive');
  document.getElementById('settings-title').textContent = document.getElementById(a === 'usb' ? 'st-files' : 'st-archive').textContent;
  const usbBtn = document.getElementById('area-usb'), arcBtn = document.getElementById('area-archive');
  if (usbBtn) usbBtn.classList.toggle('active', a === 'usb');
  if (arcBtn) arcBtn.classList.toggle('active', a === 'archive');
  document.getElementById('usb-hint').style.display = a === 'usb' ? '' : 'none';
  document.getElementById('arch-hint').style.display = a === 'archive' ? '' : 'none';
  document.getElementById('purge-box').style.display = a === 'usb' ? 'flex' : 'none';
  curDir = a === 'usb' ? '' : '/archive/files';
  refreshFiles();
}
function usbStatusHtml(attached, section) {
  const wraps = section === 'wraps';
  if (!attached) {
    return '<div class="usb-management">' +
      '⚠ U盘当前未连接管理 (车机正常读写中)<br>' +
      '<button class="mini primary" onclick="' + (wraps ? 'wrapAttach()' : 'usbAttach()') + '"><svg class="ic"><use href="#i-link"/></svg>连接车机U盘 (临时断开车机读取)</button></div>';
  }
  return '<div class="usb-management attached">' +
    (wraps ? '🟢 已连接 — 上传的图片会直接写入车机U盘 Wraps/ 目录' : '🟢 已连接 — U盘已从车机临时断开, 你在网页上的改动会直接写入车机U盘') + '<br>' +
    '<small>断开满 5 分钟无操作会自动恢复车机导出</small><br>' +
    '<button class="mini" onclick="' + (wraps ? 'wrapDetach()' : 'usbDetach()') + '">✅ 恢复车机导出</button></div>';
}
async function usbAttach() {
  toast('⏳ 正在连接 (车机读取将断开几秒)...');
  const r = await fetch('/api/usb/attach', { method: 'POST' });
  const j = await r.json();
  toast(j.ok ? '✅ 已连接车机U盘' : '❌ ' + j.msg);
  curDir = '';
  refreshFiles();
}
async function usbDetach() {
  const j = await (await fetch('/api/usb/detach', { method: 'POST' })).json();
  toast(j.ok ? '✅ ' + t('已恢复车机导出') : '❌ ' + t(j.msg));
  document.getElementById('dir-nav').style.display = 'none';
  refreshFiles();
}
function goDir(d) {
  if (area === 'usb') {
    d = (d || '').trim().replace(/^\/+|\/+$/g, '');
    refreshFiles(d);
  } else {
    d = (d || '').trim().replace(/\/+$/, '') || '/archive';
    if (d !== '/archive' && !d.startsWith('/archive/')) { toast('❌ 仅支持 /archive 内的路径'); return; }
    refreshFiles(d);
  }
}
function localizeFileAction(button) {
  const label = t(button.dataset.fileAction);
  button.title = label;
  button.setAttribute('aria-label', label);
}
function fileActionButton(label, icon, styleClass) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = styleClass + ' fm-mini';
  button.dataset.fileAction = label;
  button.innerHTML = `<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-${icon}"/></svg>`;
  localizeFileAction(button);
  return button;
}
async function refreshFiles(dir) {
  const request = ++browseRequest;
  if (dir !== undefined) curDir = dir;
  fmSel.clear();
  fmDestCancel();
  const statusEl = document.getElementById('usb-status');
  const nav = document.getElementById('dir-nav');
  const crumb = document.getElementById('crumb');
  const list = document.getElementById('file-list');
  let j;
  if (area === 'usb') {
    j = await (await fetch('/api/usb/browse?dir=' + encodeURIComponent(curDir))).json();
    if (request !== browseRequest) return;
    statusEl.style.display = 'block';
    statusEl.innerHTML = usbStatusHtml(j.attached);
    usbAttached = !!j.attached;
    if (!j.attached) { nav.style.display = 'none'; list.innerHTML = ''; fmUpdate(); return; }
    nav.style.display = 'block';
  } else {
    j = await (await fetch('/api/browse?dir=' + encodeURIComponent(curDir))).json();
    if (request !== browseRequest) return;
    statusEl.style.display = 'none';
    if (!j.ok) { toast('❌ ' + (j.msg || '目录不可访问')); return; }
    nav.style.display = 'block';
  }
  curDir = area === 'usb' ? j.dir : j.virtual_dir;
  document.getElementById('dest-dir').value = curDir;
  crumb.innerHTML = '';
  const mkLink = (label, target, usbRoot = false) => {
    const a = document.createElement('a');
    a.href = '#';
    if (usbRoot) {
      a.innerHTML = '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-car"/></svg> ';
      const text = document.createTextNode(t(label));
      text[ZH_TXT] = label;
      text[ZH_TV] = text.nodeValue;
      a.append(text);
    } else {
      a.translate = false;
      a.textContent = label;
    }
    a.onclick = event => { event.preventDefault(); goDir(target); };
    crumb.appendChild(a);
    const s = document.createElement('span'); s.textContent = ' / ';
    crumb.appendChild(s);
  };
  if (area === 'usb') {
    mkLink('U盘根目录', '', true);
    let acc = '';
    for (const seg of curDir.split('/').filter(Boolean)) {
      acc = acc ? acc + '/' + seg : seg;
      mkLink(seg, acc);
    }
  } else {
    let acc = '';
    for (const seg of curDir.split('/').filter(Boolean)) { acc += '/' + seg; mkLink(seg, acc); }
  }
  list.innerHTML = '';
  let empty = true;
  const mkChk = (full, row) => {
    const c = document.createElement('input');
    c.type = 'checkbox'; c.className = 'fm-chk'; c.dataset.p = full;
    c.onchange = () => fmToggle(full, c.checked, row);
    return c;
  };
  for (const d of j.dirs) {
    empty = false;
    const full = area === 'usb' ? (curDir ? curDir + '/' + d : d) : curDir + '/' + d;
    const el = document.createElement('div'); el.className = 'item';
    const n = document.createElement('a'); n.className = 'n folder-link'; n.href = '#';
    n.translate = false;
    n.innerHTML = '<svg class="ic" aria-hidden="true" focusable="false"><use href="#i-folder"/></svg>';
    n.append(' ' + d);
    n.onclick = event => { event.preventDefault(); goDir(full); };
    el.append(mkChk(full, el), n);
    list.appendChild(el);
  }
  for (const f of j.files) {
    empty = false;
    const full = area === 'usb' ? (curDir ? curDir + '/' + f.name : f.name) : curDir + '/' + f.name;
    const el = document.createElement('div'); el.className = 'item';
    const n = document.createElement('span'); n.className = 'n'; n.textContent = f.name;
    const tag = document.createElement('span'); tag.className = 'tag'; tag.textContent = fmtSize(f.size || 0);
    const btnDl = fileActionButton('下载', 'download', 'primary');
    btnDl.onclick = async () => {
      const url = (area === 'usb' ? '/usbdl?path=' : '/dl?path=') + encodeURIComponent(full);
      if (area !== 'usb') { location.href = url; return; }   // 归档区可能是大视频, 走浏览器流式下载
      try {   // U盘文件多为小件: fetch 成 blob, 失败只弹提示, 不再整页跳走
        const r = await fetch(url);
        if (!r.ok) { toast('❌ ' + t('文件读不到, U盘可能已自动恢复车机导出, 请重新连接')); return; }
        const b = await r.blob();
        const a = document.createElement('a');
        a.href = URL.createObjectURL(b); a.download = f.name;
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 60000);
      } catch (e) { toast('❌ ' + t('下载失败')); }
    };
    const btnDel = fileActionButton('删除', 'trash', 'danger');
    btnDel.onclick = () => delFile(full);
    el.append(mkChk(full, el), n, tag, btnDl, btnDel);
    list.appendChild(el);
  }
  if (empty) list.innerHTML = '<div class="hint" style="margin:0">' + t('空目录') + '</div>';
  fmUpdate();
}
async function delFile(p) {
  if (!await uiConfirm({ title: t('删除文件'), message: '确定删除 ' + (area === 'usb' ? 'U盘/' : '') + p + ' 吗？', okText: t('删除'), danger: true })) return;
  const url = area === 'usb' ? '/api/usb?path=' : '/api/file?path=';
  try {
    const result = await (await fetch(url + encodeURIComponent(p), { method: 'DELETE' })).json();
    toast(result.ok ? '已删除' : result.msg || '删除失败');
    if (result.ok) refreshFiles();
  } catch (error) { toast('删除结果未确认，请刷新后查看'); }
}
document.getElementById('anyfile-file').onchange = async function () {
  const url = area === 'usb' ? '/api/upload/usb' : '/api/upload/file';
  const j = await uploadFile(this, url, { path: area === 'usb' ? curDir : curDir });
  if (j && j.ok) refreshFiles();
};

initialDictionary.then(pack => {
  if (!languageRequest) {
    LANG = pack ? initialLanguage : 'zh';
    dictionary = pack || {};
  }
  applyLang();
  updateThemeButton();
  document.documentElement.classList.remove('language-pending');
  if (!pack && !languageRequest) toast('语言包加载失败，请重试');
  // 优先发起 /api/events 占首槽，再并行拉取轻量的同步状态、系统状态与皮肤，避免超过 6 连接上限排队
  load();
  refreshLive();
  refreshSystemStatus();
  injectSkin();
});
// 字体与飞书私聊状态延后预热，不抢占首屏事件列表与缩略图连接槽（打开导出面板时会按需立即拉取）
setTimeout(() => {
  loadFontInfo().then(paintFont);
  loadFeishuReady();
  if (typeof diagBootSync === 'function') diagBootSync();
}, 1500);
