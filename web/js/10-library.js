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
  lv.className = 'tab' + (liveOpen ? ' active' : '');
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
function formatAgoText(sec) {
  if (typeof sec !== 'number' || !Number.isFinite(sec) || sec < 0) return '';
  if (sec >= 3600) return Math.floor(sec / 3600) + ' ' + t('小时前');
  if (sec >= 60) return Math.floor(sec / 60) + ' ' + t('分钟前');
  return sec + ' ' + t('秒前');
}
function closeHealthPop() {
  const pop = document.getElementById('health-pop');
  const btn = document.getElementById('sys-health-led');
  if (pop) pop.hidden = true;
  if (btn) btn.setAttribute('aria-expanded', 'false');
}
if (typeof document !== 'undefined' && document.addEventListener) {
  const _ledBtn = document.getElementById('sys-health-led');
  const _hPop = document.getElementById('health-pop');
  if (_ledBtn && _hPop) {
    _ledBtn.addEventListener('click', ev => {
      ev.stopPropagation();
      const willOpen = _hPop.hidden;
      _hPop.hidden = !willOpen;
      _ledBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    });
    _hPop.addEventListener('click', ev => ev.stopPropagation());
    document.addEventListener('click', closeHealthPop);
    document.addEventListener('keydown', ev => { if (ev.key === 'Escape') closeHealthPop(); });
  }
  const _hdr = document.querySelector('.app-header');
  if (_hdr && typeof ResizeObserver !== 'undefined') {
    const syncHdrH = () => {
      if (document.fullscreenElement || document.webkitFullscreenElement || document.querySelector('.player.expanded')) return;
      const h = Math.round(_hdr.getBoundingClientRect().height);
      if (h >= 40) document.documentElement.style.setProperty('--app-header', h + 'px');
    };
    new ResizeObserver(syncHdrH).observe(_hdr);
  }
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
  const cardReady = live.storage_ready !== false;
  const running = !!live.running;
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
  const usbAgo = typeof live.usb_ago === 'number' ? live.usb_ago : (typeof live.ago === 'number' ? live.ago : null);
  const arcAgo = typeof live.arc_ago === 'number' ? live.arc_ago : null;
  const usbWriting = typeof live.usb_writing === 'boolean'
    ? live.usb_writing
    : (cardReady && running && usbAgo !== null && usbAgo <= 120);
  const arcWriting = typeof live.arc_writing === 'boolean'
    ? live.arc_writing
    : (cardReady && lastLivePending > 0);
  lastLiveRecording = usbWriting || arcWriting;

  const health = !running ? 'err' : (!cardReady ? 'warn' : 'ok');
  const ledBtn = document.getElementById('sys-health-led');
  const usbAgoTxt = formatAgoText(usbAgo);
  const arcAgoTxt = formatAgoText(arcAgo);
  if (ledBtn) {
    ledBtn.dataset.health = health;
    const tip = health === 'err'
      ? '系统异常：后台监听服务已停止（点击查看明细）'
      : health === 'warn'
        ? (live.storage_state === 'no_card' ? '注意：未检测到外置 TF 卡（点击查看明细）' : '注意：外置 TF 卡待初始化（点击查看明细）')
        : (usbAgoTxt ? `系统运行正常 · 最近写入 ${usbAgoTxt}（点击查看明细）` : '系统运行正常（点击查看明细）');
    ledBtn.title = tip;
    ledBtn.setAttribute('aria-label', tip);
  }
  const hpBadge = document.getElementById('hp-badge');
  const hpSvc = document.getElementById('hp-svc');
  const hpUsb = document.getElementById('hp-usb');
  const hpArc = document.getElementById('hp-arc');
  const hpCard = document.getElementById('hp-card');
  if (hpBadge) {
    hpBadge.className = 'hp-badge ' + health;
    hpBadge.textContent = health === 'err' ? t('服务异常') : (health === 'warn' ? t('需注意') : t('全部正常'));
  }
  if (hpSvc) {
    hpSvc.textContent = running ? t('运行中') : t('已停止');
    hpSvc.classList.toggle('bad', !running);
  }
  if (hpUsb) {
    hpUsb.textContent = !cardReady ? t('未启用')
      : usbWriting ? (usbAgoTxt ? `${t('写入中')} · ${usbAgoTxt}` : t('写入中'))
      : (usbAgoTxt ? `${t('待机')} · ${usbAgoTxt}` : t('待机'));
  }
  if (hpArc) {
    hpArc.textContent = !cardReady ? t('未启用')
      : arcWriting ? (lastLivePending > 0 ? `${t('写入中')} · ${t('剩余')} ${lastLivePending}` : t('写入中'))
      : (arcAgoTxt ? `${t('已同步')} · ${arcAgoTxt}` : t('已同步'));
  }
  if (hpCard) {
    hpCard.textContent = cardReady ? t('已就绪') : (live.storage_state === 'no_card' ? t('未插入') : t('待初始化'));
    hpCard.classList.toggle('bad', !cardReady);
  }

  const swUsb = document.getElementById('stor-sw-usb');
  const swArc = document.getElementById('stor-sw-arc');
  const usbItem = document.getElementById('stor-usb-item');
  const arcItem = document.getElementById('stor-arc-item');
  if (swUsb) swUsb.classList.toggle('is-writing', usbWriting && running);
  if (swArc) swArc.classList.toggle('is-writing', arcWriting && running);
  if (usbItem) usbItem.title = usbWriting ? `车机正在向虚拟 U 盘写入${usbAgoTxt ? '（' + usbAgoTxt + '）' : ''}` : (usbAgoTxt ? `虚拟 U 盘最近写入 ${usbAgoTxt}` : '车机虚拟 U 盘');
  if (arcItem) arcItem.title = arcWriting ? `归档分区正在写入${lastLivePending > 0 ? '（待同步 ' + lastLivePending + ' 项）' : ''}` : (arcAgoTxt ? `归档分区最近同步 ${arcAgoTxt}` : '盒子归档分区');

  // 容量尚未读到或未插卡时隐藏容量摘要条（由未插卡引导条与健康灯承接）
  const sw = document.getElementById('storwrap');
  const dk = live.disk;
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
    const peakPct = Math.max(totPct, arcRatio);
    const isCrit = peakPct >= 90;
    const isWarn = !isCrit && peakPct >= 80;
    if (ub) ub.style.width = usbPct.toFixed(1) + '%';
    if (ab) {
      ab.style.width = arcPct.toFixed(1) + '%';
      ab.style.background = '';
    }
    if (swArc) {
      swArc.classList.toggle('is-crit', isCrit);
      swArc.classList.toggle('is-warn', isWarn);
      swArc.classList.toggle('is-ok', !isCrit && !isWarn);
    }
    const meter = document.getElementById('stor-meter');
    if (meter) {
      meter.classList.toggle('is-crit', isCrit);
      meter.classList.toggle('is-warn', isWarn);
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
  }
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
  document.getElementById('library-count').textContent = LANG === 'zh'
    ? ('共 ' + visible.length + ' 条')
    : (visible.length + ' ' + t('条'));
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
  const scrollerRect = scroller && typeof scroller.getBoundingClientRect === 'function' ? scroller.getBoundingClientRect() : null;
  const top = scrollerRect ? scrollerRect.top : 0;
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
