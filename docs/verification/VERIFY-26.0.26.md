# 26.0.26 归档策略设置、来源可见化与实时预览精简验收记录

2026-11-26，已部署到 F50，`/api/ver` 返回 `26.0.26`。

## 变更内容

在 `26.0.25` B 形态零拷贝直读基础上，补齐系统设置界面归档策略配置、实时预览底栏清理及播放来源可视化与可测响应头：

- **存储分配与录像归档策略（`storage_allocation.py`、`tesla-live-sync.py`、`sentry-viewer.py`）**：
  - `storage.json` 扩展 `archive_sentry`（默认 `true`）、`archive_saved`（默认 `true`）、`archive_recent`（默认 `false`，零拷贝直读）三项策略布尔字段，与原有 4 项容量配额字段保持向后兼容，保存时原子写入并纳入修订号校验。
  - **行车记录（`DriveClips`）强制归档**：在「设置 → 存储分配 → 录像归档策略」中以「始终归档」标签与只读禁用勾选态展示，禁止关闭，继续按「行车记录上限」循环录制覆盖；后端 `validate_policy()` 显式拒绝 `archive_drive=false`（返回 `400 行车记录必须保存到归档区，不支持关闭`）。
  - **免重启热生效**：`tesla-live-sync.py` 每轮轮询自动重读 `storage.json` 归档策略并输出策略变更日志，无需重启服务即可在「归档拷贝」与「仅直读镜像」之间切换；关闭某类归档仅停止新增拷贝，不删除已有归档文件。
  - `OTA_SIDECARS` 同步纳入 `storage_allocation.py`。
- **实时预览底栏精简（`sentry-viewer.py`）**：
  - 移除 `#livep` 残留的定时刷新下拉框（`3 秒 / 15 秒 / 30 秒 / 1 分钟 / 仅手动`）与「检查更新」按钮，改为 SSE（`/api/live/ready` 1 秒推送）+ 10 秒静默兜底轮询。
  - 正常跟随最新片段播放时自动隐藏 `#livep` 栏；播至最新片段末尾时提示「等待新录像」；仅当用户主动回看历史片段时显示「回看中」与「回到最新」按钮，点击返回最新后自动收起。
- **视频读取来源可视化与可验证响应头（`sentry-viewer.py`）**：
  - `/api/events`、`/api/timeline`、`/api/live/status` 中每个视频对象增加 `"source": "image" | "archive"`。
  - `/media`（`HEAD` 与 `GET` 200/206）、`/api/playback-preview/*`（`index.m3u8`、`part.mp4`、`part.ts` 与 `204` 预检）、`/thumb/*`、`/dl` 响应头统一附带 `X-TSF-Source: image` 或 `X-TSF-Source: archive`，便于在浏览器 DevTools Network 面板或命令行直接核验。
  - 播放器顶部新增来源徽标（`● U盘直读` / `● 盒子归档` / `● 混合来源`，悬停显示说明）；「片段详情」中新增「读取来源」整段说明及每路摄像头文件旁的来源标注。

## 真机与浏览器验收结果

### 1. 部署与基线保护（F50 `10.10.1.240`）

| 检查项 | 结果 |
| --- | --- |
| 远端自检 | `py_compile` 与 `sentry-viewer.py --ota-check` 返回 `ok 26.0.26` |
| 文件一致性 | `storage_allocation.py`、`image_media.py`、`sentry-viewer.py`、`tesla-live-sync.py` 远端 SHA-256 与本机完全一致 |
| 服务与版本 | `/api/ver == 26.0.26`，`tesla-viewer`、`tesla-live` 均正常运行；启动日志确认默认策略 `最近1小时=直读镜像，哨兵=归档，手动保存=归档` |
| 配置与 USB 保护 | `/etc/tesla-sentry.conf`、`settings.json`、`storage.json` 哈希及 `auth.conf` 元数据前后一致；`UDC=25100000.dwc3`、`lun.0/file=/mnt/mmc/tesla-sentry/teslacam.img` 保持不变 |
| 归档空间回收效果 | 旧版 `RecentClips` 归档副本已自动回收至 `0` 个目录，`/mnt/mmc` 可用空间由升级 `26.0.25` 前的 `24,856 MB` 恢复至 `30,656 MB` |

### 2. API、`X-TSF-Source` 响应头与行车记录防关闭实测

| 检查项 | 结果 |
| --- | --- |
| `GET /api/storage` 默认策略 | 返回 `{"archive_sentry": true, "archive_saved": true, "archive_recent": false}` |
| `POST /api/storage` 禁用行车记录 | 传入 `archive_drive: false` 返回 HTTP `400`：`行车记录必须保存到归档区，不支持关闭` |
| JSON `source` 字段 | `/api/events` 与 `/api/live/status` 最新 `RecentClips`（`2026-11-26_12-19-00`）全部标注 `"source": "image"`；`SentryClips`（`2026-11-25_12-52-28`）标注 `"source": "archive"` |
| 纯直读片段响应头（`RecentClips/2026-11-26_12-19-00`） | `/media` HEAD、`/media` 206、`/api/playback-preview/index.m3u8`、`/api/playback-preview/part.mp4`、`/thumb`、`/dl` 206 共 6 项均返回 `X-TSF-Source: image` |
| 归档片段响应头（`SentryClips/2026-11-25_12-52-28`） | `/media` HEAD、`/media` 206、`/api/playback-preview/index.m3u8`、`/thumb`、`/dl` 206 共 5 项均返回 `X-TSF-Source: archive` |

### 3. 真实 Chrome 浏览器界面、热更新与五大入口回放回归

使用真实 Google Chrome 访问 `http://10.10.1.240:8080`，全程 `0 pageerror`，并逐张核对实机截图：

| 验收场景 | 实测结果 |
| --- | --- |
| 设置 → 存储分配 → 录像归档策略 | 「行车记录」显示「始终归档」且禁用勾选；「哨兵录像」「手动保存」默认勾选；「最近 1 小时」默认未勾选；卡片与 114.6 GiB 实际用量对齐清晰 |
| 归档策略免重启热更新闭环 | 界面取消勾选「哨兵录像」并保存后，`tesla-live`（PID `32163` 未变更）数秒内记录 `归档策略已更新: 哨兵=直读镜像 手动保存=归档 最近1小时=直读镜像`；随后重新勾选保存并确认日志恢复 `哨兵=归档`，保存前后「行车记录」均保持锁定勾选 |
| `RecentClips` 四路播放与来源标识 | 顶部显示 `● U盘直读` 徽标，详情显示「U 盘镜像直读（零拷贝，未占用归档区）」及 4 路文件 `· U盘直读`；四路 `原画` 3s 同步推进 `2.87s`，四路 `480p` 同步推进 `1.56s` |
| `SentryClips` 播放与来源标识 | 顶部显示 `● 盒子归档` 徽标，详情显示「盒子归档」，播放 3s 推进 `3.01s` |
| 实时预览底栏精简与按需「回到最新」 | DOM 中 `#lv-iv` 下拉框与 `#livep` 内「检查更新」按钮均已移除（数量 `0`）；跟随最新 `12:19:00`（`61` 段，`● U盘直读`）播放时 `#livep` 自动隐藏；点击历史第 `1 / 61` 段（`11:18:37`）立即出现「回看中」与「回到最新」按钮；点击「回到最新」恢复最新片段播放并再次自动隐藏 `#livep` |
| `SavedClips` / `DriveClips` 回归 | 均显示 `● 盒子归档`，3s 播放推进 `3.01s` |

测试结束后设备温度 `53.2°C`，可用内存 `1031 / 1473 MB`，`/mnt/mmc` 可用空间 `30,656 MB`，双服务运行正常，`dmesg` 无 USB/exFAT/内核错误。

## 本机自动化回归

- `py_compile` 通过 11 个源码与测试脚本。
- 5 项 Node 前端/时间轴/缓冲测试全部通过。
- 7 项 Python 单元测试套件共 90 个用例全部通过（含新增归档策略校验/持久化/禁关行车记录、同步服务按策略动态切换、JSON `source` 与 `X-TSF-Source` 响应头测试）。
- `tests/storage_browser.py` 真实 Chrome 测试（1440 / 1024 / 768 / 320px 四个视口、行车记录只读锁、策略勾选保存、英文 i18n、帮助浮层、冲突与非法输入校验）全部通过，并核验 `1440px` 与 `320px` 截图无横向溢出或遮挡。

## 备份与原始记录

- F50 部署备份：`/opt/mu300/archive-policy-20261126/backup`
- 本机部署与验收原始记录及截图：`D:\AI\F50\output\archive-policy-20261126`
