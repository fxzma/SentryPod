# 工程改动与真机验收（v26.6.6）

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

---

## 2. 修复 HW4 非 16 对齐录像多路硬解合成及推送绿色花屏问题

### 根因定位
- 现象：6 路（HW4：`1448×938` 侧/后/B 柱 + `2896×1876` 前视）合成导出与飞书推送中，左侧 3 路（`left_pillar` / `right_pillar` / `back`）出现严重绿色斜纹花屏，降至 360p 或减至 4 路 720p 仍复现，原始单路录像正常。
- 精准定位：
  1. 在 `vpu_codec.py` 的 6 路混合解码调度（`max_hw_dec=4`）中，`left_pillar / front / right_pillar / back` 分配至 VPU 硬解，`left_repeater / right_repeater` 走软件解码（故右中/右下 2 路始终正常）；4 路时全部走硬解故同样复现；且 `1448 % 32 != 0` 禁用硬件 1/2 缩放，360p/480p/720p 均走原始尺寸 NV12 管道输出。
  2. `vpu_h264_dec` 在解析 H.264 `SPS`（NALU type 7）时，每次收到 `SPS` 均将输出显示尺寸覆盖为未裁剪宏块对齐尺寸（`1448×938 -> 1456×944`、`2896×1876 -> 2896×1888`），但仅首次（`!info_logged`）调用 `H264DecGetInfo()` 恢复真实裁剪尺寸。由于车机录像与 `h264_mp4toannexb` 每约 1 秒（每个关键帧前）重复输出 `SPS+PPS`，第 2 个关键帧起输出帧尺寸永久偏移（`1456×944` 写入 `-s 1448x938` rawvideo FIFO，每帧多出 24,360 字节且每行偏移 8px），立刻导致 `1448×938` 硬解通道出现绿色/洋红斜纹花屏（实机复现绿像素占比从 `t=0.5s` 的 `17.2%` 飙升至 `t=1.5s` 的 `26.5%`、`t=2.5s` 的 `35.1%`）。
  3. 同步排查出的协同加固项：
     - `vpu_h264_dec` / `vpu_h265_dec` 未校验输出尺寸与下游管道请求尺寸的一致性，且非缩放路径未优先采用硬件返回的 `pOutFrameU - pOutFrameY` 实际 UV 偏移；
     - `vpu_h264_dec` / `vpu_h265_dec` / `vpu_transcode` 的 ION 帧池默认零初始化（NV12 全 0 对应亮绿色），且缺少首关键帧前非 I 帧及 open-GOP 初始 `CRA` 后 `RASL_N/RASL_R` 帧过滤；
     - `vpu_h264_enc` / `vpu_h265_enc` 在非 16/32 对齐宽度（如 6 路 480p `424×480`、`496×480`）行拷贝时未复制边缘填充像素；
     - `vpu_codec.py` 的 `_can_hw_decode_stream()` 未拦截 10-bit / 非 4:2:0 / 超 4096 流，且 `build_export_multicam_hw_cmd()` 未传播后台硬解子进程异常以自动回退软解。

### 改动清单
- 重新编译并彻底剥离运行二进制产物 `vpu-runtime/bin/{vpu_h264_dec,vpu_h265_dec,vpu_h264_enc,vpu_h265_enc,vpu_transcode}`（`--strip-all` + 移除 `.comment`/`.llvm_addrsig`/`.note.gnu.build-id`/`.note.ABI-tag` 且不含任何调试符号或源码路径）：
  - `vpu_h264_dec`：修复重复 `SPS` 覆写显示尺寸缺陷，每次收到 `SPS` 均刷新 `H264DecGetInfo()` 裁剪信息并校验输出尺寸契约；安全排空异步写入队列后才允许扩容帧池；优先使用硬件实际 UV 偏移；过滤首帧前非 I 切片；ION 帧池初始化为中性 NV12 黑色（`Y=0x10, UV=0x80`）；区分下游正常提前结束（`EPIPE/POLLHUP`）与真实解码错误/0 帧退出码。
  - `vpu_h265_dec`：补齐重复 `SPS` 刷新与尺寸契约校验、实际 UV 偏移、首 IRAP 前及初始 `CRA`/`BLA_W_LP` 后 `RASL_N(8)`/`RASL_R(9)` 过滤、ION 帧池中性黑初始化及干净的错误退出码语义。
  - `vpu_transcode`：补齐 ION 帧池中性黑初始化、首 IRAP 前与初始 `CRA` 后 `RASL` 过滤、重复 `SPS` 刷新及 0 帧编码报错退出。
  - `vpu_h264_enc` / `vpu_h265_enc`：非对齐尺寸拷贝时对右侧与底部填充区域执行边缘像素复制，消除潜在绿边渗色。
- `vpu_codec.py`：
  - `_read_mp4_timing()` / `probe_mp4_stream_fast()` / `probe_video_stream()` 解析 `avcC`/`hvcC` 位深与色度采样（及 `ffprobe` 的 `pix_fmt`）；`_can_hw_decode_stream()` 校验 8-bit 4:2:0 且宽高 `<= 4096`。
  - `build_export_multicam_hw_cmd()` 增加 `$DONE_F` / `$ERR_F` 状态检测，后台任一硬解子进程在合成完成前异常退出时返回非零退出码，触发 `export_worker` 自动平滑回退软解。
- `tests/test_video_codec.py`：新增 `test_hw_decode_stream_guards_and_multicam_error_propagation` 单元测试。

### 验证结果
- 真机部署验证（`root@10.10.1.240`）：原子部署全部 5 个剥离后的运行二进制至 `/opt/tesla-sentry/vpu/bin/` 与 `/opt/mu300/android/opt/vpu-runtime/`、部署 `vpu_codec.py` 并重启 `/etc/init.d/tesla-viewer`，核对 SHA-256 100% 一致。
- 真机多场景回归矩阵全部通过（均含每 36 帧重复 `SPS+PPS`）：
  - HW4 6 路 H.264 480p（H.265 输出）：修复前 `t=0.5/1.5/2.5s` 绿像素 `17.2% -> 26.5% -> 35.1%`（左 3 路绿色斜纹花屏）→ 修复后 `17.2% / 17.4% / 17.3%`（肉眼核验 6 格画面完全清晰）；
  - HW4 6 路 H.264 360p（`16.8% / 16.7% / 16.8%`）、4 路 H.264 720p（`16.9% / 16.6% / 16.5%`）、6 路 H.264 480p H.264 输出（`17.0% / 17.2% / 17.0%`）；
  - HW4 6 路 HEVC 480p（`17.2% / 17.4% / 17.3%`）、open-GOP `CRA+RASL` 片段中段 `ss=1.2s` 合成（`17.3% / 17.2%`）；
  - `vpu_transcode` 单路 HW4 `1448×938` H.264 与 open-GOP HEVC `ss=1.2s` 输出均 100% 正常；
  - 真机实拍 6 路 SavedClip `2026-11-25_07-21-36` 480p H.265 合成（`418 KB`，绿像素 `0.0% / 0.01% / 0.0%`）；
  - 负向容错测试：注入尺寸失配流后硬解立即报错退出并写入 `hw_err`，多路合成命令返回非零退出码 `234`，确保自动回退软解而不产出花屏视频。
- 真机全部播放 VPU 路径回归验证（17 项全通过，内核 `dmesg` 新增 VPU/ION 错误 `0`、残留进程 `0`）：
  - 主路径 `vpu_transcode` fMP4 HLS：`360p` H.265/H.264 冷启（首片 `0.38s` / `123–124 fps`）、`480p` 零拷贝 `zc=1`（首片 `0.36s` / `128–129 fps`，`neon=0.000s`）、`720p` 中段 `ss=24s` seek（首片 `0.44–0.47s` / `89–99 fps`）；
  - 混合加速起播（CPU 解码 + VPU 编码）：`360p/480p/720p` 耗时 `0.56–0.82s`，均 `(48, 48)` 帧；
  - 管道硬解预览（`vpu_h264_dec` → VPU 编码）：`480p/720p` m4s 与 `360p` TS 全部正常且 EPIPE 提前退出无报错；
  - 4 路并发同时播放 480p H.265 压测（每路 3×2s 分片）：单路 `4.34–4.39s`，全部出齐 `[48, 48, 48]` 帧；
  - 整段清晰度转码（`build_variant_cmd`）及 HW4 `1448×938` 重复 SPS 播放（`vpu_transcode` + 管道）全部正常清晰无绿屏。
- 本机 Python 单元测试：`82 / 82` 全部通过。
