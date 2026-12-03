# v26.4.1 工程改动与真机验收记录

> 正式版本：`26.4.1`（基于 `26.4.0`）  
> 验证设备：`root@10.10.1.240`（F50 实机，`http://10.10.1.240:8080`）  
> 验证日期：`2026-12-04`

---

## 一、工程改动明细（6 项架构与稳定性加固）

1. **消除 eMMC 闪存空写磨损与状态路径分脑**（`sentry-viewer.py`）
   - `notify_scan()` 对比持久化前后的规范化 JSON 快照，状态无变化时不再调用 `_nstate_save()`；`_nstate_save()` 改为线程唯一临时文件 + `fsync` + `os.replace` + `sync_directory`。
   - `LIVE_LOG` / `LIVE_STATE` 改为优先读取 `TSF_LIVE_LOG` / `TSF_LIVE_STATE`（回落 `TSF_LOG_DIR` / `os.path.dirname(IMG)`），消除与 `tesla-live-sync.py` 的路径分脑。

2. **修复 26.4.0 双区直读下的飞书推视频与上传限流**（`sentry-viewer.py`）
   - `_feishu_push_one()` 调用 `_pick_clip(cat, name, allow_image=True)`；`_make_push_video()` 兼容 `ImageEntry`（`IMAGE_INDEX.get_event_meta`、`fp.cache_id`、`ffmpeg_input_for(fp)`、线程唯一临时文件名）。
   - `POST /api/push/upload` 支持纯镜像直读事件，并将上传临时文件落盘至 `RES_DIR`（非 `/tmp` tmpfs，文件名含线程 ID）。
   - `_read_upload(max_bytes=...)` 支持按路由在读取请求体前硬拦截超限上传，对皮肤 / Logo / 音频接口强制 3 MB 读取上限。

3. **修复存储格式化自锁、慢卡自愈不可达与锁定配额边界**（`sentry-viewer.py`, `scripts/tsf-maintenance.sh`, `openwrt/init.d/tesla-setup`）
   - `usb_detach(allow_busy=False)` 允许 `_stop_storage_services_for_format()` 在 `storage_busy()` 为真时正常卸载并释放 `MNT`/`LOOPDEV`；`storage_card_format()` 在 POSIX 下重试获取 `TSF_USB_LOCK`，失败即拒绝格式化而非无锁强跑。
   - `scripts/tsf-maintenance.sh` 的 `usb` 分支在外置卡尚未挂载时不再提前 `exit 1`，确保 `usb-selfheal.sh` 中的 `remount_card_if_needed()` 在新装机 cron 路径下可达；`audio` 分支继续严格校验存储就绪。
   - `openwrt/init.d/tesla-setup` 移除 `[ -f /etc/tesla-sentry.conf ] && return 0`，保留 `[ -f /opt/tesla-sentry/installation.json ] && return 0`，修复 `.apk` 旧版设备迁移向导无法启动的问题。
   - `recording_action()` / `DriveArchive.rotate()` / `roll_archive_total()` / `storage_apply()` / `storage_start_resize()` 补齐跨全分类（含 `DriveClips` 与行程自动续锁）的 `locked_bytes` 上限校验与缩容保护。

4. **修复前端复用 `<video>` 监听失效、模块导入顺序、`HEAD` 误转码与温控基线串扰**（`sentry-viewer.py`）
   - `mountCell()` 无论 `reused` 与否均刷新 `v._renderId = generation`，5 个 `addEventListener` 回调统一检查 `v._renderId !== renderId`，修复单摄↔四摄复用后监听静默失效。
   - `_load_conf()` 移至 `import storage_allocation/storage_resize/exfat_volume/image_media/vpu_codec` 之前，确保 `/etc/tesla-sentry.conf` 中 `TSF_*` 变量对 `vpu_codec` 生效。
   - `_export_variant(fp, quality, allow_transcode=True)` 在 `HEAD /dl` 与 `HEAD /api/export/` 调用时传入 `allow_transcode=False`，仅命中缓存或直接返回 `503`，杜绝 `HEAD` 触发同步转码。
   - `preview_cores()` 改用独立 `_sw_thermal_value` 追踪温升速率，避免被 `hw_thermal_tier()` / `hybrid_burst_allowed()` 覆写；`run_variant()` 在 POSIX 真机传感器可用时即使 `wanted is None` 也尊重硬温控停机。

5. **补齐 CI 全量发现、修复漂移测试并新增回归套件**（`.github/workflows/verify.yml`, `tests/test_image_media.py`, `tests/install_shell_linux.py`, `tests/test_architecture_hardening.py`）
   - `verify.yml` 由硬编码 15 文件改为自动发现全部非浏览器 `tests/test_*.py`（含 `test_ota_history.py` 全段内嵌 JS `node --check`），并增加 `build-openwrt-apk.py --stage-only` 冒烟。
   - 修复 `tests/test_image_media.py` 中 2 处因 faststart（`X-TSF-FastStart: 1`）与 D-Hold 车速判定演进导致的旧断言漂移。
   - 新增 `tests/test_architecture_hardening.py` 覆盖上述 6 项修复，并在 `tests/install_shell_linux.py` 新增 `tsf-maintenance.sh usb` 慢卡放行测试。

6. **OTA 安全加固、`.resize-state` 断电自愈与 USB 平台锁统一**（`sentry-viewer.py`, `storage_resize.py`, `scripts/tesla-sync.sh`, `scripts/update-ota-manifest.py`）
   - `ota_apply()` 新增 `_OTA_APPLY_LOCK` 互斥、`_update_window_ok()` 校验 `storage_busy() or usb_attached`、`usign` Ed25519 验签（`_ota_verify_manifest_sig`）与 `files_sha256` 逐文件校验、配套组件先下载暂存到 `.ota-stage.*` 再跑 `PYTHONPATH=<stage>:<here>` 自检，随后原子切换并打包备份旧版主程序与 sidecar 至 `.ota-backup-bundle`；`ota_rollback()` 同步还原主程序与配套组件；新增 `scripts/update-ota-manifest.py` 供发版刷新哈希与签名。
   - `storage_resize.py` 新增 `recover_interrupted_resize()`（按断电阶段无损清理残留或回滚有效备份，损坏时拒绝误删）并在 `sentry-viewer.py` 启动排他锁下自动执行；`wait_for_clean_window()` 改为结合 `monotonic` 观测写入与时钟偏移标记免疫 NTP 跳变；`_platform_usb_rebind_lock()` 增加陈旧 PID 清理。
   - `_gadget_rebind()` 与 `scripts/tesla-sync.sh` 统一持有 `MU300_USB_LOCK` 并清空 `lun.0/file`（保持 NCM/ADB 在线并防 watchdog 双写 exFAT），`tesla-sync.sh` 增加 `trap` 与 `umount` 返回码保护；同步修复 `reclaim_ghost_allocations()` 对不可变 `tuple` 赋值 `fat[c] = 0` 的 `TypeError`。

---

## 二、测试与真机验收结果

- **本地单元测试**：全量 **28/28** 非浏览器 Python 测试套件 + **13/13** JS（`.cjs`）测试套件 = **41/41 全部通过**（含 `test_architecture_hardening.py`、`test_image_media.py`、`test_partition_mounts.py`、`test_usb_no_empty_eject.py`、`test_ota_history.py` 全段 JS 语法检查）。
- **F50 实机部署与后端自检**（`10.10.1.240`）：
  - `sh -n` 校验 `tsf-maintenance.sh`、`tesla-sync.sh`、`tesla-setup` 通过；`python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check` 返回 `ok 26.4.0`。
  - `notify-state.json` 空闲 7 秒 `st_mtime` 保持完全不变（`1796336307.56 -> 1796336307.56`，零写入）。
  - `/api/live` 返回 `running: True`，正确读取 `/mnt/mmc/tesla-sentry/live-state.json` 最新状态。
  - `HEAD /api/export/SentryClips/2026-12-03_06-56-38?q=360p` 在 **19 ms** 内返回 `503`（零转码）。
  - 实机 `usign -G/-S/-V` 签名/篡改拒绝实测通过。
- **F50 真机桌面浏览器轻量冒烟**（真实桌面视口、独立新标签页）：
  - 录像列表与四路视频正常加载出画；单摄（`右前翼` / `前视`）↔ 四路全览（`全览`）复用切换 + 时间线拖动跳转流畅恢复播放，控制台 **0 报错**，临时标签页已关闭。
