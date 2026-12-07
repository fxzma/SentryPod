# 工程改动与真机验收（26.6.7）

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

---

## 4. 下线老离线 `.tar.gz` 打包体系与清除手写 MSE `part.mp4` 兜底引擎（第三批第 1、2 项）

### 4.1 下线老离线 `.tar.gz` 运行时打包体系
- **删除脚本（2 个）**：`scripts/build-offline-package.py`、`scripts/check-runtime.py`。
- **精简安装与依赖校验链路**：
  - `scripts/build-run-installer.py`：移除 `scripts/check-runtime.py` 打包条目（`.run` 打包清单缩至 61 个文件，`1,021,063 B`）。
  - `install.sh`、`bootstrap-f50.sh`、`scripts/install-f50.py`、`scripts/setup-wizard.py`：移除随包 `runtime/`（独立 Python 3.13 musl 运行时）与 `media/manifest.json` 离线包分支；保留 `install.sh`、`bootstrap-f50.sh`、`.run` 单文件安装器及 `--allow-system-ffmpeg` 参数兼容。
  - `scripts/ffmpeg-system.py`：移除老离线随包 `media/manifest.json` 的 `bundle_files()` / `check_bundle()` / `install()` / `verify_installed()` 及 `--install` / `--bundle-check` / `--verify-installed` 分支，新增 `--check` 参数与文档对齐，完整保留 `--ensure`、`--upgrade-static` 与网页离线 `.tar.xz`/`.tar.gz` 上传安装（`--archive`）。
  - `docs/INSTALL-F50.md`、`README.md`：移除旧离线 `.tar.gz` 完整包章节与引用。
  - 同步更新单测：`tests/test_ffmpeg_system.py`（改以本地归档路径覆盖原子替换回滚与非 ARM64 ELF 拒绝）、`tests/test_install_f50.py`、`tests/test_deploy_layer1.py`、`tests/install_shell_linux.py`。

### 4.2 清除前端 292 行手写 MSE `part.mp4` 兜底引擎与后端对应路由
- **前端（`web/js/20-player-engines.js`、`web/js/30-player-ui.js`）**：
  - 删除 `previewStream()` 中 292 行手写 MSE `part.mp4` 拉流循环，仅保留 `hls.js`（fMP4 HLS）与原生 HLS（`index.m3u8`）两条主路径；并在 `previewStream()` 的 `hls.js` 分支补齐与 `origHlsStream()` 一致的 iOS 17.1+ `ManagedMediaSource` `disableRemotePlayback = true` 保护；`usesPreviewParts()` 同步收口为 `hlsPreview || usesHlsJs(curQ)`。
  - 重新编译前端静态产物：`static/app.js` 由 `461,801 B` 降至 `447,754 B`（`-14.0 KB`）。
- **后端（`sentry-viewer.py`、`preview_engine.py`、`vpu_codec.py`）**：
  - `sentry-viewer.py`：从 `/api/playback-preview/*` 路由正则移除 `part.mp4`，`transport` 收口为唯一 `"m4s"`。
  - `preview_engine.py`：移除 `valid_preview_bytes()` / `valid_preview_part()` 的 `transport == "mp4"` 分支，移除 `encode_preview_parts()` 中非 `m4s` 临时文件、`publish()` 旧循环及非 `m4s` 软解回退死分支。
  - `vpu_codec.py`：移除 `build_preview_parts_cmd()` 中软/硬编两条路径的非 `m4s` `-f segment -segment_format mp4` 分支，完整保留 `vpu_transcode`、异构混合脉冲与 fMP4 HLS 封装。
- **同步迁移单测**：`tests/test_preview_request_budget.cjs`、`tests/test_overview_recovery.cjs`、`tests/test_seek_drag.cjs`、`tests/test_sentry_resume.py`、`tests/test_video_codec.py`、`tests/test_wave3_quality_vpu.py`。

### 4.3 验证结果
- **全量本机 Python 单元测试**：全部 **32 个测试文件、349 / 349 用例全部通过**（0 失败）。
- **前端构建与 Node 单元测试**：`python -B scripts/build-web.py --check --check-js` 全部 6 个静态产物校验通过；全部 **15 / 15** 个 `tests/*.cjs` 用例全部通过。
- **Shell 语法与 `.run` 构建自检**：在 F50 实机 BusyBox `ash -n` 校验 `install.sh` 与 `bootstrap-f50.sh` 均返回 `0`；`scripts/build-run-installer.py --allow-dirty` 打包 61 个文件（`1,021,063 B`）通过后删除临时文件。
- **F50 真机部署验收（`root@10.10.1.240`）**：
  - 原子更新 `sentry-viewer.py`、`preview_engine.py`、`vpu_codec.py`、`ffmpeg-system.py` 与 `static/app.js` 共 5 个文件；
  - `python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check` 返回 `ok 26.6.6`，`python3 -B /opt/tesla-sentry/ffmpeg-system.py --check` 返回「视频依赖检查通过。」；
  - `/etc/init.d/tesla-viewer restart` 后 `SERVICE_RUNNING=yes`，5 个文件落盘 SHA-256 与本机 100% 匹配，部署后的 `sentry-viewer.py` 与 `static/app.js` 中 `part.mp4` 命中均为 `0`，`/api/ver` 返回 `200 {"v": "26.6.6"}`，首页 `/` 返回 HTTP `200`，`/opt/tesla-sentry` 占用 `25.6 MB`，`logread` 无服务报错。

---

## 5. 取消 Web 安装向导 6 位配对码并优化局域网地址展示

### 改动清单
- **`scripts/setup-wizard.py`**：
  - 移除安装向导 6 位配对码门槛（移除 `token` / `/tmp/tsf-setup-token` / `verify_pin` / `is_authorized` / `/api/setup/unlock` / `tsf_setup_sid` Cookie 与前端第 0 步解锁卡片），浏览器打开 `http://<F50-IP>:8088/` 直接进入第 1 步环境自检。
  - 在 `WizardHandler.do_POST()` 增加同源校验 `_check_same_origin()`（核对 `Origin` 与 `Host` 及 `Sec-Fetch-Site`，拦截跨站浏览器写请求返回 `403`），配合格式化/清除旧版既有的二次确认护栏保障安全。
  - 改进 `detect_lan_ips()`：优先筛选 `br-lan` / `eth*` / `wlan*` / `usb*` 等局域网地址，过滤蜂窝 `sipa_eth*` / `wwan*` / `rmnet*` 不可达 CGNAT 地址，避免终端首行输出无法打开的蜂窝 IP。
- **文档与测试**：
  - 同步更新 `README.md`（同步补齐 32G 普通版机型说明与清理旧离线包提示）、`docs/INSTALL-F50.md`、`docs/AI-INSTALL.md` 与 `tests/test_setup_wizard.py`。

### 验证结果
- `python -B tests/test_setup_wizard.py`：**13 / 13 用例全部通过**（含嵌入式 JS 语法检查、直连免配对码全流程、跨站 `Origin`/`Sec-Fetch-Site` 拦截 `403`、`detect_lan_ips()` 优先选 `br-lan`、以及 `.run` 自解压包构建）。
- **全新 F50 实机验收（`192.168.77.1`，MU300 `v2026.11.02.1` / OpenWrt `25.12.6`）**：
  - 使用新打包 `.run` 启动 `8088` 安装向导，终端仅打印 `http://192.168.77.1:8088/`（不再输出蜂窝 `10.8.247.95` 与配对码，且不再生成 `/tmp/tsf-setup-token`）；
  - 实测免 Cookie 直连 `GET /`（`200`，无 `pin-input`）、`GET /api/setup/ping`（`unlocked: true`）、`GET /api/setup/env`（`200`，`can_proceed: true`）、`GET /api/setup/cards`（`200`）；跨站 `POST /api/setup/cards/format`（`Origin: https://evil.example`）返回 `403 拒绝跨站请求`。

---

## 6. 修复全新安装向导第 2 步旧卡死锁与实测发现的安装体验问题

### 改动清单
- **`scripts/setup-wizard.py`**：
  - 修复已挂载旧 TF 卡空间不足（`< 16 GiB`）或含旧 `tesla-sentry/` 目录时的死锁：已挂载外置卡在卡片内始终保留「清空并重新格式化为 ext4…」（自动先安全卸载 `/mnt/mmc`，保留设备名二次确认）；检测到 `has_tesla_sentry` 时同步提供「保留卡内录像直接安装」（走覆盖迁移）并阻断盲目进入第 5 步触发路径冲突；
  - 修正卡片状态徽章与底色：空间不足显示红框与 `空间不足（剩 X GiB）`，含旧版数据显示橙框与 `含旧版数据 · 待选择处理`，不再误显示绿色 `已就绪`；挂载成功后仅在空间达标且无冲突旧数据时才提示可继续下一步；
  - 精简第 2 步第三张模式卡标题为「双存储分工」并设置 `white-space:nowrap` 与 `flex-wrap:wrap`，消除孤字折行；补充未插卡空态对「插卡断电重启需重跑安装器」的提示；为 `ThreadingHTTPServer` 启用 `allow_reuse_address` 并捕获端口占用输出友好中文提示。
- **`scripts/prepare-card.py`**：
  - `_write_mbr_python()` 写入 512B MBR 时同步清零紧随其后的扇区 1–7（偏移 `512..4096`），清除旧整盘 superfloppy ext4（偏移 `1024`）残留超级块；
  - `discover_cards()` 对受保护系统磁盘（如 `mmcblk0`）不再序列化 75 个 Android 小分区明细（返回 `partitions: []` + `partition_count`），`/api/setup/cards` 响应由 `~22 KB` 降至 `1.8 KB`。
- **`bootstrap-f50.sh` & `docs/AI-INSTALL.md`**：
  - `find_legacy_ext4_mount()` 跳过与 `/` 根分区块设备相同的 `/mnt/mu300-disk`，消除全新 MU300 上 `/dev/loop0` 的误报旧盘警告；
  - 更新 `docs/AI-INSTALL.md` 第 3 节探测命令以兼容无 `lsblk` 的 OpenWrt `25.12.6` 并过滤 `mmcblk0p*`。

### 验证结果
- `tests/test_setup_wizard.py` **14 / 14 通过**（新增整盘已挂载 ext4 自动卸载重分区、superfloppy 超级块擦除与受保护盘分区列表裁剪用例）；`tests/test_deploy_layer1.py` **6 / 6 通过**；F50 实机 BusyBox `ash -n bootstrap-f50.sh` 返回 `0`。
- 全新 F50 实机（`192.168.77.1`）已部署更新后的 `.run` 并重启 `8088` 向导：`/api/setup/cards` 响应由 `~22 KB` 缩至 `1,827 B`，准确返回 `mounted.free_bytes` 与 `has_tesla_sentry: true`，待用户直接在浏览器页面实测格式化旧卡并走完第 3–5 步。

---

## 7. 消除安装向导第 1/2 步重复确认并精简向导文案（P14）

### 改动清单
- **`scripts/install-f50.py`**：
  - `detect_existing_install()` 新增 `card_data_only` 标志：当设备机身无 `/opt/tesla-sentry`、`/etc/tesla-sentry.conf` 与服务脚本、仅外置 TF 卡上存在旧 `/mnt/mmc/tesla-sentry` 目录时标为 `True`，方便向导区分「本机已有安装」与「全新设备插了旧卡」。
- **`scripts/setup-wizard.py`**：
  - 新增 `POST /api/setup/clean-existing`（受同源校验与 `CLEAR` 二次确认保护）：本机确实存在旧安装且用户选择「清除并重装」时，在第 1 步当场调用 `Installer.clean_existing()` 立即删除旧程序、配置与旧 `tesla-sentry/` 目录并释放真实可用空间，消除延迟至第 5 步删除导致的第 2 步空间不足重复拦截与第 3 步容量核算失真；
  - 第 1 步在 `card_data_only` 场景下不再弹出旧版拦截与 `CLEAR` 确认，统一交给第 2 步存储页一次选择「清空并格式化为 ext4…」或「保留录像直接安装」；同时修正第 2 步直接点击「保留录像直接安装」失败时的错误提示归属至 `#card-msg`；
  - 精简第 1～5 步全部说明文案、字段提示与重复横幅；F50 普通版隐藏不可用的三模式选择网格，仅保留精简机身状态条与 TF 卡操作卡片；`WIZARD_HTML` 与响应体积进一步精简。
- **`tests/test_setup_wizard.py`**：
  - 新增 `card_data_only` 识别用例与 `/api/setup/clean-existing` 校验/即时清除用例。

### 验证结果
- `tests/test_setup_wizard.py` **15 / 15 通过**（含 Node 嵌入式 JS 语法校验）；`tests/test_install_f50.py` **25 / 25 通过**。
- 全新 F50 实机（`192.168.77.1`）已重新打包上传并重启 `8088` 向导（未改动 `/mnt/mmc`）：
  - `GET /` 返回 `200`（`52,098 B`）；
  - `GET /api/setup/env` 返回 `200`，`can_proceed: true`、`exists: true`、`card_data_only: true`（第 1 步不再弹 `CLEAR` 拦截）；
  - `GET /api/setup/cards` 返回 `200`，准确识别 `/dev/mmcblk1`（`free_bytes: 10705735680`、`has_tesla_sentry: true`）。

---

## 8. 外置 TF 卡格式化实时进度与速度优化（P16）

### 改动清单
- **`scripts/prepare-card.py`**：
  - 新增 `Mke2fsProgressParser` 与基于 Linux `pty.openpty()` 的 `_run_mkfs_with_progress()`：实时解析 `mke2fs` / `mkfs.ext4` 输出的退格刷新计数器（`Discarding device blocks` / `Allocating group tables` / `Writing inode tables` / `Creating journal` / `Writing superblocks`），输出单调递增百分比、阶段名与实时计数明细；
  - `format_card_ext4()` 新增可选 `progress_cb` 回调（覆盖卸载旧挂载、创建 MBR 分区表、`mkfs.ext4` 各子阶段与挂载数据盘），并为 `mkfs.ext4` 增加 `-E nodiscard` 以缩短格式化等待并避免 256G/512G 大卡触发 300s 超时。
- **`scripts/setup-wizard.py`**：
  - `POST /api/setup/cards/format` 在 `async: true` 时先完成设备护栏与二次确认校验后后台执行格式化并返回 `202`（未传 `async` 保持原同步 `200` 兼容）；
  - 新增 `GET /api/setup/cards/format-progress` 返回真实进度百分比、阶段、明细、已用秒数及基于真实吞吐计算的预计剩余时间（`percent >= 12` 且 `elapsed >= 2s` 才给出 ETA）；
  - 第 2 步前端新增 `#fmt-prog` 进度条，按 300ms 轮询刷新并在页面刷新时自动重连正在运行的格式化任务。
- **`tests/test_setup_wizard.py`**：
  - 新增 `Mke2fsProgressParser` 实机 PTY 退格流与 `-E nodiscard` 解析用例，以及异步格式化与 `/api/setup/cards/format-progress` 端到端用例。

### 验证结果
- `tests/test_setup_wizard.py` **17 / 17 通过**（含嵌入式 Node JS 语法检查、PTY 退格流解析、异步进度轮询与安全护栏）。
- **全新 F50 实机（`192.168.77.1`，ARM64 / `mke2fs 1.47.3`）验收**：
  - 实机对 64 MiB 临时镜像运行 `_run_mkfs_with_progress()`，实时捕获全部 8 条阶段与计数进度事件（`10% 分配块组表 0/8 组 → 22% 已完成 → 22% 写入索引节点表 0/8 组 → 68% 已完成 → 72% 创建文件系统日志 4,096 块 → 82% 已完成 → 82% 写入超级块 0/8 组 → 95% 已完成`），退出码 `0`；
  - 同期确认该机刚刚走完的第 2→5 步全新安装全部 5 项健康检查通过（`ffmpeg-system.py --check` 通过、`lun.0/file=/mnt/mmc/tesla-sentry/teslacam.img`、`tesla-live-sync.py` 与 `sentry-viewer.py` 运行中、`http://192.168.77.1:8080/api/ver` 返回 `200 {"v": "26.6.6"}`、`mu300-usb-boot.py` 匹配全部 3 项补丁）。

---

## 9. Windows / macOS 一键引导安装器、后台向导模式与字体下载多镜像修复（P17）

### 改动清单
- **`bootstrap-f50.sh` & `scripts/build-run-installer.py`**：
  - 新增 `--wizard-daemon`（别名 `--daemon`）：前台输出 `apk`/`opkg` 依赖补齐过程，装齐后将解包目录完整暂存至 `/tmp/tsf-wizard-runtime`（避免 `.run` 退出清理 `$TMPDIR` 误删运行中向导源码），经 `setsid` 在后台常驻启动 `setup-wizard.py`，等待 `http://127.0.0.1:<port>/api/setup/ping` 返回 `200` 后输出访问地址并正常退出，使宿主机终端关闭也不影响 F50 后台向导；
  - `ensure_font()` 升级为多镜像（`ghfast.top` / `gcore.jsdelivr.net` / `gh-proxy.org` / `gh-proxy.com` / `cdn.jsdelivr.net` / `fastly.jsdelivr.net` / `raw.githubusercontent.com`）下载 `NotoSansSC[wght].ttf`，并增加 TrueType/OTF 魔数头与 `>= 2 MiB` 校验。
- **`scripts/setup-wizard.py` & `sentry-viewer.py`**：
  - `setup-wizard.py` `_download_font()` 同步升级为 7 源自动回退 + 魔数头/体积校验，修复国内蜂窝直连 `github.com` 触发 SSL 校验失败的问题（P17）；
  - `sentry-viewer.py` `FONT_SRC` 调整为优先使用实测可用的 `ghfast.top` 与 `gcore.jsdelivr.net`。
- **宿主机一键引导脚本与发版流程**：
  - 新增 [scripts/SentryPod-Installer.bat](../../scripts/SentryPod-Installer.bat)（UTF-8 无 BOM + CRLF，`.gitattributes` 锁定 `*.bat text eol=crlf`）：支持将 `.run` 拖到批处理图标上或直接双击自动找本地/镜像下载最新 `.run` 并校验 SHA-256、TCP 22 连通性预检、单次原生 `ssh.exe -T` 二进制管道上传与拉起 `--wizard-daemon`（向下兼容旧版 `.run`）、仅需输 1 次密码、失败可重试、就绪后自动弹出浏览器；
  - 新增 [scripts/install-f50.ps1](../../scripts/install-f50.ps1)（Windows PowerShell 一行命令，规避 SmartScreen，经 `cmd.exe /c` 二进制重定向避免 PowerShell 文本管线损坏 `.run`）；
  - 新增 [scripts/install-from-host.sh](../../scripts/install-from-host.sh)（macOS / Linux 一行 `curl | sh` 命令，交互均显式从 `/dev/tty` 读取，兼容 `shasum -a 256` 与 `sha256sum`，就绪后自动 `open` / `xdg-open` 弹出浏览器）；
  - 更新 `.github/workflows/release-packages.yml` 自动随 GitHub Release 附带发布 `SentryPod-Installer.bat`，同步更新 `README.md` 与 `docs/INSTALL-F50.md`。

### 验证结果
- **本地单元测试与语法检查**：
  - `tests/test_setup_wizard.py` **19 / 19 通过**（新增字体 SSL 失败 / HTML 错误页自动切换镜像并校验 TTF 魔数头用例，以及 3 个宿主机脚本编码/换行符/关键防护检查用例）；
  - `tests/test_deploy_layer1.py` **6 / 6 通过**；
  - PowerShell 5.1 AST 解析校验 `scripts/install-f50.ps1` 与 `SentryPod-Installer.bat` 内全部 3 段内联 PowerShell 语句均 0 错误；`cmd.exe` 实跑 `SentryPod-Installer.bat` 中文含空格路径与 TCP 22 探测（对 `192.168.77.1:22`）全部通过。
- **全新 F50 实机（`192.168.77.1`，未改动重置态）验证**：
  - BusyBox `ash -n` 校验 `bootstrap-f50.sh` 与 `scripts/install-from-host.sh` 均返回 `0`；
  - 实机蜂窝网络经 `ghfast.top` 拉取完整 `NotoSansSC[wght].ttf` 耗时 **`4.93s`**，文件大小 `17,772,300 B`，魔数头 `00010000` 校验通过（随后清理临时文件）；
  - 实机验证新打包 `.run` 的 `--help` 识别 `--wizard-daemon` 且 `--extract-only` 解包与 SHA-256 校验通过（随后清理 `/tmp` 临时文件，保持设备干净待测）。

---

## 10. 修复弱网 `apk` 半残依赖自愈（P18）与批处理 `cmd.exe` CP65001 偏移错位

### 改动清单
- **`scripts/SentryPod-Installer.bat`、`scripts/install-f50.ps1`、`scripts/install-from-host.sh`**：
  - 将 `SentryPod-Installer.bat` 改为 9 行纯 ASCII `cmd.exe` 引导头 + 内嵌完整 UTF-8 PowerShell 逻辑，彻底消除 Windows `cmd.exe` 在 `chcp 65001` 下解析中文行触发文件偏移错位的问题；
  - 修正旧版 `.run` 回退分支显式传入 `--wizard --wizard-port 8088`（避免旧版落回默认 `--check`），并在自动打开浏览器前增加目标 `8088` 端口真通探测。
- **`bootstrap-f50.sh` & `scripts/setup-wizard.py`**：
  - 新增 `python_runtime_ok` 真校验（`python3 -B -c "import lzma, ssl, urllib.request"`），解决弱网 `apk add` 偶发 `liblzma` 下载断流（`wget error 4`）后重跑被 `apk info -e python3-lzma` 误判“依赖已齐全”的隐患；
  - 为 `ensure_packages()`、`_ensure_runtime_pkgs()` 与 `_ensure_e2fsprogs()` 统一增加最多 3 次自动重试 + `apk fix` 自动修复残缺动态库。
- **`scripts/build-run-installer.py` & `.github/workflows/release-packages.yml`**：
  - `build_run()` 自动在 `.run` 同级输出目录同步生成 CRLF 格式的 `SentryPod-Installer.bat`。

### 验证结果
- `tests/test_setup_wizard.py` **20 / 20 通过**（新增 `_ensure_runtime_pkgs()` 遇到 `liblzma` 残缺自动触发 `apk fix` 用例，以及 `.bat` 纯 ASCII 引导头与 `--wizard --wizard-port` 校验）；
- `192.168.77.1` 实机 BusyBox `ash -n bootstrap-f50.sh` 返回 `0`，且实测 `apk fix --simulate` 精准检出缺失的 `liblzma (5.8.3-r1)`；
- 本地 `cmd.exe` 实跑 `D:/AI/F50/dist/SentryPod-Installer.bat` 中文带空格路径通过，无乱码、无 `'50' is not recognized` 错位。
