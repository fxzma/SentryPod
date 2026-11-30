# v26.0.52 验收记录

- **日期**：2026-11-30
- **版本**：`26.0.52`
- **范围**：
  1. 老版本主线遗留 `storage.json`（`0` 表示不限制 / 缺字段 / 异常值）及 `/etc/tesla-sentry.conf` 全链路兼容；
  2. 安装与向导全链路检测不兼容旧版本，并由用户明确选择「覆盖安装（保留录像与旧路径并备份迁移配置）」或「清除重装（二次确认 `CLEAR`）」；
  3. 网页调整 U 盘容量与 USB 自愈防 `mass_storage` 丢失加固；
  4. 同步服务 `tesla-live` 主循环兜底、调容后核查拉起与每 2 分钟巡检自恢复。

---

## 1. 变更摘要

1. **旧版存储配置兼容（`storage_allocation.py`、`sentry-viewer.py`、`tesla-live-sync.py`、`scripts/install-f50.py`）**：
   - 新增 `load_for_disk()`、`normalize_for_disk()`、`load_runtime_limits()`、`load_policy_compatible()`、`inspect_legacy_file()`；将默认 `TSF_ARCHIVE_TOTAL_GB` 兜底值由 `6` 统一为 `34`。
   - `/api/storage` 遇到旧版 `archive_gib=0`、`drive_gib=0`、缺字段或格式异常时按真实存储卡预算与已用空间自动换算有效配额并返回迁移提示，不再 400 锁死「保存归档设置」与「调整 U 盘容量」按钮。
   - 后台清理与 `tesla-live-sync.py` 在用户保存新配额前保持旧 `0` 语义，避免误删现有录像，同时正常生效 `free_min_gib` / `free_target_gib`。
2. **安装期不兼容旧版检测与「覆盖 / 清除」选择（`scripts/install-f50.py`、`scripts/setup-wizard.py`、`bootstrap-f50.sh`、`scripts/build-openwrt-apk.py`）**：
   - 新增 `detect_existing_install()`（及 `--inspect-existing`），识别旧主线 `v2.x`、缺 `installation.json`、缺核心模块/启动脚本、旧 `/etc/tesla-sentry.conf`、旧 `storage.json` 及 `@reboot` / 散落旧 cron 条目。
   - 新增 `--existing overwrite`（更新全部程序与服务脚本，自动继承旧设备挂载点如 `/mnt/mu300-disk` 及已有 `TSF_IMG` / `TSF_ARCHIVE` 路径，自动备份并修复 `.conf` 与 `storage.json`，清理重复与 `@reboot` 旧 cron，完整保留录像、U 盘与凭据）与 `--existing clean --confirm-clean`（停止服务、解绑旧 `mass_storage`、清除旧安装与 `tesla-sentry/` 残留后全新重装）。
   - Web 向导第 1 步、SSH 终端向导、`bootstrap-f50.sh` 交互终端与 OpenWrt `.apk` 钩子全部接入该二选一引导。
3. **USB 调容、Gadget 绑定与同步服务自愈加固（`storage_resize.py`、`scripts/tesla-gadget.sh`、`scripts/usb-selfheal.sh`、`scripts/tsf-maintenance.sh`、`tesla-live-sync.py`、`sentry-viewer.py`）**：
   - `storage_resize.py` 调容全程加 `/run/mu300-usb-rebind.lock` 平台锁并增加解绑稳定等待，恢复与回滚阶段强制校验并补建 `configs/<conf>/massstorage` 软链接。
   - `scripts/tesla-gadget.sh` 将 UDC 的 `suspended`、`powered`、`default` 纳入正常已绑定状态，不再在充电口或休眠车机上误回滚删掉 `mass_storage`。
   - `scripts/usb-selfheal.sh` 联合校验 `massstorage` 软链接、`lun.0/file == $IMG` 与 `UDC` 绑定状态，并跳过调容恢复残留期间的误干预。
   - `tesla-live-sync.py` 主循环增加顶层异常捕获；`sentry-viewer.py` 调容完成后自动检查并拉起停止的 `tesla-live`；`scripts/tsf-maintenance.sh` 对齐仅在配置 `TSF_CARD_UUID` 时强校验 UUID，并在每 2 分钟巡检时自动恢复意外停止的 `tesla-live`。

---

## 2. 本地自动化验证

- **语法编译与 Shell 检查**：
  - `python -B -m py_compile storage_allocation.py storage_resize.py sentry-viewer.py tesla-live-sync.py scripts/install-f50.py scripts/setup-wizard.py scripts/build-openwrt-apk.py` → PASS
  - `sh -n bootstrap-f50.sh scripts/tesla-gadget.sh scripts/usb-selfheal.sh scripts/tsf-maintenance.sh` → PASS
- **全量回归测试**：
  - Node.js 前端测试（13 个 `tests/*.cjs`）→ **13/13 PASS**
  - Python CI 测试集（15 个模块，含新增覆盖/清除、旧 MU300 路径继承、`storage.json` 0 值兼容、`massstorage` 软链接恢复与 `tesla-live` 调容后拉起测试）：
    - `test_install_f50.py` → **23/23 PASS**
    - `test_deploy_layer1.py` → **6/6 PASS**
    - `test_setup_wizard.py` → **10/10 PASS**
    - `test_storage_allocation.py` → **8/8 PASS**
    - `test_storage_resize.py` → **11/11 PASS**
    - `test_storage_api.py` → **12/12 PASS**
    - 其余 9 个 CI 测试模块 → 全部 PASS

---

## 3. F50 真机验收（验证环境 `10.10.1.240`，全程未改动原配置与录像）

- **部署与命令行实机校验**：
  - 原子同步 `storage_allocation.py`、`storage_resize.py`、`sentry-viewer.py`、`tesla-live-sync.py`、`tesla-gadget.sh`、`usb-selfheal.sh`、`tsf-maintenance.sh`、`tsf-storage.sh`，SHA-256 校验与编译/语法检查通过，重启 `tesla-live` 与 `tesla-viewer`。
  - `GET /api/ver` → `{"v": "26.0.52"}`；`/etc/init.d/tesla-live running` 与 `/etc/init.d/tesla-viewer running` 均为运行态；`tesla-gadget.sh status` 显示 `state=configured`、`massstorage` 正常绑定。
  - 在 `/tmp` 临时文件上实测真实卡快照的旧版 `archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=20` 兼容：`load_runtime_limits()` 保持 `0/0/4/20`（不误删），`load_for_disk()` 换算为合法配额 `29/20/4/20` 且通过预算校验。
  - 实测 `sh /opt/tesla-sentry/tsf-maintenance.sh usb` 与 `sh /opt/tesla-sentry/usb-selfheal.sh` 均返回 `0` 且不干扰正常 USB 导出。
- **真实桌面浏览器只读验收（`http://10.10.1.240:8080/`，原生桌面窗口尺寸，新开临时标签页验完关闭）**：
  - 强刷主页正常加载；`GET /api/ver` 返回 `26.0.52`；`GET /api/live` 返回 `running: true`，状态栏绿点显示 `已同步`（非「同步已停止」）。
  - 「设置 → 存储分配」：`GET /api/storage` 返回 `200 OK`（`ok: true`, `legacy_notice: ""`, `usb_gib: 64`, 原值 `39 / 35 / 4 / 10` 完整保留），分段容器水位条渲染清晰，**「保存归档设置」与「调整 U 盘容量」按钮均为可用状态**。
  - 「设置 → 更新」显示 `当前版本 v26.0.52`；浏览器控制台应用 JS 报错：`0`。
