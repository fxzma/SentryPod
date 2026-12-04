# 未发布工程改动与真机验收记录

> 基准版本：`26.4.1`  
> 验证设备：`root@10.10.1.240`（F50 实机，`http://10.10.1.240:8080`）  
> 验证日期：`2026-12-04`

---

## 一、工程改动明细（方案 1A：前端静态资源模块化外置）

1. **模块化拆出前端源码与零依赖构建脚本**（`web/`, `scripts/build-web.py`, `static/`）
   - 将原内嵌在 `sentry-viewer.py` 中的 HTML、CSS、JS 与 9 语种国际化字典拆分为可维护模块：
     - `web/index.html`（936 行，使用 `__THEME_HEAD__`、`/static/app.css?v=__CSS_VER__`、`window.__TSF_BOOT__` 与 `/static/app.js?v=__JS_VER__`）。
     - `web/css/`（4 个样式分片：`00-base-layout.css`、`10-player-panels.css`、`20-themes-storage.css`、`30-fullscreen-hud.css`）。
     - `web/js/`（9 个功能分片：`00-state-i18n.js` ~ `80-ota-wraps-boot.js`，仅 2 处模板占位符通过 `window.__TSF_BOOT__` 桥接）。
     - `web/i18n/`（9 语种格式化 JSON：`de`/`en`/`es`/`fr`/`it`/`ja`/`ko`/`nl`/`ru.json`，保留既有运行时 i18n 补丁）。
   - 新增纯标准库零依赖构建脚本 `scripts/build-web.py`（支持 `--check` 产物一致性校验与 `--check-js` 调 `node --check` 语法检查），生成设备运行时产物：
     - `static/index.html`（`68,009` B，sha12 `44bc79346648`）
     - `static/app.css`（`154,267` B，sha12 `edb821c6904b`）
     - `static/app.js`（`370,863` B，sha12 `d32782105157`）
     - `static/i18n.json`（`130,828` B，sha12 `e8341d841e74`）

2. **主服务瘦身、强缓存与旧版 OTA 自愈**（`sentry-viewer.py`）
   - `sentry-viewer.py` 从 `25,869` 行精简至 `15,156` 行（减少 `10,713` 行，文件大小 `670.9 KB`）。
   - 移除内嵌 130 KB `LANG_TABLE` 与 10,828 行 `HTML`，改为通过 `_static_search_paths()`、`_load_i18n_table()` 与 `_load_html_template()` 按需读取并缓存（独立 `--ota-check` 缺少 `static/` 时平滑降级）。
   - 新增 `static_asset_representations(rel)` 缓存静态资源的 identity/gzip 表示及 12 位 SHA-256 内容版本哈希；`/static/app.css` 与 `/static/app.js` 纳入 `_gate()` 白名单并接入 `_viewer_text()`，当 `?v=<sha12>` 匹配时下发 `Cache-Control: public, max-age=31536000, immutable` 并支持 `If-None-Match` -> `304 Not Modified`。
   - 将 4 个前端运行产物纳入 `OTA_SIDECARS` 与 `OTA_SIDECAR_ALLOW_CREATE`，静态资源单文件 OTA 上限放宽至 `2 MiB`，`_ota_stage_components()` 对核心前端资源实施严格 SHA-256 校验失败即中止；新增 `_ota_ensure_web_assets()` 在启动阶段 `_hls_boot_init()` 及请求缺失时自动补拉，确保 `<= 26.4.0` 旧版设备直接 OTA 升级后无缝自愈。

3. **安装器、打包与 CI 同步**（`scripts/install-f50.py`, `scripts/build-run-installer.py`, `.github/workflows/verify.yml`）
   - `scripts/install-f50.py` 在 `install()`、`overwrite_install()`、`upgrade()` 三条路径统一部署全部 5 个 `static/*` 文件（权限 `0o644`）。
   - `scripts/build-run-installer.py`（及复用的 `build-openwrt-apk.py`）在 `INCLUDE_FILES` 中加入 `static/{index.html,app.css,app.js,i18n.json}`，不打包 `web/` 源码目录，保持 `.run` 安装包 `< 1 MiB`。
   - `.github/workflows/verify.yml` 新增 `python3 -B scripts/build-web.py --check --check-js` 门禁，确保每次提交 `web/` 与 `static/` 严格同步且 JS 零语法错误。

4. **全量测试套件迁移与回归覆盖**（`tests/*.cjs`, `tests/test_*.py`）
   - 全部 13 个 `tests/*.cjs` 套件与 5 个读取前端源码的 Python 测试迁移至读取外置 `static/app.js` / `static/app.css` / `static/index.html`。
   - 在 `tests/test_architecture_hardening.py` 新增 `test_7_external_static_web_assets_caching_builder_sync_and_ota_self_heal`，覆盖产物同步、哈希缓存头、`304` 协商、安装器清单与旧版 OTA 补拉自愈。

---

## 二、测试与真机验收结果

- **本地自动化验证**：
  - `python3 -B scripts/build-web.py --check --check-js`：PASS。
  - 全量 **28/28** 非浏览器 Python 测试套件 + **13/13** JS（`.cjs`）测试套件 = **41/41 全部通过**（含 `test_setup_wizard.py` `.run < 1 MiB` 体积门禁与 `test_homepage_perf.py`）。
- **F50 实机部署与 HTTP 接口自检**（`10.10.1.240`）：
  - 部署 `sentry-viewer.py`（`670.9K`）与 `static/{index.html,app.css,app.js,i18n.json}` 至 `/opt/tesla-sentry/`，`--ota-check` 返回 `ok 26.4.1`，服务重启正常。
  - `GET /` 返回 `200`（`gzip=20,670 B`，`plain=68,178 B`，`Cache-Control: private, no-cache`），页面正确引用 `/static/app.css?v=edb821c6904b` 与 `/static/app.js?v=d32782105157`。
  - `GET /static/app.css?v=edb821c6904b` 返回 `200`（`gzip=30,929 B`，`Cache-Control: public, max-age=31536000, immutable`），携带 `If-None-Match` 返回 `304`。
  - `GET /static/app.js?v=d32782105157` 返回 `200`（`gzip=101,089 B`，`Cache-Control: public, max-age=31536000, immutable`），携带 `If-None-Match` 返回 `304`。
  - `GET /i18n/en.json?v=26.4.1` 返回 `236` 条完整英文译文。
- **F50 真机桌面浏览器轻量冒烟**（独立新标签页、真实桌面视口）：
  - 75 个网络请求零 4xx/5xx（`/` `304`，`/static/app.css?v=edb821c6904b` `200`，`/static/app.js?v=d32782105157` `200`，`/static/hls.light.min.js?v=1.7.4` `200`）；控制台 **0 JS 报错、0 未捕获异常、0 警告**。
  - 首页品牌/主题/遥测栏/事件卡片、点开哨兵录像（`07:40:41`，`0.64 MB/s` 正常出画与时间线/控件交互）及「设置 → 存储分配」两区滑块与卡片均渲染正常、零布局错位，临时验证标签页已关闭。
