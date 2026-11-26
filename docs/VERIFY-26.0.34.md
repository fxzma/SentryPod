# 26.0.34 验收记录

- **验收日期**：2026-11-27
- **验收设备**：F50 真机（`http://10.10.1.240:8080`，`root@10.10.1.240`）
- **核心约束校验**：USB 启动协调器 `/opt/tesla-sentry/tesla-usb-start.sh` 全程未改动，部署与重启前后 SHA256 一致（`13e047f41497e5620d5ca8b4771cd0809e16fb8e03b16a335bd1e144ce935819`）。
- **已部署文件与备份**：
  - `/opt/tesla-sentry/sentry-viewer.py`（`v26.0.34`，SHA256 `99203521757dc9e4...`）
  - `/opt/tesla-sentry/tesla-gadget.sh`（SHA256 `1608e596f22a7dfa...`）
  - `/etc/init.d/tsf-mount`、`/etc/init.d/tesla-gadget`（含 `configfs` 兜底挂载与 `/dev/mmcblk1p1` 直探）
  - `/opt/mu300/bin/wifi-start`、`/etc/init.d/mu300-hw`（Wi-Fi 启动微调）
  - 全部原文件均备份于 F50 `/opt/tesla-sentry/bak-pre-26.0.34/`。

## 1. 本机自动化测试

- `python -B -m py_compile sentry-viewer.py`：通过。
- `python -B -m unittest -v tests/test_usb_adb_and_boot_opt.py tests/test_usb_no_empty_eject.py tests/test_watermark_speed.py tests/test_export_regressions.py`：**25/25 通过**。
- Node 播放与遥测回归（`test_playback_timeline.cjs`、`test_telemetry_state.cjs`、`test_buffered_timeline.cjs`）：**全部通过**。

## 2. F50 真机重启前后实测对比（以内核 `uptime=0.00s` 为基准）

首轮重启实测暴露出关键硬件缺陷：MU300 initramfs 在 `switch_root` 前会卸载 `/sys/kernel/config`，关闭 ADB 且启用 `/etc/mu300/usb-storage-boot` 后无任何固件钩子重新挂载 `configfs`，导致协调器超时卡住。在 `tsf-mount`、`tesla-gadget` 与 `tesla-gadget.sh` 补齐 `mount -t configfs` 兜底后，第二轮实机重启实测结果如下：

| 关键里程碑 | 优化前实测 (`2026-11-26 08:05`) | 优化后实测 (`2026-11-27 06:17`) | 实测变化 |
| --- | ---: | ---: | ---: |
| `/mnt/mmc` 寻卡耗时（`/run/blkid`） | `810ms`（扫描 98 个分区，1,439 B） | **`4ms`**（直探 `/dev/mmcblk1p1`，162 B） | **-806ms** |
| `/mnt/mmc` 挂载完成 | `6.59s` | **`4.56s`**（`dmesg` 实测） | **快 2.03s** |
| USB ADB 重绑（第 2 次 USB 枚举） | `8.10s`（强制断开重连 1 次） | **已跳过（0 次）** | **减少 1 次 USB 拔插** |
| **车机 U 盘绑定（`Mass Storage Function`）** | **`10.54s`**（第 3 次枚举） | **`4.89s`**（`dmesg` 实测，第 2 次枚举） | **快 5.65s（耗时减半）** |
| **车机完成 USB 枚举（`USB_STATE=CONFIGURED`）** | `~11.1–13.5s` | **`5.46s`**（`dmesg` 实测） | **快 ~6s** |
| `tesla-live` / `tesla-viewer` 拉起 | `13.61s`（被 `sleep 3` 阻塞） | **`~6.4s`** | **快 ~7.2s** |
| 5G 蜂窝拨号拿 IP（`dial-addr-ok`） | `12.38s` | **`11.18s`** | **快 1.20s** |
| Wi-Fi 热点 `AP-ENABLED` / 车机连入 | 正常免重启 | **`16.8s` 就绪，车机 `19.8s` 连入 Wi-Fi** | 正常免重启 |

- 重启后 gadget 功能列表：`['MaxPower', 'bmAttributes', 'f1', 'f2', 'massstorage', 'strings']`（已无 `f3` ADB 接口），UDC `25100000.dwc3` 状态 `configured`，`lun.0/file` 为 `/mnt/mmc/tesla-sentry/teslacam.img`。
- `sentry-viewer.py`、`tesla-live-sync.py`、`hostapd` 与 `dashplay` 全部服务正常运行，零 `adbd` 残留进程。

## 3. 真实 Chrome 页面与播放回归（桌面 `1440×900` + 手机 `390×844`）

- **版本与控制台健康**：重启前后 `GET /api/ver` 均返回 `{"v": "26.0.34"}`，桌面端与手机端全程 **0 JS 控制台错误 / 0 未捕获异常**。
- **「设置 → USB 调试」完整交互**：
  - 初始状态正确显示 `已开启`、USB 已加载 ADB 接口及 `auth=open` 琥珀色安全提醒；
  - 点击开关后弹窗点「取消」正确恢复勾选且不发送 `POST`；
  - 点击「确认关闭」后调用 `POST /api/system/adb` 成功关闭并持久化，移除 `f3` 且 `massstorage` 保持 `configured`；
  - 重启后刷新页面仍准确呈现 `已关闭` / `开机关闭 · USB 未加载 ADB 接口 · 控制器状态：configured`，桌面端 `刷新状态` 按钮尺寸紧凑（`85×36px`），手机 `390×844` 布局整洁无裁切。
- **播放与实时直读回归**：
  - `行车记录` 单路前视（`+7.50s`）与四路全览（`+7.70s`）播放流畅、SEI 遥测实时推进；
  - `实时预览`（exFAT 零拷贝直读车机 U 盘）正常加载重启后新录制的 `06:18:00` 四路片段并流畅推进（`06:18:37 → 06:18:45`），验证重启后车机录制与读取闭环完全正常。

## 4. 归档截图

验证截图已归档至本机 `D:/AI/F50/output/verify-26.0.34/`：
- `desktop-adb-on.png`（桌面 `1440×900` 初始开启态与安全提醒）
- `desktop-adb-off-post-reboot.png`（桌面 `1440×900` 重启后已关闭态）
- `mobile-adb-off-post-reboot.png`（手机 `390×844` 重启后已关闭态）
