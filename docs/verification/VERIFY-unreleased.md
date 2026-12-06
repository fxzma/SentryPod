# 工程改动与真机验收（未发布）

## 1. 历史遗留清理与两处顺手缺陷修复（第一批 + 第二批）

### 1.1 废弃脚本、配置项、重复图标与失效测试清理
- **删除已停用文件（10 个）**：
  - `openwrt/init.d/tesla-setup`、`scripts/tsf-check.sh`、`scripts/tesla-img.sh`、`assets/sentrypod-logo.png`；
  - 6 个长期脱离 CI 且指向旧 DOM/接口的失效 Playwright 脚本：`tests/test_sentry_parts_browser.py`、`tests/storage_browser.py`、`tests/theme_controls.py`、`tests/viewer_performance_browser.py`、`tests/replay_browser.py`、`tests/recording_browser.py`。
- **同步清理引用与文档**：
  - `.gitignore` 移除已无关联的 `*.apk`；
  - `.github/workflows/verify.yml` 移除对 `tesla-setup` 的 `ash -n` 校验；
  - `scripts/build-run-installer.py` 与 `scripts/install-f50.py` 移除对 `tesla-setup`、`tesla-img.sh`、`tsf-check.sh` 及废弃配置项 `TSF_USB_TIMEOUT`、`TSF_RECENT_KEEP_MIN` 的安装与写入（保留 `TSF_RECENT_ROLL_MIN` 供 `tesla-live-sync.py` 使用，保留 `scripts/setup-wizard.py` 内升级兼容 `_disable_setup_service()`）；
  - `openwrt/tesla-sentry.conf.example` 移除 `TSF_USB_TIMEOUT`、`TSF_RECENT_KEEP_MIN`；
  - 更新 `docs/INSTALL-F50.md` 第 5 节（对齐两区直分、1–2047 GiB 车机 U 盘上限、512 MiB 卡防写爆与 8 GiB 机身系统保留空间）及 `docs/AI-INSTALL.md` 第 1 节（移除 `tesla-setup` 提示）。

### 1.2 后端 Python 死代码与废弃路由清理
- `sentry-viewer.py`：
  - 移除废弃路由：`GET /api/stitch/dl`、`POST /api/stitch`、`GET /api/playback-preview/part.ts`、HTTP `?cache_only=1` `204` 分支及 `/api/sentry-preview/*` 旧路由别名（保留 `GET /api/stitch/status`、`STITCH_JOBS`、`STITCH_DIR`、`_queue_stitch_job` 及内部 `preview_part(..., cache_only=True)` 供 `/api/playback-preview/warm-next` 使用）；
  - 移除零引用死代码与重复辅助函数：`_normalize_ota_notes`、`_ota_sha256_ok`、`_ota_resolve_manifest_dest`、`_ota_sidecars`、`_png_chunk`、`_PRUNED_CACHE` / `_PRUNED_CACHE_LOCK` / `_invalidate_pruned_cache` / `_pruned_events`、`_patch_moov_chunk_offsets`、`_mp4_box`、`_is_legacy_preview_disk_file`、`RECENT_ROLL_MIN` / `RECENT_KEEP_MIN` / `roll_recent`、`_sniff_image_type`、`_feishu_upload`、`_wm_tw` / `_ass_pts` / `_ass_circle` / `_ass_rrect` / `_ass_wheel`、`_stream_covers`、`_cam_of`、`_stitch_worker`、`start_stitch`、`_pb_decode` / `_strip_emulation` / `_sample_tesla_sei`；从 `OTA_SIDECARS` 移除已删 `scripts/tesla-img.sh` 与 `scripts/tsf-check.sh`。
- `export_worker.py` / `preview_engine.py`：将 `queue_stitch_job()` 迁至 `export_worker.py`，从 `preview_engine.py` 删除已停用的 `stitch_worker()` / `start_stitch()` / 旧 `queue_stitch_job()`（-139 行）。
- `ota_updater.py`：删除废弃的 `ota_sidecars()` 与非 F50 的 `systemctl` / `/etc/init.d/sentry-viewer` 重启分支（-85 行）。
- `vpu_codec.py`：删除零引用 `_read_mp4_keyframes()` 及已废弃的 `transport == "ts"` mpegts 分片器分支（完整保留 `m4s` 与自定义 MSE `mp4` 路径）。
- `diag_logger.py`：删除未使用的 `current_level()`。
- 同步更新关联单测：`tests/test_exfat_partitions.py`、`tests/test_image_media.py`、`tests/test_recording_management.py`、`tests/test_export_regressions.py`、`tests/test_architecture_hardening.py`、`tests/test_setup_wizard.py`、`tests/test_wave3_quality_vpu.py`。

### 1.3 前端 HTML / JS / CSS / i18n 精简与两处实际缺陷修复
- **缺陷修复**：
  1. `web/js/30-player-ui.js`：`showDriveVideoLock()` 原调用不存在的 `window.__sentryDiag.log(...)` 导致车机非 P 挡拦截事件始终静默丢失，现更正为调用实际诊断全局入口 `window.diagMark('park_lock', 'video render blocked by browser (non-P gear)', 'WARN')`；同步更新 `tests/test_drive_lock.cjs`。
  2. `web/css/20-themes-storage.css`：补回此前存储改版中遗失的 `.storage-policy` 卡片容器样式（用于 `#vc-card`、`#adb-card`）与 `.policy-switch` 拨动开关样式（用于 `#adb-toggle`，并补充 `#adb-badge` 固定最小宽度与 `prefers-reduced-motion` 适配），避免 USB 调试开关退化为未修饰原生复选框且保持零布局偏移。
- **死代码与冗余样式/词条清理**：
  - `web/index.html`：移除永久隐藏或已废弃节点 `<input type="date" id="dpick">`、`<span class="sxh-vrt">`（`#sxh-az`）、`<button id="ghud-pill">` 及 `<div class="mask" id="mask">`。
  - `web/js/{00,10,20,30,40,50,60,75,80}*.js`：移除 119 行浏览器端旧 Canvas 水印渲染器（`rrPath`/`wmPill`/`drawWm`/`wmApWheel`）、70 行旧 `part.ts`/`cache_only=1` 预热（`prepareNextParts`/`cachePreviewFiles`）、空函数 `renderSegmentButtons` / `positionStorageBudget`、死函数（`langName`/`toggleStor`/`EMPTY_HTML`/`camShort`/`toggleDetail`/`closeFileInfo`/`fmtName`/`expChk`/`doExport`/`doPushFeishu`/`cycleSpeed`/`syncHudClock`）及失效 DOM 查询（`#cambar`/`#clipbar`/`#ic-fold`/`#sxh-time`/`#sxh-az`/`#ghud-pill`/`#mask`/`#area-usb`/`#area-archive`/`.player .ptop`/`viewMode`）。
  - `web/css/{00,10,20,30}*.css` 与 `sentry-viewer.py`：清理 55+ 组零命中旧样式选择器（旧 `.livep/.lv*`、`.cambar`/`.clipbar`/`.ptop`/`.infocard`/`.ic-*`、旧 `.storage-*` 栅格、`.chip`/`.storbar`/`.syscell`/`.pbar`/`.mask`/`.ghud-pill*` 等）及未使用 CSS 变量 `--amberb`。
  - `web/i18n/*.json`：在 9 种语言包中严格按全仓零引用校验统一裁剪 61 条废弃词条（256 → 195 条/语言）。
  - 重新编译 `static/*` 体积变化：
    - `static/index.html`：`76,274 → 75,606 B`
    - `static/app.css`：`182,301 → 161,146 B`（`-21.2 KB`）
    - `static/app.js`：`476,410 → 461,801 B`（`-14.6 KB`）
    - `static/i18n.json`：`150,889 → 96,448 B`（`-54.4 KB`）
  - 同步更新关联前端单测：`tests/test_drive_lock.cjs`、`tests/test_player_stage_ux.cjs`、`tests/test_telemetry_state.cjs`、`tests/test_gforce_hud.cjs`、`tests/test_live_follow.cjs`。

### 1.4 外层工作区与 F50 实机历史残留清理（第二批）
- **本机外层工作区 `D:/AI/F50/`**：清理 16 项历史临时产物/克隆目录/诊断解压包与 `dist/` 中 54 个旧版本安装包（仅保留 `26.6.4`–`26.6.6` 与 `ffmpeg-arm64-7.0.2-static.tar.xz`），共释放 **326.7 MB**；核心目录（`private-src/`、`private-keys/`、`scripts/`、`docs/`、`f50-device-source/`、`AGENTS.md`）完整未动。
- **F50 实机 `/opt/tesla-sentry/`**：清理历史 `sentry-viewer.py.bak-*`、陈旧 `sentry-viewer.bak.py`、`tesla-live-sync.py.bak-*`、`bak-pre-26.0.34`、`backup-storage-20261121T082213Z`、`.storage-stage-kbus0ygr`、`storage-local-backup-status.json`、17 个历史 `ui-*/storage-ui-*/playback-*` 测试目录以及已删 `tesla-img.sh`/`tsf-check.sh`，目录占用从 **81.7 MB 降至 25.8 MB**（释放 **55.9 MB**）；全部用户配置与凭据完整保留。

---

## 2. 验证结果
- **本机 Python 单元测试**：全部 **32 个测试文件、356 / 356 用例全部通过**（含 `test_architecture_hardening` 9/9、`test_exfat_partitions` 23/23、`test_export_regressions` 13/13、`test_image_media` 10/10、`test_install_f50` 28/28、`test_storage_resize` 17/17、`test_video_codec` 31/31、`test_wave3_quality_vpu` 7/7 等）。
- **前端构建与 Node 单元测试**：`python -B scripts/build-web.py --check --check-js` 全部 6 个静态产物校验通过；全部 **15 / 15** 个 `tests/*.cjs` 用例全部通过（含 `test_drive_lock.cjs` 7/7）。
- **`.run` 安装包干跑构建自检**：`scripts/build-run-installer.py --allow-dirty` 成功打包 62 个文件（`1,030,831 B`），校验后删除临时测试包。
- **源码保密合规检查**：仓库内无任何私有驱动/硬编解码源码或未剥离构建产物残留。
- **F50 实机部署与健康验收（`root@10.10.1.240`）**：
  - 原子部署更新后的 6 个后端 `.py` 模块与 4 个 `static/*` 产物，执行 `python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check` 返回 `ok 26.6.6`；
  - 重启 `/etc/init.d/tesla-viewer` 运行正常（`SERVICE_RUNNING=yes`），10 个文件落盘 SHA-256 与本机 100% 一致；
  - 实机核对 `static/app.css` 已含 `.policy-switch`/`.storage-policy`、`static/app.js` 已切换 `window.diagMark('park_lock'`、`static/index.html` 已移除废弃节点且保留 `#adb-toggle`；`/api/ver` 返回 `26.6.6`，首页 `/` 返回 HTTP 200，`logread` 无服务异常报错。

---

## 3. 代码结构瘦身（第三批第 3 项）

### 改动清单
- **`ota_updater.py` & `scripts/update-ota-manifest.py`**：
  - 将 `LOCAL_OTA_HISTORY` 由 24 个历史版本（回溯至 `26.0.54`，215 行）精简为与 `version.json` 一致的最近 9 个版本（`26.6.6`–`26.5.0`，-129 行），同步更新 `tests/test_ota_history.py` 对应兜底用例。
  - 在 `scripts/update-ota-manifest.py` 中自动随 `files_sha256` 同步刷新 `version.json` 的 `"files"` 列表，消除后续发版时的手工漂移（未改当前已签名的 `26.6.6` `version.json`）。
- **移除 32 个无外部/单测依赖的自委托 `_sidecar_mod` 包装函数**：
  - 将 `ota_updater.py`（8 处）、`preview_engine.py`（21 处）、`notify_service.py`（24 处）、`watermark_ass.py`（2 处）、`export_worker.py`（2 处）内部原经 `host.<wrapper>` 绕回主程序再转调本模块的 57 处调用改为直接本模块调用，并从 `sentry-viewer.py` 删除对应 32 个包装函数（-137 行）。
- **收拢被新版外壳完全覆盖的冗余 CSS 规则**：
  - 合并 `web/css/20-themes-storage.css` 与 `web/css/30-fullscreen-hud.css` 中被后置规则完全覆盖的旧 `#grid` / `.player` / `.watch-list` / `@media (orientation:landscape) and (max-height:550px)` 重复块，重建后 `static/app.css` 进一步由 `161,146 B` 降至 `159,743 B`。
- **清理 `26.0.0` 之前旧命名验收归档**：
  - 删除 `docs/verification/VERIFY-replay.{37,38,39,40}.md` 4 份旧命名归档，并同步移除 `CHANGELOG.md` 底部对应 4 处失效链接。

### 验证结果
- `python -B scripts/build-web.py --check-js` 全部 6 个前端静态产物校验通过；全部 **15 / 15** 个 Node `.cjs` 单测通过。
- 全部受影响的 **11 个 Python 测试文件（128 / 128 用例）**通过（`test_ota_history`、`test_pushplus_notify`、`test_feishu_push_opt`、`test_export_regressions`、`test_watermark_speed`、`test_sentry_resume`、`test_video_codec`、`test_wave3_quality_vpu`、`test_http_keepalive`、`test_diag_logger`、`test_architecture_hardening`）。
- F50 真机部署验证（`root@10.10.1.240`）：原子更新 6 个后端 `.py` 与 `static/app.css`，`--ota-check` 返回 `ok 26.6.6`，`/etc/init.d/tesla-viewer` 重启正常，7 个文件落盘 SHA-256 100% 匹配，`/api/ver` 返回 `26.6.6`、首页 `/` HTTP 200。
