# 26.0.37 验收记录

- **验收日期**：2026-11-27
- **验收设备**：F50 真机（`http://10.10.1.240:8080`，`root@10.10.1.240`）
- **已部署文件**：
  - `/opt/tesla-sentry/sentry-viewer.py`（`v26.0.37`，SHA256 `c291c3b8ab8cc6f1b582139c2640e8f715f54b9fb506ba479e317036ed087b90`）
  - 服务进程 `/etc/init.d/tesla-viewer` 重启后正常运行（`GET /api/ver` 返回 `{"v": "26.0.37"}`），用户设备原有 `/opt/tesla-sentry/notify.json` 未被改动。

## 1. 本机自动化测试

- `python -B -m py_compile sentry-viewer.py`：通过。
- `python -B -m unittest -v`（7 个测试套件，含新增 [test_wxpusher_notify.py](../tests/test_wxpusher_notify.py) 6 项用例）：**53/53 通过**，覆盖：
  - 旧版仅含飞书配置的 `notify.json` 自动迁移 `feishu_enabled=True` 且 `wxpusher_enabled=False`；
  - `UID` 与 `Topic ID` 多分隔符解析、HTML 特殊字符转义与 `/?ev=SentryClips/...` 深度链接生成；
  - 仅开启 WxPusher 时的推送成功判定、接收人级错误捕获及 `notify_scan()` 自动触发；
  - 微信与飞书双通道并行发送互不阻塞；
  - `notify_status()` 对 `wxpusher_token` 严格脱敏。
- Node 全部 4 项前端回归测试（`test_gforce_hud.cjs`、`test_telemetry_state.cjs`、`test_playback_timeline.cjs`、`test_buffered_timeline.cjs`）及整页内联 `<script>` `vm.Script` 语法检查：**全部通过**。

## 2. 真实浏览器双端验收（Edge 桌面 `1440×900` + 手机 `390×844`）

- **版本与接口安全**：强刷 `http://10.10.1.240:8080`，`GET /api/ver` 返回 `{"v": "26.0.37"}`；`GET /api/notify` 正确返回 `wxpusher_enabled`、`wxpusher_ready`、`has_wxpusher_token`、`feishu_enabled`、`feishu_ready`，且不含明文 `wxpusher_token`。
- **「设置 → 推送」桌面 `1440×900` 交互**：
  - 开启「微信推送（WxPusher）」平滑展开 `AppToken`、`接收用户 UID`、`主题 Topic ID`、获取引导说明与紧凑型「发送微信测试」按钮（`111.14×36px`，未拉满整行）；
  - 截图安全遮罩开启时，空白 `#nt-wp-uids` 可直接输入（已验证输入 `"UID_test"` 并清空）；
  - 点击「发送微信测试」正确发送 `POST /api/notify/test`（`{"channel":"wxpusher"}`），并在 `#nt-msg` 清晰提示未配置说明，不改动已存配置；
  - 开启「飞书推送」可正常展开原有飞书表单及紧凑型「发送飞书测试」按钮（`111.14×36px`），关闭后恢复折叠。
- **「设置 → 推送」手机 `390×844` 适配**：纵向排布整齐、输入框与说明文字清晰可读、零横向溢出与按钮裁切。
- **播放回归**：打开 `行车记录` Trip 1（`07:38:00–08:14:19`）流畅推进 `+11.95s`（`2.65s → 14.60s`），顶栏遥测条与高通透 G-Force 悬浮 HUD 正常显示；设置与播放全流程 **0 新引入 JS 错误**。

## 3. 归档截图

验证截图已归档至本机 `D:/AI/F50/output/verify-26.0.37/`：
- `desktop-notify-wxpusher.png`（桌面 `1440×900` 设置 → 推送展开 WxPusher 与测试反馈）
- `mobile-notify-wxpusher.png`（手机 `390×844` 设置 → 推送展开 WxPusher 适配态）
