#!/bin/sh
# F50 一键环境引导与部署入口（面向已刷 MU300-Linux / OpenWrt 的 ARM64 F50）
#
# 功能：
#   1. 自动检测并安装缺失系统依赖包（支持 OpenWrt 25.12 apk 与旧版 opkg）
#   2. 自动确保 /usr/bin/ffmpeg 与 /usr/bin/ffprobe 达标（随包 media/ -> 复用系统版 -> 下载静态包）
#   3. 检查或按 --card-dev / --card-uuid 挂载 ext4 数据盘到 /mnt/mmc（绝不自动格式化）
#   4. 调用 install.sh 完成全新安装（--apply）或安全原地升级（--upgrade）
#   5. 可选下载/同步水印中文字体 NotoSansSC.ttf
#   6. 可选读取外置 device.env 自动配置 WireGuard、DDNS 看门狗、SSH 反代、推送与存储策略
set -eu

TSF_SOURCE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
MODE="check"
DO_START=0
UPDATE_INIT=0
SKIP_PKGS=0
SKIP_FONT=0
NO_DOWNLOAD=0
FORCE_CONFIG=0
ENV_FILE=""
CARD_DEV=""
CARD_UUID=""
FORMAT_CARD=""
CONFIRM_WIPE=""
EXISTING_POLICY=""
CONFIRM_CLEAN=0
WIZARD_PORT="8088"
DATA_MOUNT="/mnt/mmc"
SIZE_GB="64"
ARCHIVE_GB="34"
DRIVE_GB="12"
PORT="8080"
FFMPEG_URL="${TSF_FFMPEG_URL:-}"
FFMPEG_SHA256="${TSF_FFMPEG_SHA256:-}"
FONT_URL="${TSF_FONT_URL:-}"

usage() {
    cat <<'EOF'
用法：sh bootstrap-f50.sh [模式] [选项]

模式（默认 --check）：
  --wizard             启动 Web 图形首次安装向导（浏览器一步步完成 TF 卡初始化、容量分配、设密码与安装）
  --wizard-daemon      装齐依赖并在后台常驻启动 Web 安装向导（自检就绪后立即返回，适合一键脚本/批处理调用）
  --cli                启动 SSH 终端交互向导（无浏览器环境下逐步引导安装）
  --check              只检查本机条件与依赖，不写入任何文件
  --apply              在全新 F50 上自动补齐依赖并完整安装
  --upgrade            在已有 F50 上安全原地升级程序与脚本（不碰录像、凭据与用户配置）

常用选项：
  --start              安装或升级后立即启动/重启服务并校验健康接口
  --wizard-port <N>    Web 安装向导监听端口（默认 8088）
  --env <device.env>   可选，附加外置设备配置（WG/DDNS/SSH反代/推送/存储，切勿提交到仓库）
  --force-config       与 --env 一起使用，覆盖已有 notify.json / storage.json
  --update-init        与 --upgrade 一起使用，同步更新 /etc/init.d 服务脚本
  --data-mount <path>  数据盘挂载点（默认 /mnt/mmc）
  --card-dev <dev>     数据盘未挂载时自动挂载指定已有 ext4 分区（如 /dev/mmcblk1p1）
  --card-uuid <uuid>   数据盘未挂载时按 UUID 自动挂载已有 ext4 分区
  --format-card <disk> 非交互格式化指定外置 TF 卡（如 mmcblk1，须配合 --confirm-wipe）
  --confirm-wipe <d>   与 --format-card 配合，须精确等于磁盘名以确认清空数据
  --existing <策略>    检测到不兼容旧安装时：overwrite（覆盖程序并迁移旧配置，保留录像）或 clean（清除重装）
  --confirm-clean      与 --existing clean 配合，显式确认清除旧程序、旧配置及数据盘 tesla-sentry 目录
  --size-gb <N>        车机虚拟 U 盘镜像容量 GiB（默认 64）
  --archive-gb <N>     归档总额度 GiB（默认 34）
  --drive-gb <N>       行车记录配额 GiB（默认 12）
  --port <N>           Web 端口（默认 8080）
  --ffmpeg-url <url>   自定义 ARM64 静态 FFmpeg tar.xz/tar.gz 下载地址
  --ffmpeg-sha256 <h>  校验 FFmpeg 下载包的 SHA-256
  --no-download        禁止联网下载 FFmpeg 或字体（仅使用随包或系统已有工具）
  --skip-pkgs          跳过 apk/opkg 系统包安装步骤
  --skip-font          跳过中文字体检查/安装步骤
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --wizard|--web) MODE="wizard" ;;
        --wizard-daemon|--daemon) MODE="wizard_daemon" ;;
        --cli) MODE="cli" ;;
        --check) MODE="check" ;;
        --apply) MODE="apply" ;;
        --upgrade) MODE="upgrade" ;;
        --start) DO_START=1 ;;
        --update-init) UPDATE_INIT=1 ;;
        --skip-pkgs) SKIP_PKGS=1 ;;
        --skip-font) SKIP_FONT=1 ;;
        --no-download) NO_DOWNLOAD=1 ;;
        --force-config) FORCE_CONFIG=1 ;;
        --wizard-port) shift; WIZARD_PORT="${1:-8088}" ;;
        --env) shift; ENV_FILE="${1:-}" ;;
        --card-dev) shift; CARD_DEV="${1:-}" ;;
        --card-uuid) shift; CARD_UUID="${1:-}" ;;
        --format-card) shift; FORMAT_CARD="${1:-}" ;;
        --confirm-wipe) shift; CONFIRM_WIPE="${1:-}" ;;
        --existing) shift; EXISTING_POLICY="${1:-}" ;;
        --confirm-clean) CONFIRM_CLEAN=1 ;;
        --data-mount) shift; DATA_MOUNT="${1:-}" ;;
        --size-gb) shift; SIZE_GB="${1:-}" ;;
        --archive-gb) shift; ARCHIVE_GB="${1:-}" ;;
        --drive-gb) shift; DRIVE_GB="${1:-}" ;;
        --port) shift; PORT="${1:-}" ;;
        --ffmpeg-url) shift; FFMPEG_URL="${1:-}" ;;
        --ffmpeg-sha256) shift; FFMPEG_SHA256="${1:-}" ;;
        -h|--help) usage; exit 0 ;;
        *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
    esac
    shift || true
done

say() { printf '[bootstrap-f50] %s\n' "$*"; }
die() { printf '[bootstrap-f50] 错误：%s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Linux" ] || die "请在 ARM64 Linux F50 设备上执行"
case "$(uname -m)" in
    aarch64|arm64) ;;
    *) die "仅支持 ARM64/AArch64 架构，当前为 $(uname -m)" ;;
esac
[ "$(id -u)" -eq 0 ] || die "请用 root 执行"
[ -f /etc/rc.common ] || die "需要 OpenWrt/MU300-Linux (procd) 基础固件，请先完成系统刷机"

if [ -n "$ENV_FILE" ]; then
    [ -f "$ENV_FILE" ] || die "指定的 --env 文件不存在：$ENV_FILE"
    sh "$TSF_SOURCE/scripts/setup-remote-access.sh" --env "$ENV_FILE" --check
fi

# 1. 系统依赖包（apk / opkg，支持弱网自动重试与 apk fix 自愈）
python_runtime_ok() {
    command -v python3 >/dev/null 2>&1 || return 1
    python3 -B -c "import lzma, ssl, urllib.request" >/dev/null 2>&1
}

ensure_packages() {
    [ "$SKIP_PKGS" = "1" ] && { say "跳过系统软件包安装（--skip-pkgs）"; return 0; }

    local pkgs="python3 python3-lzma python3-openssl python3-urllib blkid flock ca-bundle"
    if [ -n "$FORMAT_CARD" ] || [ "$MODE" = "wizard" ] || [ "$MODE" = "wizard_daemon" ] || [ "$MODE" = "cli" ]; then
        pkgs="$pkgs e2fsprogs"
    fi
    if [ -n "$ENV_FILE" ]; then
        # 读取是否启用了 WG / sing-box / autossh（只读判断）
        local want_wg want_sb want_as
        want_wg=$(sh -c ". \"\$1\"; echo \"\${WG_ENABLED:-0}\"" _ "$ENV_FILE")
        want_sb=$(sh -c ". \"\$1\"; echo \"\${SINGBOX_ENABLED:-0}\"" _ "$ENV_FILE")
        want_as=$(sh -c ". \"\$1\"; echo \"\${AUTOSSH_ENABLED:-0}\"" _ "$ENV_FILE")
        [ "$want_wg" = "1" ] && pkgs="$pkgs kmod-wireguard wireguard-tools luci-proto-wireguard"
        [ "$want_sb" = "1" ] && pkgs="$pkgs sing-box"
        [ "$want_as" = "1" ] && pkgs="$pkgs autossh"
    fi

    if command -v apk >/dev/null 2>&1; then
        local missing="" p attempt
        for p in $pkgs; do
            apk info -e "$p" >/dev/null 2>&1 || missing="$missing $p"
        done
        if [ -z "$missing" ] && python_runtime_ok; then
            say "apk 系统依赖已齐全"
            return 0
        fi
        if [ "$MODE" = "check" ]; then
            [ -n "$missing" ] && say "待安装 apk 软件包：$missing"
            if [ -z "$missing" ] && ! python_runtime_ok; then
                say "警告：Python 运行依赖存在残缺（如 liblzma/ssl），安装时将自动通过 apk fix 修复"
            fi
            return 0
        fi
        attempt=1
        while [ "$attempt" -le 3 ]; do
            missing=""
            for p in $pkgs; do
                apk info -e "$p" >/dev/null 2>&1 || missing="$missing $p"
            done
            if [ -z "$missing" ] && python_runtime_ok; then
                say "apk 系统依赖已齐全"
                return 0
            fi
            if [ "$attempt" -eq 1 ]; then
                if [ -n "$missing" ]; then
                    say "安装缺失 apk 软件包：$missing"
                else
                    say "检测到 Python 运行依赖残缺（如上次弱网中断导致），正在执行 apk fix 自动修复..."
                fi
                apk update || true
            else
                say "apk 安装遭遇网络抖动，正在自动重试（第 ${attempt}/3 次）..."
                apk update || true
            fi
            if [ -n "$missing" ]; then
                # shellcheck disable=SC2086
                apk add $missing || true
            fi
            if ! python_runtime_ok; then
                say "执行 apk fix 修复缺失的底层动态库..."
                apk fix || true
            fi
            missing=""
            for p in $pkgs; do
                apk info -e "$p" >/dev/null 2>&1 || missing="$missing $p"
            done
            if [ -z "$missing" ] && python_runtime_ok; then
                say "apk 系统依赖已就绪"
                return 0
            fi
            attempt=$((attempt + 1))
            [ "$attempt" -le 3 ] && sleep 2
        done
        die "apk 系统依赖安装未完成（请检查设备外网连接后重试）"
    elif command -v opkg >/dev/null 2>&1; then
        local missing="" p attempt
        for p in $pkgs; do
            opkg status "$p" 2>/dev/null | grep -q "Status:.*installed" || missing="$missing $p"
        done
        if [ -z "$missing" ] && python_runtime_ok; then
            say "opkg 系统依赖已齐全"
            return 0
        fi
        if [ "$MODE" = "check" ]; then
            [ -n "$missing" ] && say "待安装 opkg 软件包：$missing"
            return 0
        fi
        attempt=1
        while [ "$attempt" -le 3 ]; do
            missing=""
            for p in $pkgs; do
                opkg status "$p" 2>/dev/null | grep -q "Status:.*installed" || missing="$missing $p"
            done
            if [ -z "$missing" ] && python_runtime_ok; then
                say "opkg 系统依赖已就绪"
                return 0
            fi
            if [ "$attempt" -eq 1 ]; then
                say "安装缺失 opkg 软件包：$missing"
            else
                say "opkg 安装遭遇网络抖动，正在自动重试（第 ${attempt}/3 次）..."
            fi
            opkg update || true
            if [ -n "$missing" ]; then
                # shellcheck disable=SC2086
                opkg install $missing || true
            fi
            attempt=$((attempt + 1))
            [ "$attempt" -le 3 ] && sleep 2
        done
        python_runtime_ok || die "opkg 系统依赖安装未完成（请检查设备外网连接后重试）"
    else
        say "未检测到 apk/opkg，跳过系统包安装"
    fi
}

# 2. 数据盘挂载检查（统一挂载至标准路径 /mnt/mmc；拒绝循环镜像；绝不自动格式化）
is_virtual_block() {
    case "$1" in
        /dev/loop*|/dev/ram*|/dev/zram*|/dev/mtd*|/dev/nbd*) return 0 ;;
        /dev/*) return 1 ;;
        *) return 0 ;;
    esac
}

find_legacy_ext4_mount() {
    local cand_mnts="" mp dev root_dev
    root_dev=$(awk '$2 == "/" {print $1; exit}' /proc/mounts)
    if [ -f /etc/tesla-sentry.conf ]; then
        mp=$(awk -F= '/^TSF_CARD_MNT=/{print $2; exit}' /etc/tesla-sentry.conf | tr -d "\"'\r ")
        [ -n "$mp" ] && [ "$mp" != "$DATA_MOUNT" ] && cand_mnts="$cand_mnts $mp"
    fi
    [ "$DATA_MOUNT" != "/mnt/mu300-disk" ] && cand_mnts="$cand_mnts /mnt/mu300-disk"
    for mp in $cand_mnts; do
        dev=$(awk -v m="$mp" '$2 == m && $3 == "ext4" && $4 ~ /(^|,)rw(,|$)/ {print $1; exit}' /proc/mounts)
        if [ -n "$dev" ] && [ "$dev" != "$root_dev" ]; then
            printf '%s %s\n' "$dev" "$mp"
            return 0
        fi
    done
    return 1
}

ensure_data_mount() {
    [ "$MODE" = "upgrade" ] && return 0
    local mnt_src
    mnt_src=$(awk -v m="$DATA_MOUNT" '$2 == m && $3 == "ext4" { print $1; exit }' /proc/mounts)
    if [ -n "$mnt_src" ]; then
        if is_virtual_block "$mnt_src"; then
            die "数据盘挂载点 $DATA_MOUNT 当前挂载的是循环镜像/虚拟设备（$mnt_src），不符合 SentryPod 标准；请卸载并挂载真实外置 ext4 TF 卡分区"
        fi
        say "数据盘已以 ext4 挂载在 $DATA_MOUNT（$mnt_src）"
        return 0
    fi
    local legacy_pair legacy_dev legacy_mp
    legacy_pair=$(find_legacy_ext4_mount || true)
    if [ "$MODE" = "check" ]; then
        if [ -n "$legacy_pair" ]; then
            legacy_dev=$(printf '%s' "$legacy_pair" | awk '{print $1}')
            legacy_mp=$(printf '%s' "$legacy_pair" | awk '{print $2}')
            if is_virtual_block "$legacy_dev"; then
                say "警告：检测到旧挂载点 $legacy_mp 使用循环镜像/虚拟设备（$legacy_dev），需改用真实外置 ext4 TF 卡并挂载到 $DATA_MOUNT"
            else
                say "提示：检测到外置 ext4 分区 $legacy_dev 当前挂载于非标准路径 $legacy_mp；执行 --apply 时将自动统一挂载至标准路径 $DATA_MOUNT"
            fi
        else
            say "注意：$DATA_MOUNT 尚未以 ext4 挂载；执行 --apply 前请先挂载，或传入 --card-dev /dev/mmcblk1p1 / --card-uuid <UUID>"
        fi
        return 0
    fi
    if [ -n "$FORMAT_CARD" ]; then
        local py
        py=$(command -v python3 || die "缺少 python3，无法执行 TF 卡初始化")
        say "按显式确认参数初始化外置 TF 卡：$FORMAT_CARD"
        "$py" -B "$TSF_SOURCE/scripts/prepare-card.py" \
            --format "$FORMAT_CARD" --confirm "$CONFIRM_WIPE" \
            --data-mount "$DATA_MOUNT" --source-path "$TSF_SOURCE"
        return 0
    fi
    local dev=""
    if [ -n "$CARD_UUID" ]; then
        dev=$(blkid -U "$CARD_UUID" 2>/dev/null || true)
        [ -n "$dev" ] || die "找不到 UUID 为 $CARD_UUID 的分区"
    elif [ -n "$CARD_DEV" ]; then
        dev="$CARD_DEV"
        [ -b "$dev" ] || die "指定的数据盘设备不存在：$dev"
    elif [ -n "$legacy_pair" ]; then
        legacy_dev=$(printf '%s' "$legacy_pair" | awk '{print $1}')
        legacy_mp=$(printf '%s' "$legacy_pair" | awk '{print $2}')
        if is_virtual_block "$legacy_dev"; then
            die "检测到旧挂载点 $legacy_mp 使用循环镜像/虚拟设备（$legacy_dev），不符合 SentryPod 标准；请改用真实外置 ext4 TF 卡并挂载到 $DATA_MOUNT"
        fi
        dev="$legacy_dev"
        say "检测到外置 ext4 分区 $dev 当前挂载于非标准路径 $legacy_mp，正在统一挂载至标准路径 $DATA_MOUNT..."
    else
        die "$DATA_MOUNT 尚未以 ext4 挂载。请先确认 TF 卡已格式化为 ext4，再传入 --card-dev /dev/mmcblk1p1（或使用 --wizard 图形向导初始化）。"
    fi
    if is_virtual_block "$dev"; then
        die "不支持将循环镜像或虚拟设备（$dev）作为数据盘，请选择外置物理 ext4 TF 卡分区"
    fi
    local fstype
    fstype=$(blkid -o value -s TYPE "$dev" 2>/dev/null || true)
    [ "$fstype" = "ext4" ] || die "分区 $dev 文件系统为 '${fstype:-未知}'，不是 ext4；本脚本不会自动格式化物理存储卡"
    mkdir -p "$DATA_MOUNT"
    mount -t ext4 -o noatime "$dev" "$DATA_MOUNT" || mount -t ext4 "$dev" "$DATA_MOUNT"
    say "已挂载 $dev -> $DATA_MOUNT (ext4)"
}

# 3. 确保 FFmpeg / FFprobe 达标
ensure_ffmpeg() {
    local py
    py=$(command -v python3 || true)
    [ -n "$py" ] || {
        [ "$MODE" = "check" ] && { say "待安装 python3 后检查 FFmpeg"; return 0; }
        die "缺少 python3，无法校验/安装 FFmpeg"
    }
    if [ "$MODE" = "check" ]; then
        if "$py" -B "$TSF_SOURCE/scripts/ffmpeg-system.py" >/dev/null 2>&1; then
            say "系统 /usr/bin/ffmpeg 与 /usr/bin/ffprobe 已达标"
        else
            say "系统尚未安装达标 FFmpeg；执行 --apply 时将自动下载并校验 ARM64 静态构建"
        fi
        return 0
    fi
    set -- "$py" -B "$TSF_SOURCE/scripts/ffmpeg-system.py" --ensure
    [ -n "$FFMPEG_URL" ] && set -- "$@" --url "$FFMPEG_URL"
    [ -n "$FFMPEG_SHA256" ] && set -- "$@" --sha256 "$FFMPEG_SHA256"
    [ "$NO_DOWNLOAD" = "1" ] && set -- "$@" --no-download
    "$@"
}

# 4. 水印中文字体（可选非致命）
ensure_font() {
    [ "$SKIP_FONT" = "1" ] && return 0
    [ "$MODE" = "check" ] && return 0
    local font_dir="/opt/tesla-sentry/fonts"
    local target="$font_dir/NotoSansSC.ttf"
    [ -s "$target" ] && { say "中文字体已就绪：$target"; return 0; }
    mkdir -p "$font_dir"
    if [ "$NO_DOWNLOAD" = "1" ]; then
        say "未启用联网下载，跳过中文字体安装（可在网页导出面板中按需下载）"
        return 0
    fi
    local py
    py=$(command -v python3 || echo /usr/bin/python3)
    say "下载导出水印中文字体（多镜像自动回退，如网络慢失败不影响主程序运行）..."
    if "$py" - "$FONT_URL" "$target" <<'PY'
import os, sys, urllib.parse, urllib.request
custom_url, dst = sys.argv[1].strip(), sys.argv[2]
urls = [
    'https://ghfast.top/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://gcore.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://gh-proxy.org/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://gh-proxy.com/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://fastly.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
]
if custom_url:
    urls = [custom_url] + [u for u in urls if u != custom_url]
tmp = dst + '.part'
magic = (b'\x00\x01\x00\x00', b'OTTO', b'ttcf', b'true')
last_err = ''
for url in urls:
    host = urllib.parse.urlsplit(url).netloc or url
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'f50-bootstrap/1.0'})
        with urllib.request.urlopen(req, timeout=45) as r, open(tmp, 'wb') as out:
            while True:
                chunk = r.read(262144)
                if not chunk:
                    break
                out.write(chunk)
        size = os.path.getsize(tmp)
        with open(tmp, 'rb') as chk:
            head = chk.read(4)
        if size < 2 * 1024 * 1024 or head not in magic:
            raise RuntimeError('invalid font file (%d B)' % size)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dst)
        sys.exit(0)
    except Exception as exc:
        last_err = '%s: %s' % (host, exc)
        try:
            os.unlink(tmp)
        except OSError:
            pass
print('字体下载跳过：', last_err, file=sys.stderr)
sys.exit(1)
PY
    then
        say "中文字体已安装：$target"
    else
        say "中文字体下载未完成（非致命，后续可在网页导出页一键下载）"
    fi
}

if [ "$MODE" = "wizard" ] || [ "$MODE" = "wizard_daemon" ] || [ "$MODE" = "cli" ]; then
    ensure_packages
    py=$(command -v python3 || die "缺少 python3，无法启动安装向导")
    if [ "$MODE" = "wizard_daemon" ]; then
        STAGE_DIR="/tmp/tsf-wizard-runtime"
        WIZ_LOG="/tmp/tsf-wizard.log"
        stale_pids=$(ps w | awk '/setup-wizard\.py/ && !/awk/ {print $1}')
        if [ -n "$stale_pids" ]; then
            # shellcheck disable=SC2086
            kill $stale_pids 2>/dev/null || true
            sleep 1
        fi
        rm -rf "$STAGE_DIR"
        mkdir -p "$STAGE_DIR"
        (cd "$TSF_SOURCE" && tar -cf - .) | tar -xf - -C "$STAGE_DIR"
        set -- "$py" -B "$STAGE_DIR/scripts/setup-wizard.py" --source "$STAGE_DIR" --data-mount "$DATA_MOUNT" --target-port "$PORT" --port "$WIZARD_PORT"
        [ -n "$ENV_FILE" ] && set -- "$@" --env "$ENV_FILE"
        [ -n "$FFMPEG_URL" ] && set -- "$@" --ffmpeg-url "$FFMPEG_URL"
        [ -n "$FFMPEG_SHA256" ] && set -- "$@" --ffmpeg-sha256 "$FFMPEG_SHA256"
        [ "$NO_DOWNLOAD" = "1" ] && set -- "$@" --no-download
        [ "$SKIP_PKGS" = "1" ] && set -- "$@" --skip-pkgs
        [ "$SKIP_FONT" = "1" ] && set -- "$@" --skip-font
        : > "$WIZ_LOG"
        if command -v setsid >/dev/null 2>&1; then
            setsid "$@" >>"$WIZ_LOG" 2>&1 </dev/null &
        else
            "$@" >>"$WIZ_LOG" 2>&1 </dev/null &
        fi
        if "$py" - "$WIZARD_PORT" <<'PY'
import sys, time, urllib.request
port = sys.argv[1]
url = f'http://127.0.0.1:{port}/api/setup/ping'
deadline = time.monotonic() + 15.0
while time.monotonic() < deadline:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            if r.status == 200:
                sys.exit(0)
    except Exception:
        time.sleep(0.3)
sys.exit(1)
PY
        then
            cat "$WIZ_LOG"
            say "Web 安装向导已在后台常驻运行（关闭此终端窗口不影响安装）。"
            exit 0
        else
            cat "$WIZ_LOG" >&2
            die "Web 安装向导启动失败（端口 $WIZARD_PORT 未就绪）"
        fi
    fi
    set -- "$py" -B "$TSF_SOURCE/scripts/setup-wizard.py" --source "$TSF_SOURCE" --data-mount "$DATA_MOUNT" --target-port "$PORT"
    if [ "$MODE" = "cli" ]; then
        set -- "$@" --cli
    else
        set -- "$@" --port "$WIZARD_PORT"
    fi
    [ -n "$ENV_FILE" ] && set -- "$@" --env "$ENV_FILE"
    [ -n "$FFMPEG_URL" ] && set -- "$@" --ffmpeg-url "$FFMPEG_URL"
    [ -n "$FFMPEG_SHA256" ] && set -- "$@" --ffmpeg-sha256 "$FFMPEG_SHA256"
    [ "$NO_DOWNLOAD" = "1" ] && set -- "$@" --no-download
    [ "$SKIP_PKGS" = "1" ] && set -- "$@" --skip-pkgs
    [ "$SKIP_FONT" = "1" ] && set -- "$@" --skip-font
    exec "$@"
fi

ensure_packages
ensure_data_mount
ensure_ffmpeg

# 4.5 交互终端下检测已有/不兼容旧安装，提示用户选择「覆盖」或「清除」
prompt_existing_if_needed() {
    [ "$MODE" = "apply" ] || return 0
    [ -z "$EXISTING_POLICY" ] || return 0
    [ -t 0 ] || return 0
    local py
    py=$(command -v python3 || true)
    [ -n "$py" ] || return 0
    local info status
    info=$("$py" -B "$TSF_SOURCE/scripts/install-f50.py" --inspect-existing --data-mount "$DATA_MOUNT" 2>/dev/null || true)
    [ -n "$info" ] || return 0
    status=$("$py" -c 'import json,sys; d=json.loads(sys.argv[1]); print(d.get("status","none"))' "$info" 2>/dev/null || echo "none")
    [ "$status" != "none" ] || return 0
    echo ""
    if [ "$status" = "incompatible" ]; then
        echo "[bootstrap-f50] 检测到本机存在不兼容的旧版本安装："
    else
        echo "[bootstrap-f50] 检测到本机已安装 SentryPod："
    fi
    "$py" -c 'import json,sys; d=json.loads(sys.argv[1]); [print("  - " + x) for x in d.get("issues",[])]; print("  已有路径：" + "、".join(d.get("paths",[])))' "$info"
    echo "请选择处理方式："
    echo "  1) 覆盖安装（更新程序与服务脚本，自动将旧路径归位至 $DATA_MOUNT/tesla-sentry/ 并迁移配置，保留历史录像与 U 盘）"
    echo "  2) 清除旧安装并全新重装（删除 /opt/tesla-sentry、/etc/tesla-sentry.conf 及 $DATA_MOUNT/tesla-sentry 录像）"
    echo "  3) 取消退出"
    printf '请输入选项 [1/2/3]: '
    read -r ans || ans="3"
    case "$ans" in
        1)
            EXISTING_POLICY="overwrite"
            ;;
        2)
            printf '确认清除旧安装及 %s/tesla-sentry 下的历史录像？请输入 CLEAR 确认: ' "$DATA_MOUNT"
            read -r confirm_ans || confirm_ans=""
            if [ "$confirm_ans" = "CLEAR" ]; then
                EXISTING_POLICY="clean"
                CONFIRM_CLEAN=1
            else
                die "未确认清除，已取消安装。"
            fi
            ;;
        *)
            die "已取消安装，未改动设备。"
            ;;
    esac
}

prompt_existing_if_needed

# 5. 执行主程序安装或升级
set -- sh "$TSF_SOURCE/install.sh"
if [ "$MODE" = "apply" ]; then
    set -- "$@" --apply --data-mount "$DATA_MOUNT" --size-gb "$SIZE_GB" --archive-gb "$ARCHIVE_GB" --drive-gb "$DRIVE_GB" --port "$PORT"
    [ -n "$EXISTING_POLICY" ] && set -- "$@" --existing "$EXISTING_POLICY"
    [ "$CONFIRM_CLEAN" = "1" ] && set -- "$@" --confirm-clean
    [ "$DO_START" = "1" ] && set -- "$@" --start
elif [ "$MODE" = "upgrade" ]; then
    set -- "$@" --upgrade --port "$PORT"
    [ "$UPDATE_INIT" = "1" ] && set -- "$@" --update-init
    [ "$DO_START" = "1" ] && set -- "$@" --start
else
    set -- "$@" --check --data-mount "$DATA_MOUNT" --size-gb "$SIZE_GB" --archive-gb "$ARCHIVE_GB" --drive-gb "$DRIVE_GB" --port "$PORT"
fi

if [ "$MODE" = "check" ] && ! command -v python3 >/dev/null 2>&1; then
    say "检查提示：当前设备尚未安装 python3，执行 --apply 时会自动通过 apk/opkg 安装并运行完整预检"
    exit 0
fi

"$@"

ensure_font

# 6. 可选外置设备配置（WireGuard / DDNS / SSH 反代 / 推送 / 存储策略）
if [ -n "$ENV_FILE" ] && [ "$MODE" != "check" ]; then
    set -- sh "$TSF_SOURCE/scripts/setup-remote-access.sh" --env "$ENV_FILE" --apply
    [ "$FORCE_CONFIG" = "1" ] && set -- "$@" --force-config
    "$@"
fi

say "全部步骤完成。"
