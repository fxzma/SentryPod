# 工程改动与真机验收记录 — 26.5.0

> 本版本基于 `26.4.6` 迭代封版，包含 6 路行车记录修复、详细日志抗重启、SpaceX S2 上下双沿柔雾单色遥测 HUD 与移除 `.ptop` 次级工具栏。

---

## 2026-12-04 · 修复 6 路车型行车记录缺 B 柱镜头 + 增强详细日志抗重启与镜头诊断能力

### 问题背景
- 车主在 6 路新车型（HW4）设备（`v26.4.6`）反馈：「最近 1 小时（`RecentClips`）」可以正常看到 6 路画面，但「行车记录（`DriveClips`）」只能看到 4 路画面。
- 根因定位：
  1. `sentry-viewer.py` 中 `DRIVE_CAMERAS = ("front", "back", "left_repeater", "right_repeater")` 硬编码了基础 4 路，`DriveArchive.review()` 从 `RecentClips`（归档目录或直读 `teslacam.img` 镜像）归档行驶片段到 `DriveClips` 时仅遍历这 4 路，直接丢弃了 `left_pillar` 与 `right_pillar`。
  2. `tesla-live-sync.py` 的 `RecentSchedule.observe()` 仅检查基础 4 路即宣布新片段就绪，6 路车型写盘略有先后时可能早于 B 柱落盘触发实时刷新。
  3. 同步复盘该台设备导出的诊断包（`sentrypod-diag-20261204-210010.tar.gz`）发现 3 处排障盲区：外部 cron 在 `21:00:00` 重启 `tesla-viewer` 清空了内存中的 DEBUG 录制状态与 trace；`/api/timeline` 与播放器开播未记录镜头摘要；系统快照未汇总各分类的镜头构成。

### 工程变更清单
- **`sentry-viewer.py`**：
  - 保留 `DRIVE_CAMERAS`（4 路必选基线，兼容 HW3 4 路车型），新增 `DRIVE_OPTIONAL_CAMERAS = ("left_pillar", "right_pillar")` 与 `DRIVE_ALL_CAMERAS`。
  - `DriveArchive.review()` 在基础 4 路就绪的前提下，自动采集同时间戳存在的非空 `left_pillar` / `right_pillar` 纳入 `signature`、容量核算与原子硬链/镜像拷贝；对已经归档但仅含 4 路的旧 `DriveClips/<name>` 目录，若源片段仍在 `RecentClips`（归档或镜像），自动原子补齐缺失的 B 柱文件，并输出 `drive:archive_clip` / `drive:backfill_cams` DEBUG 日志。
  - `/api/timeline` 响应前在 DEBUG 录制态下记录 `timeline:serve` 业务摘要（`cat`、`clips`、`cam_n`、`cams`、`src`、`gaps`），INFO 态零开销。
  - 服务启动 `install_excepthooks` 后调用 `diag_logger.restore_recording_if_active(_SELF)`，确保录制期间遇到重启自动恢复。
- **`tesla-live-sync.py`**：
  - 新增 `RECENT_OPTIONAL_CAMERAS`、`RECENT_ALL_CAMERAS` 与 `RECENT_EXTRA_WAIT_SECONDS = 4`。
  - `RecentSchedule` 自动感知车型是否出现 B 柱镜头（`seen_optional`）；一旦感知到 6 路车型，新片段先等最多 4 秒让 B 柱落齐后再做稳定性确认并通知就绪，超时仍安全降级避免死锁；日志准确输出 `%d路首次扫齐`（4 路 / 6 路）。
- **`diag_logger.py`**：
  - 活跃录制态下同步将 trace 行追加落盘至 tmpfs `/tmp/tsf-diag/session-trace.log`（带 `DEBUG_MAX_BYTES` 上限裁剪，零闪存磨损），并新增 `restore_recording_if_active()` 在重启后恢复 `_DEBUG_RING`、记录 `WARN [diag:session_resumed]` 并继续剩余超时计时（若已到期则立即封包）。
  - 新增隐私安全的 `_collect_media_summary()`，在 `02-system-snapshot.json` 与 `00-SUMMARY.md` 中输出各分类事件数、镜头数量分布、最新事件镜头槽位名及来源（不含文件名、时间戳或位置信息）。
- **`web/js/20-player-engines.js` & `static/app.js`**：
  - `openPlayer()` 选好摄像头集合后通过 `window.diagMark('player_open', ...)` 在 DEBUG 录制态下记录 `cat`、`clips`、`cam_n`、`cams`、`q`、`live`，并用 `scripts/build-web.py` 重新构建前端产物。
- **单测补齐**：
  - `tests/test_drive_retention.py`：新增 6 路归档（归档源 + 直读镜像源）、旧 4 路目录自动补齐 B 柱、以及 `tesla-live-sync.py` 6 路等待与超时降级单测。
  - `tests/test_diag_logger.py`：新增服务重启自动续录、`timeline:serve` 镜头日志与 `media_summary` / `00-SUMMARY.md` 概览单测。

### 本地与实机验收结果
- **本地全量回归**：`scripts/build-web.py --check --check-js` + 全部 29 套非浏览器 Python 单测 + 14 套 Node `.cjs` 单测 **43/43 全部通过**（含源码保密边界与 `.run < 1 MiB` 体积检查）。
- **F50 实机部署与验证（`10.10.1.240`）**：
  - 原子上传 `sentry-viewer.py`、`tesla-live-sync.py`、`diag_logger.py`、`static/app.js` 并校验 SHA-256；`--ota-check` 返回 `ok 26.4.6`；`tesla-live` 与 `tesla-viewer` 均重启恢复 `running`。
  - 实测 `HTTP /` 与 `/static/app.js`（含 `player_open`）返回 `200`；实采 `media_summary` 正确识别本机 `RecentClips=61(4路/image)`、`DriveClips=167(4路/archive)`、`SentryClips=3(4路/image)`、`SavedClips=2(4路/archive)`。
  - 实机验证重启续录：在 `/tmp/tsf-diag/` 写入活跃会话与重启前 trace 后执行真实 `/etc/init.d/tesla-viewer restart`，确认新进程自动恢复录制并完整保留重启前日志、依次落入 `WARN [diag:session_resumed]` 与 `INFO [boot:viewer_start]`；验毕已清理测试会话并恢复至空闲 `INFO` 态。

---

## 2026-12-04 · 播放器 SpaceX S2 风格上下无框柔雾单色遥测 HUD（定宽零串位）

### 改动背景与目标
- 将原 `.ptop` 内独立的浅色分段遥测条升级为融入 `#vwrap` 视频画面上下边缘的 **SpaceX S2 极窄双沿无框柔雾遥测 HUD**，在最小化遮挡的同时兼顾强光/黑白复杂背景下的高对比可读性与纯白克制航天配色。
- 明确要求上下横条所有元素保持固定位置，避免动态数值位数变化（如 `0` → `185`、`-4°` → `-180°`、`AP` → `FSD` → `TACC`、`G` 展开/收起）引起后续内容水平串位。

### 工程变更清单
- **`web/index.html`**：
  - 将 `#tpanel`（保留原 `tp-spd`、`tp-gear`、`tp-thr`、`tp-thr-n`、`tp-brk`、`tp-brk-n`、`tp-bl`、`tp-br`、`tp-sig-n`、`tp-st`、`tp-ap-n` ID 以保持完整兼容）从 `.ptop` 迁入 `#vwrap`，改为 `.tpanel.sxh` 上下双柔雾结构：
    - `.sxh-top`：当前视角 `#sxh-cam`、时间戳 `#sxh-time`、街道位置 `#sxh-loc`、经纬度 `#sxh-gps`，右侧集成单色 G 值开关 `#sxh-gtog` 与多路全览入口 `#sxh-all-btn`。
    - `.sxh-bot`：左侧双 34px 纯白微弧仪表（车速 `#sxh-spd-arc` + 油门/刹车 `#sxh-ped-arc`）与细线挡位标 `#tp-gear`；居中转向灯、旋转方向盘、辅助驾驶标签 `#tp-ap-n` 与线性转角标尺 `#sxh-rpin` / `#sxh-ang`；右侧默认常显的三轴 G 球与 `LAT/LON/VRT` 读数 `#sxh-gbox`（使用独立存储键 `tsf_ghud_s2`，点击读数切换 `G / m/s²`，点击顶栏 `• G` 仍可随时折叠/展开）。
- **`web/css/10-player-panels.css`、`20-themes-storage.css`、`30-fullscreen-hud.css`**：
  - 采用纯白 + 银灰航天单色体系（仅急刹时一抹克制暗红 `#e5484d`），上下多段平滑柔雾渐变（边缘深雾至 `0%` 羽化，无硬框/胶囊边线），同时压柔背景黑白高反差噪声。
  - **定宽零串位锁**：`.sxh-bot` 使用三列网格 `grid-template-columns: minmax(0,1fr) auto minmax(0,1fr)` 数学居中锁定中栏；所有动态槽位（`.sxh-cam` 46px、`.sxh-time` 136px、`.sxh-gps` 146px、`.sxh-gtog` 68px、`.sxh-gval` 30px、`.sxh-arc` 44×34px、`.sxh-gear` 18px、`.sxh-sig` 14px、`.sxh-aptag` 38px、`.sxh-rtrack` 44px、`.sxh-ang` 38px、`.sxh-gnums i` 20px / `b` 38px）均采用 `tabular-nums` + 固定宽度，确保任意数值变化保持 0px 水平漂移。
  - 与全屏、多路标签、缓冲状态、哨兵录像无缝协同：`#tpanel.show` 激活时自动接管 `#cam-all-pill` 与 `#ghud-wrap`；`vgrid.loading` / `startmask.show` 期间隐藏；`#vload-pill` 自动抬升至 `bottom: 52px`；全屏控条呼出时 `.sxh-top` 渐隐、`.sxh-bot` 抬升至 `bottom: 98px`，进入 `.fs-idle` 后双沿自动贴边；多路模式按行标注 `data-hud-row` 避开上下柔雾区；窄屏与手机竖/横屏分级收起次要项并维持定宽零串位。
- **`web/js/10-library.js`、`20-player-engines.js`、`40-telemetry-live.js`、`50-export-controls.js`**：
  - `layoutPlayer()` 同步为多路格子写入 `dataset.hudRow`（兼容 6 路竖屏 `style.order` 视觉重排）。
  - `cameraBar()` 同步更新 `#sxh-cam`、`#sxh-all-btn`、`#sxh-all-sep` 与 `#sxh-all-txt`。
  - `40-telemetry-live.js` 新增 `fmtHudGps()` / `renderHudMeta()`，并在 `resetHud()`、`renderHud()`、`applyGforcePrefs()`、`resetGforceHud()`、`renderGforceHud()` 中驱动双微弧表、刹车红弧切换、转角刻度尺、顶条时间/地点/坐标与默认收起的可展开三轴 G 球。
  - `50-export-controls.js` 绑定 `#sxh-all-btn` 切全览，并在 `shouldIgnoreStageToggleClick()` 中过滤 `.sxh-ctrl` 点击避免误触发视角切换。
- **构建产物与单测**：
  - 使用 `scripts/build-web.py` 重建 `static/index.html`、`static/app.css`、`static/app.js`。
  - 扩充 `tests/test_telemetry_state.cjs`、`tests/test_gforce_hud.cjs`、`tests/test_player_stage_ux.cjs`，覆盖 S2 标记位置、三列网格与全部定宽零串位 CSS 锁、刹车/巡航状态同步、默认常显与手动折叠/展开 G 值同步、以及 6 路竖横屏 `hudRow` 分行校验。

### 本地与实机验收结果
- **本地回归**：`scripts/build-web.py --check --check-js` 通过；全部 **14/14** 套前端 Node `.cjs` 单测全部通过（`FAILED=0`）。
- **F50 实机部署与低流量冒烟（`10.10.1.240`）**：
  - 原子部署 `static/{index.html,app.css,app.js}` 至 `/opt/tesla-sentry/static/`，SHA-256 与本机逐字节一致；重启 `/etc/init.d/tesla-viewer` 后 `/static/app.css`（`169897B`）与 `/static/app.js`（`403944B`）HTTP 200 命中最新构建标记。
  - 浏览器桌面真机低流量验证（打开 `行车记录` 单条片段后第一时间暂停，`↓ 0.00MB/s`、累计仅 `0.01GB`，应用控制台 `0` 报错）：确认上下双柔雾单色 HUD、双微弧表与精简顶栏排版清爽锐利，右下角 G 值仪默认收起，点击右上角 `• G` 展开/收起时底栏居中方向盘与模式区保持 **0px 水平位移**；验毕已关闭临时标签页并清理本地演示目录。

---

## 2026-12-04 · 取消播放页 `.ptop` 次级工具栏，按钮收口到底部控台（方案 2）

### 改动背景与目标
- 镜头栏与行车遥测迁入画面后，`.ptop` 次级白底工具栏中间大段留白却持续占用 `52px` 垂直高度，连带压缩 4:3 视频呈现尺寸并造成“双层白头”割裂感。
- 按用户选定的 **方案 2**：保持最顶栏 `.app-header`（Logo / 导航 / 系统状态）完全不动，彻底移除 `.ptop`，将 5 项操作自然收口到底部 `.transport` 中，直接释放约 `52px` 垂直高度（4:3 视频面积实测扩大约 **+20%**）。

### 工程变更清单
- **`web/index.html`**：
  - 移除 `<div class="ptop">` 整行，保留 `<span class="ptitle visually-hidden" id="ptitle"></span>` 兼容标题写入。
  - 将 `.list-toggle` 与 `.pback` 移入 `.clockline` 左侧 `.clock-nav`，将 `#src-badge` 移入 `.clockline` 右侧 `.clock-right`（紧靠 `#track-end`）。
  - 将 `.pdl`（导出）与 `#tp-fold`（更多）移入 `.playtools` → `.shuttle` 中的 `.player-extra`（紧挨 `.player-actions` 锁定/删除），保持 `.playtools` 原有三列网格结构不变。
- **`web/css/10-player-panels.css`、`20-themes-storage.css`、`30-fullscreen-hud.css`**：
  - 统一 `.clock-nav` / `.clock-right` / `.player-extra` 桌面、手机竖屏（`<=600px` / `<=380px`）、手机横屏（`max-height:550px`）与全屏模式样式；全屏呼出控条时 `.sxh-top` 顺滑避让 `var(--status-strip)` 保持常显，无顶部遮罩幕。
- **`web/js/10-library.js`**：
  - `layoutPlayer()` 在无 `.ptop` 时从 `scroller.getBoundingClientRect().top` 精确读取顶边坐标，并收紧纵向余量与桌面最大高度比（`0.84`），释放被移除的 `52px` 高度给 4:3 视频网格。
- **`web/js/50-export-controls.js`**：
  - 将 3 处 `.player .ptop .pdl` 更新为 `.player .pdl`，并增强 `positionExportPopover()`：当导出按钮位于视口下半区时，`#expp` 弹窗自动锚定按钮上方**向上展开**（避免被视口底边截断）。
- **构建产物与单测**：
  - 重建 `static/{index.html,app.css,app.js}`，更新 `tests/test_player_stage_ux.cjs` 覆盖无 `.ptop` 布局断言、桌面/手机横屏 4:3 扩容尺寸验证、以及底栏导出弹窗向上定位单测。

### 本地与实机验收结果
- **本地回归**：`scripts/build-web.py --check --check-js` + 全部 **14/14** 套前端 Node `.cjs` 单测全部通过（`FAILED=0`）。
- **F50 实机部署与低流量冒烟（`10.10.1.240`）**：
  - 原子部署 `static/{index.html,app.css,app.js}` 并校验 SHA-256，重启 `tesla-viewer` 后 HTTP 200 命中最新资源。
  - 真机桌面暂停态低流量核验（`↓ 0.00MB/s`、累计 `0.02GB`，应用控制台 `0` 报错）：确认无 `.ptop` 绿框双白头、顶栏 Logo 保持原样、视频画面显著放大、SpaceX S2 右下角三轴 G 值默认常显、底部 `.clockline` 与 `.playtools` 排列整洁；点击底栏导出按钮确认 `#expp` 向上完整弹出无截断，验毕已关闭临时标签页并清理演示目录。

---

## 2026-12-04 · 精调桌面端时间轴间距、手机端 S2 矢量弧表字体与竖屏双行控条

### 问题与修复
1. **桌面端时间行与进度条之间空隙偏大**：将非触屏桌面端 `.timeline` 与 `#seek` 高度由 `36px` 收紧为 `20px`（`margin: 2px 0 4px`），并保持 `@media (pointer: coarse)` 触屏 `44px` 热区不变，消除时间行与进度条之间的多余空白并再释出纵向空间。
2. **手机端 S2 底部弧表文字压线、各数据字号不统一**：
   - 将车速与油门/刹车双微弧表内的数值（`#tp-spd`、`#tp-thr-n`）与单位（`KM/H`、`#sxh-ped-lbl`）迁入同一 SVG `viewBox="0 0 56 44"` 的 `<text>` 矢量坐标内，按 `M 12 35 A 20 20 0 1 1 44 35` 精确留出 32 单位开口，彻底免疫手机浏览器最小字号放大导致的文字压线问题；0 值时用 `.vl.zero { opacity: 0 }` 隐藏圆端残留点。
   - `.tpanel.sxh` 统一设置 `-webkit-text-size-adjust: 100%` 与一致的无衬线等宽数字字体栈（显式覆盖 `button { font: inherit }` 继承），全底栏 `D` / `MAN` / `LAT` / `+0.01` 字号、行高与视觉比例完全协调统一。
3. **手机竖屏底栏按钮行溢出重叠**：`<= 600px` 非全屏下将 `.playtools` 改为清晰双行（首行 `−10s ▶ +10s | 🔓 🗑 ⬇ 更多` 满宽排布，次行 `清晰度` 左置、`倍速/全屏` 右置），全屏态维持单行。

### 验收结果
- **本地回归**：`scripts/build-web.py --check --check-js` 与全部 **14/14** 套前端 Node `.cjs` 单测全部通过（`FAILED=0`）。
- **F50 实机部署与低流量双端验证（`10.10.1.240`）**：
  - 原子部署 `static/{index.html,app.css,app.js}` 并重启 `tesla-viewer`，SHA-256 与 HTTP 200 校验通过。
  - 桌面端暂停态（累计 `0.01GB`、应用控制台 `0` 报错）：确认时间行与进度条紧密贴合、双弧表 0 值无多余圆点、`ON/BRAKE` 红弧居中锐利。
  - iPhone 竖屏 `402×874 @ 3x` 暂停态（累计 `0.01GB`、应用控制台 `0` 报错）：确认 `0 KM/H` 与 `0 THR %` 稳居弧口正中零压线、底条全元素字号统一和谐、双行 `.playtools` 全部按钮零重叠；验毕已关闭临时标签页。
