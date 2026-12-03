<p align="left">
  <img src="assets/sentrypod-logo.svg" alt="SentryPod" width="72" height="72">
</p>

# SentryPod

[![CI](https://github.com/fxzma/SentryPod/actions/workflows/verify.yml/badge.svg)](https://github.com/fxzma/SentryPod/actions/workflows/verify.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Platform](https://img.shields.io/badge/Platform-F50%20ARM64%20%2F%20OpenWrt-2ea44f)
![Python](https://img.shields.io/badge/Python-3.11%2B%20stdlib-3776ab)

专为中兴 F50 打造的特斯拉行车记录仪与哨兵模式一体化套件：把 F50 变成插在车机上即可使用的**智能虚拟 U 盘**——不用拔卡、不打断车机录制，随时通过手机或电脑远程查看录像、接收秒级哨兵告警、导出带行车数据的视频，并在网页里直观管理存储与在线升级。

围绕车载长期使用的两大核心痛点深度打磨：**更省空间、更护卡的 TF 卡高可用方案**，以及**速度快、不发热的 F50 硬件视频加速**。

> 当前版本：`v26.3.0` · 更新记录见 [CHANGELOG.md](CHANGELOG.md) · 详细部署与排障见 [安装与运维指南](docs/INSTALL-F50.md)

---

## 核心亮点

### 1. TF 卡高可用、寿命更长、可用空间更大
- **告别全量双份拷贝，空间不再腰斩**：传统做法通常要把 TF 卡对半划出归档区，将 U 盘里所有录像再完整复制一份才能回看。SentryPod 支持直接从车机虚拟 U 盘读取播放（实时画面、最近 1 小时、哨兵与手动保存均可免拷贝直读），**只有需要长期留存的行车记录才放入归档区**（哨兵与手动保存也可在设置中按需自由开关是否额外归档）。
- **有效容量明显更大**：同一段视频不必同时占用 U 盘和归档区两份空间，也取消了外置卡强制固定大额预留，同等容量的 TF 卡能存下更长时间的录像。
- **大幅减少擦写，延长 TF 卡寿命**：省去全量录像持续「写入 U 盘 → 再抄进归档区」的双倍写入循环，日常写入量显著降低，有效减轻车内高温环境下 TF 卡的磨损、掉速与损坏风险。
- **插车稳定高可用**：内置开机快速出盘协调与异常重启/掉盘自动恢复机制；即使临时拔卡或换卡，管理网页依然可正常打开，支持在线重新扫描、无损挂载或初始化新卡。

### 2. F50 硬件视频加速：速度快、机身不发热
- **多视角回看与拖动秒级响应**：充分发挥 F50 自身硬件视频处理能力，无论单路还是四路同时回看、拖动进度条、切换清晰度或导出合成视频，起播和跳转都明显更快更跟手。
- **持续观看不烫手、不降频**：告别纯软件解码长时间高负载导致的严重发热与卡顿，连续多视角回看机身依然凉爽稳定，更适合密闭车厢内全天候运行。
- **开箱即用、自动兼容**：默认即为最佳硬件加速配置（H.265 优先），在「设置 → 视频编解码」也可随时切换 **硬件加速 / 软解** 与 **H.265 / H.264**；遇到不兼容环境自动平滑回退，无需手动折腾。

### 3. 跨端流畅回看、行车仪表与水印导出
- **手机与电脑开箱即看**：自适应 4 / 6 路车载镜头，支持单路与四路全览无缝切换、多档清晰度与原画流畅点跳、日历按天筛选以及自动跳过无画面空档；深度适配桌面浏览器、iPhone Safari 与微信内置浏览器，支持深浅主题、界面换肤与多语言。
- **行车数据叠加与视频导出**：自动读取录像内嵌车辆状态（车速、挡位、油门/刹车、转向灯、方向盘转角、辅助驾驶状态与三轴 G 值），支持原片下载、打包下载以及带车速水印的多视角视频合成导出。

### 4. 秒级哨兵告警推送（微信 / Bark / 飞书）
- 哨兵事件触发后数秒内推送到手机，附带现场画面与一键回放入口；支持 **微信（PushPlus）**、**Bark（iOS）**、**飞书** 三通道独立开关与并发容错，推送凭据仅保存在设备本地。

### 5. 可视化存储分配 & 256G 双存储分工
- **滑块精细分配**：在「设置 → 存储分配」拖动容量横条，按 `0.1 GB` 精度自由分配 **车机 U 盘**、**行车记录** 与 **哨兵和手动保存** 空间，支持一步应用。
- **智能无感调容 & 锁定保护**：调整车机 U 盘容量时自动识别车机写入状态，待车机空闲再自动切换，不影响正常录像；重要哨兵事件、手动保存与整段行车行程支持一键锁定防清理。
- **256G 机身存储灵活利用**：256G 存储版支持免插 TF 卡直接使用机身空间，或自由分工机身与外置卡的用途。

### 6. 图形向导开箱安装 & 网页一键在线升级
- 内置 5 步浏览器图形安装向导（同时兼容 SSH 终端向导），自动识别机型与存储卡并引导完成配置；已有设备支持无损覆盖升级，后续新版本直接在「设置 → 更新」一键在线升级。

---

## 适用硬件与机型支持

目标设备为已刷入兼容 OpenWrt 固件（如 MU300-Linux）的中兴 F50：

| F50 机型 | 支持的存储模式 | 说明 |
| --- | --- | --- |
| **256G 存储版** | 仅机身存储 / 仅外置 TF 卡 / 双存储按功能分工 | 可免插 TF 卡直接使用机身空间，或自由指定车机 U 盘、历史归档与缓存落点（自动保护机身 8 GB 系统空间） |
| **64G 普通版** | 仅外置 TF 卡 | 程序与配置常驻机身，录像与车机 U 盘使用外置 TF 卡（未插卡时网页仍可正常管理） |

> 硬件视频加速自动适配 F50 厂商 5.4 内核环境；其它内核或环境自动平滑回退，全部基础功能不受影响。

---

## 快速开始

### 方式一：单文件安装包 + 浏览器图形向导（推荐）

从 [Releases](https://github.com/fxzma/SentryPod/releases) 获取（或本地构建）单文件安装包 `sentrypod-<版本>.run`，上传至 F50（如 `/tmp/`）后执行：

```sh
sh /tmp/sentrypod-<版本>.run
```

运行后会自动启动 **Web 首次安装向导**（端口 `8088`）并在终端显示访问地址与 6 位配对码。用手机或电脑打开 `http://<设备IP>:8088`，按页面提示即可完成机型识别、存储选择与容量分配、管理员密码设置与服务启动。

> - 全新未分区的 TF 卡直接插上即可，向导会引导安全格式化与初始化；
> - 已有旧版设备执行 `sh /tmp/sentrypod-<版本>.run --upgrade --start` 可无损原地升级，保留全部配置与历史录像；
> - 如需纯命令行向导，可加 `--cli` 参数。

### 方式二：OpenWrt 25.12 原生 `.apk` 软件包（路由器系统包，非安卓手机 App）

适合习惯使用 OpenWrt 软件包或 LuCI 界面的用户，上传 `.apk` 后在 LuCI「系统 → 软件包」安装，或执行：

```sh
apk add --allow-untrusted /tmp/sentrypod-<版本>-r1.apk
```

全新安装后会自动启动向导，可在 LuCI **服务 → SentryPod** 或 `http://<设备IP>:8088` 完成配置；已有设备安装即自动原地升级。

<details>
<summary><b>进阶部署方式（仓库直接引导 / 离线包 / 远程访问模板）</b></summary>

1. **从仓库引导或升级**
   ```sh
   git clone https://github.com/fxzma/SentryPod.git
   cd SentryPod
   sh bootstrap-f50.sh --wizard            # 启动浏览器向导
   sh bootstrap-f50.sh --upgrade --start   # 已有设备无损升级
   ```
2. **附带外置配置（远程访问 / 推送 / 存储策略）**
   参考 [scripts/device.env.example](scripts/device.env.example) 填写 `device.env`（切勿提交至公开仓库），在引导时通过 `--env /root/device.env` 应用，或单独运行：
   ```sh
   sh scripts/setup-remote-access.sh --env /root/device.env --apply
   ```
3. **无外网离线完整包**
   可通过 [scripts/build-offline-package.py](scripts/build-offline-package.py) 打包，并在设备解压后执行 `sh install.sh --apply --start`。

</details>

部署完成后访问 **`http://<设备IP>:8080`** 进入网页界面（默认用户名 `admin`，未自定义密码时默认密码为 `admin`，可在设置页修改）。更多部署参数与排障说明见 [安装与运维指南](docs/INSTALL-F50.md)。

---

## 日常使用一览

- **五大录像视图**：顶部提供 **哨兵录像**、**手动保存**、**最近 1 小时**、**行车记录**（按驻车与行程自动分段）与 **实时预览**，支持按日期与触发原因筛选。
- **锁定与清理保护**：重要哨兵事件、手动保存与整段行车行程均可一键锁定，免受空间满时的自动循环清理；网页删除仅移除盒子归档，不影响车机 U 盘原文件。
- **实用设置中心**：一站式管理 **视频编解码**（硬件加速/软解、H.265/H.264）、**存储分配与外置卡管理**、**多通道推送告警**、**锁车音效与皮肤上传**、**USB 调试开关** 及 **在线检查更新**。

---

## 系统组成与目录结构

系统由启动门控、虚拟 U 盘、后台同步、Web 查看器与定时维护共同协作，运行时配置统一由 `/etc/tesla-sentry.conf` 管理：

| 模块 | 路径 | 说明 |
| --- | --- | --- |
| 启动与运行入口 | [bootstrap-f50.sh](bootstrap-f50.sh)、[install.sh](install.sh)、[openwrt/](openwrt) | 环境引导、安装入口与 OpenWrt 服务及 LuCI 集成 |
| Web 服务与前端 | [sentry-viewer.py](sentry-viewer.py) | 内嵌跨端界面、多路播放、行车数据、导出、存储管理、告警与在线升级 |
| 硬件视频加速 | [vpu_codec.py](vpu_codec.py)、[vpu-runtime/](vpu-runtime) | F50 硬件编解码适配、兼容回退与预编译运行时组件 |
| 免拷贝直读与同步 | [tesla-live-sync.py](tesla-live-sync.py)、[exfat_volume.py](exfat_volume.py)、[image_media.py](image_media.py) | 免挂载只读直读车机虚拟 U 盘、实时预览与按需归档 |
| 存储与容量管理 | [storage_allocation.py](storage_allocation.py)、[storage_resize.py](storage_resize.py) | 单盘/双存储配额管理、清理策略与智能 U 盘容量调整 |
| 运维与构建脚本 | [scripts/](scripts)、[version.json](version.json) | 图形/终端向导、安装打包器、USB 协调自愈与版本清单 |
| 文档与测试 | [docs/](docs)、[tests/](tests)、[assets/](assets) | 安装运维指南、版本验收归档、自动化测试与品牌资源 |

---

## 开发与测试

本地回归测试仅需 Python 3.11+ 与 Node.js，无需前端构建工具链：

```sh
# 模块自检
python3 -B sentry-viewer.py --ota-check

# Python 单元测试
python3 -B -m unittest discover -s tests -p 'test_*.py' -v

# 前端交互、时间轴与界面回归测试
for f in tests/*.cjs; do node "$f"; done
```

每次推送与 PR 均通过 [GitHub Actions](.github/workflows/verify.yml) 自动运行单元测试、模块自检与容器启动验证。

---

## 版本规范与开源协议

- 采用纯数字语义化三段版本号（`主.次.修订`，如 `26.3.0`），更新历史见 [CHANGELOG.md](CHANGELOG.md)，工程验收记录归档于 [docs/verification/](docs/verification/README.md)。
- 本项目基于 [baicyber/tesla-sentry-f50](https://github.com/baicyber/tesla-sentry-f50) 深度演进而来，沿用 [MIT License](LICENSE) 开源协议。
