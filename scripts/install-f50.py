#!/usr/bin/env python3
"""Install or safely upgrade SentryPod on an ARM64 F50/OpenWrt device."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import storage_allocation

APP = '/opt/tesla-sentry'
CONF = '/etc/tesla-sentry.conf'
SERVICES = ('tsf-mount', 'tesla-gadget', 'tesla-live', 'tesla-viewer')
SCRIPTS = ('mkexfat.py', 'prepare-card.py', 'tesla-gadget.sh', 'tesla-usb-start.sh', 'tesla-img.sh',
           'tesla-sync.sh', 'usb-selfheal.sh', 'tsf-check.sh', 'tsf-storage.sh', 'tsf-maintenance.sh',
           'ffmpeg-system.py', 'mu300-usb-boot.py', 'vpu-load.sh')
GIB = 1 << 30
MARKER = 'installation.json'


class InstallError(RuntimeError):
    pass


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='只检查（默认）')
    mode.add_argument('--apply', action='store_true', help='安装到全新设备（配合 --existing 可覆盖或清除旧版）')
    mode.add_argument('--upgrade', action='store_true', help='原地升级已有设备上的程序与脚本（保留录像、凭据与用户配置）')
    mode.add_argument('--inspect-existing', action='store_true', help='只读检测本机是否已有安装及是否兼容（输出 JSON）')
    parser.add_argument('--existing', choices=('fail', 'overwrite', 'clean'), default='fail',
                        help='检测到已有/不兼容旧安装时的处理策略：fail（默认拒绝）、overwrite（覆盖程序并迁移配置，保留录像）、clean（清除旧安装后全新重装）')
    parser.add_argument('--confirm-clean', action='store_true',
                        help='与 --existing clean 配合，显式确认清除旧程序、旧配置及数据盘 tesla-sentry 目录')
    parser.add_argument('--start', action='store_true', help='安装或升级成功后启动/重启服务')
    parser.add_argument('--allow-system-ffmpeg', action='store_true',
                        help='无随包 media/ 时允许使用已通过能力校验的系统 /usr/bin/ffmpeg 与 /usr/bin/ffprobe')
    parser.add_argument('--update-init', action='store_true',
                        help='与 --upgrade 一起使用，同步更新 /etc/init.d 服务脚本')
    parser.add_argument('--data-mount', default='/mnt/mmc')
    parser.add_argument('--storage-mode', choices=('card', 'internal', 'hybrid'), default='card',
                        help='数据存储模式：card（默认，外置 TF 卡）、internal（F50 存储版仅机身内部）、hybrid（F50 存储版机身+TF卡双存储分工）')
    parser.add_argument('--img-pool', choices=('card', 'internal'), default=None,
                        help='双存储模式下车机虚拟 U 盘镜像（teslacam.img）存放位置')
    parser.add_argument('--archive-pool', choices=('card', 'internal'), default=None,
                        help='双存储模式下录像归档目录（archive）存放位置')
    parser.add_argument('--cache-pool', choices=('card', 'internal'), default=None,
                        help='双存储模式下转码/缩略图缓存目录（cache）存放位置')
    parser.add_argument('--internal-data', default='/opt/tesla-sentry/data',
                        help='F50 存储版机身内部数据目录（默认 /opt/tesla-sentry/data）')
    parser.add_argument('--size-gb', type=int, default=64)
    parser.add_argument('--archive-gb', type=int, default=34)
    parser.add_argument('--drive-gb', type=int, default=12)
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--password-file', default=None,
                        help='可选：从指定文件读取初始管理员密码（不通过命令行明文传参）')
    return parser.parse_args(argv)


def run(command, **kwargs):
    timeout = kwargs.pop('timeout', 60)
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, **kwargs)
    if result.returncode:
        raise InstallError('%s 失败：%s' % (command[0], result.stderr.strip()[-500:]))
    return result.stdout


_BINARY_PAYLOAD_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp', '.ico', '.woff2')


def _read_payload_content(src):
    if src.suffix.lower() in _BINARY_PAYLOAD_SUFFIXES:
        return src.read_bytes()
    return src.read_text(encoding='utf-8')


def _read_payload_bytes(src):
    data = _read_payload_content(src)
    return data if isinstance(data, bytes) else data.encode('utf-8')


def write(path, content, mode=0o644, created=None):
    if isinstance(content, (bytes, bytearray)):
        with path.open('xb') as stream:
            if created is not None:
                created.append(path)
            os.chmod(path, mode)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        return
    with path.open('x', encoding='utf-8', newline='\n') as stream:
        if created is not None:
            created.append(path)
        os.chmod(path, mode)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _parse_kv_file(path):
    result = {}
    if not path.is_file():
        return result
    for line in path.read_text(encoding='utf-8', errors='ignore').splitlines():
        s = line.strip()
        if not s or s.startswith('#') or '=' not in s:
            continue
        k, v = s.split('=', 1)
        result[k.strip()] = v.strip().strip('"\'')
    return result


def _detect_viewer_version(viewer_path):
    if not viewer_path.is_file():
        return ''
    try:
        with viewer_path.open('r', encoding='utf-8', errors='ignore') as stream:
            for idx, line in enumerate(stream):
                if idx > 1000:
                    break
                m = re.match(r'^(?:APP_)?VERSION\s*=\s*["\']([^"\']+)["\']', line.strip())
                if m:
                    return m.group(1)
    except OSError:
        return ''
    return ''


def _parse_major_version(ver):
    m = re.match(r'^(\d+)\.', str(ver or '').strip())
    return int(m.group(1)) if m else None


def _is_virtual_block_source(dev):
    """Reject loop/ram/zram/non-/dev mounts as SentryPod data disks."""
    if not dev or not str(dev).startswith('/dev/'):
        return True
    name = PurePosixPath(str(dev)).name
    return bool(re.match(r'^(?:loop|ram|zram|mtd|nbd)\d*', name))


def _dir_has_recordings(arc_dir):
    if not arc_dir or not arc_dir.is_dir():
        return False
    return any(
        (arc_dir / cat).is_dir() and any((arc_dir / cat).iterdir())
        for cat in ('SentryClips', 'SavedClips', 'DriveClips')
    )


def detect_existing_install(root=Path('/'), data_mount='/mnt/mmc'):
    """Inspect target root for existing SentryPod or legacy/incompatible installations."""
    root = Path(root)
    p = lambda absolute: root / absolute.lstrip('/')
    expected_mnt = data_mount.rstrip('/') or '/mnt/mmc'
    data_home = expected_mnt + '/tesla-sentry'
    expected_img = data_home + '/teslacam.img'
    expected_arc = data_home + '/archive'
    expected_cache = data_home + '/cache'
    expected_logs = data_home + '/logs'

    app_dir = p(APP)
    conf_file = p(CONF)
    viewer_file = app_dir / 'sentry-viewer.py'
    marker_file = app_dir / MARKER
    storage_file = app_dir / 'storage.json'
    data_dir = p(data_home)
    init_files = [('/etc/init.d/' + name, p('/etc/init.d/' + name)) for name in SERVICES]

    found_paths = []
    for label, path_obj in [(APP, app_dir), (CONF, conf_file), (data_home, data_dir), *init_files]:
        if os.path.lexists(path_obj):
            found_paths.append(label)

    has_app = viewer_file.is_file()
    has_conf = conf_file.is_file()
    has_marker = marker_file.is_file()
    has_data = data_dir.is_dir()
    kv = _parse_kv_file(conf_file) if has_conf else {}
    has_recordings = _dir_has_recordings(data_dir / 'archive')
    if not has_recordings:
        has_recordings = _dir_has_recordings(p('/opt/tesla-sentry/data/archive'))
    if not has_recordings and kv.get('TSF_ARCHIVE', '').startswith('/'):
        has_recordings = _dir_has_recordings(p(kv['TSF_ARCHIVE']))

    if not found_paths:
        return {
            'exists': False, 'compatible': False, 'incompatible': False, 'status': 'none',
            'detected_version': '', 'issues': [], 'paths': [],
            'has_conf': False, 'has_app': False, 'has_marker': False,
            'has_data': False, 'has_recordings': False,
        }

    detected_ver = _detect_viewer_version(viewer_file)
    issues = []

    if not has_app:
        issues.append('检测到不完整的历史残留文件（缺少 /opt/tesla-sentry/sentry-viewer.py）')
    if not has_marker:
        issues.append('缺少 SentryPod 安装清单（属于早期主线或手动部署版本）')
    else:
        try:
            saved_marker = json.loads(marker_file.read_text(encoding='utf-8'))
            if not isinstance(saved_marker, dict) or not isinstance(saved_marker.get('files'), dict):
                issues.append('installation.json 清单格式不兼容或已损坏')
        except (OSError, ValueError):
            issues.append('installation.json 清单损坏无法解析')

    major = _parse_major_version(detected_ver)
    if detected_ver and major is not None and major < 26:
        issues.append(f'检测到旧主线版本 v{detected_ver}，与 SentryPod 26.x 服务脚本及存储配置不兼容')

    if has_app:
        missing_mods = [name for name in ('storage_allocation.py', 'exfat_volume.py', 'image_media.py')
                        if not (app_dir / name).is_file()]
        if missing_mods:
            issues.append('缺少 SentryPod 核心模块（' + '、'.join(missing_mods) + '）')
        missing_inits = [name for name in ('tsf-mount', 'tesla-viewer', 'tesla-live')
                         if not p('/etc/init.d/' + name).is_file()]
        if missing_inits:
            issues.append('缺少 SentryPod 服务脚本（' + '、'.join(missing_inits) + '）')

    conf_mode = (kv.get('TSF_STORAGE_MODE') or 'card').strip().lower()
    if conf_mode not in storage_allocation.STORAGE_MODES:
        conf_mode = 'card'
    internal_home = (kv.get('TSF_INTERNAL_DATA') or '/opt/tesla-sentry/data').rstrip('/') or '/opt/tesla-sentry/data'
    if has_conf:
        conf_issues = []
        if conf_mode == 'internal':
            exp_img = internal_home + '/teslacam.img'
            exp_arc = internal_home + '/archive'
            exp_cache = internal_home + '/cache'
            exp_logs = internal_home + '/logs'
            need_card_conf = False
        elif conf_mode == 'hybrid':
            try:
                _, conf_roles = storage_allocation.normalize_storage_layout('hybrid', {
                    'img': kv.get('TSF_IMG_POOL', 'internal'),
                    'archive': kv.get('TSF_ARCHIVE_POOL', 'card'),
                    'cache': kv.get('TSF_CACHE_POOL', 'internal'),
                })
            except ValueError:
                conf_roles = {'img': 'internal', 'archive': 'card', 'cache': 'internal'}
            base_of = lambda pool: internal_home if pool == 'internal' else data_home
            exp_img = base_of(conf_roles['img']) + '/teslacam.img'
            exp_arc = base_of(conf_roles['archive']) + '/archive'
            exp_cache = base_of(conf_roles['cache']) + '/cache'
            exp_logs = internal_home + '/logs'
            need_card_conf = True
        else:
            exp_img = expected_img
            exp_arc = expected_arc
            exp_cache = expected_cache
            exp_logs = expected_logs
            need_card_conf = True

        if need_card_conf and not kv.get('TSF_CARD_UUID'):
            conf_issues.append('缺少 TSF_CARD_UUID')
        if need_card_conf and kv.get('TSF_CARD_MNT', '').rstrip('/') != expected_mnt:
            conf_issues.append(f'TSF_CARD_MNT={kv.get("TSF_CARD_MNT") or "未设置"}（标准应为 {expected_mnt}）')
        if kv.get('TSF_IMG', '') != exp_img:
            conf_issues.append(f'TSF_IMG={kv.get("TSF_IMG") or "未设置"}（标准应为 {exp_img}）')
        if kv.get('TSF_ARCHIVE', '').rstrip('/') != exp_arc:
            conf_issues.append(f'TSF_ARCHIVE={kv.get("TSF_ARCHIVE") or "未设置"}（标准应为 {exp_arc}）')
        if kv.get('TSF_CACHE', '').rstrip('/') != exp_cache:
            conf_issues.append(f'TSF_CACHE={kv.get("TSF_CACHE") or "未设置"}（标准应为 {exp_cache}）')
        if kv.get('TSF_LOG_DIR') and kv.get('TSF_LOG_DIR', '').rstrip('/') != exp_logs:
            conf_issues.append(f'TSF_LOG_DIR={kv.get("TSF_LOG_DIR")}（标准应为 {exp_logs}）')
        for k in ('TSF_ARCHIVE_TOTAL_GB', 'TSF_DRIVE_MAX_GB'):
            if kv.get(k) == '0':
                conf_issues.append(f'{k}=0')
        if conf_issues:
            issues.append('/etc/tesla-sentry.conf 为旧版或非标准路径格式（' + '、'.join(conf_issues) + '）')
    elif has_app:
        issues.append('缺少 /etc/tesla-sentry.conf 主配置文件')

    mounts_file = p('/proc/mounts')
    if mounts_file.is_file() and conf_mode != 'internal':
        check_mnts = {expected_mnt}
        if kv.get('TSF_CARD_MNT'):
            check_mnts.add(kv['TSF_CARD_MNT'].rstrip('/'))
        for line in mounts_file.read_text(encoding='utf-8', errors='ignore').splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[1].rstrip('/') in check_mnts and _is_virtual_block_source(parts[0]):
                issues.append(f'数据盘挂载点 {parts[1]} 使用了循环镜像/虚拟设备（{parts[0]}），需改用外置物理 ext4 TF 卡')
                break

    if storage_file.is_file():
        legacy_storage = storage_allocation.inspect_legacy_file(storage_file)
        if legacy_storage:
            issues.append('storage.json 含旧版或不合法配置（' + legacy_storage + '）')

    rc_dir = p('/etc/rc.d')
    if rc_dir.is_dir():
        dup_rcs = sorted(
            item.name for item in rc_dir.iterdir()
            if item.name.startswith('S') and any(item.name.endswith(s) for s in ('tesla-gadget', 'tesla-live', 'tesla-viewer'))
        )
        if dup_rcs:
            issues.append('开机自启中存在重复入口（' + '、'.join(dup_rcs) + '），易导致开机重复挂载车机 U 盘')

    cron_file = p('/etc/crontabs/root')
    if cron_file.is_file():
        cron_raw = cron_file.read_text(encoding='utf-8', errors='ignore')
        stripped = re.sub(r'# BEGIN F50 DEVICE SOURCE.*?# END F50 DEVICE SOURCE\n?', '', cron_raw, flags=re.S)
        if any(tok in line and not line.strip().startswith('#')
               for line in stripped.splitlines()
               for tok in ('tesla-sync.sh', 'usb-selfheal.sh', 'tsf-maintenance.sh',
                           'tesla-gadget.sh', 'tesla-usb-start.sh', 'sentry-viewer.py', 'tesla-live-sync.py')):
            issues.append('定时任务中存在早期手动添加的旧维护或 @reboot 条目')

    incompatible = bool(issues)
    return {
        'exists': True,
        'compatible': not incompatible,
        'incompatible': incompatible,
        'status': 'incompatible' if incompatible else 'compatible',
        'detected_version': detected_ver,
        'issues': issues,
        'paths': found_paths,
        'has_conf': has_conf,
        'has_app': has_app,
        'has_marker': has_marker,
        'has_data': has_data,
        'has_recordings': has_recordings,
    }


class Installer:
    def __init__(self, source, args, root=Path('/')):
        self.source = Path(source)
        self.args = args
        self.root = Path(root)
        self.device = {}
        self.runtime = self.source / 'runtime' if (self.source / 'runtime').is_dir() else None

    def python(self):
        return str(self.runtime / 'bin/python3') if self.runtime else sys.executable

    def tool(self, name):
        if self.runtime and (self.runtime / 'bin' / name).is_file():
            return str(self.runtime / 'bin' / name)
        return shutil.which(name)

    def runtime_files(self):
        if not self.runtime:
            return {}
        manifest = json.loads((self.runtime / 'manifest.json').read_text(encoding='utf-8'))
        files = manifest['files']
        required = {'bin/python3', 'bin/losetup', 'bin/blkid',
                    'bin/flock', 'bin/mount', 'bin/umount', 'bin/readlink', 'bin/setsid',
                    'fonts/NotoSansSC.ttf', 'certs/cacert.pem', 'lib/ld-musl-aarch64.so.1'}
        if manifest.get('platform') != 'aarch64-linux-musl' or not required.issubset(files):
            raise InstallError('离线运行环境不完整或平台不匹配')
        for name, info in files.items():
            relative = PurePosixPath(name)
            if (relative.is_absolute() or '..' in relative.parts or '\\' in name or
                    str(relative) != name):
                raise InstallError('离线运行环境含非法路径')
            path = self.runtime / name
            if (not path.is_file() or path.is_symlink() or path.stat().st_size != info['size'] or
                    not path.resolve().is_relative_to(self.runtime.resolve()) or
                    info.get('mode') not in (0o644, 0o755) or
                    hashlib.sha256(path.read_bytes()).hexdigest() != info['sha256']):
                raise InstallError('离线运行环境校验失败：' + name)
        return files

    def path(self, absolute):
        return self.root / absolute.lstrip('/')

    @property
    def data_home(self):
        return self.args.data_mount.rstrip('/') + '/tesla-sentry'

    @property
    def internal_home(self):
        raw = getattr(self.args, 'internal_data', '/opt/tesla-sentry/data') or '/opt/tesla-sentry/data'
        return str(raw).rstrip('/') or '/opt/tesla-sentry/data'

    def _load_prepare_card(self):
        mod_path = self.source / 'scripts/prepare-card.py'
        spec = importlib.util.spec_from_file_location('tsf_prepare_card_inst', mod_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def storage_layout(self):
        raw_mode = getattr(self.args, 'storage_mode', 'card') or 'card'
        roles = None
        if raw_mode == 'hybrid':
            roles = {
                'img': getattr(self.args, 'img_pool', None) or 'internal',
                'archive': getattr(self.args, 'archive_pool', None) or 'card',
                'cache': getattr(self.args, 'cache_pool', None) or 'internal',
            }
        return storage_allocation.normalize_storage_layout(raw_mode, roles)

    @property
    def storage_mode(self):
        return self.storage_layout()[0]

    @property
    def storage_roles(self):
        return self.storage_layout()[1]

    @property
    def uses_internal(self):
        return any(v == 'internal' for v in self.storage_roles.values())

    @property
    def uses_card(self):
        return any(v == 'card' for v in self.storage_roles.values())

    def _pool_base(self, pool_name):
        return self.internal_home if pool_name == 'internal' else self.data_home

    @property
    def img_path(self):
        return self._pool_base(self.storage_roles['img']) + '/teslacam.img'

    @property
    def archive_path(self):
        return self._pool_base(self.storage_roles['archive']) + '/archive'

    @property
    def cache_path(self):
        return self._pool_base(self.storage_roles['cache']) + '/cache'

    @property
    def log_dir_path(self):
        return (self.internal_home if self.uses_internal else self.data_home) + '/logs'

    @property
    def live_state_path(self):
        return (self.internal_home if self.uses_internal else self.data_home) + '/live-state.json'

    def validate_options(self):
        try:
            self.storage_layout()
        except ValueError as exc:
            raise InstallError(str(exc)) from exc
        mount = self.args.data_mount
        if (not re.fullmatch(r'/[A-Za-z0-9_./-]+', mount) or
                '..' in PurePosixPath(mount).parts or str(PurePosixPath(mount)) != mount or
                mount in ('/', '/etc', '/opt', '/tmp', '/var', '/usr', '/root')):
            raise InstallError('数据盘路径必须是独立挂载点，且不含空格或 shell 字符')
        ihome = self.internal_home
        if (not re.fullmatch(r'/[A-Za-z0-9_./-]+', ihome) or
                '..' in PurePosixPath(ihome).parts or str(PurePosixPath(ihome)) != ihome or
                ihome in ('/', '/etc', '/opt', '/tmp', '/var', '/usr', '/root', APP)):
            raise InstallError('机身数据目录路径不合法')
        if not 1 <= self.args.size_gb <= storage_allocation.MAX_USB_GIB:
            raise InstallError(f'镜像容量须在 1～{storage_allocation.MAX_USB_GIB} GiB 范围内')
        if not 1 <= self.args.drive_gb <= self.args.archive_gb:
            raise InstallError('行车记录配额须大于 0 且不超过总归档配额')
        storage_allocation.validate_values(dict(archive_gib=self.args.archive_gb, drive_gib=self.args.drive_gb,
                                                free_min_gib=0, free_target_gib=0), self.args.size_gb)
        if not 1 <= self.args.port <= 65535:
            raise InstallError('端口须在 1～65535 范围内')
        if self.args.start and not (self.args.apply or self.args.upgrade):
            raise InstallError('--start 需要同时指定 --apply 或 --upgrade')
        if getattr(self.args, 'existing', 'fail') == 'clean' and not getattr(self.args, 'confirm_clean', False):
            raise InstallError('选择清除旧安装（--existing clean）会删除旧程序、旧配置及数据盘 tesla-sentry 目录，必须同时传入 --confirm-clean 确认')
        if getattr(self.args, 'existing', 'fail') != 'fail' and self.args.upgrade:
            raise InstallError('--existing 选项仅与 --apply 搭配使用')

    def required_bytes_by_pool(self):
        """Return required bytes per pool; internal eMMC includes 8 GiB OS reserve, external TF card does not."""
        _, roles = self.storage_layout()
        req = {'internal': 0, 'card': 0}
        req[roles['img']] += self.args.size_gb * GIB
        req[roles['archive']] += self.args.archive_gb * GIB
        req[roles['cache']] += storage_allocation.CACHE_GIB * GIB
        if req['internal'] > 0:
            req['internal'] += storage_allocation.INTERNAL_OS_RESERVE_GIB * GIB
        return req

    def required_bytes(self):
        # Cache budget plus free-space target are reserved even for sparse images.
        req = self.required_bytes_by_pool()
        return req['internal'] + req['card']

    def payload(self):
        result = {APP + '/' + name: self.source / name
                  for name in ('sentry-viewer.py', 'tesla-live-sync.py', 'storage_allocation.py',
                               'storage_resize.py', 'exfat_volume.py', 'image_media.py', 'vpu_codec.py',
                               'watermark_ass.py', 'notify_service.py', 'ota_updater.py',
                               'export_worker.py', 'preview_engine.py', 'diag_logger.py')}
        for static_name in ('hls.light.min.js', 'index.html', 'app.css', 'app.js', 'i18n.json',
                            'brand-logo.png', 'apple-touch-icon.png'):
            sp = self.source / 'static' / static_name
            if sp.is_file():
                result[APP + '/static/' + static_name] = sp
        result.update({APP + '/' + name: self.source / 'scripts' / name for name in SCRIPTS})
        result.update({'/etc/init.d/' + name: self.source / 'openwrt/init.d' / name
                       for name in SERVICES})
        return result

    def deploy_vpu_runtime(self, target_app_dir):
        """Copy compiled VPU runtime binary artifacts (ko/bin/lib) to <app>/vpu if present."""
        src_root = self.source / 'vpu-runtime'
        if not src_root.is_dir():
            return 0
        count = 0
        for sub, mode in (('ko', 0o644), ('bin', 0o755), ('lib', 0o644)):
            sdir = src_root / sub
            if not sdir.is_dir():
                continue
            ddir = target_app_dir / 'vpu' / sub
            ddir.mkdir(parents=True, exist_ok=True)
            for src in sorted(sdir.iterdir()):
                if not src.is_file():
                    continue
                dst = ddir / src.name
                tmp = dst.with_name('.' + dst.name + '.new-' + secrets.token_hex(4))
                shutil.copyfile(src, tmp)
                os.chmod(tmp, mode)
                tmp.replace(dst)
                count += 1
        return count

    def source_hashes(self):
        return {dest: hashlib.sha256(_read_payload_bytes(src)).hexdigest()
                for dest, src in self.payload().items()}

    def existing_install(self):
        marker = self.path(APP) / MARKER
        if marker.is_file():
            try:
                saved = json.loads(marker.read_text(encoding='utf-8'))
                matches = (saved['files'] == self.source_hashes() and
                           saved['options'] == self.options_record())
                for name, info in self.runtime_files().items():
                    installed = self.path(APP) / 'runtime' / name
                    matches = matches and hashlib.sha256(installed.read_bytes()).hexdigest() == info['sha256']
                for name, digest in saved['files'].items():
                    matches = matches and hashlib.sha256(self.path(name).read_bytes()).hexdigest() == digest
                matches = matches and self.path(CONF).is_file()
                matches = matches and (self.path(APP) / 'auth.conf').is_file()
                matches = matches and (self.path(APP) / 'settings.json').is_file()
                image = self.path(self.img_path)
                matches = matches and image.stat().st_size == self.args.size_gb * GIB
            except (OSError, ValueError, KeyError):
                matches = False
            if matches:
                ffmpeg_args = ([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py')]
                               if (getattr(self.args, 'allow_system_ffmpeg', False) and not (self.source / 'media/manifest.json').is_file())
                               else [self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py'), '--verify-installed'])
                run(ffmpeg_args, timeout=120)
                return True
            info = detect_existing_install(self.root, self.args.data_mount)
            detail = ('（' + '；'.join(info['issues']) + '）') if info['issues'] else ''
            raise InstallError(
                '已有安装与当前代码或参数不同%s；请选择处理方式：'
                '原地升级（--upgrade）、覆盖安装（--apply --existing overwrite，保留录像与凭据）'
                '或清除重装（--apply --existing clean --confirm-clean）' % detail
            )
        targets = [APP, CONF] + (([self.data_home] if self.uses_card else [])) + ['/etc/init.d/' + name for name in SERVICES]
        if self.uses_internal and not self.internal_home.startswith(APP + '/'):
            targets.append(self.internal_home)
        for target in targets:
            if os.path.lexists(self.path(target)):
                info = detect_existing_install(self.root, self.args.data_mount)
                detail = ('：' + '；'.join(info['issues'])) if info['issues'] else ''
                raise InstallError(
                    '发现已有路径 %s（可能存在不兼容的旧版本安装%s）；停止安装，保留原有内容。'
                    '请选择处理方式：覆盖安装（--apply --existing overwrite，保留录像与凭据）'
                    '或清除重装（--apply --existing clean --confirm-clean，清空旧安装与历史录像）' % (target, detail)
                )
        return False

    def options_record(self):
        options = {key: getattr(self.args, key) for key in
                   ('data_mount', 'size_gb', 'archive_gb', 'drive_gb', 'port')}
        mode, roles = self.storage_layout()
        if mode != 'card':
            options['storage_mode'] = mode
            options['storage_roles'] = roles
            options['internal_data'] = self.internal_home
        if self.runtime:
            options['runtime'] = hashlib.sha256((self.runtime / 'manifest.json').read_bytes()).hexdigest()
        media_manifest = self.source / 'media/manifest.json'
        if media_manifest.is_file():
            options['media'] = hashlib.sha256(media_manifest.read_bytes()).hexdigest()
        return options

    def configuration(self, overrides=None):
        mode, roles = self.storage_layout()
        settings = dict(TSF_DIR=APP,
                        TSF_STORAGE_MODE=mode,
                        TSF_INTERNAL_DATA=self.internal_home,
                        TSF_IMG_POOL=roles['img'],
                        TSF_ARCHIVE_POOL=roles['archive'],
                        TSF_CACHE_POOL=roles['cache'],
                        TSF_CARD_UUID=self.device.get('uuid', ''),
                        TSF_CARD_MNT=self.args.data_mount,
                        TSF_IMG=self.img_path,
                        TSF_ARCHIVE=self.archive_path,
                        TSF_CACHE=self.cache_path,
                        TSF_LOG_DIR=self.log_dir_path,
                        TSF_LIVE_LOG=self.log_dir_path + '/tesla-live.log',
                        TSF_LIVE_STATE=self.live_state_path,
                        TSF_MNT='/tmp/teslamnt', TSF_LOOP=self.device['loop'],
                        TSF_PORT=self.args.port, TSF_IDLE=600, TSF_USB_TIMEOUT=300,
                        TSF_LOSETUP=self.device['losetup'], TSF_GADGET=self.device['gadget'],
                        TSF_GADGET_CONFIG=self.device['gadget_config'], TSF_UDC=self.device['udc'],
                        TSF_FFMPEG='/usr/bin/ffmpeg', TSF_FFPROBE='/usr/bin/ffprobe',
                        TSF_USB_LOCK='/tmp/tsf-usb.lock', TSF_RECENT_ROLL_MIN=60,
                        TSF_RECENT_KEEP_MIN=60, TSF_BOX_KEEP_DAYS=0, TSF_BOX_MAX_GB=0,
                        TSF_DRIVE_MAX_GB=self.args.drive_gb, TSF_ARCHIVE_TOTAL_GB=self.args.archive_gb,
                        TSF_DISK_GUARD_INTERVAL=60, TSF_FREE_MIN_MB=512, TSF_FREE_TARGET_MB=512,
                        TSF_LIVE_INTERVAL=15, TSF_SYNC_FAIL_RETRY_SEC=300,
                        TSF_SYNC_FAIL_RETRY_MAX_SEC=1800)
        if overrides:
            settings.update({k: v for k, v in overrides.items() if v not in (None, '')})
        if self.runtime:
            runtime = APP + '/runtime'
            settings.update(TSF_PYTHON=runtime + '/bin/python3', TSF_FONTS=runtime + '/fonts')
            name = Path(settings['TSF_LOSETUP']).name
            if str(settings['TSF_LOSETUP']) == str(self.runtime / 'bin' / name):
                settings['TSF_LOSETUP'] = runtime + '/bin/' + name
            settings['PATH'] = runtime + '/bin:/usr/sbin:/usr/bin:/sbin:/bin'
        return ''.join('%s=%s\n' % item for item in settings.items())

    def cron_text(self, original, strip_legacy=False):
        start, end = '# BEGIN F50 DEVICE SOURCE', '# END F50 DEVICE SOURCE'
        if start in original or end in original:
            raise_if = original.count(start) != 1 or original.count(end) != 1
            if raise_if or original.index(start) > original.index(end):
                if strip_legacy:
                    original = re.sub(r'# (?:BEGIN|END) F50 DEVICE SOURCE\n?', '', original)
                else:
                    raise InstallError('F50 定时任务区块不完整')
            else:
                original = re.sub(re.escape(start) + r'.*?' + re.escape(end) + r'\n?',
                                  '', original, flags=re.S)
        if strip_legacy:
            kept = []
            for line in original.splitlines():
                if not line.strip().startswith('#') and any(
                    tok in line for tok in ('tesla-sync.sh', 'usb-selfheal.sh', 'tsf-maintenance.sh',
                                            'tesla-gadget.sh', 'tesla-usb-start.sh', 'sentry-viewer.py', 'tesla-live-sync.py')
                ):
                    continue
                kept.append(line)
            original = '\n'.join(kept)
        prefix = '/etc/init.d/tesla-viewer running >/dev/null 2>&1 && /bin/sh ' + APP + '/'
        body = original.rstrip('\n')
        sep = '\n' if body else ''
        return (body + sep + start + '\n' +
                '*/2 * * * * ' + prefix + 'tsf-maintenance.sh usb >/dev/null 2>&1\n' +
                '*/10 * * * * ' + prefix + 'tsf-maintenance.sh audio >/dev/null 2>&1\n' +
                end + '\n')

    def _strip_cron_only(self, original):
        start, end = '# BEGIN F50 DEVICE SOURCE', '# END F50 DEVICE SOURCE'
        text = re.sub(re.escape(start) + r'.*?' + re.escape(end) + r'\n?', '', original, flags=re.S)
        text = re.sub(r'# (?:BEGIN|END) F50 DEVICE SOURCE\n?', '', text)
        kept = []
        for line in text.splitlines():
            if not line.strip().startswith('#') and any(
                tok in line for tok in ('tesla-sync.sh', 'usb-selfheal.sh', 'tsf-maintenance.sh',
                                        'tesla-gadget.sh', 'tesla-usb-start.sh', 'sentry-viewer.py', 'tesla-live-sync.py')
            ):
                continue
            kept.append(line)
        cleaned = '\n'.join(kept).rstrip('\n')
        return (cleaned + '\n') if cleaned else ''

    def _stop_existing_services(self, disable=False):
        if self.root != Path('/'):
            return
        # Stop runtime services only; NEVER call `tsf-mount stop` which would unmount /mnt/mmc mid-install.
        for svc in ('tesla-viewer', 'tesla-live', 'tesla-gadget'):
            init_script = self.path('/etc/init.d/' + svc)
            if init_script.is_file():
                subprocess.run([str(init_script), 'stop'], capture_output=True, timeout=20, check=False)
        if disable:
            for svc in ('tesla-viewer', 'tesla-live', 'tesla-gadget', 'tsf-mount'):
                init_script = self.path('/etc/init.d/' + svc)
                if init_script.is_file():
                    subprocess.run([str(init_script), 'disable'], capture_output=True, timeout=10, check=False)

    def _detach_legacy_usb_gadget(self):
        gadget_root = self.path('/sys/kernel/config/usb_gadget')
        if not gadget_root.is_dir():
            return
        for gadget in gadget_root.iterdir():
            if not gadget.is_dir():
                continue
            funcs = list(gadget.glob('functions/mass_storage*'))
            if not funcs:
                continue
            udc_file = gadget / 'UDC'
            prev_udc = ''
            if self.root == Path('/') and udc_file.is_file():
                try:
                    prev_udc = udc_file.read_text(encoding='utf-8').strip()
                    if prev_udc:
                        udc_file.write_text('\n', encoding='utf-8')
                except OSError:
                    pass
            for cfg_dir in gadget.glob('configs/*'):
                if not cfg_dir.is_dir():
                    continue
                for item in list(cfg_dir.iterdir()):
                    name_low = item.name.lower()
                    is_ms = name_low.startswith(('mass_storage', 'massstorage'))
                    if not is_ms and item.is_symlink():
                        try:
                            is_ms = os.readlink(item).split('/')[-1].startswith('mass_storage')
                        except OSError:
                            is_ms = False
                    if is_ms:
                        try:
                            item.unlink()
                        except OSError:
                            pass
            for fn in funcs:
                try:
                    if fn.is_symlink() or fn.is_file():
                        fn.unlink()
                    elif fn.is_dir():
                        lun = fn / 'lun.0/file'
                        if self.root == Path('/') and lun.is_file():
                            try:
                                lun.write_text('\n', encoding='utf-8')
                            except OSError:
                                pass
                        shutil.rmtree(fn, ignore_errors=True)
                except OSError:
                    pass
            if self.root == Path('/') and prev_udc and udc_file.is_file():
                try:
                    udc_file.write_text(prev_udc + '\n', encoding='utf-8')
                except OSError:
                    pass

    def _resolve_on_canonical_mount(self, old_abs, same_card_legacy_mnts):
        """Resolve a legacy path onto the canonical mountpoint so os.rename stays same-vfsmount (zero-copy)."""
        if not old_abs or not str(old_abs).startswith('/'):
            return None
        norm = str(PurePosixPath(str(old_abs)))
        canonical_mnt = self.args.data_mount.rstrip('/')
        if norm.startswith(canonical_mnt + '/'):
            cand = self.path(norm)
            return cand if cand.exists() else None
        for lmnt in same_card_legacy_mnts:
            lm = lmnt.rstrip('/')
            if lm and norm.startswith(lm + '/'):
                rel = norm[len(lm) + 1:]
                # On real Linux, mounting the same block device on canonical_mnt exposes the identical tree there.
                mapped = self.path(canonical_mnt + '/' + rel)
                if mapped.exists():
                    return mapped
                # In isolated TemporaryDirectory unit tests where `mount` is mocked, fall back to the fixture path.
                if self.root != Path('/'):
                    legacy_p = self.path(norm)
                    if legacy_p.exists():
                        return legacy_p
        return None

    @staticmethod
    def _merge_dir_noclobber(src_dir, dst_dir):
        """Move files/subdirs from src_dir into dst_dir via zero-copy os.rename without overwriting existing files."""
        dst_dir.mkdir(parents=True, exist_ok=True)
        for item in list(src_dir.iterdir()):
            target = dst_dir / item.name
            if not target.exists():
                os.rename(item, target)
            elif item.is_dir() and target.is_dir():
                Installer._merge_dir_noclobber(item, target)
        try:
            if not any(src_dir.iterdir()):
                src_dir.rmdir()
        except OSError:
            pass

    def _is_safe_card_legacy_subpath(self, abs_path, allowed_mounts):
        """Return True only for a SentryPod child path strictly inside a card mount under /mnt/ (never /opt/mu300)."""
        if not abs_path or not str(abs_path).startswith('/'):
            return False
        pp = PurePosixPath(str(abs_path))
        if '..' in pp.parts or len(pp.parts) < 4:
            return False
        norm = str(pp)
        for mnt in allowed_mounts:
            m = str(mnt or '').rstrip('/')
            if m and (m == self.args.data_mount.rstrip('/') or m.startswith('/mnt/')):
                if norm.startswith(m + '/') and norm != m:
                    return True
        return False

    def _load_mu300_usb_boot(self):
        mod_path = self.source / 'scripts/mu300-usb-boot.py'
        if not mod_path.is_file():
            return None
        spec = importlib.util.spec_from_file_location('tsf_mu300_usb_boot', mod_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def _ensure_mu300_usb_storage_boot(self):
        """Idempotently patch stock MU300 USB boot scripts (with backup & sh -n check) and enable usb-storage-boot."""
        mod = self._load_mu300_usb_boot()
        if mod is None:
            return {'applied': False, 'reason': 'missing_helper', 'patched': [], 'flag_created': False}
        res = mod.apply(root=self.root)
        if res.get('applied'):
            print('已配置 MU300 USB 启动协调（新补丁 %d 项，已有支持 %d 项；/etc/mu300/usb-storage-boot 已启用，避免开机 10s/48s 重复重枚举）' %
                  (len(res.get('patched') or []), len(res.get('already_supported') or [])))
        elif res.get('reason') == 'anchor_not_found':
            print('提示：检测到 MU300 固件脚本版本结构不匹配，已安全跳过固件侧 USB 协调补丁（不影响主功能运行）')
        return res

    def clean_existing(self):
        """Completely remove existing/legacy installation before fresh apply (requires --confirm-clean)."""
        self.validate_options()
        if not getattr(self.args, 'confirm_clean', False):
            raise InstallError('清除已有安装必须传入 --confirm-clean 确认')
        if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
            raise InstallError('安装目标须为 ARM64 Linux F50；本机测试请运行 tests/test_install_f50.py')
        if os.geteuid() != 0:
            raise InstallError('请用 root 执行')

        old_kv = _parse_kv_file(self.path(CONF))
        self._stop_existing_services(disable=True)
        self._detach_legacy_usb_gadget()

        removed = []
        allowed_mnts = {self.args.data_mount.rstrip('/')}
        if old_kv.get('TSF_CARD_MNT', '').startswith('/mnt/'):
            allowed_mnts.add(old_kv['TSF_CARD_MNT'].rstrip('/'))
        extra_legacy = []
        for k in ('TSF_IMG', 'TSF_ARCHIVE', 'TSF_CACHE', 'TSF_LOG_DIR', 'TSF_LIVE_STATE'):
            val = old_kv.get(k, '')
            if val and val != self.data_home and not val.startswith(self.data_home + '/') and self._is_safe_card_legacy_subpath(val, allowed_mnts):
                extra_legacy.append(val)

        for target_abs in (APP, CONF, self.data_home, *extra_legacy):
            target = self.path(target_abs)
            if os.path.lexists(target):
                if target.is_symlink() or target.is_file():
                    target.unlink()
                else:
                    shutil.rmtree(target)
                removed.append(target_abs)
        for name in SERVICES:
            target = self.path('/etc/init.d/' + name)
            if os.path.lexists(target):
                target.unlink()
                removed.append('/etc/init.d/' + name)
        rc_dir = self.path('/etc/rc.d')
        if rc_dir.is_dir():
            for item in list(rc_dir.iterdir()):
                if any(item.name.endswith(s) for s in SERVICES):
                    if item.is_symlink() or item.is_file():
                        item.unlink()
                        removed.append('/etc/rc.d/' + item.name)
        cron_path = self.path('/etc/crontabs/root')
        if cron_path.is_file():
            old_mode = cron_path.stat().st_mode & 0o777
            old_text = cron_path.read_text(encoding='utf-8', errors='ignore')
            new_text = self._strip_cron_only(old_text)
            if new_text != old_text:
                tmp = cron_path.with_name('.tsf-cron-' + secrets.token_hex(6))
                write(tmp, new_text, old_mode)
                tmp.replace(cron_path)
                removed.append('/etc/crontabs/root(旧任务条目)')
        print('已清除旧版安装残留（%d 项）：%s' % (len(removed), '、'.join(removed) if removed else '无残留'))
        return removed

    def overwrite_install(self):
        """Overwrite legacy/incompatible installation, enforcing canonical /mnt/mmc/tesla-sentry/ layout without losing recordings."""
        self.validate_options()
        if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
            raise InstallError('安装目标须为 ARM64 Linux F50；本机测试请运行 tests/test_install_f50.py')
        if os.geteuid() != 0:
            raise InstallError('请用 root 执行')
        if not self.path('/etc/rc.common').is_file() or not self.path('/etc/init.d/cron').is_file():
            raise InstallError('需要 OpenWrt procd 与 cron；本安装器不安装系统固件')
        runtime_files = self.runtime_files()
        for name in ('blkid', 'flock', 'mount', 'umount', 'readlink', 'setsid'):
            if not self.tool(name):
                raise InstallError('缺少工具：' + name)
        run([self.python() if self.runtime else '/usr/bin/python3', '-c',
             'import sys,ssl,fcntl,http.server,zipfile,threading; assert sys.version_info >= (3,11)'])
        for dest, src in self.payload().items():
            if not src.is_file():
                raise InstallError('安装包缺少：' + str(src))
            if dest.endswith('.py'):
                compile(src.read_text(encoding='utf-8'), str(src), 'exec')

        mounts = [line.split() for line in self.path('/proc/mounts').read_text().splitlines() if len(line.split()) >= 4]
        conf_path = self.path(CONF)
        old_kv = _parse_kv_file(conf_path)
        canonical_mnt = self.args.data_mount.rstrip('/') or '/mnt/mmc'
        mounted = next((row for row in mounts if row[1].rstrip('/') == canonical_mnt), None)
        same_card_legacy_mnts = []

        if mounted:
            if mounted[2] != 'ext4' or 'rw' not in mounted[3].split(','):
                raise InstallError('数据盘须预先以 ext4 读写挂载到 ' + canonical_mnt)
            if _is_virtual_block_source(mounted[0]):
                raise InstallError('数据盘不支持循环镜像或虚拟块设备（%s），请卸载并改用外置物理 ext4 TF 卡挂载到 %s' % (mounted[0], canonical_mnt))
            if self.path(canonical_mnt).is_symlink():
                raise InstallError('数据盘挂载路径不能是符号链接')
            same_card_legacy_mnts = [row[1].rstrip('/') for row in mounts if row[0] == mounted[0] and row[1].rstrip('/') != canonical_mnt]
        else:
            # Find if the physical external TF card is currently mounted at a legacy mountpoint (e.g. /mnt/mu300-disk)
            candidates = []
            if old_kv.get('TSF_CARD_MNT'):
                candidates.append(old_kv['TSF_CARD_MNT'].rstrip('/'))
            for k in ('TSF_IMG', 'TSF_ARCHIVE'):
                v = old_kv.get(k, '')
                if v.startswith('/'):
                    for row in sorted(mounts, key=lambda r: len(r[1]), reverse=True):
                        mp = row[1].rstrip('/')
                        if mp and mp != '/' and (v == mp or v.startswith(mp + '/')):
                            candidates.append(mp)
                            break
            if canonical_mnt != '/mnt/mu300-disk':
                candidates.append('/mnt/mu300-disk')
            seen_cands = []
            for c in candidates:
                if c and c != canonical_mnt and c not in seen_cands:
                    seen_cands.append(c)
            for cand in seen_cands:
                row = next((r for r in mounts if r[1].rstrip('/') == cand), None)
                if not row:
                    continue
                if _is_virtual_block_source(row[0]):
                    raise InstallError(
                        '检测到旧挂载点 %s 使用循环镜像或虚拟设备（%s），不符合 SentryPod 物理 TF 卡标准；'
                        '请插入并挂载外置 ext4 TF 卡到 %s 后再执行覆盖或清除重装' % (cand, row[0], canonical_mnt)
                    )
                if row[2] == 'ext4' and 'rw' in row[3].split(','):
                    self.path(canonical_mnt).mkdir(parents=True, exist_ok=True)
                    mount_bin = self.tool('mount')
                    try:
                        run([mount_bin, '-t', 'ext4', '-o', 'noatime', row[0], canonical_mnt], timeout=30)
                    except InstallError:
                        run([mount_bin, '-t', 'ext4', row[0], canonical_mnt], timeout=30)
                    mounted = [row[0], canonical_mnt, 'ext4', 'rw,noatime']
                    same_card_legacy_mnts.append(cand)
                    print('已将原数据分区 %s（曾挂载于 %s）统一挂载至标准路径 %s' % (row[0], cand, canonical_mnt))
                    break
        if not mounted or mounted[2] != 'ext4' or 'rw' not in mounted[3].split(','):
            raise InstallError('数据盘须预先以 ext4 读写挂载到 ' + canonical_mnt)
        uuid = run([self.tool('blkid'), '-o', 'value', '-s', 'UUID', mounted[0]]).strip()
        if not re.fullmatch(r'[A-Za-z0-9-]+', uuid):
            raise InstallError('无法读取数据盘 UUID')

        gadgets = list(self.path('/sys/kernel/config/usb_gadget').glob('*/configs'))
        if len(gadgets) != 1:
            raise InstallError('需要固件预先建立唯一 USB Gadget；请先完成固件 USB 配置')
        gadget = gadgets[0].parent
        configs = [p.name for p in gadgets[0].iterdir() if p.is_dir()]
        controllers = [p.name for p in self.path('/sys/class/udc').iterdir()]
        bound = (gadget / 'UDC').read_text().strip()
        if len(configs) != 1 or not controllers or (not bound and len(controllers) != 1):
            raise InstallError('USB 配置或控制器不唯一；请先在固件中选择正确的 USB Device 控制器')
        udc = bound or controllers[0]
        losetup = self.tool('losetup')
        if not losetup and self.path('/opt/mu300/busybox-bin/losetup').is_file():
            losetup = '/opt/mu300/busybox-bin/losetup'
        if not losetup:
            raise InstallError('缺少可执行的 losetup')
        loop = run([losetup, '-f']).strip()
        if not re.fullmatch(r'/dev/loop[0-9]+', loop):
            loop = '/dev/loop3'
        self.device = dict(uuid=uuid, gadget='/' + gadget.relative_to(self.root).as_posix(),
                           gadget_config=configs[0], udc=udc, losetup=losetup, loop=loop)

        if getattr(self.args, 'allow_system_ffmpeg', False) and not (self.source / 'media/manifest.json').is_file():
            run([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py')], timeout=120)
        else:
            run([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py'), '--install'], timeout=420)

        lock = self.path('/tmp/tsf-install.lock')
        try:
            lock.mkdir()
        except FileExistsError as exc:
            raise InstallError('另一安装或升级任务正在执行，或上次中断留下 /tmp/tsf-install.lock') from exc
        stamp = time.strftime('%Y%m%d-%H%M%S')
        backups = []
        migrated_paths = []
        try:
            self._stop_existing_services(disable=False)
            # Detach any leftover USB mass_storage binding so old image files have no open kernel handle before rename
            self._detach_legacy_usb_gadget()

            app_dir = self.path(APP)
            app_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(app_dir, 0o755)
            data_dir = self.path(self.data_home)
            for sub in ('archive', 'cache', 'logs'):
                (data_dir / sub).mkdir(parents=True, exist_ok=True)

            # Standardize legacy TSF_IMG / TSF_ARCHIVE / TSF_LIVE_STATE into canonical /mnt/mmc/tesla-sentry/ (zero-copy rename)
            canonical_img = self.data_home + '/teslacam.img'
            canonical_arc = self.data_home + '/archive'
            canonical_state = self.data_home + '/live-state.json'
            image = self.path(canonical_img)
            archive_dir = self.path(canonical_arc)

            old_img = old_kv.get('TSF_IMG', '')
            if old_img and old_img != canonical_img:
                old_img_path = self._resolve_on_canonical_mount(old_img, same_card_legacy_mnts)
                if old_img_path and old_img_path != image and old_img_path.is_file() and old_img_path.stat().st_size > 0:
                    if not image.is_file() or image.stat().st_size == 0:
                        if image.exists():
                            image.unlink()
                        os.rename(old_img_path, image)
                        migrated_paths.append(f'{old_img} -> {canonical_img}')
                        print('已将旧虚拟 U 盘镜像归位：%s -> %s（零拷贝）' % (old_img, canonical_img))
                    else:
                        print('提示：标准路径镜像 %s 已存在，保留原文件 %s 未删除' % (canonical_img, old_img))
                elif old_img_path is None:
                    print('提示：旧配置 TSF_IMG=%s 不在当前外置 TF 卡上，将统一启用标准路径 %s' % (old_img, canonical_img))

            old_arc = old_kv.get('TSF_ARCHIVE', '').rstrip('/')
            if old_arc and old_arc != canonical_arc:
                old_arc_path = self._resolve_on_canonical_mount(old_arc, same_card_legacy_mnts)
                mnt_root_path = self.path(canonical_mnt)
                if (old_arc_path and old_arc_path != archive_dir and old_arc_path != mnt_root_path and
                        old_arc_path.is_dir() and not str(archive_dir).startswith(str(old_arc_path) + os.sep)):
                    if not any(archive_dir.iterdir()):
                        archive_dir.rmdir()
                        os.rename(old_arc_path, archive_dir)
                    else:
                        self._merge_dir_noclobber(old_arc_path, archive_dir)
                    migrated_paths.append(f'{old_arc} -> {canonical_arc}')
                    print('已将旧录像归档目录归位：%s -> %s（零拷贝，全部录像完整保留）' % (old_arc, canonical_arc))
                elif old_arc_path is None:
                    print('提示：旧配置 TSF_ARCHIVE=%s 不在当前外置 TF 卡上，将统一启用标准路径 %s' % (old_arc, canonical_arc))

            old_state = old_kv.get('TSF_LIVE_STATE', '')
            if old_state and old_state != canonical_state:
                old_state_path = self._resolve_on_canonical_mount(old_state, same_card_legacy_mnts)
                state_target = self.path(canonical_state)
                if old_state_path and old_state_path != state_target and old_state_path.is_file() and not state_target.exists():
                    os.rename(old_state_path, state_target)
                    migrated_paths.append(f'{old_state} -> {canonical_state}')

            if self.runtime:
                for name, info in runtime_files.items():
                    target = app_dir / 'runtime' / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(self.runtime / name, target)
                    os.chmod(target, info['mode'])
                shutil.copyfile(self.runtime / 'manifest.json', app_dir / 'runtime/manifest.json')

            for dest, src in self.payload().items():
                target = self.path(dest)
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name('.' + target.name + '.new-' + secrets.token_hex(4))
                write(tmp, _read_payload_content(src), 0o644 if '/static/' in dest else 0o755)
                tmp.replace(target)
            self.deploy_vpu_runtime(app_dir)

            # Preserve existing credentials/settings or create defaults if absent
            auth_file = app_dir / 'auth.conf'
            if not auth_file.is_file():
                password = None
                pw_file = getattr(self.args, 'password_file', None)
                if pw_file:
                    raw_pw = Path(pw_file).read_text(encoding='utf-8').rstrip('\r\n')
                    if not 6 <= len(raw_pw) <= 128 or '\n' in raw_pw or '\r' in raw_pw:
                        raise InstallError('自定义管理员密码须为 6～128 位单行字符')
                    password = raw_pw
                if not password:
                    password = 'admin'
                write(auth_file, 'user=admin\npass=%s\nsecret=%s\nttl=2592000\n' %
                      (password, secrets.token_hex(32)), 0o600)
            settings_file = app_dir / 'settings.json'
            if not settings_file.is_file():
                write(settings_file, '{"auto_update": false}\n', 0o600)

            if not image.is_file() or image.stat().st_size == 0:
                run([self.python(), '-B', str(self.source / 'scripts/mkexfat.py'),
                     str(image), str(self.args.size_gb)])
                with image.open('rb') as stream:
                    header = stream.read(11)
                if header[3:11] != b'EXFAT   ':
                    raise InstallError('新镜像校验失败')
            else:
                img_bytes = image.stat().st_size
                if img_bytes >= GIB and img_bytes % GIB == 0 and 1 <= (img_bytes // GIB) <= storage_allocation.MAX_USB_GIB:
                    self.args.size_gb = img_bytes // GIB

            # Backup & regenerate strictly canonical /etc/tesla-sentry.conf (preserving existing port)
            if conf_path.is_file():
                bak = conf_path.with_name(f'tesla-sentry.conf.bak.overwrite-{stamp}')
                shutil.copy2(conf_path, bak)
                backups.append(str(bak))
                if old_kv.get('TSF_PORT', '').isdigit() and self.args.port == 8080:
                    self.args.port = int(old_kv['TSF_PORT'])
            tmp_conf = conf_path.with_name('.tesla-sentry.conf.new-' + secrets.token_hex(4))
            write(tmp_conf, self.configuration(), 0o644)
            tmp_conf.replace(conf_path)

            # Backup & migrate incompatible legacy storage.json (e.g. archive_gib=0 / drive_gib=0)
            storage_path = app_dir / 'storage.json'
            if storage_path.is_file() and storage_allocation.inspect_legacy_file(storage_path):
                bak = app_dir / f'storage.json.bak.overwrite-{stamp}'
                shutil.copy2(storage_path, bak)
                os.chmod(bak, 0o600)
                backups.append(str(bak))
                try:
                    disk = storage_allocation.snapshot(image, archive_dir, data_dir / 'cache')
                except (OSError, ValueError, AttributeError):
                    usage = shutil.disk_usage(self.path(canonical_mnt))
                    disk = dict(budget_bytes=usage.free + image.stat().st_size,
                                usb_bytes=image.stat().st_size,
                                archive_bytes=0, drive_bytes=0, cache_gib=storage_allocation.CACHE_GIB)
                migrated_vals, _ = storage_allocation.load_for_disk(disk, storage_path)
                migrated_policy = storage_allocation.load_policy_compatible(storage_path)
                storage_allocation.save(migrated_vals, path=storage_path, policy=migrated_policy)
                os.chmod(storage_path, 0o600)
                print('已迁移旧版 storage.json -> %s（原文件已备份至 %s）' % (migrated_vals, bak.name))

            # Ensure single rc.d boot gate (tsf-mount only); strip duplicate legacy S*/K* links for sub-services
            rc_dir = self.path('/etc/rc.d')
            rc_dir.mkdir(parents=True, exist_ok=True)
            for item in list(rc_dir.iterdir()):
                if any(item.name.endswith(s) for s in ('tesla-gadget', 'tesla-live', 'tesla-viewer')):
                    if item.is_symlink() or item.is_file():
                        item.unlink()
            for name in ('S08tsf-mount', 'K99tsf-mount'):
                target = rc_dir / name
                if os.path.lexists(target):
                    target.unlink()
                target.symlink_to('../init.d/tsf-mount')

            self._ensure_mu300_usb_storage_boot()

            cron_path = self.path('/etc/crontabs/root')
            cron_path.parent.mkdir(parents=True, exist_ok=True)
            old_cron = cron_path.read_text(encoding='utf-8', errors='ignore') if cron_path.is_file() else ''
            old_mode = cron_path.stat().st_mode & 0o777 if cron_path.is_file() else 0o600
            cron_new = self.cron_text(old_cron, strip_legacy=True)
            tmp_cron = cron_path.with_name('.tsf-cron-' + secrets.token_hex(6))
            write(tmp_cron, cron_new, old_mode)
            tmp_cron.replace(cron_path)

            # Write managed installation manifest
            marker = app_dir / MARKER
            tmp_marker = marker.with_name('.installation.json.new-' + secrets.token_hex(4))
            write(tmp_marker, json.dumps({'files': self.source_hashes(),
                                          'options': self.options_record()}, indent=2) + '\n', 0o644)
            tmp_marker.replace(marker)

            # Best-effort cleanup of duplicate legacy mountpoint (non-fatal if shell cwd is inside it)
            if self.root == Path('/') and same_card_legacy_mnts:
                umount_bin = self.tool('umount')
                if umount_bin:
                    for lmnt in same_card_legacy_mnts:
                        if lmnt.startswith('/mnt/') and lmnt != canonical_mnt:
                            subprocess.run([umount_bin, lmnt], capture_output=True, timeout=10, check=False)
        finally:
            if lock.exists():
                lock.rmdir()
        extra_note = ('；路径归位：%d 项' % len(migrated_paths)) if migrated_paths else ''
        print('覆盖安装完成（已统一至标准路径 %s，保留现有录像、车机 U 盘镜像与登录凭据；备份文件：%d 个%s）。' %
              (self.data_home, len(backups), extra_note))
        return True

    def preflight(self, install_media=False):
        self.validate_options()
        if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
            raise InstallError('安装目标须为 ARM64 Linux F50；本机测试请运行 tests/test_install_f50.py')
        if os.geteuid() != 0:
            raise InstallError('请用 root 执行')
        if not self.path('/etc/rc.common').is_file() or not self.path('/etc/init.d/cron').is_file():
            raise InstallError('需要 OpenWrt procd 与 cron；本安装器不安装系统固件')
        runtime_files = self.runtime_files()
        if self.existing_install():
            return False
        for name in ('blkid', 'flock', 'mount', 'umount', 'readlink', 'setsid'):
            if not self.tool(name):
                raise InstallError('缺少工具：' + name)
        run([self.python() if self.runtime else '/usr/bin/python3', '-c',
             'import sys,ssl,fcntl,http.server,zipfile,threading; assert sys.version_info >= (3,11)'])
        if self.runtime:
            run([self.python(), '-B', str(self.source / 'scripts/check-runtime.py')], timeout=90)
        for dest, src in self.payload().items():
            if not src.is_file():
                raise InstallError('安装包缺少：' + str(src))
            if dest.endswith('.py'):
                compile(src.read_text(encoding='utf-8'), str(src), 'exec')
        mounts = [line.split() for line in self.path('/proc/mounts').read_text().splitlines() if len(line.split()) >= 4]
        req_pools = self.required_bytes_by_pool()
        app_bytes = sum(info['size'] for info in runtime_files.values()) + 128 * 1024 * 1024
        uuid = ''
        if self.uses_internal:
            pc = self._load_prepare_card()
            int_info = pc.discover_internal_storage(
                root=self.root,
                internal_data=self.internal_home,
                disk_usage_fn=lambda _p: shutil.disk_usage(self.path('/opt')),
            )
            if not int_info['eligible']:
                raise InstallError(int_info['reason'] or '当前设备不支持机身内部存储或双存储模式，请改用外置 TF 卡')
            need_internal = req_pools['internal'] + app_bytes
            if shutil.disk_usage(self.path('/opt')).free < need_internal:
                raise InstallError(
                    '机身内部存储至少需要 %d GiB 空闲空间（含 %d GiB 系统保留空间、数据配额与程序体积）' %
                    ((need_internal + GIB - 1) // GIB, storage_allocation.INTERNAL_OS_RESERVE_GIB)
                )
        else:
            if shutil.disk_usage(self.path('/opt')).free < app_bytes:
                raise InstallError('/opt 至少需要 %d MiB 空闲空间' % ((app_bytes + (1 << 20) - 1) >> 20))
        if self.uses_card:
            mounted = next((row for row in mounts if row[1] == self.args.data_mount), None)
            if not mounted or mounted[2] != 'ext4' or 'rw' not in mounted[3].split(','):
                raise InstallError('数据盘须预先以 ext4 读写挂载到 ' + self.args.data_mount)
            if _is_virtual_block_source(mounted[0]):
                raise InstallError('数据盘不支持循环镜像或虚拟块设备（%s），请卸载并改用外置物理 ext4 TF 卡挂载到 %s' %
                                   (mounted[0], self.args.data_mount))
            if self.path(self.args.data_mount).is_symlink():
                raise InstallError('数据盘挂载路径不能是符号链接')
            uuid = run([self.tool('blkid'), '-o', 'value', '-s', 'UUID', mounted[0]]).strip()
            if not re.fullmatch(r'[A-Za-z0-9-]+', uuid):
                raise InstallError('无法读取数据盘 UUID')
            if shutil.disk_usage(self.path(self.args.data_mount)).free < req_pools['card']:
                raise InstallError('外置 TF 卡至少需要 %d GiB 空闲空间（按当前角色配额核算）' %
                                   ((req_pools['card'] + GIB - 1) // GIB))
        gadgets = list(self.path('/sys/kernel/config/usb_gadget').glob('*/configs'))
        if len(gadgets) != 1:
            raise InstallError('需要固件预先建立唯一 USB Gadget；请先完成固件 USB 配置')
        gadget = gadgets[0].parent
        configs = [p.name for p in gadgets[0].iterdir() if p.is_dir()]
        controllers = [p.name for p in self.path('/sys/class/udc').iterdir()]
        bound = (gadget / 'UDC').read_text().strip()
        if len(configs) != 1 or not controllers or (not bound and len(controllers) != 1):
            raise InstallError('USB 配置或控制器不唯一；请先在固件中选择正确的 USB Device 控制器')
        udc = bound or controllers[0]
        if udc not in controllers:
            raise InstallError('USB 控制器不可用')
        if any(gadget.glob('functions/mass_storage*')):
            raise InstallError('USB 已存在 mass_storage 功能；保留现有导出，停止安装')
        # Do not load modules or mount configfs during a check.
        supported = self.path('/proc/filesystems').read_text().split()
        if 'exfat' not in supported or 'configfs' not in supported:
            raise InstallError('内核须预先启用 exFAT 和 configfs')
        mass_storage = self.path('/sys/module/usb_f_mass_storage').exists()
        if not mass_storage:
            import gzip
            config = self.path('/proc/config.gz')
            if config.is_file():
                with gzip.open(config, 'rt') as stream:
                    mass_storage = 'CONFIG_USB_F_MASS_STORAGE=y' in stream.read()
        if not mass_storage:
            raise InstallError('未确认 USB mass storage 支持；请先加载匹配内核的 usb_f_mass_storage')
        losetup = self.tool('losetup')
        if not losetup and self.path('/opt/mu300/busybox-bin/losetup').is_file():
            losetup = '/opt/mu300/busybox-bin/losetup'
        if not losetup:
            raise InstallError('缺少可执行的 losetup')
        loop = run([losetup, '-f']).strip()
        if not re.fullmatch(r'/dev/loop[0-9]+', loop):
            raise InstallError('没有可用 loop 设备')
        self.device = dict(uuid=uuid, gadget='/' + gadget.relative_to(self.root).as_posix(),
                           gadget_config=configs[0], udc=udc, losetup=losetup, loop=loop)
        if not install_media:
            if getattr(self.args, 'allow_system_ffmpeg', False) and not (self.source / 'media/manifest.json').is_file():
                run([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py')], timeout=120)
            else:
                run([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py'), '--bundle-check'], timeout=120)
        with socket.socket() as probe:
            try:
                probe.bind(('0.0.0.0', self.args.port))
            except OSError as exc:
                raise InstallError('端口不可用：%s' % self.args.port) from exc
        for key, value in self.device.items():
            if key == 'uuid' and not self.uses_card and value == '':
                continue
            if not re.fullmatch(r'[A-Za-z0-9_./-]+', value):
                raise InstallError('设备路径或标识包含不支持的字符')
        return True

    def install(self):
        if not self.preflight(install_media=True):
            print('相同版本已安装，未改动配置、凭据、录像或服务。')
            return False
        lock = self.path('/tmp/tsf-install.lock')
        try:
            lock.mkdir()
        except FileExistsError as exc:
            raise InstallError('另一安装任务正在执行，或上次中断留下 /tmp/tsf-install.lock') from exc
        created = []
        stages = []
        cron_path = self.path('/etc/crontabs/root')
        old_cron = None
        old_cron_mode = 0o600
        cron_changed = False
        mu300_patch = None
        try:
            old_cron = cron_path.read_bytes() if cron_path.exists() else None
            old_cron_mode = cron_path.stat().st_mode & 0o777 if cron_path.exists() else 0o600
            # Recheck under the install lock before publishing any files.
            if self.existing_install():
                return False
            if getattr(self.args, 'allow_system_ffmpeg', False) and not (self.source / 'media/manifest.json').is_file():
                run([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py')], timeout=120)
            else:
                run([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py'), '--install'], timeout=420)
            app_stage = Path(tempfile.mkdtemp(prefix='.tsf-app-', dir=self.path('/opt')))
            stages.append(app_stage)
            os.chmod(app_stage, 0o755)
            _, roles = self.storage_layout()
            card_stage = None
            if self.uses_card:
                card_stage = Path(tempfile.mkdtemp(prefix='.tsf-data-', dir=self.path(self.args.data_mount)))
                stages.append(card_stage)
                os.chmod(card_stage, 0o755)
            int_stage = None
            int_inside_app = self.internal_home.startswith(APP + '/')
            if self.uses_internal:
                if int_inside_app:
                    rel_int = self.internal_home[len(APP) + 1:]
                    int_stage = app_stage / rel_int
                    int_stage.mkdir(parents=True, exist_ok=True)
                else:
                    int_parent = self.path(self.internal_home).parent
                    int_parent.mkdir(parents=True, exist_ok=True)
                    int_stage = Path(tempfile.mkdtemp(prefix='.tsf-int-', dir=int_parent))
                    stages.append(int_stage)
                os.chmod(int_stage, 0o755)
            if self.runtime:
                for name, info in self.runtime_files().items():
                    target = app_stage / 'runtime' / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(self.runtime / name, target)
                    os.chmod(target, info['mode'])
                shutil.copyfile(self.runtime / 'manifest.json', app_stage / 'runtime/manifest.json')
            for dest, src in self.payload().items():
                if dest.startswith(APP + '/'):
                    rel = dest[len(APP) + 1:]
                    target = app_stage / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    write(target, _read_payload_content(src), 0o644 if rel.startswith('static/') else 0o755)
            self.deploy_vpu_runtime(app_stage)
            password = None
            pw_file = getattr(self.args, 'password_file', None)
            if pw_file:
                raw_pw = Path(pw_file).read_text(encoding='utf-8')
                if raw_pw.endswith('\n'):
                    raw_pw = raw_pw[:-1]
                if raw_pw.endswith('\r'):
                    raw_pw = raw_pw[:-1]
                if not 6 <= len(raw_pw) <= 128 or '\n' in raw_pw or '\r' in raw_pw:
                    raise InstallError('自定义管理员密码须为 6～128 位单行字符')
                password = raw_pw
            if not password:
                password = 'admin'
            write(app_stage / 'auth.conf', 'user=admin\npass=%s\nsecret=%s\nttl=2592000\n' %
                  (password, secrets.token_hex(32)), 0o600)
            write(app_stage / 'settings.json', '{"auto_update": false}\n', 0o600)

            stage_for = lambda pname: int_stage if pname == 'internal' else card_stage
            arc_stage_dir = stage_for(roles['archive']) / 'archive'
            cache_stage_dir = stage_for(roles['cache']) / 'cache'
            logs_stage_dir = (int_stage if self.uses_internal else card_stage) / 'logs'
            for d in (arc_stage_dir, cache_stage_dir, logs_stage_dir):
                d.mkdir(parents=True, exist_ok=True)
            img_stage_file = stage_for(roles['img']) / 'teslacam.img'
            run([self.python(), '-B', str(self.source / 'scripts/mkexfat.py'),
                 str(img_stage_file), str(self.args.size_gb)])
            with img_stage_file.open('rb') as stream:
                header = stream.read(11)
            if header[3:11] != b'EXFAT   ' or img_stage_file.stat().st_size != self.args.size_gb * GIB:
                raise InstallError('新镜像校验失败')
            env = os.environ.copy()
            env.update(TSF_ARCHIVE=str(arc_stage_dir), TSF_CACHE=str(cache_stage_dir),
                       TSF_AUTH_FILE=str(app_stage / 'auth.conf'),
                       TSF_SETTINGS=str(app_stage / 'settings.json'))
            run([self.python(), '-B', str(app_stage / 'sentry-viewer.py'), '--ota-check'], env=env)
            write(app_stage / MARKER, json.dumps({'files': self.source_hashes(),
                  'options': self.options_record()}, indent=2) + '\n')
            if card_stage is not None:
                card_stage.rename(self.path(self.data_home))
                created.append(self.path(self.data_home))
            if int_stage is not None and not int_inside_app:
                int_stage.rename(self.path(self.internal_home))
                created.append(self.path(self.internal_home))
            app_stage.rename(self.path(APP))
            created.append(self.path(APP))
            # Exclusive creates protect against unexpected files appearing after preflight.
            for dest, src in self.payload().items():
                if dest.startswith('/etc/init.d/'):
                    target = self.path(dest)
                    write(target, src.read_text(encoding='utf-8'), 0o755, created)
            target = self.path(CONF)
            write(target, self.configuration(), created=created)
            # Only the mount gate starts at boot. It starts the dependent services in order.
            for name in ('S08tsf-mount', 'K99tsf-mount'):
                target = self.path('/etc/rc.d/' + name)
                target.symlink_to('../init.d/tsf-mount')
                created.append(target)
            mu300_patch = self._ensure_mu300_usb_storage_boot()
            cron_new = self.cron_text((old_cron or b'').decode('utf-8'))
            if (cron_path.read_bytes() if cron_path.exists() else None) != old_cron:
                raise InstallError('安装期间定时任务被其他程序修改，停止发布')
            # Replace atomically so cron never reads half a block.
            temporary = cron_path.with_name('.tsf-cron-' + secrets.token_hex(6))
            write(temporary, cron_new, old_cron_mode, created)
            temporary.replace(cron_path)
            cron_changed = True
            # OpenWrt cron observes the crontab directory without a restart.
        except BaseException:
            if mu300_patch and (mu300_patch.get('patched') or mu300_patch.get('flag_created')):
                mod = self._load_mu300_usb_boot()
                if mod is not None:
                    mod.revert(
                        root=self.root,
                        only_files=mu300_patch.get('patched') or [],
                        remove_flag=('force' if mu300_patch.get('flag_created') else False),
                    )
            if cron_changed:
                if old_cron is None:
                    cron_path.unlink()
                else:
                    cron_path.write_bytes(old_cron)
                    os.chmod(cron_path, old_cron_mode)
            for path in reversed(created):
                if path.is_symlink() or path.is_file():
                    path.unlink()
                elif path.is_dir():
                    shutil.rmtree(path)
            raise
        finally:
            for path in stages:
                if path.exists():
                    shutil.rmtree(path)
            lock.rmdir()
        print('安装完成。账号 admin；未自定义密码时默认密码 admin（凭据保存在 /opt/tesla-sentry/auth.conf）。')
        print('启动命令：/etc/init.d/tsf-mount start；网页端口：%s' % self.args.port)
        return True

    def upgrade(self):
        """Upgrade application code & scripts in-place without touching recordings, USB export, or user configs."""
        if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
            raise InstallError('升级目标须为 ARM64 Linux F50；本机测试请运行 tests/test_deploy_layer1.py')
        if os.geteuid() != 0:
            raise InstallError('请用 root 执行')
        app_dir = self.path(APP)
        if not app_dir.is_dir():
            raise InstallError('未发现已有安装 %s；全新安装请改用 --apply' % APP)
        run([self.python() if self.runtime else '/usr/bin/python3', '-c',
             'import sys,ssl,fcntl,http.server,zipfile,threading; assert sys.version_info >= (3,11)'])
        for dest, src in self.payload().items():
            if not src.is_file():
                raise InstallError('源码包缺少：' + str(src))
            if dest.endswith('.py'):
                compile(src.read_text(encoding='utf-8'), str(src), 'exec')
        if (self.source / 'media/manifest.json').is_file():
            run([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py'), '--install'], timeout=420)
        else:
            run([self.python(), '-B', str(self.source / 'scripts/ffmpeg-system.py')], timeout=120)
        lock = self.path('/tmp/tsf-install.lock')
        try:
            lock.mkdir()
        except FileExistsError as exc:
            raise InstallError('另一安装或升级任务正在执行，或上次中断留下 /tmp/tsf-install.lock') from exc
        updated = []
        try:
            for dest, src in self.payload().items():
                if dest.startswith(APP + '/'):
                    target = self.path(dest)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tmp = target.with_name('.' + target.name + '.new-' + secrets.token_hex(4))
                    write(tmp, _read_payload_content(src), 0o644 if '/static/' in dest else 0o755)
                    tmp.replace(target)
                    updated.append(dest)
                elif dest.startswith('/etc/init.d/') and (getattr(self.args, 'update_init', False) or (app_dir / MARKER).is_file()):
                    target = self.path(dest)
                    tmp = target.with_name('.' + target.name + '.new-' + secrets.token_hex(4))
                    write(tmp, src.read_text(encoding='utf-8'), 0o755)
                    tmp.replace(target)
                    updated.append(dest)
            self.deploy_vpu_runtime(app_dir)
            marker = app_dir / MARKER
            if marker.is_file():
                try:
                    saved = json.loads(marker.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    saved = {}
                saved['files'] = self.source_hashes()
                tmp = marker.with_name('.installation.json.new-' + secrets.token_hex(4))
                write(tmp, json.dumps(saved, indent=2) + '\n', 0o644)
                tmp.replace(marker)
        finally:
            if lock.exists():
                lock.rmdir()
        print('升级完成，共更新 %d 个文件（已保留凭据、推送/存储配置、镜像与全部录像）。' % len(updated))
        legacy_storage = storage_allocation.inspect_legacy_file(app_dir / 'storage.json')
        if legacy_storage:
            print('提示：检测到 %s，已自动启用兼容模式保护现有录像；升级后在网页「设置 → 存储分配」核对并保存即可切换为新格式。' % legacy_storage)
        return True

    def restart_upgraded(self):
        """Restart viewer & live-sync services without disturbing active USB export."""
        for svc in ('tesla-live', 'tesla-viewer'):
            init_script = self.path('/etc/init.d/' + svc)
            if init_script.is_file():
                run([str(init_script), 'restart'], timeout=30)
        port = self.args.port
        conf = self.path(CONF)
        if conf.is_file():
            for line in conf.read_text(encoding='utf-8', errors='ignore').splitlines():
                if line.startswith('TSF_PORT='):
                    val = line.split('=', 1)[1].strip().strip('"\'')
                    if val.isdigit():
                        port = int(val)
        for _ in range(20):
            try:
                with urllib.request.urlopen('http://127.0.0.1:%s/api/ver' % port, timeout=2) as response:
                    if response.status == 200:
                        print('升级后服务健康检查通过：' + response.read().decode('utf-8', 'replace').strip())
                        return
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(1)
        raise InstallError('升级后查看器健康检查超时；请检查 logread')

    def start(self):
        # Installation remains intact if startup fails; no blind reinstall or USB rollback.
        run(['/etc/init.d/tsf-mount', 'start'], timeout=90)
        run(['/etc/init.d/tesla-live', 'running'])
        run(['/etc/init.d/tesla-viewer', 'running'])
        expected = self.img_path
        lun = self.path(self.device['gadget']) / 'functions/mass_storage.0/lun.0/file'
        if lun.read_text().strip() != expected:
            raise InstallError('启动后 USB 镜像绑定校验失败；安装文件已保留')
        for attempt in range(20):
            try:
                with urllib.request.urlopen('http://127.0.0.1:%s/login' % self.args.port, timeout=2) as response:
                    if response.status == 200:
                        print('查看器、同步服务与 USB 镜像绑定检查通过。')
                        return
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(1)
        raise InstallError('查看器启动检查超时；请查看 logread 与 tesla-gadget.log，安装文件已保留')


def main(argv=None):
    args = arguments(argv)
    if getattr(args, 'inspect_existing', False):
        print(json.dumps(detect_existing_install(Path('/'), args.data_mount), ensure_ascii=False))
        return 0
    installer = Installer(Path(__file__).resolve().parents[1], args)
    try:
        if installer.args.apply:
            if installer.args.existing == 'overwrite':
                installed = installer.overwrite_install()
                if installed and installer.args.start:
                    installer.start()
            elif installer.args.existing == 'clean':
                installer.clean_existing()
                installed = installer.install()
                if installed and installer.args.start:
                    installer.start()
            else:
                installed = installer.install()
                if installed and installer.args.start:
                    installer.start()
        elif installer.args.upgrade:
            installer.upgrade()
            if installer.args.start:
                installer.restart_upgraded()
        elif installer.preflight():
            print('检查通过。需要 %d GiB 数据盘空闲空间；尚未写入文件或启动服务。' %
                  (installer.required_bytes() // GIB))
        else:
            print('相同版本已安装，未改动设备。')
        return 0
    except (InstallError, OSError, UnicodeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print('安装未完成：%s' % exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
