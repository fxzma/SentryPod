# 未发布变更验收记录（预计下一发版：`26.1.0`）

- **日期**：2026-11-30
- **变更主题**：程序与外置 TF 存储卡彻底解耦（无 TF 卡可正常运行待机态 + 「设置 → 存储分配」在线扫描、无损挂载已有 ext4 卡与二次确认格式化新卡初始化）
- **交付模式**：内部迭代（先汇总于 `未发布`，对外发版时按 `MINOR` 级功能封版为 `26.1.0`）

## 1. 改动清单

- [openwrt/init.d/tesla-viewer](../../openwrt/init.d/tesla-viewer)：移除 `tsf_storage_ready` 启动阻塞门控，确保机身内置存储中的 Web 查看器在无 TF 卡或换卡时仍可正常常驻提供管理界面。
- [openwrt/init.d/tsf-mount](../../openwrt/init.d/tsf-mount)：找不到目标 TF 卡时在等待 5 秒后即拉起 `tesla-viewer` 进入安全待机态（同时继续轮询慢枚举卡最长 60 秒）；未配置 `TSF_CARD_UUID` 时同样拉起查看器；`tesla-live` 与 `tesla-gadget` 仍严格保持 TF 卡门控。
- [scripts/install-f50.py](../../scripts/install-f50.py)：将 `prepare-card.py` 加入 `SCRIPTS`，确保全新安装与原地升级均部署至 `/opt/tesla-sentry/prepare-card.py`；[scripts/prepare-card.py](../../scripts/prepare-card.py) 兼容同目录独立运行导入 `storage_allocation`。
- [sentry-viewer.py](../../sentry-viewer.py)：
  - 后端新增 `_mounted_card_info()` / `storage_card_ready()` / `storage_card_info()` / `storage_card_mount()` / `storage_card_format()` 与 `POST /api/storage/card/{scan,mount,format}`（均带 `X-TSF-Storage` 与同源校验）；
  - 无卡或非物理 ext4 挂载（含拒绝 `/dev/loop*` 虚拟设备）时跳过 `ensure_dirs()`、模块导入期 `RES_DIR` 创建、开机 UDC 自愈、`disk_guard_cycle()`、`notify_scan()`、`prewarm_loop()`，`disk_usage()` 返回 `None`、`list_events()` 返回空列表，严禁向系统根分区写数据；
  - 首页新增 `#no-card-banner`（仅在未就绪时展示）与 `live_status()` 的 `storage_ready` / `storage_state` 字段；
  - 「设置 → 存储分配」新增就绪态精简 `#storage-card-bar`（设备/容量/ext4/挂载点/UUID/刷新按钮）与未就绪态引导卡片 `#storage-card-setup`（支持重新扫描、无损挂载已有 ext4 卡、以及带精确设备名二次确认的后台格式化 + 创建 `teslacam.img` + 更新 `/etc/tesla-sentry.conf` + 拉起服务）。
- [sentry-viewer.py](../../sentry-viewer.py) + [version.json](../../version.json)：将默认在线升级源 `OTA_REPO` 从 `baicyber/tesla-sentry-f50` 切换为 `fxzma/SentryPod`，补齐 `OTA_SIDECARS` 配套模块列表（新增 `storage_resize.py`、`prepare-card.py`、`mu300-usb-boot.py`、`tesla-usb-start.sh`、`tsf-storage.sh`、`tsf-maintenance.sh`），新增仓库根目录 `version.json` 清单并在 `AGENTS.md` 发版流程中纳入同步更新。
- [tests/test_storage_card_standby.py](../../tests/test_storage_card_standby.py)、[tests/test_storage_ui.cjs](../../tests/test_storage_ui.cjs)、[tests/install_shell_linux.py](../../tests/install_shell_linux.py)：新增并更新无卡待机、拒绝虚拟 loop 盘、硬件护栏屏蔽机身 eMMC、无损挂载已有 ext4 卡、格式化新卡保留机身配置、OTA 默认仓库指向与 `version.json` 校验、前端待机态 UI 渲染与 OpenWrt init 门控回归测试。

## 2. 本地与 ARM64 回归测试

- `node tests/test_storage_ui.cjs`：**PASS**（覆盖容量全景图、预设、滑块与新增 `no_card` / `needs_format` / `ready` TF 卡 UI 状态）。
- `node tests/test_header_stability.cjs`：**PASS**。
- `python -B -m unittest tests/test_storage_card_standby.py tests/test_storage_api.py tests/test_storage_allocation.py tests/test_storage_resize.py tests/test_setup_wizard.py tests/test_install_f50.py tests/test_deploy_layer1.py tests/test_usb_adb_and_boot_opt.py tests/test_recording_management.py -v`：**93/93 全部通过**（修复 Windows 路径兼容并复跑 18/18 通过）。
- F50 真机 ARM64 Linux (`10.10.1.240`, Python 3.13.18 + BusyBox `ash`)：
  - `sh -n /etc/init.d/tesla-viewer /etc/init.d/tsf-mount /etc/init.d/tesla-live /etc/init.d/tesla-gadget`：**通过**；
  - `python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check`：`ok 26.0.55`（部署后已清理 `/opt/tesla-sentry/ota-src.json` 旧缓存，确认 `OTA_REPO=fxzma/SentryPod`）；
  - `python3 -B /opt/tesla-sentry/prepare-card.py --scan`：准确屏蔽机身 eMMC `/dev/mmcblk0`（`已保护`），准确识别外置 TF 卡 `/dev/mmcblk1`（`mounted_ready`）；
  - `test_storage_card_standby.py` 本地运行：**7/7 全部通过**（含 OTA 仓库指向与 `version.json` 清单校验）；真机 ARM64 Linux 运行无卡待机核心用例 **6/6 全部通过**。

## 3. F50 真机页面实测验收（`http://10.10.1.240:8080/`）

在独立临时桌面浏览器标签页（保持原生桌面窗口与系统缩放比，未调用 `emulate` / `resize_page`）完成验收后关闭临时标签页：

1. **首页与常规态回归**：页面正常加载 SentryPod 品牌、系统监控、同步胶囊（`已同步 · 23 秒前`）、容量概览（U 盘 `23.2GB / 64.0GB`、归档 `29.1GB / 39.0GB`）与 52 条哨兵记录；无卡提示横幅 `#no-card-banner` 正确隐藏。
2. **「设置 → 存储分配」TF 卡状态栏与刷新流程**：
   - 顶部正常显示精简 **外置 TF 卡** 状态栏（绿点 + `/dev/mmcblk1p1 · 114.6 GB · ext4 · 挂载于 /mnt/mmc · UUID 8c7a44f6…` + **刷新卡状态** 按钮）；
   - 未就绪引导面板 `#storage-card-setup` 正确隐藏；双层全景条、滑块、策略开关、实际用量与 U 盘调容区排版无错位；
   - 点击 **刷新卡状态**：`POST /api/storage/card/scan` 返回 `200 OK`（`ok: true, ready: true, state: "ready"`），随后 `GET /api/storage` 返回 `200 OK`，页面无报错。
3. **「设置 → 更新」OTA 源切换实测**：
   - 页面正确显示 `当前版本: v26.0.55`，`/api/ver` 返回 `{"v": "26.0.55"}`；
   - 点击 **检查更新**：`GET /api/ota/check?force=1` 返回 `200 OK`（`current: "26.0.55"`, `has_update: false`），可达镜像（`gcore.jsdelivr.net` / `gh-proxy.com` / `cdn.jsdelivr.net`）均返回 `HTTP 404`（符合 `fxzma/SentryPod` 尚未推送 `version.json` 的预期），彻底确认不再拉取上游 `baicyber/tesla-sentry-f50`；前端优雅提示「检查失败」且保持升级按钮禁用，控制台 0 报错。
