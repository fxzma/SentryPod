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


if __name__ == '__main__':
    unittest.main()
