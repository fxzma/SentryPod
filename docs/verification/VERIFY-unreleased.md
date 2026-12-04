# 工程改动与真机验收记录 — 未发布（基于 26.5.0）

> 本文档记录 `26.5.0` 之后的内部工程迭代与真机验收结果；对外发版时封版归档为 `VERIFY-<版本>.md`。

---

## 2026-12-04 · 优化手机竖屏底栏控制区为左右满宽对齐的规整双行

### 问题原因
- `web/css/30-fullscreen-hud.css` 中第 296 行未包在媒体查询内的 `.player-actions { margin-left:14px; padding-left:14px; border-left:1px solid var(--line); }` 位于第一段 `@media (max-width:600px)` 之后，覆盖了手机竖屏对 `.player-actions` 的清零规则，导致手机竖屏首行 `+10s` 右侧出现孤立竖线且右侧按钮无法贴齐右边沿，次行 `480p ^` 与 `1× / ⛶` 中间留出大块不对称空档。

### 工程变更清单
- **`web/index.html` & `web/js/10-library.js`**：
  - 将 `.shuttle` 内部拆为 `.play-step`（`−10s / ▶ / +10s`）与 `.clip-actions`（`.player-actions` + `.player-extra`），并为 `#record-lock`、`#record-delete`、`.pdl` 增配 `.act-lbl`（桌面默认 `display:none`、手机竖屏显示「锁定/解锁、删除、导出」短字标，与「更多」完全统一）。
- **`web/css/20-themes-storage.css` & `30-fullscreen-hud.css`**：
  - 桌面端与手机横屏保持原有单行排布不变。
  - 在 `@media (max-width:600px)`（位于基础 `.player-actions` 之后确保层叠生效）中通过 `.shuttle { display:contents; }` 重组为满宽对称双行：
    - 首行：左置 `.play-step`（`−10s ▶ +10s`），右置 `.qsel` + `.viewtools`（`480p ^ 1× ⛶`），彻底消除孤立竖线与右侧错位。
    - 次行：`.clip-actions` 全宽四等分均布 `锁定 / 删除 / 导出 / 更多`（含统一 15px 图标 + 文字），左右边沿与上方视频严格对齐；同步微调 `.timeline` 上下视觉外距（保持 `44px` 触控热区不变）。
  - 手机横屏补充 `.player .player-actions` 紧凑间距覆写，全屏态维持单行控制条。

### 本地与实机验收结果
- **本地回归**：`scripts/build-web.py --check --check-js` + 全部 **14/14** 套前端 Node `.cjs` 单测全部通过（`FAILED=0`）。
- **F50 实机部署与低流量验证（`10.10.1.240`）**：
  - 原子部署 `static/{index.html,app.css,app.js}` 并重启 `tesla-viewer`，SHA-256 与 HTTP 200 校验通过。
  - iPhone 竖屏 `402×874 @ 3x` 暂停态低流量实测（累计 `0.01GB`、应用控制台 `0` 报错）：确认首行播放/视角控条左右贴边无孤立竖线、次行四等分操作按钮与上方视频齐平、SpaceX S2 底部红弧 `ON / BRAKE` 与双弧文字零重叠；随后补齐「更多」按钮图标 `display:inline-block` 并再次同步部署至 F50。
