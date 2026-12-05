"""Unit tests for Layer 1 one-command deployment: ffmpeg --ensure, installer --upgrade/--allow-system-ffmpeg, USB boot script, and template privacy."""
import hashlib
import importlib.util
import io
import ipaddress
import json
from pathlib import Path
import re
import socket
import tarfile
import tempfile
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


def load_module(relpath, name):
    spec = importlib.util.spec_from_file_location(name, REPO / relpath)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DeployLayer1Test(unittest.TestCase):
    def setUp(self):
        self.ffmpeg_mod = load_module('scripts/ffmpeg-system.py', 'ffmpeg_system_l1')
        self.install_mod = load_module('scripts/install-f50.py', 'install_f50_l1')
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_tesla_usb_start_in_installer_payload_and_init_scripts(self):
        args = self.install_mod.arguments(['--size-gb', '1', '--archive-gb', '2', '--drive-gb', '1'])
        installer = self.install_mod.Installer(REPO, args, root=self.root)
        payload = installer.payload()
        self.assertIn('/opt/tesla-sentry/tesla-usb-start.sh', payload)
        self.assertTrue(payload['/opt/tesla-sentry/tesla-usb-start.sh'].is_file())
        self.assertIn('/opt/tesla-sentry/mu300-usb-boot.py', payload)
        self.assertTrue(payload['/opt/tesla-sentry/mu300-usb-boot.py'].is_file())
        self.assertIn('tesla-usb-start.sh', (REPO / 'openwrt/init.d/tsf-mount').read_text(encoding='utf-8'))
        self.assertIn('tesla-usb-start.sh', (REPO / 'openwrt/init.d/tesla-gadget').read_text(encoding='utf-8'))
        self.assertIn('tesla-usb-start.sh', (REPO / 'scripts/usb-selfheal.sh').read_text(encoding='utf-8'))
        # Serialization must NOT be gated off on fresh devices lacking /etc/mu300/usb-storage-boot
        for rel in ('openwrt/init.d/tsf-mount', 'openwrt/init.d/tesla-gadget', 'scripts/usb-selfheal.sh'):
            self.assertNotIn('/etc/mu300/usb-storage-boot', (REPO / rel).read_text(encoding='utf-8'))
        gadget_sh = (REPO / 'scripts/tesla-gadget.sh').read_text(encoding='utf-8')
        self.assertIn('acquire_usb_locks', gadget_sh)
        self.assertIn('TSF_USB_START_COORDINATED', gadget_sh)
        self.assertIn('mu300-usb-rebind.lock', gadget_sh)
        usb_start = (REPO / 'scripts/tesla-usb-start.sh').read_text(encoding='utf-8')
        self.assertIn('TSF_ADB_BOOT_WAIT', usb_start)
        self.assertIn('kill -0', usb_start)

    def test_ffmpeg_ensure_reuses_compliant_system_binary_without_bundle(self):
        self.enterContext(patch.object(self.ffmpeg_mod, 'BUNDLE', self.root / 'no-media'))
        with patch.object(self.ffmpeg_mod, 'check') as check, \
                patch.object(self.ffmpeg_mod, 'has_hls_segment_options', return_value=True), \
                patch.object(self.ffmpeg_mod, 'install_from_archive') as dl:
            src = self.ffmpeg_mod.ensure()
        self.assertEqual(src, 'system')
        check.assert_called_once_with()
        dl.assert_not_called()

    def test_ffmpeg_ensure_downloads_verifies_and_installs_static_archive(self):
        targets = self.root / 'usr/bin'
        targets.mkdir(parents=True)
        # Build a valid tar.xz in memory with fake ARM64 ELF ffmpeg & ffprobe
        buf = io.BytesIO()
        binaries = {}
        with tarfile.open(fileobj=buf, mode='w:xz') as tf:
            for name in ('ffmpeg', 'ffprobe'):
                data = b'\x7fELF\x02\x01' + bytes(12) + b'\xb7\x00' + (b'static-' + name.encode())
                binaries[name] = data
                info = tarfile.TarInfo('ffmpeg-7.0.2-arm64-static/' + name)
                info.size = len(data)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(data))
        archive_bytes = buf.getvalue()
        archive_sha = hashlib.sha256(archive_bytes).hexdigest()

        class FakeResp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): self.close()

        self.enterContext(patch.object(self.ffmpeg_mod, 'BUNDLE', self.root / 'no-media'))
        self.enterContext(patch.object(self.ffmpeg_mod, 'FFMPEG', str(targets / 'ffmpeg')))
        self.enterContext(patch.object(self.ffmpeg_mod, 'FFPROBE', str(targets / 'ffprobe')))
        self.enterContext(patch.object(self.ffmpeg_mod.platform, 'system', return_value='Linux'))
        self.enterContext(patch.object(self.ffmpeg_mod.platform, 'machine', return_value='aarch64'))
        self.enterContext(patch.object(self.ffmpeg_mod.os, 'geteuid', return_value=0, create=True))
        orig_is_file = Path.is_file
        self.enterContext(patch.object(Path, 'is_file', lambda p: p.as_posix() == '/etc/rc.common' or orig_is_file(p)))

        check_calls = []
        def fake_check(*args):
            check_calls.append(args)
            if len(check_calls) == 1:
                raise self.ffmpeg_mod.MediaError('missing system ffmpeg')

        with patch.object(self.ffmpeg_mod, 'check', side_effect=fake_check), \
                patch.object(self.ffmpeg_mod, 'has_hls_segment_options', return_value=True), \
                patch.object(self.ffmpeg_mod.urllib.request, 'urlopen', return_value=FakeResp(archive_bytes)):
            src = self.ffmpeg_mod.ensure(download_url='https://example.invalid/ffmpeg.tar.xz', expected_sha256=archive_sha)
        self.assertEqual(src, 'downloaded')
        self.assertEqual((targets / 'ffmpeg').read_bytes(), binaries['ffmpeg'])
        self.assertEqual((targets / 'ffprobe').read_bytes(), binaries['ffprobe'])

        # Bad SHA-256 must fail cleanly
        with patch.object(self.ffmpeg_mod, 'check', side_effect=self.ffmpeg_mod.MediaError('missing')), \
                patch.object(self.ffmpeg_mod.urllib.request, 'urlopen', return_value=FakeResp(archive_bytes)):
            with self.assertRaisesRegex(self.ffmpeg_mod.MediaError, 'SHA-256'):
                self.ffmpeg_mod.ensure(download_url='https://example.invalid/ffmpeg.tar.xz', expected_sha256='0' * 64)

    def test_installer_upgrade_updates_code_and_preserves_user_state(self):
        app = self.root / 'opt/tesla-sentry'
        app.mkdir(parents=True)
        (self.root / 'tmp').mkdir(parents=True)
        (self.root / 'etc/init.d').mkdir(parents=True)
        (app / 'sentry-viewer.py').write_text('# old viewer', encoding='utf-8')
        (app / 'auth.conf').write_text('user=admin\npass=secret123\n', encoding='utf-8')
        (app / 'notify.json').write_text('{"bark_enabled": true}\n', encoding='utf-8')
        (app / 'storage.json').write_text('{"archive_gib": 39}\n', encoding='utf-8')
        (app / 'settings.json').write_text('{"auto_update": false}\n', encoding='utf-8')
        (self.root / 'etc/tesla-sentry.conf').write_text('TSF_PORT=8080\n', encoding='utf-8')
        (self.root / 'etc/init.d/tsf-mount').write_text('# custom legacy init\n', encoding='utf-8')

        args = self.install_mod.arguments(['--upgrade'])
        installer = self.install_mod.Installer(REPO, args, root=self.root)
        self.enterContext(patch.object(self.install_mod.platform, 'system', return_value='Linux'))
        self.enterContext(patch.object(self.install_mod.platform, 'machine', return_value='aarch64'))
        self.enterContext(patch.object(self.install_mod.os, 'geteuid', return_value=0, create=True))
        calls = []
        self.enterContext(patch.object(self.install_mod, 'run', side_effect=lambda cmd, **kw: calls.append(cmd) or ''))

        self.assertTrue(installer.upgrade())
        # Code and new scripts updated
        self.assertNotEqual((app / 'sentry-viewer.py').read_text(encoding='utf-8'), '# old viewer')
        self.assertTrue((app / 'tesla-usb-start.sh').is_file())
        self.assertTrue((app / 'image_media.py').is_file())
        # User state and legacy init script untouched
        self.assertEqual((app / 'auth.conf').read_text(encoding='utf-8'), 'user=admin\npass=secret123\n')
        self.assertEqual((app / 'notify.json').read_text(encoding='utf-8'), '{"bark_enabled": true}\n')
        self.assertEqual((app / 'storage.json').read_text(encoding='utf-8'), '{"archive_gib": 39}\n')
        self.assertEqual((self.root / 'etc/tesla-sentry.conf').read_text(encoding='utf-8'), 'TSF_PORT=8080\n')
        self.assertEqual((self.root / 'etc/init.d/tsf-mount').read_text(encoding='utf-8'), '# custom legacy init\n')
        self.assertFalse((self.root / 'tmp/tsf-install.lock').exists())

    def test_installer_allow_system_ffmpeg_skips_bundle_requirement(self):
        with socket.socket() as p:
            p.bind(('127.0.0.1', 0))
            port = p.getsockname()[1]
        args = self.install_mod.arguments(['--check', '--allow-system-ffmpeg', '--size-gb', '1',
                                           '--archive-gb', '2', '--drive-gb', '1', '--port', str(port)])
        installer = self.install_mod.Installer(REPO, args, root=self.root)
        for directory in ('/opt', '/tmp', '/etc/init.d', '/etc/rc.d', '/etc/crontabs', '/mnt/mmc',
                          '/sys/kernel/config/usb_gadget/linux/configs/c.1',
                          '/sys/kernel/config/usb_gadget/linux/functions',
                          '/sys/class/udc/25100000.dwc3', '/sys/module/usb_f_mass_storage', '/proc'):
            installer.path(directory).mkdir(parents=True, exist_ok=True)
        for name, value in {
            '/etc/rc.common': '# fixture', '/etc/init.d/cron': '# fixture',
            '/etc/crontabs/root': '', '/proc/mounts': '/dev/mmcblk1p1 /mnt/mmc ext4 rw,noatime 0 0\n',
            '/proc/filesystems': 'ext4\nexfat\nnodev configfs\n',
            '/sys/kernel/config/usb_gadget/linux/UDC': '25100000.dwc3\n',
        }.items():
            installer.path(name).write_text(value, encoding='utf-8')
        self.enterContext(patch.object(self.install_mod.platform, 'system', return_value='Linux'))
        self.enterContext(patch.object(self.install_mod.platform, 'machine', return_value='aarch64'))
        self.enterContext(patch.object(self.install_mod.os, 'geteuid', return_value=0, create=True))
        self.enterContext(patch.object(self.install_mod.shutil, 'which', side_effect=lambda n: '/usr/bin/' + n))
        self.enterContext(patch.object(self.install_mod.shutil, 'disk_usage',
                                       return_value=types.SimpleNamespace(free=120 * (1 << 30))))
        cmds = []
        def fake_run(cmd, **kw):
            cmds.append(cmd)
            if Path(cmd[0]).name == 'blkid': return 'uuid-1\n'
            if cmd[-1] == '-f': return '/dev/loop3\n'
            return ''
        self.enterContext(patch.object(self.install_mod, 'run', side_effect=fake_run))
        self.assertTrue(installer.preflight())
        ffmpeg_cmds = [c for c in cmds if any(str(x).endswith('ffmpeg-system.py') for x in c)]
        self.assertEqual(len(ffmpeg_cmds), 1)
        self.assertNotIn('--bundle-check', ffmpeg_cmds[0])

    def test_layer1_templates_contain_no_personal_secrets_or_domains(self):
        allowed_public_ips = {'223.5.5.5', '223.6.6.6', '119.29.29.29', '114.114.114.114', '1.1.1.1', '8.8.8.8'}
        wg_key_re = re.compile(r'(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{43}=')
        pem_key_re = re.compile(r'BEGIN [A-Z ]*PRIVATE KEY')
        ipv4_re = re.compile(r'(?<![0-9.])(\d{1,3}(?:\.\d{1,3}){3})(?![0-9.])')
        files = [
            REPO / 'bootstrap-f50.sh',
            REPO / 'scripts/wg-home-watchdog.sh',
            REPO / 'scripts/setup-remote-access.sh',
            REPO / 'scripts/device.env.example',
            REPO / 'scripts/tesla-usb-start.sh',
        ]
        for path in files:
            text = path.read_text(encoding='utf-8')
            self.assertIsNone(wg_key_re.search(text), f'WireGuard base64 key leaked into {path.name}')
            self.assertIsNone(pem_key_re.search(text), f'PEM private key leaked into {path.name}')
            for ip_str in ipv4_re.findall(text):
                try:
                    addr = ipaddress.IPv4Address(ip_str)
                except ipaddress.AddressValueError:
                    continue
                if ip_str in allowed_public_ips:
                    continue
                self.assertTrue(
                    addr.is_private or addr.is_loopback or addr.is_unspecified or addr.is_reserved,
                    f'non-allowlisted public IP {ip_str!r} leaked into {path.name}',
                )

        # Verify device.env.example only uses example.com hosts and placeholder/empty credentials
        env_text = (REPO / 'scripts/device.env.example').read_text(encoding='utf-8')
        for raw_line in env_text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, val = line.split('=', 1)
            val = val.strip().strip('"').strip("'")
            if key.endswith('_HOST') and not key.endswith('TARGET_HOST'):
                self.assertTrue(val == '' or val.endswith('.example.com'),
                                f'{key} must use an example.com placeholder, got {val!r}')
            if any(key.endswith(s) for s in ('_KEY', '_PASSWORD', '_TOKEN', '_SECRET', '_WEBHOOK')):
                self.assertTrue(val == '' or val.startswith('YOUR_'),
                                f'{key} must be empty or YOUR_* placeholder, got {val!r}')


if __name__ == '__main__':
    unittest.main()
