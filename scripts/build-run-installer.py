#!/usr/bin/env python3
"""Build a self-extracting single-file .run installer for SentryPod."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile

INCLUDE_FILES = (
    'LICENSE',
    'version.json',
    'version.json.sig',
    'bootstrap-f50.sh',
    'install.sh',
    'sentry-viewer.py',
    'tesla-live-sync.py',
    'exfat_volume.py',
    'image_media.py',
    'storage_allocation.py',
    'storage_resize.py',
    'vpu_codec.py',
    'watermark_ass.py',
    'notify_service.py',
    'ota_updater.py',
    'export_worker.py',
    'preview_engine.py',
    'diag_logger.py',
    'static/hls.light.min.js',
    'static/index.html',
    'static/app.css',
    'static/app.js',
    'static/i18n.json',
    'static/brand-logo.png',
    'static/apple-touch-icon.png',
    'openwrt/tesla-sentry.conf.example',
    'openwrt/init.d/tsf-mount',
    'openwrt/init.d/tesla-gadget',
    'openwrt/init.d/tesla-live',
    'openwrt/init.d/tesla-viewer',
    'scripts/device.env.example',
    'scripts/ffmpeg-system.py',
    'scripts/install-f50.py',
    'scripts/mkexfat.py',
    'scripts/mu300-usb-boot.py',
    'scripts/prepare-card.py',
    'scripts/setup-remote-access.sh',
    'scripts/setup-wizard.py',
    'scripts/tesla-gadget.sh',
    'scripts/tesla-sync.sh',
    'scripts/tesla-usb-start.sh',
    'scripts/tsf-maintenance.sh',
    'scripts/tsf-storage.sh',
    'scripts/usb-selfheal.sh',
    'scripts/vpu-load.sh',
    'scripts/wg-home-watchdog.sh',
    'vpu-runtime/ko/sprd-ion.ko',
    'vpu-runtime/ko/sprd-vpu-pw-domain.ko',
    'vpu-runtime/ko/vpu.ko',
    'vpu-runtime/ko/sch_fq.ko',
    'vpu-runtime/ko/tcp_bbr.ko',
    'vpu-runtime/bin/vpu_h264_dec',
    'vpu-runtime/bin/vpu_h265_dec',
    'vpu-runtime/bin/vpu_h264_enc',
    'vpu-runtime/bin/vpu_h265_enc',
    'vpu-runtime/bin/vpu_transcode',
    'vpu-runtime/lib/libmemion.so',
    'vpu-runtime/lib/libomx_avcdec_hw_sprd.so',
    'vpu-runtime/lib/libomx_avcenc_hw_sprd.so',
    'vpu-runtime/lib/libomx_hevcdec_hw_sprd.so',
    'vpu-runtime/lib/libomx_hevcenc_hw_sprd.so',
)

EXEC_SUFFIXES = ('.sh', '.py')
EXEC_PREFIXES = ('openwrt/init.d/',)
BIN_EXEC_PREFIXES = ('vpu-runtime/bin/',)


def detect_version(source):
    with (Path(source) / 'sentry-viewer.py').open('r', encoding='utf-8', errors='ignore') as stream:
        for idx, line in enumerate(stream):
            if idx > 1000:
                break
            m = re.match(r'^(?:APP_)?VERSION\s*=\s*["\']([^"\']+)["\']', line.strip())
            if m:
                return m.group(1)
    return '0.0.0'


def collect_payload_tar_gz(source, allow_dirty=False):
    source = Path(source).resolve()
    commit = 'working-tree'
    if (source / '.git').exists():
        if not allow_dirty:
            dirty = subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain'], text=True).strip()
            if dirty:
                raise RuntimeError('工作区存在未提交改动；请先提交或显式传入 --allow-dirty')
        commit = subprocess.check_output(['git', '-C', str(source), 'rev-parse', '--short', 'HEAD'], text=True).strip()

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz', compresslevel=9) as tf:
        for rel in INCLUDE_FILES:
            src = source / rel
            if not src.is_file():
                raise FileNotFoundError(f'打包缺少文件：{rel}')
            data = src.read_bytes()
            # Normalize shell/init/python scripts to LF (never touch binary ELF/.ko/.so files)
            is_text_exec = rel.endswith(EXEC_SUFFIXES) or rel.startswith(EXEC_PREFIXES)
            is_bin_exec = rel.startswith(BIN_EXEC_PREFIXES)
            if is_text_exec:
                data = data.replace(b'\r\n', b'\n')
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o755 if (is_text_exec or is_bin_exec) else 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue(), commit


HEADER_TEMPLATE = '''#!/bin/sh
# SentryPod 单文件自解压安装器 (v__VERSION__, __COMMIT__)
# 用法：
#   sh sentrypod-__VERSION__.run                    # 默认启动 Web 图形安装向导（端口 8088）
#   sh sentrypod-__VERSION__.run --cli              # SSH 终端交互向导
#   sh sentrypod-__VERSION__.run --upgrade --start  # 已有设备安全原地升级
#   sh sentrypod-__VERSION__.run --check            # 只读环境预检
#   sh sentrypod-__VERSION__.run --extract-only <dir>
set -eu

PAYLOAD_LINE=__PAYLOAD_LINE__
PAYLOAD_SHA256="__PAYLOAD_SHA256__"
VERSION="__VERSION__"
EXTRACT_ONLY=""

show_help() {
    cat <<'EOF'
SentryPod 单文件安装器 (v__VERSION__)

默认无参数启动 Web 图形首次安装向导（浏览器访问 http://<设备IP>:8088）。
常用模式：
  (无参数) / --wizard     启动 Web 图形安装向导（端口 8088，可用 --wizard-port 修改）
  --wizard-daemon         装齐依赖并在后台常驻启动 Web 安装向导（就绪即退出，供批处理/一键脚本调用）
  --cli                   启动 SSH 终端交互安装向导
  --upgrade --start       在已有 F50 上安全原地升级（保留录像、凭据与配置）
  --check                 仅做只读预检，不写入设备
  --apply --start         非交互全新安装（支持 --card-dev / --format-card 等全部 bootstrap 参数）
  --extract-only <目录>   仅解包到指定目录，不执行安装
  -h, --help              显示此帮助
EOF
}

if [ "$#" -gt 0 ]; then
    case "$1" in
        -h|--help) show_help; exit 0 ;;
        --extract-only)
            EXTRACT_ONLY="${2:-}"
            [ -n "$EXTRACT_ONLY" ] || { echo "请指定解包目录：--extract-only <dir>" >&2; exit 2; }
            ;;
    esac
fi

TMPDIR=""
cleanup() {
    if [ -n "$TMPDIR" ] && [ -d "$TMPDIR" ]; then
        rm -rf "$TMPDIR"
    fi
}
trap cleanup EXIT INT TERM

if [ -n "$EXTRACT_ONLY" ]; then
    mkdir -p "$EXTRACT_ONLY"
    WORK="$EXTRACT_ONLY"
else
    TMPDIR=$(mktemp -d /tmp/tsf-installer.XXXXXX 2>/dev/null || printf '/tmp/tsf-installer.%s' "$$")
    mkdir -p "$TMPDIR"
    WORK="$TMPDIR"
fi

if command -v sha256sum >/dev/null 2>&1; then
    ACTUAL=$(tail -n +"$PAYLOAD_LINE" "$0" | sha256sum | awk '{print $1}')
    if [ "$ACTUAL" != "$PAYLOAD_SHA256" ]; then
        echo "[installer] 安装包完整性校验失败（SHA-256 不匹配），请重新下载。" >&2
        exit 1
    fi
fi

tail -n +"$PAYLOAD_LINE" "$0" | tar -xz -C "$WORK"

if [ -n "$EXTRACT_ONLY" ]; then
    echo "[installer] 已解包 SentryPod v${VERSION} 至：$WORK"
    exit 0
fi

if [ "$#" -eq 0 ]; then
    set -- --wizard
fi

sh "$WORK/bootstrap-f50.sh" "$@"
exit $?
__TSF_PAYLOAD_BELOW__
'''


def build_run(source, output, allow_dirty=False):
    source = Path(source).resolve()
    output = Path(output).resolve()
    version = detect_version(source)
    payload, commit = collect_payload_tar_gz(source, allow_dirty=allow_dirty)
    payload_sha = hashlib.sha256(payload).hexdigest()

    # Compute exact payload start line (1-based)
    draft = (HEADER_TEMPLATE
             .replace('__VERSION__', version)
             .replace('__COMMIT__', commit)
             .replace('__PAYLOAD_SHA256__', payload_sha)
             .replace('__PAYLOAD_LINE__', '000'))
    header_lines = draft.count('\n')
    header = (HEADER_TEMPLATE
              .replace('__VERSION__', version)
              .replace('__COMMIT__', commit)
              .replace('__PAYLOAD_SHA256__', payload_sha)
              .replace('__PAYLOAD_LINE__', str(header_lines + 1)))
    assert header.count('\n') == header_lines
    header_bytes = header.encode('utf-8')

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(header_bytes + payload)
    output.chmod(0o755)

    file_sha = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix + '.sha256').write_text(f'{file_sha}  {output.name}\n', encoding='utf-8')
    bat_src = source / 'scripts/SentryPod-Installer.bat'
    bat_out = ''
    if bat_src.is_file():
        bat_dst = output.parent / 'SentryPod-Installer.bat'
        bat_raw = bat_src.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n')
        bat_dst.write_bytes(bat_raw)
        bat_out = str(bat_dst)
    return {
        'output': str(output),
        'version': version,
        'commit': commit,
        'bytes': output.stat().st_size,
        'sha256': file_sha,
        'payload_sha256': payload_sha,
        'files': len(INCLUDE_FILES),
        'windows_installer': bat_out,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument('--output', default='')
    parser.add_argument('--allow-dirty', action='store_true')
    args = parser.parse_args(argv)
    source = Path(args.source).resolve()
    version = detect_version(source)
    out = Path(args.output) if args.output else source / f'dist/sentrypod-{version}.run'
    res = build_run(source, out, allow_dirty=args.allow_dirty)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
