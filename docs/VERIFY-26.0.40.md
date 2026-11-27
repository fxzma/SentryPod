# v26.0.40 真机与浏览器验收记录

- **验收日期**：2026-11-27
- **部署设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`/api/ver` 返回 `{"v": "26.0.40"}`，`/api/ota/check` 返回 `"current": "26.0.40"`，`sentry-viewer.py` SHA256 `bc8c4bdbc10e6f69f7ed25fce7b65946d1ecfe43d34155745c48359a1f3bff5f`
- **服务状态**：`tesla-viewer` 运行正常（`PID 18360`），未修改用户 `/opt/tesla-sentry/notify.json` 与 `/opt/tesla-sentry/tesla-usb-start.sh`

## 1. 本地回归测试

- `python -B -m py_compile sentry-viewer.py`：通过
- 内联 `<script>` 语法校验（Node `vm.Script` 4 个脚本块）：通过
- Node 前端回归测试（7 套全通）：
  - `tests/test_autoplay_recovery.cjs`：PASS（新增 8 组用例覆盖 `makeVideo()` HTML 属性、`parts` 模式 `NotAllowedError` 清理 `缓冲中…`、微信 `MicroMessenger` 挂起 `play()` Promise 经 `WeixinJSBridge.invoke('getNetworkType')` 自动解锁、严格禁用自动播放下优雅降级至 `▶ 轻触播放`、Slow 4G `networkState === 2` 防误触发、`AbortError` 恢复、`readyState === 1` 破冰、单路/四路 `playAll()` 同步手势保留与 `releaseVideo()` 计时器清理）
  - `tests/test_buffered_timeline.cjs`：PASS
  - `tests/test_gforce_hud.cjs`：PASS
  - `tests/test_overview_recovery.cjs`：PASS
  - `tests/test_playback_timeline.cjs`：PASS
  - `tests/test_preview_request_budget.cjs`：PASS
  - `tests/test_telemetry_state.cjs`：PASS
- Python 相关单测：`tests/test_pushplus_notify.py` 6/6 PASS；全量 Python 单测中仅 `tests/test_image_media.py` 存在 `v26.0.35` 遗留的既有合成夹具失败项（与本次前端修改无关）。

## 2. 真实设备 Edge 浏览器验收（0 应用 JS 错误）

截图归档目录：`D:\AI\F50\output\verify-26.0.40\`

| 验收项 | 场景与测试地址 | 验证结果 | 归档截图 |
|---|---|---|---|
| **Test 1：修复 `parts` 模式 `NotAllowedError` 残留 `缓冲中…`** | Mobile `390×844` 触控，模拟严格自动播放拦截，直达 `?ev=SentryClips/2026-11-26_21-18-52`（`480p` `parts` 模式） | `part=31..33` `[200]`，自动暂停（`#ppbtn="播放"`）并弹出 `▶ 轻触播放`，**右下角 `缓冲中…` 彻底清除**（对比 `v26.0.39` 修复确认）；单击 `▶ 轻触播放` 后立即流畅推进 `21:18:06` → `21:18:27` | `01-parts-notallowed-mask.png`、`02-parts-notallowed-playing.png` |
| **Test 2A：模拟 iOS 微信挂起 `play()` Promise 降级** | Mobile `390×844` + `MicroMessenger/8.0.54` UA，`play()` 返回永不 settle 的 Promise，直达 `?ev=SentryClips/2026-11-25_12-52-28` | 看门狗自动接管：清除 `缓冲中…`、暂停并显示 `▶ 轻触播放`（不再死锁）；单点后立即流畅播放 `12:51:23` → `12:51:41` | `03-wechat-hang-fallback.png`、`04-wechat-hang-recovered.png` |
| **Test 2B：模拟微信 `WeixinJSBridge` 零点击自动解锁** | Mobile `390×844` + `MicroMessenger/8.0.54` UA，提供 `WeixinJSBridge.invoke('getNetworkType')` 解锁，直达 `?ev=SentryClips/2026-11-25_12-52-28` | **全程 0 点击**：自动调用 `WeixinJSBridge` 解锁起播，`缓冲中…` 消失、`#startmask` 未弹出，播放顺畅推进 `12:51:23` → `12:51:41` | `05-wechat-bridge-autoplay.png` |
| **Test 3：桌面深链与 `行车记录` 四路 `全览` 回归** | Desktop `1440×900` 直达 `?ev=SentryClips/2026-11-25_12-52-28` 及最新行程 `07:38:00–08:14:19` 四路 `全览` | `左前翼` 直达自动播放至 `12:51:47`；四路 `全览`（前视/后视/左前翼/右前翼）+ 遥测条 + G-Force HUD 同步流畅推进 `07:38:31` → `07:38:45`，无残留 `缓冲中…`，0 应用 JS 错误 | `06-desktop-deeplink.png`、`07-desktop-drive-overview.png` |
