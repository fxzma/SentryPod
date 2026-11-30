#!/bin/sh
# tesla-gadget.sh - 把镜像文件导出为 USB 虚拟U盘 (mass_storage)
# 用法: tesla-gadget.sh on|off|status|restore
#
# 设计要点:
#  - 只在现有 gadget 里"追加" mass_storage 功能, 不动 ncm/acm, 所以 USB 网卡和串口不中断
#  - 绑定失败自动回滚, 避免设备从 USB 上消失
#  - 所有设备路径自动探测, 不写死

[ -f /etc/tesla-sentry.conf ] && . /etc/tesla-sentry.conf

: "${TSF_DIR:=/opt/tesla-sentry}"
: "${TSF_IMG:=$TSF_DIR/teslacam.img}"
: "${TSF_LOG_DIR:=$TSF_DIR}"
IMG="$TSF_IMG"
LOG="$TSF_LOG_DIR/tesla-gadget.log"
CONF_NAME="${TSF_GADGET_CONFIG:-c.1}"

if [ "$1" != status ]; then
    for tsf_pending in "$IMG.resize-state" "$IMG.resize-new" "$IMG.resize-backup"; do
        [ ! -e "$tsf_pending" ] || { echo "ERROR: 容量调整未完成，请检查恢复文件"; exit 1; }
    done
fi

log() { echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" >> "$LOG"; }

# --- 自动探测 ---
ensure_configfs() {
    if [ ! -d /sys/kernel/config/usb_gadget ]; then
        mkdir -p /sys/kernel/config 2>/dev/null
        mount -t configfs configfs /sys/kernel/config 2>/dev/null || true
    fi
}

find_gadget() {
    ensure_configfs
    if [ -n "$TSF_GADGET" ] && [ -d "$TSF_GADGET" ]; then echo "$TSF_GADGET"; return 0; fi
    for d in /sys/kernel/config/usb_gadget/*/; do
        [ -d "$d/configs" ] && { echo "${d%/}"; return 0; }
    done
    return 1
}

GADGET=$(find_gadget) || { echo "ERROR: 找不到 USB gadget (configfs 未挂载?)"; exit 1; }
UDC=${TSF_UDC:-$(ls /sys/class/udc/ 2>/dev/null | head -1)}
[ -d "/sys/class/udc/$UDC" ] || { echo "ERROR: USB Device 控制器不可用"; exit 1; }
[ -z "$UDC" ] && { echo "ERROR: 没有 USB Device 控制器 (UDC)"; exit 1; }

# configfs 里的配置名可能不叫 c.1
[ -d "$GADGET/configs/$CONF_NAME" ] || CONF_NAME=$(ls "$GADGET/configs" 2>/dev/null | head -1)

FUNC_DIR="$GADGET/functions/mass_storage.0"
LINK="$GADGET/configs/$CONF_NAME/massstorage"

state() { cat "/sys/class/udc/$UDC/state" 2>/dev/null; }
bind()   { echo "$UDC" > "$GADGET/UDC"; }
unbind() { echo "" > "$GADGET/UDC"; }
_usleep() {
    /opt/mu300/bin/busybox usleep "$1" 2>/dev/null || usleep "$1" 2>/dev/null || sleep 1
}

BOOT_LOCK=${TSF_USB_BOOT_LOCK:-/run/tsf-usb-start.lock}
PLAT_LOCK=${MU300_USB_LOCK:-/run/mu300-usb-rebind.lock}
PLAT_LOCK_HELD=0

release_usb_locks() {
    if [ "$PLAT_LOCK_HELD" = "1" ]; then
        rm -f "$PLAT_LOCK/pid" 2>/dev/null
        rmdir "$PLAT_LOCK" 2>/dev/null || :
        PLAT_LOCK_HELD=0
    fi
}

acquire_usb_locks() {
    # Skip when already serialized by tesla-usb-start.sh to avoid self-deadlock.
    [ "${TSF_USB_START_COORDINATED:-0}" = "1" ] && return 0
    if command -v flock >/dev/null 2>&1; then
        mkdir -p "$(dirname "$BOOT_LOCK")" 2>/dev/null || :
        if exec 8>"$BOOT_LOCK" 2>/dev/null; then
            flock -x -w 30 8 || { echo "ERROR: 等待 USB 导出串行锁超时"; exit 1; }
        fi
    fi
    plat_parent=$(dirname "$PLAT_LOCK")
    if [ -d "$plat_parent" ] && [ -w "$plat_parent" ]; then
        trap release_usb_locks EXIT
        trap 'exit 1' HUP INT TERM
        lw=0
        while ! mkdir "$PLAT_LOCK" 2>/dev/null; do
            lpid=$(cat "$PLAT_LOCK/pid" 2>/dev/null || true)
            if [ -n "$lpid" ] && ! kill -0 "$lpid" 2>/dev/null; then
                rm -f "$PLAT_LOCK/pid" 2>/dev/null
                rmdir "$PLAT_LOCK" 2>/dev/null && continue
            fi
            [ "$lw" -lt 30 ] || { echo "ERROR: 等待平台 USB 重绑锁超时"; exit 1; }
            sleep 1
            lw=$((lw + 1))
        done
        PLAT_LOCK_HELD=1
        echo $$ > "$PLAT_LOCK/pid" 2>/dev/null || :
    fi
}

status() {
    echo "gadget : $GADGET (config=$CONF_NAME)"
    echo "udc    : $UDC  state=$(state)"
    echo "lun    : $(cat "$FUNC_DIR/lun.0/file" 2>/dev/null || echo '未挂载')"
    echo "image  : $IMG ($(du -sh "$IMG" 2>/dev/null | cut -f1) 实际占用)"
    echo "--- gadget 功能 ---"
    ls "$GADGET/configs/$CONF_NAME/" 2>/dev/null | grep -v '^max_speed$'
}

do_on() {
    [ -f "$IMG" ] || { echo "ERROR: 镜像不存在: $IMG"; exit 1; }
    acquire_usb_locks
    if [ -e "$FUNC_DIR" ] && [ -L "$LINK" ] &&
        [ "$(cat "$GADGET/UDC" 2>/dev/null)" = "$UDC" ] &&
        [ "$(cat "$FUNC_DIR/lun.0/file" 2>/dev/null)" = "$IMG" ]; then
        echo "ALREADY-ON"; exit 0
    fi
    log "=== ON: exporting $IMG ==="
    unbind; _usleep 300000

    mkdir -p "$FUNC_DIR"
    echo 1 > "$FUNC_DIR/lun.0/removable"
    echo "$IMG" > "$FUNC_DIR/lun.0/file"
    # 链接已存在(含悬空链接)时不要再 ln, configfs 下会报 Operation not permitted
    if [ ! -L "$LINK" ] && [ ! -e "$LINK" ]; then ln -sf "$FUNC_DIR" "$LINK"; fi

    bind
    st=""
    bound=""
    na_cnt=0
    i=0
    while [ "$i" -lt 15 ]; do
        _usleep 200000
        i=$((i + 1))
        bound=$(cat "$GADGET/UDC" 2>/dev/null)
        st=$(state)
        if [ "$bound" = "$UDC" ]; then
            if [ "$st" = "configured" ]; then
                break
            elif [ "$st" = "not attached" ] || [ "$st" = "suspended" ] || [ "$st" = "powered" ] || [ "$st" = "default" ]; then
                na_cnt=$((na_cnt + 1))
                [ "$na_cnt" -ge 5 ] && break
            else
                na_cnt=0
            fi
        fi
    done
    log "state after bind: $st"
    bad=0
    [ "$bound" = "$UDC" ] || bad=1
    case "$st" in
        configured|addressed|suspended|powered|default|"not attached") ;;
        *) bad=1 ;;
    esac
    if [ "$bad" = "1" ]; then
        log "BIND FAILED, rolling back"
        unbind 2>/dev/null
        rm -f "$LINK" 2>/dev/null
        rmdir "$FUNC_DIR" 2>/dev/null
        sleep 1
        bind; sleep 2
        echo "ERROR: 绑定失败已回滚, state=$(state)"; exit 1
    fi
    waiting="no"
    [ "$st" = "configured" ] || [ "$st" = "addressed" ] || waiting="yes"
    echo "TESLA-GADGET-ON (state=$st, bound=$bound, waiting-for-host=$waiting)"
}

do_off() {
    acquire_usb_locks
    log "=== OFF: removing mass_storage ==="
    unbind; sleep 1
    rm -f "$LINK" 2>/dev/null
    rmdir "$FUNC_DIR" 2>/dev/null
    bind; sleep 2
    log "state: $(state)"
    echo "TESLA-GADGET-OFF (state=$(state))"
}

# 只重新绑定 UDC (镜像管理模式结束后用)
do_restore() {
    acquire_usb_locks
    bind; sleep 2
    log "restore bind, state=$(state)"
    echo "RESTORED (state=$(state))"
}

case "$1" in
    on)      do_on ;;
    off)     do_off ;;
    restore) do_restore ;;
    status)  status ;;
    *) echo "用法: $0 on|off|restore|status"; exit 2 ;;
esac
