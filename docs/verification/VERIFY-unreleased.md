# 版本验收记录：未发布

- **日期**：2026-12-01
- **变更主题**：对外命名统一、设置 → 更新页近期多版本更新记录展示、iOS Safari 主屏幕图标与 Web App Manifest（`display: browser`）修复、原画播放零拷贝虚拟 FastStart 与缓冲死锁/四路竞态修复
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

## 2. 本地测试与 F50 真机验收

- **本地测试**：
  - `py_compile` 通过；
  - `python -B -m unittest tests.test_orig_faststart tests.test_ota_history tests.test_apple_touch_icon`：**14/14 通过**；
  - `node tests/test_overview_recovery.cjs`、`node tests/test_autoplay_recovery.cjs`、`node tests/test_playback_timeline.cjs`、`node tests/test_buffered_timeline.cjs`、`node tests/test_header_stability.cjs`、`node tests/test_storage_ui.cjs`：**全部通过**；
  - 此前 A 类命名单测（`test_setup_wizard`、`test_ffmpeg_system`、`test_video_codec`、`test_deploy_layer1`）：**43/43 通过**。
- **F50 真机部署与接口/浏览器验收（`10.10.1.240`）**：
  - 虚拟 FastStart 实机校验：U 盘直读（`2026-12-01_12-53-31-front.mp4`）与归档（`2026-11-25_07-21-36-front.mp4`）`Range: bytes=0-65535` 均返回 `X-TSF-FastStart: 1` 且顶层 Box 顺序为 `ftyp -> free -> moov -> mdat`，`ffprobe`（2158 帧）与 `ffmpeg` 首尾解码 `rc=0`。
  - 独立桌面标签页浏览器播放实测与回归（事件 `2026-12-01_12-54-37`，原生桌面视口，验收后已关闭临时标签页）：
    - 单路原画：无任何 EOF `moov` 探针请求，`右前翼` 连续播 35s 至文件尾、`前视` 连续 1:1 顺畅播放 27s，0 次 `缓冲中…`；
    - 四路全览原画：从触发点 `559.30s` 连续同步播至文件尾 `608.80s`（完整 49.5s），**0 次**误弹「▶ 轻触播放」、**0 次**卡死；
    - 四路全览 `480p` 回归：连续 1:1 顺畅播放 15.3s 并经两次快速 `-10s` 跳转正常，全过程控制台 **0 报错**（`Uncaught AbortError` 已清零）。
  - iOS 主屏幕图标与更新页验收：`/apple-touch-icon*.png` 免登录 `200 OK`（纯白不透明底 RGB PNG）、`/manifest.json` 返回 `"display":"browser"`、`http://10.10.1.240:8080/login` 副标题与「设置 → 更新」近期 5 版本卡片（`CLS: 0.00`）全部通过。
