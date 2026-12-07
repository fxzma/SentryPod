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
async function adbWaitReconnect(targetOn, maxWaitMs = 12000, intervalMs = 800) {
  const deadline = Date.now() + maxWaitMs;
  while (Date.now() < deadline) {
    await new Promise(r => setTimeout(r, intervalMs));
    try {
      const ctl = typeof AbortController === 'function' ? new AbortController() : null;
      const tid = ctl ? setTimeout(() => ctl.abort(), 2500) : null;
      let resp;
      try {
        resp = await fetch('/api/system/adb', ctl ? { cache: 'no-store', signal: ctl.signal } : { cache: 'no-store' });
      } finally {
        if (tid) clearTimeout(tid);
      }
      if (!resp || !resp.ok) continue;
      const st = await resp.json();
      if (st && typeof st.supported === 'boolean') {
        return { reached: true, matched: !!st.enabled === !!targetOn, state: st };
      }
    } catch (_) {}
  }
  return { reached: false, matched: false, state: null };
}
async function adbToggle(on) {
  const cb = document.getElementById('adb-toggle');
  const msg = document.getElementById('adb-msg');
  const btn = document.getElementById('adb-refresh');
  const ok = await uiConfirm({
    title: on ? '风险确认：开启 USB ADB 调试' : '风险确认：关闭 USB ADB 调试',
    message: on
      ? '切换将重新枚举 USB 设备，会导致车机虚拟 U 盘短暂掉盘重连（约 1–2 秒）；若车辆正在行车或哨兵录制，可能中断当前写入。请确认处于驻车未录制状态。'
      : '切换将重新枚举 USB 设备，会导致车机虚拟 U 盘短暂掉盘重连（约 1–2 秒）；若车辆正在行车或哨兵录制，可能中断当前写入。关闭后开机不再等待 ADB 枚举并禁用插线免密调试。',
    okText: on ? '确认开启' : '确认关闭',
    danger: true,
    checkText: '我已确认当前未在行车/哨兵录制，知晓切换会导致车机短暂掉盘重连'
  });
  if (!ok) { if (cb) cb.checked = !on; return; }
  if (cb) cb.disabled = true;
  if (btn) btn.disabled = true;
  if (msg) { msg.textContent = '正在切换 USB ADB，USB 连接将短暂重连…'; msg.style.color = ''; }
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
    // 通过 USB 网卡（如 192.168.77.1）访问时，重绑 USB 控制器会导致本次 POST 瞬断，自动轮询确认真实结果
    if (msg) { msg.textContent = 'USB 正在重连，正在确认切换结果…'; msg.style.color = ''; }
    const rec = await adbWaitReconnect(!!on);
    if (rec.reached) {
      adbRender(rec.state);
      if (rec.matched) {
        const doneTxt = on ? 'USB 重连完成，已开启 USB ADB' : 'USB 重连完成，已关闭 USB ADB';
        if (msg) { msg.textContent = '✅ ' + doneTxt; msg.style.color = 'var(--success-text)'; }
        toast('✅ ' + (on ? 'USB ADB 已开启' : 'USB ADB 已关闭'));
      } else {
        if (msg) { msg.textContent = '❌ 切换未生效，请稍后重试'; msg.style.color = 'var(--danger-text)'; }
        toast('❌ 切换未生效');
      }
    } else {
      if (cb) cb.checked = !on;
      if (msg) { msg.textContent = '❌ USB 重连超时，请点击刷新状态确认'; msg.style.color = 'var(--danger-text)'; }
      toast('❌ USB 重连超时，请刷新状态确认');
    }
  } finally {
    if (btn) btn.disabled = false;
    if (cb && adbState && adbState.supported && !adbState.usb_busy) cb.disabled = false;
  }
}

