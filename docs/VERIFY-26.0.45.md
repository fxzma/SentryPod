# v26.0.45 真机验收记录

- **验收日期**：2026-11-27
- **部署设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`/api/ver` 返回 `{"v": "26.0.45"}`
  - `sentry-viewer.py` SHA256：`e596e9227bbfb81fda25902ec445ef49e37fe5e3bd0593406f88f0b2fcb2148c`

## 1. 本地回归测试

- `python -B -m py_compile sentry-viewer.py`：通过
- 全量 4 块内联 `<script>` 语法校验（Node `vm.Script`，主脚本 256,337 字节）：全部通过
- `tests/test_pushplus_notify.py`：13/13 PASS（新增 `test_bark_targets_parsing_and_normalization`、`test_bark_payload_levels_group_and_deeplink`、`test_bark_send_multi_device_and_three_channel_broadcast`、`test_notify_status_masks_bark_url_and_usb_direct_fires_immediately`）
- `tests/test_storage_api.py`：9/9 PASS；全套 10 份 Node 前端单测全通

## 2. F50 真机实发验证

- **配置合并与脱敏校验**：在保留 F50 现有微信 PushPlus 配置的前提下，将 Bark 推送配置写入本机 `0600` 权限的 `/opt/tesla-sentry/notify.json`；`/api/notify` 返回 `bark_enabled: true`、`bark_ready: true`、`has_bark_url: true`、`bark_group: "哨兵监控"`、`bark_level: "timeSensitive"`，且严格不包含原始 `bark_url` 或 `pushplus_token`。
- **真实 Bark 推送测试**：针对车机 U 盘最新实车事件 `SentryClips/2026-11-27_14-53-41` 触发 `channel="bark"` 单通道测试，经 TLS 1.2 POST `https://api.day.app/<device_key>` 返回 HTTP 200 / `code=200`（`ok: true, msg: "已推送到 Bark (iOS)"`，耗时 `1406 ms`）。

## 3. 真实页面双端验收（无播放改动，按规范免播放回归）

- **桌面端（`1280×900`）**：
  - 打开「设置 → 推送」，独立的「Bark 推送（iOS）」卡片位于「微信推送（PushPlus）」与「飞书推送」之间；
  - 推送地址输入框为 `type="password"`，默认脱敏占位显示 `推送地址 / Key ••••••••••`，点右上角「显示」切换为 `推送地址 / Key 已保存, 留空表示不修改` 且始终不回显明文 Key；
  - 消息分组显示 `哨兵监控`，提醒级别 5 档选项完整，开关勾选/取消可正常展开/折叠字段区，「发送 Bark 测试」按钮对齐无溢出；
  - 「设置 → 存储分配 → 哨兵录像」文案同步更新为 `微信 / Bark 推送仍直读 U 盘即时触发，仅不后台预热`，换行整洁无裁切；
  - 控制台错误：0。
- **移动端（`390×844`）**：
  - 表单宽度 `366.29px <= 390px`，零横向溢出，输入框、下拉框与「发送 Bark 测试」按钮（44px 触控高度）排版完整；控制台错误：0。
- **验收截图归档**：`D:/AI/F50/output/verify-26.0.45/`（`desktop-notify-bark.png`、`mobile-notify-bark.png`、`desktop-storage-policy.png`）。
