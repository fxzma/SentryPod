import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


class StorageIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, TSF_IMG=str(self.root / 'image'),
            TSF_ARCHIVE=str(self.root / 'archive'), TSF_CACHE=str(self.root / 'cache'),
            TSF_STORAGE_SETTINGS=str(self.root / 'storage.json'), TSF_SETTINGS=str(self.root / 'settings.json'),
            TSF_ARCHIVE_TOTAL_GB='34', TSF_DRIVE_MAX_GB='12', TSF_FREE_MIN_MB='4096', TSF_FREE_TARGET_MB='10240'))
        (self.root / 'image').write_bytes(b'image')
        spec = importlib.util.spec_from_file_location('storage_viewer', REPO / 'sentry-viewer.py')
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')} if os.name == 'nt' else {}):
            spec.loader.exec_module(self.viewer)
        self.disk = dict(total_bytes=128 << 30, free_bytes=50 << 30, budget_bytes=120 << 30,
                         usb_bytes=64 << 30, archive_bytes=40 << 30, drive_bytes=18 << 30, cache_gib=4)
        self.enterContext(patch.object(self.viewer.storage_allocation, 'snapshot', return_value=self.disk))

    def body(self, **changes):
        current = self.viewer.storage_status()
        return dict(values=dict(current['values'], **changes), revision=current['revision'])

    def test_save_updates_limits_and_sync_reads_the_same_file(self):
        body = self.body(archive_gib=36, drive_gib=14, free_min_gib=3)
        body['policy'] = dict(archive_sentry=False, archive_saved=True, archive_recent=True)
        result = self.viewer.storage_apply(body)
        self.assertTrue(result['ok'])
        self.assertEqual(self.viewer.ARCHIVE_TOTAL_GB, 36)
        self.assertEqual(self.viewer.DRIVE_MAX_GB, 14)
        self.assertEqual(result['policy'], dict(archive_sentry=False, archive_saved=True, archive_recent=True))
        spec = importlib.util.spec_from_file_location('storage_sync', REPO / 'tesla-live-sync.py')
        sync = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')} if os.name == 'nt' else {}):
            spec.loader.exec_module(sync)
        sync.refresh_storage_settings()
        self.assertEqual(sync.FREE_MIN_MB, 3072)
        self.assertFalse(sync.ARCHIVE_SENTRY)
        self.assertTrue(sync.ARCHIVE_SAVED)
        self.assertTrue(sync.ARCHIVE_RECENT)
        with self.assertRaisesRegex(ValueError, '行车记录'):
            bad = self.body()
            bad['policy'] = dict(archive_drive=False)
            self.viewer.storage_apply(bad)

    def test_storage_usage_uses_usb_filesystem_and_keeps_unknown_usage_unknown(self):
        for amount in (3 << 30, None):
            with patch.object(self.viewer, '_exfat_used', return_value=amount):
                self.assertEqual(self.viewer.storage_status()['disk']['usb_used_bytes'], amount)

    def test_explicit_archive_maintenance_preserves_recordings_without_changing_limits(self):
        drive = unittest.mock.Mock()
        with patch.dict(os.environ, TSF_ARCHIVE_MAINTENANCE='1'), \
             patch.object(self.viewer, 'roll_box') as cleanup:
            self.viewer.disk_guard_cycle(drive)
            drive.review.assert_not_called()
            cleanup.assert_not_called()
        self.assertEqual(self.viewer.storage_status()['values']['archive_gib'], 34)

    def test_reduction_requires_confirmation_before_any_write(self):
        body = self.body(archive_gib=30, drive_gib=10)
        result = self.viewer.storage_apply(body)
        self.assertTrue(result['confirm'])
        self.assertEqual(result['archive_over_gib'], 10)
        self.assertFalse((self.root / 'storage.json').exists())
        self.assertTrue(self.viewer.storage_apply(dict(body, confirmed=True))['ok'])

    def test_stale_revision_cannot_overwrite_other_clients(self):
        body = self.body(archive_gib=35)
        self.assertTrue(self.viewer.storage_apply(body)['ok'])
        self.assertTrue(self.viewer.storage_apply(body)['conflict'])

    def test_over_budget_and_invalid_drive_limit_leave_settings_unchanged(self):
        for changes in (dict(archive_gib=60), dict(drive_gib=35)):
            with self.assertRaises(ValueError):
                self.viewer.storage_apply(self.body(**changes))
        self.assertFalse((self.root / 'storage.json').exists())

    def test_maintenance_blocks_other_changes_and_background_cleanup(self):
        with self.viewer._storage_job_lock:
            self.viewer._storage_job['state'] = 'running'
        with self.assertRaisesRegex(ValueError, '正在调整'):
            self.viewer.storage_apply(self.body(archive_gib=36))
        drive = unittest.mock.Mock()
        self.viewer.disk_guard_cycle(drive)
        drive.review.assert_not_called()
        self.assertFalse(self.viewer.usb_attach()[0])
        self.assertFalse(self.viewer.usb_detach()[0])

    def test_queued_usb_requests_recheck_maintenance_after_acquiring_lock(self):
        for operation in (self.viewer.usb_attach, self.viewer.usb_detach):
            with patch.object(self.viewer, 'storage_busy', side_effect=[False, True]), \
                 patch.object(self.viewer.subprocess, 'run') as command:
                self.assertFalse(operation()[0])
                command.assert_not_called()

    def test_resize_requires_explicit_clear_consent_even_from_old_clients(self):
        current = self.viewer.storage_status()
        body = dict(usb_gib=65, revision=current['revision'], confirmed=True)
        for consent in (None, False, 'true', 1):
            with patch.object(self.viewer.threading, 'Thread') as worker:
                with self.assertRaisesRegex(ValueError, '清空'):
                    self.viewer.storage_start_resize(dict(body, clear_confirmed=consent))
                worker.assert_not_called()
        self.assertEqual((self.root / 'image').read_bytes(), b'image')
        self.assertEqual(self.viewer.storage_job()['state'], 'idle')

    def test_storage_bar_uses_segmented_container_water_level_style(self):
        html = self.viewer.HTML
        self.assertIn('.storage-bar { display:flex; gap:4px;', html)
        self.assertIn('.storage-bar > span > i.seg-used { position:absolute; left:0; top:0; bottom:0; height:100%;', html)
        self.assertIn('实色 = 实际已用', html)
        self.assertIn('浅色底槽 = 分配上限', html)
        self.assertNotIn('色块底部深色条', html)
        self.assertIn('seg.hidden = !visible;', html)
        self.assertIn('seg.style.flexGrow = visible ? String(val) : \'0\';', html)

    def test_legacy_zero_storage_json_remains_readable_editable_and_safe(self):
        # Simulate upgrading from an older mainline device where archive_gib=0 / drive_gib=0 meant unlimited
        (self.root / 'storage.json').write_text(
            json.dumps(dict(archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=12)),
            encoding='utf-8',
        )
        # Runtime refresh must keep 0 (unlimited) instead of tightening caps and auto-deleting old clips,
        # while still applying valid free_min_gib / free_target_gib.
        self.viewer.refresh_storage_settings()
        self.assertEqual(self.viewer.ARCHIVE_TOTAL_GB, 0)
        self.assertEqual(self.viewer.DRIVE_MAX_GB, 0)
        self.assertEqual(self.viewer.FREE_MIN_MB, 4 * 1024)
        self.assertEqual(self.viewer.FREE_TARGET_MB, 12 * 1024)

        # /api/storage (storage_status) must succeed instead of 400-disabling all buttons
        status = self.viewer.storage_status()
        self.assertTrue(status['ok'])
        self.assertEqual(status['values']['archive_gib'], 40)  # 120 - 64 - 4 - 12
        self.assertEqual(status['values']['drive_gib'], 28)    # round(40 * 0.7) >= 18 used
        self.assertEqual(status['values']['free_min_gib'], 4)
        self.assertEqual(status['values']['free_target_gib'], 12)
        self.assertIn('archive_gib=0', status['legacy_notice'])
        self.assertIn('drive_gib=0', status['legacy_notice'])

        # Saving from UI migrates storage.json cleanly and clears legacy_notice
        saved = self.viewer.storage_apply(dict(values=status['values'], revision=status['revision']))
        self.assertTrue(saved['ok'])
        self.assertEqual(saved['legacy_notice'], '')
        self.assertEqual(json.loads((self.root / 'storage.json').read_text(encoding='utf-8'))['archive_gib'], 40)
        self.assertEqual(self.viewer.ARCHIVE_TOTAL_GB, 40)
        self.assertEqual(self.viewer.DRIVE_MAX_GB, 28)

        # Even before saving, resizing USB down works without crashing on legacy 0 values
        (self.root / 'storage.json').write_text(
            json.dumps(dict(archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=12)),
            encoding='utf-8',
        )
        legacy_st = self.viewer.storage_status()
        with patch.object(self.viewer.threading, 'Thread') as worker:
            res = self.viewer.storage_start_resize(dict(
                usb_gib=32, revision=legacy_st['revision'], confirmed=True, clear_confirmed=True
            ))
            self.assertTrue(res['ok'])
            worker.assert_called_once()

        # Live sync refresh also tolerates legacy 0 storage.json and honors free_min_gib
        spec = importlib.util.spec_from_file_location('storage_sync_legacy', REPO / 'tesla-live-sync.py')
        sync = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')} if os.name == 'nt' else {}):
            spec.loader.exec_module(sync)
        sync.refresh_storage_settings()
        self.assertEqual(sync.FREE_MIN_MB, 4 * 1024)

    def test_ensure_live_sync_running_starts_stopped_service_after_resize(self):
        with patch.object(self.viewer, '_proc_running', return_value=True), \
                patch.object(self.viewer.os.path, 'isfile', return_value=True), \
                patch.object(self.viewer.subprocess, 'Popen') as popen:
            self.assertFalse(self.viewer._ensure_live_sync_running())
            popen.assert_not_called()
        with patch.object(self.viewer, '_proc_running', return_value=False), \
                patch.object(self.viewer.os.path, 'isfile', return_value=True), \
                patch.object(self.viewer.subprocess, 'Popen') as popen:
            self.assertTrue(self.viewer._ensure_live_sync_running())
            popen.assert_called_once_with(
                ['/etc/init.d/tesla-live', 'start'],
                stdout=self.viewer.subprocess.DEVNULL,
                stderr=self.viewer.subprocess.DEVNULL,
            )


if __name__ == '__main__':
    unittest.main()
