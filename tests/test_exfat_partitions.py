"""Exercise real exFAT reads through bare, MBR and GPT image layouts."""
import importlib.util
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import uuid
import zlib


REPO = Path(__file__).resolve().parents[1]
BPS = 512
VOLUME_SECTORS = 2048
HEAP_SECTOR = 40
CLUSTER_COUNT = VOLUME_SECTORS - HEAP_SECTOR
FILE_CONTENT = bytes(range(256)) * 2 + b"noncontiguous-tail" * 6
LEAF_CONTENT = b"recording inside TeslaCam"


def rotate_checksum(data, bits, skip=()):
    checksum = 0
    mask = (1 << bits) - 1
    for index, value in enumerate(data):
        if index not in skip:
            checksum = (((checksum << (bits - 1)) | (checksum >> 1)) + value) & mask
    return checksum


def file_entry(name, cluster, size, *, directory=False, contiguous=False):
    encoded = name.encode("utf-16-le")
    parts = (len(encoded) + 29) // 30
    entry = bytearray((2 + parts) * 32)
    entry[0:2] = bytes((0x85, 1 + parts))
    struct.pack_into("<H", entry, 4, 0x10 if directory else 0x20)
    entry[32:36] = bytes((0xC0, 3 if contiguous else 1, 0, len(name)))
    struct.pack_into("<H", entry, 36, rotate_checksum(name.upper().encode("utf-16-le"), 16))
    struct.pack_into("<Q", entry, 40, size)
    struct.pack_into("<I", entry, 52, cluster)
    struct.pack_into("<Q", entry, 56, size)
    for index in range(parts):
        start = (index + 2) * 32
        entry[start] = 0xC1
        fragment = encoded[index * 30:(index + 1) * 30]
        entry[start + 2:start + 2 + len(fragment)] = fragment
    struct.pack_into("<H", entry, 2, rotate_checksum(entry, 16, (2, 3)))
    return entry


def exfat_volume(partition_lba=0, serial=0x11223344):
    """A small filesystem with seven allocated clusters and two readable files."""
    volume = bytearray(VOLUME_SECTORS * BPS)
    volume[:11] = b"\xeb\x76\x90EXFAT   "
    struct.pack_into("<QQIIIIII", volume, 64, partition_lba, VOLUME_SECTORS,
                     24, 16, HEAP_SECTOR, CLUSTER_COUNT, 2, serial)
    struct.pack_into("<HH", volume, 104, 0x0100, 0)
    volume[108:113] = bytes((9, 0, 1, 0x80, 0))
    volume[510:512] = b"\x55\xaa"
    for sector in range(1, 9):
        volume[(sector + 1) * BPS - 4:(sector + 1) * BPS] = b"\x00\x00\x55\xaa"
    checksum = rotate_checksum(volume[:11 * BPS], 32, (106, 107, 112))
    volume[11 * BPS:12 * BPS] = struct.pack("<I", checksum) * (BPS // 4)
    volume[12 * BPS:24 * BPS] = volume[:12 * BPS]
    for cluster in range(9):
        struct.pack_into("<I", volume, 24 * BPS + cluster * 4,
                         7 if cluster == 5 else 0xFFFFFFFF)

    def cluster_offset(cluster):
        return (HEAP_SECTOR + cluster - 2) * BPS

    bitmap = bytearray(32)
    bitmap[0] = 0x81
    struct.pack_into("<I", bitmap, 20, 3)
    struct.pack_into("<Q", bitmap, 24, (CLUSTER_COUNT + 7) // 8)
    volume[cluster_offset(3)] = 0x7F
    upper_table = struct.pack("<HH", 0xFFFF, 97)
    upper_table += struct.pack("<26H", *range(65, 91))
    upper_table += struct.pack("<HH", 0xFFFF, 65536 - 123)
    upper = bytearray(32)
    upper[0] = 0x82
    struct.pack_into("<I", upper, 4, rotate_checksum(upper_table, 32))
    struct.pack_into("<I", upper, 20, 4)
    struct.pack_into("<Q", upper, 24, len(upper_table))
    volume[cluster_offset(4):cluster_offset(4) + len(upper_table)] = upper_table
    root = bitmap + upper + file_entry("clip.mp4", 5, len(FILE_CONTENT))
    root += file_entry("TeslaCam", 6, BPS, directory=True)
    volume[cluster_offset(2):cluster_offset(2) + len(root)] = root
    volume[cluster_offset(5):cluster_offset(5) + BPS] = FILE_CONTENT[:BPS]
    tail = FILE_CONTENT[BPS:]
    volume[cluster_offset(7):cluster_offset(7) + len(tail)] = tail
    child = file_entry("leaf.mp4", 8, len(LEAF_CONTENT), contiguous=True)
    volume[cluster_offset(6):cluster_offset(6) + len(child)] = child
    volume[cluster_offset(8):cluster_offset(8) + len(LEAF_CONTENT)] = LEAF_CONTENT
    return volume


def disk_image(layout="bare", start_lba=2048, second_volume=False):
    if layout == "bare":
        return exfat_volume(), 0
    starts = [start_lba]
    if second_volume:
        starts.append(start_lba + VOLUME_SECTORS)
    data_end = starts[-1] + VOLUME_SECTORS
    sectors = data_end + (33 if layout == "gpt" else 0)
    image = bytearray(sectors * BPS)
    image[510:512] = b"\x55\xaa"
    if layout == "mbr":
        for index, start in enumerate(starts):
            entry = 446 + 16 * index
            image[entry + 4] = 0x07
            struct.pack_into("<II", image, entry + 8, start, VOLUME_SECTORS)
    elif layout == "gpt":
        image[450] = 0xEE
        struct.pack_into("<II", image, 454, 1, sectors - 1)
        entries = bytearray(128 * 128)
        for index, start in enumerate(starts):
            entry = index * 128
            entries[entry:entry + 16] = uuid.UUID("EBD0A0A2-B9E5-4433-87C0-68B6B72699C7").bytes_le
            entries[entry + 16:entry + 32] = uuid.UUID(int=index + 1).bytes_le
            struct.pack_into("<QQQ", entries, entry + 32, start, start + VOLUME_SECTORS - 1, 0)
            label = "TeslaCam".encode("utf-16-le")
            entries[entry + 56:entry + 56 + len(label)] = label
        image[2 * BPS:34 * BPS] = entries
        image[data_end * BPS:(data_end + 32) * BPS] = entries
        for current, other, table_lba in ((1, sectors - 1, 2), (sectors - 1, 1, data_end)):
            header = bytearray(BPS)
            header[:8] = b"EFI PART"
            struct.pack_into("<IIIIQQQQ", header, 8, 0x10000, 92, 0, 0,
                             current, other, 34, data_end - 1)
            header[56:72] = uuid.UUID("00112233-4455-6677-8899-aabbccddeeff").bytes_le
            struct.pack_into("<QIII", header, 72, table_lba, 128, 128, zlib.crc32(entries))
            struct.pack_into("<I", header, 16, zlib.crc32(header[:92]))
            image[current * BPS:(current + 1) * BPS] = header
    else:
        raise ValueError(layout)
    for index, start in enumerate(starts):
        image[start * BPS:(start + VOLUME_SECTORS) * BPS] = exfat_volume(start, 100 + index)
    return image, start_lba * BPS


class ExfatPartitionTest(unittest.TestCase):
    def test_sidecar_update_can_install_missing_volume_module(self):
        app = self.root / 'app'
        stage = self.root / 'stage'
        app.mkdir()
        stage.mkdir()
        payload = (REPO / 'exfat_volume.py').read_bytes()
        with patch.dict(os.environ, TSF_DIR=str(app)), \
                patch.object(self.viewer, 'OTA_SIDECARS', (('exfat_volume.py', 'exfat_volume.py', b'def detect_volume', 2000),)), \
                patch.object(self.viewer, 'OTA_VPU_FILES', ()), \
                patch.object(self.viewer, '_ota_fetch_rel', return_value=(payload, 'https://fixture.invalid')):
            staged, skipped = self.viewer._ota_stage_components('https://fixture.invalid', str(app), str(stage))
        self.assertEqual([item[0] for item in staged], ['exfat_volume.py'])
        self.assertEqual(skipped, 0)
        self.assertEqual(Path(staged[0][1]).read_bytes(), payload)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, TSF_ARCHIVE=str(self.root / "archive"),
                                     TSF_CACHE=str(self.root / "cache"),
                                     TSF_IMG=str(self.root / "disk.img"),
                                     TSF_LIVE_STATE=str(self.root / "live-state.json"),
                                     TSF_LIVE_LOG=str(self.root / "live.log"),
                                     TSF_SETTINGS=str(self.root / "settings.json")))
        if not hasattr(os, "pread"):
            def pread(fd, size, offset):
                if os.name == "nt":
                    import msvcrt
                    msvcrt.setmode(fd, os.O_BINARY)
                position = os.lseek(fd, 0, os.SEEK_CUR)
                try:
                    os.lseek(fd, offset, os.SEEK_SET)
                    return os.read(fd, size)
                finally:
                    os.lseek(fd, position, os.SEEK_SET)
            self.enterContext(patch.object(os, "pread", pread, create=True))
        self.sync = self.load_module("partition_sync", "tesla-live-sync.py")
        self.viewer = self.load_module("partition_viewer", "sentry-viewer.py")

    @staticmethod
    def load_module(name, filename):
        spec = importlib.util.spec_from_file_location(name, REPO / filename)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(module)
        return module

    def write_image(self, layout="bare", **kwargs):
        image, offset = disk_image(layout, **kwargs)
        path = self.root / (layout + ".img")
        path.write_bytes(image)
        return path, offset

    def assert_readers(self, layout, start_lba=2048):
        path, _ = self.write_image(layout, start_lba=start_lba)
        filesystem = self.sync.ExFat.__new__(self.sync.ExFat)
        try:
            self.sync.ExFat.__init__(filesystem, str(path))
            entries = filesystem.list_dir(filesystem.root_cluster)
            self.assertEqual({entry.name for entry in entries}, {"clip.mp4", "TeslaCam"})
            self.assertTrue(all(entry.valid for entry in entries))
            clip = filesystem.find(entries, "clip.mp4")
            self.assertEqual(b"".join(filesystem.read_file(clip)), FILE_CONTENT)
            directory = filesystem.find(entries, "TeslaCam")
            children = filesystem.list_dir(directory.cluster, directory.size)
            self.assertEqual([child.name for child in children], ["leaf.mp4"])
            self.assertEqual(b"".join(filesystem.read_file(children[0])), LEAF_CONTENT)
        finally:
            if hasattr(filesystem, "fd"):
                filesystem.close()
        self.assertEqual(self.viewer._exfat_used(str(path)), 7 * BPS)

    def test_readers_support_bare_exfat(self):
        self.assert_readers("bare")

    def test_readers_support_mbr_at_one_mib(self):
        self.assert_readers("mbr")

    def test_readers_support_mbr_at_two_mib(self):
        self.assert_readers("mbr", start_lba=4096)

    def test_readers_support_gpt_at_one_mib(self):
        self.assert_readers("gpt")

    def test_readers_support_gpt_at_two_mib(self):
        self.assert_readers("gpt", start_lba=4096)

    def test_usage_reads_partition_bitmap_independently(self):
        for layout in ("mbr", "gpt"):
            with self.subTest(layout=layout):
                path, _ = self.write_image(layout)
                self.assertEqual(self.viewer._exfat_used(str(path)), 7 * BPS)

    def test_usage_cache_does_not_survive_same_inode_reformat(self):
        path, _ = self.write_image("bare")
        inode = path.stat().st_ino
        self.assertEqual(self.viewer._exfat_used(str(path)), 7 * BPS)
        image, offset = disk_image("mbr")
        image[offset + (HEAP_SECTOR + 1) * BPS] = 0xFF
        path.write_bytes(image)
        self.assertEqual(path.stat().st_ino, inode)
        self.assertEqual(self.viewer._exfat_used(str(path)), 8 * BPS)

    def detect(self, path):
        from exfat_volume import detect_volume
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        try:
            return detect_volume(fd)
        finally:
            os.close(fd)

    def test_locator_returns_volume_bounds_for_each_layout(self):
        for layout in ("bare", "mbr", "gpt"):
            with self.subTest(layout=layout):
                path, offset = self.write_image(layout)
                geometry = self.detect(path)
                self.assertEqual(geometry["offset"], offset)
                self.assertEqual(geometry["length"], VOLUME_SECTORS * BPS)

    def test_multiple_exfat_partitions_are_ambiguous(self):
        for layout in ("mbr", "gpt"):
            with self.subTest(layout=layout):
                path, _ = self.write_image(layout, second_volume=True)
                with self.assertRaises(ValueError):
                    self.detect(path)

    def test_mbr_partition_outside_image_is_rejected(self):
        image, _ = disk_image("mbr")
        struct.pack_into("<I", image, 458, VOLUME_SECTORS + 1)
        path = self.root / "outside.img"
        path.write_bytes(image)
        with self.assertRaises(ValueError):
            self.detect(path)

    def test_gpt_header_crc_corruption_is_rejected(self):
        image, _ = disk_image("gpt")
        image[BPS + 56] ^= 1
        path = self.root / "bad-header.img"
        path.write_bytes(image)
        with self.assertRaises(ValueError):
            self.detect(path)

    def test_gpt_partition_table_crc_corruption_is_rejected(self):
        image, _ = disk_image("gpt")
        image[2 * BPS + 56] ^= 1
        path = self.root / "bad-table.img"
        path.write_bytes(image)
        with self.assertRaises(ValueError):
            self.detect(path)

    def test_corrupted_exfat_boot_checksum_is_rejected(self):
        path, offset = self.write_image("mbr")
        with path.open("r+b") as stream:
            stream.seek(offset + 120)
            stream.write(b"\x01")
        with self.assertRaises(ValueError):
            self.detect(path)

    def test_exfat_volume_cannot_exceed_partition(self):
        image, _ = disk_image("mbr")
        struct.pack_into("<I", image, 458, VOLUME_SECTORS - 1)
        path = self.root / "short-partition.img"
        path.write_bytes(image)
        with self.assertRaises(ValueError):
            self.detect(path)

    def test_unformatted_image_is_rejected(self):
        path = self.root / "empty.img"
        path.write_bytes(bytes(VOLUME_SECTORS * BPS))
        with self.assertRaises(ValueError):
            self.detect(path)

    def test_mount_offset_cli_reports_bytes_without_changing_image(self):
        for layout in ("bare", "mbr", "gpt"):
            with self.subTest(layout=layout):
                path, offset = self.write_image(layout, start_lba=4096)
                before = path.read_bytes()
                result = subprocess.run([sys.executable, "-B", str(REPO / "exfat_volume.py"),
                                         "--offset", str(path)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), str(offset))
                self.assertEqual(path.read_bytes(), before)

    def new_monitor(self, path):
        monitor = self.sync.VolumeMonitor(str(path))
        self.addCleanup(monitor.close)
        clock = self.enterContext(patch.object(self.sync.time, "monotonic", return_value=0))
        return monitor, clock

    def test_monitor_waits_for_stable_volume_before_exposing_files(self):
        path, _ = self.write_image("mbr")
        monitor, clock = self.new_monitor(path)
        state = {}
        self.assertIsNone(monitor.poll(state)[0])
        clock.return_value = 1
        self.assertIsNone(monitor.poll(state)[0])
        clock.return_value = 3
        filesystem, _ = monitor.poll(state)
        self.assertIsNotNone(filesystem)
        self.assertEqual(filesystem.find(filesystem.list_dir(filesystem.root_cluster), "clip.mp4").size,
                         len(FILE_CONTENT))

    def test_monitor_reopens_same_inode_after_reformat_and_preserves_archive_history(self):
        path, _ = self.write_image("bare")
        monitor, clock = self.new_monitor(path)
        state = {}
        monitor.poll(state)
        clock.return_value = 3
        before, _ = monitor.poll(state)
        self.assertIsNotNone(before)
        old_identity = state["__volume__"]
        state.update({"__pending__": {"old.mp4": [1, 2, 3]},
                      "__failures__": {"failed.mp4": [4, 5, 6]},
                      "SentryClips/archived.mp4": {"size": 123}})
        inode = path.stat().st_ino
        image, _ = disk_image("gpt", start_lba=4096)
        path.write_bytes(image)
        self.assertEqual(path.stat().st_ino, inode)
        clock.return_value = 4
        self.assertIsNone(monitor.poll(state)[0])
        clock.return_value = 7
        after, changed = monitor.poll(state)
        self.assertIsNotNone(after)
        self.assertTrue(changed)
        self.assertNotEqual(state["__volume__"], old_identity)
        self.assertFalse(state.get("__pending__"))
        self.assertFalse(state.get("__failures__"))
        self.assertEqual(state["SentryClips/archived.mp4"], {"size": 123})
        entry = after.find(after.list_dir(after.root_cluster), "clip.mp4")
        self.assertEqual(b"".join(after.read_file(entry)), FILE_CONTENT)

    def test_monitor_releases_old_volume_during_bad_header_and_recovers(self):
        path, offset = self.write_image("mbr")
        original = path.read_bytes()
        monitor, clock = self.new_monitor(path)
        state = {}
        monitor.poll(state)
        clock.return_value = 3
        filesystem, _ = monitor.poll(state)
        descriptor = filesystem.fd
        with path.open("r+b") as stream:
            stream.seek(offset)
            stream.write(bytes(512))
        clock.return_value = 4
        with self.assertRaises(ValueError):
            monitor.poll(state)
        with self.assertRaises(OSError):
            os.fstat(descriptor)
        path.write_bytes(original)
        clock.return_value = 5
        self.assertIsNone(monitor.poll(state)[0])
        clock.return_value = 8
        recovered, _ = monitor.poll(state)
        self.assertIsNotNone(recovered)
        self.assertEqual(recovered.find(recovered.list_dir(recovered.root_cluster), "TeslaCam").name,
                         "TeslaCam")

    def test_normal_dirty_and_used_percentage_changes_keep_current_volume(self):
        path, offset = self.write_image("mbr")
        monitor, clock = self.new_monitor(path)
        state = {}
        monitor.poll(state)
        clock.return_value = 3
        filesystem, _ = monitor.poll(state)
        identity = state["__volume__"]
        state["__pending__"] = {"writing.mp4": [1, 2, 3]}
        with path.open("r+b") as stream:
            stream.seek(offset + 106)
            stream.write(struct.pack("<H", 2))
            stream.seek(offset + 112)
            stream.write(b"\x20")
        clock.return_value = 4
        current, changed = monitor.poll(state)
        self.assertIs(current, filesystem)
        self.assertFalse(changed)
        self.assertEqual(state["__volume__"], identity)
        self.assertEqual(state["__pending__"], {"writing.mp4": [1, 2, 3]})

    def test_copy_cannot_publish_file_if_volume_is_reformatted_during_read(self):
        path, _ = self.write_image("mbr")
        filesystem = self.sync.ExFat(str(path))
        self.addCleanup(filesystem.close)
        entry = filesystem.find(filesystem.list_dir(filesystem.root_cluster), "clip.mp4")
        original_reader = filesystem.read_file
        destination = self.root / "archive" / "clip.mp4"
        destination.parent.mkdir()
        destination.write_bytes(b"existing archive must survive")

        def reformat_during_copy(item, limit=None):
            for index, chunk in enumerate(original_reader(item, limit)):
                yield chunk
                if index == 0:
                    with path.open("r+b") as image:
                        image.seek(2048 * BPS)
                        image.write(exfat_volume(2048, serial=0x55667788)[:24 * BPS])

        with patch.object(filesystem, "read_file", side_effect=reformat_during_copy):
            with self.assertRaises(ValueError):
                self.sync.copy_entry(filesystem, entry, str(destination))
        self.assertEqual(destination.read_bytes(), b"existing archive must survive")
        self.assertFalse(Path(str(destination) + ".part").exists())

    def test_copy_cannot_publish_file_if_boot_header_disappears_during_read(self):
        path, offset = self.write_image("gpt")
        filesystem = self.sync.ExFat(str(path))
        self.addCleanup(filesystem.close)
        entry = filesystem.find(filesystem.list_dir(filesystem.root_cluster), "clip.mp4")
        original_reader = filesystem.read_file
        destination = self.root / "archive" / "new.mp4"

        def invalidate_during_copy(item, limit=None):
            for index, chunk in enumerate(original_reader(item, limit)):
                yield chunk
                if index == 0:
                    with path.open("r+b") as image:
                        image.seek(offset)
                        image.write(bytes(BPS))

        with patch.object(filesystem, "read_file", side_effect=invalidate_during_copy):
            with self.assertRaises(ValueError):
                self.sync.copy_entry(filesystem, entry, str(destination))
        self.assertFalse(destination.exists())
        self.assertFalse(Path(str(destination) + ".part").exists())


if __name__ == "__main__":
    unittest.main()
