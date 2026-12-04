# 工程改动与真机验收记录 — 未发布（基于 26.4.5）

- **日期**：2026-12-04
- **验收设备**：F50（`10.10.1.240:8080`）

## 改动摘要

1. **修复 360P 多路切进度窗口抖动**（`web/js/10-library.js`、`web/js/50-export-controls.js`）
   - 新增 `normalizeVideoRatio()` 与会话级 `lastPlayerRatio` 缓存：将 360P 16 字节对齐分辨率（`480×352`，高宽比 `0.7333`）归一化至标准 4:3（`0.75`），并容忍同会话内 `±0.025` 对齐微差（兼容 HW4 `1448×938` ↔ 360P `480×304`）；`closePlayer()` 时复位 `lastPlayerRatio = 0.75`。
   - 消除重建 `<video>` 时 `videoWidth` 由 `0 → 480` 引发的 `0.75 ↔ 0.7333` 高度/宽度回弹。

2. **播放容器紧凑贴合画面比例（方案 2A，去黑边）**（`web/js/10-library.js`、`web/css/20-themes-storage.css`）
   - `layoutPlayer()` 改为读取 `.pscroll` 内宽（扣除水平 padding 并受 `.vwrap` `max-width: 1200px` 约束），避免重复调用出现递减反馈；按真实 `cols / rows / colGaps / rowGaps / ratio` 计算 `rowHeight` 与 `idealWidth`：
     - 非全屏常规桌面/移动竖屏：收紧 `#vwrap` 宽度至 `Math.min(width, idealWidth)`，单路与四路保持同一外框尺度，彻底消除左右黑边与中缝黑沟，同时保持下方 `.transport` 控制栏稳定零偏移。
     - 全屏 / 展开沉浸模式：`#vwrap` 保持 100% 纯黑画布，收紧 `#vgrid` 宽度并居中，消除全屏四路列间大黑缝。
     - 手机横屏双栏布局（`orientation:landscape and max-height:550px`）：清空内联宽度交回 CSS 2 列网格。
   - `.player .vcell video` 与 `canvas.hold` 配合精确比例容器使用 `object-fit: cover`，消除 360P 微小对齐黑线且 480P/720P/原画 0% 裁切。

3. **渐进式首帧即显 + 统一舞台级缓冲提示**（`web/index.html`、`web/js/20-player-engines.js`、`web/js/30-player-ui.js`、`web/js/50-export-controls.js`、`web/css/20-themes-storage.css`、`web/css/30-fullscreen-hud.css`）
   - 保留 `#vgrid.curtain` 与 `syncOverview()` 同步起播契约；将 CSS 遮罩细化为 `.player .vgrid.curtain .vcell video:not([data-frame-ready="1"]) { opacity:0; }`，通过 `markCellFrameState()` 在各路解码首帧到达时立即 `160ms` 淡出微压暗（`brightness(.86)`）的冻结尾帧 `canvas.hold`，冷启动无尾帧时展示低对比度深色骨架扫光（`.vcell.is-cold`）。
   - 在 `#vwrap` 内新增舞台级顶部 `2px` 细流光进度条 `#vload-bar`（`280ms` 静默缓冲后淡入，命中缓存零闪烁）与底部居中半透明毛玻璃胶囊 `#vload-pill`（`750ms` 延迟显现，多路渐进解码时显示 `同步画面 x/N`，底部居中避开各路左上角镜头标签及四角 G 值悬浮表）。
   - 多路隐藏单格重复 `.cload.buffering` 灰框；单路复用 `.vgrid.one .cload.buffering` 统一样式并保持 `visibility` 延迟契约与错误重试覆盖层完整；补充 `@media (prefers-reduced-motion: reduce)` 降级规则。

## 测试与真机验证

- **构建与静态检查**：`python -B scripts/build-web.py --check --check-js` 通过。
- **Node.js 前端回归**：全部 **14 组** `.cjs` 单元测试通过（含新增 `tests/test_player_stage_ux.cjs`，覆盖 360P 比例归一化、桌面 1/4/6 路与全屏/横屏手机 `layoutPlayer` 幂等性与 0px 抖动、首帧即显及统一缓冲状态机）。
- **Python 单元测试**：`test_homepage_perf.py`、`test_architecture_hardening.py`、`test_video_codec.py` 共 **36 tests OK**。
- **F50 真机桌面浏览器验收**（`http://10.10.1.240:8080`，原生桌面窗口，无 `emulate`/`resize_page`，DriveClips 4 路录像 `2026-12-04 15:49:00–15:55:31`）：
  - **360P 四路切进度防抖**：连续两次跳转时间点（`15:52:15`、`15:54:16`），视频容器与下方控制栏 **0px 抖动**。
  - **去黑边验证**：4 路全览与 1 路前视均紧贴 4:3 画面边缘呈现，左右与列间大黑边彻底消失，仅保留约 `3px` 细分隔线。
  - **缓冲体验验证**：无 4 路重复灰框；初版验收发现顶部居中状态胶囊右侧轻微压到右上格「后视」角标，已随即调整至底部居中（常规 `bottom: 12px`、全屏 `bottom: 112px` / 静止 `18px`）并重编同步至 F50 验证 CSS 生效（`static/app.css` SHA-256 `e913850793a3`）。
  - **全屏与控制台**：全屏切换及 `Esc` 恢复正常，应用 JS 控制台 0 报错、API/静态请求 0 个 4xx/5xx。
