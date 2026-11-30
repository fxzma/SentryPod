# v26.0.53 实机部署与回归验收记录

- **版本**：`26.0.53`
- **日期**：2026-11-30
- **验证设备**：ARM64 OpenWrt F50（`10.10.1.240`，不改动其现有业务配置、归档录像与车机 U 盘镜像）

---

## 1. 变更摘要

1. **全设备统一 SentryPod 标准存储与挂载路径**：
   - 外置物理 ext4 TF 卡统一挂载至 **`/mnt/mmc`**（由 `/etc/rc.d/S08tsf-mount` 按 `TSF_CARD_UUID` 开机挂载），数据目录统一位于 **`/mnt/mmc/tesla-sentry/`**（`teslacam.img`、`archive/`、`cache/`、`logs/`）。
   - [scripts/install-f50.py](../../scripts/install-f50.py)、[scripts/prepare-card.py](../../scripts/prepare-card.py) 与 [bootstrap-f50.sh](../../bootstrap-f50.sh) 全面拒绝将 `/dev/loop*` 等循环镜像或虚拟块设备作为数据盘。
   - `detect_existing_install()` 检测所有非标准路径（`TSF_CARD_MNT`、`TSF_IMG`、`TSF_ARCHIVE`、`TSF_CACHE`、`TSF_LOG_DIR`）与循环镜像挂载，并在首次安装/向导界面明确提示不兼容原因。
   - `overwrite_install()` 自动将原挂载于 `/mnt/mu300-disk` 等非标准路径的物理 ext4 分区统一挂载至 `/mnt/mmc`，通过同分区零拷贝 `os.rename()` 将旧镜像与归档目录无损归位至 `/mnt/mmc/tesla-sentry/{teslacam.img,archive}`，重写严格标准化的 `/etc/tesla-sentry.conf`（含真实 `TSF_CARD_UUID`），清除 `@reboot` 旧定时任务，并在 `--start` 后执行完整 `tsf-mount start` + `lun.0/file` 绑定校验与 `tesla-live`/`tesla-viewer` 启动校验。
   - 修复覆盖/清除前不再误调 `tsf-mount stop` 卸载数据盘、完整清理 `configs/*/massstorage` 软链接，以及 [openwrt/init.d/tsf-mount](../../openwrt/init.d/tsf-mount) 与 `prepare-card.py` 的 `mount -t ext4` 选项回落；同时恢复 [sentry-viewer.py](../../sentry-viewer.py) 中 `DRIVE_MAX_GB == 0` 暂停新增行车归档并保护既有归档的行为。

---

## 2. 本地自动化测试

- **语法校验**：
  - `python -B -m py_compile sentry-viewer.py scripts/install-f50.py scripts/prepare-card.py scripts/setup-wizard.py` — **PASS**
  - `sh -n` 校验 `bootstrap-f50.sh`、`openwrt/init.d/tsf-mount` 及 `scripts/*.sh` — **PASS**
- **Python 单元测试（15 组共 196 项）**：
  - `test_install_f50.py`（25 项，新增 `/mnt/mu300-disk` 零拷贝归位至 `/mnt/mmc/tesla-sentry/`、`/dev/loop0` 拒绝校验及 `clean_existing` 精准清理保护 `/opt/mu300` 用例） — **PASS**
  - `test_setup_wizard.py`（11 项，新增非标准挂载点 `other_mountpoints` 识别与 `/dev/loop0` 拒绝用例） — **PASS**
  - `test_drive_retention.py`（15 项，含 `test_disabled_retention_keeps_existing_archive`） — **PASS**
  - 其余 12 组 CI 回归测试（`test_exfat_partitions`、`test_partition_mounts`、`test_ffmpeg_system`、`test_deploy_layer1`、`test_pushplus_notify`、`test_export_regressions`、`test_sentry_resume`、`test_drive_trips`、`test_clip_continuity`、`test_storage_allocation`、`test_storage_resize`、`test_storage_api`） — **全部 PASS**
- **Node 前端回归测试（13 组 `tests/*.cjs`）** — **全部 PASS**

---

## 3. F50 实机部署与 ARM64 OpenWrt 验证（`10.10.1.240`）

- **主程序部署**：
  - 原子更新 `/opt/tesla-sentry/sentry-viewer.py` 并重启 `tesla-viewer`，未触碰设备原有配置与录像。
  - `GET http://127.0.0.1:8080/api/ver` → `{"v": "26.0.53"}`
  - `/etc/init.d/tesla-viewer running` → `running`；`/etc/init.d/tesla-live running` → `running`
  - USB Gadget 状态：`UDC=configured`，`configs/c.1/massstorage -> mass_storage.0`，`lun.0/file = /mnt/mmc/tesla-sentry/teslacam.img`
- **ARM64 BusyBox 与安装器只读验证**（在 `/tmp/tsf-verify-26053` 临时目录执行后清理）：
  - `sh -n bootstrap-f50.sh`、`sh -n openwrt/init.d/tsf-mount`、`sh -n scripts/tsf-storage.sh` — 实机 BusyBox `ash` 全部 **PASS**
  - `install-f50.py --inspect-existing --data-mount /mnt/mmc` — 准确检出目标设备历史非标准配置项（`TSF_CARD_UUID` 缺失、`TSF_CARD_MNT` 未设置、`TSF_ARCHIVE=/mnt/mmc/archive`、`TSF_CACHE=/opt/mu300`、旧定时任务）并正确识别 `has_recordings: true`
  - `prepare-card.py --scan --json` — 正确保护内置 `mmcblk0`（eMMC），识别外置 `mmcblk1p1`（ext4、`mounted_ready`、`other_mountpoints: []`、`has_tesla_sentry: true`）
  - `bootstrap-f50.sh --check --skip-pkgs --skip-font` — 正常校验 `/mnt/mmc`（`/dev/mmcblk1p1`）

---

## 4. 真实桌面浏览器只读验收

- 新开独立临时标签页，按桌面默认窗口尺寸与系统缩放比访问 `http://10.10.1.240:8080/`（未修改视口或缩放比）：
  - 主界面与 52 条哨兵事件列表正常加载；
  - `/api/ver` HTTP 200 返回 `{"v": "26.0.53"}`，**设置 → 更新** 显示 `当前版本 v26.0.53`；
  - `/api/live` HTTP 200 返回 `running: true`、`pending: 0`；
  - **设置 → 存储分配** 页面 `/api/storage` HTTP 200（`ok: true`），全景容量条与保存/调容按钮均正常可用（只读检查，未触发修改）；
  - 控制台 **0 JS 错误 / 0 警告**，网络请求 **64/64 全部成功（0 个 4xx/5xx）**；验证完成后已关闭临时标签页。
