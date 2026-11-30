# v26.0.55 实机部署与回归验收记录

- **版本**：`26.0.55`
- **日期**：2026-11-30
- **验证设备**：ARM64 OpenWrt F50（`10.10.1.240`，不改动其现有业务配置、MU300 系统脚本、归档录像与车机 U 盘镜像）

---

## 1. 变更摘要（路线 2：完整打包可逆 MU300 USB 启动协调补丁）

1. **新增 [scripts/mu300-usb-boot.py](../../scripts/mu300-usb-boot.py)**（纳入 `.run` / `.apk` 与 `/opt/tesla-sentry/`）：
   - 针对原版 MU300-Linux 固件的 3 个 USB 启动脚本（`/etc/hotplug.d/iface/10-mu300-usb`、`/opt/mu300/bin/mu300-usb-reset`、`/opt/mu300/bin/mu300-adbd`），按精确锚点幂等插入带 `# BEGIN/END SENTRYPOD USB-BOOT` 标记的轻量协调判断并写入 `/etc/mu300/usb-storage-boot`，让所有全新刷机的 F50 都能复现“开机 10s / 48s 不再重复重枚举、关 ADB 后约 17 秒一次稳定出盘”的体验；
   - 写入前自动留存 `.bak.sentrypod-orig` 原始备份并在替换前经 `sh -n` 语法校验；若固件版本结构不匹配则安全跳过绝不半改；
   - 支持 `python3 -B /opt/tesla-sentry/mu300-usb-boot.py --check|--apply|--revert`，`--revert` 可将原版脚本按原始备份**字节级精确还原**并移除开关文件。
2. **安装器完整接入与原子回滚**（[scripts/install-f50.py](../../scripts/install-f50.py)、[scripts/build-run-installer.py](../../scripts/build-run-installer.py)）：
   - 全新安装（`install()`）与覆盖安装（`overwrite_install()`）均自动执行 `mu300-usb-boot.py` 协调配置；若安装中途异常失败，自动精确回滚本次补丁与开关文件。

---

## 2. 本地自动化测试

- **语法校验**：`python -B -m py_compile` 校验 `sentry-viewer.py`、`scripts/install-f50.py`、`scripts/mu300-usb-boot.py`、`scripts/build-run-installer.py`、`scripts/prepare-card.py`、`scripts/setup-wizard.py` — **PASS**
- **Python 单元测试（15 组共 198 项）**：
  - `test_install_f50.py`（27 项，新增原版 MU300 三脚本自动补丁 → 幂等复跑 → 字节级还原 → 锚点不匹配跳过 → 安装失败自动回滚用例） — **PASS**
  - `test_deploy_layer1.py`（6 项，验证 `mu300-usb-boot.py` 纳入 payload） — **PASS**
  - `test_setup_wizard.py`（11 项，验证 `.run` 安装包纳入 `scripts/mu300-usb-boot.py` 且权限 `0755`） — **PASS**
  - 其余 12 组 CI 回归测试 — **全部 PASS**
- **Node 前端回归测试（13 组 `tests/*.cjs`）** — **全部 PASS**

---

## 3. F50 实机部署与 ARM64 BusyBox 闭环验证（`10.10.1.240`）

- 原子更新 `/opt/tesla-sentry/{sentry-viewer.py,mu300-usb-boot.py}` 并重启 `tesla-viewer`（未触碰 `10.10.1.240` 真实固件文件与配置）：
  - `GET http://127.0.0.1:8080/api/ver` → `{"v": "26.0.55"}`，`tesla-viewer` / `tesla-live` 均运行正常；
  - `python3 -B /opt/tesla-sentry/mu300-usb-boot.py --check --json`（对真实根目录只读检测）→ `active: true`，3 个文件全部识别为 `already_supported`；
  - 在 `/tmp` 临时目录将 `10.10.1.240` 真实 3 个 MU300 脚本剥离补丁还原为原版固件副本，在实机 ARM64 BusyBox 环境下完整执行：
    1. `apply(verify_sh=True)` → 3 个真实脚本全部打补丁成功且通过真实 BusyBox `sh -n`，`flag_created: true`；
    2. 二次 `apply(verify_sh=True)` → `patched: []`、`flag_created: false`（100% 幂等）；
    3. `revert(verify_sh=True)` → 3 个脚本全部还原、`flag_removed: true`，还原后 3 个文件的 SHA-256 与补丁前原版副本**字节级完全一致**。

---

## 4. 真实桌面浏览器只读验收

- 新开独立临时标签页，按桌面默认窗口尺寸与系统缩放比访问 `http://10.10.1.240:8080/`（未覆写视口或缩放比）：
  - `/api/ver` HTTP 200 返回 `{"v": "26.0.55"}`，**设置 → 更新** 显示 `当前版本 v26.0.55`；
  - `/api/live` HTTP 200 返回 `running: true`、`pending: 0`；
  - **设置 → 存储分配** 页面 `/api/storage` HTTP 200（`ok: true`），操作按钮正常可用（只读检查，未触发修改）；
  - 控制台 **0 JS 错误 / 0 警告**，网络请求 **84/84 全部成功（0 个 4xx/5xx）**；验证完成后已关闭临时标签页。
