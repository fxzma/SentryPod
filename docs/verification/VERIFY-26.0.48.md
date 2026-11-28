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

## 2. F50 实机部署与验收

- **部署与服务核对**：已通过 `D:/AI/F50/scripts/f50_local_ssh.py` 将 `image_media.py` 与 `sentry-viewer.py` 原子更新至 `/opt/tesla-sentry/` 并重启 `tesla-live` / `tesla-viewer`（不中断 USB 导出）：
  - `sha256sum` 与本地源码完全一致；
  - `python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check` 返回 `ok 26.0.48`；
  - `GET /api/ver` 返回 `200 {"v": "26.0.48"}`，`tesla-live` 与 `tesla-viewer` 均为 `running`，USB `lun.0/file` 保持绑定 `/mnt/mmc/tesla-sentry/teslacam.img`。
- **U 盘 exFAT 直读 `thumb.png` 与签名封面接口鉴权边界**：
  - 实机直扫 48 条车机 U 盘哨兵事件耗时 `95.6 ms`，最新事件 `SentryClips/2026-11-28_16-48-39` 命中 `has_thumb=True`，`get_event_thumb()` 直接返回完整 PNG（`23,514 B`）；
  - 无 Cookie 场景实测：伪造签名请求 `/api/notify/thumb/...` 返回 `403`；合法 HMAC-SHA256 签名请求 `HEAD` 返回 `200`（`image/png`）、`GET` 返回 `200`（`23,514 B` 合法 PNG）；原 `/thumb/` 接口保持 `401` 登录保护。
- **实机 Bark 带图测试推送**：
  - 核验 Bark 载荷携带签名 `image`（`/api/notify/thumb/SentryClips/2026-11-28_16-48-39/trigger.png`）且正文已不含「已录 x 路画面」；
  - 实发 Bark 测试通知成功送达（耗时 `0.52 s`，返回 `已推送到 Bark (iOS)`）。
- **实机 Chrome 真实页面核验（`http://10.10.1.240:8080/`，`1280×860`）**：
  - 首页「哨兵录像」52 条记录（含当日 46 条）及缩略图全部正常加载，「设置 → 更新」显示 `当前版本 v26.0.48`；
  - 「设置 → 推送」PushPlus / Bark / 飞书三通道卡片布局与敏感字段遮罩正常（`/api/notify` 仅返回 `has_*` 布尔标记）；全程 **0 JS 错误、0 警告、0 失败请求**。
