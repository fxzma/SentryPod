# 26.0.22 局域网原画跨段预加载、桌面后台恢复与 iOS 预缓冲验收

2026-11-25，在 F50 局域网直连地址（`http://100.96.0.1:8080`，`br-lan`）完成部署与真机验证。版本接口 `/api/ver` 返回 `26.0.22`，设备查看器 `/opt/tesla-sentry/sentry-viewer.py` SHA-256 为 `3be80fde1b09a001516fd3c9faa8a6f9981bf437762b650838536ef02317d951`，与本地交付源码一致。

## 问题复现与根因

### 1. 局域网直连 `100.96.0.1` 播放原画仍会缓冲卡停

先在 F50 `br-lan`（5 GHz Wi-Fi，`100.96.0.1`）实测 `/media` 读取吞吐：单路 `28.5 MB/s`（`228 Mbps`）、四路并发 `30.72 MB/s`（`245.7 Mbps`），排除了局域网带宽与存储卡读取瓶颈。原画卡停与缓冲观感由四项独立原因共同造成：

1. **直连地址未识别为局域网**：`localAddress` 未覆盖 RFC 6598 CGNAT 网段（`100.64.0.0/10`，含 F50 `br-lan` 地址 `100.96.0.1`），新会话默认画质落到 `480p` 而非 `orig`。
2. **四路原画缺少跨段预加载**：`prepareNext()` 原先在全览（`camSel === 'all'`）下跳过原画预热。特斯拉录像每 60 秒切一个 MP4 且 `moov` 位于文件末尾，跨过每分钟边界时四路视频同时发起多轮 Range 往返解析元数据与首 GOP，触发 `1.5s–2.5s` 的“缓冲中…”。
3. **长暂停或满窗被服务端 5 秒超时误杀**：`/media` 原发送循环使用阻塞 `settimeout(5)` 与 `60s` 总时限，浏览器原画缓冲满窗或暂停超过 5 秒不再拉取 TCP 窗口时会被后端主动断连，恢复播放时出现 `net::ERR_CONTENT_LENGTH_MISMATCH` 并重新建连。
4. **浏览器原生 `<video>` 单文件预读上限**：在原画（直通 MP4）模式下，Chromium/Edge 的 `MultibufferDataSource` 出于内存策略会将 1× 播放的单文件前向缓冲限制在约 `14s–19s`，因此进度条灰条在单分钟内不会像自定义 MSE 那样无上限拉满，属于浏览器原生直播机制。

### 2. 桌面浏览器标签切到后台再切回后缓冲停滞

通过原始 CDP 驱动真实 Windows Edge 进行 `hidden -> visible` 标签页切换抓包复现：

- 标签进入后台后，Edge 会降低静音视频 `readyState` 至 `2` 并节流定时器；`syncOverview()` 在后台仍持续运行，且其暂停门槛（`readyState < 3`）与恢复门槛（`readyState >= 2 && hasPreviewLead`）不对称，导致 `holdOverview()` 与 `tryPlay()` 每 100 ms 乒乓震荡，连续中止 `part.mp4` 请求 20 余次。
- 同时 `cachePreviewFiles()` 的后台预热索引未随播放头前移，仍在反复编码播放头之前已过期片段，抢占设备编码器。

### 3. iOS Edge 手机浏览器预缓冲不生效

iOS 平台所有浏览器均使用 WebKit 内核，不暴露标准 `window.MediaSource`，而是从 iOS 17.1 起提供 `window.ManagedMediaSource`（且要求 `<video>` 设置 `disableRemotePlayback = true`）。此前 `supportsPreviewMse()` 未识别 `ManagedMediaSource`，导致 iOS Edge 全部回退到按需拉取的原生 HLS（`index.m3u8`），无法使用前端 20 秒主动预缓冲与分片流式加载。

## 改动范围

- **局域网原画优化**：
  - `localAddress` 增加 RFC 6598 `100.64.0.0/10` 识别，`http://100.96.0.1:8080` 默认即为 `orig`。
  - `prepareNext()`、`dropPrefetch()` 与 `showClip()` 支持四路原画/整段模式的跨段预加载：在距离当前片段末尾 `15s`（或 `baseRate * 6`）时并行预热下一分钟 4 路 `<video>`，跨段直接复用已解码缓冲。
  - `/media` 响应头增加 `Cache-Control: private, max-age=600`（动态/实时文件保持 `no-store`），发送循环改为基于 `select([conn], [conn], [], 1.0)` 的非阻塞写回：客户端关闭（FIN/RST）可在 `< 1 ms` 内感知退出，同时允许最高 `25s`（高并发 `>= 12` 路时 `10s`）无写进度及 `300s` 总时限，不再误杀正常暂停/满窗连接。
- **桌面后台切回恢复**：
  - `syncOverview()` 在 `document.hidden` 时跳过同步屏障避免后台误触发；对 MSE 视频统一暂停与恢复判定（`readyState < 2 || (readyState < 3 && !hasPreviewLead(v))`），彻底消除 `holdOverview() <-> tryPlay()` 乒乓打断循环。
  - `cachePreviewFiles()` 对当前片段自动跳过落后于播放头的分片索引，不再浪费编码器。
  - 新增 `visibilitychange` 回前台唤醒：`previewStream()` 立即清零重试退避、取消过期窗口请求并继续拉片；全局监听触发同步刷新并在单路被浏览器后台暂停时自动续播。
- **iOS 17.1+ `ManagedMediaSource` 支持**：
  - `supportsPreviewMse()` 与 `previewStream()` 支持回退至 `window.ManagedMediaSource`，挂载前设置 `video.disableRemotePlayback = true`，监听 `startstreaming`/`endstreaming` 配合系统省电信号节流（保留 `>= 3.5 * baseRate` 安全余量），对 iOS/受管模式主动清理播放头 `25s` 之前的旧缓冲并在 `QuotaExceededError` 时裁剪重试。

## F50 真实页面验收结果

在 `http://100.96.0.1:8080` 对最终部署版本（SHA-256 `3be80fde1b09…`）执行全套实测：

| 验收项 | 实测结果 |
| --- | --- |
| 直连地址识别与版本 | `host=100.96.0.1`、`localAddress=true`、`defaultQuality=orig`、`curQ=orig`、`/api/ver=26.0.22` |
| 四路原画跨段预加载（行车记录） | 距段尾 15 秒触发四路下一段预热（`prefetch_seen_videos=4`），跨过 1 分钟边界 **0 卡停**（`boundary_stalls=0`），跨段瞬间四路最低领先缓冲即达 **`13.5s`**，无“缓冲中…”遮罩 |
| 四路原画暂停 12 秒续播与缓存头 | 暂停 12 秒后恢复播放 **0 卡停**、`pause_12s_media_fails=[]`（无 `ERR_CONTENT_LENGTH_MISMATCH`），响应头确认包含 `Cache-Control: private, max-age=600` |
| 桌面真实 Edge 后台切前台（全冷 `480p` 四路） | 清空 `/tmp/tsf-res/sentry-3-*` 后起播，切换至另一标签页 18 秒确认真实 `visibilityState=hidden`；切回前台瞬间 `ov=None`、四路缓冲 `[[0, 33]]`（领先 `20.6s`），且立刻继续增长至 `[[0, 35]] -> [[0, 37]] -> [[0, 39]]`（领先 `20.3s`），无停滞与空洞 |
| iOS 17.1+ `ManagedMediaSource` 严格门禁模拟（`390×844` `480p` 四路） | 移除 `window.MediaSource` 并要求 `disableRemotePlayback=true` 方允许 `sourceopen`：`created=4`、`opened=4`、`blockedNoDisable=0`、`startStreamingFired=4`、`part.mp4` 请求 `172` 次、`index.m3u8` 请求 `0` 次、四路共同领先缓冲达 **`20s`**，无 `pageerror` |
| 五大入口回归（`100.96.0.1` 默认 `orig`） | 哨兵录像、手动保存、行车记录、最近 1 小时、实时预览全部正常起播（`readyState=4`），无 `pageerror` |

## 回归与核对

- **本机回归**：`py_compile`、全部 5 项 Node 测试（含 `test_overview_recovery.cjs` 新增的后台标签同步、四路原画跨段预热及 `ManagedMediaSource` 3 组单测）、14 项 Python `test_sentry_resume.py` 及本地 Chrome `test_sentry_parts_browser.py`（`SentryClips 360p`）全部通过。
- **设备状态核对**：部署前后 `tesla-viewer`、`tesla-live` 服务正常运行，验证结束后设备温度 `63.6°C–64.6°C`，可用内存 `986 MB`；登录配置、用户设置、存储设置、系统配置、U 盘镜像及 USB 绑定均一致未变（验收期间设备正在正常同步当日新增行车记录并触发例行容量循环，归档文件计数从 `1020` 变为 `944`）。
- **验证边界**：iOS `ManagedMediaSource` 使用桌面 Chrome 严格 WebKit 门禁仿真完成链路与内存裁剪验证，实体 iPhone 上的 iOS Edge 实机观感仍需在用户真机上最终确认。本地原始采样数据与截图位于 `D:\AI\F50\output\bg-ios-orig-buffering-20261125`（不纳入 Git）。
