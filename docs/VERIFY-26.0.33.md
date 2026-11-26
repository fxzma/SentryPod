# 26.0.33 验收记录

- **验收日期**：2026-11-27
- **验收设备**：F50 真机（`http://10.10.1.240:8080`，`root@10.10.1.240`）
- **部署校验**：
  - `/opt/tesla-sentry/sentry-viewer.py`：`1,092,295` 字节，SHA256 前缀 `3c457dcfc206c250`，`python3 -B -m py_compile` 通过；
  - `/opt/tesla-sentry/tesla-sync.sh`：`6,322` 字节（纯 LF 换行），SHA256 前缀 `acc5591fc1b03615`，`sh -n` 通过；
  - 重启 `/etc/init.d/tesla-viewer` 后运行正常，`GET /api/ver` 返回 `{"v": "26.0.33"}`。

## 1. 本机自动化测试

- `python -B -m py_compile sentry-viewer.py`：通过。
- `python -B -m unittest -v tests/test_usb_no_empty_eject.py tests/test_watermark_speed.py tests/test_export_regressions.py`：**21/21 通过**（含 `tesla-sync.sh` LF 换行、`NO-AUDIO` 提前退出早于 `UDC` 写空与 `=== sync start`、单次 `has_audio` 检查、`restore` 保留、2 秒急刹 `36→0 km/h` 平滑单步 `≤ 2` 且 `min_gap ≤ 0.11s`、跨段转向灯独立 span 解耦、退出全屏对称 SVG 路径及导出回归）。
- Node 播放与遥测回归（`test_playback_timeline.cjs`、`test_telemetry_state.cjs`、`test_buffered_timeline.cjs`）：**全部通过**。

## 2. F50 设备端实机校验

- **`tesla-sync.sh` 无音频不空弹 U 盘**：
  - 实测 `/mnt/mmc/archive/boombox-queue` 为空，执行前 `tesla-sync.log` 共 `319` 行，UDC 为 `25100000.dwc3`；
  - 直接运行返回 `rc=0`，`busy (last write 7s ago), skip`；
  - 以 `IDLE=0` 验证空闲分支返回 `rc=0`，输出 `NO-AUDIO (video archive handled by live-sync), skip without touching USB`；
  - 执行后 `tesla-sync.log` 仍为 `319` 行（无新增 `=== sync start`），UDC 保持 `25100000.dwc3` 未受扰动。
- **真实录像 `0.1s` 水印车速采样**：
  - 选取 F50 真实高车速变化录像 `/mnt/mmc/archive/SentryClips/2026-11-25_08-28-47/2026-11-25_08-18-47-front.mp4`（`speed=-5..49 km/h`，`716` 帧），在 `ss=15s` 的 15 秒减速窗口生成 ASS（`/opt/mu300/res-cache/wm-2c7a9c775c140ded.ass`）；
  - 共输出 `33` 段车速文本，`min_gap=0.1s`、`max_jump=2 km/h`，减速段平滑逐级递减（如 `(8.2s, 37) → (8.5s, 36) → (8.7s, 35) → (8.9s, 34) → (9.0s, 33) → (9.1s, 32) → (9.3s, 31) → … → (10.2s, 23)`）；
  - 转向灯底色仅生成 `4` 行（与 `0.1s` 油门/车速变化完全解耦）。

## 3. 真实 Chrome 页面与播放回归（桌面 `1440×900` + 手机 `390×844`）

- **版本与控制台健康**：强制刷新后 `GET /api/ver` 返回 `26.0.33`，桌面端与手机端全程 **0 JS 控制台错误 / 0 未捕获异常**。
- **桌面端 `1440×900`**：
  - 打开行车记录 `07:05:00–08:08:00`，单路前视播放流畅推进（`3.80s → 11.85s → 22.90s`，`+19.10s`），实时 SEI 遥测同步更新；
  - 进入全屏后，右下角 `#screenbtn` 退出全屏图标清晰居中且四向对称向内收拢（上 `┘ └`、下 `┐ ┌`），无畸变错位；退出全屏后正常恢复为向外展开四角图标；
  - 切换四路「全览」播放平滑推进并跨过分钟切段（`30.55s → 49.75s → 65.85s`，无缝跨入 `07:06:38`），全程 0 错误。
- **手机端 `390×844`**：
  - 单路播放流畅推进（`2.60s → 10.00s`，`+7.40s`）；
  - 四路全览进入全屏后，右下角 `#screenbtn` 退出全屏图标四向对称清晰，右上角下载按钮保持暗色磨砂样式（无白块），底栏控键居中完整无裁切；退出全屏后恢复正常布局。

## 4. 归档截图

验证截图已归档至本机 `D:/AI/F50/output/verify-26.0.33/`：
- `desktop-fullscreen-exit-icon.png`（桌面 `1440×900` 全屏态退出图标）
- `desktop-post-exit-4cam.png`（桌面 `1440×900` 退出全屏后四路全览与进入全屏图标）
- `mobile-fullscreen-exit-icon.png`（手机 `390×844` 四路全屏态退出图标与悬浮底栏）
