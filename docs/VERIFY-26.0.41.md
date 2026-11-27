# v26.0.41 真机与浏览器验收记录

- **验收日期**：2026-11-27
- **部署设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`/api/ver` 返回 `{"v": "26.0.41"}`，`sentry-viewer.py` SHA256 `e2b58d6a6f7c8e97b851efa79b3165169d8b29b574da70a2d0d58e931ec987cb`
- **服务状态**：`tesla-viewer` 运行正常（`PID 15341`），未改动用户 `/opt/tesla-sentry/notify.json`、主题偏好与 `/opt/tesla-sentry/tesla-usb-start.sh`

## 1. 本地回归测试

- `python -B -m py_compile sentry-viewer.py`：通过
- 内联 `<script>` 语法校验（Node `vm.Script` 4 个脚本块）：通过
- Node 前端回归测试（8 套全通）：
  - `tests/test_date_picker.cjs`：PASS（新增，覆盖 `#dpick-modal` 打开与月历渲染、有录像日期圆点标注、未来日期与下月按钮禁用、跨月切换与上限钳制、重开回显选中态、「全部日期/今天」快捷操作以及 `.library-filters .filters` `-webkit-mask-image:none` 校验）
  - `tests/test_autoplay_recovery.cjs`：PASS
  - `tests/test_buffered_timeline.cjs`：PASS
  - `tests/test_gforce_hud.cjs`：PASS
  - `tests/test_overview_recovery.cjs`：PASS
  - `tests/test_playback_timeline.cjs`：PASS
  - `tests/test_preview_request_budget.cjs`：PASS
  - `tests/test_telemetry_state.cjs`：PASS
- `tests/test_pushplus_notify.py`：6/6 PASS

## 2. 真实设备 Edge 浏览器验收（0 JS 错误）

截图归档目录：`D:\AI\F50\output\verify-26.0.41\`

| 验收项 | 视口与交互 | 验证结果 | 归档截图 |
|---|---|---|---|
| **手机端打开内置日历** | Mobile `390×844`（触控），`哨兵录像` 下拉点击 `选择日期…` | `#dpick-modal` 立即弹出 `2026年11月`；`20 / 24 / 25 / 26` 下方清晰显示录像强调色圆点，今日 `27` 描边高亮，`28..30` 与 `›` 下月按钮禁用；`‹` 可翻至 `2026年10月` 再翻回 | `01-mobile-cal-open.png` |
| **手机端选日筛选与重置** | 点击日历中 `25` 日，随后再次打开并点「全部日期」 | 弹窗关闭，下拉框切换为 `2026/11/25 · 2`，列表精准过滤为 `11月25日 2 条` 并显示「重置」，下拉框右侧箭头无渐隐淡出；重开日历 `25` 高亮选中，点「全部日期」恢复 5 条事件并隐藏「重置」 | `02-mobile-cal-filtered.png` |
| **桌面端日历弹窗与 `Esc` 关闭** | Desktop `1440×900`，点击 `选择日期…` 后按 `Escape` | 日历弹窗居中弹出，阴影与遮罩层次清晰，按 `Esc` 立即关闭 | `03-desktop-cal-open.png` |
| **播放器播放回归** | Desktop `1440×900`，打开 `2026-11-25_12-52-28`（`左前翼`） | `缓冲中…` 消失、`#ppbtn="暂停"`，进度顺畅推进 `12:51:33` → `12:51:46`，全程 0 控制台错误 | `04-desktop-playback-ok.png` |
