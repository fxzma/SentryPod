# 版本验收记录：未发布（自 26.3.0 起）

- **日期**：2026-12-03
- **变更主题**：在线预览切片缓存冷热分层改造——瞬时 1s 切片移入内存 `tmpfs`（`/tmp/tsf-preview-cache`）+ O(1) 内存 `OrderedDict` LRU + 零冗余硬解 `init.mp4` + 启动温和清理 TF 卡遗留预览碎片
- **交付模式**：日常内部迭代（本地提交断点，不占正式版本号、不推送 GitHub、不打 `.run` 安装包）

## 1. 问题背景与实测定位
- 实机审计 F50（`10.10.1.240`）`/mnt/mmc/tesla-sentry/cache/res-cache` 共堆积 **29,411** 个文件（总计约 `1.7 GB`）：其中 1s 预览切片 `.m4s` 约 2.6 万余个（均值 ~60 KB）、冗余单片段 `sentry-6-<clip>-init.mp4` 约 1,600 个，而真正需要跨重启保留的持久大文件仅 **35 个**（9 个全局共享硬解 `sentry-6-init-hw-*.mp4` + 26 个整片预热 MP4，共 `71.71 MB`）。
- 大量随机小文件既造成 TF 卡频繁擦写与目录项膨胀，也使 `res_cleanup()` 全目录 `scandir`+`stat` 在 2.9 万文件规模下耗时偏长并干扰播放 I/O。
- F50 内存实测 `MemTotal = 1,473 MB`、`MemAvailable ≈ 840 MB`，`/tmp` 为 `737 MB` `tmpfs`（空闲 ~670 MB），完全具备在 RAM 中承载瞬时预览切片的充裕余量。

## 2. 工程改动清单（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)）
- **冷热目录分层与平台隔离**：
  - 新增 `PREVIEW_CACHE_DIR`（`TSF_PREVIEW_CACHE_DIR`）、`PREVIEW_CACHE_MAX_MB`（`TSF_PREVIEW_RAM_MB`，默认 `160 MB`）、`PREVIEW_CACHE_LOW_MB` 与 `_tmpfs_preview_eligible()` / `preview_cache_dir()` / `_preview_using_ram()` / `_ensure_preview_cache_dir()`；
  - 在 POSIX 设备、`/tmp` 为可写 `tmpfs`（总容量 ≥256 MB）且 `RES_DIR` 位于持久存储（非 `/tmp`、`/var/tmp`）时，瞬时 1s 预览切片（`.m4s`/`.ts`/软解单文件 `init.mp4` 及转码临时文件）统一写入 `/tmp/tsf-preview-cache`；Windows 与临时目录单测自动回退 `RES_DIR`，兼容所有既有测试；
  - 持久化产物（全局共享硬解 `sentry-6-init-hw-*.mp4`、整片预热 `<md5>.mp4`、`push-*.mp4`、`wm-*.ass`）继续保存在 TF 卡 `RES_DIR`；同步加固 `_evict_res_cache_for_space()` 避免误删 `sentry-6-init-hw-*.mp4`。
- **O(1) 内存 LRU 账本与自适应内存让路**：
  - 新增 `_PREVIEW_LRU`（`OrderedDict`）与 `_preview_lru_seed()` / `_preview_lru_record()` / `_preview_lru_touch()` / `_preview_lru_remove()` / `_preview_lru_trim()` / `_preview_lru_evict_fraction()`：启动/切换目录一次性建账并清理陈旧 `.tmp`/`.pub-*`/`.m3u8`，写入按 O(1) 记录并淘汰最旧切片（`os.unlink` 在锁外执行），命中即时刷新 MRU，遇 `ENOSPC` 自动半量应急淘汰并重试；
  - `_preview_cache_budget_bytes()`（2 秒缓存）按 `MemAvailable` 与 `/tmp` 剩余空间在 `160 / 96 / 53 / 24 MB` 间自适应收缩；并在 `preview_memory_available()`、`_hw_preview_slots()`（4 路 320 MB 门限）及多路合成/导出启动内存门限前主动收缩 RAM 预览缓存，确保不挤占系统与导出内存；
  - `preview_part()`、`_kick_preview_prestart()` 与 `/api/playback-preview/warm-next` 统一接入 `_ensure_preview_cache_dir()`；RAM 模式下 `preview_part()` 不再触发 TF 卡 `schedule_res_cleanup()` 全目录扫描。
- **消除硬解冗余单片段 `init.mp4`**：
  - `_encode_preview_parts()` `publish()` 在硬解模式成功保存或已命中 `_get_shared_init()` 时跳过写入冗余单文件 `sentry-6-<clip>-init.mp4`，直接唤醒等待中的 `preview_init()` 请求。
- **旧版 TF 卡碎片温和后台迁移清理**：
  - 新增 `_is_legacy_preview_disk_file()`、`_purge_legacy_disk_preview_parts()` 与 `_start_legacy_preview_purge()`（服务启动 8s 后与 `_apply_runtime_card_paths()` 挂卡后单次触发），每删除 32 个旧碎片休眠 15 ms，检测到 `MEDIA_ACTIVE / USER_TRANS / _part_running` 活跃时暂停让路，严格保留 `sentry-6-init-hw-*.mp4`、整片预热 MP4、`push-*.mp4` 与 `wm-*.ass`。
- **单元测试补充**：
  - [tests/test_video_codec.py](../../tests/test_video_codec.py) 新增 `test_preview_ram_cache_tiering_lru_and_legacy_purge`，覆盖 `tmpfs` 自动判定与单测隔离、HW 零磁盘 `.m4s`/零冗余 `init.mp4`/零 `schedule_res_cleanup()`、SW 单文件 `init.mp4` 落 RAM、O(1) LRU/MRU 淘汰与重启建账、低内存自适应预算、旧碎片清理保留规则。

## 3. 本地回归与 F50 真机验收
- **本地全量回归**：
  - `python -B -m py_compile sentry-viewer.py` 通过；
  - Python 核心回归 **80/80** 通过（含 `test_video_codec`、`test_orig_faststart`、`test_http_keepalive`、`test_clip_continuity`、`test_homepage_perf`、`test_sentry_resume`、`test_export_regressions`、`test_watermark_speed`）；
  - 前端 Node 回归 **13/13** 全部通过。
- **F50 真机部署与实测（`10.10.1.240`，`PID 13930`，`--ota-check = ok 26.3.0`）**：
  - **旧碎片迁移清理**：`/mnt/mmc/tesla-sentry/cache/res-cache` 在 12 秒温和节流扫描内由 **29,411** 文件降至 **35** 文件（`71.71 MB`：`shared_init=9`、`whole_mp4=26`、`legacy_m4s=0`、`clip_init=0`），`/mnt/mmc` 可用空间由 **`16.7G` 升至 `18.4G`（释放 `1.7 GB`）**；
  - **真机硬解与缓存路由验证**：`preview_cache_dir() == "/tmp/tsf-preview-cache"`、`budget_mb == 160.0`；实机回放（含真实用户四路播放）写入 `/tmp/tsf-preview-cache` 共 **213** 个 `.m4s`（`12.99 MB`，`clip_init=0`），TF 卡 `RES_DIR` 新增文件为 **`0`**；`preview_init` 耗时 `4.16 ms`（719 B），冷切片 `vpu_transcode` 耗时 `234.4 ms`（69,396 B），内存热命中 **`1.15 ms`**；`_PREVIEW_LRU` 账本（`213` 项、`13,303,754 B`）与目录实际占用精确一致；
  - **系统内存余量**：验证后 `MemAvailable = 843,172 kB`（`823 MB`），`/tmp` 占用仅 `11%`（剩余 `653.7M`）。
