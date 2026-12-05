# 未发布迭代工程改动与真机验收记录

本记录汇总 `26.6.2` 之后的日常内部迭代改动与 F50 真机验收结果，待对外封版时归档至对应正式版本文档。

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
