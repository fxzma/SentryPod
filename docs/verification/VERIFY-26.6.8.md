# 工程改动与真机验收（v26.6.8）

## 1. 修复通过 USB 网卡访问切换「USB 调试」开关时的网络瞬断误报

### 改动清单
- **`web/js/70-notify-codec-adb.js`** & **`static/app.js`**：
  - 新增 `adbWaitReconnect(targetOn, maxWaitMs=12000, intervalMs=800)`：当 `POST /api/system/adb` 因重绑 USB Gadget 控制器引起 `usb0` 网卡短暂断连、导致 `fetch()` 抛出 `TypeError: Failed to fetch` 时，页面不再直接弹回开关并报失败，而是显示「USB 正在重连，正在确认切换结果…」，通过带超时的 `GET /api/system/adb` 轮询直至网络恢复，依据设备实际返回状态渲染并给出准确结果提示。
  - 重新运行 `scripts/build-web.py` 生成 `static/app.js`（`449,550 B`，SHA-256 前缀 `ad53b77b6d66`）。
- **`tests/test_usb_adb_and_boot_opt.py`**：
  - 新增 Node `vm` 回归用例 `test_adb_toggle_recovers_after_usb_network_disconnect`，模拟 `POST /api/system/adb` 与首次重连探测均抛 `TypeError('Failed to fetch')` 后再次探测恢复的场景，验证开关状态与提示均准确收敛。

### 验证结果
- `python -B scripts/build-web.py --check --check-js` 全部 6 个前端静态资源校验通过；
- `tests/test_usb_adb_and_boot_opt.py` **5 / 5 通过**；全部 **15 / 15** 个 `tests/*.cjs` 前端单测通过；
- F50 真机部署验收（`192.168.77.1`）：原子更新 `/opt/tesla-sentry/static/app.js`，落盘 SHA-256 100% 匹配，`/etc/init.d/tesla-viewer restart` 后服务运行正常，HTTP 直连 `GET /static/app.js`（`200`，`449,550 B`）校验包含 `adbWaitReconnect` 且 SHA-256 一致。

---

## 2. 强化「设置 → USB 调试」开关掉盘风险二次确认

### 改动清单
- **`web/js/70-notify-codec-adb.js`** & **`static/app.js`**：
  - 将 `adbToggle()` 的 `uiConfirm` 弹窗升级为高风险红色确认（`danger: true`）并增加强制勾选护栏 `checkText`（「我已确认当前未在行车/哨兵录制，知晓切换会导致车机短暂掉盘重连」），未勾选前确认按钮保持禁用，并明确提示可能中断正在进行的车机写入。
  - 重新构建 `static/app.js`（`449,811 B`，SHA-256 前缀 `7662429343e3`）。
- **`tests/test_usb_adb_and_boot_opt.py`**：
  - 在 `test_adb_toggle_recovers_after_usb_network_disconnect` 中补充校验 `uiConfirm` 必须传入 `danger: true` 且 `checkText` 包含掉盘风险提示。

### 验证结果
- `python -B scripts/build-web.py --check --check-js` 全部 6 项静态校验通过；`tests/test_usb_adb_and_boot_opt.py` **5 / 5 通过**；
- `192.168.77.1` 真机部署验收：原子更新 `/opt/tesla-sentry/static/app.js` 并重启 `tesla-viewer`，HTTP 直连 `/static/app.js`（`200`，`449,811 B`，SHA-256 `7662429343e3`）100% 一致。

---

## 3. 顶栏与存储条多分辨率统一骨架重构、方案 2 品牌锁定与硬件状态/写入指示灯

### 改动清单
- **后端 `sentry-viewer.py`**：
  - **品牌方案 2 锁定**：`brand_logo_bytes()`、`apple_touch_icon_bytes()` 与 `brand_logo_ver()` 固定输出官方内置 `brand-logo.png` / `apple-touch-icon.png`（忽略旧版自定义 logo 文件，平滑兼容升级）；`POST /api/upload/brand-logo` 返回 `403`；`homepage_representations()` 增加 `__BRAND_DEFAULT_CLS__` 服务端首屏判定（默认名 `SentryPod` 时自动附带 `is-default` 避免副标重复显示）。
  - **实时写入心跳信号**：`live_status()`（`/api/live`）补充 `_parse_live_log_ts()` 及真实硬件活动字段 `usb_writing`、`arc_writing`、`usb_ago`、`arc_ago`（综合 `IMG` 文件 `st_mtime`、`LIVE_LOG` 最近 `实时片段就绪` / `已同步` 时间戳、`__pending__` 队列、`ARCHIVE` 子目录 `st_mtime` 及 `tesla-archive` 进程状态）。
- **前端 `web/index.html`、`web/css/00-base-layout.css`、`web/css/20-themes-storage.css`、`web/css/30-fullscreen-hud.css`、`web/js/10-library.js`、`web/js/80-ota-wraps-boot.js`（及重新构建的 `static/index.html` / `static/app.css` / `static/app.js`）**：
  - **统一对齐轨道与 2 档极简断点**：外层 `.app-header` + 内层 `.app-header-inner` 与 `.library-page` 共享 `--page-max: 1440px` 与 `--page-gutter: clamp(14px, 2.2vw, 28px)`；移除旧版 12 个互相冲突的顶栏/状态条碎片断点，收拢为 `≥1200px`（桌面单行）、`641–1199px`（车机/平板双行、页签左对齐紧贴内容轨）、`≤640px`（手机三段式、单行流体状态带 + 5 等宽分段页签）；`ResizeObserver` 动态同步 `--app-header` 确保播放器与设置面板零错位；保留 `html.overlay-open` 滚动条槽与 `.system-status strong` 等宽 `ch` 零抖动槽位，以及全屏居中悬浮状态条。
  - **方案 2 品牌组件**：`.brand-lockup` 改为正常双行弹性流（取消 `position: absolute` 悬浮错位）；自定义名称时第 2 行固定展示 `SentryPod · v<版本>` + 绿色升级箭头，默认名时自动隐藏重复的 `SentryPod`；设置页「品牌」移除上传自定义 Logo 入口。
  - **系统健康灯 + 方案 B 写入边缘微光**：在 `↓ 瞬时速度` 前新增可点击 `#sys-health-led`（正常柔绿常亮、警告琥珀慢散、异常红光快散，点击展开不占布局流的 `#health-pop` 心跳明细浮层）；移除「实时预览」页签重复绿点及 `.storcard` 独立「车机录制中」行，存储条收紧为全分辨率单行可点击条；同步修正高占用（≥90% 红 / 80–89% 琥珀 / <80% 绿）下图例圆点、进度条与百分比三色一致；U 盘与归档圆点写入时启用方案 B（圆点本体静止，边缘 `edgeEmitB` 向外微散 ~3px 柔和消散）。
  - **精简列表工具栏**：`#library-title` 保留供无障碍与脚本兼容（`.visually-hidden`），视觉左侧展示单行 `共 N 条`，消除 360px 窄屏折行。
- **测试 `tests/test_header_stability.cjs`、`tests/test_apple_touch_icon.py`、`tests/test_architecture_hardening.py`、`tests/test_homepage_perf.py`**：
  - 更新品牌锁、3MB 上传护栏（迁移至 `/api/upload/skin`）、方案 2 SSR 标记、2 档断点与方案 B LED 断言，并新增 `test_live_status_reports_usb_and_archive_write_activity` 覆盖真实写入/待机状态判定。

### 验证结果
- `python -B scripts/build-web.py --check --check-js` 全部 6 项静态校验通过（`index.html` `3f5fee63eb12`、`app.css` `655ad017164f`、`app.js` `dda576d9d7a1`）；
- Node 前端单测 **15 / 15 全部通过**（`CJS_FAIL=0`）；
- Python 单元与集成测试（`test_apple_touch_icon`、`test_homepage_perf`、`test_architecture_hardening`、`test_ota_history`）**25 / 25 全部通过**；
- F50 真机部署验收（`10.10.1.240`）：原子更新 `/opt/tesla-sentry/{sentry-viewer.py,static/index.html,static/app.css,static/app.js}` 并校对 SHA-256 100% 匹配，`/etc/init.d/tesla-viewer restart` 正常启动；实机自检 `live_status()` 准确输出 `usb_ago=42` / `usb_writing=True` / `arc_writing=False` / `storage_ready=True`，SSR HTML / `app.css` / `app.js` 与公开接口 `/api/ver`、`/api/brand/logo?v=d`（`24,147 B` 官方 PNG）、`/manifest.json` 全部校验通过。
