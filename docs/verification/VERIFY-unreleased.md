# 未发布变更验收记录（预计下一发版：`26.1.0`）

- **日期**：2026-11-30
- **变更主题**：程序与外置 TF 存储卡解耦（无卡待机 + 在线管卡）+ 自动升级源切换为 `fxzma/SentryPod` + F50 256G 存储版机身存储与双存储按功能分工 + 可视化拖拽横条存储分配重构 + U 盘调容 55 秒无写入安全窗门禁 + F50 VPU 硬件编解码与 H.264/H.265 设置切换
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
- **可视化拖拽横条存储分配与清理引擎统一**：
  - [storage_allocation.py](../../storage_allocation.py)：将 `CACHE_GIB` 归零、引入 `DEFAULT_CARD_FREE_MIN_MIB = 512`（TF 卡不可见防写爆兜底，不扣减用户可分配预算）、允许 `free_min_gib`/`free_target_gib` 为 `0`、归档配额支持 `0.1 GiB` 精度（`budget_gib_tenths()`），彻底消除 113.4 GB 卡约 400 MB 零头无法使用的问题；车机 U 盘保持 `1~128` 整数 GiB，机身 eMMC 保持 `8 GiB` 系统保留红线；
  - [sentry-viewer.py](../../sentry-viewer.py) + [tesla-live-sync.py](../../tesla-live-sync.py)：`refresh_storage_settings()` 在启用 `storage.json` 配额后关闭旧版隐藏 `BOX_MAX_GB=12` / `BOX_KEEP_DAYS=14`，`roll_box()` 统一按 `archive_gib - drive_gib` 共享上限清理 `SentryClips + SavedClips`（保留锁定保护），`roll_archive_total()` 触及兜底线时先回收转码缓存再清理旧录像；`storage_start_resize()` 支持随 `usb_gib` 原子保存新 `values`/`policy`（一步完成 U 盘调容与归档配额联动）；
  - [sentry-viewer.py](../../sentry-viewer.py) 前端 `#tab-storage`：重构为全宽直接操作拖拽横条（`#storage-bar` + 3 枚可鼠标/触控/键盘拖动的分隔手柄 + 内部实际已用进度 + 超配额红色警告 + 机身内部最右侧锁定 `8 GB` 不可拖动系统保留块 + 双存储分离模式上下双横条），下方联动 3 张等宽区域卡（车机 U 盘含 `16G/32G/64G/128G` 快捷项、行车记录、哨兵与手动保存）、统一 `.nt-switch` 胶囊开关的归档策略区与底部智能动作栏（无改动置灰，仅改归档/策略显示无损「应用分配」，改动 U 盘切换红色确认「清空 U 盘并应用分配」）；所有内联提示/警告/反馈槽位统一采用定高单行预留（`.sb-zone-note`、`#storage-budget`、`#storage-change-summary`、`#storage-msg`）并显式保护 `.sb-pool-label[hidden]`，实现拖拽/报错/重置全流程 **0px 垂直跳动**；
  - [AGENTS.md](../../AGENTS.md)（及本机工作区根目录 `D:/AI/F50/AGENTS.md`）：新增「前端界面稳定性规范（Zero Layout Shift）」，将定高槽位防挤压、显式 `[hidden]` 保护与浏览器 0px 偏移核验固化为项目长期约定；
  - [scripts/prepare-card.py](../../scripts/prepare-card.py)、[scripts/install-f50.py](../../scripts/install-f50.py)、[scripts/setup-wizard.py](../../scripts/setup-wizard.py)：同步移除固定 10G 预留与 4G 缓存扣减，默认生成 `TSF_BOX_MAX_GB=0`、`TSF_BOX_KEEP_DAYS=0`、`TSF_FREE_MIN_MB=512`、`TSF_FREE_TARGET_MB=512`，机身存储版仍严格保留 8 GiB 系统空间。
- **U 盘调容 55 秒无写入安全窗门禁**（[storage_resize.py](../../storage_resize.py) + [sentry-viewer.py](../../sentry-viewer.py)）：
  - 新增 `probe_exfat_clean_state()`（复用 `exfat_volume.detect_volume()` 自动兼容裸卷 / MBR / GPT 偏移，只读检查 `+0x6A` `VolumeDirty` 位与 `mtime_ns`）、`wait_for_clean_window()` 与 `confirm_still_clean()`；
  - 严格落实实车 29 分钟盲测规律：等待 `VolumeDirty == 0` 且处于 `[2.5s, 40s]` 安全前中段（或 `>= 65s` 空闲态、或硬断电残留脏标 `>= 120s` 静止态），自动躲开 5~6s 写盘突发、每 10 分钟 66s 长 `DIRTY` 周期与 55s 窗口末尾 15s 临近写盘区，最长等 `140s` 超时安全取消；
  - `storage_start_resize()` 采用两阶段加锁：阶段 1 只读等窗期间不持有 `usb_lock` 与排他 `flock`（不阻塞 `tesla-live-sync`），阶段 2 拿锁后毫秒级复检 `confirm_still_clean()`，若刚好撞上新一轮写盘则释放锁继续等下一安全窗；同步更新弹窗与 `?` 帮助说明。
- [tests/test_storage_allocation.py](../../tests/test_storage_allocation.py)、[tests/test_storage_api.py](../../tests/test_storage_api.py)、[tests/test_storage_resize.py](../../tests/test_storage_resize.py)、[tests/test_storage_card_standby.py](../../tests/test_storage_card_standby.py)、[tests/test_setup_wizard.py](../../tests/test_setup_wizard.py)、[tests/test_install_f50.py](../../tests/test_install_f50.py)、[tests/test_storage_ui.cjs](../../tests/test_storage_ui.cjs)、[tests/install_shell_linux.py](../../tests/install_shell_linux.py)：补齐 `0.1 GiB` 精度与无零头浪费、512 MB TF 卡兜底、共享哨兵/手动配额清理、原子调容、55 秒 `VolumeDirty == 0` 安全窗（真实 exFAT 探针、66s 长脏窗、末尾避让、残留脏标、超时取消、加锁前并发写盘重试）、拖拽手柄物理边界、存储版 8 GiB 锁定与双存储双横条、向导全流程 API 与嵌入式 JS 语法、OpenWrt 多模式服务门控等单元测试。
- **F50 VPU 硬件编解码通用组件与设置页硬解/软解、H.264/H.265 切换**：
  - [vpu_codec.py](../../vpu_codec.py)：统一硬件/软件视频管线模块，支持 `hw`（展锐 T760 VPU 硬解 + VPU 硬件 1/2 缩放 + 硬编，不可用时自动优雅回退软解）与 `sw`（FFmpeg 软解/软编）、`h265`（默认、`hvc1`）与 `h264`（`avc1`）；实现 `probe_vpu_status()`（默认优先探测通用 chroot 路径 `/opt/vpu-runtime`，兼容旧路径 `/opt/sentrypod-vpu`，并通过 `_sysfs_misc_rdev()` + `_dev_synced()` 校验宿主机 `/dev/*`、chroot `/dev/*` 与内核 `/sys/class/misc/*/dev` 主/次设备号三方一致）、`ensure_vpu_ready()`、`probe_video_stream()`（兼容本地文件、HTTP 与 FFmpeg `subfile,` 镜像直读）、`find_keyframe_before()`（纯 Python MP4 `moov/stss/stts` 精准定位，免 ffprobe 开销）、`can_hw_half_scale()`、`kill_proc_tree()`（POSIX 取消时先发 `SIGTERM` 等待最多 0.6s 让 VPU 完成当前 ~3ms DMA 帧并清理 IOVA，超时才升级 `SIGKILL`，且内置 `pgid == os.getpgrp()` 防自杀护栏避免误杀调用进程组）、`run_cmd_tree()`（独立会话执行管道并在超时时递归清理整棵进程树），以及全部 5 类管线构造（清晰度缓存、1s MSE/HLS 实时预览、推送视频、单路导出、2–4 路单遍硬件缩放 `xstack` 四宫格导出）；修正 `_vpu_enc_cmd()` 参数序显式传入 `yuv_fmt=2` 与 `gop`；预览管线采用 `-probesize 262144 -analyzeduration 50000 -flush_packets 1`（显式禁用 `-fflags +nobuffer`，避免 FFmpeg 探测阶段丢弃前导帧导致尾段/短片段输出 0 帧空 fMP4，同时 256 KB 探测上限充分覆盖高细节 720p 大 IDR 帧）；针对 OpenWrt `procd` 注入的 `LD_PRELOAD=/lib/libsetlbf.so` 在 `chroot` 前显式 `unset LD_PRELOAD LD_LIBRARY_PATH`，为所有分段/导出复用器显式补齐 `-map 0:v:0`，并为 `libx265` 软解预览禁用 B 帧（`bframes=0`）确保首帧 `pts_time=0.000000`。
  - [vpu-runtime/](../../vpu-runtime/) + [scripts/vpu-load.sh](../../scripts/vpu-load.sh) + [openwrt/init.d/tesla-viewer](../../openwrt/init.d/tesla-viewer)：仅纳入编译并裁剪调试符号后的二进制运行产物（不含任何编解码器或驱动源码），按通用可复用组件标准加固：
    - `vpu-runtime/ko/vpu.ko`（`llvm-strip-12 --strip-debug` 剥离全部 DWARF 段，体积由 666 KB 缩减至 `97.7 KB`）：`VPU_COMPLETE` 改为不可中断短等 `wait_event_timeout`（最长 200ms，常规 2–5ms）+ ISR 配套 `wake_up`；修复展锐原厂 `vsp_get_dmabuf()`/`get_iova()` 的 `dmabuf` 引用计数缺失与 `put→get` TOCTOU 竞态（改为 `vsp_get_dmabuf()` 直接持有引用转移给调用方），修复 `err_copy_to_user` 分支未填充 `iommu_ummap_data` 且覆盖错误码的问题；新增 `free_inst_iova()` 与 `vpu_hw_reset_locked()`，在 `vpu_release()` 异常关闭路径先等在途 DMA 完成（若超时归零则立即执行硬件复位与 IOMMU 恢复），再清中断掩码、关时钟并回收实例残留 IOVA，从内核根源杜绝 `SIGKILL`/OOM 打坏硬件或触发 `dma_buf_release` 告警；
    - `vpu-runtime/bin/vpu_h26{4,5}_{dec,enc}`（`llvm-strip-12` 剥离 `.symtab` 与调试段，体积 `14.5–20.8 KB`）：彻底移除硬编码 `/opt/sentrypod-vpu/` 与 `/tmp/vpu-poc/` 路径，改用 `VPU_LIB_DIR` 环境变量 → `/proc/self/exe` 同目录 → `../lib` → `dlopen` 顺序加载动态库并写入 `RUNPATH: [$ORIGIN:$ORIGIN/../lib]`；补全严格参数合法性校验（非法输入统一返回 `rc=2`）；注册非重启 `sigaction(SIGTERM/SIGINT)` + `SIGPIPE` 忽略 + 50ms `poll()` 阻塞保护 + `write_all()` 按 `PIPE_BUF`（4 KB）分块写防满管道阻塞，并在主循环/排空出口统一校验 `g_stop` 确保 `SIGTERM` 恒返回非零退出码（满 64 KB 阻塞 stdout 管道下 `64.2–64.4ms` 干净退出返回 `rc=1`，正常解码吞吐 `357–717 fps`）；
    - [scripts/vpu-load.sh](../../scripts/vpu-load.sh)：去除全部 `TSF_*`/`sentrypod` 业务耦合，改为自动探测同级/上级运行库目录与通用 `VPU_*` 环境变量（含 `VPU_DEV_MODE`，默认 `0660`），默认同步至 `/opt/mu300/android/opt/vpu-runtime`，并通过 `/sys/class/misc/<name>/dev` 校验宿主机与 chroot `/dev/{ion,sprd_vsp,vpu_enc0,vpu_enc1}` 主/次设备号，发现漂移或缺失即自动 `mknod` 重建。
  - [sentry-viewer.py](../../sentry-viewer.py)：`load_settings()` / `GET /api/settings` 持久化 `video_decode_mode`（默认 `hw`）与 `video_codec`（默认 `h265`）；新增 `GET/POST /api/video-codec`；`_variant_path()` 按 `(mode, codec)` 隔离缓存键；`get_variant()` 禁止对硬件 VPU 作业使用 `SIGSTOP` 冻结；`_stitch_worker()` 补齐 POSIX `start_new_session=True`、`_make_push_video()` 与 `_transcode_push_upload()` 改用 `vpu_codec.run_cmd_tree()` 彻底消除超时连带杀自身或残留孤儿进程风险；新增 `_valid_preview_bytes()` / `_valid_preview_part()` 守卫，发布与读取缓存时拒绝无 `moof` 数据盒的空头 fMP4 防止缓存投毒；补齐 OTA 硬解全流程（新增 `OTA_VPU_FILES` 12 项已裁剪二进制清单、`_ota_sync_vpu_runtime()` 平台判定/ELF 魔数校验/增量跳过/`vpu.ko` 空闲安全热重载、`_vpu_boot_init()` 开机自加载与缺件自愈、`GET /api/video-codec?load=1` 缺件自动拉取，以及修复 `/tmp/tsf-ota-new.py --ota-check` 跨目录模块导入）；`get_variant()`、`_encode_preview_parts()`、`_make_push_video()`、`_transcode_push_upload()`、`_export_worker()`、`_stitch_worker()` 全面接入 `vpu_codec`（含异常自动回退软解）；`/api/playback-source` 与前端新增浏览器 `hevc=1/0` MSE 能力协商与精确 MIME 下发；新增「设置 → 视频编解码」标签页（`#tab-video`，默认首位展示并选中 `H.265 (HEVC)`），全部状态栏与 `#vc-msg` 采用定高防挤压布局。
  - [scripts/install-f50.py](../../scripts/install-f50.py)、[scripts/build-run-installer.py](../../scripts/build-run-installer.py)、[scripts/build-openwrt-apk.py](../../scripts/build-openwrt-apk.py)：集成 `vpu_codec.py`、`vpu-load.sh` 与 `vpu-runtime/` 二进制产物部署与打包（`BIN_EXEC_PREFIXES` 严格保持二进制零换行改写）。
  - [tests/test_video_codec.py](../../tests/test_video_codec.py)：新增 10 项单元与 HTTP API 回归测试（含 `vpu-runtime/` 源码零泄漏、`vpu.ko` 无 DWARF、4 枚 CLI 无 `.symtab`/零业务路径/`$ORIGIN` RUNPATH 守卫、`kill_proc_tree()` 防自杀与 `run_cmd_tree()` 超时清理、`vpu-load.sh` 去耦合/`VPU_DEV_MODE` 与 `_dev_synced()` 三方设备号漂移检测、`-probesize 262144` 与 `+nobuffer` 回归守卫、空头 fMP4 拒绝守卫、`subfile,` 探测、`unset LD_PRELOAD`、`-map 0:v:0`、`bframes=0`、`/api/video-codec` 与 `/api/playback-source` HEVC 协商）。

## 2. 本地与 ARM64 回归测试

- `sentry-viewer.py` 嵌入式 JS 语法校验（`new vm.Script`）：**PASS**。
- `node tests/test_storage_ui.cjs`：**PASS**（覆盖拖拽横条手柄联动、0.1 GB 满容零浪费、超配额警示、一键预设、原子 U 盘切换、机身 8 GB 系统保留锁定、双存储双横条、定高零挤压槽位与无卡待机态）。
- `node tests/test_header_stability.cjs`：**PASS**。
- `python -B -m unittest tests.test_storage_resize tests.test_storage_api tests.test_storage_allocation tests.test_storage_card_standby tests.test_recording_management`：**56/56 全部通过**（含本次新增 5 项安全窗单测；全套 9 组 `107/107` 覆盖）。
- F50 真机 ARM64 Linux (`10.10.1.240`, Python 3.13.18 + BusyBox `ash`)：
  - `sh -n /opt/tesla-sentry/tsf-storage.sh /opt/tesla-sentry/tsf-maintenance.sh /etc/init.d/tsf-mount /etc/init.d/tesla-gadget /etc/init.d/tesla-live /etc/init.d/tesla-viewer`：**通过**；
  - `python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check`：`ok 26.0.55`（部署后已清理 `/opt/tesla-sentry/ota-src.json` 旧缓存，确认 `OTA_REPO=fxzma/SentryPod`）；
  - `prepare-card.discover_internal_storage()` 实机运行：精准识别当前 64G 普通版 F50（`device=/dev/loop0`, `emmc_gib=58.2`, `total_gib=31.6`, `free_gib=28.0`, `os_reserve_gib=8`, `edition=standard`, `eligible=false`）；
  - `python3 -B /opt/tesla-sentry/prepare-card.py --scan`：准确屏蔽机身 eMMC `/dev/mmcblk0`（`已保护`），准确识别外置 TF 卡 `/dev/mmcblk1`（`mounted_ready`）；
  - `tesla-live` 与 `tesla-viewer` 重启均正常常驻，`/api/ver` 返回 `{"v": "26.0.55"}`。

## 3. 真机与初始化向导页面实测验收

在独立临时桌面浏览器标签页（保持原生桌面窗口与系统缩放比，未调用 `emulate` / `resize_page`）完成验收后关闭临时标签页：

1. **F50 真机首页与「设置 → 存储分配」拖拽横条实测（`http://10.10.1.240:8080/`）**：
   - 顶部正常显示精简 **外置 TF 卡** 状态栏（绿点 + `/dev/mmcblk1p1 · 114.6 GB · ext4 · 挂载于 /mnt/mmc · UUID 8c7a44f6…` + **刷新卡状态** 按钮）；
   - 新版可视化拖拽横条正确识别 `114.6 GB` / 可分配 `113.4 GB`（无机身 8 GB 系统锁定），初始呈现 `U 盘 64 GB / 行车 35 GB / 哨兵与手动 4 GB / 预留 10.4 GB` 与 3 张等高联动卡片；归档策略全部使用 `.nt-switch` 胶囊开关，未改动时「重置」「应用分配」均置灰；
   - 真实鼠标将右侧手柄拖至尽头：`哨兵与手动保存` 精准达到 `14.4 GB`、`预留` 归零 `0.0 GB`（400 MB 零头 100% 可用），右端圆角完整、页面无横向滚动条，「应用分配」亮起并提示无损保存；
   - 真实鼠标向左拖动 U 盘手柄（`64 → 31 GB`）：`行车记录` 平滑扩展至 `68 GB`，`哨兵与手动` 保持 `14.4 GB`，动作按钮切换为红色「清空 U 盘并应用分配」；
   - 实测超配额红色告警（哨兵草稿设 `2 GB` 低于已用 `3.2 GB`）、一键预设（保持 U 盘不变且 0.0 GB 零浪费）、清空输入框校验报错、修改输入自动清除旧预设提示、点击「重置」恢复初始状态，以及浅色/深色双主题对比度；全程核验 `#storage-main-pool-head`（`录像归档所在存储`）在单卡模式下彻底隐藏、全流程 6 种交互状态切换下方板块 **0px 垂直位移**、无横向滚动条、控制台 0 报错（未改动真机线上配置）；
   - 真机只读验证 `storage_resize.probe_exfat_clean_state()` / `wait_for_clean_window()`：准确识别实车 MBR 分区偏移 `1048576`（1 MiB），在写盘期准确检出 `dirty=True (flags=2, age=0.01s)`，随后进入 55 秒干净窗时 `2.02s` 命中 `mode=clean_window (dirty=False, age=29.6s, recheck=True)`；浏览器同步验收车机 U 盘 `?` 提示与调容二次确认弹窗（「等待安全窗并应用」），取消后 0 写请求、0 报错。
2. **「设置 → 更新」OTA 源切换实测**：
   - 页面正确显示 `当前版本: v26.0.55`，点击 **检查更新** 后 `GET /api/ota/check?force=1` 返回 `200 OK`，可达镜像返回预期 `HTTP 404`（确认不再拉取上游 `baicyber/tesla-sentry-f50`），控制台 0 报错。
3. **初始化向导 — F50 256G 存储版实测（演示模式）**：
   - 第 2 步识别为 `F50 存储版 · 可分配 192 GiB（已扣留 8 GiB 系统保留空间）`，3 种存储模式均可选；
   - 选「仅机身内部存储」无需外置 TF 卡即可直接进入第 3 步并明确标注 8 GiB 系统保留；
   - 选「双存储按功能分工」完整展示 3 项功能（车机 U 盘 / 历史录像归档 / 转码缓存）切换开关，挂载演示 TF 卡进入第 3 步后准确渲染机身（含 8 GiB 系统保留）+ TF 卡（无系统保留限制）两张独立容量条，联动拖拽滑块与输入校验正常，控制台 0 报错。
4. **初始化向导 — F50 64G 普通版实测（演示模式）**：
   - 第 2 步识别为 `F50 普通版 · 仅安装程序本体`（`根分区总容量 31.6 GiB`），仅「仅外置 TF 卡」可选，「仅机身内部存储」与「双存储按功能分工」均正确置灰禁用并标注 `仅存储版可用`，控制台 0 报错。
5. **F50 真机「设置 → 视频编解码」、通用 VPU 组件验收与最终 12 模式加载速度对比（`http://10.10.1.240:8080/`）**：
   - **通用组件三项真机专项验收**：
     - 内核驱动抗强杀：10 次中途 `kill -9` 压测（`vpu_h264_enc`/`vpu_h265_enc`），`dma_buf_release_delta=0`、`reclaimed_events=18`、`ERESTARTSYS=0`、`afbcd_delta=0`，压测后编码 `328.1 fps` (H.264) / `434.9 fps` (H.265) 零错帧；
     - CLI 路径解耦与校验：`strings` 审计 4 枚 ELF 均 0 残留 `sentrypod`/`vpu-poc`，拆分目录 `bin/` + `../lib/` 与 `VPU_LIB_DIR` 覆写实测通过（编码 `311.2 fps`、解码 `351.5 fps` 零错）；8 组非法参数负例均返回 `rc=2`；空闲管道 `SIGTERM` 退出耗时 `15.8–66.3ms`；
     - 设备号同步恢复：人为将 `/opt/mu300/android/dev/vpu_enc0` 改写为错误次设备号 `10:99`（相对 sysfs `10:112`）及删除 `/dev/sprd_vsp` 后，`probe_vpu_status()` 均准确检出 `hw_available=False`，执行 `vpu-load.sh` / `probe_vpu_status(auto_load=True)` 自动重建回 `(10, 112)` / `(10, 110)` 并恢复 `hw_available=True`（运行路径 `/opt/vpu-runtime`）。
   - **最终 12 模式冷启动 HTTP 实时加载基准（`SentryClips/2026-11-30_01-19-33`，真实 `/api/playback-preview/part.mp4` 端到端，每组间隔降温至 ≤62°C）**：
     - 全程 12 组 **0 无效片 / 0 软解回退**、内核 `afbcd=0` / `erestartsys=0` / `dma_buf_warn=0`；尾段与短片段专项（`01-17-49` 4 路 `part=57..59`、`16-47-33-front part=57..59`、`16-48-33-front part=0..4`）**20/20** 返回 30–65 KB 有效 `moof` fMP4（耗时 `39–324ms`）；
     - `1-CAM 480p`（8s）：`hw/h264` 首片 `302ms` / 8s `1.17s` / CPU `23.1%` / 峰值 `61.5°C`；`hw/h265` 首片 `182ms` / 8s `1.22s` / CPU `20.5%` / 峰值 `58.1°C`；对比 `sw/h264` `262ms` / `1.31s` / CPU `38.4%` / 峰值 `71.3°C`、`sw/h265` `1155ms` / `6.86s` / 峰值 `73.0°C`；
     - `1-CAM 720p`（8s）：`hw/h264` 首片 `312ms` / 8s `1.61s` / 峰值 `67.8°C`；`hw/h265` 首片 `226ms` / 8s `1.31s` / 峰值 `68.2°C`；对比 `sw/h264` `265ms` / `1.76s` / 峰值 `71.1°C`、`sw/h265` `2657ms` / `14.39s` / 峰值 `75.4°C`；
     - `4-CAM 480p` 全览（4 路并发 × 4s）：`hw/h264` 4 路齐出 `1240ms`（首路 `314ms`）/ 4×4s `3.91s` / CPU `21.7%` / 峰值 `62.0°C`；`hw/h265` 4 路齐出 `1105ms`（首路 `296ms`）/ 4×4s `3.63s` / CPU `25.2%` / 峰值 `59.9°C`；对比 `sw/h264` 4 路齐出 `2401ms` / `5.33s` / CPU `32.7%` / 峰值 `71.2°C`、`sw/h265` 4 路齐出 `6280ms` / `20.19s` / 峰值 `75.6°C`。
   - **最终真机浏览器播放回归验收（原生桌面视口独立标签页）**：
     - 设置页「视频编解码」：`/api/video-codec` 返回 `chroot_dir: "/opt/vpu-runtime"`、`hw_available: true`；切换编码与点击检测驱动 Chrome Trace 实测 **`CLS: 0.00`**（0px 位移，最大 INP `37ms`）；
     - `hw + h264` 480p 单路 + 4 路全览跨集回归（`2026-11-30_01-19-33`）：单路跨 `01-17-49-front part=57..59`（`65,245 / 63,287 / 30,587 B`）无缝切入 `01-18-49` 推进 `+37.4s`（CPU `2.3–8.2%`、温度 `52.7–57.1°C`）；4 路全览跨 `01-18-49` 边界 4 画面清晰同步推进 `+32s`（切换峰值 CPU `23.6%` → 稳态 `1.0%`、温度 `53.4°C`），0 个 `769 B` 空头、0 循环重拉；
     - `hw + h265` 480p 尾段切入 4.8s 短片段回归（`2026-11-28_16-48-39`）：跨 `16-47-33-front part=57..59`（`49,854 B`）无缝播完 `16-48-33-front part=0..4`（`64,308 / 64,476 / 62,623 / 62,808 / 50,846 B`）直至 `65.15s / 65.18s` 干净收尾（CPU `3.6–5.7%`、温度 `51.5–53.4°C`），0 个 `841 B` 空头、0 卡死、每片严格 1 次 GET、0 控制台错误；
     - **代码复核 6 项修复后真机复验（默认 `hw + h265` + 裁剪后 `vpu.ko` 97.7 KB 与 4 枚无 `.symtab` CLI）**：
       - F50 专项压测：同 PGID 防自杀通过、`run_cmd_tree` 超时 0 孤儿子进程、`VPU_DEV_MODE=0666`/`0660` 实测通过、10 次中途 `SIGKILL` 压测后编码 `308.5 / 418.3 fps` 零错（内核 `afbcd=0 / ERESTARTSYS=0 / dma_buf_warn=0 / bug_oops=0`）、满 64 KB 阻塞 stdout 管道 `SIGTERM` `64.2–64.4ms` 干净返回 `rc=1`（正常解码 `357 / 717 fps`）、`-probesize 262144` 下实时 HTTP 480p / 720p 首片 `267–301ms`；
       - 真机桌面浏览器回归（独立标签页，验收完保持 `hw + h265` 并关闭临时标签页）：`2026-11-30_01-19-33` `前视` 480p（CPU `1.7–7.8%`、温度 `41.8–42.8°C`）、720p（CPU `4.1–7.4%`、温度 `41.9–43.0°C`，`part=40 = 116,467 B`）与 4 路 480p 全览（CPU `20.1–26.8%`、温度 `45.3–45.4°C`）均清晰流畅跨集；`2026-11-28_16-48-39` 尾段 `part=59`（`49,436 B`）无缝播完短片段 `part=0..4` 至 `65.15/65.18s`，0 空头、0 HTTP/MSE 报错；
       - F50 真机 OTA 硬解同步闭环验证：从 `/tmp` 无 `PYTHONPATH` 执行 `--ota-check` 返回 `ok`；自然识别 F50 5.4.254 + Android chroot；通过本地模拟镜像首次拉齐 `vpu-load.sh` + 全部 12 项 VPU 二进制（含 ELF 魔数校验与 `0755/0644` 赋权）、二次运行零重写幂等、执行拉回的 `vpu-load.sh` 返回 0；线上 `/api/video-codec?load=1` 返回 `hw + h265` 就绪；本地 targeted 31 项单测全部通过。
