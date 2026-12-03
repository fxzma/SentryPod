# 版本验收记录：26.3.0

- **日期**：2026-12-03
- **变更主题**：升级单进程零拷贝硬转引擎（`vpu_transcode`）与 2-HW+2-A76 四路异构调度；全面启用 HTTP/1.1 Keep-Alive + `TCP_NODELAY`；缩短遥测与冷拖动延迟；新增 iPhone 原画无损 fMP4 HLS 切片（`/api/orig-hls/`）；消除 `ImageIndex` 每秒全量重扫、`gaps=1` 抢占转码与缓存目录清理引起的偶发卡顿
- **交付模式**：正式封版发布 `26.3.0`（推送 `fxzma/SentryPod` `main` + 标签 `v26.3.0`，本地与 GitHub Release 同步产出安装包）

## 1. 改动清单（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)、[tests/test_video_codec.py](../../tests/test_video_codec.py)）

### 1.1 跨会话与切原画即时取消残留转码流（原画 / 硬解 / 软解通用）
- **问题**：用户观看 `360P/480P/720P` 后退出或切换到另一条录像播放原画时，`openPlayer()` 会生成新的 `watchId`，而 `closePlayback()` 调用的 `releaseDemand()`（`POST /api/live/demand`）未通知服务端终止旧 `watchId` 的在途 `_active_streams`，导致旧 4 路持续硬转或单槽 CPU 软解流继续占用 TF 卡与 CPU `2–8s`。
- **改动**：
  - 后端新增 `_cancel_watch_streams(watch, gen=0, permanent=False)`，并在 `stream_still_needed()` 首行检查 `stream.get("cancelled") or _is_watch_gen_obsolete(watch, gen)`；
  - `live_demand()` 支持可选 `watch` 与 `gen` 字段：收到 `closed=True` 时以 `permanent=True` 永久终止旧 `watchId` 的全部硬解/软解在途流与抢跑线程；收到 `q="orig"` 时终止当前 `watchId` 的活跃转码流但不越界抬高后续 `orig -> 低清` 的 `seekGen`；
  - 前端 `releaseDemand()` 与 `updateDemand()` 携带 `watch`（原画时同步携带 `gen`）；后端 `/media/` 收到原画请求（`qv == "orig"`，无需 `&g=`）时同步调用 `_cancel_watch_streams(watch, gen=media_gen, permanent=False)`，多路并发原画请求不会重复递增 `_watch_gens`。

### 1.2 恢复原画同会话浏览器 HTTP 缓存与跨分钟预加载优化
- 前端 `mountCell()` 与 `readySource()` 移除原画 URL 上的 `&g=${seekGen}`（恢复为 `file.url + '?watch=' + watchId`，HLS 低画质仍保留 `&g=` 用于 40ms 跳转取消），恢复同会话内切视角/全览/回看片段时的浏览器 `Cache-Control: private, max-age=600` 缓存命中；
- `prepareNext()` 在保持慢网抗争抢（部分缓冲仍延迟）前提下，允许原画在已缓至当前片段末尾（`lead >= remaining - 0.25`）或拥有充足余量（`lead >= 12s`）及 EOF 时提前预加载下一分钟。

### 1.3 错峰延后 `loadGapEvidence()`（原画 / 硬解 / 软解通用）
- 实机测量 `DriveClips`（63 段 = 252 个 MP4）冷扫 `annotate_timeline_gaps()`（`gaps=1`）耗时 `11.68s`、`RecentClips` 耗时 `3.79s`，此前在 `openPlayer()` 挂载四路视频的同一毫秒同步发出，直接挤破 Chrome 单域名 6 连接上限并与首帧争抢 TF 卡 I/O。
- 新增 `cancelGapEvidenceTimer()` 与 `scheduleGapEvidence(minDelay, maxWait)`：先同步复用已有内存缓存绘制时间轴，再等待全部活跃健康视角完成首帧解码（`readyState >= 2`）且至少 `1.2s`（兜底上限 `4.5s`；实时预览 `0.8s / 3.0s`）后才发起 `/api/timeline?...&gaps=1`，并在 `closePlayback()` 中及时取消定时器。

### 1.4 缩短原画四路全览起播等待并消除首帧缓冲提示闪烁（含第 4 路 `onwaiting` 反杀与连接槽让路修复）
- `mountCell()` 为新挂载的原画 `<video>` 标记 `_nativeFresh = true`（复用原画 `seekWall()` 跳转时同步重置），并将初始「缓冲中…」提示延迟 `800ms` 展示（首帧提前到达则直接取消不闪烁）；
- `syncOverview()` 的 `nativeReady()` 对刚挂载/刚跳转的原画视角在 `readyState === 2` 且已缓冲 `>= 0.6s`（或至片尾）时即同步放行起播，并给予 `2.0s` 升级过渡窗口（期间保持 `lead >= 0.3s` 不回弹 `holdOverview()`；升至 `readyState >= 3` 自动毕业，超时仍未升级则无缝回退至 `recoverNativeStall()` 5ms 轻推恢复逻辑）；
- `mountCell()` 的 `v.onwaiting` 在 `_nativeFresh` 2 秒过渡期内且实际已有 `>= 0.25s` 缓冲（或已至片尾）时，忽略 Chromium 对 `readyState === 2` 调用 `play()` 附带触发的规范 `waiting` 事件，避免前 3 路出画后唯一处于 `rs=2` 的第 4 路自我反杀回 `holdOverview()` 并弹出「缓冲中…」；真正缺缓冲（`< 0.25s`）仍立刻进入缓冲同步；
- 四路起播前腾空 Chrome 6 连接槽：新增 `scheduleTelemetry()`，四路全览下将 `/api/telemetry` 错峰延后 `300ms`（`SentryClips` `900ms`，同时保留单路即时拉取与哨兵导出水印数据）；`updateDemand()` / `releaseDemand()` 通过 `demandPreviewWatch` 仅在确实有在途低清转码需要取消时发送 `POST /api/live/demand`，纯原画打开/切换/关闭全程零空发、零 7 秒空心跳。

## 2. 本地测试与 F50 真机验收

### 2.1 本地全量回归测试
- `py_compile`（`sentry-viewer.py`、`vpu_codec.py`、`image_media.py`）与 4 块内嵌 `<script>` `node --check` 全部通过；
- 全部 **13/13** 前端 `tests/*.cjs` 通过（`test_overview_recovery.cjs` 更新/新增原画无 `&g=` 缓存、`_nativeFresh` 四路起播与防回弹、`releaseDemand`/`updateDemand` 传 `watch`/`gen`、`scheduleGapEvidence` 错峰用例）；
- 全部 CI Python 回归测试通过（核心 9 组 **77/77** + 其余 11 组 **159/159** + `test_partition_mounts.py` **9/9**，含 `test_video_codec.py` 新增的无 `&g=` 原画切回停流不越界与 `live_demand(closed=True)` 立刻停 CPU 软解流用例）。

### 2.2 F50 真机部署与接口/页面验收（`10.10.1.240`）
- **部署状态**：`/opt/tesla-sentry/sentry-viewer.py`（SHA-256 `eaf72cd8600d`，`--ota-check` 返回 `ok 26.2.1`，运行 `PID 6408`，VPU `hw_available=True`）。
- **真机硬解 / 软解 / 原画三模式接口自检**：
  - 真实 VPU 硬解 `360p` 产片 `41,791 B`（`617 ms`）后，模拟 4 路无 `&g=` 原画请求仅用 **`58 ms`** 释放 `Q_SEM`，且后续切回低清 `gen=4` 正常有效；
  - 真实 CPU 软解 `360p`（`mode="sw"`）产片 `44,068 B`（`263 ms`）后，发送 `live_demand(closed=True, watch=...)` 仅用 **`672 ms`** 释放 `Q_SEM` 并永久封堵旧 `watchId`；
  - 原画 `/media/...?watch=...`（无 `&g=`）返回 HTTP `206` + `X-TSF-FastStart: 1` + `Cache-Control: private, max-age=600`；结束后 F50 残留 `vpu_h26*` / `ffmpeg` 进程数为 **`0`**。
- **F50 真实页面轻量冒烟（独立桌面标签页，经 WireGuard `10.10.1.240`，验后还原 `360p` 并关闭）**：
  - 首轮冒烟（`eaf72cd8600d`）：两条哨兵录像四路原画全览迅速清晰出画，28 条 `/media/` 均无 `&g=`（全部 `206` + `x-tsf-faststart: 1`），`gaps=1` 错峰发出，`360p` 硬解四路播放 14s 流畅、切回原画迅速出画；
  - 跟进复测（`761c0771671f`，`PID 5751`）：连续测试 1 条哨兵 + 2 条行车记录（含四路全览 seek `180s` 跨段），4 路均迅速同步清晰出画并平滑推进，**彻底消除「先出 3 路、第 4 路弹缓冲中…」**；Network 验证纯原画切换与四路跨段期间 `POST /api/live/demand` 为 **`0` 次**，四路 `/api/telemetry` 与 `gaps=1` 均在 4 路 `/media/` 首包之后错峰发出；SentryPod 应用侧控制台报错 **`0`** 条。

---

## 3. 单进程零拷贝 VPU 硬转码引擎（`vpu_transcode`）改动与实机验收

### 3.1 改动清单（[vpu-runtime/bin/vpu_transcode](../../vpu-runtime/bin/vpu_transcode)、[vpu_codec.py](../../vpu_codec.py)、[sentry-viewer.py](../../sentry-viewer.py)、[scripts/vpu-load.sh](../../scripts/vpu-load.sh)、[scripts/build-run-installer.py](../../scripts/build-run-installer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)）
- **单进程零拷贝运行程序（仅合入已裁剪编译产出物 `vpu-runtime/bin/vpu_transcode`，83 KB ARM64 Bionic PIE ELF，`$ORIGIN` RUNPATH，不含任何 C 源码或调试符号）**：
  - 集成纯 C 轻量 MP4 解封装（支持 H.264/H.265 常规文件及 `teslacam.img` 物理偏移子文件窗口，解析 `moov` 仅 `0.1–0.2 ms`）、展锐 T760 VSP 硬解+1/2 硬件缩放、解码/编码同 ION `dmabuf_fd` 双 IOMMU 真零拷贝共享与双核流水线并行、ARM64 NEON NV12 双线性缩放（支持 `360P`/`720P`）、H.265/H.264 硬编及纯 C fMP4 HLS / FastStart MP4 封装；
  - 端到端透传真实 90 kHz PTS 与切片边界强制 IDR，切片间 `tfdt` 零缝隙衔接，彻底消除原 5 进程 rawvideo 管道 PTS 丢失、`setpts` 分段拟合近似、`ESPIPE` 管道 Seek 及 `tpad` 垫帧补丁。
- **跨 chroot 零挂载接入与业务替换**：
  - [vpu_codec.py](../../vpu_codec.py) 新增 `has_vpu_transcode()`、`_parse_local_mp4_input()`（兼容普通路径与 `subfile:` 协议）与 `_build_vpu_transcode_cmd()`（通过 `exec 3<in; exec 4<out_dir; exec chroot ... vpu_transcode` 继承宿主机 FD，无需新增 bind mount 且无残留 shell 进程）；
  - 全面接管 `build_preview_parts_cmd()`（fMP4 HLS）、`build_variant_cmd()`（FastStart MP4 预热）、`build_push_video_cmd()`（无水印剪辑）与 `build_export_single_hw_cmd()`（无水印单路导出，支持 `--progress`）；带 ASS 水印导出、多路 `xstack` 拼接与 HTTP 分片源平滑保留既有硬编/软解兜底路径；
  - `is_valid_fmp4_segment()` 新增 `trun` 逐帧时长累计校验（`min_duration_ticks`），配合 [sentry-viewer.py](../../sentry-viewer.py) 升级缓存版本 `RES_ENC_VER = "4"`、`_valid_preview_part()` 完整读取 `.m4s`（修复 `>64 KB` 720P 切片缓存命中误判）、对 90 kHz 绝对 `tfdt` 切片跳过覆盖式 `rebase_fmp4_segment()`、在 `vpu_transcode` 就绪时关闭高发热 3 进程软解脉冲（`_should_use_hybrid_pulse()`），并在 `OTA_VPU_FILES`、[scripts/vpu-load.sh](../../scripts/vpu-load.sh) 与 [scripts/build-run-installer.py](../../scripts/build-run-installer.py) 同步纳入 `vpu_transcode`。

### 3.2 本地回归测试
- `py_compile`（`vpu_codec.py`、`sentry-viewer.py`、`scripts/build-run-installer.py`）与全部 **13/13** 前端 `tests/*.cjs` 通过；
- 全部 **18** 组 CI + 编解码 Python 单测（**241/241**，含 `test_video_codec.py` 新增单进程 `vpu_transcode` 命令构建、`subfile:` 偏移解析、VFR 90 kHz 切片校验、`vpu-runtime` 零源码/零符号/含 `$ORIGIN` 校验与 `OTA_VPU_FILES` 14 项清单校验）全部通过；
- `build-run-installer.py` 打包冒烟确认 `.run` 负载完整包含全部 15 个 VPU 运行时产出物（含 `vpu-runtime/bin/vpu_transcode`）。

### 3.3 F50 真机部署、同条件压测与真实页面验收（`10.10.1.240`）
- **部署状态**：`/opt/tesla-sentry/sentry-viewer.py`（SHA-256 `db65aa0c6e3d`，`--ota-check` 返回 `ok 26.2.1`，运行 `PID 17446`）、`/opt/tesla-sentry/vpu_codec.py`（`c85fa142f664`）、`/opt/tesla-sentry/vpu/bin/vpu_transcode`（`bfe85f06cdc9`，83,040 B，经 `vpu-load.sh` 同步至 `/opt/mu300/android/opt/vpu-runtime/vpu_transcode`，`probe_vpu_status()["binaries"]["transcode"] == True`）。
- **同条件实机对照压测（严重 3.78s VFR 晨昏片段 `2026-12-02_07-53-53`，`640×480 @ 24fps H.265 500kbps`）**：
  - 单路冷启 `5s`：`init.mp4` `118 ms → 33 ms`，首片 `275 ms → 211 ms`（中段 `ss=20` `231 ms → 179 ms`），系统 CPU `21.8% → 13.0%`；
  - 4 路并行冷启 `5s`：进程数 `20 → 4`，`init.mp4` `299 ms → 42 ms`，全 4 路首片 `918 ms → 877 ms`，系统 CPU `31.0% → 14.0%`（vs Hybrid 软解 `90.7% CPU / 67.0°C`）；
  - 4 路并行完整 `60s`：`32.62 s → 31.58 s`（触及单核 `/dev/sprd_vsp` ~212 fps 硅片上限），系统 CPU **`35.1% → 14.7%`（降幅 58%）**，机身温度 `52.3°C → 48.3°C`；4 路总时长漂移由 `124–193 ms` 降至 `8.4–9.2 ms`（45.0s 跨 VFR 跳变处同帧 PSNR `37.34 dB`）；
  - 9 组编解码/分辨率/格式矩阵（`360P`/`480P`/`720P`、`H.264`/`H.265` 互转、HLS 与 FastStart MP4、`--progress` 输出）及生产 `vpu_codec.build_*` 实机全链路自检全部通过，首帧 PSNR `39.58–43.58 dB`，结束后残留进程数为 **`0`**。
- **F50 真实页面轻量冒烟（独立桌面标签页，经 WireGuard `10.10.1.240`，验后还原 `480p` 并关闭）**：
  - 打开当日 `DriveClips` 4 路行程（`07:10:00–08:14:00`）全览：依次验证 **480P** 起播与播放（F50 CPU 仅 `19–22%`）、时间轴中段 **Seek**（精准落点 `07:42:26` 并平滑跨分钟推进）、切换 **360P** 与 **720P** 均 4 路同步清晰出画流畅推进；
  - Network 核验 `init.mp4`（`m=hw&v=6-4`）与全部 4 路 `part.m4s`（`480p/360p/720p`）均返回 HTTP `200`，**`0` 次 `409` 回退、`0` 次 `500/503` 错误**；SentryPod 应用侧控制台报错 **`0`** 条，界面零布局跳动。

---

## 4. HTTP/1.1 Keep-Alive 与 `TCP_NODELAY` 长连接复用改动与实机验收

### 4.1 改动清单（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_http_keepalive.py](../../tests/test_http_keepalive.py)）
- **长连接复用与低延迟套接字（`Handler`）**：
  - 将内嵌 HTTP 服务端 `Handler` 升级为 `protocol_version = "HTTP/1.1"`，启用 `disable_nagle_algorithm = True`（`TCP_NODELAY=1`），消除 Keep-Alive 下小包与响应头的 Nagle 延迟，并移除 `_viewer_text()` 与 `_json(..., etag_cache=True)` 中过时的局部 `HTTP/1.1 + Connection: close` 特判；
  - 设置单连接复用空闲超时 `keep_alive_timeout = 8.0` 秒（首次请求与活跃读写仍维持 `SOCK_TIMEOUT = 30` 秒）、单连接最大复用 `keep_alive_max_requests = 100` 次，输出标准 `Connection: keep-alive` 与 `Keep-Alive: timeout=8, max=<剩余次数>` 响应头，并在空闲超时/对端断开时静默关闭不刷错误日志。
- **RFC 9112 请求/响应边界护栏与流式写兜底**：
  - 新增 `_CountingReader` 包装 `rfile`，在 `parse_request()` 后精确统计请求体消费字节数；凡 `POST/DELETE` 未读完 `Content-Length` 或携带 `Transfer-Encoding` 的请求统一强制 `Connection: close`，杜绝连接复用错位；
  - 在 `send_response()` / `send_header()` / `end_headers()` 统一核验非无体响应（排除 `HEAD`/`204`/`304`/`1xx`）均携带 `Content-Length`，否则强制 `Connection: close`；`_send()` 对 `HEAD`/`204`/`304`/`1xx` 跳过响应体写出，且 `204`/`1xx` 不再发出多余 `Content-Length`；
  - 全面审计并加固 `serve_file`、`_serve_internal_img`、`_serve_zip_download`、`/api/export/stitch/dl`、`/api/export/burn/dl`、`/media/` Range 循环、`_playback_preview`、`_serve_notify_thumb`、`_serve_thumb` 等全部流式写路径：任何提前中断或写入异常均强制 `self.close_connection = True`；SSE `/api/live/ready` 继续保持显式 `Connection: close`。
- **线程池防饿死自适应降级（`BoundedServer`）**：
  - 提升 `max_workers` 由 `48 → 64`，新增线程安全 `_active_workers` 计数与 `keep_alive_soft_limit = 36`；当并发活跃工作线程达到软上限时通过 `keep_alive_allowed()` 自动下发 `Connection: close` 降级为短连接，保证多标签页长开时不会耗尽 F50 线程槽位。

### 4.2 本地回归测试
- `py_compile`（`sentry-viewer.py`）通过；
- 新增专项单测 [tests/test_http_keepalive.py](../../tests/test_http_keepalive.py)（**9/9** 通过）：覆盖单 socket 跨 10 路由/方法复用（`/`、`/static/hls.light.min.js` `200/304`、`/api/events` `200/304`、`HEAD /media/`、`Range 206`、`POST /api/live/demand`、`204 /api/skin`、`/api/ver`）、未登录 `HEAD 401` 零响应体保帧、未读 `POST` 体与 `Transfer-Encoding: chunked` 强制 `close`、`HTTP/1.0` 与客户端 `Connection: close`、软上限自适应降级、`max_requests` 上限收口、空闲超时自动回收工作线程、`TCP_NODELAY` 开启以及大文件流中断 / SSE 清理；
- 全量本地回归 **Python 21/21 套件** + **Node 13/13 脚本** 全部通过。

### 4.3 F50 真机部署、WireGuard 复测与真实页面验收（`10.10.1.240`）
- **部署状态**：`/opt/tesla-sentry/sentry-viewer.py`（SHA-256 `a46336f4875c31e1`，`--ota-check` 返回 `ok 26.2.1`，运行 `PID 10008`）。
- **WireGuard 直连 Keep-Alive 实测（本机 → `10.10.1.240:8080`）**：
  - 10 次连续混合请求（`GET /manifest.json`、`HEAD/GET /favicon.ico`、`GET /login`、`GET /static/hls.light.min.js` `200` + 5 次 `304`）全程仅使用 **1 个 TCP 连接**（`10.10.1.50:52605`），响应头稳定返回 `HTTP/1.1`、`Connection: keep-alive`、`Keep-Alive: timeout=8, max=99..90`；
  - 8 次连续 `HEAD /favicon.ico` 延迟对照：短连接（`Connection: close`）均值 **`50.6 ms`**（`40.1–70.3 ms`）→ Keep-Alive 复用均值 **`20.6 ms`**（`18.2–26.2 ms`），单次请求直接节省 **`30.0 ms`（`-59.3%`）**；
  - 客户端静默等待后 F50 在 **`8.01 s`** 精准关闭空闲连接（`recv=b''`），无残留线程或 FD 泄漏。
- **F50 真实页面轻量冒烟（独立桌面标签页，经 WireGuard `10.10.1.240`，验后还原 `480p` 并关闭）**：
  - 首页 54 条哨兵事件直出无布局跳动；打开 `SentryClips/2026-12-02_07-05-35` 四路全览，`480P` 起播与流畅播放、时间轴中段 `320s` 跳转、切换 `原画` 跨分钟段（`2.49–2.75 MB/s`）均顺滑无卡顿；
  - Network 抽检确认 `GET /api/events`（`200 max=81`、`304 max=67`）、`GET /api/playback-preview/part.m4s`（`200 max=10`，单连接已连续复用 90 次）与 `GET /media/...mp4`（`206 max=94/98`）均稳定复用 `HTTP/1.1` + `Connection: keep-alive`；全程 **`0` 次** `ERR_CONTENT_LENGTH_MISMATCH` / `ERR_EMPTY_RESPONSE` / `5xx`，SentryPod 应用侧控制台报错 **`0`** 条；
  - 关闭页面并过空闲超时后 F50 进程健康复检：`PID 10008`，`VmRSS 83.5 MB`，`Threads 10`，`FDs 8`，残留转码进程 `0`。

---

## 5. 四路全览拖动起播延迟、遥测扫盘与 HLS 关键帧吸附优化改动与实机验收

### 5.1 改动清单（[sentry-viewer.py](../../sentry-viewer.py)、[vpu-runtime/bin/vpu_transcode](../../vpu-runtime/bin/vpu_transcode)、[tests/test_drive_retention.py](../../tests/test_drive_retention.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)）
- **极速化 `/api/telemetry` 与四路首帧错峰（消除 93% TF 卡读盘尖峰与 6 连接占槽）**：
  - [sentry-viewer.py](../../sentry-viewer.py) 新增 `_sample_tesla_sei()`：每帧仅读前 `1 KB` NAL 头部并在遇到编码视频 slice 时立即停止，避免原先 `f.read(ln)` 把整帧 `40–100 KB` 图像负载全部读入 Python（读盘量直降 **97%+**）；`parse_telemetry()` 对无 SEI 片段（如部分 `RecentClips` / 停车录像）在采样头部 12 帧 + 中尾 2 哨兵帧无命中后立即早退；
  - `telemetry_cached()` 为正常解析但无 SEI 的片段写入 `{"_no_sei": true}` 负缓存，重复访问免二次扫盘；
  - 前端 `scheduleTelemetry()` 在四路全览（`camSel === 'all'`）下对齐 `scheduleGapEvidence()` 策略，等待所有活跃健康视角达到 `readyState >= 2`（兜底上限 `2000ms` / 哨兵 `3000ms`）后再发起 `/api/telemetry`，避免冷起播阶段争抢 TF 卡与 Chrome 6 连接槽。
- **冷拖动落点对齐与 `/api/playback-source` 四路合并**：
  - 新增 `snapPreviewOffset(offset, maxLen)` 并在 `seekWall()` 处于非原画未缓冲冷跳转时调用：将落在 `.38–.99` 双片死区（剩余时长 `< 0.55s` 起播门槛或边缘废片）的拖动目标对齐至整秒边界（`.65–.99` 向上进 1 秒、`.38–.64` 向下取整，已缓冲区间内拖动保持精确微调不吸附），避免 55% 随机拖动被迫等待 2 片（省 `+420–650ms`）及白编尾部碎片；
  - `readySource()` 新增 `_partsSpecInflight` 并发去重并将 `_partsSpecCache` 有效窗口扩至 `180s`（编解码设置变更时同步清空），四路并发冷开共享 **1 次** `/api/playback-source` 探测。
- **单进程硬转引擎 `vpu_transcode` HLS 40ms 关键帧前向吸附（仅合入已裁剪编译产物 `vpu-runtime/bin/vpu_transcode`，83,056 B，`$ORIGIN` RUNPATH，不含任何 C 源码）**：
  - 实机排查发现 Tesla 白天 36fps 录像的 IDR 关键帧常落在整秒后 `18–21ms`（如 `25.018s`），此前 `2ms`（`180` ticks）容差导致三路同时回退 0.5s 多解 54 帧废帧；在 HLS 模式下放宽前向吸附容差至 `40ms`（`3600` ticks，严格低于前端 `bufferedPosition()` `45ms` 容差，MP4 导出维持 `2ms` 精确帧裁剪），直接免去 0.5s 无效前导硬解。

### 5.2 本地全量回归测试
- `py_compile`（`sentry-viewer.py`）与全部 5 块内嵌 `<script>` `node --check` 通过；
- 全量 **Python 21/21 套件** + **Node 13/13 脚本** 通过（含 `test_drive_retention.py` 新增 `parse_telemetry` 仅读头部 + 无 SEI 早退/负缓存用例，`test_overview_recovery.cjs` 新增 `scheduleTelemetry` 首帧等待、`snapPreviewOffset` 边界与 4 路 `readySource` 合并探测用例，以及 `test_video_codec.py` 二进制无源码/无符号/含 `$ORIGIN` 校验）。

### 5.3 F50 真机部署、同条件前后对比与真实页面验收（`10.10.1.240`）
- **部署状态**：`/opt/tesla-sentry/sentry-viewer.py`（SHA-256 `52352e180f0bf4df`，`--ota-check` 返回 `ok 26.2.1`，运行 `PID 12819`）、`/opt/tesla-sentry/vpu/bin/vpu_transcode` 与 `/opt/mu300/android/opt/vpu-runtime/vpu_transcode`（SHA-256 `98b8f4bf1d1dd9d5`，83,056 B）。
- **同条件实机前后对照**：
  - `/api/telemetry`：`DriveClips`（38.5 MB，648 帧 SEI）耗时由 **`1,162.9 ms → 299.6 ms`**（提速 **3.9×**，读盘量降 **97%+**）；`RecentClips` 无 SEI 由 `38.4 ms` 降至 **`8.9 ms`**（冷扫）与 **`0.16 ms`**（负缓存命中）；
  - 白天 `DriveClips` 4 路并行 `480P H.265`（`ss=25s, count=6s`）：`front/left/right` 解码帧数由 `234 → 216`（零废帧前导），首片 `seg0` 分别由 `1.042s → 0.560s`（**-46%**）、`1.104s → 0.720s`（**-35%**）、`1.075s → 0.716s`（**-33%**），四路最慢路首片由 **`1,104 ms → 793 ms`**（**-28%**），输出字节完全一致。
- **F50 真实页面轻量冒烟（独立桌面新标签页，经 WireGuard `10.10.1.240`，不干扰已有标签页）**：
  - 连续测试两条 `DriveClips` 4 路 `480P` 全览（`18:17–18:53` 与 `07:10–08:14`）及 2 次中段拖动（`1200s` 对齐 `&at=49`、`2500s` 对齐 `&at=18`），4 路均同步秒出画、跨分钟无缝推进且零缓冲卡顿；
  - Network 全量核验（870 条请求）：`/api/playback-source` 全程仅发 **1 次**（四路去重生效），6 次 `/api/telemetry` 均在首帧 `part.m4s` 后错峰发出且全部迅速 `200`（HUD 车速/挡位/转向灯/油门/G 值实时刷新），所有完成 `part.m4s` 均为 `200` + `HTTP/1.1 keep-alive`；**`0` 次** `5xx`/`409`/`ERR_CONTENT_LENGTH_MISMATCH`，SentryPod 应用侧控制台报错 **`0`** 条。

---

## 6. 四路全览「2 路 `vpu_transcode` 硬解 + 2 路 A76-1T 协同解码」异构调度改动与实机验收

### 6.1 改动清单（[vpu_codec.py](../../vpu_codec.py)、[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)）
- **统一跨引擎时间基准与协同管线（[vpu_codec.py](../../vpu_codec.py)）**：
  - `build_preview_parts_cmd()` 在 FFmpeg HLS fMP4 封装参数补充 `-hls_segment_options video_track_timescale=90000`，确保 A76 软解 + `vpu_h265_enc` 硬编产出的 `.m4s` 与 `vpu_transcode` 共享 `719 B` `init.mp4` 具有完全一致的 `timescale=90000` 和 `hvcC` 参数集；
  - 允许显式 `hybrid_sw_dec=True`（配合 `threads="1"` 单线程 A76 解码）绕过 `vpu_transcode` 承接 3–4 路异构分流，默认 `hybrid_sw_dec=False` 仍走零拷贝 `vpu_transcode`。
- **原子化 2+2 异构槽位调度、精准重基准与温控回落（[sentry-viewer.py](../../sentry-viewer.py)）**：
  - 新增 `_can_hetero_hybrid_offload()`，限定在 `vpu_transcode` 就绪、`360p/480p`、本地/镜像 H.264 源且 `hybrid_burst_allowed()`（SoC `< 65°C`，回滞 `< 62°C`）时开放异构分流；
  - 在 `preview_part()` 槽位锁内原子统计活跃 `hw_dec_active` 与 `hyb_active`：1–2 路并发 100% 保持纯硬解 `vpu_transcode`（~15% CPU）；第 3–4 路并发时自动将后 2 路分配为连续整段 `HYBRID-1T`（`hetero_hybrid=True`，`threads="1"`），不设 4 秒中断悬崖；若连续负载触发温控（`>= 65°C`）则自动无感回落为 4 路纯硬解降温；
  - `_encode_preview_parts()` 改为按实际产出引擎 `used_xcd`（是否由 `vpu_transcode` 产出）决定是否跳过 `rebase_fmp4_segment()`，确保 `HYBRID-1T`（即使 `timescale=90000`）在中段拖动时仍严格重基准至 `part * 90000`；`_save_shared_init()` 优先保留 `vpu_transcode` 的 `719 B` `init.mp4`。

### 6.2 本地全量回归测试
- `py_compile`（`vpu_codec.py`、`sentry-viewer.py`）通过；
- 全量 **Python 21/21 套件**（含 `test_video_codec.py` 19/19 新增 `hybrid_sw_dec=True` `-threads 1` + `-hls_segment_options video_track_timescale=90000` 与 `_can_hetero_hybrid_offload()` 温控/画质/缓存门控单测）+ **Node 13/13 脚本** 全部通过。

### 6.3 F50 真机 60s 温升/同步离线验证、部署与真实页面验收（`10.10.1.240`）
- **部署状态**：`/opt/tesla-sentry/vpu_codec.py`（SHA-256 `f25f56c9dadd23cc`）、`/opt/tesla-sentry/sentry-viewer.py`（SHA-256 `3cc45949ba78fed5`，`--ota-check` 返回 `ok 26.2.1`，运行 `PID 11714`）。
- **离线 60 秒满载温升、夜间 VFR 与跨引擎共享头实测**：
  - 白天 `36fps` 整段 60s（`DriveClips`）：四路总耗时由 `~39s`（`1.53×` 实时）降至 **`19.06s`（`3.15×` 实时）**，首片 `p0_max` 由 `830 ms` 降至 **`412 ms`**；机身板温峰值仅 `50.9°C`（5s 冷却回落至 `45.7°C`），`HYBRID-1T` 在 12–14s 跑完即退、整段结束时 SoC 已自然回落至 `47–58°C`；
  - 夜间 `RecentClips`（`U盘直读` `24/33.35fps` 20s）：四路 **`4.82s`（`4.15×` 实时）**，`p0_max = 360 ms`，`back` 达 `5.42×` 彻底不掉队；
  - 晨昏剧烈 VFR 整段 60s（`07-53-53`）：四路 **`14.55s`（`4.12×` 实时）**，`p0_max = 410 ms`；全部 4 路统一拼 `vpu_transcode` 共享 `719 B` `init.mp4` 全程解码 **`0` 报错**，`t=45s` 跨 VFR 同帧 PSNR 达 `32.5–43.5 dB`。
- **生产 `preview_part()` 四路并发自检（白天 36fps，`ss=30s`）**：
  - 实时捕获 `_active_streams` 精确分流为 **`2 VPU_XCD + 2 HYBRID-1T`**（均 `start=30, end=60` 连续整段）；四路 `p30` 齐发 `689 ms`（`HYBRID-1T` 精准重基准 `tfdt=30.000s`，`VPU_XCD` 为 `30.028s/30.038s`）；持续运行 `4.7s` 产出 `13–18` 秒分片（最慢路 **`2.77×` 实时**），取消后残留进程 **`0`**。
- **F50 真实页面轻量冒烟（独立桌面新标签页，经 WireGuard `10.10.1.240`，验后关闭）**：
  - 白天 `DriveClips`（`08:00–08:23`）4 路 `480P` 全览及 2 次未缓存中段拖动（`450s`、`1020s`）：视觉核对四路物理车辆跨视角精准对齐、1.0× 正常播放速度、缓存条快速领先、零卡顿；
  - 夜间 `RecentClips`（`U盘直读`）4 路 `480P` 全览 + 拖动（`1800s`）：四路同步流畅推进（`part=48..58`）；
  - Network 核验 `part.m4s` 全部 `200` + `HTTP/1.1 keep-alive`（`max=74/83`），**`0` 次** `5xx`/`409`/`MEDIA_ERR`，SentryPod 应用侧控制台报错 **`0`** 条。

---

## 7. iPhone 原画无损 fMP4 HLS 切片与流媒体连接优化改动与实机验收

### 7.1 改动清单（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_orig_faststart.py](../../tests/test_orig_faststart.py)、[tests/test_live_follow.cjs](../../tests/test_live_follow.cjs)、[AGENTS.md](../../AGENTS.md)）
- **后端纯 Python 零转码无损原画 fMP4 HLS 切片器（`/api/orig-hls/`）**：
  - 新增 `_OrigHlsIndex`、`_build_orig_hls_index()`、`_get_orig_hls_index()`（64 项 LRU 缓存）、`_build_orig_hls_segment()` 与 `_orig_hls_playlist()`，直接解析 MP4 `moov`（同时支持归档文件与 U 盘镜像 `ImageStream`，兼容 H.264 及 HW4 H.265 `hev1 -> hvc1` 改写、可选 `ctts` B 帧偏移，并自动将特斯拉原片末帧 `stts delta=0` 补齐为前一非零帧时长以满足 CMAF/iOS `ManagedMediaSource` 严格单调要求），按 `stss` 关键帧聚合为 `~1.5s` 独立分片；
  - 新增 `Handler._orig_hls()` 提供 `/api/orig-hls/index.m3u8`、`init.mp4`、`part.m4s`，支持 `ETag`/`304`、`Range 206`、`MEDIA_SEM`/`MEDIA_ACTIVE` 限流、`MEDIA_SNDBUF` 控缓冲与 `select` 断开即时中止；不可切片文件返回 `415` 供前端自动回退直连 `/media/`；
  - `/media/` 补充 `ETag`、`Last-Modified`、`If-Range`、`If-None-Match 304` 与 `MEDIA_SNDBUF = 131072`（Linux 内核生效 256 KB，实测 `txQ` 峰值由 `5.18 MB` 压至 `~0.8 MB`）；`/api/timeline?gaps=1` 在 `MEDIA_ACTIVE >= 3` 时立即让路返回 `202` 并增加忙态扫描预算与让出。
- **前端仅针对 `IS_IOS` 原画接入 `origHlsStream()`（桌面端原画路径保持不变）**：
  - 新增 `origHlsStream()`：`IS_IOS` 下原画（全览与单路）通过 `hls.js + ManagedMediaSource`（显式设置 `disableRemotePlayback = true`）直拉 `/api/orig-hls/index.m3u8`，彻底绕开 iOS `AppleCoreMedia` 渐进 MP4 强行补下载 `0..目标位置` 几十~上百 MB 导致的慢播与反复回跳；4 路缓冲上限 `8s / 16 MB`、后缓冲 `4s` 防止 iPhone 内存压力；快速连点进度条时即时调用 `v._hls.startLoad(offset)` 重定向；遇到 `415` 或不可恢复错误自动无感回退直连 MP4；
  - `IS_IOS` 禁用面向 Chromium 的 `+5ms` 轻推与原画隐藏 `<video>` 预加载；`syncLiveStream()` 仅在 `liveMode && followLatest` 时保持 `/api/live/ready` SSE 连接，历史回看时释放 1 条 HTTP/1.1 并发槽；
  - 同步补充 `AGENTS.md` 更新日志编写与提交/打包/发布前确认规范。

### 7.2 本地回归测试
- `py_compile`（`sentry-viewer.py`）与内嵌 `<script>` 语法检查通过；
- [tests/test_orig_faststart.py](../../tests/test_orig_faststart.py) 扩展覆盖 H.264/H.265(`hev1->hvc1`)/`ctts` 无损切片帧字节逐位还原、HTTP `/api/orig-hls/`（200/206/304/404/415）、`/media/` `ETag`/`If-Range`/`304`、`gaps=1` 忙态 `202` 与前端 `origHlsStream()`/`IS_IOS` 同步 Node 用例（6/6 通过）；
- 核心 Python 单测（49/49：`test_orig_faststart`、`test_http_keepalive`、`test_clip_continuity`、`test_homepage_perf`、`test_video_codec`）与全部 Node 前端单测（13/13，含 `test_live_follow.cjs` 新增 SSE 按需开关用例）全部通过。

### 7.3 F50 真机实片解码验证与 iPhone 18.7 WireGuard 实测抓包（`10.10.1.240`）
- **部署状态**：`/opt/tesla-sentry/sentry-viewer.py`（SHA-256 `6d4f091f87dd8f1e`，运行 `PID 12702`）。
- **真机实片无损解码自检**：对真实 `SentryClips` / `RecentClips` U 盘镜像 4 路原片执行索引解析（`~9 ms`）、`seg[25]` 分片构建（`6.3–6.5 ms`），4 路中后段跳点总分片仅 `2.79–4.10 MB`（较此前 `~110 MB` 降幅 `27–39×`）；`ffprobe` + `ffmpeg -v error` 校验 `seg0`、`seg25`、`seg25+26` 拼接与 `seg_last` 全部 **100% 帧数一致、首帧关键帧、DTS 严格单调递增、0 解码错误**。
- **真机 iPhone iOS 18.7 Safari（经 WireGuard）175 秒全程被动抓包验收**：
  - 连续覆盖 `RecentClips` / `SentryClips` / `DriveClips` 共 **25 次**原画打开、1↔4 路切换与中后段点跳（`18s–57s`），**523 次** `part.m4s` **100%** 走 `/api/orig-hls/`、**`0` 次**回退 `/media/`、**`0` 次**回跳循环；
  - 4 路任意中后段点跳首片到位耗时：`SentryClips` **`0.72–1.07 s`**、`RecentClips` **`1.03–1.66 s`**、单路 **`0.52 s`**（优化前 `6–10 s` 且反复来回跳动）；
  - F50 服务端稳态 CPU 仅 **`2%–4%`**，`VmRSS` 稳定 `85–90 MB`，峰值 `txQ` `808 KB`（较此前 `5.18 MB` 降 `-85%`），活跃 TCP 连接稳定 `≤ 6`（全程内核 `OutRsts = 6`）。

---

## 8. 消除偶发播放卡顿的 3 项服务端底层优化与前后对照验收

### 8.1 改动清单（[image_media.py](../../image_media.py)、[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_orig_faststart.py](../../tests/test_orig_faststart.py)）
- **U 盘镜像索引加速与已索引文件直返（[image_media.py](../../image_media.py)）**：
  - `_ExFatScanner` 新增基于原始目录簇字节 `blake2b(digest_size=16)` 的内容哈希缓存（`dir_cache`，上限 `512` 项），未变更目录跳过逐字节校验和、`dos_time` `mktime` 与 UTF-16 解码，在 `refresh()` 与 `scan_event_metas()` 复用，F50 实测热刷新由 `144 ms → 27 ms`（**5.3×**）；
  - `ImageIndex.get_file()` 对已存在于内存索引且同一镜像 inode/size 的文件在有效窗口内（非 `RecentClips` 60s、`RecentClips` 15s）直接返回，不再因车机每秒写盘触发的 `mtime` 变动反复阻塞全盘扫描（新文件未命中仍即时刷新）；
  - [sentry-viewer.py](../../sentry-viewer.py) 将 `IMAGE_INDEX` 默认 `ttl` 由 `1.0s` 放宽至 `5.0s`（可通过 `TSF_IMG_INDEX_TTL` 覆写，实时预览 `force=True` 与写操作 `invalidate()` 不受影响）。
- **时间轴缺录扫描避让全画质播放与转码（[sentry-viewer.py](../../sentry-viewer.py)）**：
  - `/api/timeline?gaps=1` 将 `USER_TRANS[0]` 与 `_part_running` 纳入忙态判断，4 路转码或原画高并发期间直接 `202` 礼让，并在 `connected()` 回调内实时检测新起的播放/转码负载即时中断让路。
- **缓存目录清理避让活跃播放（[sentry-viewer.py](../../sentry-viewer.py)）**：
  - `schedule_res_cleanup()` 冷却期由 `30s` 放宽至空闲 `120s` / 播放或转码活跃期 `300s`，避免播放中途扫描 2.7 万+ 缓存分片文件造成磁盘与 GIL 抖动。

### 8.2 本地回归测试与 F50 真机双向抓包对照（`10.10.1.240`）
- 本地 `py_compile` + 核心 Python 单测（49/49 + `ImageIndex` 2/2）+ 全量 Node 单测（13/13）全部通过；
- F50 真机 `151 秒` 手机 `480P`（415 片）+ `原画`（332 片）混合实测前后对照：
  - `/api/timeline?gaps=1`：P50 `2,303 ms → 153 ms`（**-93%**），峰值 `7,067 ms → 1,281 ms`（**-82%**）；
  - `/api/playback-source`：P50 `235 ms → 27 ms`，峰值 `1,124 ms → 27 ms`（**-97.6%**）；
  - `/api/playback-preview/index.m3u8`：P50 `114 ms → 62 ms`，峰值 `470 ms → 256 ms`（**-46%**）；
  - `/api/telemetry`：P50 `239 ms → 63 ms`（**-74%**）；`/api/live`：峰值 `1,023 ms → 658 ms`；
  - `480P part.m4s`：峰值 `2,066 ms → 1,553 ms`，`503` 错误 `2 → 0`；
  - `原画 /api/orig-hls/part.m4s`（332 片，单片 ~1.1 MB）：P50 **`28 ms`** / P95 **`132 ms`**，持续 `25–30 MB/s` 零重传、零回退；
  - 服务端 Python CPU 中位数 **`19.9%`**（彻底消除空载 `100%–119%` 1 秒周期尖峰）。
