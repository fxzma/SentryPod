#!/usr/bin/env python3
"""Discover external TF cards, enforce anti-brick guardrails, initialize ext4, and recommend quotas."""
import argparse
try:
    import fcntl
except ImportError:
    fcntl = None
import json
import os
from pathlib import Path, PurePosixPath
try:
    import pty
except ImportError:
    pty = None
import re
import select
import shutil
import struct
import subprocess
import sys
import time

for _p in (Path(__file__).resolve().parent, Path(__file__).resolve().parents[1]):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
import storage_allocation

GIB = 1 << 30
MIN_CARD_BYTES = 16 * GIB
INTERNAL_OS_RESERVE_GIB = storage_allocation.INTERNAL_OS_RESERVE_GIB
INTERNAL_STORAGE_MIN_TOTAL_GIB = 64
INTERNAL_STORAGE_MIN_ALLOCATABLE_GIB = 24
INTERNAL_DATA_DEFAULT = '/opt/tesla-sentry/data'
BLKRRPART = 0x125F
SECTOR_SIZE = 512
ALIGN_SECTORS = 2048

PROTECTED_MOUNTS = frozenset((
    '/', '/overlay', '/rom', '/boot', '/opt', '/usr', '/etc', '/var',
    '/lib', '/firmware', '/vendor', '/system', '/sbin', '/bin',
))
VIRTUAL_PREFIXES = ('loop', 'ram', 'zram', 'mtd', 'dm-', 'nbd', 'sr', 'fd', 'md', 'pmem')


class CardError(RuntimeError):
    pass


def parent_disk_name(dev_path):
    """Map a device or partition path (e.g. /dev/mmcblk1p1 or /dev/sda1) to its parent disk name."""
    if not dev_path or not dev_path.startswith('/dev/'):
        return None
    name = PurePosixPath(dev_path).name
    if re.fullmatch(r'(mmcblk\d+|nvme\d+n\d+)(?:boot\d+|rpmb|p\d+)?', name):
        return re.sub(r'(?:boot\d+|rpmb|p\d+)$', '', name)
    if re.fullmatch(r'(sd[a-z]+|hd[a-z]+|vd[a-z]+)\d*', name):
        return re.sub(r'\d+$', '', name)
    return name


def partition_node(disk_name, part_num=1):
    if re.search(r'\d$', disk_name):
        return f'/dev/{disk_name}p{part_num}'
    return f'/dev/{disk_name}{part_num}'


def _read_text(path, default=''):
    try:
        return Path(path).read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return default


def _run_cmd(cmd, timeout=60, input_text=None):
    res = subprocess.run(cmd, input=input_text, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or '').strip()[-400:]
        raise CardError(f'{cmd[0]} 执行失败：{detail}')
    return res.stdout


def parse_mounts(root=Path('/')):
    mounts = []
    text = _read_text(Path(root) / 'proc/mounts')
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 4:
            mounts.append({
                'source': parts[0],
                'target': parts[1],
                'fstype': parts[2],
                'options': parts[3].split(','),
            })
    return mounts


def _mount_for_path(path_str, mounts):
    if not path_str:
        return None
    norm = PurePosixPath(str(path_str).replace('\\', '/')).as_posix()
    best = None
    best_len = -1
    for entry in mounts:
        tgt = entry['target']
        if norm == tgt or (tgt == '/' and norm.startswith('/')) or norm.startswith(tgt.rstrip('/') + '/'):
            if len(tgt) > best_len:
                best = entry
                best_len = len(tgt)
    return best


def probe_blkid(dev_path, runner=None, blkid_bin=None):
    """Read TYPE, UUID, LABEL for a block device via blkid without modifying the device."""
    info = {'fstype': '', 'uuid': '', 'label': ''}
    exe = blkid_bin or shutil.which('blkid')
    if not exe and runner is None:
        return info
    exe = exe or 'blkid'
    run_fn = runner or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=10))
    for key, tag in (('fstype', 'TYPE'), ('uuid', 'UUID'), ('label', 'LABEL')):
        try:
            res = run_fn([exe, '-o', 'value', '-s', tag, dev_path])
            if hasattr(res, 'returncode'):
                val = res.stdout.strip() if res.returncode == 0 else ''
            else:
                val = str(res or '').strip()
            info[key] = val.splitlines()[0].strip() if val else ''
        except (OSError, subprocess.SubprocessError):
            info[key] = ''
    return info


def discover_cards(root=Path('/'), source_path=None, data_mount='/mnt/mmc', blkid_runner=None):
    """Scan /sys/block and /proc/mounts to classify external TF cards and protected internal disks."""
    root = Path(root)
    mounts = parse_mounts(root)
    mounts_by_dev = {}
    protected_disks = {}

    for m in mounts:
        src = m['source']
        if src.startswith('/dev/'):
            mounts_by_dev.setdefault(src, []).append(m)
            disk = parent_disk_name(src)
            if disk and (m['target'] in PROTECTED_MOUNTS or any(
                m['target'].startswith(p + '/') for p in ('/rom', '/overlay', '/boot', '/opt', '/usr', '/etc', '/var')
            )):
                protected_disks.setdefault(disk, f"挂载了系统路径 {m['target']}")

    if source_path:
        src_mount = _mount_for_path(source_path, mounts)
        if src_mount and src_mount['source'].startswith('/dev/'):
            src_disk = parent_disk_name(src_mount['source'])
            if src_disk:
                protected_disks[src_disk] = '当前安装程序位于此磁盘，禁止格式化'

    sys_block = root / 'sys/block'
    cards = []
    if not sys_block.is_dir():
        return cards

    for entry in sorted(sys_block.iterdir(), key=lambda p: p.name):
        name = entry.name
        if not entry.is_dir():
            continue
        if name.startswith(VIRTUAL_PREFIXES) or re.search(r'(boot\d+|rpmb)$', name):
            continue
        sectors = int(_read_text(entry / 'size', '0') or '0')
        size_bytes = sectors * SECTOR_SIZE
        if size_bytes <= 0:
            continue
        dev_type = _read_text(entry / 'device/type', '').upper()
        removable = _read_text(entry / 'removable', '0') == '1'
        readonly = _read_text(entry / 'ro', '0') == '1'
        model = _read_text(entry / 'device/name') or _read_text(entry / 'device/model') or ''

        # Determine safety classification first so we never waste blkid calls on 75+ internal eMMC partitions
        block_reason = ''
        if name in protected_disks:
            block_reason = protected_disks[name]
        elif dev_type == 'MMC':
            block_reason = '机身内置 eMMC 闪存，已锁定禁止格式化'
        elif readonly:
            block_reason = '存储卡处于硬件只读状态'
        elif size_bytes < MIN_CARD_BYTES:
            block_reason = f'容量仅 {round(size_bytes / GIB, 1)} GiB（最低需要 16 GiB）'
        elif dev_type != 'SD' and not removable:
            block_reason = '非外置可移动存储卡（未标记 SD/removable），已默认保护'

        safe_to_format = (block_reason == '')

        # Enumerate child partitions (probe blkid only for candidate external cards or mounted data_mount)
        part_entries = []
        for child in sorted(entry.iterdir(), key=lambda p: p.name):
            if child.is_dir() and child.name.startswith(name) and (child / 'partition').is_file():
                p_sectors = int(_read_text(child / 'size', '0') or '0')
                p_dev = '/dev/' + child.name
                p_mounts = mounts_by_dev.get(p_dev, [])
                p_mp = p_mounts[0]['target'] if p_mounts else ''
                p_rw = bool(p_mounts and 'rw' in p_mounts[0]['options'])
                should_probe = safe_to_format or (p_mp == data_mount)
                p_blkid = probe_blkid(p_dev, runner=blkid_runner) if should_probe else {'fstype': '', 'uuid': '', 'label': ''}
                part_entries.append({
                    'name': child.name,
                    'device': p_dev,
                    'size_bytes': p_sectors * SECTOR_SIZE,
                    'size_gib': round((p_sectors * SECTOR_SIZE) / GIB, 1),
                    'fstype': p_blkid['fstype'],
                    'uuid': p_blkid['uuid'],
                    'label': p_blkid['label'],
                    'mountpoint': p_mp,
                    'rw': p_rw,
                })

        disk_dev = '/dev/' + name
        disk_blkid = (probe_blkid(disk_dev, runner=blkid_runner)
                      if (not part_entries and safe_to_format) else {'fstype': '', 'uuid': '', 'label': ''})
        disk_mounts = mounts_by_dev.get(disk_dev, [])

        # Check current readiness / existing data
        mounted_dev = ''
        ext4_dev = ''
        has_tesla_sentry = False
        other_mountpoints = []
        all_targets = part_entries if part_entries else [{
            'name': name,
            'device': disk_dev,
            'size_bytes': size_bytes,
            'size_gib': round(size_bytes / GIB, 1),
            'fstype': disk_blkid['fstype'],
            'uuid': disk_blkid['uuid'],
            'label': disk_blkid['label'],
            'mountpoint': disk_mounts[0]['target'] if disk_mounts else '',
            'rw': bool(disk_mounts and 'rw' in disk_mounts[0]['options']),
        }]

        for item in all_targets:
            for m in mounts_by_dev.get(item['device'], []):
                if m['target'] and m['target'] != data_mount and m['target'] not in other_mountpoints:
                    other_mountpoints.append(m['target'])
            if item['mountpoint'] == data_mount and item['fstype'] == 'ext4' and item['rw']:
                mounted_dev = item['device']
                tsf_dir = root / data_mount.lstrip('/') / 'tesla-sentry'
                if tsf_dir.exists():
                    has_tesla_sentry = True
            elif not ext4_dev and item['fstype'] == 'ext4':
                ext4_dev = item['device']

        # Also recognize already-mounted data_mount via /proc/mounts even if blkid wasn't available
        if not mounted_dev:
            for item in all_targets:
                m_list = mounts_by_dev.get(item['device'], [])
                for m in m_list:
                    if m['target'] == data_mount and m['fstype'] == 'ext4' and 'rw' in m['options']:
                        mounted_dev = item['device']
                        if not item['fstype']:
                            item['fstype'] = 'ext4'
                        tsf_dir = root / data_mount.lstrip('/') / 'tesla-sentry'
                        if tsf_dir.exists():
                            has_tesla_sentry = True

        if not safe_to_format and not mounted_dev:
            status = 'protected'
        elif mounted_dev:
            status = 'mounted_ready'
        elif ext4_dev:
            status = 'mountable_ext4'
        else:
            status = 'needs_format'

        primary_fs = ''
        for item in all_targets:
            if item['fstype']:
                primary_fs = item['fstype']
                break

        cards.append({
            'name': name,
            'device': disk_dev,
            'model': model,
            'type': dev_type or ('USB' if removable else 'DISK'),
            'removable': removable,
            'readonly': readonly,
            'size_bytes': size_bytes,
            'size_gib': round(size_bytes / GIB, 1),
            'safe_to_format': safe_to_format,
            'block_reason': block_reason,
            'status': status,
            'primary_fstype': primary_fs or 'unformatted',
            'mounted_device': mounted_dev,
            'ext4_device': mounted_dev or ext4_dev,
            'other_mountpoints': other_mountpoints,
            'has_tesla_sentry': has_tesla_sentry,
            'partition_count': len(part_entries),
            'partitions': part_entries if status != 'protected' else [],
        })

    return cards


def discover_internal_storage(root=Path('/'), internal_data=INTERNAL_DATA_DEFAULT, disk_usage_fn=None):
    """Inspect F50 internal eMMC / rootfs to distinguish Storage Edition (256G) from Standard Edition (64G).

    - Always reserves INTERNAL_OS_RESERVE_GIB (8 GiB) unallocatable OS headroom on internal eMMC.
    - Standard 64G F50 (~31.6 GiB rootfs < 64 GiB) is strictly ineligible for internal or dual-storage video modes.
    """
    root = Path(root)
    mounts = parse_mounts(root)
    root_mount = next((m for m in mounts if m['target'] == '/'), None)
    fstype = root_mount['fstype'] if root_mount else ''
    root_src = root_mount['source'] if root_mount else ''
    rw_ok = (not root_mount) or ('rw' in root_mount['options'])
    fs_ok = (not fstype) or (fstype in ('ext4', 'f2fs', 'btrfs', 'xfs'))

    emmc_bytes = 0
    emmc_model = ''
    emmc_dir = root / 'sys/block/mmcblk0'
    if emmc_dir.is_dir():
        try:
            emmc_bytes = int(_read_text(emmc_dir / 'size', '0') or '0') * SECTOR_SIZE
        except ValueError:
            emmc_bytes = 0
        emmc_model = _read_text(emmc_dir / 'device/name') or _read_text(emmc_dir / 'device/model') or ''

    usage_fn = disk_usage_fn or shutil.disk_usage
    try:
        usage = usage_fn(root)
        total_bytes = int(usage.total)
        free_bytes = int(usage.free)
    except OSError:
        total_bytes = free_bytes = 0

    os_reserve_gib = INTERNAL_OS_RESERVE_GIB
    allocatable_bytes = max(0, free_bytes - os_reserve_gib * GIB)
    total_gib = round(total_bytes / GIB, 1)
    free_gib = round(free_bytes / GIB, 1)
    allocatable_gib = allocatable_bytes // GIB
    emmc_gib = round(emmc_bytes / GIB, 1) if emmc_bytes else 0.0

    is_storage_edition = total_bytes >= INTERNAL_STORAGE_MIN_TOTAL_GIB * GIB
    eligible = bool(is_storage_edition and rw_ok and fs_ok and allocatable_gib >= INTERNAL_STORAGE_MIN_ALLOCATABLE_GIB)
    if not is_storage_edition:
        edition = 'standard'
        edition_label = 'F50 普通版（程序安装于机身，不支持机身录像或双存储模式）'
        reason = (f'检测到机身根分区总容量 {total_gib} GiB（低于存储版 {INTERNAL_STORAGE_MIN_TOTAL_GIB} GiB 门槛），'
                  '普通版机身仅安装程序与配置，不支持机身存储或双存储模式，请使用外置 TF 卡。')
    elif not (rw_ok and fs_ok):
        edition = 'storage'
        edition_label = 'F50 存储版（机身根分区不可读写）'
        reason = f'机身根分区文件系统（{fstype or "未知"}）未以可读写 ext4 挂载，暂不可用于录像存储。'
    elif not eligible:
        edition = 'storage'
        edition_label = 'F50 存储版（机身剩余空间不足）'
        reason = (f'机身剩余 {free_gib} GiB，扣留 {os_reserve_gib} GiB 系统保留后仅剩 {allocatable_gib} GiB'
                  f'（至少需要 {INTERNAL_STORAGE_MIN_ALLOCATABLE_GIB} GiB）。')
    else:
        edition = 'storage'
        edition_label = 'F50 存储版（支持仅机身存储或双存储按功能分工）'
        reason = ''

    data_path = root / internal_data.lstrip('/')
    allocation = recommend_allocation(allocatable_bytes, total_bytes, os_reserve_gib=os_reserve_gib) if eligible else None
    return {
        'edition': edition,
        'edition_label': edition_label,
        'is_storage_edition': is_storage_edition,
        'eligible': eligible,
        'reason': reason,
        'data_dir': internal_data,
        'device': root_src,
        'fstype': fstype or 'ext4',
        'emmc_gib': emmc_gib,
        'emmc_model': emmc_model,
        'total_bytes': total_bytes,
        'free_bytes': free_bytes,
        'total_gib': total_gib,
        'free_gib': free_gib,
        'os_reserve_gib': os_reserve_gib,
        'allocatable_bytes': allocatable_bytes,
        'allocatable_gib': allocatable_gib,
        'has_existing_data': data_path.exists(),
        'allocation': allocation,
    }


def recommend_allocation(usable_bytes, total_bytes=None, free_target_gib=0, cache_gib=None, os_reserve_gib=0):
    """Compute validated balanced / drive_first / sentry_first presets for a given usable disk space."""
    usable_bytes = int(usable_bytes)
    total_bytes = int(total_bytes if total_bytes is not None else usable_bytes)
    cache_gb = storage_allocation.CACHE_GIB if cache_gib is None else max(0, int(cache_gib))
    free_target_gb = max(0, int(free_target_gib))
    free_min_gb = min(4, free_target_gb)
    overhead = cache_gb + free_target_gb
    usable_gib = usable_bytes // GIB
    pool = usable_gib - overhead
    if pool < 16:
        return {
            'compatible': False,
            'reason': f'数据盘可用空间仅 {usable_gib} GiB，至少需要 {overhead + 16} GiB',
            'usable_gib': usable_gib,
            'total_gib': round(total_bytes / GIB, 1),
            'overhead_gib': overhead,
            'os_reserve_gib': max(0, int(os_reserve_gib)),
            'presets': {},
        }

    def clamp_preset(usb_gb, archive_gb, drive_gb=None):
        usb_gb = max(1, min(storage_allocation.MAX_USB_GIB, int(usb_gb)))
        max_archive = max(1, pool - usb_gb)
        archive_gb = max(1, min(4096, min(int(archive_gb), max_archive)))
        drive_gb = archive_gb if drive_gb is None else max(1, min(archive_gb, int(drive_gb)))
        values = dict(archive_gib=archive_gb, drive_gib=drive_gb,
                      free_min_gib=free_min_gb, free_target_gib=free_target_gb)
        storage_allocation.validate_values(values, usb_gb)
        req = storage_allocation.required_bytes(values, usb_gb, cache_gib=cache_gb)
        if req > usable_bytes:
            raise ValueError('preset exceeds usable capacity')
        return {
            'size_gb': usb_gb,
            'archive_gb': archive_gb,
            'drive_gb': drive_gb,
            'free_min_gb': free_min_gb,
            'free_target_gb': free_target_gb,
            'cache_gb': cache_gb,
            'os_reserve_gb': max(0, int(os_reserve_gib)),
            'required_gb': req // GIB,
            'unallocated_gb': max(0, usable_gib - (req // GIB)),
        }

    # Balanced preset scaled cleanly to real disk capacities (32G / 64G / 128G / 256G / 512G+)
    if pool >= 360:  # 512G+
        bal_usb = 96
        bal_arch = pool - bal_usb
    elif pool >= 180:  # 256G
        bal_usb = 64
        bal_arch = pool - bal_usb
    elif pool >= 98:  # 128G
        bal_usb = 64
        bal_arch = pool - bal_usb
    elif pool >= 36:  # 64G
        bal_usb = min(24, pool // 2)
        bal_arch = pool - bal_usb
    else:  # 16G-32G
        bal_usb = max(1, pool // 2)
        bal_arch = max(1, pool - bal_usb)

    drv_usb = min(32, bal_usb) if pool < 180 else 64
    drv_arch = max(1, pool - drv_usb)

    sen_usb = min(storage_allocation.MAX_USB_GIB, max(bal_usb, min(128, pool // 2)))
    sen_arch = max(1, pool - sen_usb)

    balanced = clamp_preset(bal_usb, bal_arch)
    return {
        'compatible': True,
        'usable_gib': usable_gib,
        'total_gib': round(total_bytes / GIB, 1),
        'overhead_gib': overhead,
        'os_reserve_gib': max(0, int(os_reserve_gib)),
        'recommended': balanced,
        'presets': {
            'balanced': balanced,
            'drive_first': clamp_preset(drv_usb, drv_arch),
            'sentry_first': clamp_preset(sen_usb, sen_arch),
        },
    }


def recommend_hybrid_allocation(internal_allocatable_bytes, card_free_bytes, roles,
                                free_target_gib=0, internal_total_bytes=None, card_total_bytes=None):
    """Compute validated dual-pool quotas for F50 Storage Edition hybrid mode.

    - internal_allocatable_bytes MUST already exclude INTERNAL_OS_RESERVE_GIB (8 GiB).
    - card_free_bytes has 0 OS reserve restriction.
    """
    mode, norm_roles = storage_allocation.normalize_storage_layout('hybrid', roles)
    if mode == 'internal':
        return recommend_allocation(internal_allocatable_bytes, internal_total_bytes,
                                    free_target_gib=free_target_gib, os_reserve_gib=INTERNAL_OS_RESERVE_GIB)
    if mode == 'card':
        return recommend_allocation(card_free_bytes, card_total_bytes,
                                    free_target_gib=free_target_gib, os_reserve_gib=0)

    cap = {
        'internal': max(0, int(internal_allocatable_bytes)) // GIB,
        'card': max(0, int(card_free_bytes)) // GIB,
    }
    totals = {
        'internal': round(int(internal_total_bytes or internal_allocatable_bytes) / GIB, 1),
        'card': round(int(card_total_bytes or card_free_bytes) / GIB, 1),
    }
    cache_gb = storage_allocation.CACHE_GIB
    free_target_gb = max(0, int(free_target_gib))
    free_min_gb = min(4, free_target_gb)
    pools_meta = {}
    for pname in ('internal', 'card'):
        pools_meta[pname] = {
            'usable_gib': cap[pname],
            'total_gib': totals[pname],
            'os_reserve_gib': INTERNAL_OS_RESERVE_GIB if pname == 'internal' else 0,
            'cache_gb': cache_gb if norm_roles['cache'] == pname else 0,
            'free_target_gb': free_target_gb if norm_roles['archive'] == pname else 0,
            'roles': [k for k in storage_allocation.ROLE_KEYS if norm_roles[k] == pname],
        }

    # Check cache-only pool if cache sits alone on a disk
    cache_pool = norm_roles['cache']
    if cache_pool != norm_roles['img'] and cache_pool != norm_roles['archive'] and cap[cache_pool] < max(1, cache_gb):
        return {
            'compatible': False,
            'reason': f'{"机身内部存储" if cache_pool == "internal" else "外置 TF 卡"}可用仅 {cap[cache_pool]} GiB，不足以承载转码缓存目录',
            'roles': norm_roles,
            'pools': pools_meta,
            'presets': {},
        }

    img_pool = norm_roles['img']
    arc_pool = norm_roles['archive']
    if img_pool == arc_pool:
        # Both USB and Archive on the same disk; only cache is offloaded to the other disk
        shared_cap = cap[img_pool]
        single = recommend_allocation(shared_cap * GIB, totals[img_pool] * GIB,
                                      free_target_gib=free_target_gb, cache_gib=0,
                                      os_reserve_gib=pools_meta[img_pool]['os_reserve_gib'])
        return {
            **single,
            'mode': 'hybrid',
            'split_img_archive': False,
            'roles': norm_roles,
            'pools': pools_meta,
        }

    # USB image and Archive are on DIFFERENT disks (independent budgets!)
    max_usb = min(storage_allocation.MAX_USB_GIB, cap[img_pool] - pools_meta[img_pool]['cache_gb'])
    max_arch = cap[arc_pool] - pools_meta[arc_pool]['cache_gb'] - free_target_gb
    if max_usb < 1:
        label = '机身内部存储' if img_pool == 'internal' else '外置 TF 卡'
        return {
            'compatible': False,
            'reason': f'{label}可用空间不足以分配车机虚拟 U 盘（当前可用 {cap[img_pool]} GiB）',
            'roles': norm_roles,
            'pools': pools_meta,
            'presets': {},
        }
    if max_arch < 1:
        label = '机身内部存储' if arc_pool == 'internal' else '外置 TF 卡'
        return {
            'compatible': False,
            'reason': f'{label}可用空间不足以分配归档区（当前可用 {cap[arc_pool]} GiB）',
            'roles': norm_roles,
            'pools': pools_meta,
            'presets': {},
        }

    def build_split_preset(usb_gb, drv_ratio=1.0):
        usb_gb = max(1, min(max_usb, int(usb_gb)))
        arch_gb = max(1, min(4096, max_arch))
        drv_gb = arch_gb
        vals = dict(archive_gib=arch_gb, drive_gib=drv_gb,
                    free_min_gib=free_min_gb, free_target_gib=free_target_gb)
        storage_allocation.validate_values(vals, usb_gb)
        return {
            'size_gb': usb_gb,
            'archive_gb': arch_gb,
            'drive_gb': drv_gb,
            'free_min_gb': free_min_gb,
            'free_target_gb': free_target_gb,
            'cache_gb': cache_gb,
            'max_usb_gb': max_usb,
            'max_archive_gb': max_arch,
        }

    default_usb = 64 if max_usb >= 64 else (32 if max_usb >= 32 else max_usb)
    large_usb = 96 if max_usb >= 96 else default_usb
    balanced = build_split_preset(default_usb, 0.50)
    return {
        'compatible': True,
        'mode': 'hybrid',
        'split_img_archive': True,
        'roles': norm_roles,
        'pools': pools_meta,
        'usable_gib': cap[arc_pool],
        'total_gib': totals[arc_pool],
        'overhead_gib': pools_meta[arc_pool]['cache_gb'] + free_target_gb,
        'os_reserve_gib': INTERNAL_OS_RESERVE_GIB,
        'max_usb_gb': max_usb,
        'max_archive_gb': max_arch,
        'recommended': balanced,
        'presets': {
            'balanced': balanced,
            'drive_first': build_split_preset(default_usb, 0.80),
            'sentry_first': build_split_preset(large_usb, 0.25),
        },
    }


def build_single_mbr(total_sectors, start_sector=ALIGN_SECTORS):
    """Build a standard 512-byte MBR with one aligned Linux (0x83) primary partition."""
    if total_sectors <= start_sector + 2048:
        raise CardError('磁盘总扇区数过小，无法创建分区表')
    count = min(total_sectors - start_sector, 0xFFFFFFFF)
    mbr = bytearray(512)
    # Disk signature
    mbr[440:444] = b'TSF1'
    # Partition 1 entry at offset 446 (16 bytes):
    # status=0x00, CHS start=FE FF FF, type=0x83 (Linux), CHS end=FE FF FF, LBA start, LBA count
    entry = struct.pack('<B3sB3sII', 0x00, b'\xfe\xff\xff', 0x83, b'\xfe\xff\xff', start_sector, count)
    mbr[446:462] = entry
    mbr[510:512] = b'\x55\xaa'
    return bytes(mbr)


def _write_mbr_python(disk_dev, total_sectors):
    mbr = build_single_mbr(total_sectors)
    # Zero sectors 1..7 right after MBR (bytes 512..4096) to wipe any stale superfloppy
    # ext4/FAT superblock (e.g. whole-disk ext4 superblock at byte offset 1024) before sector 2048.
    header_wipe = mbr + bytes(4096 - len(mbr))
    fd = os.open(disk_dev, os.O_RDWR | getattr(os, 'O_BINARY', 0))
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, header_wipe)
        os.fsync(fd)
        if fcntl is not None:
            try:
                fcntl.ioctl(fd, BLKRRPART)
            except OSError:
                pass
    finally:
        os.close(fd)


def _validate_data_mount(data_mount):
    if (not re.fullmatch(r'/[A-Za-z0-9_./-]+', data_mount) or
            '..' in PurePosixPath(data_mount).parts or
            str(PurePosixPath(data_mount)) != data_mount or
            data_mount in PROTECTED_MOUNTS or data_mount in ('/tmp', '/root')):
        raise CardError('数据盘挂载点必须是独立路径（例如 /mnt/mmc）')


class Mke2fsProgressParser:
    """Parse live mke2fs/mkfs.ext4 PTY output (including backspace-overwritten counters)."""

    _PHASES = (
        ('Discarding device blocks:', 'discard', '擦除旧数据块', '块'),
        ('Allocating group tables:', 'alloc', '分配块组表', '组'),
        ('Writing inode tables:', 'inode', '写入索引节点表', '组'),
        ('Creating journal', 'journal', '创建文件系统日志', ''),
        ('Writing superblocks and filesystem accounting information:', 'superblock', '写入超级块', '组'),
    )

    def __init__(self):
        self._buf = []
        self._cursor = 0
        self.saw_discard = False
        self.percent = 8
        self.stage = '格式化 ext4'
        self.detail = ''
        self.lines = []

    def _range_for(self, key):
        if self.saw_discard:
            return {
                'discard': (8, 62),
                'alloc': (62, 68),
                'inode': (68, 84),
                'journal': (84, 90),
                'superblock': (90, 95),
            }[key]
        return {
            'alloc': (10, 22),
            'inode': (22, 68),
            'journal': (68, 82),
            'superblock': (82, 95),
        }[key]

    def _inspect_line(self, line):
        text = line.strip()
        if not text:
            return None
        for prefix, key, label, unit in self._PHASES:
            if not text.startswith(prefix):
                continue
            if key == 'discard':
                self.saw_discard = True
            rest = text[len(prefix):].strip()
            lo, hi = self._range_for(key)
            if key == 'journal':
                m_blk = re.search(r'\((\d+)\s+blocks\)', rest)
                if re.search(r'\bdone\b', rest):
                    frac = 1.0
                    detail = f'{int(m_blk.group(1)):,} 块已完成' if m_blk else '已完成'
                else:
                    frac = 0.25
                    detail = f'{int(m_blk.group(1)):,} 块' if m_blk else '写入中'
            else:
                m_cnt = re.search(r'(\d+)\s*/\s*(\d+)', rest)
                if re.search(r'\bdone\b', rest):
                    frac = 1.0
                    detail = '已完成'
                elif m_cnt:
                    cur, tot = int(m_cnt.group(1)), int(m_cnt.group(2))
                    frac = min(1.0, max(0.0, cur / tot)) if tot > 0 else 0.0
                    detail = f'{cur:,} / {tot:,} {unit}'.strip()
                else:
                    return None
            pct = max(self.percent, min(95, int(round(lo + (hi - lo) * frac))))
            changed = (pct != self.percent or label != self.stage or detail != self.detail)
            self.percent = pct
            self.stage = label
            self.detail = detail
            if changed:
                return {'percent': self.percent, 'stage': self.stage, 'detail': self.detail, 'phase': key}
            return None
        return None

    def feed(self, text):
        events = []
        prev_bs = False
        for ch in text:
            if ch == '\n':
                line = ''.join(self._buf).rstrip()
                if line.strip():
                    self.lines.append(line.strip())
                ev = self._inspect_line(line)
                if ev:
                    events.append(ev)
                self._buf = []
                self._cursor = 0
                prev_bs = False
            elif ch == '\r':
                if self._buf:
                    ev = self._inspect_line(''.join(self._buf))
                    if ev:
                        events.append(ev)
                self._cursor = 0
                prev_bs = False
            elif ch == '\x08':
                if not prev_bs and self._buf:
                    ev = self._inspect_line(''.join(self._buf))
                    if ev:
                        events.append(ev)
                if self._cursor > 0:
                    self._cursor -= 1
                prev_bs = True
            else:
                if self._cursor < len(self._buf):
                    self._buf[self._cursor] = ch
                else:
                    self._buf.append(ch)
                self._cursor += 1
                prev_bs = False
        if self._buf:
            ev = self._inspect_line(''.join(self._buf))
            if ev:
                events.append(ev)
        return events


def _run_mkfs_with_progress(mkfs_cmd, progress_cb=None, timeout=300):
    """Run mkfs.ext4 attached to a PTY so mke2fs streams real numeric progress counters."""
    if pty is None:
        return _run_cmd(mkfs_cmd, timeout=timeout)
    master, slave = pty.openpty()
    parser = Mke2fsProgressParser()
    proc = None
    deadline = time.monotonic() + timeout
    try:
        proc = subprocess.Popen(
            mkfs_cmd, stdin=slave, stdout=slave, stderr=slave, close_fds=True,
        )
        os.close(slave)
        slave = -1
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                proc.kill()
                raise CardError('格式化超时，请检查 TF 卡状态后重试')
            r, _, _ = select.select([master], [], [], min(0.25, rem))
            if r:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                for ev in parser.feed(chunk.decode('utf-8', 'replace')):
                    if progress_cb:
                        progress_cb(ev)
            elif proc.poll() is not None:
                break
        rc = proc.wait(timeout=max(1.0, deadline - time.monotonic()))
    except OSError as exc:
        raise CardError(f'无法执行 {mkfs_cmd[0]}：{exc}') from exc
    finally:
        if slave >= 0:
            try:
                os.close(slave)
            except OSError:
                pass
        try:
            os.close(master)
        except OSError:
            pass
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
    if rc != 0:
        tail = parser.lines[-1] if parser.lines else f'退出码 {rc}'
        raise CardError(f'{mkfs_cmd[0]} 执行失败：{tail}')
    return '\n'.join(parser.lines)


def mount_existing_ext4(dev_path, data_mount='/mnt/mmc', root=Path('/'), runner=None, blkid_runner=None):
    """Mount an existing ext4 partition read-write at data_mount without formatting."""
    _validate_data_mount(data_mount)
    if not dev_path or not re.fullmatch(r'/dev/[A-Za-z0-9_/-]+', dev_path):
        raise CardError(f'无效的块设备路径：{dev_path}')
    dev_name = PurePosixPath(dev_path).name
    if dev_name.startswith(VIRTUAL_PREFIXES):
        raise CardError(f'不支持将循环镜像或虚拟块设备（{dev_path}）作为数据盘，请选择外置物理 TF 卡分区')
    root = Path(root)
    run_fn = runner or _run_cmd
    mounts = parse_mounts(root)
    for m in mounts:
        if m['target'] == data_mount:
            if m['source'] == dev_path and m['fstype'] == 'ext4' and 'rw' in m['options']:
                info = probe_blkid(dev_path, runner=blkid_runner)
                usage = shutil.disk_usage(root / data_mount.lstrip('/'))
                return {
                    'device': dev_path,
                    'mountpoint': data_mount,
                    'uuid': info['uuid'],
                    'already_mounted': True,
                    'has_tesla_sentry': (root / data_mount.lstrip('/') / 'tesla-sentry').exists(),
                    'total_bytes': usage.total,
                    'free_bytes': usage.free,
                    'allocation': recommend_allocation(usage.free, usage.total),
                }
            raise CardError(f'{data_mount} 已被 {m["source"]} ({m["fstype"]}) 占用')

    info = probe_blkid(dev_path, runner=blkid_runner)
    if info['fstype'] != 'ext4':
        raise CardError(f'{dev_path} 文件系统为 {info["fstype"] or "未知"}，不是 ext4；如需初始化请使用格式化流程')

    target_dir = root / data_mount.lstrip('/')
    target_dir.mkdir(parents=True, exist_ok=True)
    mount_bin = shutil.which('mount') or 'mount'
    try:
        run_fn([mount_bin, '-t', 'ext4', '-o', 'noatime', dev_path, data_mount], timeout=30)
    except CardError:
        run_fn([mount_bin, '-t', 'ext4', dev_path, data_mount], timeout=30)
    usage = shutil.disk_usage(target_dir)
    return {
        'device': dev_path,
        'mountpoint': data_mount,
        'uuid': info['uuid'],
        'already_mounted': False,
        'has_tesla_sentry': (target_dir / 'tesla-sentry').exists(),
        'total_bytes': usage.total,
        'free_bytes': usage.free,
        'allocation': recommend_allocation(usage.free, usage.total),
    }


def format_card_ext4(disk_name, confirm_token, data_mount='/mnt/mmc', root=Path('/'),
                     source_path=None, runner=None, blkid_runner=None, log_cb=None, progress_cb=None):
    """Safely partition (single MBR ext4 partition), format (-m 1), and mount an external TF card."""
    _validate_data_mount(data_mount)
    if not disk_name or not re.fullmatch(r'[A-Za-z0-9_-]+', disk_name):
        raise CardError(f'无效的磁盘名称：{disk_name}')
    if confirm_token != disk_name:
        raise CardError(f'二次确认不匹配：请输入完整设备名 {disk_name} 确认清空并格式化')

    root = Path(root)
    log = log_cb or (lambda msg: None)
    report = progress_cb or (lambda ev: None)
    run_fn = runner or _run_cmd

    # Re-scan live and strictly enforce every guardrail right before destructive writes
    cards = discover_cards(root=root, source_path=source_path, data_mount=data_mount, blkid_runner=blkid_runner)
    target = next((c for c in cards if c['name'] == disk_name), None)
    if not target:
        raise CardError(f'未检测到磁盘 {disk_name}')
    if not target['safe_to_format']:
        raise CardError(f'安全护栏拒绝格式化 {disk_name}：{target["block_reason"]}')

    # Ensure mkfs.ext4 is available before wiping partition table
    mkfs = shutil.which('mkfs.ext4') or shutil.which('mke2fs')
    if not mkfs and runner is None:
        raise CardError('缺少格式化工具 mkfs.ext4（请先安装 e2fsprogs：apk add e2fsprogs 或 opkg install e2fsprogs）')
    mkfs = mkfs or 'mkfs.ext4'

    # Unmount any currently mounted partitions belonging to this external card
    mounts = parse_mounts(root)
    umount_bin = shutil.which('umount') or 'umount'
    for m in mounts:
        if m['source'].startswith('/dev/') and parent_disk_name(m['source']) == disk_name:
            if m['target'] in PROTECTED_MOUNTS:
                raise CardError(f'拒绝卸载受保护的系统挂载点：{m["target"]}')
            report({'percent': 2, 'stage': '卸载旧挂载', 'detail': m['target'], 'phase': 'unmount'})
            log(f'卸载旧挂载：{m["source"]} ({m["target"]})')
            run_fn([umount_bin, m['target']], timeout=30)

    disk_dev = '/dev/' + disk_name
    part_dev = partition_node(disk_name, 1)

    report({'percent': 5, 'stage': '创建分区表', 'detail': disk_dev, 'phase': 'partition'})
    log(f'正在为 {disk_dev} 创建 MBR 单分区表...')
    sfdisk = shutil.which('sfdisk')
    if sfdisk and runner is None:
        run_fn([sfdisk, '--wipe', 'always', '--wipe-partitions', 'always', disk_dev],
               timeout=30, input_text='label: dos\n2048,,83\n')
    elif runner is not None:
        run_fn(['sfdisk', disk_dev], timeout=30, input_text='label: dos\n2048,,83\n')
    else:
        total_sectors = target['size_bytes'] // SECTOR_SIZE
        _write_mbr_python(disk_dev, total_sectors)
        partprobe = shutil.which('partprobe') or shutil.which('blockdev')
        if partprobe:
            try:
                if Path(partprobe).name == 'blockdev':
                    run_fn([partprobe, '--rereadpt', disk_dev], timeout=15)
                else:
                    run_fn([partprobe, disk_dev], timeout=15)
            except CardError:
                pass

    # Wait for kernel to expose partition node (on real Linux)
    if runner is None:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if os.path.exists(part_dev):
                break
            time.sleep(0.25)
        if not os.path.exists(part_dev):
            raise CardError(f'分区表已写入但未出现 {part_dev}，请拔插 TF 卡或重启后重试')

    report({'percent': 8, 'stage': '格式化 ext4', 'detail': part_dev, 'phase': 'mkfs'})
    log(f'正在将 {part_dev} 格式化为 ext4（卷标 TSF_DATA，保留块 1%）...')
    mkfs_cmd = [mkfs, '-F', '-m', '1', '-E', 'nodiscard', '-L', 'TSF_DATA', part_dev]
    if Path(mkfs).name == 'mke2fs':
        mkfs_cmd = [mkfs, '-t', 'ext4', '-F', '-m', '1', '-E', 'nodiscard', '-L', 'TSF_DATA', part_dev]
    if runner is None and progress_cb is not None and pty is not None:
        _run_mkfs_with_progress(mkfs_cmd, progress_cb=progress_cb, timeout=300)
    else:
        run_fn(mkfs_cmd, timeout=300)

    target_dir = root / data_mount.lstrip('/')
    target_dir.mkdir(parents=True, exist_ok=True)
    report({'percent': 96, 'stage': '挂载数据盘', 'detail': data_mount, 'phase': 'mount'})
    log(f'正在挂载 {part_dev} -> {data_mount} (ext4, noatime)...')
    run_fn([shutil.which('mount') or 'mount', '-t', 'ext4', '-o', 'noatime', part_dev, data_mount], timeout=30)

    info = probe_blkid(part_dev, runner=blkid_runner)
    usage = shutil.disk_usage(target_dir)
    report({'percent': 100, 'stage': '格式化完成', 'detail': f'可用 {usage.free // GIB} GiB', 'phase': 'done'})
    log(f'TF 卡初始化完成：{part_dev}（UUID={info["uuid"] or "待读取"}，可用 {usage.free // GIB} GiB）')
    return {
        'disk': disk_name,
        'device': part_dev,
        'mountpoint': data_mount,
        'uuid': info['uuid'],
        'label': info['label'] or 'TSF_DATA',
        'total_bytes': usage.total,
        'free_bytes': usage.free,
        'allocation': recommend_allocation(usage.free, usage.total),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--scan', action='store_true', help='扫描物理磁盘与候选外置 TF 卡')
    action.add_argument('--mount', metavar='DEV', help='挂载已有 ext4 分区到数据盘挂载点')
    action.add_argument('--format', metavar='DISK', help='将外置 TF 卡分区并格式化为 ext4 并挂载（需 --confirm）')
    action.add_argument('--recommend-mount', metavar='PATH', help='按已挂载数据盘容量计算推荐存储配额')
    parser.add_argument('--confirm', default='', help='与 --format 配合，须精确等于目标磁盘名（如 mmcblk1）')
    parser.add_argument('--data-mount', default='/mnt/mmc', help='数据盘挂载点（默认 /mnt/mmc）')
    parser.add_argument('--source-path', default='', help='安装程序所在路径（用于防自毁保护）')
    parser.add_argument('--json', action='store_true', help='以 JSON 格式输出')
    args = parser.parse_args(argv)

    try:
        if args.scan:
            result = discover_cards(source_path=args.source_path or None, data_mount=args.data_mount)
            if args.json:
                print(json.dumps({'ok': True, 'cards': result}, ensure_ascii=False, indent=2))
            else:
                if not result:
                    print('未检测到物理块设备。')
                for c in result:
                    tag = '可初始化' if c['safe_to_format'] else f'已保护({c["block_reason"]})'
                    print(f'{c["device"]}  {c["size_gib"]} GiB  type={c["type"]}  fs={c["primary_fstype"]}  status={c["status"]}  [{tag}]')
        elif args.recommend_mount:
            usage = shutil.disk_usage(args.recommend_mount)
            rec = recommend_allocation(usage.free, usage.total)
            print(json.dumps({'ok': True, **rec}, ensure_ascii=False, indent=2))
        elif args.mount:
            res = mount_existing_ext4(args.mount, data_mount=args.data_mount)
            print(json.dumps({'ok': True, **res}, ensure_ascii=False, indent=2))
        elif args.format:
            res = format_card_ext4(
                args.format, args.confirm,
                data_mount=args.data_mount,
                source_path=args.source_path or None,
                log_cb=(None if args.json else lambda m: print(f'[prepare-card] {m}')),
            )
            print(json.dumps({'ok': True, **res}, ensure_ascii=False, indent=2))
        return 0
    except (CardError, OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        else:
            print(f'错误：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
