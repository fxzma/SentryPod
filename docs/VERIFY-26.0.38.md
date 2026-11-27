# 26.0.38 验收记录

- **验收日期**：2026-11-27
- **验收设备**：F50 真机（`http://10.10.1.240:8080`，`root@10.10.1.240`）
- **已部署文件**：
  - `/opt/tesla-sentry/sentry-viewer.py`（`v26.0.38`，SHA256 `231aaf4141a2bb62ed16b42f8bc4ee5c85000cadb0b90c904895cff6ce1b1c97`）
  - 服务进程 `/etc/init.d/tesla-viewer` 重启后正常运行（`GET /api/ver` 返回 `{"v": "26.0.38"}`），用户设备原有 `/opt/tesla-sentry/notify.json` 未被改动。

## 1. 本机自动化测试

- 静态校验：`sentry-viewer.py` 中已无任何残留 `wxpusher` 引用，`py_compile` 通过。
- `python -B -m unittest -v`（7 个测试套件，含新增 [test_pushplus_notify.py](../tests/test_pushplus_notify.py) 6 项用例）：**53/53 通过**，覆盖：
  - 旧版仅含飞书配置的 `notify.json` 自动迁移 `feishu_enabled=True` 且 `pushplus_enabled=False`；
  - PushPlus `title` 含触发原因、`template="html"`、`channel="wechat"`、HTML 转义、可选 `topic` 省略及 `/?ev=SentryClips/...` 链接生成；
  - 仅开启 PushPlus 时的成功推送（`code=200`）与 `code=905` 未实名中文错误直译；
  - 微信与飞书双通道并行发送互不阻塞；
  - `notify_status()` 对 `pushplus_token` 严格脱敏与 `notify_scan()` 自动触发。
- Node 全部 4 项前端回归测试及整页内联 `<script>` 语法检查：**全部通过**。

## 2. 真实浏览器双端验收（Edge 桌面 `1440×900` + 手机 `390×844`）

- **版本与接口安全**：强刷 `http://10.10.1.240:8080`，`GET /api/ver` 返回 `{"v": "26.0.38"}`；`GET /api/notify` 正确返回 `pushplus_enabled`、`pushplus_ready`、`has_pushplus_token`、`pushplus_topic`、`feishu_enabled`、`feishu_ready`，无明文 `pushplus_token` 且无残留 `wxpusher_*` 字段。
- **「设置 → 推送」桌面 `1440×900` 与手机 `390×844` 交互**：
  - 开启「微信推送（PushPlus）」平滑展开 `Token`、`群组编码 topic`、`pushplus.plus` 获取引导与紧凑型「发送微信测试」按钮（`111.14×36px`）；
  - 截图安全遮罩开启时，空白 `#nt-pp-topic` 可直接输入并清空；
  - 点击「发送微信测试」正确发送 `POST /api/notify/test`（`{"channel":"pushplus"}`），在 `#nt-msg` 清晰提示 `❌ 微信 (PushPlus) 未配置: 请先填写 Token`；
  - 手机 `390×844` 排布整齐无溢出与裁切。
- **播放回归**：打开 `行车记录` Trip 1（`07:38:00–08:14:19`）流畅推进 `+14.55s`（`1.65s → 16.20s`），顶栏遥测与高通透 G-Force 悬浮 HUD 正常渲染；全程 **0 应用 JS 控制台错误**。

## 3. 归档截图

验证截图已归档至本机 `D:/AI/F50/output/verify-26.0.38/`：
- `desktop-notify-pushplus.png`（桌面 `1440×900` 设置 → 推送展开 PushPlus 与测试反馈）
- `mobile-notify-pushplus.png`（手机 `390×844` 设置 → 推送展开 PushPlus 适配态）
