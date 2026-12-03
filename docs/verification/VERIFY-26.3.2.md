# 版本验收记录：26.3.2

- **日期**：2026-12-03
- **变更主题**：修复 480P 反复跳转切原画卡顿/缓冲死锁（进程组清零、先断旧流、幂等代次拦截、桌面暂停态解卡、iPhone 中段 GOP 原片 `415` 兼容）+ 首次安装默认密码统一为 `admin`
- **交付模式**：正式对外发布（`v26.3.2` tag + GitHub Release + `dist/sentrypod-26.3.2.run`）

## 1. 问题定位与复现取证
- **Bug 1（转码进程组孤儿残留）**：F50 真机进程日志捕获多达 15 次旧片段 `ff_hyb_dec` 在取消后仍存活 `0.5~1.5 s`；真机脚本复现 `vpu_codec.kill_proc_tree()` 仅 `16.0 ms` 即返回（因 `sh` 父壳先退出使 `proc.poll() is not None`），同进程组内 `ffmpeg`、`vpu_h265_enc`、复用器 `ffmpeg` 共 3 个子进程均存活，与下一轮任务或原画建连冲突（`wg0` 抓包实锤切原画后 8 个子进程继续残留 `450 ms`）。
- **Bug 2（切原画连接池竞争与空档代次竞态）**：`showClip()` 原顺序先调 `updateDemand()` 与 4 路 `mountCell()` 起新原画请求，最后才 `dropPrefetch()` 与 `releaseVideo()` 销毁旧 4 路 480P `hls.js`；且保留原画洁净 URL（无 `&g=` 以保持浏览器缓存命中）时，若快速跳转空档期 `_active_streams` 暂空，`_cancel_watch_streams(gen=0)` 不推进 `_watch_gens`，导致在途旧 480P 分片 `_is_watch_gen_obsolete=False` 被放行。
- **Bug 3（桌面四路原画暂停态缓冲死锁）**：Node 抽取真实 `syncOverview()` / `recoverNativeStall()` 模拟 30 秒复现：四路中任一路触发 `onwaiting -> holdOverview()` 暂停后，Chromium 收紧暂停态预读至 `1.4 s`（`readyState=2`），低于旧门槛 `recoverNativeStall(>=2.2s)` 与 `nativeReady(>=2.5s)`，结果 `unlockedAt=null, nudges=0, playCalls=0` 永久死锁。
- **Bug 4（iPhone 原画中段 GOP 特斯拉录像误返 `415`）**：用户 iPhone `wg0` 实测抓包中 `SentryClips/2026-12-01_12-54-37` 两段录像（`12-49-30-back.mp4`、`12-50-30-right_repeater.mp4`）因车机在 GOP 中间切分使 `stss[0]=18`（片头 17 帧无参考帧孤儿 P 帧 ~0.47 s），被 `_build_orig_hls_index()` 的 `sync_indices[0] != 0` 直接拒成 `415`，迫使 iPhone 回退 26~36 MB 整文件直读拖慢四路。

## 2. 工程改动清单
- **[vpu_codec.py](../../vpu_codec.py)**：
  - `kill_proc_tree()` 在 `proc.poll()` 之外通过 `os.killpg(pgid, 0)` 持续确认整个进程组清空，超时向整组补发 `SIGKILL` 并短时等待组内清零。
- **[sentry-viewer.py](../../sentry-viewer.py)**：
  - 新增 `snapshotHoldCanvas()` / `attachHoldCanvas()` 并扩展 `armSingleHold(..., preCanvas)`；`showClip()` 调整为先判复用/预取并抓取必要定格画布 → 立刻 `dropPrefetch()` 与 `releaseVideo()` 释放全部非复用旧连接 → 再发 `updateDemand()` 与 4 路 `mountCell()`；
  - 后端新增 `_watch_preview_gens` 与 `_record_watch_gen(..., is_preview=True)`，`_cancel_watch_streams(gen=0, permanent=False)` 按 `max(gen, max_active_gen+1, last_preview_gen+1)` 幂等推进代次（兼顾原画洁净 URL 缓存与防重复并发过推）；
  - `recoverNativeStall()` 将暂停态微推阈值降至 `0.8 s`（播放态 `1.5 s`），`syncOverview()` `nativeReady()` 将微推后放行阈值降至 `1.0 s`（或 `atEndBuf`），并加固 `armSourceStart` 避免四路对齐期误判自动播放拦截；
  - `_build_orig_hls_index()` 兼容 `sync_indices[0] > 0`（前置孤儿 P 帧总时长 `<= 5.0 s` 时跳过孤儿帧并将其 tick 并入首个真实 IDR，首片从 `tfdt=0` 起播无空洞且后续全片与其余三路精确同步）。
- **[scripts/install-f50.py](../../scripts/install-f50.py)、[scripts/setup-wizard.py](../../scripts/setup-wizard.py)、[README.md](../../README.md)、[docs/INSTALL-F50.md](../INSTALL-F50.md)**：
  - 首次安装与覆盖新建 `auth.conf` 未自定义密码时统一写入 `pass=admin`（会话签名 `secret` 保持独立随机密钥）；网页安装向导与 `--cli` 向导取消 24 位随机密码，密码框留空/回车即用默认 `admin`；同步更新文档说明。
- **单元测试补充**：
  - [tests/test_video_codec.py](../../tests/test_video_codec.py)：新增 `test_kill_proc_tree_waits_for_group_orphans_and_cancel_blocks_gap_race`；
  - [tests/test_overview_recovery.cjs](../../tests/test_overview_recovery.cjs)：新增第 18 组（桌面四路原画 `rs=2, lead=1.4s` 1.5s 内自动解卡）与第 19 组（`showClip` 先断旧流再 `updateDemand`/`mountCell`）；
  - [tests/test_orig_faststart.py](../../tests/test_orig_faststart.py)：补充 `stss[0]=18` 中段 GOP 无损切片及 `>5s` 异常间隔拒绝用例；
  - [tests/test_install_f50.py](../../tests/test_install_f50.py)、[tests/test_setup_wizard.py](../../tests/test_setup_wizard.py)：补充默认密码 `admin`、留空通过与短密码校验断言。

## 3. 本地回归与 F50 真机验收
- **本地全量回归**：
  - `py_compile`（`vpu_codec.py`、`sentry-viewer.py`、`install-f50.py`、`setup-wizard.py`）与内嵌 JS `node --check` 全部通过；
  - Python 播放核心单测 **91/91** 通过，安装向导单测 **47/47**（`test_install_f50` 28 + `test_setup_wizard` 13 + `test_deploy_layer1` 6）通过；
  - 前端 Node 单测 **13/13** 全部通过。
- **F50 真机验证（`10.10.1.240`，`PID 17652`）**：
  - `kill_proc_tree()` 实测：`sh` + `ffmpeg` + `vpu_h265_enc` + `ffmpeg_mux` 4 进程在 **`167.7 ms`** 内全部退出，**`0` 孤儿残留**；
  - `_cancel_watch_streams(gen=0)` 实测：4 次洁净原画请求后 `_watch_gens=11`（`g=10` 拦截 = `True`，下一次 `g=12` 放行 = `True`）；
  - 用户 iPhone `wg0` 实测抓包（3,989 行 / 1,442 请求）：480P 切原画时 4 条旧连接 **`0 ms`** 内 `TCP_FIN` 释放、`POST /api/live/demand` 中位 **`2.7 ms`**、切原画期间 **0 孤儿进程**、`orig-hls/part.m4s` 中位 TTFB **`51.6 ms`**、`/api/playback-source` **`0` 次**、2.5 分钟持续快跳最高温度 **`59.6°C`**；
  - 中段 GOP 切片真机实测：`12-49-30-back.mp4`（`37` 片，`59.962s`）与 `12-50-30-right_repeater.mp4`（`31` 片，`59.737s`）均正常生成合法首片（`seg0_start_sample=17`, `tfdt=0`）；全盘抽检 **120/120** 特斯拉 MP4 文件 **`0` 次 `415`**。
