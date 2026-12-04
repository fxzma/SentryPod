# 工程改动与真机验收记录 — 26.4.4（2026-12-04）

> 本版本基于 `26.4.3` 封版发布，汇总硬件编解码画质调优（方案 B）与移除跨页面浮动诊断提示条的全部实机测试与验收记录。

---

## 2026-12-04 · 硬件编解码画质调优与清晰度档位升级（方案 B）

### 问题背景
- 车主反馈在线回看默认 480P 清晰度下车牌号较模糊。
- 经在实机 F50（Unisoc T760）上对真车录像 `DriveClips/2026-12-03_09-08-30/2026-12-03_09-08-30-front.mp4`（`1280×960@36fps`）逐项拆解与四轮 A/B 实测：
  1. **VSP 硬件 1/2 下采样本身极佳**：实测 `use_hw_scale=1` 输出与 FFmpeg `area` 对比达 `39.35 dB`（高于 `lanczos` `37.90 dB`，远高于 `fast_bilinear` `33.34 dB`），并非模糊根源。
  2. **核心瓶颈是码率过低 + 冷启动 `fast_bilinear` 下采样 + 编码器初始 RC 配置保守**：原 480P 仅 `500 kbps`（1 秒 GOP 下每个 IDR 仅 ~15 KB、P 帧均值 1.84 KB），导致车牌小字高量化抹平；冷启动混跑路径使用 `flags=fast_bilinear` 带来 6 dB 边缘混叠损失；导出码率计算 `hw_export_bitrate_kbps` 对低分辨率双重衰减导致 480P 导出低至 `500 kbps`。

### 四轮 F50 实机硅片 A/B 基准结论
1. **码率提升零额外编码耗时 / 零额外 CPU 发热**：
   - `480p H.265`：`500k (旧)` `762ms / 62.2 KB/s / PSNR 31.22 / SSIM 0.9190` → `1000k` `766ms / 122.4 KB/s / PSNR 33.74 / SSIM 0.9500` → **`1200k` `763ms / 146.5 KB/s / PSNR 34.52 (+3.30 dB) / SSIM 0.9570`**（结构失真 `1-SSIM` 几乎减半：`0.0810 → 0.0430`）。
   - `480p H.264`：`500k (旧)` → `1000k` `760ms / 124.4 KB/s / PSNR 33.74 (+2.74 dB) / SSIM 0.9559`；`1200k` 实测 `765ms / 152 KB/s`。
   - `720p H.265`：`900k (旧)` `832ms / 112.2 KB/s / PSNR 34.01 / SSIM 0.9450` → `1800k` `854ms / 221.5 KB/s / PSNR 36.84 / SSIM 0.9679` → **`2000k` `850ms / 245.5 KB/s / PSNR 37.31 (+3.30 dB) / SSIM 0.9704`**。
2. **CBR (`RateCtrlEnable=1`) 在感知质量（SSIM）与带宽上限上全面优于 CQP (`RateCtrlEnable=0`)**：
   - 同码率对比：`CBR 1200k`（`146.5 KB/s`, `SSIM 0.9570`）在比 `CQP qp=31/33`（`156.0 KB/s`, `SSIM 0.9489`）甚至 `CQP qp=30/32`（`181.7 KB/s`, `SSIM 0.9545`）更省带宽的同时获得了更高的 SSIM，归因于展锐硬件 RC 启用 CTU 级自适应量化（为高纹理车牌/边缘分配更多比特）。
3. **展锐 `H265EncSetConf` / `H264EncSetConf` 关键硬件特性验证**：
   - 必须保持 `conf.PFrames = 300`（`PFrames + 1 > 199` 启用更平滑的长窗码控，并通过 `needIVOP=1` 精确触发段首 IDR；设为 `23` 会引发双 IDR 掉 `-0.60 dB`，设为 `180` 亦劣于 `300`）。
   - 必须保持 `conf.EncSceneMode = 0`（H.265 `scene=2` 掉 `-1.4 dB`，H.264 `scene=1` 会直接花屏至 `17.22 dB`）。
   - 必须保持 `conf.slice_rows = 0`（单帧本身即为单 slice `nal0=1`，强制改为 `8` 触发硬件库段错误 `-11`）。
   - 调优 `conf.vbv_buf_size = bitrate * 2`（原 `bitrate / 2`）、`conf.QP_IVOP = 24`、`conf.QP_PVOP = 26`（原 `26 / 28`），提升首帧 IDR 锐度且不挤压后续 P 帧预算。
4. **`area` 下采样更快更锐利**：
   - 实测冷启动混跑管道 `1280×960 → 640×480`：`flags=area`（`562ms`）比原 `flags=fast_bilinear`（`606ms`）反而快 `44ms`，且锐度提升 `+6.0 dB`。

### 工程变更清单
- **编译并更新硬编码器二进制**（`vpu-runtime/bin/`，均带 `$ORIGIN:$ORIGIN/../lib` RUNPATH、零告警编译并 `strip`，公开仓仅含二进制产物）：
  - `vpu-runtime/bin/vpu_transcode`（`83,008 B`, sha256 `0b25d4eb040f7ce7`）
  - `vpu-runtime/bin/vpu_h265_enc`（`14,760 B`, sha256 `5c710b95260f33a3`）：同步 `PFrames=300` / `VBV=2s` / `QP=24/26` 并改为按 `frame_idx % gop == 0` 显式触发 `needIVOP`，与 `vpu_transcode` 参数集完全一致。
  - `vpu-runtime/bin/vpu_h264_enc`（`14,536 B`, sha256 `96ca04c5269c55d3`）：同上。
- **`sentry-viewer.py`**：
  - `RES_SCALE` 升级为 `{"360p": (480, 352, 500), "480p": (640, 480, 1200), "720p": (960, 720, 2000)}`（原 `320 / 500 / 900`）。
  - `RES_ENC_VER` 从 `"4"` 递增至 `"5"`，自动淘汰旧低码率预览与清晰度缓存。
- **`vpu_codec.py`**：
  - 混跑/回退/软编下采样统一由 `flags=fast_bilinear` 切换为 `flags=area`。
  - 修正 `hw_export_bitrate_kbps()` 低分辨率双重衰减，使 480P/720P 硬件导出码率与清晰度档位匹配（480P H.265 导出由 ~500k 提升至 ~1200k，720P H.265 提升至 ~2000k）。
- **`tests/test_video_codec.py`**：更新 `RES_SCALE`、`RES_ENC_VER = "5"`、`flags=area` 与 `hw_export_bitrate_kbps` 断言。

### 本地与实机验收结果
- **本地全量回归**：`scripts/build-web.py --check --check-js` + 全部 29 套非浏览器 Python 单测 + 13 套 Node `.cjs` 单测 **42/42 全部通过**（含 `test_vpu_runtime_contains_only_compiled_artifacts_no_source` 源码保密边界校验及 `test_setup_wizard.py` 安装包 `< 1 MiB` 体积门禁）。
- **F50 实机部署态校验（`10.10.1.240`）**：
  - 三款二进制原子上传并经 `vpu-load.sh` 同步至 chroot，SHA-256 逐一校验一致；`--ota-check` 返回 `ok 26.4.3`，服务正常重启运行。
  - 部署态 `build_preview_parts_cmd` 实测：`480p` 4 秒分段耗时 `719ms`（均码率 `146.5 KB/s`），`720p` 4 秒分段耗时 `860ms`（均码率 `245.6 KB/s`），`init.mp4` 与全部 `.m4s` 均通过完整 fMP4 结构校验。
- **桌面端真实 Chrome 轻量播放冒烟（原生窗口尺寸，独立临时标签页，验毕已关闭）**：
  - 打开 `DriveClips/2026-12-03_09-08-30` 确认 `v=6-5`（`RES_ENC_VER=5`）`480p` 起播清晰流畅 → 切换 `720p` 流畅接续 → 时间轴中段跨文件拖动即时恢复 → 切换四路「全览」720P 同步清晰出画；608 条网络请求全为 `200/202/204/304`，零应用 JS/MSE/HLS 报错。

---

## 2026-12-04 · 移除跨页面浮动诊断提示条（`#diag-mini`）

### 问题与改动
- 车主反馈录制完详细日志后，关闭主界面左下角浮动指示条，刷新页面后会再次弹出，造成视觉干扰；只需保留「设置 → 详细日志录制」页内正常下载入口即可。
- 移除 `web/index.html` 中 `#diag-mini` 节点、`web/css/40-diag-panel.css` 中全部 `.diag-mini*` 样式，以及 `web/js/75-diag-recorder.js` 中浮动条渲染与关闭逻辑（`diagMiniDismissedId` / `diagStopFromMini` / `diagOpenTab` / `diagDismissMini`）；保留 `diagBootSync` 与页内 `#diag-dl-bar` / `#diag-dl-link` 完整功能。
- 同步更新 `README.md` 使用步骤，并在 `tests/test_diag_logger.py` 增加断言确保编译产物 `static/index.html` 不含 `id="diag-mini"` 且保留 `id="diag-dl-link"`。
- 重新执行 `scripts/build-web.py` 生成 `static/{index.html,app.css,app.js}`。

### 验收结果
- **本地回归**：`scripts/build-web.py --check --check-js`、`tests/test_diag_logger.py`、`tests/test_homepage_perf.py`、`tests/test_setup_wizard.py` 及全部 13 套 Node `.cjs` 测试全绿。
- **F50 实机 & Chrome 冒烟**：上传并重启服务后，在设备已有就绪诊断包（`sentrypod-diag-20261204-134246.tar.gz`）的前提下强刷主界面与关闭设置页后二次刷新均无任何浮动条；进入「设置 → 详细日志录制」正常展示开关、状态与绿色手动下载栏；153 条请求零 4xx/5xx、零应用 JS 报错，临时标签页已关闭。
