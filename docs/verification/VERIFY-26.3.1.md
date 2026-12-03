# 版本验收记录：26.3.1

- **日期**：2026-12-03
- **变更主题**：在线预览切片内存 `tmpfs` 冷热分层与 O(1) LRU + `/api/timeline` 预热规格直达与状态轮询让路 + 视频性能与温控四档模式（A55 小核亲和调度 + 方案 A 设置页）
- **交付模式**：正式对外发布（`v26.3.1` tag + GitHub Release + `dist/sentrypod-26.3.1.run`）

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

---

## 4. 全链路协同优化：`/api/timeline` 预热与规格直达 + 起播窗口状态轮询让路

### 4.1 工程改动清单（[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)、[tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)）
- **机制 1：`/api/timeline?gaps=0` 顺带下发多画质 `preview_spec` 与 `prewarm` 预热标记**
  - 实机审计发现全量 `SentryClips + SavedClips` 868 个文件中仅 5 个（`0.6%`）有整片 `480p` 预热缓存，其余 `99.4%` 每次打开/切换片段均会触发 4 次串行 `/api/playback-source`（白等 `100~350 ms` 并占用 4/6 浏览器连接槽）。
  - 后端新增 `_attach_timeline_preview_hints(events, cat, client_hevc)`，仅在 `gaps=0` 时单次扫描 `RES_DIR`（35 文件）并直接复用 `IMAGE_INDEX.list_category()` 内存目录项（避免对镜像内 44 个文件重复触发 `verify_entry()` 磁盘校验，将 `SentryClips` 标记耗时由 `173.9 ms` 降至 **`4.74 ms`**），同时仅在 `prev_codec == pref_codec` 时下发 `prewarm=["480p"]`，杜绝对非 HEVC 浏览器误推 H.265 整片。
  - 前端 `fetchTimeline()` 携带 `hevc=1` 并以返回的多画质 `mimes` 预填 `_partsSpecCache`；`readySource()` 命中 `file.prewarm` + 有效 `_partsSpecCache` 时直接走 `?q=480p&exact=1`（已预热）或直启 `index.m3u8` 切片流（未预热），实现零 `/api/playback-source` 探针，并在设置页切换编解码清空 `_partsSpecCache` 后自动回退探针保证一致；`prepareNext()` 的 `warm-next` 同步兼容多画质 `_partsSpecCache`。
- **机制 2：起播/跳转窗口 `/api/system-status` 轮询让路**
  - 新增 `isPlaybackStartupBusy()`，在 `refreshSystemStatus()` 检测到 `overviewPosition !== null` 或活跃健康视频处于 `positioning / startBuffer / readyState < 2` 时延后 `600 ms`（设置 `2500 ms` 最长保底上限防状态栏停更），确保起播瞬间 6 条浏览器连接优先服务视频首帧。
- **单元测试补充**：
  - [tests/test_video_codec.py](../../tests/test_video_codec.py) 新增 `test_timeline_preview_spec_and_prewarm_hints`（覆盖 `hevc=1` 预热命中/未命中、`hevc=0` 防 H.265 误推与 `gaps=1` 跳过）；
  - [tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs) 新增第 16、17 组用例（覆盖 `fetchTimeline` + `readySource` 零探针、多画质切换、清缓存回退与 `refreshSystemStatus` 600ms 避让及 2.5s 保底上限）。

### 4.2 本地回归与 F50 真机改前/改后实测（`10.10.1.240`，`PID 14640`）
- **本地回归**：4 块内嵌 `<script>` `node --check` 通过；Python 回归 **88/88** 通过；前端 Node 回归 **13/13** 全部通过。
- **F50 单事件标记实测**：`SavedClips`（44 文件，3 路预热）`hints = 11.12 ms`、`SentryClips`（44 文件镜像直读）`hints = 4.74 ms`、`RecentClips` `hints = 0.56 ms`。
- **F50 真实连续操作被动抓包对比（1,749 请求 / 170.4s，覆盖 7 次事件打开、1,020 片 `480P` + 145 片原画）**：
  - `/api/playback-source`：**69 次 → `0` 次（-100%）**；7/7 次 `/api/timeline?gaps=0&hevc=1` 中位 `41.7 ms`（max `85.2 ms`）；
  - `/api/playback-preview/index.m3u8`：143/143 全 `200`，p95 `328 ms`、max `387 ms`（改前 max `1,590 ms`）；
  - `/api/playback-preview/part.m4s`：1,019/1,020 成功（`99.9%`），`503` 从 12 次降至仅 1 次，中位 `204.9 ms`；
  - `/api/playback-preview/init.mp4`：全程仅 1 次（`18.8 ms`），其余浏览器本地永久缓存 `0 ms` 命中；
  - `/api/live/demand`：中位由 `24.7 ms` 降至 **`4.3 ms`**；`/api/system-status` 在 36 次四路起播爆发中仅 5 次落入 `0.05~0.8s` 窗口；
  - 内存预览缓存峰值承接 **2,145 片（`130.0 MB`）**，TF 卡 `res-cache` 全程锁定 **35 个文件（`0` 新增）**、`iowait = 0.0%`，剩余可用内存 `671 MB`。

---

## 5. 视频性能与温控四档模式及大小核亲和调度（方案 A）

### 5.1 工程改动清单（[vpu_codec.py](../../vpu_codec.py)、[sentry-viewer.py](../../sentry-viewer.py)、[tests/test_video_codec.py](../../tests/test_video_codec.py)）
- **多档配置与向后兼容接口**：
  - `vpu_codec.py` 新增 `POWER_PROFILES = ("performance", "balanced", "cool")`、`DEFAULT_POWER_PROFILE = "balanced"` 与 `normalize_power_profile()`，`get_codec_status()` 增补 `"profile"` 字段，保持既有 `mode` / `codec` / `effective_mode` 100% 向后兼容；
  - `sentry-viewer.py` 在 `load_settings()`、`/api/settings` 与 `video_codec_set(mode=None, codec=None, profile=None)`（`POST /api/video-codec`）中支持 `video_power_profile` 持久化与 400 非法参数拦截（仅传 `profile` 时自动隐含 `mode="hw"`）。
- **动态大小核拓扑识别与亲和调度**：
  - 新增 `_little_cores()`（缓存读取 `/sys/devices/system/cpu/cpu*/cpu_capacity`，在展锐 T760 识别 `[0, 1, 2, 3]`，对称多核或非 Linux 平台自动返回 `[]` 回退全核调度）；
  - 新增 `_hw_preview_affinity(quality, profile, hetero_hybrid, hyb_slot)` 与 `run_variant(..., hw_affinity=None)`；在 `preview_part()` 中记录 `stream["profile"]` 与去重分配的 `stream["hyb_slot"]`（0/1）：
    - `cool`（温度最低）：`_can_hetero_hybrid_offload()` 与 `_should_use_hybrid_pulse()` 返回 `False`，4 路全走纯 `vpu_transcode` 且 `360p/480p` 固定小核 `0-3`；
    - `balanced`（均衡推荐，默认）：2 路 `vpu_transcode` 固定小核 `0-3`，2 路混合解码使用 `threads="2"` 分绑互斥小核对 `0-1` 与 `2-3`，4 颗 A76 大核（`4-7`）全程零唤醒；
    - `performance`（性能最强）：2 路 `vpu_transcode` + 2 路 `threads="1"` 全核浮点混合调度（`0-7`）；`balanced` / `performance` 在 SoC ≥65°C（回滞 <62°C）时自动回退纯 4 路硬解；
    - `get_variant()` 后台整片硬解预热同样遵循 `_hw_preview_affinity()`，在 `balanced`/`cool` 下锁定小核。
- **设置页方案 A 四档分段控件与 Zero Layout Shift**：
  - `#tab-video` 将原两档「解码与转码引擎」升级为单行四档分段按钮（`性能最强` / `均衡（推荐）` / `温度最低` / `纯软解`，`≤480px` 窄屏自动 2×2 网格不裁字）；
  - `#vc-mode-desc` 锁定定高槽位（`height: 38px; line-height: 19px`，窄屏 `57px`），切换四档动态刷新说明、状态徽章与生效引擎信息时下方卡片 0px 跳动。
- **单元测试补充**：
  - [tests/test_video_codec.py](../../tests/test_video_codec.py) 新增 `test_video_power_profile_api_and_ui_layout` 与 `test_power_profile_scheduler_and_little_core_affinity`，覆盖 API 持久化与 400 校验、UI 四按钮断言、三档调度与 `cpu_capacity` 拓扑解析及 `run_variant` `taskset` 传参。

### 5.2 本地回归与 F50 真机验收（`10.10.1.240`）
- **本地回归**：`py_compile` 通过；5 段内嵌 `<script>` `node --check` 通过；Python 单测 **90/90** 通过；Node 单测 **13/13** 全绿。
- **F50 真机三档实测（四路 480P H.265 冷起播 6 秒，`_little_cores() == [0, 1, 2, 3]`）**：
  - `cool`：4× `vpu_transcode`（`Cpus_allowed_list = 0-3`）、0× `ffmpeg`，`p0_max = 917 ms`、`6s_max = 4,055 ms`，温度 `47.0 → 51.8°C`（`+4.8°C`）；
  - `balanced`（默认）：2× `vpu_transcode`（`0-3`）+ 2 路混合（`('0-1', -threads 2)` & `('2-3', -threads 2)`，A76 大核零占用），`p0_max = 834 ms`、`6s_max = 3,224 ms`，温度 `46.6 → 54.9°C`（`+8.3°C`）；
  - `performance`：2× `vpu_transcode`（`0-7`）+ 2 路混合（`('0-7', -threads 1)`），`p0_max = 612 ms`、`6s_max = 2,326 ms`，温度 `51.3 → 67.3°C`（`+16.0°C`）。
- **真机桌面浏览器冒烟（`http://10.10.1.240:8080`，独立新标签页原分辨率）**：
  - 设置页默认激活 `均衡（推荐）` / 徽章 `均衡推荐`，四档依次切换正常落盘并还原，下方 `#vc-codec-seg` / `#vc-status` / `#vc-refresh` **0px 垂直偏移**；
  - 默认均衡模式下打开最新哨兵事件并切至四路全览，前/后/左/右四画面正常出画并流畅推进（机身 `47.8°C`、CPU `3.3%`），SentryPod 控制台报错 **0**。
