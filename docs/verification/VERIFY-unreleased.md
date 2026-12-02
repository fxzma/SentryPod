# 版本验收记录：未发布

- **日期**：2026-12-02
- **变更主题**：升级单进程零拷贝硬件转码引擎（`vpu_transcode`）替代五进程管道；优化原画四路全览起播速度与缓存命中、跨会话即时终止残留转码流（兼容硬解/软解）、错峰执行时间轴缺录扫描
- **交付模式**：日常内部迭代（F50 真机接口自检 + 真实页面冒烟均已通过，仅本地 `git commit` 保存断点，暂不占用正式版本号、不推送 GitHub、不打 `.run` 包）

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
