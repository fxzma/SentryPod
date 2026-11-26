# 26.0.27 手机端列表容量补齐与只读直读锁定/删除交互验收记录

2026-11-26，已部署到 F50，`/api/ver` 返回 `26.0.27`。

## 变更内容

- **手机端与播放侧栏补齐视频容量（`sentry-viewer.py`）**：
  - 取消 `@media (max-width:600px)` 中对 `.record-size` 的隐藏，采用两行紧凑网格布局将容量置于时间与分类/触发原因下方，缩略图与播放图标跨两行对齐，在不增加卡片高度的前提下适配 `320px–600px` 手机视口；电脑端与平板端列布局保持不变。
  - 播放页侧边栏/手机抽屉列表（`showLibrary()`）同步附带视频容量（`日期 · 分类/原因 · 容量`）。
- **「最近 1 小时」与「实时预览」锁定/删除按钮置灰不可用（桌面与手机同步）**：
  - 保持 `#record-lock` 与 `#record-delete` 按钮可见，统一强化 `:disabled` 与 `[aria-disabled="true"]` 灰态样式（`opacity: .38`、`background: var(--panel2)`、`cursor: not-allowed`），点击弹出「循环录像不支持锁定和删除」。
- **纯只读 U 盘直读事件（哨兵录像 / 手动保存）操作规则同步（桌面、手机与后端）**：
  - `list_events()` 为每条事件显式返回 `"in_archive": true | false`（标记盒子归档区是否存在视频副本）。
  - **锁定按钮**：纯 U 盘直读事件保留可用，提示与无障碍标签改为「保存到盒子归档并锁定」；点击后后端原子转存到盒子归档区并锁定，返回「已保存到盒子归档并锁定」，前端立即同步刷新来源徽标为 `盒子归档` 并更新详情来源。
  - **删除按钮（方案 A）**：纯 U 盘直读事件（`in_archive === false`）按钮置灰不可用，悬停与点击提示统一为「该录像为只读 U 盘直读，无法直接删除」；后端 `recording_action()` 同步强校验，对无归档副本的删除请求直接返回错误且不写 `.pruned` 墓碑。

## 真机与浏览器验收结果

### 1. 部署与基线保护（F50 `10.10.1.240`）

| 检查项 | 结果 |
| --- | --- |
| 远端自检 | `py_compile` 与 `sentry-viewer.py --ota-check` 返回 `ok 26.0.27` |
| 服务与版本 | `/api/ver == 26.0.27`，`tesla-viewer`、`tesla-live` 正常运行，`sentry-viewer.py` 远端 SHA-256 与本机一致 |
| 配置与 USB 保护 | `/etc/tesla-sentry.conf`、`settings.json`、`storage.json` 哈希及 `auth.conf` 元数据前后一致；`UDC=25100000.dwc3`、`lun.0/file=/mnt/mmc/tesla-sentry/teslacam.img` 不变 |

### 2. 真实 Chrome 手机端（390px / 320px）与桌面端（1366px）实测

| 验收场景 | 实测结果 |
| --- | --- |
| `/api/events` `in_archive` 标记 | `RecentClips` 为 `false`，已归档的 `SentryClips` / `SavedClips` / `DriveClips` 均为 `true` |
| 手机端 `390px` 四大分类列表容量 | `SentryClips`（`1102.9 MB`）、`RecentClips`（`109.5 MB`）、`SavedClips`（`1510.1 MB`）、`DriveClips`（`9317.8 MB`）全部清晰显示在时间与分类下方，无遮挡无横向溢出 |
| 窄屏手机 `320px` & 桌面 `1366px` 列表容量 | 均正常显示 `109.5 MB`，`scrollWidth <= clientWidth` |
| 播放页侧栏容量与「最近 1 小时 / 实时预览」灰态按钮 | 侧栏显示 `2026/11/26 · 最近1小时 · 109.5 MB`；桌面端与手机端 `#record-lock`、`#record-delete` 均保持显示、明显灰态（`opacity: 0.38`、`cursor: not-allowed`），点击弹出「循环录像不支持锁定和删除」 |
| 五大入口播放回归 | `RecentClips`、`实时预览`、`SentryClips`、`SavedClips`、`DriveClips` 3s 均稳定推进 `3.00s`，已归档事件锁定/删除按钮均正常可用，全程 `0 pageerror` |

测试结束后设备温度 `47.6°C`，可用内存 `1033 / 1473 MB`，`/mnt/mmc` 可用空间 `30,652 MB`，`dmesg` 零 USB/MMC/ext4 错误。

## 本机自动化与纯镜像哨兵 UI 闭环回归

- `py_compile`、5 项 Node 时序/缓冲测试、9 项 Python 单元测试套件共 110 个用例全部通过（含 `tests/test_image_media.py` 校验纯直读哨兵删除被拒并报「该录像为只读 U 盘直读，无法直接删除」、锁定落盘返回「已保存到盒子归档并锁定」及解锁后正常删除归档副本）。
- 本地真实 Chrome 端到端测试（`test_local_browser_26_0_27.py` + `tests/storage_browser.py`）覆盖 `320px / 390px / 1440px` 视口：验证纯 U 盘直读哨兵事件锁定提示为「保存到盒子归档并锁定」、删除按钮灰态点击提示「该录像为只读 U 盘直读，无法直接删除」、点击锁定后转存归档并自动切换 `● 盒子归档` 徽标、解锁后删除恢复可用。

## 备份与原始记录

- F50 部署备份：`/opt/mu300/mobile-size-readonly-20261126/backup`
- 本机部署与验收原始记录及截图：`D:\AI\F50\output\mobile-size-readonly-20261126`
