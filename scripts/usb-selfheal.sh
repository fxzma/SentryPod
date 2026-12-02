#!/bin/sh
# usb-selfheal.sh - 虚拟U盘自愈
#
# 场景: 主机(特斯拉车机 / Windows)对 U 盘执行"弹出"时, mass_storage 会收到
#       SCSI eject, 内核随即清空 lun.0/file, U 盘从此不再出现, 直到重新绑定镜像。
# 本脚本检测到 LUN 为空时自动重新导出, 建议由 cron 每 1~2 分钟执行一次。
#
# 安全: 与网页 U盘管理 / tesla-sync.sh / tesla-live-sync.py 共用跨进程锁,
#       别人持锁时直接跳过; 网页"U盘管理"模式(镜像已挂载)期间同样不干预。

[ -f /etc/tesla-sentry.conf ] && . /etc/tesla-sentry.conf

: "${TSF_DIR:=/opt/tesla-sentry}"
: "${TSF_IMG:=$TSF_DIR/teslacam.img}"
: "${TSF_MNT:=/tmp/teslamnt}"
: "${TSF_LOG_DIR:=$TSF_DIR}"
: "${TSF_USB_LOCK:=/tmp/tsf-usb.lock}"

IMG="$TSF_IMG"
MNT="$TSF_MNT"
LOCK="$TSF_USB_LOCK"
LOG="$TSF_LOG_DIR/tesla-gadget.log"
GADGET_SH="$TSF_DIR/tesla-gadget.sh"

# 跨进程互斥: 拿不到锁立刻退出 (下一轮 cron 再来)
exec 9>"$LOCK" 2>/dev/null || exit 0
flock -n 9 || exit 0
BOOT_LOCK="${TSF_USB_BOOT_LOCK:-/run/tsf-usb-start.lock}"
if [ -d "$(dirname "$BOOT_LOCK")" ] && exec 8>"$BOOT_LOCK" 2>/dev/null; then
    flock -n 8 || exit 0
fi

find_gadget() {
    if [ -n "$TSF_GADGET" ] && [ -d "$TSF_GADGET" ]; then echo "$TSF_GADGET"; return 0; fi
    for d in /sys/kernel/config/usb_gadget/*/; do
        [ -d "$d/configs" ] && { echo "${d%/}"; return 0; }
    done
    return 1
}

remount_card_if_needed() {
    # 外置 TF 卡重启晚于 60s 就绪（tsf-mount 超时进入无卡待机）时，检测到匹配 UUID 的
    # ext4 数据卡已出现且目标挂载点空闲，自动补挂并拉起 tesla-live，再由下方逻辑补导出 U 盘。
    [ "${TSF_STORAGE_MODE:-}" = "internal" ] && return 0
    [ -n "${TSF_CARD_UUID:-}" ] && [ -n "${TSF_CARD_MNT:-}" ] || return 0
    awk -v m="$TSF_CARD_MNT" '$2 == m {found=1} END {exit !found}' /proc/mounts && return 0
    tsf_dev=""
    if [ -b /dev/mmcblk1p1 ] && [ "$(blkid -o value -s UUID /dev/mmcblk1p1 2>/dev/null)" = "$TSF_CARD_UUID" ]; then
        tsf_dev=/dev/mmcblk1p1
    else
        tsf_dev=$(blkid -U "$TSF_CARD_UUID" 2>/dev/null)
    fi
    [ -n "$tsf_dev" ] && [ -b "$tsf_dev" ] || return 1
    [ "$(blkid -o value -s TYPE "$tsf_dev" 2>/dev/null)" = "ext4" ] || return 1
    mkdir -p "$TSF_CARD_MNT" 2>/dev/null || return 1
    if mount -t ext4 -o noatime "$tsf_dev" "$TSF_CARD_MNT" 2>/dev/null || mount -t ext4 "$tsf_dev" "$TSF_CARD_MNT" 2>/dev/null; then
        mkdir -p "$(dirname "$LOG")" 2>/dev/null || true
        echo "[$(date +%Y-%m-%d\ %H:%M:%S)] selfheal: remounted TF card $tsf_dev -> $TSF_CARD_MNT" >> "$LOG"
        if [ -x /etc/init.d/tesla-live ]; then
            /etc/init.d/tesla-live running >/dev/null 2>&1 || \
                setsid /etc/init.d/tesla-live start </dev/null >/dev/null 2>&1 8>&- 9>&- &
        fi
        return 0
    fi
    return 1
}

remount_card_if_needed >/dev/null 2>&1 || true

[ -f "$IMG" ] || exit 0
# 容量调整残留恢复文件期间不自动干预，避免覆盖恢复现场
for tsf_pending in "$IMG.resize-state" "$IMG.resize-new" "$IMG.resize-backup"; do
    [ ! -e "$tsf_pending" ] || exit 0
done
GADGET=$(find_gadget) || exit 0
CONF_NAME="${TSF_GADGET_CONFIG:-c.1}"
[ -d "$GADGET/configs/$CONF_NAME" ] || CONF_NAME=$(ls "$GADGET/configs" 2>/dev/null | head -1)
LINK="$GADGET/configs/$CONF_NAME/massstorage"
LUN="$GADGET/functions/mass_storage.0/lun.0/file"

# 网页正在管理(镜像已挂载) → 不干预
grep -q " $MNT " /proc/mounts && exit 0

# 同时校验配置软链接、LUN 绑定路径和 UDC 绑定状态（避免只剩 ncm/acm 时误判为正常）
LINK_OK=0
if [ -L "$LINK" ]; then
    LINK_OK=1
else
    for f in "$GADGET/configs/$CONF_NAME"/mass*; do
        [ -L "$f" ] && { LINK_OK=1; break; }
    done
fi
CUR_LUN=$(cat "$LUN" 2>/dev/null)
CUR_UDC=$(cat "$GADGET/UDC" 2>/dev/null)
if [ "$LINK_OK" = "1" ] && [ "$CUR_LUN" = "$IMG" ] && [ -n "$CUR_UDC" ]; then
    exit 0
fi

REASON=""
[ "$LINK_OK" != "1" ] && REASON="${REASON}massstorage link missing; "
[ "$CUR_LUN" != "$IMG" ] && REASON="${REASON}LUN='${CUR_LUN}'; "
[ -z "$CUR_UDC" ] && REASON="${REASON}UDC unbound; "
echo "[$(date +%Y-%m-%d\ %H:%M:%S)] selfheal: ${REASON}re-exporting" >> "$LOG"
# 后台任务必须关掉锁 fd (8/9), 否则会继承锁直到它退出
if [ -x "$TSF_DIR/tesla-usb-start.sh" ]; then
    setsid sh "$TSF_DIR/tesla-usb-start.sh" </dev/null >>"$LOG" 2>&1 8>&- 9>&- &
else
    setsid sh "$GADGET_SH" on </dev/null >>"$LOG" 2>&1 8>&- 9>&- &
fi
