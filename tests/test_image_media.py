"""Unit and integration tests for Mode B zero-copy exFAT direct media reads."""
import http.client
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
import urllib.parse
import zipfile


REPO = Path(__file__).resolve().parents[1]
BPS = 512
VOLUME_SECTORS = 4096
HEAP_SECTOR = 64
CLUSTER_COUNT = VOLUME_SECTORS - HEAP_SECTOR


def rotate_checksum(data, bits, skip=()):
    checksum = 0
    mask = (1 << bits) - 1
    for index, value in enumerate(data):
        if index not in skip:
            checksum = (((checksum << (bits - 1)) | (checksum >> 1)) + value) & mask
    return checksum


def encode_dos_time(year=2026, month=11, day=26, hour=9, minute=30, sec=10):
    return (((year - 1980) & 0x7F) << 25) | (month << 21) | (day << 16) | (hour << 11) | (minute << 5) | (sec // 2)


def _box(kind, payload):
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def _pb_varint(val):
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _tesla_sei_nal(seq, gear, speed_mps=None):
    # protobuf: field 1 (version)=1, field 2 (gear)=gear, field 3 (frame_seq)=seq, field 4 (vehicle_speed_mps, float)
    pb = b"\x08\x01"
    if gear:
        pb += b"\x10" + _pb_varint(gear)
    pb += b"\x18" + _pb_varint(seq)
    if speed_mps is None and gear in (1, 2):
        speed_mps = 10.0  # 36 km/h so D/R driving fixtures are distinct from stationary D-Hold
    if speed_mps is not None:
        pb += b"\x25" + struct.pack("<f", float(speed_mps))
    # NAL header type 6 (0x06), SEI payload header, magic 0x42 0x42 0x69 + pb + trailing 0x80
    return bytes((0x06, 0x05, len(pb) + 4, 0x42, 0x42, 0x69)) + pb + b"\x80"


def build_synthetic_mp4(duration_sec=60, gear=None, include_moov=True, pad_bytes=0):
    """Build a minimal valid MP4 with ftyp, mdat (optional Tesla SEI samples), and moov."""
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomavc1")
    samples = []
    sample_count = 10
    for i in range(sample_count):
        if gear is not None:
            nal = _tesla_sei_nal(100 + i, gear)
            sample = struct.pack(">I", len(nal)) + nal
        else:
            sample = struct.pack(">I", 8) + b"\x65" + bytes((i,)) * 7
        samples.append(sample)
    mdat_payload = b"".join(samples) + (b"\x00" * pad_bytes)
    mdat = _box(b"mdat", mdat_payload)
    if not include_moov:
        return ftyp + mdat

    data_start = len(ftyp) + 8  # right after mdat header
    mvhd_payload = bytearray(100)
    mvhd_payload[0] = 0
    struct.pack_into(">II", mvhd_payload, 12, 1000, int(duration_sec * 1000))
    mvhd = _box(b"mvhd", bytes(mvhd_payload))

    mdhd_payload = bytearray(24)
    mdhd_payload[0] = 0
    struct.pack_into(">II", mdhd_payload, 12, 1000, int(duration_sec * 1000))
    mdhd = _box(b"mdhd", bytes(mdhd_payload))

    avcc = _box(b"avcC", b"\x01\x64\x00\x1f\xff\xe1\x00\x00")
    stsd_entry = b"\x00" * 78 + avcc
    stsd = _box(b"stsd", struct.pack(">II", 0, 1) + _box(b"avc1", stsd_entry))
    stts = _box(b"stts", struct.pack(">IIII", 0, 1, sample_count, int(duration_sec * 1000 // sample_count)))
    stsc = _box(b"stsc", struct.pack(">IIIII", 0, 1, 1, sample_count, 1))
    stsz = _box(b"stsz", struct.pack(">III", 0, 0, sample_count) + struct.pack(">%dI" % sample_count, *[len(s) for s in samples]))
    stco = _box(b"stco", struct.pack(">III", 0, 1, data_start))
    stbl = _box(b"stbl", stsd + stts + stsc + stsz + stco)
    minf = _box(b"minf", stbl)
    mdia = _box(b"mdia", mdhd + minf)
    trak = _box(b"trak", mdia)
    moov = _box(b"moov", mvhd + trak)
    return ftyp + mdat + moov


class ExFatBuilder:
    """Builds a real exFAT volume (bare or MBR) with contiguous and fragmented files."""

    def __init__(self, partition_lba=0, serial=0x26025001):
        self.partition_lba = partition_lba
        self.serial = serial
        self.volume = bytearray(VOLUME_SECTORS * BPS)
        self.next_cluster = 5  # 2=root, 3=bitmap, 4=upcase
        self.fat = {}
        self.allocated = {2, 3, 4}

    def _cluster_offset(self, c):
        return (HEAP_SECTOR + c - 2) * BPS

    def _alloc_contiguous(self, count):
        first = self.next_cluster
        self.next_cluster += count
        for c in range(first, first + count):
            self.allocated.add(c)
            self.fat[c] = 0xFFFFFFFF if c == first + count - 1 else c + 1
        return first

    def _alloc_fragmented(self, count):
        # Allocate non-adjacent clusters by inserting a 1-cluster gap between chunks.
        clusters = []
        for idx in range(count):
            c = self.next_cluster
            self.next_cluster += 2 if idx < count - 1 else 1
            clusters.append(c)
            self.allocated.add(c)
        for i, c in enumerate(clusters):
            self.fat[c] = 0xFFFFFFFF if i == len(clusters) - 1 else clusters[i + 1]
        return clusters

    def write_file_data(self, data, fragmented=False):
        count = max(1, (len(data) + BPS - 1) // BPS)
        if fragmented and count > 1:
            clusters = self._alloc_fragmented(count)
            for idx, c in enumerate(clusters):
                chunk = data[idx * BPS:(idx + 1) * BPS]
                off = self._cluster_offset(c)
                self.volume[off:off + len(chunk)] = chunk
            return clusters[0], False
        first = self._alloc_contiguous(count)
        for idx in range(count):
            chunk = data[idx * BPS:(idx + 1) * BPS]
            off = self._cluster_offset(first + idx)
            self.volume[off:off + len(chunk)] = chunk
        return first, True

    @staticmethod
    def _dir_entry(name, cluster, size, *, directory=False, contiguous=True, vdl=None, mtime_dos=None):
        if vdl is None:
            vdl = size
        if mtime_dos is None:
            mtime_dos = encode_dos_time()
        encoded = name.encode("utf-16-le")
        parts = (len(encoded) + 29) // 30
        entry = bytearray((2 + parts) * 32)
        entry[0:2] = bytes((0x85, 1 + parts))
        struct.pack_into("<H", entry, 4, 0x10 if directory else 0x20)
        struct.pack_into("<I", entry, 12, mtime_dos)
        entry[32:36] = bytes((0xC0, 3 if contiguous else 1, 0, len(name)))
        struct.pack_into("<H", entry, 36, rotate_checksum(name.upper().encode("utf-16-le"), 16))
        struct.pack_into("<Q", entry, 40, vdl)
        struct.pack_into("<I", entry, 52, cluster)
        struct.pack_into("<Q", entry, 56, size)
        for index in range(parts):
            start = (index + 2) * 32
            entry[start] = 0xC1
            fragment = encoded[index * 30:(index + 1) * 30]
            entry[start + 2:start + 2 + len(fragment)] = fragment
        struct.pack_into("<H", entry, 2, rotate_checksum(entry, 16, (2, 3)))
        return bytes(entry)

    def write_dir(self, items):
        """items: list of (name, cluster, size, is_dir, contiguous, vdl, mtime_dos)."""
        blob = b"".join(
            self._dir_entry(n, cl, sz, directory=is_d, contiguous=nfc, vdl=vdl, mtime_dos=mt)
            for n, cl, sz, is_d, nfc, vdl, mt in items
        )
        first, contiguous = self.write_file_data(blob, fragmented=False)
        size = max(BPS, ((len(blob) + BPS - 1) // BPS) * BPS)
        return first, size, contiguous

    def finalize(self, root_items, layout="bare", start_lba=2048):
        part_lba = start_lba if layout == "mbr" else 0
        vol = self.volume
        vol[:11] = b"\xeb\x76\x90EXFAT   "
        struct.pack_into("<QQIIIIII", vol, 64, part_lba, VOLUME_SECTORS,
                         24, 40, HEAP_SECTOR, CLUSTER_COUNT, 2, self.serial)
        struct.pack_into("<HH", vol, 104, 0x0100, 0)
        vol[108:113] = bytes((9, 0, 1, 0x80, 0))
        vol[510:512] = b"\x55\xaa"
        for sector in range(1, 9):
            vol[(sector + 1) * BPS - 4:(sector + 1) * BPS] = b"\x00\x00\x55\xaa"
        checksum = rotate_checksum(vol[:11 * BPS], 32, (106, 107, 112))
        vol[11 * BPS:12 * BPS] = struct.pack("<I", checksum) * (BPS // 4)
        vol[12 * BPS:24 * BPS] = vol[:12 * BPS]

        # FAT entries for reserved clusters + allocated chains
        self.fat.setdefault(0, 0xFFFFFFF8)
        self.fat.setdefault(1, 0xFFFFFFFF)
        for c in (2, 3, 4):
            self.fat[c] = 0xFFFFFFFF
        for c, nxt in self.fat.items():
            struct.pack_into("<I", vol, 24 * BPS + c * 4, nxt)

        # Allocation bitmap at cluster 3
        bm_len = (CLUSTER_COUNT + 7) // 8
        bm = bytearray(BPS)
        for c in self.allocated:
            if c >= 2 and (c - 2) // 8 < len(bm):
                bm[(c - 2) // 8] |= 1 << ((c - 2) % 8)
        vol[self._cluster_offset(3):self._cluster_offset(3) + len(bm)] = bm

        # Upcase table at cluster 4
        upper_table = struct.pack("<HH", 0xFFFF, 97) + struct.pack("<26H", *range(65, 91))
        vol[self._cluster_offset(4):self._cluster_offset(4) + len(upper_table)] = upper_table

        bitmap_e = bytearray(32)
        bitmap_e[0] = 0x81
        struct.pack_into("<I", bitmap_e, 20, 3)
        struct.pack_into("<Q", bitmap_e, 24, bm_len)

        upper_e = bytearray(32)
        upper_e[0] = 0x82
        struct.pack_into("<I", upper_e, 4, rotate_checksum(upper_table, 32))
        struct.pack_into("<I", upper_e, 20, 4)
        struct.pack_into("<Q", upper_e, 24, len(upper_table))

        root_blob = bytes(bitmap_e) + bytes(upper_e) + b"".join(
            self._dir_entry(n, cl, sz, directory=is_d, contiguous=nfc, vdl=vdl, mtime_dos=mt)
            for n, cl, sz, is_d, nfc, vdl, mt in root_items
        )
        vol[self._cluster_offset(2):self._cluster_offset(2) + len(root_blob)] = root_blob

        if layout == "bare":
            return bytes(vol)
        if layout == "mbr":
            total_sectors = start_lba + VOLUME_SECTORS
            img = bytearray(total_sectors * BPS)
            img[510:512] = b"\x55\xaa"
            img[446 + 4] = 0x07
            struct.pack_into("<II", img, 446 + 8, start_lba, VOLUME_SECTORS)
            img[start_lba * BPS:(start_lba + VOLUME_SECTORS) * BPS] = vol
            return bytes(img)
        raise ValueError(layout)


def make_teslacam_image(path, layout="mbr", serial=0x26025001, extra_recent=None):
    """Create a realistic TeslaCam exFAT image with contiguous, fragmented, incomplete, and Sentry files."""
    b = ExFatBuilder(serial=serial)
    cams = ("front", "back", "left_repeater", "right_repeater")
    payloads = {}

    # 1. RecentClips:
    #    - 2026-11-26_09-00-00: driving clip (gear=D), left_repeater is FRAGMENTED (runs > 1)
    #    - 2026-11-26_09-10-00: parked clip (gear=P, >DRIVE_MAX_GAP after drive), contiguous
    #    - 2026-11-26_09-02-00-front.mp4: incomplete (vdl < size) -> must be ignored
    #    - 2026-11-26_09-03-00-front.mp4: missing moov -> must be ignored
    recent_items = []
    for ts, gear, pad in (
        ("2026-11-26_09-00-00", 1, 900),
        ("2026-11-26_09-10-00", 0, 200),
    ):
        for cam in cams:
            fname = "%s-%s.mp4" % (ts, cam)
            frag = (ts == "2026-11-26_09-00-00" and cam == "left_repeater")
            data = build_synthetic_mp4(duration_sec=60, gear=gear, include_moov=True, pad_bytes=pad)
            cl, nfc = b.write_file_data(data, fragmented=frag)
            recent_items.append((fname, cl, len(data), False, nfc, len(data), encode_dos_time()))
            payloads[("RecentClips", ts, fname)] = data

    for extra_ts in (extra_recent or ()):
        for cam in cams:
            fname = "%s-%s.mp4" % (extra_ts, cam)
            data = build_synthetic_mp4(duration_sec=60, gear=1, include_moov=True, pad_bytes=120)
            cl, nfc = b.write_file_data(data, fragmented=False)
            recent_items.append((fname, cl, len(data), False, nfc, len(data), encode_dos_time(minute=45)))
            payloads[("RecentClips", extra_ts, fname)] = data

    # Incomplete vdl < size
    inc1 = build_synthetic_mp4(duration_sec=60, gear=1, include_moov=True)
    cl, nfc = b.write_file_data(inc1, fragmented=False)
    recent_items.append(("2026-11-26_09-02-00-front.mp4", cl, len(inc1), False, nfc, len(inc1) - 16, encode_dos_time()))

    # Missing moov
    inc2 = build_synthetic_mp4(duration_sec=60, gear=1, include_moov=False)
    cl, nfc = b.write_file_data(inc2, fragmented=False)
    recent_items.append(("2026-11-26_09-03-00-front.mp4", cl, len(inc2), False, nfc, len(inc2), encode_dos_time()))

    recent_cl, recent_sz, recent_nfc = b.write_dir(recent_items)

    # 2. SentryClips: 2026-11-26_08-30-00 with event.json + front (fragmented) + back (contiguous)
    ev_name = "2026-11-26_08-30-00"
    meta_bytes = json.dumps({"city": "Shanghai", "reason": "sentry_aware_object_detection", "camera": "0"}).encode()
    m_cl, m_nfc = b.write_file_data(meta_bytes, fragmented=False)
    s_front = build_synthetic_mp4(duration_sec=55, gear=0, include_moov=True, pad_bytes=800)
    sf_cl, sf_nfc = b.write_file_data(s_front, fragmented=True)
    s_back = build_synthetic_mp4(duration_sec=55, gear=0, include_moov=True, pad_bytes=100)
    sb_cl, sb_nfc = b.write_file_data(s_back, fragmented=False)
    payloads[("SentryClips", ev_name, "2026-11-26_08-30-00-front.mp4")] = s_front
    payloads[("SentryClips", ev_name, "2026-11-26_08-30-00-back.mp4")] = s_back
    payloads[("SentryClips", ev_name, "event.json")] = meta_bytes

    ev_cl, ev_sz, ev_nfc = b.write_dir([
        ("event.json", m_cl, len(meta_bytes), False, m_nfc, len(meta_bytes), encode_dos_time()),
        ("2026-11-26_08-30-00-front.mp4", sf_cl, len(s_front), False, sf_nfc, len(s_front), encode_dos_time()),
        ("2026-11-26_08-30-00-back.mp4", sb_cl, len(s_back), False, sb_nfc, len(s_back), encode_dos_time()),
    ])
    sentry_cl, sentry_sz, sentry_nfc = b.write_dir([
        (ev_name, ev_cl, ev_sz, True, ev_nfc, ev_sz, encode_dos_time()),
    ])

    cam_cl, cam_sz, cam_nfc = b.write_dir([
        ("RecentClips", recent_cl, recent_sz, True, recent_nfc, recent_sz, encode_dos_time()),
        ("SentryClips", sentry_cl, sentry_sz, True, sentry_nfc, sentry_sz, encode_dos_time()),
    ])
    raw = b.finalize([
        ("TeslaCam", cam_cl, cam_sz, True, cam_nfc, cam_sz, encode_dos_time()),
    ], layout=layout)
    Path(path).write_bytes(raw)
    return payloads


class ImageMediaTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.img_path = self.root / "teslacam.img"
        self.archive = self.root / "archive"
        self.cache = self.root / "cache"
        self.archive.mkdir()
        self.cache.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "TSF_ARCHIVE": str(self.archive),
            "TSF_CACHE": str(self.cache),
            "TSF_IMG": str(self.img_path),
            "TSF_USB_LOCK": str(self.root / "usb.lock"),
            "TSF_LIVE_STATE": str(self.root / "live-state.json"),
            "TSF_LIVE_LOG": str(self.root / "live.log"),
            "TSF_SETTINGS": str(self.root / "settings.json"),
            "TSF_AUTH_FILE": str(self.root / "no-auth.conf"),
            "TSF_FREE_MIN_MB": "0",
            "TSF_ARCHIVE_RECENT": "0",
        }))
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
        if str(REPO) not in sys.path:
            sys.path.insert(0, str(REPO))
        self.image_media = self.load_module("test_image_media_mod", "image_media.py")
        self.viewer = self.load_module("test_viewer_mod", "sentry-viewer.py")
        self.sync = self.load_module("test_sync_mod", "tesla-live-sync.py")

    @staticmethod
    def load_module(name, filename):
        spec = importlib.util.spec_from_file_location(name, REPO / filename)
        module = importlib.util.module_from_spec(spec)
        fake_fcntl = types.SimpleNamespace(
            LOCK_SH=1, LOCK_EX=2, LOCK_NB=4, LOCK_UN=8,
            flock=lambda fd, op: None,
        )
        with patch.dict(sys.modules, {"fcntl": fake_fcntl} if os.name == "nt" else {}):
            spec.loader.exec_module(module)
        return module

    def start_server(self):
        srv = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, srv.server_address[1]

    def test_index_reads_bare_and_mbr_contiguous_and_fragmented_and_skips_incomplete(self):
        for layout in ("bare", "mbr"):
            with self.subTest(layout=layout):
                payloads = make_teslacam_image(self.img_path, layout=layout)
                idx = self.image_media.ImageIndex(lambda: str(self.img_path))
                recent = idx.list_category("RecentClips")
                self.assertEqual(set(recent.keys()), {"2026-11-26_09-00-00", "2026-11-26_09-10-00"})
                self.assertNotIn("2026-11-26_09-02-00", recent)
                self.assertNotIn("2026-11-26_09-03-00", recent)

                frag_entry = idx.get_file("RecentClips", "2026-11-26_09-00-00", "2026-11-26_09-00-00-left_repeater.mp4")
                contig_entry = idx.get_file("RecentClips", "2026-11-26_09-00-00", "2026-11-26_09-00-00-front.mp4")
                self.assertIsNotNone(frag_entry)
                self.assertIsNotNone(contig_entry)
                self.assertFalse(frag_entry.is_contiguous)
                self.assertGreater(len(frag_entry.extents), 1)
                self.assertIsNone(frag_entry.subfile_uri())
                self.assertTrue(contig_entry.is_contiguous)
                self.assertTrue(contig_entry.subfile_uri().startswith("subfile,,start,"))
                self.assertAlmostEqual(frag_entry.duration, 60.0, places=2)

                expected_frag = payloads[("RecentClips", "2026-11-26_09-00-00", "2026-11-26_09-00-00-left_repeater.mp4")]
                with self.image_media.ImageStream(frag_entry) as st:
                    self.assertEqual(st.read(), expected_frag)
                    st.seek(500)
                    self.assertEqual(st.tell(), 500)
                    self.assertEqual(st.read(120), expected_frag[500:620])
                    st.seek(-32, os.SEEK_END)
                    self.assertEqual(st.read(), expected_frag[-32:])

                sentry = idx.list_category("SentryClips")
                self.assertEqual(sentry["2026-11-26_08-30-00"]["meta"]["city"], "Shanghai")

    def test_reformat_and_busy_invalidate_entry(self):
        make_teslacam_image(self.img_path, layout="mbr", serial=0x11111111)
        busy = [False]
        idx = self.image_media.ImageIndex(lambda: str(self.img_path), busy_fn=lambda: busy[0])
        entry = idx.get_file("RecentClips", "2026-11-26_09-00-00", "2026-11-26_09-00-00-front.mp4")
        self.assertTrue(idx.verify_entry(entry))

        busy[0] = True
        self.assertFalse(idx.verify_entry(entry))
        self.assertEqual(idx.list_category("RecentClips"), {})
        busy[0] = False
        idx.invalidate()
        entry = idx.get_file("RecentClips", "2026-11-26_09-00-00", "2026-11-26_09-00-00-front.mp4")
        self.assertTrue(idx.verify_entry(entry))

        # Reformat in place with a different serial -> old entry must fail verify_entry & copy_to_file
        make_teslacam_image(self.img_path, layout="mbr", serial=0x22222222)
        self.assertFalse(idx.verify_entry(entry))
        with self.assertRaises(FileNotFoundError):
            idx.copy_to_file(entry, str(self.root / "should-not-exist.mp4"))
        self.assertFalse((self.root / "should-not-exist.mp4").exists())

    def test_http_direct_media_range_internal_img_dl_zip_and_telemetry(self):
        payloads = make_teslacam_image(self.img_path, layout="mbr")
        self.viewer.IMAGE_INDEX.invalidate()
        _srv, port = self.start_server()

        # 1. list_events and live_latest work with zero archive RecentClips and expose source tags
        events = self.viewer.list_events(durations=True)
        self.assertEqual([e["name"] for e in events["RecentClips"]], ["2026-11-26_09-10-00", "2026-11-26_09-00-00"])
        self.assertTrue(all(v["source"] == "image" for v in events["RecentClips"][0]["videos"]))
        self.assertEqual(events["SentryClips"][0]["meta"]["city"], "Shanghai")
        folder, _newest, clips, _oldest, cams = self.viewer.live_latest()
        self.assertEqual(folder, "2026-11-26_09-10-00")
        self.assertEqual(len(clips), 2)
        self.assertEqual(set(cams), {"front", "back", "left_repeater", "right_repeater"})
        self.assertTrue(all(v["source"] == "image" for v in clips[0]["videos"]))

        # Also plant one archived Sentry file to verify X-TSF-Source: archive vs image
        arc_sentry = self.archive / "SentryClips" / "2026-11-26_08-30-00" / "2026-11-26_08-30-00-back.mp4"
        arc_sentry.parent.mkdir(parents=True, exist_ok=True)
        arc_sentry.write_bytes(payloads[("SentryClips", "2026-11-26_08-30-00", "2026-11-26_08-30-00-back.mp4")])
        mixed_ev = self.viewer.list_events("SentryClips")["SentryClips"][0]["videos"]
        by_f = {v["f"]: v["source"] for v in mixed_ev}
        self.assertEqual(by_f["2026-11-26_08-30-00-back.mp4"], "archive")
        self.assertEqual(by_f["2026-11-26_08-30-00-front.mp4"], "image")

        # 2. /media HEAD + full GET + mid Range + suffix Range on FRAGMENTED file + X-TSF-Source
        frag_name = "2026-11-26_09-00-00-left_repeater.mp4"
        expected = payloads[("RecentClips", "2026-11-26_09-00-00", frag_name)]
        url = "/media/RecentClips/2026-11-26_09-00-00/" + frag_name
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("HEAD", url)
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(int(r.getheader("Content-Length")), len(expected))
            self.assertEqual(r.getheader("X-TSF-Source"), "image")

            conn.request("HEAD", "/media/SentryClips/2026-11-26_08-30-00/2026-11-26_08-30-00-back.mp4")
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.getheader("X-TSF-Source"), "archive")

            conn.request("GET", url)
            r = conn.getresponse()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.getheader("X-TSF-Source"), "image")
            served = r.read()
            self.assertEqual(len(served), len(expected))
            if r.getheader("X-TSF-FastStart") == "1":
                # /media/ transparently reorders mdat-before-moov MP4s to faststart (moov before mdat)
                self.assertLess(served.index(b"moov"), served.index(b"mdat"))
            else:
                self.assertEqual(served, expected)

            conn.request("GET", url, headers={"Range": "bytes=480-619"})
            r = conn.getresponse()
            self.assertEqual(r.status, 206)
            self.assertEqual(r.getheader("X-TSF-Source"), "image")
            self.assertEqual(r.getheader("Content-Range"), "bytes 480-619/%d" % len(expected))
            self.assertEqual(r.read(), served[480:620])

            conn.request("GET", url, headers={"Range": "bytes=-40"})
            r = conn.getresponse()
            self.assertEqual(r.status, 206)
            self.assertEqual(r.read(), served[-40:])

            # Preview playlist also carries X-TSF-Source: image
            conn.request("GET", "/api/playback-preview/index.m3u8?" + urllib.parse.urlencode({"file": url, "q": "480p"}))
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.getheader("X-TSF-Source"), "image")

            # 3. /internal/img token security + Range streaming for fragmented file
            frag_entry = self.viewer.IMAGE_INDEX.get_file("RecentClips", "2026-11-26_09-00-00", frag_name)
            ff_uri = self.viewer.ffmpeg_input_for(frag_entry)
            self.assertTrue(ff_uri.startswith("http://127.0.0.1:%d/internal/img?" % port))
            parsed = urllib.parse.urlsplit(ff_uri)
            conn.request("GET", parsed.path + "?" + parsed.query, headers={"Range": "bytes=400-799"})
            r = conn.getresponse()
            self.assertEqual(r.status, 206)
            self.assertEqual(r.read(), expected[400:800])

            # Bad token rejected with 403
            bad_q = urllib.parse.urlencode({"cat": "RecentClips", "ev": "2026-11-26_09-00-00", "f": frag_name, "tok": "wrong"})
            conn.request("GET", "/internal/img?" + bad_q)
            r = conn.getresponse()
            r.read()
            self.assertEqual(r.status, 403)

            # Non-loopback peer rejected with 403 even with valid token
            sent_status = []
            dummy = self.viewer.Handler.__new__(self.viewer.Handler)
            dummy.client_address = ("192.168.1.99", 54321)
            dummy.path = parsed.path + "?" + parsed.query
            dummy._send = lambda code, body, ctype="text/plain": sent_status.append(code)
            dummy._serve_internal_img(head_only=False)
            self.assertEqual(sent_status, [403])

            # 4. /dl download direct from image
            conn.request("GET", "/dl?path=" + urllib.parse.quote("/archive/RecentClips/2026-11-26_09-00-00/" + frag_name))
            r = conn.getresponse()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.getheader("X-TSF-Source"), "image")
            self.assertEqual(r.read(), expected)

            # 5. /api/export zip direct from image (includes fragmented mp4 + event.json)
            conn.request("GET", "/api/export/SentryClips/2026-11-26_08-30-00/")
            r = conn.getresponse()
            self.assertEqual(r.status, 200)
            zdata = r.read()
            with zipfile.ZipFile(io.BytesIO(zdata), "r") as zf:
                names = set(zf.namelist())
                self.assertIn("2026-11-26_08-30-00/2026-11-26_08-30-00-front.mp4", names)
                self.assertIn("2026-11-26_08-30-00/event.json", names)
                self.assertEqual(
                    zf.read("2026-11-26_08-30-00/2026-11-26_08-30-00-front.mp4"),
                    payloads[("SentryClips", "2026-11-26_08-30-00", "2026-11-26_08-30-00-front.mp4")],
                )

            # 6. /api/telemetry zero-copy from image
            conn.request("GET", "/api/telemetry?path=" + urllib.parse.quote(
                "/archive/RecentClips/2026-11-26_09-00-00/2026-11-26_09-00-00-front.mp4"))
            r = conn.getresponse()
            self.assertEqual(r.status, 200)
            tel = json.loads(r.read().decode())
            self.assertTrue(tel["ok"])
            self.assertEqual(tel["frames"][0][1], "D")
        finally:
            conn.close()

    def test_drive_archive_extracts_only_driving_clips_from_image_and_roll_recent_cleans_legacy(self):
        payloads = make_teslacam_image(self.img_path, layout="mbr")
        self.viewer.IMAGE_INDEX.invalidate()

        # Also plant a legacy archived RecentClips folder (>60 min older than 09:01)
        legacy = self.archive / "RecentClips" / "2026-11-26_07-00-00"
        legacy.mkdir(parents=True)
        (legacy / "2026-11-26_07-00-00-front.mp4").write_bytes(b"legacy")

        drive = self.viewer.DriveArchive()
        with patch.object(self.viewer, "free_mb", return_value=20000):
            if os.name == "nt":
                real_open = os.open
                real_fsync = os.fsync
                real_close = os.close
                dir_flag = 0x1000000

                def fake_open(path, flags, *a, **kw):
                    if flags & dir_flag:
                        return 99999
                    return real_open(path, flags, *a, **kw)

                with patch.object(os, "O_DIRECTORY", dir_flag, create=True), \
                        patch.object(os, "open", side_effect=fake_open), \
                        patch.object(os, "fsync", side_effect=lambda fd: None if fd == 99999 else real_fsync(fd)), \
                        patch.object(os, "close", side_effect=lambda fd: None if fd == 99999 else real_close(fd)):
                    drive.review()
            else:
                drive.review()

        # Driving clip 09-00-00 copied directly into DriveClips; parked clip 09-10-00 NOT copied!
        drive_dir = self.archive / "DriveClips" / "2026-11-26_09-00-00"
        self.assertTrue(drive_dir.is_dir())
        self.assertFalse((self.archive / "DriveClips" / "2026-11-26_09-10-00").exists())
        self.assertFalse((self.archive / "RecentClips" / "2026-11-26_09-00-00").exists())
        self.assertEqual(
            (drive_dir / "2026-11-26_09-00-00-left_repeater.mp4").read_bytes(),
            payloads[("RecentClips", "2026-11-26_09-00-00", "2026-11-26_09-00-00-left_repeater.mp4")],
        )

        # roll_recent uses image newest timestamp (09:01) as anchor and cleans 07:00 legacy copy
        cleaned = self.viewer.roll_recent()
        self.assertEqual(cleaned, 1)
        self.assertFalse(legacy.exists())

    def test_lock_unlock_and_delete_on_image_only_sentry_and_recent_events(self):
        payloads = make_teslacam_image(self.img_path, layout="mbr")
        self.viewer.IMAGE_INDEX.invalidate()
        for cat, ev, sample_file in [
            ("SentryClips", "2026-11-26_08-30-00", "2026-11-26_08-30-00-front.mp4"),
            ("RecentClips", "2026-11-26_09-00-00", "2026-11-26_09-00-00-front.mp4"),
        ]:
            with self.subTest(cat=cat):
                archive_ev = self.archive / cat / ev
                self.assertFalse(archive_ev.exists())
                listed = [e for e in self.viewer.list_events(cat)[cat] if e["name"] == ev]
                self.assertEqual(len(listed), 1)
                self.assertFalse(listed[0]["in_archive"])

                # Deleting a pure image-only event is refused without writing .pruned
                with self.assertRaisesRegex(ValueError, "该录像为只读 U 盘直读，无法直接删除"):
                    self.viewer.recording_action({
                        "cat": cat, "event": ev, "action": "delete", "clips": [ev],
                    })
                self.assertFalse(Path(self.viewer.PRUNED_FILE).exists())

                # Locking atomically copies from USB image into archive and returns clean "已锁定"
                res = self.viewer.recording_action({
                    "cat": cat, "event": ev, "action": "lock", "locked": True, "clips": [ev],
                })
                self.assertTrue(res["ok"])
                self.assertTrue(res["in_archive"])
                self.assertTrue(res["locked"])
                self.assertEqual(res["msg"], "已锁定")
                if cat == "SentryClips":
                    self.assertTrue((archive_ev / "event.json").is_file())
                self.assertEqual((archive_ev / sample_file).read_bytes(), payloads[(cat, ev, sample_file)])
                ev_after = next(e for e in self.viewer.list_events(cat)[cat] if e["name"] == ev)
                self.assertTrue(ev_after["in_archive"])
                self.assertTrue(ev_after["locked"])

                # Unlocking ONLY clears lock flag and keeps files in archive (never auto-deletes)
                unres = self.viewer.recording_action({
                    "cat": cat, "event": ev, "action": "lock", "locked": False, "clips": [ev],
                })
                self.assertTrue(unres["ok"])
                self.assertFalse(unres["locked"])
                self.assertTrue(unres["in_archive"])
                self.assertTrue(archive_ev.is_dir())

                # Manual delete removes archive copy while USB image original stays readable (no .pruned hiding)
                dres = self.viewer.recording_action({
                    "cat": cat, "event": ev, "action": "delete", "clips": [ev],
                })
                self.assertTrue(dres["ok"])
                self.assertTrue(dres["still_in_image"])
                self.assertFalse(archive_ev.exists())
                self.assertFalse(Path(self.viewer.PRUNED_FILE).exists())
                ev_restored = next(e for e in self.viewer.list_events(cat)[cat] if e["name"] == ev)
                self.assertFalse(ev_restored["in_archive"])
                self.assertIsNotNone(self.viewer.resolve_media_source(cat, ev, sample_file))

    def test_sync_direct_read_notifies_live_ready_without_copying_any_category(self):
        make_teslacam_image(self.img_path, layout="mbr")
        exfat = self.sync.ExFat(str(self.img_path))
        self.addCleanup(exfat.close)
        state = {}
        recent = self.sync.RecentSchedule()
        sent_groups = []

        def fake_send(group, cams=None):
            cams_set = frozenset(cams) if cams else frozenset()
            if group == recent.published_group and (not cams_set or not (cams_set - recent.published_cams)):
                return False
            recent.published_cams = (recent.published_cams | cams_set) if group == recent.published_group else cams_set
            recent.published_group = group
            sent_groups.append(group)
            return True

        clock = [10.0]
        with patch.object(recent, "_send_live_ready", side_effect=fake_send), \
                patch.object(self.sync.time, "monotonic", side_effect=lambda: clock[0]):
            n1, _ = self.sync.do_sync(exfat, state, quiet=True, recent=recent)
            self.assertEqual(n1, 0)
            self.assertEqual(sent_groups, ["2026-11-26_09-10-00"])

            clock[0] = 12.0
            n2, _ = self.sync.do_sync(exfat, state, quiet=True, recent=recent)
            self.assertEqual(n2, 0)
            self.assertEqual(sent_groups, ["2026-11-26_09-10-00"])
            self.assertFalse((self.archive / "RecentClips").exists())
            self.assertFalse((self.archive / "SentryClips").exists())

    def test_sync_honors_per_category_archive_policy(self):
        make_teslacam_image(self.img_path, layout="mbr")
        exfat = self.sync.ExFat(str(self.img_path))
        self.addCleanup(exfat.close)
        self.sync.ARCHIVE_SENTRY = False
        self.sync.ARCHIVE_SAVED = False
        self.sync.ARCHIVE_RECENT = False
        state = {}
        n1, _ = self.sync.do_sync(exfat, state, quiet=True)
        n2, _ = self.sync.do_sync(exfat, state, quiet=True)
        self.assertEqual((n1, n2), (0, 0))
        self.assertFalse((self.archive / "SentryClips").exists())
        self.assertFalse((self.archive / "RecentClips").exists())

    def test_scan_event_metas_and_get_event_thumb_before_mp4_ready(self):
        thumb_png = b"\x89PNG\r\n\x1a\n" + b"TESLA_THUMB_DATA" * 8
        meta_bytes = json.dumps({
            "timestamp": "2026-11-28T15:30:00",
            "city": "西安",
            "reason": "sentry_aware_handle",
            "camera": 5,
        }).encode("utf-8")
        ev = "2026-11-28_15-30-00"
        b = ExFatBuilder(serial=0x26025099)
        m_cl, m_nfc = b.write_file_data(meta_bytes, fragmented=False)
        t_cl, t_nfc = b.write_file_data(thumb_png, fragmented=True)
        ev_cl, ev_sz, ev_nfc = b.write_dir([
            ("event.json", m_cl, len(meta_bytes), False, m_nfc, len(meta_bytes), encode_dos_time()),
            ("thumb.png", t_cl, len(thumb_png), False, t_nfc, len(thumb_png), encode_dos_time()),
        ])
        s_cl, s_sz, s_nfc = b.write_dir([
            (ev, ev_cl, ev_sz, True, ev_nfc, ev_sz, encode_dos_time()),
        ])
        c_cl, c_sz, c_nfc = b.write_dir([
            ("SentryClips", s_cl, s_sz, True, s_nfc, s_sz, encode_dos_time()),
        ])
        self.img_path.write_bytes(b.finalize([
            ("TeslaCam", c_cl, c_sz, True, c_nfc, c_sz, encode_dos_time()),
        ], layout="mbr"))

        idx = self.viewer.image_media.ImageIndex(lambda: str(self.img_path))
        metas = idx.scan_event_metas(("SentryClips",))
        self.assertIn(ev, metas["SentryClips"])
        self.assertTrue(metas["SentryClips"][ev]["has_thumb"])
        self.assertEqual(metas["SentryClips"][ev]["video_count"], 0)
        self.assertEqual(idx.get_event_thumb("SentryClips", ev), thumb_png)

    def test_refresh_single_flight_coalesces_concurrent_callers(self):
        make_teslacam_image(self.img_path, layout="mbr")
        idx = self.image_media.ImageIndex(lambda: str(self.img_path), ttl=0.01)
        real_detect = self.image_media.exfat_volume.detect_volume
        calls = []
        entered = threading.Event()
        release = threading.Event()

        def slow_detect(fd):
            calls.append(threading.get_ident())
            entered.set()
            release.wait(2.0)
            return real_detect(fd)

        results = []
        barrier = threading.Barrier(8)

        def worker():
            barrier.wait()
            results.append(idx.refresh(force=False))

        with patch.object(self.image_media.exfat_volume, "detect_volume", side_effect=slow_detect):
            threads = [threading.Thread(target=worker) for _ in range(8)]
            for t in threads:
                t.start()
            self.assertTrue(entered.wait(2.0))
            # Give follower threads a moment to park on the single-flight condition.
            threading.Event().wait(0.05)
            release.set()
            for t in threads:
                t.join(5.0)
        self.assertEqual(len(results), 8)
        self.assertTrue(all(results))
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(idx.get_file("RecentClips", "2026-11-26_09-00-00", "2026-11-26_09-00-00-front.mp4"))

    def test_ota_sidecar_installs_missing_image_media(self):
        app = self.root / "app"
        app.mkdir()
        payload = (REPO / "image_media.py").read_bytes()
        with patch.dict(os.environ, TSF_DIR=str(app)), \
                patch.object(self.viewer, "OTA_SIDECARS", (("image_media.py", "image_media.py", b"class ImageIndex", 2000),)), \
                patch.object(self.viewer, "_http_get", return_value=payload), \
                patch.object(self.viewer.subprocess, "Popen"):
            updated, failed = self.viewer._ota_sidecars("https://fixture.invalid")
        self.assertEqual(updated, ["image_media.py"])
        self.assertEqual(failed, 0)
        self.assertEqual((app / "image_media.py").read_bytes(), payload)


if __name__ == "__main__":
    unittest.main()
