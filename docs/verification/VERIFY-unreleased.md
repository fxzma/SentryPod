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
     - 手机横屏双栏布局（`orientation:landscape and max-height:550px`）：先清零内联宽度读取左侧列宽，再按真实 4:3 比例收紧 `#vwrap` 并垂直居中（`align-self: center`），彻底修复此前 `object-fit: cover` 在手机横屏下上下裁切约 32% 的问题。
   - `.player .vcell video` 与 `canvas.hold` 配合精确比例容器使用 `object-fit: cover`，消除 360P 微小对齐黑线且 480P/720P/原画 0% 裁切。

3. **渐进式首帧即显 + 统一舞台级缓冲提示**（`web/index.html`、`web/js/20-player-engines.js`、`web/js/30-player-ui.js`、`web/js/50-export-controls.js`、`web/css/20-themes-storage.css`、`web/css/30-fullscreen-hud.css`）
   - 保留 `#vgrid.curtain` 与 `syncOverview()` 同步起播契约；将 CSS 遮罩细化为 `.player .vgrid.curtain .vcell video:not([data-frame-ready="1"]) { opacity:0; }`，通过 `markCellFrameState()` 在各路解码首帧到达时立即 `160ms` 淡出微压暗（`brightness(.86)`）的冻结尾帧 `canvas.hold`，冷启动无尾帧时展示低对比度深色骨架扫光（`.vcell.is-cold`）。
   - 在 `#vwrap` 内新增舞台级顶部 `2px` 细流光进度条 `#vload-bar`（`280ms` 静默缓冲后淡入，命中缓存零闪烁）与底部居中半透明毛玻璃胶囊 `#vload-pill`（`750ms` 延迟显现，多路渐进解码时显示 `同步画面 x/N`，底部居中避开各路左上角镜头标签及四角 G 值悬浮表）。
   - 多路隐藏单格重复 `.cload.buffering` 灰框；单路复用 `.vgrid.one .cload.buffering` 统一样式并保持 `visibility` 延迟契约与错误重试覆盖层完整；补充 `@media (prefers-reduced-motion: reduce)` 降级规则。

4. **点击画面直接切换单路/宫格 + 取消固定 `#cambar` + 手机端播放时收起全局导航栏**（`web/index.html`、`web/js/20-player-engines.js`、`web/js/30-player-ui.js`、`web/js/40-telemetry-live.js`、`web/js/50-export-controls.js`、`web/css/20-themes-storage.css`、`web/css/30-fullscreen-hud.css`）
   - 移除 `.ptop` 内固定占高的 `#cambar` 切换按钮栏；在 `#vwrap` 右上角新增 0 占高半透明胶囊 `#cam-all-pill`（单路且多镜头时显示 `4路全览` / `6路全览`，G 值悬浮表处于右上角 `data-pos="tr"` 时自动左移避让，全屏静止 `.fs-idle` 时自动淡出）。
   - 默认视角策略：`SentryClips` 保持优先打开触发报警镜头（`triggerCam(ev)`），其余分类与 `startLivePreview()` 统一默认打开 `front` 前视单路。
   - 交互与防误触：四/六宫格单击任意格放大该路（`zoom-in`），单路单击画面或 `#cam-all-pill` 退回四/六宫格（`zoom-out`）；移除 `#vgrid` 双击全屏避免与单击切视图冲突；通过 `shouldIgnoreStageToggleClick()` 屏蔽内部按钮/G 值表点击以及全屏 `.fs-idle` 态首次轻触唤出控制条（`bumpFullscreenControls(true)` 后 `450ms` 保护窗，桌面鼠标 `pointermove` 唤出不受限）。
   - 手机竖屏/横屏（`max-width:999px` 或 `orientation:landscape and max-height:550px`）进入 `body.watching` 时自动隐藏 `.app-header`（`--overlay-top` 由既有 `ResizeObserver` 与 CSS `top:0; height:100dvh` 同步归零，退出播放立即恢复），并保留顶部安全区 `env(safe-area-inset-top)`。
   - 同步在根目录及仓库 `AGENTS.md` 补充省流量验收规范（纯前端布局/交互改动默认单测+接口校验，真机看排版须首帧立即暂停且低清）。

## 测试与真机验证

- **构建与静态检查**：`python -B scripts/build-web.py --check --check-js` 通过（`static/index.html` `2c8633de0d58`、`static/app.css` `387cb8944091`、`static/app.js` `de16eba9cf0b`）。
- **Node.js 前端回归**：全部 **14 组** `.cjs` 单元测试通过（含 `tests/test_player_stage_ux.cjs` 覆盖 360P 比例归一化、桌面 1/4/6 路与全屏/横屏手机 `layoutPlayer` 0% 裁切与幂等性、首帧即显与缓冲状态机、`#cam-all-pill` 显隐、实时预览默认前视、全屏 `.fs-idle` 首次轻触保护；同步更新 `tests/test_playback_timeline.cjs` 的实时预览默认镜头断言）。
- **Python 单元测试**：`test_homepage_perf.py`、`test_architecture_hardening.py`、`test_video_codec.py` 全部通过。
- **F50 真机部署与验收**（`http://10.10.1.240:8080`，已 SHA-256 校验落盘并重启服务）：
  - **第一轮（360P 防抖 / 去黑边 / 缓冲体验）**：360P 四路连续切进度 **0px 抖动**；4 路与 1 路紧贴 4:3 边缘无大黑边；状态胶囊已调整至底部居中避开右上格「后视」标签；全屏切换及 `Esc` 恢复正常，应用 JS 控制台 0 报错。
  - **第二轮（点击切屏 / 取消 `#cambar` / 移动端优化，遵省流量原则快速收尾）**：在线 HTTP 校验新静态资源生效；桌面端打开 `行车记录` 默认直入 `前视` 单路、`.ptop` 已无 `#cambar` 且清爽单行、右上角 `4路全览` 胶囊清晰可见且点击响应正常、控制台 0 应用报错。
