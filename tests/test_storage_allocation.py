import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('storage_allocation', REPO / 'storage_allocation.py')
storage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(storage)


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.values = dict(archive_gib=34, drive_gib=12, free_min_gib=0, free_target_gib=0)

    def test_budget_counts_drive_inside_archive_and_supports_tenth_gib_precision(self):
        self.assertEqual(storage.CACHE_GIB, 0)
        self.assertEqual(storage.DEFAULT_CARD_FREE_MIN_MIB, 512)
        self.assertEqual(storage.required_bytes(self.values, 64), 98 * storage.GIB)
        storage.check_budget(self.values, 64, {'budget_bytes': 98 * storage.GIB})
        with self.assertRaisesRegex(ValueError, '预算'):
            storage.check_budget(self.values, 64, {'budget_bytes': 97 * storage.GIB})

        # Exact 113.4 GiB TF card: 64 USB + 49.4 Archive leaves 0.0 GiB stranded!
        budget_113_4 = int(round(113.4 * storage.GIB))
        self.assertEqual(storage.budget_gib_tenths(budget_113_4), 113.4)
        vals_full = storage.validate_values(dict(archive_gib=49.4), 64)
        self.assertEqual(vals_full, dict(archive_gib=49.4, drive_gib=49.4, free_min_gib=0, free_target_gib=0))
        storage.check_budget(vals_full, 64, {'budget_bytes': budget_113_4})
        with self.assertRaisesRegex(ValueError, '预算'):
            storage.check_budget(dict(vals_full, archive_gib=49.5), 64, {'budget_bytes': budget_113_4})

    def test_invalid_values_cannot_reach_storage(self):
        for value in (True, 0, -1, 1.25, float('nan'), float('inf'), '12'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                storage.validate_values(dict(self.values, drive_gib=value), 64)
        # USB must stay integer 1..MAX_USB_GIB (2047 GiB, no artificial 128 GiB cap)
        for ok_usb in (1, 128, 256, 512, storage.MAX_USB_GIB):
            with self.subTest(ok_usb=ok_usb):
                storage.validate_values(self.values, ok_usb)
        for bad_usb in (0, -1, 1.5, storage.MAX_USB_GIB + 1, True):
            with self.subTest(bad_usb=bad_usb), self.assertRaises(ValueError):
                storage.validate_values(self.values, bad_usb)
        with self.assertRaisesRegex(ValueError, '归档总容量'):
            storage.validate_values(dict(self.values, drive_gib=35), 64)
        with self.assertRaisesRegex(ValueError, '最低空闲'):
            storage.validate_values(dict(self.values, free_min_gib=5, free_target_gib=4), 64)

    def test_atomic_save_and_failure_keep_previous_settings(self):
        path = self.root / 'storage.json'
        storage.save(self.values, path)
        with patch.object(storage.os, 'replace', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                storage.save(dict(self.values, drive_gib=15), path)
        self.assertEqual(storage.load(path), self.values)
        self.assertEqual(list(self.root.glob('.storage-*')), [])

    def test_hardlinks_are_not_counted_twice(self):
        (self.root / 'a').write_bytes(b'video' * 100)
        os.link(self.root / 'a', self.root / 'b')
        self.assertEqual(storage.tree_usage(self.root)[0], 500)

    def test_revision_changes_on_configuration_or_image_size(self):
        image = self.root / 'image'
        image.write_bytes(b'original')
        before = storage.revision(self.values, image)
        self.assertNotEqual(before, storage.revision(dict(self.values, drive_gib=13.5), image))
        image.write_bytes(b'replaced image')
        self.assertNotEqual(before, storage.revision(self.values, image))

    def test_malformed_saved_settings_are_not_silently_applied(self):
        path = self.root / 'storage.json'
        path.write_text(json.dumps(dict(self.values, drive_gib=0)), encoding='utf-8')
        with self.assertRaises(ValueError):
            storage.load(path)

    def test_legacy_zero_and_partial_settings_normalize_safely_for_disk_and_runtime(self):
        disk = dict(budget_bytes=232 * storage.GIB, usb_bytes=64 * storage.GIB,
                    archive_bytes=30 * storage.GIB, drive_bytes=18 * storage.GIB, cache_gib=0)
        path = self.root / 'storage.json'
        # Old mainline storage.json using 0 for unlimited archive/drive
        path.write_text(json.dumps(dict(archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=20)), encoding='utf-8')

        # Strict load() still rejects 0, while load_runtime_limits() keeps 0 (no surprise deletion) and honors free_min/target
        with self.assertRaises(ValueError):
            storage.load(path)
        rt = storage.load_runtime_limits(path)
        self.assertEqual(rt, dict(archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=20))

        # load_for_disk() maps 0 to full card headroom within budget and unifies drive_gib == archive_gib
        vals, notice = storage.load_for_disk(disk, path)
        self.assertEqual(vals['archive_gib'], 148)  # 232 - 64 - 20
        self.assertEqual(vals['drive_gib'], 148)
        self.assertEqual(vals['free_min_gib'], 4)
        self.assertEqual(vals['free_target_gib'], 20)
        storage.validate_values(vals, 64)
        storage.check_budget(vals, 64, disk)
        self.assertIn('archive_gib=0', notice)
        self.assertIn('drive_gib=0', notice)
        self.assertIn('archive_gib=0', storage.inspect_legacy_file(path))

        # Partial legacy JSON and corrupt JSON also fall back cleanly without raising
        path.write_text('{"archive_gib": 39, "archive_sentry": 1}\n', encoding='utf-8')
        vals_partial, notice_partial = storage.load_for_disk(disk, path)
        self.assertEqual(vals_partial['archive_gib'], 39)
        self.assertEqual(vals_partial['drive_gib'], 39)
        self.assertTrue(notice_partial)
        self.assertEqual(storage.load_policy_compatible(path), dict(archive_sentry=False, archive_saved=False, archive_recent=False))

        path.write_text('{broken json', encoding='utf-8')
        vals_corrupt, notice_corrupt = storage.load_for_disk(disk, path)
        storage.validate_values(vals_corrupt, 64)
        storage.check_budget(vals_corrupt, 64, disk)
        self.assertIn('格式异常', notice_corrupt)
        self.assertEqual(storage.load_policy_compatible(path), storage.policy_defaults())

        # Valid modern storage.json returns empty notice
        storage.save(self.values, path)
        vals_ok, notice_ok = storage.load_for_disk(disk, path)
        self.assertEqual(vals_ok, self.values)
        self.assertEqual(notice_ok, '')
        self.assertEqual(storage.inspect_legacy_file(path), '')

    def test_archive_policy_defaults_direct_read_and_locked_usage_deduplicates(self):
        path = self.root / 'storage.json'
        direct = dict(archive_sentry=False, archive_saved=False, archive_recent=False)
        self.assertEqual(storage.load_policy(path), direct)
        with self.assertRaisesRegex(ValueError, '行车记录'):
            storage.validate_policy(dict(archive_drive=False))
        with self.assertRaises(ValueError):
            storage.validate_policy(dict(archive_sentry='yes'))
        # Legacy policy flags in storage.json are always normalized to direct-read (all False)
        path.write_text(json.dumps({**self.values, 'archive_sentry': True, 'archive_saved': True}), encoding='utf-8')
        self.assertEqual(storage.load_policy(path), direct)
        self.assertEqual(storage.load_policy_compatible(path), direct)

        # locked_usage sums locked directories across all 4 categories with hardlink deduplication
        arc = self.root / 'arc'
        f1 = arc / 'SentryClips' / '2026-11-20_08-00-00' / 'a.mp4'
        f2 = arc / 'RecentClips' / '2026-11-20_09-00-00' / 'b.mp4'
        f3 = arc / 'DriveClips' / '2026-11-20_09-00-00' / 'b.mp4'
        f1.parent.mkdir(parents=True)
        f2.parent.mkdir(parents=True)
        f3.parent.mkdir(parents=True)
        f1.write_bytes(b'a' * 1000)
        f2.write_bytes(b'b' * 2000)
        os.link(f2, f3)
        used = storage.locked_usage(arc, {'SentryClips/2026-11-20_08-00-00', 'RecentClips/2026-11-20_09-00-00', 'DriveClips/2026-11-20_09-00-00', '../bad'})
        self.assertEqual(used, 3000)

    def test_internal_mode_reserves_8g_os_headroom_while_card_has_no_os_reserve(self):
        # Single-disk internal mode deducts 8 GiB OS headroom; card mode deducts 0 GiB OS headroom.
        self.assertEqual(storage.INTERNAL_OS_RESERVE_GIB, 8)
        int_disk = dict(storage_mode='internal', os_reserve_gib=8, budget_bytes=192 * storage.GIB, cache_gib=0)
        # 64 USB + 128 archive = 192 GiB -> passes exactly (8 GiB OS reserve already excluded from budget_bytes)
        storage.check_budget(dict(self.values, archive_gib=128), 64, int_disk)
        with self.assertRaisesRegex(ValueError, '机身内部存储.*8 GiB'):
            storage.check_budget(dict(self.values, archive_gib=128.1), 64, int_disk)

    def test_hybrid_dual_pool_budget_checks_each_disk_independently(self):
        mode, roles = storage.normalize_storage_layout('hybrid', {'img': 'internal', 'archive': 'card', 'cache': 'internal'})
        self.assertEqual(mode, 'hybrid')
        self.assertEqual(roles, {'img': 'internal', 'archive': 'card', 'cache': 'internal'})
        # All-same hybrid collapses to single mode
        self.assertEqual(storage.normalize_storage_layout('hybrid', {'img': 'internal', 'archive': 'internal', 'cache': 'internal'})[0], 'internal')
        self.assertEqual(storage.normalize_storage_layout('hybrid', {'img': 'card', 'archive': 'card', 'cache': 'card'})[0], 'card')

        # Split hybrid: 192 GiB allocatable internal (200 - 8 OS reserve) + 118.4 GiB TF card (0 OS reserve)
        disk = {
            'storage_mode': 'hybrid',
            'roles': roles,
            'split_img_archive': True,
            'usb_bytes': 128 * storage.GIB,
            'archive_bytes': 20 * storage.GIB,
            'drive_bytes': 10 * storage.GIB,
            'pools': {
                'internal': {'budget_bytes': 192 * storage.GIB, 'os_reserve_gib': 8, 'cache_gib': 0},
                'card': {'budget_bytes': int(round(118.4 * storage.GIB)), 'os_reserve_gib': 0, 'cache_gib': 0},
            },
        }
        # 128 USB <= 192 (internal); 118.4 archive <= 118.4 (card) -> OK!
        storage.check_budget(dict(archive_gib=118.4, drive_gib=40, free_min_gib=0, free_target_gib=0), 128, disk)
        # Exceeding TF card by 0.1 GiB fails with TF card error
        with self.assertRaisesRegex(ValueError, '外置 TF 卡'):
            storage.check_budget(dict(archive_gib=118.5, drive_gib=40, free_min_gib=0, free_target_gib=0), 128, disk)
        # Exceeding internal pool fails with internal 8 GiB reserve error
        disk_tight = dict(disk, pools={
            'internal': {'budget_bytes': 63 * storage.GIB, 'os_reserve_gib': 8, 'cache_gib': 0},
            'card': {'budget_bytes': int(round(118.4 * storage.GIB)), 'os_reserve_gib': 0, 'cache_gib': 0},
        })
        with self.assertRaisesRegex(ValueError, '机身内部存储.*8 GiB'):
            storage.check_budget(dict(archive_gib=100, drive_gib=40, free_min_gib=0, free_target_gib=0), 64, disk_tight)

        # normalize_for_disk uses full 118.4 GiB archive pool budget without subtracting internal USB
        vals, _ = storage.normalize_for_disk({'archive_gib': 0, 'drive_gib': 0}, disk)
        self.assertEqual(vals['archive_gib'], 118.4)


if __name__ == '__main__':
    unittest.main()
