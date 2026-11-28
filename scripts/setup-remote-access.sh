#!/bin/sh
# 按外置 device.env（不入库）自动配置 F50 的 WireGuard、DDNS 抗脏缓存看门狗、
# dnsmasq 定向转发、可选 sing-box/autossh 备用救援通道、推送与存储策略。
#
# 用法：
#   sh scripts/setup-remote-access.sh --env /root/device.env --check
#   sh scripts/setup-remote-access.sh --env /root/device.env --apply [--force-config]
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ENV_FILE=""
MODE="check"
FORCE_CONFIG=0

usage() {
    cat <<'EOF'
用法：sh scripts/setup-remote-access.sh --env <device.env> [--check|--apply] [--force-config]
  --env <file>     必填，个人外置配置文件（参考 scripts/device.env.example）
  --check          仅校验配置，不写入设备（默认）
  --apply          写入 UCI/dnsmasq/cron/服务配置并生效
  --force-config   覆盖已存在的 notify.json / storage.json（默认保留已有文件）
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --env) shift; ENV_FILE="${1:-}" ;;
        --check) MODE="check" ;;
        --apply) MODE="apply" ;;
        --force-config) FORCE_CONFIG=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
    esac
    shift || true
done

[ -n "$ENV_FILE" ] && [ -f "$ENV_FILE" ] || { echo "缺少有效的 --env 配置文件：$ENV_FILE" >&2; exit 1; }
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

WG_ENABLED="${WG_ENABLED:-0}"
SINGBOX_ENABLED="${SINGBOX_ENABLED:-0}"
AUTOSSH_ENABLED="${AUTOSSH_ENABLED:-0}"
NOTIFY_ENABLED="${NOTIFY_ENABLED:-0}"
STORAGE_POLICY_ENABLED="${STORAGE_POLICY_ENABLED:-0}"

fail() { echo "配置校验失败：$*" >&2; exit 1; }
is_placeholder() {
    case "$1" in
        ""|YOUR_*|*.example.com) return 0 ;;
        *) return 1 ;;
    esac
}

validate_env() {
    if [ "$WG_ENABLED" = "1" ]; then
        is_placeholder "${WG_PRIVATE_KEY:-}" && fail "WG_PRIVATE_KEY 未填写"
        is_placeholder "${WG_PEER_PUBLIC_KEY:-}" && fail "WG_PEER_PUBLIC_KEY 未填写"
        is_placeholder "${WG_ENDPOINT_HOST:-}" && fail "WG_ENDPOINT_HOST 未填写"
        [ -n "${WG_ADDRESS:-}" ] || fail "WG_ADDRESS 不能为空"
        [ -n "${WG_ALLOWED_IPS:-}" ] || fail "WG_ALLOWED_IPS 不能为空"
    fi
    if [ "$SINGBOX_ENABLED" = "1" ]; then
        is_placeholder "${SS_SERVER_HOST:-}" && fail "SS_SERVER_HOST 未填写"
        is_placeholder "${SS_PASSWORD:-}" && fail "SS_PASSWORD 未填写"
        [ -n "${SS_PORT_PRIMARY:-}" ] || fail "SS_PORT_PRIMARY 不能为空"
        [ -n "${SINGBOX_TARGET_HOST:-}" ] || fail "SINGBOX_TARGET_HOST 不能为空"
    fi
    if [ "$AUTOSSH_ENABLED" = "1" ]; then
        [ -n "${AUTOSSH_REMOTE_PORT:-}" ] || fail "AUTOSSH_REMOTE_PORT 不能为空"
    fi
}

add_dnsmasq_domain() {
    local domain="$1" servers="$2" srv entry
    [ -n "$domain" ] || return 0
    for srv in $servers; do
        entry="/${domain}/${srv}"
        uci -q del_list "dhcp.@dnsmasq[0].server=${entry}" || true
        uci add_list "dhcp.@dnsmasq[0].server=${entry}"
    done
}

merge_cron_block() {
    local start_mark="$1" end_mark="$2" line="$3"
    local cron_file="/etc/crontabs/root"
    mkdir -p /etc/crontabs
    [ -f "$cron_file" ] || : > "$cron_file"
    local tmp="${cron_file}.tmp.$$"
    awk -v s="$start_mark" -v e="$end_mark" '
        $0 == s { skip = 1; next }
        $0 == e { skip = 0; next }
        !skip { print }
    ' "$cron_file" > "$tmp"
    printf '%s\n%s\n%s\n' "$start_mark" "$line" "$end_mark" >> "$tmp"
    chmod 600 "$tmp"
    mv -f "$tmp" "$cron_file"
}

validate_env

if [ "$MODE" = "check" ]; then
    echo "外置配置校验通过（只读检查，未改动设备）：WG=${WG_ENABLED} SINGBOX=${SINGBOX_ENABLED} AUTOSSH=${AUTOSSH_ENABLED} NOTIFY=${NOTIFY_ENABLED} STORAGE=${STORAGE_POLICY_ENABLED}"
    exit 0
fi

[ "$(id -u)" -eq 0 ] || fail "请用 root 执行 --apply"
command -v uci >/dev/null 2>&1 || fail "缺少 OpenWrt uci 工具"

dnsmasq_changed=0
network_changed=0
firewall_changed=0

if [ "$WG_ENABLED" = "1" ]; then
    WG_IFACE="${WG_IFACE:-wg0}"
    WG_LISTEN_PORT="${WG_LISTEN_PORT:-51820}"
    WG_MTU="${WG_MTU:-1420}"
    WG_PEER_DESC="${WG_PEER_DESC:-home-wg}"
    WG_ENDPOINT_PORT="${WG_ENDPOINT_PORT:-51820}"
    WG_KEEPALIVE="${WG_KEEPALIVE:-25}"
    WG_AUTH_DNS="${WG_AUTH_DNS:-223.5.5.5 119.29.29.29}"

    uci set "network.${WG_IFACE}=interface"
    uci set "network.${WG_IFACE}.proto=wireguard"
    uci set "network.${WG_IFACE}.private_key=${WG_PRIVATE_KEY}"
    uci set "network.${WG_IFACE}.listen_port=${WG_LISTEN_PORT}"
    uci set "network.${WG_IFACE}.mtu=${WG_MTU}"
    uci set "network.${WG_IFACE}.auto=1"
    uci -q delete "network.${WG_IFACE}.addresses" || true
    for addr in $WG_ADDRESS; do
        uci add_list "network.${WG_IFACE}.addresses=${addr}"
    done

    PEER_SEC="wireguard_${WG_IFACE}"
    uci set "network.${PEER_SEC}=${PEER_SEC}"
    uci set "network.${PEER_SEC}.description=${WG_PEER_DESC}"
    uci set "network.${PEER_SEC}.public_key=${WG_PEER_PUBLIC_KEY}"
    if [ -n "${WG_PEER_PRESHARED_KEY:-}" ]; then
        uci set "network.${PEER_SEC}.preshared_key=${WG_PEER_PRESHARED_KEY}"
    else
        uci -q delete "network.${PEER_SEC}.preshared_key" || true
    fi
    uci set "network.${PEER_SEC}.endpoint_host=${WG_ENDPOINT_HOST}"
    uci set "network.${PEER_SEC}.endpoint_port=${WG_ENDPOINT_PORT}"
    uci set "network.${PEER_SEC}.persistent_keepalive=${WG_KEEPALIVE}"
    uci set "network.${PEER_SEC}.route_allowed_ips=1"
    uci -q delete "network.${PEER_SEC}.allowed_ips" || true
    for cidr in $WG_ALLOWED_IPS; do
        uci add_list "network.${PEER_SEC}.allowed_ips=${cidr}"
    done
    network_changed=1

    # 把 wg0 加入 lan 防火墙区，确保 WG 内网可访问 SSH(22) 与查看器(8080)
    if uci -q get firewall.@zone[0].name | grep -qx 'lan'; then
        uci -q del_list "firewall.@zone[0].network=${WG_IFACE}" || true
        uci add_list "firewall.@zone[0].network=${WG_IFACE}"
        uci -q del_list "firewall.@zone[0].device=${WG_IFACE}" || true
        uci add_list "firewall.@zone[0].device=${WG_IFACE}"
        firewall_changed=1
    fi

    # 安装权威优先 DDNS 看门狗 + 独立配置文件
    mkdir -p /usr/local/bin
    cp -f "$SCRIPT_DIR/wg-home-watchdog.sh" /usr/local/bin/wg-home-watchdog
    chmod 755 /usr/local/bin/wg-home-watchdog
    cat > /etc/wg-home-watchdog.conf <<EOF
IFACE='${WG_IFACE}'
PUB='${WG_PEER_PUBLIC_KEY}'
HOST='${WG_ENDPOINT_HOST}'
PORT='${WG_ENDPOINT_PORT}'
THRESHOLD='${WG_WATCHDOG_THRESHOLD:-150}'
BOOT_GRACE='${WG_WATCHDOG_BOOT_GRACE:-60}'
AUTH_SERVERS='${WG_AUTH_DNS}'
EOF
    chmod 600 /etc/wg-home-watchdog.conf
    merge_cron_block "# BEGIN F50 WG WATCHDOG" "# END F50 WG WATCHDOG" \
        "* * * * * flock -n /tmp/wg-watchdog.lock /usr/local/bin/wg-home-watchdog"

    add_dnsmasq_domain "$WG_ENDPOINT_HOST" "$WG_AUTH_DNS 223.5.5.5 119.29.29.29"
    dnsmasq_changed=1
    echo "[OK] WireGuard (${WG_IFACE}) 与 DDNS 看门狗已写入"
fi

if [ "$SINGBOX_ENABLED" = "1" ]; then
    SINGBOX_LISTEN_PORT="${SINGBOX_LISTEN_PORT:-12022}"
    SINGBOX_TARGET_PORT="${SINGBOX_TARGET_PORT:-22}"
    SS_METHOD="${SS_METHOD:-aes-128-gcm}"
    SS_URLTEST_URL="${SS_URLTEST_URL:-http://127.0.0.1/}"
    SS_DNS_SERVERS="${SS_DNS_SERVERS:-223.5.5.5 119.29.29.29}"
    mkdir -p /etc/sing-box
    PYTHON_BIN="${TSF_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}"
    "$PYTHON_BIN" - <<'PY'
import json, os
host = os.environ['SS_SERVER_HOST']
method = os.environ.get('SS_METHOD', 'aes-128-gcm')
pwd = os.environ['SS_PASSWORD']
p1 = int(os.environ['SS_PORT_PRIMARY'])
p2 = os.environ.get('SS_PORT_SECONDARY', '').strip()
outbounds = []
tags = []
outbounds.append({'type': 'shadowsocks', 'tag': 'ss-home-1', 'server': host, 'server_port': p1, 'method': method, 'password': pwd})
tags.append('ss-home-1')
if p2:
    outbounds.append({'type': 'shadowsocks', 'tag': 'ss-home-2', 'server': host, 'server_port': int(p2), 'method': method, 'password': pwd})
    tags.append('ss-home-2')
if len(tags) > 1:
    outbounds.insert(0, {
        'type': 'urltest', 'tag': 'ss-home', 'outbounds': tags,
        'url': os.environ.get('SS_URLTEST_URL', 'http://127.0.0.1/'),
        'interval': '1m', 'tolerance': 100, 'idle_timeout': '30m', 'interrupt_exist_connections': False,
    })
    final_tag = 'ss-home'
else:
    final_tag = tags[0]
cfg = {
    'log': {'level': 'info', 'timestamp': True},
    'inbounds': [{
        'type': 'direct', 'tag': 'to-control', 'listen': '127.0.0.1',
        'listen_port': int(os.environ.get('SINGBOX_LISTEN_PORT', '12022')),
        'override_address': os.environ['SINGBOX_TARGET_HOST'],
        'override_port': int(os.environ.get('SINGBOX_TARGET_PORT', '22')),
    }],
    'outbounds': outbounds,
    'route': {'rules': [{'inbound': ['to-control'], 'outbound': final_tag}], 'final': final_tag},
}
with open('/etc/sing-box/config.json', 'w', encoding='utf-8') as f:
    json.dump(cfg, f, indent=2)
    f.write('\n')
os.chmod('/etc/sing-box/config.json', 0o600)
PY
    uci set sing-box.main=sing-box
    uci set sing-box.main.enabled=1
    uci set sing-box.main.conffile='/etc/sing-box/config.json'
    uci set sing-box.main.user=root
    uci commit sing-box
    add_dnsmasq_domain "$SS_SERVER_HOST" "$SS_DNS_SERVERS"
    dnsmasq_changed=1
    [ -x /etc/init.d/sing-box ] && { /etc/init.d/sing-box enable; /etc/init.d/sing-box restart; }
    echo "[OK] sing-box 备用通道已配置"
fi

if [ "$AUTOSSH_ENABLED" = "1" ]; then
    SINGBOX_LISTEN_PORT="${SINGBOX_LISTEN_PORT:-12022}"
    AUTOSSH_REMOTE_USER="${AUTOSSH_REMOTE_USER:-root}"
    AUTOSSH_IDENTITY_FILE="${AUTOSSH_IDENTITY_FILE:-/root/.ssh/id_ed25519}"
    AUTOSSH_POLL="${AUTOSSH_POLL:-30}"
    uci set autossh.mu300=autossh
    uci set autossh.mu300.enabled=1
    uci set autossh.mu300.ssh="-p ${SINGBOX_LISTEN_PORT} -N -T -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -i ${AUTOSSH_IDENTITY_FILE} -y 127.0.0.1 -l ${AUTOSSH_REMOTE_USER}"
    uci set autossh.mu300.localhost=127.0.0.1
    uci set autossh.mu300.localport=22
    uci set autossh.mu300.remoteport="${AUTOSSH_REMOTE_PORT}"
    uci set autossh.mu300.gatetime=0
    uci set autossh.mu300.poll="${AUTOSSH_POLL}"
    uci set autossh.mu300.monitorport=0
    uci set autossh.mu300.path=/usr/bin/dbclient
    uci commit autossh
    [ -x /etc/init.d/autossh ] && { /etc/init.d/autossh enable; /etc/init.d/autossh restart; }
    echo "[OK] autossh 反向 SSH 隧道已配置"
fi

if [ "$NOTIFY_ENABLED" = "1" ] && [ -d /opt/tesla-sentry ]; then
    if [ "$FORCE_CONFIG" = "1" ] || [ ! -f /opt/tesla-sentry/notify.json ]; then
        PYTHON_BIN="${TSF_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}"
        "$PYTHON_BIN" - <<'PY'
import json, os
cfg = {
    'enabled': True,
    'base_url': os.environ.get('NOTIFY_BASE_URL', ''),
    'pushplus_enabled': os.environ.get('NOTIFY_PUSHPLUS_ENABLED', '0') == '1',
    'pushplus_token': os.environ.get('NOTIFY_PUSHPLUS_TOKEN', ''),
    'pushplus_topic': os.environ.get('NOTIFY_PUSHPLUS_TOPIC', ''),
    'bark_enabled': os.environ.get('NOTIFY_BARK_ENABLED', '0') == '1',
    'bark_url': os.environ.get('NOTIFY_BARK_URL', ''),
    'bark_group': os.environ.get('NOTIFY_BARK_GROUP', '哨兵监控'),
    'bark_level': os.environ.get('NOTIFY_BARK_LEVEL', 'timeSensitive'),
    'feishu_enabled': os.environ.get('NOTIFY_FEISHU_ENABLED', '0') == '1',
    'webhook': os.environ.get('NOTIFY_FEISHU_WEBHOOK', ''),
    'app_id': os.environ.get('NOTIFY_FEISHU_APP_ID', ''),
    'app_secret': os.environ.get('NOTIFY_FEISHU_APP_SECRET', ''),
    'to': os.environ.get('NOTIFY_FEISHU_TO', ''),
}
with open('/opt/tesla-sentry/notify.json', 'w', encoding='utf-8') as f:
    json.dump(cfg, f, ensure_ascii=False, indent=2)
    f.write('\n')
os.chmod('/opt/tesla-sentry/notify.json', 0o600)
PY
        echo "[OK] /opt/tesla-sentry/notify.json 已写入 (0600)"
    else
        echo "[SKIP] /opt/tesla-sentry/notify.json 已存在（如需覆盖请加 --force-config）"
    fi
fi

if [ "$STORAGE_POLICY_ENABLED" = "1" ] && [ -d /opt/tesla-sentry ]; then
    if [ "$FORCE_CONFIG" = "1" ] || [ ! -f /opt/tesla-sentry/storage.json ]; then
        PYTHON_BIN="${TSF_PYTHON:-$(command -v python3 || echo /usr/bin/python3)}"
        "$PYTHON_BIN" - <<'PY'
import json, os
def b(name, default):
    return os.environ.get(name, default).strip().lower() in ('1', 'true', 'yes', 'on')
cfg = {
    'archive_gib': int(os.environ.get('STORAGE_ARCHIVE_GIB', '34')),
    'drive_gib': int(os.environ.get('STORAGE_DRIVE_GIB', '12')),
    'free_min_gib': int(os.environ.get('STORAGE_FREE_MIN_GIB', '4')),
    'free_target_gib': int(os.environ.get('STORAGE_FREE_TARGET_GIB', '10')),
    'archive_sentry': b('STORAGE_ARCHIVE_SENTRY', 'false'),
    'archive_saved': b('STORAGE_ARCHIVE_SAVED', 'true'),
    'archive_recent': b('STORAGE_ARCHIVE_RECENT', 'false'),
}
with open('/opt/tesla-sentry/storage.json', 'w', encoding='utf-8') as f:
    json.dump(cfg, f, indent=2)
    f.write('\n')
os.chmod('/opt/tesla-sentry/storage.json', 0o600)
PY
        echo "[OK] /opt/tesla-sentry/storage.json 已写入 (0600)"
    else
        echo "[SKIP] /opt/tesla-sentry/storage.json 已存在（如需覆盖请加 --force-config）"
    fi
fi

if [ "$dnsmasq_changed" = "1" ]; then
    uci commit dhcp
    /etc/init.d/dnsmasq restart
fi
if [ "$firewall_changed" = "1" ]; then
    uci commit firewall
    /etc/init.d/firewall reload >/dev/null 2>&1 || /etc/init.d/firewall restart
fi
if [ "$network_changed" = "1" ]; then
    uci commit network
    ifup "$WG_IFACE" >/dev/null 2>&1 || /etc/init.d/network reload
fi
echo "远程运维与个性化配置已完成。"
