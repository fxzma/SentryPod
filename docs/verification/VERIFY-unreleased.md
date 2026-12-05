# 未发布迭代工程改动与真机验收记录

本记录汇总 `26.6.2` 之后的日常内部迭代改动与 F50 真机验收结果，待对外封版时归档至对应正式版本文档。

---

## 2026-12-05 · 修复播放画面左上角 HUD 时间与进度条时间不一致且不跟随走字

### 根因分析
1. `web/js/40-telemetry-live.js` 中 `renderHudMeta(null)` 与 `renderTelDetails(null, null)` 在无 SEI 遥测帧或遥测延迟加载期间优先展示 `event.json` 的静态触发时刻 `md.timestamp`（或 `offset=0` 的片段起始时间 `telT0`），而非当前片段的实时墙钟时间 `currentClip().sourceStart + clipOffset`，导致与底部 `#ptime`（`wallLabel(currentClip().sourceStart + clipOffset)`）存在固定偏差（例如 `17:30:48` vs `17:31:14`）。
2. `updateHud(t)` 首行在 `!TEL || !TEL.frames.length` 时直接 `return`，导致无 SEI 遥测或加载中时点击播放/跳转不会更新 `#sxh-time`；即便存在 SEI 帧，若帧较稀疏或播放越过末帧导致匹配帧引用 `ans` 未变，`renderHud()` 早退也会使 `#sxh-time` 停住。
3. 拖动进度条时的 `previewSeekValue()` 仅更新 `#ptime`，未同步更新 `#sxh-time`。

### 关键改动
- `web/js/40-telemetry-live.js`：
  - 新增 `hudClockDate(offsetSec, frame)` 与 `syncHudClock(wallSec)`，统一以 `currentClip().sourceStart + offset` 为主时基（单测等无 `sourceStart` 场景平滑回落 `telT0 + offset`，仅无片段时才回落 `md.timestamp`）；
  - `updateHud(t)` 在无 SEI 帧时照常调用 `renderHudMeta(null, t)` 与（若详情侧栏展开）`renderTelDetails(null, null, t)`；
  - `renderHud(f, offsetSec)` 即使命中同帧引用缓存也继续刷新 `renderHudMeta(f, offsetSec)` 与展开态详情时间行（字符串未变时跳过 DOM 写入，零额外重排）；
  - `scheduleTelemetry()` 在 `resetHud()` 前同步更新 `TEL_META`，避免延迟期间显示旧事件元数据。
- `web/js/50-export-controls.js`：
  - `updateControls()` 与 `previewSeekValue()` 在更新 `#ptime` 的同时调用 `syncHudClock(wallSec)`，确保播放、暂停、跳转、拖动进度条时左上角 `#sxh-time` 与底部 `#ptime` 逐秒严丝合缝；
  - `closePlayback()` 同步清空 `TEL_META`。
- 运行 `scripts/build-web.py` 重新生成 `static/app.js`（`7623870b21ca`）。

### 自动化测试与 F50 真机部署验收
- `tests/test_telemetry_state.cjs`：新增回归断言覆盖 `md.timestamp` 与播放时间不同、无 SEI 帧时播放递增、稀疏单帧 SEI 播放不冻结、拖动进度条 `syncHudClock` 实时同步及关闭播放器清理；
- 回归结果：`build-web.py --check` 通过、全部 **14/14** `tests/*.cjs` 通过、`test_ota_history.py` **8/8** 通过；
- 真机部署：已原子同步 `static/app.js`（`7623870b21ca`）至 F50（`10.10.1.240`）并重启 `tesla-viewer`，HTTP 校验 `/static/app.js` 返回完整 `442,122 B`（SHA-256 精确一致且含 `syncHudClock`）。
