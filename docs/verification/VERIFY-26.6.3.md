# 26.6.3 工程改动与真机验收记录

本记录归档 `26.6.3`（2026-12-05）对应的工程级改动清单、单元测试与 F50 真机实测验收结果。

---

## 2026-12-05 · 移除画面左上角重复时间 + 实时预览低延迟起播与增量补齐镜头

### 1. 移除画面左上角重复时间（保留详情侧栏精确时钟同步）
- **改动**：
  - `web/index.html`：移除 `#sxh-time`，给 `#sxh-cam-sep` 增加 `hidden` 属性，仅当右侧地点或 GPS 非空时才显示竖分隔线；
  - `web/css/10-player-panels.css` / `web/css/30-fullscreen-hud.css`：清理废弃 `.sxh-time` 规则并显式声明 `.sxh-sep[hidden] { display:none; }`；
  - `web/js/40-telemetry-live.js` / `web/js/50-export-controls.js`：底部进度条继续保持简洁 `HH:MM:SS`（`currentClip().sourceStart + clipOffset`），行车数据详情侧栏时间行保持与进度条同源实时走字（即便无 SEI 帧或稀疏帧也不冻结），`closePlayback()` 同步清空 `TEL_META`。

### 2. 实时预览低延迟（零额外 CPU / TF 卡负担）
- **后端直读零等待与按镜头增量推送**：
  - `tesla-live-sync.py`：在直读镜像模式（`not ARCHIVE_RECENT`）下，只要最新分钟内任一镜头满足 `vdl >= size` 且 `source_has_mp4_index()`（MP4 尾部 `moov` 已完整落盘，即 100% 封口），立即通过 `_send_live_ready(group, ready_cams)` 推送就绪（去掉多余的 1 秒稳定复检和等待全部 4~6 路齐备）；在其余镜头陆续落盘的 2~5 秒内按新增镜头增量推送（硬上限 `RECENT_FAST_AFTER=8s`），齐备后立即回落 5 秒空闲只读检查，**不增加常驻 CPU 或磁盘写入负担**；
  - `sentry-viewer.py`：`listen_live_ready()` 与 `_serve_live_ready()` 升级 `_live_ready_notice` 为 `(clip, cams, ready_at)`，允许同分钟内摄像头数量增长时即时唤醒 SSE 推送。
- **前端近尾起播（衔接方式 A）+ 晚到镜头按当前秒精准合流**：
  - `web/js/40-telemetry-live.js`：
    - 新增 `liveLatestOffset(clip, cam)`（默认 `LIVE_TAIL_LEAD_SEC = 10s`，按所选镜头真实时长安全夹紧，短片 `≤12s` 或未知时长时回落 `0s`）；`startLivePreview()` 与 `backToLatest()` 定位至末尾前约 10 秒起播，后续新分钟 `advanceClip()` 保持从 `0s` 连贯播完（衔接方式 A）；
    - `addLiveCameras()` 在当前片段剩余不足 `1.5s` 时跳过晚到镜头挂载防闪烁与废流量，其余情况按实时 `playbackOffset()` 直接跳秒挂载，不打断已开播镜头，并在 `mountCell` 的 `loadedmetadata` 再次精确对齐实时 `playbackOffset()`；
    - `syncLiveStream()` 在多路实时总览前 12 秒内若本分钟镜头尚未落盘齐备，保持 SSE 开启以秒级接收增量镜头；齐备后立即释放 SSE 槽位；
    - SSE `event: recent` 触发 `liveTick(true, true)` 跳过冗余 `/api/live/status` 往返，直拉最新时间轴。

### 自动化测试与 F50 真机部署验收
- 构建：`python -B scripts/build-web.py` 与 `--check` 全部通过（`index.html 39e2b8a2c256`、`app.css ad68ef0bf1d0`、`app.js 6b9123908e93`）；
- 单测：全部 **14/14** `tests/*.cjs` 通过（含 `test_telemetry_state.cjs`、`test_playback_timeline.cjs`、`test_live_follow.cjs` 新增的近尾起播、晚到镜头跳秒对齐、`<1.5s` 跳过、部分镜头保活 SSE、SSE 直拉快路径回归断言）；Python `test_drive_retention.py`、`test_image_media.py`（10/10）、`test_ota_history.py`（8/8）、`test_http_keepalive.py`（13/13）全部通过；
- F50 真机部署（`10.10.1.240`）：原子同步 5 个文件并核对 SHA-256 100% 一致，执行 `--ota-check`（`ok 26.6.2`）与 `py_compile` 均通过，重启 `tesla-viewer` 与 `tesla-live` 进程在线，HTTP 接口校验 `/static/app.css`、`/static/app.js`、`/api/ver` 均正常响应。

---

## 2026-12-05 · 方案 C：底栏常驻 5 秒路面颠簸波形 + 点击展开完整三轴 F1 悬浮仪表

### 关键改动
- `web/index.html`：在右下角 `#sxh-gbox` 内新增 `#sxh-bump-wrap`（`<canvas id="sxh-bump-cv">` + `#sxh-zpk` 实时 Z 轴颠簸读数），点击 `#sxh-gbox` 触发 `toggleGforceHud(true, event)` 展开完整悬浮仪表；
- `web/css/10-player-panels.css` / `web/css/20-themes-storage.css` / `web/css/30-fullscreen-hud.css`：
  - 移除 `.player .vwrap:has(#tpanel.show) .ghud-wrap { display:none !important; }`，改为在 S2 HUD 开启时抬高至底栏上方（桌面 `bottom: 54px` / `tr` 态 `top: 32px`，手机 `bottom: 42px` / `top: 26px`），并显式声明 `.ghud-wrap[hidden], .ghud[hidden], .ghud-pill[hidden] { display:none !important; }`；
  - 桌面底栏右侧展示 `G 球 + LAT/LON + 92×22px 颠簸波形 + Z 读数`；手机竖屏与矮横屏隐藏 `LAT/LON` 数值，紧凑呈现 `G 球 + 56×18px 颠簸小波形 + Z 读数`，零换行不拥挤。
- `web/js/40-telemetry-live.js`：
  - `GHUD_STORAGE_KEY` 切换为 `tsf_ghud_s2_panel`（默认 `false` = 底栏紧凑常驻，零画面遮挡且不启 60fps rAF 省电；点击右下角波形区或右上角 G 按钮展开完整 F1 悬浮大窗，同时自动隐藏底栏重复的 `#sxh-gbox`）；
  - 复用 `drawGforceWave(slice, canvasId, fallbackW, fallbackH)` 同时绘制底栏 `#sxh-bump-cv` 与悬浮大窗 `#ghud-wave`；收起悬浮大窗时立即回绘底栏紧凑区并停止 60fps rAF。
- 构建与验证：
  - `scripts/build-web.py` 与 `--check` 通过（`index.html 8e39164c410a`、`app.css d8ec7cdd11cf`、`app.js ba622f5c50db`）；
  - `tests/test_gforce_hud.cjs` 更新覆盖方案 C 默认紧凑态、点击展开互斥防重复、单位/角落切换、收起回绘与停 rAF、哨兵隐藏及离屏快速路径；全部 **14/14** 前端 JS 用例与 `test_ota_history.py`（8/8）全部通过；
  - 已原子部署至 F50（`10.10.1.240`）并重启 `tesla-viewer`，SHA-256 与 HTTP 资源校验全部一致。

---

## 2026-12-05 · 旧版 FFmpeg 能力检测、视频设置档位门控、双保险兜底与诊断补强

### 问题背景
- 线上诊断包排查确认：部分存量设备系统 `/usr/bin/ffmpeg` 为 4.x 旧版，缺少 FFmpeg 5.0 引入的 `-hls_segment_options` 参数。单路播放走纯原生 `vpu_transcode` 不受影响，但 6 路全览在 `balanced` / `performance` 档触发 `hetero_hybrid` 后，第 3/4 槽进入 FFmpeg HLS 封装因非法参数秒崩、拉黑硬解返 `409` 并强切单槽软解，导致随机 2 路加载失败。

### 关键改动
- **FFmpeg 能力探测与后端双保险兜底**（`vpu_codec.py`、`preview_engine.py`、`sentry-viewer.py`）：
  - 新增 `probe_ffmpeg_capabilities()` / `ffmpeg_supports_hls_segment_options()` / `invalidate_ffmpeg_probe_cache()`，按 `(ffmpeg_bin, mtime_ns, size)` 缓存探测 `ffmpeg -version` 与 `ffmpeg -h muxer=hls` 是否包含 `hls_segment_options`；替换系统 FFmpeg 后自动失效并在 `GET /api/video-codec?load=1` 强制重探。
  - 当系统 FFmpeg 缺少 `hls_segment_options` 时：
    - `video_power_profile()` 自动回落为 `cool`（纯 4 槽 `vpu_transcode`），`can_hetero_hybrid_offload()` 与 `should_use_hybrid_pulse()` 返回 `False`；
    - `build_preview_parts_cmd()` 对 `hybrid_sw_dec=True` 自动落回纯 `vpu_transcode`，同时阻止传统 5 段硬解管道进入 `m4s`（覆盖极少数 `teslacam.img` 多碎片 `/internal/img` 文件），绝不拼出非法 `-hls_segment_options` 或破坏 `90000` timescale 共享 `init.mp4`；
    - `POST /api/video-codec` 拒绝在受限状态下强切 `balanced`/`performance`（返回 HTTP `409` 与明确提示），单独切换 `H.264/H.265`、`cool` 或 `sw` 正常放行。
  - `sw_encode_args()` 为 `libx265` 分片编码补充 `open-gop=0`，消除多片连续软编非首片输出 CRA 帧引起的 Safari fMP4 停顿重拉。
- **「设置 → 视频」界面门控与零跳动状态行**（`web/index.html`、`web/css/10-player-panels.css`、`web/css/20-themes-storage.css`、`web/js/70-notify-codec-adb.js`）：
  - 当 `hybrid_supported === false` 时，直接置灰禁用「性能最强」与「均衡（推荐）」按钮（并在 `vcSetDisabled(false)` 后持续锁定），自动高亮生效档位「温度最低」，在定高 `#vc-mode-desc` 说明原因；升级 FFmpeg 后点击「刷新 / 检测硬解与 FFmpeg」免重启即时解锁；
  - `#vc-status` 常驻定高第 4 行 `#vc-st-ffmpeg`（`.vc-status` 锁定 `min-height: 112px`，0px 布局偏移），展示 FFmpeg 版本号及混合加速支持状态。
- **诊断可观测性与装机温和升级**（`diag_logger.py`、`preview_engine.py`、`web/js/75-diag-recorder.js`、`web/js/20-player-engines.js`、`scripts/ffmpeg-system.py`）：
  - `collect_system_snapshot()` 与 `00-SUMMARY.md` 新增 `ffmpeg` 版本首行与 `hls_segment_options` / `hybrid_supported` 状态；
  - `window.diagMark(tag, detail, lvl)` 支持 `WARN`/`ERROR` 级别在普通 INFO 快照模式下也入内存黑匣子，在 `20-player-engines.js` 两处 `Hls.Events.ERROR` 上报 `hls_err`（`409` 回退记 `WARN`、`fatal` 记 `ERROR`、非致命重试仅 DEBUG 记录）；
  - `preview_engine.py:run_variant()` 区分调度器主动取消（`wanted() -> False`）与真实崩溃，主动取消降级为 `DEBUG [preview:proc_cancelled]`，消除误报 `WARN [preview:proc_fail]` 噪音；
  - `scripts/ffmpeg-system.py:ensure()` 保持 `check()` 基础必选校验不中断离线装机，仅在系统版缺 `hls_segment_options` 且允许联网时做 best-effort 静态包升级，下载失败则提示并安全保留现有系统版。

### 自动化测试与 F50 真机部署验收
- 构建与静态检查：`python -B -m py_compile` 全部通过，`scripts/build-web.py --check --check-js` 通过（`index.html 3f75eb7df8ab`、`app.css 2f78ecd8865f`、`app.js 0f131fb6b507`）。
- 单元测试：
  - **14/14** 前端 Node `.cjs` 用例全绿（`test_overview_recovery.cjs` 新增第 21 组验证 `vcRender`/`vcSetDisabled` 按钮禁用解锁状态机与 `hls.on(ERROR)` `diagMark` 分级上报）；
  - **10 套 Python 回归共 115/115** 全绿（`test_video_codec.py`、`test_wave3_quality_vpu.py`、`test_diag_logger.py`、`test_ffmpeg_system.py`、`test_deploy_layer1.py`、`test_ota_history.py`、`test_http_keepalive.py`、`test_orig_faststart.py`、`test_image_media.py`、`test_drive_retention.py`）。
- F50 真机部署与实机自检（`10.10.1.240`，`PID 12440`）：
  - 8 个部署文件 SHA-256 100% 校验一致，`--ota-check` 返回 `ok 26.6.2`；
  - `ffmpeg-system.py --ensure --no-download` 返回 `来源：system`；`probe_ffmpeg_capabilities('/usr/bin/ffmpeg')` 耗时 `6.0 ms`，实测检出 `7.0.2-static`、`hls_segment_options=true`、`hybrid_supported=true`；
  - 实机 FFmpeg `libx265` 启用 `open-gop=0` 编码 fMP4 HLS 一次通过（`init=3253 B`、`seg0=665 B`）；
  - 重启 `tesla-viewer` 后 `/api/ver`、`/static/app.css`、`/static/app.js` 均返回 `200 OK` 并核验新内容，实时 `get_codec_status` 与 `diag_logger.collect_system_snapshot` 均准确返回 FFmpeg 状态。

---

## 2026-12-05 · 复用 `.run` 整包实现一包三用（在线整包 OTA + 网页离线上传升级 + 国内源预留）

### 关键改动
- **`.run` 安装包内置官方签名清单**（`scripts/build-run-installer.py`）：
  - `INCLUDE_FILES` 纳入原始字节的 `version.json` 与 `version.json.sig`（不做 CRLF 改写，确保内置 Ed25519 签名逐字节可验），整包体积仍保持 `0.99 MiB`（`1,042,336 B`）。
- **纯 Python 安全解包、Ed25519 强制验签与在线/离线统一安装引擎**（`ota_updater.py`、`sentry-viewer.py`）：
  - 新增 `ota_extract_run_archive()`：绝不执行 `.run` 外部 shell 头，仅定位 `__TSF_PAYLOAD_BELOW__` 后的 `tar.gz` 载荷，前置校验头部 `PAYLOAD_SHA256`，并强制限制文件数（`≤200`）、单文件（`≤8 MB`）、总解压体积（`≤16 MB`）、仅普通文件与防路径穿越；
  - 新增 `ota_verify_manifest_sig_bytes()` 与 `ota_stage_components_from_archive()`，与在线逐文件流程共用 `_ota_collect_component_specs()` 和 `_ota_finalize_staged_install()`（`py_compile` → `--ota-check` → 备份 → 原子替换 → VPU/BBR/live 重载 → 回滚支持）；
  - 在线 `ota_apply()` 优先通过 `ota_fetch_run_bundle()` 并发竞速拉取单文件 `sentrypod-<ver>.run`（优先级：`TSF_OTA_RUN_URLS` → 签名清单内 `run_urls` → 自定义非 GitHub 源 `TSF_OTA_MIRROR`/`TSF_OTA_SOURCES` → GitHub Releases 加速镜像 + 直连），把 40+ 次散文件下载压缩为 1 次；若整包尚未发布或镜像不可用，自动无缝回退逐文件拉取，并把 `jsdelivr` `@main` 自动锁定为不可变 `@v<ver>` 避免 CDN 脏缓存；
  - 新增 `POST /api/ota/upload`（`ota_apply_run_bytes()`，16 MB 上限）：强制要求 `.run` 内含 `version.json` + `version.json.sig` 并通过原生 `usign` Ed25519 验签与全文件 SHA-256 校验，拒绝降级（`< APP_VERSION`）与篡改，允许同版本修复重装。
- **网页端「离线包升级」UI**（`web/index.html`、`web/css/10-player-panels.css`、`web/js/80-ota-wraps-boot.js`）：
  - 「设置 → 系统更新」操作栏新增「离线包升级」按钮与隐藏文件选择器（`.updbtns` 支持 `flex-wrap:wrap` 与 `.mini[hidden] { display:none; }`）；选择 `.run` 后弹出确认弹窗，通过 `XMLHttpRequest` 在定高 `#upd-msg` 槽实时展示上传百分比与验签提示（0px 布局跳动），成功后自动轮询重启并刷新。

### 自动化测试与 F50 真机验证
- 构建与静态检查：`py_compile` 与 `scripts/build-web.py --check --check-js` 通过（`index.html aa02e4e27c90`、`app.css 5998f7894585`、`app.js dd7b8192be22`）。
- 单元测试：
  - `tests/test_ota_history.py`（**10/10**）：新增 `.run` 解包安全守卫（缺标记 / 载荷 SHA 篡改 / `../` 穿越）、下载源优先级、在线整包优先（断言 0 次逐文件拉取）+ 回滚、以及 `POST /api/ota/upload` 全分支（非法后缀 / 无签名 / 伪造签名 / 降级拒绝 / 篡改侧车拒装 / 合法签名包原子升级）；
  - `tests/test_setup_wizard.py`（`PackagingBuildersTest` 2/2 校验 `.run` 内含未修改 `version.json` + `version.json.sig`）、`tests/test_architecture_hardening.py` OTA 专项 + `tests/test_video_codec.py`（**31/31**）、以及全部 **14/14** 前端 JS `.cjs` 单测全绿。
- F50 真机部署与原生 `usign` 实测（`10.10.1.240`）：
  - 5 个部署文件 SHA-256 校验 `5/5` 一致，`--ota-check` 返回 `ok 26.6.2`；
  - 用真实打包生成的 `0.99 MiB` `.run`（65 文件）在 F50 上调用原生 `/bin/usign` 实测：`NATIVE_USIGN_VERIFY_REAL_RUN=True`，单字节篡改 `version.json` 触发 `NATIVE_USIGN_TAMPER_REJECTED=True`；
  - 重启 `tesla-viewer` 后 `/api/ver`、`/static/app.css`、`/static/app.js` 均返回 `200 OK` 并核验新上传入口与脚本。

---

## 2026-12-05 · 移除 OpenWrt `.apk` 打包链路，统一仅发布单文件 `.run` 安装包

### 关键改动
- **删除冗余 `.apk` 打包与 LuCI 资源**：
  - 删除 `scripts/build-openwrt-apk.py` 及 `openwrt/luci/`（`acl.d/luci-app-tesla-sentry.json`、`menu.d/luci-app-tesla-sentry.json`、`view/tesla-sentry/status.js`）；
  - 保留 `openwrt/init.d/tesla-setup`（仍纳入 `.run` 与安装向导兼容清理链路），更新首行注释去除 `.apk` 表述并保持纯 LF 换行。
- **精简 GitHub Actions 工作流**：
  - `.github/workflows/release-packages.yml`：移除 `build-openwrt-apk`（`alpine:edge`）Job，`publish-release` 改为仅依赖 `needs: [build-run]`，对外 Release 统一仅发布 `sentrypod-<版本>.run` 与 `.sha256`；
  - `.github/workflows/verify.yml`：移除 `build-openwrt-apk.py --stage-only` 校验，保留 `.run` 构建/解压/`busybox ash -n` 冒烟并补充校验 `version.json` 与 `version.json.sig` 存在。
- **同步清理测试、文档与规则**：
  - `tests/test_setup_wizard.py`：移除 `test_build_openwrt_apk_staging_layout_and_luci_assets`；
  - `README.md`、`docs/INSTALL-F50.md`、`docs/AI-INSTALL.md` 与 `D:/AI/F50/AGENTS.md`：移除 `.apk` / LuCI 安装分支，补充网页端「设置 → 系统更新 → 离线包升级」上传 `.run` 说明。

### 自动化验证
- 工作流 YAML 校验：`.github/workflows/release-packages.yml`（`jobs=['build-run', 'publish-release']`）与 `.github/workflows/verify.yml`（`jobs=['regression']`）均解析通过；
- 全仓引用复查：除历史 `CHANGELOG.md`、历史 `VERIFY-26.*.md`、`.gitignore` 与无关的 `luci-proto-wireguard` 外，零残余 `.apk` / `build-openwrt-apk` / `openwrt/luci` 引用；
- 单元测试与打包冒烟：`scripts/build-web.py --check --check-js` 全绿；`test_setup_wizard`、`test_ota_history`、`test_deploy_layer1`、`test_video_codec`（**55/55**）与 `test_architecture_hardening -k test_3_`（**1/1**）全通过；`openwrt/init.d/tesla-setup` LF 校验通过；`scripts/build-run-installer.py --allow-dirty` 成功构建 `1,042,325 B`（65 文件）`.run` 与 `.sha256`。
---

## 2026-12-05 · 移除播放画面右上角重复 G 值按钮（`#sxh-gtog`）

### 关键改动
- `web/index.html`：移除 `.sxh-top-r` 内与底栏 `#sxh-gbox` 重复的 `#sxh-gtog` 按钮及 `#sxh-all-sep` 分隔线，仅保留单摄模式下的 `#sxh-all-btn`（返回多路全览）入口。
- `web/css/10-player-panels.css`、`web/css/30-fullscreen-hud.css`：清理废弃 `.sxh-gtog` / `.sxh-gdot` / `.sxh-glbl` / `.sxh-gval` 样式规则。
- `web/js/40-telemetry-live.js`、`web/js/20-player-engines.js`、`web/js/50-export-controls.js`：移除对 `#sxh-gtog` / `#sxh-glbl` / `#sxh-gval` / `#sxh-gdot` / `#sxh-all-sep` 的 DOM 读写，保留点击右下角 `#sxh-gbox` 展开与 `#ghud-min` 收起三轴悬浮仪表的完整交互。
- `tests/test_gforce_hud.cjs`、`tests/test_telemetry_state.cjs`：补充防回归断言确保 `#sxh-gtog` / `#sxh-all-sep` / `.sxh-gtog` 不再出现，并继续覆盖底栏紧凑波形与悬浮三轴仪表的展开/单位切换/角落切换/收起生命周期。

### 构建、测试与 F50 真机验收
- 静态构建与校验：`scripts/build-web.py` 与 `--check --check-js` 通过（`index.html 4e94377eec17`、`app.css 6b850d35a03b`、`app.js 2a12ebef619b`），`web/` 与 `static/` 残余引用复查归零；
- 单元测试：全部 **14/14** `tests/*.cjs` 与 `tests/test_ota_history.py`（**10/10**）全绿；
- F50 真机部署（`10.10.1.240`）：原子同步 `static/{index.html,app.css,app.js}` 并核对 SHA-256 3/3 一致，重启 `tesla-viewer` 后校验 `/api/ver`（`26.6.3`）、`/static/app.css` 与 `/static/app.js` 均返回 `200 OK` 且内容一致（纯无拉流静态接口验收）。

---

## 2026-12-05 · 优化手机竖屏顶部系统状态栏对齐与定宽间距

### 核对说明
- 本轮同时复核旧版 FFmpeg（`< 5.0`）6 路 `hetero_hybrid` 兜底与诊断补强：`vpu_codec.py` / `preview_engine.py`（`probe_ffmpeg_capabilities` 缓存、`can_hetero_hybrid_offload` / `should_use_hybrid_pulse` 兜底、`libx265 open-gop=0`）、`scripts/ffmpeg-system.py`（`has_hls_segment_options` + `ensure` 联网升级）、`diag_logger.py`（快照及 `00-SUMMARY.md` 附带 FFmpeg 版本与能力）、`web/js/20-player-engines.js`（`hls_err` `diagMark`）均已于 `4676288` 落地并运行于 F50，本轮回归 `test_video_codec` / `test_ffmpeg_system` / `test_diag_logger` / `test_ota_history` 共 **57/57** 全部通过。

### 关键改动
- `web/css/30-fullscreen-hud.css`：
  - `@media (max-width:600px)`：`.app-header #gear` 增加 `margin-inline-end:-8px`（保留完整 `36×54px` 触控区的同时将 19px 设置图标右缘对齐 `12px` 右侧视觉参考线）；`.player .pscroll` 左右内边距统一为 `12px`，与 `.app-header` 和 `.library-page` 保持同轴对齐；
  - `@media (max-width:600px)`：`.system-status` 由 `justify-content:flex-start` 改为 `justify-content:space-between`，消除右侧大段留白；
  - 收紧手机端定宽数字槽：`.system-readings`（`--number-width:3.05ch; --fraction-width:1.3ch; --compact-digits:2; margin-inline-start:-.4ch`，`#sys-mem: 1.85ch`）与 `.play-traffic`（`--number-width:3.85ch; --fraction-width:2.25ch; --compact-digits:1.85; strong column-gap:3px; margin-inline-start:-.3ch`），并增加 `.system-status strong.is-empty > :first-child { text-align:center; margin-inline-start:0; }`（不改变 `grid-template-columns` 固定列宽，兼顾空值 `—` 视觉居中与 `0px` 防抖）；
  - `@media (max-width:380px)`：两行态 `.system-status` 改为 `align-items:stretch`，`.system-readings` 与 `.play-traffic` 各占 `width:100%; justify-content:space-between`（全屏态显式恢复 `width:auto; justify-content:center`）。
- `tests/test_header_stability.cjs`：新增手机竖屏对齐、定宽变量、空值居中与 `≤380px` 双行满宽防回归断言。

### 构建、像素实测与 F50 真机部署验收
- 构建与单测：`scripts/build-web.py --check --check-js` 通过（`static/app.css 090d8beaddce`）；全部 **14/14** `tests/*.cjs` 与 **57/57** Python 回归全绿；
- 手机视口像素级实测（无拉流本地预览，Chromium 实渲染）：
  - `390×844`：Logo 左 `12.0px` / `.system-status` `12.0–378.29px` / `.storcard` `12.0–378.29px` / `#gear svg` 右 `377.79px`（对齐差 `≤0.5px`）；高值态（`82.4°C / 100.0% / 96% / ↓ 12.34 MB/s / 累计 1.28 GB`）与低/空值态（`52.3°C / 1.5% / 48% / ↓ — MB/s / 累计 0.00 GB`）均单行零重叠，且 `#sys-memory`（`130.06px`）、`.play-traffic`（`246.64–378.29px`）、`#play-bytes`（`337.46px`）偏移严格 **`0.0px`**；
  - `375×812`（`≤380px` 双行态）：两行均满宽 `12.0–363.43px`，与 Logo（左 `12.0px`）、`#gear svg`（右 `362.93px`）、`.storcard`（`12.0–363.43px`）精确对齐；
- F50 真机部署（`10.10.1.240`）：原子同步 `static/app.css` 并校验 SHA-256（`090d8beaddce`）100% 一致，重启 `tesla-viewer` 后 `/api/ver`（`26.6.3`）与 `/static/app.css`（`200 OK`，`172,492 B`）核验通过。

---

## 2026-12-05 · 修复干净/新版 MU300 固件 Android chroot 缺少 `LD_LIBRARY_PATH` 导致 VPU 硬解报 `libc.so not found`

### 根因
- 干净/新版 MU300-Linux 固件的 `/opt/mu300/android/linkerconfig/ld.config.txt` 为空文件，Android 13 Bionic 运行库（`libc.so` / `libm.so` / `libdl.so` / `libdl_android.so`）仅位于 `/apex/com.android.runtime/lib64/bionic/`，`/system/lib64/` 下默认无副本（MU300 官方脚本 `/opt/mu300/bin/android-run` 通过传 `LD_LIBRARY_PATH=/apex/com.android.runtime/lib64/bionic:/system/lib64:/vendor/lib64` 解决）。
- `vpu_codec.py` 在执行 `unset LD_PRELOAD LD_LIBRARY_PATH;` 清理 OpenWrt 宿主机 `LD_PRELOAD` 后，直接调用 `chroot` 而未向 `chroot` 单命令注入 Android `LD_LIBRARY_PATH`，导致干净 MU300 设备上 `vpu_transcode` / `vpu_*` 启动即报 `CANNOT LINK EXECUTABLE: library "libc.so" not found` 并回落 CPU 软解。

### 关键改动
- `vpu_codec.py`：
  - 新增 `ANDROID_CHROOT_LIB_DIRS`、`ANDROID_BIONIC_LIBC_CANDIDATES` 与 `_vpu_chroot_ld_library_path(probe)`，生成 `<chroot_dir>:/apex/com.android.runtime/lib64/bionic:/system/lib64:/vendor/lib64:/apex/com.android.vndk.v33/lib64`；
  - `_vpu_dec_cmd()`、`_vpu_enc_cmd()` 与 `_build_vpu_transcode_cmd()` 全部采用单命令级 `LD_LIBRARY_PATH=<path> chroot ...` / `LD_LIBRARY_PATH=<path> exec chroot ...` 注入（绝不 `export`，不污染同管道宿主机 OpenWrt `ffmpeg`，且零侵入不改动用户系统分区）；
  - `probe_vpu_status()` 增加 `bionic_ok` 校验（兼容 `/apex/com.android.runtime/lib64/bionic/libc.so`、`/system/lib64/libc.so` 与 `/system/lib64/bootstrap/libc.so`）。
- `tests/test_video_codec.py`：新增 `test_vpu_chroot_commands_inject_android_bionic_ld_library_path_without_leaking_to_host`，覆盖全部 3 处 `chroot` 构造、非 `export` 隔离及干净 APEX-only 目录的 `probe_vpu_status()` 判定。

### 自动化测试与 F50 真机实测
- 单元测试：`py_compile vpu_codec.py` 与 `test_video_codec` / `test_wave3_quality_vpu` / `test_feishu_push_opt` 共 **41/41** 全部通过；
- F50 真机实测（`10.10.1.240`）：
  - BusyBox `ash` 实测 `LD_LIBRARY_PATH=... exec chroot` 与管道内 `LD_LIBRARY_PATH=... chroot` 均正确传参且 `host_ld=EMPTY` / `after_ld=EMPTY` 无泄漏；
  - 原子同步 `vpu_codec.py`（SHA-256 `31f06f56afbd` 一致），`--ota-check` 返回 `ok 26.6.3`，`probe_vpu_status()` 返回 `True`；
  - 实片 `2026-11-25_07-21-36-front.mp4` 端到端实测：`vpu_transcode` 单进程 HLS `rc=0`（`0.82s`，`init=872 B`，`seg0=65,578 B`）；混合多段管道（宿主机 `ffmpeg` 解码 → `chroot vpu_h265_enc` → 宿主机 `ffmpeg` 封装）`rc=0`（`0.56s`，`init=872 B`，`seg0=66,325 B`）；重启 `tesla-viewer` 后 `/api/ver` 返回 `{"v": "26.6.3"}`。
