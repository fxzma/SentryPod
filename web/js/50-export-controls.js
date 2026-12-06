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
