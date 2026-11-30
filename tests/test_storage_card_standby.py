import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

GIB = 1 << 30


def _make_fake_disk(root, name, size_gib, dev_type='SD', removable=1, model='SD128G', parts=()):
    blk = root / 'sys/block' / name
    (blk / 'device').mkdir(parents=True, exist_ok=True)
    (blk / 'size').write_text(str(int(size_gib * GIB // 512)), encoding='utf-8')
    (blk / 'removable').write_text(str(removable), encoding='utf-8')
    (blk / 'ro').write_text('0', encoding='utf-8')
    (blk / 'device/type').write_text(dev_type + '\n', encoding='utf-8')
    (blk / 'device/name').write_text(model + '\n', encoding='utf-8')
    for pname, psize_gib in parts:
        pdir = blk / pname
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / 'partition').write_text('1\n', encoding='utf-8')
        (pdir / 'size').write_text(str(int(psize_gib * GIB // 512)), encoding='utf-8')


class StorageCardStandbyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / 'root'
        (self.root / 'proc').mkdir(parents=True)
        (self.root / 'sys/block').mkdir(parents=True)
        (self.root / 'etc').mkdir(parents=True)
        (self.root / 'opt/tesla-sentry').mkdir(parents=True)
        # Internal eMMC must ALWAYS be blocked from formatting
        _make_fake_disk(self.root, 'mmcblk0', 32, dev_type='MMC', removable=0, model='EMMC32G',
                        parts=[('mmcblk0p1', 31)])
        (self.root / 'proc/mounts').write_text('/dev/loop0 / ext4 rw,noatime 0 0\n', encoding='utf-8')
        self.conf = self.root / 'etc/tesla-sentry.conf'
        self.conf.write_text(
            'TSF_DIR=/opt/tesla-sentry\n'
            'TSF_CARD_UUID=old-card-uuid\n'
            'TSF_CARD_MNT=/mnt/mmc\n'
            'TSF_IMG=/mnt/mmc/tesla-sentry/teslacam.img\n'
            'TSF_ARCHIVE=/mnt/mmc/tesla-sentry/archive\n'
            'TSF_CACHE=/mnt/mmc/tesla-sentry/cache\n',
            encoding='utf-8',
        )
        # Preserve internal configs on F50 flash
        self.auth_file = self.root / 'opt/tesla-sentry/auth.conf'
        self.notify_file = self.root / 'opt/tesla-sentry/notify.json'
        self.settings_file = self.root / 'opt/tesla-sentry/settings.json'
        self.storage_file = self.root / 'opt/tesla-sentry/storage.json'
        self.auth_file.write_text('user:hash\n', encoding='utf-8')
        self.notify_file.write_text('{"enabled": true, "bark_enabled": true}\n', encoding='utf-8')
        self.settings_file.write_text('{"brand_name": "MyPod"}\n', encoding='utf-8')

        self.enterContext(patch.dict(os.environ, {
            'TSF_CONF': str(self.conf),
            'TSF_CARD_ROOT': str(self.root),
            'TSF_CARD_MNT': '/mnt/mmc',
            'TSF_CARD_UUID': 'old-card-uuid',
            'TSF_IMG': str(self.root / 'mnt/mmc/tesla-sentry/teslacam.img'),
            'TSF_ARCHIVE': str(self.root / 'mnt/mmc/tesla-sentry/archive'),
            'TSF_CACHE': str(self.root / 'mnt/mmc/tesla-sentry/cache'),
            'TSF_STORAGE_SETTINGS': str(self.storage_file),
            'TSF_SETTINGS': str(self.settings_file),
            'TSF_NOTIFY_CONF': str(self.notify_file),
            'TSF_AUTH_FILE': str(self.auth_file),
        }))
        spec = importlib.util.spec_from_file_location('standby_viewer', REPO / 'sentry-viewer.py')
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')} if os.name == 'nt' else {}):
            spec.loader.exec_module(self.viewer)
        # Ensure IMG/ARCHIVE logical check recognizes CARD_MNT under CARD_ROOT
        self.viewer.CARD_MNT = '/mnt/mmc'
        self.viewer.CARD_ROOT = self.root
        self.viewer.CONF_FILE = str(self.conf)
        self.viewer._invalidate_card_cache()

    def test_no_card_standby_keeps_viewer_functional_without_writing_to_root(self):
        self.assertFalse(self.viewer.storage_card_ready())
        self.viewer.ensure_dirs()
        # Must NEVER create /mnt/mmc/tesla-sentry on root filesystem when TF card is absent!
        self.assertFalse((self.root / 'mnt/mmc/tesla-sentry').exists())

        status = self.viewer.storage_status()
        self.assertTrue(status['ok'])
        self.assertFalse(status['ready'])
        self.assertEqual(status['card']['state'], 'no_card')
        # Internal eMMC must never appear in usable card list
        self.assertEqual(status['card']['cards'], [])

        # Library, disk usage, live status, USB attach, background tasks all degrade safely
        self.assertEqual(self.viewer.list_events(), {c: [] for c in self.viewer.CATS})
        self.assertIsNone(self.viewer.disk_usage())
        live = self.viewer.live_status()
        self.assertFalse(live['storage_ready'])
        self.assertEqual(live['storage_state'], 'no_card')
        self.assertIsNone(live['disk'])
        ok, msg = self.viewer.usb_attach()
        self.assertFalse(ok)
        self.assertIn('TF 存储卡', msg)

        drive = unittest.mock.Mock()
        self.viewer.disk_guard_cycle(drive)
        drive.review.assert_not_called()
        self.assertEqual(self.viewer.notify_scan(), 0)

    def test_virtual_loop_mount_on_data_mnt_is_rejected(self):
        (self.root / 'proc/mounts').write_text(
            '/dev/loop0 / ext4 rw,noatime 0 0\n'
            '/dev/loop7 /mnt/mmc ext4 rw,noatime 0 0\n',
            encoding='utf-8',
        )
        self.viewer._invalidate_card_cache()
        self.assertFalse(self.viewer.storage_card_ready())
        self.assertEqual(self.viewer.storage_status()['card']['state'], 'no_card')

    def test_new_exfat_card_detected_and_internal_emmc_blocked_from_format(self):
        _make_fake_disk(self.root, 'mmcblk1', 128, dev_type='SD', removable=1, model='SD128G',
                        parts=[('mmcblk1p1', 127.9)])
        pc = self.viewer._load_prepare_card()
        def fake_blkid(dev, **_kwargs):
            if dev == '/dev/mmcblk1p1':
                return {'fstype': 'exfat', 'uuid': 'EXFAT-1234', 'label': 'SDCARD'}
            return {'fstype': '', 'uuid': '', 'label': ''}

        with patch.object(pc, 'probe_blkid', side_effect=fake_blkid):
            status = self.viewer.storage_status()
            self.assertTrue(status['ok'])
            self.assertFalse(status['ready'])
            self.assertEqual(status['card']['state'], 'needs_format')
            self.assertEqual([c['name'] for c in status['card']['cards']], ['mmcblk1'])
            self.assertTrue(status['card']['cards'][0]['allocation']['compatible'])

            # Wrong confirmation rejected
            with self.assertRaisesRegex(ValueError, '二次确认'):
                self.viewer.storage_card_format({'disk': 'mmcblk1', 'confirm': 'wrong'})
            # Internal eMMC rejected by guardrail even with matching confirmation
            with self.assertRaisesRegex(ValueError, '安全护栏拒绝格式化'):
                self.viewer.storage_card_format({'disk': 'mmcblk0', 'confirm': 'mmcblk0'})

    def test_mount_existing_ext4_card_losslessly_restores_recordings_and_image(self):
        _make_fake_disk(self.root, 'mmcblk1', 128, dev_type='SD', removable=1, model='SD128G',
                        parts=[('mmcblk1p1', 127.9)])
        # Pre-existing SentryPod card data on /mnt/mmc
        card_home = self.root / 'mnt/mmc/tesla-sentry'
        clip = card_home / 'archive/SentryClips/2026-11-30_12-00-00/front.mp4'
        clip.parent.mkdir(parents=True)
        clip.write_bytes(b'existing-clip')
        img = card_home / 'teslacam.img'
        img.write_bytes(b'existing-image')

        pc = self.viewer._load_prepare_card()
        def fake_blkid(dev, **_kwargs):
            if dev == '/dev/mmcblk1p1':
                return {'fstype': 'ext4', 'uuid': 'new-ext4-uuid', 'label': 'TSF_DATA'}
            return {'fstype': '', 'uuid': '', 'label': ''}

        def fake_mount(dev, data_mount='/mnt/mmc', root=Path('/'), **_kwargs):
            (self.root / 'proc/mounts').write_text(
                '/dev/loop0 / ext4 rw,noatime 0 0\n'
                f'{dev} {data_mount} ext4 rw,noatime 0 0\n',
                encoding='utf-8',
            )
            return {'device': dev, 'mountpoint': data_mount, 'uuid': 'new-ext4-uuid',
                    'allocation': pc.recommend_allocation(110 * GIB, 120 * GIB)}

        disk_snap = dict(total_bytes=120 * GIB, free_bytes=50 * GIB, budget_bytes=115 * GIB,
                         usb_bytes=64 * GIB, archive_bytes=10 * GIB, drive_bytes=4 * GIB, cache_gib=4)
        with patch.object(pc, 'probe_blkid', side_effect=fake_blkid), \
             patch.object(pc, 'mount_existing_ext4', side_effect=fake_mount), \
             patch.object(self.viewer, '_start_storage_services') as start_svc, \
             patch.object(self.viewer.storage_allocation, 'snapshot', return_value=disk_snap), \
             patch.object(self.viewer, '_exfat_used', return_value=2 * GIB), \
             patch.object(self.viewer.subprocess, 'run') as sub_run:
            before = self.viewer.storage_status()
            self.assertEqual(before['card']['state'], 'mountable_ext4')

            res = self.viewer.storage_card_mount({'device': '/dev/mmcblk1p1'})
            self.assertTrue(res['ok'])
            self.assertTrue(res['ready'])
            self.assertEqual(res['card']['state'], 'ready')
            self.assertEqual(res['card']['uuid'], 'new-ext4-uuid')
            # Must NOT re-create existing teslacam.img or touch existing recordings!
            sub_run.assert_not_called()
            self.assertEqual(img.read_bytes(), b'existing-image')
            self.assertEqual(clip.read_bytes(), b'existing-clip')
            start_svc.assert_called_once()
            # Conf updated with new card UUID
            conf_text = self.conf.read_text(encoding='utf-8')
            self.assertIn('TSF_CARD_UUID=new-ext4-uuid', conf_text)
            self.assertIn('TSF_IMG=/mnt/mmc/tesla-sentry/teslacam.img', conf_text)

    def test_format_new_card_preserves_internal_configs_and_initializes_storage(self):
        _make_fake_disk(self.root, 'mmcblk1', 128, dev_type='SD', removable=1, model='SD128G',
                        parts=[('mmcblk1p1', 127.9)])
        pc = self.viewer._load_prepare_card()
        formatted = {'done': False}

        def fake_blkid(dev, **_kwargs):
            if dev == '/dev/mmcblk1p1':
                if formatted['done']:
                    return {'fstype': 'ext4', 'uuid': 'formatted-uuid-999', 'label': 'TSF_DATA'}
                return {'fstype': 'exfat', 'uuid': 'EXFAT-RAW', 'label': 'SD'}
            return {'fstype': '', 'uuid': '', 'label': ''}

        def fake_format(disk, confirm, data_mount='/mnt/mmc', root=Path('/'), **_kwargs):
            formatted['done'] = True
            (self.root / 'mnt/mmc').mkdir(parents=True, exist_ok=True)
            (self.root / 'proc/mounts').write_text(
                '/dev/loop0 / ext4 rw,noatime 0 0\n'
                f'/dev/{disk}p1 {data_mount} ext4 rw,noatime 0 0\n',
                encoding='utf-8',
            )
            return {
                'disk': disk, 'device': f'/dev/{disk}p1', 'mountpoint': data_mount,
                'uuid': 'formatted-uuid-999', 'label': 'TSF_DATA',
                'total_bytes': 120 * GIB, 'free_bytes': 118 * GIB,
                'allocation': pc.recommend_allocation(118 * GIB, 120 * GIB),
            }

        def fake_mkexfat(cmd, **_kwargs):
            # cmd = [python, '-B', mkexfat, fs_img, size_gb]
            Path(cmd[3]).write_bytes(b'EXFAT-SPARSE')
            return types.SimpleNamespace(returncode=0, stdout='ok', stderr='')

        with patch.object(pc, 'probe_blkid', side_effect=fake_blkid), \
             patch.object(pc, 'format_card_ext4', side_effect=fake_format), \
             patch.object(self.viewer, '_stop_storage_services_for_format') as stop_svc, \
             patch.object(self.viewer, '_start_storage_services') as start_svc, \
             patch.object(self.viewer.subprocess, 'run', side_effect=fake_mkexfat):
            res = self.viewer.storage_card_format({'disk': 'mmcblk1', 'confirm': 'mmcblk1', 'preset': 'sentry_first'})
            self.assertTrue(res['ok'])
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and self.viewer.storage_job()['state'] == 'running':
                time.sleep(0.05)
            job = self.viewer.storage_job()
            self.assertEqual(job['state'], 'done', job)
            stop_svc.assert_called_once()
            start_svc.assert_called_once()
            self.assertTrue((self.root / 'mnt/mmc/tesla-sentry/teslacam.img').is_file())
            self.assertTrue(self.storage_file.is_file())
            # Internal flash configs stayed 100% untouched!
            self.assertEqual(self.auth_file.read_text(encoding='utf-8'), 'user:hash\n')
            self.assertIn('bark_enabled', self.notify_file.read_text(encoding='utf-8'))
            self.assertIn('MyPod', self.settings_file.read_text(encoding='utf-8'))
            self.assertIn('TSF_CARD_UUID=formatted-uuid-999', self.conf.read_text(encoding='utf-8'))

    def test_init_scripts_and_installer_support_viewer_standby(self):
        viewer_init = (REPO / 'openwrt/init.d/tesla-viewer').read_text(encoding='utf-8')
        live_init = (REPO / 'openwrt/init.d/tesla-live').read_text(encoding='utf-8')
        gadget_init = (REPO / 'openwrt/init.d/tesla-gadget').read_text(encoding='utf-8')
        mount_init = (REPO / 'openwrt/init.d/tsf-mount').read_text(encoding='utf-8')
        installer = (REPO / 'scripts/install-f50.py').read_text(encoding='utf-8')
        self.assertNotIn('tsf_storage_ready', viewer_init)
        self.assertIn('tsf_storage_ready', live_init)
        self.assertIn('tsf_storage_ready', gadget_init)
        self.assertIn('start_viewer_only', mount_init)
        self.assertIn("'prepare-card.py'", installer)

    def test_ota_defaults_point_to_sentrypod_repo_and_version_manifest_valid(self):
        self.assertEqual(self.viewer.OTA_REPO, 'fxzma/SentryPod')
        self.assertTrue(all('fxzma/SentryPod' in src for src in self.viewer.OTA_SOURCES))
        self.assertFalse(any('baicyber' in src for src in self.viewer.OTA_SOURCES))
        manifest = json.loads((REPO / 'version.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['version'], self.viewer.APP_VERSION)
        self.assertIn('sentry-viewer.py', manifest['files'])
        self.assertTrue(isinstance(manifest['notes'], list) and len(manifest['notes']) > 0)

    def test_internal_storage_mode_runs_ready_without_tf_card_and_enforces_8g_reserve(self):
        # Empty /proc/mounts (no /mnt/mmc TF card!) yet STORAGE_MODE=internal with internal image -> ready!
        int_dir = self.root / 'opt/tesla-sentry/data'
        (int_dir / 'archive').mkdir(parents=True, exist_ok=True)
        (int_dir / 'cache').mkdir(parents=True, exist_ok=True)
        int_img = int_dir / 'teslacam.img'
        int_img.write_bytes(b'\x00' * (1 << 20))
        old_mode, old_img, old_arc = self.viewer.STORAGE_MODE, self.viewer.IMG, self.viewer.ARCHIVE
        old_int_data, old_uuid = self.viewer.INTERNAL_DATA, self.viewer.CARD_UUID
        try:
            self.viewer.STORAGE_MODE = 'internal'
            self.viewer.INTERNAL_DATA = str(int_dir)
            self.viewer.CARD_UUID = ''
            self.viewer.IMG = str(int_img)
            self.viewer.ARCHIVE = str(int_dir / 'archive')
            self.viewer._invalidate_card_cache()
            self.assertFalse(self.viewer._uses_external_card())
            self.assertTrue(self.viewer.storage_card_ready())
            info = self.viewer.storage_card_info()
            self.assertTrue(info['ready'])
            self.assertEqual(info['storage_mode'], 'internal')
            self.assertEqual(info['os_reserve_gib'], 8)
            self.assertFalse(info['external'])
        finally:
            self.viewer.STORAGE_MODE = old_mode
            self.viewer.INTERNAL_DATA = old_int_data
            self.viewer.CARD_UUID = old_uuid
            self.viewer.IMG = old_img
            self.viewer.ARCHIVE = old_arc
            self.viewer._invalidate_card_cache()


if __name__ == '__main__':
    unittest.main()
