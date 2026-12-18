<div align="center">
  <img src="assets/sentrypod-logo.svg" alt="SentryPod" width="72" height="72">
  <h1>SentryPod</h1>
  <p><strong>车旁发生了什么，打开手机就知道。</strong></p>
  <p>
    把中兴 F50 变成特斯拉的智能行车记录助手。不用拔卡，就能在手机和电脑上回看录像，支持即点即播与 F50 硬件解码加速，多路播放流畅、机身不易发烫；收到哨兵提醒后，还能直接在飞书里切换镜头、查看事发前后的画面，截取你需要的视频。
  </p>
  <p>
    <a href="https://github.com/fxzma/SentryPod/releases"><img src="https://img.shields.io/github/v/release/fxzma/SentryPod?label=Release&color=2ea44f" alt="Release"></a>
    <img src="https://img.shields.io/badge/Platform-ZTE%20F50-3b82f6" alt="Platform: ZTE F50">
    <a href="https://github.com/fxzma/SentryPod/stargazers"><img src="https://img.shields.io/github/stars/fxzma/SentryPod?color=f59e0b" alt="GitHub Stars"></a>
    <a href="https://github.com/fxzma/SentryPod/actions/workflows/verify.yml"><img src="https://github.com/fxzma/SentryPod/actions/workflows/verify.yml/badge.svg" alt="CI"></a>
  </p>
  <p>
    <a href="#安装与升级">下载安装</a> ·
    <a href="#核心功能">功能亮点</a> ·
    <a href="#界面一览">界面一览</a> ·
    <a href="CHANGELOG.md">更新记录</a> ·
    <a href="https://github.com/fxzma/SentryPod/issues">问题反馈</a>
  </p>
</div>

![SentryPod 三端运行效果图](assets/showcase/hero-three-ends.webp)

---

## 核心功能

![一图看懂 SentryPod](assets/showcase/features-overview.webp)

- **人不在车旁，也能看清发生了什么**
  飞书私聊秒收带图提醒，直接在卡片上按秒翻看前后画面、切换四路镜头、框选截取视频、拉取原图或一键归档锁定；同步支持 Bark 与微信推送，并保留最近 50 条推送历史。

- **不用拔卡，即点即播、快且不发烫**
  手机与电脑浏览器直接回看，支持 4/6 路同步播放、日历筛选、自动跳过无画面空档与清晰度切换，不打断车机正常录制。拉起录像即点即播，拖动与切视角顺畅跟手；支持 F50 硬件解码，解码快、温度低、画质清晰，车牌等细节清楚可辨。

- **重要的画面，随手留下**
  支持全分类一键锁定防循环覆盖、单路原图与视频裁剪、多路合成导出或打包下载，并支持批量删除未锁定录像。

- **让录像还原驾驶过程**
  回看与导出时可叠加车速、挡位、方向盘转角、油门刹车、转向灯与辅助驾驶状态等行车信息，关键过程一目了然。

- **管理录像和存储更方便**
  直读车机录像不翻倍占空间；可视化滑块分配车机 U 盘与归档区容量；256G 存储版支持免插卡或双存储分工；支持直接浏览与下载 U 盘文件、查看待清理队列并逐条恢复。

- **让爱车多一点个性**
  网页直接上传自定义锁车音效与车辆涂装，车机空闲时自动同步生效，随时可一键恢复原车锁车音。

- **选择自己喜欢的使用方式**
  内置默认、简洁白、暖纸、像素四套界面风格，支持深浅模式、自定义皮肤与背景、自定义页面名称及 9 国语言；支持网页在线升级与离线包升级；遇到异常可一键录制自动脱敏的诊断包便于排查。

---

## 界面一览

### 飞书私聊远程查看哨兵
收到提醒后直接在对话卡片中切换四路镜头、按秒翻看前后画面，随时截取视频或归档锁定。

![飞书私聊远程查看哨兵](assets/showcase/feishu-remote.webp)

### 电脑端多视角回放与行车信息
支持四路镜头同步回看与即点即播。F50 硬件解码，播放流畅、机身温度低、画质清晰，车牌等关键细节清楚可辨，画面同步叠加车速、挡位、转向灯与踏板信息。

![电脑端多视角回放与行车信息](assets/showcase/desktop-player.webp)

### 手机端浏览、存储分配与车辆个性化
随时用手机按日期浏览录像、拖动滑块分配 U 盘与归档容量，或直接更换锁车音效与车辆涂装。

![手机端浏览、存储分配与车辆个性化](assets/showcase/mobile-manage.webp)

### 四套界面风格
内置默认、简洁白、暖纸、像素四种风格，支持深浅模式与自定义背景，按喜好自由切换。

![四套界面风格](assets/showcase/themes-compare.webp)

---

## 支持机型

适用于已刷入兼容 OpenWrt 固件的中兴 F50：

| F50 机型 | 支持的存储方式 | 说明 |
| --- | --- | --- |
| **256G 存储版** | 仅机身存储 / 仅外置 TF 卡 / 双存储分工 | 可免插卡直接使用机身空间，或自由分配机身与外置卡用途 |
| **32G / 64G 普通版** | 外置 TF 卡 | 程序与配置保存在机身，录像与归档使用外置 TF 卡 |

---

## 安装与升级

### 安装前准备

1. 一台已刷入 OpenWrt 且开启 SSH 登录的中兴 F50，已连接网络。
2. 一张外置 TF 卡（建议 64 GB 以上；**256G 存储版可不插卡**），无需提前在电脑格式化，插卡后由安装向导自动完成初始化。
3. 记下 F50 的管理 IP（如 `192.168.0.1`）与 SSH `root` 密码。

### 快捷安装

- **Windows（拖放或双击）**
  1. 前往 [Releases](https://github.com/fxzma/SentryPod/releases) 下载 `SentryPod-Installer.bat`。
  2. 将 `.run` 安装包拖到 `SentryPod-Installer.bat` 上，或直接双击它自动获取最新版本。
  3. 按提示输入 F50 的 IP 与 1 次 SSH 密码，准备就绪后自动打开浏览器安装向导。

- **Windows（PowerShell 一行命令）**
  ```powershell
  irm https://ghfast.top/https://raw.githubusercontent.com/fxzma/SentryPod/main/scripts/install-f50.ps1 | iex
  ```

- **macOS / Linux（终端一行命令）**
  ```sh
  curl -fsSL https://ghfast.top/https://raw.githubusercontent.com/fxzma/SentryPod/main/scripts/install-from-host.sh | sh
  ```

### 网页 5 步图形向导

浏览器自动打开 `http://<F50的IP>:8088/` 后，按页面提示依次完成：

1. **环境检查**：核对设备状态；已有旧版可直接原地升级、保留录像覆盖或重新安装。
2. **存储准备**：选择机身存储或外置 TF 卡，按向导安全初始化。
3. **容量分配**：拖动滑块设定车机 U 盘与归档区容量。
4. **账号与端口**：设置网页密码（留空默认 `admin`）与访问端口（默认 `8080`）。
5. **自动安装并启动**：等待安装完成，点击按钮即可进入主界面。

### 升级、首次登录与插车核对

- **在线升级**：进入网页 → **设置 → 系统更新 → 检查更新 → 立即升级**，原有录像与设置自动保留。
- **离线包升级**：从 [Releases](https://github.com/fxzma/SentryPod/releases) 下载 `sentrypod-<版本>.run`，在 **设置 → 系统更新 → 离线包升级** 直接上传即可完成。
- **首次登录**：浏览器打开 `http://<F50的IP>:8080`，默认账号 `admin`、默认密码 `admin`（建议在设置中修改密码）。
- **插车核对**：将 F50 插入特斯拉手套箱 USB 口，约 17–25 秒后车机右上角出现带小红点的行车记录仪图标，即表示可正常录制。

<details>
<summary>手动安装、命令行升级与运维手册</summary>

1. 从 [Releases](https://github.com/fxzma/SentryPod/releases) 下载最新的 `sentrypod-<版本>.run`。
2. 上传到 F50 的 `/tmp/` 并启动安装向导：
   ```sh
   scp -O sentrypod-<版本>.run root@<F50的IP>:/tmp/
   ssh root@<F50的IP> "sh /tmp/sentrypod-<版本>.run"
   ```
3. 已有设备命令行无损升级：
   ```sh
   sh /tmp/sentrypod-<版本>.run --upgrade --start
   ```
4. 无浏览器环境可使用终端交互向导：`sh /tmp/sentrypod-<版本>.run --cli`。
5. 更多运维与远程访问配置请参阅 [安装与运维指南](docs/INSTALL-F50.md)。

</details>

<details>
<summary>使用 AI 助手协助安装与排查</summary>

如果你习惯让 AI 助手通过 SSH 协助部署或升级，可先让它阅读 [AI 助手安装说明](docs/AI-INSTALL.md)，再发送以下提示词：

```text
请先阅读本仓库的 docs/AI-INSTALL.md，严格遵守其中的安全规则，帮我通过 SSH 操作中兴 F50（IP: <填写你的F50 IP>，用户: root）：
1. 任务目标：<全新安装 / 无损升级到最新版 / 排查问题>；
2. 先检查设备环境并向我汇报，确认方案后再执行写入；
3. 未经我再次确认前，不要格式化任何存储卡，也不要删除现有录像与配置；
4. 完成后按文档逐项核对运行状态并汇报结果。
```

</details>

<details>
<summary>遇到问题？3 步导出异常诊断包</summary>

平时无需开启调试开关，遇到播放卡顿、导出异常或推送未收到时，在网页内 3 步即可导出诊断包：

1. 打开 **设置 → 诊断与调试**，开启详细日志录制。
2. 回到主界面复现一次问题。
3. 返回 **设置 → 诊断与调试** 关闭开关，下载自动生成的诊断包。若问题已发生，也可直接点「下载当前诊断包」。

> 隐私说明：诊断包会自动脱敏登录密码与推送凭据，且不包含任何录像视频、缩略图、位置轨迹或自定义素材，可放心在提交 Issue 时附上用于排查。

</details>

---

## 支持、致谢与说明

- **反馈与支持**：如果 SentryPod 对你有帮助，欢迎点个 **Star**，或在 [Issues](https://github.com/fxzma/SentryPod/issues) 提出建议与问题反馈。
- **分发与授权**：SentryPod 当前提供免费安装包。
- **项目致谢**：本项目基于 [baicyber/tesla-sentry-f50](https://github.com/baicyber/tesla-sentry-f50) 演进而来，感谢原作者的开源贡献；如需留存参考资料，也可 [Fork 本仓库](https://github.com/fxzma/SentryPod/fork)。

当前已发布版本：`v27.1.2` · [更新记录](CHANGELOG.md) · [下载安装包](https://github.com/fxzma/SentryPod/releases)
