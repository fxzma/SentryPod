"""Quota rotation must retain new four-camera clips without recycling old trips."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


class DriveRetentionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.root / "archive"
        self.enterContext(patch.dict(os.environ, TSF_ARCHIVE=str(self.archive),
                                     TSF_CACHE=str(self.root / "cache"),
                                     TSF_SETTINGS=str(self.root / "settings.json")))
        source = Path(__file__).resolve().parents[1] / "sentry-viewer.py"
        spec = importlib.util.spec_from_file_location("retention_viewer", source)
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.recent = self.archive / "RecentClips"
        self.retained = self.archive / "DriveClips"
        self.recent.mkdir(parents=True)
        self.retained.mkdir()
        self.enterContext(patch.object(self.viewer, "drive_clip_gears", return_value=(60, [[0, 1]])))
        self.enterContext(patch.object(self.viewer, "movie_duration", return_value=60))
        # Windows cannot open directories for fsync; Linux/device runs use real directory fds.
        if os.name == "nt":
            sentinel = self.root / "directory-fsync"
            sentinel.write_bytes(b"test")
            real_open = os.open

            def open_directory(path, flags, *args, **kwargs):
                if Path(path).is_dir():
                    return real_open(sentinel, os.O_RDWR)
                return real_open(path, flags, *args, **kwargs)

            self.enterContext(patch.object(os, "O_DIRECTORY", 0, create=True))
            self.enterContext(patch.object(os, "open", side_effect=open_directory))
        self.viewer.DRIVE_MAX_GB = 3 * 256 / (1 << 30)

    def clip(self, clock, *, retained=False, size=64):
        name = "2026-11-20_" + clock
        folder = (self.retained if retained else self.recent) / name
        folder.mkdir()
        for camera in self.viewer.DRIVE_CAMERAS:
            (folder / (name + "-" + camera + ".mp4")).write_bytes(b"v" * size)
        return name

    def names(self):
        return sorted(path.name for path in self.retained.iterdir())

    def test_full_archive_evicts_whole_oldest_trip(self):
        self.clip("08-00-00", retained=True)
        self.clip("08-01-00", retained=True)
        middle = self.clip("09-00-00", retained=True)
        newest = self.clip("10-00-00")
        protected = self.archive / "SavedClips" / "keep.mp4"
        protected.parent.mkdir()
        protected.write_bytes(b"original")
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [middle, newest])
        self.assertEqual(protected.read_bytes(), b"original")
        for source in (self.recent / newest).iterdir():
            self.assertTrue(os.path.samefile(source, self.retained / newest / source.name))

    def test_rotated_clips_are_not_reimported_after_restart(self):
        for clock in ("08-00-00", "08-01-00", "09-00-00", "10-00-00"):
            self.clip(clock)
        self.viewer.DriveArchive().review()
        expected = self.names()
        for _ in range(3):
            self.viewer.DriveArchive().review()
            self.assertEqual(self.names(), expected)
        self.assertEqual(expected, ["2026-11-20_09-00-00", "2026-11-20_10-00-00"])

    def test_manual_delete_skips_only_deleted_clip_and_refreshes_running_guard(self):
        earlier = self.clip('08-00-00')
        deleted = self.clip('09-00-00')
        later = self.clip('10-00-00')
        guard = self.viewer.DriveArchive()
        self.assertTrue(self.viewer._tombstone('DriveClips', deleted))
        guard.review()
        self.assertEqual(self.names(), [earlier, later])
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [earlier, later])

    def test_long_single_trip_keeps_latest_minutes(self):
        for minute in range(5):
            self.clip("08-%02d-00" % minute)
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), ["2026-11-20_08-%02d-00" % minute for minute in (2, 3, 4)])

    def test_failed_link_leaves_old_archive_intact(self):
        old = self.clip("08-00-00", retained=True)
        self.viewer.DRIVE_MAX_GB = 256 / (1 << 30)
        self.clip("10-00-00")
        real_link = os.link
        calls = 0

        def failed_link(source, target):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise OSError("injected hard-link failure")
            return real_link(source, target)

        with patch.object(os, "link", side_effect=failed_link):
            with self.assertRaises(OSError):
                self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [old])
        self.assertFalse(list(self.archive.glob(".drive-link-*")))

    def test_oversized_single_clip_does_not_discard_old_archive(self):
        old = self.clip("08-00-00", retained=True)
        self.clip("10-00-00", size=256)
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [old])

    def test_source_changed_during_link_does_not_discard_old_archive(self):
        old = self.clip("08-00-00", retained=True)
        newest = self.clip("10-00-00")
        self.viewer.DRIVE_MAX_GB = 256 / (1 << 30)
        real_link = os.link

        def changing_link(source, target):
            real_link(source, target)
            if source.endswith("right_repeater.mp4"):
                (self.recent / newest / (newest + "-front.mp4")).write_bytes(b"changed")

        with patch.object(os, "link", side_effect=changing_link):
            with self.assertRaises(OSError):
                self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [old])

    def test_failed_delete_keeps_new_clip_and_retries(self):
        old = self.clip("08-00-00", retained=True)
        newest = self.clip("10-00-00")
        self.viewer.DRIVE_MAX_GB = 256 / (1 << 30)
        with patch.object(self.viewer.shutil, "rmtree", side_effect=OSError("injected delete failure")):
            with self.assertRaises(OSError):
                self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [old, newest])
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [newest])

    def test_incomplete_clip_does_not_trigger_rotation(self):
        old = self.clip("08-00-00", retained=True)
        newest = self.clip("10-00-00")
        (self.recent / newest / (newest + "-back.mp4")).unlink()
        self.viewer.DRIVE_MAX_GB = 256 / (1 << 30)
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [old])

    def test_exact_quota_does_not_delete_anything(self):
        old = self.clip("08-00-00", retained=True)
        middle = self.clip("09-00-00", retained=True)
        newest = self.clip("10-00-00")
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [old, middle, newest])

    def test_rotation_failure_retries_even_without_recent_clips(self):
        old = self.clip("08-00-00", retained=True)
        newest = self.clip("10-00-00")
        self.viewer.DRIVE_MAX_GB = 256 / (1 << 30)
        with patch.object(self.viewer, "_tombstone", return_value=False):
            with self.assertRaises(OSError):
                self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [old, newest])
        self.viewer.shutil.rmtree(self.recent / newest)
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [newest])

    def test_disabled_retention_keeps_existing_archive(self):
        old = self.clip("08-00-00", retained=True)
        self.clip("10-00-00")
        self.viewer.DRIVE_MAX_GB = 0
        self.viewer.DriveArchive().review()
        self.assertEqual(self.names(), [old])

    def test_stationary_hold_plus_park_over_five_minutes_splits_trip(self):
        # 模拟今早场景: 07:25 驶入后在 D 挡 Hold 静止(4) 9分36秒 + P 挡(0) 2分36秒, 07:38 再次起步行驶(1)
        prev = (None, None, None)
        t0 = 1795735500.0  # 2026-11-27 07:25:00
        seq = [
            (0,   [[0.0, 1], [45.0, 4]]),    # 07:25:00 行驶并在 07:25:45 停住进入 D-Hold
            (60,  [[0.0, 4]]),                # 07:26 (+75s 宽限内 -> drive)
            (120, [[0.0, 4]]),                # 07:27 (+135s -> drive)
            (180, [[0.0, 4]]),                # 07:28 (+195s -> drive)
            (240, [[0.0, 4]]),                # 07:29 (+255s -> drive)
            (300, [[0.0, 4]]),                # 07:30 (起点 +255s<300s 宽限末段 -> drive)
            (360, [[0.0, 4]]),                # 07:31 (起点 +315s>=300s -> parked!)
            (420, [[0.0, 4]]),                # 07:32 -> parked
            (480, [[0.0, 4]]),                # 07:33 -> parked
            (540, [[0.0, 4]]),                # 07:34 -> parked
            (600, [[0.0, 4], [17.0, 0]]),     # 07:35 切入 P 挡 -> 仍 parked
            (660, [[0.0, 0]]),                # 07:36 P 挡 -> parked
            (720, [[0.0, 0], [52.0, 4]]),     # 07:37 踩刹车挂 D 未起步 -> parked
            (780, [[0.0, 4], [10.0, 1]]),     # 07:38 起步移动 (>0.5 km/h) -> 新行程 drive!
        ]
        kinds = []
        for off, gears in seq:
            kind, prev = self.viewer.drive_classify(t0 + off, 60.0, gears, prev)
            kinds.append((off // 60, kind))
        self.assertEqual(kinds, [
            (0, "drive"), (1, "drive"), (2, "drive"), (3, "drive"), (4, "drive"), (5, "drive"),
            (6, "parked"), (7, "parked"), (8, "parked"), (9, "parked"), (10, "parked"), (11, "parked"), (12, "parked"),
            (13, "drive"),
        ])

    def test_short_red_light_hold_under_five_minutes_does_not_split(self):
        prev = (None, None, None)
        t0 = 1795735500.0
        seq = [
            (0,   [[0.0, 1], [30.0, 4]]),     # 等红灯停住 3 分 30 秒
            (60,  [[0.0, 4]]),
            (120, [[0.0, 4]]),
            (180, [[0.0, 4]]),
            (240, [[0.0, 4], [5.0, 1]]),      # 绿灯起步, 总静止 215s < 300s
        ]
        kinds = []
        for off, gears in seq:
            kind, prev = self.viewer.drive_classify(t0 + off, 60.0, gears, prev)
            kinds.append(kind)
        self.assertEqual(kinds, ["drive"] * 5)

    def test_parse_telemetry_decodes_omitted_proto3_gear_zero_as_park(self):
        # 构造一段最小 mp4 假样本回调: 帧 0 为 P 挡(省略 field 2, 仅有 field 1/3/4), 帧 1 为 D 挡(field 2=1)
        fp = self.root / "sei-park-test.mp4"
        fp.write_bytes(b"\x00" * 40)
        # 两个样本: 每个样本 length(4) + 假 NAL(16)
        payload = (16).to_bytes(4, "big") + b"\x06" + b"\x00" * 15 + (16).to_bytes(4, "big") + b"\x06" + b"\x01" * 15
        fp.write_bytes(payload)
        msgs = [{1: 1, 3: 100, 4: 0.0}, {1: 1, 2: 1, 3: 101, 4: 5.0}]
        idx = {"n": 0}

        def fake_sei(_nal):
            m = msgs[idx["n"]]
            idx["n"] += 1
            return m

        with patch.object(self.viewer, "_mp4_video_samples", return_value=([(0, 20), (20, 20)], 4)), \
             patch.object(self.viewer, "media_duration", return_value=2.0), \
             patch.object(self.viewer, "_tesla_sei", side_effect=fake_sei):
            tel = self.viewer.parse_telemetry(str(fp), stride=1)
        self.assertIsNotNone(tel)
        self.assertEqual([fr[1] for fr in tel["frames"]], ["P", "D"])
        self.assertEqual([fr[2] for fr in tel["frames"]], [0.0, 18.0])

    def test_parse_telemetry_reads_only_sample_head_and_caches_no_sei(self):
        # 1. With SEI at sample head + 64KB video slice payload: must never read the 64KB slice body.
        fp_sei = self.root / "sei-head-only.mp4"
        sei_nal = (20).to_bytes(4, "big") + b"\x06" + b"\xaa" * 19
        slice_nal = (65536).to_bytes(4, "big") + b"\x65" + b"\x00" * 65535
        sample = sei_nal + slice_nal
        n_samples = 6
        fp_sei.write_bytes(sample * n_samples)
        offs = [(i * len(sample), len(sample)) for i in range(n_samples)]
        bytes_read = {"n": 0}
        real_open = self.viewer._open_media

        class CountingFile:
            def __init__(self, f):
                self._f = f
            def seek(self, off, whence=0):
                return self._f.seek(off, whence)
            def read(self, n=-1):
                d = self._f.read(n)
                bytes_read["n"] += len(d)
                return d
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return self._f.close()

        with patch.object(self.viewer, "_mp4_video_samples", return_value=(offs, 4)), \
             patch.object(self.viewer, "media_duration", return_value=6.0), \
             patch.object(self.viewer, "_open_media", side_effect=lambda p: CountingFile(real_open(p))), \
             patch.object(self.viewer, "_tesla_sei", return_value={1: 1, 2: 1, 3: 50, 4: 10.0}):
            tel = self.viewer.parse_telemetry(str(fp_sei), stride=1)
        self.assertIsNotNone(tel)
        self.assertEqual(len(tel["frames"]), n_samples)
        # 6 samples * 1024B head = 6KB, far below 6 * 65KB (~393KB)
        self.assertLess(bytes_read["n"], 16384)

        # 2. Without SEI: early-exits after head + 2 sentinel probes, and telemetry_cached caches _no_sei.
        fp_none = self.root / "no-sei-clip.mp4"
        only_slice = (65536).to_bytes(4, "big") + b"\x41" + b"\x00" * 65535
        n_none = 60
        fp_none.write_bytes(only_slice * n_none)
        offs_none = [(i * len(only_slice), len(only_slice)) for i in range(n_none)]
        bytes_read["n"] = 0
        tel_dir = str(self.root / "tel-cache")
        with patch.object(self.viewer, "TEL_DIR", tel_dir), \
             patch.object(self.viewer, "_mp4_video_samples", return_value=(offs_none, 4)), \
             patch.object(self.viewer, "media_duration", return_value=60.0), \
             patch.object(self.viewer, "_open_media", side_effect=lambda p: CountingFile(real_open(p))):
            res1 = self.viewer.telemetry_cached(str(fp_none))
        self.assertIsNone(res1)
        # Early exit after 12 + 2 = 14 head reads (~14KB vs 60 * 65KB = 3.9MB)
        self.assertLess(bytes_read["n"], 24576)
        with patch.object(self.viewer, "TEL_DIR", tel_dir), \
             patch.object(self.viewer, "parse_telemetry", side_effect=AssertionError("must hit negative cache")):
            res2 = self.viewer.telemetry_cached(str(fp_none))
        self.assertIsNone(res2)

    def test_six_camera_clip_retains_and_backfills_pillar_cameras(self):
        # 1. Six-camera clip from archive RecentClips links all 6 cameras (including left/right_pillar)
        self.viewer.DRIVE_MAX_GB = 4096 / (1 << 30)
        name_arch = "2026-11-20_11-00-00"
        src_dir = self.recent / name_arch
        src_dir.mkdir()
        for cam in self.viewer.DRIVE_ALL_CAMERAS:
            (src_dir / (name_arch + "-" + cam + ".mp4")).write_bytes(b"p" * 64)
        self.viewer.DriveArchive().review()
        got_arch = sorted(p.name for p in (self.retained / name_arch).iterdir())
        expected_arch = sorted(name_arch + "-" + c + ".mp4" for c in self.viewer.DRIVE_ALL_CAMERAS)
        self.assertEqual(got_arch, expected_arch)

        # 2. Pre-existing 4-cam DriveClips folder auto-backfills missing pillar cameras from archive RecentClips
        name_bf = "2026-11-20_11-01-00"
        bf_src = self.recent / name_bf
        bf_src.mkdir()
        bf_dst = self.retained / name_bf
        bf_dst.mkdir()
        for cam in self.viewer.DRIVE_ALL_CAMERAS:
            (bf_src / (name_bf + "-" + cam + ".mp4")).write_bytes(b"a" * 64)
        for cam in self.viewer.DRIVE_CAMERAS:
            (bf_dst / (name_bf + "-" + cam + ".mp4")).write_bytes(b"a" * 64)
        self.viewer.DriveArchive().review()
        got_bf = sorted(p.name for p in bf_dst.iterdir())
        self.assertEqual(got_bf, sorted(name_bf + "-" + c + ".mp4" for c in self.viewer.DRIVE_ALL_CAMERAS))

        # 3. Direct-read image source copies all 6 cameras AND backfills legacy 4-cam DriveClips folder
        name_img_new = "2026-11-20_11-02-00"
        name_img_bf = "2026-11-20_11-03-00"
        bf_img_dst = self.retained / name_img_bf
        bf_img_dst.mkdir()
        for cam in self.viewer.DRIVE_CAMERAS:
            (bf_img_dst / (name_img_bf + "-" + cam + ".mp4")).write_bytes(b"i" * 64)

        def make_entry(ev_name, cam):
            fn = f"{ev_name}-{cam}.mp4"
            return types.SimpleNamespace(
                name=fn, size=64, vol_id=1, first_cluster=10, mtime=1795000000.0,
                payload=(cam + "-data").encode("ascii").ljust(64, b"x"),
            )

        fake_img_recent = {
            name_img_new: {"videos": {f"{name_img_new}-{c}.mp4": make_entry(name_img_new, c) for c in self.viewer.DRIVE_ALL_CAMERAS}},
            name_img_bf: {"videos": {f"{name_img_bf}-{c}.mp4": make_entry(name_img_bf, c) for c in self.viewer.DRIVE_ALL_CAMERAS}},
        }

        def fake_copy(entry, dst_path):
            Path(dst_path).write_bytes(entry.payload)

        with patch.object(self.viewer.IMAGE_INDEX, "list_category", return_value=fake_img_recent), \
             patch.object(self.viewer.IMAGE_INDEX, "copy_to_file", side_effect=fake_copy), \
             patch.object(self.viewer, "free_mb", return_value=2048):
            self.viewer.DriveArchive().review()

        self.assertEqual(
            sorted(p.name for p in (self.retained / name_img_new).iterdir()),
            sorted(f"{name_img_new}-{c}.mp4" for c in self.viewer.DRIVE_ALL_CAMERAS),
        )
        self.assertEqual(
            sorted(p.name for p in bf_img_dst.iterdir()),
            sorted(f"{name_img_bf}-{c}.mp4" for c in self.viewer.DRIVE_ALL_CAMERAS),
        )
        self.assertTrue((bf_img_dst / f"{name_img_bf}-left_pillar.mp4").read_bytes().startswith(b"left_pillar-data"))

    def test_live_sync_recent_schedule_handles_six_cameras_and_grace_fallback(self):
        sync_src = Path(__file__).resolve().parents[1] / "tesla-live-sync.py"
        spec = importlib.util.spec_from_file_location("live_sync_6cam_test", sync_src)
        sync_mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(sync_mod)

        sched = sync_mod.RecentSchedule()
        published = []
        logs = []

        def fake_entry(cluster, size=100):
            return types.SimpleNamespace(cluster=cluster, size=size, vdl=size, mtime=1795000000)

        g1 = "2026-11-20_12-00-00"
        scan_6 = {("RecentClips", g1, f"{g1}-{c}.mp4"): fake_entry(i + 1) for i, c in enumerate(sync_mod.RECENT_ALL_CAMERAS)}

        def fake_send(grp, cams=None):
            cams_set = frozenset(cams) if cams else frozenset()
            if grp == sched.published_group and (not cams_set or not (cams_set - sched.published_cams)):
                return False
            sched.published_cams = (sched.published_cams | cams_set) if grp == sched.published_group else cams_set
            sched.published_group = grp
            published.append((grp, tuple(sorted(sched.published_cams))))
            return True

        with patch.object(sync_mod, "source_has_mp4_index", return_value=True), \
             patch.object(sync_mod, "ARCHIVE_RECENT", False), \
             patch.object(sync_mod, "log", side_effect=logs.append), \
             patch.object(sched, "_send_live_ready", side_effect=fake_send):
            # Direct-read mode publishes immediately once moov index is present (no 1s redundant stability wait)
            sched.observe(None, scan_6, 100.0)
            self.assertEqual(len(published), 1)
            self.assertEqual(published[0][0], g1)
            self.assertEqual(len(published[0][1]), 6)
            self.assertEqual(sched.seen_optional, {"left_pillar", "right_pillar"})
            self.assertTrue(any("6路首次扫齐" in ln for ln in logs), logs)

            # Next minute: front camera finishes first -> publishes immediately without waiting for remaining 5 cams!
            g2 = "2026-11-20_12-01-00"
            scan_g2_1 = {("RecentClips", g2, f"{g2}-front.mp4"): fake_entry(20)}
            sched.observe(None, scan_g2_1, 160.0)
            self.assertEqual(published[-1], (g2, ("front",)))
            # While remaining cameras flush, next_check stays at 1s
            self.assertEqual(sched.next_check(160.0), 161.0)
            # Base 4 cameras arrive at t=162.0 -> incremental publish immediately
            scan_g2_4 = {("RecentClips", g2, f"{g2}-{c}.mp4"): fake_entry(20 + i) for i, c in enumerate(sync_mod.RECENT_CAMERAS)}
            sched.observe(None, scan_g2_4, 162.0)
            self.assertEqual(published[-1][0], g2)
            self.assertEqual(len(published[-1][1]), 4)
            # Pillars arrive at t=163.0 -> incremental publish & finalize (returns to 5s idle sleep)
            scan_g2_6 = dict(scan_g2_4)
            for j, c in enumerate(sync_mod.RECENT_OPTIONAL_CAMERAS):
                scan_g2_6[("RecentClips", g2, f"{g2}-{c}.mp4")] = fake_entry(30 + j)
            sched.observe(None, scan_g2_6, 163.0)
            self.assertEqual(published[-1][0], g2)
            self.assertEqual(len(published[-1][1]), 6)
            self.assertEqual(sched.group, g2)
            self.assertEqual(sched.next_check(163.0), 168.0)

            # Third minute genuinely drops pillar cameras: base 4 publish immediately, finalized after grace
            g3 = "2026-11-20_12-02-00"
            scan_g3_4 = {("RecentClips", g3, f"{g3}-{c}.mp4"): fake_entry(40 + i) for i, c in enumerate(sync_mod.RECENT_CAMERAS)}
            sched.observe(None, scan_g3_4, 220.0)
            self.assertEqual(published[-1][0], g3)
            self.assertEqual(len(published[-1][1]), 4)
            self.assertNotEqual(sched.group, g3)
            sched.observe(None, scan_g3_4, 224.5)  # passes 4s grace -> finalizes 4-cam fallback cleanly
            self.assertEqual(sched.group, g3)


if __name__ == "__main__":
    unittest.main()
