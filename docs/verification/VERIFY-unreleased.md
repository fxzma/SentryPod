# 未发布 — 工程改动与验证记录（第一波 + 第二波性能优化）

> **当前状态**：第一波（Wave 1）已于 2026-12-05 完成 F50 真机部署并经车主实测清单 1–7 全部通过；第二波（Wave 2，传输与 I/O 深度优化）已完成代码落地、本机全套单元测试（14/14 JS + 175/175 Python）与 F50（`10.10.1.240`）原子部署和真机 Linux 5.4 内核/接口实测，待车主日常真机复核或后续发版。

---

## 1. 改动背景与目标

基于 `v26.5.1` 的全栈性能、传输效率与渲染开销系统审计，第一波（Wave 1）聚焦**高收益、零画质损失、零架构破坏**的四类瓶颈：

1. **后端高频热路径开销**：消除设备侧无谓 `blkid` / `taskset` 子进程 fork、exFAT 5,632 次 Python 校验循环、重复磁盘读取与 tmpfs 冗余字节拷贝。
2. **HTTP 缓存失效与传输冗余**：消除分片 URL 上的易变查询参数导致的浏览器缓存 0% 命中，补充 `.m3u8` / `/api/telemetry` gzip 压缩与 ETag 缓存，放大 Keep-Alive 复用上限，修复 6 路预热截断。
3. **前端播放器与多路公平性**：关闭纯 CMAF fMP4 的 `hls.js` Blob Worker、接入暂停/拖动/导出期止流与多路防抢跑公平调度、放宽倍速漂移容差、修复 `seekWall` 恢复加载与离屏回调泄漏。
4. **HUD 渲染与后台轮询开销**：消除隐藏悬浮 Canvas 的 60fps 空转绘制与 `O(N)` 帧扫描、复写遥测详情 DOM 节点、为遥测拉取增加 LRU 缓存与 `AbortController`、抑制后台/播放态全量目录轮询。

---

## 2. 工程改动清单

### 2.1 后端热路径开销削减
- [vpu_codec.py](../../vpu_codec.py)
  - `probe_vpu_status()` 新增 5s TTL 缓存（`_PROBE_STATUS_CACHE`）与 `invalidate_vpu_probe_cache()`，在 `ensure_vpu_ready()` 与 `sentry-viewer.py:video_codec_set()` 主动失效，避免每次请求重复扫描 `/dev` 与 VPU 二进制。
- [sentry-viewer.py](../../sentry-viewer.py)
  - `load_settings()` 新增基于 `(SETTINGS_FILE, st_ino, st_size, st_mtime_ns)` 的内存缓存 `_SETTINGS_CACHE`，`save_settings()` 写入后立即失效。
  - `_card_state()` 内新增与挂载点绑定的 `blkid` 缓存（`_CARD_CACHE["blkid"]`，key 含 `(src, target, fstype, options, CARD_ROOT, id(pc.probe_blkid))`），在 `_invalidate_card_cache()` 同步清空，消除每分钟 40–60 次 `blkid` 子进程 fork。
- [image_media.py](../../image_media.py)
  - `ImageIndex.verify_entry()` 新增 2s TTL `_verify_cache`（在 `invalidate()` / `_clear_locked()` 清空），并用 128 字节 `exfat_volume.pread(fd, 128, voff)` VBR 签名比对替代原有 5,632 次 Python 循环校验，既保留原地重新格式化检测又大幅降低 CPU。
- [preview_engine.py](../../preview_engine.py)
  - 新增 `_has_taskset()` 缓存 `shutil.which("taskset")`（key 为 `id(shutil.which)` 兼容测试 mock）；`run_variant()` 在非 `jobs` 且目标核集等于进程全部可用核时跳过冗余 `taskset` 包装，并支持可调用 `poll_interval`。
  - `encode_preview_parts()` 的 `publish()` 在 `used_xcd=True` 时改用 `os.replace(part_tmp, final_path)` 零拷贝原子落盘；新增 `consec_missing >= 2` 提前跳出（减少约 95% 无效 `stat()`）；轮询间隔改为自适应 `lambda: 0.01 if not published else 0.04` 降低首片 `seg0` 延迟。

### 2.2 规范化 HTTP 缓存、压缩与 6 路预热
- [sentry-viewer.py](../../sentry-viewer.py)
  - `Handler.keep_alive_max_requests` 由 `100` 提升至 `1000`。
  - `/api/playback-preview/warm-next` 截断上限由 `[:4]` 放宽至 `[:6]`，覆盖 6 路车型的左右 B 柱。
  - 新增 `Handler._req_hint()`、`_req_watch()` 与 `_send_m3u8()`（对 `>= 512B` 的 `.m3u8` 在客户端支持时自动 gzip 压缩）。
  - `_playback_preview()` 与 `_orig_hls()` 优先从 `X-TSF-Watch` / `X-TSF-Gen` / `X-TSF-Pri` / `X-TSF-Ahead` / `X-TSF-Prime` / `X-TSF-Lead` 请求头读取易变调度提示，同时完整兼容原有 query 参数。
  - `index.m3u8` 收到 `hdr=1` 时输出不含 `watch=` / `g=` / `ahead=` 的规范化分片 URL，使浏览器 `max-age=600` 缓存可在回拖、切视角、切画质后直接命中；未带 `hdr=1` 的原生 Safari 路径保持原样不变。
  - `/api/telemetry` 新增 `ETag` + `If-None-Match` (`304`) + `Cache-Control: private, max-age=3600` + gzip（`>= 1024B`）。

### 2.3 前端播放引擎、止流与多路公平性
- [web/js/20-player-engines.js](../../web/js/20-player-engines.js)
  - `readySource()` 复用多清晰度 `_partsSpecCache.mimes` 缓存。
  - `previewStream` 与 `origHlsStream` 的 `Hls` 配置关闭 `enableWorker: false`（纯 CMAF fMP4 无需每次切段新建 389KB Blob Worker）；全览模式下收紧 `previewStream` 的缓冲上限（`maxBufferLength: 12/16`, `maxMaxBufferLength: 24`, `maxBufferSize: 12MB`）。
  - `hls.js` 播放列表附带 `hdr=1`，`xhrSetup` 与原生 MSE `fetch` 剥离 URL 易变参数并改以 `X-TSF-*` 请求头上报实时 `seekGen`、优先级（0 紧急 / 1 低水位 / 2 预读）与缓冲余量，共享 `init.mp4` 保持零改写直通缓存。
  - 新增 `hlsBufferedLead()`、`setHlsLoading()`、`pauseHlsLoads()` 与 `syncHlsFairness()`：暂停、拖动进度条、导出弹窗或全览单路领先最慢视角 `>= 6*rate` 时立即 `stopLoad()`，待回落至滞回阈值后 `startLoad()`。
  - `snapshotHoldCanvas` / `captureHoldCanvas` 全览宽度由 `640` 降至 `400`；`armSingleHold()` 绑定 `targetVideo._streamAbort.signal` 消除回调泄漏。
- [web/js/30-player-ui.js](../../web/js/30-player-ui.js)
  - `syncOverview()` 漂移暂停阈值由固定 `0.15s` 调整为 `Math.max(0.45, 0.35 * baseRate)`，消除 2×/4× 倍速多路频繁回退暂停。
  - 修复复用 `<video>` 的 `seeked` 监听对旧 `cell` 的闭包捕获并触发暂停态 `syncHlsFairness()`。
- [web/js/50-export-controls.js](../../web/js/50-export-controls.js)
  - `seekWall()` 对全部 `v._hls`（含预览与原画 HLS）统一恢复 `startLoad(offset)` 并清除 `_hlsPausedLoad`。
  - `tick()` 在 `document.hidden` 或 `!wantedPlay && overviewPosition === null` 时直接早退；`pauseAll()` / `touchstart` / `onpointerdown` 立即调用 `pauseHlsLoads()`；`playAll()` / `finishSeek()` 恢复 `syncHlsFairness()`。
  - 拖动进度条期间缓存 `seekDragRect` 并在 `onpointermove` 早退，消除拖拽过程中的重复强制重排；`closePlayback()` 中止未完成的遥测请求；`closePlayer()` 返回列表后触发一次 `refreshLive()`。

### 2.4 HUD 渲染、G-Force 预计算与库轮询优化
- [web/js/40-telemetry-live.js](../../web/js/40-telemetry-live.js)
  - `renderTelDetails()` 原地复用 `container._rowRefs` DOM 节点并做脏值比对，消除每帧重建 48 个节点并保留文本选中态；`renderHud()` 缓存上一帧并跳过未打开或非遥测标签时的详情刷新；移除无用 `--thr-pct` 变量写入。
  - `loadTelemetry()` 增加 20 条上限的内存 LRU 缓存（按完整 `key` 含 revision 索引）与 `AbortController` 请求取消。
  - G-Force HUD 新增 `gforcePrefixPeaks()` 一次性前缀极值预计算（`Float64Array`，查表 `O(1)`）及历史窗口二分切片；新增 `isGhudCanvasVisible()`，当 SpaceX S2 HUD 通过 CSS 隐藏 `#ghud-wrap` 时跳过 2D Canvas 绘制、跳过 `trail/zWave` 分配并停止 60fps `requestAnimationFrame` 循环，同时对 S2 内联 G 表数值与 SVG 属性做脏值比对。
- [web/js/10-library.js](../../web/js/10-library.js)
  - `render()` 按分类清理已失效的 `recordingRows` 缓存条目防止 DOM 节点泄漏。
  - `refreshLive()` 在 `document.hidden` 时直接跳过（切回前台时立即补刷），在播放器打开期间跳过重型 `/api/events` 全量轮询。

---

## 3. 本机自动化验证结果

- **前端资源构建与语法校验**：
  - `python -B scripts/build-web.py --check --check-js`：**PASS**（`static/app.js` `418971 bytes [fa863a8bb558]`）
- **JavaScript 单元测试（14/14 全部通过）**：
  - `test_autoplay_recovery.cjs` — PASS
  - `test_buffered_timeline.cjs` — PASS
  - `test_date_picker.cjs` — PASS
  - `test_gforce_hud.cjs` — PASS（新增 SpaceX S2 隐藏 Canvas 跳过 60fps rAF 与 `O(1)` 前缀极值一致性校验）
  - `test_header_stability.cjs` — PASS
  - `test_live_follow.cjs` — PASS
  - `test_missing_skip.cjs` — PASS
  - `test_overview_recovery.cjs` — PASS（更新 1×/4× 倍速漂移容差、`X-TSF-*` 规范化 URL 与 `enableWorker: false`，新增 `pauseHlsLoads` / `syncHlsFairness` 公平性回归测试）
  - `test_playback_timeline.cjs` — PASS
  - `test_player_stage_ux.cjs` — PASS
  - `test_preview_request_budget.cjs` — PASS（更新为校验规范化 URL + `X-TSF-Ahead` / `X-TSF-Prime` 请求头）
  - `test_seek_drag.cjs` — PASS
  - `test_storage_ui.cjs` — PASS
  - `test_telemetry_state.cjs` — PASS（新增 `renderTelDetails` DOM 原地复用与 `loadTelemetry` LRU 缓存命中校验）
- **Python 单元测试（82/82 全部通过）**：
  - `test_http_keepalive.py` — 12/12 OK（更新 `Keep-Alive max=999/998/990`，新增 `/api/telemetry` ETag+304+gzip、`index.m3u8?hdr=1` 规范化 URL+gzip、兼容旧版无 `hdr=1` 与 `/warm-next` 6 路预热验证）
  - `test_image_media.py` — 10/10 OK（含 2s TTL + 128B VBR 原地格式化重检）
  - `test_video_codec.py` — 25/25 OK（含全核掩码跳过 `taskset` 包装验证）
  - `test_ota_history.py` — 8/8 OK
  - `test_storage_card_standby.py` — 8/8 OK
  - `test_orig_faststart.py` — 6/6 OK
  - `test_setup_wizard.py` — 13/13 OK

---

## 4. 真机部署与验收结果（2026-12-05 09:24）

- **原子部署到 F50（`10.10.1.240:/opt/tesla-sentry`）并逐文件校验 SHA256**：
  - `vpu_codec.py` (`81,363 B`, `b2b7ad6205f8`)
  - `image_media.py` (`84,710 B`, `c53bea8cb42a`)
  - `preview_engine.py` (`105,441 B`, `584c9329fc6e`)
  - `sentry-viewer.py` (`393,561 B`, `587feb231c27`)
  - `static/app.js` (`418,971 B`, `fa863a8bb558`)
- **补充优化（2026-12-05 10:10 — 多路↔单路驻留复用，彻底消除 6→1→6 进度条重滚与重建）**：
  - [web/js/30-player-ui.js](../../web/js/30-player-ui.js) / [web/js/20-player-engines.js](../../web/js/20-player-engines.js) / [web/js/50-export-controls.js](../../web/js/50-export-controls.js)：从多路切入单路时，同片段同画质的其余健康 `<video>` 不再立即销毁重建，改为暂停 + 停流驻留（`showClip._parked`，`hls.js` 执行 `stopLoad()`，原生 MSE 遇 `_parked` 中止预读，原生 MP4 置 `preload='metadata'`，零后台流量）；返回多路全览时整组复用并仅做内存内定位与 `syncOverview`/`syncHlsFairness` 恢复（若已超缓冲则直接从目标秒 `startLoad(targetPos)`，仍免重建 `Hls` 与重拉 `index.m3u8`）；切片段、切画质或关闭播放器时通过 `clearParkedVideos()` 立即全部释放。
  - 新增 `test_overview_recovery.cjs` Test 21 回归校验；14/14 JS 套件全部通过；已原子部署 `static/app.js` (`423,446 B`, `8c33447f8046`) 并核验 F50 HTTP 响应 SHA256 一致。
- **驻留恢复自动续播修复（2026-12-05 10:21）**：
  - 根因定位：`hls.js` `startLoad(-1)` 未传第 2 参数 `skipSeekToStartPosition=true` 时会用驻留前旧 `lastCurrentTime` 覆盖 `startPosition` 并与 `syncOverview()` 争抢定位；同时此前在 `grid.replaceChildren()` 挂回 DOM 前就对离屏 `<video>` 调用了 `setVideoTime()`，且驻留时未清 `clearPlayWatch()`、原画降 `preload='metadata'` 会使 Chromium 暂停态解码管线停在 `readyState=1/2` 触发 `syncOverview()` 死等。
  - 修复（[20-player-engines.js](../../web/js/20-player-engines.js)、[30-player-ui.js](../../web/js/30-player-ui.js)、[50-export-controls.js](../../web/js/50-export-controls.js)）：全部 `hls.startLoad(pos, true)` 统一传入 `skipSeekToStartPosition=true`；驻留与复用前清理 `clearPlayWatch(v, true)` 且不对原画改 `preload`；把复用视频的定位、`startLoad` 与恢复播放延后到 `grid.replaceChildren()` + `layoutPlayer()` 之后，并在 `syncOverview()` 为刚复用的 MSE/原画视频补齐解码唤醒通道（`mseReady` + `_nativeFresh`）。
  - 14/14 JS 套件全过；已热更部署 `static/app.js` (`425,271 B`, `faae16207d33`) 到 F50 并核验 HTTP SHA256 一致。
- **iPhone iOS 18.7 Safari 复现抓包与根治（2026-12-05 10:34）**：
  - 实机探针抓到精确根因：5 路 `hls.js`（`mse=1`）镜头在单路→6 路返回时 69ms 内全部就绪（`rs=4, sk=0`），但预热整段 MP4 的 `front`（`mse=0` 原生 `AVPlayer`）在离屏驻留后刚挂回 DOM 的同一拍内被同步赋 `currentTime=7.66`，触发 iOS WebKit `AVPlayer` 缺陷——`front` 已到 `ct=7.66`、`rs=4`、`buf=[0, 59.99]`，却永久卡在 `front.seeking === true`（长达 33s+ 永不派发 `seeked`），把 `syncOverview()` 锁死。
  - 修复（[web/js/30-player-ui.js](../../web/js/30-player-ui.js)）：
    1. 对刚复用的原生 `<video>`（`!v.dataset.mse && v._unparkedAt`）将 `setVideoTime()` 延后 1 帧（`requestAnimationFrame`）执行，待 WebKit 合成器重新绑定 `AVPlayerLayer` 后再定位，从源头避免竞态；
    2. 在 `syncOverview()` 新增通用假性卡 `seeking` 自愈：凡 `v.seeking === true` 且 `readyState >= 3`、`currentTime` 已在目标 `±0.15s` 内且已缓冲，卡满 `350ms` 自动轻推 `+10ms` 解除 `AVPlayer` 僵死，若满 `750ms` 仍卡 `seeking` 则直接放行 `tryPlay()` 唤醒续播。
  - 新增 `test_overview_recovery.cjs` Test 22 回归测试；14/14 JS 套件全过；已彻底清理 F50 临时探针并部署干净 `static/app.js`（`427,665 B`, `46d7679dc69d`），`--ota-check` 与 HTTP SHA256 校验通过。
- **架构级根治：全分辨率原位无卸载切换 `.vcell.is-parked`（2026-12-05 10:46）**：
  - 根因反思：此前虽用 `rAF` 延迟定位与假卡自愈兜住了 480P 预热 MP4，但只要切单路/多路时把 `<video>` 从 `#vgrid` 卸载再挂回，360P / 480P / 720P / 原画（含桌面原生 MP4、iOS `ManagedMediaSource` HLS、老 iOS 原生 HLS）都会触发浏览器底层 `AVPlayerLayer` / `WebMediaPlayerImpl` 重建竞态。
  - 根治方案（[20-themes-storage.css](../../web/css/20-themes-storage.css)、[10-library.js](../../web/js/10-library.js)、[20-player-engines.js](../../web/js/20-player-engines.js)、[30-player-ui.js](../../web/js/30-player-ui.js)、[40-telemetry-live.js](../../web/js/40-telemetry-live.js)、[50-export-controls.js](../../web/js/50-export-controls.js)）：
    - 同片段同画质切换 `4/6路 ↔ 单路`（含单路切单路、首次冷切多路）全程**不调用 `grid.replaceChildren()`、不卸载任何复用 `.vcell` 与 `<video>`**；非展示视角以 `.vcell.is-parked`（绝对定位脱离网格流、`2px` 透明不可点击，渲染层保持绑定零重建）原位驻留并执行 `pause()` + `stopLoad()`（零流量、零解码开销），同时保留 `v._renderId` 动态校验、`layoutPlayer()`/`syncStageBuffering()` 过滤与切段/切画质/关闭全量释放 `allGridVideos()`；并继续保留 `syncOverview` 假卡自愈作为手动拖进度条的通用防线。
  - 新增 `test_overview_recovery.cjs` Test 23（验证 6路↔单路 零 `replaceChildren` / 零 `mountCell` / 零卸载、原生 MP4 与 HLS 均原位切换、切段释放全 6 路）；14/14 JS + 6/6 `test_orig_faststart.py` 全过；已部署 `static/app.css`（`33c382ff3cc3`）与 `static/app.js`（`e786cae65a60`）到 F50 并通过 `--ota-check` 与 HTTP 校验。
  - **iOS Safari 驻留格黑边闪缩修复（10:52）**：将 `.player .vcell.is-parked` 由 `width:2px; height:2px` 改为 `inset:0; width:100%; height:100%`（配合 `.vgrid { isolation:isolate; overflow:hidden }` 与可见格 `z-index:1`），消除 iOS `AVPlayerLayer` 从 `2×2` 放大回网格单元时短暂出现 1–2 秒四周黑框的问题；已重建并部署 `static/app.css`（`173,512 B`, `76e879689536`）至 F50 并核验 HTTP SHA256 一致。
  - **车主真机验收（10:57）**：实测清单 1–7 全部通过（含 iPhone 6 路/4 路与单路来回原位秒切无黑框闪烁、缓冲条保留不重滚、暂停/拖动/导出立刻止流、倍速与跨段衔接、遥测详情选中复制与低负载）。
- **启动前自检**：`python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check` → `ok 26.5.1`（exit 0）。
- **服务重启**：`/etc/init.d/tesla-viewer restart` → 进程正常常驻（PID `20910`）。
- **HTTP 接口轻冒烟（零拉流）**：
  - `GET /api/ver` → `200`, `Keep-Alive: timeout=8, max=999`, `Connection: keep-alive`, `{"v": "26.5.1"}`。
  - `GET /static/app.js` → `200`, `Content-Encoding: gzip`（传输 `112,714 B` / 原文 `418,971 B`）, `sha256=fa863a8bb558` 一致。
  - `/mnt/mmc/archive/SavedClips/2026-12-05_07-20-00` 6 路模拟目录保持原样（13 个文件未改动）。

---

## 5. 第二波：传输与 I/O 深度优化（2026-12-05 11:23）

### 5.1 工程改动清单
1. **分块 `os.sendfile()` 零拷贝传输（常规文件 + 镜像直读 extent + FastStart `mdat`）**
   - [image_media.py](../../image_media.py)：`ImageStream.iter_fd_ranges()` 按 exFAT 连续 extent 产出 `(fd, abs_off, len)`；`FastStartStream.iter_segments()` 拆分为内存 `ftyp+moov` 头部切片与底层文件/镜像 fd 区间。
   - [sentry-viewer.py](../../sentry-viewer.py)：新增 `_stream_write_range()`（256KB 非阻塞分块 `os.sendfile` + `select` 实时对端 FIN 检测 + `playback_bytes` 实时记账 + `EINVAL/ENOSYS` 与 mock socket 平滑回退 + `finally` 还原 socket 超时），接入 `/media/...`、`serve_file()`、`/api/export/burn/dl` 与 `/api/diag/download`。
2. **`/api/events` 目录快照缓存（真 `<1ms` 304）+ `/api/timeline?gaps=only` + `/api/live` PID 缓存 + 前端空闲降频**
   - [image_media.py](../../image_media.py)：`ImageIndex` 新增单调 `_version` 与 `snapshot_version()`。
   - [sentry-viewer.py](../../sentry-viewer.py)：新增 `_EVENTS_SNAP_CACHE` / `_events_cache_signature()` / `_get_events_snapshot()` / `invalidate_events_cache()`（校验存储就绪、锁文件、各分类目录名 + 最新 2 个子目录 `mtime/nlink` + `IMAGE_INDEX.snapshot_version()` + 20s 兜底 TTL，并在全部锁定/删除/上传/文件管理/`DriveArchive`/滚动清理/路径切换/实时就绪写点显式失效）；`/api/timeline` 新增 `gaps=only` 紧凑字典返回（保持 `gaps=1` 向后兼容）；`_proc_running()` 新增 `_PROC_PID_CACHE` 免每 10 秒扫全 `/proc`。
   - [web/js/10-library.js](../../web/js/10-library.js) / [web/js/80-ota-wraps-boot.js](../../web/js/80-ota-wraps-boot.js)：`loadGapEvidence()` 改传 `gaps=only`（兼容新旧响应）；`refreshLive()` 改为自适应 `scheduleLiveRefresh()`（活跃/同步中 10s，空闲 >60s 降为 30s，切后台彻底停表）。
3. **`DriveArchive` 播放期限速与 `FADV_DONTNEED` + 缩略图 `-threads 2` + `THUMB/TEL/STITCH` 自动淘汰**
   - [image_media.py](../../image_media.py)：新增 `fadvise_dontneed()`；`ImageIndex.copy_to_file()` 支持可选 `throttle_fn`、`drop_cache`（每 8MiB 及 `fsync` 后释放写端 Page Cache）与 `drop_src_cache`（仅对超过 2 分钟的历史源区间释放读缓存）。
   - [sentry-viewer.py](../../sentry-viewer.py)：`DriveArchive` 接入 `_make_drive_copy_throttle()`（无人观看全速；播放中限速 `8 MiB/s`、高并发突击 `6 MiB/s`，远高于 6 路约 `3.5 MiB/s` 产率，且片段年龄 `>= 35 min` 临近 60 分钟覆盖边沿时自动取消限速保数据）；`thumb_file()` ffmpeg 加 `-threads 2` 防止 8 核线程爆炸；新增 `cleanup_aux_caches()`（每 30 分钟空闲低频收敛 `THUMB_DIR` 256MB/8000 文件、`TEL_DIR` 128MB/4000 文件与 `STITCH_DIR` 2 小时以上孤儿残骸，保护活跃/可下载 `STITCH_JOBS`），并在 `_evict_res_cache_for_space()` 空间吃紧时按 `RES_DIR → THUMB_DIR → TEL_DIR → STITCH_DIR` 优先于用户录像回收。
4. **6 路实时预览按需 SSE 连接释放**
   - [web/js/40-telemetry-live.js](../../web/js/40-telemetry-live.js) / [web/js/30-player-ui.js](../../web/js/30-player-ui.js) / [web/js/50-export-controls.js](../../web/js/50-export-controls.js) / [web/js/10-library.js](../../web/js/10-library.js)：4/6 路实时总览处于片段前中段（`remaining > 12s`）播放时主动释放 `/api/live/ready` SSE 连接，把完整 6 条 HTTP/1.1 通道留给多路视频与控制请求，临近片段末尾 12 秒、到达末尾、切回单路或暂停时自动重连；页面切后台立即关闭 SSE 释放服务端连接槽，SSE 已连态下兜底检查降为 20s。

### 5.2 本机自动化验证结果
- `python -B scripts/build-web.py --check --check-js`：**PASS**（`static/app.js` `436,269 B [6d481f0aa673]`）。
- **JavaScript 单元测试（14/14 PASS）**：含 [test_live_follow.cjs](../../tests/test_live_follow.cjs) 新增的 6 路 SSE 按需延迟/末尾重连/后台关闭及 `gaps=only` 解析测试。
- **Python 单元测试（175/175 PASS）**：
  - 新增 [test_wave2_io_transport.py](../../tests/test_wave2_io_transport.py) — **8/8 OK**（覆盖 `FastStartStream.iter_segments` 普通与碎片镜像等价性、分块 `sendfile` + `EINVAL` 回退 + 流量记账、`/api/events` 快照命中/子目录补齐失效、`gaps=only`、`_proc_running` PID 缓存、`DriveArchive` 限速与 35min 抢救豁免、`posix_fadvise`、缩略图 `-threads 2`、`THUMB/TEL/STITCH` 配额清理与活跃任务保护）。
  - 回归套：`test_homepage_perf` + `test_http_keepalive` + `test_image_media` + `test_orig_faststart` + `test_drive_retention` + `test_recording_management` + `test_clip_continuity`（**70/70 OK**）；`test_video_codec` + `test_storage_api` + `test_storage_card_standby` + `test_ota_history`（**55/55 OK**）；`test_export_regressions` + `test_drive_trips` + `test_setup_wizard`（**33/33 OK**）；`test_architecture_hardening`（**9/9 OK**）。

### 5.3 F50 真机部署与实测数据（2026-12-05 11:23）
- **原子部署到 F50（`10.10.1.240:/opt/tesla-sentry`）并校验 SHA256**：
  - `image_media.py` (`89,532 B`, `c90c84ecf182`)
  - `sentry-viewer.py` (`411,865 B`, `999ca14024c3`)
  - `static/app.js` (`436,269 B`, `6d481f0aa673`)
- **启动自检与服务重启**：`--ota-check` → `ok 26.5.1`；`/etc/init.d/tesla-viewer restart` → PID `3160` 正常常驻，HTTP `/api/ver` `200` (`Keep-Alive: timeout=8, max=999`)，`/static/app.js` `200` gzip `116,317 B` SHA256 `6d481f0aa673` 一致。
- **Linux 5.4.254 ARM64 真机实测指标（224 个 `DriveClips` + 61 个 `RecentClips` + 哨兵/手动保存）**：
  - `/api/events` 快照缓存：冷生成 **`167.1 ms`**（`309,218 B` raw / `28,891 B` gz）→ 热命中 **`0.46 ~ 0.53 ms`**（提速 **~350×**）。
  - `/api/live` PID 缓存：冷扫 `/proc` **`4.99 ms`** → 命中缓存 PID `5907` **`0.03 ms`**（提速 **~166×**）。
  - 真实内核 `os.sendfile` 零拷贝：对真机 FastStart MP4（`FastStart=True`）跨头部+`mdat` 发送 `524,288 B`，**14.74 ms 字节级完全一致**，`playback_bytes` 精确记账 `524,288`。
  - 真实内核 `os.posix_fadvise(POSIX_FADV_DONTNEED=4)`：调用通过。
  - `/api/timeline?gaps=only`（31 段真实行车行程 `2026-12-05_10-04-05`）：体积由 `49,023 B` 降至 `25,868 B`（**-47.2%**）且结果完全一致。
