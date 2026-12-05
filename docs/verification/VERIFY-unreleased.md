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
