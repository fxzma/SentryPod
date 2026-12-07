<p align="left">
  <img src="assets/sentrypod-logo.svg" alt="SentryPod" width="72" height="72">
</p>

# SentryPod

[![CI](https://github.com/fxzma/SentryPod/actions/workflows/verify.yml/badge.svg)](https://github.com/fxzma/SentryPod/actions/workflows/verify.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Platform](https://img.shields.io/badge/Platform-F50%20ARM64%20%2F%20OpenWrt-2ea44f)
![Python](https://img.shields.io/badge/Python-3.11%2B%20stdlib-3776ab)

专为中兴 F50 打造的特斯拉行车记录仪与哨兵模式一体化套件：把 F50 变成插在车机上即可使用的**智能虚拟 U 盘**——不用拔卡、不打断车机录制，随时通过手机或电脑远程查看录像、接收秒级哨兵告警、导出带行车数据的视频，并在网页里直观管理存储、在线升级与一键录制诊断日志。

围绕车载长期使用的三大核心诉求深度打磨：**更省空间、更护卡的 TF 卡高可用方案**、**速度快且不发热的 F50 硬件视频加速**，以及**平时零开销、出问题一键导出脱敏日志的排障体验**。

> 当前已发布版本：`v26.6.8` · 更新记录见 [CHANGELOG.md](CHANGELOG.md) · 详细运维手册见 [安装与运维指南](docs/INSTALL-F50.md) · AI 助手专用手册见 [docs/AI-INSTALL.md](docs/AI-INSTALL.md)

---

## 核心亮点

### 1. TF 卡高可用、寿命更长、可用空间更大
- **免拷贝直读，空间不再腰斩**：支持直接从车机虚拟 U 盘读取播放（实时预览、最近 1 小时、哨兵与手动保存均可免拷贝直读），不再把全部录像双份复制；重要录像支持**全分类一键锁定保护**（锁定后自动存入归档区防循环覆盖）。
- **极简两区存储分配 & 256G 双存储分工**：在「设置 → 存储分配」通过可视化滑块直观分配 **车机 U 盘** 与 **盒子归档区**（支持一键将剩余空间全部分配给归档区并展示已锁定占用）；256G 存储版可免插 TF 卡直接使用机身空间，或自由分工机身与外置卡。
- **大幅减少擦写 + 断电自愈**：在线预览临时分片优先走内存盘，避免反复擦写 TF 卡；内置开机单次快速出盘、异常断电调容自愈与慢速插卡自动补挂机制，未插卡时管理网页也可正常打开。

### 2. F50 硬件视频加速：速度快、机身不发热
- **多视角回看与拖动秒级响应**：充分发挥 F50 硬件视频编解码能力，单路/四路回看、进度条跨分钟跳转、切换清晰度与水印视频导出都流畅跟手。
- **四档功耗与画质自选**：在「设置 → 视频编解码」提供 **性能最强 / 均衡推荐 / 温度最低 / 纯软解** 四档模式与 **H.265 / H.264** 切换，默认均衡模式兼顾秒开体验与凉爽机身，不兼容环境自动平滑回退。

### 3. 跨端流畅回看、行车仪表、多通道推送与一键诊断
- **手机与电脑开箱即看**：自适应 4 / 6 路镜头、日历筛选、自动跳过无画面空档、深浅主题与换肤、9 国语言，深度适配桌面浏览器、iPhone Safari 与微信内置浏览器；支持读取内嵌车辆状态（车速、挡位、油门/刹车、转向灯、方向盘转角、辅助驾驶与 G 值）并合成带水印视频导出。
- **秒级哨兵告警推送**：支持 **微信（PushPlus）**、**Bark（iOS）**、**飞书（私聊视频/图文/群机器人）** 三通道并发推送，凭据仅存设备本地。
- **一键「详细日志录制」与自动脱敏诊断包**：平时零开销运行，遇到异常时在网页打开开关复现再关闭即可导出完整脱敏诊断包，方便自己、开发者或 AI 秒级定位根因。

---

## 适用硬件与机型支持

目标设备为已刷入兼容 OpenWrt 固件（如 MU300-Linux）的中兴 F50：

| F50 机型 | 支持的存储模式 | 说明 |
| --- | --- | --- |
| **256G 存储版** | 仅机身存储 / 仅外置 TF 卡 / 双存储按功能分工 | 可免插 TF 卡直接使用机身空间，或自由指定车机 U 盘、历史归档与缓存落点（自动保护机身 8 GB 系统空间） |
| **32G / 64G 普通版** | 仅外置 TF 卡 | 程序与配置常驻机身，录像与车机 U 盘使用外置 TF 卡（未插卡时网页仍可正常打开管理） |

---

## 详细安装说明（给人类看 · 手把手教程）

### 安装前准备（30 秒确认）
1. 一台已刷入 OpenWrt（如 MU300-Linux）且可 SSH 登录的中兴 F50，已连上可访问网络的 Wi-Fi / 蜂窝网。
2. 一张外置 TF 卡（推荐 64 GB 以上，128 GB / 256 GB 更佳；**256G 存储版可不插卡**）。**不需要提前在电脑上格式化**——全新未分区或 exFAT TF 卡直接插进 F50，安装向导会带防误格护栏帮你安全初始化。
3. 记下 F50 的管理 IP（如 `10.10.1.240` 或 `192.168.0.1`）与 SSH `root` 密码。

---

### 方式一：一键引导 + 网页图形向导（最推荐，小白首选）

> 无需装任何额外软件、无需记 `scp -O` / `ssh` 命令，全程只输 **1 次 SSH 密码**，就绪后自动弹出浏览器 `http://<F50的IP>:8088/` 按页面引导完成安装。

#### Windows 用户（任选其一）
- **方法 A · 拖放 / 双击批处理（直观推荐）**：
  1. 从 [Releases](https://github.com/fxzma/SentryPod/releases) 下载 `SentryPod-Installer.bat`（也可一并下载最新的 `sentrypod-<版本>.run`）。
  2. 把下载好的 `sentrypod-<版本>.run` **直接拖到 `SentryPod-Installer.bat` 图标上**（或直接双击它，会自动查找本机 `.run` 或从国内镜像自动下载最新版）。
  3. 按提示输入 F50 的 IP、用户名（回车默认 `root`），在随后提示中输入 **1 次 SSH 密码**，等待就绪后自动打开浏览器完成安装。
  > 首次运行从浏览器下载的 `.bat` 如遇 Windows SmartScreen 提示，点「更多信息 → 仍要运行」即可；不想触发提示可直接用下方方法 B。
- **方法 B · PowerShell 一键指令（免下载文件、无 SmartScreen 拦截）**：
  右键开始菜单打开 **终端 / PowerShell**，复制粘贴回车：
  ```powershell
  irm https://ghfast.top/https://raw.githubusercontent.com/fxzma/SentryPod/main/scripts/install-f50.ps1 | iex
  ```

#### macOS / Linux 用户（一行命令）
打开「终端」，复制粘贴回车（自动下载校验最新版、支持复用 `~/Downloads` 里的 `.run`）：
```sh
curl -fsSL https://ghfast.top/https://raw.githubusercontent.com/fxzma/SentryPod/main/scripts/install-from-host.sh | sh
```
> 若已手动下载 `.run` 文件，也可直接传入本地路径：`sh scripts/install-from-host.sh ~/Downloads/sentrypod-<版本>.run`

<details>
<summary><b>手动上传 `.run` 与 SSH 启动命令（备用）</b></summary>

1. 从 [Releases](https://github.com/fxzma/SentryPod/releases) 下载最新的 `sentrypod-<版本>.run`。
2. 上传到 F50 的 `/tmp/`（F50 OpenWrt 默认未启用 SFTP，请使用 `scp -O` 或 WinSCP 的 SCP 协议）：
   ```sh
   scp -O sentrypod-<版本>.run root@<F50的IP>:/tmp/
   ```
3. SSH 登录 F50 启动向导：
   ```sh
   ssh root@<F50的IP>
   sh /tmp/sentrypod-<版本>.run
   ```

</details>

#### 浏览器 5 步图形向导
自动弹出 `http://<F50的IP>:8088/` 后，按页面一步步点完即可：
1. **环境自检**：核对硬件与系统；本机已有旧版可直接「原地升级」「覆盖保留录像」或「立即清除重装」。
2. **存储准备**：256G 存储版可选机身/双存储；外置 TF 卡支持一键挂载或带实时进度条的 ext4 初始化（内置闪存受硬件护栏锁定，不会误格）。
3. **容量分配**：拖动滑块设定 **车机 U 盘** 与 **归档上限**。
4. **账号与端口**：密码留空默认 `admin`（可随时修改），端口默认 `8080`。
5. **自动安装并启动**：实时查看安装日志，完成后点按钮直接进入主界面。

---

### 方式二：已有设备如何升级 & 首次登录核对

- **在线升级（推荐）**：进入 SentryPod 网页 → 右上角 **设置 → 系统更新 → 检查更新 → 立即升级**（录像、账号、推送与主题配置全部保留）。
- **网页离线包升级（国内网络受限 / 无外网推荐）**：从 [Releases](https://github.com/fxzma/SentryPod/releases) 下载 `sentrypod-<版本>.run`，在 **设置 → 系统更新 → 离线包升级** 直接上传，校验官方数字签名后自动完成升级并支持一键回滚。
- **命令行无损升级**：
  ```sh
  sh /tmp/sentrypod-<版本>.run --upgrade --start
  ```
- **首次登录**：浏览器打开 **`http://<F50的IP>:8080`**，默认用户名 `admin`，未自定义时默认密码为 `admin`（建议在「设置 → 账号」修改密码）。
- **插车核对**：将 F50 插入特斯拉手套箱 USB 口，约 17–25 秒车机右上角出现行车记录仪图标（带小红点）即表示虚拟 U 盘工作正常。

<details>
<summary><b>更多进阶方式（纯 SSH 终端向导 / 仓库源码部署 / 远程访问模板）</b></summary>

1. **纯 SSH 命令行交互向导（无浏览器环境）**
   ```sh
   sh /tmp/sentrypod-<版本>.run --cli
   ```
2. **从仓库源码引导**
   ```sh
   git clone https://github.com/fxzma/SentryPod.git
   cd SentryPod
   sh bootstrap-f50.sh --wizard            # 启动浏览器图形向导
   sh bootstrap-f50.sh --upgrade --start   # 已有设备无损升级
   ```
3. **远程访问（WireGuard + DDNS 看门狗）与外置配置模板**
   参考 [scripts/device.env.example](scripts/device.env.example) 与 [docs/INSTALL-F50.md](docs/INSTALL-F50.md)。

</details>

---

## 给 AI 助手看的安装与排障说明（Claude Code / Cursor / Codex / Antigravity）

如果你平时习惯直接让 AI 助手通过 SSH 帮你部署、升级或排查 F50，可以直接把下面这段提示词复制发给你的 AI，它会严格遵循 [docs/AI-INSTALL.md](docs/AI-INSTALL.md) 中的安全红线与设备规范执行（不会踩 OpenWrt Dropbear 无 SFTP、误格系统盘或覆盖录像的坑）：

```text
请先阅读本仓库的 docs/AI-INSTALL.md，严格遵守其中的安全红线与步骤规范，帮我通过 SSH 操作我的中兴 F50（IP: <填写你的F50 IP>，用户: root）：
1. 任务目标：<全新安装 / 无损升级到最新版 / 排查问题>；
2. 先做只读环境探测（系统版本、是否已有 installation.json、lsblk/blkid、df、UDC 状态）并汇报给我，确认方案后再执行写入；
3. 注意 OpenWrt Dropbear 无 sftp-server，传文件请用 scp -O 或 ssh stdin 管道；严禁在未经我二次确认具体物理磁盘名时格式化任何存储卡，升级时严禁删除 auth.conf / notify.json / storage.json / teslacam.img；
4. 完成后按 docs/AI-INSTALL.md 第 4 节跑完 5 项健康验证并汇报结果。
```

> 完整 AI 规范见 **[docs/AI-INSTALL.md](docs/AI-INSTALL.md)**（涵盖：设备硬件与 Dropbear 限制、不可逾越的安全护栏、全新/升级/迁移三分支决策树、5 项安装后必检命令、以及如何 30 秒拆解诊断包 `sentrypod-diag-*.tar.gz` 定位根因）。

---

## 「详细日志录制」与问题排查使用说明

遇到偶发播放卡顿、画质切换异常、导出失败、推送没收到或车机偶发不认盘等问题时，**平时完全不用开任何调试开关（零性能损耗、零额外写卡）**，按下面 3 步就能录出一份可直接精准定位原因的诊断包：

### 方式 A：复现类问题（推荐 · 像录屏一样「一开一关」）

1. **开启录制**：打开 SentryPod 网页 → 右上角 **设置 → 详细日志录制**（位于左侧菜单最底部「更新」下方），打开 **「开启详细日志录制」** 开关。
   - **零重启、不打断**：立刻热切换为 `DEBUG` 详细记录，下方实时亮起计时条（`正在录制 · 已录 MM:SS / 最长 30:00`）。
   - 可顺手在输入框里写一句话故障现象（如 `切 720P 四路一直转圈`），留空也可以。
2. **去复现问题**：关闭设置窗口回到主界面，正常操作直到把刚才的问题复现出来。
3. **关闭并下载诊断包**：回到 **设置 → 详细日志录制** 关掉录制开关。
   - 系统立刻切回 `INFO` 恢复零开销，并自动触发下载 **`sentrypod-diag-YYYYMMDD-HHMMSS.tar.gz`**（通常仅 `40 KB–300 KB`）。
   - **iOS Safari / 车载浏览器兜底**：若手机或车机浏览器拦截了自动下载弹窗，界面上会立刻常驻一条**绿色下载条**，直接点击原生的 **「若未自动弹出下载，请点此手动下载诊断包」** 按钮即可 100% 稳稳下载。
   - **忘关自动保护**：如果打开开关后忘了关，满 **30 分钟**会自动切回 `INFO` 并将已录内容打包保留，下次打开网页依然可以直接手动下载，绝不白录、也绝不拖慢设备。

### 方式 B：事后突发问题 / 网页打不开的兜底

- **问题已经发生过（来不及提前开开关）**：直接进入 **设置 → 详细日志录制**，点击右上角 **「下载当前诊断包」**，可立刻导出当前系统快照、异常黑匣子（含上次崩溃/重启记录）、同步日志与精选内核日志。
- **极端情况网页打不开**：SSH 登录 F50 运行一行离线抓取命令：
  ```sh
  python3 -B /opt/tesla-sentry/diag_logger.py -o /tmp/sentrypod-diag.tar.gz --note "描述现象"
  ```

### 诊断包里有什么 & 隐私安全承诺

打开下载的 `sentrypod-diag-YYYYMMDD-HHMMSS.tar.gz`，内部结构清晰可读，**可直接发给开发者或直接丢给 AI 助手分析**：

| 包内文件 | 用途 |
| --- | --- |
| `00-SUMMARY.md` | **10 秒体检摘要**（版本、备注、内存/温度/VPU/存储/UDC 状态、核心文件完整性、错误计数与浏览器概览，排障首看此文件） |
| `01-session-trace.log` | 本次录制期间的完整后端轨迹（接口耗时与报错、硬解/软解调度与失败尾段输出、导出/推送/OTA 过程） |
| `02-system-snapshot.json` | 录制开始前（`before`）与结束后（`after`）的系统、硬件、进程与磁盘状态对比 |
| `03-config-redacted/` | **自动脱敏后**的运行配置（`tesla-sentry.conf`、`storage.json`、`settings.json`、`notify.json`、`ota-state.json` 等） |
| `04-app-logs/` | 常驻异常黑匣子 `blackbox.log`、内存负载轨迹 `health.log`、同步日志 `tesla-live.log`、USB 日志 `tesla-gadget.log` |
| `05-os-filtered/` | 智能剔除 99% 无关 Wi-Fi 刷屏后的服务日志与 USB/MMC/VPU/OOM 精选内核日志 |
| `06-client-browser.json` | 手机/电脑浏览器环境（UA、视口、网络 RTT）与前端报错/播放器卡顿轨迹 |

> **隐私安全红线（程序强制执行、不可绕过）**：
> - 所有登录密码、Cookie、飞书 `app_secret` / webhook、PushPlus token、Bark key 及位置/车牌字段，在打包阶段均强制替换为 `***REDACTED(len=N,sha=xxxx)***`（仅保留长度与 4 位校验码便于判断是否填错，绝不泄露明文）；
> - 诊断包**绝不读取也不包含任何视频录像、缩略图、行车事件 GPS 文件或自定义素材**，可放心发送至群聊、GitHub Issue 或 AI 助手协助排查。

---

## 系统组成与目录结构

系统由启动门控、虚拟 U 盘、后台同步、模块化 Web 查看器与定时维护共同协作，运行时配置统一由 `/etc/tesla-sentry.conf` 管理：

| 模块 | 路径 | 说明 |
| --- | --- | --- |
| 启动与运行入口 | [bootstrap-f50.sh](bootstrap-f50.sh)、[install.sh](install.sh)、[openwrt/](openwrt) | 环境引导、安装入口与 OpenWrt 服务脚本 |
| Web 主服务与前端资源 | [sentry-viewer.py](sentry-viewer.py)、[web/](web)、[static/](static)、[scripts/build-web.py](scripts/build-web.py) | HTTP 路由、鉴权、前端模块化源码与零依赖构建产物（强缓存） |
| 预览转码与硬件加速 | [preview_engine.py](preview_engine.py)、[vpu_codec.py](vpu_codec.py)、[vpu-runtime/](vpu-runtime) | RAM LRU 预览缓存、软/硬温控分级、HLS fMP4 分片调度与 F50 硬件运行时 |
| 领域功能模块 | [watermark_ass.py](watermark_ass.py)、[export_worker.py](export_worker.py)、[notify_service.py](notify_service.py)、[ota_updater.py](ota_updater.py)、[diag_logger.py](diag_logger.py) | 遥测水印、服务端导出、三通道推送、验签 OTA 与详细日志诊断包 |
| 免拷贝直读与同步 | [tesla-live-sync.py](tesla-live-sync.py)、[exfat_volume.py](exfat_volume.py)、[image_media.py](image_media.py) | 免挂载只读直读车机虚拟 U 盘、MP4/FastStart/Orig-HLS/SEI 遥测解析与同步 |
| 存储与容量管理 | [storage_allocation.py](storage_allocation.py)、[storage_resize.py](storage_resize.py) | 两区存储配额、锁定保护、双存储分工与断电自愈 U 盘调容 |
| 运维、文档与测试 | [scripts/](scripts)、[docs/](docs)、[tests/](tests)、[version.json](version.json) | 图形/终端向导、安装包构建、人类/AI 安装指南、版本验收与自动化测试 |

---

## 开发与测试

本地回归测试仅需 Python 3.11+ 与 Node.js，无需额外前端构建依赖：

```sh
# 1. 前端产物同步与 JS 语法检查
python3 -B scripts/build-web.py --check --check-js

# 2. 主服务模块自检
python3 -B sentry-viewer.py --ota-check

# 3. Python 单元测试（排除需真浏览器的 *_browser.py）
python3 -B -m unittest discover -s tests -p 'test_*.py' -v

# 4. 前端交互、时间轴与界面回归测试
for f in tests/*.cjs; do node "$f"; done
```

每次推送与 PR 均通过 [GitHub Actions](.github/workflows/verify.yml) 自动运行前端同步校验、全量单元测试、模块自检与容器启动验证。

---

## 版本规范与开源协议

- 采用纯数字语义化三段版本号（`主.次.修订`，如 `26.6.6`），更新历史见 [CHANGELOG.md](CHANGELOG.md)，工程验收记录归档于 [docs/verification/](docs/verification/README.md)。
- 本项目基于 [baicyber/tesla-sentry-f50](https://github.com/baicyber/tesla-sentry-f50) 深度演进而来，沿用 [MIT License](LICENSE) 开源协议。
