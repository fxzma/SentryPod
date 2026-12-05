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
