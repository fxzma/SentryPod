# v26.0.44 真机验收记录

- **验收日期**：2026-11-27
- **部署设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`/api/ver` 返回 `{"v": "26.0.44"}`
  - `image_media.py` SHA256：`29ed38cc4657081819c603f155423c7ce8739996788499e2d74b27c688a13b7a`
  - `sentry-viewer.py` SHA256：`c7a6637747754a052bbdc508aa7ec2c263bd2befd4ea3bc535162d06a83b10d2`

## 1. 本地回归测试

- `python -B -m py_compile image_media.py sentry-viewer.py`：通过
- 内联 `<script>` 语法校验（Node `vm.Script` 4 个脚本块）：通过
- `tests/test_pushplus_notify.py`：9/9 PASS（新增 `test_usb_direct_push_fires_immediately_without_videos_or_delay`、`test_usb_direct_still_honors_delay_when_feishu_is_enabled`、`test_scan_event_metas_returns_none_when_image_missing`）
- `tests/test_storage_api.py`：9/9 PASS；全套 10 份 Node 前端单测全通

## 2. F50 真机实测与用户验收

- **扫描耗时实测**：直接调用 `ImageIndex('/mnt/mmc/tesla-sentry/teslacam.img').scan_event_metas(('SentryClips','SavedClips'))` 实测冷扫描 `16.60 ms`、热缓存 `15.21 ms`。
- **实车事件直读秒推**：在 `archive_sentry: false` 状态下，服务重启 5 秒后自动从 U 盘镜像识别 `SentryClips/2026-11-27_14-53-41` 并成功下发至微信（`notify-state.json` 记录 `ok: true, msg: "已推送到微信 (PushPlus)"`），同时正确静默标记超 6 小时的历史事件 `2026-11-26_21-18-52` 未误推。
- **用户确认**：用户已在真机完成验收确认无问题。
