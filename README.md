<p align="left">
  <img src="assets/sentrypod-logo.svg" alt="SentryPod" width="72" height="72">
</p>

# SentryPod

[![CI](https://github.com/fxzma/SentryPod/actions/workflows/verify.yml/badge.svg)](https://github.com/fxzma/SentryPod/actions/workflows/verify.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Platform](https://img.shields.io/badge/Platform-ARM64%20%2F%20OpenWrt-2ea44f)
![Python](https://img.shields.io/badge/Python-3.11%2B%20stdlib-3776ab)

面向中兴 F50（ARM64 / OpenWrt）的特斯拉行车记录仪与哨兵模式一体化套件：将设备模拟为车机虚拟 exFAT U 盘，在不卸载、不打断录制的条件下实时直读与归档多路录像，并提供跨端 Web 多路播放器、SEI 行车遥测仪表、带水印视频导出以及微信 / Bark / 飞书实时告警。

> 当前版本：`v26.0.54` · 完整变更见 [CHANGELOG.md](CHANGELOG.md) · 详细部署与运维见 [安装与运维指南](docs/INSTALL-F50.md)

---

## 核心特性

- **虚拟车载 U 盘与零挂载直读归档**
  - 通过 Linux USB Gadget（`usb_f_mass_storage`）将稀疏 exFAT 镜像暴露给特斯拉车机，内嵌 MU300 启动防竞态协调与定时掉盘自愈。
  - 纯 Python 标准库只读解析 exFAT 卷（兼容裸卷、MBR 与 GPT），支持「最近 1 小时零拷贝直读镜像 + 哨兵 / 手动保存 / 行车记录按策略异步归档」，全程不挂载、不打断车机录制。
- **跨端多路 Web 播放器与实时预览**
  - 自适应 4 / 6 路车载镜头，支持单路与四路全览无缝复用切换、360p / 480p / 720p / 原画流式分片转码、进度条浏览器缓存带、缺录区间标注与自动无缝跨过。
  - 针对桌面浏览器、iOS Safari（含 `ManagedMediaSource` 与原生/网页全屏拖动）及微信内置浏览器深度优化；支持跨端日历选日、深浅主题与四套界面风格、10 国语言。
- **SEI 行车遥测、三轴 G 值 HUD 与水印导出**
  - 解析特斯拉 MP4 内嵌 SEI 元数据（挡位、车速、油门/刹车、转向灯、方向盘转角、自动驾驶状态），内置 60fps 三轴加速度悬浮仪表（摩擦圆 + 垂直冲击 + 5 秒路面波形）。
  - 支持单路原片直下、零 `/tmp` 占用的流式 ZIP 打包，以及支持跨分钟裁剪、0.1 秒平滑车速水印、后台等待与随时取消的服务端合成导出。
- **多通道秒级哨兵告警**
  - 以 5 秒周期只读扫描车机 U 盘 `event.json`（毫秒级开销），支持 **微信（PushPlus）**、**Bark（iOS APNs）**、**飞书** 三通道独立开关、并发容错与一键直达对应录像回放；凭据以 `0600` 权限仅存于设备本地，接口严格脱敏。
- **可视化存储管理与录像保护**
  - 网页端全景容量条与场景预设，在线调整归档总额、行车记录配额、归档策略与低空间保护；支持行车记录自动行程分组与按最旧行程循环清理，支持锁定重要哨兵、手动保存及整段行程免受自动清理。
  - 支持网页端在线重设车机 U 盘容量（1–128 GiB，带明确清空确认、互斥锁保护与异常回退机制）。
- **向导式开箱安装、单文件安装包与 OpenWrt 原生集成**
  - 内置 **Web 图形首次安装向导**（含 6 位一次性配对码、自动识别外置 TF 卡与硬屏蔽机身内置闪存、二次确认安全分区格式化为 ext4、按卡容量自动推荐并可视化微调 U 盘/归档配额、自设管理员密码、实时安装进度流），并兼容纯 SSH 终端向导（`--cli`）。
  - 支持构建约 520 KB 的 **单文件自解压安装器（`.run`）**、**OpenWrt 25.12 原生 `.apk`（含 LuCI 菜单入口）** 与完全离线 ARM64 完整包；已有设备自动走无损原地升级（`--upgrade`），附带可选远程通道（WireGuard + DDNS 看门狗 + SSH 反代）自动化模板。

---

## 快速开始

目标设备为已刷入兼容 OpenWrt / procd 固件（如 MU300-Linux）的 ARM64 F50；**全新出厂 exFAT / 未分区 TF 卡直接插入设备即可**，安装向导会在多重硬件护栏保护下引导完成分区、格式化为 ext4、挂载、虚拟 U 盘创建与服务启动。

### 1. 方式一：单文件安装包 + 浏览器图形向导（最省心）

从构建产物或本地构建（`python3 -B scripts/build-run-installer.py`）获取单文件 `tesla-sentry-f50-<版本>.run`，上传至 F50（如 `/tmp/`）运行：

```sh
sh /tmp/tesla-sentry-f50-<版本>.run
```

运行后自动启动 **Web 首次安装向导**（默认端口 `8088`），终端会打印访问地址与 **6 位安装配对码**；在电脑或手机浏览器中打开 `http://<设备IP>:8088`，按 5 步向导点“下一步”即可完成全新初始化（支持纯 SSH 终端向导 `--cli` 或已有设备原地升级 `--upgrade --start`）。

### 2. 方式二：OpenWrt 25.12 原生 `.apk`（含 LuCI 入口）

使用由 [build-openwrt-apk.py](scripts/build-openwrt-apk.py) 或 Release 工作流构建的 `.apk` 安装包（或在 LuCI「系统 → 软件包」上传安装）：

```sh
apk add --allow-untrusted /tmp/tesla-sentry-f50-<版本>-r1.apk
```

全新设备装完包后会自动拉起首次向导服务，点击 LuCI 菜单 **服务 → SentryPod** 或访问 `http://<设备IP>:8088` 即可完成向导初始化；已有设备装包则自动执行安全原地升级。

### 3. 方式三：从仓库直接引导 / 原地升级

```sh
git clone https://github.com/fxzma/SentryPod.git
cd SentryPod

# 1) 启动 Web 图形向导（推荐全新设备，也支持 --cli 终端向导）
sh bootstrap-f50.sh --wizard

# 2) 非交互只读预检 / 全新安装 / 安全原地升级
sh bootstrap-f50.sh --check
sh bootstrap-f50.sh --apply --start --card-dev /dev/mmcblk1p1
sh bootstrap-f50.sh --upgrade --start
```

### 4. 可选：附带外置配置（远程通道 / 推送 / 存储策略）

参考 [scripts/device.env.example](scripts/device.env.example) 在本机填写 `device.env`（切勿提交到仓库）并传至设备后，可在引导时一并应用或单独执行：

```sh
sh bootstrap-f50.sh --apply --start --card-dev /dev/mmcblk1p1 --env /root/device.env
# 或单独应用远程与配置模板
sh scripts/setup-remote-access.sh --env /root/device.env --apply
```

### 5. 离线完整包部署

无外网环境可使用包含 `runtime/` 与 `media/` 的离线安装包 `f50-offline-*.tar.gz`（构建脚本见 [scripts/build-offline-package.py](scripts/build-offline-package.py)）：

```sh
cd /mnt/mmc
tar -xzf f50-offline-<version>.tar.gz
cd f50-device-source
sh install.sh --check
sh install.sh --apply --start
```

部署完成后通过 `http://<设备IP>:8080` 访问 Web 界面（默认用户名 `admin`，向导模式直接使用你设置的密码；非交互模式生成的随机密码位于 `/opt/tesla-sentry/auth.conf`，权限 `0600`）。更多参数、安全防误格规则、U 盘调容及故障排查请查阅 [安装与运维指南](docs/INSTALL-F50.md)。

---

## 系统架构

系统由 1 个启动门控服务、3 个核心运行服务与定时维护任务协同工作，所有运行时路径与配额由 `/etc/tesla-sentry.conf` 统一管理：

| 组件 | 安装位置 | 职责 |
| --- | --- | --- |
| 启动门控 | `/etc/init.d/tsf-mount` | 开机按分区 UUID 校验并挂载 ext4 数据盘，就绪后拉起其余服务 |
| 虚拟 U 盘 | `/etc/init.d/tesla-gadget` + `tesla-usb-start.sh` | 协调 MU300 USB 初始化并将 `teslacam.img` 绑定至 `mass_storage` |
| 在线同步 | `/etc/init.d/tesla-live` + `tesla-live-sync.py` | 零挂载只读解析 exFAT，按策略归档录像并推送实时就绪事件 |
| Web 查看器 | `/etc/init.d/tesla-viewer` + `sentry-viewer.py` | 内嵌前端、多路转码/直读接口、SEI 遥测、导出、存储与告警推送 |
| 定时维护 | `/etc/crontabs/root` + `tsf-maintenance.sh` | 锁车音效同步（`tesla-sync.sh`）与虚拟 U 盘掉盘自愈（`usb-selfheal.sh`） |

---

## 目录结构

| 路径 | 说明 |
| --- | --- |
| [bootstrap-f50.sh](bootstrap-f50.sh) | 联网一键环境引导、依赖安装与原地升级入口 |
| [install.sh](install.sh) | 安装器 Shell 入口（兼容离线 `runtime/` 与系统 Python） |
| [sentry-viewer.py](sentry-viewer.py) | Web 查看器服务、内嵌前端界面、流式转码、导出、存储与多通道告警 |
| [tesla-live-sync.py](tesla-live-sync.py) | 零挂载 exFAT 在线同步与归档守护进程 |
| [exfat_volume.py](exfat_volume.py)、[image_media.py](image_media.py) | exFAT 分区定位、只读媒体索引与零拷贝随机读取模块 |
| [storage_allocation.py](storage_allocation.py)、[storage_resize.py](storage_resize.py) | 存储配额校验、策略持久化与在线 U 盘镜像重建模块 |
| [scripts/](scripts) | 安装器核心、FFmpeg 校验、离线包构建、USB 协调/自愈及远程访问模板 |
| [openwrt/](openwrt) | OpenWrt `init.d` 服务脚本与 `/etc/tesla-sentry.conf` 配置示例 |
| [assets/](assets) | SentryPod 矢量与 PNG 品牌图标资源 |
| [docs/](docs) | [部署与运维指南](docs/INSTALL-F50.md) 及[历史验收记录归档](docs/verification/README.md) |
| [tests/](tests) | Python 单元测试、Node 前端回归测试、Linux chroot 启动与浏览器验证脚本 |

---

## 核心功能说明

### 录像分类与锁定保护

- 顶部分类提供 **哨兵录像**、**手动保存**、**最近 1 小时**、**行车记录** 与 **实时预览**，支持按日期（日历圆点标注有录像日期）与触发原因筛选。
- 哨兵录像、手动保存和行车记录支持在播放页锁定、解锁与删除：行车记录按整段行程统一操作（锁定行程后续追加的连续片段自动继承保护）；锁定录像免受所有自动清理，删除仅移除盒子归档副本且不修改车机 U 盘内容。
- 锁定状态记录在归档根目录 `.recording-locks.json`，删除墓碑记录在 `.pruned`，避免已删除录像被重复同步。

### 行车记录分组与时间轴缺口

- 行车记录按时间连续性与 SEI 驻车状态（P 档及静止挂挡累计超过 5 分钟）自动拆分为独立行程，并按设定配额从最旧行程循环淘汰。
- 时间轴白色区域按播放时间轴的实际无画面区间绘制（自动过滤车机正常切段缝隙，覆盖单路缺镜头与首尾空档），正常播放遇缺口时自动无缝跳过衔接，点击或悬停可查看缺口时长与对应摄像头。

### 存储分配与在线调容

- 「设置 → 存储分配」自动读取数据盘总容量，提供全景容量条与场景预设（均衡 / 行车优先 / 哨兵优先），在线调整总归档额度、行车记录上限、归档策略及低空间保护，写入 `/opt/tesla-sentry/storage.json` 并热生效，无需重启服务。
- 「调整 U 盘容量」支持 1–128 GiB，在用户明确确认后清空并重建稀疏 exFAT 镜像（保留盒子归档区），全程持有跨进程 USB 互斥锁并在异常时自动回退保护。

---

## 开发与测试

本地开发与回归测试只需 Python 3.11+ 和 Node.js（前端 `.cjs` 单测）；无需前端构建工具链。

### 运行单元测试

```sh
# 模块自检
python3 -B sentry-viewer.py --ota-check

# Python 单元测试
python3 -B -m unittest discover -s tests -p 'test_*.py' -v

# 前端交互、时间轴、实时预览与 UI 回归测试
for f in tests/*.cjs; do node "$f"; done
```

### 运行浏览器与隔离 Linux 回归（可选）

安装 `playwright`、带 `libx264` 的 `ffmpeg` 以及 Chrome/Chromium 后，可在本地回环地址运行端到端浏览器测试：

```sh
python3 tests/replay_browser.py --ffmpeg "$(command -v ffmpeg)" --chrome "$(command -v google-chrome)"
python3 tests/recording_browser.py --ffmpeg "$(command -v ffmpeg)" --chrome "$(command -v google-chrome)" --output /tmp/f50-recording-check
python3 tests/storage_browser.py --chrome "$(command -v google-chrome)" --output /tmp/f50-storage-browser
```

Linux 环境下还可使用 `busybox-static` 运行一次性 chroot 服务启动验证：

```sh
sudo python3 -B tests/install_shell_linux.py /bin/busybox
```

每次推送与 PR 均通过 [GitHub Actions](.github/workflows/verify.yml) 自动执行全量单测、chroot 启动测试、`--ota-check` 与 `libx264` 编码自检。

---

## 版本规范与更新日志

- 本项目采用三段式版本号（`主.次.修订`，如 `26.0.47`），发布历史详见 [CHANGELOG.md](CHANGELOG.md)。
- 历史版本的回归测试与实机验收报告归档于 [docs/verification/](docs/verification/README.md)。

## 致谢与开源协议

本项目基于 [baicyber/tesla-sentry-f50](https://github.com/baicyber/tesla-sentry-f50) 深度演进而来，沿用 [MIT License](LICENSE) 开源协议。
