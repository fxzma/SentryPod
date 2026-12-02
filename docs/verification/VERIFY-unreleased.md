# 版本验收记录：未发布

- **日期**：2026-12-02
- **变更主题**：优化原画四路全览起播速度与缓存命中、跨会话即时终止残留转码流（兼容硬解/软解）、错峰执行时间轴缺录扫描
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
