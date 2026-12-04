# SentryPod — AI 助手安装、升级与排障操作规范（Agent Runbook）

> 本文档面向 **AI 编程/运维助手**（如 Claude Code、Codex、Cursor、Antigravity 等）。当你受用户委托通过 SSH 在中兴 F50（OpenWrt / MU300-Linux）上安装、升级、验证或排查 **SentryPod** 时，请严格按本规范执行，切勿猜测路径或跳过安全检查。

---

## 1. 目标设备客观事实（不要踩的坑）

1. **硬件与系统**：中兴 F50（ARM64 / `aarch64`），OpenWrt / procd 固件（常见 MU300-Linux，内核常为 `5.4.254`）。
2. **SSH 传输限制**：OpenWrt Dropbear 默认**没有 `sftp-server`**，直接用 SFTP 客户端或 Paramiko `open_sftp()` 会报 `EOF during negotiation`！
   - 正确传文件方式：使用 `scp -O <local> root@<IP>:/tmp/<file>`，或通过标准输入管道 `ssh root@<IP> "cat > /tmp/<file>" < <local>`。
3. **关键运行时路径**：
   - 程序目录：`/opt/tesla-sentry/`（主服务 `sentry-viewer.py` 监听 `8080`；同步服务 `tesla-live-sync.py`）
   - 主配置文件：`/etc/tesla-sentry.conf`
   - 用户配置与凭据（**严禁在升级时删除或覆盖**）：`/opt/tesla-sentry/{auth.conf,notify.json,storage.json,settings.json,installation.json}`
   - 外置 TF 卡挂载点：`/mnt/mmc`（物理 ext4 分区，目录 `/mnt/mmc/tesla-sentry/` 下存放 `teslacam.img`、`archive/`、`cache/`、`logs/`）
   - 256G 存储版机身数据目录：`/opt/tesla-sentry/data/`
   - 服务脚本：`/etc/init.d/{tsf-mount,tesla-gadget,tesla-live,tesla-viewer}`（首次安装向导为 `/etc/init.d/tesla-setup`，端口 `8088`）
4. **F50 内存盘与闪存保护**：`/tmp` 为 tmpfs 内存盘；运行期预览缓存位于 `/tmp/tsf-preview-cache`，诊断包位于 `/tmp/tsf-diag/`。切勿将大体积录像/临时文件写入 `/root` 或根分区 `/`（根分区较小）。

---

## 2. 不可逾越的安全红线（Hard Guardrails）

- **严禁格式化机身内置 eMMC / 系统盘 / overlay 盘**：任何磁盘格式化操作必须只通过官方安装器（`prepare-card.py` 内置硬件防误格护栏）执行，且**在向用户二次确认精确物理设备名（如 `mmcblk1`）前，绝对禁止携带 `--format-card --confirm-wipe`**。
- **严禁破坏已有录像与凭据**：如果设备上已存在 `/opt/tesla-sentry/sentry-viewer.py` 或 `/etc/tesla-sentry.conf`，**必须先检测现状并优先走 `--upgrade`**；绝不要直接 `rm -rf /mnt/mmc` 或覆盖 `teslacam.img` / `auth.conf` / `notify.json`。
- **严禁泄露用户凭据**：读取配置排障时，禁止将用户的登录密码、飞书 `app_secret` / webhook、PushPlus token、Bark key 或 WireGuard 私钥原样输出到公开日志或贴回 Issue。

---

## 3. 决策树：先探测设备现状，再选唯一安全路径

通过 SSH 登录 `root@<F50_IP>` 后，**第一步必须先执行只读探测**（不改任何文件）：

```sh
uname -a
cat /etc/openwrt_release 2>/dev/null || true
ls -la /opt/tesla-sentry/installation.json /opt/tesla-sentry/sentry-viewer.py /etc/tesla-sentry.conf 2>/dev/null || true
lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT 2>/dev/null || blkid
df -h / /tmp /opt /mnt/mmc 2>/dev/null || df -h
ls -la /sys/class/udc/ 2>/dev/null || true
```

根据探测结果进入唯一对应分支：

### 分支 A：设备上已安装 SentryPod（存在 `/opt/tesla-sentry/installation.json`）→ **无损原地升级**

- **方式 A1（`.run` 单文件包）**：
  ```sh
  # 将 sentrypod-<版本>.run 传至 /tmp/ 后执行：
  sh /tmp/sentrypod-<版本>.run --upgrade --start
  ```
- **方式 A2（OpenWrt 25.12 `.apk` 包）**：
  ```sh
  apk add --allow-untrusted /tmp/sentrypod-<版本>-r1.apk
  # post-install 检测到 installation.json 会自动执行安全原地升级并重启服务
  ```
- **方式 A3（仓库源码）**：
  ```sh
  sh bootstrap-f50.sh --upgrade --start
  ```

### 分支 B：全新设备（无 `installation.json` 且无旧版 `/etc/tesla-sentry.conf`）→ **全新安装**

- **首选（推荐让用户通过可视化向导完成，风险最低）**：
  ```sh
  sh /tmp/sentrypod-<版本>.run
  # 或安装 .apk：apk add --allow-untrusted /tmp/sentrypod-<版本>-r1.apk
  ```
  随后把终端输出的 `http://<F50_IP>:8088/` 和 6 位配对码（`/tmp/tsf-setup-token`）告知用户，引导用户在浏览器完成 5 步向导。
- **如果用户明确要求你全程命令行静默安装**：
  1. 先跑只读预检：`sh /tmp/sentrypod-<版本>.run --check`
  2. 根据 `lsblk` / `blkid` 结果：
     - **256G 存储版免卡模式**：确认 `/opt` 可用空间充足后，确认容量并执行（或让向导选 `internal` 模式）。
     - **已有 ext4 TF 卡分区（如 `/dev/mmcblk1p1`）**：
       ```sh
       sh /tmp/sentrypod-<版本>.run --apply --start --card-dev /dev/mmcblk1p1
       ```
     - **全新未格式化/exFAT 外置 TF 卡（如 `mmcblk1`）**：**必须先列出该卡的设备名与容量向用户请求明确书面确认**，获批后才可执行：
       ```sh
       sh /tmp/sentrypod-<版本>.run --apply --start --format-card mmcblk1 --confirm-wipe mmcblk1
       ```

### 分支 C：检测到旧版或不兼容残留（无 `installation.json`，但存在旧版 `/etc/tesla-sentry.conf` 或 `sentry-viewer.py`）

- 优先引导用户通过 Web 向导（`http://<F50_IP>:8088/`）选择「覆盖安装（保留录像与凭据）」，或在获用户确认后执行：
  ```sh
  sh /tmp/sentrypod-<版本>.run --apply --start --existing overwrite
  ```
- **绝对禁止**未经用户明确输入确认词即执行 `--existing clean --confirm-clean`。

---

## 4. 安装 / 升级后必跑的 5 项健康验证

每完成一次安装或升级，必须逐项执行并向用户汇报结果：

```sh
# 1. 核心模块与版本号自检（期望输出: ok <版本号>）
python3 -B /opt/tesla-sentry/sentry-viewer.py --ota-check

# 2. 服务进程存活检查（期望看到 sentry-viewer.py 与 tesla-live-sync.py）
/etc/init.d/tesla-viewer running && echo "viewer:OK" || echo "viewer:STOPPED"
/etc/init.d/tesla-live running && echo "live:OK" || echo "live:STOPPED"
pgrep -af 'sentry-viewer|tesla-live-sync'

# 3. FFmpeg 编解码与滤镜自检
python3 -B /opt/tesla-sentry/ffmpeg-system.py --check

# 4. 端口监听检查（默认 8080；开启认证时 / 返回 302 跳 /login，属正常）
netstat -tlnp 2>/dev/null | grep ':8080 ' || ss -tlnp 2>/dev/null | grep ':8080 '

# 5. 关键配置与 UDC 状态核对
grep -E 'TSF_(STORAGE_MODE|CARD_MNT|IMG|ARCHIVE|PORT)' /etc/tesla-sentry.conf 2>/dev/null || true
for u in /sys/class/udc/*; do [ -e "$u" ] && echo "$(basename "$u")=$(cat "$u/state" 2>/dev/null)"; done
```

---

## 5. AI 排障 SOP：如何秒读诊断包（`sentrypod-diag-*.tar.gz`）

当用户向你提供通过「设置 → 详细日志录制」导出的 `.tar.gz` 诊断包（或你在 SSH 上用离线命令现抓一份）时，按以下固定顺序分析，通常 30 秒内即可定位根因：

### 如果网页打不开，用 SSH 一行命令离线抓包
```sh
python3 -B /opt/tesla-sentry/diag_logger.py -o /tmp/sentrypod-diag.tar.gz --note "网页无响应离线抓包"
```
> 该命令零侵入、不重启服务、自动读取 `/etc/tesla-sentry.conf` 并强制脱敏全部密码与推送密钥。

### 拆包阅读顺序（严格按优先级）

1. **`00-SUMMARY.md`（必先读！）**
   - 核对：版本号、用户故障备注、录制时长、内存 `MemAvailable`、温度 `max_c`、`hw_tier` / `sw_cores`、VPU `probe.hw_available` 及 `hw_reason`、预览 RAM 缓存占用、`card_ready` / `udc` 状态、核心文件完整性、录制期间计数增量、客户端 UA 与错误数、最近 25 条 `WARN`/`ERROR`。
2. **`01-session-trace.log`（复现过程因果链）**
   - 定位 `[diag:session_start]` 到 `[diag:session_end]` 之间的关键事件：
     - `http:req_err` / `http:req_slow` / `http:req_4xx`：接口报错或超时；
     - `preview:proc_fail` / `preview:hw_fallback_sw`：查看附带的 `vpu_transcode` / `ffmpeg` 尾段 `stderr` 与 `rc`，判断硬解异常原因；
     - `export:export_fail`：查看水印字体或 FFmpeg 失败明细；
     - `notify:push_fail`：查看推送通道与平台返回错误码；
     - `ota:apply_fail`：查看镜像源、验签或 SHA-256 阶段错误。
3. **`06-client-browser.json`（手机/浏览器视角）**
   - 如果后端全部 `200 OK` 但用户反馈黑屏/转圈，重点看此文件的 `env`（如 iPhone Safari 版本、网络 `rtt`、`quality`）与 `events` 中的 `video_error`、`video_stalled`、`js_error`、`fetch_fail`。
4. **`02-system-snapshot.json`（`before` vs `after` 对比）**
   - 对比录制前后的内存变化、温度飙升、预览缓存增长、进程表（是否有僵尸 `ffmpeg` / `vpu_transcode`）及 `storage.img.pending_resize_files`（是否调容断电残留）。
5. **`03-config-redacted/`（已脱敏配置）**
   - 检查 `notify.json` 中密钥字段是 `""`（未填）还是 `***REDACTED(len=...,sha=...)***`（已填），检查 `storage.json`、`tesla-sentry.conf.txt`、`settings.json` 与 `crontab.txt` 是否配置矛盾。
6. **`04-app-logs/` 与 `05-os-filtered/`（历史崩溃与系统底层）**
   - 查服务意外重启/断电历史：看 `blackbox.log` + `health.log`；
   - 查同步与归档：看 `tesla-live.log`；
   - 查车机不认 U 盘/掉卡：看 `tesla-gadget.log`、`mu300-boot.log`、`05-os-filtered/logread-services.log` 与 `logread-kernel-relevant.log`（已自动剔除 Wi-Fi 刷屏杂音）。
