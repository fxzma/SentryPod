# F50 安装、升级与运维指南

本指南说明如何在 ARM64 中兴 F50（OpenWrt / MU300-Linux）上完成全新安装、安全原地升级、可选远程访问配置、存储容量规划以及故障排查。

---

## 1. 硬件与固件前置条件

安装脚本不负责原厂系统刷机、Bootloader 解锁，也不会对物理存储卡自动分区或格式化。开始前请确认目标设备满足以下条件：

- **架构与系统**：AArch64 / ARM64，运行兼容 OpenWrt / procd 的固件（支持 `/etc/rc.common`、procd、cron），且可通过 SSH 以 `root` 登录。
- **内核能力**：已内建或加载 `ext4`、`exfat`、`configfs`、`loop`、`usb_f_mass_storage` 支持，并具备可用的 USB Device 控制器（UDC）与基础 USB Gadget 配置（安装器保留固件原有的网卡、串口等功能，仅挂载 `mass_storage`）。
- **基础工具**：`blkid`、`flock`、`mount`、`umount`、`readlink`、`setsid`、`losetup`（联网安装模式由 `bootstrap-f50.sh` 自动补齐，离线完整包由 `runtime/` 自带）。
- **数据存储**：已准备好的 ext4 数据分区（推荐 128 GiB 及以上 TF 卡或大容量分区，默认挂载点 `/mnt/mmc`）。

可先在设备 SSH 终端核对基础环境：

```sh
cat /etc/openwrt_release
uname -m
command -v apk || command -v opkg
blkid
cat /proc/mounts
```

---

## 2. 方式一：联网一键部署与原地升级（推荐）

设备可访问互联网时，直接拉取仓库并运行 [bootstrap-f50.sh](../bootstrap-f50.sh) 即可自动完成：

1. 通过 `apk`（OpenWrt 25.12+）或 `opkg` 自动补齐 `python3`、`flock`、`blkid`、`losetup`、`ca-bundle`、`curl` 等缺失系统依赖；
2. 校验或自动下载 ARM64 静态 `ffmpeg` / `ffprobe` 并安装到 `/usr/bin`（优先复用随包 `media/` 或已达标的系统版本，支持自定义镜像源与 SHA-256 校验）；
3. 检查或按参数挂载已有 ext4 数据分区到 `/mnt/mmc`（绝不自动格式化）；
4. 调用 `install.sh` 完成全新安装或安全原地升级，并可选安装水印中文字体 `NotoSansSC.ttf`；
5. 若传入 `--env <device.env>`，自动配置 WireGuard、DDNS 看门狗、dnsmasq 转发、备用 SSH 反代、推送与存储策略。

### 全新安装

```sh
git clone https://github.com/fxzma/f50-device-source.git
cd f50-device-source

# 1) 只读预检（不写入设备、不修改服务或 USB）
sh bootstrap-f50.sh --check

# 2) 执行全新安装并启动服务
# 若 /mnt/mmc 尚未挂载，可用 --card-dev 或 --card-uuid 指定已有 ext4 分区
sh bootstrap-f50.sh --apply --start --card-dev /dev/mmcblk1p1
```

### 安全原地升级

对已安装设备升级程序与脚本，保留 `auth.conf`、`notify.json`、`storage.json`、`settings.json`、`/etc/tesla-sentry.conf`、`teslacam.img` 与全部历史录像，且不中断当前车机 USB 导出：

```sh
cd f50-device-source
git pull
sh bootstrap-f50.sh --upgrade --start
```

> 如需同步更新 `/etc/init.d/` 服务脚本，可附加 `--update-init`。

### 常用引导参数

| 参数 | 说明 |
| --- | --- |
| `--check` | 默认模式；仅预检环境、依赖与容量，不改动设备 |
| `--apply` | 在全新设备上安装并生成配置、凭据与 exFAT 镜像 |
| `--upgrade` | 在已有设备上安全原地升级代码与脚本 |
| `--start` | 安装或升级完成后立即启动/重启服务并检查健康接口 |
| `--card-dev <dev>` / `--card-uuid <uuid>` | `/mnt/mmc` 未挂载时自动挂载指定已有 ext4 分区 |
| `--size-gb <N>` / `--archive-gb <N>` / `--drive-gb <N>` | 自定义 U 盘容量、归档总额与行车记录配额（单位 GiB） |
| `--port <N>` / `--data-mount <path>` | 自定义 Web 监听端口（默认 `8080`）与数据盘挂载点（默认 `/mnt/mmc`） |
| `--ffmpeg-url <url> --ffmpeg-sha256 <hash>` | 指定自定义 ARM64 静态 FFmpeg 下载地址与 SHA-256 |
| `--env <file> [--force-config]` | 应用外置设备配置文件（见第 4 节） |
| `--skip-pkgs` / `--skip-font` / `--no-download` | 跳过包管理、字体安装或禁止联网下载 |

---

## 3. 方式二：离线完整包部署

对于无外网或希望完全固定依赖版本的环境，可使用 `scripts/build-offline-package.py` 构建的离线完整包 `f50-offline-<版本>.tar.gz`。

离线完整包内含当前版本源码、`runtime/`（Python 3.13 独立运行时、标准库、BusyBox、`blkid`、`flock`、中文字体与公共 CA 根证书）以及 `media/`（经验证的 ARM64 静态 FFmpeg / FFprobe 7.x），安装全程不联网、不调用 `apk`/`opkg`/`pip`。

将数据包上传至已挂载的数据盘后，在设备 SSH 终端执行：

```sh
cd /mnt/mmc
sha256sum -c f50-offline-<版本>.tar.gz.sha256
tar -xzf f50-offline-<版本>.tar.gz
cd f50-device-source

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

## 5. 数据盘准备与存储容量规划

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

- 浏览器打开 `http://<设备IP>:8080`，默认用户名为 `admin`，首次安装生成的随机密码与独立会话密钥保存在 `/opt/tesla-sentry/auth.conf`（权限 `0600`），通过 SSH 查看后登录即可在页面修改密码。
- 默认写入 `settings.json` 为 `{"auto_update": false}` 关闭自动更新；后续版本升级推荐使用 `sh bootstrap-f50.sh --upgrade --start`。
- 对同一版本执行重复 `--apply` 将保持幂等返回；若检测到已有不同版本或残留安装，`--apply` 会拒绝覆盖以保护数据，请改用 `--upgrade`。

---

## 7. 验证与故障排查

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
