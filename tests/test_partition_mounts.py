"""Verify partition-aware USB management without touching a real loop device."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from test_exfat_partitions import disk_image


REPO = Path(__file__).resolve().parents[1]


class PartitionMountTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image = self.root / "car.img"
        self.enterContext(patch.dict(os.environ, TSF_IMG=str(self.image),
                                     TSF_ARCHIVE=str(self.root / "archive"),
                                     TSF_CACHE=str(self.root / "cache"),
                                     TSF_MNT=str(self.root / "mount"),
                                     TSF_LIVE_STATE=str(self.root / "live-state.json"),
                                     TSF_LIVE_LOG=str(self.root / "live.log"),
                                     TSF_SETTINGS=str(self.root / "settings.json")))
        spec = importlib.util.spec_from_file_location("partition_mount_viewer", REPO / "sentry-viewer.py")
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.LOSETUP = "test-losetup"
        self.viewer.LOOPDEV = "/dev/test-loop"
        self.enterContext(patch.object(self.viewer, "storage_busy", return_value=False))
        self.enterContext(patch.object(self.viewer.os.path, "ismount", return_value=False))
        self.enterContext(patch.object(self.viewer.time, "sleep"))
        self.timer = self.enterContext(patch.object(self.viewer.threading, "Timer"))
        self.locked = False
        self.exported = True
        self.mounting = False
        self.commands = []
        self.failure = None

        def acquire():
            self.locked = True
            return True

        def release():
            self.locked = False

        def bind(enabled):
            self.exported = enabled
            return True

        def run(command, **kwargs):
            self.commands.append(command)
            operation = "mount" if command[0] == "mount" else "detach" if "-d" in command else "losetup"
            if operation == self.failure:
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="fixture failure")
            if self.failure == operation + "-missing":
                raise FileNotFoundError("fixture executable unavailable")
            if operation == "mount":
                self.mounting = True
            return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

        self.enterContext(patch.object(self.viewer, "_acquire_usb_flock", side_effect=acquire))
        self.enterContext(patch.object(self.viewer, "_release_usb_flock", side_effect=release))
        self.enterContext(patch.object(self.viewer, "_gadget_rebind", side_effect=bind))
        self.enterContext(patch.object(self.viewer.subprocess, "run", side_effect=run))

    def write_image(self, layout="mbr", **options):
        content, offset = disk_image(layout, start_lba=4096, **options)
        self.image.write_bytes(content)
        return offset

    def assert_success(self, layout):
        offset = self.write_image(layout)
        original = self.image.read_bytes()
        self.assertTrue(self.viewer.usb_attach()[0])
        self.assertEqual(self.commands[0], ["test-losetup", "-o", str(offset),
                                            "/dev/test-loop", str(self.image)])
        self.assertTrue(self.mounting)
        self.assertTrue(self.viewer.usb_attached)
        self.assertTrue(self.locked, "management must keep its exclusive USB lock")
        self.assertFalse(self.exported, "car must remain detached while Linux mounts the filesystem")
        self.timer.return_value.start.assert_called_once()
        self.assertEqual(self.image.read_bytes(), original)

    def assert_failure_released(self):
        ok, message = self.viewer.usb_attach()
        self.assertFalse(ok)
        self.assertTrue(message)
        self.assertFalse(self.viewer.usb_attached)
        self.assertFalse(self.locked)
        self.assertTrue(self.exported)
        self.timer.return_value.start.assert_not_called()

    def test_bare_volume_mount_uses_zero_byte_offset(self):
        self.assert_success("bare")

    def test_mbr_mount_uses_detected_byte_offset(self):
        self.assert_success("mbr")

    def test_gpt_mount_uses_detected_byte_offset(self):
        self.assert_success("gpt")

    def test_invalid_volume_restores_export_and_releases_lock(self):
        self.image.write_bytes(bytes(1 << 20))
        self.assert_failure_released()
        self.assertEqual(self.commands, [])

    def test_ambiguous_partitions_do_not_create_loop_device(self):
        self.write_image("gpt", second_volume=True)
        self.assert_failure_released()
        self.assertEqual(self.commands, [])

    def test_losetup_failure_restores_export_and_releases_lock(self):
        self.write_image()
        self.failure = "losetup"
        self.assert_failure_released()
        self.assertEqual(len(self.commands), 1)

    def test_mount_failure_detaches_loop_and_restores_export(self):
        self.write_image()
        self.failure = "mount"
        self.assert_failure_released()
        self.assertIn(["test-losetup", "-d", "/dev/test-loop"], self.commands)

    def test_missing_losetup_restores_export_and_releases_lock(self):
        self.write_image()
        self.failure = "losetup-missing"
        self.assert_failure_released()

    def test_missing_mount_detaches_loop_and_restores_export(self):
        self.write_image()
        self.failure = "mount-missing"
        self.assert_failure_released()
        self.assertIn(["test-losetup", "-d", "/dev/test-loop"], self.commands)


if __name__ == "__main__":
    unittest.main()
