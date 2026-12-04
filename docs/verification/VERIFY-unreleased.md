# 工程改动与真机验收记录 — 未发布（基于 26.4.4）

> 本文档记录 `26.4.4` 之后的内部工程迭代、实机压测数据与验收结果；对外发版时封版归档为 `VERIFY-<版本>.md`。

---

## 2026-12-04 · 修复 6 路车型 480P/360P 硬解全览第 5、6 路饿死问题

### 问题定位
- 排查上游 6 路播放能力兼容性时发现：6 路识别（`left_pillar`/`right_pillar`）、`3×2` 自适应网格布局、需求上报上限（`len(paths) <= 8`）与导出兜底均完整保留，但在 `preview_engine.py` 的硬解预览调度器 `stream_still_needed()` 中存在两处写死的 `max_for_head < 4` 条件。
- 低温/均衡档下 480P/360P 硬解并发槽位 `hw_preview_slots()` 为 `4`，且硬解单批会连续编码剩余 60 秒全片；因此 6 路车型打开 480P/360P 全览时，前 4 路占满 4 槽后不会在 `hw_start_min`（4 秒）或 `hw_fair_min`（8 秒）主动让位，导致第 5、6 路被饿死 15–24 秒甚至超时。

### 工程改动
- **`preview_engine.py`**（`preview_part` → `stream_still_needed`）：
  - 移除 `max_for_head < 4` 的硬编码限制，使 4 槽模式与 2 槽模式同样支持多路超过槽位时的公平轮转。
  - 在 `_part_queue_changed` 锁内精确统计当前尚未被覆盖的不同等待摄像头数（`uncovered_p0` / `uncovered_p2`）以及已在让位中的同类流数（`yielding_peers`），仅在 `yielding_peers < len(uncovered_*)` 时让位：
    - **6 路全览**：前 4 路编满 4 秒起播缓冲后只精准让出 2 个槽位给第 5、6 路，另 2 路不中断继续巡航，避免无谓重启动作；巡航阶段按 8 秒（`hw_fair_min`）平滑轮转。
    - **4 路全览**：队列无第 5 路未覆盖等待者，逻辑零触发、零影响。
- **`tests/test_video_codec.py`**：新增 `test_six_cam_quad_slot_hw_fair_yield_prevents_starvation`，覆盖 6 路 4 槽冷启动让位（断言精准让出 2 槽且不饿死）与 `pri=2` 巡航轮转回归校验。

### 验收结果
- **本地回归**：`scripts/build-web.py --check --check-js`、`tests/test_video_codec.py`（含新 6 路单测）、`tests/test_sentry_resume.py`、`tests/test_architecture_hardening.py`、`tests/test_setup_wizard.py` 全绿。
- **F50 真机 6 路 480P 硬件并发实测（`10.10.1.240`，`hw_preview_slots=4`, `thermal_tier=3`）**：
  - 前 4 路 `part0` 分别于 `686 ms / 736 ms / 1080 ms / 1160 ms` 就绪；
  - 编满 4 秒后精准让出 2 槽，第 5、6 路（`left_pillar` / `right_repeater`）于 **`2,250 ms` / `2,281 ms`** 全部就绪（由原 15–25s 饿死降至 **2.28 秒 6 路全齐**）。
- **桌面端真实 Chrome 播放回归冒烟（原生窗口，独立临时标签页，验毕已关闭）**：
  - 打开 4 路 `DriveClips` 480P「全览」→ 跨分钟无缝续播 → 中段进度拖动至 `900s` 即时恢复并再次跨段续播；801 条网络请求零 `4xx/5xx`，零应用 JS/MSE/HLS 报错。
