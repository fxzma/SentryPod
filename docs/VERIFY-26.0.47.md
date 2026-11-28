# v26.0.47 真机验收记录

- **验收日期**：2026-11-28
- **部署设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`/api/ver` 返回 `{"v": "26.0.47"}`
  - `sentry-viewer.py` SHA256：`fc69d9faee78bb1e4f100a0868da39d3da2263e7fc14e862809b546418bc040c`

## 1. 本地回归测试

- `python -B -m py_compile sentry-viewer.py scripts/install-f50.py scripts/ffmpeg-system.py`：通过
- 全量 4 块内联 `<script>` 语法校验（Node `vm.Script`）：全部通过
- Python 单测（77/77 PASS）：
  - `tests/test_install_f50.py`：19/19 PASS
  - `tests/test_ffmpeg_system.py`：13/13 PASS
  - `tests/test_deploy_layer1.py`：6/6 PASS（覆盖 `ffmpeg-system.py --ensure` 复用/下载校验、`install-f50.py --upgrade` 与 `--allow-system-ffmpeg`、`tesla-usb-start.sh` 纳管及模板零隐私泄露断言）
  - `tests/test_pushplus_notify.py`：13/13 PASS
  - `tests/test_storage_api.py`：9/9 PASS
  - `tests/test_storage_allocation.py`：7/7 PASS
  - `tests/test_storage_resize.py`：10/10 PASS
- Node 前端单测（13/13 PASS）：包含新增的 `tests/test_seek_drag.cjs`、`tests/test_missing_skip.cjs`、`tests/test_live_follow.cjs` 以及全部 10 份既有回放/缓冲/UI 回归单测。

## 2. F50 实机验收

- **播放与交互真机验收（用户实机确认通过）**：
  - iPhone 网页全屏与单路原生全屏拖动时间轴顺滑不回弹；
  - 录像片段时长尾差或整段缺镜头时不再黑屏或居中弹出「此时段无画面」，单路自动跳过缺口衔接下一段、4 路全览静默保持末帧并准时切段；
  - 实时预览最新段播完后等待新片段刷新可自动续播，末尾点击手动播放优先播放新片段或立刻刷新等待，不再跳回 1 小时前最早片段。
- **第一层部署脚本 F50 实机校验**：
  - 全部 11 个 Shell/init 脚本均为 LF 换行（0 CRLF），通过 F50 实机 `/bin/sh -n` 与 `/opt/mu300/bin/busybox ash -n` 语法检查；
  - `python3 -B scripts/ffmpeg-system.py --ensure --no-download` 在实机返回 `系统 FFmpeg/FFprobe 已就绪（来源：system）`；
  - `sh scripts/setup-remote-access.sh --env scripts/device.env.example --check` 与 `sh bootstrap-f50.sh --check --skip-pkgs --no-download` 在实机只读模式下执行正常，且正确保护已有 `/opt/tesla-sentry` 不被误覆盖。
