# 工程改动与真机验收记录 — 未发布（基于 26.5.0）

> 本文档记录 `26.5.0` 之后的内部工程迭代与真机验收结果；对外发版时封版归档为 `VERIFY-<版本>.md`。

---

## 2026-12-05 · 放开桌面端 1200px 宽度上限与 2K/4K 高度截断，同步底栏宽度对齐

### 问题原因
- `web/css/20-themes-storage.css` 中 `.player .vwrap,.player .transport,.player .infocard { max-width:1200px; }` 与 `web/js/10-library.js` 中 `layoutPlayer()` 默认回退 `1200` 及 `Math.min(innerHeight * .84, available)` 导致：
  - `1920×1080` 下 HW4 6 路全览（3×2，整体约 `2.32:1`）被硬截断在 `1200×519`，左右各浪费 `~236px`、下方空出 `~253px`，可视面积较可用舞台缩水约 45%；
  - `2048×1152`（2K@125%）、`2560×1440`（2K@100%）、`3440×1440`（21:9 带鱼屏）、`3840×2160`（4K@100%）下 4 路与 6 路均被 `1200px` 宽限与 `0.84` 高度比同时压扁；
  - 4 路画面窄于 `1200px` 时 `.transport` 固定偏宽，进度条左右超出视频边缘。

### 工程变更清单
- **`web/css/20-themes-storage.css` & `static/app.css`**（`e37a46d61567`）：
  - 将 `.player .vwrap,.player .transport,.player .infocard` 的 `max-width` 改为 `none`，取消桌面端 `1200px` 写死上限。
- **`web/js/10-library.js`、`web/js/50-export-controls.js` & `static/app.js`**（`6da6d524ffeb`）：
  - `layoutPlayer()` 读取 `maxWidth` 时，当为 `none` 不再回退到 `1200`（改为 `Infinity`），按真实可用舞台宽度 `innerW` 与精确可用高度 `available`（取消 `innerHeight * .84` 截断）做等比 `contain` 计算；
  - 常规堆叠态将 `.transport` 宽度同步为 `Math.min(width, Math.max(finalWidth, 680)) + 'px'`，保证宽屏/21:9 下进度条与视频左右严格齐平、窄桌面与手机竖屏下底栏不拥挤；全屏、手机横屏及 `closePlayer()` 时自动清空内联宽度。
- **`tests/test_player_stage_ux.cjs`**：
  - 新增 `max-width:none` 样式断言与多分辨率覆盖用例（`1536×864`、`1920×950` HW4 6路 `1624px`、`2560×1310` 2K HW4 4路 `1700px`、`3440×1310` 21:9 HW4 6路 `2551px`、`1366×650` `680px` 底栏下限、`402×874` 手机竖屏、全屏与手机横屏）。

### 本地与实机验收结果
- **本地回归**：`scripts/build-web.py --check --check-js` 与全部 **14/14** 套前端 Node `.cjs` 单元测试全部通过（`FAILED=0`）。
- **F50 实机部署与验证（`10.10.1.240`）**：
  - 原子部署 `static/app.css`（`173,215` 字节，`e37a46d61567`）与 `static/app.js`（`405,967` 字节，`6da6d524ffeb`）并重启 `tesla-viewer`，SHA-256 与 HTTP 200 校验通过。
  - 在设备「手动保存」通过硬链接临时构建 6 路模拟片段，用户于桌面浏览器实机查看 6 路全览撑满与底栏对齐效果确认无异常，随后已彻底清理临时目录并确认原始录像完整无损。

---

## 2026-12-04 · 恢复手机竖屏播放页单行可左滑底栏

### 问题原因与需求背景
- `web/css/30-fullscreen-hud.css` 中位于第一段 `@media (max-width:600px)` 之后的基础 `.player-actions { margin-left:14px; padding-left:14px; border-left:1px solid var(--line); }` 规则覆盖了早期窄屏清零规则，导致手机竖屏底栏出现错位与强制拆两行。
- 按用户实机反馈，锁定 / 删除 / 导出 / 更多属于低频按钮，手机竖屏更希望保持清爽的单行布局，并将右侧固定给清晰度、倍速与全屏，左侧区域通过横向左滑按需拉出低频操作按钮。

### 工程变更清单
- **`web/index.html` & `web/js/10-library.js`**（沿用 `fa10c25` 的结构整理）：
  - 将 `.shuttle` 内部语义化拆为 `.play-step`（`−10s / ▶ / +10s`）与 `.clip-actions`（`.player-actions` + `.player-extra`），避免按钮直接散落在网格层中错位。
- **`web/css/30-fullscreen-hud.css` & `static/app.css`**（`ea05fc03514d`）：
  - 在第二段 `@media (max-width:600px)`（位于基础 `.player-actions` 之后确保层叠生效）恢复单行三列网格 `.player .playtools { grid-template-columns: minmax(0,1fr) auto auto; gap: 6px; }`：
    - 第 1 列 `.shuttle` 启用横向滚动（`overflow-x: auto; -webkit-overflow-scrolling: touch; scrollbar-width: none; padding-right: 10px;`）并施加右边缘 12px 线性渐隐遮罩（`mask-image`），常规态下完整展示 `−10s / ▶ / +10s` 与 `🔓 / 🗑` 并在右边缘柔和露出一角 `⬇` 作为可左滑线索，左滑即可顺畅拉出 `⬇` 与 `◫ 更多`。
    - 第 2、3 列固定显示 `.qsel`（`480p ^`）与 `.viewtools`（`1× / ⛶`），全屏或横屏下关闭渐隐遮罩并保持原有单行排布。
    - 隐藏 `.act-lbl` 文字标以保持单行按钮紧凑一致，并保留 `.timeline { margin: -6px 0 -2px; }` 收紧进度条上下视觉留白（维持 `44px` 触控热区不变）。
  - 针对 `<= 380px` 超窄屏同步收紧按钮宽度与间距，避免误触与拥挤。

### 本地与实机验收结果
- **本地回归**：`scripts/build-web.py --check --check-js` 与全部 **14/14** 套前端 Node `.cjs` 单元测试全部通过（`FAILED=0`）。
- **F50 实机部署与低流量验证（`10.10.1.240`）**：
  - 原子部署 `static/app.css`（`173,217` 字节，短哈希 `ea05fc03514d`）并重启 `tesla-viewer`，SHA-256 与 HTTP 200 校验通过。
  - iPhone 竖屏 `402×874 @ 3x` 硬刷新并在暂停态低流量实测（实时速率 `0.00 MB/s`、累计 `0.01 GB`）：人工直视截图确认底栏恢复单行，`−10s ▶ +10s | 🔓 🗑` 完整清晰、`⬇` 于右缘柔和渐隐提示左滑、`480p ^ 1× ⛶` 稳固固定在右侧，无换行、无硬截断重叠、无布局偏移。

---

## 2026-12-04 · 零内核风险网络上行与流媒体 Socket 调优

### 背景与核实结果
- 针对用户反馈远程访问 F50 上行偏慢，在实机（`5.4.254-gb50db5b6224c`）逐项核实内核配置与协议栈参数：
  1. 原代码在 `/media/` 原画与 `_orig_hls` 大文件传输中调用 `setsockopt(SO_SNDBUF, 131072)`，实测 Linux 内核会将发送缓冲锁死在 `262144 B`（`SOCK_SNDBUF_LOCK`）并关闭 `tcp_wmem`（最高 4 MB）自动调窗，导致 100~150 ms 高延迟远程链路单流受 BDP 限制。
  2. F50 默认 `net.ipv4.tcp_slow_start_after_idle = 1`（Keep-Alive 1 秒分片流在空闲超过 `1 × RTO` 后反复触发拥塞窗口衰减）、`net.ipv4.tcp_mtu_probing = 0`（5G / `wg0` MTU 1420 链路遇 ICMP 过滤易黑洞）、`net.core.wmem_max / rmem_max = 229376`（限制 WireGuard/Tailscale/QUIC 等 UDP 隧道突发缓冲）、蜂窝口 `sipa_eth0` 与 `wlan0` 均挂 `pfifo_fast`（而内核已原生内置 `CONFIG_NET_SCH_FQ_CODEL=y` 与 `CONFIG_NET_SCH_CAKE=y`）。
  3. 实测 F50 Linux 5.4 与 Python 3.13 原生支持 `socket.TCP_NOTSENT_LOWAT`（常量 `25`）。

### 工程变更清单
- **`sentry-viewer.py`**：
  - 新增 `_tune_media_socket(conn, length)`：大流（`> 64 KB`）优先使用 `TCP_NOTSENT_LOWAT = MEDIA_SNDBUF`（默认 `131072` B）限制内核未发送队列，**不再锁死 `SO_SNDBUF`**，保留 Linux TCP 发送窗口自动扩窗至 `tcp_wmem`（4 MB）的能力，同时维持原有的抗缓冲膨胀与切段秒退特性；不支持 `TCP_NOTSENT_LOWAT` 的旧平台平滑回退至 `SO_SNDBUF`。
  - 新增幂等的启动网络调优 `_apply_network_tuning()`（可通过 `TSF_NET_TUNE=0` 关闭，启动立即执行一次并在 20 秒后补检一次以覆盖延迟拉起的 `sipa_eth0`/`wlan0`）：
    - `net.ipv4.tcp_slow_start_after_idle = 0`
    - `net.ipv4.tcp_mtu_probing = 1`（仅在当前为 `0` 时开启）
    - `net.core.wmem_max` / `net.core.rmem_max` 提升至 `1048576`（仅在当前 `< 1 MiB` 时提升，不降级用户已有更高配置）
    - `net.core.default_qdisc = fq_codel`（仅在当前为 `pfifo_fast` 时切换，不覆盖 `cake`/`fq`）
    - 对活跃的 `sipa_eth*` / `rmnet*` / `wwan*` / `wlan*` / `eth*` 网卡，仅当当前根队列为 `pfifo_fast` 时通过 `tc qdisc replace ... root fq_codel` 平滑切换（不碰用户自定义 QoS/SQM 队列与 `down` 接口）。
- **`tests/test_http_keepalive.py`**：
  - 新增 `test_media_socket_prefers_tcp_notsent_lowat_over_so_sndbuf` 与 `test_apply_network_tuning_updates_sysctls_and_pfifo_fast_only`（覆盖 `TCP_NOTSENT_LOWAT` 优先与回退、高值不降级、自定义 `cake` 不覆盖、二次执行幂等）。

### 本地与实机验收结果
- **本地回归**：`scripts/build-web.py --check --check-js` 及 `test_http_keepalive.py`、`test_orig_faststart.py`、`test_architecture_hardening.py`、`test_diag_logger.py`、`test_setup_wizard.py`（`.run < 1 MiB` 门禁）、`test_video_codec.py` 全部通过。
- **F50 实机部署验证（`10.10.1.240`）**：
  - 原子上传 `sentry-viewer.py` 并校验 SHA-256，`--ota-check` 返回 `ok 26.5.0`，重启 `tesla-viewer` 正常运行，`HTTP /` 返回 `200`。
  - 实机核验启动后内核状态全部生效：`tcp_slow_start_after_idle=0`、`tcp_mtu_probing=1`、`wmem_max=1048576`、`rmem_max=1048576`、`default_qdisc=fq_codel`，`sipa_eth0` 与 `wlan0` 均已自动切换至 `qdisc fq_codel`。
  - 实机 Socket 实测：`_tune_media_socket()` 返回 `tcp_notsent_lowat`，`SO_SNDBUF` 保持 `16384` 未锁死自动调窗，`TCP_NOTSENT_LOWAT = 131072`。
