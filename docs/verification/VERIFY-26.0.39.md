# 26.0.39 验收记录

- **验收日期**：2026-11-27
- **验收设备**：F50 真机（`http://10.10.1.240:8080`，`root@10.10.1.240`）
- **已部署文件**：
  - `/opt/tesla-sentry/sentry-viewer.py`（`v26.0.39`，SHA256 `6f611d6cb18fad14532d42a8f7d287f0738aff9c89b5d0202e86393112631e25`）
  - 服务进程 `/etc/init.d/tesla-viewer` 重启后正常运行（`GET /api/ver` 返回 `{"v": "26.0.39"}`），用户已保存的 `/opt/tesla-sentry/notify.json` 未被改动。

## 1. 本机自动化测试

- `python -B -m py_compile sentry-viewer.py`：通过。
- `python -B -m unittest -v`（7 个测试套件，含更新后的 [test_pushplus_notify.py](../tests/test_pushplus_notify.py) 断言 `CAM_NUM[5]=="左前翼"`、`CAM_NUM[6]=="右前翼"` 与 `target="_blank"` 链接）：**53/53 通过**。
- Node 全部 4 项前端测试及全页内联 JS 语法校验：**全部通过**。

## 2. 真实浏览器双端验收（Edge 桌面 `1440×900` + 手机 `390×844`）

首轮实测发现 `.row` 并非全局 flex 容器导致「填入当前地址」按钮折行；改为显式 `display:flex;gap:8px;align-items:stretch` 与 `#nt-url` `width:auto` 重新部署后复验通过：

- **桌面 `1440×900`**：
  - `GET /api/ver` 返回 `{"v": "26.0.39"}`，`GET /api/notify` 脱敏无明文 Token；
  - 打开「设置 → 推送」时 `#nt-url` 自动预填 `http://10.10.1.240:8080`（明文可编辑），与「填入当前地址」同行等高（`1008.5×36px` 与 `103.14×36px`）；
  - `微信推送（PushPlus）` 自动展开并显示 `Token ••••••••••` 脱敏占位。
- **手机 `390×844`**：`#nt-url` 与「填入当前地址」同行等高（`225.43×44px` 与 `103.14×44px`），零溢出裁切。
- **播放回归**：`行车记录` Trip 1 流畅推进 `+11.80s`（`2.00s → 13.80s`），遥测与悬浮 G-Force HUD 正常，全程 **0 JS 控制台错误**。

## 3. 归档截图

验证截图已归档至本机 `D:/AI/F50/output/verify-26.0.39/`：
- `desktop-notify-urlfill.png`（桌面 `1440×900` 自动预填与同行按钮）
- `mobile-notify-urlfill.png`（手机 `390×844` 自动预填与同行等高按钮）
