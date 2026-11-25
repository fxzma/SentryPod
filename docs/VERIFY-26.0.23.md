# 26.0.23 MSE 分片边界浮点精度死循环修复验收

2026-11-25，在 F50（`http://10.10.1.240:8080`）完成部署与真机验收。版本接口 `/api/ver` 返回 `26.0.23`，设备查看器 `/opt/tesla-sentry/sentry-viewer.py` SHA-256 为 `0fec5f58ea0599e0aa13d59a2ca40af54a4a11852ffc1166111664bd3134ce06`，与本地交付源码一致。

## 问题复现与根因

现场定位用户在 `SentryClips/2026-11-25_07-38-43`（触发时刻 `07:38:25`，所属片段 `2026-11-25_07-37-43`）四路 `360p` 播放时 4 格永远停在“缓冲中…”、且 F50 后台完全收不到新分片请求的根因：

1. **时间戳浮点相减 1 ULP 误差**：2026 年 Unix 秒级时间戳约为 `1.7955×10⁹`（`> 2³⁰`），IEEE-754 双精度浮点数在该量级的 1 ULP 为 `2⁻²² ≈ 2.384×10⁻⁷`。`openPlayer()` 计算 `triggerTime - 5` 并经 `locateWall(target)` 执行 `target - c.start` 时，本应落到整秒 `37.0` 的偏移量变成了 `36.99999976158142`。
2. **Chromium MSE 微秒截断导致无限重拉同一分片**：`part 36` 在 Chromium/Edge `SourceBuffer` 中的 `buffered.end(0)` 截断为 `36.999999`（比 `36.99999976158142` 小 `0.76 µs`）。`previewStream()` 的扫描循环因 `end <= at` 跳过了 `[36, 36.999999]`，`indexAt(36.99999976158142)` 又算出 `36`，导致四路视频每秒从浏览器私有 HTTP 缓存中疯狂重拉 `part 36` 约 800 次（修复前 Edge 复现 5 秒内各拉取 `1017–1026` 次，0 请求到达 F50），永远不拉取 `part 37`，四路 `<video>` 永久卡死在 `seeking=true`、`readyState=1` 与“缓冲中…”。

## 改动范围

- **`locateWall()` 毫秒对齐**：将 `target - c.start` 量化至毫秒精度（`Math.round(raw * 1000) / 1000`），根除 Unix 墙钟浮点相减产生的亚微秒偏移（`36.99999976158142 -> 37`）。
- **`previewStream()` 分片微尾前进保护**：在 `buffer.buffered` 扫描中，若已缓存区间 `[start, end]` 已覆盖当前分片末尾（`Math.round(end / seconds) > index` 且 `(index + 1) * seconds - end <= 0.045`），但目标位置 `targetAt` 落在 `[end, (index + 1) * seconds)` 微尾内，则直接推进至下一片 `index + 1` 并以必选首片优先级（`ahead=0`）拉取，杜绝重复拉取旧片死循环。
- **`bufferedPosition()` 相邻微缝桥接**：允许跨越 `<= 0.002s` 的亚毫秒漂移或已有前驱缓存后的 `<= 0.045s` 相邻分片微缝，同时继续严格保持“不跨越缺失前片”的约束。

## F50 真实页面验收结果

使用 Windows Edge 登录 `http://10.10.1.240:8080` 对 `26.0.23` 执行真机验证：

| 验收项 | 修复前（`26.0.22`） | 修复后（`26.0.23`） |
| --- | --- | --- |
| `SentryClips/2026-11-25_07-38-43` 四路 `360p` | 卡死在 `36.99999976`，`rs=1`、`sk=true`、`b=[[36, 36.999999]]`，5 秒重拉 `part 36` `1017–1026` 次/路，4 格全显“缓冲中…” | 直接从 `37.0s` 起播，8 秒后流畅播至 `43.45s`，四路 `rs=4`、`sk=false`、缓冲 `[37, 52.87]`、`loads=[]`，**单片最大命中 `1` 次** |
| 绕过 `locateWall()` 直接注入 `showClip(ix, 36.99999976158142)` | — | 6 秒后四路流畅播至 `42.7s`，`rs=4`、`sk=false`、缓冲 `[36, 52.87]`、`loads=[]`，**单片最大命中 `1` 次** |
| 五大入口回归（`360p`） | — | 哨兵录像、手动保存、行车记录、最近 1 小时、实时预览全部正常起播（`readyState=4`），无 `pageerror` |

## 回归与核对

- **本机回归**：`py_compile`、全部 5 项 Node 测试（含 `test_playback_timeline.cjs` 与 `test_preview_request_budget.cjs` 新增的浮点 ULP 与分片微尾回归测试）、14 项 Python `test_sentry_resume.py` 及本地 Chrome `test_sentry_parts_browser.py`（`SentryClips 360p`）全部通过。
- **设备状态核对**：部署前后 `tesla-viewer`、`tesla-live` 服务正常，登录配置、用户设置、存储设置、系统配置、U 盘镜像及 USB 绑定均一致未变；验收结束后设备温度 `45.6°C–46.4°C`，可用内存 `1001.5 MB`。
- **本地原始记录**：采样 JSON 与截图位于 `D:\AI\F50\output\mse-boundary-fix-20261125`（不纳入 Git）。
