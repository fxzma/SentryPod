# 工程改动与真机验收记录（v26.4.0）

- **版本**：`26.4.0`
- **日期**：2026-12-04
- **验收设备**：F50（`10.10.1.240`，`http://10.10.1.240:8080`）

---

## 一、TF 卡两区存储重构与全分类统一锁定逻辑

### 1. 工程改动
- **存储模型与同步守护**（`storage_allocation.py`、`tesla-live-sync.py`、`scripts/prepare-card.py`、`scripts/device.env.example`、`scripts/setup-remote-access.sh`）：
  - 统一归档配额为单一 `archive_gib`（内部兼容 `drive_gib == archive_gib`），移除「哨兵 / 手动保存 / 最近 1 小时」自动归档策略开关；`load_policy` / `load_policy_compatible` 始终返回直读模式，老版本 `storage.json` 升级后自动停止自动拷贝。
  - 新增 `storage_allocation.locked_usage(archive, locks)`（硬链接去重），在 `/api/storage` 返回 `disk.locked_bytes`。
  - `tesla-live-sync.py` 切为纯只读监听，仅扫描 `RecentClips` 发送实时就绪事件（`LIVE_READY_SOCKET`），零 TF 卡自动拷贝写入。
- **统一锁定 / 解锁 / 删除与归档循环覆盖**（`sentry-viewer.py`）：
  - `recording_locks()` 与 `recording_action()` 扩展覆盖全 4 类录像：`SentryClips`、`SavedClips`、`DriveClips`、`RecentClips`。
  - 锁定 U 盘直读录像时校验归档已锁定空间上限与磁盘空闲底线（空间紧张时先尝试清缓存与淘汰旧未锁定归档），再通过临时目录 `fsync` + `rename` 原子拷贝落盘至归档区，返回 `msg="已锁定"`。
  - 取消锁定仅移除 `.recording-locks.json` 标记，不自动删除任何归档文件。
  - 手动删除仅清理归档区副本（仅 `DriveClips` 写 `.pruned` 墓碑防重复提取，非行车类不写墓碑且移除 `list_events` / `resolve_media_source` / 导出接口对镜像原件的 `.pruned` 屏蔽）。
  - `roll_archive_total()` 统一按事件时间从旧到新跨 4 类淘汰未锁定归档（保留最新行车分钟片段及全部已锁定录像）；`disk_guard_cycle()` 不再调用独立 60 分钟 `roll_recent()`。
  - 修复 `free_mb()` 跨平台兼容（Windows 无 `os.statvfs` 时回退 `shutil.disk_usage`）。
- **前端界面与移动端布局修复**（`sentry-viewer.py`）：
  - 存储分配页改为 2 段拖动条（`车机 U 盘` + `归档区` + 右侧自然预留）与 2 张分区卡片，移除 `#storage-policy` 开关卡片，增加「归档占满剩余」按钮及已锁定占用展示；U 盘调容弹窗明确提醒未锁定 U 盘录像将被清空。
  - 播放页「最近 1 小时」支持锁定/删除操作，`showClip()` 切段时同步更新 `playerRecording` 与标题，列表卡片新增锁定标记图标。
  - 修复 iPhone 17 Pro（`402 × 874 @3x`）实机巡检发现的 6 项移动端排版问题：
    1. `.sb-action-info` 在列布局下覆盖 `flex: none; width: 100%; overflow: hidden`，消除 ~280px 空白黑洞与长提示文字冲破右边框；
    2. `.storage-help` 由 `display: grid` 改为 `inline-flex` 居中，重排 `.sb-head` 为「标题 + `?`」与「容量胶囊 + 归档占满剩余」两行，弹窗按圆心定位紧贴图标；
    3. 移动端 `.sb-scale-row` 改为固定 `2×2` 网格，切换 `64G / 32G / 16G` 时 0px 垂直跳动；
    4. 进度条标签按轨道实际像素宽度自适应紧凑显示（如 `16G`）并增设滑块避让内边距，消除 `U ...` / `1...` 截断；
    5. `.storage-card-bar` 首行合并标题与刷新按钮，UUID 使用不换行空格防止断行；
    6. 移动端 U 盘输入框收窄至 `86px`，4 枚快捷容量芯片改为 4 列等宽网格、高度 `36px`。

### 2. 测试与真机验收
- **本地单元测试**：
  - Python：`test_storage_allocation.py`、`test_storage_api.py`、`test_recording_management.py`、`test_drive_retention.py`、`test_setup_wizard.py`、`test_install_f50.py`、`test_storage_card_standby.py`、`test_storage_resize.py` 及 `test_image_media.py` 相关用例共 **119/119 通过**。
  - JS：`tests/*.cjs` 全部 **13/13 通过**（含更新后的 `test_storage_ui.cjs` 两区交互及 352px 窄轨道与零跳动 CSS 护栏测试）。
- **F50 实机接口自检**：
  - `tesla-live-sync.py` 启动日志确认为纯只读监听模式；`/api/storage` 返回统一两区配额与 `locked_bytes`、`policy` 全 `false`。
  - 在真实 113 MB 镜像直读 `RecentClips/2026-12-03_15-00-48` 完成全链路测试：只读拒删（409）→ 锁定原子拷入归档（`msg="已锁定"`，`locked_bytes` 增加 113078169）→ 解锁保留归档副本 → 手动删归档副本（`still_in_image=True`）且 U 盘直读原件保留。
- **F50 实机浏览器验收**：
  - 桌面端真实窗口尺寸冒烟：两区横条/卡片显示正常、无归档策略开关、「归档占满剩余 / 重置」零跳动、「最近 1 小时」播放页锁定可用/只读删除禁用，0 控制台错误、0 失败请求。
  - iPhone 17 Pro 逻辑视口（`402 × 874 @3x`）专项复测：底部操作栏紧凑无溢出、顶部标题与 `?` 对齐、图例 `2×2` 切换容量 0px 偏移、`16G` 横条标签完整可读无遮挡、首行信息卡紧凑、芯片行触控均衡，6/6 全部通过。
