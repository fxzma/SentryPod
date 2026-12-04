# 更新日志

本文件记录 **SentryPod**（原 Tesla Sentry F50）的主要功能演进与问题修复，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

本项目自 `26.0.0` 起采用纯数字语义化三段版本号（`主.次.修订`：破坏性/大代际升主位，新功能/架构能力增强升次位并归零末位，纯修复与微调升末位）；日常内部迭代先汇总在「未发布」，对外发版时一次性定版。详细工程改动与真机验收记录归档于 [docs/verification/](docs/verification/README.md)。

---

## [未发布]

### 优化
- **优化远程与移动网络下的视频传输流畅度与上行速度**：针对 4G/5G 蜂窝网络、跨网远程访问及原画播放/下载场景，全面改善多路并发时的排队延迟与速率波动，减少高延迟网络下视频加载变慢或卡顿的情况，同时继续保持快速切换视角与低内存占用。

> 工程改动与真机验收：[VERIFY-unreleased.md](docs/verification/VERIFY-unreleased.md)

---

## [未发布]

### 修复
- **优化手机竖屏播放页底栏控制区排布**：修复手机竖屏下底栏多余分割线与两行不对齐的问题，重新梳理为左右满宽对齐的规整双行——首行集中放置播放控制（回退/播放/前进）与清晰度/倍速/全屏，次行以四等分满宽整齐排列「锁定、删除、导出、更多」，并略微收紧进度条上下间距，触控更顺手清爽。

> 工程改动与真机验收：[VERIFY-unreleased.md](docs/verification/VERIFY-unreleased.md)

---

## [26.5.0] - 2026-12-04

### 优化
- **全新升级视频画面上下柔雾式行车遥测显示**：将原视频框外独立占位的行车状态栏融入视频画面上下边缘的极窄无框柔雾横条——顶部清晰呈现当前视角、时间、地点与全览入口，底部以克制纯白单色风格展示车速与踏板双微弧表、挡位、转向灯、方向盘转角刻度、辅助驾驶状态以及常驻显示的三轴 G 值读数（亦可随时收起或切换单位）；各数据位置固定锁定，数值位数变化不串位，在强光、夜景及复杂高反差画面下同样清晰易读，并针对手机竖横屏与沉浸全屏自动优化字号比例与排布。
- **移除播放页次级顶部操作栏，显著增大视频观看面积**：取消原先夹在顶栏与视频之间的次级白底操作栏，保留最顶栏标识与系统状态不动，将录像列表、返回、来源标识、导出与更多详情自然整合进底部时间轴与控制区（桌面端导出菜单同步改为向上展开，手机竖屏自动分为清爽双行不拥挤），同时收紧桌面端时间轴留白，让视频画面明显更大、视野更通透。
- **提升「详细日志录制」的抗中断与排障定位能力**：录制过程中即使遇到服务意外重启也能自动续录并保留重启前的记录，并在诊断摘要中补充各分类录像的视角数量概览（严格不涉及任何隐私数据），便于更快定位画面或播放类异常。

### 修复
- **修复 6 路新车型「行车记录」只能显示 4 路画面的问题**：修复 Model S / X 与 HW4 等 6 路车型在「最近 1 小时」可正常查看 6 路、但在「行车记录」中缺失左/右 B 柱仅显示 4 路的问题；升级后新归档的行车记录将完整保留全部 6 路画面，仍在最近 1 小时内的已归档片段也会自动补全缺失视角，同时优化 6 路车型实时预览的新片段就绪时机。

> 工程改动与真机验收：[VERIFY-26.5.0.md](docs/verification/VERIFY-26.5.0.md)

---

## [26.4.6] - 2026-12-04

### 优化
- **全新点击画面切视角交互并释放顶部空间**：去掉画面上方固定占高的摄像头切换按钮栏；点开哨兵录像默认优先显示触发报警的镜头，其余录像与实时预览均默认快速打开前视画面。单路状态下点击画面任意处（或点击右上角轻量「4路/6路全览」角标）即可退回四宫格或六宫格，在宫格中点击任意画面即可放大该路，操作更直觉跟手。
- **手机端 6 路竖屏自动对称成对排列**：在保留顶部状态与流量栏的同时，6 路车型在手机竖屏六宫格下自动按「前视/后视、左B柱/右B柱、左前翼/右前翼」成对对称排列，旋转横屏时自动切回三列布局。
- **G 值悬浮仪表默认收起为角落小胶囊**：三轴加速度悬浮仪表盘现在默认关闭不遮挡画面（仅保留右下角轻量数值胶囊），需要查看时轻触胶囊即可展开，且手机横屏展开时也自动适配紧凑尺寸。
- **消除视频画面四周与中间的多余大黑边**：播放区域现在会贴合画面真实比例紧凑排布，单路、四路全览与六路全览均可完整满框呈现（不裁切原有视野），全屏观看时各路画面也更紧密规整，视觉更干净沉浸。
- **优化加载缓冲提示与切进度出画体验**：去掉多路画面中反复弹出的零散「缓冲中…」灰框，改为顶部细微流光进度线与底部居中轻量半透明状态胶囊，并在短时瞬切时不打扰画面；多路拖动进度条时，任一路画面就绪后即可优先平滑显现，等待体感更轻快连贯。

### 修复
- **修复手机横屏观看时画面上下被裁切的问题**：修复手机横屏下视频画面未按原始比例收紧导致上下视野被截断的问题，现在竖屏与横屏均可完整呈现原始画面且无多余黑边。
- **修复 360P 多路全览拖动进度条时窗口抖动的问题**：修复在 360P 清晰度下切换时间点或拖动进度条时，视频窗口与下方控制栏上下跳动的现象，现在全程保持稳固不抖动。

> 工程改动与真机验收：[VERIFY-26.4.6.md](docs/verification/VERIFY-26.4.6.md)

---

## [26.4.5] - 2026-12-04

### 修复
- **修复 6 路车型全览模式下部分画面长时间黑屏或超时的问题**：修复 Model S / X 与 HW4 等 6 路车型在 480P / 360P 全览回看时，第 5、6 路画面可能长时间等待甚至加载超时的问题，现在 6 路画面均可快速同步出画并流畅拖动续播（4 路车型体验保持不变）。

> 工程改动与真机验收：[VERIFY-26.4.5.md](docs/verification/VERIFY-26.4.5.md)

---

## [26.4.4] - 2026-12-04

### 优化
- **显著提升在线回看与导出清晰度**：重点优化 480P 与 720P 清晰度表现，行驶画面中的车牌号、路标文字与细节边缘更锐利清晰，同时 360P 弱网档位画质也更干净；起播速度、四路同看流畅度与设备温控保持原有水平，更新后旧预览缓存自动刷新生效。
- **精简详细日志提示展示**：移除录制完成后跨页面弹出的浮动指示条（不再在刷新主界面后反复出现），录制控制与诊断包下载统一保留在「设置 → 详细日志录制」页面内，界面更清爽无打扰。

> 工程改动与真机验收：[VERIFY-26.4.4.md](docs/verification/VERIFY-26.4.4.md)

---

## [26.4.3] - 2026-12-04

### 新增
- **新增「详细日志录制」与一键导出诊断包**：在「设置 → 详细日志录制」中可随时开启记录复现异常，支持填写故障备注、查看实时录制时长并在满 30 分钟后自动停止保留；关闭开关后自动触发下载并提供常驻手动下载按钮（兼容 iOS Safari 与车载浏览器），未开启录制时也可随时点击「下载当前诊断包」。导出前自动隐藏所有密码与推送密钥且不含任何录像画面，平时保持零额外损耗。

### 优化
- **完善安装与问题排查说明**：在项目介绍中补充面向普通车主的详细安装教程、面向 AI 助手的部署与排障指南，以及「详细日志录制」的完整使用说明，同时进一步控制设备日常日志占用空间。

> 工程改动与真机验收：[VERIFY-26.4.3.md](docs/verification/VERIFY-26.4.3.md)

---

## [26.4.2] - 2026-12-04

### 优化
- **提升主界面再次打开与切换主题的加载速度**：在车机热点或远程弱网环境下，重复进入首页、刷新录像列表以及切换明暗主题时页面呈现更轻快，减少重复流量消耗。
- **提升日常使用与在线升级的整体稳定性**：全面优化视频回看、导出、事件通知与在线更新的协同表现，长期运行更稳健，旧版本设备也可直接平滑在线升级。

> 工程改动与真机验收：[VERIFY-26.4.2.md](docs/verification/VERIFY-26.4.2.md)

---

## [26.4.1] - 2026-12-04

### 优化
- **增强车载断电自愈与在线升级可靠性**：提升调整 U 盘容量及文件管理期间的防冲突与异常断电自动恢复能力，防止锁定保护占用超出归档容量上限；在线升级增加更严格的完整性校验，并支持更完整的版本回滚体验。

### 修复
- **减少待机存储写入并恢复同步状态显示**：修复开启通知后设备空闲期间反复写入状态文件的问题，显著降低机身存储消耗，并恢复同步状态的实时显示。
- **修复飞书视频推送异常**：修复未手动锁定保存的哨兵录像无法自动推送视频或手动分享视频至飞书私聊的问题。
- **修复存储卡维护与旧版迁移异常**：修复开启 U 盘管理期间格式化存储卡失败、外置 TF 卡启动较慢时无法自动补挂以及旧版设备通过安装包升级时迁移向导无法启动的问题。
- **修复单画面与四画面切换后的播放控制异常**：修复单摄与四路全览来回切换后，进度跳转恢复及 iPhone 原生全屏控制偶发失灵的问题。

> 工程改动与真机验收：[VERIFY-26.4.1.md](docs/verification/VERIFY-26.4.1.md)

---

## [26.4.0] - 2026-12-04

### 新增
- **全分类录像统一支持锁定保护**：最近 1 小时、哨兵、手动保存与行车记录均支持点击锁定保护；锁定后自动保存至归档区防止循环覆盖，取消锁定后保留在归档区等待手动删除或按时间自动循环覆盖，录像列表同步显示锁定标记。

### 优化
- **极简两区存储空间分配**：将存储卡清晰划分为「车机 U 盘」与「归档区」两部分，移除冗余的自动归档开关与细分滑块，支持一键将剩余空间全部分配给归档区，并直观展示已锁定录像占用。
- **完善 U 盘调容提醒**：调整车机 U 盘容量前明确提示未锁定的 U 盘录像将被清空，提醒提前锁定重要录像。

### 修复
- **优化手机端存储分配页面排版与触控体验**：修复窄屏下底部操作栏空白过高、提示文字超框、切换容量时图例跳动及窄段标签截断的问题，提升单手点按顺手度。

> 工程改动与真机验收：[VERIFY-26.4.0.md](docs/verification/VERIFY-26.4.0.md)

---

## [26.3.2] - 2026-12-03

### 优化
- **简化首次安装默认密码**：首次安装或使用安装向导时若不自定义密码，默认登录密码统一设为 `admin`（不再自动生成 24 位随机密码），上手登录更省心，建议登录后在设置页自行修改。

### 修复
- **修复流畅画质反复跳转后切回原画偶发长时间缓冲或卡住的问题**：提升从 480P 等清晰度快速拖动跳转后切到原画时的衔接响应与稳定性，避免桌面端四路原画卡在「缓冲中…」以及 iPhone 观看部分录像片段时加载变慢或卡顿的现象。

> 工程改动与真机验收：[VERIFY-26.3.2.md](docs/verification/VERIFY-26.3.2.md)

---

## [26.3.1] - 2026-12-03

### 优化
- **细分视频性能与温控模式（默认均衡模式）**：在「设置 → 视频编解码」提供 **性能最强**、**均衡（推荐）**、**温度最低** 与 **纯软解** 四档选择，可按用车环境在极速出画与低发热之间一键切换；默认「均衡（推荐）」兼顾流畅起播与更低机身温升，高温场景下自动降载保护。
- **显著减少在线回看对 TF 存储卡的反复擦写并释放可用空间**：日常回看、拖动进度条和切换清晰度时不再向 TF 卡持续写入大量临时小文件，延长存储卡使用寿命、提升录像可用空间，并消除长时间使用后的后台卡顿；升级后会自动温和清理旧版本遗留的临时文件。
- **进一步加快点开录像与跨段跳转的起播响应**：减少回看起播前的不必要等待与后台状态刷新干扰，打开哨兵/保存事件以及切换画质时出画更快更稳。

> 工程改动与真机验收：[VERIFY-26.3.1.md](docs/verification/VERIFY-26.3.1.md)

---

## [26.3.0] - 2026-12-03

### 优化
- **大幅提升在线回看速度并显著降低设备发热**：多视角同时回看、拖动进度条、切换录像与清晰度响应明显更快，远程访问更跟手，长时间观看机身更凉爽。
- **优化原画起播与切换体验**：打开、切视角和回看原画等待时间更短，退出播放或切换画质时响应更干脆。

### 修复
- **修复 iPhone 原画播放卡顿与画面跳动问题**：解决 iPhone 观看原画时加载慢、点跳进度条等待久及画面反复来回跳动的问题，起播和跳转更流畅。

> 工程改动与真机验收：[VERIFY-26.3.0.md](docs/verification/VERIFY-26.3.0.md)

---

## [26.2.1] - 2026-12-02

### 修复
- **增强外置 TF 卡异常重启后的自动恢复能力**：异常重启导致外置 TF 卡未能在开机阶段及时挂载时，系统会定时自动识别原存储卡并补挂、恢复车机虚拟 U 盘导出与录像同步，避免行车途中长时间缺录。
- **修复行车保留配额设为 0 及软解多路起播时的边界问题**：修复配额关闭时仍继续归档新行车片段的问题，并改善软解模式下多路同时起播时的轮转响应。

> 工程改动与真机验收：[VERIFY-26.2.1.md](docs/verification/VERIFY-26.2.1.md)

---

## [26.2.0] - 2026-12-02

### 新增
- **更新页展示最近多次版本记录**：在网页「设置 → 更新」可一次查看最近多个版本的更新内容，并自动高亮尚未升级的跨版本改动，跳过多个版本也能一眼看清累计变化。

### 优化
- **全面升级在线回看与流式播放体验**：大幅加快单路与四路全览的起播及拖动跳转响应，切换和拖动进度条保留上一帧画面不再闪黑，跨分钟衔接更顺滑，同时进一步降低播放发热。
- **大幅提升主页刷新与录像列表加载速度**：主页打开、刷新与首屏缩略图加载明显提速。

### 修复
- **修复四路硬解回看与导出画面不同步问题**：修复傍晚、出入地库等明暗变化场景下前视、左右前翼与后视画面错位的问题，四路画面保持精确同步并自动刷新旧缓存。
- **修复四画面 720P 跳转后播 1~2 秒卡顿与缓冲停滞问题**：修复 720P 拖动进度条后短暂卡住、缓冲条停滞数秒才恢复的现象。
- **修复原画播放卡顿与长时间等待问题**：加快原画起播响应，切到原画后不再被后台低画质转码拖慢或黑屏等待，并修复网络波动后偶发一直停在「缓冲中…」或误弹「轻触播放」的问题。
- **修复夜间录像偶发播放卡死问题**：解决夜间变帧率录像播放到中途卡死或反复缓冲的问题。
- **修复 iOS Safari 添加到主屏幕及分享卡片图标异常**：补齐纯白底主屏幕图标，添加到桌面后正常显示图标并在浏览器标签页打开。

> 工程改动与真机验收：[VERIFY-26.2.0.md](docs/verification/VERIFY-26.2.0.md)

---

## [26.1.1] - 2026-12-01

### 优化
- **细节调整**：优化设置页展示细节并精简前端静态资源体积。

> 工程改动与真机验收：[VERIFY-26.1.1.md](docs/verification/VERIFY-26.1.1.md)

---

## [26.1.0] - 2026-12-01

### 新增
- **F50 硬件加速视频编解码（默认硬解 H.265）**：全面启用 F50 硬件视频处理能力，在线回看、四路全览与视频导出速度明显提升、机身发热大幅降低；在「设置 → 视频编解码」可随时切换 **硬件加速 / CPU 软解** 与 **H.265 / H.264**，浏览器或设备不支持时自动兼容，无需手动调整。
- **可视化滑块拖拽分配存储空间**：全新设计「设置 → 存储分配」，通过直观的容量横条即可左右拖动分配 **车机 U 盘**、**行车记录** 与 **哨兵和手动保存** 空间，支持 `0.1 GB` 精细调节并可一步同时应用；同时取消外置 TF 卡的强制固定预留与旧版隐藏上限，剩余空间完全交由你按需分配。
- **车机 U 盘调整容量智能识别写入状态**：在网页调整车机 U 盘容量时，系统会自动识别车机当前的写入状态，待车机进入空闲时机后再自动完成容量切换，等待期间不影响正常录像与同步。
- **支持 F50 256G 存储版机身存储与双存储分工**：自动识别 256G 存储版与 64G 普通版；256G 存储版支持免插卡仅用机身存储，或将车机 U 盘、历史归档与缓存自由分工到机身和外置 TF 卡（机身系统空间自动保护，64G 普通版继续使用外置 TF 卡）。
- **无卡正常访问与网页在线管理 TF 卡**：程序与个人配置常驻机身，未插卡或换卡时仍可正常打开网页管理界面；在「设置 → 存储分配」支持重新扫描、无损挂载已有录像卡或二次确认一键格式化新卡。

### 优化
- **完善在线更新体验**：在线升级时一并自动同步硬件加速所需组件，后续新版本可直接在网页一键升级到位。

### 修复
- **提升播放与导出稳定性**：修复部分录像在片段结尾或短片段处偶发缓冲卡顿、多路合成超时异常及高并发切换时的稳定性问题。

### 升级注意
- 建议旧版本（`26.0.55` 及更早）先使用 `26.1.0` 安装包覆盖升级一次（完整保留现有配置与全部历史录像），之后即可直接在网页「设置 → 更新」一键在线升级。

> 工程改动与真机验收：[VERIFY-26.1.0.md](docs/verification/VERIFY-26.1.0.md)

---

## [26.0.55] - 2026-11-30

### 新增与完善
- **完整打包可逆 MU300 USB 启动协调补丁，全新 F50 开箱即达单次极速出盘（零反复拔插）**：
  - 新增 [scripts/mu300-usb-boot.py](scripts/mu300-usb-boot.py)（同步纳入 `.run` / `.apk` 与 `/opt/tesla-sentry/`），支持 `--check` / `--apply` / `--revert`；
  - 在全新安装（`install()`）与覆盖安装（`overwrite_install()`）阶段自动检测原版 MU300 固件的 3 个 USB 启动脚本（`/etc/hotplug.d/iface/10-mu300-usb`、`/opt/mu300/bin/mu300-usb-reset`、`/opt/mu300/bin/mu300-adbd`）：
    - 按精确锚点幂等插入带 `# BEGIN/END SENTRYPOD USB-BOOT` 标记的轻量协调判断并写入 `/etc/mu300/usb-storage-boot`，跳过插在特斯拉车机上开机 10 秒 / 48 秒的无 DHCP 强制重枚举（关闭 USB ADB 后开机约 17 秒即可一次到位导出 U 盘，全程零闪断）；
    - 修改前自动保存 `.bak.sentrypod-orig` 原始备份并在替换前执行 `sh -n` 语法预检；若固件结构不匹配则安全跳过绝不半改；若安装中途失败自动完整回滚；随时可执行 `python3 -B /opt/tesla-sentry/mu300-usb-boot.py --revert` 一键无损还原原版脚本。

> 验收记录：[VERIFY-26.0.55.md](docs/verification/VERIFY-26.0.55.md)

---

## [26.0.54] - 2026-11-30

### 修复与加固
- **消除开机阶段 USB 虚拟 U 盘并发重复挂载与多次重枚举**：
  - [scripts/tesla-gadget.sh](scripts/tesla-gadget.sh) 新增 `acquire_usb_locks()` / `release_usb_locks()`（在非 `tesla-usb-start.sh` 协调路径直调 `on/off/restore` 时自动获取 `/run/tsf-usb-start.lock` 与平台 `/run/mu300-usb-rebind.lock`，含死进程僵锁清理，并在持锁后复检 `ALREADY-ON`），彻底防止并发双 `ON` 或与 MU300 原生 `10-mu300-usb` / `mu300-adbd` 互踢；
  - [scripts/tesla-usb-start.sh](scripts/tesla-usb-start.sh) 增加 `TSF_ADB_BOOT_WAIT`（默认 `20s`）友好上限等待、调容恢复保护与平台僵锁清理，避免部分固件未写入 `/run/mu300-adb-start-finished` 时干等 90 秒导致 U 盘导不出；
  - [openwrt/init.d/tsf-mount](openwrt/init.d/tsf-mount)、[openwrt/init.d/tesla-gadget](openwrt/init.d/tesla-gadget) 与 [scripts/usb-selfheal.sh](scripts/usb-selfheal.sh) 统一优先通过 `tesla-usb-start.sh` 串行导出（不再受限是否预先存在 `/etc/mu300/usb-storage-boot`），且 `usb-selfheal.sh` 检测到开机导出锁正在持有时直接静默跳过；
  - [scripts/install-f50.py](scripts/install-f50.py) 的 `detect_existing_install()` 自动检测 `/etc/rc.d/` 中遗留的重复启动入口（`S*tesla-gadget`/`tesla-live`/`tesla-viewer`），`overwrite_install()` 覆盖安装时自动清理，保持全机仅由唯一门控 `S08tsf-mount` 拉起服务；
  - 全新安装与覆盖安装新增 `_ensure_mu300_usb_storage_boot()`：仅当只读检测到设备固件的 `mu300-usb-reset` / `10-mu300-usb` 原生支持 `usb-storage-boot` 协议时，自动启用 `/etc/mu300/usb-storage-boot`，消除插在特斯拉车机上开机 10s / 48s 的无 DHCP 强制 USB 重枚举。

> 验收记录：[VERIFY-26.0.54.md](docs/verification/VERIFY-26.0.54.md)

---

## [26.0.53] - 2026-11-30

### 变更与加固
- **强制统一 SentryPod 标准存储与挂载路径，首次部署及覆盖安装自动归位**：
  - 全设备统一采用标准布局：外置物理 ext4 TF 卡挂载至 **`/mnt/mmc`**（由 `S08tsf-mount` 按 `TSF_CARD_UUID` 开机挂载），数据目录统一位于 **`/mnt/mmc/tesla-sentry/`**（含 `teslacam.img`、`archive/`、`cache/`、`logs/`），不再沿用 `/mnt/mu300-disk`、`teslacam64.img`、`/mnt/mmc/archive` 或 `/opt/mu300` 等历史分散路径；
  - [scripts/install-f50.py](scripts/install-f50.py)、[scripts/prepare-card.py](scripts/prepare-card.py) 与 [bootstrap-f50.sh](bootstrap-f50.sh) 全面禁止将 `/dev/loop*` 等循环镜像/虚拟块设备作为数据盘，避免重启后因缺少物理分区 UUID 导致 `tsf-mount` 拒绝启动同步与 U 盘导出；
  - `detect_existing_install()` 自动检测所有非标准路径（`TSF_CARD_MNT`、`TSF_IMG`、`TSF_ARCHIVE`、`TSF_CACHE`、`TSF_LOG_DIR`）与循环镜像挂载并标记为不兼容；
  - `overwrite_install()` 覆盖安装时自动将原挂载于 `/mnt/mu300-disk` 等非标准路径的物理 ext4 分区统一挂载至 `/mnt/mmc`，通过同分区零拷贝 `os.rename()` 将旧镜像与历史录像无损归位至 `/mnt/mmc/tesla-sentry/teslacam.img` 与 `/mnt/mmc/tesla-sentry/archive`，写入严格标准化的 `/etc/tesla-sentry.conf`（含真实 `TSF_CARD_UUID`），清理失效 `@reboot` 定时任务；并在 `--start` 后执行完整 `tsf-mount start` + U 盘 `lun.0/file` 绑定校验与 `tesla-live` / `tesla-viewer` 运行校验（同时修复覆盖/清除前不再误调 `tsf-mount stop` 卸载数据盘、并完整清理 `configs/*/massstorage` 软链接）；
  - `clean_existing()` 同步清理旧配置指向 TF 卡上的非标准旧镜像/归档目录，同时严格保护 `/opt/mu300` 固件目录与 TF 卡其它无关文件；
  - [openwrt/init.d/tsf-mount](openwrt/init.d/tsf-mount) 与 [scripts/prepare-card.py](scripts/prepare-card.py) 增加 `mount -t ext4` 挂载选项回落，防止物理分区已被固件挂载至其他路径时因 `noatime` 选项差异导致二次挂载失败；[scripts/setup-wizard.py](scripts/setup-wizard.py) 在第 2 步清晰标注非标准挂载点并提供一键统一挂载至 `/mnt/mmc`。

> 验收记录：[VERIFY-26.0.53.md](docs/verification/VERIFY-26.0.53.md)

---

## [26.0.52] - 2026-11-30

### 新增
- **安装时自动检测不兼容旧版本，并引导用户明确选择「覆盖」或「清除重装」**：
  - [scripts/install-f50.py](scripts/install-f50.py) 新增 `detect_existing_install()`（及只读检测参数 `--inspect-existing`），自动识别上游旧主线（`v2.x`）、缺少 `installation.json`、缺核心模块/启动脚本、旧版 `/etc/tesla-sentry.conf`（缺 `TSF_CARD_UUID`、`/opt/mu300` 或 `0` 配额）、旧版 `storage.json` 及散落旧定时任务；
  - 新增 `--existing overwrite`（覆盖安装：更新全部程序与服务脚本、自动备份并修复 `/etc/tesla-sentry.conf` 与旧 `0` 值 `storage.json`、清理重复旧定时任务，完整保留历史录像、车机 U 盘与登录凭据）与 `--existing clean --confirm-clean`（清除重装：停止旧服务、解绑旧 `mass_storage`、清除旧安装及数据盘 `tesla-sentry/` 残留后全新安装，不触碰 TF 卡其它文件与无关定时任务）；默认 `--apply` 继续拒绝无授权覆盖；
  - [scripts/setup-wizard.py](scripts/setup-wizard.py)（Web 图形向导与 `--cli` 终端向导）、[bootstrap-f50.sh](bootstrap-f50.sh) 与 [scripts/build-openwrt-apk.py](scripts/build-openwrt-apk.py) 全链路接入不兼容版本提示，向导界面与终端均清晰列出不兼容原因，并由用户选择 **「覆盖安装（保留录像与配置）」** 或 **「清除旧安装并全新重装（输入 `CLEAR` 二次确认）」**。

### 修复
- **兼容老版本主线升级遗留的 `storage.json` 配置（`0` 表示不限制 / 缺字段 / 异常值），修复「存储分配」页按钮全部被禁用的问题**：
  - [storage_allocation.py](storage_allocation.py) 新增 `load_for_disk()`、`normalize_for_disk()`、`load_runtime_limits()`、`load_policy_compatible()` 与 `inspect_legacy_file()`，同时将默认 `TSF_ARCHIVE_TOTAL_GB` 兜底值由 `6` 统一为 `34`（避免与 `TSF_DRIVE_MAX_GB=12` 冲突）；
  - 当旧设备升级后 `storage.json` 含 `archive_gib=0`、`drive_gib=0`（老版本语义为不限制）、缺项、非整数 GiB 或格式异常时，[sentry-viewer.py](sentry-viewer.py) 的 `/api/storage` 不再返回 HTTP 400 锁死「保存归档设置」和「调整 U 盘容量」按钮，而是基于当前存储卡真实预算与已用空间自动换算合法建议配额，并在页面展示清晰迁移提示，用户可直接微调保存或调整 U 盘容量；
  - 后台清理与同步链路（[sentry-viewer.py](sentry-viewer.py) 与 [tesla-live-sync.py](tesla-live-sync.py) 的 `refresh_storage_settings()`）在用户尚未保存新配额前保持旧 `0` 语义，绝不因静默套用小配额而误删现有录像，同时正常生效 `free_min_gib` / `free_target_gib` 低空间保护；
  - [scripts/install-f50.py](scripts/install-f50.py) 原地升级 `--upgrade` 继续完整保留原 `storage.json`，并在检测到旧版配置时输出明确引导提示。
- **修复网页调整 U 盘容量后 `mass_storage` 功能可能从 USB Gadget 丢失导致车机看不到 U 盘的问题**：
  - [storage_resize.py](storage_resize.py) 调容全程接入平台 USB 重绑锁（`/run/mu300-usb-rebind.lock`）防止平台 USB 守护进程中途重配 gadget 踢掉 `mass_storage`；解绑后增加短暂稳定等待，并在恢复导出与回滚时同步校验并补建 `configs/<conf>/massstorage` 软链接与 `mass_storage.0` 功能目录；
  - [scripts/tesla-gadget.sh](scripts/tesla-gadget.sh) 将 UDC 的 `suspended` / `powered` / `default` 纳入正常已绑定状态（插在充电口或休眠车机上不再误判 `BIND FAILED` 而把 `mass_storage` 删掉回滚）；
  - [scripts/usb-selfheal.sh](scripts/usb-selfheal.sh) 补全对 `configs/<conf>/massstorage` 软链接、`lun.0/file == $IMG` 与 `UDC` 绑定的三项联合校验，并跳过调容恢复残留期间的误干预。
- **加固同步服务 `tesla-live` 在调容与运行期异常后的自动恢复**：
  - [tesla-live-sync.py](tesla-live-sync.py) 主循环补齐顶层异常兜底，避免调容或存储抖动引发进程意外退出；
  - [sentry-viewer.py](sentry-viewer.py) 在 U 盘容量调整完成并释放锁后自动检查 `tesla-live` 是否存活，若已停止立即调用 `/etc/init.d/tesla-live start` 拉起；
  - [scripts/tsf-maintenance.sh](scripts/tsf-maintenance.sh) 每 2 分钟维护巡检同步核查 `tesla-live` 状态（仅在数据盘就绪、查看器运行且无调容恢复残留时生效），意外停止时自动恢复。

> 验收记录：[VERIFY-26.0.52.md](docs/verification/VERIFY-26.0.52.md)

---

## [26.0.51] - 2026-11-29

### 变更
- **项目与内置默认品牌全面统一为 SentryPod**：
  - [sentry-viewer.py](sentry-viewer.py) 将默认品牌名由 `哨兵一剪梅` 更新为 `SentryPod`，内置默认图标 `BRAND_LOGO_B64` 替换为 `512×512` 32-bit RGBA 透明圆角双胶囊 PNG（同步新增 [assets/sentrypod-logo.svg](assets/sentrypod-logo.svg) 与 [assets/sentrypod-logo.png](assets/sentrypod-logo.png)），`brand_logo_bytes()` 与 `_notify_icon_url()` 默认回落 MIME/扩展名更新为 `image/png` / `.png`；Bark 与 PushPlus 通知文案未自定义品牌名时默认显示 `SentryPod`。
  - [scripts/setup-wizard.py](scripts/setup-wizard.py) 更新 Web / 终端安装向导标题、favicon 及顶部图标为内联 SentryPod 双胶囊 SVG；同步更新 OpenWrt LuCI 菜单（`服务 → SentryPod`）、[scripts/build-openwrt-apk.py](scripts/build-openwrt-apk.py)、[scripts/build-run-installer.py](scripts/build-run-installer.py)、[scripts/install-f50.py](scripts/install-f50.py) 与 [scripts/tsf-check.sh](scripts/tsf-check.sh) 展示文案。
  - [README.md](README.md)、[docs/INSTALL-F50.md](docs/INSTALL-F50.md) 与包元数据仓库地址同步更新为 `https://github.com/fxzma/SentryPod`；设备运行时路径、服务名及 OpenWrt 包名（`/opt/tesla-sentry`、`/etc/tesla-sentry.conf`、`tesla-viewer`、`tesla-sentry-f50`）保持不变，确保无损原地升级。

> 验收记录：[VERIFY-26.0.51.md](docs/verification/VERIFY-26.0.51.md)

---

## [26.0.50] - 2026-11-29

### 优化
- **存储分配全景条升级为「分段容器水位」样式**：
  - [sentry-viewer.py](sentry-viewer.py) 移除原先 24px 色条底部 6px 半透明暗色锯齿条，改为带 `4px` 间隔（移动端 `3px`）的独立圆角分段容器；
  - 车机 U 盘、行车记录、哨兵/手动三个活跃分区以**浅色半透明底槽 + 细内描边表示分配上限**、**全高 `100%` 同色实心填充表示当前实际已用**（分别校准浅色与深色主题对比度），未分配分区采用轻盈虚线空槽；
  - 零容量分段（如 `cache=0`）自动隐藏且不留空隙，改用 `flex-grow` 等比分配避免溢出；悬停各段显示「已用 / 分配（百分比）」提示，下方说明同步更新为直观色块图例（`实色 = 实际已用 · 浅色底槽 = 分配上限`）。
- **Bark（iOS 15+）推送自动携带自定义品牌图标与品牌名**：
  - [sentry-viewer.py](sentry-viewer.py) 新增 `_notify_icon_url()`，在 Bark JSON 载荷自动附带 `icon` 字段指向当前品牌图标（`/api/brand/logo.(png|jpg|webp)?v=<mtime>`），并同步放行带扩展名的免鉴权 `GET`/`HEAD` 路由；图标首次由 iPhone Bark 拉取后本地缓存（即使后续断网也保持展示），在「设置 → 品牌」更换图标后因 `?v=<mtime>` 变化自动刷新；
  - Bark 通知正文与测试文案在设置自定义品牌名时自动跟随品牌名显示。

> 验收记录：[VERIFY-26.0.50.md](docs/verification/VERIFY-26.0.50.md)

---

## [26.0.49] - 2026-11-28

### 优化
- **告警推送触发封面升级为原片高清抽帧（最高 `1280px` JPEG）**：
  - [sentry-viewer.py](sentry-viewer.py) 扩展 `thumb_file()` 支持高清参数（`NOTIFY_THUMB_MAX_W = 1280`、`NOTIFY_THUMB_QUALITY = 4`，使用独立缓存键与 `scale=min(iw\,1280):-2`，既保留 HW3 原生 `1280×960` 清晰度又约束 HW4 图片体积，列表缩略图继续保持 `400px q=7` 不变）；
  - `_event_trigger_image()` 改为**优先从触发镜头原片 MP4 抽取高清 JPEG**（实机冷抽约 `176 ms` / `104 KB`，命中缓存 `4.6 ms`，像素数为车机自带 `128×96 thumb.png` 的 **100 倍**），Bark（iOS）、飞书与 PushPlus 通道同步受益；
  - `_notify_thumb_url()` 默认输出 `.jpg` 扩展名以匹配 iOS 通知附件类型（`/trigger.png` 继续向下兼容）；新事件（90 秒内）若原片暂未落盘，`_serve_notify_thumb()` 会自动强刷 `IMAGE_INDEX.refresh(force=True)` 短等重试，仍不可用时自动回落车机自带 `thumb.png`，保证推送不丢图、不拖慢告警触发。

> 验收记录：[VERIFY-26.0.49.md](docs/verification/VERIFY-26.0.49.md)

---

## [26.0.48] - 2026-11-28

### 新增
- **Bark（iOS）触发画面带图推送（支持 WireGuard / 局域网）**：[image_media.py](image_media.py) 新增 `ImageIndex.get_event_thumb()` 与 `scan_event_metas()` 的 `has_thumb` 标记，直接从车机 exFAT 镜像只读提取特斯拉自带 `thumb.png`（MP4 尚未写完也能毫秒级出图）；[sentry-viewer.py](sentry-viewer.py) 新增 24 小时 HMAC-SHA256 短期签名接口 `/api/notify/thumb/<cat>/<event>/trigger.(png|jpg)`（免登录 Cookie 仅放行单张签名封面，原 `/thumb/` 仍受登录保护），Bark 推送自动附带 `image` 字段，由 iPhone 本机经 WireGuard / 局域网拉图并在锁屏展示；飞书通道同步升级为优先直读 `thumb.png` 并支持 U 盘镜像抽帧回落；PushPlus 微信卡片在配置 `https://` 回看地址时自动内嵌签名触发图。

### 优化
- **精简推送正文**：移除 Bark 通知中的「已录 x 路画面」及飞书 / PushPlus 微信卡片中的「片段：x 路画面」字段，避免将 `.mp4` 片段文件总数误标为摄像头路数，同时消除推送构造时的冗余目录统计。

> 验收记录：[VERIFY-26.0.48.md](docs/verification/VERIFY-26.0.48.md)

---

## [26.0.47] - 2026-11-28

### 新增
- **一键环境引导与安全原地升级**：新增 [bootstrap-f50.sh](bootstrap-f50.sh)，支持 `apk`/`opkg` 自动依赖安装、按 `--card-dev`/`--card-uuid` 挂载已有 `ext4` 数据盘（不自动格式化）、可选水印中文字体安装与 `--env` 外置配置接入。
- **FFmpeg 自动就绪与安装器升级模式**：[scripts/ffmpeg-system.py](scripts/ffmpeg-system.py) 新增 `--ensure`（按随包 `media/` → 达标系统版 → 联网下载校验静态包顺序自动就绪）；[scripts/install-f50.py](scripts/install-f50.py) 新增 `--allow-system-ffmpeg` 与安全原地升级 `--upgrade`（保留凭据、推送/存储配置、镜像与全部录像，不中断 USB 导出）。
- **MU300 USB 启动防竞态协调**：将 [scripts/tesla-usb-start.sh](scripts/tesla-usb-start.sh) 纳入安装包，并与 `tsf-mount`、`tesla-gadget`、`usb-selfheal.sh` 协同处理冷启动时序。
- **可选远程运维配置模板**：新增不含敏感信息的 [scripts/wg-home-watchdog.sh](scripts/wg-home-watchdog.sh)、[scripts/setup-remote-access.sh](scripts/setup-remote-access.sh) 与 [scripts/device.env.example](scripts/device.env.example)，完善 `.gitignore` 与 CI 校验。

### 修复
- **iPhone 全屏拖动时间轴**：网页全屏（`.player.expanded`）补齐 `touch-action: none`、44px 触控热区、安全区定位及 non-passive 触控拖动接管；单路原生全屏（`webkitEnterFullscreen` + `ManagedMediaSource`）同步原生进度条 `seeking`/`seeked`/`play`/`pause` 状态，消除拖动回弹。
- **缺录黑屏与遮罩提示**：移除 `mountCell()` 与 `v.onended` 的暗色遮罩及居中「此时段无画面」提示；新增 `clipPlayableFiles()` / `findPlayableClip()` / `resolvePlayableTarget()`，单路遇缺口或整段缺镜头时自动无缝衔接下一有效段，四路全览静默保持末帧并准时切段。
- **实时预览续播与状态恢复**：自动播放降级保留 `followLatest` 状态，不再误判正在 `startBuffer` 的 MSE 视频；片段末尾点击播放优先切入新片段或通过 `/api/live/status?fresh=1` 即时刷新等待续播，不再跳回最早片段；补充 2.5 秒短轮询、SSE 重连与前台切回核对及新片段提前预热。

> 验收记录：[VERIFY-26.0.47.md](docs/verification/VERIFY-26.0.47.md)

---

## [26.0.46] - 2026-11-27

### 优化
- **重构「设置 → 推送」页面布局**：内容区收敛为独立卡片分层（「通用设置」+「推送通道」卡片组，带 `已开启 N / 3` 实时徽章）；微信（PushPlus）、Bark（iOS）、飞书分别配备独立卡片、品牌色标识、动态状态徽章与通道特性标签。
- **表单排版与移动端适配**：补齐显式顶部字段标签，桌面端改为双列紧凑网格，将仅飞书使用的延迟参数收归飞书卡片内；修复移动端（`<= 640px`）底部按钮区多余留白与标题行对齐问题。

> 验收记录：[VERIFY-26.0.46.md](docs/verification/VERIFY-26.0.46.md)

---

## [26.0.45] - 2026-11-27

### 新增
- **Bark（iOS）推送通道**：与微信（PushPlus）、飞书并列独立配置，支持官方 `api.day.app`、纯 Device Key、自建 Bark 服务与多设备并发推送；支持自定义分组（默认 `哨兵监控`）、5 档提醒级别、点开通知直达对应录像页面及单通道连通性测试。
- **多通道容错与脱敏**：三通道在 `notify_push()` 中完全隔离，单通道异常不影响其余通道；`notify.json` 保持 `0600` 权限，`/api/notify` 仅返回 `has_bark_url` 布尔标记，留空保存不覆盖已有配置。

> 验收记录：[VERIFY-26.0.45.md](docs/verification/VERIFY-26.0.45.md)

---

## [26.0.44] - 2026-11-27

### 优化
- **直读车机 U 盘 `event.json` 实现秒级告警**：[image_media.py](image_media.py) 新增轻量级只读扫描 `ImageIndex.scan_event_metas()`，直接读取 U 盘镜像内 `SentryClips` / `SavedClips` 事件元数据（无需解析 MP4 盒结构，单次约 15 ms）；关闭哨兵录像归档后仍可照常自动推送。
- **压缩告警端到端延迟**：将 `notify_loop()` 轮询周期固定为 5 秒；微信（PushPlus）与 Bark 读到有效 `event.json` 后即时推送，飞书通道继续按延迟配置等待封面/片段就绪。

> 验收记录：[VERIFY-26.0.44.md](docs/verification/VERIFY-26.0.44.md)

---

## [26.0.43] - 2026-11-27

### 优化
- **重构「设置 → 存储分配」可视化交互**：顶部升级为双层全景容量条（细分车机 U 盘、行车记录、哨兵/手动、安全预留、缓存预算与未分配空间并叠加实时已用比例），空输入时保持布局不跳动。
- **滑块、实测时长换算与一键预设**：归档上限与行车记录上限新增带「当前已用」刻度线的范围滑块与可存时长/条数换算，低于当前已用量时行内给出清理量预警；新增「均衡推荐」「行车优先」「哨兵优先」三档一键预设，并将低空间保护参数收拢至可折叠栏。
- **车机 U 盘调容体验升级**：新增 `16 / 32 / 64 / 128 GB` 快捷档位按钮（超卡容量自动禁用）与独立的增减空间影响预览。

> 验收记录：[VERIFY-26.0.43.md](docs/verification/VERIFY-26.0.43.md)

---

## [26.0.42] - 2026-11-27

### 修复
- **消除切换「实时预览」时的顶栏横向位移**：调整 `html.overlay-open` 滚动策略以保留 `scrollbar-gutter: stable` 预留槽（仅全屏下收起），消除切换浮层时的 17px 视口跳动。
- **锁定顶栏网速与状态列宽**：移除 `.system-status strong.is-empty` 的列宽收缩覆盖，固定等宽列占位，切页与数值刷新全程零位移；优化 `closePlayer()` 避免切回列表时闪回旧分类及重复点击重刷。

> 验收记录：[VERIFY-26.0.42.md](docs/verification/VERIFY-26.0.42.md)

---

## [26.0.41] - 2026-11-27

### 新增
- **跨端内置日历弹窗（`#dpick-modal`）**：替代隐藏的原生 `<input type="date">`，解决 iOS Safari / 微信 WebView 等移动端点击「选择日期…」无响应问题；日历自动以圆点标注有录像日期，支持按月切换、未来日期禁用与「全部日期 / 今天」快捷操作。

### 修复
- 修复窄屏（`<= 640px`）WebKit 环境下筛选下拉框右侧箭头被渐隐遮罩淡出的问题。

> 验收记录：[VERIFY-26.0.41.md](docs/verification/VERIFY-26.0.41.md)

---

## [26.0.40] - 2026-11-27

### 修复
- **微信内置浏览器直达链接自动起播与防死锁**：为 `<video>` 补齐 `muted` / `playsinline` / `webkit-playsinline` / `x5-playsinline` 属性；新增 `MicroMessenger` 环境 `WeixinJSBridge` 自动解锁唤醒与 `tryPlay()` 1200ms 状态看门狗，在自动播放被系统严格拦截时自动退出「缓冲中…」并展示「轻触播放」遮罩，兼容 MSE 瞬时 `AbortError` 恢复与四路全览手势上下文。

> 验收记录：[VERIFY-26.0.40.md](docs/verification/VERIFY-26.0.40.md)

---

## [26.0.39] - 2026-11-27

### 优化
- **统一摄像头命名**：将推送通知中的侧摄像头名称统一修正为与播放器一致的「左前翼 / 右前翼」。
- **回看链接自动预填与防漏开**：设置页新增「填入当前地址」按钮，未保存链接前缀时自动预填当前访问地址（如 `http://<设备IP>:8080`）；开启任一推送通道时若总开关未开启则自动同步勾选。

> 验收记录：[VERIFY-26.0.39.md](docs/verification/VERIFY-26.0.39.md)

---

## [26.0.38] - 2026-11-27

### 变更
- **微信推送通道切换为 PushPlus**：将微信推送由 WxPusher 替换为 PushPlus 微信公众号通道（纯标准库对接 `https://www.pushplus.plus/send`），支持标题直出事件/镜头/原因、HTML 卡片与一键回看链接、可选 `topic` 群发、中文错误码提示及 `0600` 权限脱敏存储。

> 验收记录：[VERIFY-26.0.38.md](docs/verification/VERIFY-26.0.38.md)

---

## [26.0.37] - 2026-11-27

### 新增
- **多通道告警框架与 WxPusher 接入**：抽取通用事件元数据解析与多通道并行分发机制，支持旧版 `notify.json` 自动迁移、按通道独立测试与敏感字段掩码保护。

> 验收记录：[VERIFY-26.0.37.md](docs/verification/VERIFY-26.0.37.md)

---

## [26.0.36] - 2026-11-27

### 新增
- **三轴加速度悬浮 HUD（`#ghud-wrap`）**：基于 `/api/telemetry` 的 SEI `Ax / Ay / Az` 数据与 `requestAnimationFrame` 60fps 帧间插值，集成 2D 摩擦圆（自动量程 `0.5G / 1.0G / 1.5G`、拖尾残影与极值包络）、垂直冲击游标与近 5 秒路面颠簸波形；支持 `G` / `m/s²` 切换、三角落换位与收起持久化，哨兵录像自动隐藏。

> 验收记录：[VERIFY-26.0.36.md](docs/verification/VERIFY-26.0.36.md)

---

## [26.0.35] - 2026-11-27

### 修复
- **行车行程驻车切分**：将 D/R 档静止状态（Auto Hold，车速 `<= 0.5 km/h`）纳入 5 分钟驻车分段计时（升级 `DRIVE_STATE_VERSION = 2`），解决长时驻车未挂 P 档导致行程误合并的问题，同时避免红灯短停误切分。
- **P 档遥测误显修复**：修正 Tesla SEI Proto3 省略 `gear_state = 0` 字段时误解码为 D 档的问题，并同步更新遥测与水印缓存键。

> 验收记录：[VERIFY-26.0.35.md](docs/verification/VERIFY-26.0.35.md)

---

## [26.0.34] - 2026-11-27

### 新增
- **网页端 MU300 USB ADB 调试开关（`/api/system/adb`）**：在「设置 → 系统与偏好」展示持久化状态、Gadget 绑定状态与安全提醒，切换全程持有跨进程 USB 互斥锁并等待 UDC 重绑定完成。

### 优化与修复
- **关闭 ADB 后冷启动 `configfs` 兜底挂载**：在 `tsf-mount`、`tesla-gadget` 与 `tesla-gadget.sh` 补齐幂等 `mount -t configfs`，消除关闭 ADB 后的启动隐藏缺陷。
- **冷启动与 U 盘绑定提速**：`tsf-mount` 优先直探 `/dev/mmcblk1p1` 校验 UUID 再回退全盘扫描，`tesla-gadget.sh` 将固定等待改为 `0.2s` 步长轮询 `configured`，实机冷启动车机 U 盘暴露耗时由 `10.54s` 缩短至 `4.89s`。

> 验收记录：[VERIFY-26.0.34.md](docs/verification/VERIFY-26.0.34.md)

---

## [26.0.33] - 2026-11-27

### 优化与修复
- **音频队列为空时不触碰 USB 导出**：`tesla-sync.sh` 将 `boombox-queue` 探测提前至解绑 UDC 之前，无锁车音时直接跳过，避免定时任务空弹虚拟 U 盘。
- **导出水印车速 0.1 秒平滑采样**：`_wm_ass_multi` 车速采样精度升级为 `0.1s`（相邻同值自动合并），消除急加速/急刹时的台阶跳变。
- **退出全屏图标对称性修复**：修正 `updateFullscreenButton()` 的四向内收 SVG 路径。

> 验收记录：[VERIFY-26.0.33.md](docs/verification/VERIFY-26.0.33.md)

---

## [26.0.32] - 2026-11-26

### 优化与修复
- 移除播放器底部冗余的时间片段按钮排，在桌面进度条上补充悬停时间戳提示。
- 放大桌面与手机端行车遥测图标，手机端遥测条满宽对齐，精简手机端顶栏重复时间显示并修复流量读数空闲态多余间距。
- 优化 iPhone 单路全屏优先调用系统原生 `webkitEnterFullscreen()`，修复全屏兜底模式下按钮配色与裁切问题。

> 验收记录：[VERIFY-26.0.32.md](docs/verification/VERIFY-26.0.32.md)

---

## [26.0.31] - 2026-11-26

### 新增与优化
- **双模式视频导出面板（「原片直下」与「合成 / 裁剪」）**：支持按当前镜头默认勾选、真实大小展示、跨最多 3 个连续分钟片段裁剪合成（最长 120 秒）、跨段连续 ASS 遥测水印、服务端合成直推飞书、后台等待最小化胶囊与 `POST /api/export/cancel` 实时取消。
- **零 `/tmp` 占用流式 ZIP 与断点续传**：`/api/export/<cat>/<event>` 升级为流式 `ZIP_STORED` 实时输出；修复 `/api/export/burn/dl` 的 `HEAD` 响应头与 `Range` 分段下载，成品缓存保留 15 分钟支持重复下载。
- **沉浸式真全屏播放**：修复全屏留白与 `ResizeObserver` 竞态，进入全屏后纯黑满屏、半透明悬浮控条 2.8 秒自动隐藏并支持双击切换全屏。

> 验收记录：[VERIFY-26.0.31.md](docs/verification/VERIFY-26.0.31.md)

---

## [26.0.30] - 2026-11-26

### 优化
- **调整缺录判定阈值以消除正常切段误报**：将 SEI 缺录下界调整为 `> 1.5 秒`（验证窗口扩展至 `<= 5 秒`），无 SEI 片段时钟兜底门槛提升至 `> 2.5 秒`，彻底过滤特斯拉车机每分钟等待 IDR 关键帧产生的 0.17–0.69 秒正常缝隙，同时准确保留真实断录区间。

> 验收记录：[VERIFY-26.0.30.md](docs/verification/VERIFY-26.0.30.md)

---

## [26.0.29] - 2026-11-26

### 优化与修复
- 桌面端整合镜头切换、分段遥测仪表条（固定数字宽度零抖动）与操作按钮进单行 `52px` 顶栏，显著提升视频画幅高度。
- 将「行车数据」与「文件信息」合并为右侧可收起停靠侧栏（手机端自动回退为底部抽屉），支持边播边看 SEI 数据。
- 修复桌面端双层滚动条及点击播放/暂停按钮 SVG 图标无响应的问题。

> 验收记录：[VERIFY-26.0.29.md](docs/verification/VERIFY-26.0.29.md)

---

## [26.0.28] - 2026-11-26

### 优化与修复
- 统一前后端摄像头中文命名（`左前翼 / 右前翼`、`左B柱 / 右B柱`）及多语言字典，统一以 `<dialog>` 替换全站原生 `confirm()` / `prompt()` 弹窗。
- 优化实时预览控制栏排版、倍速向上弹出菜单、深浅模式三态切换（「跟随系统 / 浅色 / 深色」）与「默认 / 简洁白 / 暖纸 / 像素」四套风格一致性；补充触发原因翻译、`/favicon.ico` 放行与列表节点复用。

> 验收记录：[VERIFY-26.0.28.md](docs/verification/VERIFY-26.0.28.md)

---

## [26.0.27] - 2026-11-26

### 优化
- 手机端录像列表与播放抽屉补齐单条容量展示；循环录像（最近 1 小时 / 实时预览）强化锁定与删除按钮不可用态。
- 统一纯 U 盘直读事件的锁定/删除交互：支持一键「保存到盒子归档并锁定」，只读直读事件禁止删除并给出清晰提示。

> 验收记录：[VERIFY-26.0.27.md](docs/verification/VERIFY-26.0.27.md)

---

## [26.0.26] - 2026-11-26

### 新增
- **录像归档策略配置**：在「设置 → 存储分配」支持独立开关哨兵录像、手动保存与最近 1 小时归档（行车记录始终归档），配置写入 `storage.json` 并热更新生效。
- **视频来源标识**：接口返回 `source: "image" | "archive"` 及 `X-TSF-Source` 响应头，播放器顶栏展示 `U盘直读` / `盒子归档` / `混合来源` 徽标；精简实时预览底栏为 SSE 推送加 10 秒兜底。

> 验收记录：[VERIFY-26.0.26.md](docs/verification/VERIFY-26.0.26.md)

---

## [26.0.25] - 2026-11-26

### 新增
- **零拷贝直读镜像架构（[image_media.py](image_media.py)）**：基于 `exfat_volume` 提供只读无挂载 exFAT 媒体索引与随机流读取，默认不再将 `RecentClips` 重复拷贝至归档区，四路 `moov` 写齐后 1 秒级直读就绪；查看器全链路无缝融合镜像与归档双源（连续文件走 FFmpeg `subfile:`，碎片文件走本机回环随机令牌代理）。

> 验收记录：[VERIFY-26.0.25.md](docs/verification/VERIFY-26.0.25.md)

---

## [26.0.24] - 2026-11-25

### 修复
- **兼容车机格式化后的分区 exFAT 卷（[exfat_volume.py](exfat_volume.py)）**：统一同步、容量统计与挂载的 exFAT 定位逻辑，同时兼容裸卷、MBR 与 GPT 分区表，并在原地格式化或镜像变化时安全重新识别恢复同步。

> 验收记录：[VERIFY-26.0.24.md](docs/verification/VERIFY-26.0.24.md)

---

## [26.0.23] - 2026-11-25

### 修复
- 修复时间轴跳转落在整秒边界前亚微秒处时，四路分片播放因浮点精度误差死循环重拉同一分片、卡死在「缓冲中…」的问题（毫秒对齐 `locateWall()`，优化 `previewStream()` 与 `bufferedPosition()` 边界处理）。

> 验收记录：[VERIFY-26.0.23.md](docs/verification/VERIFY-26.0.23.md)

---

## [26.0.22] - 2026-11-25

### 优化与修复
- 局域网原画识别补充 RFC 6598 `100.64.0.0/10`，增加四路原画段尾 15 秒并行预热与 `/media` 非阻塞 `select()` 写回。
- 修复桌面浏览器后台切回前台后的同步乒乓循环，新增 iOS 17.1+ `ManagedMediaSource` 20 秒主动预缓冲支持。

> 验收记录：[VERIFY-26.0.22.md](docs/verification/VERIFY-26.0.22.md)

---

## [26.0.21] - 2026-11-25

### 修复
- 修复四路稳态播放下流式续编互相抢占导致缓冲停滞的问题，将前端预读水库扩展至 18–20 秒并引入全览低水位补片与后端最短缓冲优先（EDF）调度。

> 验收记录：[VERIFY-26.0.21.md](docs/verification/VERIFY-26.0.21.md)

---

## [26.0.20] - 2026-11-25

### 优化与修复
- 预览转码管线升级为流式边编边吐，启用大核轮换、温控降核与后台异步缓存清理；修复四窗口单路终态失败连带卡死全览的问题，支持单格原地重试及单路/全览无缝复用 `<video>` 与解码缓冲。

> 验收记录：[VERIFY-26.0.20.md](docs/verification/VERIFY-26.0.20.md)

---

## [26.0.19] - 2026-11-23

- 播放进度条新增浏览器已缓冲灰色区间显示（四路展示各路共同缓存部分）。（[验收记录](docs/verification/VERIFY-26.0.19.md)）

## [26.0.18] - 2026-11-23

- 行车状态栏固定占位高度，同片段切镜头复用遥测，详情弹窗改为浮层/手机底部抽屉避免挤压视频尺寸。（[验收记录](docs/verification/VERIFY-26.0.18.md)）

## [26.0.17] - 2026-11-23

- 离线安装包内置经验证的 AArch64 FFmpeg/FFprobe 并固定安装至 `/usr/bin`，带校验与失败回滚；播放源与分片读取增加临时断连自动重试。（[验收记录](docs/verification/VERIFY-26.0.17.md)）

## [26.0.16] - 2026-11-22

- 删除录像后首页立即刷新归档用量，不再等待容量缓存过期。（[验收记录](docs/verification/VERIFY-26.0.16.md)）

## [26.0.15] - 2026-11-22

- 收紧顶部流量图标与瞬时/累计数值间距。（[验收记录](docs/verification/VERIFY-26.0.15.md)）

## [26.0.14] - 2026-11-22

- 收紧顶部温度、CPU 与内存标签和数值间距。（[验收记录](docs/verification/VERIFY-26.0.14.md)）

## [26.0.13] - 2026-11-22

- 顶部累计流量固定两位小数显示并优化窄屏换行边距。（[验收记录](docs/verification/VERIFY-26.0.13.md)）

## [26.0.12] - 2026-11-22

- 统一顶部五项系统与流量指标单位及右对齐精度。（[验收记录](docs/verification/VERIFY-26.0.12.md)）

## [26.0.11] - 2026-11-22

- 固定顶部系统状态与视频流量列宽占位，数值位数变化时相邻元素零偏移。（[验收记录](docs/verification/VERIFY-26.0.11.md)）

## [26.0.10] - 2026-11-22

- 将视频实时接收速度（`↓`）与累计用量（`Σ`）整合至顶部状态栏。（[验收记录](docs/verification/VERIFY-26.0.10.md)）

## [26.0.9] - 2026-11-22

- 新增播放视频流量速率与累计用量统计；前台页面每 2 秒刷新设备状态、后台自动暂停。（[验收记录](docs/verification/VERIFY-26.0.9.md)）

## [26.0.8] - 2026-11-22

- 实时预览恢复从最新片段第 0 秒开始播放。

## [26.0.7] - 2026-11-22

- 实时预览支持从最新片段第 45 秒切入播放，切段后从第 0 秒衔接。（[验收记录](docs/verification/VERIFY-26.0.7.md)）

## [26.0.6] - 2026-11-22

- 首页支持 gzip 压缩与 ETag 304 缓存，外语字典按需加载，优化录像列表单趟分组与节点复用。（[验收记录](docs/verification/VERIFY-26.0.6.md)）

## [26.0.5] - 2026-11-22

- 首页与登录页首帧渲染已选深浅主题与皮肤，提升弱对比文本可读性与手机端存储校验提示位置。（[验收记录](docs/verification/VERIFY-26.0.5.md)）

## [26.0.4] - 2026-11-22

- 优化四套皮肤深浅色预览、设置侧栏对比度与统一 SVG 空状态图标。（[验收记录](docs/verification/VERIFY-26.0.4.md)）

## [26.0.3] - 2026-11-22

- 优化手机首页存储摘要折叠展示与首次加载失败原页重试。（[验收记录](docs/verification/VERIFY-26.0.3.md)）

## [26.0.2] - 2026-11-22

- 行车状态面板移至视频上方，锁定与删除调整为控制栏同风格图标按钮，优化手机端单行标题与横屏视口空间。（[验收记录](docs/verification/VERIFY-26.0.2.md)）

## [26.0.1] - 2026-11-22

- 统一「行车记录」命名，将系统状态栏提升至全局顶部；新增哨兵、手动保存与整段行车记录的播放页锁定、解锁与删除保护。（[验收记录](docs/verification/VERIFY-26.0.1.md)）

## [26.0.0] - 2026-11-22

- 正式启用三段式版本号。
- 保留原片完整长度，修复文件名时间重叠导致的片尾截断；新增后台原片帧序缺录分析与播放时间轴缺口标记；重构四路拖动优先级调度、30 秒统一重试预算及 78°C/70°C/65°C 分级温控恢复策略。（[验收记录](docs/verification/VERIFY-26.0.0.md)）

---

## 历史版本（`2.8.42-replay.N`）

### [2.8.42-replay.40] - 2026-11-21
- 统一录像首页、播放器与独立设置页为 OpenWrt 风格布局及移动端抽屉导航；修复暂停拖动落在已缓冲片段末端时的取片问题。（[验收记录](docs/verification/VERIFY-replay.40.md)）

### [2.8.42-replay.39] - 2026-11-21
- 车机 U 盘容量调整改为明确确认后清空重建空盘（保留盒子归档区），并具备失败回退保护。（[验收记录](docs/verification/VERIFY-replay.39.md)）

### [2.8.42-replay.38] - 2026-11-21
- 新增容量分配条与实际用量显示，完善 USB 解绑与重复绑定兼容处理。（[验收记录](docs/verification/VERIFY-replay.38.md)）

### [2.8.42-replay.37] - 2026-11-21
- 新增「设置 → 存储分配」及独立 U 盘镜像容量维护模块（`storage_allocation.py`、`storage_resize.py`）。（[验收记录](docs/verification/VERIFY-replay.37.md)）

### [2.8.42-replay.36] - 2026-11-21
- 新增全新 ARM64 F50/OpenWrt 安装器（`install.sh`、`scripts/install-f50.py`）及含独立 ARM64 运行时的离线完整包构建方案。

### [2.8.42-replay.35] - 2026-11-21
- 播放页时间轴请求默认使用 `gaps=0` 实现快速起播，优化加载期间的播放/暂停操作响应。

### [2.8.42-replay.34] - 2026-11-21
- 自动跨过缺录区间时改为静默衔接，保留手动拖动与悬停时的缺录提示。

### [2.8.42-replay.33] - 2026-11-21
- 修复行车记录达到配额后停止新增的问题，改为按最旧行程循环淘汰并复用墓碑防重复归档。

### [2.8.42-replay.32] - 2026-11-21
- 缺录白色区间按实际时间轴比例绘制并保留 1 像素最小宽度，合并全览多路与首尾空档。

### [2.8.42-replay.31] - 2026-11-21
- 修复分片播放回拖后停在片尾持续缓冲的问题，完善结束状态恢复逻辑。
