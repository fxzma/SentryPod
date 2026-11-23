# F50 TeslaCam 设备源码

本仓库的初始版本是 2026-11-20 从 F50 读取的 `2.8.42-replay.20`。查看器提供哨兵录像、手动保存、最近一小时、行车记录、实时预览与导出。设备文件的路径、执行权限、SHA-256 和启动链接记在 [snapshot.json](snapshot.json)。

当前版本见 [CHANGELOG.md](CHANGELOG.md)。全新设备使用含 `runtime/` 和 `media/` 的离线完整包，已包含 Python、FFmpeg、FFprobe、磁盘工具和中文字体，无需联网准备这些依赖。脚本将 FFmpeg、FFprobe 固定安装到 `/usr/bin`。按 [F50 安装说明](docs/INSTALL-F50.md) 核对固件和数据盘，再执行 `sh install.sh --check`、`sh install.sh --apply --start`。安装器只支持全新 ARM64 F50/OpenWrt，拒绝覆盖旧安装；默认关闭上游自动更新。历史快照中的 UUID、开机及定时任务片段不可直接照搬到新设备。

| 仓库位置 | 用途 |
| --- | --- |
| [sentry-viewer.py](sentry-viewer.py) | 查看器服务、内嵌网页、公共播放器、转码、导出及归档管理 |
| [tesla-live-sync.py](tesla-live-sync.py) | 车载录像同步与归档 |
| [storage_allocation.py](storage_allocation.py)、[storage_resize.py](storage_resize.py) | 存储额度校验、设置持久化与 U 盘容量调整 |
| [scripts](scripts) | 设备的 USB Gadget、镜像、同步、自检和自愈脚本 |
| [openwrt](openwrt) | 四个 init 服务、开机及定时任务的项目片段、设备配置示例 |
| [tests](tests) | 与该查看器版本配套的开发机回归测试，使用临时测试目录 |

## 页面操作

顶部分类可切换哨兵录像、手动保存、最近一小时、行车记录和实时预览。录像按日期排列，可筛选日期与触发原因。播放器上方切换摄像头并显示行车状态，时间轴下方提供播放、暂停、前后十秒、锁定、删除、画质、倍速和全屏。浅色开锁表示未锁定，红色闭锁表示已锁定。

顶部状态栏每 10 秒更新 CPU 温度、CPU 占用和内存使用比例；悬停内存指标可查看已用／总量。容量区保留 U 盘、盒子归档及展开后的整盘占用；容量设置从右上角“设置”进入。

哨兵录像、手动保存和行车记录可在播放页锁定、解锁或删除。行车记录按整段行程操作，包含所有片段与视角；锁定行程后追加的连续片段也受保护。锁定录像不参与自动清理，删除前须解锁并确认。删除仅影响盒子副本，车机 U 盘内容保留，已删除的录像不会再次自动同步。最近一小时、实时预览沿用循环录像方式，不提供锁定或删除。

锁定状态保存在归档根目录的 `.recording-locks.json`，删除记录保存在 `.pruned`。两者不可通过文件管理器删除或覆盖。锁定状态异常时仍可回放，管理和清理操作会拒绝执行；锁定录像仍占用归档容量。

播放器左上角的文件夹按钮可收起或展开录像列表；手机端打开抽屉，选择录像后自动关闭。右上角“设置”打开独立页面；手机端先选择设置分类，再通过左上角“设置”返回分类列表。

## 行车记录

行车记录按录像连续性分组：相邻片段间隔超过 10 秒，或片段起始日期改变时，另起一组。列表显示每组起止时间，播放、拖动和预加载均限定在所选组内，播完后停止。

行车记录默认保留 12 GiB，可在“设置 → 存储分配”调整，未保存页面配置时使用 `TSF_DRIVE_MAX_GB`。新增完整四路片段后超过配额时，按录像时间从最旧行程开始清理，保留较新的行程。若最新一趟行程本身超过配额，则从该行程最早的分钟片段开始清理，保留最新部分。单个四路片段超过整个配额时跳过该片段，不因此清空已有归档。清理范围仅为 `DriveClips`，已清理的旧片段不会从“最近一小时”重复归档；不改动车机 U 盘中的录像。

原片缺录元数据按各摄像头分别判断，优先读取原片首尾的 Tesla 帧序号和实际帧间隔。序号不连续时估算缺失时长；序号重置、异常或帧率变化明显时不强行匹配。无可靠帧序号时，用文件名和片长估算明显断档，并扣除一秒的时间精度不确定量后判断。该方法无法保证识别无帧序号录像中的所有亚秒缺失。

所有播放页面的白色区域按播放器时间轴上的可播放区间计算：使用片段起点、实际片长和切段边界，覆盖超过 0.5 秒的无画面区间。白色与进度条等高，宽度按该区间占整条时间轴的比例绘制，不设最大宽度；不足 1 像素时保留 1 像素并对齐区间右边界。单路显示所选摄像头的缺口，全览合并各路缺口，包含整个片段缺少某个镜头及首尾无画面的情况。悬停或轻点可查看时间轴缺口时长和对应摄像头。白色区域与拖动定位使用相同时间依据；文件时间精度可能使时间轴空档与原片帧序号推算的缺录时长不同。

分组不移动或改写原视频。旧片段直达链接会定位到所属组中的原片段，下载和导出仍针对当前片段。`/api/events` 中的行车记录条目增加 `clips`（原目录名列表）和 `end`（结束时间）；`/api/timeline?cat=DriveClips&event=...` 接受组内任一原目录名，只返回该组片段，必须提供 `event`。

`/api/timeline` 的视频条目可带 `gap_before`：`previous` 为同摄像头的前一片段，`basis` 为 `sequence`（帧序号）、`clock`（粗略时间）或 `unknown`（证据不足）。可用时返回估计秒数 `seconds` 和用于显示阈值的 `minimum`；帧序号结果还包含 `missing_frames`。`unknown` 不代表已经确认录像连续。

播放页请求 `/api/timeline` 时使用 `gaps=0`，只返回片段、时长等起播所需信息，不等待原片帧序号分析；白色缺失区域仍按实际播放时间轴绘制。省略该参数或使用 `gaps=1` 时保留原有的 `gap_before` 分析结果。加载期间点击播放或暂停会立即更新按钮，录像就绪后遵循最后一次操作。

## 存储分配

设置页支持调整车机 U 盘容量、归档总容量、行车记录容量、安全预留和最低空闲空间，每项右侧的问号提供说明。容量单位为 GiB；存储卡实际容量自动读取。行车记录包含在归档总额内，归档额度属于共享数据盘上的使用限制，不创建物理分区。

“保存归档设置”在线生效，清理和同步在下一轮使用新额度，无需重启播放器。降低额度或提高空闲空间要求时，页面会确认旧录像清理影响。设置写入程序目录的 `storage.json`，优先于环境变量；可用 `TSF_STORAGE_SETTINGS` 指定其他路径。

首次部署直接创建指定容量的空白 U 盘。已部署设备通过“调整 U 盘容量”修改，支持 1～128 GiB；确认后清空车机 U 盘中的全部内容并创建空盘，盒子归档保留，取消不会改动。调整期间车机暂停录像，请保持供电。无需迁移录像或向内部存储暂存视频。具体限制及故障恢复见 [安装说明](docs/INSTALL-F50.md#存储分配与容量调整)。

## 在云端继续开发

交付顺序为：修改 → 部署到 F50 → 从实际网页验收相关功能并做播放回归 → 验证通过后提交、推送 Git 和打包归档。本机与模拟器测试用于提前发现问题；设备验证尚未完成的版本不能标记为已验收。

在已获该私有仓库权限的 Linux 云端开发环境检出 `main`。如果环境已经打开仓库，可从第二步开始。

```sh
git clone https://github.com/fxzma/f50-device-source.git
cd f50-device-source
```

使用 Python 3.11 或更高版本，在仓库根目录执行模块自检和标准库测试。测试使用合成数据，覆盖行车记录分组、导出片段、画质选择、切镜头和温控暂停恢复。

```sh
python3 -B sentry-viewer.py --ota-check
python3 -B -m unittest discover -s tests -p test_export_regressions.py -v
python3 -B -m unittest discover -s tests -p test_sentry_resume.py -v
python3 -B -m unittest discover -s tests -p test_drive_trips.py -v
python3 -B -m unittest discover -s tests -p test_drive_retention.py -v
python3 -B -m unittest discover -s tests -p test_recording_management.py -v
python3 -B -m unittest discover -s tests -p test_clip_continuity.py -v
python3 -B -m unittest discover -s tests -p 'test_storage_*.py' -v
```

如需验证页面、时间轴和连续播放，另准备 Python 包 `playwright`、带 H.264 编码器的 FFmpeg，以及支持 H.264 播放的 Chrome。下方命令会生成测试视频，在本机回环地址启动临时查看器并打开浏览器执行回归。

```sh
python3 tests/replay_browser.py --ffmpeg "$(command -v ffmpeg)" --chrome "$(command -v google-chrome)"
python3 tests/recording_browser.py --ffmpeg "$(command -v ffmpeg)" --chrome "$(command -v google-chrome)" --output /tmp/f50-recording-check
python3 tests/storage_browser.py --chrome "$(command -v google-chrome)" --output /tmp/f50-storage-browser
```

设备使用的 FFmpeg、USB 控制器、存储镜像和真实录像由 F50 提供。涉及车机枚举、真实温控或设备转码耗时的修改需在 F50 验证。设备登录配置、用户设置和录像均留在设备上。开机与定时任务文件只包含本项目的片段。
