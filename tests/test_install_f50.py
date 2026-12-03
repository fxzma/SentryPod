"""Fresh installs use a temporary filesystem; never touch host services or USB."""
import importlib.util
import hashlib
import json
import socket
from pathlib import Path
import tempfile
import unittest
import types
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


class InstallTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('install_f50', REPO / 'scripts/install-f50.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with socket.socket() as port_probe:
            port_probe.bind(('127.0.0.1', 0))
            port = port_probe.getsockname()[1]
        self.args = self.module.arguments(['--size-gb', '1', '--archive-gb', '2', '--drive-gb', '1', '--port', str(port)])
        self.installer = self.module.Installer(REPO, self.args, root=self.root)

    def test_default_is_check_only(self):
        args = self.module.arguments([])
        self.assertFalse(args.apply)
        self.assertFalse(args.start)

    def test_custom_media_paths_are_not_install_options(self):
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            for option in ('--ffmpeg', '--ffprobe'):
                with self.assertRaises(SystemExit):
                    self.module.arguments([option, '/custom/tool'])

    def test_shell_metacharacters_in_paths_are_rejected(self):
        self.args.data_mount = '/mnt/card;reboot'
        with self.assertRaisesRegex(self.module.InstallError, '路径'):
            self.installer.validate_options()

    def test_disk_budget_includes_full_image_and_archive(self):
        self.assertEqual(self.installer.required_bytes(), 3 * (1 << 30))

    def test_existing_unmanaged_install_is_never_overwritten(self):
        app = self.installer.path('/opt/tesla-sentry')
        app.mkdir(parents=True)
        old = app / 'sentry-viewer.py'
        old.write_text('existing installation', encoding='utf-8')
        with self.assertRaisesRegex(self.module.InstallError, '已有'):
            self.installer.existing_install()
        self.assertEqual(old.read_text(encoding='utf-8'), 'existing installation')

    def test_existing_empty_directory_is_also_protected(self):
        self.installer.path('/mnt/mmc/tesla-sentry').mkdir(parents=True)
        with self.assertRaisesRegex(self.module.InstallError, '已有'):
            self.installer.existing_install()

    def test_generated_config_has_device_uuid_and_private_update_defaults(self):
        self.installer.device = {'uuid': 'new-card-uuid', 'gadget': '/sys/kernel/config/usb_gadget/linux',
                                 'udc': '25100000.dwc3', 'gadget_config': 'c.1',
                                 'ffmpeg': '/usr/bin/ffmpeg', 'ffprobe': '/usr/bin/ffprobe',
                                 'losetup': '/sbin/losetup', 'loop': '/dev/loop3'}
        conf = self.installer.configuration()
        self.assertIn('TSF_CARD_UUID=new-card-uuid\n', conf)
        self.assertIn('TSF_CACHE=/mnt/mmc/tesla-sentry/cache\n', conf)
        self.assertNotIn('/opt/mu300', conf)
        self.assertIn('TSF_DRIVE_MAX_GB=1\n', conf)

    def test_cron_merge_preserves_other_jobs_and_is_idempotent(self):
        original = '# local tasks\n0 * * * * /usr/bin/backup\n'
        merged = self.installer.cron_text(original)
        self.assertTrue(merged.startswith(original))
        self.assertEqual(self.installer.cron_text(merged), merged)
        self.assertIn('tesla-viewer running', merged)

    def prepare_device(self):
        for directory in ('/opt', '/tmp', '/etc/init.d', '/etc/rc.d', '/etc/crontabs', '/mnt/mmc',
                          '/sys/kernel/config/usb_gadget/linux/configs/c.1',
                          '/sys/kernel/config/usb_gadget/linux/functions',
                          '/sys/class/udc/25100000.dwc3', '/sys/module/usb_f_mass_storage', '/proc'):
            self.installer.path(directory).mkdir(parents=True, exist_ok=True)
        for name, value in {
            '/etc/rc.common': '# fixture', '/etc/init.d/cron': '# fixture',
            '/etc/crontabs/root': '# other job\n0 * * * * /usr/bin/backup\n',
            '/proc/mounts': '/dev/mmcblk1p1 /mnt/mmc ext4 rw,noatime 0 0\n',
            '/proc/filesystems': 'ext4\nexfat\nnodev configfs\n',
            '/sys/kernel/config/usb_gadget/linux/UDC': '25100000.dwc3\n',
        }.items():
            self.installer.path(name).write_text(value, encoding='utf-8')
        self.enterContext(patch.object(self.module.platform, 'system', return_value='Linux'))
        self.enterContext(patch.object(self.module.platform, 'machine', return_value='aarch64'))
        self.enterContext(patch.object(self.module.os, 'geteuid', return_value=0, create=True))
        self.enterContext(patch.object(self.module.shutil, 'which', side_effect=lambda n: '/usr/bin/' + n))
        self.enterContext(patch.object(self.module.shutil, 'disk_usage',
                                      return_value=types.SimpleNamespace(free=120 * (1 << 30))))
        self.commands = []
        self.enterContext(patch.object(self.module, 'run', side_effect=self.fake_run))
        if self.module.os.name == 'nt':
            # Windows users may lack symlink privilege. CI checks real Linux links.
            self.enterContext(patch.object(Path, 'symlink_to',
                lambda link, target: link.write_text('symlink:' + target, encoding='utf-8')))

    def fake_run(self, command, **kwargs):
        self.commands.append(command)
        if Path(command[0]).name == 'blkid':
            return 'new-card-uuid\n'
        if command[-1] == '-f':
            return '/dev/loop3\n'
        if command[-1] == '-filters':
            return ' scale V->V\n pad V->V\n fps V->V\n xstack N->V\n setsar V->V\n subtitles V->V\n'
        if any(str(part).endswith('mkexfat.py') for part in command):
            # Real image creation in a temporary directory, never a mounted drive.
            import subprocess
            subprocess.run(command, check=True, capture_output=True)
        return ''

    def test_preflight_never_creates_installation_or_changes_cron(self):
        self.prepare_device()
        original = self.installer.path('/etc/crontabs/root').read_bytes()
        self.assertTrue(self.installer.preflight())
        self.assertFalse(self.installer.path(self.module.APP).exists())
        self.assertEqual(self.installer.path('/etc/crontabs/root').read_bytes(), original)
        self.assertFalse(any('/etc/init.d/' in str(c) for c in self.commands))
        self.assertFalse(any('--install' in c for c in self.commands))

    def test_wrong_filesystem_and_missing_card_fail_before_any_install(self):
        self.prepare_device()
        for mounts in ('', '/dev/mmcblk1p1 /mnt/mmc exfat rw 0 0\n',
                       '/dev/mmcblk1p1 /mnt/mmc ext4 ro 0 0\n'):
            self.installer.path('/proc/mounts').write_text(mounts, encoding='utf-8')
            with self.assertRaisesRegex(self.module.InstallError, 'ext4'):
                self.installer.preflight()
        self.assertFalse(self.installer.path(self.module.APP).exists())

    def test_preflight_rejects_insufficient_disk_and_existing_usb_export(self):
        self.prepare_device()
        with patch.object(self.module.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=2 << 30)):
            with self.assertRaisesRegex(self.module.InstallError, '空闲'):
                self.installer.preflight()
        self.installer.path('/sys/kernel/config/usb_gadget/linux/functions/mass_storage.0').mkdir()
        with self.assertRaisesRegex(self.module.InstallError, 'mass_storage'):
            self.installer.preflight()

    def test_encoder_failure_is_not_ignored(self):
        self.prepare_device()
        def reject_encoder(command, **kwargs):
            if any(str(part).endswith('ffmpeg-system.py') for part in command):
                raise self.module.InstallError('Unknown encoder libx264')
            return self.fake_run(command, **kwargs)
        with patch.object(self.module, 'run', side_effect=reject_encoder):
            with self.assertRaisesRegex(self.module.InstallError, 'libx264'):
                self.installer.preflight()
        self.assertFalse(self.installer.path(self.module.APP).exists())

    def test_media_install_failure_prevents_application_publication(self):
        self.prepare_device()
        def reject_media(command, **kwargs):
            if '--install' in command:
                raise self.module.InstallError('视频运行包校验失败：ffprobe')
            return self.fake_run(command, **kwargs)
        with patch.object(self.module, 'run', side_effect=reject_media):
            with self.assertRaisesRegex(self.module.InstallError, 'ffprobe'):
                self.installer.install()
        self.assertFalse(self.installer.path(self.module.APP).exists())
        self.assertFalse(self.installer.path(self.installer.data_home).exists())
        self.assertFalse(self.installer.path('/tmp/tsf-install.lock').exists())

    def test_fresh_install_and_repeat_preserve_credentials_settings_and_video(self):
        self.prepare_device()
        self.assertTrue(self.installer.install())
        media = next(i for i, c in enumerate(self.commands) if '--install' in c)
        image = next(i for i, c in enumerate(self.commands) if any(str(p).endswith('mkexfat.py') for p in c))
        self.assertLess(media, image)
        app = self.installer.path(self.module.APP)
        auth = (app / 'auth.conf').read_bytes()
        self.assertIn(b'user=admin', auth)
        self.assertIn(b'pass=admin\n', auth)
        self.assertFalse(json.loads((app / 'settings.json').read_text())['auto_update'])
        video = self.installer.path(self.installer.data_home) / 'archive/keep.mp4'
        video.write_bytes(b'original video')
        self.assertFalse(self.installer.install())
        self.assertEqual((app / 'auth.conf').read_bytes(), auth)
        self.assertEqual(video.read_bytes(), b'original video')
        link = self.installer.path('/etc/rc.d/S08tsf-mount')
        if self.module.os.name == 'nt':
            self.assertEqual(link.read_text(), 'symlink:../init.d/tsf-mount')
        else:
            self.assertTrue(link.is_symlink())
            self.assertEqual((app / 'auth.conf').stat().st_mode & 0o777, 0o600)
            self.assertEqual((app / 'settings.json').stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.installer.path('/etc/init.d/tsf-mount').stat().st_mode & 0o777, 0o755)
        self.assertFalse(self.installer.path('/etc/rc.d/S99tesla-viewer').exists())
        self.assertIn('/usr/bin/backup', self.installer.path('/etc/crontabs/root').read_text())

    def test_failed_publish_removes_only_new_files(self):
        self.prepare_device()
        cron = self.installer.path('/etc/crontabs/root').read_bytes()
        real_write = self.module.write
        def fail_conf(path, *args, **kwargs):
            if path == self.installer.path(self.module.CONF):
                raise OSError('simulated full filesystem')
            return real_write(path, *args, **kwargs)
        with patch.object(self.module, 'write', side_effect=fail_conf):
            with self.assertRaisesRegex(OSError, 'full filesystem'):
                self.installer.install()
        self.assertFalse(self.installer.path(self.module.APP).exists())
        self.assertFalse(self.installer.path(self.installer.data_home).exists())
        self.assertFalse(self.installer.path('/etc/init.d/tesla-viewer').exists())
        self.assertEqual(self.installer.path('/etc/crontabs/root').read_bytes(), cron)
        self.assertTrue(self.installer.path('/etc/init.d/cron').exists())

    def test_racing_configuration_file_is_preserved(self):
        self.prepare_device()
        real_write = self.module.write
        def add_conf(path, *args, **kwargs):
            if path == self.installer.path(self.module.CONF):
                path.write_text('foreign config', encoding='utf-8')
            return real_write(path, *args, **kwargs)
        with patch.object(self.module, 'write', side_effect=add_conf):
            with self.assertRaises(FileExistsError):
                self.installer.install()
        self.assertEqual(self.installer.path(self.module.CONF).read_text(), 'foreign config')

    def prepare_runtime(self):
        runtime = self.root / 'package/runtime'
        runtime.mkdir(parents=True)
        files = {}
        for name in ('bin/python3', 'bin/losetup', 'bin/blkid',
                     'bin/flock', 'bin/mount', 'bin/umount', 'bin/readlink', 'bin/setsid',
                     'fonts/NotoSansSC.ttf', 'certs/cacert.pem', 'lib/ld-musl-aarch64.so.1'):
            target = runtime / name
            target.parent.mkdir(parents=True, exist_ok=True)
            data = ('fixture:' + name).encode()
            target.write_bytes(data)
            files[name] = dict(size=len(data), sha256=hashlib.sha256(data).hexdigest(), mode=0o755)
        (runtime / 'manifest.json').write_text(json.dumps(dict(platform='aarch64-linux-musl', files=files)), encoding='utf-8')
        self.installer.runtime = runtime
        return runtime

    def test_corrupted_runtime_is_rejected_before_install(self):
        self.prepare_device()
        runtime = self.prepare_runtime()
        (runtime / 'bin/python3').write_bytes(b'truncated')
        with self.assertRaisesRegex(self.module.InstallError, '校验失败'):
            self.installer.install()
        self.assertFalse(self.installer.path(self.module.APP).exists())

    def test_runtime_paths_cannot_escape_package(self):
        runtime = self.prepare_runtime()
        manifest = json.loads((runtime / 'manifest.json').read_text())
        manifest['files']['../outside'] = {}
        (runtime / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(self.module.InstallError, '非法路径'):
            self.installer.runtime_files()

    def test_offline_install_moves_runtime_and_uses_final_paths(self):
        self.prepare_device()
        self.installer.preflight()
        runtime = self.prepare_runtime()
        self.installer.device['losetup'] = str(runtime / 'bin/losetup')
        # Native ARM64 execution is covered separately; this test verifies publication.
        with patch.object(self.installer, 'preflight', return_value=True), \
                patch.object(self.installer, 'python', return_value=self.module.sys.executable):
            self.assertTrue(self.installer.install())
        conf = self.installer.path(self.module.CONF).read_text()
        self.assertNotIn(str(runtime), conf)
        self.assertIn('TSF_PYTHON=/opt/tesla-sentry/runtime/bin/python3', conf)
        self.assertIn('TSF_FFMPEG=/usr/bin/ffmpeg', conf)
        self.assertIn('TSF_FFPROBE=/usr/bin/ffprobe', conf)
        self.assertFalse((self.installer.path(self.module.APP) / 'runtime/bin/ffmpeg').exists())
        self.assertIn('PATH=/opt/tesla-sentry/runtime/bin:', conf)
        self.assertTrue(self.installer.existing_install())
        (self.installer.path(self.module.APP) / 'runtime/bin/python3').write_bytes(b'broken')
        with self.assertRaisesRegex(self.module.InstallError, '已有安装'):
            self.installer.existing_install()

    def _plant_legacy_mainline(self):
        app = self.installer.path(self.module.APP)
        app.mkdir(parents=True, exist_ok=True)
        (app / 'sentry-viewer.py').write_text('VERSION = "2.8.42"\n', encoding='utf-8')
        (app / 'auth.conf').write_text('user=admin\npass=KeepMySecret99\nsecret=abc\nttl=2592000\n', encoding='utf-8')
        (app / 'notify.json').write_text('{"enabled": true, "bark_url": "https://api.day.app/KeepKey"}\n', encoding='utf-8')
        (app / 'storage.json').write_text(
            json.dumps({'archive_gib': 0, 'drive_gib': 0, 'free_min_gib': 4, 'free_target_gib': 16, 'archive_sentry': False}),
            encoding='utf-8',
        )
        self.installer.path(self.module.CONF).write_text(
            'TSF_DIR=/opt/tesla-sentry\nTSF_CACHE=/opt/mu300\nTSF_ARCHIVE_TOTAL_GB=0\nTSF_PORT=8080\n',
            encoding='utf-8',
        )
        data = self.installer.path('/mnt/mmc/tesla-sentry')
        (data / 'archive/SentryClips/2026-11-20_08-00-00').mkdir(parents=True, exist_ok=True)
        (data / 'archive/SentryClips/2026-11-20_08-00-00/event.json').write_text('{}', encoding='utf-8')
        (data / 'teslacam.img').write_bytes(b'\x00' * 3 + b'EXFAT   ' + b'\x00' * 64)
        (self.installer.path('/mnt/mmc') / 'keep-other-file.txt').write_text('unrelated', encoding='utf-8')
        self.installer.path('/etc/crontabs/root').write_text(
            '# other job\n0 * * * * /usr/bin/backup\n*/5 * * * * /opt/tesla-sentry/tesla-sync.sh\n',
            encoding='utf-8',
        )

    def test_detect_existing_install_flags_incompatible_legacy_mainline(self):
        self.prepare_device()
        self.assertEqual(self.module.detect_existing_install(self.root, '/mnt/mmc')['status'], 'none')
        self._plant_legacy_mainline()
        info = self.module.detect_existing_install(self.root, '/mnt/mmc')
        self.assertTrue(info['exists'])
        self.assertTrue(info['incompatible'])
        self.assertEqual(info['status'], 'incompatible')
        self.assertEqual(info['detected_version'], '2.8.42')
        joined = '\n'.join(info['issues'])
        self.assertIn('installation.json' if 'installation.json' in joined else '安装清单', joined)
        self.assertIn('2.8.42', joined)
        self.assertIn('archive_gib=0', joined)
        self.assertIn('TSF_CARD_UUID', joined)
        self.assertIn('定时任务', joined)

    def test_overwrite_install_migrates_legacy_configs_and_preserves_recordings(self):
        self.prepare_device()
        self._plant_legacy_mainline()
        self.args.apply = True
        self.args.existing = 'overwrite'
        self.args.allow_system_ffmpeg = True
        with patch.object(self.installer, 'python', return_value=self.module.sys.executable):
            self.assertTrue(self.installer.overwrite_install())
        app = self.installer.path(self.module.APP)
        # Recordings, credentials, push config, and unrelated card files preserved
        self.assertTrue((self.installer.path('/mnt/mmc/tesla-sentry/archive/SentryClips/2026-11-20_08-00-00/event.json')).is_file())
        self.assertIn('KeepMySecret99', (app / 'auth.conf').read_text(encoding='utf-8'))
        self.assertIn('KeepKey', (app / 'notify.json').read_text(encoding='utf-8'))
        self.assertTrue((self.installer.path('/mnt/mmc/keep-other-file.txt')).is_file())
        # Legacy conf & storage.json backed up and repaired/migrated
        self.assertTrue(list(self.installer.path('/etc').glob('tesla-sentry.conf.bak.overwrite-*')))
        self.assertTrue(list(app.glob('storage.json.bak.overwrite-*')))
        new_conf = self.installer.path(self.module.CONF).read_text(encoding='utf-8')
        self.assertIn('TSF_CARD_UUID=new-card-uuid\n', new_conf)
        self.assertIn('TSF_CACHE=/mnt/mmc/tesla-sentry/cache\n', new_conf)
        migrated_storage = json.loads((app / 'storage.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(migrated_storage['archive_gib'], 1)
        self.assertGreaterEqual(migrated_storage['drive_gib'], 1)
        self.assertEqual(migrated_storage['archive_sentry'], False)
        # Cron preserves unrelated job, strips legacy loose line, adds managed block
        cron = self.installer.path('/etc/crontabs/root').read_text(encoding='utf-8')
        self.assertIn('/usr/bin/backup', cron)
        self.assertNotIn('/opt/tesla-sentry/tesla-sync.sh', cron)
        self.assertIn('# BEGIN F50 DEVICE SOURCE', cron)
        # Now detected as a clean compatible SentryPod install
        after = self.module.detect_existing_install(self.root, '/mnt/mmc')
        self.assertEqual(after['status'], 'compatible')
        self.assertEqual(after['issues'], [])

    def test_clean_existing_requires_confirm_and_enables_fresh_install(self):
        self.prepare_device()
        self._plant_legacy_mainline()
        # Simulate legacy mass_storage function left active in USB gadget
        (self.installer.path('/sys/kernel/config/usb_gadget/linux/functions/mass_storage.0')).mkdir()
        self.args.apply = True
        self.args.existing = 'clean'
        self.args.confirm_clean = False
        with self.assertRaisesRegex(self.module.InstallError, '--confirm-clean'):
            self.installer.validate_options()

        self.args.confirm_clean = True
        self.args.allow_system_ffmpeg = True
        with patch.object(self.installer, 'python', return_value=self.module.sys.executable):
            self.installer.clean_existing()
            self.assertFalse(self.installer.path(self.module.APP).exists())
            self.assertFalse(self.installer.path('/mnt/mmc/tesla-sentry').exists())
            self.assertTrue((self.installer.path('/mnt/mmc/keep-other-file.txt')).is_file())
            self.assertTrue(self.installer.install())
        # Old credentials/recordings gone, fresh install succeeded, unrelated cron kept
        self.assertNotIn('KeepMySecret99', (self.installer.path(self.module.APP) / 'auth.conf').read_text(encoding='utf-8'))
        self.assertIn('/usr/bin/backup', self.installer.path('/etc/crontabs/root').read_text(encoding='utf-8'))
        self.assertEqual(self.module.detect_existing_install(self.root, '/mnt/mmc')['status'], 'compatible')

    def test_overwrite_standardizes_legacy_mu300_disk_to_canonical_paths_and_cleans_reboot_cron(self):
        self.prepare_device()
        # Simulate another F50 with physical TF card mounted on /mnt/mu300-disk, teslacam64.img, and @reboot cron
        self.installer.path('/proc/mounts').write_text('/dev/mmcblk1p1 /mnt/mu300-disk ext4 rw,noatime 0 0\n', encoding='utf-8')
        mu_disk = self.installer.path('/mnt/mu300-disk')
        (mu_disk / 'tesla-archive/SentryClips/2026-11-29_10-00-00').mkdir(parents=True, exist_ok=True)
        (mu_disk / 'tesla-archive/SentryClips/2026-11-29_10-00-00/event.json').write_text('{"city":"demo"}', encoding='utf-8')
        (mu_disk / 'teslacam64.img').write_bytes(b'\x00' * 3 + b'EXFAT   ' + b'\x00' * 64)
        app = self.installer.path(self.module.APP)
        app.mkdir(parents=True, exist_ok=True)
        (app / 'sentry-viewer.py').write_text('VERSION = "2.8.40"\n', encoding='utf-8')
        (app / 'storage.json').write_text('{"archive_gib": 0, "drive_gib": 0, "free_min_gib": 4, "free_target_gib": 20}\n', encoding='utf-8')
        self.installer.path(self.module.CONF).write_text(
            'TSF_DIR=/opt/tesla-sentry\nTSF_CARD_MNT=/mnt/mu300-disk\nTSF_IMG=/mnt/mu300-disk/teslacam64.img\n'
            'TSF_ARCHIVE=/mnt/mu300-disk/tesla-archive\nTSF_CACHE=/opt/mu300\n',
            encoding='utf-8',
        )
        self.installer.path('/etc/crontabs/root').write_text(
            '0 * * * * /usr/bin/backup\n@reboot /opt/tesla-sentry/tesla-gadget.sh on\n'
            '*/2 * * * * /opt/tesla-sentry/usb-selfheal.sh\n',
            encoding='utf-8',
        )
        # Plant legacy duplicate /etc/rc.d boot symlinks and MU300 firmware supporting usb-storage-boot
        for dup in ('S99tesla-gadget', 'S99tesla-live', 'S99tesla-viewer'):
            (self.installer.path('/etc/rc.d') / dup).symlink_to('../init.d/' + dup[3:])
        self.installer.path('/etc/mu300').mkdir(parents=True, exist_ok=True)
        self.installer.path('/opt/mu300/bin').mkdir(parents=True, exist_ok=True)
        self.installer.path('/opt/mu300/bin/mu300-usb-reset').write_text(
            '#!/bin/sh\n[ ! -f /etc/mu300/usb-storage-boot ] || exit 0\n', encoding='utf-8',
        )
        # Detection must flag non-standard mountpoint, image, archive, cache paths, and duplicate boot entries
        before = self.module.detect_existing_install(self.root, '/mnt/mmc')
        self.assertEqual(before['status'], 'incompatible')
        self.assertTrue(before['has_recordings'])
        joined_issues = '\n'.join(before['issues'])
        for token in ('TSF_CARD_MNT', 'TSF_IMG', 'TSF_ARCHIVE', 'TSF_CACHE', 'TSF_CARD_UUID', 'S99tesla-gadget'):
            self.assertIn(token, joined_issues)

        self.args.apply = True
        self.args.existing = 'overwrite'
        self.args.allow_system_ffmpeg = True
        with patch.object(self.installer, 'python', return_value=self.module.sys.executable):
            self.assertTrue(self.installer.overwrite_install())

        # Must have mounted /dev/mmcblk1p1 onto canonical /mnt/mmc
        self.assertTrue(any('mount' in str(c[0]) and '/dev/mmcblk1p1' in c and '/mnt/mmc' in c for c in self.commands))
        # Legacy duplicate rc.d entries removed; only S08tsf-mount/K99tsf-mount remain; MU300 boot flag enabled
        for dup in ('S99tesla-gadget', 'S99tesla-live', 'S99tesla-viewer'):
            self.assertFalse((self.installer.path('/etc/rc.d') / dup).exists())
        self.assertTrue(self.installer.path('/etc/rc.d/S08tsf-mount').exists())
        self.assertEqual(self.installer.path('/etc/mu300/usb-storage-boot').read_text(encoding='utf-8').strip(), '1')
        # Legacy image and recordings moved zero-copy into canonical /mnt/mmc/tesla-sentry/
        self.assertTrue((self.installer.path('/mnt/mmc/tesla-sentry/teslacam.img')).is_file())
        self.assertFalse((mu_disk / 'teslacam64.img').exists())
        migrated_ev = self.installer.path('/mnt/mmc/tesla-sentry/archive/SentryClips/2026-11-29_10-00-00/event.json')
        self.assertTrue(migrated_ev.is_file())
        self.assertIn('demo', migrated_ev.read_text(encoding='utf-8'))

        # Config strictly enforces canonical SentryPod paths (never perpetuates /mnt/mu300-disk or teslacam64.img)
        new_conf = self.installer.path(self.module.CONF).read_text(encoding='utf-8')
        self.assertIn('TSF_CARD_UUID=new-card-uuid\n', new_conf)
        self.assertIn('TSF_CARD_MNT=/mnt/mmc\n', new_conf)
        self.assertIn('TSF_IMG=/mnt/mmc/tesla-sentry/teslacam.img\n', new_conf)
        self.assertIn('TSF_ARCHIVE=/mnt/mmc/tesla-sentry/archive\n', new_conf)
        self.assertIn('TSF_CACHE=/mnt/mmc/tesla-sentry/cache\n', new_conf)
        self.assertIn('TSF_LOG_DIR=/mnt/mmc/tesla-sentry/logs\n', new_conf)
        self.assertNotIn('/mnt/mu300-disk', new_conf)
        self.assertNotIn('teslacam64.img', new_conf)

        cron = self.installer.path('/etc/crontabs/root').read_text(encoding='utf-8')
        self.assertIn('/usr/bin/backup', cron)
        self.assertNotIn('@reboot', cron)
        self.assertNotIn('/opt/tesla-sentry/usb-selfheal.sh', cron)
        self.assertIn('# BEGIN F50 DEVICE SOURCE', cron)

        # Update mock /proc/mounts to reflect mounted /mnt/mmc and verify clean compatible state
        self.installer.path('/proc/mounts').write_text('/dev/mmcblk1p1 /mnt/mmc ext4 rw,noatime 0 0\n', encoding='utf-8')
        after = self.module.detect_existing_install(self.root, '/mnt/mmc')
        self.assertEqual(after['status'], 'compatible')
        self.assertEqual(after['issues'], [])
        self.assertTrue(after['has_recordings'])

    def test_loop_virtual_block_device_is_rejected_in_preflight_and_overwrite(self):
        self.prepare_device()
        self.installer.path('/proc/mounts').write_text('/dev/loop0 /mnt/mmc ext4 rw,noatime 0 0\n', encoding='utf-8')
        with self.assertRaisesRegex(self.module.InstallError, '循环镜像'):
            self.installer.preflight()

        self._plant_legacy_mainline()
        self.installer.path('/proc/mounts').write_text('/dev/loop0 /mnt/mu300-disk ext4 rw,noatime 0 0\n', encoding='utf-8')
        self.installer.path(self.module.CONF).write_text(
            'TSF_DIR=/opt/tesla-sentry\nTSF_CARD_MNT=/mnt/mu300-disk\nTSF_IMG=/mnt/mu300-disk/teslacam64.img\n',
            encoding='utf-8',
        )
        info = self.module.detect_existing_install(self.root, '/mnt/mmc')
        self.assertTrue(any('循环镜像' in issue for issue in info['issues']))
        self.args.apply = True
        self.args.existing = 'overwrite'
        self.args.allow_system_ffmpeg = True
        with self.assertRaisesRegex(self.module.InstallError, '循环镜像'):
            self.installer.overwrite_install()

    def test_clean_existing_removes_legacy_card_paths_without_touching_mu300_or_unrelated_files(self):
        self.prepare_device()
        self._plant_legacy_mainline()
        self.installer.path(self.module.CONF).write_text(
            'TSF_DIR=/opt/tesla-sentry\nTSF_CARD_MNT=/mnt/mmc\nTSF_IMG=/mnt/mmc/teslacam64.img\n'
            'TSF_ARCHIVE=/mnt/mmc/archive\nTSF_CACHE=/opt/mu300\n',
            encoding='utf-8',
        )
        (self.installer.path('/mnt/mmc/teslacam64.img')).write_bytes(b'oldimg')
        (self.installer.path('/mnt/mmc/archive/SentryClips/e1')).mkdir(parents=True, exist_ok=True)
        (self.installer.path('/mnt/mmc/archive/SentryClips/e1/event.json')).write_text('{}', encoding='utf-8')
        (self.installer.path('/opt/mu300')).mkdir(parents=True, exist_ok=True)
        (self.installer.path('/opt/mu300/keep-firmware.sh')).write_text('#!/bin/sh\n', encoding='utf-8')

        self.args.apply = True
        self.args.existing = 'clean'
        self.args.confirm_clean = True
        self.installer.clean_existing()

        self.assertFalse(self.installer.path('/mnt/mmc/teslacam64.img').exists())
        self.assertFalse(self.installer.path('/mnt/mmc/archive').exists())
        self.assertTrue(self.installer.path('/opt/mu300/keep-firmware.sh').is_file())
        self.assertTrue(self.installer.path('/mnt/mmc/keep-other-file.txt').is_file())

    def test_mu300_usb_storage_boot_patches_stock_firmware_idempotently_and_reverts_cleanly(self):
        self.prepare_device()
        # Plant pristine stock MU300-Linux scripts (NO usb-storage-boot anywhere)
        self.installer.path('/etc/mu300').mkdir(parents=True, exist_ok=True)
        self.installer.path('/etc/hotplug.d/iface').mkdir(parents=True, exist_ok=True)
        self.installer.path('/opt/mu300/bin').mkdir(parents=True, exist_ok=True)

        stock_hotplug = (
            '#!/bin/sh\n'
            '[ "$ACTION" = ifup ] && [ "$INTERFACE" = lan ] || exit 0\n'
            '[ "${MU300_USB_SKIP_REBIND:-0}" = 1 ] && exit 0\n'
            'stamp=/tmp/mu300-usb-rebound\n'
        )
        stock_reset = (
            '#!/bin/sh\n'
            'RUN=${MU300_RUN_DIR:-/run}\n'
            '[ "$(cat "$ROLE" 2>/dev/null)" = host ] && exit 0\n'
            'if [ ! -d "$G" ]; then\n'
            '    mount -t configfs configfs /sys/kernel/config\n'
            'fi\n'
        )
        stock_adbd = (
            '#!/bin/sh\n'
            'case ${1:-status} in\n'
            '    run) run ;;\n'
            '    stop) teardown ;;\n'
            'esac\n'
        )
        p_hot = self.installer.path('/etc/hotplug.d/iface/10-mu300-usb')
        p_rst = self.installer.path('/opt/mu300/bin/mu300-usb-reset')
        p_adb = self.installer.path('/opt/mu300/bin/mu300-adbd')
        p_hot.write_text(stock_hotplug, encoding='utf-8')
        p_rst.write_text(stock_reset, encoding='utf-8')
        p_adb.write_text(stock_adbd, encoding='utf-8')

        # Fresh install automatically patches all 3 stock MU300 scripts, keeps .bak backups, and creates flag
        self.assertTrue(self.installer.install())
        self.assertEqual(self.installer.path('/etc/mu300/usb-storage-boot').read_text(encoding='utf-8').strip(), '1')
        for p in (p_hot, p_rst, p_adb):
            txt = p.read_text(encoding='utf-8')
            self.assertIn('# BEGIN SENTRYPOD USB-BOOT', txt)
            self.assertIn('/etc/mu300/usb-storage-boot', txt)
            self.assertTrue(p.with_name(p.name + '.bak.sentrypod-orig').is_file())
        self.assertIn('/run/mu300-adb-start-finished', p_adb.read_text(encoding='utf-8'))

        # Re-applying is strictly idempotent (zero duplicate markers)
        mod = self.installer._load_mu300_usb_boot()
        res2 = mod.apply(root=self.root)
        self.assertTrue(res2['applied'])
        self.assertEqual(res2['patched'], [])
        self.assertFalse(res2['flag_created'])
        self.assertEqual(p_hot.read_text(encoding='utf-8').count('# BEGIN SENTRYPOD USB-BOOT'), 1)

        # Reverting cleanly restores exact original stock scripts, removes backups and flag
        rev = mod.revert(root=self.root)
        self.assertEqual(len(rev['reverted']), 3)
        self.assertTrue(rev['flag_removed'])
        self.assertEqual(p_hot.read_text(encoding='utf-8'), stock_hotplug)
        self.assertEqual(p_rst.read_text(encoding='utf-8'), stock_reset)
        self.assertEqual(p_adb.read_text(encoding='utf-8'), stock_adbd)
        self.assertFalse(self.installer.path('/etc/mu300/usb-storage-boot').exists())
        self.assertFalse(p_hot.with_name(p_hot.name + '.bak.sentrypod-orig').exists())

        # Incompatible firmware without matching anchors must remain completely untouched
        p_hot.write_text('#!/bin/sh\necho unknown-hotplug\n', encoding='utf-8')
        p_rst.write_text('#!/bin/sh\necho unknown-reset\n', encoding='utf-8')
        res_bad = mod.apply(root=self.root)
        self.assertFalse(res_bad['applied'])
        self.assertEqual(res_bad['reason'], 'anchor_not_found')
        self.assertFalse(self.installer.path('/etc/mu300/usb-storage-boot').exists())
        self.assertEqual(p_hot.read_text(encoding='utf-8'), '#!/bin/sh\necho unknown-hotplug\n')

    def test_failed_install_rolls_back_mu300_usb_boot_patches(self):
        self.prepare_device()
        self.installer.path('/etc/mu300').mkdir(parents=True, exist_ok=True)
        self.installer.path('/opt/mu300/bin').mkdir(parents=True, exist_ok=True)
        stock_reset = '#!/bin/sh\n[ "$(cat "$ROLE" 2>/dev/null)" = host ] && exit 0\n'
        p_rst = self.installer.path('/opt/mu300/bin/mu300-usb-reset')
        p_rst.write_text(stock_reset, encoding='utf-8')

        # Force failure right after MU300 patch (during crontab write)
        with patch.object(self.installer, 'cron_text', side_effect=OSError('simulated cron failure')):
            with self.assertRaisesRegex(OSError, 'simulated cron failure'):
                self.installer.install()
        self.assertEqual(p_rst.read_text(encoding='utf-8'), stock_reset)
        self.assertFalse(self.installer.path('/etc/mu300/usb-storage-boot').exists())

    def test_internal_and_hybrid_modes_require_storage_edition_and_install_cleanly(self):
        self.prepare_device()
        self.installer.path('/proc/mounts').write_text(
            '/dev/loop0 / ext4 rw,noatime 0 0\n'
            '/dev/mmcblk1p1 /mnt/mmc ext4 rw,noatime 0 0\n',
            encoding='utf-8',
        )
        # 1) Standard 64G F50 (total=31.6 GiB) MUST reject --storage-mode internal and hybrid
        self.args.storage_mode = 'internal'
        self.args.size_gb = 1
        self.args.archive_gb = 2
        self.args.drive_gb = 1
        with patch.object(self.module.shutil, 'disk_usage',
                          return_value=types.SimpleNamespace(total=int(31.6 * self.module.GIB), used=4 * self.module.GIB, free=27 * self.module.GIB)):
            with self.assertRaisesRegex(self.module.InstallError, '普通版'):
                self.installer.preflight()

        self.args.storage_mode = 'hybrid'
        self.args.img_pool = 'internal'
        self.args.archive_pool = 'card'
        self.args.cache_pool = 'internal'
        with patch.object(self.module.shutil, 'disk_usage',
                          return_value=types.SimpleNamespace(total=int(31.6 * self.module.GIB), used=4 * self.module.GIB, free=27 * self.module.GIB)):
            with self.assertRaisesRegex(self.module.InstallError, '普通版'):
                self.installer.preflight()

        # 2) Storage Edition 256G: internal-only install succeeds WITHOUT /mnt/mmc mounted!
        self.installer.path('/proc/mounts').write_text('/dev/loop0 / ext4 rw,noatime 0 0\n', encoding='utf-8')
        self.args.storage_mode = 'internal'
        self.args.img_pool = None
        self.args.archive_pool = None
        self.args.cache_pool = None
        with patch.object(self.module.shutil, 'disk_usage',
                          return_value=types.SimpleNamespace(total=207 * self.module.GIB, used=7 * self.module.GIB, free=200 * self.module.GIB)):
            self.assertTrue(self.installer.install())
        conf = self.installer.path(self.module.CONF).read_text(encoding='utf-8')
        self.assertIn('TSF_STORAGE_MODE=internal\n', conf)
        self.assertIn('TSF_CARD_UUID=\n', conf)
        self.assertIn('TSF_IMG=/opt/tesla-sentry/data/teslacam.img\n', conf)
        self.assertIn('TSF_ARCHIVE=/opt/tesla-sentry/data/archive\n', conf)
        self.assertIn('TSF_CACHE=/opt/tesla-sentry/data/cache\n', conf)
        self.assertTrue(self.installer.path('/opt/tesla-sentry/data/teslacam.img').is_file())
        self.assertFalse(self.installer.path('/mnt/mmc/tesla-sentry').exists())
        det = self.module.detect_existing_install(self.root, '/mnt/mmc')
        self.assertEqual(det['status'], 'compatible', det['issues'])

        # 3) Clean & test hybrid mode on Storage Edition 256G (USB+cache on internal, archive on TF card)
        self.args.existing = 'clean'
        self.args.confirm_clean = True
        self.installer.clean_existing()
        self.args.existing = 'fail'
        self.args.confirm_clean = False
        self.installer.path('/proc/mounts').write_text(
            '/dev/loop0 / ext4 rw,noatime 0 0\n'
            '/dev/mmcblk1p1 /mnt/mmc ext4 rw,noatime 0 0\n',
            encoding='utf-8',
        )
        self.args.storage_mode = 'hybrid'
        self.args.img_pool = 'internal'
        self.args.archive_pool = 'card'
        self.args.cache_pool = 'internal'
        with patch.object(self.module.shutil, 'disk_usage',
                          return_value=types.SimpleNamespace(total=207 * self.module.GIB, used=7 * self.module.GIB, free=200 * self.module.GIB)):
            self.assertTrue(self.installer.install())
        conf_h = self.installer.path(self.module.CONF).read_text(encoding='utf-8')
        self.assertIn('TSF_STORAGE_MODE=hybrid\n', conf_h)
        self.assertIn('TSF_IMG_POOL=internal\n', conf_h)
        self.assertIn('TSF_ARCHIVE_POOL=card\n', conf_h)
        self.assertIn('TSF_CACHE_POOL=internal\n', conf_h)
        self.assertIn('TSF_CARD_UUID=new-card-uuid\n', conf_h)
        self.assertIn('TSF_IMG=/opt/tesla-sentry/data/teslacam.img\n', conf_h)
        self.assertIn('TSF_ARCHIVE=/mnt/mmc/tesla-sentry/archive\n', conf_h)
        self.assertIn('TSF_CACHE=/opt/tesla-sentry/data/cache\n', conf_h)
        self.assertTrue(self.installer.path('/opt/tesla-sentry/data/teslacam.img').is_file())
        self.assertTrue(self.installer.path('/mnt/mmc/tesla-sentry/archive').is_dir())
        det_h = self.module.detect_existing_install(self.root, '/mnt/mmc')
        self.assertEqual(det_h['status'], 'compatible', det_h['issues'])


if __name__ == '__main__':
    unittest.main()
