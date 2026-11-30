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
        self.values = dict(archive_gib=34, drive_gib=12, free_min_gib=4, free_target_gib=10)

    def test_budget_counts_drive_inside_archive(self):
        self.assertEqual(storage.required_bytes(self.values, 64), 112 * storage.GIB)
        storage.check_budget(self.values, 64, {'budget_bytes': 112 * storage.GIB})
        with self.assertRaisesRegex(ValueError, '预算'):
            storage.check_budget(self.values, 64, {'budget_bytes': 111 * storage.GIB})

    def test_invalid_values_cannot_reach_storage(self):
        for value in (True, 0, -1, 1.5, float('nan'), float('inf'), '12'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                storage.validate_values(dict(self.values, drive_gib=value), 64)
        with self.assertRaisesRegex(ValueError, '归档总容量'):
            storage.validate_values(dict(self.values, drive_gib=35), 64)
        with self.assertRaisesRegex(ValueError, '最低空闲'):
            storage.validate_values(dict(self.values, free_min_gib=11), 64)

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
        self.assertNotEqual(before, storage.revision(dict(self.values, drive_gib=13), image))
        image.write_bytes(b'replaced image')
        self.assertNotEqual(before, storage.revision(self.values, image))

    def test_malformed_saved_settings_are_not_silently_applied(self):
        path = self.root / 'storage.json'
        path.write_text(json.dumps(dict(self.values, drive_gib=0)), encoding='utf-8')
        with self.assertRaises(ValueError):
            storage.load(path)

    def test_legacy_zero_and_partial_settings_normalize_safely_for_disk_and_runtime(self):
        disk = dict(budget_bytes=232 * storage.GIB, usb_bytes=64 * storage.GIB,
                    archive_bytes=30 * storage.GIB, drive_bytes=18 * storage.GIB, cache_gib=4)
        path = self.root / 'storage.json'
        # Old mainline storage.json using 0 for unlimited archive/drive
        path.write_text(json.dumps(dict(archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=20)), encoding='utf-8')

        # Strict load() still rejects 0, while load_runtime_limits() keeps 0 (no surprise deletion) and honors free_min/target
        with self.assertRaises(ValueError):
            storage.load(path)
        rt = storage.load_runtime_limits(path)
        self.assertEqual(rt, dict(archive_gib=0, drive_gib=0, free_min_gib=4, free_target_gib=20))

        # load_for_disk() maps 0 to full card headroom within budget and returns legacy notice
        vals, notice = storage.load_for_disk(disk, path)
        self.assertEqual(vals['archive_gib'], 144)  # 232 - 64 - 4 - 20
        self.assertEqual(vals['drive_gib'], round(144 * 0.7))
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
        self.assertTrue(1 <= vals_partial['drive_gib'] <= 39)
        self.assertTrue(notice_partial)
        self.assertTrue(storage.load_policy_compatible(path)['archive_sentry'])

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

    def test_archive_policy_defaults_validation_and_persistence(self):
        path = self.root / 'storage.json'
        self.assertEqual(storage.load_policy(path), dict(archive_sentry=True, archive_saved=True, archive_recent=False))
        with self.assertRaisesRegex(ValueError, '行车记录'):
            storage.validate_policy(dict(archive_drive=False))
        with self.assertRaises(ValueError):
            storage.validate_policy(dict(archive_sentry='yes'))
        policy = dict(archive_sentry=False, archive_saved=True, archive_recent=True)
        storage.save(self.values, path, policy=policy)
        self.assertEqual(storage.load(path), self.values)
        self.assertEqual(storage.load_policy(path), policy)
        image = self.root / 'image'
        image.write_bytes(b'img')
        self.assertNotEqual(
            storage.revision(self.values, image, dict(archive_sentry=True, archive_saved=True, archive_recent=False)),
            storage.revision(self.values, image, policy),
        )

    def test_internal_mode_reserves_8g_os_headroom_while_card_has_no_os_reserve(self):
        # Single-disk internal mode deducts 8 GiB OS headroom; card mode deducts 0 GiB OS headroom.
        self.assertEqual(storage.INTERNAL_OS_RESERVE_GIB, 8)
        int_disk = dict(storage_mode='internal', os_reserve_gib=8, budget_bytes=192 * storage.GIB, cache_gib=4)
        # 64 USB + 114 archive + 4 cache + 10 free_target = 192 GiB -> passes exactly
        storage.check_budget(dict(self.values, archive_gib=114), 64, int_disk)
        with self.assertRaisesRegex(ValueError, '机身内部存储.*8 GiB'):
            storage.check_budget(dict(self.values, archive_gib=115), 64, int_disk)

    def test_hybrid_dual_pool_budget_checks_each_disk_independently(self):
        mode, roles = storage.normalize_storage_layout('hybrid', {'img': 'internal', 'archive': 'card', 'cache': 'internal'})
        self.assertEqual(mode, 'hybrid')
        self.assertEqual(roles, {'img': 'internal', 'archive': 'card', 'cache': 'internal'})
        # All-same hybrid collapses to single mode
        self.assertEqual(storage.normalize_storage_layout('hybrid', {'img': 'internal', 'archive': 'internal', 'cache': 'internal'})[0], 'internal')
        self.assertEqual(storage.normalize_storage_layout('hybrid', {'img': 'card', 'archive': 'card', 'cache': 'card'})[0], 'card')

        # Split hybrid: 192 GiB allocatable internal (200 - 8 OS reserve) + 118 GiB TF card (0 OS reserve)
        disk = {
            'storage_mode': 'hybrid',
            'roles': roles,
            'split_img_archive': True,
            'usb_bytes': 128 * storage.GIB,
            'archive_bytes': 20 * storage.GIB,
            'drive_bytes': 10 * storage.GIB,
            'pools': {
                'internal': {'budget_bytes': 192 * storage.GIB, 'os_reserve_gib': 8, 'cache_gib': 4},
                'card': {'budget_bytes': 118 * storage.GIB, 'os_reserve_gib': 0, 'cache_gib': 0},
            },
        }
        # 128 USB + 4 cache = 132 <= 192 (internal); 108 archive + 10 free_target = 118 <= 118 (card) -> OK!
        storage.check_budget(dict(archive_gib=108, drive_gib=40, free_min_gib=4, free_target_gib=10), 128, disk)
        # Exceeding TF card by 1 GiB fails with TF card error
        with self.assertRaisesRegex(ValueError, '外置 TF 卡'):
            storage.check_budget(dict(archive_gib=109, drive_gib=40, free_min_gib=4, free_target_gib=10), 128, disk)
        # Exceeding internal pool fails with internal 8 GiB reserve error
        disk_tight = dict(disk, pools={
            'internal': {'budget_bytes': 64 * storage.GIB, 'os_reserve_gib': 8, 'cache_gib': 4},
            'card': {'budget_bytes': 118 * storage.GIB, 'os_reserve_gib': 0, 'cache_gib': 0},
        })
        with self.assertRaisesRegex(ValueError, '机身内部存储.*8 GiB'):
            storage.check_budget(dict(archive_gib=100, drive_gib=40, free_min_gib=4, free_target_gib=10), 64, disk_tight)

        # normalize_for_disk uses archive pool budget without subtracting USB on the other disk
        vals, _ = storage.normalize_for_disk({'archive_gib': 0, 'drive_gib': 0, 'free_min_gib': 4, 'free_target_gib': 10}, disk)
        self.assertEqual(vals['archive_gib'], 108)


if __name__ == '__main__':
    unittest.main()
