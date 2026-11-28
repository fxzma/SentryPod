# v26.0.49 真机验收记录

- **验收日期**：2026-11-28
- **部署设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`/api/ver` 返回 `{"v": "26.0.49"}`
  - `sentry-viewer.py` SHA256：`6d7b01f893ade6390ddd87f13b6c70c5c91657a7ccb0ef4501e91f3092636c5e`

## 1. 本地回归测试

- `python -B -m py_compile sentry-viewer.py`：通过
- `tests/test_pushplus_notify.py`：**15/15 PASS**（覆盖原片高清 JPEG 优先于 `thumb.png`、`thumb_file()` `scale=min(iw\,1280):-2` 与 `q=4` 独立缓存键、新事件强刷 `IMAGE_INDEX.refresh(force=True)` 重试升级为高清图、原片缺失回落 `thumb.png`、`.jpg`/`.png` 兼容及 403/401 鉴权边界）
- `tests/test_setup_wizard.py`（9/9 PASS）、`tests/test_export_regressions.py`（13/13 PASS）均通过。

## 2. F50 实机部署与真机验收

- **部署核对**：原子部署 `sentry-viewer.py` 至 `/opt/tesla-sentry/` 并重启 `tesla-viewer`（不中断 USB 导出），`sha256sum` 一致，`--ota-check` 返回 `ok 26.0.49`，`/api/ver` 返回 `{"v": "26.0.49"}`，`tesla-live` 与 `tesla-viewer` 运行正常。
- **高清触发图实测**：
  - 签名路径 `/api/notify/thumb/SentryClips/2026-11-28_16-48-39/trigger.jpg`：
    - 首次冷抽：`HTTP 200`、`Content-Type: image/jpeg`、实际分辨率 **`1280×960`**、体积 **`103.7 KB`（106,152 B）**、耗时 **`176 ms`**；
    - 二次缓存命中：`HTTP 200`、耗时 **`4.6 ms`**；
    - `HEAD` 返回 `200`，伪造签名返回 `403`。
  - 实发高清 Bark 测试推送成功送达（耗时 **`0.58 s`**，返回 `已推送到 Bark (iOS)`）。
- **实机 Chrome 页面验收（`http://10.10.1.240:8080/`，`1280×860`）**：
  - 「设置 → 更新」显示 `当前版本 v26.0.49`；首页哨兵列表 52 条及全部 `/thumb/` 缩略图（17/17）返回 `200 OK`；
  - 「设置 → 推送」三通道卡片与脱敏遮罩显示正常；全部 79 个网络请求均 `200/204`，**0 JS 错误、0 警告**。
