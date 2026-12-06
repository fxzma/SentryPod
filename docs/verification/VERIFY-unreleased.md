# 未发布版本工程验证记录

## 1. 特斯拉车机非 P 挡渲染拦截检测与自动暂停提示

### 根因定位
- 交叉比对车机端三轮诊断包（`2026-12-06 09:42`、`10:36–10:40`、`11:31–11:37`）的 `<video>` 帧统计与同时间段行车记录仪 SEI 遥测挡位/车速：
  - `09:40–09:45`、`10:36:25–10:36:41`、`11:31–11:37` 均处于 `D` 挡（含等红灯车速 `0 km/h` 但未挂 `P` 挡），车机 Chromium 148（`X11; Linux x86_64`）阻止 `<video>` 画面输出：`readyState=4`、`networkState=1`、`currentTime` 持续推进，但 `getVideoPlaybackQuality()` 在初始 ~10 帧队列后持续 100% 丢帧（`Δtotal == Δdropped`，渲染增量 `0`），表现为画面静止或黑屏而进度条继续走，且涵盖 `360p / 480p / 720p / 原画` 全部清晰度。
  - `10:37:39` 挂入 `P` 挡后，`10:39:01–10:40:11` 同一页面、同一录像、`720p` 与 `原画` 四路均恢复 ~0% 丢帧流畅渲染。

### 改动清单
- `web/index.html`：在 `#vwrap` 内新增 `<button type="button" class="parkmask" id="parkmask"><span class="parkmask-pill">请挂入P档后观看</span></button>`。
- `web/css/10-player-panels.css` / `web/css/20-themes-storage.css`：为 `.parkmask` / `.parkmask-pill` 定义绝对定位居中浮层（`z-index: 6`，无 `backdrop-filter`，零布局偏移），并在 `.parkmask.show` 激活时隐藏 `#tpanel` 避免重叠。
- `web/js/20-player-engines.js`：`cameraBar()` 与 `syncStageBuffering()` 将 `#parkmask.show` 纳入遮罩态，避免与全览角标或底部缓冲胶囊叠加。
- `web/js/30-player-ui.js`：新增 `isTeslaRenderLockPlatform()`、`resetVideoRenderGuard()`、`clearDriveVideoLock()`、`showDriveVideoLock()`、`checkDriveVideoLock()`：
  - 仅在 Linux/Tesla 非 Android 平台、页面前台（`!document.hidden`）、视频 `readyState >= 3` 且时间轴持续推进时生效；
  - 通过记录单路已渲染帧数高水位 `maxRen` 屏蔽解码队列 `±1` 抖动；仅当所有推进中的活跃视频均持续 `>= 1.2s`、时间推进 `>= 0.85s`、累计收到 `>= 20` 帧且未产生新渲染帧（`ren <= maxRen + 1`）时触发；
  - 触发后立即调用 `pauseAll(false)` 暂停全部视频并关闭实时追新，冻结 `clipOffset` / 进度条，隐藏 `.cload` 与 `#startmask`，显示 `#parkmask`（「请挂入P档后观看」），并在诊断录制开启时记录 `park_lock` 事件；
  - 支持回拖/前跳/切后台自动重置基线，挂入 P 挡后轻触提示遮罩或播放按钮即可通过 `playAll()` 清除提示并恢复播放。
- `web/js/50-export-controls.js` / `web/js/10-library.js`：在 `tick()` 推进 `clipOffset` 前调用 `checkDriveVideoLock(advancing, now)`；在 `playAll()`、`pauseAll()`、`closePlayback()`、`visibilitychange` 正确联动清理/重置检测态并绑定 `#parkmask.onclick = playAll`。
- `web/i18n/*.json`：补充 9 种外语对「请挂入P档后观看」的翻译条目，并经 `scripts/build-web.py` 重新编译 `static/{index.html,app.css,app.js,i18n.json}`。
- `tests/test_drive_lock.cjs`：新增 7 组单元测试覆盖 D 挡原画 36fps（含 `±1` 抖动）、D 挡 MSE 24fps、P 挡流畅播放、短时 0.6s 掉帧恢复、Windows/macOS/iOS/Android 非触发、前跳 seek 重置、以及恢复清理逻辑。

### 验证结果
- `python -B scripts/build-web.py --check --check-js`：全部 6 个前端静态产物校验通过。
- 前端全部 CJS 单测：`15 / 15` 全部通过（含新增 `test_drive_lock.cjs` 7/7）。
- 真机部署验证（`root@10.10.1.240`）：原子更新 `/opt/tesla-sentry/static/{index.html,app.css,app.js,i18n.json}` 并重启 `/etc/init.d/tesla-viewer`，核对服务在线（`/api/ver = 26.6.5`）、`/static/app.css` 与 `/static/app.js` 在线响应 SHA-256 与本机构建产物 100% 一致，页面静态模板含 `parkmask` 与「请挂入P档后观看」。
