# 工程改动与真机验收（未发布）

## 1. 实时预览起播与「回到最新」改为按当前时间前推 1 分钟（恒定时移直播流）

### 背景与设计
- 特斯拉哨兵/行车记录仪按整 1 分钟封盘输出 MP4，正在录制的当前分钟在封盘前不可读。此前进入实时预览定位至最新片段末尾前 10 秒，若恰好在每分钟初段进入，播放 10 秒即触底空等约 40–50 秒。
- 改为按「当前设备本地时间前推 60 秒（`LIVE_LOOKBACK_SEC = 60`）」起播，使播放进度与墙钟保持恒定 1 分钟相位差：播完当前已落盘片段时下一分钟正好封盘就绪，连续播片不断档。

### 代码改动
1. **[sentry-viewer.py](../../sentry-viewer.py)**：
   - `_json()` 支持可选 `extra_headers`；`/api/timeline` 与 `/api/live/status` 响应附加 `X-TSF-Local-Now: YYYY-MM-DD_HH-MM-SS` 头，与车机录像文件名采用同一本地时间基准，消除手机/跨时区浏览器的时钟偏差。
2. **[web/js/10-library.js](../../web/js/10-library.js)**：
   - 新增 `liveClockOffsetSec` 与 `syncLiveClockFromResponse(response)`，在 `fetchTimeline()` 拉取时间轴时自动对齐设备本地墙钟。
3. **[web/js/40-telemetry-live.js](../../web/js/40-telemetry-live.js)**：
   - 新增 `LIVE_LOOKBACK_SEC = 60`、`LIVE_TAIL_LEAD_SEC = 10`、`LIVE_STALE_GAP_SEC = 180`、`LIVE_ON_LATEST_LAG_SEC = 80` 及 `liveNowSec()`、`liveClipDuration()`、`liveSnapOffset()`、`liveStartTarget(clips, cam, nowSecOverride)`。
   - `startLivePreview()` 与 `backToLatest()` 统一经 `liveStartTarget()` 定位至 `now - 60s` 所在片段及秒数（清晰度转码模式下自动对齐预览分片偏移）；临近最新片段末尾（剩余 `<10s`）、刚过整分钟新片尚未刷盘、或车已停录 `>3 分钟` 时自动兜底保留 10 秒可播跑道；若 `now - 60s` 落入录制空档则顺延至紧随片段开头。
   - `liveTick()` 拉取 `/api/live/status` 时同步刷新本地时钟偏移。
4. **[web/js/50-export-controls.js](../../web/js/50-export-controls.js)** & **[static/app.js](../../static/app.js)**：
   - `updateControls()` 与 `playAll()` 在 `followLatest` 且处于 `N-2` 片段尾部 `<=80s` 实时相位窗内时保持「跟随最新」态，避免新分钟提前落盘瞬间误闪「回看中」条；手动拖动进度条或暂停仍立即退出跟随并展示「回到最新」。

### 测试与真机验收
- **静态构建与语法检查**：`python -B -m py_compile sentry-viewer.py` 通过；`python -B scripts/build-web.py --check --check-js` 通过。
- **前端 JS 单测**：`14/14` 个 `tests/*.cjs` 全部通过（[test_live_follow.cjs](../../tests/test_live_follow.cjs) 第 13 组覆盖正常前推 60s、末尾 `<10s` 跑道保护、整分钟初段、新片提前落盘跨段、空档顺延、停录 3 分钟兜底、8 小时跨时区 `X-TSF-Local-Now` 抵消及 `updateControls` `N-2` 实时相位窗判定）。
- **后端 Python 单测**：`test_video_codec.test_live_endpoints_emit_local_wall_clock_header` 验证 `/api/timeline` 与 `/api/live/status` 均返回合法 `X-TSF-Local-Now` 响应头；`test_ota_history` 10/10 通过。
- **F50 真机（`10.10.1.240`）部署验收（零拉流）**：原子部署 `sentry-viewer.py` 与 `static/app.js`（2/2 SHA-256 一致），`--ota-check` 返回 `ok 26.6.4`，重启 `tesla-viewer` 后 `/api/ver` 返回 `{"v": "26.6.4"}`。

---

## 2. 主页标题右下角微型版本号与自动更新绿色小箭头

### 代码改动
1. **[web/index.html](../../web/index.html)**：
   - 将 `#bname` 包裹进 `.brand-lockup`，在名称正下方右下角新增 `<button type="button" class="bver" id="bver" onclick="openPanel('update')">`，通过已有 SSR 模板占位 `v__APP_VER__` 首屏直接渲染当前版本号，旁置默认 `hidden` 的绿色向上小箭头 SVG `#bver-up`。
2. **[web/css/20-themes-storage.css](../../web/css/20-themes-storage.css)** & **[web/css/30-fullscreen-hud.css](../../web/css/30-fullscreen-hud.css)**：
   - `.app-header .brand-lockup` 采用 `position:relative; flex:0 1 auto;` 紧贴文字宽度，`.app-header .bver` 使用 `position:absolute; right:0; top:calc(100% + 1px); font:500 9.5px/1 ...`（手机竖屏 `9px`、横屏 `8.5px`），保持 `SentryPod` 主标题垂直居中不变且显示/隐藏更新箭头时 **0px 布局抖动**。
   - `.app-header .bver-up` 使用 `#22c55e`（深色）/ `#16a34a`（浅色）描边，并显式声明 `.app-header .bver-up[hidden] { display:none; }`。
3. **[web/js/80-ota-wraps-boot.js](../../web/js/80-ota-wraps-boot.js)** & **[static/{index.html,app.css,app.js}](../../static/)**：
   - 新增 `syncUpdateIndicators(j)` 统一联动 `#bver` / `#bver-txt` / `#bver-up` 与 `#gear.hasupd` 及悬浮提示文案；`otaCheck()` 与首页 `autoCheckOtaSilent()`（首屏后 1.5s 自动检查 + 页面可见时每 10 分钟静默复查，复用服务端 10 分钟缓存）统一调用。

### 测试与真机验收
- **静态构建与语法检查**：`python -B scripts/build-web.py --check --check-js` 通过。
- **前端 JS 单测**：`14/14` 个 `tests/*.cjs` 通过（[test_header_stability.cjs](../../tests/test_header_stability.cjs) 第 5 组校验 DOM 结构、绝对定位防抖、绿色描边及 `syncUpdateIndicators` 有/无更新切换）；`test_ota_history` 10/10 通过。
- **F50 真机（`10.10.1.240`）部署验收（零拉流）**：原子部署 `static/{index.html,app.css,app.js}`（3/3 SHA-256 一致），验证真机 `homepage_representations` SSR 输出 `<span id="bver-txt">v26.6.4</span>` 与隐藏态 `#bver-up`，重启 `tesla-viewer` 后 `/api/ver` 返回 `{"v": "26.6.4"}`。
