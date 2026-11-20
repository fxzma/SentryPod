# F50 TeslaCam 设备源码

本仓库的初始版本是 2026-11-20 从 F50 读取的 `2.8.42-replay.20`。查看器提供哨兵录像、手动保存、最近一小时、行驶归档、实时预览与导出。设备文件的路径、执行权限、SHA-256 和启动链接记在 [snapshot.json](snapshot.json)。

| 仓库位置 | 用途 |
| --- | --- |
| [sentry-viewer.py](sentry-viewer.py) | 查看器服务、内嵌网页、公共播放器、转码、导出及归档管理 |
| [tesla-live-sync.py](tesla-live-sync.py) | 车载录像同步与归档 |
| [scripts](scripts) | 设备的 USB Gadget、镜像、同步、自检和自愈脚本 |
| [openwrt](openwrt) | 四个 init 服务、开机及定时任务的项目片段、设备配置示例 |
| [tests](tests) | 与该查看器版本配套的开发机回归测试，使用临时测试目录 |

## 行驶归档

行驶归档按录像连续性分组：相邻片段间隔超过 10 秒，或片段起始日期改变时，另起一组。列表显示每组起止时间，播放、拖动和预加载均限定在所选组内，播完后停止。

缺录按各摄像头分别判断，优先读取原片首尾的 Tesla 帧序号和实际帧间隔。序号不连续时估算缺失时长；序号重置、异常或帧率变化明显时不强行匹配。无可靠帧序号时，用文件名和片长估算明显断档，并扣除一秒的时间精度不确定量后判断，无法确认的小接缝不标记。该方法无法保证识别无帧序号录像中的所有亚秒缺失。

所有播放页面只标记超过 0.5 秒的缺录，使用与进度条等高的白色实心竖条，宽度按时长比例限制在 1～8 像素。单路只显示该摄像头的缺口，全览汇总各路缺口，悬停或轻点可查看估计时长及对应摄像头。元数据读取结果缓存在服务内存中，不转码或改写原片；播放时间轴仍保留原有时间定位。

分组不移动或改写原视频。旧片段直达链接会定位到所属组中的原片段，下载和导出仍针对当前片段。`/api/events` 中的行驶归档条目增加 `clips`（原目录名列表）和 `end`（结束时间）；`/api/timeline?cat=DriveClips&event=...` 接受组内任一原目录名，只返回该组片段，必须提供 `event`。

`/api/timeline` 的视频条目可带 `gap_before`：`previous` 为同摄像头的前一片段，`basis` 为 `sequence`（帧序号）、`clock`（粗略时间）或 `unknown`（证据不足）。可用时返回估计秒数 `seconds` 和用于显示阈值的 `minimum`；帧序号结果还包含 `missing_frames`。`unknown` 不代表已经确认录像连续。

## 在云端继续开发

在已获该私有仓库权限的 Linux 云端开发环境检出 `main`。如果环境已经打开仓库，可从第二步开始。

```sh
git clone https://github.com/fxzma/f50-device-source.git
cd f50-device-source
```

使用 Python 3.11 或更高版本，在仓库根目录执行模块自检和标准库测试。测试使用合成数据，覆盖行驶归档分组、导出片段、画质选择、切镜头和温控暂停恢复。

```sh
python3 -B sentry-viewer.py --ota-check
python3 -B -m unittest discover -s tests -p test_export_regressions.py -v
python3 -B -m unittest discover -s tests -p test_sentry_resume.py -v
python3 -B -m unittest discover -s tests -p test_drive_trips.py -v
python3 -B -m unittest discover -s tests -p test_clip_continuity.py -v
```

如需验证页面、时间轴和连续播放，另准备 Python 包 `playwright`、带 H.264 编码器的 FFmpeg，以及支持 H.264 播放的 Chrome。下方命令会生成测试视频，在本机回环地址启动临时查看器并打开浏览器执行回归。

```sh
python3 tests/replay_browser.py --ffmpeg "$(command -v ffmpeg)" --chrome "$(command -v google-chrome)"
```

设备使用的 FFmpeg、USB 控制器、存储镜像和真实录像由 F50 提供。涉及车机枚举、真实温控或设备转码耗时的修改需在 F50 验证。设备登录配置、用户设置和录像均留在设备上。开机与定时任务文件只包含本项目的片段。
