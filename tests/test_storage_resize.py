import importlib.util
import os
from pathlib import Path
import shutil
import sys
import tempfile
import types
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
        self.loops = []
        self.commands = []
        self.copied = None
        self.enterContext(patch.object(resize, 'command', side_effect=self.command))

    def command(self, args):
        args = [str(arg) for arg in args]
        self.commands.append(args)
        if args[0] == 'losetup':
            if args[1] == '-f':
                return '/dev/loop' + str(len(self.loops))
            if args[1] == '-d':
                self.loops.remove(args[2])
            else:
                self.loops.append(args[-2])
        elif any(arg.endswith('mkexfat.py') for arg in args):
            with Path(args[-2]).open('wb') as stream:
                stream.write(b'\xebv\x90EXFAT   ')
                stream.truncate(int(args[-1]) * (1 << 30))
        elif args[0] == 'mount' and 'ro' in args:
            source = Path(args[-1])
            (source / 'TeslaCam').mkdir()
            (source / 'TeslaCam/录像.mp4').write_bytes(b'video-sei' * 1000)
        elif args[0] == 'umount':
            folder = Path(args[-1])
            if folder.name == 'target' and (folder / 'TeslaCam/录像.mp4').exists():
                self.copied = (folder / 'TeslaCam/录像.mp4').read_bytes()
            for path in folder.iterdir():
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
        return ''

    def run_resize(self):
        resize.resize(self.image, 1, 1, 'losetup', self.gadget, 'controller',
                      REPO / 'scripts/mkexfat.py', lambda *args: None)

    def test_copy_preserves_video_bytes_and_rebinds_new_image(self):
        self.run_resize()
        self.assertEqual(self.copied, b'video-sei' * 1000)
        self.assertEqual(self.image.stat().st_size, 1 << 30)
        self.assertEqual(self.binding.read_text().strip(), 'controller')
        self.assertEqual(self.lun.read_text().strip(), str(self.image))
        self.assertEqual(self.loops, [])
        self.assertEqual(list(self.root.glob('*.resize-*')), [])

    def test_failed_copy_keeps_old_image_and_restores_usb(self):
        with patch.object(resize, 'copy_verified', side_effect=OSError('copy failed')):
            with self.assertRaisesRegex(OSError, 'copy failed'):
                self.run_resize()
        self.assertEqual(self.image.read_bytes(), b'original-image')
        self.assertEqual(self.binding.read_text().strip(), 'controller')
        self.assertFalse(Path(str(self.image) + '.resize-new').exists())

    def test_failed_publish_keeps_old_image(self):
        with patch.object(resize.os, 'replace', side_effect=OSError('publish failed')):
            with self.assertRaisesRegex(OSError, 'publish failed'):
                self.run_resize()
        self.assertEqual(self.image.read_bytes(), b'original-image')
        self.assertEqual(self.binding.read_text().strip(), 'controller')
        self.assertFalse(Path(str(self.image) + '.resize-backup').exists())

    def test_low_free_space_never_creates_new_image(self):
        with patch.object(resize.shutil, 'disk_usage', return_value=types.SimpleNamespace(free=1)):
            with self.assertRaisesRegex(resize.ResizeError, '剩余空间'):
                self.run_resize()
        self.assertEqual(self.image.read_bytes(), b'original-image')
        self.assertFalse(Path(str(self.image) + '.resize-new').exists())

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

    def test_checksum_failure_does_not_publish(self):
        with patch.object(resize, 'file_hash', return_value=b'bad'):
            with self.assertRaisesRegex(resize.ResizeError, '校验失败'):
                self.run_resize()
        self.assertEqual(self.image.read_bytes(), b'original-image')

    def test_rebind_failure_restores_old_image_after_publish(self):
        original_write = Path.write_text
        failed = False
        def reject_new_export(path, data, *args, **kwargs):
            nonlocal failed
            if path == self.binding and data.strip() == 'controller' and not failed:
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


if __name__ == '__main__':
    unittest.main()
