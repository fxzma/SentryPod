# v26.0.48 验收记录

- **日期**：2026-11-28
- **目标设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`APP_VERSION = "26.0.48"`
  - `sentry-viewer.py` SHA256：`c80f027db50ed118feab4c11e86ad15b0cbc814872dac786e51057d9ebfded04`
  - `image_media.py` SHA256：`ee98067b924ae0a016f9ef5e91f753d013098ae09542b2780e5f9bee2338fb08`

## 1. 本地回归测试

- `python -B -m py_compile sentry-viewer.py image_media.py`：通过
- CI 全量 Python 回归测试（15 个套件，**181/181 PASS**）：
  - `tests/test_exfat_partitions.py`：23/23 PASS
  - `tests/test_partition_mounts.py`：9/9 PASS
  - `tests/test_install_f50.py`：19/19 PASS
  - `tests/test_ffmpeg_system.py`：13/13 PASS
  - `tests/test_deploy_layer1.py`：6/6 PASS
  - `tests/test_setup_wizard.py`：9/9 PASS
  - `tests/test_pushplus_notify.py`：14/14 PASS（覆盖移除「已录 x 路画面 / 片段」字段、Bark 签名 `image` URL、开启登录密码 `AUTH_ON=True` 下 `/api/notify/thumb/...` 200/HEAD/403 鉴权边界、U 盘直读 `thumb.png` 与缺失时 JPEG 回退、PushPlus 仅 `https://` 嵌图）
  - `tests/test_export_regressions.py`：13/13 PASS
  - `tests/test_sentry_resume.py`：14/14 PASS
  - `tests/test_drive_trips.py`：7/7 PASS
  - `tests/test_drive_retention.py`：15/15 PASS
  - `tests/test_clip_continuity.py`：13/13 PASS
  - `tests/test_storage_allocation.py`：7/7 PASS
  - `tests/test_storage_resize.py`：10/10 PASS
  - `tests/test_storage_api.py`：9/9 PASS
- `tests/test_image_media.py` 新增 `test_scan_event_metas_and_get_event_thumb_before_mp4_ready`：PASS（验证 exFAT 镜像在 MP4 未落盘时 `scan_event_metas()` 标记 `has_thumb=True` 且 `get_event_thumb()` 直读返回完整 `thumb.png`）
- Node 前端回归测试（**13/13 PASS**）：全部 `tests/*.cjs` 通过。

## 2. F50 实机部署说明

- 本机测试 `http://10.10.1.240:8080/api/ver` 连通正常（当前设备运行 `26.0.47`），但免密 SSH 登录 `root@10.10.1.240` 返回 `Permission denied (publickey,password)`，待配置 SSH 密钥或由设备端拉取升级后完成真机 Bark 锁屏出图确认。
