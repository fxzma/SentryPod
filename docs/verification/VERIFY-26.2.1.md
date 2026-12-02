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

### 1.2 修复 GitHub CI `Python regression tests` 4 处问题（[sentry-viewer.py](../../sentry-viewer.py)、[vpu_codec.py](../../vpu_codec.py)、[tests/test_sentry_resume.py](../../tests/test_sentry_resume.py)）
- **`test_drive_retention.py::test_disabled_retention_keeps_existing_archive`**：`26.1.0` 引入的 `if DRIVE_MAX_GB > 0 and size > ...` 误把 `DRIVE_MAX_GB == 0`（关闭新行车归档）当成无上限；恢复为 `if DRIVE_MAX_GB <= 0 or size > int(round(float(DRIVE_MAX_GB) * (1 << 30))):` 后恢复关闭语义，且不影响既有 `test_storage_api.py` / `test_storage_allocation.py`。
- **`test_sentry_resume.py::test_streaming_part_returns_before_batch_finishes_and_yields_to_other_camera`**：`stream_still_needed()` 单槽软解让位判断补充 `head[0] > 0` 条件，确保已产出首片的软解后台流在同级 0 帧冷启兄弟镜头（`head[0] == 0`）进入队列时立即让位，同时继续保护 `head[0] > 0` 读前批次不被同级读前打断。
- **Linux 非 F50 主机 `ensure_vpu_ready()` / 软解回退误调子进程**：Ubuntu CI 内核（`6.x`）无 F50 内核（`5.4.254-gb50db5b6224c`）与 Android chroot `linker64`，原逻辑仍调用 `vpu-load.sh`，且 `build_variant_cmd` / `build_preview_parts_cmd` / `build_push_video_cmd` 在 `hw_available=False` 回退软解前仍调用 `probe_video_stream`（Ubuntu 装有 `/usr/bin/ffprobe` 时触发 `subprocess.run`），在 `CameraSwitchTest` mock `subprocess.Popen` 场景触发 `TypeError`。已在 `ensure_vpu_ready()` 前置校验内核版本与 `linker64`、并在上述 3 个构建器中先判 `hw_available` 再探测流信息，同时在 `test_video_codec.py` 补充回归用例。
- **Linux POSIX 活跃流轮询 `cached()` 误删写入中切片**：`preview_part()` 轮询活跃转码流期间，若写入方非原子创建 0 字节文件，POSIX `os.unlink()` 会直接删掉打开中的目标文件引发 `ValueError("preview encoding failed")`。已为 `cached(allow_unlink=...)` 补齐活跃流保护（活跃流轮询期 `allow_unlink=False`），并将 `test_sentry_resume.py` 模拟写片改为原子 `os.replace`。

## 2. 本地测试与 F50 真机验证

- **本地全量 CI 回归测试**：
  - 全部 15 个 GitHub CI Python 回归文件 **15/15 全部通过**（含 `test_sentry_resume.py` 14/14、`test_drive_retention.py` 15/15，以及额外 `test_video_codec.py` 18/18）；
  - 全部 13 个前端 `.cjs` 测试 **13/13 通过**；`scripts/usb-selfheal.sh` 纯 LF 换行。
- **F50 真机部署与验证（`10.10.1.240`）**：
  - 已部署 `/opt/tesla-sentry/usb-selfheal.sh`（`sh -n` 校验通过，实机运行 `rc=0` 零误触发）、`/opt/tesla-sentry/vpu_codec.py`（`probe_vpu_status(auto_load=True)` 返回 `hw_available=True, kernel=5.4.254-gb50db5b6224c`）与 `/opt/tesla-sentry/sentry-viewer.py`（`--ota-check` 返回 `ok 26.2.1`，重启后 `PID 5031` 正常运行）。
