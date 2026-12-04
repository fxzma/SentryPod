# v26.4.2 工程改动与真机验收记录

> 发布版本：`26.4.2`（基准版本：`26.4.1`）  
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

---

## 三、工程改动明细（第二步：exFAT / MP4 / SEI / PNG 重复解析收敛与默认品牌图外置）

1. **收敛重复 exFAT 卷/位图/幽灵簇解析至既有 sidecar `exfat_volume.py`**（`exfat_volume.py`, `sentry-viewer.py`）
   - 将 `sentry-viewer.py` 中的 `_exfat_used`、`_exf_collect_refs`、`_exf_bitmap_bytes`、`_exf_orphan_count` 迁入 `exfat_volume.py`（`volume_used_bytes`、`collect_refs`、`bitmap_bytes`、`orphan_count`），直接复用 `detect_volume(fd)` 返回的几何信息与 `pread()`，消除 2 处重复 VBR/FAT 解包逻辑；`sentry-viewer.py` 保留轻量委托与 `_IMG_USED_CACHE`。

2. **收敛重复 MP4 / FastStart / Orig-HLS / SEI 遥测与 PNG 处理至既有 sidecar `image_media.py`**（`image_media.py`, `sentry-viewer.py`）
   - 统一迁移至 `image_media.py`（`83.7 KB`，远低于 `v26.4.0` 512 KB sidecar 上限）：
     - MP4 容器与零拷贝封装：`mp4_box`、`mp4_iter_boxes`、`mp4_duration_from_stream`、`FastStartPlan`、`FastStartStream`、`patch_moov_chunk_offsets`、`build_faststart_plan`、`OrigHlsIndex`、`build_orig_hls_index`、`build_orig_hls_segment`、`orig_hls_playlist`。
     - Tesla SEI Protobuf 遥测与连续性：`pb_varint`、`pb_decode`、`strip_emulation`、`mp4_video_samples`、`tesla_sei`、`sample_tesla_sei`、`clip_continuity_from_indexed`、`drive_clip_gears_from_indexed`、`parse_telemetry_from_indexed`（支持 `sei_fn` 注入，保持单测桩完全兼容）。
     - PNG 二进制工具：`png_chunk`、`flatten_rgba_png_on_white`、`png_size_str`。
   - `sentry-viewer.py` 保留薄委托及 `getattr(image_media, ..., None)` 运行期安全引用，确保 `<= 26.4.0` 旧设备在拉取新版 sidecar 前执行 `--ota-check` 零失败。

3. **外置内嵌 Base64 品牌 PNG 至 `web/assets/` → `static/`**（`web/assets/`, `static/`, `scripts/build-web.py`, `scripts/install-f50.py`, `scripts/build-run-installer.py`, `sentry-viewer.py`）
   - 拆出 `BRAND_LOGO_B64`（`512x512`，`24,147` B）与 `APPLE_TOUCH_ICON_B64`（`180x180`，`6,686` B）为原生二进制 PNG（`web/assets/{brand-logo,apple-touch-icon}.png` → `static/`），减少 Base64 膨胀约 25%，纳入 `build-web.py --check`、`_OTA_WEB_ASSET_SPECS` 自动补拉自愈、`OTA_SIDECARS` 与打包清单。
   - `scripts/install-f50.py` 增强 `write()` 与 `source_hashes()` 原生二进制静态资源支持，防止二进制 `.png` 触发 UTF-8 解码异常。
   - `sentry-viewer.py` 由 `15,156` 行进一步精简至 **`13,381` 行（`576.5 KB`，累计较初始 `25,869` 行缩减 `48.3%`）**。

---

## 四、第二步测试与真机验收结果

- **本地自动化验证**：
  - `python3 -B scripts/build-web.py --check --check-js`：6 项产物（含 2 个 PNG）一致性与 JS 语法检查全绿。
  - 新增 `test_8_step2_consolidated_parsers_brand_pngs_and_legacy_ota_check`（含模拟 `v26.4.0` 极简旧 sidecar 且无 `static/` 目录的 `--ota-check` 子进程验证）通过。
  - 全量 **28/28** 非浏览器 Python 套件 + **13/13** `.cjs` 套件 = **41/41 全部通过**，`scripts/build-openwrt-apk.py --stage-only` 与 `.run < 1 MiB` 门禁通过。
- **F50 实机部署与真机直测**（`10.10.1.240`）：
  - 部署 `exfat_volume.py`、`image_media.py`、`sentry-viewer.py`、`static/{brand-logo,apple-touch-icon}.png`，`--ota-check` 返回 `ok 26.4.1`，`tesla-live` 与 `tesla-viewer` 均正常拉起。
  - 实机 `teslacam.img`（64 GB）运行 `exfat_volume.volume_used_bytes` 测得 `26.71 GB / 64.00 GB`（耗时 **12.2 ms**）。
  - 实机直读镜像 `ImageStream`（`SentryClips/2026-12-04_07-41-40/2026-12-04_07-41-09-front.mp4`，11.44 MB）一次跑通 `mp4_duration_from_stream`（`27.26s`）、`build_faststart_plan`（`True`）、`build_orig_hls_index`（13 分片）、`build_orig_hls_segment`（`985,655 B`）及 `mp4_video_samples`/`parse_telemetry_from_indexed`（耗时 **33 ms**）。
  - `/api/brand/logo.png` 返回 `200`（`24,147 B`，`512x512`），`/apple-touch-icon.png` 经 `image_media.flatten_rgba_png_on_white()` 返回 `200`（不透明 RGB PNG）。
- **F50 真机桌面浏览器轻量冒烟**（独立新标签页、真实桌面视口）：
  - 56/56 请求全部成功（零 4xx/5xx，控制台 **0 JS 报错**）；品牌 Logo、存储条（`车机 U 盘 26.7GB / 64.0GB`、`盒子归档 44.2GB / 46.0GB`）、事件列表、点播哨兵录像（`/api/timeline`、`/api/telemetry` `200`，`/media/...` `206` 流畅播放 `0.84 MB/s`）均正常，临时验证标签页已关闭。

---

## 五、工程改动明细（第三步：拆分 4 个独立后端领域模块与旧版 OTA 缺失自愈加载器）

1. **拆分 4 个高内聚独立 Python 领域模块**（`watermark_ass.py`, `notify_service.py`, `ota_updater.py`, `export_worker.py`）
   - `watermark_ass.py`（`19.5 KB`）：中文字体发现、TrueType/TTC `cmap` 汉字字形检查、fontconfig 生成、在线字体下载与多段连续 ASS 遥测水印字幕渲染引擎。
   - `notify_service.py`（`47.8 KB`）：通知配置与状态持久化、触发抽帧与直读封面、TLS 1.2 HTTP 客户端、飞书（私聊/群/视频转码推送）、PushPlus 微信卡片、Bark 多设备通知与后台事件扫描循环。
   - `ota_updater.py`（`43.8 KB`）：多源竞速清单拉取、近期更新历史拼装、`usign` Ed25519 验签、SHA-256 暂存自检、整套 sidecar 打包备份/回滚与 VPU 运行时同步；保留约 80 行极简下载竞速与自愈引导函数在 `sentry-viewer.py` 内，消除鸡生蛋循环依赖。
   - `export_worker.py`（`24.6 KB`）：服务端单路/多路裁切拼接带水印 MP4 导出任务调度、FFmpeg 进程树取消与产物定时清理。

2. **旧版 OTA（`<= 26.4.0`）零断链自愈加载与全链路安装/打包同步**（`sentry-viewer.py`, `scripts/install-f50.py`, `scripts/build-run-installer.py`）
   - `sentry-viewer.py` 引入 `_ModuleProxy(globals())`、`_try_import_sidecar()`、`_ota_ensure_py_sidecars()`（拉取校验含 `compile()` 语法检查）与按需 `_sidecar_mod()` 懒加载；正常部署/CI/`>= 26.4.1` OTA 直接零开销导入，`<= 26.4.0` 旧设备执行 `--ota-check` 零报错且重启后在 `_hls_boot_init()` 与首次调用自动补拉 4 个模块。
   - 同步将 4 个新模块加入 `OTA_SIDECARS`、`OTA_SIDECAR_ALLOW_CREATE`、`scripts/install-f50.py` 与 `scripts/build-run-installer.py`（复用于 `.apk` 打包）。
   - `sentry-viewer.py` 由 `13,381` 行进一步精简至 **`10,683` 行（`458.3 KB`，累计较初始 `25,869` 行缩减 `58.7%`）**。

---

## 六、第三步测试与真机验收结果

- **本地自动化验证**：
  - 新增 `test_9_step3_domain_modules_and_legacy_py_sidecar_self_heal`（验证 4 个模块注册、缺失自愈补拉、幂等性与坏语法拦截）；既有 `test_8` 同步验证在完全缺少 4 个新 `.py` 模块的模拟 `v26.4.0` 目录中 `--ota-check` 返回 `ok`。
  - `python3 -B scripts/build-web.py --check --check-js` 与全量 **28/28** 非浏览器 Python 套件 + **13/13** `.cjs` 套件 = **41/41 全部通过**，`scripts/build-openwrt-apk.py --stage-only` 与 `.run < 1 MiB` 门禁全绿。
- **F50 实机部署与真机自检**（`10.10.1.240`）：
  - 部署 `sentry-viewer.py`（`469,309 B`）及 4 个新模块至 `/opt/tesla-sentry/`，`--ota-check` 返回 `ok 26.4.1`，`tesla-viewer` 重启正常。
  - 设备侧直测全部通过：`watermark_ass` 正确命中 `/opt/tesla-sentry/fonts/NotoSansSC.ttf`，`notify_service.notify_status()` 正常返回通道状态，`ota_updater` 正常返回近 8 条版本历史与 `py_sidecars_ok=True`，`export_worker` 任务清理与取消守卫正常。
- **F50 真机桌面浏览器轻量冒烟**（独立新标签页、真实桌面视口）：
  - 90/90 网络请求零 4xx/5xx（`/api/events` `304`、`/api/notify` `200`、`/api/font` `200`、`/api/ota/check` `200`），控制台 **0 JS 报错 / 0 警告**；「设置 → 推送」三通道状态与最近推送记录、「设置 → 更新」当前版本 `v26.4.1` 与近 8 个版本记录均渲染正常，临时验证标签页已关闭。

---

## 七、工程改动明细（第四步：拆出块 A 预览转码/缓存/调度引擎 `preview_engine.py`）

1. **拆出独立预览转码与缓存调度模块 `preview_engine.py`**（`preview_engine.py`, `sentry-viewer.py`）
   - 将原分散在 `sentry-viewer.py` 两段区域的 68 个预览转码与缓存调度核心函数统一收敛为独立领域模块 `preview_engine.py`（`2,313` 行，`99,823 B`，远低于旧版 OTA 512 KB 单文件上限）：
     - 持久化缓存清理与 tmpfs RAM O(1) LRU 分层、旧版磁盘预览碎片后台清理（`res_cleanup`、`preview_cache_dir`、`preview_lru_*`、`purge_legacy_disk_preview_parts` 等）。
     - 软/硬独立温控分级、大小核亲和调度、整段清晰度变体与可挂起恢复作业管理（`hw_thermal_tier`、`preview_cores`、`little_cores`、`hw_preview_affinity`、`jobs_*`、`run_variant`、`get_variant`）。
     - 实时播放需求追踪与时间线预览提示（`live_keys`、`live_worker`、`live_demand`、`attach_timeline_preview_hints`）。
     - fMP4 HLS 分片调度、异构双槽/冷启动脉冲、共享 `init.mp4` 缓存、`index.m3u8` 无阻塞预启动、480p 事件预热与旧版多路拼装（`preview_part`、`encode_preview_parts`、`kick_preview_prestart`、`prewarm_*`、`start_stitch` 等）。
   - 所有可变运行状态（锁、队列、LRU 字典、温控状态、`_ORIGINAL_ENCODE_PREVIEW_PARTS` 及 `SentryPreviewJobs` / `PreviewHwFallbackError` 类型定义）与公共元信息/文件排序助手保留在 `sentry-viewer.py`，通过 `_ModuleProxy(globals())` 透传，确保全部既有单测桩与热修复逻辑 100% 兼容。
   - 按风险收益评估，未强行拆分与 14 个全局路径变量紧耦合的存储卡编排区（块 B），避免引入不必要的存储初始化与调容状态漂移风险。

2. **OTA 自愈、安装器与打包清单同步**（`sentry-viewer.py`, `scripts/install-f50.py`, `scripts/build-run-installer.py`, `tests/test_architecture_hardening.py`）
   - 将 `preview_engine.py` 纳入 `OTA_SIDECARS`、`OTA_SIDECAR_ALLOW_CREATE`、`_OTA_PY_SIDECAR_SPECS`（5 个 Python 领域 sidecar 统一支持 `<= 26.4.0` 旧设备启动/按需补拉与 `compile()` 语法校验）、`scripts/install-f50.py` 与 `scripts/build-run-installer.py`（复用于 `.apk` 打包）。
   - 更新 `tests/test_architecture_hardening.py` `test_9` 覆盖全部 5 个拆出模块的入口校验、安装器清单与缺失自愈补拉。
   - `sentry-viewer.py` 由 `10,683` 行进一步精简至 **`8,535` 行（`364.8 KB`，累计较初始 `25,869` 行缩减 `67.0%`）**。

---

## 八、第四步测试与真机验收结果

- **本地自动化验证**：
  - `python3 -B scripts/build-web.py --check --check-js`：PASS。
  - 全量 **28/28** 非浏览器 Python 套件（含 `test_video_codec.py`、`test_sentry_resume.py` 14/14、`test_export_regressions.py` 13/13、`test_architecture_hardening.py` 9/9 及 `test_setup_wizard.py` `.run < 1 MiB` 门禁）+ **13/13** `.cjs` 套件 = **41/41 全部通过**。
  - `scripts/build-openwrt-apk.py --stage-only` 确认 `rootfs/usr/share/tesla-sentry-installer/preview_engine.py`（`99,823 B`）已正确入包。
- **F50 实机部署与设备侧自检**（`10.10.1.240`）：
  - 部署 `preview_engine.py`（`99,823 B`，`sha256` 前缀 `25aae7967fb6`）与 `sentry-viewer.py`（`373,564 B`，`sha256` 前缀 `4ffb27abc827`）至 `/opt/tesla-sentry/`，`--ota-check` 返回 `ok 26.4.1`，`tesla-viewer` 重启正常（`PID 11610`）。
  - 实机模块直测确认 `preview_engine` 导入正常、RAM 预览缓存启用（`/tmp/tsf-preview-cache`，预算 `160 MiB`）、温控读数 `45.4°C`（`hw_tier=3`、`sw_cores=3`、`little_cores=[0,1,2,3]`、`hw_slots_480p=4`）、`py_sidecars_present=True`。
- **F50 真机桌面浏览器播放回归冒烟**（独立新标签页、真实桌面视口）：
  - 首页 42 条哨兵事件与缩略图正常加载；点开事件 `2026-12-04_07-41-40` 在 **480P**（`h265`、`m=hw`）流畅出画并推进，在线切换 **480P → 720P** 清晰度、拖动时间线跨段跳转（`07:36:21`）及切换 **720P 四路全览**（前/后/左前翼/右前翼 4 画面同步播放）均一次通过。
  - 全部 **381/381** 已完成网络请求（`index.m3u8` / `init.mp4` / `part.m4s` / `warm-next` / `/api/timeline` 等）均返回 `200`/`204`/`304`，零 4xx/5xx、零应用控制台报错与零后端 `Traceback`；实机 `/tmp/tsf-preview-cache` 实时生成 `sentry-6-*.m4s` 分片，容量稳定在 `83.0 MiB / 160 MiB` RAM LRU 预算内，临时验证标签页已关闭。
