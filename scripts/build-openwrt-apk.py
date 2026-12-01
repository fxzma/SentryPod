#!/usr/bin/env python3
"""Stage and build an OpenWrt 25.12 .apk package (with first-run Web wizard & LuCI entry)."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SCRIPTS_DIR = Path(__file__).resolve().parent


def _load_run_builder():
    spec = importlib.util.spec_from_file_location('build_run_installer', SCRIPTS_DIR / 'build-run-installer.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


POST_INSTALL_SCRIPT = '''#!/bin/sh
set -u
INSTALLER_DIR="/usr/share/tesla-sentry-installer"

if [ -f /opt/tesla-sentry/installation.json ]; then
    echo "[sentrypod] 检测到已有 SentryPod 安装，执行安全原地升级（保留录像、凭据与用户配置）..."
    if /usr/bin/python3 -B "$INSTALLER_DIR/scripts/install-f50.py" --upgrade --start; then
        [ -x /etc/init.d/tesla-setup ] && /etc/init.d/tesla-setup disable >/dev/null 2>&1 || true
    else
        echo "[sentrypod] 自动原地升级未完成，请手动执行：sh $INSTALLER_DIR/bootstrap-f50.sh --upgrade --start" >&2
    fi
elif [ -f /etc/tesla-sentry.conf ] || [ -f /opt/tesla-sentry/sentry-viewer.py ]; then
    if [ -x /etc/init.d/tesla-setup ]; then
        /etc/init.d/tesla-setup enable >/dev/null 2>&1 || true
        /etc/init.d/tesla-setup start >/dev/null 2>&1 || true
    fi
    echo "============================================================"
    echo "检测到旧版或不兼容的已有安装，需由您选择「覆盖安装」或「清除重装」："
    echo "  1. 浏览器打开：http://<F50-IP>:8088/ （或在 LuCI 点击「服务 -> SentryPod」）"
    echo "  2. 查看 6 位安装配对码：cat /tmp/tsf-setup-token"
    echo "  3. 或在 SSH 执行：sh $INSTALLER_DIR/bootstrap-f50.sh --apply --start --existing overwrite"
    echo "============================================================"
else
    if [ -x /etc/init.d/tesla-setup ]; then
        /etc/init.d/tesla-setup enable >/dev/null 2>&1 || true
        /etc/init.d/tesla-setup start >/dev/null 2>&1 || true
    fi
    echo "============================================================"
    echo "SentryPod 安装包已就绪！"
    echo "  1. 浏览器打开：http://<F50-IP>:8088/ （或在 LuCI 点击「服务 -> SentryPod」）"
    echo "  2. 查看 6 位安装配对码：cat /tmp/tsf-setup-token"
    echo "  也可使用 SSH 终端向导：sh $INSTALLER_DIR/bootstrap-f50.sh --cli"
    echo "============================================================"
fi
exit 0
'''

PRE_DEINSTALL_SCRIPT = '''#!/bin/sh
set -u
if [ -x /etc/init.d/tesla-setup ]; then
    /etc/init.d/tesla-setup stop >/dev/null 2>&1 || true
    /etc/init.d/tesla-setup disable >/dev/null 2>&1 || true
fi
echo "[sentrypod] 已停止首次安装向导服务；/mnt/mmc 录像与用户配置已保留。"
exit 0
'''

OPENWRT_DEPENDS = (
    'python3',
    'python3-lzma',
    'python3-openssl',
    'python3-urllib',
    'blkid',
    'flock',
    'e2fsprogs',
    'ca-bundle',
)


def stage_rootfs(source, stage_dir):
    source = Path(source).resolve()
    stage = Path(stage_dir).resolve()
    run_builder = _load_run_builder()
    version = run_builder.detect_version(source)

    inst_root = stage / 'usr/share/tesla-sentry-installer'
    inst_root.mkdir(parents=True, exist_ok=True)
    for rel in run_builder.INCLUDE_FILES:
        src = source / rel
        if not src.is_file():
            raise FileNotFoundError(f'打包缺少文件：{rel}')
        dst = inst_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = src.read_bytes()
        is_text_exec = rel.endswith(run_builder.EXEC_SUFFIXES) or rel.startswith(run_builder.EXEC_PREFIXES)
        is_bin_exec = rel.startswith(getattr(run_builder, 'BIN_EXEC_PREFIXES', ()))
        if is_text_exec:
            data = data.replace(b'\r\n', b'\n')
        dst.write_bytes(data)
        dst.chmod(0o755 if (is_text_exec or is_bin_exec) else 0o644)

    # First-run OpenWrt procd init script
    setup_init = stage / 'etc/init.d/tesla-setup'
    setup_init.parent.mkdir(parents=True, exist_ok=True)
    setup_init.write_bytes((source / 'openwrt/init.d/tesla-setup').read_bytes().replace(b'\r\n', b'\n'))
    setup_init.chmod(0o755)

    # LuCI menu, ACL & view files
    luci_map = {
        'openwrt/luci/menu.d/luci-app-tesla-sentry.json': 'usr/share/luci/menu.d/luci-app-tesla-sentry.json',
        'openwrt/luci/acl.d/luci-app-tesla-sentry.json': 'usr/share/rpcd/acl.d/luci-app-tesla-sentry.json',
        'openwrt/luci/view/tesla-sentry/status.js': 'www/luci-static/resources/view/tesla-sentry/status.js',
    }
    for src_rel, dst_rel in luci_map.items():
        dst = stage / dst_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        data = (source / src_rel).read_bytes().replace(b'\r\n', b'\n')
        if dst_rel.endswith('.json'):
            json.loads(data.decode('utf-8'))
        dst.write_bytes(data)
        dst.chmod(0o644)

    return version


def build_apk(source, output, arch='aarch64_generic', release='1', sign_key='', stage_only=''):
    source = Path(source).resolve()
    if stage_only:
        stage_dir = Path(stage_only).resolve()
        stage_dir.mkdir(parents=True, exist_ok=True)
        version = stage_rootfs(source, stage_dir / 'rootfs')
        (stage_dir / 'post-install').write_bytes(POST_INSTALL_SCRIPT.encode('utf-8'))
        (stage_dir / 'pre-deinstall').write_bytes(PRE_DEINSTALL_SCRIPT.encode('utf-8'))
        (stage_dir / 'metadata.json').write_text(json.dumps({
            'name': 'sentrypod',
            'replaces': ['tesla-sentry-f50'],
            'version': f'{version}-r{release}',
            'arch': arch,
            'license': 'MIT',
            'depends': list(OPENWRT_DEPENDS),
        }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return {'stage_dir': str(stage_dir), 'version': version, 'arch': arch}

    apk_bin = shutil.which('apk')
    if not apk_bin:
        raise RuntimeError('未找到 apk 工具（需要 apk-tools v3 / OpenWrt 25.12 或 Alpine 环境中的 apk mkpkg）')

    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='tsf-apk-') as td:
        td_path = Path(td)
        rootfs = td_path / 'rootfs'
        version = stage_rootfs(source, rootfs)
        post_inst = td_path / 'post-install'
        pre_deinst = td_path / 'pre-deinstall'
        post_inst.write_bytes(POST_INSTALL_SCRIPT.encode('utf-8'))
        pre_deinst.write_bytes(PRE_DEINSTALL_SCRIPT.encode('utf-8'))
        post_inst.chmod(0o755)
        pre_deinst.chmod(0o755)

        cmd = [
            apk_bin, 'mkpkg',
            '--info', 'name:sentrypod',
            '--info', 'replaces:tesla-sentry-f50',
            '--info', f'version:{version}-r{release}',
            '--info', f'arch:{arch}',
            '--info', 'description:SentryPod TeslaCam virtual USB drive, VPU hardware codec, Web player and alerts for F50',
            '--info', 'url:https://github.com/fxzma/SentryPod',
            '--info', 'license:MIT',
            '--info', 'depends:' + ' '.join(OPENWRT_DEPENDS),
            '--files', str(rootfs),
            '--script', f'post-install:{post_inst}',
            '--script', f'pre-deinstall:{pre_deinst}',
            '--output', str(output),
        ]
        if sign_key:
            cmd += ['--sign-key', sign_key]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode != 0:
            raise RuntimeError(f'apk mkpkg 失败：{(res.stderr or res.stdout).strip()}')

    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix + '.sha256').write_text(f'{digest}  {output.name}\n', encoding='utf-8')
    return {
        'output': str(output),
        'version': f'{version}-r{release}',
        'arch': arch,
        'bytes': output.stat().st_size,
        'sha256': digest,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument('--output', default='')
    parser.add_argument('--arch', default='aarch64_generic')
    parser.add_argument('--release', default='1')
    parser.add_argument('--sign-key', default='')
    parser.add_argument('--stage-only', default='', help='仅导出打包目录与脚本用于校验（不调用 apk mkpkg）')
    args = parser.parse_args(argv)
    source = Path(args.source).resolve()
    version = _load_run_builder().detect_version(source)
    out = Path(args.output) if args.output else source / f'dist/sentrypod-{version}-r{args.release}.apk'
    res = build_apk(source, out, arch=args.arch, release=args.release, sign_key=args.sign_key, stage_only=args.stage_only)
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
