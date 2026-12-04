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


class StorageIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, TSF_IMG=str(self.root / 'image'),
            TSF_ARCHIVE=str(self.root / 'archive'), TSF_CACHE=str(self.root / 'cache'),
            TSF_STORAGE_SETTINGS=str(self.root / 'storage.json'), TSF_SETTINGS=str(self.root / 'settings.json'),
            TSF_ARCHIVE_TOTAL_GB='34', TSF_DRIVE_MAX_GB='12', TSF_BOX_MAX_GB='12', TSF_BOX_KEEP_DAYS='14'))
        (self.root / 'image').write_bytes(b'image')
        spec = importlib.util.spec_from_file_location('storage_viewer', REPO / 'sentry-viewer.py')
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')} if os.name == 'nt' else {}):
            spec.loader.exec_module(self.viewer)
        self.disk = dict(total_bytes=int(round(114.6 * (1 << 30))), free_bytes=20 << 30,
                         budget_bytes=int(round(113.4 * (1 << 30))),
                         usb_bytes=64 << 30, archive_bytes=16 << 30, drive_bytes=9 << 30, cache_gib=0)
        self.enterContext(patch.object(self.viewer.storage_allocation, 'snapshot', return_value=self.disk))

    def body(self, **changes):
        current = self.viewer.storage_status()
        return dict(values=dict(current['values'], **changes), revision=current['revision'])

    def test_save_updates_limits_tenth_gib_precision_and_sync_stays_direct_read(self):
        # Allocate 100% of 113.4 GiB TF card (64 USB + 49.4 unified Archive = 113.4 GiB, 0 forced reserve!)
        body = self.body(archive_gib=49.4, drive_gib=49.4, free_min_gib=0, free_target_gib=0)
        result = self.viewer.storage_apply(body)
        self.assertTrue(result['ok'])
        self.assertEqual(self.viewer.ARCHIVE_TOTAL_GB, 49.4)
        self.assertEqual(self.viewer.DRIVE_MAX_GB, 49.4)
        self.assertEqual(self.viewer.FREE_MIN_MB, 512)
        self.assertEqual(self.viewer.FREE_TARGET_MB, 512)
        self.assertEqual(self.viewer.BOX_MAX_GB, 0)
        self.assertEqual(self.viewer.BOX_KEEP_DAYS, 0)
        self.assertEqual(result['policy'], dict(archive_sentry=False, archive_saved=False, archive_recent=False))
        self.assertIn('locked_bytes', result['disk'])

        spec = importlib.util.spec_from_file_location('storage_sync', REPO / 'tesla-live-sync.py')
        sync = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')} if os.name == 'nt' else {}):
            spec.loader.exec_module(sync)
        sync.refresh_storage_settings()
        self.assertEqual(sync.FREE_MIN_MB, 512)
        self.assertFalse(sync.ARCHIVE_SENTRY)
        self.assertFalse(sync.ARCHIVE_SAVED)
        self.assertFalse(sync.ARCHIVE_RECENT)
        with self.assertRaisesRegex(ValueError, '行车记录'):
            bad = self.body()
            bad['policy'] = dict(archive_drive=False)
            self.viewer.storage_apply(bad)

    def test_roll_archive_total_unifies_all_four_categories_fifo_and_protects_locks(self):
        # Create events across all 4 categories; lock oldest RecentClips + old SentryClips
        arc = self.root / 'archive'
        for cat, name, size in [
            ('RecentClips', '2026-11-20_07-00-00', 1024),   # locked -> MUST survive
            ('SentryClips', '2026-11-20_08-00-00', 1024),   # unlocked oldest -> evicted 1st
            ('SavedClips', '2026-11-20_08-30-00', 1024),    # locked -> MUST survive
            ('DriveClips', '2026-11-20_09-00-00', 1024),    # unlocked -> evicted 2nd (with DriveClips tombstone)
            ('RecentClips', '2026-11-20_09-30-00', 1024),   # unlocked -> evicted 3rd (no tombstone)
            ('DriveClips', '2026-11-20_10-00-00', 1024),    # newest DriveClips -> MUST survive
        ]:
            ev = arc / cat / name
            ev.mkdir(parents=True, exist_ok=True)
            (ev / (name + '-front.mp4')).write_bytes(b'x' * size)
            os.utime(ev, (1, 1))
        self.viewer.storage_allocation.save(
            ['RecentClips/2026-11-20_07-00-00', 'SavedClips/2026-11-20_08-30-00'],
            str(arc / '.recording-locks.json'),
        )
        # Budget = 3500 bytes (fits 3 of the 6 clips -> evicts all 3 unlocked non-newest clips!)
        self.viewer.ARCHIVE_TOTAL_GB = 3500 / (1 << 30)
        with patch.object(self.viewer, 'free_mb', return_value=99999):
            removed = self.viewer.roll_archive_total()
        self.assertEqual(removed, 3)
        self.assertTrue((arc / 'RecentClips/2026-11-20_07-00-00').is_dir())
        self.assertTrue((arc / 'SavedClips/2026-11-20_08-30-00').is_dir())
        self.assertTrue((arc / 'DriveClips/2026-11-20_10-00-00').is_dir())
        self.assertFalse((arc / 'SentryClips/2026-11-20_08-00-00').exists())
        self.assertFalse((arc / 'DriveClips/2026-11-20_09-00-00').exists())
        self.assertFalse((arc / 'RecentClips/2026-11-20_09-30-00').exists())
        pruned_txt = Path(self.viewer.PRUNED_FILE).read_text(encoding='utf-8')
        self.assertIn('DriveClips/2026-11-20_09-00-00', pruned_txt)
        self.assertNotIn('SentryClips/', pruned_txt)
        self.assertNotIn('RecentClips/', pruned_txt)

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

    def test_archive_reduction_requires_confirmation_and_reports_overage(self):
        # Lowering total archive below used 16 GiB triggers confirm with archive_over_gib
        body = self.body(archive_gib=12, drive_gib=12)
        result = self.viewer.storage_apply(body)
        self.assertTrue(result['confirm'])
        self.assertEqual(result['archive_over_gib'], 4.0)
        self.assertFalse((self.root / 'storage.json').exists())
        self.assertTrue(self.viewer.storage_apply(dict(body, confirmed=True))['ok'])
        saved = json.loads((self.root / 'storage.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['archive_gib'], 12)
        self.assertEqual(saved['drive_gib'], 12)

    def test_stale_revision_cannot_overwrite_other_clients(self):
        body = self.body(archive_gib=35)
        self.assertTrue(self.viewer.storage_apply(body)['ok'])
        self.assertTrue(self.viewer.storage_apply(body)['conflict'])

    def test_over_budget_and_invalid_drive_limit_leave_settings_unchanged(self):
        for changes in (dict(archive_gib=50), dict(drive_gib=35)):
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

    def test_atomic_resize_saves_new_archive_quotas_together_with_usb_expand(self):
        # Card is 113.4 GiB; currently USB=64, archive=49.4 (100% allocated).
        # Expanding USB 64 -> 80 while simultaneously reducing archive 49.4 -> 33.4 succeeds atomically!
        setup_res = self.viewer.storage_apply(dict(
            self.body(archive_gib=49.4, drive_gib=35, free_min_gib=0, free_target_gib=0),
            confirmed=True,
        ))
        self.assertTrue(setup_res['ok'])
        current = self.viewer.storage_status()
        new_vals = dict(archive_gib=33.4, drive_gib=20, free_min_gib=0, free_target_gib=0)
        new_pol = dict(archive_sentry=True, archive_saved=False, archive_recent=False)

        with patch.object(self.viewer, '_acquire_usb_flock', return_value=True), \
             patch.object(self.viewer, '_release_usb_flock'), \
             patch.object(self.viewer, '_ensure_live_sync_running', return_value=False), \
             patch.object(self.viewer.storage_resize, 'wait_for_clean_window',
                          return_value=dict(valid_exfat=True, dirty=False, mtime_ns=1, age=10.0, mode='clean_window')) as wait_win, \
             patch.object(self.viewer.storage_resize, 'confirm_still_clean', side_effect=[False, True]) as recheck, \
             patch.object(self.viewer.storage_resize, 'resize') as do_resize:
            res = self.viewer.storage_start_resize(dict(
                usb_gib=80, values=new_vals, policy=new_pol,
                revision=current['revision'], clear_confirmed=True,
            ))
            self.assertTrue(res['ok'])
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and self.viewer.storage_job()['state'] == 'running':
                time.sleep(0.05)
            self.assertEqual(self.viewer.storage_job()['state'], 'done')
            # First recheck returned False (simulated burst write race), so it looped and waited a 2nd time!
            self.assertEqual(wait_win.call_count, 2)
            self.assertEqual(recheck.call_count, 2)
            do_resize.assert_called_once()
            self.assertEqual(do_resize.call_args.kwargs.get('wait_clean'), False)
        saved = json.loads((self.root / 'storage.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['archive_gib'], 33.4)
        self.assertEqual(saved['drive_gib'], 33.4)
        self.assertNotIn('archive_saved', saved)
        self.assertEqual(self.viewer.ARCHIVE_TOTAL_GB, 33.4)
        self.assertEqual(self.viewer.DRIVE_MAX_GB, 33.4)

    def test_storage_bar_uses_two_zone_direct_manipulation_draggable_handles(self):
        html = self.viewer.HTML
        app_js = (REPO / 'static/app.js').read_text(encoding='utf-8')
        self.assertIn('class="sb-track" id="storage-bar"', html)
        self.assertIn('data-handle="usb"', html)
        self.assertIn('data-handle="archive"', html)
        self.assertNotIn('data-handle="sentry"', html)
        self.assertNotIn('id="storage-policy"', html)
        self.assertIn('id="storage-os-lock"', html)
        self.assertIn('function storageMoveHandle(', app_js)
        self.assertIn('function storageApplyAll(', app_js)
        self.assertIn('实色 = 实际已用', html)
        self.assertIn('浅槽 = 分配上限', html)
        self.assertNotIn('安全预留（清理目标）', html)

    def test_legacy_zero_storage_json_remains_readable_editable_and_safe(self):
        # Simulate upgrading from an older mainline device where archive_gib=0 / drive_gib=0 meant unlimited
        (self.root / 'storage.json').write_text(
            json.dumps(dict(archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=12)),
            encoding='utf-8',
        )
        self.viewer.refresh_storage_settings()
        self.assertEqual(self.viewer.ARCHIVE_TOTAL_GB, 0)
        self.assertEqual(self.viewer.DRIVE_MAX_GB, 0)
        self.assertEqual(self.viewer.FREE_MIN_MB, 4 * 1024)
        self.assertEqual(self.viewer.FREE_TARGET_MB, 12 * 1024)

        status = self.viewer.storage_status()
        self.assertTrue(status['ok'])
        self.assertEqual(status['values']['archive_gib'], 37.4)  # 113.4 - 64 - 12
        self.assertEqual(status['values']['drive_gib'], 37.4)
        self.assertEqual(status['values']['free_min_gib'], 4)
        self.assertEqual(status['values']['free_target_gib'], 12)
        self.assertIn('archive_gib=0', status['legacy_notice'])
        self.assertIn('drive_gib=0', status['legacy_notice'])

        saved = self.viewer.storage_apply(dict(values=status['values'], revision=status['revision']))
        self.assertTrue(saved['ok'])
        self.assertEqual(saved['legacy_notice'], '')

        # Live sync refresh also tolerates legacy 0 storage.json and honors free_min_gib
        (self.root / 'storage.json').write_text(
            json.dumps(dict(archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=12)),
            encoding='utf-8',
        )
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
