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
