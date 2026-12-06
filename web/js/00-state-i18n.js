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

