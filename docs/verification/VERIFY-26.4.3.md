# v26.4.3 工程改动与真机验收记录

> 发布版本：`26.4.3`（基准版本：`26.4.2`）  
> 验证设备：`root@10.10.1.240`（F50 实机，`http://10.10.1.240:8080`）  
> 验证日期：`2026-12-04`

---

## 一、工程改动明细（「详细日志录制」与一键脱敏诊断包）

1. **新增独立诊断记录与强脱敏打包模块 `diag_logger.py`**（`diag_logger.py`）
   - **平时零闪存磨损、零性能开销**：默认 `INFO` 模式下仅维护进程内定长环形缓冲（600 条）与极低频持久化黑匣子 `blackbox.log`（仅记录 `ERROR`/`CRITICAL` 与开机/调容/格式化/OTA/回滚/未捕获异常，严格 `128 KiB × 2` 轮转）。
   - **热切换 `DEBUG` 详细日志录制（零重启、不打断）**：开启后立刻切为 `DEBUG` 并写入 `[DIAG_SESSION_START]` 与录制前系统快照 `before`，最长 30 分钟（`1800s`）自动切回 `INFO` 并自动打包保留到 tmpfs（`/tmp/tsf-diag/`，单次录制硬顶 `4 MiB` 内存环形覆盖，仅保留最新 1 份 `.tar.gz`）；手动停止时立刻恢复 `INFO`、写入 `[DIAG_SESSION_END]` 与 `after` 快照并合并用户备注与浏览器客户端黑匣子生成 `sentrypod-diag-YYYYMMDD-HHMMSS.tar.gz`。
   - **包内结构**：
     - `00-SUMMARY.md`（10 秒人工速览体检摘要：版本、录制模式/时长/备注、系统负载/内存/温度/VPU/预览缓存/存储与 UDC 状态、核心文件完整性、前后计数增量、客户端 UA 与异常摘要、最近 25 条错误/告警）
     - `01-session-trace.log`（本次录制完整过程轨迹或 `INFO` 环形轨迹）
     - `02-system-snapshot.json`（`before`/`after` 完整系统与硬件快照）
     - `03-config-redacted/`（自动脱敏后的 `tesla-sentry.conf`、`settings.json`、`notify.json`、`storage.json`、`installation.json`、`ota-state.json`、`auth-meta.json`、`crontab.txt`）
     - `04-app-logs/`（`viewer-info-ring.log`、`blackbox.log`、`health.log`、`tesla-live.log`、`tesla-gadget.log`、`tesla-sync.log`、`mu300-boot.log`）
     - `05-os-filtered/`（剔除 `sprd-wlan` 等 99% 无关内核刷屏后的 `logread-services.log`、`logread-kernel-relevant.log` 与 `dmesg-relevant.log`）
     - `06-client-browser.json`（前端环境与浏览器黑匣子事件轨迹）
   - **强制隐私脱敏与离线兜底**：`redact_obj()` / `redact_text()` 强制脱敏密码、Cookie、Authorization/Bearer、飞书 `app_secret`/`webhook`/`cli_*`、PushPlus token、Bark key（保留 host）、PEM 私钥与 GPS/车牌字段（输出 `***REDACTED(len=N,sha=xxxx)***`，保留空值与非空区分），且绝不扫描视频/缩略图/`event.json`；支持 SSH 命令行直接运行 `python3 -B /opt/tesla-sentry/diag_logger.py -o /tmp/diag.tar.gz` 离线采集（自动读取 `/etc/tesla-sentry.conf`）。

2. **后端路由、关键故障埋点、OTA 自愈与日志轮转**（`sentry-viewer.py`, `preview_engine.py`, `export_worker.py`, `notify_service.py`, `ota_updater.py`, `tesla-live-sync.py`, `scripts/install-f50.py`, `scripts/build-run-installer.py`）
   - `sentry-viewer.py` 接入 `diag_logger` sidecar（同步加入 `OTA_SIDECARS`、`OTA_SIDECAR_ALLOW_CREATE`、`_OTA_PY_SIDECAR_SPECS` 与安装/打包清单），新增鉴权保护的 6 个接口：`GET /api/diag/status`、`GET /api/diag/download?id=<token>`（流式 `application/gzip` + `Content-Disposition: attachment`）、`POST /api/diag/start`、`POST /api/diag/stop`、`POST /api/diag/note`、`POST /api/diag/snapshot`；安装 `sys.excepthook` / `threading.excepthook` 与 HTTP 耗时/5xx/慢请求观测。
   - 在 `preview_engine.py`（含 `DEBUG` 录制期子进程失败尾段 `stderr` 临时捕获与硬解回退告警）、`export_worker.py`、`notify_service.py`、`ota_updater.py` 关键节点补齐零开销结构化事件与计数。
   - `tesla-live-sync.py` 的 `log()` 新增 `512 KiB × 2` 自动轮转上限，防止长期运行日志无限膨胀。

3. **前端「详细日志录制」界面、浏览器黑匣子与零布局跳动**（`web/index.html`, `web/css/40-diag-panel.css`, `web/js/75-diag-recorder.js`, `web/js/60-storage-settings.js`, `web/js/80-ota-wraps-boot.js`, `web/i18n/*.json`, `static/*`）
   - 在设置左侧菜单「更新」下方新增「详细日志录制」独立页面：右上角常驻「下载当前诊断包」；主体卡片含自定义胶囊开关、实时计时条（`正在录制 · 已录 MM:SS / 最长 30:00`）、单行可选故障备注输入框、预留定高下载槽位（停止/超时/快照后原地切换为常驻绿色手动下载条与原生 `<a download>` 按钮，兼容 iOS Safari / 车载浏览器）及包内结构/隐私说明卡片。
   - 浏览器端 `75-diag-recorder.js` 维护 250 条内存黑匣子（捕获 JS 异常、Promise 拒绝、`<video>` 错误与卡顿、异常/慢 `fetch`；录制期间写入 `sessionStorage` 防止手抖刷新丢失）；离开设置回到主界面时底部显示不占文档流的悬浮胶囊，重新打开设置时通过 `#panel.open ~ .diag-mini` 自动隐藏避免遮挡侧边栏。
   - 同步补齐全部 9 语种 `web/i18n/*.json` 并通过 `scripts/build-web.py --check-js` 编译生成 `static/*`。

---

## 二、测试与真机验收结果

- **本地自动化验证**：
  - 新增 `tests/test_diag_logger.py`（4 组完整用例：全类型密钥/URL/位置脱敏、热切换录制与 `.tar.gz` 完整性及零密钥泄露校验、30 分钟超时自动停保留包 + 事后快照 + 未登录 401 鉴权门禁、CLI 离线导出与 `tesla-live.log` 轮转），更新 `tests/test_architecture_hardening.py` `test_9` 覆盖 6 个 Python 领域 sidecar。
  - `python3 -B scripts/build-web.py --check --check-js` + 全量 **29/29** 非浏览器 Python 套件 + **13/13** `.cjs` 套件 = **42/42 全部通过**（含 `.run < 1 MiB` 门禁与 `scripts/build-openwrt-apk.py --stage-only` 确认 `diag_logger.py` 入包）。
- **F50 实机部署与命令行实测**（`10.10.1.240`）：
  - 部署全部后端与静态产物至 `/opt/tesla-sentry/`，`--ota-check` 返回 `ok 26.4.2`，`tesla-viewer` 与 `tesla-live` 服务重启正常。
  - 实机执行 `diag_logger.py` 导出 `42.5 KB` 完整 `.tar.gz`（含 20 个诊断文件，`blackbox.log` 已记录开机事件、`tesla-live.log` 截尾 256 KB、`logread-services.log` 剔除 99% `sprd-wlan` 刷屏），校验实机真实 `notify.json` 推送密钥零泄露。
- **F50 真机桌面浏览器验证**（独立新标签页、真实桌面视口）：
  - 验证「详细日志录制」标签页渲染、自定义胶囊开关热切 `DEBUG`、实时计时与备注同步、关闭设置后主界面悬浮胶囊、重开设置后悬浮胶囊自动隐藏且侧边栏无遮挡、关闭开关自动触发 `.tar.gz` 下载并原地亮起常驻绿色原生 `<a download>` 手动下载条（`44.1 KB`）、右上角「下载当前诊断包」（`46.2 KB`）均一次通过。
  - 实测拆包审计浏览器导出的 `sentrypod-diag-20261204-134246.tar.gz`（21 文件，`44.1 KB`）：`00-SUMMARY.md`、`01-session-trace.log`、`02-system-snapshot.json`、`03-config-redacted/notify.json`（真实 PushPlus Token 与 Bark Key 均强制脱敏）、`04-app-logs/*`、`05-os-filtered/logread-services.log` 与 `06-client-browser.json` 全部完整达标；同步优化过滤 `200 OK` 常规 `/api/system-status` 2 秒心跳降噪与 `card` 默认模式显示并完成 F50 重布。
  - 开关开启/关闭前后下方说明卡位置 **0px 偏移**，零应用控制台报错，临时验证标签页已关闭。
- **项目文档同步**：更新 `README.md`（补充人类版详细安装指南、AI 助手版一键提示词与部署规范、「详细日志录制」使用与脱敏说明、同步最新模块结构）、新增 `docs/AI-INSTALL.md` 并更新 `docs/INSTALL-F50.md` 排障章节。
