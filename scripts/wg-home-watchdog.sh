#!/bin/sh
# WireGuard 动态 IP (DDNS) 看门狗模板（无硬编码密钥/域名）
# 配置文件：/etc/wg-home-watchdog.conf（由 scripts/setup-remote-access.sh 生成，权限 0600）
#
# 设计要点：
#  1) 权威 NS 优先（AUTH_SERVERS），其次公共 DNS（223.5.5.5 / 119.29.29.29），
#     最后运营商 DNS 兜底；强制 -type=A 并严格校验 IPv4，单次查询 3s 超时防卡锁。
#  2) 当某 DNS 返回的仍是当前已失联的旧 IP ($cur) 时不提前 break，继续查后续节点，
#     防止被运营商局部陈旧缓存锁死。
#  3) 开机 30s 后若 wan 已通但 wg0 缺失或无 peer（如 5G 拨号慢触发 proto_setup_failed），自动 ifup 拉起。
#  4) latest-handshake=0 使用 /proc/uptime 单调计龄，不受开机 NTP 跳时影响。
#
# Cron 示例：* * * * * flock -n /tmp/wg-watchdog.lock /usr/local/bin/wg-home-watchdog

CONF="${WG_WATCHDOG_CONF:-/etc/wg-home-watchdog.conf}"
[ -f "$CONF" ] || exit 0
# shellcheck disable=SC1090
. "$CONF"

IFACE="${IFACE:-wg0}"
PUB="${PUB:-}"
HOST="${HOST:-}"
PORT="${PORT:-51820}"
THRESHOLD="${THRESHOLD:-150}"
BOOT_GRACE="${BOOT_GRACE:-60}"
STAMP="${STAMP:-/tmp/wg-watchdog-hs0.stamp}"
AUTH_SERVERS="${AUTH_SERVERS:-223.5.5.5 119.29.29.29}"

[ -n "$PUB" ] && [ -n "$HOST" ] || exit 0

is_ipv4() {
    case "$1" in
        *[!0-9.]*|""|*..*|.*|*.) return 1 ;;
    esac
    awk -v ip="$1" 'BEGIN {
        n = split(ip, a, ".")
        if (n != 4) exit 1
        for (i = 1; i <= 4; i++) if (a[i] < 0 || a[i] > 255) exit 1
        exit 0
    }'
}

resolve_upstream() {
    local srv="$1" out ip
    if [ -x /opt/mu300/bin/busybox ]; then
        out=$(/opt/mu300/bin/busybox timeout 3 nslookup -type=A -timeout=2 "$HOST" "$srv" 2>/dev/null)
    elif command -v timeout >/dev/null 2>&1; then
        out=$(timeout 3 nslookup -type=A -timeout=2 "$HOST" "$srv" 2>/dev/null)
    else
        out=$(nslookup -type=A -timeout=2 "$HOST" "$srv" 2>/dev/null)
    fi
    ip=$(printf '%s\n' "$out" | awk '/^Name:/{f=1;next} f&&/^Address/{for(i=2;i<=NF;i++) if($i~/^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/){print $i; exit}}')
    is_ipv4 "$ip" && printf '%s\n' "$ip"
}

wan_up() {
    ubus call network.interface.wan status 2>/dev/null | grep -q '"up": true'
}

up_now=$(awk '{print int($1)}' /proc/uptime 2>/dev/null || echo 0)

hs=""
if [ -e "/sys/class/net/$IFACE" ]; then
    hs=$(wg show "$IFACE" latest-handshakes 2>/dev/null | awk -v k="$PUB" '$1==k{print $2}')
fi

if [ -z "$hs" ]; then
    if [ "$up_now" -ge 30 ] && wan_up; then
        logger -t wg-home-watchdog "$IFACE missing or peer absent while wan is up (uptime ${up_now}s), running ifup $IFACE"
        ifup "$IFACE" >/dev/null 2>&1
        rm -f "$STAMP"
    fi
    exit 0
fi

if [ "$hs" = "0" ]; then
    if [ ! -f "$STAMP" ]; then
        echo "$up_now" > "$STAMP"
        exit 0
    fi
    stamp_val=$(cat "$STAMP" 2>/dev/null)
    case "$stamp_val" in ''|*[!0-9]*) stamp_val="$up_now" ;; esac
    if [ "$up_now" -lt "$stamp_val" ]; then
        echo "$up_now" > "$STAMP"
        exit 0
    fi
    idle=$(( up_now - stamp_val ))
    [ "$idle" -lt "$BOOT_GRACE" ] && exit 0
else
    rm -f "$STAMP"
    now=$(date +%s)
    idle=$(( now - hs ))
    [ "$idle" -ge 0 ] && [ "$idle" -lt "$THRESHOLD" ] && exit 0
fi

cur=$(wg show "$IFACE" endpoints 2>/dev/null | awk -v k="$PUB" '$1==k{split($2,a,":"); print a[1]}')

SERVERS="$AUTH_SERVERS"
for fallback in 223.5.5.5 119.29.29.29; do
    case " $SERVERS " in *" $fallback "*) ;; *) SERVERS="$SERVERS $fallback" ;; esac
done
for isp in $(awk '/^nameserver/{print $2}' /tmp/resolv.conf.d/resolv.conf.auto 2>/dev/null); do
    case " $SERVERS " in *" $isp "*) ;; *) SERVERS="$SERVERS $isp" ;; esac
done

first_ip=""
first_srv=""
new=""
new_srv=""
for srv in $SERVERS; do
    cand=$(resolve_upstream "$srv")
    [ -n "$cand" ] || continue
    if [ -z "$first_ip" ]; then
        first_ip="$cand"
        first_srv="$srv"
    fi
    if [ "$cand" != "$cur" ]; then
        new="$cand"
        new_srv="$srv"
        break
    fi
done

if [ -z "$new" ]; then
    new="$first_ip"
    new_srv="$first_srv"
fi

if [ -z "$new" ]; then
    logger -t wg-home-watchdog "idle ${idle}s (hs=${hs}) but DNS resolve failed across all servers, will retry"
    exit 0
fi

if [ "$new" = "$cur" ]; then
    logger -t wg-home-watchdog "idle ${idle}s (hs=${hs}), ${HOST} still ${new} (checked via ${new_srv}; home unreachable?), will retry"
    exit 0
fi

logger -t wg-home-watchdog "idle ${idle}s (hs=${hs}), re-resolved ${HOST} via ${new_srv}: ${cur:-none} -> ${new}, reconnecting"
killall -HUP dnsmasq 2>/dev/null
wg set "$IFACE" peer "$PUB" endpoint "${new}:${PORT}"
rm -f "$STAMP"
