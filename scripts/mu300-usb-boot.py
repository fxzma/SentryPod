#!/usr/bin/env python3
"""Idempotent, reversible MU300 USB boot-coordination patcher for SentryPod.

Prevents MU300's LAN hotplug hook (10-mu300-usb) and no-DHCP timer
(mu300-usb-reset --if-no-lease 25) from unbinding/re-enumerating the USB gadget
at ~10s and ~48s after boot while plugged into a Tesla vehicle, and lets
mu300-adbd signal /run/mu300-adb-start-finished when ADB cannot join.

Every patched file gets a pristine `.bak.sentrypod-orig` backup, is verified
with `sh -n` before atomic replacement, uses explicit markers for clean
reversion, and safely skips without modifying anything if anchors do not match.
"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys

BEGIN = '# BEGIN SENTRYPOD USB-BOOT'
END = '# END SENTRYPOD USB-BOOT'

FLAG_REL = 'etc/mu300/usb-storage-boot'
HOTPLUG_REL = 'etc/hotplug.d/iface/10-mu300-usb'
RESET_REL = 'opt/mu300/bin/mu300-usb-reset'
ADBD_REL = 'opt/mu300/bin/mu300-adbd'

HOTPLUG_BLOCK = (
    f'{BEGIN}\n'
    '# Keep the address handoff above; storage startup owns USB connection timing.\n'
    '[ ! -f /etc/mu300/usb-storage-boot ] || exit 0\n'
    f'{END}'
)

RESET_BLOCK = (
    f'{BEGIN}\n'
    '# The F50 storage startup coordinator owns automatic USB enumeration.\n'
    'case ${1:-} in\n'
    '    --if-no-lease|--ready|--fast-run)\n'
    '        [ ! -f /etc/mu300/usb-storage-boot ] || exit 0 ;;\n'
    'esac\n'
    f'{END}'
)


def _patch_hotplug(text):
    if 'usb-storage-boot' in text:
        return text, 'already_supported'
    pat_after = re.compile(r'^([ \t]*\[ "\$\{MU300_USB_SKIP_REBIND:-0\}" = 1 \] && exit 0[ \t]*)$', re.M)
    m = pat_after.search(text)
    if m:
        updated = text[:m.end()] + '\n' + HOTPLUG_BLOCK + text[m.end():]
        return updated, 'patched'
    pat_before = re.compile(r'^([ \t]*stamp=/tmp/mu300-usb-rebound[ \t]*)$', re.M)
    m = pat_before.search(text)
    if m:
        updated = text[:m.start()] + HOTPLUG_BLOCK + '\n\n' + text[m.start():]
        return updated, 'patched'
    return text, 'anchor_not_found'


def _patch_usb_reset(text):
    if 'usb-storage-boot' in text:
        return text, 'already_supported'
    pat_before = re.compile(r'^([ \t]*\[ "\$\(cat "\$ROLE" 2>/dev/null\)" = host \] && exit 0[ \t]*)$', re.M)
    m = pat_before.search(text)
    if m:
        updated = text[:m.start()] + RESET_BLOCK + '\n\n' + text[m.start():]
        return updated, 'patched'
    pat_after = re.compile(r'^([ \t]*RUN=\$\{MU300_RUN_DIR:-/run\}[ \t]*)$', re.M)
    m = pat_after.search(text)
    if m:
        updated = text[:m.end()] + '\n\n' + RESET_BLOCK + text[m.end():]
        return updated, 'patched'
    pat_gadget = re.compile(r'^([ \t]*if \[ ! -d "\$G" \]; then[ \t]*)$', re.M)
    m = pat_gadget.search(text)
    if m:
        updated = text[:m.start()] + RESET_BLOCK + '\n\n' + text[m.start():]
        return updated, 'patched'
    return text, 'anchor_not_found'


def _patch_adbd(text):
    if 'usb-storage-boot' in text:
        return text, 'already_supported'
    pat_single = re.compile(r'^([ \t]*)run\)[ \t]+run[ \t]*;;[ \t]*$', re.M)
    m = pat_single.search(text)
    if m:
        ind = m.group(1)
        body = ind + '    '
        repl = (
            f'{ind}run)\n'
            f'{body}{BEGIN}\n'
            f'{body}if [ -f /etc/mu300/usb-storage-boot ]; then\n'
            f'{body}    rm -f /run/mu300-adb-start-finished\n'
            f'{body}    trap \'touch /run/mu300-adb-start-finished\' EXIT\n'
            f'{body}fi\n'
            f'{body}{END}\n'
            f'{body}run ;;'
        )
        return text[:m.start()] + repl + text[m.end():], 'patched'

    pat_multi = re.compile(r'^([ \t]*)run\)[ \t]*\n([ \t]*)run[ \t]*;;[ \t]*$', re.M)
    m = pat_multi.search(text)
    if m:
        ind = m.group(1)
        body = m.group(2) or (ind + '    ')
        repl = (
            f'{ind}run)\n'
            f'{body}{BEGIN}\n'
            f'{body}if [ -f /etc/mu300/usb-storage-boot ]; then\n'
            f'{body}    rm -f /run/mu300-adb-start-finished\n'
            f'{body}    trap \'touch /run/mu300-adb-start-finished\' EXIT\n'
            f'{body}fi\n'
            f'{body}{END}\n'
            f'{body}run ;;'
        )
        return text[:m.start()] + repl + text[m.end():], 'patched'
    return text, 'anchor_not_found'


PATCHERS = (
    (HOTPLUG_REL, _patch_hotplug),
    (RESET_REL, _patch_usb_reset),
    (ADBD_REL, _patch_adbd),
)


def _strip_markers(text):
    pattern = re.compile(r'^[ \t]*' + re.escape(BEGIN) + r'.*?^[ \t]*' + re.escape(END) + r'\n?', re.M | re.S)
    stripped, count = pattern.subn('', text)
    # Collapse accidental triple blank lines introduced around removed blocks
    stripped = re.sub(r'\n{3,}', '\n\n', stripped)
    return stripped, count


def _atomic_write_verified(path, content, mode, verify_sh=True, make_backup=False):
    tmp = path.with_name('.' + path.name + '.tsf-' + secrets.token_hex(4))
    try:
        with tmp.open('x', encoding='utf-8', newline='\n') as stream:
            os.chmod(tmp, mode)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if verify_sh and os.name != 'nt':
            sh_bin = shutil.which('sh')
            if sh_bin:
                res = subprocess.run([sh_bin, '-n', str(tmp)], capture_output=True, text=True, timeout=15)
                if res.returncode != 0:
                    raise RuntimeError(f'语法校验失败（{path.name}）：{(res.stderr or res.stdout).strip()}')
        if make_backup:
            bak = path.with_name(path.name + '.bak.sentrypod-orig')
            if not bak.exists():
                shutil.copy2(path, bak)
        tmp.replace(path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def inspect(root=Path('/')):
    root = Path(root)
    mu_dir = root / 'etc/mu300'
    is_mu300 = mu_dir.is_dir()
    flag_exists = (root / FLAG_REL).is_file()
    files = {}
    for rel, patcher in PATCHERS:
        target = root / rel
        if not target.is_file():
            files[rel] = 'missing'
            continue
        raw = target.read_text(encoding='utf-8', errors='ignore').replace('\r\n', '\n')
        _, status = patcher(raw)
        files[rel] = 'patchable' if status == 'patched' else status
    core_present = [rel for rel in (HOTPLUG_REL, RESET_REL) if files[rel] != 'missing']
    core_ready = bool(core_present) and all(files[rel] in ('already_supported', 'patchable') for rel in core_present)
    active = is_mu300 and flag_exists and bool(core_present) and all(files[rel] == 'already_supported' for rel in core_present)
    return {
        'is_mu300': is_mu300,
        'flag_exists': flag_exists,
        'files': files,
        'core_ready': core_ready,
        'active': active,
    }


def apply(root=Path('/'), verify_sh=True):
    root = Path(root)
    mu_dir = root / 'etc/mu300'
    if not mu_dir.is_dir():
        return {'applied': False, 'reason': 'not_mu300', 'patched': [], 'already_supported': [], 'skipped': [], 'flag_created': False}

    # Pre-compute transforms in memory first so we never half-patch an incompatible firmware
    planned = {}
    statuses = {}
    for rel, patcher in PATCHERS:
        target = root / rel
        if not target.is_file():
            statuses[rel] = 'missing'
            continue
        raw = target.read_text(encoding='utf-8', errors='ignore').replace('\r\n', '\n')
        new_text, status = patcher(raw)
        statuses[rel] = status
        if status == 'patched':
            planned[rel] = (target, new_text, target.stat().st_mode & 0o777)

    core_present = [rel for rel in (HOTPLUG_REL, RESET_REL) if statuses[rel] != 'missing']
    if not core_present or not all(statuses[rel] in ('patched', 'already_supported') for rel in core_present):
        return {
            'applied': False,
            'reason': 'anchor_not_found',
            'patched': [],
            'already_supported': [rel for rel, st in statuses.items() if st == 'already_supported'],
            'skipped': [rel for rel, st in statuses.items() if st in ('missing', 'anchor_not_found')],
            'flag_created': False,
            'statuses': statuses,
        }

    patched_now = []
    try:
        for rel, (target, new_text, mode) in planned.items():
            _atomic_write_verified(target, new_text, mode, verify_sh=verify_sh, make_backup=True)
            patched_now.append(rel)
    except Exception:
        if patched_now:
            revert(root=root, only_files=patched_now, remove_flag=False, verify_sh=verify_sh)
        raise

    flag_path = root / FLAG_REL
    flag_created = False
    if not flag_path.exists():
        _atomic_write_verified(flag_path, '1\n', 0o644, verify_sh=False, make_backup=False)
        flag_created = True

    return {
        'applied': True,
        'reason': 'ok',
        'patched': patched_now,
        'already_supported': [rel for rel, st in statuses.items() if st == 'already_supported'],
        'skipped': [rel for rel, st in statuses.items() if st in ('missing', 'anchor_not_found')],
        'flag_created': flag_created,
        'statuses': statuses,
    }


def revert(root=Path('/'), only_files=None, remove_flag=True, verify_sh=True):
    root = Path(root)
    targets = list(only_files) if only_files is not None else [rel for rel, _ in PATCHERS]
    reverted = []
    for rel in targets:
        target = root / rel
        if not target.is_file():
            continue
        raw = target.read_text(encoding='utf-8', errors='ignore').replace('\r\n', '\n')
        stripped, count = _strip_markers(raw)
        if count > 0:
            mode = target.stat().st_mode & 0o777
            bak = target.with_name(target.name + '.bak.sentrypod-orig')
            # Prefer pristine backup when it matches stripped text (restores exact formatting/blank lines)
            if bak.is_file():
                bak_text = bak.read_text(encoding='utf-8', errors='ignore').replace('\r\n', '\n')
                if re.sub(r'\s+', ' ', bak_text).strip() == re.sub(r'\s+', ' ', stripped).strip():
                    stripped = bak_text
            _atomic_write_verified(target, stripped, mode, verify_sh=verify_sh, make_backup=False)
            if bak.is_file():
                try:
                    bak.unlink()
                except OSError:
                    pass
            reverted.append(rel)
    flag_removed = False
    flag_path = root / FLAG_REL
    if remove_flag and flag_path.is_file() and (reverted or remove_flag == 'force'):
        flag_path.unlink()
        flag_removed = True
    return {'reverted': reverted, 'flag_removed': flag_removed}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='只读检查 MU300 USB 启动协调补丁状态（默认）')
    mode.add_argument('--apply', action='store_true', help='幂等应用 MU300 USB 启动协调补丁并启用 /etc/mu300/usb-storage-boot')
    mode.add_argument('--revert', action='store_true', help='还原由 SentryPod 写入的 MU300 USB 协调补丁')
    parser.add_argument('--root', default='/', help='目标根目录（默认 /，用于测试）')
    parser.add_argument('--json', action='store_true', help='以 JSON 输出结果')
    args = parser.parse_args(argv)

    root = Path(args.root)
    if args.apply:
        res = apply(root=root)
    elif args.revert:
        res = revert(root=root)
    else:
        res = inspect(root=root)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if args.apply:
            if res['applied']:
                print('MU300 USB 启动协调已就绪（新补丁：%d 项，已有支持：%d 项，新建开关：%s）。' %
                      (len(res['patched']), len(res['already_supported']), '是' if res['flag_created'] else '否'))
            else:
                print('跳过 MU300 USB 启动协调（原因：%s）。' % res['reason'])
        elif args.revert:
            print('已还原 MU300 USB 协调补丁（%d 项，移除开关：%s）。' %
                  (len(res['reverted']), '是' if res['flag_removed'] else '否'))
        else:
            print('MU300 USB 启动协调状态：active=%s, flag=%s, files=%s' %
                  (res['active'], res['flag_exists'], res['files']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
