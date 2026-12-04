# SentryPod 安装、升级与运维指南

本指南说明如何在 ARM64 中兴 F50（OpenWrt / MU300-Linux）上完成全新安装、安全原地升级、可选远程访问配置、存储容量规划以及故障排查。

---

## 1. 硬件与固件前置条件

安装脚本不负责原厂系统刷机、Bootloader 解锁，也不会对物理存储卡自动分区或格式化。开始前请确认目标设备满足以下条件：

- **架构与系统**：AArch64 / ARM64，运行兼容 OpenWrt / procd 的固件（支持 `/etc/rc.common`、procd、cron），且可通过 SSH 以 `root` 登录。
- **内核能力**：已内建或加载 `ext4`、`exfat`、`configfs`、`loop`、`usb_f_mass_storage` 支持，并具备可用的 USB Device 控制器（UDC）与基础 USB Gadget 配置（安装器保留固件原有的网卡、串口等功能，仅挂载 `mass_storage`）。
- **基础工具**：`blkid`、`flock`、`mount`、`umount`、`readlink`、`setsid`、`losetup`（联网安装模式由 `bootstrap-f50.sh` 自动补齐，离线完整包由 `runtime/` 自带）。
- **数据存储**：插入一张外置 TF 卡（推荐 64 GiB 及以上，128 GiB 以上更佳）。**无需提前在电脑上格式化为 ext4**——全新出厂的 exFAT / FAT32 / 未分区 TF 卡可直接通过 Web 安装向导（或终端向导）在硬件防误格护栏保护下自动完成 MBR 单分区、ext4 格式化与挂载。

可先在设备 SSH 终端核对基础环境：

```sh
cat /etc/openwrt_release
uname -m
command -v apk || command -v opkg
blkid
cat /proc/mounts
```

---

## 2. 方式一：单文件 `.run` 安装器 / Web 图形安装向导（推荐）

最接近手机/路由器装插件的零门槛方式：下载单个自解压文件 `sentrypod-<版本>.run`（也可通过 `python3 -B scripts/build-run-installer.py` 本地构建），上传到 F50 的 `/tmp/` 目录后直接运行：

```sh
sh /tmp/sentrypod-<版本>.run
```

> 若已在设备上拉取仓库，直接执行 `sh bootstrap-f50.sh --wizard` 效果完全一致。

### Web 图形首次安装向导流程

1. 运行后自动补齐 Python 运行环境并启动临时 Web 向导（默认监听 `8088` 端口），终端会打印访问地址与一次性 **6 位安装配对码**（同时以 `0600` 权限写入 `/tmp/tsf-setup-token`）。
2. 在手机或电脑浏览器打开 `http://<F50-IP>:8088/`，输入 6 位配对码解锁：
   - **第 1 步 · 环境自检**：自动核对架构、OpenWrt/procd、USB Gadget/UDC 与基础工具状态；若检测到已有 SentryPod 安装，直接提供「安全原地升级」；若检测到上游旧主线或其他不兼容旧版本，自动列出具体不兼容项并提示选择 **「覆盖安装（保留录像与凭据，自动备份迁移旧配置）」** 或 **「清除旧安装并全新重装（输入 `CLEAR` 二次确认）」**。
   - **第 2 步 · 外置 TF 卡识别与初始化**：
     - 后端通过 [prepare-card.py](../scripts/prepare-card.py) **硬屏蔽机身内置 eMMC、系统根/overlay/opt 所在盘、只读卡、小于 16 GiB 磁盘以及安装程序自身所在磁盘**，绝不会误格机身闪存；
     - 已有 ext4 分区可一键直接挂载；新卡（exFAT / 未分区）在明确警示并**准确输入设备名（如 `mmcblk1`）二次确认**后，自动创建 MBR 单分区 `/dev/mmcblk1p1` + `ext4`（卷标 `TSF_DATA`，保留块 1%）并挂载至 `/mnt/mmc`。
   - **第 3 步 · 可视化容量分配**：自动读取 TF 卡真实可用容量，提供「均衡推荐 / 行车记录优先 / 哨兵留存优先」一键预设与联动滑块，实时换算可存行车小时数与哨兵条数。
   - **第 4 步 · 账号与服务配置**：可选自定义 `admin` 登录密码（留空则使用默认密码 `admin`，安装后可在网页设置页随时修改）、Web 监听端口（默认 `8080`）、可选水印中文字体与可选推送通知（PushPlus / Bark / 飞书）。
   - **第 5 步 · 实时安装进度与跳转**：实时展示依赖安装、FFmpeg 校验下载、`teslacam.img` 虚拟 U 盘创建与服务启动日志；完成后永久锁定向导接口并提供一键打开主界面的入口。

### 纯 SSH 终端向导与命令行模式

无浏览器环境可使用相同的安全护栏跑 SSH 终端交互向导，或走非交互命令：

```sh
# 1) SSH 终端交互向导（一步步选卡、确认格式化、设容量与密码）
sh bootstrap-f50.sh --cli

# 2) 只读预检（不写入设备）
sh bootstrap-f50.sh --check

# 3) 命令行全新安装（已有 ext4 分区）
sh bootstrap-f50.sh --apply --start --card-dev /dev/mmcblk1p1

# 4) 命令行显式确认格式化外置 TF 卡并安装（谨慎：清空目标卡全部数据）
sh bootstrap-f50.sh --apply --start --format-card mmcblk1 --confirm-wipe mmcblk1
```

### 安全原地升级

对已安装设备升级程序与脚本，保留 `auth.conf`、`notify.json`、`storage.json`、`settings.json`、`/etc/tesla-sentry.conf`、`teslacam.img` 与全部历史录像，且不中断当前车机 USB 导出：

```sh
sh /tmp/sentrypod-<版本>.run --upgrade --start
# 或在仓库目录内执行：
sh bootstrap-f50.sh --upgrade --start
```

> 如需同步更新 `/etc/init.d/` 服务脚本，可附加 `--update-init`。

### 常用引导参数

| 参数 | 说明 |
| --- | --- |
| `--wizard` / `--web` | 启动 Web 图形首次安装向导（默认端口 `8088`，`.run` 安装器无参数默认模式） |
| `--cli` | 启动 SSH 终端交互安装向导 |
| `--check` | 只读预检环境、依赖与容量，不改动设备（`bootstrap-f50.sh` 默认模式） |
| `--apply` | 在全新设备上非交互安装并生成配置、凭据与 exFAT 镜像 |
| `--upgrade` | 在已有设备上安全原地升级代码与脚本 |
| `--start` | 安装或升级完成后立即启动/重启服务并检查健康接口 |
| `--wizard-port <N>` | 自定义 Web 安装向导监听端口（默认 `8088`） |
| `--card-dev <dev>` / `--card-uuid <uuid>` | `/mnt/mmc` 未挂载时自动挂载指定已有 ext4 分区 |
| `--format-card <disk> --confirm-wipe <disk>` | 非交互初始化外置 TF 卡为 MBR 单分区 ext4（须通过硬件防误格护栏且确认词精确匹配磁盘名） |
| `--existing <overwrite\|clean> [--confirm-clean]` | 检测到不兼容旧版本时的处理方式：`overwrite` 覆盖程序并备份迁移旧配置（保留录像与凭据）；`clean` 配合 `--confirm-clean` 清除旧安装与 `tesla-sentry/` 残留后全新重装 |
| `--size-gb <N>` / `--archive-gb <N>` / `--drive-gb <N>` | 自定义 U 盘容量、归档总额与行车记录配额（单位 GiB） |
| `--port <N>` / `--data-mount <path>` | 自定义 Web 监听端口（默认 `8080`）与数据盘挂载点（默认 `/mnt/mmc`） |
| `--ffmpeg-url <url> --ffmpeg-sha256 <hash>` | 指定自定义 ARM64 静态 FFmpeg 下载地址与 SHA-256 |
| `--env <file> [--force-config]` | 应用外置设备配置文件（见第 4 节） |
| `--skip-pkgs` / `--skip-font` / `--no-download` | 跳过包管理、字体安装或禁止联网下载 |

---

## 2.5 OpenWrt 25.12 原生 `.apk` 安装包（含 LuCI 入口）

除单文件 `.run` 外，项目提供 [scripts/build-openwrt-apk.py](../scripts/build-openwrt-apk.py) 与 GitHub Actions 工作流 [.github/workflows/release-packages.yml](../.github/workflows/release-packages.yml)，可直接构建 OpenWrt 25.12 原生 `.apk` 包（内置依赖声明、首次向导服务 `tesla-setup` 及 LuCI 菜单「服务 → SentryPod」）：

```sh
# 在 F50 SSH 中安装（或通过 LuCI「系统 -> 软件包」上传安装）
apk add --allow-untrusted /tmp/sentrypod-<版本>-r1.apk
```

- **全新设备**：安装后自动启用 `tesla-setup` 启动 Web 安装向导，点击 LuCI 菜单 **服务 → SentryPod** 或打开 `http://<F50-IP>:8088/` 即可一步步完成初始化；完成后 `tesla-setup` 自动禁用退出。
- **已安装设备**：`post-install` 检测到 `/etc/tesla-sentry.conf` 或 `installation.json` 后自动走安全原地升级，不触碰数据盘和录像。
- **卸载保护**：`apk del sentrypod` 仅停止向导服务并移除安装器文件，不会删除 `/mnt/mmc` 上的录像与配置。

---

## 3. 方式二：离线完整包部署

对于无外网或希望完全固定依赖版本的环境，可使用 `scripts/build-offline-package.py` 构建的离线完整包 `sentrypod-offline-<版本>.tar.gz`。

离线完整包内含当前版本源码、`runtime/`（Python 3.13 独立运行时、标准库、BusyBox、`blkid`、`flock`、中文字体与公共 CA 根证书）以及 `media/`（经验证的 ARM64 静态 FFmpeg / FFprobe 7.x），安装全程不联网、不调用 `apk`/`opkg`/`pip`。

将数据包上传至已挂载的数据盘后，在设备 SSH 终端执行：

```sh
cd /mnt/mmc
sha256sum -c sentrypod-offline-<版本>.tar.gz.sha256
tar -xzf sentrypod-offline-<版本>.tar.gz
cd sentrypod

sh install.sh --check
sh install.sh --apply --start
```

- 请务必在数据盘使用 `tar` 解包以保留文件执行权限，避免解压到容量有限的 `/tmp` 或根分区。
- 独立运行时复制到 `/opt/tesla-sentry/runtime`，不覆盖系统 Python；FFmpeg 与 FFprobe 安装到 `/usr/bin/ffmpeg` 与 `/usr/bin/ffprobe`，校验失败时自动回滚原文件。
- `bootstrap-f50.sh` 检测到随包 `media/` 或 `runtime/` 时也会自动优先走离线校验路径。

---

## 4. 方式三：可选外置自动化配置

仓库提供不含任何敏感信息的配置模板 [scripts/device.env.example](../scripts/device.env.example) 与自动化脚本 [scripts/setup-remote-access.sh](../scripts/setup-remote-access.sh)，可用于按需自动配置：

- **WireGuard 远端回连 + DDNS 权威解析看门狗**（[scripts/wg-home-watchdog.sh](../scripts/wg-home-watchdog.sh)，支持权威 NS 优先、公共 DNS 与运营商 DNS 兜底、防脏缓存与断线自动恢复）；
- **dnsmasq 定向域名转发**（为 DDNS 域名指定权威/公共上游，绕开运营商陈旧缓存）；
- **备用 SSH 反向代理救援通道**（可选 `sing-box` Shadowsocks 隧道 + `autossh`）；
- **多通道推送与存储策略初始化**（生成 `0600` 权限的 `notify.json` 与 `storage.json`）。

使用方式：

```sh
# 1) 在本机复制模板并填写真实参数（*.env 与 device.env 已被 .gitignore 忽略，切勿提交）
cp scripts/device.env.example device.env

# 2) 上传到设备后先只读校验，再应用
sh scripts/setup-remote-access.sh --env /root/device.env --check
sh scripts/setup-remote-access.sh --env /root/device.env --apply
```

也可以在首次引导时通过 `sh bootstrap-f50.sh --apply --start --env /root/device.env` 一步完成。默认不会覆盖设备上已有的 `notify.json` 或 `storage.json`，如需覆盖请附加 `--force-config`。

---

## 5. 标准目录结构、数据盘准备与存储容量规划

### 统一标准目录（全设备一致）

为避免不同固件或历史脚本产生分散路径（如 `/mnt/mu300-disk`、`teslacam64.img`、`/mnt/mmc/archive` 或 `/dev/loop*` 循环镜像盘），SentryPod 在首次部署与覆盖安装阶段均强制统一为以下标准布局：

| 项目 | 标准路径 / 要求 | 说明 |
| --- | --- | --- |
| 外置 TF 卡挂载点 | `/mnt/mmc` | 须为物理外置 `ext4` 分区（拒绝 `/dev/loop*`），由 `/etc/rc.d/S08tsf-mount` 按 `TSF_CARD_UUID` 开机挂载 |
| 数据根目录 | `/mnt/mmc/tesla-sentry` | 与 TF 卡其它用户文件完全隔离 |
| 车机虚拟 U 盘镜像 | `/mnt/mmc/tesla-sentry/teslacam.img` | 供车机循环录制的稀疏 exFAT 镜像 |
| 录像归档目录 | `/mnt/mmc/tesla-sentry/archive` | 哨兵、手动保存、行车记录及锁车音效归档 |
| 缓存与日志目录 | `/mnt/mmc/tesla-sentry/cache`、`logs` | 缩略图/转码缓存与服务日志（绝不写入 `/opt/mu300`） |
| 程序与主配置 | `/opt/tesla-sentry`、`/etc/tesla-sentry.conf` | 主配置由安装器统一生成并写入真实 `TSF_CARD_UUID` |

> 若旧设备原将外置 TF 卡挂载在 `/mnt/mu300-disk` 或将镜像命名为 `teslacam64.img`，选择 **覆盖安装** 时安装器会自动将其统一挂载到 `/mnt/mmc` 并以同分区零拷贝方式归位至 `/mnt/mmc/tesla-sentry/`（完整保留全部历史录像与 U 盘数据）。
>
> **MU300 开机 USB 单次快速出盘协调**：全新安装与覆盖安装时，安装器通过 [scripts/mu300-usb-boot.py](../scripts/mu300-usb-boot.py) 自动为原版 MU300 固件的 `10-mu300-usb`、`mu300-usb-reset` 与 `mu300-adbd` 注入带备份的可逆协调判断并启用 `/etc/mu300/usb-storage-boot`，消除插在特斯拉车机上开机 10s / 48s 的重复 USB 重枚举（在网页「设置」中关闭 USB ADB 后开机约 17 秒即可一次挂载 U 盘；如需随时还原原版 MU300 脚本，执行 `python3 -B /opt/tesla-sentry/mu300-usb-boot.py --revert`）。

### 挂载 ext4 数据盘

若 `/mnt/mmc` 尚未挂载，先通过 `blkid` 查出数据分区 UUID 并手动挂载（或直接交给 `bootstrap-f50.sh --card-dev / --card-uuid`）：

```sh
mkdir -p /mnt/mmc
mount -t ext4 -o noatime "$(blkid -U '<数据分区UUID>')" /mnt/mmc
```

### 容量配额规划

默认容量预算为 **112 GiB**（64 GiB 车载虚拟 U 盘 + 34 GiB 归档总额 + 4 GiB 缓存预算 + 10 GiB 空闲余量）。`/opt` 分区在源码安装模式下需至少 128 MiB 可用空间，离线完整包模式下约需 280 MiB。

小容量存储卡可在安装时降低配额（行车记录配额包含在归档总额内，例如 16 + 12 + 4 + 10 = 42 GiB）：

```sh
sh bootstrap-f50.sh --apply --start --size-gb 16 --archive-gb 12 --drive-gb 4
```

> 虚拟 U 盘镜像为稀疏文件，但容量预检严格按写满后的上限校验，防止后期撑爆磁盘。

### 存储分配与在线 U 盘调容

部署后可在 Web 界面 **设置 → 存储分配** 中在线调整（单位为 GiB，1 GiB = 1024³ 字节）：

- **归档总容量**：哨兵、手动保存、最近 1 小时与行车记录共用上限。
- **行车记录容量**：归档总额内分配给行车记录的配额。
- **归档策略**：可独立开关哨兵、手动保存与最近 1 小时归档（最近 1 小时默认零拷贝直读镜像；行车记录始终开启归档）。
- **安全预留 / 最低空闲空间**：低于最低空闲空间时暂停新同步，触发低空间清理时恢复至安全预留目标。

上述配置写入 `/opt/tesla-sentry/storage.json`（优先于 `/etc/tesla-sentry.conf`），保存后在下一轮扫描自动热生效，无需重启播放器。

**在线调整 U 盘容量（1–128 GiB）**：
- 通过「调整 U 盘容量」创建新的空白稀疏 exFAT 镜像并重新导出，不修改物理分区表，**盒子归档区录像完全保留**；
- 调整会清空车机 U 盘中的全部文件，需在页面明确确认后才会执行（请先结束 U 盘文件管理并在调整期间保持供电）；
- 若调整中途遭遇意外断电导致 `teslacam.img.resize-state` / `.resize-new` / `.resize-backup` 残留，同步与 USB 自动恢复会自动保持暂停，待现场核验挂载、loop 与镜像完整性后再恢复导出，切勿盲目删除 `.resize-backup`。

---

## 6. 安装产物与服务清单

安装完成后，设备上的目录与文件分布如下：

| 路径 | 说明 |
| --- | --- |
| `/opt/tesla-sentry/` | 主程序、模块、运维脚本、安装清单、登录凭据（`auth.conf`）及运行设置 |
| `/etc/tesla-sentry.conf` | 本机分区 UUID、UDC 控制器、目录路径、默认配额与端口配置 |
| `/usr/bin/ffmpeg`、`/usr/bin/ffprobe` | 经编解码与滤镜自检的 AArch64 静态音视频工具 |
| `/mnt/mmc/tesla-sentry/teslacam.img` | 预置 `TeslaCam/` 目录的稀疏 exFAT 虚拟 U 盘镜像 |
| `/mnt/mmc/tesla-sentry/archive/` | 哨兵录像、手动保存、行车记录归档与锁定/清理元数据 |
| `/mnt/mmc/tesla-sentry/cache/` | 缩略图、分片转码及遥测缓存 |
| `/mnt/mmc/tesla-sentry/logs/` | 同步与 USB 运维日志 |
| `/etc/init.d/` | `tsf-mount`（注册开机启动）、`tesla-gadget`、`tesla-live`、`tesla-viewer` |
| `/etc/crontabs/root` | 追加项目专属定时维护区块，完整保留系统原有定时任务 |

### 首次登录与升级说明

- 浏览器打开 `http://<设备IP>:8080`，默认用户名为 `admin`，未自定义密码时默认密码为 `admin`（凭据与独立会话密钥保存在 `/opt/tesla-sentry/auth.conf`，权限 `0600`），登录后可在网页设置页随时修改密码。
- 默认写入 `settings.json` 为 `{"auto_update": false}` 关闭自动更新；后续版本升级推荐使用 `sh bootstrap-f50.sh --upgrade --start`。
- 对同一版本执行重复 `--apply` 将保持幂等返回；若检测到已有不同版本或残留安装，`--apply` 会拒绝覆盖以保护数据，请改用 `--upgrade`。

---

## 7. 验证与故障排查

### 7.1 一键导出脱敏诊断包（「详细日志录制」与离线抓包）

- **网页端（推荐）**：打开 `http://<F50-IP>:8080` → **设置 → 详细日志录制**，开启开关（零重启热切换 `DEBUG`，支持填写一句话故障备注，满 30 分钟自动停止并保留包）→ 复现问题 → 关闭开关后自动触发下载 `sentrypod-diag-YYYYMMDD-HHMMSS.tar.gz`，并在界面常驻绿色原生手动下载按钮（兼容 iOS Safari 与车载浏览器）；平时无需开开关，也可点击右上角「下载当前诊断包」直接导出系统快照与异常黑匣子。
- **SSH 离线兜底**（网页打不开时）：
  ```sh
  python3 -B /opt/tesla-sentry/diag_logger.py -o /tmp/sentrypod-diag.tar.gz --note "故障现象描述"
  ```
- 所有诊断包均强制自动脱敏密码、Cookie、推送密钥与位置字段，绝不包含录像画面或缩略图；AI 助手可直接按 [docs/AI-INSTALL.md](AI-INSTALL.md) 第 5 节拆包定因。

### 服务与接口检查

```sh
/etc/init.d/tesla-live running
/etc/init.d/tesla-viewer running
python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check
/opt/tesla-sentry/ffmpeg-system.py --check
logread -e tsf-mount
```

离线完整包环境下，请将上述 `python3` 替换为 `/opt/tesla-sentry/runtime/bin/python3`。首次部署完成后建议重启一次设备，确认冷启动自动挂载数据盘、车机 U 盘枚举、实时同步与 Web 回放均可自动恢复。

### 常见报错与处理

| 现象 / 报错 | 原因与处理 |
| --- | --- |
| 提示目标已有安装并拒绝 `--apply` | 目标设备已有旧安装或上次安装中断；原地升级请改用 `--upgrade`，或核对 `/opt/tesla-sentry` 与 `/tmp/tsf-install.lock` 后排查 |
| `ext4` / UUID 校验失败 | 数据盘未挂载、非 ext4 或处于只读状态；服务不会回退到系统根分区写录像，请先排查 TF 卡挂载状态 |
| `libx264` / 解码器 / 滤镜检查失败 | 系统 FFmpeg 缺少 H.264 编解码或字幕滤镜；请运行 `python3 -B scripts/ffmpeg-system.py --ensure` 或使用离线完整包重新安装 |
| Gadget / mass storage 校验失败 | 固件未准备 USB Gadget / UDC 环境，或已有其他占用的 U 盘导出；请检查 `/sys/kernel/config/usb_gadget/` 与 `/sys/class/udc/` |
| 启动异常或车机未识别 U 盘 | 检查 `logread` 与 `/mnt/mmc/tesla-sentry/logs/tesla-gadget.log`，修复后执行 `/etc/init.d/tsf-mount start` |

参考文档：[Linux USB Gadget configfs](https://docs.kernel.org/usb/gadget_configfs.html) · [FFmpeg libx264 编码文档](https://ffmpeg.org/ffmpeg-codecs.html#libx264_002c-libx264rgb)
