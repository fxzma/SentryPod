# 未发布变更验收记录（预计下一发版：`26.1.0`）

- **日期**：2026-11-30
- **变更主题**：程序与外置 TF 存储卡解耦（无卡待机 + 在线管卡）+ 自动升级源切换为 `fxzma/SentryPod` + F50 256G 存储版机身存储与双存储按功能分工支持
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
- **F50 存储版机身存储与双存储按功能分工**：
  - [storage_allocation.py](../../storage_allocation.py)：新增 `INTERNAL_OS_RESERVE_GIB = 8`、`normalize_storage_layout()` 与双池核算（`snapshot()`、`check_budget()`、`normalize_for_disk()` 支持 `card` / `internal` / `hybrid` 三模式；机身 eMMC 强制扣留 8 GiB 系统保留空间，外置 TF 卡为 0 系统保留限制）；
  - [scripts/prepare-card.py](../../scripts/prepare-card.py)：新增 `discover_internal_storage()`（以根分区 64 GiB 为门槛自动区分 256G 存储版与 64G 普通版，禁止普通版启用机身存储/双存储）及 `recommend_hybrid_allocation()`（按 3 项功能落点分别计算双盘推荐配额）；
  - [scripts/install-f50.py](../../scripts/install-f50.py)：新增 `--storage-mode {card,internal,hybrid}`、`--img-pool`、`--archive-pool`、`--cache-pool`、`--internal-data`；程序本体与配置始终安装至机身 `/opt/tesla-sentry`，普通版强拒 `internal`/`hybrid`，存储版 `internal` 模式无需 TF 卡与 `TSF_CARD_UUID`；`detect_existing_install()` 兼容三模式；
  - [scripts/tsf-storage.sh](../../scripts/tsf-storage.sh)、[openwrt/init.d/tsf-mount](../../openwrt/init.d/tsf-mount)、[openwrt/init.d/tesla-gadget](../../openwrt/init.d/tesla-gadget)、[openwrt/init.d/tesla-live](../../openwrt/init.d/tesla-live)、[scripts/tsf-maintenance.sh](../../scripts/tsf-maintenance.sh)：新增 `tsf_needs_card` / `tsf_img_storage_ready` / `tsf_archive_storage_ready` / `tsf_live_storage_ready` 精准按需门控（`internal` 免等卡直接启动；`hybrid` 若 U 盘在机身则拔卡仍可继续拉起车机 U 盘与 Web）；
  - [scripts/setup-wizard.py](../../scripts/setup-wizard.py)：Web 与 CLI 向导升级第 2 步「存储选择」与第 3 步「容量分配」，自动展示机型识别卡片、3 模式选择器、双存储 3 功能（车机 U 盘 / 历史录像归档 / 转码缓存）切换器与双盘独立容量条，新增 `POST /api/setup/storage-plan` 与 `--demo-edition {standard,storage}`；
  - [sentry-viewer.py](../../sentry-viewer.py) + [tesla-live-sync.py](../../tesla-live-sync.py)：运行时支持 `TSF_STORAGE_MODE=card|internal|hybrid`，归档落在机身时强制执行 8 GiB 最低空闲红线（外置 TF 卡不加该限制），设置页顶部状态栏、全景条与 U 盘调容预览全面适配机身单池与双存储独立预算，并在双存储换卡挂载/格式化时保留机身角色配置。
- [tests/test_storage_allocation.py](../../tests/test_storage_allocation.py)、[tests/test_storage_card_standby.py](../../tests/test_storage_card_standby.py)、[tests/test_setup_wizard.py](../../tests/test_setup_wizard.py)、[tests/test_install_f50.py](../../tests/test_install_f50.py)、[tests/test_storage_ui.cjs](../../tests/test_storage_ui.cjs)、[tests/install_shell_linux.py](../../tests/install_shell_linux.py)：补齐存储版识别、64G 普通版拒绝 `internal`/`hybrid`、8 GiB eMMC 保留与 TF 卡无保留、双池独立预算、向导全流程 API 与嵌入式 JS 语法、OpenWrt 多模式服务门控等单元测试。

## 2. 本地与 ARM64 回归测试

- `node tests/test_storage_ui.cjs`：**PASS**（覆盖全景条、预设、滑块、待机态、机身存储版与双存储独立预算 UI 状态）。
- `node tests/test_header_stability.cjs`：**PASS**。
- `python -B -m unittest tests/test_storage_allocation.py tests/test_storage_card_standby.py tests/test_storage_api.py tests/test_storage_resize.py tests/test_setup_wizard.py tests/test_install_f50.py tests/test_deploy_layer1.py tests/test_usb_adb_and_boot_opt.py tests/test_recording_management.py -v`：**100/100 全部通过**。
- F50 真机 ARM64 Linux (`10.10.1.240`, Python 3.13.18 + BusyBox `ash`)：
  - `sh -n /opt/tesla-sentry/tsf-storage.sh /opt/tesla-sentry/tsf-maintenance.sh /etc/init.d/tsf-mount /etc/init.d/tesla-gadget /etc/init.d/tesla-live /etc/init.d/tesla-viewer`：**通过**；
  - `python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check`：`ok 26.0.55`（部署后已清理 `/opt/tesla-sentry/ota-src.json` 旧缓存，确认 `OTA_REPO=fxzma/SentryPod`）；
  - `prepare-card.discover_internal_storage()` 实机运行：精准识别当前 64G 普通版 F50（`device=/dev/loop0`, `emmc_gib=58.2`, `total_gib=31.6`, `free_gib=28.0`, `os_reserve_gib=8`, `edition=standard`, `eligible=false`）；
  - `python3 -B /opt/tesla-sentry/prepare-card.py --scan`：准确屏蔽机身 eMMC `/dev/mmcblk0`（`已保护`），准确识别外置 TF 卡 `/dev/mmcblk1`（`mounted_ready`）；
  - `tesla-live` 与 `tesla-viewer` 重启均正常常驻，`/api/ver` 返回 `{"v": "26.0.55"}`。

## 3. 真机与初始化向导页面实测验收

在独立临时桌面浏览器标签页（保持原生桌面窗口与系统缩放比，未调用 `emulate` / `resize_page`）完成验收后关闭临时标签页：

1. **F50 真机首页与「设置 → 存储分配」（`http://10.10.1.240:8080/`）**：
   - 顶部正常显示精简 **外置 TF 卡** 状态栏（绿点 + `/dev/mmcblk1p1 · 114.6 GB · ext4 · 挂载于 /mnt/mmc · UUID 8c7a44f6…` + **刷新卡状态** 按钮）；
   - 双层全景条（实际容量 `114.6 GB` / 可分配总量 `113.4 GB`）、滑块、策略开关、实际用量与 U 盘调容区排版无错位；`GET /api/storage` 返回 `200 OK`，控制台 0 报错。
2. **「设置 → 更新」OTA 源切换实测**：
   - 页面正确显示 `当前版本: v26.0.55`，点击 **检查更新** 后 `GET /api/ota/check?force=1` 返回 `200 OK`，可达镜像返回预期 `HTTP 404`（确认不再拉取上游 `baicyber/tesla-sentry-f50`），控制台 0 报错。
3. **初始化向导 — F50 256G 存储版实测（演示模式）**：
   - 第 2 步识别为 `F50 存储版 · 可分配 192 GiB（已扣留 8 GiB 系统保留空间）`，3 种存储模式均可选；
   - 选「仅机身内部存储」无需外置 TF 卡即可直接进入第 3 步并明确标注 8 GiB 系统保留；
   - 选「双存储按功能分工」完整展示 3 项功能（车机 U 盘 / 历史录像归档 / 转码缓存）切换开关，挂载演示 TF 卡进入第 3 步后准确渲染机身（含 8 GiB 系统保留）+ TF 卡（无系统保留限制）两张独立容量条，联动拖拽滑块与输入校验正常，控制台 0 报错。
4. **初始化向导 — F50 64G 普通版实测（演示模式）**：
   - 第 2 步识别为 `F50 普通版 · 仅安装程序本体`（`根分区总容量 31.6 GiB`），仅「仅外置 TF 卡」可选，「仅机身内部存储」与「双存储按功能分工」均正确置灰禁用并标注 `仅存储版可用`，控制台 0 报错。
