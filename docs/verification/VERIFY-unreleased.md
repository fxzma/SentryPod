# 版本验收记录：未发布

- **日期**：2026-12-01
- **变更主题**：对外命名统一、设置 → 更新页近期多版本更新记录展示、iOS Safari 主屏幕图标与 Web App Manifest（`display: browser`）修复、原画播放零拷贝虚拟 FastStart 与缓冲死锁/四路竞态修复、主页刷新与 `/api/events` 加载性能优化、夜间 VFR 变帧率分片截断卡死修复、按需持续流式 fMP4 HLS（`hls.js` / 原生 HLS）与 `ImageIndex` 单飞锁及单路静帧防黑屏架构升级
- **交付模式**：日常内部迭代（部署至 F50 真机并完成浏览器与播放回归验收，仅本地 `git commit`，未占正式版本号、未推送 GitHub、未构建 `dist/*.run`）

## 1. 改动清单

### 1.1 A 类 6 处对外命名与打包产物统一（已提交于 `ffab80f`）
- [scripts/build-run-installer.py](../../scripts/build-run-installer.py)、[scripts/build-openwrt-apk.py](../../scripts/build-openwrt-apk.py)（含 `replaces:tesla-sentry-f50`）、[scripts/build-offline-package.py](../../scripts/build-offline-package.py)、[.github/workflows/release-packages.yml](../../.github/workflows/release-packages.yml)、[README.md](../../README.md)、[docs/INSTALL-F50.md](../../docs/INSTALL-F50.md)、[AGENTS.md](../../AGENTS.md)、[sentry-viewer.py](../../sentry-viewer.py)（登录页副标题 `SentryPod · Tesla Dashcam Hub`）、[scripts/setup-wizard.py](../../scripts/setup-wizard.py)。
- 保留设备内部路径、init.d 服务名与 `TSF_*` 环境变量不变，确保老版本无损升级。

### 1.2 网页「设置 → 更新」展示最近多次版本记录（已提交于 `ba80f92`）
- [version.json](../../version.json)：新增向后兼容的 `history` 数组（保留最近版本 `26.1.1`、`26.1.0`、`26.0.55`、`26.0.54`、`26.0.53`），老版本设备自动忽略该字段、零额外网络请求；同步在 [AGENTS.md](../../AGENTS.md) 约定后续发版维护 `history`。
- [sentry-viewer.py](../../sentry-viewer.py)：后端新增 `OTA_HISTORY_LIMIT`、`_LOCAL_OTA_HISTORY`、`_build_ota_history()`；前端 `#tab-update` 新增定高 `260px` 内部滚动卡片 `#upd-notes`（`最近更新记录`），跨版本高亮未更新项，保证全程 `CLS: 0.00`。
- [tests/test_ota_history.py](../../tests/test_ota_history.py)：7 项单测通过。

### 1.3 iOS Safari 添加到主屏幕 / 分享卡片图标与 Web App Manifest 修复（`ba80f92` / `7543bca`）
- [sentry-viewer.py](../../sentry-viewer.py)：内嵌 180×180 纯白不透明底 RGB PNG（`APPLE_TOUCH_ICON_B64`），自定义透明 PNG 品牌图标通过纯标准库 `_flatten_rgba_png_on_white()` 自动铺白并缓存；`/manifest.json` 采用 `"display": "browser"`（保留地址栏与正常视频自动播放，不进入无地址栏独立 WebClip 容器）；主页与登录页 `<head>` 均补齐 `apple-touch-icon`、`apple-mobile-web-app-title`、`manifest`（严禁设置 `apple-mobile-web-app-capable`）；`_gate()` / `do_HEAD()` / `do_GET()` 统一免登录放行。
- [tests/test_apple_touch_icon.py](../../tests/test_apple_touch_icon.py)：3 项 HTTP/单测通过（覆盖 `display == "browser"` 与未登录放行/隔离）。

### 1.4 原画（`orig`）播放零拷贝虚拟 FastStart 与缓冲死锁/四路竞态修复
- **根因定位（真机实测）**：
  1. 特斯拉原画 MP4（26–39 MB，3.9–5.3 Mbps）将 `moov` 索引写在文件最末尾，手机 Safari 与电脑端首播必须额外请求或扫到文件尾才能起播；
  2. 远程 WireGuard 链路单条 TCP 连接实测带宽约 `0.38 MB/s`（低于原画单路码率 `0.42–0.66 MB/s`），触发 Chromium `DEMUXER_UNDERFLOW` 后其内部 `readyState` 永久卡死在 `2 (HAVE_CURRENT_DATA)`，即便后续已缓冲 10–14 MB 乃至文件尾仍不再推进；
  3. 四路全览 `holdOverview()` 暂停各路视频时未撤销在途的 `tryPlay()` 监测，导致重缓冲期间误把自身暂停判成自动播放拦截而弹出「▶ 轻触播放」；同时 `previewStream()` 的定时 `fill()` 在切清晰度中断请求时偶发未捕获 `AbortError`。
- **服务端改动**（[sentry-viewer.py](../../sentry-viewer.py)）：
  - 新增纯标准库零拷贝虚拟 FastStart 流 `_FastStartPlan` / `_FastStartStream` / `_patch_moov_chunk_offsets()` / `_open_media_faststart()` 及 LRU 头部缓存（最多 32 条）：不转码、不写盘、总长度不变，透明把尾部 `moov` 前移到 `mdat` 之前并精确重算 `stco`/`co64` 偏移，同时兼容归档文件与 U 盘镜像直读流，响应头附带 `X-TSF-FastStart: 1`。
- **前端改动**（[sentry-viewer.py](../../sentry-viewer.py)）：
  - 新增 `nativeBufferedLead()`、`nativeBufferedToEnd()`、`recoverNativeStall()` 并接入 `tick()`、`syncOverview()` 与 `playAll()`，当非 MSE 原画视频在已有 ≥2.2s（或至文件尾）缓冲时仍滞留 `readyState === 2` 达 700ms，自动执行 5ms 轻量重定位打破 Chromium `DEMUXER_UNDERFLOW` 死锁；同步补充 `onloadeddata`/`oncanplay` 自动拉起，改善 iOS Safari 原画起播。
  - `clearPlayWatch(v, invalidate=false)` 支持递增 `_playGen` 使旧 `play()` Promise 失效，`holdOverview()` 与 `pauseAll()` 暂停时主动撤销播放监测，且 `handleBlocked()` 忽略全览同步暂停态，根除四路重缓冲误弹「▶ 轻触播放」；`previewStream()` 的 `setInterval` / `fill()` 捕获 `AbortError`。
- **新增测试**（[tests/test_orig_faststart.py](../../tests/test_orig_faststart.py)）：新增 4 项单测，覆盖虚拟 FastStart 重排 `moov` 与 `stco`/`co64` 跨边界随机读取、已 FastStart/fMP4 安全直通、HTTP `/media/` 206 Range + `X-TSF-FastStart: 1` 校验、Node 端 `recoverNativeStall`/`syncOverview` 与 `holdOverview` 竞态防误弹校验。

### 1.5 主页刷新与 `/api/events` 加载性能优化
- **根因定位（真机实测）**：
  1. `/api/events` 返回未压缩纯文本 JSON（当前设备 52 哨兵 + 61 近期 + 9 行程 + 2 保存共 **431.7 KB**，无 `Content-Encoding`、无 `ETag`/`304`），经远程 WireGuard 链路（~`0.38 MB/s`）单次传输需 `1165–1803 ms`；
  2. 首屏 DOMContentLoaded 阶段并发发出 9–10 个请求（含品牌 Logo、`/api/settings`、`/api/font`、`/api/notify` 等），超出浏览器单域名 6 连接上限，把关键的 `/api/events` 挤到第 7 槽排队（额外增加约 `400 ms`）；
  3. `#blogo`/`#brand-prev` 初始 `src` 未内联品牌版本号 `?v=...`，导致首屏重复请求 `/api/brand/logo`、随后 `refreshBrand()` 拉取 `/api/settings` 又触发并中止 `/api/brand/logo?v=d` 再重拉带 `?v=` 的图标（单次刷新触发 3 次 24 KB Logo 请求）。
- **服务端改动**（[sentry-viewer.py](../../sentry-viewer.py)）：
  - 新增 `_JSON_CACHE_LOCK` 与 `_JSON_ETAG_CACHE`，升级 `Handler._json(obj, code=200, etag_cache=False)`：采用紧凑 JSON（`separators=(",",":")`），`>= 1024 B` 且客户端支持 gzip 时自动以 `compresslevel=4` 压缩（一并加速 `/api/timeline` 等大 JSON 接口）；
  - `/api/events` 启用 `etag_cache=True`：以 `HTTP/1.1` + `Connection: close` + `Cache-Control: private, no-cache` + 分编码强 `ETag`（`"ev-gz-..."` / `"ev-id-..."`）+ `Vary: Accept-Encoding` 响应，按原始字节 SHA-256 缓存预压缩结果，列表未变化时直接返回 `304 Not Modified`（线上传输仅 `219 B`）；
  - `homepage_representations()` 与 `_viewer_text()` 将当前品牌名、版本号 `__LOGO_Q__` 及初始 `BRAND` JSON 直接内联进首页 HTML。
- **前端改动**（[sentry-viewer.py](../../sentry-viewer.py)）：
  - 首屏移除同步 `refreshBrand()` 调用（打开「设置 → 品牌」时仍按需拉取），`#blogo`/`#brand-prev` 直接携带 `?v=<ver>` 命中强缓存；
  - 调整首屏请求优先级：在 `initialDictionary.then(...)` 中最先发出 `load()`（`/api/events` 占第 1 槽），紧随并发轻量的 `refreshLive()` / `refreshSystemStatus()` / `injectSkin()`，将仅用于导出面板的 `loadFontInfo()` 与 `loadFeishuReady()` 延后 `1500 ms` 预热（提前打开导出弹窗时仍按需即时拉取）。
- **新增测试**（[tests/test_homepage_perf.py](../../tests/test_homepage_perf.py)）：新增 2 项单测，覆盖 `/api/events` identity/gzip 压缩比、HTTP/1.1 `ETag` / `304 Not Modified` 与新增录像自动失效，以及首页 HTML 内联品牌与 `?v=` 校验。

### 1.6 夜间 VFR 变帧率播放卡死修复与 360P/480P 任意跳转提速
- **根因定位（接管用户真实浏览器 + F50 真机实测）**：
  1. **夜间 VFR 变帧率导致分片截断与 MSE 70 req/s 死循环**：特斯拉行车记录夜间低照度段落以 `24 fps` 录制、驶入路灯区后升至 `36 fps`（如 `2026-11-30_18-11-11-front.mp4` 全片平均 `33.37 fps`）。原 `vpu_codec.build_preview_parts_cmd()` 将全片平均帧率传入裸 NV12 滤镜 `-r 33.373`，把 `24 fps` 段的 4 秒素材压缩为 `3.5s`（仅产出 85/96 帧），导致每批次末尾分片被截断为 `0.54s – 0.75s`（13–18 帧），在 MSE 缓冲中留下 `0.25s – 0.46s` 空洞；
  2. **前端 `previewStream()` / `fill()` 空洞死循环**：当 `Range 0 = [1, 4.54]`、`Range 1 = [5, 6]` 存在亚秒空洞时，`fill()` 计算 `Math.round(4.54) = 5` 且不检查 `part=5` 是否已由后续区间覆盖，触发以 `~70 req/s` 从本地缓存无限重拉 `part=5`/`part=6`（累计 4000+ 次），画面永久停在 `4.5s`「缓冲中…」；
  3. **任意跳转与四路起播慢的四大瓶颈**：`Q_SEM=1` 导致硬解四路严格串行；`preview_part()` 传入 `ahead or prime` 误将跳转首请求（`ahead=0, prime=1`）判为读前批次并每产完 1 秒即被同行相机抢占杀进程，造成四路各自二次冷启动 `ffmpeg+VPU`；`demux_dur` 固定多解 `+0.60s` 冗余帧；`PREVIEW_START_SECONDS=1.5` 导致约半数非整秒点击必须等齐 3 个分片，且跨分钟跳转每次额外发送 4 路 `/api/playback-source` RTT。
- **服务端改动**（[vpu_codec.py](../../vpu_codec.py)、[sentry-viewer.py](../../sentry-viewer.py)）：
  - [vpu_codec.py](../../vpu_codec.py)：新增 `_read_mp4_timing()` / `_get_mp4_timing()` / `plan_hw_window()`，直接基于 MP4 `stts` + `stss` 精确计算当前窗口的局部帧率 `local_fps`、精确帧数裁剪 `trim_frames` 与紧凑 `demux_dur`（冗余从 `+0.60s` 降至 `+0.20s`），并将 `tpad` 上限扩至 `0.25s`（由 `-frames:v` 精确截断），彻底消除 VFR 分片截断；
  - [sentry-viewer.py](../../sentry-viewer.py)：预览分片缓存前缀升至 `sentry-4-` 并在 `res_cleanup()` 自动清理旧版 `sentry-3-*`；硬解按温控与内存自适应并行（低温且 `MemAvailable >= 320 MB` 时 `360p/480p` 跳转首包 `priority==0` 开放 4 槽并行，稳态/720p/温热回落 2 槽，软解与单测保持单槽，全程与 `Q_SEM` 原子协同）；修复 `ahead or cache_only` 批次判定，硬解跳转使用紧凑 2 秒批次（`720p` 3 秒）且免遭同伴误杀、预热 `warm=1` 升至 3 秒合批、稳态读前 `360p/480p` 升至 8 秒合批。
- **前端改动**（[sentry-viewer.py](../../sentry-viewer.py)）：
  - `previewStream()` / `fill()` 遍历并跨过已缓冲的亚秒缝隙（`<= 0.65s`），增加已覆盖分片二次防重拉循环与同分片连续追加退避，根除 70 req/s 死循环；`bufferedPosition()` / `hasBufferedTime()` 与 `tick()` 在播放到达前段末尾时平滑跨越 `<= 0.65s` 微缝（仍严格拒绝跨越 `>= 1s` 真缺失分片）；
  - `360p` 起播缓冲阈值降至 `0.95s`（`480p` `1.2s`，`720p` 保持 `2.0s`），确保任意非整秒点击最多 2 个分片即可起播；`readySource()` 为 `DriveClips`/`RecentClips` 复用 60s 内已协商的 `parts` 规格（设置页修改编解码时即时清空），消除跨分钟跳转的 4 路 `/api/playback-source` 额外 RTT；
  - 新增 `captureHoldCanvas()` / `armOverviewCurtain()` / `revealOverviewCurtain()` / `maybeRevealOverview()` 及 `.vgrid.curtain .vcell video { opacity:0; }`：全览跨段与同段跳转时先用 `canvas.hold` 保留上一帧消除黑屏闪烁，隐藏底层逐路到达的新 `<video>`，待所有健康视角就绪（播放态随 `syncOverview()` 同步释放，暂停态四路解码完成即刻释放，含单路失败排除与 6s 安全兜底）后一帧内同步揭幕并清除全部覆层。
- **新增测试**（[tests/test_video_codec.py](../../tests/test_video_codec.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)、[tests/test_preview_request_budget.cjs](../../tests/test_preview_request_budget.cjs)、[tests/test_playback_timeline.cjs](../../tests/test_playback_timeline.cjs)）：补充 VFR `24fps→36fps` 窗口规划、硬解 4 槽跳转并行与温控/内存降级及 `Q_SEM` 释放、硬解紧凑批次大小、四路同步揭幕（含单路失败排除与暂停跳转）、MSE 亚秒空洞防死循环重拉与微缝衔接/真缺失拒绝等回归用例。

### 1.7 四路接力消闪（方案 A）、硬解独立温控（方案 B）与 35 秒预缓冲（方案 C）
- **根因定位（真机实测与逐分片瀑布追踪）**：
  1. **揭幕后单路再闪一次「缓冲中…」**：小数秒跳转（如 `.80s/.85s`）时，原 2 秒首包在揭幕时仅余约 `1.17s` 缓冲；随后低水位续接（`priority == 1, prime=1`）回落到 2 槽且仍沿用旧软解 4 秒短批次，第 3/4 路等待排队叠加每 4 秒重拉一次 `~1.0s` 硬解管线启动开销，易在揭幕后 1 秒左右短暂见底；
  2. **长播偶发单路饿死**：后端队列原本按入队时的静态 `lead_ds` 排序，先排队的高余量相机在缓冲持续消耗后仍挂着陈旧高数值被后到相机不断插队，且前端仅在 `recovering`（已见底触发 `startBuffer`）时才升级在途普通读前请求，导致某路从 `8s` 一直被饿死到 `0.02s` 才升级；
  3. **硬解受旧软解 CPU 温控误限频**：原 `preview_cores()` 按 CPU 满载软解设计（`70°C` 降频、`78°C` 硬停），硬解 VPU 场景 CPU 仅占 ~20–30%，温热车厢环境下过早退回 2 槽或停播；
  4. **单段预缓冲偏短**：原 `360p/480p` 浏览器读前上限为 `20s`，四路同伴让路阈值仅 `2s` 易触发无谓中断重拉。
- **服务端改动**（[sentry-viewer.py](../../sentry-viewer.py)）：
  - **独立硬解温控 `hw_thermal_tier()`**：拆出公共测温 `_read_thermal_max()`，保留 `preview_cores()` 供软解及旧单测不变；硬解 VPU 使用独立档位（`< 78°C` 满速 tier 3 放行 4 槽突击、`78–84°C` 温和回落 tier 2 限 2 槽且 `< 75°C` 回滞恢复、`>= 85°C` 或传感器不可读硬停 tier 0 需连续 3 秒 `< 78°C` 恢复），`run_variant(..., hw_pipeline=True)` 放开 4 颗 A76 大核（`4,5,6,7`）避免双核争抢；
  - **4 槽低水位补载 + 3 秒首包 + 8 秒硬解低水位批量**：`_hw_preview_slots()` 将 `priority in (0, 1)` 的 `360p/480p` 在 `tier >= 3` 且 `MemAvailable >= 320 MB` 时均开放至 4 槽；`_preview_batch_size()` 将硬解跳转首包（`not ahead`）由 `2s` 扩至 `3s`（前 1–2 秒仍立即触发同步揭幕，第 3 秒在后台无缝完成），且 `hw and quality != '720p'` 在 `startup_boost` 下同样保持 `8s` 批量（取代旧 1 槽软解 4 秒短批次，消除起播前 10 秒反复重建管线开销）；
  - **EDF 绝对耗尽时间排队 + 跨平台安全读缓存**：`preview_part()` 将队列键由静态 `lead_ds` 改为 `now + lead_sec`（Earliest-Deadline-First），等待中的相机优先级随缓冲消耗自然老化、杜绝饿死；`stream_still_needed()` / `still_needed()` 在仍有空闲硬解槽位时避免误杀正在运行的普通读前批次；`cached()` 捕获 `OSError` 兼容并发原子替换。
- **前端改动**（[sentry-viewer.py](../../sentry-viewer.py)）：
  - **35 秒预缓冲与放宽同伴让路**：新增 `PREVIEW_READ_AHEAD_SECONDS = 35`（iOS `ManagedMediaSource` 自动封顶 `Math.min(25, sdReadAhead)` 保护移动端内存，`720p` 同步由 `18s` 升至 `24s`）；四路同伴让路领先差由 `2 * baseRate` 放宽至 `5 * baseRate`；
  - **低水位主动升优先级**：`previewStream()` 中当四路播放余量跌破 `3.5s`（`lowWater`）且存在同分片普通读前请求（`priority=2`）时，提前中止并升级为 `prime=1`（`priority=1`），在真正见底停顿前即切入 4 槽救援。
- **新增测试**（[tests/test_video_codec.py](../../tests/test_video_codec.py)、[tests/test_preview_request_budget.cjs](../../tests/test_preview_request_budget.cjs)）：新增 `hw_thermal_tier()` 全区间与回滞/硬停恢复单测、`_hw_preview_slots()` `priority=1` 4 槽与 `tier=2/0` 校验、`_preview_batch_size()` 3 秒首包与 8 秒硬解低水位批量校验、`test_edf_lead_aging_prevents_camera_starvation` EDF 老化防饿死单测、以及前端 `lowWater` `<3.5s` 主动升级 `prime=1` 回归测试。

### 1.8 按需持续流式 fMP4 HLS（`hls.js` / Safari 原生 HLS）架构重构、`ImageIndex` 单飞锁与单路防黑屏
- **根因定位（真机实测与多轮架构排查）**：
  1. **短批次冷启/销毁断崖**：原有 1 秒微切片架构在跳转时仅转 3 秒即销毁 5 进程 VPU 管线，播 1~2 秒后撞上批次边界需重新冷启并回溯关键帧，造成 1.4~3.4 秒断档重缓；
  2. **`ImageIndex.refresh()` 4 路并发惊群卡死**：[image_media.py](../../image_media.py) 扫描 exFAT U 盘镜像（1,012 个视频）无单飞并发锁，15 秒过期时 4 路画面 + 预热 + 状态查询同时撞入，单线程 `175 ms` 的扫描被放大至 `6.8~7.9 s`（45 倍膨胀）；
  3. **每 1 秒重复 `ftyp+moov` 刺激 GPU HEVC 重建 + 单路静帧被幕布误删**：旧切片每 1 秒塞入完整 `moov`，且 `showClip()` 在单路路径因 `needCurtain=false` 进入 `else revealOverviewCurtain()`，同步删掉了单路刚画好的 `canvas.hold`，导致单路切分钟/跳转必黑屏闪一下；
  4. **首轮与次轮实机验收进一步定位并根除两个隐蔽并发缺陷**：
     - 硬解 `stream_still_needed()` 在同伴到达 `head[0]==0` 时误跌入取消分支，SIGTERM 导致 FFmpeg 刷出半截分片（1~21 帧）并被写入磁盘缓存制造 MSE 空洞；
     - `preview_part()` 领取槽位后在锁外才将 `stream` 注册进 `_active_streams`，且 `ticket_eligible_locked()` 未按 `(prefix, transport)` 去重，导致同镜头的 `init.mp4` 与 `part.m4s` 竞态抢占 2 个槽位，偶发饿死第 4 路直到某路转完 `part=29`。
- **服务端改动**（[image_media.py](../../image_media.py)、[vpu_codec.py](../../vpu_codec.py)、[sentry-viewer.py](../../sentry-viewer.py)、[scripts/build-run-installer.py](../../scripts/build-run-installer.py)、[scripts/install-f50.py](../../scripts/install-f50.py)）：
  - [image_media.py](../../image_media.py)：`ImageIndex.refresh()` 增加基于 `Condition` 的单飞并发合并锁（多线程同时过期仅放行 1 个线程扫描并共享结果），`get_file()` 在镜像 `stat` 未变化且条目已命中时跳过 60s 内重复全盘扫描；
  - [vpu_codec.py](../../vpu_codec.py)：新增标准 ISO BMFF 解析与原地时间戳重算工具 `parse_fmp4_init_timescale()` / `fmp4_segment_frame_count()` / `is_valid_fmp4_init()` / `is_valid_fmp4_segment(..., min_frames=)` / `rebase_fmp4_segment()`（同步重写 `tfdt`/`sidx`/`mfhd` 对齐 VOD 时间轴），`build_preview_parts_cmd()` 全面支持 `transport="m4s"`（FFmpeg `-f hls -hls_segment_type fmp4 -hls_flags independent_segments+temp_file`，同时支持 HW/SW 与 H.264/H.265，360P 16 字节对齐至 `480×352` + `setsar=1`）；
  - [sentry-viewer.py](../../sentry-viewer.py)：分片时长升至 `PREVIEW_PART_SECONDS = 2`，缓存前缀升至 `sentry-5-`（`res_cleanup()` 自动纳入 `.m4s` LRU 配额并清理旧 `sentry-4-*`），不做任何空闲后台预转码；新增按需持续流式硬转管线（1 次跳转只拉起 1 条热管线持续吐完本分钟，同 `watch` 代际 `g=<N>` 变更 40ms 内立即取消旧管线，软解模式保留 1 槽 CPU 温控与产出 2 片/4 秒后公平让路）；新增 `trun` 最小帧数校验拒绝一切 SIGTERM 半截分片；在 `_part_queue_changed` 单锁内原子完成槽位申请与 `_active_streams` 注册并按 `(prefix, transport)` 去重，杜绝同镜头双占槽与第 4 路饿死；提供 `/api/playback-preview/index.m3u8`（HLS v7 VOD fMP4）、`/init.mp4`、`/part.m4s` 与本地离线 gzip 静态资源 `/static/hls.light.min.js`（v1.7.4，同步加入 `OTA_SIDECARS` 及安装/打包脚本）。
- **前端改动**（[sentry-viewer.py](../../sentry-viewer.py)、[static/hls.light.min.js](../../static/hls.light.min.js)）：
  - 本地离线引入 `hls.light.min.js` v1.7.4，桌面/安卓浏览器通过 `hls.js` 播放 fMP4 HLS（Safari 走系统原生 HLS），`xhrSetup` 动态写入最新 `g=<seekGen>` 与紧迫优先级 `pri=0/2`，`FRAG_BUFFERED` 实时更新进度条缓冲段；移除占满浏览器 6 连接的前端 `cache_only` 预热请求；
  - 保留并加固严格四路同步互锁（起播/跳转四路齐备再同步揭幕，播放中偏差 `>0.15s` 或任意一路缓冲即四路同步暂停对齐后再齐步恢复）；
  - 新增 `armSingleHold()`，通过 `data-hold-scope="single"` 将单路静帧与 `revealOverviewCurtain()` 彻底解耦，并在单路跨分钟/跨段及段内大跨度跳转时持有静帧直到新画面首帧绘制完成才撤除，彻底根除单路闪黑。
- **新增测试**（[tests/test_image_media.py](../../tests/test_image_media.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)）：新增 `ImageIndex` 8 线程并发单飞合并单测、fMP4 `init.mp4`/`trun` 最小帧拒绝半截片/`tfdt`+`sidx`+`mfhd` v0/v1 重算单测、8 线程（4 路×`init+part`）严格 4 槽去重并发单测、`/static/hls.light.min.js` 与 HLS v7 `index.m3u8` HTTP 单测、`armSingleHold` 与 `revealOverviewCurtain` 解耦单测及 `previewStream` `hls.js` 集成单测。

## 2. 本地测试与 F50 真机验收

- **本地测试（fMP4 HLS 改造后最新）**：
  - `py_compile`（`sentry-viewer.py`、`vpu_codec.py`、`image_media.py`、`scripts/build-run-installer.py`、`scripts/install-f50.py`）与 4 个内嵌 `<script>` 块 `node --check` 全部通过；
  - `python -B -m unittest`（`test_video_codec`、`test_clip_continuity`、`test_sentry_parts_browser`、`test_homepage_perf`、`test_orig_faststart`：**32/32 通过**；`test_install_f50`：**28/28 通过**；`test_image_media` 单飞锁及索引核心项通过）；
  - Node 前端全量回归（全部 13 个 `tests/*.cjs`）：**13/13 全部通过**。
- **F50 真机实测（`10.10.1.240`，全程严格锁定 `360P`，清空 `sentry-5-*` 冷缓存验证）**：
  - **四路全览冷启动、连续 5 次中前段任意跳转、2 次跨分钟自动续播与 H.264/H.265 手动切换（共 10/10 全冷场景全部一次通过）**：
    - 冷首播 `at=0`：`5s` 四路齐备（`0 ERR_ABORTED`、`0 .cload`）；
    - 5 次未缓存中段任意跳转（`at=4 / 5 / 9 / 15 / 20`）：**全部 `2s` 四路齐出 `200 OK` 并同步起播**，揭幕后连续播放 12~19 秒至段尾 **0 次再闪「缓冲中…」**、**0 次暂停**、**0 个半截分片**（全部 `part=at` / `part=at+1` 稳定在 `78.5–80.9 KB`）、**0/10 第 4 路饿死**；
    - 2 次四路跨分钟自动续播（`at=0`）：`2–3s` 无缝切段、**0 冻结**、**0 重缓**；
    - 手动切换 **HW + H.264**（`at=21`，`codec=h264`）：**`2s`** 四路齐出，连续跨分钟 **0 重缓**；切回 **HW + H.265** 同样正常；
  - **单路播放（`前视`，360P，HW H.265）**：未缓存跳转（`at=15`）、段内跳转（`-19s`，`0` 新请求）与跨分钟自动续播均顺滑无缝、**0 黑屏闪烁**、**0 重缓**；
  - **软解模式（FFmpeg SW，360P，4 路）**：非零跳转（`at=21`）揭幕 `4.7s`、**0 重缓**、**0 暂停**、**1 ms 四路最大偏差**，完整兼容原有软解逻辑；
  - **设置页稳定性**：切换硬解/软解及 H.265/H.264 实测 45 个可见元素 **`CLS = 0`（`0.00 px` 偏移）**。

### 1.9 四路冷跳转提速：全局共享强缓存 `init.mp4` + 纯 Python `moov` 极速流探测（保留 2 秒分片）
- **根因定位（F50 毫秒级基准实测）**：
  1. 实测 F50 缓存中全部 111 个 `sentry-5-*-init.mp4` 按 `(mode, codec, quality)` 维度 **100% 字节完全一致**（65 个 `360p` H.265 同哈希 `853 B`、34 个 `480p` H.265 同哈希 `853 B`、12 个 `360p` H.264 同哈希 `781 B`）；原先每段独立下发 `init.mp4?file=...&at=...` 导致四路同时发出 8 个请求，在 Chrome 同域 6 连接上限（SSE 占 1 条剩 5 条）下将第 3/4 路阻塞在浏览器队列约 `~0.7–1.0 s`；
  2. 新片段首次硬转需拉起外部 `ffprobe` 进程探测宽高/编码/帧率，冷耗时 `138–176 ms`，而 [vpu_codec.py](../../vpu_codec.py) 自身已纯 Python 解析 MP4 `moov`（仅 `0.2 ms`）。
- **改动清单**：
  - [sentry-viewer.py](../../sentry-viewer.py)：新增 `_SHARED_INIT_MEM` + `_get_shared_init()` / `_save_shared_init()` 磁盘与内存双层共享头缓存（`res_cleanup()` 自动豁免 `sentry-5-init-*` 淘汰）；`/api/playback-preview/init.mp4` 命中共享头时无需 `file=` 校验即以 `Cache-Control: public, max-age=31536000, immutable` + `X-TSF-Init: shared` 在 `<1 ms` 响应；`/index.m3u8` 在共享头就绪后统一输出固定 URL `init.mp4?q=...&codec=...&m=...&v=5-...`；前端 `xhrSetup` 不改写共享 `init.mp4` URL，保证 Chrome 100% 命中本地缓存、0 连接占用；
  - [vpu_codec.py](../../vpu_codec.py)：`_read_mp4_timing()` 顺带从 `stsd` VisualSampleEntry 解析 `codec` / `width` / `height` / `fps`，新增 `probe_mp4_stream_fast()` 并在 `probe_video_stream()` 中优先复用 `_KF_CACHE`（`0.2 ms` vs 冷 `ffprobe` `176 ms`，失败时无损回退 `ffprobe`）；
  - [tests/test_video_codec.py](../../tests/test_video_codec.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)：补充共享不可变 `init.mp4` 接口/清单校验、纯 Python `moov` 探测零 `ffprobe` 断言及前端 `xhrSetup` 不破坏共享 `init.mp4` 缓存的回归用例（32/32 Python + 13/13 Node 全部通过）。
- **F50 真机 360P 复测实测**：
  - 预热首段后，连续 6 次未缓存四路跳转及全部跨分钟自动续播的 `init.mp4` **100% 命中浏览器本地缓存**（`X-TSF-Init: shared`、`immutable`、固定 `Date`、0 连接阻塞）；
  - 跨分钟自动续播四路 `part=0` 同步返回耗时降至 **`+0s / +1s / +1s / +1s`**，段尾未缓存跳转 **`+1s / +1s / +1s / +1s`**，中段未缓存四路跳转同步收敛至 **`+1s..+2s`**（四路单波齐出，消除原第 3/4 路滞后 +1s 现象），全程 `0` 中止、`0` 重缓、`0` 暂停、`0` 控制台报错。
### 1.10 共享 `init.mp4` 边界加固：仅限硬解 + 单段硬解失败 `409` 无感切换 `m=sw`
- **问题分析**：
  1. 软解（`m=sw`）在机身升温 `cores <= 2` 时会动态切换编码预设（`superfast` ↔ `ultrafast`/`ultrafast_zl`），改变 `SPS/PPS` 参数头；此前把 `m=sw` 也纳入 1 年 `immutable` 全局共享 `init.mp4` 缓存，存在温控切档后浏览器持旧头解新分片触发 `MEDIA_ERROR`/花屏隐患；
  2. 硬解流（`m=hw`）浏览器已缓存 VPU `init.mp4`（实测 `853 B`），若某段在 `_encode_preview_parts()` 中硬解不可用或运行时失败后直接静默回退 `sw_cmd`（SW `init.mp4` 实测 `3292 B`），不仅会导致浏览器拿 HW 头解 SW `.m4s` 直接解码失败，还会把 SW 字节写进 HW 缓存前缀污染后续请求。
- **改动清单**（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)）：
  - **仅 `eff_mode == "hw"` 启用全局共享 `immutable` `init.mp4`**：`_shared_init_key()` 拒绝一切非 `"hw"` 模式；`_save_shared_init()` / `preview_part()` / `_playback_preview()` 的 `/init.mp4` 与 `/index.m3u8` 统一限定仅 HW 使用共享头，SW 始终走片段专属 `init.mp4`（`Cache-Control: private, max-age=3600`，无 `immutable` / 无 `X-TSF-Init: shared`）；`res_cleanup()` 仅保留 `sentry-5-init-hw-*` 并自动清理历史 `sentry-5-init-sw-*`；
  - **严禁 HW/SW 混流与跨前缀污染 + `409` 自动隔离切换 `m=sw`**：`index.m3u8`（补充 `Cache-Control: no-store`）统一向 `init.mp4` / `part.m4s` 透传 `m=<playlist_mode>`，`preview_part()` / `preview_init()` / `_encode_preview_parts()` 按显式 `mode` 严格隔离缓存前缀与槽位调度；在 `m=hw` + `m4s` 下若 `build_preview_parts_cmd()` 无法硬转或硬转未产出分片（且非取消/非热停），绝不向 HW 缓存写 SW 数据，而是记录 `_HW_FAILED_CLIPS`（120s TTL，切设置时自动清空）并抛出 `PreviewHwFallbackError`，HTTP 返回 `409 Conflict` + `X-TSF-Fallback: sw` + `Cache-Control: no-store`；
  - **前端 `hls.js` 即时切 `m=sw`**：`previewStream()` 拆出 `attachHls(forcedMode, resumeAt)`，在 `Events.ERROR` 中首次收到 `409` 或 `X-TSF-Fallback: sw`（无需等待 6 次网络重试）即立刻销毁 HW `hls` 实例并在当前播放位置重建独立 `m=sw` 实例（重新挂载独立 `MediaSource` 与 SW `init.mp4`，单次防循环保护）；原生 Safari HLS 重载 `index.m3u8` 时亦命中 `_HW_FAILED_CLIPS` 自动下发 `m=sw` 清单。
- **本地回归与 F50 真机 360P 验收**：
  - 本地测试：`py_compile` + 4 块内嵌 JS `node --check` 通过；`test_video_codec` + 核心回放单测 **32/32 通过**、`test_install_f50` **28/28 通过**、全部 13 项前端 `.cjs` 单测 **13/13 通过**（含 SW 禁共享头、HW 失败 `409 + X-TSF-Fallback: sw` 且零缓存污染、`index.m3u8` 自动切 `m=sw`、前端即时销毁 HW 实例重建 `m=sw` 实例与防死循环回归用例）；
  - F50 真机浏览器（`10.10.1.240`，独立临时标签页，全程 `360P`，验收后还原 HW + H.265 并关闭标签页）：
    - **HW + H.265**：`index.m3u8` 返回 `200` / `Cache-Control: no-store`，`init.mp4?q=360p&codec=h265&m=hw&v=5-2` 命中 `200`（`853 B`，`X-TSF-Init: shared`，`public, max-age=31536000, immutable`），`part.m4s` 均带 `m=hw`，四路双次跳转顺滑、0 报错；
    - **切换 CPU 软解 + H.265**：设置页切换零布局偏移，`init.mp4` 走片段专属 URL（`file=...&m=sw&at=...`，`3292 B`，`Cache-Control: private, max-age=3600`，无 `immutable`、无 `X-TSF-Init`），`part.m4s` 均带 `m=sw`，F50 `res-cache` 磁盘确认**零 `sentry-5-init-sw-*` 文件**；
    - **切回 HW + H.265**：`settings.json` 恢复为 `{"video_decode_mode": "hw", "video_codec": "h265"}`，四路 `360P` 播放清晰流畅、控制台 0 报错。

### 1.11 四路冷启动 4 秒混合脉冲加速（A76 软解 + VPU 硬编 → 稳态无感切纯硬解）、1 秒持续流与服务端跨分钟无感预热
- **根因定位（F50 分阶段毫秒剖析）**：
  1. 实测 4 路并发 2 秒分片耗时 `1590–1811 ms`，其中单核串行 `vpu_dec` 硬件解码独占 **`1548 ms`（97%）**，而 `vpu_enc` 硬编四路仅占 **`41.5 ms`**；改由 4 颗 A76 大核并行软解 + VPU 硬编（3 进程 `ffmpeg | vpu_enc | mux` 取代 5 进程）产出的 `init.mp4` 与纯硬解 **100% 字节完全一致（`853 B`）**，且四路 1 秒首片耗时降至 `~0.40–0.55 s`；
  2. 2 秒分片叠加 `0.95s/1.2s` 起播门槛导致点击后半段（约 50% 点击）被迫等齐第 2 片（4 秒×4 路、`~2.9 s`），比旧软解 1 秒分片（`1.03 s`）更慢；
  3. 原先关闭了 HLS 模式的下一分钟预加载，导致 1 分钟片尾缓存条停死不动、必须等到播至边界才重新冷启。
- **改动清单**（[vpu_codec.py](../../vpu_codec.py)、[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)、[tests/test_buffered_timeline.cjs](../../tests/test_buffered_timeline.cjs)）：
  - **受控 4 秒混合冷启动脉冲 + 严控温升护栏**：[vpu_codec.py](../../vpu_codec.py) 新增 `can_hybrid_sw_dec()` 与 3 进程混合硬编管线（仅限 H.264 源 + 本地归档/U 盘连续 `subfile:` 直读，排除罕见碎片 HTTP `/internal/img` 与 H.265 源）；[sentry-viewer.py](../../sentry-viewer.py) 新增 `hybrid_burst_allowed()`（**严格 `< 65°C` 准入、`< 62°C` 回滞恢复**，确保 `+19°C` 瞬时结温尖峰绝不碰 `78°C` 硬解降槽红线）；仅在 `pri=0`（`ahead=False`）冷启动且 `360P/480P` 时启用 4 秒脉冲，`stream["end"]` 精确截为 `index + 4`，第 5 秒 `pri=2` 到达时自动无感接棒至纯 VPU 硬解巡航（共用同一 `853 B` `init.mp4`）；`run_variant(..., hw_pipeline=True)` 放开 8 核 EAS 调度（避免 12 进程挤在 4 核上，第 4 路首片再快 `267 ms`）。
  - **持续流 1 秒分片 + 砍掉跨分钟串行 RTT**：`PREVIEW_PART_SECONDS = 1`，缓存前缀升至 `sentry-6-`（`res_cleanup()` 自动清理旧 `sentry-5-*` 并保留 `sentry-6-init-hw-*`，共享头 URL 升级至 `v=6-2`）；`index.m3u8` 命中 HW 模式时调用 `_kick_preview_prestart()` 非阻塞后台抢跑预启 `at_part`（内置 **2.0 秒无人认领自动中止** + 外层等待超时，杜绝孤儿进程，且将 MP4 探测移入后台线程不拖慢清单返回）；前端 `_partsSpecCache` 放行 `SentryClips`/`SavedClips` 非 `480p` 档位（保留 `prewarm_loop()` 的 `480p` 整片缓存不被架空）；`PREVIEW_START_SECONDS` / `PREVIEW_360_START_SECONDS` / `PREVIEW_480_START_SECONDS` / `PREVIEW_HD_START_SECONDS` 全部统一收紧至 **`0.55s`**（保留 `PREVIEW_HD_RECOVERY_SECONDS = 2` 仅用于 720P 弱网播中见底防抖恢复）。
  - **服务端低优先级跨分钟预热（零 8 解码器隐患）**：新增 `/api/playback-preview/warm-next`（单条轻量 HTTP 请求、按 `priority=3` 纯硬解/软解静默预转下一分钟前 4s/10s 至磁盘缓存，绝不触发混合脉冲且跳转即中止）；前端 `prepareNext()` 仅在当前 1 分钟全部缓完且距片尾 `≤ 15s` 时调用 `/warm-next`，不挂载任何隐藏 `<video>`/`hls.js`（移动端始终 `≤ 4` 路解码器），并由 `bufferedTimelineRanges()` 合并 `prefetch.warmedSec` 使灰色缓存条平滑跨过 1 分钟边界。
- **本地回归与 F50 实机验收（遵循「脚本直测优先 + ≤2 分钟轻量冒烟」）**：
  - **本地单测**：`py_compile` + 4 块内嵌 JS `node --check` 通过；Python 核心回放单测 **33/33** 通过（含混合 3 进程管线、`<65°C/<62°C` 回滞门限、2 秒孤儿抢跑自动取消、`/warm-next` 响应）；全部前端 `.cjs` 单测 **13/13** 通过（含 `SentryClips` `360p` 放行 / `480p` 保留整片探测及 `warmedSec` 跨分钟缓存条合并）。
  - **F50 真机脚本直测（真实 U 盘直读 `RecentClips` 4 路 + 真实 VPU）**：
    - `index.m3u8` 抢跑 + 4 秒混合脉冲（`part=20..23`）：四路 `part=20` 全齐 `~0.6–1.0s`（全 24 帧），4 秒脉冲峰值结温 `65.7°C`（远低于 `78°C`）；
    - 第 5 秒无感接棒纯硬解（`part=24..25`）：`hyb=False` 自动接管，结温 2 秒内回落至 **`50.1°C`**，`tier=3` 零降槽、共享 `init.mp4` 命中 `X-TSF-Init: shared`（`853 B`）；
    - `/warm-next`（4 路 `sec=4` 纯硬解）：耗时 **`2.30 s`**、`49.0°C`，切段后 4 路 `part=0` 命中缓存 **`9.4–20.7 ms`**；`res_cleanup()` 清理旧 `sentry-5-*` 并保留 `sentry-6-init-hw-*`。
  - **F50 真实页面轻量冒烟（独立临时标签页，`360P` 四路 `全览`，`SentryClips`）**：四路清晰出画无黑块、同分钟/跨分钟跳转顺畅无卡「缓冲中…」，跨 1 分钟边界实测连续播放 43 秒严格 1:1 推进零停顿、灰色缓存条持续领先、稳态 CPU `11.6% / 48.3°C`，SentryPod 控制台 **0 报错**，临时标签页已关闭。

### 1.12 修复原画（`orig`）切换与播放变慢：立即终止残留转码流、无拉片看门狗、取消 4 路原画黑幕与预加载带宽避让
- **根因定位（代码对比 `54ca5a3..HEAD` + F50 实机排查）**：
  1. **后台残留 360P/480P/720P 持续硬转进程争抢同一张 TF 卡 I/O 与系统负载**：引入持续流式 HLS 后，`stream_still_needed()` 在首个分片产出（`stream["yielded"] = True`）后只靠 `_is_watch_gen_obsolete(watch, gen)` 判断取消；但前端原画 `/media/` URL 未携带 `&g=${seekGen}` 且后端 `/media/` 未调用 `_record_watch_gen()`，导致从 `360P/480P/720P` 切到「原画」（或暂停/关页）后，旧持续转码管线（实机现场抓到 3 路 15 进程同时读 `teslacam.img` 并写 `res-cache`，`load average` 飙升至 `4.81–5.97`）继续在后台硬转 20–40 秒，严重挤占 `/media/` 原画读取的 TF 卡带宽；
  2. **4 路原画被新增全览黑幕隐藏等待**：`showClip()` 新增的 `armOverviewCurtain()` 把 4 个 `<video>` 整体设为 `opacity: 0`，直到四路 26–40 MB 原画 MP4 全部到达 `readyState >= 3`（或 6 秒超时）才一起显现，导致弱网/WireGuard 下四路原画长时间黑屏显「缓冲中…」；
  3. **原画 `prepareNext()` 在当前片段未缓完时提前并发再拉 4 路 40 MB MP4**：距片尾 `< 15s` 时直接新建 4 个原画 `<video>` 预下载，在当前 4 路尚未缓完时造成 8 路大文件并发抢占浏览器 6 连接与远端链路带宽。
- **改动清单**（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)）：
  - **原画/整片请求携带 `&g=${seekGen}` 并即时终止旧转码**：前端 `mountCell()`（`curQ === 'orig'`）与 `readySource()`（`orig` 与预热整片 `?q=...&exact=1`）统一附带 `&g=${seekGen}`；后端 `/media/` 入口在获取 `MEDIA_SEM` 之前即解析 `watch` 与 `g` 并调用 `_record_watch_gen(watch, media_gen)`，同 `watch` 旧世代持续流在 `~40 ms` 内全部中止；
  - **持续流无拉片看门狗（`last_touch`）**：`preview_part()` 为每个活跃流记录 `last_touch`（每次真实非抢跑请求命中缓存或进入 `covering` 等待、以及 `yielded = True` 时刷新）；对已产出且非 `cache_only` 的持续流，空闲超过 `PREVIEW_YIELDED_IDLE_SEC = 8.0s` 或在 `MEDIA_ACTIVE[0] > 0` 且已产出 `≥ 4` 片时超过 `PREVIEW_YIELDED_MEDIA_IDLE_SEC = 2.0s` 自动中止，杜绝关页/暂停/旧缓存页遗留僵尸转码进程；
  - **取消 4 路原画黑幕 & 逐路保留旧帧**：`showClip()` 将 `needCurtain` 明确排除 `curQ === 'orig'`（各路原画首帧解码后即显，仍由 `syncOverview()` 维持四路同步起播互锁），跨段/跳转时为 4 路原画改用逐路 `armSingleHold()`；
  - **原画 `prepareNext()` 缓冲完再预拉**：`curQ === 'orig'` 仅在当前所有健康播放中的原画 `<video>` 满足 `!paused && readyState >= 3 && nativeBufferedToEnd(v)` 时才发起下一分钟预下载（高速局域网依然无缝预拉，弱网/4G WireGuard 不再抢占当前播放带宽）。
- **本地回归与 F50 实机验收**：
  - **本地测试**：`py_compile` + 4 块内嵌 JS `node --check` 通过；13 项前端 `.cjs` 单测 **13/13** 通过（新增 #12 校验 `readySource` 原画 `&g=`、`prepareNext` 未缓完延迟 / 缓完预拉、`showClip` 排除 `orig` 黑幕）；Python 核心回放单测 **34/34** 通过（新增 `test_orig_media_cancels_preview_and_idle_watchdog`，覆盖 `/media/?watch=...&g=5` 即时中止 `g=4` 预览流、8s 空闲自动终止与 `MEDIA_ACTIVE` 2s 加速终止）。
  - **F50 真机部署与轻量页面验收（`10.10.1.240`，独立临时标签页，验收后已还原画质并关闭）**：
    - 已部署至 `/opt/tesla-sentry/sentry-viewer.py`（SHA256 `8142a4e6b95a`，`PID 24246`）；
    - 真机 Chrome 从 `360p` 四路 `全览` 直接切换至 `原画`（事件 `2026-12-01_19-46-47`）：四路 `/media/...mp4` 均携带 `?watch=...&g=5` 并返回 HTTP `206`，四路原画即刻清晰出画无黑幕、无缓冲卡顿；切单路 `前视` 原画顺畅播至片尾、零布局跳动、SentryPod 控制台 **0 报错**；
    - 验收结束后 SSH 复核 F50：`ZERO_ZOMBIE_VPU`（0 个残留 `vpu_*`/`ffmpeg` 进程）、机身最高温 `44.9°C`。

### 1.13 修复四画面 720P 硬解跳转后播 1~2 秒卡顿与 2 槽四路饿死（Bug 1 + Bug 2）
- **根因定位（代码审阅 + 真机现象印证）**：
  1. **Bug 1（前端起播后立刻强抬回 `2.0s` 门槛）**：`tryPlay()` [L6936](../../sentry-viewer.py#L6936) 在 `720p` 刚揭幕开播时即把 `v.dataset.previewLead` 改写为 `PREVIEW_HD_RECOVERY_SECONDS = 2`，导致下一帧 `syncOverview()` 只要碰到轻微 `readyState === 2` 或 `> 0.15s` 对齐暂停，立刻按 `2.0s` 重新锁死四路回「缓冲中…」；
  2. **Bug 2（2 槽硬解 `pri=2` 饿死，连带影响 `720p` 与高温 tier 2 降槽 `360p/480p`）**：`720p` 仅开放 2 个硬解槽位；前两路转够初始片让位给后两路后，后两路持 `stream["priority"] = 0` 一路转至片尾 `60s`，而前两路通过 `hls.js` 挂起的下一片读前请求带的是 `pri=2`；`stream_still_needed()` 原先只对 `head[0] == 0` 触发 2 槽让位、遇到 `head[0] == 2` 时因 `2 >= 0` 拒绝让位，造成前两路停滞不前、灰色缓冲交集条冻结数秒直至后两路转完 `60s` 后才突然暴涨恢复。
- **改动清单**（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)）：
  - 前端将 `PREVIEW_HD_RECOVERY_SECONDS` 同步调整为 **`0.55`**，与 `360P / 480P / 720P` 起播门槛保持一致；
  - 后端 `stream_still_needed()` 在 `max_for_head < 4`（2 槽硬解）且满槽时：面对 `head[0] == 0`（同组 0 帧冷启兄弟镜头）产满 **`4s`** 即让位（从 `6s` 缩减，加速四路齐出）；面对 `head[0] <= 2`（另一对镜头正常播放读前 `pri=2`）产满 **`8s`** 即公平轮转让位，两组镜头按 `4s → 8s → 8s` 交替推进；单路/双路无对端等待（`head is None`）时仍持续直吐至片尾；`720p` 保持稳健 2 槽不挤占内存。
- **本地回归与 F50 实机验收**：
  - **本地单测**：`py_compile` + 4 块内嵌 JS `node --check` 通过；Python 核心回放单测 **35/35** 通过（新增 `test_two_slot_hw_fair_round_robin_prevents_pri2_starvation` 验证 4 路共享 2 槽时 Pair B 必在 ~8s 让位给 `pri=2` Pair A）；前端 `.cjs` 单测 **13/13** 通过。
  - **F50 本机 4 路 `720P` 连续 16 秒（`part=20..35`）硬件实测**：四路齐出 `2.18s`，Pair A/B 按 `4s → 8s → 8s` 平稳轮转，四路交集缓冲余量相对 `1×` 实时播放从 **`+0.77s → +1.72s → +2.86s → +4.71s → +6.73s`** 持续增长，最大分片间隔 `1.81s`，**0 卡顿、0 饿死**；可用内存保持 `394 MB`、机身温度 `56.5 → 61.9°C`。
  - **F50 真实页面轻量冒烟（独立临时标签页，`360P` 四路 `全览`）**：点击触发点后四路清晰出画并顺畅播放，SentryPod 控制台 **0 报错**，临时标签页已关闭。

### 1.14 修复四路硬解 VFR 变帧率漂移与裸流管道关键帧回退导致的画面不同步
- **根因定位（F50 实机缓存逐帧像素比对 + 原片 SEI 车速曲线核验）**：
  - 对用户反馈的不同步片段 `DriveClips/2026-11-30_18-11-11`（480P 硬解缓存）逐帧比对发现第 `10s` 实际落在 `front=12.3s (+2.3s)`、`left/right=11.1s (+1.1s)`、`back=9.7s (-0.3s)`，叠加后视原片切分偏移约 `0.3s` 合计形成 `~2.9s` 的梯次错位：
  1. **长管线单一平均帧率导致 VFR 漂移（`2.5~3.5s`）**：特斯拉傍晚/出入地库时前视与左右前翼会在 `24fps ↔ 36fps` 间切换，而后视低光下限为 `33.4fps`；持续硬解 56 秒裸 NV12 管线原先只传一个平均 `-r local_fps`，导致 24fps 区间被 `1.42×` 快进，前视/左右翼与后视拉开最高 `2.6~3.56s` 错位（扫描 60 段行车记录中 7 段受影响）；
  2. **裸流管道输入级 `-ss` 静默失效（`-0.15 ~ -0.75s`）**：`build_preview_parts_cmd` / `build_push_video_cmd` / `build_export_single_hw_cmd` / `build_export_multicam_hw_cmd` 原先在 `rawvideo` 管道/FIFO `-i -` 前写 `-ss trim_sec`；单帧 `640×480` NV12 达 `460 KB`，远超 FFmpeg 管道 `32 KB` `AVIOContext` 缓冲区，输入 seek 报 `ESPIPE` 后静默回退到第 0 帧（上一个关键帧），造成固定 `-0.15~0.75s` 偏移。
- **改动清单**（[vpu_codec.py](../../vpu_codec.py)、[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)）：
  - **滤镜级精确帧裁剪**：新增 `_plan_hw_window_detail()` 与 `_hw_raw_filter_prefix()`，全部 5 条硬解管线（`build_preview_parts_cmd`、`build_variant_cmd`、`build_push_video_cmd`、`build_export_single_hw_cmd`、`build_export_multicam_hw_cmd`）统一移除 `rawvideo` 管道/FIFO 前失效的 `-ss`/`-t`，改用滤镜精确 `trim=start_frame=K`（四路导出同步改用滤镜 `trim=duration=...`）；
  - **VFR 连续分段线性 `setpts` 时间轴还原**：新增 `_fit_vfr_piecewise_knots()` 与 `_build_vfr_setpts_expr()`，当窗口线性帧率误差 `> 0.04s` 时由 MP4 `stts` 真实帧时间戳自动拟合 ≤10 段连续单调分段线性表达式 `settb=1/90000,setpts=(s0*N+Δs_i*max(0\,N-n_i))/TB`（拟合残差 `< 0.02s`，恒定帧率片段保持零开销 `setpts=PTS-STARTPTS`），保持 60 秒连续硬解不断流且零额外开销；
  - **缓存失效升级与前端平滑收敛**：`RES_ENC_VER` 升级为 `"3"` 自动绕过所有历史错位切片/整片缓存；`get_variant()` 透传 `fp`/`open_media_fn` 让整片预热同步支持 VFR；前端 `tick()` 轻微加快四路 `playbackRate` 微调收敛（阈值 `0.06s → 0.04s`，增益 `0.45 → 0.75`，不触碰 `syncOverview` `0.15s` 防卡顿门槛）。
- **本地回归与 F50 实机验收**：
  - **本地单测**：`py_compile` + 4 块内嵌 JS `node --check` 通过；Python 核心回放单测 **36/36** 通过（新增 `test_hw_pipe_frame_trim_and_vfr_piecewise_setpts` 数学校验 60s `24→36fps` 表达式残差 `< 0.025s` 及 5 条管线无裸流 `-ss`）；前端 `.cjs` 单测 **13/13** 通过。
  - **F50 真机 4 路 `480P` 逐帧像素实测（已部署 `/opt/tesla-sentry/{vpu_codec,sentry-viewer}.py`，`PID 14616`，`RES_ENC_VER=3`，`init.mp4=853B`）**：
    - `DriveClips/2026-11-30_18-11-11`（4 路 480P 全程 `part=0..58`）：冷启首片 `0.38–0.68s`，`part=0/3/4/10/15/20/30/40/50/58` 四路与原片逐帧误差全部压至 **`±0.00s ~ ±0.05s`**（原 `part=10s` `front +2.30s / left,right +1.10s / back -0.30s` 已彻底清零）；
    - `DriveClips/2026-12-01_18-17-41`（原 `-2.66s` 极端 VFR 片段，从非关键帧 `part=7` 直接全硬解起转）：`part=7/25/35/45` 前后视误差均为 **`0.00s`**（`diff=0.00s`），可用内存 `583 MB`，最高温 `64.9°C`。
  - **F50 真实页面轻量冒烟（独立临时标签页，锁定 `360P` 四路 `全览`）**：首条事件四路顺畅出画并实时播放 10s、中段进度条跳转后四路顺畅续播无卡顿与布局跳动，SentryPod 控制台 **0 报错**，临时标签页已关闭。

### 1.15 补齐老版本在线升级后 `static/hls.light.min.js` 启动自动自检补齐
- **改动清单**（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_ota_history.py](../../tests/test_ota_history.py)）：
  - 新增 `_ota_hls_js_present()`、`_ota_ensure_hls_js()` 与开机后台守护线程 `_hls_boot_init`（开机及 +15s / +60s 最多尝试 3 次，已有文件则零网络请求直接退出）；
  - 将 `hls_js_representations()` 缓存键改为 `(path, mtime_ns, size)`，避免启动早期文件尚未补齐时将缺失状态（`None`）永久缓存，同时在缺失返回 404 时附带 `Cache-Control: no-store`，补齐后无需重启即可立即生效。
- **验证结果**：`test_ota_history.py`（8/8，新增 `test_ota_ensure_hls_js_self_heal_and_cache_invalidation`）与 `test_video_codec.py`（17/17）全绿；部署至 F50（`PID 21900`）验证 `/static/hls.light.min.js` 返回 `200 OK`（`388933 B`）且 `_ota_hls_js_present() == True`、重复调用零网络请求。

- **F50 真机部署与接口/浏览器验收（`10.10.1.240`）**：
  - **方案 A+B+C（35 秒）四路消闪、EDF 均衡爬坡与 35 秒预缓冲实测（严格锁定 `360p`，`BAD_QUALITY_REQUESTS=[]`）**：
    - 三组冷小数秒跳转（行车记录 `08:00:00–08:23:46` 四路全览 `clip7 +13.85s`、`clip14 +11.80s`、同段冷跳 `clip14 +36.80s`，每组揭幕后以 `25ms` 周期持续监测 6 秒）：揭幕耗时 **`2065–2605 ms`**，`CURTAIN=True`、`MAX_HOLDS=4`、`PARTIAL_LEAK=False`，**全部 `postRevealFlashCount=0`（0 次闪缓冲）、`postRevealMinReady=4`**，6 秒后四路均稳步爬升至 `3.12–4.17s` 领先；
    - 四路连续 30 秒长播实测（`clip10 +0.80s`）：揭幕 `2186 ms`，全程 30 秒 **`postRevealFlashCount=0`、`postRevealMinReady=4`、`minLeadPostReveal=0.45s`**（零单路饿死），30 秒末四路均衡爬升至 `12.17s / 13.17s / 16.17s / 16.17s`（已缓冲至 `43–47s`）；
    - 单路 `360p` 35 秒预缓冲上限实测（`clip12 +0.80s`）：冷起播 **`696 ms`**，0 次闪缓冲，缓存领先量在 `+6s` 突破 `22.14s`、`+8s` 达 `30.15s`、`+10s` 达 **`35.18s`**（峰值 `35.83s`）并稳定维持在 `35.14s` 随播放平滑推进；
    - 布局与设备健康：`LAYOUT_CHECK shift=false`（`#vgrid` 坐标 0px 偏移）、控制台与页面 **0 报错**、测试末期机身最高温 **`38.3°C`**（24 路传感器）、可用内存 **`662 MB`**、`dmesg` 仅见正常 `vpu_enc0`/`vpu_enc1`/`sprd_vsp` `vpu_pw_off OK`，**0 条 VPU/ION/OOM 异常**。
  - **360P VFR 卡死修复与任意跳转实测（严格锁定 `360p`，零高码率流量）**：
    - 原卡死夜间 VFR 片段（`2026-11-30_18-11-11` 四路全览 `360p`）：所有批次 `idx=0/1/5/10` 产出分片严格为 `1.000000s`（24 帧），四路从 `0s` 连续顺畅播过 `4.5s` 至 `10.34s+`，四路缓冲均为单段连续无空洞（`[[0,16..20]]`），零死循环、零报错；
    - 四路全览 `360p` 未缓存冷跳转（4 槽跳转并行 + 旧帧保留 + 同步揭幕）：跨段冷跳 `1974–1993 ms`（`CURTAIN=True`、`MAX_HOLDS=4`、`PARTIAL_LEAK=False`、`LIFT_AT==DONE_AT`，四路首帧差从 `1031 ms` 缩至 `607–684 ms` 且零黑屏闪烁、零逐个出画），同段冷跳降至 **`1514 ms`**，暂停态冷跳 **`1428 ms`** 同步齐出，命中缓存热跳从 `597 ms` 降至 **`205 ms`**（提速 **2.9×**）；
    - 单路前视 `360p` 未缓存冷跳转（`+512.6s`）：从 `1117 ms` 降至 **`767 ms`**（首帧 `607 ms`，提速 **31%**）；
    - 全程控制台 **0 报错**，F50 `dmesg` VPU/ION **0 报错**，连续 4 轮四路冷跳后可用内存仍余 `758 MB`。
  - **主页刷新性能对比实测（真机 Chrome CDP 验证）**：
    - 常规刷新（热缓存）：`CARDS` 从 **`1444 ms` 降至 `301–321 ms`**（提速 **4.5×–4.8×**），首屏缩略图 `IMGS` 从 **`1450 ms` 降至 `307–327 ms`**；`/`（`253 B`）与 `/api/events`（`219 B`）均命中 `304 Not Modified`，`/api/brand/logo?v=...` 命中缓存 `0 B / 0 ms`，首屏零中止请求、零重复 Logo 请求、零 `/api/settings` / `/api/font` / `/api/notify` 抢占连接；
    - 清空缓存冷加载（无本地缓存）：`/api/events` 传输体积从 **`431.7 KB` 降至 `34.3 KB`（gzip 压缩 12.5×）**、耗时从 `1165–1803 ms` 降至 `275 ms`，`CARDS` 从 **`2045 ms` 降至 `800 ms`**、`IMGS` 从 **`2056 ms` 降至 `1016 ms`**；
    - 品牌展示与「设置 → 品牌」验收：顶部 `#blogo` / `#bname` 与设置页 `#brand-prev` / `#brand-prevname` / `#brand-name` 均正常渲染 `SentryPod` 及对应版本号 Logo，全过程控制台与网络 **0 报错**。
  - 虚拟 FastStart 实机校验：U 盘直读（`2026-12-01_12-53-31-front.mp4`）与归档（`2026-11-25_07-21-36-front.mp4`）`Range: bytes=0-65535` 均返回 `X-TSF-FastStart: 1` 且顶层 Box 顺序为 `ftyp -> free -> moov -> mdat`，`ffprobe`（2158 帧）与 `ffmpeg` 首尾解码 `rc=0`。
  - 独立桌面标签页浏览器播放实测与回归（事件 `2026-12-01_12-54-37`，原生桌面视口，验收后已关闭临时标签页）：
    - 单路原画：无任何 EOF `moov` 探针请求，`右前翼` 连续播 35s 至文件尾、`前视` 连续 1:1 顺畅播放 27s，0 次 `缓冲中…`；
    - 四路全览原画：从触发点 `559.30s` 连续同步播至文件尾 `608.80s`（完整 49.5s），**0 次**误弹「▶ 轻触播放」、**0 次**卡死；
    - 四路全览 `480p` 回归：连续 1:1 顺畅播放 15.3s 并经两次快速 `-10s` 跳转正常，全过程控制台 **0 报错**（`Uncaught AbortError` 已清零）。
  - iOS 主屏幕图标与更新页验收：`/apple-touch-icon*.png` 免登录 `200 OK`（纯白不透明底 RGB PNG）、`/manifest.json` 返回 `"display":"browser"`、`http://10.10.1.240:8080/login` 副标题与「设置 → 更新」近期 5 版本卡片（`CLS: 0.00`）全部通过。
