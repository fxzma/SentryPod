# 26.0.25 混合零拷贝直读（B 形态）验收记录

2026-11-26，已部署到 F50，`/api/ver` 返回 `26.0.25`。

## 变更内容

实现 B 形态「零拷贝直读镜像 + 后台异步事件归档」架构，在车机完全无感知、全程 `O_RDONLY` + `pread` 只读且不挂载镜像的前提下，免除最近 1 小时录像（`RecentClips`）向 TF 卡归档区的重复拷贝（约 110–150 MB/分钟）：

- 新增 `image_media.py`：基于 `exfat_volume` 构建只读零拷贝索引与流式读取器（`ImageEntry`、`ImageStream`、`ImageIndex`），兼容裸 exFAT、MBR、GPT 布局，自动合并簇链区间，单次扫描同步校验 MP4 `mdat`/`moov` 完整性并解析 `mvhd` 时长；支持卷身份/inode 变更检测与 U 盘管理/容量调整互斥自动让出。
- 查看器 `sentry-viewer.py` 全链路支持归档文件与镜像直读条目透明融合：
  - `/api/events`、`/api/timeline`、`/api/live/status`、`/media`（200/206 Range）、`/thumb`、`/api/playback-source`、`/api/playback-preview/*`、`/api/telemetry`、`/dl`、`/api/export/*`（ZIP 打包与水印合成导出）均直接支持镜像内片段；已有归档副本时优先走归档副本，`.pruned` 墓碑继续隐藏已删除的哨兵/手动保存事件，锁定镜像内未归档的哨兵/手动保存事件时先原子落盘到归档区。
  - FFmpeg/FFprobe 输入按簇连续性自动分流：连续分配文件（实测占 99.5%+）零拷贝直连 `subfile,,start,<off>,end,<end>,,:<img_path>`；非连续碎片文件（`runs > 1`）走仅限 `127.0.0.1`/`::1` 且强制校验每次启动随机令牌的回环代理 `/internal/img`（不占 `MEDIA_SEM`，避免与浏览器流并发死锁）。
  - `DriveArchive.review()` 直接扫描镜像内 `RecentClips` 并零拷贝解析 SEI 挡位，仅将确认的行车片段原子复制到 `DriveClips`，停车片段不再写入归档盘；`roll_recent()` 以镜像与归档最新片段为锚点，平滑淘汰旧版遗留的归档 `RecentClips` 副本。
- 在线同步 `tesla-live-sync.py` 默认切入 B 形态（`TSF_ARCHIVE_RECENT=0`）：
  - 不再向归档区复制 `RecentClips`，四路 `moov` 写齐并稳定 1 秒即触发 `LIVE_READY_SOCKET` 通知查看器失效缓存并推送实时预览 SSE（可通过 `TSF_ARCHIVE_RECENT=1` 回退旧行为）。
  - 保留 `SentryClips` / `SavedClips` 的后台异步归档拷贝（遵守 `.pruned` 与 `FREE_MIN_MB`）；即使归档盘空间不足，直读实时通知仍不受影响。
- `scripts/install-f50.py` 与查看器 `OTA_SIDECARS` 已纳入 `image_media.py`。

## 真机与浏览器验收结果

### 1. 部署与基线保护（F50 `10.10.1.240`）

| 检查项 | 结果 |
| --- | --- |
| 远端自检 | `py_compile` 与 `sentry-viewer.py --ota-check` 返回 `ok 26.0.25` |
| 服务与版本 | `/api/ver == 26.0.25`，`tesla-viewer`、`tesla-live` 均正常运行 |
| 配置文件与凭据 | `/etc/tesla-sentry.conf`、`settings.json`、`storage.json` 哈希及 `auth.conf` 元数据前后一致 |
| USB Gadget | `UDC=25100000.dwc3`、`lun.0/file=/mnt/mmc/tesla-sentry/teslacam.img` 保持不变，`dmesg` 无 USB/exFAT/内核错误 |
| 部署后写入与就绪延迟 | 连续 6 个新录制分钟（`10-33-21` 至 `10-38-23`）全部经 `实时片段就绪(直读镜像)` 在 1 秒窗口内就绪（如 `10:35:24 -> 10:35:25`、`10:38:25 -> 10:38:26`），`/mnt/mmc/archive/RecentClips` 目录数维持 `53` 未新增拷贝，`/mnt/mmc` 可用空间维持 `24856 MB` |

### 2. 纯直读镜像 API、高偏移与碎片文件实测

目标纯直读片段：`RecentClips/2026-11-26_10-33-21/2026-11-26_10-33-21-front.mp4`（仅存在于 `teslacam.img`，未复制到归档区，文件偏移 `5.69 GiB` / `6,109,921,280` 字节，大小 `26,041,664` 字节）。

| 检查项 | 结果 |
| --- | --- |
| `/api/events` & `/api/live/status` | 立即返回镜像内 61 条 `RecentClips` 与最新纯直读分钟 `2026-11-26_10-33-21`（四路齐全） |
| `/api/timeline?cat=RecentClips&gaps=0` | 返回 `duration=59.4361`、`revision="img:e11eedb08f52:46585:26041664:1795631660"` |
| `/media` `HEAD` + 头尾 `Range` 206 | 头部 64 KB（`150.3 ms`）与尾部 16 KB 与 `ImageStream` SHA-256 完全一致 |
| `/api/playback-preview/part.mp4` | `480p part 0` 耗时 `588.9 ms`（`59,383 B`），`360p part 5` 耗时 `470.8 ms`（`39,198 B`），均为有效 fMP4 |
| `/thumb`、`/dl`、`/api/export` | 缩略图有效 JPEG（`287.3 ms`）、`/dl` 206 SHA-256 一致、单路 ZIP 导出 `26,041,860 B` 校验通过 |
| `/internal/img` 安全隔离 | 外部 IP 请求稳定返回 `403` |
| 真实碎片文件（`runs=2`） | `2026-11-26_09-41-01-left_repeater.mp4`（2 段非连续簇，`26,182,307 B`）跨区间读取与归档副本 SHA-256 一致，设备端 FFmpeg 经回环 Range 转码 `rc=0`（`528.4 ms`，`371,849 B`） |

### 3. 真实 Chrome 浏览器五大入口与回放回归

使用真实 Google Chrome（`http://10.10.1.240:8080`）全程零 `pageerror`，并逐张核验播放截图：

| 入口 / 场景 | 测试片段 | 3.5s 实测推进 / 状态 |
| --- | --- | --- |
| `RecentClips` 四路 `原画`（纯直读镜像） | `2026-11-26_10-37-22` | 四路均推进 `3.51s`，画面清晰同步，WireGuard 速率 `5.19 MB/s`，CPU `14.0%`，温度 `47.9°C` |
| `RecentClips` 四路 `480p`（纯直读镜像 `subfile:`） | `2026-11-26_10-37-22` | 四路同步推进 `1.75s`，画面正常无卡错，温度 `65.4°C` |
| `RecentClips` 四路 `360p`（纯直读镜像 `subfile:`） | `2026-11-26_10-37-22` | 四路同步推进 `2.02s`，画面正常 |
| `实时预览`（纯直读镜像） | `2026-11-26_10-38-23` | 自动打开最新纯直读分钟，推进 `3.51s`，画面正常 |
| `哨兵录像` / `手动保存` / `行车记录` | `2026-11-25_12-51-21` / `07-21-36` / `2026-11-26_07-05-40` | 均推进 `3.50s–3.51s`，行车记录 SEI 遥测状态栏正常显示 |

测试结束后设备迅速回落至 `48.2°C`，可用内存 `1026 / 1473 MB`。

## 本机自动化回归

- `py_compile` 通过：`image_media.py`、`sentry-viewer.py`、`tesla-live-sync.py`、`scripts/install-f50.py`、`tests/test_image_media.py`。
- 5 项 Node 前端/时间轴/缓冲回归全部通过。
- 6 项 Python 单元测试套件共 78 个用例全部通过（含新增 `tests/test_image_media.py` 7 项：裸卷/MBR、连续/碎片文件跨簇读取、未完成文件过滤、卷重格式化/占用失效、HTTP 200/206、`/internal/img` 令牌与非回环 403 校验、直读 `/dl`/`ZIP`/`telemetry`、`DriveArchive` 直读镜像筛选行车片段与旧归档回收、锁定/删除镜像内哨兵事件、Mode B 跳过 `RecentClips` 拷贝并触发实时就绪通知、OTA sidecar 补装）。

## 备份与原始记录

- F50 部署备份：`/opt/mu300/hybrid-direct-read-20261126/backup`
- 本机部署与验收原始记录及截图：`D:\AI\F50\output\hybrid-direct-read-20261126`
