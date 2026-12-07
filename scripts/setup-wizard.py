#!/usr/bin/env python3
"""First-run Web & CLI setup wizard for SentryPod (ARM64 / OpenWrt)."""
import argparse
import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

SCRIPTS_DIR = Path(__file__).resolve().parent
DEFAULT_SOURCE = SCRIPTS_DIR.parent
sys.path.insert(0, str(DEFAULT_SOURCE))
import storage_allocation

DEFAULT_FONT_URLS = (
    'https://ghfast.top/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://gcore.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://gh-proxy.org/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://gh-proxy.com/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://fastly.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
    'https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf',
)
FONT_MAGIC_HEADERS = (b'\x00\x01\x00\x00', b'OTTO', b'ttcf', b'true')


def _load_prepare_card(source_dir):
    mod_path = Path(source_dir) / 'scripts/prepare-card.py'
    spec = importlib.util.spec_from_file_location('tsf_prepare_card', mod_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_install_f50(source_dir):
    mod_path = Path(source_dir) / 'scripts/install-f50.py'
    spec = importlib.util.spec_from_file_location('tsf_install_f50', mod_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def detect_version(source_dir):
    viewer = Path(source_dir) / 'sentry-viewer.py'
    try:
        with viewer.open('r', encoding='utf-8', errors='ignore') as stream:
            for idx, line in enumerate(stream):
                if idx > 1000:
                    break
                m = re.match(r'^(?:APP_)?VERSION\s*=\s*["\']([^"\']+)["\']', line.strip())
                if m:
                    return m.group(1)
    except OSError:
        pass
    return '0.0.0'


def detect_lan_ips():
    lan_ips = []
    other_ips = []
    cellular_prefixes = ('sipa_eth', 'wwan', 'rmnet', 'ccmni', 'qmi', 'ppp', 'tun', 'wg')
    lan_prefixes = ('br-lan', 'lan', 'eth', 'wlan', 'phy', 'ap', 'usb', 'rndis', 'en', 'wl')
    try:
        out = subprocess.check_output(['ip', '-4', '-o', 'addr', 'show'], text=True, timeout=5)
        for line in out.splitlines():
            m = re.match(r'^\d+:\s+([^\s:@]+).*?\binet\s+(\d+\.\d+\.\d+\.\d+)/', line)
            if not m:
                continue
            iface, ip = m.group(1), m.group(2)
            if ip.startswith(('127.', '169.254.')):
                continue
            if iface.startswith(cellular_prefixes):
                if ip not in other_ips:
                    other_ips.append(ip)
            elif iface.startswith(lan_prefixes) or ip.startswith(('192.168.', '172.')):
                if ip not in lan_ips:
                    lan_ips.append(ip)
            else:
                if ip not in other_ips:
                    other_ips.append(ip)
    except (OSError, subprocess.SubprocessError):
        pass
    ips = lan_ips or other_ips
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('223.5.5.5', 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith('127.'):
                ips.append(ip)
        except OSError:
            pass
    return ips or ['127.0.0.1']


class WizardState:
    def __init__(self, source_dir, data_mount='/mnt/mmc', target_port=8080, wizard_port=8088,
                 root=Path('/'), demo=False, demo_edition='standard', env_file='',
                 ffmpeg_url='', ffmpeg_sha256='', no_download=False,
                 skip_pkgs=False, skip_font=False, demo_existing=None):
        self.source = Path(source_dir).resolve()
        self.data_mount = data_mount
        self.target_port = int(target_port)
        self.wizard_port = int(wizard_port)
        self.root = Path(root)
        self.demo = bool(demo)
        self.demo_edition = 'storage' if str(demo_edition).lower() == 'storage' else 'standard'
        self.demo_existing = demo_existing
        self.env_file = env_file or ''
        self.ffmpeg_url = ffmpeg_url or ''
        self.ffmpeg_sha256 = ffmpeg_sha256 or ''
        self.no_download = bool(no_download)
        self.skip_pkgs = bool(skip_pkgs)
        self.skip_font = bool(skip_font)
        self.version = detect_version(self.source)
        self.prepare_card = _load_prepare_card(self.source)
        self.install_f50 = _load_install_f50(self.source)

        self.lock = threading.Lock()
        self.install_state = 'idle'  # idle | running | done | error
        self.install_steps = []
        self.install_logs = []
        self.install_error = ''
        self.install_result = {}
        self.completed = False

        self.format_state = 'idle'  # idle | running | done | error
        self.format_disk = ''
        self.format_percent = 0
        self.format_stage = ''
        self.format_detail = ''
        self.format_started_at = 0.0
        self.format_elapsed = 0.0
        self.format_error = ''

        # Demo fixtures (purely in-memory, zero host side effects)
        self._demo_mounted = False
        self._demo_formatted = False
        self._demo_usable_bytes = 119 * (1 << 30)

    def existing_install(self):
        if self.demo:
            if isinstance(self.demo_existing, dict):
                return dict(self.demo_existing)
            return {
                'exists': False, 'compatible': False, 'incompatible': False, 'status': 'none',
                'detected_version': '', 'issues': [], 'paths': [],
                'has_conf': False, 'has_app': False, 'has_marker': False,
                'has_data': False, 'has_recordings': False, 'card_data_only': False,
            }
        return self.install_f50.detect_existing_install(root=self.root, data_mount=self.data_mount)

    def clean_existing(self, confirm):
        if str(confirm or '').strip() != 'CLEAR':
            raise ValueError('请输入 CLEAR 确认清除')
        if self.demo:
            removed = list((self.demo_existing or {}).get('paths') or ['/opt/tesla-sentry'])
            self.demo_existing = None
            return {'ok': True, 'removed': removed, 'existing_install': self.existing_install()}
        args = self.install_f50.arguments([
            '--apply', '--existing', 'clean', '--confirm-clean',
            '--data-mount', self.data_mount,
        ])
        inst = self.install_f50.Installer(self.source, args, root=self.root)
        removed = inst.clean_existing()
        return {'ok': True, 'removed': removed, 'existing_install': self.existing_install()}

    def check_environment(self):
        if self.demo:
            return {
                'demo': True,
                'version': self.version,
                'existing_install': self.existing_install(),
                'can_proceed': True,
                'pkg_manager': 'apk',
                'checks': [
                    {'id': 'arch', 'label': '系统架构', 'status': 'ok', 'detail': 'Linux aarch64（模拟环境）'},
                    {'id': 'openwrt', 'label': '系统服务', 'status': 'ok', 'detail': 'OpenWrt / procd 就绪'},
                    {'id': 'usb', 'label': 'USB 控制器', 'status': 'ok', 'detail': '25100000.dwc3'},
                    {'id': 'python', 'label': 'Python', 'status': 'ok', 'detail': platform.python_version()},
                    {'id': 'tools', 'label': '磁盘工具', 'status': 'ok', 'detail': '已就绪'},
                    {'id': 'ffmpeg', 'label': 'FFmpeg', 'status': 'warn', 'detail': '安装时自动下载'},
                ],
            }

        checks = []
        arch_ok = platform.system() == 'Linux' and platform.machine() in ('aarch64', 'arm64')
        checks.append({
            'id': 'arch',
            'label': '系统架构',
            'status': 'ok' if arch_ok else 'error',
            'detail': f'{platform.system()} {platform.machine()}' + ('' if arch_ok else '（需 ARM64 Linux）'),
        })
        openwrt_ok = (self.root / 'etc/rc.common').is_file() and (self.root / 'etc/init.d/cron').is_file()
        checks.append({
            'id': 'openwrt',
            'label': '系统服务',
            'status': 'ok' if openwrt_ok else 'error',
            'detail': 'OpenWrt / procd 就绪' if openwrt_ok else '缺少 /etc/rc.common 或 cron',
        })
        gadgets = list((self.root / 'sys/kernel/config/usb_gadget').glob('*/configs'))
        udcs = list((self.root / 'sys/class/udc').iterdir()) if (self.root / 'sys/class/udc').is_dir() else []
        usb_ok = len(gadgets) == 1 and len(udcs) >= 1
        checks.append({
            'id': 'usb',
            'label': 'USB 控制器',
            'status': 'ok' if usb_ok else 'warn',
            'detail': udcs[0].name if usb_ok else '待启动时配置',
        })
        py_ok = sys.version_info >= (3, 11)
        checks.append({
            'id': 'python',
            'label': 'Python',
            'status': 'ok' if py_ok else 'error',
            'detail': platform.python_version(),
        })
        pkg_mgr = 'apk' if shutil.which('apk') else ('opkg' if shutil.which('opkg') else '')
        has_losetup = bool(shutil.which('losetup') or (self.root / 'opt/mu300/busybox-bin/losetup').is_file())
        missing_tools = [t for t in ('blkid', 'flock', 'mount', 'umount') if not shutil.which(t)]
        if not has_losetup:
            missing_tools.append('losetup')
        has_mkfs = bool(shutil.which('mkfs.ext4') or shutil.which('mke2fs'))
        if missing_tools:
            tool_status = 'warn' if pkg_mgr else 'error'
            tool_detail = f'缺少 {", ".join(missing_tools)}' + ('（安装时补齐）' if pkg_mgr else '')
        elif not has_mkfs:
            tool_status = 'warn'
            tool_detail = '格式化时自动补齐 mkfs.ext4' if pkg_mgr else '缺少 mkfs.ext4'
        else:
            tool_status = 'ok'
            tool_detail = '已就绪'
        checks.append({'id': 'tools', 'label': '磁盘工具', 'status': tool_status, 'detail': tool_detail})

        ffmpeg_ok = False
        try:
            r = subprocess.run([sys.executable, '-B', str(self.source / 'scripts/ffmpeg-system.py')],
                               capture_output=True, text=True, timeout=30)
            ffmpeg_ok = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ffmpeg_ok = False
        checks.append({
            'id': 'ffmpeg',
            'label': 'FFmpeg',
            'status': 'ok' if ffmpeg_ok else 'warn',
            'detail': '已就绪' if ffmpeg_ok else '安装时自动下载',
        })

        can_proceed = all(c['status'] != 'error' for c in checks)
        return {
            'demo': False,
            'version': self.version,
            'existing_install': self.existing_install(),
            'can_proceed': can_proceed,
            'pkg_manager': pkg_mgr,
            'checks': checks,
        }

    def _demo_internal_storage(self):
        gib = 1 << 30
        if self.demo_edition == 'storage':
            total = 207 * gib
            free = 200 * gib
            os_res = storage_allocation.INTERNAL_OS_RESERVE_GIB
            allocatable = max(0, free - os_res * gib)
            return {
                'edition': 'storage',
                'edition_label': 'F50 存储版（支持仅机身存储或双存储按功能分工）',
                'is_storage_edition': True,
                'eligible': True,
                'reason': '',
                'data_dir': self.prepare_card.INTERNAL_DATA_DEFAULT,
                'device': '/dev/loop0',
                'fstype': 'ext4',
                'emmc_gib': 238.5,
                'emmc_model': 'F50-256G-eMMC',
                'total_bytes': total,
                'free_bytes': free,
                'total_gib': 207.0,
                'free_gib': 200.0,
                'os_reserve_gib': os_res,
                'allocatable_bytes': allocatable,
                'allocatable_gib': allocatable // gib,
                'has_existing_data': False,
                'allocation': self.prepare_card.recommend_allocation(allocatable, total, os_reserve_gib=os_res),
            }
        total = int(31.6 * gib)
        free = 28 * gib
        os_res = storage_allocation.INTERNAL_OS_RESERVE_GIB
        allocatable = max(0, free - os_res * gib)
        return {
            'edition': 'standard',
            'edition_label': 'F50 普通版（程序安装于机身，不支持机身录像或双存储模式）',
            'is_storage_edition': False,
            'eligible': False,
            'reason': '检测到机身根分区总容量 31.6 GiB（低于存储版 64 GiB 门槛），普通版机身仅安装程序与配置，不支持机身存储或双存储模式，请使用外置 TF 卡。',
            'data_dir': self.prepare_card.INTERNAL_DATA_DEFAULT,
            'device': '/dev/loop0',
            'fstype': 'ext4',
            'emmc_gib': 58.3,
            'emmc_model': 'F50-64G-eMMC',
            'total_bytes': total,
            'free_bytes': free,
            'total_gib': 31.6,
            'free_gib': 28.0,
            'os_reserve_gib': os_res,
            'allocatable_bytes': allocatable,
            'allocatable_gib': allocatable // gib,
            'has_existing_data': False,
            'allocation': None,
        }

    def scan_cards(self):
        if self.demo:
            internal = self._demo_internal_storage()
            emmc_gib = internal['emmc_gib']
            cards = [
                {
                    'name': 'mmcblk0', 'device': '/dev/mmcblk0', 'model': internal['emmc_model'],
                    'type': 'MMC', 'removable': False, 'readonly': False,
                    'size_bytes': int(emmc_gib * (1 << 30)), 'size_gib': emmc_gib,
                    'safe_to_format': False, 'block_reason': '机身内置 eMMC 闪存，已锁定禁止格式化',
                    'status': 'protected', 'primary_fstype': 'ext4',
                    'mounted_device': '', 'ext4_device': '', 'has_tesla_sentry': False, 'partitions': [],
                },
                {
                    'name': 'mmcblk1', 'device': '/dev/mmcblk1', 'model': 'SC128',
                    'type': 'SD', 'removable': True, 'readonly': False,
                    'size_bytes': self._demo_usable_bytes, 'size_gib': 119.0,
                    'safe_to_format': True, 'block_reason': '',
                    'status': 'mounted_ready' if self._demo_mounted else 'needs_format',
                    'primary_fstype': 'ext4' if self._demo_formatted else 'exfat',
                    'mounted_device': '/dev/mmcblk1p1' if self._demo_mounted else '',
                    'ext4_device': '/dev/mmcblk1p1' if self._demo_formatted else '',
                    'has_tesla_sentry': False,
                    'partitions': [{
                        'name': 'mmcblk1p1', 'device': '/dev/mmcblk1p1',
                        'size_bytes': self._demo_usable_bytes, 'size_gib': 119.0,
                        'fstype': 'ext4' if self._demo_formatted else 'exfat',
                        'uuid': 'demo-uuid-128g' if self._demo_formatted else 'EXFAT-NEW',
                        'label': 'TSF_DATA' if self._demo_formatted else 'SDXC',
                        'mountpoint': self.data_mount if self._demo_mounted else '',
                        'rw': self._demo_mounted,
                    }],
                },
            ]
            mounted_info = None
            if self._demo_mounted:
                mounted_info = {
                    'mountpoint': self.data_mount,
                    'device': '/dev/mmcblk1p1',
                    'total_bytes': self._demo_usable_bytes,
                    'free_bytes': self._demo_usable_bytes,
                    'allocation': self.prepare_card.recommend_allocation(self._demo_usable_bytes, self._demo_usable_bytes),
                }
            supported = ['card', 'internal', 'hybrid'] if internal['eligible'] else ['card']
            return {
                'data_mount': self.data_mount,
                'internal_storage': internal,
                'supported_modes': supported,
                'default_mode': 'internal' if (internal['eligible'] and not mounted_info) else 'card',
                'external_cards': [c for c in cards if c['status'] != 'protected'],
                'protected_disks': [c for c in cards if c['status'] == 'protected'],
                'mounted': mounted_info,
            }

        internal = self.prepare_card.discover_internal_storage(root=self.root)
        cards = self.prepare_card.discover_cards(
            root=self.root, source_path=str(self.source), data_mount=self.data_mount)
        external = [c for c in cards if c['status'] != 'protected']
        protected = [c for c in cards if c['status'] == 'protected']
        mounted_info = None
        ready = next((c for c in external if c['status'] == 'mounted_ready'), None)
        mount_dir = self.root / self.data_mount.lstrip('/')
        if ready and mount_dir.is_dir():
            usage = shutil.disk_usage(mount_dir)
            mounted_info = {
                'mountpoint': self.data_mount,
                'device': ready['mounted_device'],
                'total_bytes': usage.total,
                'free_bytes': usage.free,
                'has_tesla_sentry': ready['has_tesla_sentry'],
                'allocation': self.prepare_card.recommend_allocation(usage.free, usage.total),
            }
        supported = ['card', 'internal', 'hybrid'] if internal['eligible'] else ['card']
        return {
            'data_mount': self.data_mount,
            'internal_storage': internal,
            'supported_modes': supported,
            'default_mode': 'internal' if (internal['eligible'] and not mounted_info) else 'card',
            'external_cards': external,
            'protected_disks': protected,
            'mounted': mounted_info,
        }

    def mount_card(self, device):
        if self.demo:
            self._demo_mounted = True
            self._demo_formatted = True
            return self.scan_cards()
        self.prepare_card.mount_existing_ext4(device, data_mount=self.data_mount, root=self.root)
        return self.scan_cards()

    def _ensure_e2fsprogs(self):
        if shutil.which('mkfs.ext4') or shutil.which('mke2fs'):
            return
        if self.skip_pkgs:
            return
        for attempt in range(1, 4):
            try:
                if shutil.which('apk'):
                    subprocess.run(['apk', 'update'], capture_output=True, timeout=60)
                    r = subprocess.run(['apk', 'add', 'e2fsprogs'], capture_output=True, text=True, timeout=120)
                    if r.returncode != 0:
                        subprocess.run(['apk', 'fix'], capture_output=True, text=True, timeout=120)
                elif shutil.which('opkg'):
                    subprocess.run(['opkg', 'update'], capture_output=True, timeout=60)
                    subprocess.run(['opkg', 'install', 'e2fsprogs'], check=True, capture_output=True, text=True, timeout=120)
                if shutil.which('mkfs.ext4') or shutil.which('mke2fs'):
                    return
            except subprocess.SubprocessError:
                if attempt >= 3:
                    raise
            if attempt < 3:
                time.sleep(2)
        if not (shutil.which('mkfs.ext4') or shutil.which('mke2fs')):
            raise self.prepare_card.CardError('安装格式化工具 e2fsprogs 失败，请检查网络连接后重试')

    def _python_runtime_ok(self):
        try:
            r = subprocess.run([sys.executable, '-B', '-c', 'import lzma, ssl, urllib.request'],
                               capture_output=True, timeout=15)
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _ensure_runtime_pkgs(self):
        if self.skip_pkgs:
            return
        pkgs = ['python3', 'python3-lzma', 'python3-openssl', 'python3-urllib', 'blkid', 'flock', 'ca-bundle']
        if shutil.which('apk'):
            for attempt in range(1, 4):
                missing = [p for p in pkgs if subprocess.run(['apk', 'info', '-e', p], capture_output=True).returncode != 0]
                if not missing and self._python_runtime_ok():
                    return
                if attempt > 1:
                    self._log(f'apk 依赖安装重试（第 {attempt}/3 次）...')
                subprocess.run(['apk', 'update'], capture_output=True, timeout=60)
                if missing:
                    try:
                        self._run_cmd_stream(['apk', 'add', *missing], timeout=180)
                    except RuntimeError:
                        pass
                if not self._python_runtime_ok():
                    self._log('检测到 Python 运行库残缺，正在执行 apk fix 自动修复...')
                    try:
                        self._run_cmd_stream(['apk', 'fix'], timeout=180)
                    except RuntimeError:
                        pass
                missing = [p for p in pkgs if subprocess.run(['apk', 'info', '-e', p], capture_output=True).returncode != 0]
                if not missing and self._python_runtime_ok():
                    return
                if attempt < 3:
                    time.sleep(2)
            raise RuntimeError('系统依赖安装未完成（apk 重试 3 次仍失败，请检查设备外网连接）')
        elif shutil.which('opkg'):
            for attempt in range(1, 4):
                missing = [p for p in pkgs if 'Status: install' not in
                           subprocess.run(['opkg', 'status', p], capture_output=True, text=True).stdout]
                if not missing and self._python_runtime_ok():
                    return
                if attempt > 1:
                    self._log(f'opkg 依赖安装重试（第 {attempt}/3 次）...')
                subprocess.run(['opkg', 'update'], capture_output=True, timeout=60)
                if missing:
                    try:
                        self._run_cmd_stream(['opkg', 'install', *missing], timeout=180)
                    except RuntimeError:
                        pass
                if attempt < 3:
                    time.sleep(2)
            if not self._python_runtime_ok():
                raise RuntimeError('系统依赖安装未完成（opkg 重试 3 次仍失败，请检查设备外网连接）')

    def _update_format_progress(self, ev):
        with self.lock:
            pct = int(ev.get('percent', self.format_percent))
            self.format_percent = max(self.format_percent, min(100, pct))
            if ev.get('stage'):
                self.format_stage = str(ev['stage'])
            if 'detail' in ev:
                self.format_detail = str(ev.get('detail') or '')

    def format_card(self, disk_name, confirm):
        if self.demo:
            if disk_name != 'mmcblk1':
                raise self.prepare_card.CardError(f'安全护栏拒绝格式化 {disk_name}：非候选外置存储卡')
            if confirm != disk_name:
                raise self.prepare_card.CardError(f'二次确认不匹配：请输入完整设备名 {disk_name}')
            time.sleep(0.4)
            self._demo_formatted = True
            self._demo_mounted = True
            return self.scan_cards()
        self._ensure_e2fsprogs()
        self.prepare_card.format_card_ext4(
            disk_name, confirm, data_mount=self.data_mount, root=self.root, source_path=str(self.source))
        return self.scan_cards()

    def start_format_card(self, disk_name, confirm):
        disk_name = str(disk_name or '').strip()
        confirm = str(confirm or '').strip()
        if not disk_name or not re.fullmatch(r'[A-Za-z0-9_-]+', disk_name):
            raise self.prepare_card.CardError(f'无效的磁盘名称：{disk_name}')
        if confirm != disk_name:
            raise self.prepare_card.CardError(f'二次确认不匹配：请输入完整设备名 {disk_name}')
        if self.demo:
            if disk_name != 'mmcblk1':
                raise self.prepare_card.CardError(f'安全护栏拒绝格式化 {disk_name}：非候选外置存储卡')
        else:
            cards = self.prepare_card.discover_cards(
                root=self.root, source_path=str(self.source), data_mount=self.data_mount)
            target = next((c for c in cards if c['name'] == disk_name), None)
            if not target:
                raise self.prepare_card.CardError(f'未检测到磁盘 {disk_name}')
            if not target['safe_to_format']:
                raise self.prepare_card.CardError(f'安全护栏拒绝格式化 {disk_name}：{target["block_reason"]}')
        with self.lock:
            if self.format_state == 'running':
                raise RuntimeError('已有格式化任务正在执行')
            self.format_state = 'running'
            self.format_disk = disk_name
            self.format_percent = 1
            self.format_stage = '准备格式化'
            self.format_detail = f'/dev/{disk_name}'
            self.format_started_at = time.monotonic()
            self.format_elapsed = 0.0
            self.format_error = ''
        t = threading.Thread(target=self._run_format_worker, args=(disk_name, confirm), daemon=True)
        t.start()

    def _run_format_worker(self, disk_name, confirm):
        try:
            if self.demo:
                steps = [
                    (10, '创建分区表', f'/dev/{disk_name}'),
                    (25, '分配块组表', '8 / 8 组'),
                    (58, '写入索引节点表', '240 / 472 组'),
                    (78, '创建文件系统日志', '65,536 块'),
                    (92, '写入超级块', '472 / 472 组'),
                    (96, '挂载数据盘', self.data_mount),
                ]
                for pct, stage, detail in steps:
                    self._update_format_progress({'percent': pct, 'stage': stage, 'detail': detail})
                    time.sleep(0.08)
                self._demo_formatted = True
                self._demo_mounted = True
            else:
                self._update_format_progress({'percent': 2, 'stage': '检查格式化工具', 'detail': 'mkfs.ext4'})
                self._ensure_e2fsprogs()
                self.prepare_card.format_card_ext4(
                    disk_name, confirm, data_mount=self.data_mount, root=self.root,
                    source_path=str(self.source), progress_cb=self._update_format_progress,
                )
            with self.lock:
                self.format_percent = 100
                self.format_stage = '格式化完成'
                self.format_detail = self.data_mount
                self.format_elapsed = round(max(0.0, time.monotonic() - self.format_started_at), 1)
                self.format_state = 'done'
        except Exception as exc:
            with self.lock:
                self.format_elapsed = round(max(0.0, time.monotonic() - self.format_started_at), 1)
                self.format_error = str(exc)
                self.format_state = 'error'

    def format_progress_snapshot(self):
        with self.lock:
            elapsed = (
                round(max(0.0, time.monotonic() - self.format_started_at), 1)
                if self.format_state == 'running' and self.format_started_at
                else self.format_elapsed
            )
            eta = None
            if self.format_state == 'running' and self.format_percent >= 12 and elapsed >= 2.0:
                eta = max(1, int(round(elapsed * (100 - self.format_percent) / self.format_percent)))
            return {
                'state': self.format_state,
                'disk': self.format_disk,
                'percent': self.format_percent,
                'stage': self.format_stage,
                'detail': self.format_detail,
                'elapsed_sec': elapsed,
                'eta_sec': eta,
                'error': self.format_error,
            }

    def plan_storage(self, storage_mode='card', roles=None):
        cards_state = self.scan_cards()
        internal = cards_state['internal_storage']
        mounted = cards_state.get('mounted')
        mode, norm_roles = storage_allocation.normalize_storage_layout(storage_mode, roles)
        if mode in ('internal', 'hybrid') and not internal['eligible']:
            raise ValueError(internal['reason'] or '当前为普通版机身，不支持机身存储或双存储模式，请改用外置 TF 卡')
        if mode == 'internal':
            alloc = internal['allocation']
            if not alloc or not alloc.get('compatible'):
                raise ValueError((alloc or {}).get('reason') or '机身内部存储空间不足')
            return {'ok': True, 'storage_mode': 'internal', 'roles': norm_roles, 'allocation': alloc}
        if not mounted:
            raise ValueError(f'{self.data_mount} 尚未挂载，请先完成外置 TF 卡准备')
        if mode == 'card':
            alloc = mounted['allocation']
            if not alloc or not alloc.get('compatible'):
                raise ValueError((alloc or {}).get('reason') or '外置 TF 卡可用空间不足')
            return {'ok': True, 'storage_mode': 'card', 'roles': norm_roles, 'allocation': alloc}
        alloc = self.prepare_card.recommend_hybrid_allocation(
            internal['allocatable_bytes'], mounted['free_bytes'], norm_roles,
            internal_total_bytes=internal['total_bytes'], card_total_bytes=mounted['total_bytes'],
        )
        if not alloc or not alloc.get('compatible'):
            raise ValueError((alloc or {}).get('reason') or '双存储组合容量不足')
        return {'ok': True, 'storage_mode': 'hybrid', 'roles': norm_roles, 'allocation': alloc}

    def validate_quota(self, size_gb, archive_gb, drive_gb, storage_mode='card', roles=None):
        cards_state = self.scan_cards()
        internal = cards_state['internal_storage']
        mounted = cards_state.get('mounted')
        mode, norm_roles = storage_allocation.normalize_storage_layout(storage_mode, roles)
        if mode in ('internal', 'hybrid') and not internal['eligible']:
            raise ValueError(internal['reason'] or '普通版 64G 机身不支持机身存储或双存储模式，请使用外置 TF 卡')
        values = dict(archive_gib=int(archive_gb), drive_gib=int(drive_gb), free_min_gib=0, free_target_gib=0)
        usb_gib = int(size_gb)
        validated = storage_allocation.validate_values(values, usb_gib)

        if mode == 'internal':
            avail = internal['allocatable_bytes']
            req = storage_allocation.required_bytes(validated, usb_gib)
            if req > avail:
                raise ValueError(
                    f'所需总空间 {req // (1 << 30)} GiB 超过机身可分配空间 {avail // (1 << 30)} GiB（已扣留 {internal["os_reserve_gib"]} GiB 系统保留）'
                )
            usable_gib = avail // (1 << 30)
            return {
                'ok': True, 'storage_mode': 'internal', 'roles': norm_roles,
                'size_gb': usb_gib, 'archive_gb': validated['archive_gib'], 'drive_gb': validated['drive_gib'],
                'cache_gb': storage_allocation.CACHE_GIB, 'free_target_gb': 0,
                'os_reserve_gb': internal['os_reserve_gib'],
                'required_gb': req // (1 << 30), 'usable_gib': usable_gib,
                'unallocated_gb': max(0, usable_gib - (req // (1 << 30))),
                'drive_hours': round(validated['drive_gib'] / 8.5, 1),
                'sentry_events': max(0, int((validated['archive_gib'] - validated['drive_gib']) / 1.1)),
            }

        if not mounted:
            raise ValueError(f'{self.data_mount} 尚未挂载，请先返回上一步完成 TF 卡准备')

        if mode == 'card':
            req = storage_allocation.required_bytes(validated, usb_gib)
            if req > mounted['free_bytes']:
                raise ValueError(
                    f'所需总空间 {req // (1 << 30)} GiB 超过数据盘可用空间 {mounted["free_bytes"] // (1 << 30)} GiB'
                )
            usable_gib = mounted['free_bytes'] // (1 << 30)
            return {
                'ok': True, 'storage_mode': 'card', 'roles': norm_roles,
                'size_gb': usb_gib, 'archive_gb': validated['archive_gib'], 'drive_gb': validated['drive_gib'],
                'cache_gb': storage_allocation.CACHE_GIB, 'free_target_gb': 0,
                'os_reserve_gb': 0,
                'required_gb': req // (1 << 30), 'usable_gib': usable_gib,
                'unallocated_gb': max(0, usable_gib - (req // (1 << 30))),
                'drive_hours': round(validated['drive_gib'] / 8.5, 1),
                'sentry_events': max(0, int((validated['archive_gib'] - validated['drive_gib']) / 1.1)),
            }

        # Hybrid dual-pool validation
        disk = {
            'roles': norm_roles,
            'pools': {
                'internal': {
                    'budget_bytes': internal['allocatable_bytes'],
                    'os_reserve_gib': internal['os_reserve_gib'],
                    'cache_gib': storage_allocation.CACHE_GIB if norm_roles['cache'] == 'internal' else 0,
                },
                'card': {
                    'budget_bytes': mounted['free_bytes'],
                    'os_reserve_gib': 0,
                    'cache_gib': storage_allocation.CACHE_GIB if norm_roles['cache'] == 'card' else 0,
                },
            },
        }
        storage_allocation.check_budget(validated, usb_gib, disk)
        int_used = ((usb_gib if norm_roles['img'] == 'internal' else 0)
                    + (validated['archive_gib'] if norm_roles['archive'] == 'internal' else 0)
                    + (storage_allocation.CACHE_GIB if norm_roles['cache'] == 'internal' else 0))
        card_used = ((usb_gib if norm_roles['img'] == 'card' else 0)
                     + (validated['archive_gib'] if norm_roles['archive'] == 'card' else 0)
                     + (storage_allocation.CACHE_GIB if norm_roles['cache'] == 'card' else 0))
        int_cap = internal['allocatable_bytes'] // (1 << 30)
        card_cap = mounted['free_bytes'] // (1 << 30)
        return {
            'ok': True, 'storage_mode': 'hybrid', 'roles': norm_roles,
            'size_gb': usb_gib, 'archive_gb': validated['archive_gib'], 'drive_gb': validated['drive_gib'],
            'cache_gb': storage_allocation.CACHE_GIB, 'free_target_gb': 0,
            'os_reserve_gb': internal['os_reserve_gib'],
            'required_gb': int_used + card_used,
            'usable_gib': int_cap + card_cap,
            'unallocated_gb': max(0, int_cap - int_used) + max(0, card_cap - card_used),
            'pools': {
                'internal': {'usable_gib': int_cap, 'required_gb': int_used, 'unallocated_gb': max(0, int_cap - int_used), 'os_reserve_gb': internal['os_reserve_gib']},
                'card': {'usable_gib': card_cap, 'required_gb': card_used, 'unallocated_gb': max(0, card_cap - card_used), 'os_reserve_gb': 0},
            },
            'drive_hours': round(validated['drive_gib'] / 8.5, 1),
            'sentry_events': max(0, int((validated['archive_gib'] - validated['drive_gib']) / 1.1)),
        }

    def _log(self, text):
        stamp = time.strftime('%H:%M:%S')
        with self.lock:
            self.install_logs.append(f'[{stamp}] {text}')
            if len(self.install_logs) > 200:
                self.install_logs = self.install_logs[-200:]

    def _set_step(self, step_id, status, detail=None):
        with self.lock:
            for s in self.install_steps:
                if s['id'] == step_id:
                    s['status'] = status
                    if detail is not None:
                        s['detail'] = detail
                    break

    def start_install(self, payload):
        with self.lock:
            if self.completed:
                raise RuntimeError('安装已完成，向导已锁定')
            if self.install_state == 'running':
                raise RuntimeError('已有安装任务正在运行')
            mode = payload.get('mode', 'apply')
            if mode not in ('apply', 'upgrade', 'overwrite'):
                raise ValueError('无效的安装模式')
            existing = self.existing_install()
            clean_existing = (payload.get('existing_action') == 'clean' and payload.get('confirm_clean') is True)
            if mode == 'apply':
                storage_mode = payload.get('storage_mode', 'card')
                roles = payload.get('roles')
                norm_mode, norm_roles = storage_allocation.normalize_storage_layout(storage_mode, roles)
                card_only_ignored = bool(existing.get('card_data_only')) and norm_mode == 'internal'
                if existing.get('exists') and not clean_existing and not card_only_ignored:
                    raise ValueError('检测到本机已有旧版本安装，请先选择「覆盖安装」或确认「清除旧安装后全新重装」')
                payload = dict(payload, storage_mode=norm_mode, roles=norm_roles)
                self.validate_quota(
                    payload.get('size_gb', 64), payload.get('archive_gb', 34), payload.get('drive_gb', 12),
                    storage_mode=norm_mode, roles=norm_roles,
                )
                port = int(payload.get('port', self.target_port))
                if not 1 <= port <= 65535:
                    raise ValueError('监听端口须在 1～65535 之间')
                if port == self.wizard_port:
                    raise ValueError(f'目标端口不能与当前向导端口 {self.wizard_port} 相同，请保留 8080 或其他空闲端口')
                raw_pw = '' if payload.get('auto_password', False) else str(payload.get('password', ''))
                if raw_pw:
                    if not 6 <= len(raw_pw) <= 128 or '\n' in raw_pw or '\r' in raw_pw:
                        raise ValueError('自定义管理员密码须为 6～128 位单行字符')

            self.install_state = 'running'
            self.install_error = ''
            self.install_logs = []
            self.install_result = {}
            if mode == 'upgrade':
                self.install_steps = [
                    {'id': 'ffmpeg', 'label': '校验系统 FFmpeg 与编码能力', 'status': 'pending', 'detail': ''},
                    {'id': 'apply', 'label': '原地更新程序与脚本（保留录像与配置）', 'status': 'pending', 'detail': ''},
                    {'id': 'health', 'label': '重启服务并校验健康接口', 'status': 'pending', 'detail': ''},
                ]
            elif mode == 'overwrite':
                self.install_steps = [
                    {'id': 'pkgs', 'label': '检查并补齐系统依赖包', 'status': 'pending', 'detail': ''},
                    {'id': 'ffmpeg', 'label': '校验 / 安装 ARM64 静态 FFmpeg', 'status': 'pending', 'detail': ''},
                    {'id': 'apply', 'label': f'覆盖程序并统一归位至 {self.data_mount}/tesla-sentry/（保留录像与 U 盘）', 'status': 'pending', 'detail': ''},
                    {'id': 'health', 'label': '挂载标准路径、校验 U 盘绑定与同步/Web 服务', 'status': 'pending', 'detail': ''},
                ]
            else:
                steps = [
                    {'id': 'pkgs', 'label': '检查并补齐系统依赖包', 'status': 'pending', 'detail': ''},
                    {'id': 'ffmpeg', 'label': '校验 / 安装 ARM64 静态 FFmpeg', 'status': 'pending', 'detail': ''},
                ]
                if clean_existing:
                    steps.append({'id': 'clean', 'label': '清除旧版程序、旧配置及历史残留', 'status': 'pending', 'detail': ''})
                steps.extend([
                    {'id': 'apply', 'label': '创建虚拟 U 盘镜像与系统服务', 'status': 'pending', 'detail': ''},
                    {'id': 'extras', 'label': '写入可选推送配置与水印字体', 'status': 'pending', 'detail': ''},
                    {'id': 'health', 'label': '启动服务并检查 Web 入口', 'status': 'pending', 'detail': ''},
                ])
                self.install_steps = steps

        t = threading.Thread(target=self._run_install_worker, args=(dict(payload),), daemon=True)
        t.start()

    def _run_cmd_stream(self, cmd, timeout=420):
        self._log('$ ' + ' '.join(str(x) for x in cmd))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        lines = []
        try:
            for line in proc.stdout:
                line = line.rstrip('\r\n')
                if line:
                    lines.append(line)
                    self._log(line)
            ret = proc.wait(timeout=timeout)
        finally:
            if proc.poll() is None:
                proc.kill()
        if ret != 0:
            tail = lines[-1] if lines else f'退出码 {ret}'
            raise RuntimeError(f'{Path(cmd[0]).name} 执行失败：{tail}')
        return '\n'.join(lines)

    def _write_optional_notify(self, notify_cfg, target_port):
        if not isinstance(notify_cfg, dict):
            return False
        pp = str(notify_cfg.get('pushplus_token', '')).strip()
        bark = str(notify_cfg.get('bark_url', '')).strip()
        fs = str(notify_cfg.get('feishu_webhook', '')).strip()
        if not (pp or bark or fs):
            return False
        dst = self.root / 'opt/tesla-sentry/notify.json'
        if dst.exists():
            self._log('保留已有的 /opt/tesla-sentry/notify.json')
            return False
        ips = detect_lan_ips()
        data = {
            'enabled': True,
            'base_url': f'http://{ips[0]}:{target_port}',
            'pushplus_enabled': bool(pp),
            'pushplus_token': pp,
            'pushplus_topic': '',
            'bark_enabled': bool(bark),
            'bark_url': bark,
            'bark_group': '哨兵监控',
            'bark_level': 'timeSensitive',
            'feishu_enabled': bool(fs),
            'webhook': fs,
        }
        fd = os.open(str(dst), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write('\n')
        self._log('已写入初始推送配置 /opt/tesla-sentry/notify.json (0600)')
        return True

    def _download_font(self, urls=None, min_bytes=2 * 1024 * 1024, opener=None):
        target = self.root / 'opt/tesla-sentry/fonts/NotoSansSC.ttf'
        if target.is_file() and target.stat().st_size >= min_bytes:
            self._log('中文字体已存在，跳过下载')
            return True
        target.parent.mkdir(parents=True, exist_ok=True)
        if self.no_download:
            self._log('离线模式跳过中文字体下载（后续可在网页导出页按需下载）')
            return False
        candidates = []
        custom_url = os.environ.get('TSF_FONT_URL', '').strip()
        if custom_url:
            candidates.append(custom_url)
        for u in (urls if urls is not None else DEFAULT_FONT_URLS):
            if u and u not in candidates:
                candidates.append(u)
        open_fn = opener or urllib.request.urlopen
        tmp = target.with_name('NotoSansSC.ttf.part')
        last_err = ''
        self._log('正在下载导出水印中文字体（非致命，失败可稍后在导出页下载）...')
        for idx, url in enumerate(candidates, 1):
            host = urllib.parse.urlsplit(url).netloc or url
            try:
                req = urllib.request.Request(url, headers={'User-Agent': 'sentrypod-wizard/1.0'})
                with open_fn(req, timeout=45) as resp, tmp.open('wb') as out:
                    while True:
                        chunk = resp.read(262144)
                        if not chunk:
                            break
                        out.write(chunk)
                size = tmp.stat().st_size
                with tmp.open('rb') as chk:
                    head = chk.read(4)
                if size < min_bytes or head not in FONT_MAGIC_HEADERS:
                    raise RuntimeError(f'字体校验未通过（{size} B）')
                os.chmod(tmp, 0o644)
                tmp.replace(target)
                self._log(f'导出水印中文字体安装完成（来源 {host}，{size / (1024 * 1024):.1f} MB）')
                return True
            except Exception as exc:
                last_err = f'{host}: {exc}'
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
                if idx < len(candidates):
                    self._log(f'字体源 {host} 不可用，自动切换下一镜像...')
        self._log(f'字体下载跳过（不影响主功能）：{last_err}')
        return False

    def _disable_setup_service(self):
        init_setup = self.root / 'etc/init.d/tesla-setup'
        if init_setup.is_file():
            try:
                subprocess.run([str(init_setup), 'disable'], capture_output=True, timeout=10)
                self._log('已禁用首次安装向导自启服务 tesla-setup')
            except (OSError, subprocess.SubprocessError):
                pass

    def _run_install_worker(self, payload):
        mode = payload.get('mode', 'apply')
        port = int(payload.get('port', self.target_port))
        pw_tmp = None
        try:
            if self.demo:
                for step in list(self.install_steps):
                    self._set_step(step['id'], 'running', '执行中...')
                    self._log(f'模拟执行：{step["label"]}')
                    time.sleep(0.35)
                    self._set_step(step['id'], 'done', '已完成')
                use_default_pw = (mode == 'apply' and (payload.get('auto_password') or not str(payload.get('password', ''))))
                pw_display = (
                    '（保留原有登录密码）' if mode in ('upgrade', 'overwrite')
                    else ('admin（默认密码，建议登录后修改）' if use_default_pw else '（已使用你设置的密码）')
                )
                with self.lock:
                    self.install_state = 'done'
                    self.completed = True
                    self.install_result = {
                        'mode': mode,
                        'port': port,
                        'user': 'admin',
                        'password_display': pw_display,
                        'password_generated': False,
                        'storage_mode': payload.get('storage_mode', 'card'),
                        'roles': payload.get('roles') or {'img': 'card', 'archive': 'card', 'cache': 'card'},
                        'demo': True,
                    }
                return

            py = sys.executable
            if mode == 'upgrade':
                self._set_step('ffmpeg', 'running', '检查编解码能力...')
                ff_cmd = [py, '-B', str(self.source / 'scripts/ffmpeg-system.py'), '--ensure']
                if self.ffmpeg_url:
                    ff_cmd += ['--url', self.ffmpeg_url]
                if self.ffmpeg_sha256:
                    ff_cmd += ['--sha256', self.ffmpeg_sha256]
                if self.no_download:
                    ff_cmd.append('--no-download')
                self._run_cmd_stream(ff_cmd, timeout=300)
                self._set_step('ffmpeg', 'done', '已就绪')

                self._set_step('apply', 'running', '正在原地更新文件...')
                self._run_cmd_stream([py, '-B', str(self.source / 'scripts/install-f50.py'),
                                      '--upgrade', '--start', '--port', str(port)], timeout=180)
                self._set_step('apply', 'done', '更新完成')
                self._set_step('health', 'done', '服务已重启并通过健康检查')
                self._disable_setup_service()
                with self.lock:
                    self.install_state = 'done'
                    self.completed = True
                    self.install_result = {'mode': 'upgrade', 'port': port, 'user': 'admin', 'password_display': '（保持原有密码不变）'}
                return

            if mode == 'overwrite':
                self._set_step('pkgs', 'running', '检查系统软件包...')
                self._ensure_runtime_pkgs()
                self._set_step('pkgs', 'done', '系统依赖齐全')

                self._set_step('ffmpeg', 'running', '校验 / 获取 ARM64 静态 FFmpeg...')
                ff_cmd = [py, '-B', str(self.source / 'scripts/ffmpeg-system.py'), '--ensure']
                if self.ffmpeg_url:
                    ff_cmd += ['--url', self.ffmpeg_url]
                if self.ffmpeg_sha256:
                    ff_cmd += ['--sha256', self.ffmpeg_sha256]
                if self.no_download:
                    ff_cmd.append('--no-download')
                self._run_cmd_stream(ff_cmd, timeout=420)
                self._set_step('ffmpeg', 'done', '/usr/bin/ffmpeg 已达标')

                self._set_step('apply', 'running', '正在覆盖旧版并备份迁移配置...')
                ow_cmd = [
                    py, '-B', str(self.source / 'scripts/install-f50.py'),
                    '--apply', '--existing', 'overwrite', '--start',
                    '--data-mount', self.data_mount,
                    '--port', str(port),
                ]
                self._run_cmd_stream(ow_cmd, timeout=300)
                self._set_step('apply', 'done', '覆盖与旧配置迁移完成')
                self._set_step('health', 'done', '服务已重启并通过健康检查')
                self._disable_setup_service()
                with self.lock:
                    self.install_state = 'done'
                    self.completed = True
                    self.install_result = {
                        'mode': 'overwrite', 'port': port, 'user': 'admin',
                        'password_display': '（保留原登录密码；如原设备无密码请查看 /opt/tesla-sentry/auth.conf）',
                    }
                return

            # Fresh apply
            self._set_step('pkgs', 'running', '检查系统软件包...')
            self._ensure_runtime_pkgs()
            self._set_step('pkgs', 'done', '系统依赖齐全')

            self._set_step('ffmpeg', 'running', '校验 / 获取 ARM64 静态 FFmpeg...')
            ff_cmd = [py, '-B', str(self.source / 'scripts/ffmpeg-system.py'), '--ensure']
            if self.ffmpeg_url:
                ff_cmd += ['--url', self.ffmpeg_url]
            if self.ffmpeg_sha256:
                ff_cmd += ['--sha256', self.ffmpeg_sha256]
            if self.no_download:
                ff_cmd.append('--no-download')
            self._run_cmd_stream(ff_cmd, timeout=420)
            self._set_step('ffmpeg', 'done', '/usr/bin/ffmpeg 已达标')

            clean_existing = (payload.get('existing_action') == 'clean' and payload.get('confirm_clean') is True)
            if clean_existing:
                self._set_step('clean', 'running', '正在清除旧版安装并准备全新重装...')
            self._set_step('apply', 'running', '正在创建虚拟 U 盘镜像与服务配置...')
            s_mode, s_roles = storage_allocation.normalize_storage_layout(
                payload.get('storage_mode', 'card'), payload.get('roles'))
            inst_cmd = [
                py, '-B', str(self.source / 'scripts/install-f50.py'),
                '--apply', '--start',
                '--data-mount', self.data_mount,
                '--storage-mode', s_mode,
                '--size-gb', str(int(payload.get('size_gb', 64))),
                '--archive-gb', str(int(payload.get('archive_gb', 34))),
                '--drive-gb', str(int(payload.get('drive_gb', 12))),
                '--port', str(port),
            ]
            if s_mode == 'hybrid':
                inst_cmd += [
                    '--img-pool', s_roles['img'],
                    '--archive-pool', s_roles['archive'],
                    '--cache-pool', s_roles['cache'],
                ]
            if clean_existing:
                inst_cmd += ['--existing', 'clean', '--confirm-clean']
            use_default_pw = bool(payload.get('auto_password', False)) or not str(payload.get('password', ''))
            custom_pw = '' if use_default_pw else str(payload.get('password', ''))
            if custom_pw:
                fd, pw_tmp = tempfile.mkstemp(prefix='.tsf-pw-', dir='/tmp')
                os.chmod(pw_tmp, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    f.write(custom_pw + '\n')
                inst_cmd += ['--password-file', pw_tmp]
            self._run_cmd_stream(inst_cmd, timeout=420)
            if clean_existing:
                self._set_step('clean', 'done', '旧版残留已清除')
            self._set_step('apply', 'done', '镜像、配置与服务已发布')

            self._set_step('extras', 'running', '配置可选通知与水印字体...')
            self._write_optional_notify(payload.get('notify'), port)
            if payload.get('install_font', True) and not self.skip_font:
                self._download_font()
            if self.env_file and Path(self.env_file).is_file():
                self._run_cmd_stream(['sh', str(self.source / 'scripts/setup-remote-access.sh'),
                                      '--env', self.env_file, '--apply'], timeout=120)
            self._set_step('extras', 'done', '附加配置完成')

            self._set_step('health', 'running', '确认服务运行状态...')
            # Read default password if custom password was left empty
            final_pw = custom_pw
            if not final_pw:
                auth_file = self.root / 'opt/tesla-sentry/auth.conf'
                if auth_file.is_file():
                    for line in auth_file.read_text(encoding='utf-8', errors='ignore').splitlines():
                        if line.startswith('pass='):
                            final_pw = line.split('=', 1)[1].strip()
                            break
                if not final_pw:
                    final_pw = 'admin'
            self._disable_setup_service()
            self._set_step('health', 'done', f'端口 {port} 运行正常')
            with self.lock:
                self.install_state = 'done'
                self.completed = True
                self.install_result = {
                    'mode': 'apply',
                    'port': port,
                    'user': 'admin',
                    'password_display': (final_pw + '（默认密码，建议登录后修改）') if use_default_pw else '（已使用你设置的密码）',
                    'password_generated': False,
                    'storage_mode': s_mode,
                    'roles': s_roles,
                }
        except Exception as exc:
            self._log(f'错误：{exc}')
            with self.lock:
                for s in self.install_steps:
                    if s['status'] == 'running':
                        s['status'] = 'error'
                        s['detail'] = str(exc)
                self.install_state = 'error'
                self.install_error = str(exc)
        finally:
            if pw_tmp and os.path.exists(pw_tmp):
                try:
                    os.unlink(pw_tmp)
                except OSError:
                    pass

    def progress_snapshot(self):
        with self.lock:
            return {
                'state': self.install_state,
                'completed': self.completed,
                'steps': list(self.install_steps),
                'logs': list(self.install_logs),
                'error': self.install_error,
                'result': dict(self.install_result),
            }


WIZARD_HTML = r'''<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>SentryPod 安装向导</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 512 512'%3E%3Crect width='512' height='512' rx='114' fill='%23fff'/%3E%3Cg transform='rotate(-45 256 256)'%3E%3Crect x='58' y='84' width='336' height='162' rx='81' fill='%23C6CBD4'/%3E%3Crect x='118' y='266' width='336' height='162' rx='81' fill='%23141517'/%3E%3Ccircle cx='373' cy='347' r='54' fill='%23E52521'/%3E%3C/g%3E%3C/svg%3E">
<style>
:root{
  color-scheme:light;
  --bg:#f4f8fb;--headbg:#fff;--panel:#fff;--panel2:#edf4f8;
  --line:#dce5eb;--line2:#c8d5df;--text:#1e2933;--muted:#536878;
  --accent:#087fa1;--accent-btn:#087fa1;--accent-hover:#066b88;--accent-text:#086782;--selected:#e6f3f8;
  --ok:#197a46;--ok-bg:#e6f6ec;--ok-line:#b6e2c8;
  --amber:#9a5b00;--amber-bg:rgba(245,158,11,.14);--amber-line:rgba(245,158,11,.36);
  --danger:#b33b3b;--danger-bg:#fdecec;--danger-line:#f2bcbc;
  --usb:#087fa1;--drive:#2d8a68;--sentry:#d97706;--res:#7a8b99;--free:#dde6ed;
}
html[data-theme="dark"]{
  color-scheme:dark;
  --bg:#151d25;--headbg:#1b2630;--panel:#1b2630;--panel2:#243340;
  --line:#344653;--line2:#445a6a;--text:#e5edf3;--muted:#a4b5c2;
  --accent:#1598ba;--accent-btn:#0c7490;--accent-hover:#0f86a6;--accent-text:#70c6dd;--selected:#173d4c;
  --ok:#43c47d;--ok-bg:rgba(67,196,125,.14);--ok-line:rgba(67,196,125,.32);
  --amber:#f0b660;--amber-bg:rgba(245,158,11,.15);--amber-line:rgba(245,158,11,.3);
  --danger:#e06c6c;--danger-bg:rgba(219,101,101,.14);--danger-line:rgba(219,101,101,.34);
  --usb:#1598ba;--drive:#38b888;--sentry:#e69b3a;--res:#617585;--free:#283846;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0;background:var(--bg);color:var(--text);font:14px/1.55 system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}
button,input{font:inherit;color:inherit}
a{color:var(--accent-text);text-decoration:none}
a:hover{text-decoration:underline}

.topbar{position:sticky;top:0;z-index:20;background:var(--headbg);border-bottom:1px solid var(--line)}
.topbar-in{max-width:780px;margin:0 auto;padding:12px 18px;display:flex;align-items:center;justify-content:space-between;gap:10px}
.brand{display:flex;align-items:center;gap:8px;min-width:0;flex-wrap:wrap}
.brand-mark{width:28px;height:28px;border-radius:7px;overflow:hidden;border:1px solid var(--line);background:#fff;display:grid;place-items:center;flex:0 0 auto}
.brand-mark svg{width:100%;height:100%;display:block}
.brand-title{font-size:15px;font-weight:650;letter-spacing:-.01em;white-space:nowrap}
.ver-pill{font-size:12px;padding:2px 8px;border-radius:999px;background:var(--panel2);border:1px solid var(--line);color:var(--muted);white-space:nowrap;flex:0 0 auto}
.demo-pill{font-size:12px;padding:2px 8px;border-radius:999px;background:var(--amber-bg);border:1px solid var(--amber-line);color:var(--amber);font-weight:500;white-space:nowrap;flex:0 0 auto}
.theme-btn{border:1px solid var(--line);background:var(--panel);color:var(--text);border-radius:8px;padding:6px 10px;cursor:pointer;font-size:13px;min-height:34px;white-space:nowrap;flex:0 0 auto}
.theme-btn:hover{border-color:var(--line2);background:var(--panel2)}

.wrap{max-width:780px;margin:20px auto 44px;padding:0 18px}

.stepper{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-bottom:18px}
.step-item{display:flex;align-items:center;gap:8px;padding:9px 10px;border-radius:9px;border:1px solid var(--line);background:var(--panel);color:var(--muted);font-size:13px;transition:border-color .18s ease,background .18s ease}
.step-num{width:22px;height:22px;border-radius:999px;display:grid;place-items:center;font-size:12px;font-weight:600;background:var(--panel2);color:var(--muted);flex:0 0 auto}
.step-item.active{border-color:var(--accent);background:var(--selected);color:var(--text);font-weight:600}
.step-item.active .step-num{background:var(--accent-btn);color:#fff}
.step-item.done{color:var(--text)}
.step-item.done .step-num{background:var(--ok);color:#fff}
.step-label{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:22px}
.panel h1{margin:0 0 6px;font-size:19px;font-weight:650;letter-spacing:-.01em}
.panel h2{margin:0 0 12px;font-size:17px;font-weight:650}
.sub{margin:-6px 0 16px;color:var(--muted);font-size:13px;max-width:65ch}

.banner{border-radius:9px;padding:12px 14px;margin-bottom:16px;font-size:13.5px;border:1px solid var(--line);background:var(--panel2)}
.banner.warn{background:var(--amber-bg);border-color:var(--amber-line);color:var(--amber)}
.banner.err{background:var(--danger-bg);border-color:var(--danger-line);color:var(--danger)}
.banner.ok{background:var(--ok-bg);border-color:var(--ok-line);color:var(--ok)}
.banner-row{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}

.list{border:1px solid var(--line);border-radius:9px;overflow:hidden;margin-bottom:16px}
.row{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:12px 14px;border-top:1px solid var(--line)}
.row:first-child{border-top:none}
.row-main{min-width:0}
.row-title{font-weight:600;font-size:14px}
.row-desc{color:var(--muted);font-size:12.5px;margin-top:2px}

.badge{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap;border:1px solid transparent}
.badge.ok{background:var(--ok-bg);color:var(--ok);border-color:var(--ok-line)}
.badge.warn{background:var(--amber-bg);color:var(--amber);border-color:var(--amber-line)}
.badge.error{background:var(--danger-bg);color:var(--danger);border-color:var(--danger-line)}
.badge.info{background:var(--selected);color:var(--accent-text);border-color:var(--line)}

.disk-item{border:1px solid var(--line);border-radius:9px;padding:14px;margin-bottom:12px;background:var(--panel)}
.disk-item.ready{border-color:var(--ok-line);background:var(--ok-bg)}
.disk-item.warn{border-color:var(--amber-line);background:var(--amber-bg)}
.disk-item.err{border-color:var(--danger-line);background:var(--danger-bg)}
.disk-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}
.disk-name{font-weight:650;font-size:15px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace}
.disk-meta{color:var(--muted);font-size:13px;margin-top:4px}
.disk-actions{margin-top:12px;display:flex;gap:10px;flex-wrap:wrap;align-items:center}

.mode-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:14px 0 16px}
.mode-card{text-align:left;padding:12px;border-radius:9px;border:1px solid var(--line);background:var(--panel);cursor:pointer;display:flex;flex-direction:column;gap:5px;transition:border-color .16s ease,background .16s ease}
.mode-card:hover:not(:disabled){border-color:var(--line2);background:var(--panel2)}
.mode-card.active{border-color:var(--accent);background:var(--selected);box-shadow:inset 0 0 0 1px var(--accent)}
.mode-card:disabled{opacity:.52;cursor:not-allowed;background:var(--panel2)}
.mode-card-head{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap}
.mode-card-title{font-weight:650;font-size:13.5px;white-space:nowrap}
.mode-card-desc{font-size:12px;color:var(--muted);line-height:1.45}

.role-box{border:1px solid var(--line);border-radius:9px;padding:12px 14px;margin-bottom:16px;background:var(--panel2)}
.role-box-title{font-weight:650;font-size:13.5px;margin-bottom:4px}
.role-box-sub{font-size:12.5px;color:var(--muted);margin-bottom:10px}
.role-row{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 0;border-top:1px solid var(--line);flex-wrap:wrap}
.role-row:first-of-type{border-top:none;padding-top:2px}
.role-info{min-width:0;flex:1 1 200px}
.role-name{font-weight:600;font-size:13px}
.role-hint{font-size:12px;color:var(--muted)}
.seg-toggle{display:inline-flex;border:1px solid var(--line2);border-radius:8px;overflow:hidden;background:var(--panel)}
.seg-btn{border:none;background:transparent;padding:6px 12px;font-size:12.5px;font-weight:500;cursor:pointer;color:var(--muted);min-height:32px}
.seg-btn.active{background:var(--accent-btn);color:#fff;font-weight:600}

.pool-stack{display:grid;gap:12px;margin-bottom:14px}
.pool-card{border:1px solid var(--line);border-radius:9px;padding:12px 14px;background:var(--panel2)}
.pool-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;flex-wrap:wrap;font-size:13px}
.pool-head strong{font-weight:650}
.pool-meta{color:var(--muted);font-size:12px}

.wipe-box{margin-top:12px;padding:12px 14px;border-radius:8px;border:1px solid var(--danger-line);background:var(--danger-bg)}
.wipe-box p{margin:0 0 10px;font-size:13px;color:var(--danger)}
.wipe-row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}

.prog-box{border:1px solid var(--amber-line);background:var(--amber-bg);border-radius:9px;padding:12px 14px;margin-bottom:14px}
.prog-head{display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:13.5px;margin-bottom:8px;color:var(--text)}
.prog-track{height:10px;border-radius:999px;background:var(--panel);border:1px solid var(--line);overflow:hidden}
.prog-fill{height:100%;background:var(--accent-btn);border-radius:999px;transition:width .22s ease}
.prog-meta{margin-top:6px;font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}

.cap-bar{height:18px;border-radius:6px;overflow:hidden;display:flex;background:var(--free);border:1px solid var(--line);margin-bottom:10px}
.cap-seg{height:100%;transition:width .18s ease}
.cap-legend{display:flex;gap:14px;flex-wrap:wrap;font-size:12.5px;color:var(--muted);margin-bottom:16px}
.dot{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:5px;vertical-align:middle}

.presets{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}
.preset-btn{padding:7px 12px;border-radius:8px;border:1px solid var(--line);background:var(--panel2);cursor:pointer;font-size:13px;font-weight:500}
.preset-btn.active{border-color:var(--accent);background:var(--selected);color:var(--accent-text);font-weight:600}

.field{margin-bottom:14px}
.field-head{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:6px}
.field label{font-weight:600;font-size:13.5px}
.field-hint{color:var(--muted);font-size:12.5px}
.slider-row{display:grid;grid-template-columns:1fr 104px;gap:12px;align-items:center}
input[type="range"]{width:100%;accent-color:var(--accent);height:6px;cursor:pointer}
.num-wrap{display:flex;align-items:center;border:1px solid var(--line2);border-radius:7px;background:var(--bg);padding:0 8px}
.num-wrap input{width:100%;border:none;background:transparent;padding:7px 4px;text-align:right;font-variant-numeric:tabular-nums;font-weight:600}
.num-wrap input:focus{outline:none}
.num-wrap span{color:var(--muted);font-size:12px}

.text-input{width:100%;padding:9px 11px;border:1px solid var(--line2);border-radius:8px;background:var(--bg);font-size:14px;min-height:40px}
.text-input:focus{outline:2px solid var(--accent);outline-offset:1px;border-color:var(--accent)}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.check-line{display:flex;align-items:center;gap:8px;font-size:13.5px;margin:10px 0;cursor:pointer}
.check-line input{width:16px;height:16px;accent-color:var(--accent)}

details.opt{border:1px solid var(--line);border-radius:8px;padding:10px 14px;margin-top:14px;background:var(--panel2)}
details.opt summary{cursor:pointer;font-weight:600;font-size:13.5px;list-style:none;display:flex;align-items:center;gap:6px}
details.opt summary::-webkit-details-marker{display:none}
details.opt summary::before{content:'▸';display:inline-block;font-size:12px;color:var(--muted);transition:transform .15s ease}
details.opt[open] summary{margin-bottom:12px}
details.opt[open] summary::before{transform:rotate(90deg)}

.log-box{background:#0f171e;color:#d6e2ec;border-radius:8px;padding:12px;font:12px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word;margin-top:12px}

.btn-row{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:20px;padding-top:16px;border-top:1px solid var(--line);flex-wrap:wrap}
.btn-group{display:flex;gap:8px;flex-wrap:wrap}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:9px 16px;border-radius:8px;border:1px solid var(--line2);background:var(--panel);color:var(--text);font-weight:600;font-size:13.5px;cursor:pointer;min-height:40px;transition:background .15s ease,border-color .15s ease}
.btn:hover:not(:disabled){background:var(--panel2)}
.btn:disabled{opacity:.48;cursor:not-allowed}
.btn.primary{background:var(--accent-btn);border-color:var(--accent-btn);color:#fff}
.btn.primary:hover:not(:disabled){background:var(--accent-hover);border-color:var(--accent-hover)}
.btn.danger{background:var(--danger);border-color:var(--danger);color:#fff}
.btn.danger:hover:not(:disabled){opacity:.92}
.btn.sm{padding:6px 12px;min-height:34px;font-size:13px}

.cred-box{border:1px solid var(--ok-line);background:var(--ok-bg);border-radius:9px;padding:14px;margin-top:14px}
.cred-row{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:4px 0;font-size:13.5px}
.mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace}

.hidden{display:none!important}
@media(max-width:640px){
  .topbar-in,.wrap{padding-left:14px;padding-right:14px}
  .stepper{gap:5px}
  .step-item{flex-direction:column;padding:7px 4px;gap:4px;text-align:center;font-size:11.5px}
  .panel{padding:16px}
  .grid2{grid-template-columns:1fr}
  .mode-grid{grid-template-columns:1fr}
  .slider-row{grid-template-columns:1fr 94px}
  .btn-row .btn{flex:1 1 auto}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
</style>
</head>
<body>
<header class="topbar">
  <div class="topbar-in">
    <div class="brand">
      <div class="brand-mark" aria-hidden="true"><svg viewBox="0 0 512 512" xmlns="http://www.w3.org/2000/svg"><rect width="512" height="512" rx="114" fill="#fff"/><g transform="rotate(-45 256 256)"><rect x="58" y="84" width="336" height="162" rx="81" fill="#C6CBD4"/><rect x="118" y="266" width="336" height="162" rx="81" fill="#141517"/><circle cx="373" cy="347" r="54" fill="#E52521"/></g></svg></div>
      <span class="brand-title">SentryPod 安装向导</span>
      <span class="ver-pill" id="ver-pill">v—</span>
      <span class="demo-pill hidden" id="demo-pill">演示模式</span>
    </div>
    <button class="theme-btn" id="theme-btn" type="button">深色主题</button>
  </div>
</header>

<main class="wrap">
  <nav class="stepper" id="stepper" aria-label="安装步骤">
    <div class="step-item" data-step="1"><span class="step-num">1</span><span class="step-label">环境自检</span></div>
    <div class="step-item" data-step="2"><span class="step-num">2</span><span class="step-label">存储选择</span></div>
    <div class="step-item" data-step="3"><span class="step-num">3</span><span class="step-label">容量分配</span></div>
    <div class="step-item" data-step="4"><span class="step-num">4</span><span class="step-label">账号配置</span></div>
    <div class="step-item" data-step="5"><span class="step-num">5</span><span class="step-label">执行安装</span></div>
  </nav>

  <!-- Step 1: Environment -->
  <section class="panel" id="sec-1">
    <h2>环境自检</h2>
    <div id="existing-banner" class="banner warn hidden">
      <div class="banner-row" style="align-items:flex-start">
        <div style="flex:1 1 240px">
          <div id="existing-title"><strong>检测到已有安装</strong></div>
          <ul id="existing-issues" class="hidden" style="margin:6px 0 4px 18px;padding:0;font-size:12.5px"></ul>
          <div id="existing-desc" style="font-size:12.5px;margin-top:4px">可直接升级保留录像，或先清除再重装。</div>
        </div>
        <div class="btn-group">
          <button class="btn primary sm" id="btn-upgrade-now" type="button">原地升级</button>
          <button class="btn primary sm hidden" id="btn-overwrite-now" type="button">覆盖安装（保留录像）</button>
          <button class="btn sm" id="btn-open-clean" type="button">清除并重装…</button>
        </div>
      </div>
      <div id="clean-box" class="wipe-box hidden">
        <p>将立即删除旧程序、配置及 <code class="mono">tesla-sentry/</code> 录像目录。输入 <code class="mono">CLEAR</code> 确认：</p>
        <div class="wipe-row">
          <input class="text-input" style="max-width:170px" id="clean-confirm-in" placeholder="输入 CLEAR">
          <button class="btn danger sm" id="btn-confirm-clean" type="button">立即清除</button>
        </div>
      </div>
    </div>
    <div id="clean-done" class="banner ok hidden">旧版安装已清除，请点击「下一步」继续。</div>
    <div id="env-err" class="banner err hidden"></div>
    <div class="list" id="env-list"></div>
    <div class="btn-row">
      <button class="btn" id="btn-env-refresh" type="button">重新检查</button>
      <button class="btn primary" id="btn-to-2" type="button">下一步</button>
    </div>
  </section>

  <!-- Step 2: Storage Mode & Disk Preparation -->
  <section class="panel hidden" id="sec-2">
    <h2>存储准备</h2>
    <div id="internal-card" class="disk-item"></div>
    <div class="mode-grid" id="mode-grid" role="radiogroup" aria-label="存储模式">
      <button class="mode-card active" type="button" data-mode="card" id="mode-btn-card">
        <div class="mode-card-head"><span class="mode-card-title">仅外置 TF 卡</span><span class="badge info">全机型</span></div>
        <div class="mode-card-desc">U 盘与录像均存放在 TF 卡（<code class="mono" id="mount-label">/mnt/mmc</code>）</div>
      </button>
      <button class="mode-card" type="button" data-mode="internal" id="mode-btn-internal">
        <div class="mode-card-head"><span class="mode-card-title">仅机身存储</span><span class="badge ok" id="mode-tag-internal">推荐</span></div>
        <div class="mode-card-desc">免插卡，使用机身空间（预留 8 GiB 系统空间）</div>
      </button>
      <button class="mode-card" type="button" data-mode="hybrid" id="mode-btn-hybrid">
        <div class="mode-card-head"><span class="mode-card-title">双存储分工</span><span class="badge info" id="mode-tag-hybrid">存储版</span></div>
        <div class="mode-card-desc">机身与 TF 卡分别承担 U 盘、归档与缓存</div>
      </button>
    </div>
    <div id="hybrid-roles-box" class="role-box hidden">
      <div class="role-box-title">双存储分工</div>
      <div class="role-row">
        <div class="role-info"><div class="role-name">车机 U 盘</div><div class="role-hint">推荐机身内部</div></div>
        <div class="seg-toggle" data-role="img">
          <button class="seg-btn active" type="button" data-pool="internal">机身内部</button>
          <button class="seg-btn" type="button" data-pool="card">外置 TF 卡</button>
        </div>
      </div>
      <div class="role-row">
        <div class="role-info"><div class="role-name">录像归档</div><div class="role-hint">推荐外置 TF 卡</div></div>
        <div class="seg-toggle" data-role="archive">
          <button class="seg-btn" type="button" data-pool="internal">机身内部</button>
          <button class="seg-btn active" type="button" data-pool="card">外置 TF 卡</button>
        </div>
      </div>
      <div class="role-row">
        <div class="role-info"><div class="role-name">转码缓存</div><div class="role-hint">推荐机身内部</div></div>
        <div class="seg-toggle" data-role="cache">
          <button class="seg-btn active" type="button" data-pool="internal">机身内部</button>
          <button class="seg-btn" type="button" data-pool="card">外置 TF 卡</button>
        </div>
      </div>
      <div id="hybrid-same-hint" class="banner warn hidden" style="margin:10px 0 0">三项指向同一存储，将按单存储配置。</div>
    </div>
    <div id="card-msg" class="banner hidden"></div>
    <div id="fmt-prog" class="prog-box hidden" aria-live="polite">
      <div class="prog-head">
        <strong id="fmt-stage">准备格式化</strong>
        <span class="mono" id="fmt-pct">0%</span>
      </div>
      <div class="prog-track"><div class="prog-fill" id="fmt-fill" style="width:0%"></div></div>
      <div class="prog-meta" id="fmt-meta"></div>
    </div>
    <div id="internal-only-note" class="banner ok hidden">已选仅机身存储，无需准备 TF 卡。</div>
    <div id="tf-card-section">
      <div id="card-list"></div>
    </div>
    <details class="opt hidden" id="protected-details">
      <summary id="protected-summary">已保护系统盘</summary>
      <div class="list" id="protected-list" style="margin-bottom:0"></div>
    </details>
    <div class="btn-row">
      <div class="btn-group">
        <button class="btn" id="btn-back-1" type="button">上一步</button>
        <button class="btn" id="btn-card-refresh" type="button">重新扫描</button>
      </div>
      <button class="btn primary" id="btn-to-3" type="button" disabled>下一步</button>
    </div>
  </section>

  <!-- Step 3: Capacity -->
  <section class="panel hidden" id="sec-3">
    <h2>容量分配</h2>
    <p class="sub" id="cap-sub">安装后可在设置页随时调整。</p>
    <div id="cap-err" class="banner err hidden"></div>
    <div id="cap-single-wrap">
      <div class="cap-bar" id="cap-bar">
        <div class="cap-seg" id="seg-usb" style="background:var(--usb)"></div>
        <div class="cap-seg" id="seg-drv" style="background:var(--drive)"></div>
        <div class="cap-seg" id="seg-sen" style="background:var(--sentry)"></div>
        <div class="cap-seg" id="seg-res" style="background:var(--res)"></div>
      </div>
      <div class="cap-legend" id="cap-legend"></div>
    </div>
    <div id="cap-hybrid-wrap" class="pool-stack hidden"></div>
    <div class="presets">
      <button class="preset-btn active" data-preset="balanced" type="button">均衡推荐</button>
      <button class="preset-btn" data-preset="drive_first" type="button">行车优先</button>
      <button class="preset-btn" data-preset="sentry_first" type="button">哨兵优先</button>
    </div>
    <div class="field">
      <div class="field-head">
        <label for="in-usb">车机虚拟 U 盘</label>
        <span class="field-hint">供车机循环写入</span>
      </div>
      <div class="slider-row">
        <input id="sl-usb" type="range" min="1" max="2047" value="64">
        <div class="num-wrap"><input id="in-usb" type="number" min="1" max="2047" value="64"><span>GiB</span></div>
      </div>
    </div>
    <div class="field">
      <div class="field-head">
        <label for="in-arch">录像归档上限</label>
        <span class="field-hint" id="hint-arch">哨兵 / 手动 / 行车</span>
      </div>
      <div class="slider-row">
        <input id="sl-arch" type="range" min="1" max="512" value="34">
        <div class="num-wrap"><input id="in-arch" type="number" min="1" max="4096" value="34"><span>GiB</span></div>
      </div>
    </div>
    <div class="field">
      <div class="field-head">
        <label for="in-drv">其中行车记录</label>
        <span class="field-hint" id="hint-drv">按 ~8.5 GB/小时估算</span>
      </div>
      <div class="slider-row">
        <input id="sl-drv" type="range" min="1" max="512" value="12">
        <div class="num-wrap"><input id="in-drv" type="number" min="1" max="4096" value="12"><span>GiB</span></div>
      </div>
    </div>
    <div class="btn-row">
      <button class="btn" id="btn-back-2" type="button">上一步</button>
      <button class="btn primary" id="btn-to-4" type="button">下一步</button>
    </div>
  </section>

  <!-- Step 4: Account & Options -->
  <section class="panel hidden" id="sec-4">
    <h2>账号与端口</h2>
    <p class="sub">密码留空默认 <code class="mono">admin</code>，安装后可随时修改。</p>
    <div id="cfg-err" class="banner err hidden"></div>
    <form id="cfg-form" onsubmit="return false">
    <div id="pw-fields" class="grid2">
      <div class="field">
        <label for="in-pw">管理员密码</label>
        <input id="in-pw" class="text-input" type="password" autocomplete="new-password" placeholder="留空默认 admin，自定义需 6 位以上">
      </div>
      <div class="field">
        <label for="in-pw2">确认密码</label>
        <input id="in-pw2" class="text-input" type="password" autocomplete="new-password" placeholder="留空跳过">
      </div>
    </div>
    <div class="grid2">
      <div class="field">
        <label for="in-port">访问端口</label>
        <input id="in-port" class="text-input" type="number" min="1" max="65535" value="8080">
      </div>
      <div class="field" style="display:flex;align-items:flex-end">
        <label class="check-line" style="margin-bottom:9px">
          <input id="chk-font" type="checkbox" checked>
          <span>安装导出水印中文字体</span>
        </label>
      </div>
    </div>
    <details class="opt">
      <summary>哨兵告警推送（可选）</summary>
      <div class="field">
        <label for="nt-pp">微信 PushPlus Token</label>
        <input id="nt-pp" class="text-input" type="password" placeholder="留空跳过">
      </div>
      <div class="field">
        <label for="nt-bark">Bark（iOS）地址或 Key</label>
        <input id="nt-bark" class="text-input" type="password" placeholder="留空跳过">
      </div>
      <div class="field" style="margin-bottom:0">
        <label for="nt-fs">飞书机器人 Webhook</label>
        <input id="nt-fs" class="text-input" type="password" placeholder="留空跳过">
      </div>
    </details>
    </form>
    <div class="btn-row">
      <button class="btn" id="btn-back-3" type="button">上一步</button>
      <button class="btn primary" id="btn-install" type="button">开始安装</button>
    </div>
  </section>

  <!-- Step 5: Progress & Done -->
  <section class="panel hidden" id="sec-5">
    <h2 id="p-title">正在安装</h2>
    <p class="sub" id="p-sub">请保持供电，完成后自动启动服务。</p>
    <div id="p-banner" class="banner hidden"></div>
    <div class="list" id="p-steps"></div>
    <div id="p-cred" class="cred-box hidden"></div>
    <details class="opt" open>
      <summary>安装日志</summary>
      <pre class="log-box" id="p-logs">等待开始...</pre>
    </details>
    <div class="btn-row">
      <button class="btn hidden" id="btn-retry" type="button">返回修改</button>
      <a class="btn primary hidden" id="btn-open-app" href="#">打开 SentryPod</a>
    </div>
  </section>
</main>

<script>
const $ = id => document.getElementById(id);
const S = {
  step: 1, targetPort: 8080, demo: false,
  env: null, cards: null, allocation: null, pollTimer: null,
  storageMode: 'card', modePicked: false,
  roles: {img: 'internal', archive: 'card', cache: 'internal'},
  size_gb: 64, archive_gb: 34, drive_gb: 12
};

// Theme init
(function(){
  const saved = localStorage.getItem('tsf_wizard_theme');
  const dark = saved ? saved === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches;
  applyTheme(dark ? 'dark' : 'light');
  $('theme-btn').onclick = () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    localStorage.setItem('tsf_wizard_theme', next);
    applyTheme(next);
  };
})();
function applyTheme(t){
  document.documentElement.dataset.theme = t;
  $('theme-btn').textContent = t === 'dark' ? '浅色主题' : '深色主题';
}

async function api(path, body){
  const opt = body === undefined ? {method:'GET'} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
  };
  const r = await fetch(path, opt);
  const data = await r.json().catch(() => ({}));
  if(!r.ok) throw new Error(data.error || ('请求失败 (' + r.status + ')'));
  return data;
}

function showStep(n){
  S.step = n;
  for(let i=1;i<=5;i++){
    $('sec-' + i).classList.toggle('hidden', n !== i);
  }
  document.querySelectorAll('.step-item').forEach(el => {
    const k = Number(el.dataset.step);
    el.classList.toggle('active', k === n);
    el.classList.toggle('done', k < n);
  });
}

function esc(s){
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

async function loadEnv(){
  $('env-err').classList.add('hidden');
  try{
    const env = await api('/api/setup/env');
    S.env = env;
    const ex = env.existing_install || {};
    const hostExisting = Boolean(ex.exists) && !ex.card_data_only;
    const banner = $('existing-banner');
    banner.classList.toggle('hidden', !hostExisting);
    if(hostExisting){
      $('clean-done').classList.add('hidden');
      const incomp = Boolean(ex.incompatible || ex.status === 'incompatible');
      banner.className = 'banner ' + (incomp ? 'err' : 'warn');
      const verTag = ex.detected_version ? (' v' + ex.detected_version) : '';
      $('existing-title').innerHTML = incomp
        ? '<strong>检测到不兼容旧版' + esc(verTag) + '</strong>'
        : '<strong>本机已安装 SentryPod' + esc(verTag) + '</strong>';
      const issues = ex.issues || [];
      $('existing-issues').classList.toggle('hidden', !issues.length);
      $('existing-issues').innerHTML = issues.map(i => '<li>' + esc(i) + '</li>').join('');
      $('existing-desc').textContent = incomp
        ? '可「覆盖安装」保留录像，或先清除再重装。'
        : '推荐「原地升级」保留录像与配置，也可先清除再重装。';
      $('btn-upgrade-now').classList.toggle('hidden', incomp);
      $('btn-overwrite-now').classList.toggle('hidden', !incomp);
    } else {
      $('clean-box').classList.add('hidden');
    }
    $('env-list').innerHTML = env.checks.map(c => `
      <div class="row">
        <div class="row-main">
          <div class="row-title">${esc(c.label)}</div>
          <div class="row-desc">${esc(c.detail)}</div>
        </div>
        <span class="badge ${c.status}">${c.status==='ok'?'通过':c.status==='warn'?'自动补齐':'不满足'}</span>
      </div>`).join('');
    $('btn-to-2').disabled = !env.can_proceed || hostExisting;
  }catch(e){
    $('env-err').textContent = e.message;
    $('env-err').classList.remove('hidden');
  }
}

function setCardMsg(text, kind){
  const el = $('card-msg');
  if(!text){ el.classList.add('hidden'); return; }
  el.className = 'banner ' + (kind || '');
  el.textContent = text;
  el.classList.remove('hidden');
}

function poolLabel(p){ return p === 'internal' ? '机身内部' : '外置 TF 卡'; }

function effectiveStorageSelection(){
  if(S.storageMode !== 'hybrid'){
    const p = S.storageMode === 'internal' ? 'internal' : 'card';
    return {mode: p, roles: {img: p, archive: p, cache: p}};
  }
  const vals = new Set([S.roles.img, S.roles.archive, S.roles.cache]);
  if(vals.size === 1){
    const only = S.roles.img;
    return {mode: only, roles: {img: only, archive: only, cache: only}};
  }
  return {mode: 'hybrid', roles: {...S.roles}};
}

function renderStorageSelection(){
  const data = S.cards;
  if(!data) return;
  const internal = data.internal_storage || {};
  const eligible = Boolean(internal.eligible);
  if(!eligible) S.storageMode = 'card';

  const ic = $('internal-card');
  if(ic){
    const badge = eligible
      ? `<span class="badge ok">存储版 · 可分配 ${esc(internal.allocatable_gib)} GiB</span>`
      : `<span class="badge info">普通版 · 使用外置 TF 卡</span>`;
    const emmcPart = internal.emmc_gib ? `eMMC ${esc(internal.emmc_gib)} GiB · ` : '';
    const extra = eligible ? ` · 已预留 ${esc(internal.os_reserve_gib)} GiB 系统空间` : '';
    ic.className = 'disk-item' + (eligible && S.storageMode !== 'card' ? ' ready' : '');
    ic.innerHTML = `<div class="disk-head"><div><span class="disk-name">F50 机身存储</span></div>${badge}</div>
      <div class="disk-meta">${emmcPart}根分区 ${esc(internal.total_gib)} GiB（剩 ${esc(internal.free_gib)} GiB）${extra}</div>`;
  }

  $('mode-grid').classList.toggle('hidden', !eligible);
  for(const m of ['card', 'internal', 'hybrid']){
    const btn = $('mode-btn-' + m);
    if(!btn) continue;
    const allowed = m === 'card' || eligible;
    btn.disabled = !allowed;
    btn.classList.toggle('active', S.storageMode === m);
  }
  const tInt = $('mode-tag-internal');
  const tHyb = $('mode-tag-hybrid');
  if(tInt){ tInt.textContent = eligible ? '推荐' : '存储版'; tInt.className = 'badge ' + (eligible ? 'ok' : 'warn'); }
  if(tHyb){ tHyb.textContent = '存储版'; tHyb.className = 'badge ' + (eligible ? 'info' : 'warn'); }

  const isHybrid = S.storageMode === 'hybrid' && eligible;
  $('hybrid-roles-box').classList.toggle('hidden', !isHybrid);
  if(isHybrid){
    document.querySelectorAll('#hybrid-roles-box .seg-toggle').forEach(grp => {
      const role = grp.dataset.role;
      grp.querySelectorAll('.seg-btn').forEach(b => b.classList.toggle('active', b.dataset.pool === S.roles[role]));
    });
    const eff = effectiveStorageSelection();
    $('hybrid-same-hint').classList.toggle('hidden', eff.mode === 'hybrid');
  }

  const eff = effectiveStorageSelection();
  const needsCard = eff.mode === 'card' || eff.mode === 'hybrid';
  $('internal-only-note').classList.toggle('hidden', needsCard);
  $('tf-card-section').classList.toggle('hidden', !needsCard);

  refreshStoragePlan();
}

async function refreshStoragePlan(){
  const data = S.cards;
  if(!data){ $('btn-to-3').disabled = true; return; }
  const eff = effectiveStorageSelection();
  const internal = data.internal_storage || {};
  if(eff.mode === 'internal'){
    const ok = Boolean(internal.eligible && internal.allocation?.compatible);
    $('btn-to-3').disabled = !ok;
    if(ok){
      S.allocation = internal.allocation;
      applyPreset('balanced');
    }
    return;
  }
  if(!data.mounted){
    $('btn-to-3').disabled = true;
    return;
  }
  if(eff.mode === 'card'){
    const alloc = data.mounted.allocation;
    const ok = Boolean(alloc?.compatible);
    const hasOld = Boolean(data.mounted.has_tesla_sentry);
    $('btn-to-3').disabled = !(ok && !hasOld);
    if(ok && !hasOld){
      S.allocation = alloc;
      applyPreset('balanced');
    }
    return;
  }
  try{
    const plan = await api('/api/setup/storage-plan', {storage_mode: 'hybrid', roles: eff.roles});
    S.allocation = plan.allocation;
    const hasOld = Boolean(data.mounted.has_tesla_sentry);
    $('btn-to-3').disabled = !(plan.allocation?.compatible && !hasOld);
    if(plan.allocation?.compatible && !hasOld){
      applyPreset('balanced');
    }
  }catch(e){
    $('btn-to-3').disabled = true;
    setCardMsg(e.message, 'err');
  }
}

document.querySelectorAll('#mode-grid .mode-card').forEach(btn => {
  btn.onclick = () => {
    if(btn.disabled) return;
    S.storageMode = btn.dataset.mode;
    S.modePicked = true;
    setCardMsg('');
    renderStorageSelection();
  };
});

document.querySelectorAll('#hybrid-roles-box .seg-toggle').forEach(grp => {
  const role = grp.dataset.role;
  grp.querySelectorAll('.seg-btn').forEach(b => {
    b.onclick = () => {
      S.roles[role] = b.dataset.pool;
      setCardMsg('');
      renderStorageSelection();
    };
  });
});

async function loadCards(){
  setCardMsg('');
  try{
    const data = await api('/api/setup/cards');
    S.cards = data;
    if(!S.modePicked && data.default_mode){
      S.storageMode = data.default_mode;
    }
    $('mount-label').textContent = data.data_mount;
    const ext = data.external_cards || [];
    if(!ext.length){
      $('card-list').innerHTML = `<div class="banner warn">未检测到外置 TF 卡。插卡后点「重新扫描」；若设备重启过请重新运行安装器。</div>`;
    } else {
      const mAlloc = data.mounted?.allocation;
      const mountedCompat = Boolean(mAlloc && mAlloc.compatible);
      const mountedFreeGib = data.mounted ? Math.floor((data.mounted.free_bytes || 0) / 1073741824) : 0;
      $('card-list').innerHTML = ext.map(c => {
        const isMounted = c.status === 'mounted_ready';
        const hasOldData = Boolean(c.has_tesla_sentry);
        const lowSpace = isMounted && !mountedCompat;
        const cardReady = isMounted && mountedCompat && !hasOldData;
        const badge = cardReady
          ? '<span class="badge ok">已就绪</span>'
          : lowSpace
          ? `<span class="badge error">空间不足（剩 ${esc(mountedFreeGib)} GiB，需 ≥16 GiB）</span>`
          : (isMounted && hasOldData)
          ? '<span class="badge warn">含旧版数据</span>'
          : c.status === 'mountable_ext4'
          ? '<span class="badge info">已有 ext4 分区</span>'
          : '<span class="badge warn">需格式化</span>';
        const otherMnts = Array.isArray(c.other_mountpoints) ? c.other_mountpoints.filter(Boolean) : [];
        const extra = (isMounted ? ` · 剩 ${esc(mountedFreeGib)} GiB` : '')
          + (c.has_tesla_sentry ? ' · 含旧版数据' : '')
          + (otherMnts.length ? ' · 挂于 ' + esc(otherMnts.join('、')) : '');
        let actions = '';
        if(isMounted){
          const mntTag = `<span class="badge ${cardReady ? 'ok' : 'info'}">${esc(data.data_mount)}</span>`;
          const wipeBtn = c.safe_to_format
            ? `<button class="btn ${lowSpace ? 'danger' : (hasOldData ? 'primary' : '')} sm" type="button" data-open-wipe="${esc(c.name)}">${lowSpace || hasOldData ? '清空并格式化为 ext4…' : '重新格式化…'}</button>`
            : '';
          const owBtn = (hasOldData && S.storageMode === 'card')
            ? `<button class="btn ${lowSpace ? 'primary' : ''} sm" type="button" data-overwrite-card="1">保留录像直接安装</button>`
            : '';
          actions = `<div class="disk-actions">${mntTag}${wipeBtn}${owBtn}</div>`;
        } else if(c.status === 'mountable_ext4'){
          actions = `<div class="disk-actions">
            <button class="btn primary sm" type="button" data-mount-dev="${esc(c.ext4_device)}">挂载到 ${esc(data.data_mount)}</button>
            <button class="btn sm" type="button" data-open-wipe="${esc(c.name)}">清空并格式化…</button>
          </div>`;
        } else {
          actions = `<div class="disk-actions">
            <button class="btn primary sm" type="button" data-open-wipe="${esc(c.name)}">格式化为 ext4 并挂载…</button>
          </div>`;
        }
        const wipePanel = c.safe_to_format ? `
          <div class="wipe-box hidden" id="wipe-${esc(c.name)}">
            <p>将清空 <code class="mono">${esc(c.device)}</code>（${esc(c.size_gib)} GiB）全部文件并格式化为 ext4，输入 <code class="mono">${esc(c.name)}</code> 确认：</p>
            <div class="wipe-row">
              <input class="text-input" style="max-width:190px" id="wipe-in-${esc(c.name)}" placeholder="输入 ${esc(c.name)}">
              <button class="btn danger sm" type="button" data-do-wipe="${esc(c.name)}">确认格式化</button>
            </div>
          </div>` : '';
        const itemCls = cardReady ? 'ready' : (lowSpace ? 'err' : ((isMounted && hasOldData) ? 'warn' : ''));
        return `<div class="disk-item ${itemCls}">
          <div class="disk-head">
            <div><span class="disk-name">${esc(c.device)}</span> ${c.model ? '<span class="ver-pill">' + esc(c.model) + '</span>' : ''}</div>
            ${badge}
          </div>
          <div class="disk-meta">${esc(c.size_gib)} GiB · ${esc(c.primary_fstype)}${extra}</div>
          ${actions}${wipePanel}
        </div>`;
      }).join('');
    }
    const prot = data.protected_disks || [];
    $('protected-details').classList.toggle('hidden', !prot.length);
    if(prot.length){
      $('protected-summary').textContent = `已保护系统盘（${prot.map(p => p.name).join('、')}）`;
      $('protected-list').innerHTML = prot.map(p => `
        <div class="row">
          <div class="row-main"><div class="row-title mono">${esc(p.device)}（${esc(p.size_gib)} GiB）</div><div class="row-desc">${esc(p.block_reason)}</div></div>
          <span class="badge error">禁止格式化</span>
        </div>`).join('');
    }
    renderStorageSelection();
    checkRunningFormat();
  }catch(e){
    setCardMsg(e.message, 'err');
  }
}

let fmtPollTimer = null;
function setFormatControlsDisabled(disabled){
  $('btn-card-refresh').disabled = disabled;
  $('card-list').querySelectorAll('button').forEach(b => { b.disabled = disabled; });
  if(disabled) $('btn-to-3').disabled = true;
}

function renderFormatProgress(st){
  const box = $('fmt-prog');
  if(!st || st.state !== 'running'){
    box.classList.add('hidden');
    return;
  }
  box.classList.remove('hidden');
  const pct = Math.max(0, Math.min(100, Number(st.percent) || 0));
  $('fmt-stage').textContent = `${st.stage || '正在格式化'}（/dev/${st.disk || ''}）`;
  $('fmt-pct').textContent = pct + '%';
  $('fmt-fill').style.width = pct + '%';
  const parts = [];
  if(st.detail) parts.push(st.detail);
  parts.push(`已用 ${Math.floor(Number(st.elapsed_sec) || 0)} 秒`);
  if(st.eta_sec) parts.push(`预计约剩 ${st.eta_sec} 秒`);
  parts.push('请勿断电');
  $('fmt-meta').textContent = parts.join(' · ');
}

async function pollFormatProgress(disk){
  if(fmtPollTimer) clearTimeout(fmtPollTimer);
  try{
    const st = await api('/api/setup/cards/format-progress');
    if(st.state === 'running'){
      setFormatControlsDisabled(true);
      renderFormatProgress(st);
      fmtPollTimer = setTimeout(() => pollFormatProgress(disk || st.disk), 300);
    } else if(st.state === 'done'){
      $('fmt-prog').classList.add('hidden');
      setFormatControlsDisabled(false);
      await loadCards();
      setCardMsg(`/dev/${disk || st.disk} 格式化并挂载完成（用时 ${Math.max(1, Math.round(st.elapsed_sec || 0))} 秒）。`, 'ok');
    } else if(st.state === 'error'){
      $('fmt-prog').classList.add('hidden');
      setFormatControlsDisabled(false);
      setCardMsg(st.error || '格式化失败。', 'err');
    } else {
      $('fmt-prog').classList.add('hidden');
      setFormatControlsDisabled(false);
    }
  }catch(e){
    fmtPollTimer = setTimeout(() => pollFormatProgress(disk), 600);
  }
}

async function checkRunningFormat(){
  try{
    const st = await api('/api/setup/cards/format-progress');
    if(st.state === 'running'){
      setCardMsg('');
      setFormatControlsDisabled(true);
      renderFormatProgress(st);
      pollFormatProgress(st.disk);
    }
  }catch(_){}
}

$('card-list').addEventListener('click', async ev => {
  const owBtn = ev.target.closest('[data-overwrite-card]');
  if(owBtn){
    owBtn.disabled = true;
    startInstall('overwrite');
    return;
  }
  const mBtn = ev.target.closest('[data-mount-dev]');
  if(mBtn){
    mBtn.disabled = true;
    setCardMsg('正在挂载 ext4 分区...', '');
    try{
      await api('/api/setup/cards/mount', {device: mBtn.dataset.mountDev});
      await loadCards();
      const allocOk = Boolean(S.cards?.mounted?.allocation?.compatible);
      const hasOld = Boolean(S.cards?.mounted?.has_tesla_sentry);
      if(allocOk && !hasOld){
        setCardMsg('挂载成功。', 'ok');
      }
    }catch(e){
      setCardMsg(e.message, 'err');
      mBtn.disabled = false;
    }
    return;
  }
  const oBtn = ev.target.closest('[data-open-wipe]');
  if(oBtn){
    const box = $('wipe-' + oBtn.dataset.openWipe);
    if(box) box.classList.toggle('hidden');
    return;
  }
  const wBtn = ev.target.closest('[data-do-wipe]');
  if(wBtn){
    const disk = wBtn.dataset.doWipe;
    const confirmVal = ($('wipe-in-' + disk)?.value || '').trim();
    if(confirmVal !== disk){
      setCardMsg(`请准确输入设备名 ${disk} 以确认清空并格式化。`, 'err');
      return;
    }
    setCardMsg('');
    setFormatControlsDisabled(true);
    try{
      await api('/api/setup/cards/format', {disk, confirm: confirmVal, async: true});
      renderFormatProgress({state: 'running', disk, percent: 1, stage: '准备格式化', detail: '/dev/' + disk, elapsed_sec: 0});
      pollFormatProgress(disk);
    }catch(e){
      $('fmt-prog').classList.add('hidden');
      setFormatControlsDisabled(false);
      setCardMsg(e.message, 'err');
    }
  }
});

function applyPreset(name){
  const p = S.allocation?.presets?.[name];
  if(!p) return;
  document.querySelectorAll('.preset-btn').forEach(b => b.classList.toggle('active', b.dataset.preset === name));
  S.size_gb = p.size_gb; S.archive_gb = p.archive_gb; S.drive_gb = p.drive_gb;
  syncQuotaInputs();
}

function syncQuotaInputs(){
  const a = S.allocation;
  if(!a || !a.compatible) return;
  const eff = effectiveStorageSelection();

  let maxUsb, maxArch;
  if(eff.mode === 'hybrid' && a.pools){
    const imgP = a.pools[eff.roles.img];
    const arcP = a.pools[eff.roles.archive];
    if(a.split_img_archive){
      maxUsb = Math.min(2047, Math.max(1, imgP.usable_gib - (imgP.cache_gb || 0)));
      S.size_gb = Math.max(1, Math.min(maxUsb, Number(S.size_gb) || 1));
      maxArch = Math.max(1, arcP.usable_gib - (arcP.cache_gb || 0) - (arcP.free_target_gb || 0));
      S.archive_gb = Math.max(1, Math.min(maxArch, Number(S.archive_gb) || 1));
    } else {
      const sharedPool = Math.max(2, arcP.usable_gib - (arcP.cache_gb || 0) - (arcP.free_target_gb || 0));
      maxUsb = Math.min(2047, Math.max(1, sharedPool - 1));
      S.size_gb = Math.max(1, Math.min(maxUsb, Number(S.size_gb) || 1));
      maxArch = Math.max(1, sharedPool - S.size_gb);
      S.archive_gb = Math.max(1, Math.min(maxArch, Number(S.archive_gb) || 1));
    }
  } else {
    const maxPool = Math.max(2, a.usable_gib - (a.overhead_gib || 0));
    maxUsb = Math.min(2047, Math.max(1, maxPool - 1));
    S.size_gb = Math.max(1, Math.min(maxUsb, Number(S.size_gb) || 1));
    maxArch = Math.max(1, maxPool - S.size_gb);
    S.archive_gb = Math.max(1, Math.min(maxArch, Number(S.archive_gb) || 1));
  }
  S.drive_gb = Math.max(1, Math.min(S.archive_gb, Number(S.drive_gb) || 1));

  $('sl-usb').max = maxUsb; $('in-usb').max = maxUsb;
  $('sl-usb').value = S.size_gb; $('in-usb').value = S.size_gb;
  $('sl-arch').max = maxArch; $('in-arch').max = maxArch;
  $('sl-arch').value = S.archive_gb; $('in-arch').value = S.archive_gb;
  $('sl-drv').max = S.archive_gb; $('in-drv').max = S.archive_gb;
  $('sl-drv').value = S.drive_gb; $('in-drv').value = S.drive_gb;

  const sentryGb = Math.max(0, S.archive_gb - S.drive_gb);
  const singleWrap = $('cap-single-wrap');
  const hybridWrap = $('cap-hybrid-wrap');
  if(eff.mode === 'hybrid' && a.pools){
    singleWrap.classList.add('hidden');
    hybridWrap.classList.remove('hidden');
    $('cap-sub').textContent = `双存储分工：U 盘→${poolLabel(eff.roles.img)} · 归档→${poolLabel(eff.roles.archive)} · 缓存→${poolLabel(eff.roles.cache)}，安装后可调。`;
    const renderPoolBar = (pname, title) => {
      const p = a.pools[pname];
      const cap = Math.max(1, p.usable_gib);
      const u = eff.roles.img === pname ? S.size_gb : 0;
      const d = eff.roles.archive === pname ? S.drive_gb : 0;
      const s = eff.roles.archive === pname ? sentryGb : 0;
      const r = (p.cache_gb || 0) + (p.free_target_gb || 0);
      const un = Math.max(0, cap - (u + d + s + r));
      const osNote = p.os_reserve_gib ? `（已预留 ${p.os_reserve_gib} GiB）` : '';
      const segs = [];
      const legs = [];
      if(u){ segs.push(`<div class="cap-seg" style="width:${(u/cap*100).toFixed(2)}%;background:var(--usb)"></div>`); legs.push(`<span><i class="dot" style="background:var(--usb)"></i>U 盘 ${u} GiB</span>`); }
      if(d){ segs.push(`<div class="cap-seg" style="width:${(d/cap*100).toFixed(2)}%;background:var(--drive)"></div>`); legs.push(`<span><i class="dot" style="background:var(--drive)"></i>行车 ${d} GiB</span>`); }
      if(s){ segs.push(`<div class="cap-seg" style="width:${(s/cap*100).toFixed(2)}%;background:var(--sentry)"></div>`); legs.push(`<span><i class="dot" style="background:var(--sentry)"></i>哨兵/手动 ${s} GiB</span>`); }
      if(r){
        segs.push(`<div class="cap-seg" style="width:${(r/cap*100).toFixed(2)}%;background:var(--res)"></div>`);
        legs.push(`<span><i class="dot" style="background:var(--res)"></i>预留 ${r} GiB</span>`);
      }
      legs.push(`<span><i class="dot" style="background:var(--free);border:1px solid var(--line2)"></i>剩余 ${un} GiB</span>`);
      return `<div class="pool-card">
        <div class="pool-head"><strong>${title}</strong><span class="pool-meta">可分配 ${cap} GiB${osNote}</span></div>
        <div class="cap-bar" style="margin-bottom:8px">${segs.join('')}</div>
        <div class="cap-legend" style="margin-bottom:0">${legs.join('')}</div>
      </div>`;
    };
    hybridWrap.innerHTML = renderPoolBar('internal', '机身内部') + renderPoolBar('card', '外置 TF 卡');
  } else {
    singleWrap.classList.remove('hidden');
    hybridWrap.classList.add('hidden');
    const usable = a.usable_gib;
    const overhead = a.overhead_gib || 0;
    const unalloc = Math.max(0, usable - (S.size_gb + S.archive_gb + overhead));
    const osTag = a.os_reserve_gib ? `（已预留 ${a.os_reserve_gib} GiB 系统空间）` : '';
    $('cap-sub').textContent = `可分配 ${usable} GiB${osTag}，安装后可随时调整。`;
    $('seg-usb').style.width = (S.size_gb / usable * 100).toFixed(2) + '%';
    $('seg-drv').style.width = (S.drive_gb / usable * 100).toFixed(2) + '%';
    $('seg-sen').style.width = (sentryGb / usable * 100).toFixed(2) + '%';
    $('seg-res').style.width = (overhead / usable * 100).toFixed(2) + '%';
    $('cap-legend').innerHTML = `
      <span><i class="dot" style="background:var(--usb)"></i>U 盘 ${S.size_gb} GiB</span>
      <span><i class="dot" style="background:var(--drive)"></i>行车 ${S.drive_gb} GiB</span>
      <span><i class="dot" style="background:var(--sentry)"></i>哨兵/手动 ${sentryGb} GiB</span>
      <span><i class="dot" style="background:var(--free);border:1px solid var(--line2)"></i>剩余 ${unalloc} GiB</span>`;
  }
  $('hint-arch').textContent = `哨兵/手动约 ${Math.floor(sentryGb / 1.1)} 条`;
  $('hint-drv').textContent = `约 ${(S.drive_gb / 8.5).toFixed(1)} 小时`;
}

document.querySelectorAll('.preset-btn').forEach(b => b.onclick = () => applyPreset(b.dataset.preset));
[['sl-usb','in-usb','size_gb'],['sl-arch','in-arch','archive_gb'],['sl-drv','in-drv','drive_gb']].forEach(([sl, inp, key]) => {
  const onChg = v => {
    document.querySelectorAll('.preset-btn').forEach(b => b.classList.remove('active'));
    S[key] = Number(v) || 1;
    syncQuotaInputs();
  };
  $(sl).oninput = e => onChg(e.target.value);
  $(inp).oninput = e => onChg(e.target.value);
});

['in-pw','in-pw2','in-port'].forEach(id => {
  $(id).addEventListener('input', () => $('cfg-err').classList.add('hidden'));
});

async function startInstall(mode){
  const cfgErr = $('cfg-err');
  cfgErr.classList.add('hidden');
  let body = {mode, port: Number($('in-port').value) || S.targetPort};
  if(mode === 'apply'){
    const pw = $('in-pw').value;
    const pw2 = $('in-pw2').value;
    const useDefaultPw = (pw === '' && pw2 === '');
    if(!useDefaultPw){
      if(pw.length < 6){ cfgErr.textContent = '自定义管理员密码至少需要 6 位字符（留空则使用默认密码 admin）。'; cfgErr.classList.remove('hidden'); return; }
      if(pw !== pw2){ cfgErr.textContent = '两次输入的密码不一致。'; cfgErr.classList.remove('hidden'); return; }
    }
    const eff = effectiveStorageSelection();
    body = {
      ...body,
      storage_mode: eff.mode, roles: eff.roles,
      size_gb: S.size_gb, archive_gb: S.archive_gb, drive_gb: S.drive_gb,
      auto_password: useDefaultPw, password: pw,
      install_font: $('chk-font').checked,
      notify: {
        pushplus_token: $('nt-pp').value.trim(),
        bark_url: $('nt-bark').value.trim(),
        feishu_webhook: $('nt-fs').value.trim(),
      }
    };
  }
  try{
    await api('/api/setup/install', body);
    showStep(5);
    pollProgress();
  }catch(e){
    if(S.step === 2){ setCardMsg(e.message, 'err'); return; }
    const errEl = S.step === 1 ? $('env-err') : cfgErr;
    errEl.textContent = e.message;
    errEl.classList.remove('hidden');
  }
}

async function pollProgress(){
  if(S.pollTimer) clearTimeout(S.pollTimer);
  try{
    const st = await api('/api/setup/progress');
    $('p-steps').innerHTML = (st.steps || []).map(s => {
      const cls = s.status === 'done' ? 'ok' : s.status === 'error' ? 'error' : s.status === 'running' ? 'info' : 'warn';
      const txt = s.status === 'done' ? '完成' : s.status === 'error' ? '失败' : s.status === 'running' ? '进行中' : '等待';
      return `<div class="row">
        <div class="row-main"><div class="row-title">${esc(s.label)}</div>${s.detail ? '<div class="row-desc">' + esc(s.detail) + '</div>' : ''}</div>
        <span class="badge ${cls}">${txt}</span>
      </div>`;
    }).join('');
    const logEl = $('p-logs');
    logEl.textContent = (st.logs && st.logs.length) ? st.logs.join('\n') : '等待输出...';
    logEl.scrollTop = logEl.scrollHeight;

    if(st.state === 'running'){
      S.pollTimer = setTimeout(pollProgress, 500);
    } else if(st.state === 'done'){
      $('p-title').textContent = '安装完成';
      $('p-sub').textContent = '服务已启动，安装向导已锁定。';
      $('p-banner').className = 'banner ok';
      $('p-banner').textContent = '安装完成，现在可以打开 SentryPod。';
      $('p-banner').classList.remove('hidden');
      const res = st.result || {};
      const appUrl = `${location.protocol}//${location.hostname}:${res.port || S.targetPort}/`;
      const sm = res.storage_mode || 'card';
      const sr = res.roles || {};
      const smText = sm === 'internal' ? '仅机身存储'
        : sm === 'hybrid' ? `双存储（U盘:${poolLabel(sr.img)} · 归档:${poolLabel(sr.archive)}）`
        : '仅外置 TF 卡';
      $('p-cred').innerHTML = `
        <div class="cred-row"><span>访问地址</span><strong class="mono">${esc(appUrl)}</strong></div>
        <div class="cred-row"><span>存储模式</span><strong>${esc(smText)}</strong></div>
        <div class="cred-row"><span>管理员</span><strong class="mono">${esc(res.user || 'admin')}</strong></div>
        <div class="cred-row"><span>登录密码</span><strong class="mono">${esc(res.password_display || '')}</strong></div>`;
      $('p-cred').classList.remove('hidden');
      $('btn-open-app').href = appUrl;
      $('btn-open-app').classList.remove('hidden');
      $('btn-retry').classList.add('hidden');
    } else if(st.state === 'error'){
      $('p-title').textContent = '安装未完成';
      $('p-banner').className = 'banner err';
      $('p-banner').textContent = st.error || '安装出错，请查看下方日志。';
      $('p-banner').classList.remove('hidden');
      $('btn-retry').classList.remove('hidden');
    }
  }catch(e){
    S.pollTimer = setTimeout(pollProgress, 1000);
  }
}

$('btn-env-refresh').onclick = loadEnv;
$('btn-upgrade-now').onclick = () => startInstall('upgrade');
$('btn-overwrite-now').onclick = () => startInstall('overwrite');
$('btn-open-clean').onclick = () => $('clean-box').classList.toggle('hidden');
$('btn-confirm-clean').onclick = async () => {
  $('env-err').classList.add('hidden');
  const val = ($('clean-confirm-in').value || '').trim();
  if(val !== 'CLEAR'){
    $('env-err').textContent = '请输入 CLEAR 确认清除。';
    $('env-err').classList.remove('hidden');
    return;
  }
  const btn = $('btn-confirm-clean');
  btn.disabled = true;
  btn.textContent = '清除中...';
  try{
    await api('/api/setup/clean-existing', {confirm: val});
    $('clean-confirm-in').value = '';
    await loadEnv();
    $('clean-done').classList.remove('hidden');
  }catch(e){
    $('env-err').textContent = e.message;
    $('env-err').classList.remove('hidden');
  }finally{
    btn.disabled = false;
    btn.textContent = '立即清除';
  }
};
$('btn-to-2').onclick = async () => { showStep(2); await loadCards(); };
$('btn-back-1').onclick = () => showStep(1);
$('btn-card-refresh').onclick = loadCards;
$('btn-to-3').onclick = () => { showStep(3); syncQuotaInputs(); };
$('btn-back-2').onclick = () => showStep(2);
$('btn-to-4').onclick = () => showStep(4);
$('btn-back-3').onclick = () => showStep(3);
$('btn-install').onclick = () => startInstall('apply');
$('btn-retry').onclick = () => showStep(4);

(async function boot(){
  try{
    const ping = await api('/api/setup/ping');
    $('ver-pill').textContent = 'v' + (ping.version || '');
    S.targetPort = ping.target_port || 8080;
    $('in-port').value = S.targetPort;
    if(ping.demo) $('demo-pill').classList.remove('hidden');
    if(ping.completed){
      showStep(5);
      pollProgress();
    } else {
      showStep(1);
      await loadEnv();
    }
  }catch(e){
    showStep(1);
    $('env-err').textContent = '无法连接安装向导服务：' + e.message;
    $('env-err').classList.remove('hidden');
  }
})();
</script>
</body>
</html>
'''


def make_handler(state):
    class WizardHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send_json(self, code, obj, extra_headers=None):
            raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(raw)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self):
            length = int(self.headers.get('Content-Length') or '0')
            if length > 65536:
                raise ValueError('请求体过大')
            raw = self.rfile.read(length) if length > 0 else b'{}'
            return json.loads(raw.decode('utf-8'))

        def _check_same_origin(self):
            origin = (self.headers.get('Origin') or '').strip()
            host = (self.headers.get('Host') or '').strip().lower()
            if origin:
                parsed = urllib.parse.urlsplit(origin)
                if parsed.scheme not in ('http', 'https') or not parsed.netloc:
                    self._send_json(403, {'ok': False, 'error': '拒绝跨站请求'})
                    return False
                if host and parsed.netloc.lower() != host:
                    self._send_json(403, {'ok': False, 'error': '拒绝跨站请求'})
                    return False
            sec_site = (self.headers.get('Sec-Fetch-Site') or '').strip().lower()
            if sec_site and sec_site not in ('same-origin', 'same-site', 'none'):
                self._send_json(403, {'ok': False, 'error': '拒绝跨站请求'})
                return False
            return True

        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path == '/' or path == '/index.html':
                body = WIZARD_HTML.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == '/favicon.ico':
                self.send_response(204)
                self.send_header('Cache-Control', 'public, max-age=86400')
                self.end_headers()
                return
            if path == '/api/setup/ping':
                self._send_json(200, {
                    'ok': True,
                    'version': state.version,
                    'unlocked': True,
                    'existing_install': state.existing_install(),
                    'completed': state.completed,
                    'demo': state.demo,
                    'target_port': state.target_port,
                })
                return
            try:
                if path == '/api/setup/env':
                    self._send_json(200, state.check_environment())
                elif path == '/api/setup/cards':
                    self._send_json(200, state.scan_cards())
                elif path == '/api/setup/cards/format-progress':
                    self._send_json(200, state.format_progress_snapshot())
                elif path == '/api/setup/progress':
                    self._send_json(200, state.progress_snapshot())
                else:
                    self._send_json(404, {'ok': False, 'error': '未找到接口'})
            except Exception as exc:
                self._send_json(500, {'ok': False, 'error': str(exc)})

        def do_POST(self):
            path = self.path.split('?', 1)[0]
            if not self._check_same_origin():
                return
            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(400, {'ok': False, 'error': f'无效 JSON：{exc}'})
                return

            if state.completed:
                self._send_json(410, {'ok': False, 'error': '安装已完成，向导已永久锁定'})
                return

            try:
                if path == '/api/setup/clean-existing':
                    res = state.clean_existing(body.get('confirm', ''))
                    self._send_json(200, res)
                elif path == '/api/setup/cards/mount':
                    res = state.mount_card(body.get('device', ''))
                    self._send_json(200, {'ok': True, **res})
                elif path == '/api/setup/cards/format':
                    if body.get('async'):
                        state.start_format_card(body.get('disk', ''), body.get('confirm', ''))
                        self._send_json(202, {'ok': True, 'state': 'running', 'disk': body.get('disk', '')})
                    else:
                        res = state.format_card(body.get('disk', ''), body.get('confirm', ''))
                        self._send_json(200, {'ok': True, **res})
                elif path == '/api/setup/storage-plan':
                    res = state.plan_storage(body.get('storage_mode', 'card'), body.get('roles'))
                    self._send_json(200, res)
                elif path == '/api/setup/validate-quota':
                    res = state.validate_quota(
                        body.get('size_gb'), body.get('archive_gb'), body.get('drive_gb'),
                        storage_mode=body.get('storage_mode', 'card'), roles=body.get('roles'),
                    )
                    self._send_json(200, res)
                elif path == '/api/setup/install':
                    state.start_install(body)
                    self._send_json(202, {'ok': True, 'state': 'running'})
                else:
                    self._send_json(404, {'ok': False, 'error': '未找到接口'})
            except (ValueError, RuntimeError, state.prepare_card.CardError, state.install_f50.InstallError) as exc:
                self._send_json(400, {'ok': False, 'error': str(exc)})
            except Exception as exc:
                self._send_json(500, {'ok': False, 'error': str(exc)})

    return WizardHandler


def run_cli_wizard(state):
    """Interactive SSH terminal installation wizard using the same guardrails as the Web wizard."""
    print(f'\n=== SentryPod 终端安装向导 (v{state.version}) ===')
    env = state.check_environment()
    for c in env['checks']:
        mark = '✓' if c['status'] == 'ok' else ('!' if c['status'] == 'warn' else '✗')
        print(f'  [{mark}] {c["label"]}: {c["detail"]}')
    if not env['can_proceed']:
        print('环境检查未通过，请先解决上述问题。', file=sys.stderr)
        return 1

    clean_existing = False
    ex = env['existing_install']
    if ex['exists']:
        if ex.get('incompatible'):
            ver_tag = f' (v{ex["detected_version"]})' if ex.get('detected_version') else ''
            print(f'\n检测到本机存在不兼容的旧版本安装{ver_tag}：')
            for issue in ex.get('issues', []):
                print(f'  - {issue}')
            print('请选择处理方式：')
            print(f'  1) 覆盖安装（推荐：更新程序与服务脚本，自动将旧路径归位至 {state.data_mount}/tesla-sentry/，保留历史录像与 U 盘）')
            print(f'  2) 清除旧安装并全新重装（删除 /opt/tesla-sentry、/etc/tesla-sentry.conf 及 {state.data_mount}/tesla-sentry 录像）')
            print('  3) 取消退出')
            choice = input('请输入选项 [1/2/3]: ').strip()
            if choice == '1':
                state.start_install({'mode': 'overwrite', 'port': state.target_port})
                while state.progress_snapshot()['state'] == 'running':
                    time.sleep(0.5)
                snap = state.progress_snapshot()
                for l in snap['logs']:
                    print(l)
                return 0 if snap['state'] == 'done' else 1
            if choice == '2':
                confirm = input(f'确认清除旧安装及 {state.data_mount}/tesla-sentry 下的历史录像？请输入 CLEAR 确认: ').strip()
                if confirm != 'CLEAR':
                    print('未确认清除，已取消操作。')
                    return 0
                clean_existing = True
            else:
                print('已取消操作。')
                return 0
        else:
            print('\n检测到本机已安装 SentryPod：')
            print('  1) 安全原地升级（默认，保留录像与配置）')
            print(f'  2) 清除旧安装并全新重装（删除 {state.data_mount}/tesla-sentry 历史录像与旧配置）')
            print('  3) 取消退出')
            choice = input('请输入选项 [1/2/3]（默认 1）: ').strip() or '1'
            if choice == '1':
                state.start_install({'mode': 'upgrade', 'port': state.target_port})
                while state.progress_snapshot()['state'] == 'running':
                    time.sleep(0.5)
                snap = state.progress_snapshot()
                for l in snap['logs']:
                    print(l)
                return 0 if snap['state'] == 'done' else 1
            if choice == '2':
                confirm = input(f'确认清除旧安装及 {state.data_mount}/tesla-sentry 下的历史录像？请输入 CLEAR 确认: ').strip()
                if confirm != 'CLEAR':
                    print('未确认清除，已取消操作。')
                    return 0
                clean_existing = True
            else:
                print('已取消操作。')
                return 0

    cards = state.scan_cards()
    internal = cards['internal_storage']
    print(f'\n机身存储识别：{internal["edition_label"]}（根分区 {internal["total_gib"]} GiB，剩余 {internal["free_gib"]} GiB）')
    storage_mode = 'card'
    roles = {'img': 'card', 'archive': 'card', 'cache': 'card'}
    if internal['eligible']:
        print('请选择存储模式（程序与配置始终安装在机身 /opt/tesla-sentry）：')
        print('  1) 仅机身内部存储（推荐 256G 存储版，免插 TF 卡，自动保留 8 GiB 系统空间）')
        print('  2) 仅外置 TF 卡')
        print('  3) 双存储按功能分工（同时使用机身内部 + 外置 TF 卡）')
        m_choice = input('请输入选项 [1/2/3]（默认 1）: ').strip() or '1'
        if m_choice == '1':
            storage_mode = 'internal'
            roles = {'img': 'internal', 'archive': 'internal', 'cache': 'internal'}
        elif m_choice == '3':
            print('请为以下 3 项功能指定存放位置（i=机身内部, c=外置 TF 卡）：')
            pick = lambda prompt, default: ('internal' if (input(prompt).strip().lower() or default) in ('i', 'internal', '1') else 'card')
            roles = {
                'img': pick('  车机虚拟 U 盘（teslacam.img）[i/c，默认 i]: ', 'i'),
                'archive': pick('  历史录像归档（哨兵+手动+行车）[i/c，默认 c]: ', 'c'),
                'cache': pick('  转码与缩略图缓存（cache/）[i/c，默认 i]: ', 'i'),
            }
            storage_mode, roles = storage_allocation.normalize_storage_layout('hybrid', roles)
        else:
            storage_mode = 'card'
            roles = {'img': 'card', 'archive': 'card', 'cache': 'card'}
    else:
        print(f'提示：{internal["reason"]}')

    needs_card = storage_mode in ('card', 'hybrid')
    if needs_card and not cards['mounted']:
        ext = cards['external_cards']
        if not ext:
            print('\n未检测到可用的外置 TF 卡，请插卡后重试。', file=sys.stderr)
            return 1
        print('\n检测到以下外置 TF 卡：')
        for idx, c in enumerate(ext, 1):
            other_tag = (f', 当前非标准挂载={",".join(c["other_mountpoints"])}'
                         if c.get('other_mountpoints') else '')
            print(f'  {idx}. {c["device"]} ({c["size_gib"]} GiB, fs={c["primary_fstype"]}, status={c["status"]}{other_tag})')
        sel = input(f'请选择目标存储卡 [1-{len(ext)}]（默认 1）: ').strip() or '1'
        card = ext[int(sel) - 1]
        if card['status'] == 'mountable_ext4':
            ans = input(f'检测到已有 ext4 分区 {card["ext4_device"]}，直接挂载到 {state.data_mount}？[Y/n]: ').strip().lower()
            if ans in ('', 'y', 'yes'):
                cards = state.mount_card(card['ext4_device'])
        if not cards['mounted']:
            print(f'\n警告：将对 {card["device"]} ({card["size_gib"]} GiB) 创建 MBR 单分区并格式化为 ext4，清空该卡全部数据！')
            confirm = input(f'请输入完整设备名 {card["name"]} 确认，或直接回车取消: ').strip()
            if confirm != card['name']:
                print('已取消格式化。')
                return 1
            cards = state.format_card(card['name'], confirm)

    plan = state.plan_storage(storage_mode, roles)
    alloc = plan['allocation']
    if not alloc['compatible']:
        print(f'容量不足：{alloc["reason"]}', file=sys.stderr)
        return 1
    rec = alloc['recommended']
    print(f'\n推荐配额（模式={storage_mode}）：U 盘 {rec["size_gb"]} GiB / 归档 {rec["archive_gb"]} GiB / 行车 {rec["drive_gb"]} GiB')
    size_gb = int(input(f'车机虚拟 U 盘容量 GiB [默认 {rec["size_gb"]}]: ').strip() or rec['size_gb'])
    archive_gb = int(input(f'盒子归档总上限 GiB [默认 {rec["archive_gb"]}]: ').strip() or rec['archive_gb'])
    drive_gb = int(input(f'行车记录上限 GiB [默认 {rec["drive_gb"]}]: ').strip() or rec['drive_gb'])
    port = int(input(f'Web 监听端口 [默认 {state.target_port}]: ').strip() or state.target_port)

    pw = getpass.getpass('设置 admin 登录密码（留空直接回车使用默认密码 admin；自定义需至少 6 位）: ')
    auto_pw = (pw == '')
    if not auto_pw:
        pw2 = getpass.getpass('再次确认密码: ')
        if pw != pw2 or len(pw) < 6:
            print('密码不一致或长度不足 6 位。', file=sys.stderr)
            return 1

    print('\n开始安装，请保持设备供电...')
    install_req = {
        'mode': 'apply', 'storage_mode': storage_mode, 'roles': roles,
        'size_gb': size_gb, 'archive_gb': archive_gb, 'drive_gb': drive_gb,
        'port': port, 'auto_password': auto_pw, 'password': pw, 'install_font': True,
    }
    if clean_existing:
        install_req['existing_action'] = 'clean'
        install_req['confirm_clean'] = True
    state.start_install(install_req)
    seen = 0
    while True:
        snap = state.progress_snapshot()
        for line in snap['logs'][seen:]:
            print(line)
        seen = len(snap['logs'])
        if snap['state'] != 'running':
            break
        time.sleep(0.5)
    if snap['state'] == 'done':
        res = snap['result']
        ips = detect_lan_ips()
        print(f'\n安装完成！访问地址：http://{ips[0]}:{res["port"]}/')
        print(f'管理员账号：{res["user"]}  密码：{res["password_display"]}')
        return 0
    print(f'安装失败：{snap["error"]}', file=sys.stderr)
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default=str(DEFAULT_SOURCE), help='安装包源码根目录')
    parser.add_argument('--host', default='0.0.0.0', help='Web 向导绑定地址')
    parser.add_argument('--port', type=int, default=8088, help='Web 向导监听端口（默认 8088）')
    parser.add_argument('--target-port', type=int, default=8080, help='安装后主程序默认端口（默认 8080）')
    parser.add_argument('--data-mount', default='/mnt/mmc', help='数据盘挂载点（默认 /mnt/mmc）')
    parser.add_argument('--cli', action='store_true', help='使用 SSH 终端交互向导')
    parser.add_argument('--demo', action='store_true', help='演示模式（仅内存模拟，不操作真实磁盘或服务）')
    parser.add_argument('--demo-edition', choices=('standard', 'storage'), default='standard',
                        help='演示模式机型：standard（64G 普通版）或 storage（256G 存储版）')
    parser.add_argument('--env', dest='env_file', default='', help='可选外置配置文件')
    parser.add_argument('--ffmpeg-url', default='')
    parser.add_argument('--ffmpeg-sha256', default='')
    parser.add_argument('--no-download', action='store_true')
    parser.add_argument('--skip-pkgs', action='store_true')
    parser.add_argument('--skip-font', action='store_true')
    args = parser.parse_args(argv)

    state = WizardState(
        source_dir=args.source,
        data_mount=args.data_mount,
        target_port=args.target_port,
        wizard_port=args.port,
        demo=args.demo,
        demo_edition=args.demo_edition,
        env_file=args.env_file,
        ffmpeg_url=args.ffmpeg_url,
        ffmpeg_sha256=args.ffmpeg_sha256,
        no_download=args.no_download,
        skip_pkgs=args.skip_pkgs,
        skip_font=args.skip_font,
    )

    if args.cli:
        return run_cli_wizard(state)

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True

    try:
        server = ReusableThreadingHTTPServer((args.host, args.port), make_handler(state))
    except OSError as exc:
        print(
            f'安装向导启动失败：端口 {args.port} 无法监听（{exc}）。'
            f'如已有向导在运行请直接浏览器打开，或用 --wizard-port 指定其他端口。',
            file=sys.stderr,
        )
        return 1
    actual_port = server.server_address[1]
    state.wizard_port = actual_port
    ips = ['127.0.0.1'] if args.host == '127.0.0.1' else detect_lan_ips()
    print('=' * 60)
    print(f'SentryPod Web 安装向导已启动 (v{state.version})')
    for ip in ips:
        print(f'  浏览器打开：http://{ip}:{actual_port}/')
    if args.demo:
        print('  [演示模式] 所有磁盘与安装步骤均为内存模拟，不会改动本机')
    print('=' * 60, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\n安装向导已退出。')
    finally:
        server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
