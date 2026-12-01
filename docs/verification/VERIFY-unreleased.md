# 版本验收记录：未发布

- **日期**：2026-12-01
- **变更主题**：对外命名统一、设置 → 更新页近期多版本更新记录展示、iOS Safari 主屏幕图标与 Web App Manifest 修复
- **交付模式**：日常内部迭代（部署至 F50 真机并完成浏览器与免登录接口验收，仅本地 `git commit`，未占正式版本号、未推送 GitHub、未构建 `dist/*.run`）

## 1. 改动清单

### 1.1 A 类 6 处对外命名与打包产物统一（已提交于 `ffab80f`）
- [scripts/build-run-installer.py](../../scripts/build-run-installer.py)、[scripts/build-openwrt-apk.py](../../scripts/build-openwrt-apk.py)（含 `replaces:tesla-sentry-f50`）、[scripts/build-offline-package.py](../../scripts/build-offline-package.py)、[.github/workflows/release-packages.yml](../../.github/workflows/release-packages.yml)、[README.md](../../README.md)、[docs/INSTALL-F50.md](../../docs/INSTALL-F50.md)、[AGENTS.md](../../AGENTS.md)、[sentry-viewer.py](../../sentry-viewer.py)（登录页副标题 `SentryPod · Tesla Dashcam Hub`）、[scripts/setup-wizard.py](../../scripts/setup-wizard.py)。
- 保留设备内部路径、init.d 服务名与 `TSF_*` 环境变量不变，确保老版本无损升级。

### 1.2 网页「设置 → 更新」展示最近多次版本记录
- [version.json](../../version.json)：新增向后兼容的 `history` 数组（保留最近版本 `26.1.1`、`26.1.0`、`26.0.55`、`26.0.54`、`26.0.53`），老版本设备自动忽略该字段、零额外网络请求；同步在 [AGENTS.md](../../AGENTS.md) 约定后续发版维护 `history`。
- [sentry-viewer.py](../../sentry-viewer.py)：
  - 后端新增 `OTA_HISTORY_LIMIT`、`_LOCAL_OTA_HISTORY`、`_normalize_ota_notes()` 与 `_build_ota_history()`，在 `ota_check()` 中返回按版本号降序排列的 `history` 列表（含 `is_new` / `is_current` 标记）；远端提供 `history` 时以远端为准，旧清单或离线时使用内置近期历史兜底且不误报新版本。
  - 前端 `#tab-update` 改为将操作区固定在顶部、下方放置定高 `260px` 内部滚动卡片 `#upd-notes`（`最近更新记录`），跨版本未更新项以左侧主题色竖条 + `最新` / `待更新` 徽标高亮，当前版本标注 `当前版本`，更早版本适度降噪；`#upd-autohint`（`min-height: 40px`）、`#upd-msg`（定高 `20px` 单行省略 + `title`）与同排 `#upd-rb[hidden]` 保证全程 0px 布局偏移。
- [tests/test_ota_history.py](../../tests/test_ota_history.py)：新增 7 项单测（`version.json` 结构与降序校验、跨多版本高亮、缺失最新版本补齐、旧清单回落、离线错误兜底、Node 渲染验证、全量嵌入式 JS 语法检查）。

### 1.3 iOS Safari 添加到主屏幕 / 分享卡片图标与 Web App Manifest 修复
- [sentry-viewer.py](../../sentry-viewer.py)：
  - 内嵌 180×180 纯白不透明底 RGB PNG（`APPLE_TOUCH_ICON_B64`，无透明通道），避免 iOS SpringBoard 将透明四角涂黑。
  - 新增纯标准库 `_flatten_rgba_png_on_white()` 与 `apple_touch_icon_bytes()`：用户上传自定义透明 PNG 品牌图标时自动合成为纯白不透明底 RGB PNG 并按 `(path, mtime_ns, size)` 缓存；在 `brand_clear_files()` 中同步清理缓存。
  - 新增 `web_manifest_bytes()`（`/manifest.json`，采用 `"display": "browser"` 确保添加到主屏幕后以标准浏览器标签页打开、不进入无地址栏独立 WebClip 容器，避免 iOS WebApp 限制视频自动播放；同步含真实 PNG 尺寸 `_png_size_str()`、`brand_name()` 与 `?v=<mtime>` 破缓存参数）。
  - 主页 `HTML` 与登录页 `LOGIN_HTML` `<head>` 均补齐 `<link rel="apple-touch-icon" sizes="180x180" ...>`、`<meta name="apple-mobile-web-app-title" ...>` 与 `<link rel="manifest" ...>`（严禁设置 `apple-mobile-web-app-capable`）。
  - 在 `_gate()`、`do_HEAD()`、`do_GET()` 统一免登录放行 `/manifest.json` 及 `^/apple-touch-icon(?:-\d+x\d+)?(?:-precomposed)?\.png$` 全部常见变体。
- [tests/test_apple_touch_icon.py](../../tests/test_apple_touch_icon.py)：新增 3 项 HTTP/单测，覆盖未登录态 `GET`/`HEAD` 全变体返回 `200 OK`、透明 PNG 自动铺白合成与精确像素断言、`display == "browser"`、主页与登录页 `<head>` 标签检查（且不含 `apple-mobile-web-app-capable`）及未授权接口隔离。

## 2. 本地测试与 F50 真机验收

- **本地测试**：
  - `py_compile` 通过；
  - `python -B -m unittest tests.test_ota_history tests.test_apple_touch_icon`：**10/10 通过**；
  - `node tests/test_header_stability.cjs`、`node tests/test_storage_ui.cjs`：**全部通过**；
  - 此前 A 类命名单测（`test_setup_wizard`、`test_ffmpeg_system`、`test_video_codec`、`test_deploy_layer1`）：**43/43 通过**。
- **F50 真机部署与接口/浏览器验收（`10.10.1.240`）**：
  - 免登录 `HEAD` + `GET` 访问 `/apple-touch-icon.png`、`/apple-touch-icon-precomposed.png`、`/apple-touch-icon-180x180.png`、`/apple-touch-icon-180x180-precomposed.png`、`/apple-touch-icon-152x152.png`、`/apple-touch-icon-120x120.png` 均返回 `200 OK`（实机自定义 `logo.png` 已自动铺白为 `512×512 depth=8 color_type=2` 不透明 RGB PNG，17,356 B）；`/manifest.json` 返回 `200 OK`（`application/manifest+json; charset=utf-8`）。
  - 独立桌面标签页浏览器验收（原生桌面视口，未改视口与缩放，验收完毕已关闭临时标签页）：
    - `http://10.10.1.240:8080/login`：主标题 `SentryPod`，副标题 `SentryPod · Tesla Dashcam Hub`，0 控制台报错；
    - `http://10.10.1.240:8080/apple-touch-icon.png`：纯白不透明方底双胶囊图标清晰无黑角；
    - `http://10.10.1.240:8080/` 与「设置 → 更新」：`/manifest.json?v=1795956875` `200 OK`（确认 `"display":"browser"`，不含 `"standalone"`），近期更新记录卡片固定 `260px` 展示 5 个版本且内部平滑滚动；Chrome Performance Trace 实测点击「检查更新」与切换「自动更新」全程 **`CLS: 0.00`**（0px 偏移）；控制台 **0 报错 / 0 警告**，网络请求全部成功。
