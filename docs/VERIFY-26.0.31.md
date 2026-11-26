# v26.0.31 验收记录

- 日期：2026-11-26
- 目标设备：`root@10.10.1.240`（`http://10.10.1.240:8080`）
- 线上版本：`/api/ver` 返回 `{"v": "26.0.31"}`，`--ota-check` 返回 `ok 26.0.31`
- 归档证据：`D:/AI/F50/output/verify-26.0.31/`（含本地预检及真机 `live/` 12 张截图）

## 1. 本地自动化验证

1. 语法与静态检查：
   - `python -B -m py_compile sentry-viewer.py`：通过
   - 全部 4 段内联 `<script>` `node --check`：通过
   - 旧导出函数残余引用扫描：0 残留
2. Node 前端回归（5/5 通过）：
   - `test_buffered_timeline.cjs`、`test_overview_recovery.cjs`、`test_playback_timeline.cjs`、`test_preview_request_budget.cjs`、`test_telemetry_state.cjs`
3. Python 单元测试（165/165 通过，含新增 4 项导出回归测试）：
   - `test_streaming_zip_head_length_matches_get_and_passes_crc`
   - `test_burn_dl_supports_head_range_and_repeat_downloads`
   - `test_cancel_export_endpoint_marks_cancelled_and_frees_slot`
   - `test_start_export_multi_segment_trim_and_duration_limit`
   - `test_wm_ass_multi_generates_continuous_subtitles`
4. 本地 Playwright 浏览器测试（全部通过）：
   - `verify_export_ui.py`（桌面浅色/深色、手机 `390×844` 抽屉、缺字体提示、后台胶囊）
   - `library_loading_browser.py`、`storage_browser.py`
   - 沉浸式全屏专项测试（原生全屏、`1366×820` 零右白边、`4 路全览` 满屏、`.expanded` 兜底、双击切换与 `Escape` 退出）

## 2. F50 设备端真实硬件与接口验证

1. 部署校验：远端 `sha256sum` 与本地完全一致（`0d26cb5ff01493d8058b6e13f8e1688845494d340c0a381f17c5996f2487a9d2`），服务重启后 `/api/ver` 返回 `26.0.31`。
2. 列表容量与流式 ZIP：
   - `/api/timeline` 返回每路真实文件大小（如 `39,485,979 B` / `37.6 MB`）；
   - 双路原片流式 `ZIP_STORED`（`78,931,429 B` / `75.3 MB`）`HEAD Content-Length` 与 `GET` 字节长度完全一致，`ZipFile.testzip() is None`，不占用 `/tmp` 内存盘。
3. 真实跨分钟裁剪 + 水印 FFmpeg 合成：
   - 对 `DriveClips` 连续两分钟片段各取 5 秒（双路 `front/back`，`480p`，叠加 `NotoSansSC.ttf` 遥测水印），F50 实测 **7.0 秒**完成；
   - `ffprobe` 校验输出为标准 H.264 MP4（`1280×480`，`duration=9.96s`，`1.12 MB`）；
   - `/api/export/burn/dl` `HEAD` 返回真实 `Content-Length` 与 `Accept-Ranges: bytes`，`Range: bytes=0-1023` 返回 `206`（1024 B），连续两次完整 `GET` 均返回 `200`。
4. 取消任务实测：`POST /api/export/cancel` 立即返回 `200`，任务状态切为 `cancelled` 并终止 FFmpeg。

## 3. 真实 Chrome 浏览器页面验收（`http://10.10.1.240:8080`）

- **桌面端浅色/深色 `1280×800`**：
  - `原片直下` 紧贴下载按钮展开，默认单选当前镜头（`前视 37.6 MB`）与「原画」，全选切为「打包下载 ZIP（4 路 · 150.5 MB）」；哨兵事件自动预选触发镜头并显示红点（`右前翼 • 24.9 MB`）及 `U盘直读` 标签。
  - `合成 / 裁剪` 默认「当前 ±15s」与 `720p`，自定义 `−5s/+5s` 步进与体积预估正常，字体已就绪时零多余提示，飞书未就绪时自动隐藏推送按钮；实测 1 路 20s（`3.3 MB`）与 4 路 60s（`10.6 MB`）均合成完成并显示「重新下载 MP4」。
  - 复验首轮发现的两个交互缺陷并二次部署通过：
    1. 进度窗按钮 DOM 在每秒轮询间保持稳定，`后台等待`（17% 点击直达右下角 `40px` 悬浮胶囊，与 `1×` / `全屏` 零重叠）与 `取消合成`（52% 点击立即中止，设备 CPU 由 `85.4%` 回落至 `9.8%`）均一次点击成功；
    2. 合成弹窗中按 `Escape` 正确最小化为右下角胶囊，不再穿透关闭底层播放器。
- **沉浸式真全屏视频播放**：
  - 单路（`前视`）与 4 路（`全览`）点击全屏均进入纯黑 `1280×800` 满屏（0px 右白边），顶栏遥测与侧栏隐藏，上下半透明浮层与 2.8s 静止自动隐藏工作正常，全屏内可正常打开导出面板，点击「退出全屏」平滑恢复原工作区。
- **手机端 `390×844`**：
  - 导出面板以底部抽屉展示，`合成 / 裁剪` 展开「自定义」后所有控件一屏完整呈现，无横向溢出。
- **播放回归与错误统计**：
  - 行车记录、哨兵录像、实时预览播放均正常推进；全程 **0 条 JS 控制台错误 / 0 条 pageerror**。
