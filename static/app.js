/* === 00-state-i18n.js === */
let data = {}, cur = null, syncTimer = null, currentCat = 'SentryClips', lastSig = '', reasonFilter = 'all', dateFilter = 'all';
let curClips = [], curClipIx = 0, TEL = null;

/* ---------- 多语言 ----------
   字典以中文原文为 key; 静态文案由 applyLang() 遍历 DOM 替换, 动态文案在生成时用 t() 包一层。
   切回中文时从节点上保存的原文还原, 不会叠加翻译。 */
let LANG = 'zh', dictionary = {}, languageRequest = 0;
function t(s) {
  if (!s || LANG === 'zh') return s;
  return dictionary[s] || s;
}
function langName(code) {
  const l = LANGS.find(x => x[0] === code);
  return l ? l[1] : code;
}
const ZH_TXT = '__zh', ZH_TV = '__tv', ZH_ATTR = '__zha';
function translateContent(root) {
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
  const nodes = [];
  while (w.nextNode()) nodes.push(w.currentNode);
  for (const n of nodes) {
    const p = n.parentNode;
    if (!p) continue;
    const tag = p.nodeName;
    if (tag === 'SCRIPT' || tag === 'STYLE') continue;
    if (p.translate === false) continue;
    if (p.id === 'bname' || p.id === 'brand-prevname') continue;   // 品牌名由 applyBrand 单独管, 不参与翻译
    const cur = n.nodeValue;
    if (n[ZH_TXT] !== undefined && cur !== n[ZH_TV] && cur !== n[ZH_TXT]) n[ZH_TXT] = cur;
    if (n[ZH_TXT] === undefined) n[ZH_TXT] = cur;
    const raw = n[ZH_TXT], key = (raw || '').trim();
    if (!key) continue;
    const val = t(key);
    const translated = (val === key) ? raw : raw.replace(key, val);
    if (n.nodeValue !== translated) n.nodeValue = translated;
    n[ZH_TV] = translated;
  }
  root.querySelectorAll('[placeholder],[title]').forEach(el => {
    if (el.hasAttribute('data-file-action')) {
      localizeFileAction(el);
      return;
    }
    ['placeholder', 'title'].forEach(a => {
      if (!el.hasAttribute(a)) return;
      el[ZH_ATTR] = el[ZH_ATTR] || {};
      if (el[ZH_ATTR][a] === undefined) el[ZH_ATTR][a] = el.getAttribute(a);
      const raw = el[ZH_ATTR][a], key = (raw || '').trim();
      if (!key) return;
      const val = t(key);
      el.setAttribute(a, val === key ? raw : raw.replace(key, val));
    });
  });
}
function applyLang() {
  document.documentElement.lang = (LANG === 'zh') ? 'zh-CN' : LANG;
  translateContent(document.body);
  renderLangGrid();
  applyBrand();
}
function renderLangGrid() {
  const g = document.getElementById('lang-grid');
  if (!g) return;
  g.innerHTML = LANGS.map(([c, n]) =>
    '<button class="' + (c === LANG ? 'on' : '') + '" onclick="setLang(\'' + c + '\')">' +
    n + '<span class="code">' + c.toUpperCase() + '</span></button>').join('');
}
async function setLang(code) {
  if (!supportedLanguage(code)) return;
  const request = ++languageRequest;
  let pack;
  try { pack = await fetchLanguage(code); }
  catch {
    if (request === languageRequest) toast('语言包加载失败，请重试');
    return;
  }
  if (request !== languageRequest) return;
  LANG = code; dictionary = pack;
  try { localStorage.setItem('tsf_lang', code); } catch (e) {}
  recordingRows.clear();
  applyLang();
  updateThemeButton();
  updateRecordingActions();
  if (libraryReady) renderLibrary();
}

/* ---------- 主题: 自动(跟系统) / 浅色 / 深色, 手动循环切换并记住 ---------- */
const THEME_ICONS = { auto: 'i-theme', light: 'i-sun', dark: 'i-moon' };
function updateThemeButton() {
  const mode = themeMode;
  const b = document.getElementById('theme');
  if (b) { b.innerHTML = '<svg class="ic"><use href="#' + (THEME_ICONS[mode] || 'i-theme') + '"/></svg>';
    b.title = t('主题') + ': ' + t(mode === 'auto' ? '跟随系统' : mode === 'light' ? '浅色' : '深色'); }
  const pick = document.getElementById('theme-pick');
  if (pick) pick.querySelectorAll('button').forEach(btn => btn.classList.toggle('on', btn.dataset.themeMode === mode));
}
function setThemeMode(mode) {
  if (!['auto', 'light', 'dark'].includes(mode)) return;
  themeMode = mode;
  try { localStorage.setItem('tsf_theme', themeMode); } catch (e) {}
  paintTheme();
  updateThemeButton();
}
updateThemeButton();
/* ---------- 可选界面风格: 默认 / Apple / Claude / 像素 ----------
   只切换 html[data-style], 配色与圆角交给 CSS; 选择存本地并同步到服务端,
   换手机/浏览器也能保持一致。和深/浅色主题互不影响 */
function applyStyle(s) {
  if (STYLE_LIST.indexOf(s) < 0) s = 'default';
  if (s === 'default') delete document.documentElement.dataset.style;
  else document.documentElement.dataset.style = s;
  const box = document.getElementById('style-pick');
  if (box) box.querySelectorAll('button').forEach(b => b.classList.toggle('on', b.dataset.style === s));
}
function setStyle(s) {
  if (STYLE_LIST.indexOf(s) < 0) return;
  applyStyle(s);
  try { localStorage.setItem(STYLE_KEY, s); } catch (e) {}
  try {
    fetch('/api/ui/style', { method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ style: s }) }).catch(() => {});
  } catch (e) {}
}
applyStyle(initialStyle);
function toggleStor() {
  const c = document.getElementById('storcard'), b = document.getElementById('stortog');
  if (!c || !b) return;
  const open = c.classList.toggle('open');
  b.setAttribute('aria-expanded', open ? 'true' : 'false');
}
/* 清晰度偏好按播放入口保存。 */
const Q_LIST = [['orig', '原画'], ['720p', '720p'], ['480p', '480p'], ['360p', '360p']];
const localAddress = /^(localhost$|127\.|192\.168\.|10\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|172\.(1[6-9]|2\d|3[01])\.|\[::1\]$)/i.test(location.hostname);
const defaultQuality = localAddress ? 'orig' : '480p';
let curQ = localStorage.getItem('tsfq3') || defaultQuality;
/* 苹果设备: 合成改走设备端 (Safari 的 MediaRecorder 只能出 webm, 微信不认) */
const IS_IOS = /iPad|iPhone|iPod/.test(navigator.userAgent) ||
               (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
if (!Q_LIST.some(x => x[0] === curQ)) curQ = defaultQuality;
function renderQSel() {
  const curLabel = (Q_LIST.find(x => x[0] === curQ) || Q_LIST[0])[1];
  document.getElementById('qsel').innerHTML =
    `<button class="qbtn ${curQ !== 'orig' ? 'on' : ''}" onclick="toggleQ(event)"><span>${curLabel}</span><svg class="qbtn-ic" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.6 7.6 6 4.2l3.4 3.4"/></svg></button>` +
    '<div class="qmenu">' + Q_LIST.map(([k, label]) =>
      `<button class="${k === curQ ? 'on' : ''}" onclick="setQuality('${k}')">${label}</button>`).join('') + '</div>';
}
function toggleQ(e) {
  if (e) e.stopPropagation();
  document.getElementById('qsel').classList.toggle('open');
}
function closeQ() {
  ['qsel', 'expq', 'spdsel'].forEach(id => { const el = document.getElementById(id); if (el) el.classList.remove('open'); });
}
document.addEventListener('click', closeQ);
function setQuality(q) {
  closeQ();
  if (q === curQ) return;
  curQ = q;
  localStorage.setItem(liveMode ? 'tsfliveq' : 'tsfq3', q);
  renderQSel();
  if (curClips.length) showClip(curClipIx, playbackOffset());
}
const CATS_NAME = (typeof window !== 'undefined' && window.__TSF_BOOT__ && window.__TSF_BOOT__.catNames) || {};
/* event.json 里的 reason → 中文名 (reason 是自由文本, 新值靠前缀匹配兜底) */
const REASON_LABEL = {
  sentry_aware_object_detection: '哨兵警觉',
  sentry_aware_door: '车门拉动',
  sentry_aware_handle: '车门拉动',
  sentry_aware_accel: '遭遇袭击',
  sentry_panic: '遭遇袭击',
  sentry_trigger: '哨兵模式触发',
  user_interaction_dashcam_saved: '手动保存',
  user_interaction_dashcam_menu: '行车记录仪菜单保存',
  user_interaction_dashcam_icon_tapped: '点击行车记录仪图标',
  user_interaction_dashcam_launcher_action_tapped: '点击行车记录仪图标',
  user_interaction_honk: '按喇叭保存',
  vehicle_auto_emergency_braking: '自动紧急制动',
  vehicle_collision: '碰撞触发'
};
function reasonLabel(r) {
  if (!r) return '';
  if (REASON_LABEL[r]) return t(REASON_LABEL[r]);
  for (const k in REASON_LABEL) if (r.indexOf(k) === 0) return t(REASON_LABEL[k]);
  return r;
}
const EMPTY_HTML = document.getElementById('empty').innerHTML;
const THUMB_PLACEHOLDER = '<div class="ph"><svg class="ic" aria-hidden="true" focusable="false"><use href="#i-image"/></svg></div>';
/* Model 3/Y (HW3) 只有 4 路: front / back / left_repeater / right_repeater
   Model S/X 与 HW4 车型才有 6 路 (含 left_pillar / right_pillar)
   页面按每个事件实际的文件数自适应, 不写死路数 */
const CAM_NAME = { front:'前视', back:'后视', left_repeater:'左前翼', right_repeater:'右前翼',
                   left_pillar:'左B柱', right_pillar:'右B柱' };
/* 排列顺序按「位置成对」：
   4 路(3/Y)      第1排 前视 后视 / 第2排 左前翼 右前翼
   6 路(S/X,HW4)  第1排 左B柱 前视 右B柱 / 第2排 左前翼 后视 右前翼
   这样左右对称, 前后同一排, 一眼能看出方位 */
const CAM_ORDER_4 = ['front','back','left_repeater','right_repeater','left_pillar','right_pillar'];
const CAM_ORDER_6 = ['left_pillar','front','right_pillar','left_repeater','back','right_repeater'];
const CAM_ORDER_6_PORTRAIT = ['front','back','left_pillar','right_pillar','left_repeater','right_repeater'];
function camLabel(c) { return t(CAM_NAME[c] || c || '画面'); }
function fmtFull(n) {
  const m = (n || '').match(/^(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})/);
  return m ? `${m[1]}/${m[2]}/${m[3]} ${m[4]}:${m[5]}:00` : n;
}
/* 事件展示时间: 有 event.json 就用触发时刻, 否则退回目录名
   (目录名是录制收尾时间, 常在触发之后几十秒, 直接显示会让人以为定位错了) */
function evTime(ev) {
  if (ev && ev.end) return fmtFull(ev.name) + '–' + ev.end.slice(11, 19).replace(/-/g, ':');
  const m = String((ev && ev.meta && ev.meta.timestamp) || '')
    .match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})/);
  if (m) return `${m[1]}/${m[2]}/${m[3]} ${m[4]}:${m[5]}:${m[6]}`;
  return fmtFull(ev && ev.name);
}
function camShort(c) {
  const m = {front:'前',back:'后',left_repeater:'左',right_repeater:'右',left_pillar:'左',right_pillar:'右'};
  return m[c] || (camLabel(c) || '画').slice(0, 1);
}
let inspectorTab = 'tel';
function switchInspector(tab) {
  inspectorTab = tab === 'file' ? 'file' : 'tel';
  const isTel = inspectorTab === 'tel';
  const tTab = byId('ins-tab-tel'), fTab = byId('ins-tab-file');
  const tPane = byId('ins-pane-tel'), fPane = byId('ins-pane-file');
  if (tTab) { tTab.classList.toggle('on', isTel); tTab.setAttribute('aria-selected', String(isTel)); }
  if (fTab) { fTab.classList.toggle('on', !isTel); fTab.setAttribute('aria-selected', String(!isTel)); }
  if (tPane) { tPane.classList.toggle('on', isTel); tPane.hidden = !isTel; }
  if (fPane) { fPane.classList.toggle('on', !isTel); fPane.hidden = isTel; }
  const open = byId('tp-details').classList.contains('open');
  const tpFold = byId('tp-fold'), icFold = byId('ic-fold');
  if (tpFold) { tpFold.setAttribute('aria-expanded', String(open)); tpFold.classList.toggle('on', open); }
  if (icFold) { icFold.setAttribute('aria-expanded', String(open && !isTel)); icFold.classList.toggle('on', open && !isTel); }
  if (isTel && typeof renderTelDetails === 'function') {
    renderTelDetails(TEL && TEL.frames && TEL.frames.length ? telFrameAt(playbackOffset()) : null, TEL);
  }
}
function openInspector(tab) {
  const details = byId('tp-details'), player = byId('player');
  const alreadyOpen = details.classList.contains('open');
  details.classList.add('open');
  byId('tp-details-shade').classList.add('open');
  if (player) player.classList.add('inspector-open');
  switchInspector(tab);
  if (!alreadyOpen) {
    layoutPlayer();
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(layoutPlayer);
  }
}
function toggleDetail() {
  const details = byId('tp-details');
  if (details.classList.contains('open') && inspectorTab === 'file') { closeFileInfo(); return; }
  openInspector('file');
}
function closeFileInfo() {
  closeTelDetails();
}
function fmtName(n) {
  const m = (n || '').match(/^(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})/);
  return m ? m[2] + '-' + m[3] + ' ' + m[4] + ':' + m[5] : n;
}
function camSort(vs) {
  const order = vs.length > 4 ? CAM_ORDER_6 : CAM_ORDER_4;
  return vs.slice().sort((a, b) => {
    const ia = order.indexOf(a.cam), ib = order.indexOf(b.cam);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });
}
/* 事件目录里通常有多组片段 (每分钟一组, 每组 4~6 路), 按组切开 */
function clipKeyOf(v) {
  const f = v.f || v.url.split('/').pop();
  return f.replace(/\.mp4$/i, '').replace(/-[^-]+$/, '');
}
function groupVideos(vids) {
  const m = new Map();
  for (const v of camSort(vids || [])) {
    const k = clipKeyOf(v);
    if (!m.has(k)) m.set(k, []);
    m.get(k).push(v);
  }
  return [...m.keys()].sort().map(k => ({ key: k, vids: m.get(k) }));
}
function curVids() { return (curClips[curClipIx] || { vids: [] }).vids; }
function gridDims(n) {
  if (n <= 1) return [1, 1];
  if (n === 2) return [2, 1];
  if (n <= 4) return [2, 2];
  if (n <= 6) return window.innerWidth <= 700 ? [2, 3] : [3, 2];
  const c = window.innerWidth <= 700 ? 2 : 3;
  return [c, Math.ceil(n / c)];
}

/* === 10-library.js === */
let libraryReady = false, libraryLoadPending = false;
async function load() {
  if (libraryLoadPending) return;
  libraryLoadPending = true;
  if (!libraryReady) {
    byId('library-status-text').textContent = t('正在加载录像');
    byId('library-retry').hidden = true;
  }
  try {
    const response = await fetch('/api/events');
    if (!response.ok) throw Error(response.status);
    const events = await response.json();
    if (!events || !Array.isArray(events[currentCat])) throw Error('Invalid event list');
    lastSig = sigOf(events);
    data = events;
  } catch {
    if (!libraryReady) {
      byId('library-status-text').textContent = t('录像加载失败');
      byId('library-retry').hidden = false;
    }
    return;
  } finally {
    libraryLoadPending = false;
  }
  libraryReady = true;
  byId('library-status').hidden = true;
  renderLibrary();
  openDeepLink();
}
function renderLibrary() {
  const tabs = document.getElementById('tabs');
  tabs.innerHTML = '';
  const liveOpen = liveMode;
  for (const c of Object.keys(data)) {
    const b = document.createElement('button');
    b.className = 'tab' + (!liveOpen && c === currentCat ? ' active' : '');
    b.dataset.category = c;
    b.innerHTML = `<span class="tl">${t(CATS_NAME[c] || c)}</span><span class="tn">${data[c].length}</span>`;
    b.onclick = () => {
      closePanel();
      document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
      b.classList.add('active');
      currentCat = c; reasonFilter = 'all'; dateFilter = 'all';
      closePlayer(true);
      render(c);
      window.scrollTo(0, 0);
    };
    tabs.appendChild(b);
  }
  /* 实时预览与分类页签同级 */
  const lv = document.createElement('button');
  lv.className = 'tab' + (liveOpen ? ' active' : '') + (lastLiveRecording ? ' is-rec' : '');
  lv.id = 'tab-live';
  lv.innerHTML = `<span class="tl">${t('实时预览')}</span>`;   // 与其它页签同结构 (单行分段控件里才不会错位)
  lv.onclick = () => {
    closePanel();
    document.querySelectorAll('.tab').forEach(x => x.classList.remove('active'));
    lv.classList.add('active');
    if (liveMode && byId('player')?.classList.contains('open')) return;
    openLive();
  };
  tabs.appendChild(lv);
  document.getElementById('stat').textContent = `${t('归档')} ${Object.values(data).reduce((a, v) => a + v.length, 0)} ${t('条')}`;
  renderQSel();
  render(currentCat);
}

/* 支持 ?ev=SentryClips/2026-11-04_12-30-00 直接打开某个事件 */
let deepLinkUsed = false;
function openDeepLink() {
  if (deepLinkUsed) return;
  deepLinkUsed = true;
  const q = new URLSearchParams(location.search);
  /* ?date=2026-11-03 只看某一天 */
  const qd = q.get('date');
  if (/^\d{4}-\d{2}-\d{2}$/.test(qd || '')) { dateFilter = qd; render(currentCat); }
  /* ?cat=SavedClips 直接切到某个分类 */
  const qc = q.get('cat');
  if (qc && Object.keys(data).includes(qc)) {
    const tabs = document.getElementById('tabs');
    [...tabs.children].forEach(b => b.classList.remove('active'));
    const idx = Object.keys(data).indexOf(qc);
    if (tabs.children[idx]) tabs.children[idx].classList.add('active');
    currentCat = qc; reasonFilter = 'all'; render(qc);
  }
  const m = q.get('ev');
  if (!m) return;
  const keys = Object.keys(data);
  for (const c of keys) {
    const name = m.startsWith(c + '/') ? m.slice(c.length + 1) : m;
    const ev = (data[c] || []).find(e => e.name === name || e.clips?.includes(name));
    if (!ev) continue;
    const tabs = document.getElementById('tabs');
    [...tabs.children].forEach(b => b.classList.remove('active'));
    const idx = keys.indexOf(c);
    if (tabs.children[idx]) tabs.children[idx].classList.add('active');
    currentCat = c; reasonFilter = 'all'; render(c);
    openPlayer(ev, false, q.get('cam'), name).then(ok => { if (ok && q.get('exp') === '1') openExport(); });
    return;
  }
}

function sigOf(d) {
  return Object.keys(d).map(c => c + ':' + d[c].map(e => e.name + '/' + e.videos.length + '/' + !!e.locked + '/' + !!e.in_archive + '/' + !!e.lock_unknown).join(',')).join('|');
}

/* 容量条配色: <30% 绿 / 30%~85% 蓝 / >85% 红 (三行同规则) */
function storColor(pct) {
  if (!(pct > 0)) return '#4cc38a';
  if (pct > 85) return '#e8443f';
  if (pct < 30) return '#4cc38a';
  return '#2f6ee0';
}

/* 实时同步状态 + 新片段自动出现 */
function setTrafficValue(id, bytes) {
  const bytesPerUnit = id === 'play-rate' ? 1024 ** 2 : 1024 ** 3;
  setReading(id, Number.isFinite(bytes) ? bytes / bytesPerUnit : null, 2);
}
function setReading(id, value, decimals) {
  const host = byId(id), cell = host.firstElementChild;
  const isEmpty = !Number.isFinite(value);
  const text = isEmpty ? '—' : value.toFixed(decimals);
  host.classList.toggle('is-empty', isEmpty);
  if (cell.textContent === text) return;
  const [integer, fraction] = text.split('.');
  const whole = cell.firstElementChild;
  whole.textContent = integer;
  whole.classList.toggle('long-integer', integer.length > 2);
  if (integer.length > 2) whole.style.setProperty('--integer-digits', integer.length);
  if (decimals) cell.lastElementChild.textContent = fraction ? '.' + fraction : '';
}
function updateSystemStatus(sys) {
  const temp = sys?.cpu_temp, cpu = sys?.cpu_pct;
  setReading('sys-temp', temp, 1);
  byId('sys-temp').classList.toggle('hot', temp > 70);
  setReading('sys-cpu', cpu, 1);
  const validMemory = sys && sys.mem_total > 0;
  setReading('sys-mem', validMemory ? sys.mem_used / sys.mem_total * 100 : null, 0);
  byId('sys-memory').title = validMemory ? Math.round(sys.mem_used / 1048576) + ' / ' + Math.round(sys.mem_total / 1048576) + ' MB' : '';
}
let liveRefreshId = 0, appliedLiveRefreshId = 0, liveStatusTimer = null, lastUserActivityAt = Date.now(), lastLivePending = 0;
function noteUserActivity() { lastUserActivityAt = Date.now(); }
if (typeof document !== 'undefined' && document.addEventListener) {
  ['pointerdown', 'keydown', 'touchstart'].forEach(ev => document.addEventListener(ev, noteUserActivity, {passive:true}));
}
let lastLiveRecording = false;
function scheduleLiveRefresh(delayOverride) {
  clearTimeout(liveStatusTimer);
  liveStatusTimer = null;
  if (typeof document !== 'undefined' && document.hidden) return;
  const idle = (Date.now() - lastUserActivityAt) >= 60000;
  const delay = typeof delayOverride === 'number' ? delayOverride : ((idle && !lastLivePending) ? 30000 : 10000);
  liveStatusTimer = setTimeout(() => { refreshLive(); }, delay);
}
async function refreshLive() {
  if (typeof document !== 'undefined' && document.hidden) {
    clearTimeout(liveStatusTimer); liveStatusTimer = null;
    return;
  }
  const refreshId = ++liveRefreshId;
  const refreshEvents = libraryReady && !libraryLoadPending;
  let live = null;
  try { live = await (await fetch('/api/live')).json(); } catch (e) { scheduleLiveRefresh(); return; }
  if (refreshId < appliedLiveRefreshId) { scheduleLiveRefresh(); return; }
  appliedLiveRefreshId = refreshId;
  lastLivePending = Number(live && live.pending) || 0;
  const dot = document.getElementById('livedot'), txt = document.getElementById('livetxt');
  const cardReady = live.storage_ready !== false;
  const noCardBanner = document.getElementById('no-card-banner');
  if (noCardBanner) {
    noCardBanner.hidden = cardReady;
    if (!cardReady) {
      const btxt = document.getElementById('no-card-banner-text');
      const stateMsgs = {
        no_card: '未检测到外置 TF 存储卡 — 程序与机身配置运行正常，插入 TF 卡后可前往存储设置格式化启用。',
        needs_format: '检测到未初始化的外置 TF 存储卡 — 程序与机身配置运行正常，请前往存储设置格式化为 ext4 后启用。',
        mountable_ext4: '检测到已有 ext4 外置 TF 卡 — 请前往存储设置一键挂载使用（保留卡内录像）。',
        card_mounted_no_image: '外置 TF 卡已挂载但尚未创建车机虚拟 U 盘 — 请前往存储设置一键初始化。',
      };
      if (btxt) btxt.textContent = stateMsgs[live.storage_state] || stateMsgs.no_card;
    }
  }
  const livePill = document.getElementById('live');
  let isRecording = false;
  let liveTip = '';
  if (!cardReady) {
    dot.style.background = '#d99b26';
    txt.textContent = live.storage_state === 'no_card' ? t('未插入 TF 卡') : t('TF 卡待初始化');
    liveTip = txt.textContent;
  } else if (live.running) {
    const hasAgo = live.ago !== null && live.ago !== undefined;
    const agoTxt = hasAgo
      ? (live.ago >= 3600 ? Math.floor(live.ago / 3600) + ' 小时前'
        : (live.ago >= 60 ? Math.floor(live.ago / 60) + ' ' + t('分钟前') : live.ago + ' ' + t('秒前')))
      : '';
    if (live.pending > 0) {
      dot.style.background = 'var(--accent)';
      txt.textContent = `${t('归档中')} · ${live.pending}`;
      isRecording = true;
      liveTip = `正在写入 ${live.pending} 个片段`;
    } else if (hasAgo && live.ago <= 120) {
      dot.style.background = '#22c55e';
      txt.textContent = t('车机录制中');
      isRecording = true;
      liveTip = `车机正在录制 · 最近落盘 ${agoTxt}`;
    } else {
      dot.style.background = '#4cc38a';
      txt.textContent = t('录制待机');
      liveTip = agoTxt ? `监听正常 · 最近活动 ${agoTxt}` : '监听运行正常';
    }
  } else {
    dot.style.background = '#e8443f';
    txt.textContent = t('监听已停止');
    liveTip = '后台监听服务已停止，请检查设备状态';
  }
  lastLiveRecording = isRecording;
  if (livePill) {
    livePill.classList.toggle('is-rec', isRecording);
    livePill.title = liveTip;
  }
  const liveTabEl = document.getElementById('tab-live');
  if (liveTabEl) liveTabEl.classList.toggle('is-rec', isRecording);

  // 同步状态常驻；容量尚未读到时只隐藏容量摘要。
  const sw = document.getElementById('storwrap');  const dk = live.disk;
  sw.classList.toggle('status-only', !(dk && dk.disk_total > 0));
  if (dk && dk.disk_total > 0) {
    const GB = 1073741824;
    const gb = n => {
      if (!n || n < 0) return '0M';
      if (n >= GB) {
        const v = n / GB;
        return (Math.abs(v - Math.round(v)) < 0.05 && v >= 10 ? Math.round(v) : v.toFixed(1)) + 'G';
      }
      return Math.round(n / 1048576) + 'M';
    };
    const usbUsed = dk.img_used != null ? dk.img_used : dk.img_real;
    const usbNom = dk.img_nominal || 0;
    const arcUsed = dk.arc_used || 0;
    const arcTot = dk.arc_limit > 0 ? dk.arc_limit : arcUsed + (dk.arc_free || 0);
    const vu = document.getElementById('storvusb');
    const ia = document.getElementById('storarc');
    const totEl = document.getElementById('stortot');
    const usbTxt = usbNom > 0 ? gb(usbUsed) + '/' + gb(usbNom) : gb(usbUsed);
    const arcTxt = arcTot > 0 ? gb(arcUsed) + '/' + gb(arcTot) : gb(arcUsed);
    if (vu) vu.textContent = usbTxt;
    if (ia) ia.textContent = arcTxt;

    const totalCap = Math.max(1, dk.disk_total || (usbNom + arcTot));
    const totalUsed = Math.max(0, dk.disk_used != null ? dk.disk_used : (usbUsed + arcUsed));
    const totPct = Math.min(100, Math.round(totalUsed * 100 / totalCap));
    if (totEl) totEl.textContent = totPct + '%';

    let usbPct = usbUsed > 0 ? Math.max(2, (usbUsed / totalCap) * 100) : 0;
    let arcPct = arcUsed > 0 ? Math.max(2, (arcUsed / totalCap) * 100) : 0;
    if (usbPct + arcPct > 100) {
      const k = 100 / (usbPct + arcPct);
      usbPct *= k; arcPct *= k;
    }
    const ub = document.getElementById('storvusbbar');
    const ab = document.getElementById('storarcbar');
    const arcRatio = arcTot > 0 ? (arcUsed / arcTot) * 100 : totPct;
    const warn = totPct >= 85 || arcRatio >= 85;
    if (ub) ub.style.width = usbPct.toFixed(1) + '%';
    if (ab) {
      ab.style.width = arcPct.toFixed(1) + '%';
      ab.style.background = warn ? storColor(Math.max(totPct, arcRatio)) : '';
    }
    const meter = document.getElementById('stor-meter');
    if (meter) {
      meter.classList.toggle('is-warn', warn);
      meter.title = `车机 U 盘 ${usbTxt} · 盒子归档 ${arcTxt} · 总盘 ${gb(totalUsed)}/${gb(dk.disk_total)}（${totPct}%）· 点击调整存储分配`;
    }
  }
  // 实时预览或播放器全屏观看时跳过全量归档轮询，避免与视频拉流争用连接和设备磁盘 IO。
  const playerOpen = !!document.getElementById('player')?.classList.contains('open');
  if (!refreshEvents || liveMode || libraryLoadPending || playerOpen) { scheduleLiveRefresh(); return; }
  // 事件有变化时无缝重绘 (不打断播放器)
  try {
    const response = await fetch('/api/events');
    if (!response.ok) return;
    const d = await response.json();
    if (refreshId < appliedLiveRefreshId || !d || !Array.isArray(d[currentCat])) return;
    const s = sigOf(d);
    if (s !== lastSig) {
      lastSig = s; data = d;
      const tabs = document.getElementById('tabs');
      [...tabs.children].forEach((b, i) => {
        const c = Object.keys(d)[i];
        if (c) b.innerHTML = `<span class="tl">${t(CATS_NAME[c] || c)}</span><span class="tn">${d[c].length}</span>`;
      });
      document.getElementById('stat').textContent = `${t('归档')} ${Object.values(d).reduce((a, v) => a + v.length, 0)} ${t('条')}`;
      if (!document.getElementById('player').classList.contains('open')) render(currentCat);
      if (playerRecording) {
        const item = (d[playerRecording.cat] || []).find(e => e.name === playerRecording.name);
        if (item) {
          playerRecording.locked = !!item.locked;
          playerRecording.in_archive = !!item.in_archive;
          playerRecording.lock_unknown = !!item.lock_unknown;
        }
        updateRecordingActions();
      }
    }
  } catch (e) {}
  finally { scheduleLiveRefresh(); }
}

let watchId = '', trafficSample = null, systemTimer, systemRequest, _sysDeferSince = 0;
function isPlaybackStartupBusy() {
  if (typeof curClips === 'undefined' || !curClips.length || typeof wantedPlay === 'undefined' || !wantedPlay) return false;
  if (typeof overviewPosition !== 'undefined' && overviewPosition !== null) return true;
  if (typeof activeVideos !== 'function') return false;
  return activeVideos().some(v =>
    !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed &&
    (v.dataset.positioning || v.dataset.startBuffer || v.readyState < 2)
  );
}
async function refreshSystemStatus() {
  if (document.hidden || systemRequest) return;
  const nowCheck = typeof performance !== 'undefined' ? performance.now() : Date.now();
  if (isPlaybackStartupBusy()) {
    if (!_sysDeferSince) _sysDeferSince = nowCheck;
    if (nowCheck - _sysDeferSince < 2500) {
      clearTimeout(systemTimer);
      systemTimer = setTimeout(refreshSystemStatus, 600);
      return;
    }
  }
  _sysDeferSince = 0;
  const watch = watchId;
  const request = systemRequest = new AbortController();
  const timeout = setTimeout(() => request.abort(), 6000);
  try {
    const response = await fetch('/api/system-status' + (watch ? '?watch=' + watch : ''), {cache:'no-store',signal:request.signal});
    if (!response.ok) throw Error('status');
    const data = await response.json();
    if (request.signal.aborted) return;
    updateSystemStatus(data.sys);
    if (watch && watch === watchId) {
      const bytes = data.video_bytes, now = performance.now();
      const previous = trafficSample;
      setTrafficValue('play-bytes', bytes);
      setTrafficValue('play-rate', previous && bytes >= previous.bytes && now > previous.time
        ? Math.round((bytes - previous.bytes) * 1000 / (now - previous.time)) : null);
      trafficSample = {time:now, bytes};
    }
  } catch {
    if (!document.hidden) {
      updateSystemStatus(null);
      if (watch && watch === watchId) { setTrafficValue('play-rate', null); trafficSample = null; }
    }
  } finally {
    clearTimeout(timeout);
    systemRequest = null;
    if (!document.hidden) systemTimer = setTimeout(refreshSystemStatus, watch !== watchId ? 0 : 2000);
  }
}
document.addEventListener('visibilitychange', () => {
  clearTimeout(systemTimer);
  _sysDeferSince = 0;
  trafficSample = null;
  if (document.hidden) {
    if (systemRequest) systemRequest.abort();
    clearTimeout(liveStatusTimer); liveStatusTimer = null;
    if (typeof syncLiveStream === 'function') syncLiveStream();
  }
  else {
    noteUserActivity();
    refreshSystemStatus();
    refreshLive();
    if (liveMode) {
      if (followLatest && (!liveStream || liveStream.readyState === 2)) liveRestart();
      else if (typeof syncLiveStream === 'function') syncLiveStream();
      liveTick(true);
    }
    if (curClips.length && wantedPlay && !atEnd) {
      if (typeof resetVideoRenderGuard === 'function') resetVideoRenderGuard();
      if (camSel !== 'all') activeVideos().forEach(v => { if (v.paused && !v.ended && !v.dataset.positioning) tryPlay(v); });
      tick();
    }
  }
});

/* 缩略图: 服务端抽帧的静态图, 原生懒加载; 不再用 <video> 预览 (会把设备和解码器一起拖死) */
function reasonOf(ev) {
  return (ev.meta && ev.meta.reason) || 'unknown';
}
/* 事件目录名以 YYYY-MM-DD_HH-MM-SS 开头, 取前 10 位作为日期 */
/* 哨兵事件: reason 以 sentry_ 开头; camera 字段只有哨兵触发才有意义 */
function isSentryEv(md) {
  return String((md || {}).reason || '').indexOf('sentry_') === 0;
}
/* event.json 的 camera 编号 -> 片段文件后缀 (社区公认映射: 0前 3左前 4右前 5左B 6右B 7后) */
const CAM_IDX = {0:'front', 3:'left_pillar', 4:'right_pillar', 5:'left_repeater', 6:'right_repeater', 7:'back'};
/* 片段组 key (YYYY-MM-DD_HH-MM-SS) -> 墙钟毫秒; 车机片段名与 event.json timestamp 同一时基, 直接比较 */
function clipEpoch(k) {
  const m = String(k || '').match(/^(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})/);
  return m ? new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime() : 0;
}
/* 哨兵封面: 触发摄像头 + 触发那一帧; 找不到对应片段/摄像头返回 null 回落默认封面 */
function sentryThumbSrc(ev, groups) {
  const md = ev.meta || {};
  const camKey = CAM_IDX[+md.camera];
  const m = String(md.timestamp || '').match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})/);
  if (!camKey || !m) return null;
  const tg = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]).getTime();
  if (!tg) return null;
  for (const g of groups) {                       // groups 已按片段开始时间升序
    const s = clipEpoch(g.key);
    if (!s || tg < s || tg > s + 70e3) continue;  // 触发时刻落在这 1 分钟片段内
    const v = g.vids.find(x => x.cam === camKey);
    if (!v) return null;                          // 触发摄像头该分钟没录到, 回落
    return v.url.replace('/media/', '/thumb/') + '?t=' + Math.max(0, Math.round((tg - s) / 1000));
  }
  return null;
}
function dateOf(ev) {
  const m = String(ev.name || '').match(/^(\d{4})-(\d{2})-(\d{2})/);
  return m ? m[1] + '-' + m[2] + '-' + m[3] : '';
}
/* 官方App哨兵分类: 警觉 / 车门拉动 / 遭遇袭击 (reason 前缀映射, 未知 sentry_ 值归入警觉) */
function reasonTab(r) {
  if (r.indexOf('sentry_panic') === 0 || r.indexOf('sentry_aware_accel') === 0) return 'panic';
  if (r.indexOf('sentry_aware_door') === 0 || r.indexOf('sentry_aware_handle') === 0) return 'door';
  return 'aware';
}
const SENTRY_TABS = [['all', '全部'], ['aware', '哨兵警觉'], ['door', '车门拉动'], ['panic', '遭遇袭击']];
/* 筛选匹配: 哨兵分类按官方三分类的 key 匹配, 其他分类按展示标签归并匹配避免重复项 */
function reasonGroup(ev) {
  const r = reasonOf(ev);
  const lbl = reasonLabel(r);
  return (r && lbl !== r) ? lbl : '__unknown__';
}
function matchReason(cat, ev) {
  if (reasonFilter === 'all') return true;
  if (cat === 'SentryClips') return reasonTab(reasonOf(ev)) === reasonFilter;
  return reasonGroup(ev) === reasonFilter;
}
/* 日期和事件互相筛选，计数仍按另一项的筛选结果计算。 */
function filterSelect(box, label, items, value, change) {
  box.className = 'filters show';
  let select = box.firstElementChild;
  if (!select) {
    select = document.createElement('select');
    box.append(select);
  }
  select.setAttribute('aria-label', label);
  let position = 0;
  for (const [key, title, count] of items) {
    const label = title + (count == null ? '' : ' · ' + count);
    const option = select.options[position++];
    if (!option) select.add(new Option(label, key));
    else {
      if (option.value !== key) option.value = key;
      if (option.text !== label) option.text = label;
    }
  }
  while (select.options.length > position) select.remove(select.options.length - 1);
  if (select.value !== value) select.value = value;
  select.onchange = () => change(select.value);
}
function renderFilters(cat) {
  const evs = data[cat] || [];
  const rbox = document.getElementById('filters'), dbox = document.getElementById('dfilters');
  // 只有动态生成的筛选项才可能因录像变动而消失。
  if (cat !== 'SentryClips' && reasonFilter !== 'all' && !evs.some(ev => matchReason(cat, ev))) reasonFilter = 'all';
  if (dateFilter !== 'all' && !/^\d{4}-\d{2}-\d{2}$/.test(dateFilter)) dateFilter = 'all';
  const dayCounts = new Map(), reasonCounts = new Map(), allDays = new Set(), visible = [];
  let dateTotal = 0, reasonTotal = 0;
  for (const ev of evs) {
    const day = dateOf(ev);
    if (day) allDays.add(day);
    const dateMatches = dateFilter === 'all' || day === dateFilter;
    if (dateMatches) {
      const reason = cat === 'SentryClips' ? reasonTab(reasonOf(ev)) : reasonGroup(ev);
      reasonCounts.set(reason, (reasonCounts.get(reason) || 0) + 1);
      dateTotal++;
    }
    if (!matchReason(cat, ev)) continue;
    reasonTotal++;
    if (day) dayCounts.set(day, (dayCounts.get(day) || 0) + 1);
    if (dateMatches) visible.push([ev, day]);
  }
  if (cat === 'SentryClips') {
    const items = SENTRY_TABS.map(([key, label]) => [key, t(label), key === 'all' ? dateTotal : reasonCounts.get(key) || 0]);
    filterSelect(rbox, t('原因'), items, reasonFilter, setReason);
  } else if (reasonCounts.size >= 2) {
    const counts = [...reasonCounts].sort((a,b) => b[1] - a[1]);
    const items = [['all', t('全部'), dateTotal]].concat(counts.map(([key, count]) =>
      [key, key === '__unknown__' ? t('未标注原因') : key, count]));
    filterSelect(rbox, t('原因'), items, reasonFilter, setReason);
  } else { rbox.className = 'filters'; rbox.replaceChildren(); }

  if (allDays.size || dateFilter !== 'all') {
    const days = [...allDays].filter(d => dayCounts.has(d) || d === dateFilter).sort().reverse();
    if (dateFilter !== 'all' && !allDays.has(dateFilter)) days.unshift(dateFilter);
    const items = [['all', t('全部日期'), reasonTotal]].concat(
      days.map(d => [d, d.replaceAll('-', '/'), dayCounts.get(d) || 0]), [['pick', t('选择日期…'), null]]);
    filterSelect(dbox, t('日期'), items, dateFilter, value => {
      if (value === 'pick') {
        const sel = dbox.querySelector('select');
        if (sel) { sel.value = dateFilter; sel.blur(); }
        pickDate();
      } else setDate(value);
    });
  } else { dbox.className = 'filters'; dbox.replaceChildren(); }
  const resetBtn = document.querySelector('.filter-reset');
  if (resetBtn) resetBtn.hidden = (reasonFilter === 'all' && dateFilter === 'all');
  return {visible, dayCounts};
}
/* 跨端内置日历选择器: 避免 iOS Safari/Edge/微信 WebView 无法在 select onchange 中唤起原生 input[type=date] */
let dpickYear = 0, dpickMonth = 0;
function renderDatePicker() {
  const modal = document.getElementById('dpick-modal');
  const titleEl = document.getElementById('dpick-month');
  const daysEl = document.getElementById('dpick-days');
  const nextBtn = document.getElementById('dpick-next');
  if (!modal || !titleEl || !daysEl) return;
  const now = new Date();
  const todayKey = localDayKey(now);
  const todayY = now.getFullYear(), todayM = now.getMonth();
  if (!dpickYear) { dpickYear = todayY; dpickMonth = todayM; }
  if (dpickYear > todayY || (dpickYear === todayY && dpickMonth > todayM)) {
    dpickYear = todayY; dpickMonth = todayM;
  }
  if (LANG === 'zh') {
    titleEl.textContent = dpickYear + '年' + (dpickMonth + 1) + '月';
  } else {
    try {
      titleEl.textContent = new Intl.DateTimeFormat(LANG, {year:'numeric', month:'long'}).format(new Date(dpickYear, dpickMonth, 1));
    } catch (e) {
      titleEl.textContent = dpickYear + '-' + String(dpickMonth + 1).padStart(2, '0');
    }
  }
  const wkEl = document.getElementById('dpick-wk');
  if (wkEl) {
    const names = LANG === 'zh' ? ['日','一','二','三','四','五','六'] : ['Su','Mo','Tu','We','Th','Fr','Sa'];
    wkEl.replaceChildren(...names.map(w => { const s = document.createElement('span'); s.textContent = w; return s; }));
  }
  const allBtn = document.getElementById('dpick-all');
  const todayBtn = document.getElementById('dpick-today');
  const cancelBtn = document.getElementById('dpick-cancel');
  if (allBtn) allBtn.textContent = t('全部日期');
  if (todayBtn) todayBtn.textContent = t('今天');
  if (cancelBtn) cancelBtn.textContent = t('取消');
  if (nextBtn) nextBtn.disabled = (dpickYear > todayY || (dpickYear === todayY && dpickMonth >= todayM));
  const matchedCounts = new Map(), anyDays = new Set();
  for (const ev of (data[currentCat] || [])) {
    const d = dateOf(ev);
    if (!d) continue;
    anyDays.add(d);
    if (matchReason(currentCat, ev)) matchedCounts.set(d, (matchedCounts.get(d) || 0) + 1);
  }
  const firstDow = new Date(dpickYear, dpickMonth, 1).getDay();
  const daysInMonth = new Date(dpickYear, dpickMonth + 1, 0).getDate();
  const nodes = [];
  for (let i = 0; i < firstDow; i++) nodes.push(document.createElement('span'));
  const ym = dpickYear + '-' + String(dpickMonth + 1).padStart(2, '0') + '-';
  for (let day = 1; day <= daysInMonth; day++) {
    const ymd = ym + String(day).padStart(2, '0');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'dpick-day';
    btn.dataset.day = ymd;
    btn.textContent = String(day);
    if (ymd > todayKey) btn.disabled = true;
    if (ymd === todayKey) btn.classList.add('today');
    if (ymd === dateFilter) { btn.classList.add('selected'); btn.setAttribute('aria-pressed', 'true'); }
    const cnt = matchedCounts.get(ymd) || 0;
    if (cnt > 0) {
      btn.classList.add('has-rec');
      btn.title = ymd + ' · ' + cnt;
    } else if (anyDays.has(ymd)) {
      btn.classList.add('has-other');
      btn.title = ymd;
    }
    btn.onclick = () => selectPickedDate(ymd);
    nodes.push(btn);
  }
  daysEl.replaceChildren(...nodes);
}
function pickDate() {
  const modal = document.getElementById('dpick-modal');
  if (modal) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateFilter || '');
    if (m) {
      dpickYear = +m[1];
      dpickMonth = +m[2] - 1;
    } else {
      const now = new Date();
      dpickYear = now.getFullYear();
      dpickMonth = now.getMonth();
    }
    renderDatePicker();
    modal.classList.add('open');
    return;
  }
  const inp = document.getElementById('dpick');
  if (!inp) return;
  const t = new Date();
  inp.max = t.getFullYear() + '-' + String(t.getMonth() + 1).padStart(2, '0') + '-' +
    String(t.getDate()).padStart(2, '0');
  inp.value = dateFilter !== 'all' ? dateFilter : '';
  try { if (inp.showPicker) { inp.showPicker(); return; } } catch (e) {}
  inp.click();
}
function closeDatePicker() {
  const modal = document.getElementById('dpick-modal');
  if (modal) modal.classList.remove('open');
}
function stepDatePicker(delta) {
  const now = new Date();
  const todayY = now.getFullYear(), todayM = now.getMonth();
  let y = dpickYear || todayY, m = dpickMonth + delta;
  while (m < 0) { m += 12; y -= 1; }
  while (m > 11) { m -= 12; y += 1; }
  if (y > todayY || (y === todayY && m > todayM)) { y = todayY; m = todayM; }
  dpickYear = y; dpickMonth = m;
  renderDatePicker();
}
function selectPickedDate(value) {
  closeDatePicker();
  if (value === 'today') setDate(localDayKey(new Date()));
  else setDate(value);
}
function setReason(k) {
  reasonFilter = k;
  render(currentCat);
}
function setDate(k) {
  dateFilter = k;
  render(currentCat);
}
/* 缩略图失败多半是临时的 (磁盘满/片段刚同步完还没落稳), 自动重试两次再显示占位图 */
function thumbErr(img) {
  const n = +(img.dataset.r || 0);
  if (n < 2) {
    img.dataset.r = n + 1;
    setTimeout(() => { img.src = img.src.split('?')[0] + '?r=' + (n + 1); }, n ? 8000 : 2500);
    return;
  }
  img.parentNode.innerHTML = THUMB_PLACEHOLDER;
}
/* 日期分组小标题: 今天/昨天/M月D日 */
function localDayKey(date) {
  return date.getFullYear() + '-' + String(date.getMonth() + 1).padStart(2, '0') + '-' + String(date.getDate()).padStart(2, '0');
}
const dayFormatters = new Map();
function dheadLabel(d, today, yesterday) {
  const m = d.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return d;
  if (d === today) return t('今天');
  if (d === yesterday) return t('昨天');
  if (LANG === 'zh') return (+m[2]) + '月' + (+m[3]) + '日';
  try {
    if (!dayFormatters.has(LANG)) dayFormatters.set(LANG, new Intl.DateTimeFormat(LANG, {month:'short', day:'numeric'}));
    return dayFormatters.get(LANG).format(new Date(+m[1], +m[2] - 1, +m[3]));
  }
  catch (e) { return d.slice(5); }
}
let recordingRows = new Map();
function recordingRowKey(ev, cat) {
  const mm = ev.meta || {};
  return [cat, ev.name, ev.end || '', (ev.videos || []).length, ev.size || 0, ev.locked ? '1' : '0', mm.reason || '', mm.camera || '', mm.city || '', mm.street || ''].join('|');
}
function recordingCard(ev, cat) {
  const card = document.createElement('div'); card.className = 'card';
  const groups = groupVideos(ev.videos);
  const vids = camSort(groups.length ? groups[groups.length - 1].vids : []);
  let th;
  if (vids.length) {
    /* 哨兵事件: 用触发摄像头在触发那一帧当封面; 其他/回落: 前摄像头第1秒 */
    const src = sentryThumbSrc(ev, groups) ||
      (vids.find(v => v.cam === 'front') || vids[0]).url.replace('/media/', '/thumb/');
    th = `<div class="thumb"><img loading="lazy" decoding="async" src="${src}" alt="" onerror="thumbErr(this)"><span class="cnum">${vids.length} ${t('路')}</span></div>`;
  } else {
    th = `<div class="thumb">${THUMB_PLACEHOLDER}</div>`;
  }
  const mm = ev.meta || {};
  /* 标题: 触发原因·触发摄像头 (哨兵), 否则分类名 */
  let title = t(CATS_NAME[cat] || cat);
  if (mm.reason) {
    title = reasonLabel(mm.reason) || mm.reason;
    if (isSentryEv(mm) && mm.camera) {
      const ck = CAM_IDX[+mm.camera];
      if (ck) title += ' · ' + camLabel(ck);
    }
  }
  /* 列表时间优先用 event.json 的触发时刻, 与点进去后播放器标题一致
     (目录名是录制收尾时间, 常比触发晚几十秒) */
  const tmTxt = evTime(ev).replace(/^\d{4}\/\d{2}\/\d{2} /, '');
  const locationText = [mm.city, mm.street].filter(Boolean).join(' · ');
  const lockMark = ev.locked ? '<svg class="ic record-lock-tag" aria-label="已锁定"><use href="#i-lock"/></svg>' : '';
  card.innerHTML = th + '<div class="meta"><strong class="record-time">' + esc(tmTxt) + lockMark +
    '</strong><span class="record-reason">' + esc(title) + '</span></div><span class="record-size">' +
    esc(fmtSize(ev.size || 0)) + '</span><span class="record-cameras">' + vids.length + ' ' + t('路') +
    '</span><span class="record-location">' + esc(locationText || '—') +
    '</span><svg class="ic record-play" aria-hidden="true"><use href="#i-play"/></svg>';
  card.tabIndex = 0; card.setAttribute('role', 'button');
  card.onclick = () => openPlayer(ev);
  card.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openPlayer(ev); } };
  return card;
}
function render(cat) {
  if (!libraryReady) return;
  const g = document.getElementById('grid'), e = document.getElementById('empty');
  const {visible, dayCounts} = renderFilters(cat);
  document.getElementById('library-title').textContent = t(CATS_NAME[cat] || cat);
  document.getElementById('library-count').textContent = visible.length + ' ' + t('条');
  e.style.display = visible.length ? 'none' : 'block';
  if (!visible.length) {
    const emptyMap = {
      SentryClips: ['暂无哨兵录像', '车机触发哨兵后，录像将自动显示在这里'],
      SavedClips: ['暂无手动保存录像', '在车机按喇叭或点击保存图标后，录像将显示在这里'],
      RecentClips: ['暂无最近一小时录像', '车机录制中的循环画面可直接读取播放'],
      DriveClips: ['暂无行车记录', '行车录像归档后将自动显示在这里'],
    };
    if (reasonFilter !== 'all' || dateFilter !== 'all') {
      e.innerHTML = '<div class="big"><svg class="ic" aria-hidden="true" focusable="false"><use href="#i-search"/></svg></div><div>该筛选下暂无事件<br><small style="font-size:12px">换个日期或点「重置」查看本分类所有事件</small></div>';
    } else {
      const [h, sub] = emptyMap[cat] || ['暂无录像', '车机录制后将自动显示在这里'];
      e.innerHTML = `<div class="big"><svg class="ic" aria-hidden="true" focusable="false"><use href="#i-archive"/></svg></div><div>${esc(h)}<br><small style="font-size:12px">${esc(sub)}</small></div>`;
    }
    if (LANG !== 'zh') translateContent(e);
  }
  const rows = [];
  const now = new Date(), today = localDayKey(now);
  now.setDate(now.getDate() - 1);
  const yesterday = localDayKey(now);
  let prevDay = null;
  const activeKeys = new Set();
  for (const [ev, day] of visible) {
    const rowKey = recordingRowKey(ev, cat);
    activeKeys.add(rowKey);
    let row = recordingRows.get(rowKey);
    if (!row) {
      row = {card:recordingCard(ev, cat), ev};
      recordingRows.set(rowKey, row);
    } else {
      row.ev = ev;
      row.card.onclick = () => openPlayer(row.ev);
      row.card.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openPlayer(row.ev); } };
    }
    if (day && day !== prevDay) {
      if (!row.heading) {
        row.heading = document.createElement('div');
        row.heading.className = 'dhead';
        row.heading.innerHTML = '<b></b><span class="n"></span>';
      }
      const title = dheadLabel(day, today, yesterday), count = dayCounts.get(day) + ' ' + t('条');
      const heading = row.heading;
      if (heading.firstChild.textContent !== title) heading.firstChild.textContent = title;
      if (heading.lastChild.textContent !== count) heading.lastChild.textContent = count;
      rows.push(heading);
      prevDay = day;
    }
    rows.push(row.card);
  }
  const allCatKeys = (reasonFilter === 'all' && dateFilter === 'all')
    ? activeKeys
    : new Set((data[cat] || []).map(ev => recordingRowKey(ev, cat)));
  for (const k of recordingRows.keys()) {
    if (k.startsWith(cat + '|') && !allCatKeys.has(k)) recordingRows.delete(k);
  }

  const keep = new Set(rows);
  for (const node of Array.from(g.children)) if (!keep.has(node)) node.remove();
  let next = g.firstElementChild;
  for (const node of rows) {
    if (node === next) next = next.nextElementSibling;
    else g.insertBefore(node, next);
  }
}

const byId = id => document.getElementById(id);
if (window.ResizeObserver) {
  new ResizeObserver(([entry]) => {
    document.documentElement.style.setProperty('--overlay-top', entry.target.getBoundingClientRect().height + 'px');
    if (byId('player')?.classList.contains('open')) requestAnimationFrame(layoutPlayer);
  }).observe(document.querySelector('.app-header'), {box:'border-box'});
}
let camSel = 'front', baseRate = 1, wantedPlay = false, clipOffset = 0;
let sessionId = 0, renderId = 0, lastTick = 0, editingSeek = false;
let seekPointerStart = null;
let prefetch = null, triggerTime = null, triggerSource = null, libraryCat = '', listScroll = 0;
let bufferedTimelineSignature = null;
let liveMode = false, followLatest = false, atEnd = false, liveClockOffsetSec = 0;
let overviewPosition = null;
let clockVideo = null, videoTimes = new WeakMap();
let indexRequest = null, clipRequest = null;
let gapRequest = null, gapTimer = null, gapSignature = '';
const gapEvidence = new Map();
let allCameras = [];
const allGridVideos = () => [...byId('vgrid').querySelectorAll('video')];
const activeVideos = () => allGridVideos().filter(v => !v._parked);
const currentClip = () => curClips[curClipIx];
const wallLabel = value => fmtTelDate(new Date(value * 1000)).slice(-8);
const videoDuration = v => Number.isFinite(v.duration) && v.duration > 0 ? v.duration : 0;

function timelineOf(events) {
  const groups = [];
  for (const event of events) {
    for (const group of groupVideos(event.videos || [])) {
      groups.push({...group, event, start: clipEpoch(group.key) / 1000});
    }
  }
  groups.sort((a, b) => a.key.localeCompare(b.key));
  return arrangeTimeline(groups);
}

function arrangeTimeline(groups, anchor = null) {
  const anchorStart = anchor?.start;
  let previousEnd = 0, sourceEnd = 0;
  for (const group of groups) {
    group.sourceStart = group.sourceStart || group.start || sourceEnd || clipEpoch(group.event.name) / 1000;
    const measured = Math.max(0, ...group.vids.map(videoDuration));
    group.length = measured || 60;
    // The filenames can overlap even when the source files contain new frames.
    // Keep every file playable; only the progress coordinate is serialized.
    group.start = previousEnd ? previousEnd + Math.max(0, group.sourceStart - sourceEnd) : group.sourceStart;
    previousEnd = group.start + group.length;
    sourceEnd = Math.max(sourceEnd, group.sourceStart + group.length);
  }
  const found = anchor && groups.find(group => group.key === anchor.key);
  if (found) {
    const shift = anchorStart - found.start;
    groups.forEach(group => { group.start += shift; });
  }
  return groups;
}

function updateCameras() {
  const cameras = new Map();
  curClips.forEach(c => c.vids.forEach(v => cameras.set(v.cam, v)));
  allCameras = camSort([...cameras.values()]).map(v => v.cam);
}

function locateWall(target) {
  const i = curClips.findIndex(c => target < c.start + c.length);
  const ix = i === -1 ? curClips.length - 1 : i;
  const c = curClips[ix];
  const raw = Math.max(0, Math.min(target - c.start, c.length - 0.001));
  const offset = Math.round(raw * 1000) / 1000;
  return {ix, offset: Math.max(0, Math.min(offset, c.length - 0.001))};
}

function recordingTime(position) {
  const {ix, offset} = locateWall(position);
  return curClips[ix].sourceStart + offset;
}

function playbackOffset() {
  if (wantedPlay && clockVideo && !clockVideo.seeking && !clockVideo.dataset.positioning) {
    return Math.min(currentClip().length, Math.max(clipOffset, clockVideo.currentTime));
  }
  return clipOffset;
}

function resetPlaybackClock() {
  clockVideo = null;
  videoTimes = new WeakMap();
}

function hasBufferedTime(video, time, through = time) {
  time = bufferedPosition(video, time);
  for (let i = 0; i < video.buffered.length; ++i) {
    let end = video.buffered.end(i);
    if (video.buffered.start(i) <= time && time < end) {
      if (video.dataset.mse) {
        while (i + 1 < video.buffered.length && video.buffered.start(i + 1) - end <= .65) {
          i += 1;
          end = Math.max(end, video.buffered.end(i));
        }
      }
      if (through <= end + .001) return true;
    }
  }
  return false;
}

function bufferedPosition(video, time) {
  // Independently encoded previews can begin a few milliseconds after the cut,
  // and adjacent MSE ranges can leave a microsecond truncation seam (e.g. 36.999999 -> 37).
  // Snap within that encoded second, across sub-millisecond boundary drift (<= 0.002s),
  // across a sub-frame seam right after an already-buffered preceding range, or across a
  // sub-second gap (<= 0.65s) between two already-buffered ranges when playback reaches
  // the trailing edge of the preceding range; never bridge a missing 1s+ part.
  if (video.dataset.mse) for (let i = 0; i < video.buffered.length; ++i) {
    const start = video.buffered.start(i);
    if (start > time && (
        (start - time <= .045 && Math.floor(start) === Math.floor(time)) ||
        start - time <= .002 ||
        (i > 0 && start - time <= .045 && time - video.buffered.end(i - 1) <= .045) ||
        (i > 0 && time >= video.buffered.end(i - 1) - .06 && start - video.buffered.end(i - 1) <= .65))) return start;
  }
  return time;
}

function releaseVideo(v) {
  if (typeof clearPlayWatch === 'function') clearPlayWatch(v);
  if (v._bufShowTimer) { clearTimeout(v._bufShowTimer); v._bufShowTimer = null; }
  if (v._streamAbort) { v._streamAbort.abort(); v._streamAbort = null; }
  if (v._hls) {
    try { v._hls.destroy(); } catch (e) {}
    v._hls = null;
  }
  v._onStreamFail = null;
  v.pause();
  v.removeAttribute('src');
  v.load();
}

function dropPrefetch() {
  if (prefetch?.controller) prefetch.controller.abort();
  if (prefetch?.videos) prefetch.videos.forEach(releaseVideo);
  if (prefetch && prefetch.video) releaseVideo(prefetch.video);
  prefetch = null;
}

function fullscreenEl() {
  return document.fullscreenElement || document.webkitFullscreenElement || null;
}
function isImmersivePlayer() {
  return !!(fullscreenEl() || byId('player')?.classList.contains('expanded'));
}
let lastPlayerRatio = 0.75;
function normalizeVideoRatio(videoWidth, videoHeight, fallback = 0.75) {
  if (!(videoWidth > 0 && videoHeight > 0)) return fallback;
  const raw = videoHeight / videoWidth;
  // 360P 预览为 16 字节对齐的 480×352 (0.7333)，归一化微小对齐偏差到标准 4:3 (0.75) 或当前会话比例，
  // 消除切进度条/切清晰度重建 <video> 时的窗口高度抖动。
  if (Math.abs(raw - 0.75) < 0.025) return 0.75;
  if (fallback > 0 && Math.abs(raw - fallback) < 0.025) return fallback;
  return raw;
}
function layoutPlayer() {
  const grid = byId('vgrid');
  const visibleCells = [...grid.children].filter(c => !(c && c.classList && c.classList.contains && c.classList.contains('is-parked')));
  const count = visibleCells.length;
  const player = byId('player');
  const listVisible = matchMedia('(max-width:999px)').matches
    ? player.classList.contains('library-open') : !player.classList.contains('library-collapsed');
  player.querySelector('.list-toggle').setAttribute('aria-expanded', String(listVisible));
  if (!count || grid.classList.contains('loading')) return;
  const [cols, rows] = gridDims(count);
  if (count > 4 && typeof CAM_ORDER_6_PORTRAIT !== 'undefined' && typeof CAM_ORDER_6 !== 'undefined') {
    const order = cols === 2 ? CAM_ORDER_6_PORTRAIT : CAM_ORDER_6;
    for (let i = 0; i < visibleCells.length; i++) {
      const cell = visibleCells[i];
      if (!cell || !cell.style || !cell.dataset) continue;
      const idx = order.indexOf(cell.dataset.cam);
      cell.style.order = idx >= 0 ? String(idx) : '';
      const visualIdx = idx >= 0 ? idx : i;
      cell.dataset.hudRow = visualIdx < cols ? 'top' : 'other';
    }
  } else {
    const order4 = (count > 1 && typeof allCameras !== 'undefined' && Array.isArray(allCameras)) ? allCameras : null;
    for (let i = 0; i < visibleCells.length; i++) {
      const cell = visibleCells[i];
      if (!cell) continue;
      const idx = (order4 && cell.dataset) ? order4.indexOf(cell.dataset.cam) : -1;
      if (cell.style) cell.style.order = idx >= 0 ? String(idx) : '';
      const visualIdx = idx >= 0 ? idx : i;
      if (cell.dataset) cell.dataset.hudRow = visualIdx < cols ? 'top' : 'other';
    }
  }
  const immersive = isImmersivePlayer();
  const landscapePhone = matchMedia('(orientation:landscape) and (max-height:550px)').matches;
  const wrap = (typeof byId === 'function' && byId('vwrap')) || (grid.closest ? grid.closest('.vwrap') : null);
  const scroller = wrap ? wrap.parentElement : null;
  const transport = document.querySelector ? document.querySelector('.transport') : null;
  if (landscapePhone) {
    if (wrap) wrap.style.width = '';
    grid.style.width = '';
    if (transport && transport.style) transport.style.width = '';
  }
  let width = grid.clientWidth;
  if (immersive) {
    width = Math.max(wrap ? wrap.clientWidth : 0, innerWidth);
  } else if (landscapePhone) {
    width = wrap && wrap.clientWidth > 0 ? wrap.clientWidth : grid.clientWidth;
  } else if (scroller) {
    const cs = typeof getComputedStyle === 'function' ? getComputedStyle(scroller) : null;
    const padX = cs ? (parseFloat(cs.paddingLeft) || 0) + (parseFloat(cs.paddingRight) || 0) : 0;
    const innerW = Math.max(0, scroller.clientWidth - padX);
    const wrapMax = wrap && typeof getComputedStyle === 'function' ? parseFloat(getComputedStyle(wrap).maxWidth) : Infinity;
    const maxW = Number.isFinite(wrapMax) && wrapMax > 0 ? wrapMax : Infinity;
    if (innerW > 0) width = Math.min(innerW, maxW);
  }
  if (!(width > 0)) return;
  const videos = grid.querySelectorAll ? [...grid.querySelectorAll('video')].filter(v => !v._parked) : [];
  const sizedVideo = videos.find(v => v.videoWidth > 0 && v.videoHeight > 0);
  const ratio = sizedVideo
    ? (lastPlayerRatio = normalizeVideoRatio(sizedVideo.videoWidth, sizedVideo.videoHeight, lastPlayerRatio))
    : lastPlayerRatio;
  const ptopEl = document.querySelector('.player .ptop');
  const ptopRect = ptopEl && typeof ptopEl.getBoundingClientRect === 'function' ? ptopEl.getBoundingClientRect() : null;
  const scrollerRect = scroller && typeof scroller.getBoundingClientRect === 'function' ? scroller.getBoundingClientRect() : null;
  const top = (ptopRect && (ptopRect.height === undefined || ptopRect.height > 0))
    ? ptopRect.bottom
    : (scrollerRect ? scrollerRect.top : 0);
  const controls = transport ? transport.offsetHeight : 0;
  const telemetryHeight = byId('tpanel').offsetHeight;
  player.classList.toggle('has-telemetry', telemetryHeight > 0);
  const compactH = typeof matchMedia === 'function' && matchMedia('(min-width:601px) and (max-width:999px) and (max-height:760px)').matches;
  const available = innerHeight - top - controls - (compactH ? 12 : 26);
  const limit = immersive ? Math.max(160, innerHeight) :
    landscapePhone ? Math.max(100, innerHeight - top - 14) :
    Math.max(160, available);
  grid.style.gridTemplateColumns = 'repeat(' + cols + ', minmax(0,1fr))';
  const colGaps = Math.max(0, cols - 1) * 3;
  const rowGaps = Math.max(0, rows - 1) * 3;
  const maxRowByW = Math.max(1, width - colGaps) / cols * ratio;
  const maxRowByH = Math.max(1, limit - rowGaps) / rows;
  const rowHeight = Math.max(1, Math.min(maxRowByW, maxRowByH));
  grid.style.gridAutoRows = rowHeight + 'px';
  const idealWidth = Math.round(cols * (rowHeight / ratio) + colGaps);
  const finalWidth = Math.min(width, idealWidth);
  const stageWidth = immersive ? width : finalWidth;
  if (wrap && wrap.classList && typeof wrap.classList.toggle === 'function') {
    wrap.classList.toggle('stage-sm', stageWidth <= 689);
    wrap.classList.toggle('stage-xs', stageWidth <= 500);
  }
  if (immersive) {
    if (wrap) wrap.style.width = '';
    grid.style.width = finalWidth + 'px';
    if (transport && transport.style) transport.style.width = '';
  } else {
    grid.style.width = '';
    if (wrap) wrap.style.width = finalWidth + 'px';
    if (transport && transport.style) {
      transport.style.width = landscapePhone ? '' : Math.min(width, Math.max(finalWidth, 680)) + 'px';
    }
  }
}

function toggleLibrary(show) {
  const player = byId('player');
  const mobile = matchMedia('(max-width:999px)').matches;
  const open = show == null ? (mobile ? !player.classList.contains('library-open') : player.classList.contains('library-collapsed')) : show;
  player.classList.toggle('library-open', mobile && open);
  player.classList.toggle('library-collapsed', !mobile && !open);
  player.querySelector('.list-toggle').setAttribute('aria-expanded', String(open));
  requestAnimationFrame(layoutPlayer);
}

function triggerCam(ev) {
  const md = ev && ev.meta;
  return md && isSentryEv(md) ? CAM_IDX[md.camera] || '' : '';
}

function showLibrary(ev) {
  const box = byId('watch-items');
  box.replaceChildren();
  const source = data[libraryCat] || [];
  const items = source.filter(e => liveMode || (matchReason(libraryCat, e) && (dateFilter === 'all' || dateOf(e) === dateFilter)));
  byId('watch-list-title').textContent = t(CATS_NAME[libraryCat] || libraryCat);
  for (const item of items) {
    const button = document.createElement('button');
    button.classList.toggle('selected', !!ev && item.name === (ev.trip || ev.name));
    const label = document.createElement('strong'), time = document.createElement('small');
    button.dataset.event = item.name;
    const dateTime = evTime(item);
    label.textContent = dateTime.replace(/^\d{4}\/\d{2}\/\d{2} /, '');
    time.textContent = dateTime.slice(0, 10) + ' · ' + (reasonLabel((item.meta || {}).reason) || t(CATS_NAME[libraryCat])) + (item.size ? ' · ' + fmtSize(item.size) : '');
    button.append(label, time);
    button.onclick = () => {
      if (matchMedia('(max-width:999px)').matches) toggleLibrary(false);
      if (liveMode) {
        const clip = curClips.find(c => c.event.name === item.name);
        if (clip) seekWall(clip.start);
      } else openPlayer(item);
    };
    box.append(button);
  }
}

function syncLiveClockFromResponse(response) {
  const raw = response && response.headers && typeof response.headers.get === 'function'
    ? response.headers.get('X-TSF-Local-Now') : '';
  if (!raw || typeof clipEpoch !== 'function') return;
  const srvMs = clipEpoch(raw);
  if (srvMs > 0) liveClockOffsetSec = (srvMs - Date.now()) / 1000;
}

async function fetchTimeline(category, name, signal) {
  const query = new URLSearchParams({cat: category, event: name || '', gaps: '0'});
  const wantHevc = typeof supportsHevcMse === 'function' && supportsHevcMse();
  if (wantHevc) query.set('hevc', '1');
  const response = await fetch('/api/timeline?' + query, {signal, cache: 'no-store'});
  if (!response.ok) throw Error('timeline');
  if (typeof syncLiveClockFromResponse === 'function') syncLiveClockFromResponse(response);
  const events = await response.json();
  if (Array.isArray(events) && events.length && events[0] && events[0].preview_spec &&
      typeof _partsSpecCache !== 'undefined') {
    const sp = events[0].preview_spec;
    const mimes = sp.mimes || {};
    _partsSpecCache = {
      quality: '',
      hevc: wantHevc,
      seconds: Number(sp.seconds) || 1,
      codec: sp.codec || '',
      mimes,
      mime: (typeof curQ === 'string' && mimes[curQ]) || '',
      at: typeof performance !== 'undefined' ? performance.now() : Date.now(),
    };
  }
  return timelineOf(events);
}

function cancelGapEvidenceTimer() {
  if (gapTimer) { clearTimeout(gapTimer); gapTimer = null; }
}

function scheduleGapEvidence(minDelay = 1200, maxWait = 4500) {
  cancelGapEvidenceTimer();
  const files = curClips.flatMap(group => group.vids);
  for (const file of files) file.gap_before = gapEvidence.get(file.url + '|' + file.revision) || file.gap_before;
  if (!editingSeek && typeof drawTimeline === 'function') drawTimeline();
  const signature = files.map(file => file.url + '|' + file.revision).join();
  if (!files.length || signature === gapSignature) return;
  const ticket = sessionId;
  const origOverview = curQ === 'orig' && camSel === 'all';
  const effMin = origOverview ? Math.max(minDelay, 2500) : minDelay;
  const effMax = origOverview ? Math.max(maxWait, 8000) : maxWait;
  const started = typeof performance !== 'undefined' ? performance.now() : Date.now();
  const check = () => {
    gapTimer = null;
    if (ticket !== sessionId || !curClips.length || !cur) return;
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
    const elapsed = now - started;
    const vids = typeof activeVideos === 'function'
      ? activeVideos().filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed)
      : [];
    const startupDone = !vids.length || vids.every(v => {
      if (v.dataset.positioning || v.seeking || v.readyState < 2) return false;
      if (!origOverview || v.dataset.mse) return true;
      if (v.readyState >= 3) return true;
      const lead = typeof nativeBufferedLead === 'function' ? nativeBufferedLead(v) : 0;
      const atEndBuf = typeof nativeBufferedToEnd === 'function' && nativeBufferedToEnd(v);
      return atEndBuf || lead >= 2.0;
    });
    if ((startupDone && elapsed >= effMin) || elapsed >= effMax) {
      loadGapEvidence();
    } else {
      gapTimer = setTimeout(check, 400);
    }
  };
  gapTimer = setTimeout(check, effMin);
}

async function loadGapEvidence(attempt = 0) {
  const files = curClips.flatMap(group => group.vids);
  const signature = files.map(file => file.url + '|' + file.revision).join();
  for (const file of files) file.gap_before = gapEvidence.get(file.url + '|' + file.revision) || file.gap_before;
  if (!editingSeek) drawTimeline();
  if (!files.length || signature === gapSignature) return;
  gapSignature = signature;
  if (gapRequest) gapRequest.abort();
  const request = gapRequest = new AbortController(), ticket = sessionId;
  const query = new URLSearchParams({cat:libraryCat, event:cur.event || cur.name, gaps:'only'});
  try {
    const response = await fetch('/api/timeline?' + query, {signal:request.signal, cache:'no-store'});
    if (ticket !== sessionId || request.signal.aborted) return;
    if (!response.ok || response.status === 202) {
      const maxAttempts = response.status === 202 ? 6 : 2;
      const retryDelay = response.status === 202 ? 2500 : 1500;
      if (attempt < maxAttempts) setTimeout(() => {
        if (!request.signal.aborted && ticket === sessionId && gapRequest === request) {
          gapSignature = ''; loadGapEvidence(attempt + 1);
        }
      }, retryDelay);
      return;
    }
    const payload = await response.json();
    if (ticket !== sessionId || request.signal.aborted) return;
    if (payload && !Array.isArray(payload) && payload.gaps && typeof payload.gaps === 'object') {
      for (const [k, v] of Object.entries(payload.gaps)) {
        if (v) gapEvidence.set(k, v);
      }
    } else if (Array.isArray(payload)) {
      for (const event of payload) for (const file of (event.videos || [])) {
        if (file.gap_before) gapEvidence.set(file.url + '|' + file.revision, file.gap_before);
      }
    }
    for (const file of curClips.flatMap(group => group.vids)) {
      file.gap_before = gapEvidence.get(file.url + '|' + file.revision);
    }
    if (!editingSeek) drawTimeline();
  } catch (error) { if (!request.signal.aborted) gapSignature = ''; }
}

let playerRecording = null, recordingBusy = false;
function updateRecordingActions() {
  const record = playerRecording;
  const available = record && !liveMode && ['SentryClips','SavedClips','DriveClips','RecentClips'].includes(record.cat);
  const imageOnly = available && record.in_archive === false;
  const commonReason = record?.lock_unknown ? '无法读取录像锁定状态' : !available ? '实时预览暂不支持锁定和删除' : '';
  const lockReason = commonReason;
  const deleteReason = commonReason || (imageOnly ? '该录像为只读 U 盘直读，无法直接删除' : (record?.locked ? '请先解锁后再删除' : ''));
  const lock = byId('record-lock'), remove = byId('record-delete');
  const hardDisabled = recordingBusy || (!record && !liveMode);
  lock.disabled = hardDisabled;
  remove.disabled = hardDisabled;
  lock.setAttribute('aria-disabled', String(!!lockReason || hardDisabled));
  remove.setAttribute('aria-disabled', String(!!deleteReason || hardDisabled));
  lock.dataset.reason = lockReason;
  remove.dataset.reason = deleteReason;
  lock.setAttribute('aria-pressed', String(!!record?.locked));
  lock.setAttribute('aria-label', t(record?.locked ? '解锁' : '锁定'));
  remove.setAttribute('aria-label', t('删除'));
  const lockLbl = lock.querySelector && lock.querySelector('.act-lbl');
  if (lockLbl) lockLbl.textContent = t(record?.locked ? '解锁' : '锁定');
  const removeLbl = remove.querySelector && remove.querySelector('.act-lbl');
  if (removeLbl) removeLbl.textContent = t('删除');
  lock.querySelector('use').setAttribute('href', record?.locked ? '#i-lock' : '#i-unlock');
  lock.title = lockReason || (record?.locked ? '取消锁定（保留在归档区，可手动删除或等待循环覆盖）' : (imageOnly ? '复制到归档区并锁定' : '锁定后不参与自动循环覆盖'));
  remove.title = deleteReason || '删除归档区中的录像';
}
async function manageRecording(action) {
  const record = playerRecording, ticket = sessionId;
  const btn = byId(action === 'delete' ? 'record-delete' : 'record-lock');
  if (recordingBusy || btn.disabled) return;
  const reason = btn.dataset.reason;
  if (reason) { toast(reason, 'info'); return; }
  if (!record) return;
  if (action === 'delete') {
    const ok = await uiConfirm({
      title: t('删除录像'),
      message: '确定删除这条' + t(CATS_NAME[record.cat]) + '的全部片段和所有视角吗？\n' + record.label + '\n仅删除归档区中的录像，删除后不可恢复。',
      okText: t('删除录像'),
      danger: true
    });
    if (!ok) return;
  }
  recordingBusy = true;
  updateRecordingActions();
  try {
    const response = await fetch('/api/recording', {method:'POST', headers:{'Content-Type':'application/json','X-TSF-Recording':'1'},
      body:JSON.stringify({cat:record.cat, event:record.name, clips:record.clips, action, locked:!record.locked})});
    const result = await response.json();
    if (result.ok && action === 'lock') {
      record.locked = result.locked;
      if (result.in_archive) record.in_archive = true;
      const listItem = (data[record.cat] || []).find(e => e.name === record.name);
      if (listItem) {
        listItem.locked = result.locked;
        if (result.in_archive) listItem.in_archive = true;
      }
      if (result.in_archive && ticket === sessionId && curClips.length) {
        curClips.forEach(g => {
          if (record.cat !== 'RecentClips' || g.event?.name === record.name) {
            if (g.event) { g.event.locked = result.locked; g.event.in_archive = true; }
            (g.vids || []).forEach(v => { v.source = 'archive'; });
          }
        });
        renderSourceBadge();
        renderInfo();
      } else if (ticket === sessionId && curClips.length) {
        curClips.forEach(g => {
          if (record.cat !== 'RecentClips' || g.event?.name === record.name) {
            if (g.event) g.event.locked = result.locked;
          }
        });
      }
    }
    // The request owns the captured recording, even if another recording has since opened.
    if (action === 'delete' && result.done > 0 && ticket === sessionId) closePlayer();
    await refreshLive();
    const fallbackOk = action === 'delete' ? '已删除' : (record.locked ? '已锁定' : '已解锁');
    toast(result.msg || (result.ok ? fallbackOk : '操作失败'), result.ok ? 'success' : 'error');
  } catch (error) { toast('操作结果未确认，请刷新后查看', 'error'); }
  finally { recordingBusy = false; updateRecordingActions(); }
}

/* === 20-player-engines.js === */

async function openPlayer(ev, live = false, camera = '', clipName = '') {
  const firstOpen = !byId('player').classList.contains('open');
  if (firstOpen) listScroll = window.scrollY;
  closePlayback();
  watchId = newClientId();
  trafficSample = {time:performance.now(), bytes:0};
  setTrafficValue('play-rate', null); setTrafficValue('play-bytes', 0);
  const ticket = sessionId;
  liveMode = live;
  followLatest = live;
  libraryCat = live ? 'RecentClips' : currentCat;
  byId('tpanel').classList.toggle('show', libraryCat !== 'SentryClips');
  resetHud();
  const inArchive = ev ? (typeof ev.in_archive === 'boolean' ? ev.in_archive : (ev.videos || []).some(v => v.source !== 'image')) : false;
  playerRecording = ev ? {cat:libraryCat, name:ev.name, clips:ev.clips || [ev.name], locked:!!ev.locked, lock_unknown:!!ev.lock_unknown, in_archive:inArchive, label:evTime(ev)} : null;
  updateRecordingActions();
  curQ = localStorage.getItem(live ? 'tsfliveq' : 'tsfq3') || (live && localStorage.getItem('tsfq3')) || defaultQuality;
  if (!Q_LIST.some(([q]) => q === curQ)) curQ = defaultQuality;
  renderQSel();
  byId('player').classList.add('open');
  byId('player').classList.toggle('live-mode', live);
  document.body.classList.add('watching');
  syncOverlayScroll();
  byId('livep').hidden = true;
  byId('player').classList.remove('has-live-bar');
  byId('src-badge').hidden = true;
  byId('ptitle').textContent = live ? t('实时预览') : evTime(ev);
  byId('vgrid').textContent = '正在加载录像…';
  byId('vgrid').classList.add('loading');
  byId('trigger-marker').hidden = true;
  byId('seek').disabled = true;
  wantedPlay = true;
  byId('ppbtn').disabled = false;
  updateControls();
  showLibrary(ev);
  indexRequest = new AbortController();
  try {
    const groups = await fetchTimeline(libraryCat, clipName || (ev && ev.name), indexRequest.signal);
    if (ticket !== sessionId) return false;
    curClips = groups;
    if (playerRecording && playerRecording.in_archive === false && curClips.some(g => (playerRecording.cat !== 'RecentClips' || g.event?.name === playerRecording.name) && (g.vids || []).some(v => v.source === 'archive'))) {
      playerRecording.in_archive = true;
      updateRecordingActions();
    }
    if (live) liveRestart();
    if (!curClips.length) {
      byId('vgrid').textContent = live ? '等待新录像' : '暂无录像';
      if (!live) { wantedPlay = false; byId('ppbtn').disabled = true; }
      updateControls();
      return false;
    }
    updateCameras();
    if (typeof window.diagMark === 'function') {
      window.diagMark('player_open', 'cat=' + libraryCat + ' clips=' + curClips.length +
        ' cam_n=' + allCameras.length + ' cams=' + allCameras.join(',') +
        ' q=' + curQ + ' live=' + (live ? 1 : 0));
    }
    if (live) {
      startLivePreview();
    } else {
      const initial = curClips.find(c => c.event.name === (clipName || ev.name)) || curClips[0];
      const stamp = (ev.meta || {}).timestamp;
      const seconds = stamp && clipEpoch(String(stamp).replace('T', '_').slice(0, 19).replace(/:(\d\d)/g, '-$1')) / 1000;
      const matches = seconds ? curClips.filter(c => seconds >= c.sourceStart && seconds < c.sourceStart + c.length) : [];
      triggerSource = matches.length === 1 ? {key:matches[0].key, offset:seconds-matches[0].sourceStart} : null;
      triggerTime = matches.length === 1 ? matches[0].start + seconds - matches[0].sourceStart : null;
      const target = locateWall(triggerTime === null ? initial.start : triggerTime - 5);
      const preferred = camera || triggerCam(ev);
      camSel = preferred === '__all' || preferred === 'all' ? 'all'
        : allCameras.includes(preferred) ? preferred : (curClips[target.ix].vids.find(v => v.cam === 'front') || curClips[target.ix].vids[0]).cam;
      showClip(target.ix, target.offset);
    }
    if (typeof scheduleGapEvidence === 'function') scheduleGapEvidence(1200, 4500);
    else loadGapEvidence();
    syncTimer = setInterval(tick, 100);
    return true;
  } catch (error) {
    if (ticket === sessionId) {
      wantedPlay = false;
      byId('ppbtn').disabled = true;
      updateControls();
      byId('vgrid').textContent = '录像加载失败';
      const retry = document.createElement('button');
      retry.textContent = '重试'; retry.onclick = () => openPlayer(ev, live, camera);
      byId('vgrid').append(retry);
    }
    return false;
  }
}

let cameraBarSignature = '';
function cameraBar() {
  const pill = typeof byId === 'function' ? byId('cam-all-pill') : null;
  const sxhAll = typeof byId === 'function' ? byId('sxh-all-btn') : null;
  const sxhCam = typeof byId === 'function' ? byId('sxh-cam') : null;
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  const mask = typeof byId === 'function' ? byId('startmask') : null;
  const park = typeof byId === 'function' ? byId('parkmask') : null;
  const loading = !!(grid && grid.classList && grid.classList.contains('loading'));
  const maskShown = !!((mask && mask.classList && mask.classList.contains('show')) ||
    (park && park.classList && park.classList.contains('show')));
  const show = !loading && !maskShown && allCameras.length > 1 && camSel !== 'all';
  const n = allCameras.length;
  const allTxt = (typeof LANG === 'undefined' || LANG === 'zh') ? (n + '路全览') : (n + ' ' + t('全览'));
  if (pill) {
    pill.hidden = !show;
    if (show) {
      const txt = typeof byId === 'function' ? byId('cam-all-txt') : null;
      if (txt) txt.textContent = allTxt;
    }
  }
  if (sxhAll) {
    sxhAll.hidden = !show;
    if (show) {
      const stxt = typeof byId === 'function' ? byId('sxh-all-txt') : null;
      if (stxt) stxt.textContent = allTxt;
    }
  }
  if (sxhCam) {
    sxhCam.textContent = camSel === 'all' ? (n > 1 ? allTxt : t('全览')) : (typeof camLabel === 'function' ? camLabel(camSel) : String(camSel || '—'));
  }
  const bar = typeof byId === 'function' ? byId('cambar') : null;
  if (!bar) return;
  const cams = [...allCameras, 'all'];
  const sig = LANG + '|' + cams.join(',');
  bar.classList.toggle('show', allCameras.length > 1);
  if (sig !== cameraBarSignature || bar.children.length !== cams.length) {
    cameraBarSignature = sig;
    bar.replaceChildren();
    for (const cam of cams) {
      const button = document.createElement('button');
      button.dataset.cam = cam;
      button.textContent = cam === 'all' ? t('全览') : camLabel(cam);
      button.onclick = () => setCam(cam);
      bar.append(button);
    }
  }
  for (const button of bar.children) {
    const on = button.dataset.cam === camSel;
    button.classList.toggle('on', on);
    button.setAttribute('aria-pressed', String(on));
  }
}

function setCam(cam) {
  if (!curClips.length || cam === camSel || (cam !== 'all' && !allCameras.includes(cam))) return;
  const position = playbackOffset();
  camSel = cam;
  showClip(curClipIx, position, false, false, true);
}

const hlsPreview = document.createElement('video').canPlayType('application/vnd.apple.mpegurl');
const PREVIEW_START_SECONDS = 0.55;
const PREVIEW_360_START_SECONDS = 0.55;
const PREVIEW_480_START_SECONDS = 0.55;
const PREVIEW_HD_START_SECONDS = 0.55;
const PREVIEW_HD_RECOVERY_SECONDS = 0.55;
const PREVIEW_READ_AHEAD_SECONDS = 35;
const PREVIEW_HD_READ_AHEAD_SECONDS = 24;
let seekGen = 1;
let _partsSpecCache = null;
let _partsSpecInflight = null;
function snapPreviewOffset(offset, maxLen) {
  if (!Number.isFinite(offset) || offset <= 0) return 0;
  const cap = Number.isFinite(maxLen) && maxLen > 0 ? maxLen : Infinity;
  if (offset >= cap - 1.2) return offset;
  const base = Math.floor(offset);
  const frac = offset - base;
  if (frac >= 0.65 && base + 1 < cap - 0.8) return base + 1;
  if (frac >= 0.38) return base;
  return offset;
}
function previewMime(quality, codec, mimeOverride) {
  if (mimeOverride) return mimeOverride;
  if (codec === 'h265' || codec === 'hevc') return 'video/mp4; codecs="hvc1.1.6.L120.B0"';
  return quality === '720p' ? 'video/mp4; codecs="avc1.42C01F"' : 'video/mp4; codecs="avc1.42C01E"';
}
function supportsHevcMse() {
  const Ctor = (typeof window !== 'undefined' && (window.MediaSource || window.ManagedMediaSource)) ||
    (typeof MediaSource !== 'undefined' ? MediaSource : (typeof ManagedMediaSource !== 'undefined' ? ManagedMediaSource : null));
  return !!(Ctor && typeof Ctor.isTypeSupported === 'function' && Ctor.isTypeSupported('video/mp4; codecs="hvc1.1.6.L120.B0"'));
}
function supportsPreviewMse(quality, codec, mimeOverride) {
  const Ctor = (typeof window !== 'undefined' && (window.MediaSource || window.ManagedMediaSource)) ||
    (typeof MediaSource !== 'undefined' ? MediaSource : (typeof ManagedMediaSource !== 'undefined' ? ManagedMediaSource : null));
  return !!(Ctor && typeof Ctor.isTypeSupported === 'function' && Ctor.isTypeSupported(previewMime(quality, codec, mimeOverride)));
}
function usesHlsJs(quality, codec, mimeOverride) {
  const HlsCtor = typeof window !== 'undefined' ? window.Hls : (typeof Hls !== 'undefined' ? Hls : null);
  return !!(HlsCtor && typeof HlsCtor.isSupported === 'function' && HlsCtor.isSupported() &&
    supportsPreviewMse(quality, codec, mimeOverride));
}
function usesPreviewParts(file) {
  return curQ !== 'orig' && videoDuration(file) &&
    (hlsPreview || supportsPreviewMse(curQ));
}

function hasPreviewLead(video, at = video.currentTime) {
  const end = Math.min(videoDuration(video) || Infinity, currentClip().length);
  // At the end of a clip, buffer only as far as playback can actually reach.
  const lead = Number(video.dataset.previewLead) || PREVIEW_START_SECONDS;
  const through = Math.max(at, Math.min(at + lead * baseRate, end - 0.08));
  return hasBufferedTime(video, at, through);
}

function previewLeadForQuality(q = curQ) {
  if (q === 'orig') return (typeof camSel !== 'undefined' && camSel === 'all') ? 1.8 : PREVIEW_START_SECONDS;
  if (q === '720p') return PREVIEW_HD_START_SECONDS;
  if (q === '360p') return PREVIEW_360_START_SECONDS;
  if (q === '480p') return PREVIEW_480_START_SECONDS;
  return PREVIEW_START_SECONDS;
}

function previewReadyToPlay(video) {
  return video.readyState >= 2 && !video.seeking && !video.dataset.positioning && hasPreviewLead(video);
}

async function readySource(file, quality, signal, openParts) {
  if (quality === 'orig') return file.url + '?watch=' + watchId;
  const gPart = (typeof seekGen === 'number' && seekGen > 0) ? '&g=' + seekGen : '';
  const wantHevc = !!(openParts && typeof supportsHevcMse === 'function' && supportsHevcMse());
  // DriveClips/RecentClips never pre-encode whole-file variants; SentryClips/SavedClips only
  // prewarm 480p whole-file variants in prewarm_loop(), and /api/timeline?gaps=0 tags each
  // clip's prewarm status + preview_spec so readySource can skip all 4x /api/playback-source RTTs.
  const hasPrewarmHint = Array.isArray(file && file.prewarm);
  const cachedMime = (typeof _partsSpecCache !== 'undefined' && _partsSpecCache &&
      _partsSpecCache.hevc === wantHevc && performance.now() - _partsSpecCache.at < 180000)
    ? (_partsSpecCache.quality === quality ? _partsSpecCache.mime
      : (_partsSpecCache.mimes && _partsSpecCache.mimes[quality]) || '')
    : '';
  if (hasPrewarmHint && cachedMime && file.prewarm.includes(quality)) {
    if (signal.aborted) return null;
    return file.url + '?q=' + quality + '&exact=1&watch=' + watchId + gPart;
  }
  const canSkipSourceProbe = /^\/media\/(DriveClips|RecentClips)\//.test(file.url || '') ||
    (quality !== '480p' && /^\/media\/(SentryClips|SavedClips)\//.test(file.url || '')) ||
    hasPrewarmHint;
  if (openParts && cachedMime && canSkipSourceProbe) {
    if (signal.aborted) return null;
    return openParts(_partsSpecCache.seconds, quality, _partsSpecCache.codec, cachedMime);
  }
  // Deduplicate concurrent cold-start /api/playback-source probes across all 4 cameras so
  // only 1 HTTP request is sent instead of 4 competing for Chrome's 6-connection pool.
  if (openParts && canSkipSourceProbe && typeof _partsSpecInflight !== 'undefined' &&
      _partsSpecInflight && _partsSpecInflight.quality === quality && _partsSpecInflight.hevc === wantHevc) {
    try {
      const shared = await new Promise((resolve, reject) => {
        if (signal.aborted) { reject(Error('aborted')); return; }
        const onAbort = () => reject(Error('aborted'));
        signal.addEventListener('abort', onAbort, {once: true});
        _partsSpecInflight.promise.then(
          val => { signal.removeEventListener('abort', onAbort); resolve(val); },
          err => { signal.removeEventListener('abort', onAbort); reject(err); }
        );
      });
      if (signal.aborted) return null;
      if (shared && shared.state === 'parts') {
        return openParts(shared.seconds, quality, shared.codec, shared.mime);
      }
    } catch (e) {
      if (signal.aborted) return null;
    }
  }
  const params = new URLSearchParams({file: file.url, q: quality});
  if (openParts) {
    params.set('parts', '1');
    if (wantHevc) params.set('hevc', '1');
  }
  let resolveShared = null, rejectShared = null, ownShared = null;
  if (openParts && canSkipSourceProbe && typeof _partsSpecInflight !== 'undefined' && !_partsSpecInflight) {
    const p = new Promise((res, rej) => { resolveShared = res; rejectShared = rej; });
    p.catch(() => {});
    ownShared = {quality, hevc: wantHevc, promise: p};
    _partsSpecInflight = ownShared;
  }
  const deadline = performance.now() + 30000;
  let info;
  try {
    while (!signal.aborted) {
      const remaining = deadline - performance.now();
      if (remaining <= 0) throw Error('source timeout');
      const request = new AbortController();
      const abort = () => request.abort();
      signal.addEventListener('abort', abort, {once:true});
      const timeout = setTimeout(abort, remaining);
      try {
        const response = await fetch('/api/playback-source?' + params, {signal:request.signal, cache:'no-store'});
        if (response.status !== 503) {
          if (!response.ok) throw Error('source');
          info = await response.json();
          break;
        }
      } catch (e) {
        if (!(e instanceof TypeError) || request.signal.aborted || signal.aborted) throw e;
      } finally {
        clearTimeout(timeout);
        signal.removeEventListener('abort', abort);
      }
      await new Promise(resolve => setTimeout(resolve, Math.min(500, Math.max(0, deadline - performance.now()))));
    }
  } catch (e) {
    if (ownShared) {
      if (_partsSpecInflight === ownShared) _partsSpecInflight = null;
      rejectShared(e);
    }
    throw e;
  }
  if (ownShared) {
    if (_partsSpecInflight === ownShared) _partsSpecInflight = null;
    resolveShared(signal.aborted ? null : info);
  }
  if (signal.aborted) return null;
  const {state, seconds, codec, mime} = info;
  if (state === 'parts' && openParts && !signal.aborted) {
    if (typeof _partsSpecCache !== 'undefined') {
      const prevMimes = (_partsSpecCache && _partsSpecCache.mimes) ? _partsSpecCache.mimes : {};
      _partsSpecCache = {
        quality, hevc: wantHevc, seconds, codec, mime, at: performance.now(),
        mimes: mime ? Object.assign({}, prevMimes, {[quality]: mime}) : prevMimes,
      };
    }
    return openParts(seconds, quality, codec, mime);
  }
  if (state === 'pending' || state === 'cooling') return null;
  if (state !== 'ready') throw Error('quality');
  return file.url + '?q=' + quality + '&exact=1&watch=' + watchId + gPart;
}

function hlsBufferedLead(v) {
  if (!v || !v.buffered || !v.buffered.length) return 0;
  const cur = v.dataset?.positioning
    ? (Number(v.dataset.seekTarget) || 0)
    : (v.seeking ? (Number(v.dataset.seekTarget) || v.currentTime) : v.currentTime);
  const at = typeof bufferedPosition === 'function' ? bufferedPosition(v, cur) : cur;
  for (let i = 0; i < v.buffered.length; i++) {
    const s = v.buffered.start(i), e = v.buffered.end(i);
    if (s <= at + 0.05 && at <= e) return Math.max(0, e - at);
  }
  return 0;
}

function setHlsLoading(v, shouldLoad, startPos, soft = false) {
  if (!v || !v._hls) return;
  if (shouldLoad) {
    if (v._hlsPausedLoad) {
      const wasSoft = !!v._hlsSoftPaused;
      v._hlsPausedLoad = false;
      v._hlsSoftPaused = false;
      if (wasSoft && typeof v._hls.resumeBuffering === 'function') {
        try { v._hls.resumeBuffering(); } catch (e) {}
      } else {
        const pos = startPos !== undefined ? startPos
          : (Number.isFinite(v.currentTime) && v.currentTime >= 0 ? v.currentTime : -1);
        try { v._hls.startLoad(pos, true); } catch (e) {}
      }
    }
  } else if (soft && typeof v._hls.pauseBuffering === 'function') {
    // Graceful fairness throttle during active playback: let the in-flight segment finish cleanly
    // (0 aborted HTTP transfers, 0 wasted Wi-Fi bytes, 0 transmuxer reset, 0 m3u8 refetch on resume).
    if (!v._hlsPausedLoad) {
      v._hlsPausedLoad = true;
      v._hlsSoftPaused = true;
      try { v._hls.pauseBuffering(); } catch (e) {}
    }
  } else if (!v._hlsPausedLoad || v._hlsSoftPaused) {
    // Hard stop (user pause, seek drag, parked off-grid cell): abort in-flight request immediately.
    v._hlsPausedLoad = true;
    v._hlsSoftPaused = false;
    try { v._hls.stopLoad(); } catch (e) {}
  }
}

function pauseHlsLoads() {
  if (typeof activeVideos !== 'function') return;
  for (const v of activeVideos()) {
    if (v._hls) setHlsLoading(v, false);
  }
}

function syncHlsFairness(videos) {
  const list = videos || (typeof activeVideos === 'function' ? activeVideos() : []);
  const hlsVids = list.filter(v => v && v._hls && !v.ended && !v.error && !v.dataset?.loadFailed && !v.dataset?.outside);
  if (!hlsVids.length) return;
  if (typeof editingSeek !== 'undefined' && editingSeek) {
    for (const v of hlsVids) setHlsLoading(v, false);
    return;
  }
  if (typeof wantedPlay !== 'undefined' && !wantedPlay) {
    for (const v of hlsVids) {
      const donePaused = v.readyState >= 2 && !v.seeking && !v.dataset?.positioning &&
        (typeof hasPreviewLead !== 'function' || hasPreviewLead(v));
      if (donePaused) setHlsLoading(v, false);
    }
    return;
  }
  const rate = Math.max(1, typeof baseRate === 'number' ? baseRate : 1);
  if (typeof camSel === 'undefined' || camSel !== 'all' || hlsVids.length <= 1) {
    for (const v of hlsVids) setHlsLoading(v, true);
    return;
  }
  const inHold = typeof overviewPosition !== 'undefined' && overviewPosition !== null;
  let minPeerLead = Infinity;
  const leads = new Map();
  const atClipEnd = v => {
    if (!v.buffered || !v.buffered.length || !Number.isFinite(v.duration) || v.duration <= 0) return false;
    return v.buffered.end(v.buffered.length - 1) >= v.duration - 0.15;
  };
  for (const v of hlsVids) {
    const l = hlsBufferedLead(v);
    leads.set(v, l);
    if (!atClipEnd(v) && l < minPeerLead) minPeerLead = l;
  }
  if (!Number.isFinite(minPeerLead)) {
    for (const v of hlsVids) setHlsLoading(v, true);
    return;
  }
  for (const v of hlsVids) {
    const lead = leads.get(v) || 0;
    const isOrig = !!(v.dataset && v.dataset.origHls);
    // Only soft-throttle a camera that is genuinely well ahead of the lagging peer.
    // Never abort in-flight loads or self-throttle all cameras when everyone is still building initial buffer.
    const holdMinLead = isOrig ? 4.0 : 2.5;
    const holdGap = isOrig ? 2.0 : 1.5;
    const holdPeerLow = isOrig ? 1.5 : 1.2;
    const runGap = (isOrig ? 5 : 6) * rate;
    const runMinLead = 6 * rate;
    if (inHold && lead >= holdMinLead && lead - minPeerLead >= holdGap && minPeerLead < holdPeerLow) {
      setHlsLoading(v, false, undefined, true);
    } else if (lead - minPeerLead >= runGap && lead >= runMinLead) {
      setHlsLoading(v, false, undefined, true);
    } else if (v._hlsPausedLoad && (lead - minPeerLead <= 2.5 * rate || lead < 4 * rate || (!inHold && minPeerLead >= 1.5))) {
      setHlsLoading(v, true);
    }
  }
}

function previewStream(video, file, seconds, quality, signal, failed, codec, mimeOverride) {
  video.dataset.parts = '1';
  const params = new URLSearchParams({file:file.url, q:quality});
  if (codec) params.set('codec', codec);
  const targetVal = Number(video.dataset.seekTarget);
  const baseOffset = typeof clipOffset !== 'undefined' ? (clipOffset || 0) : 0;
  const startPos = Number.isFinite(targetVal) && targetVal >= 0 ? targetVal : baseOffset;
  const mime = previewMime(quality, codec, mimeOverride);
  if (typeof usesHlsJs === 'function' && usesHlsJs(quality, codec, mimeOverride)) {
    const HlsCtor = typeof window !== 'undefined' ? window.Hls : Hls;
    video.dataset.hls = '1';
    video.dataset.mse = '1';
    video.dataset.startBuffer = '1';
    video.dataset.previewLead = String(typeof previewLeadForQuality === 'function'
      ? previewLeadForQuality(quality)
      : (quality === '720p' ? PREVIEW_HD_START_SECONDS : PREVIEW_START_SECONDS));
    const sdReadAhead = typeof PREVIEW_READ_AHEAD_SECONDS === 'number' ? PREVIEW_READ_AHEAD_SECONDS : 35;
    const readAhead = quality === '720p' ? PREVIEW_HD_READ_AHEAD_SECONDS : sdReadAhead;
    const isOverview = typeof camSel !== 'undefined' && camSel === 'all';
    const hlsMaxBuf = isOverview ? (quality === '720p' ? 12 : 16) : readAhead;
    const hlsMaxMaxBuf = isOverview ? 24 : 45;
    const hlsMaxSize = isOverview ? 12 * 1000 * 1000 : 30 * 1000 * 1000;
    let curHls = null, stopped = false, swFallback = false, netRecover = 0, mediaRecover = 0;
    const stop = () => {
      if (stopped) return;
      stopped = true;
      const active = curHls;
      curHls = null;
      video._hlsPausedLoad = false;
      video._hlsSoftPaused = false;
      if (active && video._hls === active) video._hls = null;
      if (active) { try { active.destroy(); } catch (e) {} }
    };
    signal.addEventListener('abort', stop, {once: true});
    const attachHls = (forcedMode, resumeAt) => {
      if (stopped || signal.aborted) return;
      const m3u8Params = new URLSearchParams(params);
      if (typeof watchId !== 'undefined' && watchId) m3u8Params.set('watch', watchId);
      if (typeof seekGen === 'number' && seekGen > 0) m3u8Params.set('g', String(seekGen));
      if (forcedMode) {
        m3u8Params.set('m', forcedMode);
        if (forcedMode === 'sw') m3u8Params.set('codec', 'h264');
      }
      m3u8Params.set('hdr', '1');
      m3u8Params.set('at', String(resumeAt));
      const m3u8Url = '/api/playback-preview/index.m3u8?' + m3u8Params;
      const hls = new HlsCtor({
        enableWorker: false,
        startPosition: resumeAt,
        autoStartLoad: true,
        maxBufferLength: hlsMaxBuf,
        maxMaxBufferLength: hlsMaxMaxBuf,
        maxBufferSize: hlsMaxSize,
        backBufferLength: 15,
        maxBufferHole: 0.5,
        nudgeOffset: 0.05,
        nudgeMaxRetry: 8,
        fragLoadPolicy: {
          default: {
            maxTimeToFirstByteMs: 25000,
            maxLoadTimeMs: 30000,
            timeoutRetry: {maxNumRetry: 3, retryDelayMs: 400, maxRetryDelayMs: 2000},
            errorRetry: {maxNumRetry: 6, retryDelayMs: 500, maxRetryDelayMs: 3000, backoff: 'linear'},
          },
        },
        manifestLoadPolicy: {
          default: {
            maxTimeToFirstByteMs: 15000,
            maxLoadTimeMs: 20000,
            timeoutRetry: {maxNumRetry: 3, retryDelayMs: 400, maxRetryDelayMs: 2000},
            errorRetry: {maxNumRetry: 4, retryDelayMs: 400, maxRetryDelayMs: 2000},
          },
        },
        xhrSetup(xhr, reqUrl) {
          try {
            const baseOrigin = (typeof location !== 'undefined' && location.origin) || 'http://127.0.0.1';
            const u = new URL(reqUrl, baseOrigin);
            const isPart = u.pathname.endsWith('/part.m4s');
            const isPerFileInit = u.pathname.endsWith('/init.mp4') && u.searchParams.has('file');
            if (isPart || isPerFileInit) {
              // Keep segment/init URLs canonical (no volatile watch/g/pri/ahead/lead query params)
              // so browser HTTP cache (max-age=600) hits across seeks, cam toggles & quality switches.
              u.searchParams.delete('watch');
              u.searchParams.delete('g');
              u.searchParams.delete('pri');
              u.searchParams.delete('ahead');
              u.searchParams.delete('lead');
              xhr.open('GET', u.pathname + u.search, true);
              if (typeof xhr.setRequestHeader === 'function') {
                if (typeof watchId !== 'undefined' && watchId) xhr.setRequestHeader('X-TSF-Watch', watchId);
                if (typeof seekGen === 'number' && seekGen > 0) xhr.setRequestHeader('X-TSF-Gen', String(seekGen));
                if (isPart) {
                  const pIdx = Number(u.searchParams.get('part'));
                  const curTarget = video.dataset.positioning
                    ? (Number(video.dataset.seekTarget) || 0)
                    : (video.seeking ? (Number(video.dataset.seekTarget) || video.currentTime) : video.currentTime);
                  const segStart = pIdx * seconds;
                  const dist = segStart - curTarget;
                  const leadSec = typeof hlsBufferedLead === 'function' ? hlsBufferedLead(video) : 0;
                  const rate = Math.max(1, typeof baseRate === 'number' ? baseRate : 1);
                  const isUrgent = Number.isFinite(pIdx) && dist <= seconds * 1.5 && dist >= -seconds;
                  const isLowWater = !isUrgent && leadSec < 3.5 * rate;
                  xhr.setRequestHeader('X-TSF-Pri', isUrgent ? '0' : (isLowWater ? '1' : '2'));
                  xhr.setRequestHeader('X-TSF-Ahead', isUrgent ? '0' : '1');
                  xhr.setRequestHeader('X-TSF-Lead', String(Math.min(999, Math.round(leadSec * 10))));
                }
              }
            }
          } catch (e) {}
        },
      });
      hls.on(HlsCtor.Events.FRAG_BUFFERED, () => {
        if (stopped || signal.aborted || curHls !== hls) return;
        updateBufferedTimeline();
        if (wantedPlay && camSel === 'all' && typeof syncOverview === 'function') {
          syncOverview(activeVideos());
        } else if (wantedPlay && video.dataset.startBuffer && typeof tryPlay === 'function') {
          tryPlay(video);
        } else if (!wantedPlay && video.dataset.startBuffer && typeof hasPreviewLead === 'function' && hasPreviewLead(video)) {
          delete video.dataset.startBuffer;
          const st = video.parentElement?.querySelector?.('.cload');
          if (st && !video.dataset.outside && !video.dataset.loadFailed && !video.error) st.hidden = true;
          if (video.readyState >= 2 && !video.seeking && !video.dataset.positioning && typeof markCellFrameState === 'function') {
            markCellFrameState(video, true);
          }
          if (typeof syncStageBuffering === 'function') syncStageBuffering();
        }
        if (typeof syncHlsFairness === 'function') syncHlsFairness();
      });
      hls.on(HlsCtor.Events.ERROR, (_ev, data) => {
        if (stopped || signal.aborted || curHls !== hls || !data) return;
        const status = data.response?.code || data.networkDetails?.status || 0;
        const fbMode = typeof data.networkDetails?.getResponseHeader === 'function'
          ? (data.networkDetails.getResponseHeader('X-TSF-Fallback') || '')
          : '';
        const dm = (typeof window !== 'undefined' && typeof window.diagMark === 'function') ? window.diagMark : null;
        const camTag = (video.dataset && video.dataset.cam) || '';
        if (!swFallback && (status === 409 || fbMode === 'sw')) {
          if (dm) {
            dm('hls_err', 'hw_fallback_sw cam=' + camTag + ' q=' + quality + ' st=' + status + ' details=' + (data.details || ''), 'WARN');
          }
          // HW VPU failed for this camera/segment; reload cleanly on m=sw with a fresh
          // MediaSource + SW init.mp4 instead of mixing SW .m4s into an HW init.mp4.
          swFallback = true;
          const posTarget = Number(video.dataset.seekTarget);
          const resumePos = video.dataset.positioning
            ? (Number.isFinite(posTarget) && posTarget >= 0 ? posTarget : startPos)
            : (Number.isFinite(video.currentTime) && video.currentTime > 0 ? video.currentTime : startPos);
          video.dataset.startBuffer = '1';
          curHls = null;
          if (video._hls === hls) video._hls = null;
          try { hls.destroy(); } catch (e) {}
          attachHls('sw', resumePos);
          return;
        }
        if (!data.fatal) {
          if (dm) {
            dm('hls_err', 'nonfatal cam=' + camTag + ' q=' + quality + ' type=' + (data.type || '') + ' details=' + (data.details || '') + ' st=' + status);
          }
          return;
        }
        if (dm) {
          dm('hls_err', 'fatal cam=' + camTag + ' q=' + quality + ' type=' + (data.type || '') + ' details=' + (data.details || '') + ' st=' + status + ' netR=' + netRecover + ' medR=' + mediaRecover, 'ERROR');
        }
        if (data.type === HlsCtor.ErrorTypes.NETWORK_ERROR && netRecover < 2) {
          netRecover += 1;
          try { hls.startLoad(); return; } catch (e) {}
        }
        if (data.type === HlsCtor.ErrorTypes.MEDIA_ERROR && mediaRecover < 2) {
          mediaRecover += 1;
          try { hls.recoverMediaError(); return; } catch (e) {}
        }
        stop();
        failed();
      });
      curHls = hls;
      video._hls = hls;
      hls.loadSource(m3u8Url);
      hls.attachMedia(video);
    };
    attachHls(null, startPos);
    return '__hls__';
  }
  if (!supportsPreviewMse(quality, codec, mimeOverride)) {
    params.set('at', String(startPos));
    return '/api/playback-preview/index.m3u8?' + params;
  }
  video.dataset.mse = '1';
  video.dataset.startBuffer = '1';
  video.dataset.previewLead = String(typeof previewLeadForQuality === 'function'
    ? previewLeadForQuality(quality)
    : (quality === '720p' ? PREVIEW_HD_START_SECONDS : PREVIEW_START_SECONDS));
  const hasStdMse = typeof window !== 'undefined' ? !!window.MediaSource : typeof MediaSource !== 'undefined';
  const MediaSourceCtor = (typeof window !== 'undefined' && (window.MediaSource || window.ManagedMediaSource)) ||
    (typeof MediaSource !== 'undefined' ? MediaSource : (typeof ManagedMediaSource !== 'undefined' ? ManagedMediaSource : null));
  const managed = !!(!hasStdMse && MediaSourceCtor);
  const sdReadAhead = typeof PREVIEW_READ_AHEAD_SECONDS === 'number' ? PREVIEW_READ_AHEAD_SECONDS : 35;
  const readAhead = quality === '720p' ? PREVIEW_HD_READ_AHEAD_SECONDS : (managed ? Math.min(25, sdReadAhead) : sdReadAhead);
  // Apple WebKit ManagedMediaSource (iOS 17.1+ Edge/Safari/Chrome) silently refuses to fire
  // sourceopen unless remote playback is disabled before attaching the object URL.
  if (managed) {
    video.disableRemotePlayback = true;
    if (video.setAttribute) video.setAttribute('disableRemotePlayback', '');
  }
  const source = new MediaSourceCtor(), url = URL.createObjectURL(source);
  let buffer, timer, fetching = null, stopped = false, retryAt = 0;
  let fetchingIndex = -1, fetchingPriority = 2, fetchingSeekRevision = 0;
  let waitingIndex = -1, waitingSeekRevision = -1, waitingSince = 0;
  let lastAppendedIndex = -1, lastAppendedRev = -1, samePartAppends = 0;
  let finalPartEnd = 0;
  const total = Math.max(1, Math.ceil((file.duration - .08) / seconds));
  const seekPos = v => {
    if (v.dataset.positioning) return Number(v.dataset.seekTarget) || 0;
    if (v.seeking) {
      const target = Number(v.dataset.seekTarget);
      if (Number.isFinite(target) && Math.abs(target - v.currentTime) <= 0.15) return target;
      return v.currentTime;
    }
    return v.currentTime;
  };
  const position = () => seekPos(video);
  const indexAt = pos => Math.min(total - 1, Math.max(0, Math.floor(pos / seconds)));
  const stop = () => {
    stopped = true;
    clearInterval(timer);
    if (fetching) fetching.abort();
    URL.revokeObjectURL(url);
  };
  signal.addEventListener('abort', stop, {once:true});
  async function fill() {
    if (stopped || !buffer || performance.now() < retryAt) return;
    if (editingSeek || video._parked) {
      waitingIndex = -1;
      if (fetching) fetching.abort();
      return;
    }
    if (buffer.updating || source.readyState === 'closed') return;
    // Appending an earlier part after a seek reopens an ended MediaSource.
    // Restore its end only while the final encoded frames are still buffered.
    if (finalPartEnd && source.readyState === 'open' && buffer.buffered.length &&
        buffer.buffered.end(buffer.buffered.length - 1) >= finalPartEnd - .001) {
      source.endOfStream();
    }
    const at = position();
    // On iOS ManagedMediaSource, proactively evict far-behind played frames to stay inside mobile quota.
    if (managed && buffer.buffered.length && at - buffer.buffered.start(0) > 25 &&
        typeof buffer.remove === 'function') {
      try {
        buffer.remove(0, Math.max(0, at - 10));
        buffer.addEventListener('updateend', () => { if (!signal.aborted) fill(); }, {once:true});
        return;
      } catch (e) {}
    }
    const synchronizing = camSel === 'all' && overviewPosition !== null;
    if (wantedPlay && synchronizing && hasPreviewLead(video, at)) {
      // Let the lagging cameras finish the shared recovery before reading farther.
      waitingIndex = -1;
      if (fetching) fetching.abort();
      return;
    }
    if (finalPartEnd && at >= finalPartEnd && buffer.buffered.length &&
        buffer.buffered.end(buffer.buffered.length - 1) >= finalPartEnd - .001) return;
    const targetAt = bufferedPosition(video, at);
    let index = indexAt(targetAt);
    let bufferedEnd = targetAt;
    let boundaryNext = -1;
    for (let i = 0; i < buffer.buffered.length; ++i) {
      const start = buffer.buffered.start(i);
      const end = buffer.buffered.end(i);
      // Chromium MSE can truncate a buffered part's end slightly below the next integer
      // second (e.g. 36.999999 for part 36). If targetAt lands in that sub-frame tail
      // (e.g. 36.99999976 from epoch float subtraction), advance to the next part instead
      // of re-fetching the already-buffered part from HTTP cache forever.
      if (start <= targetAt && end <= targetAt &&
          Math.round(end / seconds) > index && (index + 1) * seconds - end <= 0.045) {
        boundaryNext = index + 1;
        continue;
      }
      // The buffered end is exclusive. A paused seek onto that boundary needs
      // the next part, even when it is within the normal timestamp tolerance.
      if (start > targetAt || end <= targetAt) continue;
      let mergedEnd = end;
      // Walk past any sub-second seam (<= 0.65s) into an already-buffered next part
      // so a slightly short part can never trap fill() in an infinite refetch loop.
      while (i + 1 < buffer.buffered.length && buffer.buffered.start(i + 1) - mergedEnd <= .65) {
        i += 1;
        mergedEnd = Math.max(mergedEnd, buffer.buffered.end(i));
      }
      bufferedEnd = mergedEnd;
      if (!wantedPlay || mergedEnd - targetAt >= readAhead * baseRate || mergedEnd >= file.duration - .045) {
        waitingIndex = -1;
        if (fetching) fetching.abort();
        return;
      }
      index = Math.max(index, Math.round(mergedEnd / seconds));
      boundaryNext = -1;
      break;
    }
    if (boundaryNext >= 0) index = Math.max(index, boundaryNext);
    // Double-guard: if the chosen part index is already covered in buffer.buffered, advance past it
    // instead of re-fetching the identical part from HTTP cache at 70 req/s forever.
    for (let guard = 0; guard < total && index < total; ++guard) {
      const partStart = index * seconds;
      const partNeedEnd = Math.min(file.duration - .1, (index + 1) * seconds - .15);
      let coveredEnd = -1;
      for (let i = 0; i < buffer.buffered.length; ++i) {
        const s = buffer.buffered.start(i), e = buffer.buffered.end(i);
        if (s <= partStart + .08 && e >= Math.max(partStart + .05, partNeedEnd)) {
          coveredEnd = Math.max(coveredEnd, e);
        }
      }
      if (coveredEnd < 0) break;
      bufferedEnd = Math.max(bufferedEnd, coveredEnd);
      if (!wantedPlay || bufferedEnd - targetAt >= readAhead * baseRate || bufferedEnd >= file.duration - .045) {
        waitingIndex = -1;
        if (fetching) fetching.abort();
        return;
      }
      index = Math.max(index + 1, Math.round(coveredEnd / seconds));
    }
    if (index >= total) return;
    const ahead = boundaryNext < 0 && index > indexAt(targetAt);
    const bufferedLead = Math.max(0, bufferedEnd - targetAt);
    const recovering = !!video.dataset.startBuffer || synchronizing;
    // Respect ManagedMediaSource backpressure once a comfortable runway is already buffered.
    if (managed && source.streaming === false && !recovering && ahead && bufferedLead >= 3.5 * baseRate) {
      if (fetching && fetchingPriority >= 2) fetching.abort();
      return;
    }
    // In four-view playback, let cameras with a noticeable lead pause ordinary read-ahead so
    // the lagging camera always gets the encoder first and the shared buffer grows evenly.
    if (wantedPlay && camSel === 'all' && !synchronizing && ahead && bufferedLead >= 3.5 * baseRate &&
        typeof activeVideos === 'function') {
      const peers = activeVideos().filter(v => v !== video && v.dataset.mse && !v.ended && !v.error && !v.dataset.loadFailed && !v.dataset.outside);
      let minPeerLead = Infinity;
      for (const peer of peers) {
        const pt = seekPos(peer);
        const pDur = Number.isFinite(peer.duration) && peer.duration > 0 ? peer.duration : file.duration;
        if (pDur - pt <= 1) continue;
        let pEnd = pt;
        for (let i = 0; i < peer.buffered.length; ++i) {
          if (peer.buffered.start(i) <= bufferedPosition(peer, pt) && peer.buffered.end(i) > pt) {
            pEnd = peer.buffered.end(i);
            break;
          }
        }
        if (pEnd >= pDur - .5) continue;
        minPeerLead = Math.min(minPeerLead, Math.max(0, pEnd - pt));
      }
      if (minPeerLead < readAhead * baseRate && bufferedLead - minPeerLead >= 5 * baseRate) {
        if (fetching && fetchingPriority >= 2) fetching.abort();
        return;
      }
    }
    const lowWater = wantedPlay && camSel === 'all' && ahead && !synchronizing &&
      bufferedLead < 3.5 * baseRate && bufferedEnd < file.duration - .5;
    const prime = wantedPlay && ((recovering && !hasPreviewLead(video, at)) || lowWater);
    const priority = !ahead ? 0 : prime ? 1 : 2;
    const seekRevision = Number(video.dataset.seekRevision) || 0;
    if (fetching) {
      if (fetchingIndex === index && (seekRevision !== fetchingSeekRevision || recovering || lowWater) && priority < fetchingPriority ||
          fetchingIndex !== index && (fetchingIndex < indexAt(at) || fetchingIndex > indexAt(at) + 1)) fetching.abort();
      return;
    }
    const request = new AbortController();
    fetching = request; fetchingIndex = index; fetchingPriority = priority; fetchingSeekRevision = seekRevision;
    if (waitingIndex !== index || waitingSeekRevision !== seekRevision) {
      waitingIndex = index; waitingSeekRevision = seekRevision; waitingSince = performance.now();
    }
    let timedOut = false;
    let readingPart = true;
    const remaining = Math.max(0, 30000 - (performance.now() - waitingSince));
    const timeout = setTimeout(() => { timedOut = true; request.abort(); }, remaining);
    try {
      const partParams = new URLSearchParams(params);
      partParams.set('part', String(index));
      const hdrs = {'X-TSF-Ahead': ahead ? '1' : '0'};
      if (typeof watchId !== 'undefined' && watchId) hdrs['X-TSF-Watch'] = watchId;
      if (typeof seekGen === 'number' && seekGen > 0) hdrs['X-TSF-Gen'] = String(seekGen);
      if (prime) hdrs['X-TSF-Prime'] = '1';
      if (camSel === 'all' && ahead) hdrs['X-TSF-Lead'] = String(Math.min(999, Math.round(bufferedLead * 10)));
      const response = await fetch('/api/playback-preview/part.mp4?' + partParams, {signal:request.signal, headers:hdrs});
      if (response.status === 503) {
        if (performance.now() - waitingSince > 30000) throw Error('preview timeout');
        retryAt = performance.now() + 500;
        return;
      }
      if (!response.ok) throw Error('preview part');
      const data = await response.arrayBuffer();
      readingPart = false;
      if (request.signal.aborted || signal.aborted) return;
      buffer.timestampOffset = index * seconds;
      try {
        buffer.appendBuffer(data);
      } catch (appendErr) {
        if (appendErr && appendErr.name === 'QuotaExceededError') {
          const trimEnd = Math.max(0, position() - 6);
          if (!buffer.updating && buffer.buffered.length && buffer.buffered.start(0) < trimEnd - 1 &&
              typeof buffer.remove === 'function') {
            try { buffer.remove(0, trimEnd); } catch (e) {}
          }
          retryAt = performance.now() + 250;
          return;
        }
        throw appendErr;
      }
      waitingIndex = -1;
      if (lastAppendedIndex === index && lastAppendedRev === seekRevision) {
        samePartAppends += 1;
        if (samePartAppends >= 2) retryAt = performance.now() + 500;
      } else {
        lastAppendedIndex = index;
        lastAppendedRev = seekRevision;
        samePartAppends = 0;
      }
      buffer.addEventListener('updateend', () => {
        if (signal.aborted) return;
        updateBufferedTimeline();
        const target = position(), playable = bufferedPosition(video, target);
        if (playable > target && !video.dataset.positioning) {
          video.dataset.seekTarget = String(playable);
          video.dataset.appSeek = String(playable);
          video.currentTime = playable;
        }
        if (index + 1 === total && buffer.buffered.length) {
          finalPartEnd = buffer.buffered.end(buffer.buffered.length - 1);
        }
        fill().catch(() => {});
      }, {once:true});
    } catch (e) {
      // A reset while changing cameras is recoverable. Keep the same part's
      // original deadline; decoder/append errors and explicit HTTP errors fail.
      if (readingPart && e instanceof TypeError && !request.signal.aborted && !signal.aborted &&
          performance.now() - waitingSince < 30000) {
        retryAt = performance.now() + 500;
        return;
      }
      if (request.signal.aborted && !timedOut) waitingIndex = -1;
      if ((!request.signal.aborted || timedOut) && !signal.aborted) { stop(); failed(); }
    } finally {
      clearTimeout(timeout);
      if (fetching === request) fetching = null;
    }
  }
  source.addEventListener('sourceopen', () => {
    if (signal.aborted) return;
    try {
      buffer = source.addSourceBuffer(mime);
      source.duration = file.duration;
      video.addEventListener('seeking', () => {
        if (!video.dataset.positioning && video.dataset.appSeek === undefined) {
          video.dataset.seekTarget = String(video.currentTime);
          video.dataset.seekRevision = String((Number(video.dataset.seekRevision) || 0) + 1);
        }
        fill();
      }, {signal});
      video.addEventListener('play', fill, {signal});
      if (managed) {
        source.addEventListener('startstreaming', () => { retryAt = 0; fill(); }, {signal});
        source.addEventListener('endstreaming', () => {}, {signal});
      }
      if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('visibilitychange', () => {
          if (stopped || document.hidden) return;
          retryAt = 0;
          if (fetching) {
            const cur = indexAt(position());
            if (fetchingIndex < cur || fetchingIndex > cur + Math.ceil(readAhead * baseRate / seconds) + 2) {
              fetching.abort();
            }
          }
          fill();
        }, {signal});
      }
      timer = setInterval(() => { fill().catch(() => {}); }, 120);
      fill().catch(() => {});
    } catch (e) { stop(); failed(); }
  }, {once:true});
  return url;
}

function origHlsStream(video, file, offset, signal, failed) {
  const directUrl = file.url + '?watch=' + watchId;
  const targetVal = Number(video.dataset.seekTarget);
  const startPos = Number.isFinite(targetVal) && targetVal >= 0 ? targetVal : (offset || 0);
  const params = new URLSearchParams({file: file.url, watch: watchId});
  if (startPos > 0) params.set('at', String(startPos));
  if (typeof seekGen === 'number' && seekGen > 0) params.set('g', String(seekGen));
  const m3u8Url = '/api/orig-hls/index.m3u8?' + params;
  const HlsCtor = typeof window !== 'undefined' ? window.Hls : (typeof Hls !== 'undefined' ? Hls : null);
  const hasStdMse = typeof window !== 'undefined' ? !!window.MediaSource : typeof MediaSource !== 'undefined';
  const hasManagedMse = typeof window !== 'undefined' ? !!window.ManagedMediaSource : typeof ManagedMediaSource !== 'undefined';
  const canHlsJs = !!(HlsCtor && typeof HlsCtor.isSupported === 'function' && HlsCtor.isSupported() && (hasStdMse || hasManagedMse));
  if (canHlsJs) params.set('hdr', '1');
  const hlsM3u8Url = '/api/orig-hls/index.m3u8?' + params;

  let curHls = null, stopped = false, fellBack = false, metaFired = false, netRecover = 0, mediaRecover = 0;
  video.addEventListener('loadedmetadata', () => { metaFired = true; }, {once: true});
  const stop = () => {
    if (stopped) return;
    stopped = true;
    const active = curHls;
    curHls = null;
    video._hlsPausedLoad = false;
    video._hlsSoftPaused = false;
    if (active && video._hls === active) video._hls = null;
    if (active) { try { active.destroy(); } catch (e) {} }
  };
  signal.addEventListener('abort', stop, {once: true});

  const fallbackDirect = () => {
    if (fellBack || signal.aborted) return;
    fellBack = true;
    const prevErr = video.onerror;
    video.onerror = null;
    stop();
    delete video.dataset.hls;
    delete video.dataset.mse;
    delete video.dataset.origHls;
    delete video.dataset.startBuffer;
    video.dataset.positioning = '1';
    const posVal = Number(video.dataset.seekTarget);
    const resumeAt = Number.isFinite(posVal) && posVal >= 0 ? posVal : startPos;
    if (metaFired) {
      video.addEventListener('loadedmetadata', () => {
        if (signal.aborted) return;
        const dur = videoDuration(video);
        const pos = dur ? Math.min(resumeAt, Math.max(0, dur - 0.001)) : resumeAt;
        if (Math.abs(video.currentTime - pos) > 0.05) setVideoTime(video, pos);
        delete video.dataset.positioning;
        video.playbackRate = baseRate;
        if (wantedPlay) {
          if (camSel === 'all' && typeof syncOverview === 'function') syncOverview(activeVideos());
          else tryPlay(video);
        }
      }, {once: true});
    }
    video.onerror = failed || prevErr;
    video.src = directUrl;
    try { video.load(); } catch (e) {}
  };

  if (canHlsJs) {
    // Apple WebKit ManagedMediaSource (iOS 17.1+) requires disableRemotePlayback before attaching.
    if (!hasStdMse && hasManagedMse) {
      video.disableRemotePlayback = true;
      if (video.setAttribute) video.setAttribute('disableRemotePlayback', '');
    }
    video.dataset.hls = '1';
    video.dataset.mse = '1';
    video.dataset.origHls = '1';
    video.dataset.startBuffer = '1';
    const isOverview = camSel === 'all';
    video.dataset.previewLead = String(isOverview ? 1.8 : PREVIEW_START_SECONDS);
    const hls = new HlsCtor({
      enableWorker: false,
      startPosition: startPos,
      autoStartLoad: true,
      maxBufferLength: isOverview ? 8 : 16,
      maxMaxBufferLength: isOverview ? 14 : 28,
      maxBufferSize: isOverview ? 16 * 1000 * 1000 : 32 * 1000 * 1000,
      backBufferLength: 4,
      maxBufferHole: 0.5,
      nudgeOffset: 0.05,
      nudgeMaxRetry: 8,
      xhrSetup(xhr, reqUrl) {
        try {
          const baseOrigin = (typeof location !== 'undefined' && location.origin) || 'http://127.0.0.1';
          const u = new URL(reqUrl, baseOrigin);
          if (u.pathname.endsWith('/part.m4s') || u.pathname.endsWith('/init.mp4')) {
            u.searchParams.delete('watch');
            xhr.open('GET', u.pathname + u.search, true);
            if (typeof xhr.setRequestHeader === 'function' && typeof watchId !== 'undefined' && watchId) {
              xhr.setRequestHeader('X-TSF-Watch', watchId);
            }
          }
        } catch (e) {}
      },
      fragLoadPolicy: {
        default: {
          maxTimeToFirstByteMs: 15000,
          maxLoadTimeMs: 25000,
          timeoutRetry: {maxNumRetry: 2, retryDelayMs: 300, maxRetryDelayMs: 1500},
          errorRetry: {maxNumRetry: 3, retryDelayMs: 400, maxRetryDelayMs: 2000, backoff: 'linear'},
        },
      },
      manifestLoadPolicy: {
        default: {
          maxTimeToFirstByteMs: 10000,
          maxLoadTimeMs: 15000,
          timeoutRetry: {maxNumRetry: 2, retryDelayMs: 300, maxRetryDelayMs: 1500},
          errorRetry: {maxNumRetry: 2, retryDelayMs: 300, maxRetryDelayMs: 1500},
        },
      },
    });
    hls.on(HlsCtor.Events.FRAG_BUFFERED, () => {
      if (stopped || signal.aborted || curHls !== hls) return;
      updateBufferedTimeline();
      if (wantedPlay && camSel === 'all' && typeof syncOverview === 'function') {
        syncOverview(activeVideos());
      } else if (wantedPlay && video.dataset.startBuffer && typeof tryPlay === 'function') {
        tryPlay(video);
      } else if (!wantedPlay && video.dataset.startBuffer && typeof hasPreviewLead === 'function' && hasPreviewLead(video)) {
        delete video.dataset.startBuffer;
        const st = video.parentElement?.querySelector?.('.cload');
        if (st && !video.dataset.outside && !video.dataset.loadFailed && !video.error) st.hidden = true;
        if (video.readyState >= 2 && !video.seeking && !video.dataset.positioning && typeof markCellFrameState === 'function') {
          markCellFrameState(video, true);
        }
        if (typeof syncStageBuffering === 'function') syncStageBuffering();
        if (camSel === 'all' && typeof maybeRevealOverview === 'function') maybeRevealOverview();
      }
      if (typeof syncHlsFairness === 'function') syncHlsFairness();
    });
    hls.on(HlsCtor.Events.ERROR, (_ev, data) => {
      if (stopped || signal.aborted || curHls !== hls || !data) return;
      const status = data.response?.code || data.networkDetails?.status || 0;
      const dm = (typeof window !== 'undefined' && typeof window.diagMark === 'function') ? window.diagMark : null;
      const camTag = (video.dataset && video.dataset.cam) || '';
      if (status === 415) {
        if (dm) dm('hls_err', 'orig_fallback_direct cam=' + camTag + ' st=415', 'WARN');
        fallbackDirect();
        return;
      }
      if (status === 404) {
        if (dm) dm('hls_err', 'orig_404 cam=' + camTag, 'WARN');
        stop();
        if (typeof failed === 'function') failed();
        return;
      }
      if (!data.fatal) {
        if (dm) dm('hls_err', 'orig_nonfatal cam=' + camTag + ' type=' + (data.type || '') + ' details=' + (data.details || '') + ' st=' + status);
        return;
      }
      if (dm) dm('hls_err', 'orig_fatal cam=' + camTag + ' type=' + (data.type || '') + ' details=' + (data.details || '') + ' st=' + status + ' netR=' + netRecover + ' medR=' + mediaRecover, 'ERROR');
      if (data.type === HlsCtor.ErrorTypes.NETWORK_ERROR && netRecover < 2) {
        netRecover += 1;
        try { hls.startLoad(); return; } catch (e) {}
      }
      if (data.type === HlsCtor.ErrorTypes.MEDIA_ERROR && mediaRecover < 2) {
        mediaRecover += 1;
        try { hls.recoverMediaError(); return; } catch (e) {}
      }
      fallbackDirect();
    });
    curHls = hls;
    video._hls = hls;
    hls.loadSource(hlsM3u8Url);
    hls.attachMedia(video);
    return '__hls__';
  }

  if (typeof hlsPreview !== 'undefined' && hlsPreview) {
    video.dataset.hls = '1';
    video.dataset.origHls = '1';
    video.onerror = () => {
      if (!fellBack && !signal.aborted) {
        fallbackDirect();
        return;
      }
      if (typeof failed === 'function') failed();
    };
    return m3u8Url;
  }

  return directUrl;
}

function setVideoTime(v, target) {
  v.dataset.seekTarget = String(target);
  v.dataset.appSeek = String(target);
  v.currentTime = target;
}

function makeVideo() {
  const v = document.createElement('video');
  v.muted = true; v.defaultMuted = true; v.playsInline = true;
  if (v.setAttribute) {
    v.setAttribute('muted', '');
    v.setAttribute('playsinline', '');
    v.setAttribute('webkit-playsinline', 'true');
    v.setAttribute('x5-playsinline', 'true');
  }
  v.preload = 'auto';
  return v;
}

function clipPlayableFiles(group, offset = 0, cam = camSel) {
  if (!group || !group.vids) return [];
  const shown = cam === 'all' ? group.vids : group.vids.filter(v => v.cam === cam);
  return shown.filter(v => !(videoDuration(v) > 0 && offset >= videoDuration(v)));
}

function clipPlayableEnd(group, cam = camSel) {
  const files = clipPlayableFiles(group, 0, cam);
  if (!files.length) return 0;
  const cap = Math.max(...files.map(v => videoDuration(v) || group.length || 0));
  return Math.min(group.length || cap, cap);
}

function findPlayableClip(startIx, direction = 1, cam = camSel) {
  const step = direction < 0 ? -1 : 1;
  for (let i = startIx; i >= 0 && i < curClips.length; i += step) {
    if (clipPlayableFiles(curClips[i], 0, cam).length) return i;
  }
  return -1;
}

function resolvePlayableTarget(ix, offset, direction = 1, cam = camSel) {
  const curGroup = curClips[ix];
  if (curGroup && clipPlayableFiles(curGroup, offset, cam).length) return {ix, offset};
  const tailFor = i => Math.max(0, clipPlayableEnd(curClips[i], cam) - 0.1);
  if (direction < 0) {
    if (curGroup && clipPlayableFiles(curGroup, 0, cam).length) return {ix, offset: tailFor(ix)};
    const prevIx = findPlayableClip(ix - 1, -1, cam);
    if (prevIx >= 0) return {ix: prevIx, offset: tailFor(prevIx)};
    const nextIx = findPlayableClip(ix + 1, 1, cam);
    if (nextIx >= 0) return {ix: nextIx, offset: 0};
    return null;
  }
  const nextIx = findPlayableClip(ix + 1, 1, cam);
  if (nextIx >= 0) return {ix: nextIx, offset: 0};
  if (curGroup && clipPlayableFiles(curGroup, 0, cam).length) return {ix, offset: tailFor(ix)};
  const prevIx = findPlayableClip(ix - 1, -1, cam);
  if (prevIx >= 0) return {ix: prevIx, offset: tailFor(prevIx)};
  return null;
}

async function prepareNext() {
  const nextIx = typeof findPlayableClip === 'function' ? findPlayableClip(curClipIx + 1, 1) : curClipIx + 1;
  const next = nextIx >= 0 ? curClips[nextIx] : null;
  if (!next || prefetch || editingSeek) return;
  const files = next.vids.filter(v => camSel === 'all' || v.cam === camSel);
  if (!files.length) return;
  if (files.some(usesPreviewParts)) {
    // Low-priority server-side next-minute cache pre-warm (1 lightweight request, ZERO extra
    // hidden <video>/hls.js decoders so iOS/WeChat/tablets stay safely <= 4 HW decoders).
    // Fires ONLY after current clip has buffered to its end and remaining <= 15s.
    const remaining = currentClip().length - clipOffset;
    if (remaining > Math.max(15, baseRate * 8)) return;
    const videos = activeVideos().filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed);
    if (!videos.length || videos.some(v => v.paused || v.readyState < 3)) return;
    const curEnd = currentClip().length;
    const allCurBuffered = videos.every(v => {
      const cap = Math.min(curEnd, videoDuration(v) || curEnd);
      return hasBufferedTime(v, Math.max(0, cap - 1.2), Math.max(0, cap - 0.12));
    });
    if (!allCurBuffered) return;
    const controller = new AbortController();
    const slot = {controller, quality: curQ, nextKey: next.key, nextIx, warmedSec: 0, done: false};
    prefetch = slot;
    const runWarm = async () => {
      try {
        const codec = (typeof _partsSpecCache !== 'undefined' && _partsSpecCache &&
          (_partsSpecCache.quality === slot.quality || (_partsSpecCache.mimes && _partsSpecCache.mimes[slot.quality])))
          ? (_partsSpecCache.codec || '') : '';
        for (const secTarget of [4, 10]) {
          if (slot !== prefetch || !wantedPlay || controller.signal.aborted) return;
          const q = new URLSearchParams({q: slot.quality, watch: watchId, sec: String(secTarget)});
          if (codec) q.set('codec', codec);
          if (typeof seekGen === 'number' && seekGen > 0) q.set('g', String(seekGen));
          files.forEach(f => q.append('file', f.url));
          const resp = await fetch('/api/playback-preview/warm-next?' + q, {signal: controller.signal, cache: 'no-store'});
          if (slot !== prefetch || controller.signal.aborted || !resp.ok) return;
          const info = await resp.json().catch(() => null);
          if (slot !== prefetch || controller.signal.aborted || !info) return;
          const got = Number(info.cached_sec) || 0;
          if (got > slot.warmedSec) {
            slot.warmedSec = got;
            if (typeof updateBufferedTimeline === 'function') updateBufferedTimeline();
          }
          if (got < secTarget) break;
        }
      } catch (e) { /* Seek/clip switch safely aborts warm-next. */ }
      finally {
        slot.done = true;
      }
    };
    runWarm();
    return;
  }
  if (curQ === 'orig' && typeof IS_IOS !== 'undefined' && IS_IOS) return;
  const remaining = currentClip().length - clipOffset;
  if (remaining >= Math.max(curQ === 'orig' ? 15 : 20, baseRate * 6)) return;
  if (curQ === 'orig' && typeof activeVideos === 'function' && typeof nativeBufferedToEnd === 'function') {
    const videos = activeVideos().filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed);
    const origReady = v => {
      if (v.paused || v.readyState < 3) return false;
      if (nativeBufferedToEnd(v)) return true;
      if (typeof nativeBufferedLead === 'function') {
        const lead = nativeBufferedLead(v);
        if (lead >= Math.max(0.5, remaining - 0.25)) return true;
        if (lead >= Math.max(12, baseRate * 10)) return true;
      }
      return false;
    };
    if (!videos.length || videos.some(v => !origReady(v))) return;
  }
  const slot = {file: files[0], video: null, videos: new Map(), quality: curQ, nextKey: next.key, done: false};
  prefetch = slot;
  if (curQ !== 'orig') updateDemand(files[0]);
  try {
    for (const file of files) {
      if (slot !== prefetch || !wantedPlay) return;
      let url;
      while (slot === prefetch && wantedPlay) {
        url = await readySource(file, slot.quality, clipRequest.signal);
        if (url || slot !== prefetch) break;
        await new Promise(resolve => setTimeout(resolve, 1500));
      }
      if (slot !== prefetch || !url) return;
      const v = makeVideo(); v.src = url;
      v.load();
      slot.videos.set(file.url, v);
      if (file === files[0]) slot.video = v;
    }
  } catch (e) { /* 正式切段时重试。 */ }
  finally {
    slot.done = true;
  }
}

async function prepareNextParts(next, files) {
  const videos = activeVideos();
  if (!videos.some(v => !v.paused && v.readyState >= 3)) return;
  const currentFiles = curVids().filter(v => (camSel === 'all' || v.cam === camSel) && usesPreviewParts(v));
  const quality = curQ, controller = new AbortController();
  const slot = {controller, quality, nextKey: next.key, nextPaths: files.map(v => v.url).join(), done: false};
  prefetch = slot;
  try {
    // 补齐当前播放位置到片尾的设备端缓存。镜头落后时，保留它还需要的片段。
    const offset = Math.min(clipOffset, ...videos.filter(v => !v.ended).map(v => v.currentTime));
    await cachePreviewFiles(currentFiles, slot, offset, false);
    await cachePreviewFiles(files, slot, 0, true);
  } catch (e) { /* 播放请求可以独立取片。 */ }
  finally {
    slot.done = true;
    if (prefetch === slot && currentClip()?.key === slot.nextKey) dropPrefetch();
  }
}

async function cachePreviewFiles(files, slot, offset, nextClip) {
  const {quality, controller: {signal}} = slot;
  const transport = supportsPreviewMse(quality) ? 'mp4' : 'ts';
  const jobs = [];
  for (const file of files) {
    if (signal.aborted) return;
    const source = await readySource(file, quality, signal, (seconds, _q, codec) => ({seconds, codec})).catch(() => null);
    if (signal.aborted) return;
    if (typeof source === 'string') {
      if (nextClip && camSel !== 'all' && currentClip()?.key !== slot.nextKey) {
        slot.file = file; slot.video = makeVideo(); slot.video.src = source;
        slot.video.load();
      }
      continue;
    }
    const partSec = typeof source === 'number' ? source : (source && source.seconds);
    const partCodec = (source && typeof source === 'object' && source.codec) || '';
    if (!(partSec > 0)) continue;
    const end = Math.max(1, Math.ceil((file.duration - .08) / partSec));
    const start = Math.min(end, Math.max(1, Math.ceil(previewLeadForQuality() * baseRate / partSec)));
    const index = Math.floor(offset / partSec);
    jobs.push({file, end, start, index, seconds: partSec, codec: partCodec});
  }
  // 先给下一段的每路攒够起播缓存，再轮流补到片尾。
  for (const limit of (nextClip ? ['start', 'end'] : ['end'])) {
    while (!signal.aborted && jobs.some(job => job.index < job[limit])) {
      for (const job of jobs) {
        if (signal.aborted) return;
        if (!nextClip) {
          const floor = Math.floor(playbackOffset() / job.seconds);
          if (job.index < floor) job.index = floor;
        }
        if (job.index >= job[limit]) continue;
        const query = new URLSearchParams({file: job.file.url, q: quality, part: job.index, ahead: '1', cache_only: '1'});
        if (job.codec) query.set('codec', job.codec);
        if (limit === 'start') query.set('warm', '1');
        const response = await fetch('/api/playback-preview/part.' + transport + '?' + query, {signal}).catch(() => null);
        if (signal.aborted) return;
        if (!response || response.status === 503) {
          await new Promise(resolve => setTimeout(resolve, 750));
          continue;
        }
        const nextIndex = Number(response.headers.get('X-Preview-Next-Part'));
        if (response.status !== 204 || nextIndex <= job.index || !Number.isInteger(nextIndex)) {
          job.index = job.end;
          continue;
        }
        job.index = nextIndex;
      }
    }
  }
}

function nativeBufferedLead(v, at = v ? v.currentTime : 0) {
  if (!v || !v.buffered || !v.buffered.length) return 0;
  for (let i = 0; i < v.buffered.length; i++) {
    const s = v.buffered.start(i), e = v.buffered.end(i);
    if (s <= at + 0.15 && e >= at - 0.05) return Math.max(0, e - at);
  }
  return 0;
}

function nativeBufferedToEnd(v, at = v ? v.currentTime : 0) {
  const dur = typeof videoDuration === 'function' ? videoDuration(v) : (Number.isFinite(v?.duration) ? v.duration : 0);
  if (!dur || !v || !v.buffered || !v.buffered.length) return false;
  for (let i = 0; i < v.buffered.length; i++) {
    if (v.buffered.start(i) <= at + 0.15 && v.buffered.end(i) >= dur - 0.25) return true;
  }
  return false;
}

function recoverNativeStall(v, now = (typeof performance !== 'undefined' ? performance.now() : Date.now()), allowPaused = false) {
  if (typeof IS_IOS !== 'undefined' && IS_IOS) {
    if (v) v._nativeStallAt = 0;
    return false;
  }
  if (!v || v.dataset.mse || !wantedPlay || v.ended || v.error || v.dataset.loadFailed ||
      v.seeking || v.dataset.positioning || (!allowPaused && v.paused)) {
    if (v) v._nativeStallAt = 0;
    return false;
  }
  const lead = nativeBufferedLead(v);
  const atEndBuf = nativeBufferedToEnd(v);
  // Chromium progressive MP4 DEMUXER_UNDERFLOW deadlock: after a brief underrun on a high-bitrate
  // orig MP4, readyState can stay stuck at 2 (HAVE_CURRENT_DATA) forever while Chromium caps paused
  // preload around ~1.0-2.1s. A 5ms currentTime nudge cleanly resets the demuxer/renderer state.
  const minLead = allowPaused ? 0.8 : 1.5;
  if (v.readyState === 2 && (lead >= minLead || atEndBuf)) {
    if (!v._nativeStallAt) v._nativeStallAt = now;
    if (now - v._nativeStallAt >= 700 && (!v._nativeNudgeAt || now - v._nativeNudgeAt >= 2200)) {
      v._nativeStallAt = 0;
      v._nativeNudgeAt = now;
      const dur = typeof videoDuration === 'function' ? videoDuration(v) : (Number.isFinite(v.duration) ? v.duration : 0);
      const nudge = dur ? Math.min(Math.max(0, dur - 0.02), v.currentTime + 0.005) : v.currentTime + 0.005;
      if (typeof setVideoTime === 'function') setVideoTime(v, nudge);
      else v.currentTime = nudge;
      if (!allowPaused && camSel !== 'all') tryPlay(v);
      return true;
    }
  } else {
    v._nativeStallAt = 0;
  }
  return false;
}

function holdOverview() {
  if (camSel !== 'all' || !wantedPlay) return;
  const videos = activeVideos();
  if (overviewPosition === null) {
    const times = videos.filter(v => !v.ended && !v.error && !v.dataset.loadFailed && !v.dataset.positioning && v.readyState >= 1).map(v => v.currentTime);
    overviewPosition = times.length ? Math.min(...times) : clipOffset;
    clipOffset = overviewPosition;
    resetPlaybackClock();
  }
  videos.forEach(v => {
    if (typeof clearPlayWatch === 'function') clearPlayWatch(v, true);
    v.pause();
  });
}

let overviewCurtainSince = 0;

function snapshotHoldCanvas(srcVideo, scope = 'overview') {
  if (!srcVideo || !srcVideo.videoWidth || !srcVideo.videoHeight ||
      typeof document === 'undefined' || typeof document.createElement !== 'function') return null;
  try {
    const still = document.createElement('canvas');
    still.className = 'hold';
    if (still.dataset) still.dataset.holdScope = scope;
    const maxW = scope === 'overview' ? 400 : 640;
    still.width = Math.min(maxW, srcVideo.videoWidth);
    still.height = Math.round(still.width * srcVideo.videoHeight / srcVideo.videoWidth);
    still.getContext('2d').drawImage(srcVideo, 0, 0, still.width, still.height);
    return still;
  } catch (e) {
    return null;
  }
}

function markCellFrameState(v, ready, cell = null) {
  if (!v) return;
  const host = cell || v.parentElement;
  if (ready) {
    if (v.dataset) v.dataset.frameReady = '1';
    if (host && host.classList) {
      if (typeof host.classList.add === 'function') host.classList.add('frame-ready');
      if (typeof host.classList.remove === 'function') host.classList.remove('is-cold');
    }
  } else {
    if (v.dataset) delete v.dataset.frameReady;
    if (host && host.classList) {
      if (typeof host.classList.remove === 'function') host.classList.remove('frame-ready');
      const hasHold = !!(host.querySelector && host.querySelector('canvas.hold'));
      const cold = !hasHold && !v.dataset?.loadFailed && !v.error && !v.dataset?.outside;
      if (cold && typeof host.classList.add === 'function') host.classList.add('is-cold');
      else if (!cold && typeof host.classList.remove === 'function') host.classList.remove('is-cold');
    }
  }
}

function syncStageBuffering() {
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  const wrap = (typeof byId === 'function' && byId('vwrap')) || (grid && grid.closest ? grid.closest('.vwrap') : null);
  if (!wrap || !grid) return;
  const mask = typeof byId === 'function' ? byId('startmask') : null;
  const park = typeof byId === 'function' ? byId('parkmask') : null;
  const maskShown = !!((mask && mask.classList && mask.classList.contains && mask.classList.contains('show')) ||
    (park && park.classList && park.classList.contains && park.classList.contains('show')));
  const cells = grid.querySelectorAll
    ? [...grid.querySelectorAll('.vcell')].filter(c => !(c && c.classList && c.classList.contains && c.classList.contains('is-parked')))
    : [];
  let activeBuf = 0;
  let readyCount = 0;
  let totalCams = 0;
  for (const c of cells) {
    const v = c.querySelector ? c.querySelector('video') : null;
    if (v && !v.dataset?.loadFailed && !v.error && !v.dataset?.outside) {
      totalCams += 1;
      if ((c.classList && c.classList.contains && c.classList.contains('frame-ready')) || v.dataset?.frameReady === '1') {
        readyCount += 1;
      }
    }
    const st = c.querySelector ? c.querySelector('.cload') : null;
    if (st && !st.hidden && st.classList && st.classList.contains && st.classList.contains('buffering')) {
      activeBuf += 1;
    }
  }
  const buffering = !maskShown && activeBuf > 0;
  if (wrap.classList) {
    if (buffering && typeof wrap.classList.add === 'function') wrap.classList.add('is-buffering');
    else if (!buffering && typeof wrap.classList.remove === 'function') wrap.classList.remove('is-buffering');
  }
  const pill = typeof byId === 'function' ? byId('vload-pill') : null;
  const multi = grid.classList && grid.classList.contains ? !grid.classList.contains('one') : cells.length > 1;
  if (pill) {
    const showPill = buffering && multi;
    pill.hidden = !showPill;
    if (showPill) {
      const txt = typeof byId === 'function' ? byId('vload-txt') : null;
      if (txt) {
        txt.textContent = (totalCams > 1 && readyCount > 0 && readyCount < totalCams)
          ? (typeof t === 'function' ? t('同步画面') : '同步画面') + ' ' + readyCount + '/' + totalCams
          : (typeof t === 'function' ? t('缓冲中…') : '缓冲中…');
      }
    }
  }
}

function attachHoldCanvas(cell, still) {
  if (!cell || !still) return null;
  if (cell.querySelector && cell.querySelector('canvas.hold')) return null;
  if (cell.classList && typeof cell.classList.remove === 'function') cell.classList.remove('frame-ready', 'is-cold');
  const v = cell.querySelector ? cell.querySelector('video') : null;
  if (v && typeof v.after === 'function') v.after(still);
  else if (typeof cell.append === 'function') cell.append(still);
  return still;
}

function captureHoldCanvas(cell, srcVideo, scope = 'overview') {
  if (!cell || !srcVideo || !srcVideo.videoWidth || !srcVideo.videoHeight ||
      typeof document === 'undefined' || typeof document.createElement !== 'function') return null;
  if (cell.querySelector && cell.querySelector('canvas.hold')) return null;
  try {
    const still = document.createElement('canvas');
    still.className = 'hold';
    if (still.dataset) still.dataset.holdScope = scope;
    const maxW = scope === 'overview' ? 400 : 640;
    still.width = Math.min(maxW, srcVideo.videoWidth);
    still.height = Math.round(still.width * srcVideo.videoHeight / srcVideo.videoWidth);
    still.getContext('2d').drawImage(srcVideo, 0, 0, still.width, still.height);
    if (cell.classList && typeof cell.classList.remove === 'function') cell.classList.remove('frame-ready', 'is-cold');
    const v = cell.querySelector ? cell.querySelector('video') : null;
    if (v && typeof v.after === 'function') v.after(still);
    else if (typeof cell.append === 'function') cell.append(still);
    return still;
  } catch (e) {
    return null;
  }
}

function armSingleHold(cell, srcVideo, targetVideo, preCanvas = null) {
  const still = preCanvas ? attachHoldCanvas(cell, preCanvas) : captureHoldCanvas(cell, srcVideo, 'single');
  if (!still || !targetVideo) return still;
  let cleared = false;
  let timer = null;
  const evs = ['loadeddata', 'canplay', 'seeked', 'playing'];
  const abortSig = targetVideo._streamAbort?.signal || null;
  const clear = () => {
    if (cleared) return;
    cleared = true;
    if (timer) { clearTimeout(timer); timer = null; }
    evs.forEach(ev => targetVideo.removeEventListener(ev, scheduleReveal));
    targetVideo.removeEventListener('error', clear);
    if (abortSig && typeof abortSig.removeEventListener === 'function') abortSig.removeEventListener('abort', clear);
    still.remove();
  };
  if (abortSig && typeof abortSig.addEventListener === 'function') {
    if (abortSig.aborted) { clear(); return still; }
    abortSig.addEventListener('abort', clear, {once: true});
  }
  function scheduleReveal() {
    if (cleared) return;
    if (targetVideo.seeking || targetVideo.dataset.positioning || targetVideo.readyState < 2) return;
    if (typeof markCellFrameState === 'function') markCellFrameState(targetVideo, true, cell);
    if (typeof targetVideo.requestVideoFrameCallback === 'function' && !targetVideo.paused) {
      let rvfcDone = false;
      const done = () => { if (!rvfcDone) { rvfcDone = true; clear(); } };
      try { targetVideo.requestVideoFrameCallback(done); } catch (e) { done(); }
      setTimeout(done, 180);
    } else if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => clear());
    } else {
      clear();
    }
  }
  evs.forEach(ev => targetVideo.addEventListener(ev, scheduleReveal));
  targetVideo.addEventListener('error', clear);
  timer = setTimeout(() => {
    if (targetVideo.readyState >= 2 && !targetVideo.seeking) clear();
  }, 6000);
  return still;
}

function armOverviewCurtain(grid) {
  if (!grid || !grid.classList || typeof grid.classList.add !== 'function') return;
  overviewCurtainSince = typeof performance !== 'undefined' ? performance.now() : Date.now();
  grid.classList.add('curtain');
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
}

function revealOverviewCurtain() {
  overviewCurtainSince = 0;
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  if (grid && grid.classList && typeof grid.classList.remove === 'function') {
    grid.classList.remove('curtain');
  }
  if (grid && typeof grid.querySelectorAll === 'function') {
    grid.querySelectorAll('video').forEach(v => {
      if (v.readyState >= 2 && !v.seeking && !v.dataset?.positioning && typeof markCellFrameState === 'function') {
        markCellFrameState(v, true);
      }
    });
    grid.querySelectorAll('canvas.hold').forEach(el => {
      if (!el.dataset || el.dataset.holdScope !== 'single') el.remove();
    });
  }
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
}

function maybeRevealOverview(videos = null) {
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  if (!grid || !grid.classList || !grid.classList.contains || !grid.classList.contains('curtain')) return;
  if (camSel !== 'all') { revealOverviewCurtain(); return; }
  const list = videos || (typeof activeVideos === 'function' ? activeVideos() : []);
  const healthy = list.filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed);
  if (!healthy.length) { revealOverviewCurtain(); return; }
  const allDecoded = healthy.every(v => !v.seeking && !v.dataset.positioning && v.readyState >= 2);
  if (allDecoded && (!wantedPlay || overviewPosition === null)) {
    revealOverviewCurtain();
    return;
  }
  // Hard safety guard: never keep the curtain up indefinitely if one camera stalls on a slow link.
  const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
  if (overviewCurtainSince && now - overviewCurtainSince > 6000 && healthy.some(v => v.readyState >= 2)) {
    revealOverviewCurtain();
  }
}

/* === 30-player-ui.js === */
function syncOverview(videos) {
  // Keep healthy buffering cameras synchronized together, while excluding terminal failures
  // so one failed camera never permanently freezes the remaining three views.
  const playing = videos.filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed);
  if (!playing.length) {
    if (typeof revealOverviewCurtain === 'function') revealOverviewCurtain();
    return true;
  }
  // When the browser hides the tab it suspends muted video decoding (readyState drops to 2)
  // and throttles timers. Avoid thrashing holdOverview() while hidden so MSE read-ahead keeps
  // running cleanly; visibilitychange will re-sync immediately on return to foreground.
  if (typeof document !== 'undefined' && document.hidden) return overviewPosition === null;
  const times = playing.map(v => v.currentTime);
  const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
  const nativeReady = v => {
    if (v.readyState >= 3) {
      v._nativeFresh = false;
      v._nativeFreshUntil = 0;
      return true;
    }
    if (v.readyState < 2) return false;
    if (Number.isFinite(v.duration) && v.duration - v.currentTime <= .08) return true;
    // iOS Safari: match pre-VPU 54ca5a3 behavior (strict readyState >= 3) so seeking never
    // starts prematurely on a partial peek buffer and loops back-and-forth via holdOverview().
    if (typeof IS_IOS !== 'undefined' && IS_IOS) return false;
    const lead = typeof nativeBufferedLead === 'function' ? nativeBufferedLead(v) : 0;
    const atEndBuf = typeof nativeBufferedToEnd === 'function' && nativeBufferedToEnd(v);
    if (v._nativeFresh) {
      if (v._nativeFreshUntil && now >= v._nativeFreshUntil) {
        v._nativeFresh = false;
        v._nativeFreshUntil = 0;
      } else if (atEndBuf || lead >= (v._nativeFreshUntil ? 0.3 : 0.6)) {
        return true;
      }
    }
    // Let recoverNativeStall() nudge a stuck Chrome rs=2 video into rs>=3 while paused first.
    const nudged = !!(v._nativeNudgeAt && now - v._nativeNudgeAt >= 800);
    if (nudged && atEndBuf) return true;
    return nudged && lead >= 1.0;
  };
  const mseReady = v => {
    if (!hasPreviewLead(v)) return false;
    if (v.readyState >= 2) return true;
    // Re-attached Chromium MSE <video> can stay suspended at readyState=1 while paused even
    // when the target range is already buffered; letting tryPlay() run wakes the decoder.
    return v.readyState === 1 && !!(v._unparkedAt && now - v._unparkedAt < 3000);
  };
  // Active-playback hysteresis for MSE/HLS overview (especially 4-6 cam iOS origHls):
  // when already playing smoothly (overviewPosition === null) at readyState >= 3, do NOT
  // slam holdOverview() and seek backwards merely because forward buffer dipped under previewLead
  // (e.g. 0.4s remaining while the next 1.5s segment is finishing); only hold if actually near dry (<0.12s).
  const msePlayingOk = v => {
    if (mseReady(v)) return true;
    if (v.readyState >= 3 && typeof hasBufferedTime === 'function' && v.buffered && v.buffered.length) {
      const clipEnd = (typeof currentClip === 'function' && currentClip()?.length) || Infinity;
      const end = Math.min(Number.isFinite(v.duration) && v.duration > 0 ? v.duration : Infinity, clipEnd);
      const through = Math.max(v.currentTime, Math.min(v.currentTime + 0.12, end - 0.08));
      return hasBufferedTime(v, v.currentTime, through);
    }
    return false;
  };
  // Track iOS WebKit AVPlayer phantom-seeking bug: a re-attached native <video> can finish
  // seeking (readyState=4, currentTime==target, full buffer) yet leave v.seeking===true forever.
  for (const v of playing) {
    if (v.seeking) {
      if (!v._seekingSince) v._seekingSince = now;
    } else {
      v._seekingSince = 0;
    }
  }
  const phantomSeeking = v => {
    if (!v.seeking || v._deferSeek || v.readyState < 3 || !v._seekingSince || now - v._seekingSince < 750) return false;
    const refPos = overviewPosition !== null ? bufferedPosition(v, overviewPosition) : (typeof clipOffset === 'number' ? clipOffset : v.currentTime);
    if (Math.abs(v.currentTime - refPos) > 0.15) return false;
    return v.dataset.mse ? hasPreviewLead(v, refPos) : (typeof hasBufferedTime !== 'function' || hasBufferedTime(v, refPos));
  };
  const effSeeking = v => !!(v._deferSeek || (v.seeking && !phantomSeeking(v)));
  const needsHold = v => v.paused || effSeeking(v) || v.dataset.positioning || v.dataset.startBuffer ||
    (v.dataset.mse ? (overviewPosition === null ? !msePlayingOk(v) : !mseReady(v)) : !nativeReady(v));
  const rateNow = Math.max(1, typeof baseRate === 'number' ? baseRate : 1);
  const driftLimit = Math.max(0.45, 0.35 * rateNow);
  if (playing.some(needsHold) || Math.max(...times) - Math.min(...times) > driftLimit) holdOverview();
  if (overviewPosition === null) {
    if (typeof maybeRevealOverview === 'function') maybeRevealOverview(videos);
    return true;
  }
  for (const v of playing) {
    if (v._deferSeek) continue;
    const target = bufferedPosition(v, overviewPosition);
    if (v.readyState >= 1 && !v.dataset.positioning && !v.seeking &&
        (Math.abs(v.currentTime - target) > .04 || v.currentTime < target && target !== overviewPosition)) {
      v.dataset.seekTarget = String(target);
      v.dataset.appSeek = String(target);
      v.currentTime = target;
    } else if (v.seeking && v.readyState >= 3 && v._seekingSince && now - v._seekingSince >= 350 &&
        (!v._seekNudgeAt || v._seekNudgeAt < v._seekingSince) && Math.abs(v.currentTime - target) <= 0.15) {
      v._seekNudgeAt = now;
      const dur = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : 0;
      const nudged = dur ? Math.min(Math.max(0, dur - 0.02), target + 0.01) : target + 0.01;
      if (typeof setVideoTime === 'function') setVideoTime(v, nudged);
      else v.currentTime = nudged;
    } else if (!v.dataset.mse && typeof recoverNativeStall === 'function') {
      recoverNativeStall(v, now, true);
    }
  }
  if (playing.some(v => effSeeking(v) || v.dataset.positioning ||
      (v.dataset.mse ? !mseReady(v) : (v.readyState < 2 || !nativeReady(v))))) {
    if (typeof maybeRevealOverview === 'function') maybeRevealOverview(videos);
    return false;
  }
  overviewPosition = null;
  if (typeof revealOverviewCurtain === 'function') revealOverviewCurtain();
  resetPlaybackClock();
  playing.forEach(v => {
    if (!v.dataset.mse && v.readyState === 2 && !(typeof IS_IOS !== 'undefined' && IS_IOS)) {
      if (v._nativeFresh) {
        if (!v._nativeFreshUntil) v._nativeFreshUntil = now + 2000;
      } else if (!v._nativeNudgeAt || now - v._nativeNudgeAt >= 1500) {
        v._nativeNudgeAt = now;
        const dur = Number.isFinite(v.duration) ? v.duration : 0;
        const nudge = dur ? Math.min(Math.max(0, dur - 0.02), v.currentTime + 0.005) : v.currentTime + 0.005;
        if (typeof setVideoTime === 'function') setVideoTime(v, nudge);
        else v.currentTime = nudge;
      }
    } else if (v.dataset.mse && v.readyState === 2 && !v.seeking && !v.dataset.positioning &&
        v._mseWakeUntil && now >= v._mseWakeUntil && (!v._mseNudgeAt || now - v._mseNudgeAt >= 1500) &&
        typeof hasPreviewLead === 'function' && hasPreviewLead(v)) {
      v._mseNudgeAt = now;
      const dur = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : 0;
      const nudge = dur ? Math.min(Math.max(0, dur - 0.02), v.currentTime + 0.015) : v.currentTime + 0.015;
      if (typeof setVideoTime === 'function') setVideoTime(v, nudge);
      else v.currentTime = nudge;
    }
    tryPlay(v, true);
  });
  return true;
}

function isWeChatBrowser() {
  return typeof navigator !== 'undefined' && /MicroMessenger/i.test(navigator.userAgent || '');
}

function wechatKickPlay(cb) {
  if (!isWeChatBrowser() || typeof cb !== 'function') return;
  const invoke = () => {
    let called = false;
    const once = () => { if (!called) { called = true; cb(); } };
    try {
      const bridge = typeof window !== 'undefined' && window.WeixinJSBridge;
      if (bridge && typeof bridge.invoke === 'function') {
        bridge.invoke('getNetworkType', {}, once);
        setTimeout(once, 300);
        return;
      }
    } catch (e) {}
    once();
  };
  if (typeof window !== 'undefined' && window.WeixinJSBridge && typeof window.WeixinJSBridge.invoke === 'function') {
    invoke();
  } else if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    let fired = false;
    const onReady = () => { if (!fired) { fired = true; invoke(); } };
    document.addEventListener('WeixinJSBridgeReady', onReady, {once: true});
    setTimeout(onReady, 800);
  } else {
    invoke();
  }
}

function clearPlayWatch(v, invalidate = false) {
  if (!v) return;
  if (invalidate) v._playGen = (v._playGen || 0) + 1;
  if (v._playWatch) { clearTimeout(v._playWatch); v._playWatch = null; }
  if (v._loadWatch) { clearTimeout(v._loadWatch); v._loadWatch = null; }
  v._decodeWaitSince = 0;
  if (v.dataset) delete v.dataset.playPending;
}

function isTeslaRenderLockPlatform() {
  const nav = typeof navigator !== 'undefined' ? navigator : null;
  if (!nav) return false;
  const ua = String(nav.userAgent || '');
  const plat = String(nav.platform || '');
  if (/Tesla|QtCarBrowser/i.test(ua)) return true;
  return !/Android/i.test(ua) && /Linux/i.test(ua + ' ' + plat);
}

function resetVideoRenderGuard(videos = null) {
  const list = videos || (typeof activeVideos === 'function' ? activeVideos() : []);
  for (const v of list) {
    if (v) v._renderGuard = null;
  }
}

function clearDriveVideoLock() {
  const mask = typeof byId === 'function' ? byId('parkmask') : null;
  if (mask && mask.classList) mask.classList.remove('show');
  resetVideoRenderGuard();
}

function showDriveVideoLock() {
  if (typeof revealOverviewCurtain === 'function') revealOverviewCurtain();
  pauseAll(false);
  activeVideos().forEach(v => {
    v._renderGuard = null;
    const status = v.parentElement?.querySelector?.('.cload');
    if (status && !v.dataset.outside && !v.dataset.loadFailed && !v.error) status.hidden = true;
  });
  const start = typeof byId === 'function' ? byId('startmask') : null;
  if (start && start.classList) start.classList.remove('show');
  const park = typeof byId === 'function' ? byId('parkmask') : null;
  if (park && park.classList) park.classList.add('show');
  if (typeof cameraBar === 'function') cameraBar();
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
  if (typeof updateControls === 'function') updateControls();
  try {
    if (typeof window !== 'undefined' && window.__sentryDiag && typeof window.__sentryDiag.log === 'function') {
      window.__sentryDiag.log('INFO', 'park_lock', 'video render blocked by browser (non-P gear)');
    }
  } catch (e) {}
}

function checkDriveVideoLock(advancing, now) {
  if (!wantedPlay || !advancing || !advancing.length) return false;
  if (!isTeslaRenderLockPlatform()) return false;
  if (typeof document !== 'undefined' && document.hidden) return false;
  const candidates = advancing.filter(v =>
    v && !v.paused && !v.ended && !v.seeking && !v.dataset?.positioning &&
    v.readyState >= 3 && typeof v.getVideoPlaybackQuality === 'function'
  );
  if (!candidates.length) return false;
  let allLocked = true;
  for (const v of candidates) {
    let q = null;
    try { q = v.getVideoPlaybackQuality(); } catch (e) { q = null; }
    if (!q) { allLocked = false; continue; }
    const tot = Number(q.totalVideoFrames) || 0;
    const drp = Number(q.droppedVideoFrames) || 0;
    const ren = Math.max(0, tot - drp);
    const curT = Number(v.currentTime) || 0;
    let st = v._renderGuard;
    const dtJump = st ? curT - st.lastTime : 0;
    const maxStep = st ? Math.max(2.0, ((now - st.lastNow) / 1000) * 6) : 2.0;
    if (!st || tot < st.lastTot || dtJump < -0.05 || dtJump > maxStep || now - st.lastNow > 1500) {
      v._renderGuard = { maxRen: ren, baseTotal: tot, baseTime: curT, baseNow: now, lastTot: tot, lastTime: curT, lastNow: now };
      allLocked = false;
      continue;
    }
    st.lastTot = tot;
    st.lastTime = curT;
    st.lastNow = now;
    if (ren > st.maxRen + 1) {
      st.maxRen = ren;
      st.baseTotal = tot;
      st.baseTime = curT;
      st.baseNow = now;
      allLocked = false;
      continue;
    }
    const dWall = now - st.baseNow;
    const dTime = curT - st.baseTime;
    const dTot = tot - st.baseTotal;
    if (!(dWall >= 1200 && dTime >= 0.85 && dTot >= 20)) {
      allLocked = false;
    }
  }
  if (!allLocked) return false;
  showDriveVideoLock();
  return true;
}

function showAutoplayFallback() {
  if (!wantedPlay) return;
  if (typeof revealOverviewCurtain === 'function') revealOverviewCurtain();
  pauseAll(true);
  activeVideos().forEach(v => {
    const status = v.parentElement?.querySelector?.('.cload');
    if (status && !v.dataset.outside && !v.dataset.loadFailed && !v.error) status.hidden = true;
  });
  const park = byId('parkmask');
  if (park) park.classList.remove('show');
  const mask = byId('startmask');
  if (mask) mask.classList.add('show');
  if (typeof cameraBar === 'function') cameraBar();
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
}

function tryPlay(v, synchronized = false) {
  if (!wantedPlay || (camSel === 'all' && synchronized !== true) || v.ended || v.error || v.dataset.loadFailed ||
      v.dataset.outside || (!v.getAttribute('src') && !v._hls)) return;
  if (v.dataset.startBuffer) {
    const leadReady = !v.seeking && !v.dataset.positioning && hasPreviewLead(v);
    if (!previewReadyToPlay(v)) {
      if (v.dataset.mse && leadReady && v.readyState === 1) {
        const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
        if (!v._decodeWaitSince) v._decodeWaitSince = now;
        if (now - v._decodeWaitSince < 1200) {
          const status = v.parentElement?.querySelector?.('.cload');
          if (status) status.hidden = false;
          if (typeof syncStageBuffering === 'function') syncStageBuffering();
          return;
        }
      } else {
        v._decodeWaitSince = 0;
        const status = v.parentElement?.querySelector?.('.cload');
        if (status) status.hidden = false;
        if (typeof syncStageBuffering === 'function') syncStageBuffering();
        return;
      }
    }
    v._decodeWaitSince = 0;
    delete v.dataset.startBuffer;
    if (curQ === '720p') v.dataset.previewLead = String(PREVIEW_HD_RECOVERY_SECONDS);
  }
  if (v.dataset.playPending && !v.paused) {
    clearPlayWatch(v);
    return;
  }
  if (v.dataset.playPending) return;
  const playGen = (v._playGen || 0) + 1;
  v._playGen = playGen;
  v.dataset.playPending = '1';
  const hideLoadingIfReady = () => {
    const status = v.parentElement?.querySelector?.('.cload');
    if (status && !v.dataset.outside && !v.dataset.startBuffer && !v.dataset.loadFailed && !v.error &&
        v.readyState >= 2) {
      status.hidden = true;
    }
    if (typeof syncStageBuffering === 'function') syncStageBuffering();
  };
  const handleBlocked = (fromReject = false) => {
    if (v._playGen !== playGen || !v.isConnected || !wantedPlay ||
        (!fromReject && (!v.paused || (camSel === 'all' && overviewPosition !== null)))) return;
    clearPlayWatch(v);
    if (typeof isWeChatBrowser === 'function' && isWeChatBrowser() && !v.dataset.wxRetried) {
      v.dataset.wxRetried = '1';
      wechatKickPlay(() => {
        if (!v.isConnected || !wantedPlay || !v.paused || v.ended || v.error || v.dataset.loadFailed) return;
        if (v.readyState === 0 && !v.dataset.mse) { try { v.load(); } catch (e) {} }
        tryPlay(v, synchronized);
      });
      return;
    }
    if (typeof showAutoplayFallback === 'function') showAutoplayFallback();
    else { pauseAll(); byId('startmask').classList.add('show'); }
  };
  const scheduleWatch = (delay, waited) => {
    if (v._playWatch) clearTimeout(v._playWatch);
    v._playWatch = setTimeout(() => {
      v._playWatch = null;
      if (v._playGen !== playGen) return;
      if (!v.isConnected || !wantedPlay || !v.paused || v.ended || v.error || v.dataset.loadFailed) {
        delete v.dataset.playPending;
        if (!v.paused) hideLoadingIfReady();
        return;
      }
      if (v.seeking) {
        if (waited < 6000) scheduleWatch(1000, waited + delay);
        else delete v.dataset.playPending;
        return;
      }
      if (v.readyState >= 2) {
        handleBlocked(false);
        return;
      }
      if (v.networkState === 2) {
        if (waited < 15000) scheduleWatch(1200, waited + delay);
        else delete v.dataset.playPending;
        return;
      }
      if (waited + delay < 1800) {
        scheduleWatch(600, waited + delay);
        return;
      }
      handleBlocked(false);
    }, delay);
  };
  if (v.dataset.mse && v.readyState < 3 && !v.seeking && !v.dataset.positioning &&
      typeof hasPreviewLead === 'function' && hasPreviewLead(v)) {
    const nowWake = typeof performance !== 'undefined' ? performance.now() : Date.now();
    if (!v._mseWakeUntil || nowWake >= v._mseWakeUntil) v._mseWakeUntil = nowWake + 1200;
  }
  let play;
  try {
    play = v.play();
  } catch (e) {
    delete v.dataset.playPending;
    if (e && e.name === 'NotAllowedError') handleBlocked(true);
    return;
  }
  if (play && typeof play.then === 'function') {
    scheduleWatch(1200, 0);
    play.then(() => {
      if (v._playGen !== playGen) return;
      clearPlayWatch(v);
      if (!v.isConnected || !wantedPlay) return;
      if (!v.paused) {
        delete v.dataset.wxRetried;
        hideLoadingIfReady();
      } else if (v.readyState >= 2 && !v.seeking) {
        handleBlocked(false);
      }
    }, e => {
      if (v._playGen !== playGen) return;
      clearPlayWatch(v);
      if (!v.isConnected || !wantedPlay) return;
      if (e && e.name === 'NotAllowedError') {
        handleBlocked(true);
        return;
      }
      if (v.dataset.mse) {
        v.dataset.startBuffer = '1';
      } else if (v.paused) {
        v._playWatch = setTimeout(() => {
          v._playWatch = null;
          if (v._playGen === playGen && v.isConnected && wantedPlay && v.paused && !v.error && !v.dataset.loadFailed) {
            tryPlay(v, synchronized);
          }
        }, 150);
      }
    });
  } else {
    delete v.dataset.playPending;
    if (!v.paused) hideLoadingIfReady();
  }
}

function retryCamera(cam) {
  if (!curClips.length) return;
  const grid = byId('vgrid');
  const cell = [...grid.children].find(el => el.dataset.cam === cam);
  if (camSel !== 'all' || !cell) {
    showClip(curClipIx, playbackOffset());
    return;
  }
  const oldVideo = cell.querySelector('video');
  if (oldVideo) { oldVideo.onerror = oldVideo.onended = null; releaseVideo(oldVideo); }
  const group = currentClip();
  const file = group.vids.find(v => v.cam === cam);
  const offset = playbackOffset();
  const replacement = mountCell(cam, file, null, offset, renderId, true);
  cell.replaceWith(replacement);
  if (wantedPlay && file) {
    overviewPosition = offset;
    activeVideos().forEach(v => v.pause());
  }
  updateBufferedTimeline();
  layoutPlayer();
  updateDemand();
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
}

function mountCell(cam, file, prepared, offset, generation, seekStartup = false, reused = null) {
  const cell = document.createElement('div');
  cell.className = 'vcell';
  cell.dataset.cam = cam;
  const label = document.createElement('span'), status = document.createElement('div');
  label.className = 'clabel'; label.textContent = camLabel(cam);
  status.className = 'cload';
  cell.append(label, status);
  cell.onclick = e => {
    if (typeof shouldIgnoreStageToggleClick === 'function' && shouldIgnoreStageToggleClick(e)) return;
    if (camSel === 'all') {
      setCam(cam);
    } else if (typeof allCameras !== 'undefined' && allCameras.length > 1) {
      setCam('all');
    }
  };
  if (!file || (file.duration > 0 && offset >= file.duration)) {
    status.hidden = true;
    return cell;
  }
  const v = reused || prepared || makeVideo();
  v.dataset.cam = cam;
  v.dataset.fileUrl = file.url;
  v.dataset.quality = curQ;
  if (seekStartup) v.dataset.previewLead = String(previewLeadForQuality());
  if (!reused) {
    v.dataset.seekTarget = String(offset);
    v.dataset.positioning = '1';
  }
  cell.prepend(v);
  status.classList.add('buffering');
  status.textContent = '缓冲中…';
  if (typeof markCellFrameState === 'function') {
    markCellFrameState(v, !!(v.readyState >= 2 && !v.seeking && !v.dataset.positioning), cell);
  }
  if (!reused) {
    const controller = new AbortController();
    v._streamAbort = controller;
    for (const type of ['progress', 'loadedmetadata', 'emptied', 'error']) {
      v.addEventListener(type, updateBufferedTimeline);
    }
  }
  const signal = v._streamAbort ? v._streamAbort.signal : clipRequest.signal;
  const position = () => {
    if (v._renderId !== renderId) return;
    const length = videoDuration(v);
    if (length) {
      const group = currentClip();
      if (!videoDuration(file)) {
        file.duration = length;
        arrangeTimeline(curClips, group);
        drawTimeline();
      }
      // A pending camera may have been scrubbed backwards since it was mounted,
      // or a late live camera may arrive while healthy peers have advanced past the last tick.
      const pos = Math.min(playbackOffset(), Math.max(0, length - 0.001));
      if (Math.abs(v.currentTime - pos) > (v._hls ? 0.08 : 0.025)) setVideoTime(v, pos);
    }
    delete v.dataset.positioning;
    if (!v.seeking && v.readyState >= 2 && !v.error && !v.dataset.loadFailed &&
        typeof markCellFrameState === 'function') {
      markCellFrameState(v, true, cell);
    }
    v.playbackRate = baseRate;
    layoutPlayer();
    if (wantedPlay) tryPlay(v);
    if (typeof syncStageBuffering === 'function') syncStageBuffering();
  };
  v._renderId = generation;
  if (!reused) {
    v.addEventListener('loadedmetadata', position, {once: true});
    // 兼容 iPhone 单路原生全屏 (webkitEnterFullscreen) / 画中画内直接拖动原生进度条或暂停播放
    v.addEventListener('seeking', () => {
      if (v._renderId !== renderId || v.dataset.positioning) return;
      if (v.dataset.appSeek !== undefined) {
        if (Math.abs(v.currentTime - Number(v.dataset.appSeek)) <= 0.25) return;
        delete v.dataset.appSeek;
      }
      v.dataset.seekTarget = String(v.currentTime);
      v.dataset.seekRevision = String((Number(v.dataset.seekRevision) || 0) + 1);
      if (camSel !== 'all') {
        clipOffset = Math.max(0, v.currentTime);
        atEnd = false;
        lastTick = performance.now();
        videoTimes.set(v, v.currentTime);
        updateControls();
        updateHud(clipOffset);
      }
    });
    v.addEventListener('seeked', () => {
      delete v.dataset.appSeek;
      if (v._renderId !== renderId) return;
      if (!v.seeking && !v.dataset.positioning && v.readyState >= 2 && !v.error && !v.dataset.loadFailed &&
          typeof markCellFrameState === 'function') {
        markCellFrameState(v, true, v.parentElement || cell);
      }
      if (!wantedPlay && v._hls && typeof syncHlsFairness === 'function') syncHlsFairness();
      if (wantedPlay) {
        if (camSel === 'all' && (v.dataset.origHls || overviewPosition !== null) && typeof syncOverview === 'function') {
          syncOverview(activeVideos());
        } else if (v.dataset.origHls && v.dataset.startBuffer && typeof tryPlay === 'function') {
          tryPlay(v);
        }
      }
      if (typeof syncStageBuffering === 'function') syncStageBuffering();
      if (camSel === 'all' && typeof maybeRevealOverview === 'function') maybeRevealOverview();
      if (!v.webkitDisplayingFullscreen || camSel === 'all') return;
      clipOffset = Math.max(0, v.currentTime);
      atEnd = false;
      lastTick = performance.now();
      videoTimes.set(v, v.currentTime);
      updateControls();
      updateHud(clipOffset);
    });
    v.addEventListener('pause', () => {
      if (v._renderId !== renderId || !v.webkitDisplayingFullscreen || v.seeking || v.ended || v.dataset.startBuffer) return;
      wantedPlay = false;
      clipOffset = Math.max(0, v.currentTime);
      updateControls();
    });
    v.addEventListener('play', () => {
      if (v._renderId !== renderId || !v.webkitDisplayingFullscreen) return;
      wantedPlay = true;
      atEnd = false;
      lastTick = performance.now();
      updateControls();
    });
    v.addEventListener('webkitendfullscreen', () => {
      if (v._renderId !== renderId) return;
      delete v.dataset.appSeek;
      if (camSel !== 'all') {
        clipOffset = Math.min(currentClip()?.length || v.currentTime, Math.max(0, v.currentTime));
        videoTimes.set(v, v.currentTime);
        if (!v.dataset.startBuffer) wantedPlay = !v.paused && !v.ended;
        updateControls();
        updateHud(clipOffset);
      }
      layoutPlayer();
    });
  }
  const clearBufDelay = () => {
    if (v._bufShowTimer) { clearTimeout(v._bufShowTimer); v._bufShowTimer = null; }
  };
  v.onloadeddata = v.oncanplay = () => {
    if (v._renderId !== renderId || v._parked) return;
    clearBufDelay();
    if (v._loadWatch) { clearTimeout(v._loadWatch); v._loadWatch = null; }
    if (!v.seeking && !v.dataset.positioning && v.readyState >= 2 && !v.error && !v.dataset.loadFailed &&
        typeof markCellFrameState === 'function') {
      markCellFrameState(v, true, cell);
    }
    if (!v.dataset.outside && (!v.dataset.startBuffer || !wantedPlay)) status.hidden = true;
    if (typeof syncStageBuffering === 'function') syncStageBuffering();
    if (camSel === 'all' && typeof maybeRevealOverview === 'function') maybeRevealOverview();
    if (!v.dataset.mse && wantedPlay && camSel !== 'all' && v.paused && !v.ended &&
        !v.dataset.positioning && !v.dataset.playPending) {
      tryPlay(v);
    }
  };
  v.onplaying = () => {
    if (v._renderId !== renderId || v._parked) return;
    clearBufDelay();
    v._mseWakeUntil = 0;
    v._mseNudgeAt = 0;
    if (typeof clearPlayWatch === 'function') clearPlayWatch(v);
    delete v.dataset.wxRetried;
    if (typeof markCellFrameState === 'function') markCellFrameState(v, true, cell);
    if (!v.dataset.outside && (!v.dataset.startBuffer || !wantedPlay)) status.hidden = true;
    if (typeof syncStageBuffering === 'function') syncStageBuffering();
    if (camSel === 'all' && typeof maybeRevealOverview === 'function') maybeRevealOverview();
  };
  v.onwaiting = () => {
    // A queued waiting event can arrive after decoding recovered or the clip changed.
    if (v._renderId !== renderId || v._parked || !wantedPlay || v.readyState >= 3) return;
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
    if (!v.dataset.mse && v._nativeFresh) {
      const lead = typeof nativeBufferedLead === 'function' ? nativeBufferedLead(v) : 0;
      const atEndBuf = typeof nativeBufferedToEnd === 'function' && nativeBufferedToEnd(v);
      if ((!v._nativeFreshUntil || now < v._nativeFreshUntil) && (atEndBuf || lead >= 0.25)) {
        return;
      }
    }
    // Chromium fires a spec waiting event when play() starts an MSE/HLS video at readyState=2
    // even with seconds already buffered ahead; pausing immediately creates a syncOverview livelock.
    if (v.dataset.mse && !v.seeking && !v.dataset.positioning && v._mseWakeUntil && now < v._mseWakeUntil) {
      const lead = typeof hlsBufferedLead === 'function' ? hlsBufferedLead(v) : 0;
      const hasBuf = lead >= 0.8 || (typeof hasPreviewLead === 'function' && hasPreviewLead(v));
      if (hasBuf) return;
    }
    clearBufDelay();
    v._nativeFresh = false;
    v._nativeFreshUntil = 0;
    if (camSel === 'all') holdOverview();
    if (v.dataset.startBuffer || (v.dataset.mse && v.seeking)) return;
    status.textContent = '缓冲中…'; status.hidden = false;
    if (v.dataset.mse) {
      if (typeof clearPlayWatch === 'function') clearPlayWatch(v, true);
      v.dataset.startBuffer = '1';
      v.pause();
    }
    if (typeof syncStageBuffering === 'function') syncStageBuffering();
  };
  v.onended = () => {
    if (v._renderId !== renderId || v._parked) return;
    clearBufDelay();
    status.hidden = true;
    if (typeof syncStageBuffering === 'function') syncStageBuffering();
    tick();
  };
  const failed = () => {
    if (v._renderId !== renderId) return;
    clearBufDelay();
    v.dataset.loadFailed = '1';
    cell.classList?.remove?.('is-cold');
    cell.querySelector?.('canvas.hold')?.remove();
    updateBufferedTimeline();
    status.classList.remove('buffering');
    status.hidden = false;
    status.textContent = curQ === 'orig' ? '画面加载失败' : curQ + ' 暂不可用';
    const retry = document.createElement('button'); retry.textContent = '重试';
    retry.onclick = e => { e.stopPropagation(); retryCamera(cam); };
    status.append(retry);
    if (curQ !== 'orig') {
      const original = document.createElement('button'); original.textContent = '播放原画';
      original.onclick = e => { e.stopPropagation(); setQuality('orig'); };
      status.append(original);
    }
    if (typeof syncStageBuffering === 'function') syncStageBuffering();
    if (camSel === 'all' && typeof maybeRevealOverview === 'function') maybeRevealOverview();
  };
  v.onerror = failed;
  v._onStreamFail = failed;
  const armSourceStart = () => {
    if (v._renderId !== renderId || v._parked || signal.aborted || !wantedPlay) return;
    if (!v.dataset.mse && typeof isWeChatBrowser === 'function' && isWeChatBrowser()) {
      wechatKickPlay(() => {
        if (v._renderId !== renderId || v._parked || signal.aborted || !wantedPlay || !v.isConnected || v.error || v.dataset.loadFailed) return;
        if (v.readyState === 0) { try { v.load(); } catch (e) {} }
        if (camSel !== 'all' && v.paused) tryPlay(v);
      });
    }
    if (v._loadWatch) clearTimeout(v._loadWatch);
    v._loadWatch = setTimeout(() => {
      v._loadWatch = null;
      if (v._renderId !== renderId || v._parked || signal.aborted || !wantedPlay || !v.isConnected || v.error || v.dataset.loadFailed) return;
      // MSE 切片模式下由 previewStream() 主动 fetch 驱动缓冲, 转码首帧超过 2s 时不可误判为自动播放被拦截
      if (v.dataset.mse && v.dataset.startBuffer) return;
      if (v.readyState < 2 && v.paused && v.networkState !== 2 && !v.dataset.playPending) {
        if (camSel === 'all') {
          if (overviewPosition !== null && !v.dataset.mse && v.readyState >= 1) return;
          if (typeof showAutoplayFallback === 'function') showAutoplayFallback();
        } else {
          tryPlay(v);
        }
      }
    }, v.dataset.mse ? 2000 : 1500);
  };
  if (reused) {
    if (typeof clearPlayWatch === 'function') clearPlayWatch(v, true);
    v.playbackRate = baseRate;
    if (v._hls && v._hls.config) {
      const isOv = camSel === 'all';
      if (v.dataset.origHls) {
        v._hls.config.maxBufferLength = isOv ? 8 : 16;
        v._hls.config.maxMaxBufferLength = isOv ? 14 : 28;
        v._hls.config.maxBufferSize = isOv ? 16 * 1000 * 1000 : 32 * 1000 * 1000;
        v.dataset.previewLead = String(typeof previewLeadForQuality === 'function' ? previewLeadForQuality('orig') : (isOv ? 1.8 : 0.55));
      } else {
        const sdAhead = typeof PREVIEW_READ_AHEAD_SECONDS === 'number' ? PREVIEW_READ_AHEAD_SECONDS : 35;
        const hdAhead = typeof PREVIEW_HD_READ_AHEAD_SECONDS === 'number' ? PREVIEW_HD_READ_AHEAD_SECONDS : 24;
        v._hls.config.maxBufferLength = isOv ? (curQ === '720p' ? 12 : 16) : (curQ === '720p' ? hdAhead : sdAhead);
        v._hls.config.maxMaxBufferLength = isOv ? 24 : 45;
        v._hls.config.maxBufferSize = isOv ? 12 * 1000 * 1000 : 30 * 1000 * 1000;
      }
    }
    status.hidden = v.readyState >= 2 && (!v.dataset.startBuffer || !wantedPlay);
    if (camSel === 'all' && wantedPlay) v.pause();
  } else if (prepared) {
    if (v.readyState >= 1) { v.removeEventListener('loadedmetadata', position); position(); }
    status.hidden = v.readyState >= 2;
  } else if (curQ === 'orig') {
    if (typeof IS_IOS !== 'undefined' && IS_IOS && typeof origHlsStream === 'function') {
      const streamFailed = () => { if (v._onStreamFail) v._onStreamFail(); };
      const url = origHlsStream(v, file, offset, signal, streamFailed);
      if (url === '__hls__') {
        setTimeout(armSourceStart, 0);
      } else if (url) {
        v.src = url;
        setTimeout(armSourceStart, 0);
      }
    } else {
      v._nativeFresh = true;
      v._nativeFreshUntil = 0;
      status.hidden = true;
      v._bufShowTimer = setTimeout(() => {
        v._bufShowTimer = null;
        if (generation === renderId && !v.dataset.outside && !v.dataset.loadFailed && !v.error && v.readyState < 2) {
          status.hidden = false;
          if (typeof syncStageBuffering === 'function') syncStageBuffering();
        }
      }, 800);
      v.src = file.url + '?watch=' + watchId;
      setTimeout(armSourceStart, 0);
    }
  } else {
    const streamFailed = () => { if (v._onStreamFail) v._onStreamFail(); };
    const resolve = async () => {
      try {
        const openParts = usesPreviewParts(file) ? (seconds, quality, codec, mime) => previewStream(v, file, seconds, quality, signal, streamFailed, codec, mime) : null;
        const url = await readySource(file, curQ, signal, openParts);
        if (signal.aborted) return;
        if (url === '__hls__') { setTimeout(armSourceStart, 0); }
        else if (url) { v.src = url; setTimeout(armSourceStart, 0); }
        else setTimeout(() => { if (!signal.aborted) resolve(); }, 1500);
      } catch (e) { if (!signal.aborted) streamFailed(); }
    };
    resolve();
  }
  return cell;
}

function clearParkedVideos(exceptSet = null) {
  const parked = showClip._parked;
  if (parked) {
    showClip._parked = null;
    for (const v of parked.videos.values()) {
      if (exceptSet && exceptSet.has(v)) continue;
      v._parked = false;
      v.onerror = v.onended = null;
      releaseVideo(v);
    }
  }
  const grid = typeof byId === 'function' ? byId('vgrid') : null;
  if (grid && grid.children) {
    for (const cell of [...grid.children]) {
      if (!cell || !cell.classList || !cell.classList.contains || !cell.classList.contains('is-parked')) continue;
      const v = cell.querySelector ? cell.querySelector('video') : null;
      if (v && (!exceptSet || !exceptSet.has(v))) {
        v._parked = false;
        v.onerror = v.onended = null;
        releaseVideo(v);
      }
      cell.remove?.();
    }
  }
}

function showClip(ix, offset, continuous = false, seekStartup = false, reuseExisting = false) {
  if (clipRequest) clipRequest.abort();
  clipRequest = new AbortController();
  if (curQ === 'orig' && typeof gapRequest !== 'undefined' && gapRequest) {
    gapRequest.abort();
    gapRequest = null;
    if (typeof gapSignature !== 'undefined') gapSignature = '';
    if (typeof scheduleGapEvidence === 'function') scheduleGapEvidence(2500, 8000);
  }
  const generation = ++renderId;
  if (typeof seekGen === 'number') seekGen += 1;
  const previousIx = curClipIx;
  if (typeof liveMode !== 'undefined' && !liveMode && typeof resolvePlayableTarget === 'function') {
    const resolved = resolvePlayableTarget(ix, offset, 1);
    if (resolved) { ix = resolved.ix; offset = resolved.offset; }
  }
  const group = curClips[ix];
  const eventName = group.event.trip || group.event.name;
  if (!cur || (cur.trip || cur.name) !== eventName) {
    byId('watch-items').querySelectorAll('button').forEach(b => b.classList.toggle('selected', b.dataset.event === eventName));
  }
  curClipIx = ix; cur = group.event; clipOffset = offset; atEnd = false;
  if (typeof libraryCat !== 'undefined' && libraryCat === 'RecentClips' && typeof liveMode !== 'undefined' && !liveMode && group.event) {
    const liveItem = (typeof data !== 'undefined' && data.RecentClips || []).find(e => e.name === group.event.name) || group.event;
    const inArc = typeof liveItem.in_archive === 'boolean'
      ? liveItem.in_archive
      : (group.vids || []).some(v => v.source === 'archive');
    if (typeof playerRecording !== 'undefined' && (!playerRecording || playerRecording.cat !== 'RecentClips' || playerRecording.name !== group.event.name)) {
      playerRecording = {
        cat: 'RecentClips',
        name: group.event.name,
        clips: [group.event.name],
        locked: !!liveItem.locked,
        lock_unknown: !!liveItem.lock_unknown,
        in_archive: inArc,
        label: evTime(group.event),
      };
      const pt = byId('ptitle');
      if (pt) pt.textContent = playerRecording.label;
      if (typeof updateRecordingActions === 'function') updateRecordingActions();
    }
  }
  if (typeof stopLiveWaitPoll === 'function') stopLiveWaitPoll();
  if (typeof liveMode !== 'undefined' && liveMode && typeof syncLiveStream === 'function') syncLiveStream();
  resetPlaybackClock();
  overviewPosition = camSel === 'all' ? offset : null;
  lastTick = performance.now();
  const grid = byId('vgrid');
  const channels = camSel === 'all' ? allCameras : [camSel];
  const existingCells = new Map();
  if (grid && grid.children) {
    for (const c of [...grid.children]) {
      if (c && c.dataset && c.dataset.cam) existingCells.set(c.dataset.cam, c);
    }
  }
  const canSwitchInPlace = !!(reuseExisting && ix === previousIx && existingCells.size > 0 &&
    typeof grid.append === 'function');
  const reusedByCam = new Map();
  const reusedVideos = new Set();
  const preparedByCam = new Map();
  const preStills = new Map();
  const holdScope = (camSel !== 'all' || curQ === 'orig') ? 'single' : 'overview';
  const applyHlsCaps = v => {
    if (v && v._hls && v._hls.config) {
      const isOv = camSel === 'all';
      if (v.dataset.origHls) {
        v._hls.config.maxBufferLength = isOv ? 8 : 16;
        v._hls.config.maxMaxBufferLength = isOv ? 14 : 28;
        v._hls.config.maxBufferSize = isOv ? 16 * 1000 * 1000 : 32 * 1000 * 1000;
        v.dataset.previewLead = String(typeof previewLeadForQuality === 'function' ? previewLeadForQuality('orig') : (isOv ? 1.8 : 0.55));
      } else {
        const sdAhead = typeof PREVIEW_READ_AHEAD_SECONDS === 'number' ? PREVIEW_READ_AHEAD_SECONDS : 35;
        const hdAhead = typeof PREVIEW_HD_READ_AHEAD_SECONDS === 'number' ? PREVIEW_HD_READ_AHEAD_SECONDS : 24;
        v._hls.config.maxBufferLength = isOv ? (curQ === '720p' ? 12 : 16) : (curQ === '720p' ? hdAhead : sdAhead);
        v._hls.config.maxMaxBufferLength = isOv ? 24 : 45;
        v._hls.config.maxBufferSize = isOv ? 12 * 1000 * 1000 : 30 * 1000 * 1000;
      }
    }
  };
  let visibleCells = [];
  if (canSwitchInPlace) {
    // True zero-detach in-place viewport switch: keep every reusable .vcell & <video> connected
    // in #vgrid (siblings parked via .is-parked + pause + stopLoad = 0 traffic, 0 AVPlayerLayer
    // teardown across 360P / 480P / 720P / orig on iOS Safari & Desktop Chromium).
    if (showClip._parked) clearParkedVideos();
    const isPlaying = typeof wantedPlay !== 'undefined' && wantedPlay;
    const keptCells = new Map();
    for (const cam of channels) {
      const file = group.vids.find(v => v.cam === cam);
      const cell = existingCells.get(cam);
      const v = cell && cell.querySelector ? cell.querySelector('video') : null;
      if (file && cell && v && !v.error && !v.dataset.loadFailed && !v.dataset.positioning &&
          v.readyState >= 1 && v.dataset.fileUrl === file.url && v.dataset.quality === curQ &&
          (!file.duration || offset < file.duration)) {
        const wasParked = !!v._parked;
        v._parked = false;
        v._deferSeek = false;
        v._seekingSince = 0;
        v._renderId = generation;
        v.playbackRate = baseRate;
        applyHlsCaps(v);
        cell.classList?.remove?.('is-parked');
        if (wasParked) {
          v._unparkedAt = typeof performance !== 'undefined' ? performance.now() : Date.now();
          if (!v.dataset.mse && !(typeof IS_IOS !== 'undefined' && IS_IOS)) {
            v._nativeFresh = true;
            v._nativeFreshUntil = 0;
          }
        }
        if (camSel === 'all' && isPlaying) {
          if (typeof clearPlayWatch === 'function') clearPlayWatch(v, true);
          v.pause();
        }
        keptCells.set(cam, cell);
        reusedByCam.set(cam, v);
        reusedVideos.add(v);
      }
    }
    if (!continuous || prefetch?.nextKey !== group.key || prefetch.done || prefetch?.videos || prefetch?.warmedSec !== undefined) dropPrefetch();
    const canParkSiblings = camSel !== 'all';
    for (const [cam, cell] of existingCells) {
      if (keptCells.has(cam)) continue;
      const v = cell.querySelector ? cell.querySelector('video') : null;
      if (canParkSiblings && v && !v.error && !v.dataset.loadFailed && !v.dataset.outside &&
          !v.dataset.positioning && v.readyState >= 1 && v.dataset.fileUrl && v.dataset.quality === curQ) {
        v._parked = true;
        v._deferSeek = false;
        v._seekingSince = 0;
        if (typeof clearPlayWatch === 'function') clearPlayWatch(v, true);
        if (v._bufShowTimer) { clearTimeout(v._bufShowTimer); v._bufShowTimer = null; }
        if (v._loadWatch) { clearTimeout(v._loadWatch); v._loadWatch = null; }
        try { v.pause(); } catch (e) {}
        if (v._hls) {
          if (typeof setHlsLoading === 'function') setHlsLoading(v, false);
          else { v._hlsPausedLoad = true; try { v._hls.stopLoad(); } catch (e) {} }
        }
        cell.classList?.add?.('is-parked');
      } else {
        if (v) {
          v._parked = false;
          v.onerror = v.onended = null;
          releaseVideo(v);
        }
        cell.remove?.();
      }
    }
    updateDemand();
    visibleCells = channels.map(cam => {
      if (keptCells.has(cam)) return keptCells.get(cam);
      const file = group.vids.find(v => v.cam === cam);
      const cell = mountCell(cam, file, null, offset, generation, seekStartup, null);
      grid.append(cell);
      return cell;
    });
  } else {
    const oldAll = typeof allGridVideos === 'function' ? allGridVideos() : activeVideos();
    const old = oldAll.filter(v => !v._parked);
    const prevParked = showClip._parked;
    const canUseParked = !!(reuseExisting && ix === previousIx && prevParked &&
      prevParked.clipKey === group.key && prevParked.quality === curQ);
    const previous = new Map();
    if (canUseParked) {
      for (const [cam, v] of prevParked.videos) previous.set(cam, v);
    }
    for (const v of oldAll) {
      if (v._parked && reuseExisting && ix === previousIx && v.dataset.quality === curQ) previous.set(v.dataset.cam, v);
    }
    for (const v of old) previous.set(v.dataset.cam, v);
    for (const cam of channels) {
      const file = group.vids.find(v => v.cam === cam);
      const last = previous.get(cam);
      if (reuseExisting && ix === previousIx && file && last && !last.error && !last.dataset.loadFailed &&
          !last.dataset.positioning && last.readyState >= 1 &&
          last.dataset.fileUrl === file.url && last.dataset.quality === curQ &&
          (!file.duration || offset < file.duration)) {
        const wasParked = !!last._parked;
        last._parked = false;
        if (wasParked) {
          last._unparkedAt = typeof performance !== 'undefined' ? performance.now() : Date.now();
          if (!last.dataset.mse && !(typeof IS_IOS !== 'undefined' && IS_IOS)) {
            last._nativeFresh = true;
            last._nativeFreshUntil = 0;
          }
        }
        reusedByCam.set(cam, last);
        reusedVideos.add(last);
        continue;
      }
      let prepared = null;
      if (file && prefetch?.quality === curQ) {
        if (prefetch.videos?.has(file.url)) {
          prepared = prefetch.videos.get(file.url);
          prefetch.videos.delete(file.url);
          if (prefetch.video === prepared) prefetch.video = null;
        } else if (prefetch.file?.url === file.url && prefetch.video) {
          prepared = prefetch.video;
          prefetch.video = null;
        }
      }
      if (prepared) preparedByCam.set(cam, prepared);
      if ((continuous || seekStartup) && last && last.videoWidth && (!prepared || prepared.readyState < 2) &&
          typeof snapshotHoldCanvas === 'function') {
        const still = snapshotHoldCanvas(last, holdScope);
        if (still) preStills.set(cam, still);
      }
    }
    // Release old non-reused streams (including any parked siblings) BEFORE updateDemand() & mountCell().
    if (!continuous || prefetch?.nextKey !== group.key || prefetch.done || prefetch?.videos || prefetch?.warmedSec !== undefined) dropPrefetch();
    const canParkSiblings = !!(reuseExisting && ix === previousIx && camSel !== 'all');
    const nextParked = canParkSiblings ? new Map() : null;
    const disposeOrPark = v => {
      if (reusedVideos.has(v)) return;
      if (nextParked && !v.error && !v.dataset.loadFailed && !v.dataset.outside &&
          !v.dataset.positioning && v.readyState >= 1 && v.dataset.fileUrl && v.dataset.quality === curQ &&
          !nextParked.has(v.dataset.cam)) {
        v._parked = true;
        v._deferSeek = false;
        v._seekingSince = 0;
        if (typeof clearPlayWatch === 'function') clearPlayWatch(v, true);
        if (v._bufShowTimer) { clearTimeout(v._bufShowTimer); v._bufShowTimer = null; }
        if (v._loadWatch) { clearTimeout(v._loadWatch); v._loadWatch = null; }
        try { v.pause(); } catch (e) {}
        if (v._hls) {
          if (typeof setHlsLoading === 'function') setHlsLoading(v, false);
          else { v._hlsPausedLoad = true; try { v._hls.stopLoad(); } catch (e) {} }
        }
        nextParked.set(v.dataset.cam, v);
        return;
      }
      v._parked = false;
      v.onerror = v.onended = null;
      releaseVideo(v);
    };
    oldAll.forEach(disposeOrPark);
    if (prevParked) {
      for (const v of prevParked.videos.values()) {
        if (oldAll.includes(v)) continue;
        if (canUseParked) disposeOrPark(v);
        else if (!reusedVideos.has(v)) {
          v._parked = false;
          v.onerror = v.onended = null;
          releaseVideo(v);
        }
      }
    }
    showClip._parked = nextParked && nextParked.size
      ? { clipKey: group.key, quality: curQ, videos: nextParked }
      : null;
    updateDemand();
    visibleCells = channels.map(cam => {
      const file = group.vids.find(v => v.cam === cam);
      const reused = reusedByCam.get(cam) || null;
      const prepared = preparedByCam.get(cam) || null;
      const cell = mountCell(cam, file, prepared, offset, generation, seekStartup, reused);
      const incoming = cell.querySelector('video');
      const preStill = preStills.get(cam) || null;
      if (preStill && !reused && incoming && incoming.readyState < 2) {
        if (holdScope === 'single' && typeof armSingleHold === 'function') {
          armSingleHold(cell, null, incoming, preStill);
        } else if (typeof attachHoldCanvas === 'function') {
          const still = attachHoldCanvas(cell, preStill);
          if (still) {
            if (camSel !== 'all') incoming.addEventListener('loadeddata', () => still.remove(), {once:true});
            incoming.addEventListener('error', () => still.remove(), {once:true});
          }
        }
      }
      return cell;
    });
    grid.replaceChildren(...visibleCells);
  }
  grid.classList.remove('loading');
  grid.classList.toggle('one', visibleCells.length === 1);
  grid.classList.toggle('can-overview', typeof allCameras !== 'undefined' && allCameras.length > 1);
  const incomingVideos = visibleCells.map(c => c.querySelector?.('video')).filter(Boolean);
  const needCurtain = camSel === 'all' && curQ !== 'orig' && incomingVideos.length > 1 &&
    incomingVideos.some(v => !v.error && !v.dataset.loadFailed && !v.dataset.outside && (v.readyState < 2 || v.dataset.positioning));
  if (needCurtain) {
    if (typeof armOverviewCurtain === 'function') armOverviewCurtain(grid);
  } else if (typeof revealOverviewCurtain === 'function') {
    revealOverviewCurtain();
  }
  layoutPlayer();
  // Perform seeks, hls.js startLoad (with skipSeekToStartPosition=true so stale lastCurrentTime
  // never fights currentTime), and play resumption AFTER DOM/layout updates.
  if (reusedVideos.size) {
    const isPlaying = typeof wantedPlay !== 'undefined' && wantedPlay;
    for (const v of incomingVideos) {
      if (!reusedVideos.has(v)) continue;
      const dur = typeof videoDuration === 'function' ? videoDuration(v) : (Number.isFinite(v.duration) ? v.duration : 0);
      const targetPos = dur ? Math.min(offset, Math.max(0, dur - 0.001)) : offset;
      const needSeek = Math.abs(v.currentTime - targetPos) > 0.08;
      const probeEnd = Math.min(targetPos + 0.1, dur ? Math.max(targetPos, dur - 0.05) : targetPos + 0.1);
      const hasBuf = typeof hasBufferedTime === 'function' ? hasBufferedTime(v, targetPos, probeEnd) : false;
      const hasLead = typeof hasPreviewLead === 'function' ? hasPreviewLead(v, targetPos) : hasBuf;
      if (hasLead) delete v.dataset.startBuffer;
      if (needSeek) {
        v.dataset.seekTarget = String(targetPos);
        v.dataset.seekRevision = String((Number(v.dataset.seekRevision) || 0) + 1);
        if (v.dataset.mse && !hasLead) v.dataset.startBuffer = '1';
        const doSeek = () => {
          v._deferSeek = false;
          if (generation !== renderId || v._parked) return;
          if (typeof setVideoTime === 'function') setVideoTime(v, targetPos);
          else v.currentTime = targetPos;
          if (isPlaying && camSel !== 'all' && typeof tryPlay === 'function') tryPlay(v);
        };
        if (!canSwitchInPlace && !v.dataset.mse && v._unparkedAt &&
            (typeof requestAnimationFrame === 'function' || typeof setTimeout === 'function')) {
          v._deferSeek = true;
          const sched = typeof requestAnimationFrame === 'function' ? requestAnimationFrame : (cb => setTimeout(cb, 16));
          sched(doSeek);
        } else {
          doSeek();
        }
      }
      if (v._hls) {
        if (!hasLead || (isPlaying && v._hlsPausedLoad)) {
          const wasSoft = !!v._hlsSoftPaused;
          v._hlsPausedLoad = false;
          v._hlsSoftPaused = false;
          if (wasSoft && hasLead && typeof v._hls.resumeBuffering === 'function') {
            try { v._hls.resumeBuffering(); } catch (e) {}
          } else {
            try { v._hls.startLoad(targetPos, true); } catch (e) {}
          }
        }
      }
      const st = v.parentElement?.querySelector?.('.cload');
      if (st && !v.dataset.outside && !v.dataset.loadFailed && !v.error) {
        st.hidden = v.readyState >= 2 && (!v.dataset.startBuffer || !isPlaying);
      }
      if (isPlaying && camSel !== 'all' && !v._deferSeek && v.paused && typeof tryPlay === 'function') tryPlay(v);
    }
  }
  cameraBar();
  renderInfo();
  drawTimeline();
  updateControls();
  const metaFile = group.vids.find(v => v.cam === 'front') || group.vids[0];
  if (typeof scheduleTelemetry === 'function') scheduleTelemetry(metaFile.url, cur.meta);
  else loadTelemetry(metaFile.url, cur.meta);
  byId('startmask').classList.remove('show');
  if (typeof wantedPlay !== 'undefined' && wantedPlay && typeof clearDriveVideoLock === 'function') clearDriveVideoLock();
  else if (typeof resetVideoRenderGuard === 'function') resetVideoRenderGuard(incomingVideos);
  cameraBar();
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
  if (camSel === 'all' && incomingVideos.length) {
    if (typeof syncHlsFairness === 'function') syncHlsFairness(incomingVideos);
    if (typeof wantedPlay !== 'undefined' && wantedPlay && overviewPosition !== null &&
        typeof syncOverview === 'function' && typeof setTimeout === 'function') {
      setTimeout(() => {
        if (generation === renderId && wantedPlay && camSel === 'all' && overviewPosition !== null) {
          syncOverview(activeVideos());
        }
      }, 0);
    }
  }
}

function clipSourceInfo() {
  const vids = curVids();
  if (!vids.length) return null;
  const shown = camSel === 'all' ? vids : vids.filter(v => v.cam === camSel);
  const pool = shown.length ? shown : vids;
  const imgCams = pool.filter(v => v.source === 'image').map(v => camLabel(v.cam));
  const arcCams = pool.filter(v => v.source === 'archive').map(v => camLabel(v.cam));
  if (imgCams.length && !arcCams.length) {
    return {kind: 'img', label: 'U盘直读', detail: 'U 盘镜像直读（零拷贝，未占用归档区）',
      tip: '当前画面零拷贝直读车机 U 盘镜像（未占用盒子归档空间）'};
  }
  if (arcCams.length && !imgCams.length) {
    return {kind: 'arc', label: '盒子归档', detail: '盒子归档区',
      tip: '当前画面读取自 F50 盒子归档区'};
  }
  if (imgCams.length && arcCams.length) {
    return {kind: 'mix', label: '混合来源',
      detail: '混合（归档：' + arcCams.join('、') + '；U盘直读：' + imgCams.join('、') + '）',
      tip: '部分镜头读取自盒子归档，其余零拷贝直读车机 U 盘镜像'};
  }
  return null;
}

function renderSourceBadge() {
  const el = byId('src-badge');
  if (!el) return;
  const info = clipSourceInfo();
  if (!info) { el.hidden = true; return; }
  el.textContent = info.label;
  el.className = 'src-badge ' + info.kind;
  el.title = info.tip;
  el.hidden = false;
}

function renderInfo() {
  const md = cur.meta || {};
  const titleEl = byId('ptitle');
  if (liveMode) {
    titleEl.textContent = t('实时预览');
  } else {
    const catLbl = reasonLabel(md.reason) || t(CATS_NAME[libraryCat]);
    const tm = evTime(cur);
    const ym = tm.match(/^(\d{4}\/)(\d{2}\/\d{2})(\s+.*)?$/);
    titleEl.innerHTML = '<span class="ptitle-cat">' + esc(catLbl) + ' · </span>' +
      (ym
        ? '<span class="ptitle-yr">' + esc(ym[1]) + '</span>' + esc(ym[2]) +
          (ym[3] ? '<span class="ptitle-hm">' + esc(ym[3]) + '</span>' : '')
        : esc(tm));
  }
  renderSourceBadge();
  const srcInfo = clipSourceInfo();
  byId('ic-rows').replaceChildren();
  const fields = [['录像时间', evTime(cur)], ['分类', t(CATS_NAME[libraryCat])], ['读取来源', srcInfo && srcInfo.detail], ['大小', fmtSize(cur.size || 0)],
    ['本段时长', fmtSec(currentClip().length)], ['画面', curVids().length + ' 路'], ['触发原因', reasonLabel(md.reason)], ['位置', [md.city, md.street].filter(Boolean).join(' · ')],
    ['坐标', md.est_lat != null && md.est_lon != null ? md.est_lat + ', ' + md.est_lon : ''],
    ['活动ID', md.campaign_id], ['触发画面', triggerCam(cur) && camLabel(triggerCam(cur))],
    ['片段', (curClipIx + 1) + ' / ' + curClips.length],
    ...curVids().map(v => [camLabel(v.cam), v.f + (v.source === 'image' ? ' · U盘直读' : v.source === 'archive' ? ' · 盒子归档' : '')])];
  if (!md.timestamp) fields.push(['元数据', '无 event.json']);
  fields.filter(([, value]) => value).forEach(([key, value]) => {
    const row = document.createElement('div'), k = document.createElement('span'), v = document.createElement('span');
    k.className = 'ick'; k.textContent = key;
    v.className = 'icv'; v.textContent = String(value);
    row.append(k, v); byId('ic-rows').append(row);
  });
}

function renderSegmentButtons() {}

function timelineGaps() {
  if (!curClips.length) return [];
  const start = curClips[0].start, last = curClips[curClips.length - 1];
  const end = last.start + last.length;
  const cameras = camSel === 'all' ? allCameras : [camSel];
  const missing = [];
  for (const cam of cameras) {
    let coveredUntil = start, previousIndex = -1;
    for (const [index, group] of curClips.entries()) {
      const file = group.vids.find(v => v.cam === cam);
      if (!file) continue;
      // Match the clip boundaries and camera availability used by seekWall/mountCell.
      const length = Math.min(group.length, videoDuration(file) || group.length);
      if (length <= 0) continue;
      const gap = group.start - coveredUntil;
      const evidence = file.gap_before;
      const previous = curClips[previousIndex];
      const omittedClip = index > previousIndex + 1;
      const known = evidence && evidence.previous === previous?.key;
      const confirmed = omittedClip || (known ? evidence.minimum > 1.5 : gap > 2.5);
      if (gap > .5 + 1e-6 && confirmed) {
        const reported = known && evidence.basis === 'sequence' ? evidence.seconds : gap;
        missing.push({start: coveredUntil, end: group.start, cam, reported});
      }
      coveredUntil = Math.max(coveredUntil, group.start + length);
      previousIndex = index;
    }
    if (end - coveredUntil > 1.5 + 1e-6) missing.push({start: coveredUntil, end, cam});
  }
  missing.sort((a, b) => a.start - b.start || a.end - b.end);
  const gaps = [];
  for (const interval of missing) {
    let gap = gaps[gaps.length - 1];
    if (!gap || interval.start > gap.end) {
      gap = {start: interval.start, end: interval.end, cameras: new Map()};
      gaps.push(gap);
    }
    gap.end = Math.max(gap.end, interval.end);
    gap.cameras.set(interval.cam, (gap.cameras.get(interval.cam) || 0) +
      (interval.reported ?? interval.end - interval.start));
  }
  return gaps.map(gap => ({start: gap.start, end: gap.end, seconds: gap.end - gap.start,
    label: cameras.filter(cam => gap.cameras.has(cam)).map(cam =>
      (camSel === 'all' ? camLabel(cam) + ' ' : '') + '缺录约 ' + Number(gap.cameras.get(cam).toFixed(2)) + ' 秒'
    ).join(' · ')}));
}

function timelineGapSummary(group) {
  return timelineGaps().find(gap => Math.abs(gap.end - group.start) < .001) || null;
}

function intersectBufferedRanges(rangeSets) {
  if (!rangeSets.length || rangeSets.some(ranges => !ranges.length)) return [];
  return rangeSets.slice(1).reduce((shared, ranges) => {
    const intersections = [];
    let left = 0, right = 0;
    while (left < shared.length && right < ranges.length) {
      const start = Math.max(shared[left][0], ranges[right][0]);
      const end = Math.min(shared[left][1], ranges[right][1]);
      if (end > start) intersections.push([start, end]);
      if (shared[left][1] < ranges[right][1]) left += 1;
      else right += 1;
    }
    return intersections;
  }, rangeSets[0]);
}

function bufferedTimelineRanges(clips, clipIndex, camera, videos) {
  const clip = clips[clipIndex];
  if (!clip || !clips.length) return [];
  const files = clip.vids.filter(file => camera === 'all' || file.cam === camera);
  if (!files.length) return [];
  const byCamera = new Map(videos.map(video => [video.dataset.cam, video]));
  const rangeSets = [];
  for (const file of files) {
    const video = byCamera.get(file.cam);
    if (!video || video.error || video.dataset.loadFailed) return [];
    const ranges = [];
    try {
      for (let i = 0; i < video.buffered.length; ++i) {
        const start = Math.max(0, video.buffered.start(i));
        const end = Math.min(video.buffered.end(i), clip.length,
          Number(file.duration) > 0 ? Number(file.duration) : Infinity);
        if (end > start) ranges.push([start, end]);
      }
    } catch (e) { return []; }
    rangeSets.push(ranges);
  }
  const timelineStart = clips[0].start;
  const offset = clip.start - timelineStart;
  const out = intersectBufferedRanges(rangeSets).map(([start, end]) => [offset + start, offset + end]);
  if (typeof prefetch !== 'undefined' && prefetch && prefetch.warmedSec > 0 &&
      prefetch.nextIx === clipIndex + 1 && (typeof curQ === 'undefined' || prefetch.quality === curQ) &&
      clips[clipIndex + 1]) {
    const nextClip = clips[clipIndex + 1];
    const nextStart = nextClip.start - timelineStart;
    const nextEnd = nextStart + Math.min(prefetch.warmedSec, nextClip.length);
    if (nextEnd > nextStart) {
      if (out.length && Math.abs(out[out.length - 1][1] - nextStart) <= 0.25) {
        out[out.length - 1] = [out[out.length - 1][0], Math.max(out[out.length - 1][1], nextEnd)];
      } else {
        out.push([nextStart, nextEnd]);
      }
    }
  }
  return out;
}

function updateBufferedTimeline() {
  if (!curClips.length) return;
  const ranges = bufferedTimelineRanges(curClips, curClipIx, camSel, activeVideos());
  const signature = ranges.map(([start, end]) => start.toFixed(3) + ':' + end.toFixed(3)).join('|');
  if (signature === bufferedTimelineSignature) return;
  bufferedTimelineSignature = signature;
  const bands = byId('track-bands');
  bands.querySelectorAll('.buffered').forEach(band => band.remove());
  const start = curClips[0].start;
  const last = curClips[curClips.length - 1];
  const span = last.start + last.length - start;
  if (!(span > 0)) return;
  for (const [left, right] of ranges) {
    const band = document.createElement('i');
    band.className = 'buffered';
    band.style.left = left / span * 100 + '%';
    band.style.width = (right - left) / span * 100 + '%';
    bands.append(band);
  }
}

function drawTimeline() {
  if (!curClips.length) return;
  const start = curClips[0].start, last = curClips[curClips.length - 1];
  const span = last.start + last.length - start;
  const range = byId('seek'); range.disabled = false; range.max = span; range.removeAttribute('title');
  const bands = byId('track-bands'); bands.replaceChildren(); bufferedTimelineSignature = null;
  const mark = (left, width, cls, label = '') => {
    const band = document.createElement('i'); band.className = cls;
    if (cls === 'gap') band.style.right = (start + span - left - width) / span * 100 + '%';
    else band.style.left = (left - start) / span * 100 + '%';
    if (width) band.style.width = width / span * 100 + '%';
    if (label) band.title = label;
    bands.append(band);
  };
  timelineGaps().forEach(gap => mark(gap.start, gap.seconds, 'gap', gap.label));
  const trigger = byId('trigger-marker');
  if (triggerSource) {
    const clip = curClips.find(group => group.key === triggerSource.key);
    triggerTime = clip ? clip.start + triggerSource.offset : null;
  }
  trigger.hidden = triggerTime === null;
  if (triggerTime !== null) {
    trigger.textContent = '◆ ' + wallLabel(recordingTime(triggerTime)) + ' 触发';
    mark(triggerTime, 0, 'trigger');
  }
  byId('track-end').textContent = wallLabel(last.sourceStart + last.length);
  updateBufferedTimeline();
}

function timelineGapAt(clientX) {
  return [...byId('track-bands').querySelectorAll('.gap')].find(band => {
    const rect = band.getBoundingClientRect();
    return clientX >= rect.left - 2 && clientX <= rect.right + 2;
  });
}

/* === 40-telemetry-live.js === */
/* ---------- 行车遥测面板 (SEI, 视频上方) ---------- */
let telT0 = null, TEL_META = {}, TEL_KEY = '', telRequestId = 0;
function hudClockDate(offsetSec, frame) {
  const off = Number.isFinite(offsetSec) ? Math.max(0, offsetSec)
    : (frame && Number.isFinite(frame[0]) ? Math.max(0, frame[0])
      : (typeof playbackOffset === 'function' ? Math.max(0, Number(playbackOffset()) || 0) : 0));
  const clip = typeof currentClip === 'function' ? currentClip() : null;
  if (clip && Number.isFinite(clip.sourceStart) && clip.sourceStart > 0) {
    return new Date((clip.sourceStart + off) * 1000);
  }
  if (telT0) {
    return new Date(telT0.getTime() + off * 1000);
  }
  return null;
}
function syncHudClock(wallSec) {
  const tsEl = typeof document !== 'undefined' ? document.getElementById('sxh-time') : null;
  if (!tsEl || !Number.isFinite(wallSec) || wallSec <= 0) return;
  const text = fmtTelDate(new Date(wallSec * 1000));
  if (tsEl.textContent !== text) tsEl.textContent = text;
}
function renderTelDetails(frame, telemetry, offsetSec) {
  const md = TEL_META || {};
  const clockDt = typeof hudClockDate === 'function'
    ? hudClockDate(offsetSec, frame)
    : (frame && telT0 ? new Date(telT0.getTime() + frame[0] * 1000) : telT0);
  const timestamp = clockDt ? fmtTelDate(clockDt)
    : md.timestamp ? String(md.timestamp).replace('T', ' ').replace(/Z$/, '').replace(/-/g, '/')
    : '—';
  const location = [md.city, md.street].filter(Boolean).join(' · ') || '—';
  const coordinates = md.est_lat != null && md.est_lon != null ? md.est_lat + ', ' + md.est_lon : '—';
  const apNames = {1:'FSD', 2:'AP', 3:'TACC'};
  const rows = [
    [t('时间'), timestamp], [t('位置'), location], [t('坐标'), coordinates],
    [t('触发原因'), md.reason ? (reasonLabel(md.reason) || t('未知')) : '—'],
    [t('触发画面'), md.camera && isSentryEv(md) ? (CAM_IDX[+md.camera] ? camLabel(CAM_IDX[+md.camera]) : t('摄像头')) + ' #' + md.camera : '—'],
    [t('车速'), frame ? Math.max(0, Math.round(frame[2])) + ' km/h' : '—'],
    [t('挡位'), frame ? frame[1] : '—'],
    [t('刹车'), frame ? (frame[5] ? t('踩下') : t('未踩')) : '—'],
    [t('油门'), frame ? frame[3] + '%' : '—'],
    [t('方向盘角度'), frame ? frame[4] + '°' : '—'],
    [t('自动驾驶'), frame ? (frame[7] ? (apNames[frame[7] | 0] || 'AP') : t('未启动')) : '—'],
    [t('横向加速度 Ax'), frame ? frame[11].toFixed(2) + ' m/s²' : '—'],
    [t('前后加速度 Ay'), frame ? frame[12].toFixed(2) + ' m/s²' : '—'],
    [t('垂直加速度 Az'), frame ? frame[13].toFixed(2) + ' m/s²' : '—'],
    [t('刹车占比'), telemetry ? telemetry.brake_ratio + '%' : '—'],
    [t('遥测'), telemetry ? 'SEI · ' + telemetry.count + ' 帧 @ ' + telemetry.fps + 'fps' : '—']
  ];
  const container = byId('tp-rows');
  const refs = container._rowRefs;
  if (refs && refs.length === rows.length && container.children.length === rows.length &&
      refs.every((r, i) => r.label === rows[i][0])) {
    for (let i = 0; i < rows.length; i++) {
      const text = String(rows[i][1]);
      if (refs[i].text !== text) {
        refs[i].text = text;
        refs[i].val.textContent = text;
      }
    }
    return;
  }
  const nextRefs = [];
  container.replaceChildren(...rows.map(([label, value]) => {
    const row = document.createElement('div'), name = document.createElement('span'), val = document.createElement('span');
    const text = String(value);
    name.className = 'k'; name.textContent = label;
    val.className = 'v'; val.textContent = text;
    if (label === t('遥测')) row.className = 'v-nowrap';
    row.append(name, val);
    nextRefs.push({ label, val, text });
    return row;
  }));
  container._rowRefs = nextRefs;
}
function fmtHudGps(lat, lon) {
  const la = Number(lat), lo = Number(lon);
  if (!Number.isFinite(la) || !Number.isFinite(lo) || (Math.abs(la) < 1e-4 && Math.abs(lo) < 1e-4)) return '';
  return Math.abs(la).toFixed(4) + (la >= 0 ? '°N ' : '°S ') + Math.abs(lo).toFixed(4) + (lo >= 0 ? '°E' : '°W');
}
function renderHudMeta(frame, offsetSec) {
  const q = id => document.getElementById(id);
  const md = TEL_META || {};
  const tsEl = q('sxh-time');
  if (tsEl) {
    const clockDt = typeof hudClockDate === 'function'
      ? hudClockDate(offsetSec, frame)
      : (frame && telT0 ? new Date(telT0.getTime() + frame[0] * 1000) : telT0);
    const ts = clockDt ? fmtTelDate(clockDt)
      : md.timestamp ? String(md.timestamp).replace('T', ' ').replace(/Z$/, '').replace(/-/g, '/')
      : '----/--/-- --:--:--';
    if (tsEl.textContent !== ts) tsEl.textContent = ts;
  }
  const loc = [md.city, md.street].filter(Boolean).join(' · ');
  const locEl = q('sxh-loc');
  if (locEl && locEl.textContent !== loc) locEl.textContent = loc;
  const liveGps = frame ? fmtHudGps(frame[8], frame[9]) : '';
  const gps = liveGps || (md.est_lat != null && md.est_lon != null ? fmtHudGps(md.est_lat, md.est_lon) : '');
  const gpsEl = q('sxh-gps');
  if (gpsEl && gpsEl.textContent !== gps) gpsEl.textContent = gps;
  const sepEl = q('sxh-cam-sep');
  if (sepEl) sepEl.hidden = !(loc || gps);
}
function resetHud() {
  const q = id => document.getElementById(id);
  TEL = null; telT0 = null;
  q('tp-spd').textContent = '—'; q('tp-gear').textContent = '—';
  q('tp-thr-n').textContent = '—'; q('tp-brk-n').textContent = '—';
  q('tp-sig-n').textContent = '—'; q('tp-ap-n').textContent = '—';
  const gear = q('tp-gear'), thr = q('tp-thr');
  if (gear) { gear.classList.remove('gear-d', 'gear-r', 'gear-p', 'gear-n'); gear.classList.add('idle'); }
  if (thr) {
    thr.classList.add('idle'); thr.classList.remove('active');
    thr.title = t('油门');
  }
  q('tp-brk').classList.remove('on');
  q('tp-brk').title = t('刹车');
  q('tp-bl').classList.remove('on'); q('tp-br').classList.remove('on');
  q('tp-st').classList.remove('ap-on');
  q('tp-st').title = '—';
  const stSvg = q('tp-st').querySelector('svg');
  if (stSvg) stSvg.style.transform = '';
  const spdArc = q('sxh-spd-arc'), pedArc = q('sxh-ped-arc'), pedLbl = q('sxh-ped-lbl');
  if (spdArc) {
    if (spdArc.style) spdArc.style.strokeDashoffset = '100';
    if (spdArc.classList) spdArc.classList.add('zero');
  }
  if (pedArc) {
    if (pedArc.style) pedArc.style.strokeDashoffset = '100';
    if (pedArc.classList) { pedArc.classList.remove('brake'); pedArc.classList.add('zero'); }
  }
  if (pedLbl) pedLbl.textContent = 'THR %';
  const rpin = q('sxh-rpin'), angEl = q('sxh-ang');
  if (rpin && rpin.style) rpin.style.left = '50%';
  if (angEl) angEl.textContent = '—';
  if (typeof renderHud === 'function') renderHud._lastF = null;
  if (typeof renderHudMeta === 'function') renderHudMeta(null);
  renderTelDetails(null, null);
  if (typeof resetGforceHud === 'function') resetGforceHud();
}
let telTimer = null;
function cancelTelemetryTimer() {
  if (telTimer) { clearTimeout(telTimer); telTimer = null; }
}
function scheduleTelemetry(url, meta) {
  cancelTelemetryTimer();
  if (camSel !== 'all') {
    loadTelemetry(url, meta);
    return;
  }
  const current = currentClip();
  const source = current?.vids.find(v => v.cam === 'front') || current?.vids[0];
  const key = [libraryCat, current?.key || '', source?.url || '', source?.revision || '', cur?.trip || cur?.name || ''].join('|');
  if (key === TEL_KEY) return;
  const p = document.getElementById('tpanel');
  if (p) p.classList.toggle('show', libraryCat !== 'SentryClips');
  TEL_META = meta || {};
  if (typeof resetHud === 'function') resetHud();
  const minDelay = libraryCat === 'SentryClips' ? 900 : 300;
  const maxWait = libraryCat === 'SentryClips' ? 3000 : 2000;
  const ticket = sessionId, gen = renderId;
  const started = typeof performance !== 'undefined' ? performance.now() : Date.now();
  const check = () => {
    telTimer = null;
    if (ticket !== sessionId || gen !== renderId) return;
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
    const elapsed = now - started;
    const vids = typeof activeVideos === 'function'
      ? activeVideos().filter(v => !v.ended && !v.dataset.outside && !v.error && !v.dataset.loadFailed)
      : [];
    const startupDone = !vids.length || vids.every(v => !v.dataset.positioning && v.readyState >= 2);
    if (startupDone || elapsed >= maxWait) {
      loadTelemetry(url, meta);
    } else {
      telTimer = setTimeout(check, 250);
    }
  };
  telTimer = setTimeout(check, minDelay);
}
function loadTelemetry(url, meta) {
  const current = currentClip();
  const source = current?.vids.find(v => v.cam === 'front') || current?.vids[0];
  const key = [libraryCat, current?.key || '', source?.url || '', source?.revision || '', cur?.trip || cur?.name || ''].join('|');
  if (key === TEL_KEY) return;
  TEL_KEY = key;
  const requestId = ++telRequestId;
  TEL_META = meta || {};
  const p = document.getElementById('tpanel');
  const enabled = libraryCat !== 'SentryClips';
  p.classList.toggle('show', enabled);
  if (!byId('tp-details').classList.contains('open')) byId('tp-fold').setAttribute('aria-expanded', 'false');
  resetHud();
  layoutPlayer();
  if (loadTelemetry._abort) {
    try { loadTelemetry._abort.abort(); } catch (e) {}
    loadTelemetry._abort = null;
  }
  if (!url) return;
  const m = url.split('/').pop().match(/(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})/);
  if (m) telT0 = new Date(+m[1], +m[2]-1, +m[3], +m[4], +m[5], +m[6]);
  if (typeof renderHudMeta === 'function') renderHudMeta(null);
  renderTelDetails(null, null);
  const cache = loadTelemetry._cache || (loadTelemetry._cache = new Map());
  const cached = cache.get(key);
  if (cached) {
    cache.delete(key);
    cache.set(key, cached);
    TEL = cached;
    updateHud(playbackOffset());
    return;
  }
  const ctrl = typeof AbortController === 'function' ? new AbortController() : null;
  loadTelemetry._abort = ctrl;
  const fetchOpts = ctrl ? { signal: ctrl.signal } : undefined;
  fetch('/api/telemetry?path=' + encodeURIComponent(url.replace('/media/', '/archive/')), fetchOpts)
    .then(r => r.json())
    .then(d => {
      if (loadTelemetry._abort === ctrl) loadTelemetry._abort = null;
      if (requestId !== telRequestId || key !== TEL_KEY) return;
      if (!d.ok || !d.frames || !d.frames.length) return;
      cache.set(key, d);
      while (cache.size > 20) cache.delete(cache.keys().next().value);
      TEL = d;
      updateHud(playbackOffset());
    }).catch(() => {
      if (loadTelemetry._abort === ctrl) loadTelemetry._abort = null;
    });
}
function fmtTelDate(dt) {
  const z = n => (n < 10 ? '0' : '') + n;
  return dt.getFullYear() + '/' + z(dt.getMonth()+1) + '/' + z(dt.getDate()) + ' ' +
    z(dt.getHours()) + ':' + z(dt.getMinutes()) + ':' + z(dt.getSeconds());
}
function renderHud(f, offsetSec) {
  // f: 0=t 1=挡位 2=车速km/h 3=油门% 4=方向盘角度 5=刹车 6=转向灯 7=AP 8=lat 9=lon 10=heading 11=Ax 12=Ay 13=Az
  const detailsOpen = byId('tp-details').classList.contains('open') &&
    (typeof inspectorTab === 'undefined' || inspectorTab === 'tel');
  if (renderHud._lastF === f && renderHud._lastTel === TEL && renderHud._lastDetailsOpen === detailsOpen) {
    if (typeof renderHudMeta === 'function') renderHudMeta(f, offsetSec);
    if (detailsOpen) renderTelDetails(f, TEL, offsetSec);
    return;
  }
  renderHud._lastF = f;
  renderHud._lastTel = TEL;
  renderHud._lastDetailsOpen = detailsOpen;
  const q = id => document.getElementById(id);
  const gear = q('tp-gear'), thr = q('tp-thr');
  const gCode = String(f[1] || '').toUpperCase();
  if (gear) {
    gear.classList.remove('idle', 'gear-d', 'gear-r', 'gear-p', 'gear-n');
    if (gCode === 'D') gear.classList.add('gear-d');
    else if (gCode === 'R') gear.classList.add('gear-r');
    else if (gCode === 'P') gear.classList.add('gear-p');
    else if (gCode === 'N') gear.classList.add('gear-n');
    gear.textContent = f[1];
  }
  const spd = Math.max(0, Math.round(f[2]));
  q('tp-spd').textContent = spd;   // 停车时 SEI 可能给微负值
  const spdArc = q('sxh-spd-arc');
  if (spdArc) {
    const spdPct = Math.min(100, Math.max(0, spd / 150 * 100));
    if (spdArc.style) spdArc.style.strokeDashoffset = (100 - spdPct).toFixed(1);
    if (spdArc.classList) spdArc.classList.toggle('zero', spdPct <= 0);
  }
  const thrPct = Math.max(0, Math.min(100, Number(f[3]) || 0));
  const brkOn = !!f[5];
  q('tp-thr-n').textContent = brkOn ? 'ON' : String(Math.round(thrPct));
  const pedLbl = q('sxh-ped-lbl');
  if (pedLbl) pedLbl.textContent = brkOn ? 'BRAKE' : 'THR %';
  const pedArc = q('sxh-ped-arc');
  if (pedArc) {
    const pedPct = brkOn ? 100 : thrPct;
    if (pedArc.style) pedArc.style.strokeDashoffset = (100 - pedPct).toFixed(1);
    if (pedArc.classList) {
      pedArc.classList.toggle('brake', brkOn);
      pedArc.classList.toggle('zero', pedPct <= 0);
    }
  }
  if (thr) {
    thr.classList.remove('idle');
    thr.classList.toggle('active', thrPct > 0);
    thr.title = t('油门') + ' ' + f[3] + '%';
  }
  q('tp-brk-n').textContent = brkOn ? t('踩下') : t('未踩');
  q('tp-brk').classList.toggle('on', brkOn);   // 刹车只有布尔量, 不给百分比
  q('tp-brk').title = t('刹车') + ': ' + (brkOn ? t('踩下') : t('未踩'));
  // 转向灯: HUD 由 CSS 的 tpBlink 动画负责闪 (.on 只表示"打了哪边的灯")
  q('tp-bl').classList.toggle('on', f[6] === 1);
  q('tp-br').classList.toggle('on', f[6] === 2);
  q('tp-sig-n').textContent = f[6] === 1 ? '左' : f[6] === 2 ? '右' : '—';
  const apNames = { 1: 'FSD', 2: 'AP', 3: 'TACC' };
  // 自动驾驶状态直接挂在方向盘图标上 (AP/EAP/FSD 共用同一个方向盘)
  const apv = f[7] | 0, st = q('tp-st');
  st.classList.toggle('ap-on', !!apv);
  q('tp-ap-n').textContent = apv ? (apNames[apv] || 'AP') : 'MAN';
  st.title = t('方向盘角度') + ' ' + f[4] + '° · ' + (apv ? ((apNames[apv] || 'AP') + ' ' + t('已启动')) : t('自动驾驶未启动'));
  const ang = Math.max(-400, Math.min(400, Number(f[4]) || 0));
  const stSvg = st.querySelector('svg');
  if (stSvg) stSvg.style.transform = 'rotate(' + ang + 'deg)';
  const rpin = q('sxh-rpin'), angEl = q('sxh-ang');
  if (rpin && rpin.style) rpin.style.left = (50 + Math.max(-46, Math.min(46, ang / 90 * 46))).toFixed(1) + '%';
  if (angEl) {
    const aInt = Math.round(ang);
    angEl.textContent = (aInt > 0 ? '+' : '') + aInt + '°';
  }
  if (typeof renderHudMeta === 'function') renderHudMeta(f, offsetSec);
  if (detailsOpen) renderTelDetails(f, TEL, offsetSec);
}
function toggleTelRows() {
  const details = byId('tp-details');
  if (details.classList.contains('open')) { closeTelDetails(); return; }
  openInspector(libraryCat === 'SentryClips' ? 'file' : 'tel');
}
function closeTelDetails() {
  const details = byId('tp-details'), player = byId('player');
  const wasOpen = details.classList.contains('open');
  details.classList.remove('open');
  byId('tp-details-shade').classList.remove('open');
  if (player) player.classList.remove('inspector-open');
  byId('tp-fold').setAttribute('aria-expanded', 'false');
  byId('tp-fold').classList.remove('on');
  const icFold = byId('ic-fold');
  if (icFold) {
    icFold.setAttribute('aria-expanded', 'false');
    icFold.classList.remove('on');
  }
  if (wasOpen) {
    layoutPlayer();
    if (typeof requestAnimationFrame === 'function') requestAnimationFrame(layoutPlayer);
  }
}

/* ---------- 导出视频水印 (与遥测面板同款) ---------- */
function telFrameAt(t) {
  const fr = TEL.frames;
  let lo = 0, hi = fr.length - 1, ans = fr[0];
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (fr[mid][0] <= t) { ans = fr[mid]; lo = mid + 1; } else { hi = mid - 1; }
  }
  return ans;
}
function rrPath(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r);
  ctx.closePath();
}
function wmPill(ctx, xRight, yMid, text, bg, fg, s) {
  const fs = Math.round(12 * s);
  ctx.font = '700 ' + fs + 'px system-ui,"Segoe UI",sans-serif';
  const pw = ctx.measureText(text).width + Math.round(18 * s), ph = Math.round(24 * s);
  const x = xRight - pw;
  const sh = ctx.shadowBlur;
  ctx.shadowBlur = 0;               // 胶囊是实心色块, 不需要投影
  ctx.fillStyle = bg;
  rrPath(ctx, x, yMid - ph / 2, pw, ph, ph / 2); ctx.fill();
  ctx.shadowBlur = sh;
  ctx.fillStyle = fg;
  ctx.fillText(text, x + Math.round(9 * s), yMid + Math.round(fs * 0.36));
  return x;
}
function drawWm(ctx, t, W) {
  if (!TEL || !TEL.frames || !TEL.frames.length) return;
  const f = telFrameAt(t);
  const s = W / 1280, pad = Math.round(14 * s);
  const h = Math.round(46 * s), yc = h / 2;   // 单行窄条: 1280 宽时约 46px, 仅占画面高度 ~5%
  ctx.save();
  ctx.textBaseline = 'middle';
  // 极淡底 (15% 不透明): 只做一块轻微压暗, 天空/路面几乎不受影响
  ctx.shadowBlur = 0;
  ctx.fillStyle = 'rgba(13,18,26,.15)';
  ctx.fillRect(0, 0, W, h);
  // 文字加深色投影, 保证在明亮天空上也能看清
  ctx.shadowColor = 'rgba(0,0,0,.8)';
  ctx.shadowBlur = Math.round(5 * s);
  ctx.shadowOffsetY = Math.round(1.2 * s);
  // 左: 日期时间 + 城市/位置
  ctx.textAlign = 'left';
  ctx.font = '600 ' + Math.round(14 * s) + 'px system-ui,"Segoe UI",sans-serif';
  ctx.fillStyle = '#fff';
  const dateStr = telT0 ? fmtTelDate(new Date(telT0.getTime() + f[0] * 1000)) : '';
  ctx.fillText(dateStr, pad, yc + Math.round(1 * s));
  const dw = ctx.measureText(dateStr).width;
  const loc = [(TEL_META || {}).city, (TEL_META || {}).street].filter(Boolean).join(' · ');
  if (loc) {
    ctx.font = '500 ' + Math.round(13 * s) + 'px system-ui,"Segoe UI",sans-serif';
    ctx.fillStyle = '#eef3f8';
    ctx.fillText(loc, pad + dw + Math.round(10 * s), yc + Math.round(1 * s));
  }
  // 右侧自右向左: 油门 / 刹车 / 挡位 / 转向灯 / 车速
  let xr = W - pad;
  xr = wmPill(ctx, xr, yc, f[3] + '%', '#1f7ae0', '#fff', s) - Math.round(8 * s);
  xr = wmPill(ctx, xr, yc, '刹车',
    f[5] ? '#ff453a' : 'rgba(32,40,50,.5)', f[5] ? '#fff' : '#eef3f8', s) - Math.round(12 * s);
  // 挡位圆徽
  ctx.shadowBlur = 0;

  const gr = Math.round(13 * s);
  ctx.fillStyle = '#34c759';
  ctx.beginPath(); ctx.arc(xr - gr, yc, gr, 0, Math.PI * 2); ctx.fill();
  ctx.fillStyle = '#fff'; ctx.textAlign = 'center';
  ctx.font = '800 ' + Math.round(14 * s) + 'px system-ui,"Segoe UI",sans-serif';
  ctx.fillText(f[1], xr - gr, yc + Math.round(1 * s));
  xr -= gr * 2 + Math.round(10 * s);
  // 转向灯三角 (右/左): 打灯是"一闪一闪", 不是常亮 (0.4s 一个节拍, 与导出视频里的水印同相位)
  const triS = Math.round(9 * s);
  const blinkOn = (Math.floor(t / 0.4) % 2) === 0;
  ctx.fillStyle = (f[6] === 2 && blinkOn) ? '#f59e0b' : '#4a545f';
  ctx.beginPath(); ctx.moveTo(xr - triS, yc - triS * 0.62); ctx.lineTo(xr - triS, yc + triS * 0.62); ctx.lineTo(xr, yc); ctx.closePath(); ctx.fill();
  xr -= triS + Math.round(7 * s);
  ctx.fillStyle = (f[6] === 1 && blinkOn) ? '#f59e0b' : '#4a545f';
  ctx.beginPath(); ctx.moveTo(xr, yc - triS * 0.62); ctx.lineTo(xr, yc + triS * 0.62); ctx.lineTo(xr - triS, yc); ctx.closePath(); ctx.fill();
  xr -= triS + Math.round(12 * s);
  // 车速 (先画右侧单位, 再画数字, 保证 "数字 km/h" 顺序)
  ctx.shadowBlur = Math.round(4 * s);   // 文字恢复投影
  ctx.textAlign = 'right';
  ctx.font = '500 ' + Math.round(11 * s) + 'px system-ui,"Segoe UI",sans-serif';
  ctx.fillStyle = '#eef3f8';
  ctx.fillText('km/h', xr, yc + Math.round(1 * s));
  xr -= ctx.measureText('km/h').width + Math.round(6 * s);
  ctx.font = '800 ' + Math.round(22 * s) + 'px system-ui,"Segoe UI",sans-serif';
  ctx.fillStyle = '#fff';
  const sp = String(Math.max(0, Math.round(f[2])));
  ctx.fillText(sp, xr, yc + Math.round(1 * s));
  // AP 方向盘徽标: 开了辅助驾驶 = 橙红实心圆 + 白色方向盘, 没开 = 深灰半透明圆 + 灰色方向盘
  // (以前没开就直接不画, 看起来像"没有这个图标"; 现在常显, 只区分状态)
  xr -= ctx.measureText(sp).width + Math.round(9 * s);
  const apv = f[7] | 0;
  wmApWheel(ctx, xr, yc, s, apv !== 0);
  ctx.restore();
}
function wmApWheel(ctx, xRight, yMid, s, on) {
  // 圆形徽标 + 方向盘图形 (与遥测面板里的方向盘图标同款): 圆环 + 横辐 + 竖辐 + 中心毂
  const R = Math.round(11 * s), cx = xRight - R, cy = yMid;
  const sh = ctx.shadowBlur;
  ctx.shadowBlur = 0;                       // 实心色块, 不要投影
  if (on) {
    // 启动: 蓝色渐变 (与车机上 AP 图标同色), 不再是橙红
    const g = ctx.createLinearGradient(cx - R, cy - R, cx + R, cy + R);
    g.addColorStop(0, '#2f7cf6'); g.addColorStop(1, '#1d5fd0');
    ctx.fillStyle = g;
  } else {
    ctx.fillStyle = 'rgba(38,46,56,.62)';   // 未启动: 中性灰底, 图标可见但明显灰掉
  }
  ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2); ctx.fill();
  const ir = R * 0.60, lw = Math.max(1.2 * s, R * 0.13);
  const col = on ? '#fff' : '#c3ccd6';
  ctx.strokeStyle = col; ctx.fillStyle = col; ctx.lineWidth = lw;
  ctx.beginPath(); ctx.arc(cx, cy, ir, 0, Math.PI * 2); ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(cx - ir, cy); ctx.lineTo(cx + ir, cy);
  ctx.moveTo(cx, cy); ctx.lineTo(cx, cy + ir);
  ctx.stroke();
  ctx.beginPath(); ctx.arc(cx, cy, R * 0.16, 0, Math.PI * 2); ctx.fill();
  ctx.shadowBlur = sh;
  return cx - R - Math.round(8 * s);
}
function updateHud(t) {
  if (!TEL || !TEL.frames || !TEL.frames.length) {
    if (typeof renderHudMeta === 'function') renderHudMeta(null, t);
    if (typeof byId === 'function' && byId('tp-details')?.classList?.contains?.('open') &&
        (typeof inspectorTab === 'undefined' || inspectorTab === 'tel') &&
        typeof renderTelDetails === 'function') {
      renderTelDetails(null, null, t);
    }
    return;
  }
  const fr = TEL.frames;
  let lo = 0, hi = fr.length - 1, ans = fr[0];
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (fr[mid][0] <= t) { ans = fr[mid]; lo = mid + 1; } else { hi = mid - 1; }
  }
  renderHud(ans, t);
  if (typeof syncGforceHud === 'function') syncGforceHud(t);
}

/* ---------- F1 悬浮三轴加速度 HUD (摩擦圆 + 垂直冲击标尺 + 5s 颠簸波形) ---------- */
const G_ACCEL = 9.80665;
const GHUD_POSITIONS = ['br', 'bl', 'tr'];
const GHUD_STORAGE_KEY = 'tsf_ghud_s2_panel';
let ghudEnabled = (typeof localStorage !== 'undefined' && localStorage.getItem(GHUD_STORAGE_KEY) === 'on');
let ghudUnit = (typeof localStorage !== 'undefined' && localStorage.getItem('tsf_ghud_unit')) === 'mps2' ? 'mps2' : 'g';
let ghudPos = (typeof localStorage !== 'undefined' && GHUD_POSITIONS.includes(localStorage.getItem('tsf_ghud_pos'))) ? localStorage.getItem('tsf_ghud_pos') : 'br';
let ghudRaf = 0, ghudRippleAt = 0, ghudLastShock = 0, ghudLastTime = 0, ghudPrefsSig = '';

function isGhudCanvasVisible(wrap) {
  if (!wrap || wrap.hidden) return false;
  if (wrap.offsetParent === null) return false;
  if (typeof getComputedStyle === 'function') {
    try { if (getComputedStyle(wrap).display === 'none') return false; } catch {}
  }
  return true;
}

function gforcePrefixPeaks(frames) {
  const n = frames.length;
  if (frames._gfPeaks && frames._gfPeaks.len === n) return frames._gfPeaks;
  const brake = new Float64Array(n), accel = new Float64Array(n);
  const left = new Float64Array(n), right = new Float64Array(n);
  const xy = new Float64Array(n), zPos = new Float64Array(n), zNeg = new Float64Array(n);
  let mBrake = 0, mAccel = 0, mLeft = 0, mRight = 0, mXy = 0, mZPos = 0, mZNeg = 0;
  for (let i = 0; i < n; i++) {
    const fr = frames[i];
    const gx = -(Number(fr && fr[11]) || 0) / G_ACCEL;
    const gy = (Number(fr && fr[12]) || 0) / G_ACCEL;
    const gz = (Number(fr && fr[13]) || 0) / G_ACCEL;
    const tot = Math.hypot(gx, gy);
    if (gy > mBrake) mBrake = gy;
    if (-gy > mAccel) mAccel = -gy;
    if (-gx > mLeft) mLeft = -gx;
    if (gx > mRight) mRight = gx;
    if (tot > mXy) mXy = tot;
    if (gz > mZPos) mZPos = gz;
    if (-gz > mZNeg) mZNeg = -gz;
    brake[i] = mBrake; accel[i] = mAccel; left[i] = mLeft; right[i] = mRight;
    xy[i] = mXy; zPos[i] = mZPos; zNeg[i] = mZNeg;
  }
  const pf = { len: n, brake, accel, left, right, xy, zPos, zNeg };
  try { Object.defineProperty(frames, '_gfPeaks', { value: pf, configurable: true, writable: true }); }
  catch { frames._gfPeaks = pf; }
  return pf;
}

function gforceVector(frame) {
  // 经 F50 实车 SEI 标定: ax<0 左转 / ax>0 右转, ay>0 制动 / ay<0 加速, az 已扣除重力。
  // 转换为保时捷 / F1 惯性体感方向 (碗中小球): 制动向上(+gy), 加速向下(-gy), 左转甩向右(+gx), 右转甩向左(-gx)。
  const ax = Number(frame && frame[11]) || 0;
  const ay = Number(frame && frame[12]) || 0;
  const az = Number(frame && frame[13]) || 0;
  const gx = -ax / G_ACCEL;
  const gy = ay / G_ACCEL;
  const gz = az / G_ACCEL;
  return { ax, ay, az, gx, gy, gz, total: Math.hypot(gx, gy) };
}

function gforceZoneColor(g) {
  if (g >= 0.45) return '#f43f5e';
  if (g >= 0.25) return '#f59e0b';
  return '#38bdf8';
}

function gforceShockColor(absGz) {
  if (absGz >= 0.28) return '#f43f5e';
  if (absGz >= 0.16) return '#f59e0b';
  return '#38bdf8';
}

function gforceSlice(frames, t, windowSec = 5.0, trailSec = 1.6, needHistory = true) {
  if (!frames || !frames.length) return null;
  let lo = 0, hi = frames.length - 1, idx = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (frames[mid][0] <= t) { idx = mid; lo = mid + 1; } else { hi = mid - 1; }
  }
  const f0 = frames[idx], f1 = frames[idx + 1];
  let cur;
  if (f1 && f1[0] > f0[0] && f1[0] - f0[0] <= 0.35 && t >= f0[0]) {
    const ratio = Math.max(0, Math.min(1, (t - f0[0]) / (f1[0] - f0[0])));
    cur = gforceVector([
      t, f0[1], f0[2], f0[3], f0[4], f0[5], f0[6], f0[7], f0[8], f0[9], f0[10],
      (Number(f0[11]) || 0) + ((Number(f1[11]) || 0) - (Number(f0[11]) || 0)) * ratio,
      (Number(f0[12]) || 0) + ((Number(f1[12]) || 0) - (Number(f0[12]) || 0)) * ratio,
      (Number(f0[13]) || 0) + ((Number(f1[13]) || 0) - (Number(f0[13]) || 0)) * ratio
    ]);
  } else {
    cur = gforceVector(f0);
  }
  const pf = gforcePrefixPeaks(frames);
  const brake = Math.max(pf.brake[idx], cur.gy);
  const accel = Math.max(pf.accel[idx], -cur.gy);
  const left = Math.max(pf.left[idx], -cur.gx);
  const right = Math.max(pf.right[idx], cur.gx);
  const xy = Math.max(pf.xy[idx], cur.total);
  const zPos = Math.max(pf.zPos[idx], cur.gz);
  const zNeg = Math.max(pf.zNeg[idx], -cur.gz);
  const trail = [], zWave = [];
  if (needHistory) {
    const trailMin = t - trailSec, waveMin = t - windowSec;
    const minT = Math.min(trailMin, waveMin);
    let hLo = 0, hHi = idx, startIdx = idx;
    while (hLo <= hHi) {
      const mid = (hLo + hHi) >> 1;
      if (frames[mid][0] >= minT) { startIdx = mid; hHi = mid - 1; } else { hLo = mid + 1; }
    }
    for (let i = startIdx; i <= idx; i++) {
      const fr = frames[i];
      const ft = fr[0];
      if (ft > t) break;
      if (ft >= trailMin) {
        const gx = -(Number(fr && fr[11]) || 0) / G_ACCEL;
        const gy = (Number(fr && fr[12]) || 0) / G_ACCEL;
        trail.push({ gx, gy, age: trailSec > 0 ? Math.max(0, Math.min(1, (ft - trailMin) / trailSec)) : 1 });
      }
      if (ft >= waveMin) {
        const gz = (Number(fr && fr[13]) || 0) / G_ACCEL;
        zWave.push({ dt: ft - t, gz });
      }
    }
    trail.push({ gx: cur.gx, gy: cur.gy, age: 1 });
    zWave.push({ dt: 0, gz: cur.gz });
  }
  const refMax = Math.max(xy, cur.total);
  const scaleG = refMax <= 0.46 ? 0.5 : (refMax <= 0.94 ? 1.0 : 1.5);
  return {
    current: cur,
    trail,
    zWave,
    peaks: { brake, accel, left, right, lat: Math.max(left, right), xy, z: Math.max(zPos, zNeg), zPos, zNeg },
    scaleG
  };
}

function fmtGVal(g, signed) {
  const num = ghudUnit === 'mps2' ? g * G_ACCEL : g;
  const fixed = ghudUnit === 'mps2' ? num.toFixed(1) : num.toFixed(2);
  if (!signed) return fixed;
  if (Math.abs(num) < (ghudUnit === 'mps2' ? 0.05 : 0.005)) return ghudUnit === 'mps2' ? '0.0' : '0.00';
  return (num > 0 ? '+' : '') + fixed;
}

function stopGforceLoop() {
  if (ghudRaf && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(ghudRaf);
  ghudRaf = 0;
}

function applyGforcePrefs() {
  const wrap = document.getElementById('ghud-wrap');
  const box = document.getElementById('ghud');
  const pill = document.getElementById('ghud-pill');
  const ubtn = document.getElementById('ghud-unit');
  const hasTel = !!(TEL && TEL.frames && TEL.frames.length && libraryCat !== 'SentryClips');
  if (wrap) {
    wrap.dataset.pos = ghudPos;
    wrap.hidden = !(hasTel && ghudEnabled);
    wrap.classList.toggle('collapsed', !ghudEnabled);
  }
  if (box) box.hidden = !ghudEnabled;
  if (pill) pill.hidden = true;
  if (ubtn) ubtn.textContent = ghudUnit === 'mps2' ? 'm/s²' : 'G';
  const sxhBox = document.getElementById('sxh-gbox');
  if (sxhBox && sxhBox.classList) sxhBox.classList.toggle('collapsed', !hasTel || ghudEnabled);
  ghudPrefsSig = (hasTel ? '1' : '0') + '|' + (ghudEnabled ? '1' : '0') + '|' + ghudUnit + '|' + ghudPos;
}

function resetGforceHud() {
  stopGforceLoop();
  ghudRippleAt = 0;
  ghudLastShock = 0;
  ghudLastTime = 0;
  ghudPrefsSig = '';
  const wrap = document.getElementById('ghud-wrap');
  if (wrap) wrap.hidden = true;
  const sxhBox = document.getElementById('sxh-gbox');
  if (sxhBox && sxhBox.classList) sxhBox.classList.add('collapsed');
  const sxhGl = document.getElementById('sxh-gline');
  if (sxhGl) sxhGl._last = '';
  const sxhZpk = document.getElementById('sxh-zpk');
  if (sxhZpk) sxhZpk.textContent = ghudUnit === 'mps2' ? '0.0' : '0.00';
  const bumpCv = document.getElementById('sxh-bump-cv');
  if (bumpCv && typeof bumpCv.getContext === 'function') {
    const bctx = bumpCv.getContext('2d');
    if (bctx) bctx.clearRect(0, 0, bumpCv.width || 184, bumpCv.height || 44);
  }
}

function toggleGforceHud(open, e) {
  if (e) e.stopPropagation();
  ghudEnabled = open === undefined ? !ghudEnabled : !!open;
  try { if (typeof localStorage !== 'undefined') localStorage.setItem(GHUD_STORAGE_KEY, ghudEnabled ? 'on' : 'off'); } catch {}
  applyGforcePrefs();
  const curT = typeof playbackOffset === 'function' ? playbackOffset() : ghudLastTime;
  if (ghudEnabled) syncGforceHud(curT);
  else {
    stopGforceLoop();
    renderGforceHud(curT);
  }
}

function toggleGforceUnit(e) {
  if (e) e.stopPropagation();
  ghudUnit = ghudUnit === 'g' ? 'mps2' : 'g';
  try { if (typeof localStorage !== 'undefined') localStorage.setItem('tsf_ghud_unit', ghudUnit); } catch {}
  applyGforcePrefs();
  syncGforceHud(typeof playbackOffset === 'function' ? playbackOffset() : ghudLastTime);
}

function cycleGforcePos(e) {
  if (e) e.stopPropagation();
  ghudPos = GHUD_POSITIONS[(GHUD_POSITIONS.indexOf(ghudPos) + 1) % GHUD_POSITIONS.length];
  try { if (typeof localStorage !== 'undefined') localStorage.setItem('tsf_ghud_pos', ghudPos); } catch {}
  applyGforcePrefs();
}

function drawGforceCanvas(slice, nowMs) {
  const canvas = document.getElementById('ghud-canvas');
  if (!canvas || typeof canvas.getContext !== 'function') return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const cssW = canvas.clientWidth || 116, cssH = canvas.clientHeight || 88;
  const pxW = Math.round(cssW * dpr), pxH = Math.round(cssH * dpr);
  if (canvas.width !== pxW || canvas.height !== pxH) { canvas.width = pxW; canvas.height = pxH; }
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, cssW, cssH);

  // 左侧摩擦圆 + 右侧 Az 垂直冲击标尺 (高通透背景下加微弱投影保清晰)
  const dialSize = Math.min(cssH, Math.round(cssW * 0.74));
  const cx = Math.round(dialSize / 2), cy = Math.round(cssH / 2);
  const R = Math.max(22, Math.floor(dialSize / 2) - 5);
  const { current, trail, peaks, scaleG } = slice;
  const zoneCol = gforceZoneColor(current.total);

  ctx.shadowColor = 'rgba(0,0,0,0.85)';
  ctx.shadowBlur = 2.5;

  // 外环与内环刻度
  ctx.strokeStyle = 'rgba(255,255,255,0.34)';
  ctx.lineWidth = 1;
  ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2); ctx.stroke();

  ctx.save();
  ctx.setLineDash([2, 2.5]);
  ctx.strokeStyle = 'rgba(255,255,255,0.22)';
  ctx.beginPath(); ctx.arc(cx, cy, R * 0.5, 0, Math.PI * 2); ctx.stroke();
  ctx.restore();

  // 十字准星
  ctx.strokeStyle = 'rgba(255,255,255,0.2)';
  ctx.beginPath();
  ctx.moveTo(cx - R, cy); ctx.lineTo(cx + R, cy);
  ctx.moveTo(cx, cy - R); ctx.lineTo(cx, cy + R);
  ctx.stroke();

  // 中心极简俯视车身轮廓
  const cw = Math.max(5, R * 0.17), ch = Math.max(10, R * 0.36);
  ctx.strokeStyle = 'rgba(255,255,255,0.32)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.roundRect ? ctx.roundRect(cx - cw / 2, cy - ch / 2, cw, ch, cw * 0.42) : ctx.rect(cx - cw / 2, cy - ch / 2, cw, ch);
  ctx.stroke();

  // 四向极值包络多边形 (Porsche / 小米 SU7 风格)
  const clampR = g => Math.min(1, Math.max(0, g / scaleG)) * R;
  const pTop = clampR(peaks.brake), pBot = clampR(peaks.accel), pLeft = clampR(peaks.left), pRight = clampR(peaks.right);
  if (pTop > 1 || pBot > 1 || pLeft > 1 || pRight > 1) {
    ctx.beginPath();
    ctx.moveTo(cx, cy - pTop);
    ctx.lineTo(cx + pRight, cy);
    ctx.lineTo(cx, cy + pBot);
    ctx.lineTo(cx - pLeft, cy);
    ctx.closePath();
    ctx.fillStyle = 'rgba(56,189,248,0.16)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(125,211,252,0.58)';
    ctx.lineWidth = 1;
    ctx.stroke();
    // 轴向峰值小刻度钉
    ctx.fillStyle = 'rgba(186,230,253,0.92)';
    [[cx, cy - pTop, pTop], [cx, cy + pBot, pBot], [cx - pLeft, cy, pLeft], [cx + pRight, cy, pRight]].forEach(([px, py, mag]) => {
      if (mag > 2) { ctx.beginPath(); ctx.arc(px, py, 1.5, 0, Math.PI * 2); ctx.fill(); }
    });
  }

  // Z 轴强烈颠簸涟漪 (底盘滤震联动, 遵循 reduced-motion)
  const reducedMotion = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion:reduce)').matches;
  if (!reducedMotion && ghudRippleAt && nowMs - ghudRippleAt < 460) {
    const p = (nowMs - ghudRippleAt) / 460;
    ctx.strokeStyle = 'rgba(245,158,11,' + ((1 - p) * 0.72).toFixed(3) + ')';
    ctx.lineWidth = 1.6 * (1 - p * 0.5);
    ctx.beginPath(); ctx.arc(cx, cy, R * (0.72 + p * 0.34), 0, Math.PI * 2); ctx.stroke();
  }

  // 方位标注与当前量程 (随单位按钮同步, 不重复加单位字)
  ctx.font = '600 ' + (R < 30 ? 7 : 8) + 'px system-ui,-apple-system,sans-serif';
  ctx.fillStyle = 'rgba(232,240,250,0.88)';
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.fillText(t('制'), cx, cy - R + 6.5);
  ctx.fillText(t('加'), cx, cy + R - 6.5);
  ctx.fillText(t('左'), cx - R + 6.5, cy);
  ctx.fillText(t('右'), cx + R - 6.5, cy);
  ctx.font = '600 ' + (R < 30 ? 6.5 : 7.2) + 'px ui-monospace,Consolas,monospace';
  ctx.fillStyle = 'rgba(220,232,246,0.85)';
  ctx.textAlign = 'right';
  const scaleLbl = ghudUnit === 'mps2' ? (scaleG * G_ACCEL).toFixed(1) : scaleG.toFixed(1);
  ctx.fillText(scaleLbl, cx + R + 1, cy - R + 2);

  // 彗星拖尾残影 (最近 1.6s)
  const mapPt = (gx, gy) => {
    const mag = Math.hypot(gx, gy);
    const lim = mag > scaleG ? scaleG / mag : 1;
    return [cx + (gx * lim / scaleG) * R, cy - (gy * lim / scaleG) * R];
  };
  if (trail.length > 1) {
    for (let i = 1; i < trail.length; i++) {
      const a = trail[i - 1], b = trail[i];
      const [x0, y0] = mapPt(a.gx, a.gy), [x1, y1] = mapPt(b.gx, b.gy);
      ctx.strokeStyle = zoneCol;
      ctx.globalAlpha = Math.pow(b.age, 1.7) * 0.72;
      ctx.lineWidth = 1.0 + b.age * 2.0;
      ctx.lineCap = 'round';
      ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }

  // 矢量连线 + 发光 G-Ball 核心
  const [bx, by] = mapPt(current.gx, current.gy);
  ctx.strokeStyle = zoneCol;
  ctx.globalAlpha = 0.45;
  ctx.lineWidth = 1.2;
  ctx.beginPath(); ctx.moveTo(cx, cy); ctx.lineTo(bx, by); ctx.stroke();
  ctx.globalAlpha = 1;

  const grad = ctx.createRadialGradient(bx, by, 0.5, bx, by, 9);
  grad.addColorStop(0, zoneCol);
  grad.addColorStop(1, 'rgba(56,189,248,0)');
  ctx.fillStyle = grad;
  ctx.beginPath(); ctx.arc(bx, by, 9, 0, Math.PI * 2); ctx.fill();

  ctx.fillStyle = '#ffffff';
  ctx.beginPath(); ctx.arc(bx, by, 3.1, 0, Math.PI * 2); ctx.fill();
  ctx.strokeStyle = zoneCol;
  ctx.lineWidth = 1.4;
  ctx.stroke();

  // 右侧垂直冲击标尺 (Az: 中轴 0, 上 +Z / 下 -Z, 量程 ±0.45G)
  const barX = dialSize + Math.max(6, Math.round((cssW - dialSize - 8) / 2));
  const barW = 6, barTop = cy - R + 6, barH = (R - 6) * 2, barMid = cy;
  ctx.fillStyle = 'rgba(255,255,255,0.1)';
  ctx.beginPath();
  ctx.roundRect ? ctx.roundRect(barX, barTop, barW, barH, 3) : ctx.rect(barX, barTop, barW, barH);
  ctx.fill();
  // 中线 0
  ctx.strokeStyle = 'rgba(255,255,255,0.38)';
  ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(barX - 2, barMid); ctx.lineTo(barX + barW + 2, barMid); ctx.stroke();
  // 峰值刻度线
  const zMax = 0.45;
  const zp = Math.min(1, peaks.zPos / zMax) * (barH / 2);
  const zn = Math.min(1, peaks.zNeg / zMax) * (barH / 2);
  ctx.fillStyle = 'rgba(245,158,11,0.75)';
  if (zp > 1.5) ctx.fillRect(barX - 1, barMid - zp, barW + 2, 1.5);
  if (zn > 1.5) ctx.fillRect(barX - 1, barMid + zn - 1.5, barW + 2, 1.5);
  // 实时 Az 填充条
  const zFrac = Math.max(-1, Math.min(1, current.gz / zMax));
  const zLen = zFrac * (barH / 2);
  ctx.fillStyle = gforceShockColor(Math.abs(current.gz));
  if (Math.abs(zLen) >= 0.8) {
    ctx.fillRect(barX, zLen > 0 ? barMid - zLen : barMid, barW, Math.abs(zLen));
  }
  ctx.font = '700 7px ui-monospace,Consolas,monospace';
  ctx.fillStyle = 'rgba(159,176,198,0.72)';
  ctx.textAlign = 'center';
  ctx.fillText('+Z', barX + barW / 2, barTop - 5);
  ctx.fillText('-Z', barX + barW / 2, barTop + barH + 6);
  ctx.restore();
}

function drawGforceWave(slice, canvasId = 'ghud-wave', fallbackW = 152, fallbackH = 20) {
  const canvas = document.getElementById(canvasId);
  if (!canvas || typeof canvas.getContext !== 'function') return;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const cssW = canvas.clientWidth || fallbackW, cssH = canvas.clientHeight || fallbackH;
  const pxW = Math.round(cssW * dpr), pxH = Math.round(cssH * dpr);
  if (canvas.width !== pxW || canvas.height !== pxH) { canvas.width = pxW; canvas.height = pxH; }
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, cssW, cssH);
  ctx.shadowColor = 'rgba(0,0,0,0.85)';
  ctx.shadowBlur = 2.5;
  const mid = cssH / 2, zRange = Math.max(0.35, Math.min(0.65, slice.peaks.z * 1.15));

  ctx.save();
  ctx.setLineDash([2, 2]);
  ctx.strokeStyle = 'rgba(255,255,255,0.14)';
  ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(0, mid); ctx.lineTo(cssW, mid); ctx.stroke();
  ctx.restore();

  const pts = slice.zWave;
  if (pts.length > 1) {
    const mapX = dt => Math.max(0, Math.min(cssW, ((dt + 5.0) / 5.0) * (cssW - 3)));
    const mapY = gz => Math.max(1.5, Math.min(cssH - 1.5, mid - (gz / zRange) * (mid - 2)));
    // 极淡波形面积填充
    ctx.beginPath();
    ctx.moveTo(mapX(pts[0].dt), mid);
    for (let i = 0; i < pts.length; i++) ctx.lineTo(mapX(pts[i].dt), mapY(pts[i].gz));
    ctx.lineTo(mapX(pts[pts.length - 1].dt), mid);
    ctx.closePath();
    ctx.fillStyle = 'rgba(56,189,248,0.13)';
    ctx.fill();
    // 分段着色的尖峰心电图
    ctx.lineWidth = 1.35;
    ctx.lineJoin = 'round';
    for (let i = 1; i < pts.length; i++) {
      const p0 = pts[i - 1], p1 = pts[i];
      ctx.strokeStyle = gforceShockColor(Math.max(Math.abs(p0.gz), Math.abs(p1.gz)));
      ctx.beginPath();
      ctx.moveTo(mapX(p0.dt), mapY(p0.gz));
      ctx.lineTo(mapX(p1.dt), mapY(p1.gz));
      ctx.stroke();
    }
    const last = pts[pts.length - 1];
    const lx = mapX(last.dt), ly = mapY(last.gz);
    ctx.fillStyle = gforceShockColor(Math.abs(last.gz));
    ctx.beginPath(); ctx.arc(lx, ly, 2.2, 0, Math.PI * 2); ctx.fill();
  }
  ctx.restore();
}

function renderGforceHud(t) {
  const wrap = document.getElementById('ghud-wrap');
  const sxhBox = document.getElementById('sxh-gbox');
  if (!wrap && !sxhBox) return;
  if (!TEL || !TEL.frames || !TEL.frames.length || libraryCat === 'SentryClips') {
    ghudPrefsSig = '';
    if (wrap) wrap.hidden = true;
    if (sxhBox && sxhBox.classList) sxhBox.classList.add('collapsed');
    stopGforceLoop();
    return;
  }
  const prefSig = '1|' + (ghudEnabled ? '1' : '0') + '|' + ghudUnit + '|' + ghudPos;
  if (prefSig !== ghudPrefsSig) applyGforcePrefs();
  const canvasVis = ghudEnabled && isGhudCanvasVisible(wrap);
  const bumpCv = !ghudEnabled ? document.getElementById('sxh-bump-cv') : null;
  const inlineWaveVis = !!(bumpCv && bumpCv.offsetParent !== null);
  const slice = gforceSlice(TEL.frames, t, 5.0, 1.6, canvasVis || inlineWaveVis);
  if (!slice) return;
  ghudLastTime = t;
  const { current, peaks, scaleG } = slice;
  const col = gforceZoneColor(current.total);
  const totTxt = fmtGVal(current.total, false);
  if (!ghudEnabled) {
    const sxhAx = document.getElementById('sxh-ax');
    const sxhAy = document.getElementById('sxh-ay');
    const sxhAz = document.getElementById('sxh-az');
    const axTxt = fmtGVal(current.gx, true), ayTxt = fmtGVal(current.gy, true), azTxt = fmtGVal(current.gz, true);
    if (sxhAx && sxhAx.textContent !== axTxt) sxhAx.textContent = axTxt;
    if (sxhAy && sxhAy.textContent !== ayTxt) sxhAy.textContent = ayTxt;
    if (sxhAz && sxhAz.textContent !== azTxt) sxhAz.textContent = azTxt;
    const sxhGl = document.getElementById('sxh-gline');
    const sxhGb = document.getElementById('sxh-gball');
    if (sxhGl && sxhGb && typeof sxhGl.setAttribute === 'function') {
      const mag = Math.hypot(current.gx, current.gy);
      const lim = mag > scaleG ? scaleG / mag : 1;
      const bx = (16 + (current.gx * lim / scaleG) * 10.5).toFixed(1);
      const by = (16 - (current.gy * lim / scaleG) * 10.5).toFixed(1);
      const gSig = bx + '|' + by + '|' + col;
      if (sxhGl._last !== gSig) {
        sxhGl._last = gSig;
        sxhGl.setAttribute('x2', bx); sxhGl.setAttribute('y2', by); sxhGl.setAttribute('stroke', col);
        sxhGb.setAttribute('cx', bx); sxhGb.setAttribute('cy', by); sxhGb.setAttribute('fill', col);
      }
    }
    const sxhZpk = document.getElementById('sxh-zpk');
    if (sxhZpk) {
      const zAbs = Math.abs(current.gz);
      const zTxt = fmtGVal(zAbs, false);
      if (sxhZpk.textContent !== zTxt) sxhZpk.textContent = zTxt;
      const zCol = zAbs >= 0.16 ? gforceShockColor(zAbs) : '#cbd6e4';
      if (sxhZpk.style && sxhZpk.style.color !== zCol) sxhZpk.style.color = zCol;
    }
    if (inlineWaveVis) drawGforceWave(slice, 'sxh-bump-cv', 92, 22);
    return;
  }
  if (!canvasVis) return;

  const nowMs = typeof performance !== 'undefined' ? performance.now() : Date.now();
  if (Math.abs(current.gz) >= 0.18 && nowMs - ghudLastShock > 360) {
    ghudRippleAt = nowMs;
    ghudLastShock = nowMs;
  }
  const dot = document.getElementById('ghud-dot');
  if (dot) dot.style.backgroundColor = col;
  const tot = document.getElementById('ghud-total');
  if (tot) tot.textContent = totTxt;
  const ayEl = document.getElementById('ghud-ay');
  const axEl = document.getElementById('ghud-ax');
  const azEl = document.getElementById('ghud-az');
  const pkEl = document.getElementById('ghud-pk');
  const zpkEl = document.getElementById('ghud-zpk');
  if (ayEl) ayEl.textContent = fmtGVal(current.gy, true);
  if (axEl) axEl.textContent = fmtGVal(current.gx, true);
  if (azEl) azEl.textContent = fmtGVal(current.gz, true);
  if (pkEl) {
    pkEl.textContent = fmtGVal(peaks.xy, false);
    pkEl.style.color = peaks.xy >= 0.25 ? gforceZoneColor(peaks.xy) : '#f4f7fb';
  }
  if (zpkEl) {
    zpkEl.textContent = fmtGVal(peaks.z, false);
    zpkEl.style.color = peaks.z >= 0.18 ? gforceShockColor(peaks.z) : '#cbd6e4';
  }
  drawGforceCanvas(slice, nowMs);
  drawGforceWave(slice, 'ghud-wave', 152, 20);
}

function gforceLoop() {
  ghudRaf = 0;
  const wrap = document.getElementById('ghud-wrap');
  if (!ghudEnabled || !isGhudCanvasVisible(wrap) || !TEL || !TEL.frames || !TEL.frames.length || libraryCat === 'SentryClips' || !wantedPlay || atEnd || (typeof document !== 'undefined' && document.hidden)) return;
  renderGforceHud(typeof playbackOffset === 'function' ? playbackOffset() : ghudLastTime);
  if (typeof requestAnimationFrame === 'function') ghudRaf = requestAnimationFrame(gforceLoop);
}

function syncGforceHud(t) {
  renderGforceHud(t);
  const wrap = document.getElementById('ghud-wrap');
  if (ghudEnabled && isGhudCanvasVisible(wrap) && TEL && TEL.frames && TEL.frames.length && libraryCat !== 'SentryClips' && wantedPlay && !atEnd && !(typeof document !== 'undefined' && document.hidden)) {
    if (!ghudRaf && typeof requestAnimationFrame === 'function') ghudRaf = requestAnimationFrame(gforceLoop);
  } else {
    stopGforceLoop();
  }
}

const _ghudWrapEl = document.getElementById('ghud-wrap');
if (_ghudWrapEl && typeof _ghudWrapEl.addEventListener === 'function') {
  _ghudWrapEl.addEventListener('dblclick', e => e.stopPropagation());
  _ghudWrapEl.addEventListener('click', e => e.stopPropagation());
}
window.addEventListener('resize', () => { if (document.getElementById('player').classList.contains('open')) { layoutPlayer(); if (TEL && typeof renderGforceHud === 'function') renderGforceHud(playbackOffset()); } });

let liveTimer = null, liveWaitTimer = null, liveReading = false, liveStream = null, liveDirty = false, liveSignature = '';
function stopLiveWaitPoll() {
  if (liveWaitTimer) { clearInterval(liveWaitTimer); liveWaitTimer = null; }
}
function scheduleLiveWaitPoll() {
  if (!liveMode || !followLatest || !atEnd) { stopLiveWaitPoll(); return; }
  if (liveWaitTimer) return;
  // 最新段播完等待下一段时缩短轮询间隔 (2.5s), 即使 SSE 断连也能第一时间自动接续播放
  liveWaitTimer = setInterval(() => {
    if (!liveMode || !followLatest || !atEnd) { stopLiveWaitPoll(); return; }
    liveTick(false);
  }, 2500);
}
function newClientId() {
  return Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(16).padStart(8, '0')).join('');
}
const demandClient = newClientId();
let demandRevision = 0, demandTimer = null, activeDemand = null, demandPreviewWatch = '';
function postDemand(body, closing = false) {
  return fetch('/api/live/demand', {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify(body), keepalive:closing}).catch(() => {});
}
function releaseDemand() {
  clearInterval(demandTimer);
  demandTimer = null;
  const closingWatch = demandPreviewWatch || (activeDemand && activeDemand.watch) || '';
  if (activeDemand || closingWatch) {
    const payload = {client:demandClient, rev:++demandRevision, q:'orig', paths:[], closed:true};
    if (closingWatch) payload.watch = closingWatch;
    postDemand(payload, true);
  }
  demandPreviewWatch = '';
  activeDemand = null;
}
function updateDemand(nextFile) {
  if (!cur) return;
  if (curQ === 'orig') {
    clearInterval(demandTimer);
    demandTimer = null;
    const cancelWatch = demandPreviewWatch || (activeDemand && activeDemand.q !== 'orig' ? (activeDemand.watch || watchId) : '');
    if (cancelWatch || (activeDemand && activeDemand.q !== 'orig')) {
      const payload = {client:demandClient, rev:++demandRevision, q:'orig', paths:[]};
      if (cancelWatch) payload.watch = cancelWatch;
      if (typeof seekGen === 'number' && seekGen > 0) payload.gen = seekGen;
      postDemand(payload);
    }
    demandPreviewWatch = '';
    activeDemand = null;
    return;
  }
  const files = curVids().filter(v => camSel === 'all' || v.cam === camSel);
  if (nextFile) files.push(nextFile);
  activeDemand = {client:demandClient, rev:++demandRevision, q:curQ, paths:files.filter(v => !usesPreviewParts(v)).map(v => v.url)};
  if (typeof watchId === 'string' && watchId) {
    activeDemand.watch = watchId;
    demandPreviewWatch = watchId;
  }
  postDemand(activeDemand);
  clearInterval(demandTimer);
  demandTimer = setInterval(() => { if (activeDemand) postDemand(activeDemand); }, 7000);
}
window.addEventListener('pagehide', () => { releaseDemand(); if (liveStream) liveStream.close(); });
window.addEventListener('pageshow', e => {
  if (e.persisted && cur) { updateDemand(); if (liveMode) liveRestart(); }
});

function openLive() {
  openPlayer(null, true);
}

// 实时预览起播：按当前时间往前推 1 分钟（贴合整分钟封盘节拍，连续播放不断档）；
// 若距最新片段尾不足 10 秒或车已停录 >3 分钟，则回退至最新片段尾前 10 秒可播跑道。
const LIVE_LOOKBACK_SEC = 60;
const LIVE_TAIL_LEAD_SEC = 10;
const LIVE_STALE_GAP_SEC = 180;
const LIVE_ON_LATEST_LAG_SEC = 80;

function liveNowSec() {
  const off = typeof liveClockOffsetSec === 'number' && Number.isFinite(liveClockOffsetSec) ? liveClockOffsetSec : 0;
  return Date.now() / 1000 + off;
}

function liveClipDuration(clip, cam) {
  const files = Array.isArray(clip && clip.vids) ? clip.vids : [];
  const durOf = f => (typeof videoDuration === 'function' ? videoDuration(f) : (Number(f && f.duration) || 0));
  const chosen = cam && cam !== 'all' ? files.find(v => v.cam === cam) : null;
  if (chosen) return durOf(chosen);
  if (files.length) {
    const durs = files.map(durOf).filter(d => d > 0);
    if (durs.length) return Math.min(...durs);
  }
  return Number(clip && clip.length) || 0;
}

function liveSnapOffset(offset, len) {
  const safeMax = len > 0.5 ? Math.max(0, len - 0.5) : 0;
  const clamped = Math.max(0, Math.min(safeMax, Number(offset) || 0));
  if (typeof curQ !== 'undefined' && curQ !== 'orig' && typeof snapPreviewOffset === 'function' && len > 0) {
    return snapPreviewOffset(clamped, len);
  }
  return clamped;
}

function liveLatestOffset(clip, cam) {
  let len = 0;
  if (typeof liveClipDuration === 'function') {
    len = liveClipDuration(clip, cam);
  } else {
    const files = Array.isArray(clip && clip.vids) ? clip.vids : [];
    const durOf = f => (typeof videoDuration === 'function' ? videoDuration(f) : (Number(f && f.duration) || 0));
    const chosen = cam && cam !== 'all' ? files.find(v => v.cam === cam) : null;
    if (chosen) len = durOf(chosen);
    else if (files.length) {
      const durs = files.map(durOf).filter(d => d > 0);
      len = durs.length ? Math.min(...durs) : (Number(clip && clip.length) || 0);
    } else len = Number(clip && clip.length) || 0;
  }
  if (len <= LIVE_TAIL_LEAD_SEC + 2) return 0;
  const target = Math.max(0, Math.floor(len - LIVE_TAIL_LEAD_SEC));
  if (typeof liveSnapOffset === 'function') return liveSnapOffset(target, len);
  if (typeof curQ !== 'undefined' && curQ !== 'orig' && typeof snapPreviewOffset === 'function') {
    return snapPreviewOffset(target, len);
  }
  return target;
}

function liveStartTarget(clips, cam, nowSecOverride) {
  if (!Array.isArray(clips) || !clips.length) return { ix: 0, offset: 0 };
  const lastIx = clips.length - 1;
  const last = clips[lastIx];
  const fallback = () => ({ ix: lastIx, offset: liveLatestOffset(last, cam) });
  const lastStart = Number(last && last.sourceStart) || 0;
  const lastLen = liveClipDuration(last, cam) || (Number(last && last.length) || 0);
  if (lastStart < 1e8 || lastLen <= 0) return fallback();

  const nowSec = typeof nowSecOverride === 'number' && Number.isFinite(nowSecOverride)
    ? nowSecOverride : liveNowSec();
  const targetWall = nowSec - LIVE_LOOKBACK_SEC;
  const firstStart = Number(clips[0] && clips[0].sourceStart) || 0;
  const lastEnd = lastStart + lastLen;

  if (targetWall < firstStart || targetWall > lastEnd + LIVE_STALE_GAP_SEC) return fallback();
  if (targetWall >= lastEnd - LIVE_TAIL_LEAD_SEC) return fallback();

  let chosenIx = lastIx;
  let chosenOffset = 0;
  for (let i = 0; i < clips.length; i++) {
    const g = clips[i];
    const gs = Number(g && g.sourceStart) || 0;
    const gl = liveClipDuration(g, cam) || (Number(g && g.length) || 0);
    if (gl <= 0) continue;
    if (targetWall < gs) {
      chosenIx = i;
      chosenOffset = 0;
      break;
    }
    if (targetWall < gs + gl) {
      chosenIx = i;
      chosenOffset = Math.max(0, Math.floor(targetWall - gs));
      break;
    }
  }
  const chosenLen = liveClipDuration(clips[chosenIx], cam) || (Number(clips[chosenIx] && clips[chosenIx].length) || 0);
  return { ix: chosenIx, offset: liveSnapOffset(chosenOffset, chosenLen) };
}

function startLivePreview() {
  const initialIx = typeof liveStartTarget === 'function' ? liveStartTarget(curClips, 'front').ix : (curClips.length - 1);
  const group = curClips[initialIx] || curClips[curClips.length - 1];
  const files = (group && Array.isArray(group.vids)) ? group.vids : [];
  const camera = files.find(v => v.cam === 'front') || files[0];
  camSel = camera ? camera.cam : 'front';
  const target = typeof liveStartTarget === 'function'
    ? liveStartTarget(curClips, camSel)
    : { ix: curClips.length - 1, offset: typeof liveLatestOffset === 'function' ? liveLatestOffset(group, camSel) : 0 };
  showClip(target.ix, target.offset);
}

function backToLatest() {
  if (!curClips.length) { liveTick(); return; }
  followLatest = true; wantedPlay = true;
  if (typeof syncLiveStream === 'function') syncLiveStream();
  let target = liveStartTarget(curClips, camSel);
  if (typeof clipPlayableFiles === 'function' && !clipPlayableFiles(curClips[target.ix], target.offset).length &&
      typeof resolvePlayableTarget === 'function') {
    const resolved = resolvePlayableTarget(target.ix, target.offset, -1);
    if (resolved) target = resolved;
  }
  showClip(target.ix, target.offset);
}

function addLiveCameras(previous) {
  const group = currentClip();
  const files = new Map(group.vids.map(file => [file.cam, file]));
  const oldFiles = new Map(previous.vids.map(file => [file.cam, file]));
  const grid = byId('vgrid');
  if ([...grid.children].some(c => c.classList?.contains?.('is-parked'))) return false;
  const cells = new Map([...grid.children].map(cell => [cell.dataset.cam, cell]));
  const channels = camSel === 'all' ? allCameras : [camSel];
  for (const [camera, cell] of cells) {
    if (!channels.includes(camera) || (cell.querySelector('video') && oldFiles.get(camera)?.url !== files.get(camera)?.url)) {
      return false;
    }
  }
  const offset = playbackOffset();
  const remaining = Math.max(0, (Number(group.length) || 0) - offset);
  const skipLateMount = remaining > 0 && remaining < 1.5;
  for (const [index, camera] of channels.entries()) {
    const previousCell = cells.get(camera), file = files.get(camera);
    let cell = previousCell;
    if (!cell || (!oldFiles.has(camera) && file)) {
      const mountFile = (!oldFiles.has(camera) && file && skipLateMount) ? null : file;
      cell = mountCell(camera, mountFile, null, offset, renderId);
      if (previousCell) previousCell.replaceWith(cell);
      else grid.append(cell);
    }
    cell.style.order = index;
  }
  cur = group.event;
  grid.classList.toggle('one', channels.length === 1);
  grid.classList.toggle('can-overview', allCameras.length > 1);
  cameraBar();
  updateDemand();
  renderInfo();
  layoutPlayer();
  if (typeof syncLiveStream === 'function') syncLiveStream();
  return true;
}

async function liveTick(force = true, skipStatus = false) {
  if (!liveMode) return;
  if (!force && typeof document !== 'undefined' && document.hidden) return;
  if (editingSeek) { liveDirty = true; return; }
  if (liveReading) { if (force) liveDirty = true; return; }
  const ticket = sessionId;
  liveReading = true;
  try {
    let signature = '';
    if (!skipStatus) {
      const waitingNew = atEnd && followLatest;
      const statusUrl = '/api/live/status' + (force || waitingNew ? '?fresh=1' : '');
      const response = await fetch(statusUrl, {signal:indexRequest.signal, cache:'no-store'});
      if (!response.ok) throw Error('status');
      if (typeof syncLiveClockFromResponse === 'function') syncLiveClockFromResponse(response);
      const summary = await response.json();
      if (ticket !== sessionId) return;
      signature = JSON.stringify([summary.folder, summary.oldest, summary.latest_cameras,
                                  (summary.clips || []).map(e => [e.name,e.videos.length])]);
      if (!force && signature === liveSignature) {
        if (atEnd && followLatest) {
          const nextIx = typeof findPlayableClip === 'function' ? findPlayableClip(curClipIx + 1, 1) : (curClipIx + 1 < curClips.length ? curClipIx + 1 : -1);
          if (nextIx >= 0) { wantedPlay = true; advanceClip(); }
        }
        return;
      }
    }
    const groups = await fetchTimeline('RecentClips', '', indexRequest.signal);
    if (ticket === sessionId) liveSignature = signature;
    if (ticket !== sessionId || !groups.length) return;
    if (editingSeek) { liveDirty = true; return; }
    const recentEvents = new Map(groups.map(c => [c.event.name, c.event]));
    data.RecentClips = [...recentEvents.values()].reverse();
    showLibrary(cur);
    if (!curClips.length) {
      curClips = groups; updateCameras();
      startLivePreview();
      syncTimer = setInterval(tick, 100);
      return;
    }
    const current = currentClip();
    const index = groups.findIndex(c => c.key === current.key);
    const anchor = index >= 0 ? groups[index] : groups.find(c => c.sourceStart > current.sourceStart);
    if (anchor) {
      const fixedStart = index >= 0 ? current.start : current.start + current.length +
        Math.max(0, anchor.sourceStart - current.sourceStart - current.length);
      const shift = fixedStart - anchor.start;
      groups.forEach(group => { group.start += shift; });
    }
    // A recording can expire while its last buffered frames are still playing.
    if (index < 0) {
      const newer = groups.filter(c => c.sourceStart > current.sourceStart);
      curClips = [current, ...newer]; curClipIx = 0;
    } else { curClips = groups; curClipIx = index; }
    const addedCamera = allCameras.join(',');
    updateCameras(); drawTimeline(); cameraBar(); updateControls();
    if (prefetch?.nextKey && prefetch.nextKey !== current.key) {
      const followingIx = typeof findPlayableClip === 'function' ? findPlayableClip(curClipIx + 1, 1) : curClipIx + 1;
      const following = followingIx >= 0 ? curClips[followingIx] : null;
      const nextPaths = following?.vids.filter(v => (camSel === 'all' || v.cam === camSel) &&
        usesPreviewParts(v)).map(v => v.url).join();
      if (following?.key !== prefetch.nextKey || nextPaths !== prefetch.nextPaths) dropPrefetch();
    }
    renderSegmentButtons();
    const nextReadyIx = typeof findPlayableClip === 'function' ? findPlayableClip(curClipIx + 1, 1) : (curClipIx + 1 < curClips.length ? curClipIx + 1 : -1);
    if (atEnd && followLatest && nextReadyIx >= 0) {
      wantedPlay = true; advanceClip();
    } else {
      const visibleFiles = clip => clip.vids.filter(v => camSel === 'all' || v.cam === camSel).map(v => v.url).join();
      if ((camSel === 'all' && addedCamera !== allCameras.join(',')) || visibleFiles(current) !== visibleFiles(currentClip())) {
        dropPrefetch();
        if (!addLiveCameras(current)) showClip(curClipIx, playbackOffset());
      }
      if (!atEnd && wantedPlay && nextReadyIx >= 0) prepareNext();
    }
    if (typeof scheduleGapEvidence === 'function') scheduleGapEvidence(800, 3000);
    else loadGapEvidence();
  } catch (error) {
    if (ticket === sessionId) byId('lv-status').textContent = '更新暂不可用';
  } finally {
    if (ticket === sessionId) {
      liveReading = false;
      if (liveDirty) { liveDirty = false; liveTick(); }
    }
  }
}

let livePollSeq = 0;
function syncLiveStream() {
  const hidden = typeof document !== 'undefined' && !!document.hidden;
  const multiCamOverview = (typeof camSel !== 'undefined' && camSel === 'all') &&
    (typeof allCameras !== 'undefined' && Array.isArray(allCameras) && allCameras.length >= 4);
  const curGroup = (typeof curClips !== 'undefined' && Array.isArray(curClips) && typeof curClipIx === 'number')
    ? curClips[curClipIx] : null;
  const remaining = (curGroup && typeof clipOffset === 'number' && curGroup.length > 0)
    ? (curGroup.length - clipOffset) : 0;
  // HTTP/1.1 浏览器每源最多 6 条并发连接：4/6 路实时总览处于片段前中段且镜头已齐时主动释放 SSE，
  // 把全部 6 条通道让给多路视频拉流；若本分钟镜头尚未落盘齐备（前 12 秒）或临近末尾 12 秒/到达末尾，则保持 SSE 即时接收增量补齐。
  const clipCamsPending = !!(
    curGroup && Array.isArray(curGroup.vids) && Array.isArray(allCameras) &&
    curGroup.vids.length < allCameras.length &&
    (typeof clipOffset !== 'number' || clipOffset < 12)
  );
  const deferSseForMultiCam = !!(
    multiCamOverview &&
    !clipCamsPending &&
    (typeof wantedPlay === 'undefined' || wantedPlay) &&
    !(typeof atEnd !== 'undefined' && atEnd) &&
    curGroup && remaining > 12
  );
  const wantStream = !!(liveMode && followLatest && !hidden && !deferSseForMultiCam);
  if (!wantStream) {
    if (liveStream) { liveStream.close(); liveStream = null; }
    return;
  }
  if (liveStream && liveStream.readyState !== 2) return;
  if (liveStream) { liveStream.close(); liveStream = null; }
  if (typeof window !== 'undefined' && window.EventSource) {
    let openedOnce = false;
    const stream = liveStream = new EventSource('/api/live/ready');
    stream.onopen = () => {
      if (stream !== liveStream) return;
      // SSE 断线重连后立即核对一次最新片段，防止重连间隙漏接推送
      if (openedOnce) liveTick(false);
      openedOnce = true;
    };
    stream.addEventListener('recent', () => { if (stream === liveStream) liveTick(true, true); });
  }
}

function liveRestart() {
  clearInterval(liveTimer);
  stopLiveWaitPoll();
  if (liveStream) liveStream.close();
  liveStream = null;
  livePollSeq = 0;
  if (!liveMode) return;
  // 优先依赖服务端 SSE 1 秒窗口主动推送（仅在跟随实时末尾且不挤占 6 路连接槽时保持长连接）；
  // SSE 已连接时每 20 秒静默兜底，SSE 暂歇或断开时每 10 秒检查，后台标签页静默跳过。
  liveTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return;
    livePollSeq += 1;
    if (liveStream && liveStream.readyState === 1 && !(typeof atEnd !== 'undefined' && atEnd) && (livePollSeq % 2) === 1) {
      return;
    }
    liveTick(false);
  }, 10000);
  syncLiveStream();
  if (atEnd && followLatest) scheduleLiveWaitPoll();
}

/* === 50-export-controls.js === */
/* ---------- 导出 (双模式: 原片直下 + 合成/裁剪) ---------- */
let exportMode = 'raw';
let expRawQ = 'orig', expComposeQ = '720p';
let expSelCams = new Set();
let expRangeMode = 'around30', expRangeStart = 0, expRangeEnd = 30;
let feishuDmReady = null;
let activeExportJob = null, exportPollTimer = null, exportMinimized = false;

function exportTimelineBounds() {
  if (!curClips.length) return { t0: 0, span: 0 };
  const t0 = curClips[0].start;
  const last = curClips[curClips.length - 1];
  return { t0, span: Math.max(0, last.start + last.length - t0) };
}
function exportWallLabel(relSec) {
  if (!curClips.length) return '--:--:--';
  const { t0, span } = exportTimelineBounds();
  if (relSec >= span - 0.02) {
    const last = curClips[curClips.length - 1];
    return wallLabel(last.sourceStart + last.length);
  }
  return wallLabel(recordingTime(t0 + Math.max(0, relSec)));
}
function clampExportRange(start, end) {
  const { span } = exportTimelineBounds();
  if (span <= 0) return [0, 0];
  const minDur = Math.min(5, span);
  const maxDur = Math.min(120, span);
  let s = Math.max(0, Math.min(start, Math.max(0, span - minDur)));
  let e = Math.max(s + minDur, Math.min(end, span));
  if (e - s > maxDur) e = s + maxDur;
  if (e > span) { e = span; s = Math.max(0, e - maxDur); }
  // 限制最多跨越 3 个连续片段
  const t0 = curClips[0].start;
  let crossed = 0, capEnd = e;
  for (const clip of curClips) {
    const cs = clip.start - t0, ce = cs + clip.length;
    if (ce <= s + 0.15 || cs >= e - 0.15) continue;
    crossed++;
    if (crossed === 3) { capEnd = Math.min(e, ce); break; }
  }
  if (capEnd < e) e = Math.max(s + minDur, capEnd);
  return [Math.round(s * 10) / 10, Math.round(e * 10) / 10];
}
function computeExportPreset(mode) {
  if (!curClips.length) return [0, 0];
  const { t0, span } = exportTimelineBounds();
  const clip = currentClip();
  const clipStart = clip.start - t0;
  const clipEnd = clipStart + clip.length;
  if (mode === 'clip') return clampExportRange(clipStart, clipEnd);
  const nowPos = clipStart + playbackOffset();
  const half = 15;
  let s = nowPos - half, e = nowPos + half;
  if (s < 0) { e = Math.min(span, e - s); s = 0; }
  if (e > span) { s = Math.max(0, s - (e - span)); e = span; }
  return clampExportRange(s, e);
}
function buildExportSegments(cams, startRel, endRel) {
  if (!curClips.length || !cams.length) return [];
  const t0 = curClips[0].start;
  const segs = [];
  for (const clip of curClips) {
    const cs = clip.start - t0, ce = cs + clip.length;
    const a = Math.max(startRel, cs), b = Math.min(endRel, ce);
    if (b - a <= 0.2) continue;
    const matched = clip.vids.filter(v => cams.includes(v.cam));
    if (!matched.length) continue;
    const parts = (matched[0].url || '').replace(/^\/media\//, '').split('/');
    const segCat = parts[0] || libraryCat;
    const segEv = parts[1] || (clip.event && clip.event.name) || '';
    const files = matched.map(v => v.f || v.url.split('/').pop()).filter(Boolean);
    if (!segEv || !files.length) continue;
    segs.push({
      cat: segCat, event: segEv, files,
      ss: Math.round(Math.max(0, a - cs) * 100) / 100,
      dur: Math.round((b - a) * 100) / 100,
      key: clip.key
    });
    if (segs.length >= 3) break;
  }
  return segs;
}
function loadFeishuReady(force) {
  if (!force && feishuDmReady !== null) return Promise.resolve(feishuDmReady);
  return fetch('/api/notify', { cache: 'no-store' })
    .then(r => r.json())
    .then(j => { feishuDmReady = !!(j && j.dm_ready); return feishuDmReady; })
    .catch(() => feishuDmReady);
}
function positionExportPopover() {
  const box = byId('expp');
  if (!box) return;
  if (matchMedia('(max-width:640px)').matches) {
    box.style.top = '';
    box.style.right = '';
    box.style.bottom = '';
    box.style.left = '';
    return;
  }
  const btn = document.querySelector('.player .pdl');
  if (!btn) return;
  const rect = btn.getBoundingClientRect();
  if (rect.width > 0 && rect.bottom > 0) {
    if (rect.top > window.innerHeight * 0.5) {
      const bottom = Math.max(12, Math.round(window.innerHeight - rect.top + 8));
      const left = Math.max(12, Math.min(Math.round(rect.left), Math.max(12, window.innerWidth - 396)));
      box.style.top = 'auto';
      box.style.right = 'auto';
      box.style.bottom = bottom + 'px';
      box.style.left = left + 'px';
    } else {
      const right = Math.max(12, Math.round(window.innerWidth - rect.right));
      const top = Math.max(12, Math.min(Math.round(rect.bottom + 8), Math.max(60, window.innerHeight - 240)));
      box.style.bottom = 'auto';
      box.style.left = 'auto';
      box.style.right = right + 'px';
      box.style.top = top + 'px';
    }
  }
}
function activeExportQ() {
  return exportMode === 'raw' ? expRawQ : expComposeQ;
}
function setExportQ(q) {
  if (exportMode === 'raw') expRawQ = q;
  else expComposeQ = q;
  renderExportPanel();
}
function setExportMode(mode) {
  exportMode = mode === 'compose' ? 'compose' : 'raw';
  renderExportPanel();
}
function setExportRangePreset(mode) {
  expRangeMode = mode;
  if (mode === 'around30' || mode === 'clip') {
    [expRangeStart, expRangeEnd] = computeExportPreset(mode);
  }
  renderExportPanel();
}
function stepExportRange(which, delta) {
  expRangeMode = 'custom';
  const { span } = exportTimelineBounds();
  const minDur = Math.min(5, span);
  const maxDur = Math.min(120, span);
  let s = expRangeStart, e = expRangeEnd;
  if (which === 'start') {
    s = Math.max(0, Math.min(e - minDur, s + delta));
    if (e - s > maxDur) e = s + maxDur;
  } else {
    e = Math.min(span, Math.max(s + minDur, e + delta));
    if (e - s > maxDur) s = e - maxDur;
  }
  [expRangeStart, expRangeEnd] = clampExportRange(s, e);
  renderExportPanel();
}
function expToggleCam(cam) {
  if (expSelCams.has(cam)) expSelCams.delete(cam);
  else expSelCams.add(cam);
  renderExportPanel();
}
function expSelectCurrent() {
  const vids = camSort(curVids());
  if (!vids.length) return;
  expSelCams.clear();
  if (camSel !== 'all' && vids.some(v => v.cam === camSel)) expSelCams.add(camSel);
  else vids.forEach(v => expSelCams.add(v.cam));
  renderExportPanel();
}
function expToggleAll() {
  const vids = camSort(curVids());
  const allOn = vids.length > 0 && vids.every(v => expSelCams.has(v.cam));
  expSelCams.clear();
  if (!allOn) vids.forEach(v => expSelCams.add(v.cam));
  renderExportPanel();
}
function expChk(on) {
  const vids = camSort(curVids());
  expSelCams.clear();
  if (on) vids.forEach(v => expSelCams.add(v.cam));
  renderExportPanel();
}
function onExportWmChange() {
  paintFont();
  renderExportPanel();
}
function renderExportPanel() {
  if (!cur || !curClips.length) return;
  const isCompose = exportMode === 'compose';
  const tabRaw = byId('exp-tab-raw'), tabComp = byId('exp-tab-compose');
  tabRaw.classList.toggle('on', !isCompose);
  tabRaw.setAttribute('aria-selected', String(!isCompose));
  tabComp.classList.toggle('on', isCompose);
  tabComp.setAttribute('aria-selected', String(isCompose));

  // 后台任务提示条
  const busyNote = byId('exp-busy-note');
  if (busyNote) {
    const running = !!(activeExportJob && activeExportJob.state === 'running');
    busyNote.hidden = !running;
    if (running) byId('exp-busy-txt').textContent = '后台合成中 ' + (activeExportJob.pct || 0) + '%';
  }

  // 时间范围区 (仅合成/裁剪显示)
  byId('exp-range-sec').hidden = !isCompose;
  byId('exp-wm-sec').hidden = !isCompose;

  const vids = camSort(curVids());
  const selVids = vids.filter(v => expSelCams.has(v.cam));
  const selCams = selVids.map(v => v.cam);
  const clip = currentClip();
  const srcInfo = clipSourceInfo();

  // 顶部上下文条
  const ctxL = byId('exp-ctx-left'), ctxR = byId('exp-ctx-right');
  const segs = isCompose ? buildExportSegments(selCams.length ? selCams : vids.map(v => v.cam), expRangeStart, expRangeEnd) : [];
  const durSec = isCompose ? Math.max(1, Math.round(expRangeEnd - expRangeStart)) : Math.max(1, Math.round(clip.length || 60));
  if (!isCompose) {
    ctxL.innerHTML = '当前片段 · <strong>' + esc(wallLabel(clip.sourceStart)) + '</strong>';
    ctxR.innerHTML = '<span>约 ' + durSec + ' 秒</span>' + (srcInfo ? '<span class="exp-pill">' + esc(srcInfo.label) + '</span>' : '');
  } else {
    ctxL.innerHTML = '输出时段 · <strong>' + esc(exportWallLabel(expRangeStart)) + ' – ' + esc(exportWallLabel(expRangeEnd)) + '</strong>';
    ctxR.innerHTML = '<span>共 ' + durSec + ' 秒</span>' + (segs.length > 1 ? '<span class="exp-pill">跨 ' + segs.length + ' 段</span>' : '');
  }

  // 时间范围按钮 + 自定义步进
  if (isCompose) {
    byId('exp-range-seg').querySelectorAll('button').forEach(b => {
      b.classList.toggle('on', b.dataset.range === expRangeMode);
    });
    const customBox = byId('exp-custom-range');
    customBox.hidden = expRangeMode !== 'custom';
    if (expRangeMode === 'custom') {
      const { span } = exportTimelineBounds();
      byId('exp-start-val').textContent = exportWallLabel(expRangeStart);
      byId('exp-end-val').textContent = exportWallLabel(expRangeEnd);
      byId('exp-start-dec').disabled = expRangeStart <= 0.1;
      byId('exp-start-inc').disabled = expRangeEnd - expRangeStart <= 5.1;
      byId('exp-end-dec').disabled = expRangeEnd - expRangeStart <= 5.1;
      byId('exp-end-inc').disabled = expRangeEnd >= span - 0.1 || expRangeEnd - expRangeStart >= 119.9;
    }
    const hasTel = !!(TEL && TEL.frames && TEL.frames.length);
    byId('expwm-sub').textContent = hasTel
      ? '时间、地点、车速、挡位、油门、刹车'
      : '时间与地点（当前片段无行车遥测）';
    paintFont();
  }

  // 镜头选择网格 (纯中文 + 触发红点 + 原片体积)
  const trig = triggerCam(cur);
  const onlyCurBtn = byId('exp-only-cur');
  if (onlyCurBtn) onlyCurBtn.hidden = !(camSel !== 'all' && vids.length > 1);
  const toggleAllBtn = byId('exp-toggle-all');
  const allOn = vids.length > 0 && selVids.length === vids.length;
  if (toggleAllBtn) toggleAllBtn.textContent = allOn ? '清空' : '全选';
  const box = byId('expchks');
  box.className = 'exp-cams' + (vids.length > 4 ? ' cols6' : '');
  box.replaceChildren(...vids.map(v => {
    const on = expSelCams.has(v.cam);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'exp-cam' + (on ? ' on' : '');
    btn.dataset.cam = v.cam;
    btn.setAttribute('role', 'checkbox');
    btn.setAttribute('aria-checked', String(on));
    const szTxt = (!isCompose && v.size > 0) ? fmtSize(v.size) : '';
    btn.innerHTML =
      '<span class="exp-cam-l">' +
        '<span class="exp-cam-chk" aria-hidden="true">' + (on ? '✓' : '') + '</span>' +
        '<span class="exp-cam-name">' + esc(camLabel(v.cam)) + '</span>' +
        (trig === v.cam ? '<span class="exp-trig-dot" title="触发画面"></span>' : '') +
      '</span>' +
      (szTxt ? '<span class="exp-cam-sz">' + esc(szTxt) + '</span>' : '');
    btn.onclick = () => expToggleCam(v.cam);
    return btn;
  }));

  // 清晰度分段条
  const curExpQ = activeExportQ();
  const qBox = byId('expq');
  qBox.innerHTML = Q_LIST.map(([k, label]) =>
    `<button type="button" data-q="${k}" class="${k === curExpQ ? 'on' : ''}" onclick="setExportQ('${k}')">${label}</button>`
  ).join('');
  byId('expq-label').textContent = isCompose ? '输出清晰度' : '下载清晰度';
  if (!isCompose) {
    byId('expq-hint').textContent = curExpQ === 'orig' ? '原画直出，秒下不转码' : '使用已缓存画质，未缓存时需等待';
  } else {
    const mbps = ({ orig: 0.36, '720p': 0.18, '480p': 0.10, '360p': 0.06 })[curExpQ] || 0.18;
    const estMb = Math.max(0.5, durSec * mbps).toFixed(1);
    byId('expq-hint').textContent = '预计约 ' + estMb + ' MB · 标准 H.264 MP4';
  }

  // 底部动态主/次按钮
  const pBtn = byId('exp-go-primary'), sBtn = byId('exp-go-secondary');
  const totalBytes = selVids.reduce((acc, v) => acc + (Number(v.size) || 0), 0);
  const szPart = (curExpQ === 'orig' && totalBytes > 0) ? '（' + fmtSize(totalBytes) + '）' : '';
  if (!selVids.length) {
    pBtn.disabled = true;
    pBtn.textContent = '请先选择画面';
    sBtn.hidden = true;
  } else if (!isCompose) {
    pBtn.disabled = false;
    if (selVids.length === 1) {
      pBtn.textContent = (curExpQ === 'orig' ? '下载原片 MP4' : '下载 ' + curExpQ + ' MP4') + szPart;
      sBtn.hidden = false;
      sBtn.textContent = '打包 ZIP';
      sBtn.disabled = false;
    } else {
      const meta = selVids.length + ' 路' + (curExpQ === 'orig' && totalBytes > 0 ? ' · ' + fmtSize(totalBytes) : '');
      pBtn.textContent = '打包下载 ZIP（' + meta + '）';
      sBtn.hidden = true;
    }
  } else {
    pBtn.disabled = false;
    pBtn.textContent = '合成并下载 MP4（' + selVids.length + ' 路 · ' + durSec + ' 秒）';
    sBtn.hidden = feishuDmReady !== true;
    sBtn.textContent = '推送飞书';
    sBtn.disabled = false;
  }
}

function openExport() {
  if (!cur || !curClips.length) return;
  const box = byId('expp');
  if (box.classList.contains('open')) { closeExport(); return; }
  pauseAll();
  exportMode = 'raw';
  expRawQ = 'orig';
  expComposeQ = '720p';
  expRangeMode = 'around30';
  [expRangeStart, expRangeEnd] = computeExportPreset('around30');
  const vids = camSort(curVids());
  expSelCams = new Set(
    camSel !== 'all' && vids.some(v => v.cam === camSel)
      ? [camSel]
      : vids.map(v => v.cam)
  );
  byId('expwm').checked = true;
  renderExportPanel();
  positionExportPopover();
  byId('expp-shade').classList.add('open');
  box.classList.add('open');
  const pdl = document.querySelector('.player .pdl');
  if (pdl) pdl.classList.add('on');
  checkFont();
  if (feishuDmReady === null) loadFeishuReady().then(() => { if (box.classList.contains('open')) renderExportPanel(); });
}
function closeExport() {
  byId('expp').classList.remove('open');
  const shade = byId('expp-shade');
  if (shade) shade.classList.remove('open');
  const pdl = document.querySelector('.player .pdl');
  if (pdl) pdl.classList.remove('on');
}
window.addEventListener('resize', () => {
  if (byId('expp') && byId('expp').classList.contains('open')) positionExportPopover();
});

/* ---- 水印字体: 仅勾选水印且缺少字体时才显示提醒 ---- */
let fontReady = null, fontInfo = null;
function paintFont() {
  const row = byId('expfont-row'), txt = byId('expfont-txt'), btns = byId('expfont-btns');
  if (!row || !txt) return;
  const wmOn = !!(byId('expwm') && byId('expwm').checked);
  const needWarn = exportMode === 'compose' && wmOn && fontReady === false;
  row.hidden = !needWarn;
  if (!needWarn) return;
  txt.textContent = '设备缺少中文字体，水印无法渲染。可一键安装或上传本地 ttf/otf：';
  if (btns) btns.style.display = 'flex';
}
function loadFontInfo(force) {
  if (!force && fontInfo !== null) return Promise.resolve(fontInfo);
  return new Promise(res => {
    let done = false;
    const fin = d => {
      if (done) return;
      done = true;
      fontInfo = d && typeof d === 'object' ? d : null;
      fontReady = fontInfo ? !!fontInfo.ok : null;
      res(fontInfo);
    };
    const tm = setTimeout(() => fin(null), 3000);
    fetch('/api/font', { cache: 'no-store' }).then(r => r.json())
      .then(d => { clearTimeout(tm); fin(d); })
      .catch(() => { clearTimeout(tm); fin(null); });
  });
}
function checkFont() {
  paintFont();
  if (fontInfo === null) loadFontInfo().then(paintFont);
}
function installFont() {
  const b = byId('expfont-btn'), txt = byId('expfont-txt');
  const old = b.textContent;
  b.disabled = true; b.textContent = '下载中…';
  txt.textContent = '正在从镜像下载字体 (约17MB，可能 1~3 分钟)…';
  fetch('/api/font/dl', { method: 'POST' }).then(r => r.json()).then(d => {
    toast(d.msg || (d.ok ? '字体已安装' : '安装失败'));
  }).catch(() => toast('安装失败: 网络不通？可上传本地字体'))
    .finally(() => { b.disabled = false; b.textContent = old; loadFontInfo(true).then(paintFont); });
}
function uploadFont(inp) {
  const f = inp.files && inp.files[0];
  if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  const txt = byId('expfont-txt');
  txt.textContent = '正在上传字体…';
  fetch('/api/font/upload', { method: 'POST', body: fd }).then(r => r.json()).then(d => {
    toast(d.msg || (d.ok ? '字体已安装' : '上传失败'));
  }).catch(() => toast('上传失败')).finally(() => { inp.value = ''; loadFontInfo(true).then(paintFont); });
}

async function downloadExport(url) {
  try {
    const response = await fetch(url, { method: 'HEAD', cache: 'no-store' });
    if (!response.ok) {
      toast(response.status === 503 ? '所选画质暂不可用' : '下载失败');
      return;
    }
    location.href = url;
  } catch (e) {
    toast('下载失败');
  }
}
function selectedExportCams() {
  return camSort(curVids()).filter(v => expSelCams.has(v.cam)).map(v => v.cam);
}
function doExportPrimary() {
  if (exportMode === 'raw') {
    const sel = selectedExportCams();
    if (!sel.length) { toast('请至少选择一路'); return; }
    if (sel.length === 1) {
      const v = curVids().find(x => x.cam === sel[0]);
      if (!v) return;
      closeExport();
      const query = new URLSearchParams({ path: v.url.replace(/^\/media\//, '/archive/'), q: expRawQ });
      downloadExport('/dl?' + query);
    } else {
      doExportZip();
    }
  } else {
    doComposeExport(false);
  }
}
function doExportSecondary() {
  if (exportMode === 'raw') doExportZip();
  else doComposeExport(true);
}
function doExport() { doExportPrimary(); }
function doExportZip() {
  if (!cur) return;
  const sel = selectedExportCams();
  if (!sel.length) { toast('请至少选择一路'); return; }
  const query = new URLSearchParams({ cams: sel.join(','), clip: currentClip().key, q: expRawQ });
  closeExport();
  downloadExport('/api/export/' + encodeURIComponent(libraryCat) + '/' + encodeURIComponent(cur.name) + '?' + query);
}
function doPushFeishu() { doComposeExport(true); }

function doComposeExport(pushFeishu = false) {
  if (!cur || !curClips.length) return;
  const sel = selectedExportCams();
  if (!sel.length) { toast('请至少选择一路'); return; }
  const wm = !!(byId('expwm') && byId('expwm').checked);
  if (wm && fontReady === false) {
    toast('设备缺少中文字体，水印无法渲染：请先安装字体或关闭水印');
    return;
  }
  const segs = buildExportSegments(sel, expRangeStart, expRangeEnd);
  if (!segs.length) { toast('所选时间段内没有可用片段'); return; }
  const first = segs[0];
  closeExport();
  activeExportJob = {
    id: '', state: 'running', pct: 0, pushFeishu: !!pushFeishu,
    stage: pushFeishu ? '准备合成并推送飞书…' : '准备合成 MP4…',
    size: 0, msg: '', err: '', hasFile: false, autoTriggered: false
  };
  exportMinimized = false;
  renderExportProgress();
  const payload = {
    cat: first.cat, name: first.event, cams: sel, wm,
    q: expComposeQ || '720p',
    files: first.files,
    segments: segs.map(({ cat, event, files, ss, dur }) => ({ cat, event, files, ss, dur })),
    push_feishu: !!pushFeishu
  };
  fetch('/api/export/burn', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  }).then(r => r.json()).then(d => {
    if (!d.ok || !d.id) {
      if (activeExportJob) {
        activeExportJob.state = 'error';
        activeExportJob.err = d.error || '无法创建合成任务';
        renderExportProgress();
      }
      return;
    }
    if (!activeExportJob) return;
    activeExportJob.id = d.id;
    pollExport(d.id);
  }).catch(e => {
    if (activeExportJob) {
      activeExportJob.state = 'error';
      activeExportJob.err = '提交失败: ' + e;
      renderExportProgress();
    }
  });
}

function pollExport(id) {
  clearTimeout(exportPollTimer);
  fetch('/api/stitch/status?id=' + encodeURIComponent(id), { cache: 'no-store' })
    .then(r => r.json())
    .then(d => {
      if (!activeExportJob || activeExportJob.id !== id) return;
      activeExportJob.state = d.state || 'running';
      activeExportJob.pct = Number(d.pct) || 0;
      activeExportJob.stage = d.stage || activeExportJob.stage;
      activeExportJob.size = Number(d.size) || 0;
      activeExportJob.msg = d.msg || '';
      activeExportJob.err = d.err || '';
      activeExportJob.hasFile = !!d.has_file;
      if (d.state === 'cancelled') {
        activeExportJob = null;
        exportMinimized = false;
        renderExportProgress();
        return;
      }
      if (d.state === 'done') {
        activeExportJob.pct = 100;
        renderExportProgress();
        if (activeExportJob.pushFeishu) {
          toast('✅ ' + (activeExportJob.msg || '已推送到飞书私聊'), 'success');
        } else if (!activeExportJob.autoTriggered) {
          activeExportJob.autoTriggered = true;
          triggerExportDownload();
          if (exportMinimized) toast('✅ 合成完成，已开始下载', 'success');
        }
        return;
      }
      if (d.state === 'error') {
        renderExportProgress();
        if (exportMinimized) toast('❌ ' + (activeExportJob.err || '合成失败'), 'error');
        return;
      }
      renderExportProgress();
      exportPollTimer = setTimeout(() => pollExport(id), 900);
    })
    .catch(() => {
      if (activeExportJob && activeExportJob.id === id && activeExportJob.state === 'running') {
        exportPollTimer = setTimeout(() => pollExport(id), 1500);
      }
    });
}

function triggerExportDownload() {
  if (!activeExportJob || !activeExportJob.id) return;
  location.href = '/api/export/burn/dl?id=' + encodeURIComponent(activeExportJob.id);
}
function minimizeExport() {
  if (!activeExportJob) return;
  exportMinimized = true;
  renderExportProgress();
}
function restoreExportModal() {
  if (!activeExportJob) return;
  closeExport();
  exportMinimized = false;
  renderExportProgress();
}
function dismissExportJob() {
  clearTimeout(exportPollTimer);
  activeExportJob = null;
  exportMinimized = false;
  renderExportProgress();
}
async function cancelExport() {
  if (!activeExportJob) return;
  const id = activeExportJob.id;
  clearTimeout(exportPollTimer);
  activeExportJob = null;
  exportMinimized = false;
  renderExportProgress();
  if (id) {
    try {
      await fetch('/api/export/cancel', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id })
      });
    } catch (e) {}
  }
  toast('已取消合成');
}
function renderExportProgress() {
  const modal = byId('stitch'), mini = byId('exp-mini');
  if (!activeExportJob) {
    modal.classList.remove('open');
    mini.classList.remove('open', 'running', 'done', 'error');
    const act = byId('st-actions');
    if (act) { act.dataset.sig = ''; act.replaceChildren(); }
    if (byId('expp') && byId('expp').classList.contains('open')) renderExportPanel();
    return;
  }
  const j = activeExportJob;
  const szTxt = j.size > 0 ? '（' + fmtSize(j.size) + '）' : '';
  const titleMap = {
    running: j.pushFeishu ? '正在合成并推送飞书' : '正在合成 MP4',
    done: j.pushFeishu ? '飞书推送完成' : 'MP4 合成完成',
    error: j.pushFeishu ? '推送失败' : '合成失败'
  };
  byId('st-title').textContent = titleMap[j.state] || '正在合成 MP4';
  byId('stpct').textContent = j.state === 'error' ? '' : (j.pct + '%');
  byId('stfill').style.width = (j.state === 'done' ? 100 : j.pct) + '%';
  if (j.state === 'running') {
    byId('sthint').textContent = j.stage || '设备正在处理画面，可切到后台继续观看';
  } else if (j.state === 'done') {
    byId('sthint').textContent = j.pushFeishu
      ? (j.msg || '已发送到飞书私聊')
      : ('已准备好下载' + szTxt + '，15 分钟内可随时重新下载');
  } else {
    byId('sthint').textContent = j.err || '导出失败，请稍后重试';
  }
  const actions = byId('st-actions');
  const actionsSig = [j.state, !!j.pushFeishu, !!j.hasFile, szTxt].join('|');
  if (actions.dataset.sig !== actionsSig) {
    actions.dataset.sig = actionsSig;
    actions.replaceChildren();
    const addBtn = (label, cls, fn) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = label;
      if (cls) b.className = cls;
      b.onclick = fn;
      actions.append(b);
    };
    if (j.state === 'running') {
      addBtn('后台等待', '', minimizeExport);
      addBtn('取消合成', 'danger', cancelExport);
    } else if (j.state === 'done') {
      if (j.pushFeishu) {
        if (j.hasFile) addBtn('下载本地副本' + szTxt, '', triggerExportDownload);
        addBtn('完成', 'primary', dismissExportJob);
      } else {
        addBtn('关闭', '', dismissExportJob);
        addBtn('重新下载 MP4' + szTxt, 'primary', triggerExportDownload);
      }
    } else {
      if (j.hasFile) addBtn('直接下载本地' + szTxt, 'primary', triggerExportDownload);
      addBtn('关闭', j.hasFile ? '' : 'primary', dismissExportJob);
    }
  }

  modal.classList.toggle('open', !exportMinimized);
  mini.classList.toggle('open', exportMinimized);
  mini.classList.toggle('running', j.state === 'running');
  mini.classList.toggle('done', j.state === 'done');
  mini.classList.toggle('error', j.state === 'error');
  const miniTxt = byId('exp-mini-txt'), miniSub = byId('exp-mini-sub'),
        miniDl = byId('exp-mini-dl'), miniX = byId('exp-mini-x');
  if (j.state === 'running') {
    miniTxt.textContent = (j.pushFeishu ? '推送中 ' : '合成中 ') + j.pct + '%';
    miniSub.textContent = j.stage || '点击查看进度';
    miniDl.hidden = true;
    miniX.hidden = true;
  } else if (j.state === 'done') {
    miniTxt.textContent = j.pushFeishu ? '已推送到飞书' : ('合成完成' + szTxt);
    miniSub.textContent = j.pushFeishu ? (j.msg || '点击查看详情') : '点击下载按钮保存 MP4';
    miniDl.hidden = !j.hasFile;
    miniDl.textContent = '下载 MP4';
    miniX.hidden = false;
  } else {
    miniTxt.textContent = '合成失败';
    miniSub.textContent = j.err || '点击查看原因';
    miniDl.hidden = !j.hasFile;
    miniDl.textContent = '下载本地';
    miniX.hidden = false;
  }
  if (byId('expp') && byId('expp').classList.contains('open')) {
    const busyNote = byId('exp-busy-note');
    if (busyNote) {
      busyNote.hidden = j.state !== 'running';
      if (j.state === 'running') byId('exp-busy-txt').textContent = '后台合成中 ' + (j.pct || 0) + '%';
    }
  }
}
function updateControls() {
  const playing = wantedPlay && !atEnd;
  const ppIcon = byId('ppicon'), nextHref = playing ? '#i-pause' : '#i-play';
  if (ppIcon.getAttribute('href') !== nextHref) ppIcon.setAttribute('href', nextHref);
  const nextLabel = playing ? '暂停' : '播放';
  if (byId('ppbtn').getAttribute('aria-label') !== nextLabel) byId('ppbtn').setAttribute('aria-label', nextLabel);
  const nextRateText = baseRate + '×';
  if (byId('spdbtn').textContent !== nextRateText) byId('spdbtn').textContent = nextRateText;
  const sm = byId('spdmenu');
  if (sm) sm.querySelectorAll('button').forEach(b => b.classList.toggle('on', Number(b.dataset.rate) === baseRate));
  if (!curClips.length) return;
  const wall = currentClip().start + clipOffset;
  if (!editingSeek) {
    byId('seek').value = wall - curClips[0].start;
    byId('track-bands').style.setProperty('--played', byId('seek').value / byId('seek').max * 100 + '%');
    const wallSec = currentClip().sourceStart + clipOffset;
    const label = wallLabel(wallSec);
    byId('ptime').textContent = label;
    byId('seek').setAttribute('aria-valuetext', label);
    if (typeof syncHudClock === 'function') syncHudClock(wallSec);
  }
  updateBufferedTimeline();
  if (liveMode) {
    const noNewerPlayable = curClipIx === curClips.length - 1 ||
      (typeof findPlayableClip === 'function' && findPlayableClip(curClipIx + 1, 1) < 0);
    const lastClip = curClips[curClips.length - 1];
    const tailLag = lastClip ? Math.max(0, (lastClip.start + lastClip.length) - (currentClip().start + clipOffset)) : 0;
    const liveLagLimit = typeof LIVE_ON_LATEST_LAG_SEC === 'number' ? LIVE_ON_LATEST_LAG_SEC : 80;
    const withinLiveWindow = curClipIx >= curClips.length - 2 && tailLag <= liveLagLimit;
    const onLatest = followLatest && (noNewerPlayable || withinLiveWindow);
    byId('lv-status').textContent = onLatest ? (atEnd ? '等待新录像' : '跟随最新') : '回看中';
    byId('lv-back').hidden = onLatest;
    byId('lv-back').disabled = onLatest;
    const liveHidden = onLatest && !atEnd;
    byId('livep').hidden = liveHidden;
    byId('livep').classList.toggle('has-back', !onLatest);
    byId('player').classList.toggle('has-live-bar', !liveHidden);
  }
}

function seekWall(target, direction = 1) {
  if (!curClips.length) return;
  if (liveMode) {
    followLatest = false;
    if (typeof syncLiveStream === 'function') syncLiveStream();
    if (typeof stopLiveWaitPoll === 'function') stopLiveWaitPoll();
  }
  let {ix, offset} = locateWall(target);
  if (ix > 0 && curClips[ix].start > target) {
    const previous = curClips[ix - 1];
    const gap = timelineGapSummary(curClips[ix]);
    if (gap) toast('跳过 ' + gap.label);
    if (direction < 0) {
      ix -= 1;
      offset = Math.max(0, previous.length - 0.1);
    }
  }
  if (typeof resolvePlayableTarget === 'function' && !clipPlayableFiles(curClips[ix], offset).length) {
    const resolved = resolvePlayableTarget(ix, offset, direction);
    if (resolved) { ix = resolved.ix; offset = resolved.offset; }
  }
  const videos = activeVideos();
  const group = curClips[ix];
  const shown = camSel === 'all' ? group.vids : group.vids.filter(v => v.cam === camSel);
  const available = shown.filter(v => !videoDuration(v) || offset < v.duration);
  const canReuse = ix === curClipIx && videos.length && available.length === videos.length &&
    videos.every(v => !v.error && !v.dataset.loadFailed && available.some(f => f.cam === v.dataset.cam));
  if (canReuse) {
    if (typeof seekGen === 'number') seekGen += 1;
    videos.forEach(v => { v.dataset.previewLead = String(previewLeadForQuality()); });
    let needsParts = videos.some(v => v.dataset.mse ? !hasPreviewLead(v, offset)
      : v.dataset.parts && !hasBufferedTime(v, offset));
    if (curQ !== 'orig' && needsParts && typeof snapPreviewOffset === 'function') {
      const snapped = snapPreviewOffset(offset, group.length);
      if (snapped !== offset && (!available.length || available.every(f => !videoDuration(f) || snapped < f.duration))) {
        offset = snapped;
        needsParts = videos.some(v => v.dataset.mse ? !hasPreviewLead(v, offset)
          : v.dataset.parts && !hasBufferedTime(v, offset));
      }
    }
    clipOffset = offset; atEnd = false; lastTick = performance.now();
    resetPlaybackClock();
    dropPrefetch();
    if (camSel === 'all' && needsParts && videos.length > 1) {
      videos.forEach(v => {
        if (typeof captureHoldCanvas === 'function' && v.parentElement) captureHoldCanvas(v.parentElement, v, 'overview');
      });
      if (typeof armOverviewCurtain === 'function') armOverviewCurtain(byId('vgrid'));
    } else if (camSel !== 'all' && videos.length === 1 && typeof armSingleHold === 'function') {
      const v0 = videos[0];
      if (v0 && v0.parentElement && v0.videoWidth && (needsParts || Math.abs(offset - v0.currentTime) > 0.5)) {
        armSingleHold(v0.parentElement, v0, v0);
      }
    }
    if (wantedPlay && camSel === 'all' && needsParts) {
      overviewPosition = offset;
      videos.forEach(v => v.pause());
    }
    if (camSel === 'all' && overviewPosition !== null) overviewPosition = offset;
    videos.forEach(v => {
      v.dataset.seekRevision = String((Number(v.dataset.seekRevision) || 0) + 1);
      v.dataset.seekTarget = String(offset);
      if (v.readyState < 1 || v.dataset.positioning) {
        if (v._hls) {
          v._hlsPausedLoad = false;
          v._hlsSoftPaused = false;
          try { v._hls.startLoad(offset, true); } catch (e) {}
        }
        return;
      }
      const status = v.parentElement.querySelector('.cload');
      if (v.dataset.mse && !hasPreviewLead(v, offset)) {
        v.dataset.startBuffer = '1';
        v.pause();
        status.classList.add('buffering');
        status.textContent = '缓冲中…';
      } else {
        delete v.dataset.startBuffer;
        if (!v.dataset.mse && !(typeof IS_IOS !== 'undefined' && IS_IOS)) {
          v._nativeFresh = true;
          v._nativeFreshUntil = 0;
        }
      }
      const durCap = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : (videoDuration(v) || offset);
      const target = bufferedPosition(v, Math.min(offset, durCap));
      setVideoTime(v, target);
      if (v._hls && !hasPreviewLead(v, target)) {
        v._hlsPausedLoad = false;
        v._hlsSoftPaused = false;
        try { v._hls.startLoad(target, true); } catch (e) {}
      }
      status.hidden = !v.dataset.startBuffer;
      if (typeof markCellFrameState === 'function') {
        if (v.dataset.startBuffer || v.seeking) markCellFrameState(v, false);
        else if (v.readyState >= 2 && !v.dataset.positioning) markCellFrameState(v, true);
      }
      if (wantedPlay) tryPlay(v);
    });
    if (typeof syncStageBuffering === 'function') syncStageBuffering();
    updateControls(); updateHud(offset);
  } else {
    if (curQ !== 'orig' && typeof snapPreviewOffset === 'function') {
      const snapped = snapPreviewOffset(offset, group.length);
      if (!available.length || available.every(f => !videoDuration(f) || snapped < f.duration)) {
        offset = snapped;
      }
    }
    showClip(ix, offset, false, true);
  }
}

function advanceClip() {
  const old = currentClip();
  const nextIx = typeof findPlayableClip === 'function' ? findPlayableClip(curClipIx + 1, 1) : curClipIx + 1;
  const next = nextIx >= 0 ? curClips[nextIx] : null;
  if (!next) {
    atEnd = true; clipOffset = old.length;
    activeVideos().forEach(v => v.pause());
    // 实时预览播到最新段末尾时，只要用户仍在播放态（即便此前回拖/暂停后再播放过），自动恢复跟随最新，
    // 以便新片段一刷新立刻自动续播，并立即检查一次远端最新片段。
    if (liveMode && wantedPlay) followLatest = true;
    if (!(liveMode && followLatest)) wantedPlay = false;
    if (typeof syncLiveStream === 'function') syncLiveStream();
    updateControls();
    if (liveMode && followLatest) {
      if (typeof scheduleLiveWaitPoll === 'function') scheduleLiveWaitPoll();
      if (typeof liveTick === 'function') liveTick(true);
    }
    return;
  }
  if (liveMode && wantedPlay && nextIx === curClips.length - 1) {
    followLatest = true;
    if (typeof syncLiveStream === 'function') syncLiveStream();
  }
  showClip(nextIx, 0, true);
}

function tick() {
  if (!curClips.length || atEnd) return;
  if (typeof document !== 'undefined' && document.hidden) return;
  if (!wantedPlay && overviewPosition === null) {
    if (camSel === 'all' && typeof maybeRevealOverview === 'function' &&
        typeof byId === 'function' && byId('vgrid')?.classList?.contains?.('curtain')) {
      maybeRevealOverview(activeVideos());
    }
    return;
  }
  const now = performance.now(), elapsed = (now - lastTick) / 1000;
  lastTick = now;
  const videos = activeVideos();
  if (typeof syncHlsFairness === 'function') syncHlsFairness(videos);
  if (wantedPlay && camSel === 'all' && !syncOverview(videos)) {
    updateControls(); updateHud(clipOffset);
    return;
  }
  if (camSel === 'all' && typeof maybeRevealOverview === 'function') maybeRevealOverview(videos);
  const advancing = [];
  for (const v of videos) {
    if (v.dataset.startBuffer) tryPlay(v);
    if (!v.dataset.mse && typeof recoverNativeStall === 'function') recoverNativeStall(v, now, false);
    if (v.dataset.mse && wantedPlay && !v.ended && !v.error && !v.seeking && !v.dataset.positioning &&
        typeof bufferedPosition === 'function') {
      const bridged = bufferedPosition(v, v.currentTime);
      if (bridged > v.currentTime + 0.005) {
        if (typeof setVideoTime === 'function') setVideoTime(v, bridged);
        else v.currentTime = bridged;
      }
    }
    const previous = videoTimes.get(v), time = v.currentTime;
    videoTimes.set(v, time);
    if (wantedPlay && !v.paused && !v.ended && !v.error && !v.seeking && !v.dataset.positioning &&
        v.readyState >= 2 && previous !== undefined && time > previous + 0.001 && time + 0.12 >= clipOffset) {
      advancing.push(v);
    }
  }
  const lead = advancing.find(v => v === clockVideo) || advancing.find(v => v.readyState >= 3) || advancing[0];
  if (lead) {
    if (typeof checkDriveVideoLock === 'function' && checkDriveVideoLock(advancing, now)) return;
    clockVideo = lead;
    clipOffset = Math.max(clipOffset, lead.currentTime);
    lead.playbackRate = baseRate;
    for (const v of videos) {
      if (v === lead || v.ended || v.error || v.seeking || v.readyState < 2 || v.dataset.positioning) continue;
      const diff = v.currentTime - clipOffset;
      if (Math.abs(diff) > 0.45) {
        const target = Math.min(clipOffset, v.duration || clipOffset);
        if (v.dataset.mse ? hasPreviewLead(v, target) : (!v.dataset.parts || hasBufferedTime(v, target))) {
          setVideoTime(v, target);
        }
      }
      v.playbackRate = baseRate * (Math.abs(diff) > 0.04 && Math.abs(diff) <= 0.45 ? Math.max(0.85, Math.min(1.15, 1 - diff * 0.75)) : 1);
    }
  } else if (wantedPlay) {
    const ended = videos.filter(v => v.ended);
    const endedAt = ended.reduce((pos, v) => Math.max(pos, v.currentTime), 0);
    // The source and its 24 fps preview can end on different frames. A camera
    // still waiting for its URL or permanently failed must not pin the clock at that last frame.
    const allFinishedOrFailed = videos.length > 0 && ended.length > 0 &&
      videos.every(v => v.ended || v.error || v.dataset.loadFailed);
    const onlyWaiting = videos.every(v => v.ended || v.error || v.dataset.loadFailed || v.dataset.positioning);
    const hasNextPlayable = typeof findPlayableClip === 'function'
      ? findPlayableClip(curClipIx + 1, 1) >= 0 : curClipIx + 1 < curClips.length;
    const skipEmpty = !videos.length && (!(typeof liveMode !== 'undefined' && liveMode) || hasNextPlayable);
    if (allFinishedOrFailed || skipEmpty) {
      if (!editingSeek) { advanceClip(); return; }
    } else if (onlyWaiting && ended.length && currentClip().length - endedAt <= 0.1) {
      clipOffset = Math.max(endedAt, clipOffset + elapsed * baseRate);
    }
  }
  const remaining = currentClip().length - clipOffset;
  if (wantedPlay && remaining <= 0.015) {
    if (!editingSeek) advanceClip();
    return;
  }
  if (typeof liveMode !== 'undefined' && liveMode && followLatest && camSel === 'all' &&
      remaining <= 12 && !liveStream && typeof syncLiveStream === 'function') {
    syncLiveStream();
  }
  if (wantedPlay) prepareNext();
  updateControls(); updateHud(clipOffset);
}

function playAll() {
  wantedPlay = true; lastTick = performance.now();
  byId('startmask').classList.remove('show');
  if (typeof clearDriveVideoLock === 'function') clearDriveVideoLock();
  if (!curClips.length) { updateControls(); return; }
  if (atEnd) {
    if (liveMode) {
      followLatest = true;
      if (typeof syncLiveStream === 'function') syncLiveStream();
      const nextIx = typeof findPlayableClip === 'function'
        ? findPlayableClip(curClipIx + 1, 1)
        : (curClipIx + 1 < curClips.length ? curClipIx + 1 : -1);
      if (nextIx >= 0) {
        showClip(nextIx, 0, true);
      } else {
        updateControls();
        if (typeof scheduleLiveWaitPoll === 'function') scheduleLiveWaitPoll();
        if (typeof liveTick === 'function') liveTick(true);
      }
      return;
    }
    showClip(0, 0);
    return;
  }
  if (liveMode) {
    const lastClip = curClips[curClips.length - 1];
    const tailLag = lastClip ? Math.max(0, (lastClip.start + lastClip.length) - (currentClip().start + clipOffset)) : Infinity;
    const liveLagLimit = typeof LIVE_ON_LATEST_LAG_SEC === 'number' ? LIVE_ON_LATEST_LAG_SEC : 80;
    if (curClipIx === curClips.length - 1 || (curClipIx === curClips.length - 2 && tailLag <= liveLagLimit)) {
      followLatest = true;
      if (typeof syncLiveStream === 'function') syncLiveStream();
    }
  }
  const videos = activeVideos();
  videos.forEach(v => {
    if (typeof clearPlayWatch === 'function') clearPlayWatch(v);
    delete v.dataset.wxRetried;
    if (v.readyState === 0 && !v.dataset.mse && v.getAttribute('src')) {
      try { v.load(); } catch (e) {}
    } else if (!v.dataset.mse && !(typeof IS_IOS !== 'undefined' && IS_IOS) && v.readyState === 2 && !v.seeking && !v.dataset.positioning &&
        typeof nativeBufferedLead === 'function' && (nativeBufferedLead(v) >= 0.5 || nativeBufferedToEnd(v))) {
      const dur = videoDuration(v);
      const nudge = dur ? Math.min(Math.max(0, dur - 0.02), v.currentTime + 0.005) : v.currentTime + 0.005;
      setVideoTime(v, nudge);
    }
    const status = v.parentElement?.querySelector?.('.cload');
    if (status && !v.dataset.outside && !v.dataset.loadFailed && !v.error &&
        (v.readyState < 2 || v.dataset.startBuffer)) {
      status.classList.add('buffering');
      status.textContent = '缓冲中…';
      status.hidden = false;
    }
  });
  if (camSel === 'all' && typeof syncOverview === 'function') syncOverview(videos);
  else videos.forEach(v => tryPlay(v));
  if (typeof syncHlsFairness === 'function') syncHlsFairness(videos);
  if (typeof cameraBar === 'function') cameraBar();
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
  updateControls();
  if (isImmersivePlayer()) bumpFullscreenControls();
  if (typeof syncGforceHud === 'function') syncGforceHud(playbackOffset());
}

function pauseAll(keepFollow = false) {
  if (curClips.length) clipOffset = playbackOffset();
  wantedPlay = false;
  if (typeof resetVideoRenderGuard === 'function') resetVideoRenderGuard();
  dropPrefetch();
  if (typeof pauseHlsLoads === 'function') pauseHlsLoads();
  updateDemand();
  if (liveMode && !keepFollow) {
    followLatest = false;
    if (typeof syncLiveStream === 'function') syncLiveStream();
    if (typeof stopLiveWaitPoll === 'function') stopLiveWaitPoll();
  }
  activeVideos().forEach(v => {
    if (typeof clearPlayWatch === 'function') clearPlayWatch(v, true);
    v.pause();
    const status = v.parentElement?.querySelector?.('.cload');
    if (status && !v.dataset.outside && !v.dataset.loadFailed && !v.error &&
        v.readyState >= 2 && !v.seeking) {
      status.hidden = true;
    }
  });
  if (typeof syncStageBuffering === 'function') syncStageBuffering();
  updateControls();
  if (isImmersivePlayer()) bumpFullscreenControls();
  if (typeof syncGforceHud === 'function') syncGforceHud(clipOffset);
}

function toggleSpeed(e) {
  if (e) e.stopPropagation();
  const sel = byId('spdsel');
  if (!sel) return;
  const open = !sel.classList.contains('open');
  closeQ();
  if (open) sel.classList.add('open');
}
function setSpeed(rate) {
  closeQ();
  baseRate = rate;
  activeVideos().forEach(v => v.playbackRate = baseRate);
  updateControls();
}
function cycleSpeed() {
  const speeds = [0.5, 1, 2, 4];
  setSpeed(speeds[(speeds.indexOf(baseRate) + 1) % speeds.length]);
}

function fmtSec(x) {
  const seconds = Math.max(0, Math.floor(x || 0));
  return String(Math.floor(seconds / 60)).padStart(2, '0') + ':' + String(seconds % 60).padStart(2, '0');
}

function closePlayback() {
  ++sessionId; ++renderId; ++telRequestId; TEL_KEY = ''; TEL_META = {};
  releaseDemand();
  if (liveStream) liveStream.close();
  liveStream = null; liveDirty = false; liveSignature = '';
  if (indexRequest) indexRequest.abort();
  if (clipRequest) clipRequest.abort();
  if (gapRequest) gapRequest.abort();
  if (typeof cancelGapEvidenceTimer === 'function') cancelGapEvidenceTimer();
  if (typeof cancelTelemetryTimer === 'function') cancelTelemetryTimer();
  if (typeof loadTelemetry === 'function' && loadTelemetry._abort) {
    try { loadTelemetry._abort.abort(); } catch (e) {}
    loadTelemetry._abort = null;
  }
  gapSignature = ''; gapEvidence.clear();
  clearInterval(syncTimer); clearInterval(liveTimer);
  if (typeof stopLiveWaitPoll === 'function') stopLiveWaitPoll();
  liveReading = false; atEnd = false; wantedPlay = false; editingSeek = false; overviewPosition = null;
  resetPlaybackClock();
  const teardownVideos = typeof allGridVideos === 'function' ? allGridVideos() : activeVideos();
  teardownVideos.forEach(v => { v._parked = false; v.onended = v.onerror = null; releaseVideo(v); });
  if (typeof clearParkedVideos === 'function') clearParkedVideos();
  dropPrefetch();
  cur = null; curClips = []; triggerTime = null; triggerSource = null; TEL = null; TEL_META = {};
  playerRecording = null;
  updateRecordingActions();
  seekPointerStart = null; byId('seek').removeAttribute('title');
  cameraBarSignature = '';
  if (byId('cambar')) byId('cambar').replaceChildren();
  if (byId('cam-all-pill')) byId('cam-all-pill').hidden = true;
  if (byId('sxh-all-btn')) byId('sxh-all-btn').hidden = true;
  byId('track-bands').replaceChildren(); bufferedTimelineSignature = null;
  byId('ic-rows').replaceChildren(); if (typeof closeFileInfo === 'function') closeFileInfo(); else byId('ic-rows').classList.remove('open');
  closeTelDetails();
  byId('tpanel').classList.remove('show'); resetHud();
  byId('ptime').textContent = '--:--:--'; byId('track-end').textContent = '';
  if (byId('clipbar')) { byId('clipbar').replaceChildren(); byId('clipbar').classList.remove('show'); }
  if (byId('ic-fold')) byId('ic-fold').textContent = t('文件信息');
  byId('startmask').classList.remove('show');
  if (typeof clearDriveVideoLock === 'function') clearDriveVideoLock();
  if (byId('vwrap')?.classList) byId('vwrap').classList.remove('is-buffering');
  if (byId('vload-pill')) byId('vload-pill').hidden = true;
  byId('ppbtn').disabled = true;
  updateControls();
}

function closePlayer(skipRender = false) {
  closeExport(); closeQ();
  if (!byId('player').classList.contains('open')) return;
  watchId = ''; trafficSample = null;
  setTrafficValue('play-rate', 0); setTrafficValue('play-bytes', 0);
  if (fullscreenEl()) (document.exitFullscreen || document.webkitExitFullscreen)?.call(document)?.catch?.(() => {});
  closePlayback(); liveMode = false;
  if (typeof lastPlayerRatio !== 'undefined') lastPlayerRatio = 0.75;
  if (byId('vwrap')?.style) byId('vwrap').style.width = '';
  if (byId('vgrid')?.style) byId('vgrid').style.width = '';
  const tr = typeof document !== 'undefined' && typeof document.querySelector === 'function'
    ? document.querySelector('.player .transport')
    : null;
  if (tr?.style) tr.style.width = '';
  byId('vgrid').replaceChildren();
  byId('player').classList.remove('open', 'expanded', 'fs-idle', 'library-open', 'live-mode', 'inspector-open');
  clearTimeout(fsIdleTimer); updateFullscreenButton();
  byId('livep').hidden = true;
  byId('player').classList.remove('has-live-bar');
  document.body.classList.remove('watching');
  syncOverlayScroll();
  if (!skipRender) {
    const liveTab = byId('tab-live');
    if (liveTab && liveTab.classList.contains('active')) {
      liveTab.classList.remove('active');
      const ix = Object.keys(data).indexOf(currentCat);
      if (ix >= 0) byId('tabs').children[ix].classList.add('active');
    }
    render(currentCat); window.scrollTo(0, listScroll);
    if (typeof refreshLive === 'function') refreshLive();
  }
}

byId('ppbtn').onclick = () => wantedPlay && !atEnd ? pauseAll() : playAll();
byId('startmask').onclick = playAll;
if (byId('parkmask')) byId('parkmask').onclick = playAll;
byId('skip-back').onclick = () => { if (cur) seekWall(currentClip().start + playbackOffset() - 10, -1); };
byId('skip-next').onclick = () => { if (cur) seekWall(currentClip().start + playbackOffset() + 10); };
byId('trigger-marker').onclick = () => { if (triggerTime !== null) seekWall(triggerTime); };
const seekEl = byId('seek');
let seekTouchId = null, seekPointerId = null, seekDragValue = null, seekSkipChange = false, seekDragRect = null;
function measureSeekRect() {
  const bands = byId('track-bands');
  let rect = bands ? bands.getBoundingClientRect() : null;
  if (!rect || !(rect.width > 0)) rect = seekEl.getBoundingClientRect();
  return (rect && rect.width > 0) ? rect : null;
}
function seekValueAtClientX(clientX) {
  const max = Number(seekEl.max) || 0;
  if (!(max > 0)) return 0;
  const rect = seekDragRect || measureSeekRect();
  if (!rect || !(rect.width > 0)) return Number(seekEl.value) || 0;
  const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
  return ratio * max;
}
function previewSeekValue(raw) {
  if (!curClips.length) return 0;
  const max = Number(seekEl.max) || 0;
  const val = Math.max(0, Math.min(max, Number(raw) || 0));
  seekDragValue = val;
  seekEl.value = String(val);
  byId('track-bands').style.setProperty('--played', (max > 0 ? val / max * 100 : 0) + '%');
  const wallSec = recordingTime(curClips[0].start + val);
  const time = wallLabel(wallSec);
  byId('ptime').textContent = time;
  seekEl.setAttribute('aria-valuetext', time);
  if (typeof syncHudClock === 'function') syncHudClock(wallSec);
  return val;
}
function finishSeek() {
  editingSeek = false;
  seekDragRect = null;
  seekEl.classList.remove('dragging');
  if (typeof syncHlsFairness === 'function') syncHlsFairness();
  if (isImmersivePlayer()) bumpFullscreenControls();
  // Flush a refresh deferred during the gesture, including manual-only live mode.
  setTimeout(() => { if (liveMode && liveDirty && !editingSeek) liveTick(); }, 0);
}
function commitSeekValue(val, tapClientX = null) {
  if (tapClientX !== null && seekPointerStart !== null && Math.abs(tapClientX - seekPointerStart) < 4) {
    const gap = timelineGapAt(tapClientX);
    if (gap) {
      const label = gap.title;
      setTimeout(() => toast(label), 0);
    }
  }
  seekPointerStart = null;
  seekDragValue = null;
  editingSeek = false;
  seekSkipChange = true;
  setTimeout(() => { seekSkipChange = false; }, 120);
  if (curClips.length) seekWall(curClips[0].start + Number(val));
  finishSeek();
}
function findTouchById(list, id) {
  if (!list) return null;
  for (let i = 0; i < list.length; i++) if (list[i].identifier === id) return list[i];
  return null;
}
// iOS Safari / WKWebView 上原生 <input type="range"> 拒绝从轨道任意处起拖且在全屏易被手势取消,
// 用 non-passive touch 事件接管整条时间轴拖拽, 确保点按/滑动/手指移出轨道外均顺滑生效。
seekEl.addEventListener('touchstart', event => {
  if (seekEl.disabled || !curClips.length || !event.changedTouches.length) return;
  const touch = event.changedTouches[0];
  event.preventDefault();
  seekTouchId = touch.identifier;
  seekPointerStart = touch.clientX;
  editingSeek = true;
  seekDragRect = measureSeekRect();
  seekEl.classList.add('dragging');
  dropPrefetch();
  if (typeof pauseHlsLoads === 'function') pauseHlsLoads();
  if (isImmersivePlayer()) bumpFullscreenControls();
  previewSeekValue(seekValueAtClientX(touch.clientX));
}, { passive: false });
window.addEventListener('touchmove', event => {
  if (seekTouchId === null) return;
  const touch = findTouchById(event.changedTouches, seekTouchId) || findTouchById(event.touches, seekTouchId);
  if (!touch) return;
  event.preventDefault();
  if (isImmersivePlayer()) bumpFullscreenControls();
  previewSeekValue(seekValueAtClientX(touch.clientX));
}, { passive: false });
function endTouchSeek(event) {
  if (seekTouchId === null) return;
  const touch = findTouchById(event.changedTouches, seekTouchId);
  if (!touch && findTouchById(event.touches, seekTouchId)) return;
  seekTouchId = null;
  const val = touch ? previewSeekValue(seekValueAtClientX(touch.clientX))
    : (seekDragValue !== null ? seekDragValue : Number(seekEl.value) || 0);
  commitSeekValue(val, touch ? touch.clientX : null);
}
window.addEventListener('touchend', endTouchSeek, { passive: true });
window.addEventListener('touchcancel', endTouchSeek, { passive: true });
seekEl.onpointerdown = event => {
  if (event.pointerType === 'touch' || seekEl.disabled || !curClips.length) return;
  seekPointerId = event.pointerId;
  seekPointerStart = event.clientX;
  editingSeek = true;
  seekDragRect = measureSeekRect();
  seekEl.classList.add('dragging');
  dropPrefetch();
  if (typeof pauseHlsLoads === 'function') pauseHlsLoads();
  if (isImmersivePlayer()) bumpFullscreenControls();
  try { seekEl.setPointerCapture?.(event.pointerId); } catch (e) {}
  previewSeekValue(seekValueAtClientX(event.clientX));
};
seekEl.onpointermove = function(event) {
  if (seekPointerId !== null && event.pointerId === seekPointerId) {
    if (isImmersivePlayer()) bumpFullscreenControls();
    previewSeekValue(seekValueAtClientX(event.clientX));
    return;
  }
  const gap = timelineGapAt(event.clientX);
  if (gap) { this.title = gap.title; return; }
  if (!curClips.length) { this.title = ''; return; }
  const rect = this.getBoundingClientRect();
  if (!(rect.width > 0)) { this.title = ''; return; }
  const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
  this.title = wallLabel(recordingTime(curClips[0].start + ratio * (Number(this.max) || 0)));
};
seekEl.onpointerleave = function() { this.removeAttribute('title'); };
function endPointerSeek(event) {
  if (event.pointerType === 'touch' || seekTouchId !== null) return;
  if (seekPointerId === null || event.pointerId !== seekPointerId) return;
  seekPointerId = null;
  try { if (seekEl.hasPointerCapture?.(event.pointerId)) seekEl.releasePointerCapture(event.pointerId); } catch (e) {}
  const val = previewSeekValue(seekValueAtClientX(event.clientX));
  commitSeekValue(val, event.clientX);
}
seekEl.onpointerup = endPointerSeek;
window.addEventListener('pointerup', endPointerSeek);
window.addEventListener('pointercancel', event => {
  if (event.pointerType === 'touch' || seekTouchId !== null) return;
  if (seekPointerId === null) return;
  const val = seekDragValue !== null ? seekDragValue : Number(seekEl.value) || 0;
  seekPointerId = null;
  commitSeekValue(val, null);
});
seekEl.oninput = function() {
  if (!curClips.length || seekTouchId !== null || seekPointerId !== null) return;
  editingSeek = true;
  previewSeekValue(this.value);
};
seekEl.onchange = function() {
  if (seekSkipChange) { seekSkipChange = false; return; }
  editingSeek = false;
  if (curClips.length) seekWall(curClips[0].start + Number(this.value));
  finishSeek();
};
seekEl.onblur = () => { if (seekTouchId === null && seekPointerId === null) finishSeek(); };
let fsIdleTimer = null;
let fsWokeAt = 0;
function shouldIgnoreStageToggleClick(e) {
  if (e && e.target && typeof e.target.closest === 'function' &&
      e.target.closest('button, a, input, .ghud-wrap, .sxh-ctrl, .cload:not(.buffering)')) return true;
  if (typeof isImmersivePlayer === 'function' && isImmersivePlayer()) {
    const now = typeof performance !== 'undefined' ? performance.now() : Date.now();
    if (fsWokeAt && now - fsWokeAt < 450) return true;
  }
  return false;
}
function updateFullscreenButton() {
  const btn = byId('screenbtn');
  if (!btn) return;
  const on = isImmersivePlayer();
  const label = t(on ? '退出全屏' : '全屏');
  btn.setAttribute('aria-label', label);
  btn.title = label;
  const path = btn.querySelector('svg path');
  if (path) {
    path.setAttribute('d', on
      ? 'M4 9H9V4M20 9H15V4M4 15H9V20M20 15H15V20'
      : 'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5');
  }
}
function bumpFullscreenControls(fromTap = false) {
  const player = byId('player');
  if (!player) return;
  clearTimeout(fsIdleTimer);
  if (fromTap && player.classList.contains('fs-idle')) {
    fsWokeAt = typeof performance !== 'undefined' ? performance.now() : Date.now();
  }
  player.classList.remove('fs-idle');
  if (!isImmersivePlayer()) return;
  fsIdleTimer = setTimeout(() => {
    const busyMenu = byId('expp')?.classList.contains('open') ||
      byId('qsel')?.classList.contains('open') || byId('spdsel')?.classList.contains('open');
    if (isImmersivePlayer() && wantedPlay && !atEnd && !editingSeek && !busyMenu) {
      player.classList.add('fs-idle');
    }
  }, 2800);
}
function onFullscreenSync() {
  if (!isImmersivePlayer()) {
    clearTimeout(fsIdleTimer);
    byId('player')?.classList.remove('fs-idle');
    try { screen.orientation?.unlock?.(); } catch (e) {}
  } else {
    bumpFullscreenControls();
  }
  updateFullscreenButton();
  layoutPlayer();
  requestAnimationFrame(layoutPlayer);
  setTimeout(layoutPlayer, 120);
}
async function toggleFullscreen() {
  const player = byId('player');
  const fsEl = fullscreenEl();
  if (fsEl) {
    try {
      const exitFn = document.exitFullscreen || document.webkitExitFullscreen;
      if (exitFn) await exitFn.call(document);
    } catch (e) {}
    player.classList.remove('expanded');
    onFullscreenSync();
    return;
  }
  if (player.classList.contains('expanded')) {
    player.classList.remove('expanded');
    onFullscreenSync();
    return;
  }
  const root = document.documentElement;
  const reqFn = root.requestFullscreen || root.webkitRequestFullscreen;
  if (reqFn) {
    try {
      await reqFn.call(root);
      if (fullscreenEl()) {
        if (matchMedia('(pointer:coarse)').matches) {
          try { screen.orientation?.lock?.('landscape')?.catch?.(() => {}); } catch (e) {}
        }
        onFullscreenSync();
        return;
      }
    } catch (e) {}
  }
  // iPhone / iOS Safari 不支持 documentElement.requestFullscreen: 单路优先调用原生视频全屏 (自动横屏满屏)
  if (camSel !== 'all') {
    const v = activeVideos()[0];
    if (v && typeof v.webkitEnterFullscreen === 'function' && v.readyState >= 1) {
      try { v.webkitEnterFullscreen(); return; } catch (e) {}
    }
  }
  player.classList.add('expanded');
  onFullscreenSync();
}
document.addEventListener('fullscreenchange', onFullscreenSync);
document.addEventListener('webkitfullscreenchange', onFullscreenSync);
byId('screenbtn').onclick = toggleFullscreen;
if (byId('cam-all-pill')) byId('cam-all-pill').onclick = e => { e.stopPropagation(); setCam('all'); };
if (byId('sxh-all-btn')) byId('sxh-all-btn').onclick = e => { e.stopPropagation(); setCam('all'); };
byId('player').addEventListener('pointermove', () => { if (isImmersivePlayer()) bumpFullscreenControls(false); });
byId('player').addEventListener('pointerdown', () => { if (isImmersivePlayer()) bumpFullscreenControls(true); });
byId('player').addEventListener('touchstart', () => { if (isImmersivePlayer()) bumpFullscreenControls(true); }, { passive: true });
document.addEventListener('keydown', e => {
  if (byId('tp-details').classList.contains('open') && e.key === 'Tab' && matchMedia('(max-width:999px)').matches) {
    const buttons = [...byId('tp-details').querySelectorAll('button:not([disabled])')];
    const first = buttons[0], last = buttons[buttons.length - 1];
    if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    return;
  }
  if (e.key !== 'Escape') return;
  if (byId('dpick-modal')?.classList.contains('open')) { closeDatePicker(); return; }
  if (byId('stitch')?.classList.contains('open')) {
    if (activeExportJob && activeExportJob.state === 'running') minimizeExport();
    else dismissExportJob();
    return;
  }
  if (byId('tp-details').classList.contains('open')) { closeTelDetails(); return; }
  if (storageHelpButton) { const button = storageHelpButton; storageHelpClose(); button.focus(); return; }
  if (byId('expp').classList.contains('open')) { closeExport(); return; }
  if (fullscreenEl()) return;
  if (byId('player').classList.contains('expanded')) { byId('player').classList.remove('expanded'); onFullscreenSync(); return; }
  closePlayer(); closePanel();
});

/* === 60-storage-settings.js === */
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

/* === 70-notify-codec-adb.js === */
/* ---------- 推送通知 (微信 PushPlus / Bark / 飞书) ---------- */
const NT_SENS = ['nt-to', 'nt-appid', 'nt-hook', 'nt-url', 'nt-pp-topic'];
let ntHidden = true;            // 默认隐藏已有敏感信息, 截图安全; 空白字段始终可直接输入
function ntMask(v) {
  v = (v || '').trim();
  if (!v) return '';
  if (v.length <= 8) return '•'.repeat(10);
  return v.slice(0, 4) + '•'.repeat(Math.min(20, v.length - 7)) + v.slice(-3);
}
function ntMaskUrl(v) {
  v = (v || '').trim();
  if (!v) return '';
  const m = /^([a-z]+:\/\/)/i.exec(v);
  return (m ? m[1] : '') + '•'.repeat(12);
}
function ntClearReal() {
  NT_SENS.forEach(id => { const el = document.getElementById(id); if (el) delete el.dataset.real; });
}
function ntReal(id) {
  const el = document.getElementById(id);
  if (!el) return '';
  return (el.dataset.real !== undefined ? el.dataset.real : el.value || '').trim();
}
function ntSetEye(hide) {
  ntHidden = !!hide;
  NT_SENS.forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    if (ntHidden) {
      const raw = el.dataset.real !== undefined ? el.dataset.real : (el.value || '');
      if (raw.trim()) {
        el.dataset.real = raw;
        el.value = id === 'nt-url' ? ntMaskUrl(raw) : ntMask(raw);
        el.readOnly = true;
        el.classList.add('masked');
      } else {
        delete el.dataset.real;
        el.value = '';
        el.readOnly = false;
        el.classList.remove('masked');
      }
    } else {
      if (el.dataset.real !== undefined) { el.value = el.dataset.real; delete el.dataset.real; }
      el.readOnly = false;
      el.classList.remove('masked');
    }
  });
  const sec = document.getElementById('nt-secret');
  if (sec) sec.placeholder = ntHidden && sec.dataset.has === '1' ? 'App Secret ••••••••••'
    : (sec.dataset.has === '1' ? 'App Secret 已保存, 留空表示不修改' : 'App Secret');
  const ppt = document.getElementById('nt-pp-token');
  if (ppt) ppt.placeholder = ntHidden && ppt.dataset.has === '1' ? 'Token ••••••••••'
    : (ppt.dataset.has === '1' ? 'Token 已保存, 留空表示不修改' : 'Token (从 pushplus.plus 复制)');
  const bku = document.getElementById('nt-bark-url');
  if (bku) bku.placeholder = ntHidden && bku.dataset.has === '1' ? '推送地址 / Key ••••••••••'
    : (bku.dataset.has === '1' ? '推送地址 / Key 已保存, 留空表示不修改' : '推送地址或 Key (如 https://api.day.app/xxxx，多设备逗号分隔)');
  const btn = document.getElementById('nt-eye'), tip = document.getElementById('nt-eyetip');
  if (btn) btn.innerHTML = '<svg class="ic"><use href="#' + (ntHidden ? 'i-eye' : 'i-eye-off') + '"/></svg>'
    + (ntHidden ? '显示' : '隐藏');
  if (tip) tip.textContent = ntHidden ? '敏感信息已隐藏（截图安全）' : '敏感信息已明文显示，注意别外发';
}
function ntToggleEye() { ntSetEye(!ntHidden); }
function ntFillOrigin() {
  const el = document.getElementById('nt-url');
  if (!el || !/^https?:\/\//i.test(location.origin || '')) return;
  delete el.dataset.real;
  el.readOnly = false;
  el.classList.remove('masked');
  el.value = location.origin;
  toast('已填入当前访问地址，记得点「保存设置」');
}
function ntSyncCardStates() {
  const pp = !!document.getElementById('nt-pp-en')?.checked;
  const bk = !!document.getElementById('nt-bark-en')?.checked;
  const fs = !!document.getElementById('nt-fs-en')?.checked;
  const ppEl = document.getElementById('nt-pp-token');
  const bkEl = document.getElementById('nt-bark-url');
  const secEl = document.getElementById('nt-secret');
  const ppReady = pp && !!(ppEl?.value.trim() || ppEl?.dataset.has === '1');
  const bkReady = bk && !!(bkEl?.value.trim() || bkEl?.dataset.has === '1');
  const mode = document.getElementById('nt-mode')?.value || 'dm';
  const hasApp = !!(ntReal('nt-appid') && (secEl?.value.trim() || secEl?.dataset.has === '1'));
  const fsReady = fs && (mode === 'group' ? !!ntReal('nt-hook') : (hasApp && !!ntReal('nt-to')));
  const setCard = (cardId, badgeId, on, ready) => {
    const card = document.getElementById(cardId);
    const badge = document.getElementById(badgeId);
    if (card) card.classList.toggle('is-active', on);
    if (badge) {
      badge.className = 'nt-badge ' + (!on ? 'off' : (ready ? 'on' : 'warn'));
      badge.textContent = !on ? '未启用' : (ready ? '已启用' : '待填配置');
    }
  };
  setCard('nt-card-pp', 'nt-pp-state', pp, ppReady);
  setCard('nt-card-bark', 'nt-bark-state', bk, bkReady);
  setCard('nt-card-fs', 'nt-fs-state', fs, fsReady);
  const sum = document.getElementById('nt-ch-summary');
  if (sum) sum.textContent = '已开启 ' + ((pp ? 1 : 0) + (bk ? 1 : 0) + (fs ? 1 : 0)) + ' / 3';
}
function ntChannelUI(fromUser) {
  const pp = document.getElementById('nt-pp-en')?.checked;
  const bk = document.getElementById('nt-bark-en')?.checked;
  const fs = document.getElementById('nt-fs-en')?.checked;
  if (fromUser && (pp || bk || fs)) {
    const en = document.getElementById('nt-en');
    if (en && !en.checked) en.checked = true;
  }
  const wpBox = document.getElementById('nt-pp-fields');
  const bkBox = document.getElementById('nt-bark-fields');
  const fsBox = document.getElementById('nt-fs-fields');
  if (wpBox) wpBox.style.display = pp ? '' : 'none';
  if (bkBox) bkBox.style.display = bk ? '' : 'none';
  if (fsBox) fsBox.style.display = fs ? '' : 'none';
  ntSyncCardStates();
}

async function ntLoad() {
  try {
    const j = await (await fetch('/api/notify', { cache: 'no-store' })).json();
    document.getElementById('nt-en').checked = !!j.enabled;
    document.getElementById('nt-saved').checked = !!j.saved;
    document.getElementById('nt-pp-en').checked = !!j.pushplus_enabled;
    document.getElementById('nt-bark-en').checked = !!j.bark_enabled;
    document.getElementById('nt-fs-en').checked = !!j.feishu_enabled;
    document.getElementById('nt-mode').value = j.mode || 'dm';
    document.getElementById('nt-media').value = j.media || 'thumb';
    document.getElementById('nt-quality').value = j.quality || '480p';
    document.getElementById('nt-vdur').value = j.vdur || 30;
    document.getElementById('nt-bark-level').value = j.bark_level || 'timeSensitive';
    ntMediaUI();
    ntChannelUI(false);
    ntClearReal();
    document.getElementById('nt-to').value = j.receive_id || '';
    document.getElementById('nt-hook').value = j.webhook || '';
    document.getElementById('nt-appid').value = j.app_id || '';
    document.getElementById('nt-secret').value = '';
    document.getElementById('nt-secret').dataset.has = j.has_secret ? '1' : '0';
    document.getElementById('nt-pp-token').value = '';
    document.getElementById('nt-pp-token').dataset.has = j.has_pushplus_token ? '1' : '0';
    document.getElementById('nt-pp-topic').value = j.pushplus_topic || '';
    document.getElementById('nt-bark-url').value = '';
    document.getElementById('nt-bark-url').dataset.has = j.has_bark_url ? '1' : '0';
    document.getElementById('nt-bark-group').value = j.bark_group || '';
    const hasSavedUrl = !!(j.public_url || '').trim();
    document.getElementById('nt-url').value = hasSavedUrl ? j.public_url : '';
    document.getElementById('nt-delay').value = j.delay || 20;
    ntSetEye(ntHidden);
    ntSyncCardStates();
    // 尚未保存链接前缀时自动填入当前访问地址 (明文可编辑, 点保存即生效)
    if (!hasSavedUrl && /^https?:\/\//i.test(location.origin || '')) {
      const urlEl = document.getElementById('nt-url');
      if (urlEl) {
        delete urlEl.dataset.real;
        urlEl.readOnly = false;
        urlEl.classList.remove('masked');
        urlEl.value = location.origin;
      }
    }
    const m = document.getElementById('nt-msg');
    if (j.last && j.last.msg) {
      m.textContent = t('最近一次') + ': ' + (j.last.ok ? '✅ ' : '❌ ') + j.last.msg + ' (' + new Date(j.last.at * 1000).toLocaleString() + ')';
      m.style.color = j.last.ok ? 'var(--success-text)' : 'var(--danger-text)';
    } else if (!j.enabled) { m.textContent = t('未启用'); m.style.color = ''; }
    else {
      const ready = [];
      if (j.pushplus_ready) ready.push('微信 (PushPlus)');
      if (j.bark_ready) ready.push('Bark (iOS)');
      if (j.feishu_ready) ready.push('飞书');
      if (ready.length) {
        m.textContent = t('已启用') + ' ' + ready.join(' + ') + '，' + t('等待下一个哨兵事件');
        m.style.color = '';
      } else {
        m.textContent = t('已启用总开关，但尚未配置可用的微信、Bark 或飞书通道');
        m.style.color = 'var(--warning-text)';
      }
    }
  } catch (e) { document.getElementById('nt-msg').textContent = t('读取设置失败') + ': ' + e; }
}
async function ntSave() {
  const body = {
    enabled: document.getElementById('nt-en').checked,
    saved: document.getElementById('nt-saved').checked,
    pushplus_enabled: document.getElementById('nt-pp-en').checked,
    pushplus_token: document.getElementById('nt-pp-token').value.trim(),
    pushplus_topic: ntReal('nt-pp-topic'),
    bark_enabled: document.getElementById('nt-bark-en').checked,
    bark_url: document.getElementById('nt-bark-url').value.trim(),
    bark_group: document.getElementById('nt-bark-group').value.trim(),
    bark_level: document.getElementById('nt-bark-level').value,
    feishu_enabled: document.getElementById('nt-fs-en').checked,
    mode: document.getElementById('nt-mode').value,
    media: document.getElementById('nt-media').value,
    quality: document.getElementById('nt-quality').value,
    vdur: +document.getElementById('nt-vdur').value || 30,
    receive_id: ntReal('nt-to'),
    webhook: ntReal('nt-hook'),
    app_id: ntReal('nt-appid'),
    app_secret: document.getElementById('nt-secret').value.trim(),
    public_url: ntReal('nt-url'),
    delay: +document.getElementById('nt-delay').value || 20,
  };
  if (body.pushplus_enabled) {
    const ppSaved = document.getElementById('nt-pp-token').dataset.has === '1';
    if (!body.pushplus_token && !ppSaved) { toast('请先填 PushPlus 的 Token'); return; }
  }
  if (body.bark_enabled) {
    const bkSaved = document.getElementById('nt-bark-url').dataset.has === '1';
    if (!body.bark_url && !bkSaved) { toast('请先填 Bark 推送地址或 Device Key'); return; }
  }
  if (body.enabled && body.feishu_enabled) {
    const secSaved = document.getElementById('nt-secret').dataset.has === '1';
    const hasApp = body.app_id && (body.app_secret || secSaved);
    if (body.mode === 'dm' && (!hasApp || !body.receive_id)) { toast('飞书私聊需要 App ID / Secret + 接收人'); return; }
    if (body.mode === 'group' && !body.webhook) { toast('飞书群推送请先填群机器人 webhook'); return; }
  }
  if (body.enabled && !body.pushplus_enabled && !body.bark_enabled && !body.feishu_enabled) {
    toast('请至少开启微信 (PushPlus)、Bark 或飞书其中一种推送通道');
    return;
  }
  const m = document.getElementById('nt-msg');
  m.textContent = t('保存中…');
  try {
    const j = await (await fetch('/api/notify/save', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })).json();
    m.textContent = (j.ok ? '✅ ' + t('已保存') : '❌ ' + j.msg) + (j.warn ? ' · ' + j.warn : '');
    m.style.color = j.ok ? 'var(--success-text)' : 'var(--danger-text)';
    if (j.ok) { ntLoad(); loadFeishuReady(true); }
  } catch (e) { m.textContent = t('保存失败') + ': ' + e; m.style.color = 'var(--danger-text)'; }
}
async function ntTest(channel) {
  const m = document.getElementById('nt-msg');
  const label = channel === 'pushplus' ? '微信 (PushPlus)' : channel === 'bark' ? 'Bark (iOS)' : channel === 'feishu' ? '飞书' : '已启用通道';
  m.textContent = t('正在向') + ' ' + label + ' ' + t('发送测试消息…'); m.style.color = '';
  try {
    const opts = { method: 'POST' };
    if (channel) {
      opts.headers = { 'Content-Type': 'application/json' };
      opts.body = JSON.stringify({ channel });
    }
    const j = await (await fetch('/api/notify/test', opts)).json();
    m.textContent = (j.ok ? '✅ ' : '❌ ') + j.msg;
    m.style.color = j.ok ? 'var(--success-text)' : 'var(--danger-text)';
  } catch (e) { m.textContent = t('发送失败') + ': ' + e; m.style.color = 'var(--danger-text)'; }
}

function ntMediaUI() {
  const v = document.getElementById('nt-media').value === 'video';
  document.getElementById('nt-vwrap').style.display = v ? '' : 'none';
}

/* ---------- 账号: 改登录密码 ---------- */
async function pwLoad() {
  try {
    const j = await (await fetch('/api/auth/info', { cache: 'no-store' })).json();
    document.getElementById('pw-user').textContent = j.user || 'admin';
    const m = document.getElementById('pw-msg');
    if (!j.on) { m.textContent = t('当前未开启登录保护, 设置密码后即开启'); m.style.color = 'var(--muted2)'; }
  } catch (e) {}
}
async function pwSave() {
  const m = document.getElementById('pw-msg');
  const o = document.getElementById('pw-old').value;
  const n = document.getElementById('pw-new').value;
  const n2 = document.getElementById('pw-new2').value;
  if (n.length < 6) { m.textContent = t('新密码至少 6 位'); m.style.color = 'var(--danger-text)'; return; }
  if (n !== n2) { m.textContent = t('两次输入的新密码不一致'); m.style.color = 'var(--danger-text)'; return; }
  m.textContent = t('提交中…'); m.style.color = '';
  try {
    const j = await (await fetch('/api/auth/pass', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ old: o, 'new': n }) })).json();
    if (!j.ok) { m.textContent = '❌ ' + t(j.msg); m.style.color = 'var(--danger-text)'; return; }
    // 旧 cookie 已随 secret 更换失效, 用新密码立即重新登录, 保持本机不掉线
    try {
      await fetch('/login', { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
        body: 'u=' + encodeURIComponent(j.user || 'admin') + '&p=' + encodeURIComponent(n) });
    } catch (e) {}
    document.getElementById('pw-old').value = '';
    document.getElementById('pw-new').value = '';
    document.getElementById('pw-new2').value = '';
    m.textContent = '✅ ' + j.msg;
    m.style.color = 'var(--success-text)';
  } catch (e) { m.textContent = t('修改失败') + ': ' + e; m.style.color = 'var(--danger-text)'; }
}

/* ---------- 视频编解码设置 (性能模式 + 硬解/软解 + H.264/H.265) ---------- */
let vcState = null;
let vcBusy = false;
let vcHybridRestricted = false;
let vcFfPollTimer = null;
let vcFfUpgrading = false;
const VC_MODE_DESC = {
  performance: '极速出画，适合快速回看与频繁拖拽；持续播放温升较高（高温时自动切回低温硬解）。',
  balanced: '默认推荐：兼顾流畅出画与低发热，同时为系统保留充裕余量，高温时自动降载保护。',
  cool: '全硬件低功耗运行，整机温升最低、最安静；四路同时起播速度略慢，适合高温长播。',
  sw: '纯 CPU 软件转码，不依赖硬解驱动；发热较高且并发较慢，仅建议排查问题时使用。'
};
const VC_PROFILE_META = {
  performance: { badge: '性能最强', label: '性能最强' },
  balanced: { badge: '均衡推荐', label: '均衡模式' },
  cool: { badge: '温度最低', label: '温度最低' }
};
function vcRender(j) {
  vcState = j || null;
  const perfBtn = document.getElementById('vc-mode-perf');
  const balBtn = document.getElementById('vc-mode-bal');
  const coolBtn = document.getElementById('vc-mode-cool');
  const swBtn = document.getElementById('vc-mode-sw');
  const h264Btn = document.getElementById('vc-codec-h264');
  const h265Btn = document.getElementById('vc-codec-h265');
  const mBadge = document.getElementById('vc-mode-badge');
  const mDesc = document.getElementById('vc-mode-desc');
  const cBadge = document.getElementById('vc-codec-badge');
  const stEff = document.getElementById('vc-st-eff');
  const stHw = document.getElementById('vc-st-hw');
  const stFf = document.getElementById('vc-st-ffmpeg');
  const stBr = document.getElementById('vc-st-browser');
  if (!perfBtn || !balBtn || !coolBtn || !swBtn || !h264Btn || !h265Btn) return;

  const mode = (j && j.mode === 'sw') ? 'sw' : 'hw';
  const prof = (j && VC_PROFILE_META[j.profile]) ? j.profile : 'balanced';
  const hybridOk = (!j || j.hybrid_supported !== false);
  vcHybridRestricted = !hybridOk;
  const effProf = (j && VC_PROFILE_META[j.effective_profile]) ? j.effective_profile : (hybridOk ? prof : 'cool');
  const activeKey = (mode === 'sw') ? 'sw' : effProf;
  const codec = (j && j.codec === 'h264') ? 'h264' : 'h265';
  const eff = (j && j.effective_mode === 'hw') ? 'hw' : 'sw';
  const hwAvail = !!(j && j.hw_available);
  const ffVer = (j && j.ffmpeg_version) ? String(j.ffmpeg_version) : '';
  const ffRestrictTip = !hybridOk
    ? ('当前 FFmpeg' + (ffVer ? ' (' + ffVer + ')' : '') + ' 版本偏旧，不支持混合加速，升级至 5.0+ 后可解锁')
    : '';

  const modeBtns = [
    [perfBtn, 'performance', !hybridOk],
    [balBtn, 'balanced', !hybridOk],
    [coolBtn, 'cool', false],
    [swBtn, 'sw', false]
  ];
  modeBtns.forEach(([btn, key, locked]) => {
    const on = activeKey === key;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-pressed', String(on));
    btn.disabled = vcBusy || locked;
    btn.setAttribute('aria-disabled', String(vcBusy || locked));
    btn.title = locked ? ffRestrictTip : '';
  });

  h264Btn.classList.toggle('on', codec === 'h264');
  h265Btn.classList.toggle('on', codec === 'h265');
  h264Btn.setAttribute('aria-pressed', String(codec === 'h264'));
  h265Btn.setAttribute('aria-pressed', String(codec === 'h265'));

  if (mDesc) {
    const dTxt = (mode === 'hw' && !hybridOk)
      ? ('当前 FFmpeg' + (ffVer ? ' (' + ffVer + ')' : '') + ' 版本偏旧，不支持混合加速，已自动限制为「温度最低」纯硬解；升级 FFmpeg 至 5.0+ 后可解锁均衡/性能档。')
      : (VC_MODE_DESC[activeKey] || VC_MODE_DESC.balanced);
    mDesc.textContent = dTxt;
    mDesc.title = dTxt;
  }
  if (mBadge) {
    if (mode === 'sw') {
      mBadge.className = 'vc-badge';
      mBadge.textContent = '纯软解';
    } else if (!hwAvail) {
      mBadge.className = 'vc-badge warn';
      mBadge.textContent = '回退软解';
    } else if (!hybridOk) {
      mBadge.className = 'vc-badge warn';
      mBadge.textContent = '温度最低 · 受限';
    } else {
      mBadge.className = 'vc-badge ok';
      mBadge.textContent = VC_PROFILE_META[effProf].badge;
    }
  }
  if (cBadge) {
    cBadge.className = 'vc-badge' + (codec === 'h265' ? ' ok' : '');
    cBadge.textContent = codec === 'h265' ? 'H.265' : 'H.264';
  }
  if (stEff) {
    const effHead = (eff === 'hw')
      ? ('硬件加速 · ' + VC_PROFILE_META[effProf].label + (!hybridOk ? '（FFmpeg 偏旧受限）' : ''))
      : ((j && j.fallback_active) ? '硬件未就绪，已回退 CPU 软解' : 'CPU 软解');
    const effTxt = effHead + ' · ' + (codec === 'h265' ? 'H.265 (HEVC / hvc1)' : 'H.264 (AVC / avc1)');
    stEff.innerHTML = '当前生效：<b>' + esc(effTxt) + '</b>';
    stEff.title = '当前生效：' + effTxt;
  }
  if (stHw) {
    let hwTxt;
    if (hwAvail) {
      hwTxt = '已就绪（/dev/sprd_vsp + /dev/vpu_enc0 + 4 组 H.264/H.265 硬编解码器）';
    } else {
      hwTxt = '未就绪（' + ((j && j.hw_reason) || '硬件不可用，已自动回退软解') + '）';
    }
    stHw.textContent = 'VPU 硬件状态：' + hwTxt;
    stHw.title = stHw.textContent;
  }
  if (stFf) {
    let ffTxt;
    if (j && j.ffmpeg_present === false) {
      ffTxt = '未检测到（' + (j.ffmpeg_reason || '/usr/bin/ffmpeg 缺失') + '）';
    } else if (!hybridOk) {
      ffTxt = (ffVer || '旧版') + '（不支持混合加速，仅限「温度最低」/「纯软解」）';
    } else {
      ffTxt = (ffVer || '已就绪') + '（支持混合加速）';
    }
    stFf.textContent = 'FFmpeg 版本：' + ffTxt;
    stFf.title = (j && j.ffmpeg_version_line) ? (stFf.textContent + '\n' + j.ffmpeg_version_line) : stFf.textContent;
  }
  if (stBr) {
    const hevcMse = (typeof supportsHevcMse === 'function') && supportsHevcMse();
    const brTxt = hevcMse
      ? '支持（MSE 可直播 H.265 实时分片）'
      : '不支持 MSE HEVC（选 H.265 时预览自动兼容 H.264，导出仍输出 H.265）';
    stBr.textContent = '当前浏览器 H.265 预览：' + brTxt;
    stBr.title = stBr.textContent;
  }
  const ffUpgBtn = document.getElementById('vc-ff-upg');
  const ffUpBtn = document.getElementById('vc-ff-upload-btn');
  const needFfUpg = !!(j && (j.ffmpeg_present === false || j.hybrid_supported === false));
  if (ffUpgBtn) ffUpgBtn.hidden = !needFfUpg;
  if (ffUpBtn) ffUpBtn.hidden = !needFfUpg;
  const upg = j && j.ffmpeg_upgrade;
  if (upg && upg.state === 'running') {
    vcFfUpgrading = true;
    vcSetDisabled(true);
    const msg = document.getElementById('vc-msg');
    const txt = upg.msg || '正在升级系统 FFmpeg…';
    if (msg) { msg.textContent = txt; msg.style.color = ''; msg.title = txt; }
    vcPollFfmpegUpgrade();
  }
}
function vcSetDisabled(disabled) {
  vcBusy = !!disabled || vcFfUpgrading;
  ['vc-mode-perf', 'vc-mode-bal', 'vc-mode-cool', 'vc-mode-sw', 'vc-codec-h264', 'vc-codec-h265', 'vc-refresh', 'vc-ff-upg', 'vc-ff-upload-btn'].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    const locked = vcHybridRestricted && (id === 'vc-mode-perf' || id === 'vc-mode-bal');
    el.disabled = vcBusy || locked;
    if (id.startsWith('vc-mode-')) el.setAttribute('aria-disabled', String(vcBusy || locked));
  });
}
function vcStopFfmpegPoll() {
  if (vcFfPollTimer) { clearTimeout(vcFfPollTimer); vcFfPollTimer = null; }
}
async function vcPollFfmpegUpgrade() {
  vcStopFfmpegPoll();
  const msg = document.getElementById('vc-msg');
  try {
    const j = await (await fetch('/api/video-codec/ffmpeg-upgrade', { cache: 'no-store' })).json();
    if (!j || j.state === 'idle') {
      vcFfUpgrading = false;
      vcSetDisabled(false);
      return;
    }
    if (j.state === 'running') {
      vcFfUpgrading = true;
      vcSetDisabled(true);
      const txt = j.msg || '正在升级系统 FFmpeg…';
      if (msg) { msg.textContent = txt; msg.style.color = ''; msg.title = txt; }
      vcFfPollTimer = setTimeout(vcPollFfmpegUpgrade, 1200);
      return;
    }
    vcFfUpgrading = false;
    vcSetDisabled(false);
    if (j.state === 'done') {
      if (j.codec_status) vcRender(j.codec_status);
      else await vcLoad(false);
      const okTxt = '✅ ' + (j.msg || '系统 FFmpeg 升级完成');
      if (msg) { msg.textContent = okTxt; msg.style.color = 'var(--success-text)'; msg.title = okTxt; }
      toast(okTxt);
      return;
    }
    const errTxt = '❌ ' + (j.msg || '系统 FFmpeg 升级失败');
    if (msg) { msg.textContent = errTxt; msg.style.color = 'var(--danger-text)'; msg.title = errTxt; }
    toast(errTxt);
  } catch (e) {
    if (vcFfUpgrading) {
      vcFfPollTimer = setTimeout(vcPollFfmpegUpgrade, 2000);
    }
  }
}
async function vcUpgradeFfmpeg() {
  if (vcBusy || vcFfUpgrading) return;
  const ok = await uiConfirm({
    title: '升级系统 FFmpeg',
    message: '将自动通过国内加速镜像下载并校验安装静态 FFmpeg 7.0.2（约 18 MB），校验通过后原子替换 /usr/bin/ffmpeg 与 /usr/bin/ffprobe，并自动解锁「均衡」与「性能最强」模式。确认开始？',
    okText: '开始升级'
  });
  if (!ok) return;
  const msg = document.getElementById('vc-msg');
  vcFfUpgrading = true;
  vcSetDisabled(true);
  if (msg) { msg.textContent = '正在连接镜像源下载 FFmpeg 7.0.2…'; msg.style.color = ''; msg.title = msg.textContent; }
  try {
    const r = await fetch('/api/video-codec/ffmpeg-upgrade', { method: 'POST' });
    const j = await r.json();
    if (!j || (!j.ok && j.state !== 'running')) {
      const em = (j && j.msg) || '启动 FFmpeg 升级失败';
      vcFfUpgrading = false;
      vcSetDisabled(false);
      if (msg) { msg.textContent = '❌ ' + em; msg.style.color = 'var(--danger-text)'; msg.title = msg.textContent; }
      toast('❌ ' + em);
      return;
    }
    if (msg && j.msg) { msg.textContent = j.msg; msg.style.color = ''; msg.title = j.msg; }
    vcPollFfmpegUpgrade();
  } catch (e) {
    vcFfUpgrading = false;
    vcSetDisabled(false);
    const em = '启动 FFmpeg 升级失败: ' + e;
    if (msg) { msg.textContent = '❌ ' + em; msg.style.color = 'var(--danger-text)'; msg.title = msg.textContent; }
    toast('❌ ' + em);
  }
}
function vcPickFfmpegArchive() {
  if (vcBusy || vcFfUpgrading) return;
  const inp = document.getElementById('vc-ff-file');
  if (inp) { inp.value = ''; inp.click(); }
}
async function vcUploadFfmpegArchive(inp) {
  const file = inp && inp.files && inp.files[0];
  if (inp) inp.value = '';
  if (!file || vcBusy || vcFfUpgrading) return;
  const msg = document.getElementById('vc-msg');
  const low = String(file.name || '').toLowerCase();
  if (!low.endsWith('.tar.xz') && !low.endsWith('.txz') && !low.endsWith('.tar.gz') && !low.endsWith('.tgz')) {
    const em = '请选择 .tar.xz / .txz / .tar.gz / .tgz 格式的 FFmpeg 离线包';
    if (msg) { msg.textContent = '⚠️ ' + em; msg.style.color = 'var(--warn-text, var(--muted))'; msg.title = em; }
    toast('⚠️ ' + em);
    return;
  }
  if (file.size > 64 * 1024 * 1024) {
    const em = '离线包超过 64 MB 上限，请确认是否选错文件';
    if (msg) { msg.textContent = '⚠️ ' + em; msg.style.color = 'var(--warn-text, var(--muted))'; msg.title = em; }
    toast('⚠️ ' + em);
    return;
  }
  const szMb = (file.size / (1024 * 1024)).toFixed(2);
  const ok = await uiConfirm({
    title: '上传 FFmpeg 离线包',
    message: '使用本地离线包「' + file.name + '」(' + szMb + ' MB) 升级系统 FFmpeg？\n设备会校验架构、编码器与混合加速支持，全部通过后原子替换 /usr/bin/ffmpeg 与 /usr/bin/ffprobe。',
    okText: '上传并安装'
  });
  if (!ok) return;
  vcFfUpgrading = true;
  vcSetDisabled(true);
  if (msg) { msg.textContent = '正在上传 FFmpeg 离线包… 0%'; msg.style.color = ''; msg.title = msg.textContent; }
  try {
    const j = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/video-codec/ffmpeg-upload', true);
      xhr.upload.onprogress = ev => {
        if (ev && ev.lengthComputable && ev.total > 0 && msg) {
          const pct = Math.min(100, Math.round(ev.loaded * 100 / ev.total));
          msg.textContent = pct >= 100 ? '上传完成，正在解压并校验 FFmpeg…' : ('正在上传 FFmpeg 离线包… ' + pct + '%');
          msg.title = msg.textContent;
        }
      };
      xhr.onload = () => {
        try { resolve(JSON.parse(xhr.responseText || '{}')); }
        catch (e) { reject(new Error('HTTP ' + xhr.status)); }
      };
      xhr.onerror = () => reject(new Error('网络中断'));
      xhr.ontimeout = () => reject(new Error('上传超时'));
      xhr.timeout = 300000;
      const fd = new FormData();
      fd.append('file', file, file.name);
      xhr.send(fd);
    });
    if (!j || (!j.ok && j.state !== 'running')) {
      const em = (j && j.msg) || '离线安装 FFmpeg 失败';
      vcFfUpgrading = false;
      vcSetDisabled(false);
      if (msg) { msg.textContent = '❌ ' + em; msg.style.color = 'var(--danger-text)'; msg.title = msg.textContent; }
      toast('❌ ' + em);
      return;
    }
    if (msg && j.msg) { msg.textContent = j.msg; msg.style.color = ''; msg.title = j.msg; }
    vcPollFfmpegUpgrade();
  } catch (e) {
    vcFfUpgrading = false;
    vcSetDisabled(false);
    const em = '离线安装 FFmpeg 失败: ' + (e && e.message ? e.message : e);
    if (msg) { msg.textContent = '❌ ' + em; msg.style.color = 'var(--danger-text)'; msg.title = msg.textContent; }
    toast('❌ ' + em);
  }
}
async function vcLoad(forceLoad) {
  const msg = document.getElementById('vc-msg');
  if (forceLoad) {
    vcSetDisabled(true);
    if (msg) { msg.textContent = '正在检测 VPU 硬件驱动与 FFmpeg 版本…'; msg.style.color = ''; msg.title = msg.textContent; }
  }
  try {
    const url = '/api/video-codec' + (forceLoad ? '?load=1' : '');
    const j = await (await fetch(url, { cache: 'no-store' })).json();
    vcRender(j);
    if (forceLoad && msg) {
      const ffVer = j && j.ffmpeg_version ? (' (' + j.ffmpeg_version + ')') : '';
      const hybridOk = (!j || j.hybrid_supported !== false);
      if (j.hw_available && hybridOk) {
        msg.textContent = '✅ VPU 硬件加速与 FFmpeg' + ffVer + ' 均已就绪';
        msg.style.color = 'var(--success-text)';
      } else if (j.hw_available && !hybridOk) {
        msg.textContent = '⚠️ VPU 硬解已就绪，但 FFmpeg' + ffVer + ' 版本偏旧，当前仅可使用「温度最低」纯硬解';
        msg.style.color = 'var(--warn-text, var(--muted))';
      } else {
        msg.textContent = '⚠️ ' + (j.hw_reason || '未检测到 VPU 硬件') + (!hybridOk ? '；且 FFmpeg' + ffVer + ' 偏旧不支持混合加速' : '');
        msg.style.color = 'var(--warn-text, var(--muted))';
      }
      msg.title = msg.textContent;
    }
  } catch (e) {
    if (msg) { msg.textContent = '读取编解码状态失败: ' + e; msg.style.color = 'var(--danger-text)'; msg.title = msg.textContent; }
  } finally {
    if (forceLoad) vcSetDisabled(false);
  }
}
async function vcSave(patch) {
  if (vcBusy) return;
  if (vcHybridRestricted && patch && (patch.profile === 'performance' || patch.profile === 'balanced')) return;
  const msg = document.getElementById('vc-msg');
  vcSetDisabled(true);
  if (msg) { msg.textContent = '正在保存设置…'; msg.style.color = ''; msg.title = msg.textContent; }
  try {
    const r = await fetch('/api/video-codec', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch || {})
    });
    const j = await r.json();
    if (j && j.mode) vcRender(j);
    if (!j || !j.ok) {
      const em = (j && j.msg) || '保存失败';
      if (msg) { msg.textContent = '❌ ' + em; msg.style.color = 'var(--danger-text)'; msg.title = msg.textContent; }
      toast('❌ ' + em);
    } else {
      if (typeof _partsSpecCache !== 'undefined') _partsSpecCache = null;
      if (typeof _partsSpecInflight !== 'undefined') _partsSpecInflight = null;
      const okTxt = '✅ ' + (j.msg || '设置已生效');
      if (msg) { msg.textContent = okTxt; msg.style.color = j.fallback_active ? 'var(--warn-text, var(--muted))' : 'var(--success-text)'; msg.title = okTxt; }
      toast(okTxt);
    }
  } catch (e) {
    if (msg) { msg.textContent = '❌ 保存失败: ' + e; msg.style.color = 'var(--danger-text)'; msg.title = msg.textContent; }
    toast('❌ 保存失败: ' + e);
  } finally {
    vcSetDisabled(false);
  }
}

/* ---------- USB ADB 调试开关 (MU300 / F50) ---------- */
let adbState = null;
function adbRender(j) {
  adbState = j || null;
  const cb = document.getElementById('adb-toggle');
  const badge = document.getElementById('adb-badge');
  const rt = document.getElementById('adb-runtime');
  const warn = document.getElementById('adb-warn');
  if (!cb || !badge || !rt || !warn) return;
  if (!j || !j.supported) {
    cb.checked = false;
    cb.disabled = true;
    badge.textContent = '不支持';
    rt.textContent = '当前设备未检测到 MU300 USB ADB 管理脚本（/opt/mu300/bin/mu300-usb）。';
    warn.style.display = 'none';
    return;
  }
  cb.checked = !!j.enabled;
  cb.disabled = !!j.usb_busy;
  badge.textContent = j.enabled ? '已开启' : '已关闭';
  const usbTxt = j.active ? 'USB 已加载 ADB 接口' : 'USB 未加载 ADB 接口';
  const udcTxt = j.udc_state ? (' · 控制器状态：' + j.udc_state) : '';
  rt.textContent = '持久化配置：' + (j.enabled ? '开机开启' : '开机关闭') + ' · ' + usbTxt + udcTxt;
  if (j.usb_busy) {
    warn.textContent = '当前正在使用 U 盘管理或调整容量，请先恢复车机导出后再切换 ADB。';
    warn.style.display = '';
  } else if (j.enabled && j.auth === 'open') {
    warn.textContent = '安全提示：当前 ADB 为免密开放模式（auth=open），任意接入 USB 的电脑均可免密获得 root 权限；日常车机使用建议关闭。';
    warn.style.display = '';
  } else {
    warn.style.display = 'none';
  }
}
async function adbLoad() {
  const msg = document.getElementById('adb-msg');
  if (msg) { msg.textContent = ''; msg.style.color = ''; }
  try {
    const j = await (await fetch('/api/system/adb', { cache: 'no-store' })).json();
    adbRender(j);
  } catch (e) {
    if (msg) { msg.textContent = '读取 ADB 状态失败: ' + e; msg.style.color = 'var(--danger-text)'; }
  }
}
async function adbToggle(on) {
  const cb = document.getElementById('adb-toggle');
  const msg = document.getElementById('adb-msg');
  const btn = document.getElementById('adb-refresh');
  const ok = await uiConfirm({
    title: on ? '开启 USB ADB 调试' : '关闭 USB ADB 调试',
    message: on
      ? '开启后将在 USB 中重新加载 ADB 调试接口，期间车机 USB 会短暂断开重连约 1–2 秒。确认开启吗？'
      : '关闭后将立即从 USB 移除 ADB 接口并持久化关闭（下次开机车机 U 盘约提速 2.5–3 秒、减少 1 次 USB 拔插），期间车机 USB 会短暂断开重连约 1–2 秒。确认关闭吗？',
    okText: on ? '确认开启' : '确认关闭'
  });
  if (!ok) { if (cb) cb.checked = !on; return; }
  if (cb) cb.disabled = true;
  if (btn) btn.disabled = true;
  if (msg) { msg.textContent = '正在切换 USB ADB，车机 USB 将短暂重连…'; msg.style.color = ''; }
  try {
    const r = await fetch('/api/system/adb', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: !!on })
    });
    const j = await r.json();
    if (j && typeof j.supported === 'boolean') adbRender(j);
    if (!j || !j.ok) {
      if (cb) cb.checked = !on;
      const em = (j && j.msg) || '切换失败';
      if (msg) { msg.textContent = '❌ ' + em; msg.style.color = 'var(--danger-text)'; }
      toast('❌ ' + em);
    } else {
      if (msg) { msg.textContent = '✅ ' + (j.msg || (on ? '已开启 USB ADB' : '已关闭 USB ADB')); msg.style.color = 'var(--success-text)'; }
      toast('✅ ' + (on ? 'USB ADB 已开启' : 'USB ADB 已关闭'));
    }
  } catch (e) {
    if (cb) cb.checked = !on;
    if (msg) { msg.textContent = '❌ 切换失败: ' + e; msg.style.color = 'var(--danger-text)'; }
    toast('❌ 切换失败: ' + e);
  } finally {
    if (btn) btn.disabled = false;
    if (cb && adbState && adbState.supported && !adbState.usb_busy) cb.disabled = false;
  }
}

/* === 75-diag-recorder.js === */
/* ---------- 详细日志录制与浏览器诊断黑匣子 ---------- */
(function () {
  const MAX_CLIENT_EVENTS = 250;
  const SS_KEY = 'tsf_diag_client_events_v1';
  let clientEvents = [];
  let droppedEvents = 0;
  let diagState = { recording: false, level: 'INFO', started_ts: 0, elapsed_sec: 0, max_sec: 1800, note: '', bundle: null };
  let diagAnchorMono = 0;
  let diagAnchorElapsed = 0;
  let diagTickTimer = null;
  let diagNoteTimer = null;
  let diagBusy = false;

  function _nowIso() {
    const d = new Date();
    const p = n => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' +
      p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()) + '.' +
      String(d.getMilliseconds()).padStart(3, '0');
  }

  function _scrubUrl(raw) {
    try {
      const u = new URL(String(raw || ''), location.origin);
      const q = new URLSearchParams(u.search);
      for (const k of Array.from(q.keys())) {
        if (/token|key|secret|pass|auth|cookie|sig/i.test(k)) q.set(k, '***');
      }
      const qs = q.toString();
      return u.pathname + (qs ? '?' + qs : '');
    } catch (e) {
      return String(raw || '').split('#')[0].slice(0, 160);
    }
  }

  function _saveSessionEvents() {
    if (!diagState.recording) return;
    try {
      sessionStorage.setItem(SS_KEY, JSON.stringify({ events: clientEvents.slice(-MAX_CLIENT_EVENTS), dropped: droppedEvents }));
    } catch (e) {}
  }

  function _restoreSessionEvents() {
    try {
      const raw = sessionStorage.getItem(SS_KEY);
      if (!raw) return;
      const obj = JSON.parse(raw);
      if (obj && Array.isArray(obj.events)) {
        clientEvents = obj.events.slice(-MAX_CLIENT_EVENTS);
        droppedEvents = Number(obj.dropped || 0);
      }
    } catch (e) {}
  }

  function _clearSessionEvents() {
    try { sessionStorage.removeItem(SS_KEY); } catch (e) {}
  }

  function diagPushClient(lvl, tag, detail) {
    const entry = {
      t: _nowIso(),
      lvl: String(lvl || 'INFO').toUpperCase(),
      tag: String(tag || 'ui').slice(0, 48),
      msg: String(detail || '').slice(0, 300)
    };
    clientEvents.push(entry);
    if (clientEvents.length > MAX_CLIENT_EVENTS) {
      clientEvents.shift();
      droppedEvents++;
    }
    if (diagState.recording) _saveSessionEvents();
  }
  window.diagMark = function (tag, detail, lvl) {
    const lv = lvl ? String(lvl).toUpperCase() : 'DEBUG';
    if (lv === 'ERROR' || lv === 'WARN' || diagState.recording) {
      diagPushClient(lv, tag, detail);
    }
  };

  _restoreSessionEvents();

  // Always capture fatal JS errors & unhandled promise rejections (zero network cost)
  window.addEventListener('error', ev => {
    const tgt = ev && ev.target;
    if (tgt && tgt.tagName === 'VIDEO') {
      const err = tgt.error;
      diagPushClient('ERROR', 'video_error', 'code=' + (err ? err.code : '?') + ' msg=' + (err ? (err.message || '') : '') + ' src=' + _scrubUrl(tgt.currentSrc || tgt.src || ''));
      return;
    }
    if (ev && ev.message) {
      diagPushClient('ERROR', 'js_error', String(ev.message) + ' @ ' + _scrubUrl(ev.filename || '') + ':' + (ev.lineno || 0));
    }
  }, true);

  window.addEventListener('unhandledrejection', ev => {
    const r = ev && ev.reason;
    const msg = r && r.message ? r.message : String(r || 'rejected');
    diagPushClient('ERROR', 'promise_reject', msg);
  });

  // Capture video stalls/waiting only when recording DEBUG
  document.addEventListener('stalled', ev => {
    if (diagState.recording && ev && ev.target && ev.target.tagName === 'VIDEO') {
      const v = ev.target;
      diagPushClient('WARN', 'video_stalled', 't=' + (v.currentTime || 0).toFixed(2) + ' rs=' + v.readyState + ' ns=' + v.networkState);
    }
  }, true);

  // Lightweight fetch observer: INFO mode only records errors/slow(>=2.5s); DEBUG records API/HLS timings
  if (typeof window.fetch === 'function' && !window.fetch.__tsfDiagWrapped) {
    const origFetch = window.fetch.bind(window);
    const wrappedFetch = function (input, init) {
      const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : '');
      const cleanPath = _scrubUrl(urlStr);
      if (cleanPath.startsWith('/api/diag/')) return origFetch(input, init);
      const t0 = performance.now();
      return origFetch(input, init).then(resp => {
        const ms = Math.round(performance.now() - t0);
        const st = resp ? resp.status : 0;
        if (st >= 500 || (st >= 400 && st !== 401)) {
          diagPushClient('WARN', 'fetch_http', st + ' ' + ms + 'ms ' + cleanPath);
        } else if (ms >= 2500) {
          diagPushClient('WARN', 'fetch_slow', st + ' ' + ms + 'ms ' + cleanPath);
        } else if (diagState.recording && cleanPath !== '/api/system-status' && (cleanPath.startsWith('/api/') || cleanPath.includes('index.m3u8') || cleanPath.includes('init.mp4'))) {
          diagPushClient('DEBUG', 'fetch', st + ' ' + ms + 'ms ' + cleanPath);
        }
        return resp;
      }, err => {
        const ms = Math.round(performance.now() - t0);
        if (!err || err.name !== 'AbortError') {
          diagPushClient('ERROR', 'fetch_fail', ms + 'ms ' + cleanPath + ' ' + (err && err.message ? err.message : String(err || '')));
        }
        throw err;
      });
    };
    wrappedFetch.__tsfDiagWrapped = true;
    window.fetch = wrappedFetch;
  }

  function _samplePlayerVideos() {
    try {
      const pl = document.getElementById('player');
      if (!pl || !pl.classList.contains('open')) return null;
      const grid = document.getElementById('vgrid');
      const vids = grid ? [...grid.querySelectorAll('video')].filter(v => !v._parked) : [];
      const fmtBuf = v => {
        try {
          const out = [];
          for (let i = 0; i < (v.buffered ? v.buffered.length : 0); i++) {
            out.push(v.buffered.start(i).toFixed(1) + '-' + v.buffered.end(i).toFixed(1));
          }
          return out.join(',') || '-';
        } catch (e) { return '?'; }
      };
      const items = vids.map(v => {
        const q = typeof v.getVideoPlaybackQuality === 'function' ? v.getVideoPlaybackQuality() : null;
        return {
          cam: v.dataset.cam || '',
          q: v.dataset.quality || '',
          rs: v.readyState,
          ns: v.networkState,
          t: Number((v.currentTime || 0).toFixed(2)),
          dur: Number.isFinite(v.duration) ? Number(v.duration.toFixed(1)) : -1,
          p: v.paused ? 1 : 0,
          sk: v.seeking ? 1 : 0,
          vw: v.videoWidth || 0,
          vh: v.videoHeight || 0,
          vf: q ? (q.totalVideoFrames + '/' + q.droppedVideoFrames) : '-',
          buf: fmtBuf(v),
          sb: v.dataset.startBuffer ? 1 : 0,
          pos: v.dataset.positioning ? 1 : 0,
          fr: v.dataset.frameReady ? 1 : 0,
          mse: v.dataset.mse ? 1 : 0,
          err: v.error ? v.error.code : 0
        };
      });
      return {
        q: typeof curQ !== 'undefined' ? curQ : '',
        camSel: typeof camSel !== 'undefined' ? camSel : '',
        wp: typeof wantedPlay !== 'undefined' ? (wantedPlay ? 1 : 0) : -1,
        ov: typeof overviewPosition !== 'undefined' && overviewPosition !== null ? Number(overviewPosition.toFixed(2)) : null,
        curtain: !!(grid && grid.classList.contains('curtain')),
        vids: items
      };
    } catch (e) { return null; }
  }

  function _collectClientPayload() {
    const nav = navigator || {};
    const conn = nav.connection || nav.mozConnection || nav.webkitConnection;
    const htmlEl = document.documentElement;
    return {
      env: {
        ua: nav.userAgent || '',
        platform: nav.platform || '',
        lang: (typeof LANG !== 'undefined' ? LANG : (nav.language || '')),
        viewport: window.innerWidth + 'x' + window.innerHeight,
        screen: (window.screen ? (screen.width + 'x' + screen.height) : ''),
        dpr: window.devicePixelRatio || 1,
        online: nav.onLine,
        connection: conn ? { type: conn.effectiveType || conn.type || '', downlink: conn.downlink, rtt: conn.rtt } : null,
        tz: (typeof Intl !== 'undefined' && Intl.DateTimeFormat) ? (Intl.DateTimeFormat().resolvedOptions().timeZone || '') : '',
        client_ts: Math.floor(Date.now() / 1000),
        theme: htmlEl ? (htmlEl.getAttribute('data-theme') || '') : '',
        ui_style: htmlEl ? (htmlEl.getAttribute('data-style') || '') : '',
        quality: (typeof curQ !== 'undefined' ? curQ : ''),
        view_mode: (typeof viewMode !== 'undefined' ? viewMode : ''),
        page_url_path: location.pathname || '/'
      },
      player_snapshot: _samplePlayerVideos(),
      events: clientEvents.slice(-MAX_CLIENT_EVENTS),
      dropped_events: droppedEvents
    };
  }

  function _fmtMMSS(sec) {
    const s = Math.max(0, Math.floor(Number(sec || 0)));
    const m = Math.floor(s / 60);
    const r = s % 60;
    return String(m).padStart(2, '0') + ':' + String(r).padStart(2, '0');
  }

  function _fmtBytes(b) {
    const n = Number(b || 0);
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(2) + ' MB';
  }

  function _currentElapsed() {
    if (!diagState.recording) return 0;
    const dt = (performance.now() - diagAnchorMono) / 1000;
    return Math.min(diagState.max_sec || 1800, Math.max(0, diagAnchorElapsed + dt));
  }

  function _triggerAutoDownload(url, filename) {
    if (!url) return;
    try {
      const a = document.createElement('a');
      a.href = url;
      if (filename) a.download = filename;
      a.rel = 'noopener';
      a.style.display = 'none';
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { try { a.remove(); } catch (e) {} }, 1000);
    } catch (e) {}
  }

  function _renderDiagUI() {
    const toggle = document.getElementById('diag-toggle');
    const badge = document.getElementById('diag-badge');
    const liveBar = document.getElementById('diag-live-bar');
    const liveTxt = document.getElementById('diag-live-txt');
    const noteEl = document.getElementById('diag-note');
    const dlBar = document.getElementById('diag-dl-bar');
    const dlTitle = document.getElementById('diag-dl-title');
    const dlMeta = document.getElementById('diag-dl-meta');
    const dlLink = document.getElementById('diag-dl-link');
    const nowBtn = document.getElementById('diag-now-btn');

    const rec = !!diagState.recording;
    const maxSec = Number(diagState.max_sec || 1800);
    const elapsed = _currentElapsed();
    const b = diagState.bundle;

    if (toggle) {
      toggle.checked = rec;
      toggle.disabled = diagBusy;
    }
    if (nowBtn) nowBtn.disabled = diagBusy;

    if (badge) {
      badge.className = 'policy-lock-tag diag-badge' + (rec ? ' rec' : '');
      badge.textContent = rec ? t('录制中 · DEBUG') : t('待机 · INFO');
    }

    if (liveBar && liveTxt) {
      const isTimeoutBundle = !rec && b && b.auto_stopped;
      liveBar.className = 'diag-live-bar' + (rec ? ' rec' : (isTimeoutBundle ? ' timeout' : ''));
      if (rec) {
        const s = t('正在录制 · 已录 ') + _fmtMMSS(elapsed) + ' / ' + t('最长 ') + _fmtMMSS(maxSec);
        liveTxt.textContent = s;
        liveTxt.title = s;
      } else if (isTimeoutBundle) {
        const s = t('上次录制已满 30:00 自动切回 INFO，下方可直接下载诊断包');
        liveTxt.textContent = s;
        liveTxt.title = s;
      } else {
        const s = t('当前为标准模式（INFO），平时零额外写卡；开启后零重启热切为详细录制');
        liveTxt.textContent = s;
        liveTxt.title = s;
      }
    }

    if (noteEl && rec && diagState.note && document.activeElement !== noteEl && !noteEl.value) {
      noteEl.value = diagState.note;
    }

    if (dlBar && dlTitle && dlMeta && dlLink) {
      if (b && b.download_url) {
        dlBar.className = 'diag-dl-bar ready';
        dlTitle.textContent = b.auto_stopped
          ? t('上次录制已满 30:00 自动打包完成，可随时下载')
          : t('诊断包已生成（如未自动弹出下载，请点击右侧按钮）');
        const metaParts = [b.filename || 'sentrypod-diag.tar.gz', _fmtBytes(b.size)];
        if (b.duration_sec > 0) metaParts.push(t('录制 ') + _fmtMMSS(b.duration_sec));
        if (b.created_at) metaParts.push(b.created_at);
        dlMeta.textContent = metaParts.join(' · ');
        dlMeta.title = dlMeta.textContent;
        dlLink.href = b.download_url;
        dlLink.setAttribute('download', b.filename || 'sentrypod-diag.tar.gz');
        dlLink.textContent = t('若未自动弹出下载，请点此手动下载诊断包');
        dlLink.hidden = false;
      } else {
        dlBar.className = 'diag-dl-bar';
        dlTitle.textContent = t('暂无待下载的诊断包');
        dlMeta.textContent = t('关闭录制开关或点击右上角按钮后，此处会常驻原生手动下载链接（兼容 iOS Safari / 车载浏览器）');
        dlMeta.title = dlMeta.textContent;
        dlLink.href = '#';
        dlLink.hidden = true;
      }
    }
  }

  function _syncTimer() {
    if (diagTickTimer) {
      clearInterval(diagTickTimer);
      diagTickTimer = null;
    }
    if (diagState.recording) {
      let tickN = 0;
      diagTickTimer = setInterval(() => {
        if (!diagState.recording) {
          clearInterval(diagTickTimer);
          diagTickTimer = null;
          return;
        }
        tickN += 1;
        if (tickN % 2 === 1) {
          const snap = _samplePlayerVideos();
          if (snap && snap.vids.length) {
            const summary = snap.vids.map(v =>
              v.cam[0] + ':rs=' + v.rs + ',ns=' + v.ns + ',t=' + v.t + ',p=' + v.p + ',sk=' + v.sk +
              ',sb=' + v.sb + ',fr=' + v.fr + ',wh=' + v.vw + 'x' + v.vh + ',vf=' + v.vf + ',b=' + v.buf + (v.err ? ',e=' + v.err : '')
            ).join(' | ');
            diagPushClient('DEBUG', 'vstate', 'q=' + snap.q + ' cam=' + snap.camSel + ' wp=' + snap.wp + ' ov=' + snap.ov + ' curt=' + (snap.curtain ? 1 : 0) + ' ' + summary);
          }
        }
        const el = _currentElapsed();
        _renderDiagUI();
        // Auto-refresh once backend 30-min timeout expires
        if (el >= Number(diagState.max_sec || 1800)) {
          diagLoad();
        }
      }, 1000);
    }
  }

  function _applyServerState(j) {
    if (!j || typeof j !== 'object') return;
    diagState = {
      recording: !!j.recording,
      level: j.level || (j.recording ? 'DEBUG' : 'INFO'),
      started_ts: Number(j.started_ts || 0),
      elapsed_sec: Number(j.elapsed_sec || 0),
      max_sec: Number(j.max_sec || 1800),
      note: j.note || '',
      bundle: j.bundle || null
    };
    diagAnchorMono = performance.now();
    diagAnchorElapsed = diagState.elapsed_sec;
    _renderDiagUI();
    _syncTimer();
  }

  window.diagLoad = async function () {
    try {
      const r = await fetch('/api/diag/status', { cache: 'no-store' });
      if (!r.ok) return;
      const j = await r.json();
      _applyServerState(j);
    } catch (e) {}
  };

  window.diagBootSync = function () {
    window.diagLoad();
  };

  window.diagToggle = async function (checked) {
    if (diagBusy) return;
    const noteEl = document.getElementById('diag-note');
    const noteVal = noteEl ? noteEl.value.trim() : '';
    diagBusy = true;
    _renderDiagUI();
    try {
      if (checked) {
        clientEvents = [];
        droppedEvents = 0;
        _clearSessionEvents();
        const r = await fetch('/api/diag/start', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ note: noteVal })
        });
        const j = await r.json();
        _applyServerState(j);
        diagPushClient('INFO', 'diag_start', 'note=' + (noteVal || '-'));
        toast(t('已开启详细日志录制（DEBUG），请去复现问题后关闭开关'));
      } else {
        diagPushClient('INFO', 'diag_stop', 'user_stop');
        const payload = { note: noteVal, client_log: _collectClientPayload() };
        const r = await fetch('/api/diag/stop', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        const j = await r.json();
        _clearSessionEvents();
        _applyServerState(j);
        if (j && j.bundle && j.bundle.download_url) {
          _triggerAutoDownload(j.bundle.download_url, j.bundle.filename);
          toast(t('已切回 INFO 并生成诊断包，如未自动下载请点绿色按钮'));
        }
      }
    } catch (e) {
      toast('❌ ' + t('操作失败，请重试'));
      await window.diagLoad();
    } finally {
      diagBusy = false;
      _renderDiagUI();
    }
  };

  window.diagSnapshotNow = async function () {
    if (diagBusy) return;
    const noteEl = document.getElementById('diag-note');
    const noteVal = noteEl ? noteEl.value.trim() : '';
    diagBusy = true;
    _renderDiagUI();
    try {
      const r = await fetch('/api/diag/snapshot', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note: noteVal, client_log: _collectClientPayload() })
      });
      const j = await r.json();
      _applyServerState(j);
      if (j && j.bundle && j.bundle.download_url) {
        _triggerAutoDownload(j.bundle.download_url, j.bundle.filename);
        toast(t('诊断包已生成，如未自动下载请点绿色按钮'));
      }
    } catch (e) {
      toast('❌ ' + t('生成诊断包失败，请重试'));
    } finally {
      diagBusy = false;
      _renderDiagUI();
    }
  };

  window.diagNoteInput = function (val) {
    if (!diagState.recording) return;
    if (diagNoteTimer) clearTimeout(diagNoteTimer);
    diagNoteTimer = setTimeout(() => {
      fetch('/api/diag/note', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note: String(val || '').trim() })
      }).catch(() => {});
    }, 500);
  };
})();

/* === 80-ota-wraps-boot.js === */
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
