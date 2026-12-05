# SentryPod 26.6.1 工程改动与真机验收记录

本记录归档 **`26.6.1`** 版本的飞书视频推送链路优化、跨分钟硬件合成与 F50 真机验收结果。

---

## 2026-12-05 · 飞书视频推送链路全量优化与跨分钟硬件合成

### 背景与根因定位
针对“飞书视频告警及手动推送飞书等待时间较长”的反馈，结合源码与 F50 实机 `teslacam.img` 排查，定位到 6 处叠加瓶颈：
1. **exFAT UTC 偏移与目录级 `newest_mtime` 门控**：实测车机写入 exFAT `0x85` 目录项字节 23（`LastModifiedUtcOffset`）为 `0x80`（有效、UTC+0），旧 `dos_time()` 忽略该字节直接按本地 CST `time.mktime()` 解析导致时间戳整体早 8 小时；且 `notify_scan()` 按整个事件目录 `newest_mtime` 判定延迟，后续 1–3 分钟续录片段会反复重置等待计时。
2. **告警卡片被同步视频链路阻塞**：旧 `feishu_push_one()` 在视频转码与 4G 全量上传完成后才发卡片，期间车主无任何提醒，且单线程 `notify_loop()` 被阻塞。
3. **HW4 8 像素对齐回落 CPU 软编**：`make_push_video()` 与 `transcode_push_upload()` 原按 2 像素对齐，HW4 `1448×938` 在 480p/360p 算出 `740×480`/`556×360`（非 8 倍数），被 `vpu_codec._can_hw_encode_size()` 拒掉回落 CPU `libx265`（耗时 40–120s+）。
4. **推送转码帧率偏高与 `Q_SEM` 抢占缺失**：`build_push_video_cmd()` 固定输出 30fps、`scale` 未用 `flags=area`、ASS 水印仅 `-filter_threads 1`，且获取 `Q_SEM` 前未递增 `USER_TRANS[0]`，无法让后台 `prewarm_loop()` 主动让位。
5. **非流式 60MB 内存上传与 3×180s 无进度黑洞**：旧 `feishu_upload_file()` 整文件读入内存再拼接副本（峰值约 2× 文件大小），单次超时 180s×3 且不支持取消与实时进度。
6. **跨分钟导出回落两遍 CPU 软编**：`export_worker.py` 原仅在 `all(len(segs) == 1)` 时走 VPU 硬件路径，默认 30 秒裁剪有约一半概率跨 1 分钟分段边界而回落两遍 CPU 编码。此外 `pick_clip()` 查询 `IMAGE_INDEX.get_event_files()` 在 15s 缓存未命中时缺少 `force=True` 重试。

### 关键工程改动
- **`image_media.py`**：
  - `dos_time(raw, utc_off=0)` 支持 exFAT 字节 23（`LastModifiedUtcOffset`）有符号 7-bit 15 分钟偏移解码（`0x80` 有效时走 `calendar.timegm` 换算精确 epoch，未置位保持 `time.mktime` 兼容）。
  - `scan_event_metas()` 同步解析触发镜头 MP4 就绪状态并输出 `trigger_ready` 与 `trigger_mtime`。
  - `get_event_files()` / `get_event_meta()` / `get_event_meta_entry()` 新增 `force=False` 透传参数。
- **`vpu_codec.py`**：
  - `build_push_video_cmd()` 统一调整为 `24fps`、`scale=...:flags=area`，带 ASS 水印时启用 `-filter_threads 2`。
  - 新增 `build_export_multiseg_hw_enc_cmd()`：支持 1–6 路跨分钟多段单遍 FFmpeg 解码 + `fps:start_time=0` + `trim=start=0:duration` + `scale:flags=area` + `concat` + `xstack` + ASS 水印 → `-r <fps>` NV12 管道直喂 `vpu_h265_enc` / `vpu_h264_enc` + BT.709 faststart 封装（附 `max_kbps` 飞书 30MB 码率上限），消除 `concat` 丢失帧率导致的 25fps CFR 重复帧漂移。
- **`notify_service.py` & `sentry-viewer.py`**：
  - `feishu_push_one()` 视频模式改为先秒发带封面的告警卡片；自动告警（`test=False`）将视频转码上传投入去重单线程后台队列（`enqueue_feishu_video`，支持初始 `fp=None` 时延迟刷新重试），测试按钮（`test=True`）仍同步执行视频上传以便反馈真实成败。
  - `make_push_video()` 与 `transcode_push_upload()` 改为 8 像素对齐（HW4 `1448×938` → `744×480` / `552×360`）、增加飞书 30MB 安全码率上限，并在 `Q_SEM` 外层递增/递减 `USER_TRANS[0]` 迫使预热立即让位。
  - `feishu_upload_file()` 重构为 `HTTPSConnection`/`HTTPConnection` 64KB 流式分块 multipart 上传（精确 `Content-Length`、峰值内存约 64KB、单块写超时 30s、响应超时 60s、最多重试 1 次），支持 `on_progress(sent, total, bps)` 与 `cancel_ev` 立即中止；`sentry-viewer.py` 封装同步透传参数。
  - `notify_scan()` 在 `trigger_ready` 为真时以 `trigger_mtime` 计算延迟（不受后续续录片段重置），归档回落按事件时间戳防旧 `mtime` 误跳过；`pick_clip()` 缓存空命中时自动以 `force=True` 刷新重试。
- **`export_worker.py`**：
  - 硬件模式下多段（`any(len(segs) > 1)`）1–6 路导出自动接入 `build_export_multiseg_hw_enc_cmd()`，失败时仍平滑回落软件路径。
  - 飞书上传阶段接入 `on_progress` 与 `cancel_ev`，进度条平滑推进 `86% → 98% → 99%`，实时显示已上传 MB 与传输速率并支持取消。

### 自动化测试验证
- 新增单元测试套件 [`tests/test_feishu_push_opt.py`](../../tests/test_feishu_push_opt.py)（6 项覆盖 exFAT UTC 偏移、触发就绪与 `force=True` 刷新、HW4 8px 对齐与 `USER_TRANS` 抢占、秒发卡片+异步去重队列与同步测试模式、本地真实 `ThreadingHTTPServer` 64KB 流式上传/进度/取消/重试、跨分钟单遍 VPU 硬件合成与导出进度回调）。
- 回归结果：
  - `test_feishu_push_opt.py` + `test_pushplus_notify.py` + `test_architecture_hardening.py` + `test_image_media.py` + `test_video_codec.py` + `test_wave3_quality_vpu.py`：**73/73 PASS**；
  - `test_diag_logger.py`：**PASS**；
  - `node tests/test_overview_recovery.cjs`：**PASS**。

### F50 真机部署与硬件验收（`10.10.1.240`）
- 原子部署 `image_media.py`、`vpu_codec.py`、`notify_service.py`、`export_worker.py`、`sentry-viewer.py`（5 文件 SHA-256 全量核对一致），`--ota-check` 返回 `ok 26.6.0`，`/etc/init.d/tesla-viewer restart` 后 `/api/ver` 正常响应，进程常驻约 57.8 MB RSS。
- **真实 `teslacam.img` exFAT 时间与触发就绪核验**：
  - `SentryClips/2026-12-01_19-46-47`：`mtime=19:46:44`，`newest=19:46:46`，`trigger_ready=True`，`trigger_mtime=19:46:16`（原早 8 小时为 `11:46:44`）。
  - `SentryClips/2026-12-04_17-42-44`：`mtime=17:42:42`，`newest=17:42:44`，`trigger_ready=True`，`trigger_mtime=17:42:16`。
  - `SentryClips/2026-12-05_09-35-57`：`mtime=09:35:54`，`newest=09:35:56`，`trigger_ready=True`，`trigger_mtime=09:35:26`（触发片段早于 `event.json` 28s，首次轮询即满足延迟条件）。
- **F50 VPU 真机推送转码实测（30s 480p H.265）**：
  - `640×480` + ASS 水印：`hw=True`，耗时 **`3.82s`**，体积 `4.30 MB`，`24fps`，时长 `30.00s`。
  - HW4 对齐 `744×480` + ASS 水印：`hw=True`，耗时 **`3.75s`**，体积 `4.30 MB`，`24fps`（此前回落 CPU 软编需 40–120s+）。
  - `640×480` 无水印 `vpu_transcode`：`hw=True`，耗时 **`3.98s`**，体积 `4.30 MB`。
- **F50 VPU 真机跨分钟多段单遍硬件合成实测**：
  - 4 路 × 2 段跨分钟 30s `640×480`（直读 `teslacam.img` `subfile:`）：耗时 **`11.36s`**（带 ASS 水印 `10.27s`），体积 `3.81 MB`，时长 **`30.04s`**（此前回落两遍 CPU 软编）。
  - 6 路 × 2 段 10s `424×480`（只读测试目录 `2026-12-05_07-20-00`）：耗时 **`9.67s`**，体积 `0.98 MB`，时长 **`10.00s`**。
- **F50 真机 64KB 流式上传环回测试**：
  - 实测 `4,510,592 B` 真实 MP4 通过 `feishu_upload_file()` 流式送达本地回环服务端耗时 `27.3 ms`，进度回调准确抵达 `100%`。
- **F50 真机全链路 Mock 飞书 Open API 端到端实测（含 4G 上行限速模拟，零改动真实配置）**：
  - **Flow A（自动哨兵告警，模拟 4G 800 KB/s，真实 `teslacam.img` + VPU + 中文水印）**：`+0.29s` 即送达带 66KB 高清封面的告警卡片，`notify_push()` 在 `0.31s` 返回释放主循环；后台队列于 `+9.79s` 送达 `4.30 MB` / `640×480` / `24fps` / `30.00s` 可播放 H.265 视频，全过程进程 RSS 稳定（`28.7 MB → 28.8 MB`）。
  - **Flow B（设置页「测试推送」，`test=True` 同步校验）**：`+0.07s` 发测试卡片、`+3.82s` 同步完成视频上传与消息送达并返回准确结果。
  - **Flow C（播放页跨分钟 4 路×2 段 30s 带水印「推送飞书」，模拟 4G 600 KB/s）**：顺带定位并修复了硬件管道封装原始码流时默认 `probesize=5MB` 与 `out_time_us=N/A` 导致合成阶段进度停在 `5%` 的问题（`vpu_codec.py` 补 `-probesize 262144 -analyzeduration 50000`，`export_worker.py` 补 `total_size=` 平滑进度换算）；修复后进度每秒连续推进 `5% → 10% → … → 80% → 86% → 92% → 98% → 100%`，总耗时 `19.02s`，服务端实收 `3.81 MB` / `30.04s` 有效 MP4。
  - **Flow D（弱网 100 KB/s 中途点击取消）**：触发 `cancel_ev` 后 **`0.21s`** 内中止传输并抛出取消状态。
- 验收完毕已清理 `/tmp` 临时目录，`/mnt/mmc/archive/SavedClips/2026-12-05_07-20-00`（13 个测试文件）保持完好未改动。
