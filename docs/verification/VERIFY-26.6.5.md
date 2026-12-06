# 工程改动与真机验收（v26.6.5）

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

---

## 3. 首页状态与存储条重构、特斯拉车机适配及遥测 HUD / 清晰度箭头修复

### 背景与问题
- 2022 款 Model 3/Y（HW3.0）车机非全屏浏览器右侧卡片视口约为 `820×600`（DPR ~`1.25–1.53`），落入 `601–999px` 中屏区间：
  1. 4:3 视频舞台仅约 `550px` 宽，SpaceX 底部遥测栏中 `MAN` 与 `LAT / LON` 文本碰撞重叠；
  2. 车机 Linux 字体缺少 `U+2303 ⌃`，导致清晰度按钮显示 `720p ☒`；
  3. 首页顶栏 + 3 行展开式 `.storcard` + 换行筛选栏占高过多，首屏仅可见 2 条录像且「已同步 · XX秒前」对车主价值有限；
  4. 实渲染排查同时发现 `<svg id="bver-up" hidden>` 属于 `SVGElement`，仅写 `bup.hidden = false` 无法移除 DOM `hidden` 属性导致真实浏览器下绿色升级箭头不显示。

### 代码改动
1. **[web/index.html](../../web/index.html)** & **[web/js/10-library.js](../../web/js/10-library.js)**：
   - 重构 `.storcard` 为单行（手机端两行紧凑）零跳动状态与存储条，移除 `#stortog` / `#storextra` 展开折叠，右侧整合为可点击 `<button id="stor-meter" onclick="openPanel('storage')">`（保留 `#storvusb` / `#storarc` / `#storvusbbar` / `#storarcbar` / `#stortot` 兼容 ID）与蓝/绿双色分段进度条 `.stor-segbar`。
   - `refreshLive()` 改为语义状态（`车机录制中` / `录制待机` / `归档中 · N` / `未插入 TF 卡` / `监听已停止`），并通过 `lastLiveRecording` 将 `.is-rec` 绿色呼吸点同步联动至 `#tab-live`（「实时预览」）。
   - `layoutPlayer()` 针对车机中屏矮高视口 `(min-width:601px) and (max-width:999px) and (max-height:760px)` 收紧垂直余量（`26 -> 12`），放大 4:3 视频舞台面积，同时不影响桌面 `1366×768` 等常规视口计算。
2. **[web/css/10-player-panels.css](../../web/css/10-player-panels.css)** & **[web/js/00-state-i18n.js](../../web/js/00-state-i18n.js)**：
   - `.vwrap` 启用 CSS 容器查询 `container-type: inline-size; container-name: vstage;`；新增 `@container vstage (max-width: 689px)` 隐藏 `.sxh-gnums` 并收紧波形宽度至 `68px`，新增 `@container vstage (max-width: 500px)` 进一步收起 `.sxh-ruler` 并缩放微弧，确保桌面/车机/手机全宽幅零重叠。
   - `renderQSel()` 将 `⌃` 替换为内联矢量 SVG `<svg class="qbtn-ic">`（展开旋转 `180deg`）。
3. **[web/css/20-themes-storage.css](../../web/css/20-themes-storage.css)** & **[web/css/30-fullscreen-hud.css](../../web/css/30-fullscreen-hud.css)**：
   - 新增单行 `.storcard` / `.stor-meter` / `.stor-segbar` 与 `#tab-live.is-rec::before` 脉冲动效（遵循 `prefers-reduced-motion: reduce`）；手机端 `≤600px` 将绿点绝对定位在标签右上角，避免 `实时预览` 文本截断，并适当放宽 `.qbtn` 宽度。
   - 将 `.library-toolbar` 换行断点由 `860px` 收紧至 `680px`，保证车机首页标题与双筛选下拉同排显示；新增车机紧凑视口媒体查询压缩顶栏与播放区边距，收窄 `≤999px` `.watch-list` 抽屉至 `min(268px, 78vw)` 并增强阴影分隔。
   - 明确 `.app-header .bver-up { display: none; }` 与 `.app-header .bver.hasupd .bver-up { display: inline-block; }`。
4. **[web/js/80-ota-wraps-boot.js](../../web/js/80-ota-wraps-boot.js)** & **[tests/test_header_stability.cjs](../../tests/test_header_stability.cjs)** & **[static/{index.html,app.css,app.js}](../../static/)**：
   - `syncUpdateIndicators()` 改为显式调用 `removeAttribute('hidden')` / `setAttribute('hidden', '')` 修复 `SVGElement` 属性切换缺陷，并在单测中增加回归断言。

### 测试与真机验收
- **静态构建与自动化单测**：`python -B scripts/build-web.py --check --check-js` 通过；`14/14` 个 `tests/*.cjs` 全部通过；`tests/test_ota_history.py` `10/10` 通过。
- **三端实渲染视觉核验（本地 Chrome + Playwright，零 F50 流量）**：对车机 `820×600`（DPR 1.5）、手机 `390×844`（DPR 2.0）、电脑 `1440×900`（DPR 1.0）共 6 屏首页与播放器截图逐一核验，确认 HUD 零重叠、`720p` 矢量箭头清晰、`v26.6.4 ↑` 绿色更新箭头清晰、手机端 `实时预览` 完整不截断、车机首屏可见 3 条完整录像 + 第 4 条露头。
- **F50 真机（`10.10.1.240`）部署验收（零拉流）**：原子部署 `static/{index.html,app.css,app.js}` 至 `/opt/tesla-sentry/static/`（3/3 SHA-256 与本地一致：`3b9fcb569738` / `45eadc9b1194` / `680cc983d400`），重启 `/etc/init.d/tesla-viewer` 后 `--ota-check` 返回 `ok 26.6.4`，`homepage_representations('sentry')` SSR 校验全部新标记与带版本号资源链接就绪，直连 `http://10.10.1.240:8080/api/ver` 返回 `200 {"v": "26.6.4"}`，实测 HTTP 拉取 `/static/app.css?v=45eadc9b1194` 与 `/static/app.js?v=680cc983d400` 内容哈希 100% 一致。

---

## 4. 修复车机四路 MSE/HLS `readyState=2` 死锁、去 `.vwrap` 容器 containment 及软解回退提速

### 真机诊断定位（2022 款 Model 3/Y · Linux x86_64 Chrome 148）
- 通过真机 F50 详细诊断包（`sentrypod-diag-20261206-094201.tar.gz` 与 `sentrypod-diag-20261206-104016.tar.gz`）+ 实时 `vstate` 采样定位出 3 个具体问题：
  1. **四路同步起播死锁（最核心）**：在 `10:38:23–10:38:47`（停顿 25 秒）、`10:39:23`、`10:39:37–10:39:39` 与 `10:39:53–10:39:57` 四次出现完全一致状态——某路（常见为 `back` 或 `left/right`）停留在 `rs=2, p=1, sb=1`，尽管其缓冲区间已有 **3–10 秒**（如 `t=20.2, b=20.0-30.0`）。根因：`syncOverview()` 见 `mseReady(v)` 为真后调用 `tryPlay(v, true)` → Chromium 在 `readyState=2` 调 `play()` 时按规范立刻派发瞬态 `waiting` 事件 → `v.onwaiting` 此前仅为原生视频（`!v.dataset.mse`）加了宽限保护，MSE 路径直接触发 `holdOverview()` + `v.dataset.startBuffer='1'` + `v.pause()`，导致 Chromium 永远拿不到解码推进时机而死循环在「缓冲中…」。
  2. **异常片段软解回退误用 CPU `libx265`**：`10:38:03` 某片段触发 `vpu_transcode` `DecDecode error: ret=-7` 返回 `409 hw_fallback_sw` 后，`attachHls('sw')` 沿用了 `codec=h265`，使 F50 4 路并发 CPU 软编 `libx265` 达 **10–18.6 秒/片**。
  3. **移除 `.vwrap` 上的 `container-type: inline-size`**：改为在 `layoutPlayer()` 中直接按计算宽度切换 `.stage-sm`（`<=689px`）/ `.stage-xs`（`<=500px`），保持三端 HUD 防重叠效果完全一致，避免 CSS layout containment 干扰车机 Chromium 硬件视频合成层；并发现 `10:36:25–10:36:41` 车机切屏/后台节流期间出现 100% 掉帧（`vf=588/577`），恢复前台后 4 路 `720p` 与 `原画` 掉帧降至 `0–4%`（`vf=51/0`, `58/1`）。

### 代码改动
1. **[web/css/10-player-panels.css](../../web/css/10-player-panels.css)** & **[web/js/10-library.js](../../web/js/10-library.js)**：
   - 移除 `.vwrap` 的 `container-type: inline-size; container-name: vstage;`；在 `layoutPlayer()` 内按 `stageWidth` 切换 `.stage-sm` / `.stage-xs` 类，原 `@container vstage` 样式迁移为 `.vwrap.stage-sm` / `.vwrap.stage-xs`。
2. **[web/js/30-player-ui.js](../../web/js/30-player-ui.js)**：
   - `tryPlay()` 为 `v.dataset.mse && v.readyState < 3 && hasPreviewLead(v)` 设 1200ms 唤醒宽限 `v._mseWakeUntil`；`v.onwaiting` 在宽限期内且前向缓冲充足时忽略瞬态 `waiting`，真正缺缓冲或超时后再 `holdOverview()` + `clearPlayWatch(v, true)` + `v.pause()`；超时仍卡 `rs=2` 时由 `syncOverview()` 轻推 `+0.015s` 解锁 Chromium MSE 解码器；`v.onplaying` 清零状态。
3. **[web/js/20-player-engines.js](../../web/js/20-player-engines.js)**：
   - `attachHls('sw', resumePos)` 回退软件转码时强制切 `codec=h264`（快编 `libx264`），避免 ARM 软编 `libx265` 卡顿。
4. **[web/js/75-diag-recorder.js](../../web/js/75-diag-recorder.js)**：
   - 仅在用户主动开启详细日志录制时，每 2 秒采样一次当前播放器各路 `<video>` 的 `readyState` / `networkState` / `currentTime` / `buffered` / `videoWidth×videoHeight` / `totalVideoFrames/droppedVideoFrames` / `startBuffer` 并记入诊断包 `06-client-browser.json`（不录制时零开销）。
5. **[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)** & **[static/{app.css,app.js}](../../static/)**：
   - 新增第 27 组回归单测复现 `t=20.2, rs=2, b=20.0-30.0` 死锁与 `+0.015s` 解锁，并补充 `409 hw_fallback_sw` 强制 `codec=h264` 断言。

### 测试与真机验收
- **静态构建与全量自动化单测**：`python -B scripts/build-web.py --check --check-js` 通过；`14/14` 个 `tests/*.cjs` 全部通过；`tests/test_ota_history.py` `10/10` 通过。
- **F50 真机（`10.10.1.240`）部署验收（零拉流）**：原子部署 `static/app.css`（`b1d5bcbfa8ce`）与 `static/app.js`（`0a53149023dc`），重启 `tesla-viewer` 后 `--ota-check` 返回 `ok 26.6.4`，直连 HTTP 校验 `/static/app.css` 与 `/static/app.js` 均为 `200 OK` 且 SHA-256 100% 一致。
