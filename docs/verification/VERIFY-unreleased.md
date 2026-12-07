# 工程改动与真机验收（未发布）

## 1. 修复通过 USB 网卡访问切换「USB 调试」开关时的网络瞬断误报

### 改动清单
- **`web/js/70-notify-codec-adb.js`** & **`static/app.js`**：
  - 新增 `adbWaitReconnect(targetOn, maxWaitMs=12000, intervalMs=800)`：当 `POST /api/system/adb` 因重绑 USB Gadget 控制器引起 `usb0` 网卡短暂断连、导致 `fetch()` 抛出 `TypeError: Failed to fetch` 时，页面不再直接弹回开关并报失败，而是显示「USB 正在重连，正在确认切换结果…」，通过带超时的 `GET /api/system/adb` 轮询直至网络恢复，依据设备实际返回状态渲染并给出准确结果提示。
  - 重新运行 `scripts/build-web.py` 生成 `static/app.js`（`449,550 B`，SHA-256 前缀 `ad53b77b6d66`）。
- **`tests/test_usb_adb_and_boot_opt.py`**：
  - 新增 Node `vm` 回归用例 `test_adb_toggle_recovers_after_usb_network_disconnect`，模拟 `POST /api/system/adb` 与首次重连探测均抛 `TypeError('Failed to fetch')` 后再次探测恢复的场景，验证开关状态与提示均准确收敛。

### 验证结果
- `python -B scripts/build-web.py --check --check-js` 全部 6 个前端静态资源校验通过；
- `tests/test_usb_adb_and_boot_opt.py` **5 / 5 通过**；全部 **15 / 15** 个 `tests/*.cjs` 前端单测通过；
- F50 真机部署验收（`192.168.77.1`）：原子更新 `/opt/tesla-sentry/static/app.js`，落盘 SHA-256 100% 匹配，`/etc/init.d/tesla-viewer restart` 后服务运行正常，HTTP 直连 `GET /static/app.js`（`200`，`449,550 B`）校验包含 `adbWaitReconnect` 且 SHA-256 一致。

---

## 2. 强化「设置 → USB 调试」开关掉盘风险二次确认

### 改动清单
- **`web/js/70-notify-codec-adb.js`** & **`static/app.js`**：
  - 将 `adbToggle()` 的 `uiConfirm` 弹窗升级为高风险红色确认（`danger: true`）并增加强制勾选护栏 `checkText`（「我已确认当前未在行车/哨兵录制，知晓切换会导致车机短暂掉盘重连」），未勾选前确认按钮保持禁用，并明确提示可能中断正在进行的车机写入。
  - 重新构建 `static/app.js`（`449,811 B`，SHA-256 前缀 `7662429343e3`）。
- **`tests/test_usb_adb_and_boot_opt.py`**：
  - 在 `test_adb_toggle_recovers_after_usb_network_disconnect` 中补充校验 `uiConfirm` 必须传入 `danger: true` 且 `checkText` 包含掉盘风险提示。

### 验证结果
- `python -B scripts/build-web.py --check --check-js` 全部 6 项静态校验通过；`tests/test_usb_adb_and_boot_opt.py` **5 / 5 通过**；
- `192.168.77.1` 真机部署验收：原子更新 `/opt/tesla-sentry/static/app.js` 并重启 `tesla-viewer`，HTTP 直连 `/static/app.js`（`200`，`449,811 B`，SHA-256 `7662429343e3`）100% 一致。
