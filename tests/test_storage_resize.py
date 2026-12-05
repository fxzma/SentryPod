from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import storage_resize as resize


class ResizeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = self.root / 'teslacam.img'
        self.image.write_bytes(b'original-image')
        self.gadget = self.root / 'gadget'
        self.lun = self.gadget / 'functions/mass_storage.0/lun.0/file'
        self.lun.parent.mkdir(parents=True)
        self.lun.write_text(str(self.image), encoding='utf-8')
        self.binding = self.gadget / 'UDC'
        self.binding.write_text('controller', encoding='ascii')
        self.commands = []
        # Small fake capacities avoid allocating GiB-sized files on Windows.
        self.enterContext(patch.object(resize, 'GIB', 1 << 20))
        self.enterContext(patch.object(resize, 'command', side_effect=self.command))

    def command(self, args):
        args = [str(arg) for arg in args]
        self.commands.append(args)
        if any(arg.endswith('mkexfat.py') for arg in args):
            with Path(args[-2]).open('wb') as stream:
                stream.write(b'\xebv\x90EXFAT   ')
                stream.truncate(int(args[-1]) * resize.GIB)
        else:
            raise AssertionError('Recreation must not mount or copy existing recordings: %s' % args)
        return ''

    def run_resize(self):
        resize.resize(self.image, 1, self.gadget, 'controller',
                      REPO / 'scripts/mkexfat.py', lambda *args: None)

    def test_recreation_clears_usb_and_rebinds_without_changing_archives(self):
        archive = self.root / 'archive/DriveClips/录像.mp4'
        archive.parent.mkdir(parents=True)
        archive.write_bytes(b'archived-video')
        self.run_resize()
        self.assertNotIn(b'original-image', self.image.read_bytes())
        self.assertEqual(archive.read_bytes(), b'archived-video')
        self.assertEqual(self.image.stat().st_size, resize.GIB)
        self.assertEqual(self.binding.read_text().strip(), 'controller')
        self.assertEqual(self.lun.read_text().strip(), str(self.image))
        self.assertEqual(list(self.root.glob('*.resize-*')), [])

    def test_failed_creation_keeps_old_image_and_restores_usb(self):
        with patch.object(resize, 'command', side_effect=OSError('No space left on device')):
            with self.assertRaisesRegex(OSError, 'No space'):
                self.run_resize()
        self.assertEqual(self.image.read_bytes(), b'original-image')
        self.assertEqual(self.binding.read_text().strip(), 'controller')
        self.assertFalse(Path(str(self.image) + '.resize-new').exists())

    def test_creation_runs_with_empty_lun_and_connected_other_usb_functions(self):
        def check_and_create(args):
            self.assertEqual(self.binding.read_text().strip(), 'controller')
            self.assertEqual(self.lun.read_text().strip(), '')
            return self.command(args)
        with patch.object(resize, 'command', side_effect=check_and_create):
            self.run_resize()

    def test_already_bound_controller_is_accepted_only_when_it_matches(self):
        with patch.object(Path, 'write_text', side_effect=OSError('Device or resource busy')):
            resize.bind_controller(self.binding, 'controller')
            with self.assertRaises(OSError):
                resize.bind_controller(self.binding, 'foreign-controller')

    def test_failed_publish_keeps_old_image(self):
        with patch.object(resize.os, 'replace', side_effect=OSError('publish failed')):
            with self.assertRaisesRegex(OSError, 'publish failed'):
                self.run_resize()
        self.assertEqual(self.image.read_bytes(), b'original-image')
        self.assertEqual(self.binding.read_text().strip(), 'controller')
        self.assertFalse(Path(str(self.image) + '.resize-backup').exists())

    def test_old_contents_can_exceed_new_capacity_when_clearing(self):
        with self.image.open('wb') as stream:
            stream.write(b'original-image')
            stream.truncate(2 * resize.GIB)
        self.run_resize()
        self.assertEqual(self.image.stat().st_size, resize.GIB)

    def test_existing_recovery_file_and_foreign_lun_are_protected(self):
        backup = Path(str(self.image) + '.resize-backup')
        backup.write_bytes(b'previous recovery')
        with self.assertRaisesRegex(resize.ResizeError, '恢复文件'):
            self.run_resize()
        self.assertEqual(backup.read_bytes(), b'previous recovery')
        backup.unlink()
        self.lun.write_text('/other/image', encoding='utf-8')
        with self.assertRaisesRegex(resize.ResizeError, '状态不匹配'):
            self.run_resize()
        self.assertEqual(self.binding.read_text(), 'controller')

    def test_invalid_new_image_does_not_publish(self):
        with patch.object(resize, 'command', return_value=''):
            with self.assertRaisesRegex(resize.ResizeError, '校验失败'):
                self.run_resize()
        self.assertEqual(self.image.read_bytes(), b'original-image')

    def test_rebind_failure_restores_old_image_after_publish(self):
        original_write = Path.write_text
        failed = False
        def reject_new_export(path, data, *args, **kwargs):
            nonlocal failed
            if path == self.binding and data.strip() == 'controller' and not failed and Path(str(self.image) + '.resize-backup').exists():
                failed = True
                raise OSError('rebind failed')
            return original_write(path, data, *args, **kwargs)
        with patch.object(Path, 'write_text', reject_new_export):
            with self.assertRaisesRegex(OSError, 'rebind failed'):
                self.run_resize()
        self.assertEqual(self.image.read_bytes(), b'original-image')
        self.assertEqual(self.binding.read_text().strip(), 'controller')
        self.assertFalse(resize.pending_recovery(self.image))

    def test_failed_recovery_retains_durable_marker(self):
        original_write = Path.write_text
        def reject_exports(path, data, *args, **kwargs):
            if path == self.binding and data.strip() == 'controller':
                raise OSError('controller unavailable')
            return original_write(path, data, *args, **kwargs)
        with patch.object(Path, 'write_text', reject_exports):
            with self.assertRaises(resize.ResizeError) as raised:
                self.run_resize()
        self.assertTrue(raised.exception.needs_recovery)
        self.assertTrue(resize.pending_recovery(self.image))
        self.assertEqual(self.image.read_bytes(), b'original-image')
        self.assertEqual(self.binding.read_text().strip(), '')

    def test_resize_restores_missing_massstorage_config_symlink(self):
        conf_dir = self.gadget / 'configs/c.1'
        conf_dir.mkdir(parents=True)
        link = conf_dir / 'massstorage'
        if resize.os.name == 'nt':
            # Windows may lack symlink privilege; stub symlink_to & lexists-compatible link check cleanly
            with patch.object(Path, 'symlink_to', lambda p, target: p.write_text('link:' + str(target), encoding='utf-8')):
                link.write_text('link:' + str(self.gadget / 'functions/mass_storage.0'), encoding='utf-8')
                def simulate_platform_strip(args):
                    # Simulate MU300 USB watchdog stripping massstorage link during mkexfat
                    if link.exists():
                        link.unlink()
                    return self.command(args)
                with patch.object(resize, 'command', side_effect=simulate_platform_strip):
                    self.run_resize()
                self.assertTrue(link.exists())
        else:
            link.symlink_to(self.gadget / 'functions/mass_storage.0')
            def simulate_platform_strip(args):
                if link.is_symlink():
                    link.unlink()
                return self.command(args)
            with patch.object(resize, 'command', side_effect=simulate_platform_strip):
                self.run_resize()
            self.assertTrue(link.is_symlink())
        self.assertEqual(self.binding.read_text().strip(), 'controller')
        self.assertEqual(self.lun.read_text().strip(), str(self.image))


class CleanWindowGateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = self.root / 'real-exfat.img'

    def _create_real_exfat(self, path, dirty=False):
        import struct, subprocess
        res = subprocess.run([sys.executable, '-B', str(REPO / 'scripts/mkexfat.py'), str(path), '1'],
                             capture_output=True, text=True, check=True)
        self.assertIn('OK', res.stdout)
        if dirty:
            with path.open('r+b') as f:
                f.seek(106)
                f.write(struct.pack('<H', resize.EXFAT_VOLUME_DIRTY_BIT))

    def test_probe_reads_real_exfat_volume_dirty_bit(self):
        self._create_real_exfat(self.image, dirty=False)
        clean = resize.probe_exfat_clean_state(self.image)
        self.assertTrue(clean['valid_exfat'])
        self.assertFalse(clean['dirty'])
        self.assertEqual(clean['vol_offset'], 0)

        # Flip VolumeDirty bit (0x0002 at offset +106)
        import struct
        with self.image.open('r+b') as f:
            f.seek(106)
            f.write(struct.pack('<H', 0x0002))
        dirty = resize.probe_exfat_clean_state(self.image)
        self.assertTrue(dirty['valid_exfat'])
        self.assertTrue(dirty['dirty'])
        self.assertEqual(dirty['flags'], 0x0002)

    def test_mkexfat_supports_over_128g_multi_cluster_bitmap_and_preserves_legacy_layout(self):
        import importlib.util
        import os
        import exfat_volume
        spec = importlib.util.spec_from_file_location('mkexfat_test', str(REPO / 'scripts/mkexfat.py'))
        mk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mk)

        # <= 128 GiB keeps exact single-cluster Model Y template geometry
        lay64 = mk.compute_layout(64)
        self.assertEqual(lay64['fat_len'], 11008)
        self.assertEqual(lay64['heap_off'], 14336)
        self.assertEqual(lay64['bm_clusters'], 1)
        self.assertEqual(lay64['cl_root'], 5)
        self.assertEqual(lay64['cl_sub'], (6, 7, 8, 9))

        lay128 = mk.compute_layout(128)
        self.assertEqual(lay128['bm_clusters'], 1)
        self.assertEqual(lay128['cl_root'], 5)

        # > 128 GiB dynamically expands FAT & contiguous multi-cluster bitmap cleanly up to 2047 GiB
        for size_gb, want_bm_cls in ((256, 2), (512, 4), (1024, 8), (2047, 16)):
            lay = mk.compute_layout(size_gb)
            self.assertEqual(lay['bm_clusters'], want_bm_cls)
            self.assertEqual(lay['cl_bitmap'], 2)
            self.assertEqual(lay['cl_teslacam'], 2 + want_bm_cls)
            self.assertEqual(lay['cl_upcase'], 3 + want_bm_cls)
            self.assertEqual(lay['cl_root'], 4 + want_bm_cls)
            self.assertEqual(lay['cl_sub'], tuple(5 + want_bm_cls + i for i in range(4)))
            self.assertGreaterEqual(lay['fat_len'] * mk.BPS, (lay['cl_cnt'] + 2) * 4)
            self.assertGreaterEqual(lay['bm_clusters'] * mk.CSZ, lay['bitmap_len'])
            self.assertLessEqual(lay['heap_off'] + lay['cl_cnt'] * mk.SPC, lay['vol_len'])

        # On POSIX (sparse files instant) verify full end-to-end 256 GiB & 512 GiB exFAT images with exfat_volume
        if os.name == 'posix':
            import subprocess
            for sz in (256, 512):
                img = self.root / ('large-%d.img' % sz)
                res = subprocess.run([sys.executable, '-B', str(REPO / 'scripts/mkexfat.py'), str(img), str(sz)],
                                     capture_output=True, text=True, check=True)
                self.assertIn('OK', res.stdout)
                fd = os.open(str(img), os.O_RDONLY)
                try:
                    vol = exfat_volume.detect_volume(fd)
                    self.assertEqual(vol['length'], sz * (1 << 30))
                    used = exfat_volume.volume_used_bytes(fd, vol)
                    lay = mk.compute_layout(sz)
                    self.assertEqual(used, lay['used_clusters'] * mk.CSZ)
                    refs, bm_chain, _fat, g = exfat_volume.collect_refs(fd)
                    self.assertEqual(len(bm_chain), lay['bm_clusters'])
                    bm_data = exfat_volume.bitmap_bytes(fd, bm_chain, g)
                    self.assertEqual(exfat_volume.orphan_count(bm_data, refs, g), 0)
                finally:
                    os.close(fd)

    def test_waits_out_66s_long_dirty_cycle_and_mid_cycle_write_before_entering_clean_window(self):
        now = [1000.0]
        # Simulate real 66s 10-minute long-DIRTY cycle:
        # t=0..28: dirty=1, mtime=999
        # t=29..35: mid-cycle flush -> dirty=1, mtime=1029 (must NOT trigger!)
        # t=66: write completes -> dirty=0, mtime=1066
        # t=66..71: quiet clean window -> age reaches >= 2.5s & confirmed >= 2.0s -> GREEN LIGHT!
        def fake_probe(_img, now=None):
            t = now - 1000.0
            if t < 29:
                return dict(valid_exfat=True, dirty=True, flags=2, vol_offset=0, mtime_ns=999_000_000_000, age=t + 1.0, size=1 << 30)
            if t < 66:
                return dict(valid_exfat=True, dirty=True, flags=2, vol_offset=0, mtime_ns=1029_000_000_000, age=t - 29.0, size=1 << 30)
            return dict(valid_exfat=True, dirty=False, flags=0, vol_offset=0, mtime_ns=1066_000_000_000, age=t - 66.0, size=1 << 30)

        msgs = []
        with patch.object(resize, 'probe_exfat_clean_state', side_effect=fake_probe):
            res = resize.wait_for_clean_window(
                self.image,
                progress=lambda m, p: msgs.append((m, p)),
                timeout=140.0,
                poll_interval=1.0,
                clock=lambda: now[0],
                wall_clock=lambda: now[0],
                sleep_fn=lambda dt: now.__setitem__(0, now[0] + dt),
            )
        self.assertEqual(res['mode'], 'after_dirty')
        self.assertFalse(res['dirty'])
        # Must NOT have exited during the 66s dirty cycle; exits cleanly ~69s-71s into the fresh 55s window
        elapsed = now[0] - 1000.0
        self.assertGreaterEqual(elapsed, 68.5)
        self.assertLessEqual(elapsed, 72.0)
        self.assertTrue(any('55 秒安全窗' in m for m, _ in msgs))

    def test_avoids_tail_of_55s_window_and_enters_fresh_window_after_next_burst(self):
        now = [2000.0]
        # Start at t=0 with dirty=0, age=48s (tail of 55s window -> only ~7s left before next burst!)
        # At t=7..12: next 5s burst fires (dirty=1)
        # At t=12: burst finishes (dirty=0, age=0) -> settles & enters fresh 55s window around t=15-17!
        def fake_probe(_img, now=None):
            t = now - 2000.0
            if t < 7:
                return dict(valid_exfat=True, dirty=False, flags=0, vol_offset=0, mtime_ns=1952_000_000_000, age=48.0 + t, size=1 << 30)
            if t < 12:
                return dict(valid_exfat=True, dirty=True, flags=2, vol_offset=0, mtime_ns=2007_000_000_000, age=t - 7.0, size=1 << 30)
            return dict(valid_exfat=True, dirty=False, flags=0, vol_offset=0, mtime_ns=2012_000_000_000, age=t - 12.0, size=1 << 30)

        with patch.object(resize, 'probe_exfat_clean_state', side_effect=fake_probe):
            res = resize.wait_for_clean_window(
                self.image, timeout=60.0, poll_interval=1.0,
                clock=lambda: now[0], wall_clock=lambda: now[0],
                sleep_fn=lambda dt: now.__setitem__(0, now[0] + dt),
            )
        self.assertEqual(res['mode'], 'after_dirty')
        self.assertGreaterEqual(now[0] - 2000.0, 14.5)
        self.assertLessEqual(now[0] - 2000.0, 18.0)

    def test_mid_window_idle_and_stale_dirty_proceed_quickly_while_continuous_dirty_times_out(self):
        # 1) Mid-window clean (age=15s): proceeds in 2s
        now = [3000.0]
        with patch.object(resize, 'probe_exfat_clean_state',
                          side_effect=lambda _i, now=None: dict(valid_exfat=True, dirty=False, flags=0, vol_offset=0,
                                                                 mtime_ns=2985_000_000_000, age=now - 2985.0, size=1 << 30)):
            res = resize.wait_for_clean_window(
                self.image, timeout=60.0, poll_interval=1.0,
                clock=lambda: now[0], wall_clock=lambda: now[0],
                sleep_fn=lambda dt: now.__setitem__(0, now[0] + dt),
            )
        self.assertEqual(res['mode'], 'clean_window')
        self.assertEqual(now[0] - 3000.0, 2.0)

        # 2) Prior hard power-cut stale dirty bit (age=180s frozen): proceeds in 2s without deadlock
        now = [4000.0]
        with patch.object(resize, 'probe_exfat_clean_state',
                          side_effect=lambda _i, now=None: dict(valid_exfat=True, dirty=True, flags=2, vol_offset=0,
                                                                 mtime_ns=3820_000_000_000, age=now - 3820.0, size=1 << 30)):
            res_stale = resize.wait_for_clean_window(
                self.image, timeout=60.0, poll_interval=1.0,
                clock=lambda: now[0], wall_clock=lambda: now[0],
                sleep_fn=lambda dt: now.__setitem__(0, now[0] + dt),
            )
        self.assertEqual(res_stale['mode'], 'stale_dirty_idle')
        self.assertEqual(now[0] - 4000.0, 2.0)

        # 3) Continuous active writes (dirty=1, mtime keeps updating): times out safely!
        now = [5000.0]
        with patch.object(resize, 'probe_exfat_clean_state',
                          side_effect=lambda _i, now=None: dict(valid_exfat=True, dirty=True, flags=2, vol_offset=0,
                                                                 mtime_ns=int(now * 1e9), age=0.5, size=1 << 30)):
            with self.assertRaisesRegex(resize.ResizeError, '无写入安全窗'):
                resize.wait_for_clean_window(
                    self.image, timeout=10.0, poll_interval=1.0,
                    clock=lambda: now[0], wall_clock=lambda: now[0],
                    sleep_fn=lambda dt: now.__setitem__(0, now[0] + dt),
                )

    def test_confirm_still_clean_rejects_race_burst_right_before_lock(self):
        win = dict(valid_exfat=True, dirty=False, flags=0, vol_offset=0, mtime_ns=100, age=10.0, mode='clean_window')
        with patch.object(resize, 'probe_exfat_clean_state',
                          return_value=dict(valid_exfat=True, dirty=False, flags=0, vol_offset=0, mtime_ns=100, age=10.5)):
            self.assertTrue(resize.confirm_still_clean(self.image, win))
        with patch.object(resize, 'probe_exfat_clean_state',
                          return_value=dict(valid_exfat=True, dirty=True, flags=2, vol_offset=0, mtime_ns=101, age=0.1)):
            self.assertFalse(resize.confirm_still_clean(self.image, win))


if __name__ == '__main__':
    unittest.main()
