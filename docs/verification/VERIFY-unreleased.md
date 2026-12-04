# 工程改动与真机验收记录 — 未发布（基于 26.4.6）

> 本文档记录 `26.4.6` 之后的内部工程迭代与真机验收结果；对外发版时封版归档为 `VERIFY-<版本>.md`。

---

## 2026-12-04 · 修复 6 路车型行车记录缺 B 柱镜头 + 增强详细日志抗重启与镜头诊断能力

### 问题背景
- 车主在 6 路新车型（HW4）设备（`v26.4.6`）反馈：「最近 1 小时（`RecentClips`）」可以正常看到 6 路画面，但「行车记录（`DriveClips`）」只能看到 4 路画面。
- 根因定位：
  1. `sentry-viewer.py` 中 `DRIVE_CAMERAS = ("front", "back", "left_repeater", "right_repeater")` 硬编码了基础 4 路，`DriveArchive.review()` 从 `RecentClips`（归档目录或直读 `teslacam.img` 镜像）归档行驶片段到 `DriveClips` 时仅遍历这 4 路，直接丢弃了 `left_pillar` 与 `right_pillar`。
  2. `tesla-live-sync.py` 的 `RecentSchedule.observe()` 仅检查基础 4 路即宣布新片段就绪，6 路车型写盘略有先后时可能早于 B 柱落盘触发实时刷新。
  3. 同步复盘该台设备导出的诊断包（`sentrypod-diag-20261204-210010.tar.gz`）发现 3 处排障盲区：外部 cron 在 `21:00:00` 重启 `tesla-viewer` 清空了内存中的 DEBUG 录制状态与 trace；`/api/timeline` 与播放器开播未记录镜头摘要；系统快照未汇总各分类的镜头构成。

### 工程变更清单
- **`sentry-viewer.py`**：
  - 保留 `DRIVE_CAMERAS`（4 路必选基线，兼容 HW3 4 路车型），新增 `DRIVE_OPTIONAL_CAMERAS = ("left_pillar", "right_pillar")` 与 `DRIVE_ALL_CAMERAS`。
  - `DriveArchive.review()` 在基础 4 路就绪的前提下，自动采集同时间戳存在的非空 `left_pillar` / `right_pillar` 纳入 `signature`、容量核算与原子硬链/镜像拷贝；对已经归档但仅含 4 路的旧 `DriveClips/<name>` 目录，若源片段仍在 `RecentClips`（归档或镜像），自动原子补齐缺失的 B 柱文件，并输出 `drive:archive_clip` / `drive:backfill_cams` DEBUG 日志。
  - `/api/timeline` 响应前在 DEBUG 录制态下记录 `timeline:serve` 业务摘要（`cat`、`clips`、`cam_n`、`cams`、`src`、`gaps`），INFO 态零开销。
  - 服务启动 `install_excepthooks` 后调用 `diag_logger.restore_recording_if_active(_SELF)`，确保录制期间遇到重启自动恢复。
- **`tesla-live-sync.py`**：
  - 新增 `RECENT_OPTIONAL_CAMERAS`、`RECENT_ALL_CAMERAS` 与 `RECENT_EXTRA_WAIT_SECONDS = 4`。
  - `RecentSchedule` 自动感知车型是否出现 B 柱镜头（`seen_optional`）；一旦感知到 6 路车型，新片段先等最多 4 秒让 B 柱落齐后再做稳定性确认并通知就绪，超时仍安全降级避免死锁；日志准确输出 `%d路首次扫齐`（4 路 / 6 路）。
- **`diag_logger.py`**：
  - 活跃录制态下同步将 trace 行追加落盘至 tmpfs `/tmp/tsf-diag/session-trace.log`（带 `DEBUG_MAX_BYTES` 上限裁剪，零闪存磨损），并新增 `restore_recording_if_active()` 在重启后恢复 `_DEBUG_RING`、记录 `WARN [diag:session_resumed]` 并继续剩余超时计时（若已到期则立即封包）。
  - 新增隐私安全的 `_collect_media_summary()`，在 `02-system-snapshot.json` 与 `00-SUMMARY.md` 中输出各分类事件数、镜头数量分布、最新事件镜头槽位名及来源（不含文件名、时间戳或位置信息）。
- **`web/js/20-player-engines.js` & `static/app.js`**：
  - `openPlayer()` 选好摄像头集合后通过 `window.diagMark('player_open', ...)` 在 DEBUG 录制态下记录 `cat`、`clips`、`cam_n`、`cams`、`q`、`live`，并用 `scripts/build-web.py` 重新构建前端产物。
- **单测补齐**：
  - `tests/test_drive_retention.py`：新增 6 路归档（归档源 + 直读镜像源）、旧 4 路目录自动补齐 B 柱、以及 `tesla-live-sync.py` 6 路等待与超时降级单测。
  - `tests/test_diag_logger.py`：新增服务重启自动续录、`timeline:serve` 镜头日志与 `media_summary` / `00-SUMMARY.md` 概览单测。

### 本地与实机验收结果
- **本地全量回归**：`scripts/build-web.py --check --check-js` + 全部 29 套非浏览器 Python 单测 + 14 套 Node `.cjs` 单测 **43/43 全部通过**（含源码保密边界与 `.run < 1 MiB` 体积检查）。
- **F50 实机部署与验证（`10.10.1.240`）**：
  - 原子上传 `sentry-viewer.py`、`tesla-live-sync.py`、`diag_logger.py`、`static/app.js` 并校验 SHA-256；`--ota-check` 返回 `ok 26.4.6`；`tesla-live` 与 `tesla-viewer` 均重启恢复 `running`。
  - 实测 `HTTP /` 与 `/static/app.js`（含 `player_open`）返回 `200`；实采 `media_summary` 正确识别本机 `RecentClips=61(4路/image)`、`DriveClips=167(4路/archive)`、`SentryClips=3(4路/image)`、`SavedClips=2(4路/archive)`。
  - 实机验证重启续录：在 `/tmp/tsf-diag/` 写入活跃会话与重启前 trace 后执行真实 `/etc/init.d/tesla-viewer restart`，确认新进程自动恢复录制并完整保留重启前日志、依次落入 `WARN [diag:session_resumed]` 与 `INFO [boot:viewer_start]`；验毕已清理测试会话并恢复至空闲 `INFO` 态。
