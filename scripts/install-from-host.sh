#!/bin/sh
# SentryPod F50 macOS / Linux 一键安装引导脚本
# 用法（终端直接粘贴执行）：
#   curl -fsSL https://ghfast.top/https://raw.githubusercontent.com/fxzma/SentryPod/main/scripts/install-from-host.sh | sh
# 或使用本地已下载的 .run 安装包：
#   sh install-from-host.sh ~/Downloads/sentrypod-26.6.6.run [F50_IP] [root]
set -eu

WIZARD_PORT="${TSF_WIZARD_PORT:-8088}"
RUN_FILE="${1:-}"
F50_HOST="${2:-}"
F50_USER="${3:-}"
TEMP_RUN=""

cleanup() {
    if [ -n "$TEMP_RUN" ] && [ -f "$TEMP_RUN" ]; then
        rm -f "$TEMP_RUN"
    fi
}
trap cleanup EXIT INT TERM

say() { printf '%s\n' "$*"; }
die() { printf '[错误] %s\n' "$*" >&2; exit 1; }

# 支持 curl ... | sh 时从 /dev/tty 交互读取输入
prompt() {
    _p_msg="$1"
    _p_var="$2"
    printf '%s' "$_p_msg" >/dev/tty
    IFS= read -r "$_p_var" </dev/tty || eval "$_p_var=''"
}

sha256_file() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        echo ""
    fi
}

download_latest_run() {
    command -v curl >/dev/null 2>&1 || die "未检测到 curl，请先手动从 GitHub Releases 下载 .run 安装包并作为参数传入。"
    mirrors="https://ghfast.top/ https://gh-proxy.org/ https://gh-proxy.com/ "
    ver=""
    for m in $mirrors ""; do
        url="${m}https://raw.githubusercontent.com/fxzma/SentryPod/main/version.json"
        ver=$(curl -fsSL --connect-timeout 10 --max-time 15 "$url" 2>/dev/null \
            | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([0-9][0-9.]*\)".*/\1/p' | head -n 1 || true)
        [ -n "$ver" ] && break
    done
    [ -n "$ver" ] || die "无法获取最新版本号，请手动下载 sentrypod-*.run 后执行：sh install-from-host.sh <路径>"

    name="sentrypod-${ver}.run"
    tmp_dir="${TMPDIR:-/tmp}"
    TEMP_RUN="${tmp_dir%/}/${name}.$$"
    say "正在下载 SentryPod v${ver} 安装包（自动优选国内镜像并校验 SHA-256）..."
    for m in $mirrors ""; do
        label="${m:-https://github.com/}"
        run_url="${m}https://github.com/fxzma/SentryPod/releases/download/v${ver}/${name}"
        sha_url="${run_url}.sha256"
        say "  尝试下载源：${label}"
        if curl -fL --progress-bar --connect-timeout 15 --max-time 120 -o "$TEMP_RUN" "$run_url"; then
            exp=$(curl -fsSL --connect-timeout 10 --max-time 20 "$sha_url" 2>/dev/null | awk '{print $1}' || true)
            act=$(sha256_file "$TEMP_RUN")
            if [ -n "$exp" ] && [ -n "$act" ] && [ "$exp" != "$act" ]; then
                say "  SHA-256 校验不匹配，切换下一镜像..."
                rm -f "$TEMP_RUN"
                continue
            fi
            RUN_FILE="$TEMP_RUN"
            say "  下载与校验完成（v${ver}）。"
            return 0
        fi
        rm -f "$TEMP_RUN"
    done
    die "所有下载源均不可用，请手动从 GitHub Releases 下载 .run 文件后执行：sh install-from-host.sh <路径>"
}

say ""
say "============================================================"
say "  SentryPod F50 一键安装引导（macOS / Linux）"
say "============================================================"
say ""

command -v ssh >/dev/null 2>&1 || die "未检测到 ssh 命令，请先安装 OpenSSH 客户端。"

if [ -z "$RUN_FILE" ]; then
    # 检查当前目录与 ~/Downloads 是否已有最新 sentrypod-*.run
    found=$(ls -t ./sentrypod-*.run "$HOME/Downloads"/sentrypod-*.run 2>/dev/null | head -n 1 || true)
    if [ -n "$found" ] && [ -f "$found" ]; then
        say "检测到本地安装包：$found"
        prompt "直接使用该安装包？[Y/n]（回车确认，输入 n 自动下载最新版）: " use_found
        case "$use_found" in
            ""|y|Y|yes|YES) RUN_FILE="$found" ;;
        esac
    fi
fi

if [ -z "$RUN_FILE" ]; then
    download_latest_run
fi

[ -f "$RUN_FILE" ] || die "找不到安装包文件：$RUN_FILE"
say ""
say "[1/3] 使用安装包：$RUN_FILE"

while :; do
    if [ -z "$F50_HOST" ]; then
        prompt "请输入 F50 设备 IP 地址（如 192.168.77.1 或 192.168.0.1）: " F50_HOST
        F50_HOST=$(printf '%s' "$F50_HOST" | awk '{print $1}')
    fi
    [ -n "$F50_HOST" ] || continue

    if [ -z "$F50_USER" ]; then
        prompt "请输入 SSH 用户名（直接回车默认 root）: " F50_USER
        F50_USER=$(printf '%s' "$F50_USER" | awk '{print $1}')
        [ -n "$F50_USER" ] || F50_USER="root"
    fi

    if command -v nc >/dev/null 2>&1; then
        say ""
        say "[2/3] 正在检测 ${F50_HOST}:22 连通性..."
        if ! nc -z -w 3 "$F50_HOST" 22 >/dev/null 2>&1; then
            say "[提示] 无法连接到 ${F50_HOST}:22，请确认电脑已连上 F50 Wi-Fi/USB 网卡且 IP 正确。"
            F50_HOST=""
            continue
        fi
    fi
    break
done

REMOTE_CMD="cat > /tmp/sentrypod.run && chmod +x /tmp/sentrypod.run && if sh /tmp/sentrypod.run --help 2>/dev/null | grep -q -- --wizard-daemon; then sh /tmp/sentrypod.run --wizard-daemon --wizard-port ${WIZARD_PORT}; else sh /tmp/sentrypod.run --wizard --wizard-port ${WIZARD_PORT}; fi"

while :; do
    say ""
    say "[3/3] 正在连接 ${F50_USER}@${F50_HOST} 上传并启动网页安装向导..."
    say "------------------------------------------------------------"
    say "  请在下方输入 F50 的 SSH 密码（输入时不显示字符，输完按回车）"
    say "  提示：全新 F50 首次安装 Python 依赖约需 1 分钟，请耐心等待"
    say "------------------------------------------------------------"
    say ""

    if ssh -T -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=15 -o ServerAliveInterval=15 "${F50_USER}@${F50_HOST}" "$REMOTE_CMD" < "$RUN_FILE"; then
        break
    fi

    say ""
    say "[错误] 上传或启动失败（可能是密码输入有误或连接中断）。"
    prompt "是否重新输入密码重试？[Y/n]（回车重试）: " retry_ans
    case "$retry_ans" in
        n|N|no|NO) exit 1 ;;
    esac
done

WIZARD_URL="http://${F50_HOST}:${WIZARD_PORT}/"
say ""
say "============================================================"
say "  安装向导已启动！请在浏览器打开："
say "    ${WIZARD_URL}"
say "  （关闭此终端窗口不影响 F50 后台安装向导运行）"
say "============================================================"
say ""

if command -v open >/dev/null 2>&1; then
    open "$WIZARD_URL" >/dev/null 2>&1 || true
elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$WIZARD_URL" >/dev/null 2>&1 || true
fi
