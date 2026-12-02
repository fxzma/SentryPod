# 版本验收记录：26.2.1

- **日期**：2026-12-02
- **变更主题**：外置 TF 卡晚就绪自动补挂与导盘自愈、修复 GitHub CI 两处回归失败（`test_drive_retention.py` 与 `test_sentry_resume.py`）
- **交付模式**：正式对外发布 `26.2.1`（F50 真机与 CI 回归全部通过，推送至 `fxzma/SentryPod` 并构建归档 `sentrypod-26.2.1.run`）

## 1. 改动清单

### 1.1 外置 TF 卡自动补挂与虚拟 U 盘自愈（[scripts/usb-selfheal.sh](../../scripts/usb-selfheal.sh)、[sentry-viewer.py](../../sentry-viewer.py)、[tests/install_shell_linux.py](../../tests/install_shell_linux.py)）
- **背景**：复盘 2026-12-01 早晨行程断点（`07:53:35 → 08:00:00` 缺录 6 分钟）发现，若异常重启后外置 TF 卡晚于 `tsf-mount` 60 秒等待窗口才就绪，`usb-selfheal.sh` 因 `[ -f "$IMG" ] || exit 0` 会每 2 分钟静默退出而不补挂 TF 卡。
- **改动**：
  - `scripts/usb-selfheal.sh` 新增 `remount_card_if_needed()`：在非 `internal` 模式、配置了 `TSF_CARD_UUID` 与 `TSF_CARD_MNT` 且目标挂载点未挂载时，严格按 `TSF_CARD_UUID` 与 `ext4` 类型匹配块设备补挂 TF 卡、关闭锁 fd（`8>&- 9>&-`）后拉起 `tesla-live`，随后继续走原有 LUN/UDC 自愈导出虚拟 U 盘；目标挂载点已被其他磁盘占用或 UUID 不匹配时坚决跳过；
  - `sentry-viewer.py` `storage_card_format()` 在执行 `format_card_ext4()` 与 `mkexfat` 期间持有 `_acquire_usb_flock()`（在 `_start_storage_services()` 前及 `finally` 中释放），与 `usb-selfheal.sh` 的内核 `flock` 互斥，杜绝格式化过程中被定时自愈抢挂；
  - `tests/install_shell_linux.py` 新增 `test_usb_selfheal_remounts_late_matching_card_and_blocks_wrong_card` 覆盖 BusyBox chroot 补挂与错卡拦截。

### 1.2 修复 GitHub CI `Python regression tests` 2 处失败（[sentry-viewer.py](../../sentry-viewer.py)）
- **`test_drive_retention.py::test_disabled_retention_keeps_existing_archive`**：`26.1.0` 引入的 `if DRIVE_MAX_GB > 0 and size > ...` 误把 `DRIVE_MAX_GB == 0`（关闭新行车归档）当成无上限；恢复为 `if DRIVE_MAX_GB <= 0 or size > int(round(float(DRIVE_MAX_GB) * (1 << 30))):` 后恢复关闭语义，且不影响既有 `test_storage_api.py` / `test_storage_allocation.py`。
- **`test_sentry_resume.py::test_streaming_part_returns_before_batch_finishes_and_yields_to_other_camera`**：`stream_still_needed()` 单槽软解让位判断补充 `head[0] > 0` 条件，确保已产出首片的软解后台流在同级 0 帧冷启兄弟镜头（`head[0] == 0`）进入队列时立即让位，同时继续保护 `head[0] > 0` 读前批次不被同级读前打断。

## 2. 本地测试与 F50 真机验证

- **本地全量 CI 回归测试**：
  - 全部 15 个 GitHub CI Python 回归文件 **15/15 全部通过**（含修复后的 `test_sentry_resume.py` 14/14、`test_drive_retention.py` 15/15，以及 `test_video_codec.py` 17/17、`test_storage_api.py` 14/14、`test_storage_allocation.py` 10/10、`test_setup_wizard.py` 13/13、`test_ota_history.py` 8/8）；
  - 全部 13 个前端 `.cjs` 测试 **13/13 通过**；`scripts/usb-selfheal.sh` 纯 LF 换行。
- **F50 真机部署与验证（`10.10.1.240`）**：
  - 已部署 `/opt/tesla-sentry/usb-selfheal.sh`（`sh -n` 语法校验通过，实机运行 `rc=0` 且已挂卡已导盘状态下零误触发，`tesla-gadget.log` 行数 `4→4`）与 `/opt/tesla-sentry/sentry-viewer.py`（`--ota-check` 返回 `ok 26.2.0`，重启后 `PID 29534` 正常运行）。
