# v26.0.54 实机部署与回归验收记录

- **版本**：`26.0.54`
- **日期**：2026-11-30
- **验证设备**：ARM64 OpenWrt F50（`10.10.1.240`，不改动其现有业务配置、`/etc/rc.d/`、归档录像与车机 U 盘镜像）

---

## 1. 变更摘要（方案 B：消除开机 USB 重复挂载与多次重枚举）

1. **USB 导出全链路串行加锁与锁内复检**：
   - [scripts/tesla-gadget.sh](../../scripts/tesla-gadget.sh) 新增 `acquire_usb_locks()` / `release_usb_locks()`：非 `TSF_USB_START_COORDINATED=1` 直调 `on/off/restore` 时自动获取 `/run/tsf-usb-start.lock` 与平台 `/run/mu300-usb-rebind.lock`（含死进程僵锁回收），并在持锁后复检 `ALREADY-ON`，杜绝并发双 `ON` 或与 MU300 `10-mu300-usb` / `mu300-adbd` 互踢。
   - [scripts/tesla-usb-start.sh](../../scripts/tesla-usb-start.sh) 新增 `TSF_ADB_BOOT_WAIT`（默认 `20s`）友好上限等待、调容恢复文件保护与死进程僵锁清理，避免旧版 MU300 固件未写 `/run/mu300-adb-start-finished` 时干等 90s 超时失败。
   - [openwrt/init.d/tsf-mount](../../openwrt/init.d/tsf-mount)、[openwrt/init.d/tesla-gadget](../../openwrt/init.d/tesla-gadget) 与 [scripts/usb-selfheal.sh](../../scripts/usb-selfheal.sh) 统一优先通过 `tesla-usb-start.sh` 串行导出（不再受限于是否已有 `/etc/mu300/usb-storage-boot`）；`usb-selfheal.sh` 遇开机导出锁正在持有时静默跳过。
2. **清理重复开机入口并按固件支持条件启用 MU300 启动协调标记**：
   - [scripts/install-f50.py](../../scripts/install-f50.py) 的 `detect_existing_install()` 自动检出 `/etc/rc.d/` 中重复的 `S*tesla-gadget` / `S*tesla-live` / `S*tesla-viewer` 启动入口，`overwrite_install()` 覆盖安装时自动清除，仅保留唯一门控 `S08tsf-mount` / `K99tsf-mount`。
   - 新增 `_ensure_mu300_usb_storage_boot()`：在全新安装与覆盖安装时只读检测固件 `mu300-usb-reset` / `10-mu300-usb` 是否原生支持 `usb-storage-boot` 协议，仅在原生支持时自动写入 `/etc/mu300/usb-storage-boot`（消除插在特斯拉车机上开机 10s / 48s 的无 DHCP 强制重枚举）。

---

## 2. 本地自动化测试

- **语法校验**：
  - `python -B -m py_compile sentry-viewer.py scripts/install-f50.py scripts/prepare-card.py scripts/setup-wizard.py` — **PASS**
  - `sh -n` 校验 `bootstrap-f50.sh`、`openwrt/init.d/tsf-mount`、`openwrt/init.d/tesla-gadget`、`scripts/tesla-usb-start.sh`、`scripts/tesla-gadget.sh`、`scripts/usb-selfheal.sh`、`scripts/tsf-maintenance.sh`、`scripts/tsf-storage.sh` — **PASS**
- **Python 单元测试（15 组共 197 项）**：
  - `test_install_f50.py`（26 项，新增重复 `/etc/rc.d/S99tesla-*` 检出与清理、按固件支持条件写入 `/etc/mu300/usb-storage-boot` 用例） — **PASS**
  - `test_deploy_layer1.py`（6 项，新增无 `usb-storage-boot` 门槛直走 `tesla-usb-start.sh`、`tesla-gadget.sh` 串行锁与 `TSF_ADB_BOOT_WAIT` 断言） — **PASS**
  - 其余 13 组 CI 回归测试 — **全部 PASS**
- **Node 前端回归测试（13 组 `tests/*.cjs`）** — **全部 PASS**

---

## 3. F50 实机部署与 ARM64 BusyBox 验证（`10.10.1.240`）

- 原子更新 `/opt/tesla-sentry/{sentry-viewer.py,tesla-usb-start.sh,tesla-gadget.sh,usb-selfheal.sh}` 并重启 `tesla-viewer`（未修改设备配置与 `/etc/rc.d/`）：
  - 5 个改动 shell 脚本全部通过实机 OpenWrt BusyBox `ash -n`；
  - `GET http://127.0.0.1:8080/api/ver` → `{"v": "26.0.54"}`，`tesla-viewer` / `tesla-live` 均为 `running`；
  - `sh /opt/tesla-sentry/tesla-gadget.sh status` → `udc=25100000.dwc3 state=configured`，`lun=/mnt/mmc/tesla-sentry/teslacam.img`，`massstorage` 正常；
  - `sh /opt/tesla-sentry/tesla-gadget.sh on` → 输出 **`ALREADY-ON`**（完整执行新锁获取与释放逻辑，零断连）；
  - `sh /opt/tesla-sentry/tesla-usb-start.sh` → 退出码 `0`；`sh /opt/tesla-sentry/usb-selfheal.sh` → 退出码 `0`；
  - `/run/mu300-usb-rebind.lock` 检查为干净无残留；
  - `install-f50.py --inspect-existing` 只读检测准确报出设备现有 `S99tesla-gadget` / `S99tesla-live` / `S99tesla-viewer` 重复入口。

---

## 4. 真实桌面浏览器只读验收

- 新开独立临时标签页，按桌面默认窗口尺寸与系统缩放比访问 `http://10.10.1.240:8080/`（未覆写视口或缩放比）：
  - `/api/ver` HTTP 200 返回 `{"v": "26.0.54"}`，**设置 → 更新** 显示 `当前版本 v26.0.54`；
  - `/api/live` HTTP 200 返回 `running: true`、`pending: 0`；
  - **设置 → 存储分配** 页面 `/api/storage` HTTP 200（`ok: true`），操作按钮正常可用（只读检查，未触发修改）；
  - 控制台 **0 JS 错误 / 0 警告**，网络请求 **94/94 全部成功（0 个 4xx/5xx）**；验证完成后已关闭临时标签页。
