# v26.0.42 真机与浏览器验收记录

- **验收日期**：2026-11-27
- **部署设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`/api/ver` 返回 `{"v": "26.0.42"}`，`sentry-viewer.py` SHA256 `24b035a9f3b6ff648bddafdd23c0123cc61e0ec6e5432dcc06dc4dbe34df21b9`
- **服务状态**：`tesla-viewer` 运行正常（`PID 19304`），未修改用户 `/opt/tesla-sentry/notify.json`、主题偏好与 `/opt/tesla-sentry/tesla-usb-start.sh`

## 1. 本地回归测试

- `python -B -m py_compile sentry-viewer.py`：通过
- 内联 `<script>` 语法校验（Node `vm.Script` 4 个脚本块）：通过
- Node 前端回归测试（9 套全通）：
  - `tests/test_header_stability.cjs`：PASS（新增，校验 `html.overlay-open` 保留 `overflow-y:auto; scrollbar-gutter:stable; overscroll-behavior:none;`、全屏下收起滚动槽、`.system-status strong` 保持固定 `var(--number-width)` 列宽、`closePlayer(true)` 切页跳过旧分类重绘与旧滚动恢复）
  - `tests/test_autoplay_recovery.cjs`：PASS
  - `tests/test_buffered_timeline.cjs`：PASS
  - `tests/test_date_picker.cjs`：PASS
  - `tests/test_gforce_hud.cjs`：PASS
  - `tests/test_overview_recovery.cjs`：PASS
  - `tests/test_playback_timeline.cjs`：PASS
  - `tests/test_preview_request_budget.cjs`：PASS
  - `tests/test_telemetry_state.cjs`：PASS
- `tests/test_pushplus_notify.py`：6/6 PASS

## 2. 真实设备 Edge 像素级零位移验收

截图归档目录：`D:\AI\F50\output\verify-26.0.42\`

| 验收项 | 视口与切换路径 | 实测像素坐标与结果 | 归档截图 |
|---|---|---|---|
| **桌面端顶栏像素锁死** | Desktop `1440×900`（`2442×1521` @ 1.7× DPI），`哨兵录像`（超屏高） → `实时预览`（全屏播放器） → `行车记录`（不满屏高） | 三图逐像素实测：`firstTabX = 617`、`lastTabX = 1255`、`gearRightX = 2355`、`whiteHeaderRightX = 2415`，**全程 0 物理像素位移**；CPU `5.2% → 39.5% → 4.9%` 与网速 `0.00 → 0.59 → 0.00 MB/s` 变化下顶栏完全静止；重复点击「实时预览」不重刷播放（`14:16:00 → 14:16:27` 连续推进） | `01-desktop-sentry.png`、`02-desktop-live.png`、`03-desktop-drive.png` |
| **手机端顶栏像素锁死** | Mobile `390×844`（`780×1688` @ 2× DPI），`哨兵录像` → `实时预览`（四路） → `行车记录` | 三图逐像素实测：`activeUnderlineMaxY = 263`、`statusRightX = 639`，**全程 0 物理像素位移**；温度 `47.8 → 70.0 → 49.5°C`、CPU `4.4 → 37.3 → 2.6%`、网速 `0.00 → 0.62 → 0.00 MB/s` 均无抖动 | `04-mobile-sentry.png`、`05-mobile-live.png`、`06-mobile-drive.png` |
| **手机端行车播放回归** | Mobile `390×844`，点开最新行程 `07:38:00–08:14:19`（`前视`） | `缓冲中…` 消失、`#ppbtn="暂停"`、G-Force HUD 正常显示，进度流畅推进 `07:38:21 → 07:38:37` | `07-mobile-drive-play.png` |
