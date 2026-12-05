"""Unit tests for Wave 2 I/O & transport optimizations:
1. Chunked os.sendfile zero-copy streaming (regular file, FastStartStream, ImageStream extents, EINVAL fallback)
2. /api/events directory snapshot cache + fast 304 + invalidation + /api/timeline?gaps=only + _proc_running PID cache
3. DriveArchive playback throttling + FADV_DONTNEED + thumb -threads 2 + THUMB/TEL/STITCH bounded eviction
"""
import errno
import gzip
from http.client import HTTPConnection
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import image_media


def _make_tail_moov_mp4(mdat_len=65536):
    """Build a valid minimal MP4 with ftyp + mdat + tail moov (stco) for FastStartStream tests."""
    ftyp = image_media.mp4_box(b"ftyp", b"isom\x00\x00\x02\x00isommp41")
    mdat_payload = bytes((i * 37) & 0xFF for i in range(mdat_len))
    mdat = image_media.mp4_box(b"mdat", mdat_payload)
    mdat_data_off = len(ftyp) + 8
    stco_payload = struct.pack(">4sI2I", b"\x00\x00\x00\x00", 2, mdat_data_off, mdat_data_off + mdat_len // 2)
    stco = image_media.mp4_box(b"stco", stco_payload)
    stbl = image_media.mp4_box(b"stbl", stco)
    minf = image_media.mp4_box(b"minf", stbl)
    mdia = image_media.mp4_box(b"mdia", minf)
    trak = image_media.mp4_box(b"trak", mdia)
    mvhd = image_media.mp4_box(b"mvhd", b"\x00" * 12 + struct.pack(">II", 1000, 60000) + b"\x00" * 80)
    moov = image_media.mp4_box(b"moov", mvhd + trak)
    tail = image_media.mp4_box(b"free", b"TAIL-BYTES-12345")
    return ftyp + mdat + moov + tail


class Wave2IoTransportTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.archive = self.root / "archive"
        self.cache = self.root / "cache"
        (self.archive / "SentryClips").mkdir(parents=True)
        (self.archive / "DriveClips").mkdir(parents=True)
        for i in range(6):
            ev = self.archive / "SentryClips" / f"2026-12-01_10-{i:02d}-00"
            ev.mkdir(parents=True)
            (ev / f"2026-12-01_10-{i:02d}-00-front.mp4").write_bytes(_make_tail_moov_mp4(4096))
        env = {
            "TSF_ARCHIVE": str(self.archive),
            "TSF_CACHE": str(self.cache),
            "TSF_SETTINGS": str(self.root / "settings.json"),
            "TSF_AUTH": str(self.root / "auth.conf"),
        }
        self.env_patch = patch.dict(os.environ, env)
        self.env_patch.start()
        spec = importlib.util.spec_from_file_location("sentry_viewer_wave2_test", REPO / "sentry-viewer.py")
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.AUTH_ON = False
        self.viewer.invalidate_events_cache()

        self.server = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        self.port = self.server.server_address[1]
        self.th = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.th.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.th.join(timeout=3)
        self.env_patch.stop()
        self.td.cleanup()

    def _req(self, path, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path, headers=headers or {})
            r = conn.getresponse()
            body = r.read()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, body
        finally:
            conn.close()

    # ---- Module 1: FastStartStream.iter_segments & chunked os.sendfile ----
    def test_faststart_iter_segments_matches_read_regular_and_fragmented_image(self):
        mp4 = _make_tail_moov_mp4(16384)
        fp = self.root / "sample.mp4"
        fp.write_bytes(mp4)
        with open(fp, "rb") as f:
            plan = image_media.build_faststart_plan(f, len(mp4))
            self.assertIsNotNone(plan)
            fs = image_media.FastStartStream(f, plan)
            for start, length in [
                (0, len(mp4)),
                (0, 64),
                (len(plan.header) - 20, 200),
                (len(plan.header) + 100, 4096),
                (plan.moov_orig_end - 32, 64),
                (len(mp4) - 24, 24),
            ]:
                fs.seek(start)
                expected = fs.read(length)
                segs = fs.iter_segments(start, length)
                self.assertIsNotNone(segs)
                actual = bytearray()
                for seg in segs:
                    if seg[0] == "bytes":
                        actual.extend(seg[1])
                    else:
                        _, fd, off, ln = seg
                        actual.extend(os.pread(fd, ln, off) if hasattr(os, "pread") else self._read_at(fd, off, ln))
                self.assertEqual(bytes(actual), expected, f"mismatch at start={start}, length={length}")

        # Fragmented ImageStream (3 non-contiguous extents in a backing image file)
        img = self.root / "fake.img"
        p1, p2, p3 = mp4[:3000], mp4[3000:11000], mp4[11000:]
        pad = b"\xAA" * 512
        img.write_bytes(pad + p1 + pad + p2 + pad + p3)
        st = os.stat(img)
        extents = [
            (len(pad), len(p1)),
            (len(pad) * 2 + len(p1), len(p2)),
            (len(pad) * 3 + len(p1) + len(p2), len(p3)),
        ]
        entry = image_media.ImageEntry(
            "SentryClips", "ev", "front.mp4", str(img), st.st_ino, 1,
            len(mp4), len(mp4), 1700000000, 2, False, extents,
        )
        with image_media.ImageStream(entry) as istream:
            plan2 = image_media.build_faststart_plan(istream, len(mp4))
            self.assertIsNotNone(plan2)
            fs2 = image_media.FastStartStream(istream, plan2)
            fs2.seek(0)
            expected_full = fs2.read(len(mp4))
            segs2 = fs2.iter_segments(0, len(mp4))
            actual_full = bytearray()
            for seg in segs2:
                if seg[0] == "bytes":
                    actual_full.extend(seg[1])
                else:
                    _, fd, off, ln = seg
                    actual_full.extend(self._read_at(fd, off, ln))
            self.assertEqual(bytes(actual_full), expected_full)

    @staticmethod
    def _read_at(fd, off, ln):
        old = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, off, os.SEEK_SET)
            return os.read(fd, ln)
        finally:
            os.lseek(fd, old, os.SEEK_SET)

    def test_media_and_download_use_chunked_sendfile_and_fallback_cleanly(self):
        calls = []

        def fake_sendfile(out_fd, in_fd, offset, count):
            take = min(count, 2048)
            data = self._read_at(in_fd, offset, take)
            if not data:
                return 0
            # Write directly to the peer socket via os/socket using socket.fromfd isn't portable on Win;
            # simulate EINVAL fallback in test 2 and test direct _stream_write_range sendfile below.
            calls.append((offset, take))
            raise OSError(errno.EINVAL, "simulated non-sendfile fs")

        # 1. Verify EINVAL fallback over real HTTP delivers full intact FastStart MP4 + counts watch bytes
        watch = "0123456789abcdef0123456789abcdef"
        with patch.object(os, "sendfile", fake_sendfile, create=True):
            st, hdrs, body = self._req(f"/media/SentryClips/2026-12-01_10-00-00/2026-12-01_10-00-00-front.mp4?watch={watch}")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("x-tsf-faststart"), "1")
        self.assertGreater(len(calls), 0, "sendfile should have been attempted on mdat segment")
        self.assertEqual(self.viewer.playback_bytes(watch), len(body))

        # 2. Direct unit check of chunked os.sendfile happy path + playback_bytes accounting
        fp = self.root / "blob.bin"
        payload = bytes((i * 13) & 0xFF for i in range(10000))
        fp.write_bytes(payload)
        sent_buf = bytearray()
        sf_calls = []

        class FakeSock:
            def fileno(self): return 99
            def gettimeout(self): return 5.0
            def setblocking(self, _b): pass
            def settimeout(self, _t): pass
            def send(self, mv):
                sent_buf.extend(mv)
                return len(mv)

        class FakeHandler:
            connection = FakeSock()
            wfile = io.BytesIO()
            close_connection = False

        def ok_sendfile(out_fd, in_fd, offset, count):
            take = min(count, 3000)
            chunk = self._read_at(in_fd, offset, take)
            sf_calls.append((out_fd, offset, len(chunk)))
            sent_buf.extend(chunk)
            return len(chunk)

        watch2 = "abcdef0123456789abcdef0123456789"
        with open(fp, "rb") as f, \
             patch.object(os, "sendfile", ok_sendfile, create=True), \
             patch.object(self.viewer.select, "select", return_value=([], [FakeHandler.connection], [])):
            ok = self.viewer._stream_write_range(FakeHandler(), f, 100, 7500, watch=watch2)
        self.assertTrue(ok)
        self.assertEqual(bytes(sent_buf), payload[100:7600])
        self.assertEqual(len(sf_calls), 3)  # 3000 + 3000 + 1500
        self.assertEqual(self.viewer.playback_bytes(watch2), 7500)

    # ---- Module 2: /api/events snapshot cache, /api/timeline?gaps=only, _proc_running PID cache ----
    def test_events_snapshot_cache_skips_rescan_and_invalidates_on_change(self):
        real_list = self.viewer.list_events
        call_count = [0]

        def counting_list(*a, **kw):
            call_count[0] += 1
            return real_list(*a, **kw)

        with patch.object(self.viewer, "list_events", counting_list):
            st1, h1, _ = self._req("/api/events", {"Accept-Encoding": "gzip"})
            self.assertEqual(st1, 200)
            self.assertEqual(call_count[0], 1)

            # Second & third calls with matching ETag -> 304 WITHOUT calling list_events() again!
            st2, _, _ = self._req("/api/events", {"Accept-Encoding": "gzip", "If-None-Match": h1["etag"]})
            st3, _, _ = self._req("/api/events", {"Accept-Encoding": "identity"})
            self.assertEqual(st2, 304)
            self.assertEqual(st3, 200)
            self.assertEqual(call_count[0], 1, "unchanged /api/events polls must not re-scan disk")

            # Adding a camera file inside the newest event dir (backfill) busts cache immediately
            newest = self.archive / "SentryClips" / "2026-12-01_10-05-00"
            (newest / "2026-12-01_10-05-00-left_pillar.mp4").write_bytes(_make_tail_moov_mp4(1024))
            # Force distinct mtime on fast filesystems
            cur_mt = newest.stat().st_mtime
            os.utime(newest, (cur_mt + 2, cur_mt + 2))
            st4, h4, b4 = self._req("/api/events", {"Accept-Encoding": "gzip", "If-None-Match": h1["etag"]})
            self.assertEqual(st4, 200)
            self.assertEqual(call_count[0], 2)
            self.assertNotEqual(h4["etag"], h1["etag"])
            evs = json.loads(gzip.decompress(b4).decode("utf-8"))["SentryClips"]
            self.assertEqual(len(evs[0]["videos"]), 2)

            # Explicit invalidation busts cache
            self.viewer.invalidate_events_cache()
            st5, _, _ = self._req("/api/events", {"Accept-Encoding": "identity"})
            self.assertEqual(st5, 200)
            self.assertEqual(call_count[0], 3)

    def test_timeline_gaps_only_returns_compact_map(self):
        # Create a 2-clip DriveClips trip with a 4s clock gap between clip 1 and clip 2
        c1 = self.archive / "DriveClips" / "2026-12-01_11-00-00"
        c2 = self.archive / "DriveClips" / "2026-12-01_11-01-04"
        c1.mkdir(parents=True)
        c2.mkdir(parents=True)
        (c1 / "2026-12-01_11-00-00-front.mp4").write_bytes(_make_tail_moov_mp4(2048))
        (c2 / "2026-12-01_11-01-04-front.mp4").write_bytes(_make_tail_moov_mp4(2048))
        self.viewer.invalidate_events_cache()

        st_full, _, body_full = self._req("/api/timeline?cat=DriveClips&event=2026-12-01_11-00-00&gaps=1")
        st_only, _, body_only = self._req("/api/timeline?cat=DriveClips&event=2026-12-01_11-00-00&gaps=only")
        self.assertEqual(st_full, 200)
        self.assertEqual(st_only, 200)
        full_events = json.loads(body_full.decode("utf-8"))
        only_data = json.loads(body_only.decode("utf-8"))
        self.assertIn("gaps", only_data)
        expected = {
            f"{v['url']}|{v['revision']}": v["gap_before"]
            for ev in full_events for v in ev["videos"] if v.get("gap_before")
        }
        self.assertEqual(only_data["gaps"], expected)
        self.assertGreater(len(expected), 0)
        self.assertLess(len(body_only), len(body_full))

    def test_proc_running_caches_pid_and_rescans_on_exit(self):
        self.viewer._PROC_PID_CACHE.clear()
        fake_procs = {"100": b"python3\x00/opt/tesla-sentry/tesla-live-sync.py\x00", "200": b"init\x00"}
        listdir_calls = [0]

        def fake_listdir(p):
            listdir_calls[0] += 1
            return list(fake_procs.keys())

        def fake_open(p, mode="r", *a, **kw):
            pid = str(p).split("/")[2]
            if pid not in fake_procs:
                raise FileNotFoundError(p)
            return io.BytesIO(fake_procs[pid])

        with patch.object(os, "listdir", side_effect=fake_listdir), \
             patch("builtins.open", side_effect=fake_open):
            self.assertTrue(self.viewer._proc_running("tesla-live-sync.py"))
            self.assertEqual(listdir_calls[0], 1)
            # Second check hits cached PID 100 without listing /proc again!
            self.assertTrue(self.viewer._proc_running("tesla-live-sync.py"))
            self.assertEqual(listdir_calls[0], 1)
            # Process restarts under new PID 305 -> cache misses once, rescans, caches 305
            del fake_procs["100"]
            fake_procs["305"] = b"python3\x00tesla-live-sync.py\x00"
            self.assertTrue(self.viewer._proc_running("tesla-live-sync.py"))
            self.assertEqual(listdir_calls[0], 2)
            self.assertTrue(self.viewer._proc_running("tesla-live-sync.py"))
            self.assertEqual(listdir_calls[0], 2)

    # ---- Module 3: DriveArchive throttling, FADV_DONTNEED, thumb -threads 2, aux cache eviction ----
    def test_drive_copy_throttle_and_fadvise(self):
        now_dt = self.viewer._ev_dt("2026-12-01_12-00-00")
        fresh_dt = self.viewer._ev_dt("2026-12-01_11-58-00")
        urgent_dt = self.viewer._ev_dt("2026-12-01_11-20-00")  # 40 min old -> rescue mode!

        # Near 60-min overwrite edge -> returns None (no throttling)
        self.assertIsNone(self.viewer._make_drive_copy_throttle(urgent_dt, now_dt))

        th = self.viewer._make_drive_copy_throttle(fresh_dt, now_dt)
        self.assertIsNotNone(th)
        self.viewer.MEDIA_ACTIVE[0] = 0
        self.assertEqual(th(262144, 0.001), 0.0, "idle playback must not throttle DriveArchive")
        self.viewer.MEDIA_ACTIVE[0] = 2
        self.assertGreater(th(262144, 0.001), 0.0, "active playback must gently pace DriveArchive")
        self.viewer.MEDIA_ACTIVE[0] = 0

        # Verify copy_to_file calls throttle_fn and posix_fadvise(POSIX_FADV_DONTNEED)
        img = self.root / "copy_src.img"
        raw_data = b"Z" * 300000
        img.write_bytes(raw_data)
        st = os.stat(img)
        entry = image_media.ImageEntry(
            "RecentClips", "ev", "front.mp4", str(img), st.st_ino, 1,
            len(raw_data), len(raw_data), 1700000000, 2, True, [(0, len(raw_data))],
        )
        idx = image_media.ImageIndex(lambda: str(img))
        fadv_calls = []
        th_calls = []
        dst = self.root / "copied.mp4"
        with patch.object(idx, "verify_entry", return_value=True), \
             patch.object(image_media, "_FADV_DONTNEED", 4), \
             patch.object(os, "posix_fadvise", lambda fd, off, ln, adv: fadv_calls.append((off, ln, adv)), create=True):
            n = idx.copy_to_file(
                entry, str(dst),
                throttle_fn=lambda c, e: (th_calls.append(c), 0.0)[1],
                drop_cache=True, drop_src_cache=True,
            )
        self.assertEqual(n, len(raw_data))
        self.assertEqual(dst.read_bytes(), raw_data)
        self.assertGreaterEqual(len(th_calls), 2)
        self.assertGreaterEqual(len(fadv_calls), 2)  # dst + src extent

    def test_thumb_file_caps_ffmpeg_threads_to_2(self):
        cmds = []

        def fake_run(cmd, **kw):
            cmds.append(cmd)
            Path(cmd[-1]).write_bytes(b"\xff\xd8\xff\xe0fakejpg")
            return types.SimpleNamespace(returncode=0)

        fp = str(self.archive / "SentryClips" / "2026-12-01_10-00-00" / "2026-12-01_10-00-00-front.mp4")
        with patch.object(self.viewer.subprocess, "run", side_effect=fake_run):
            out = self.viewer.thumb_file(fp, ss_t=1.0)
        self.assertIsNotNone(out)
        self.assertEqual(len(cmds), 1)
        cmd = cmds[0]
        self.assertIn("-threads", cmd)
        self.assertEqual(cmd[cmd.index("-threads") + 1], "2")

    def test_aux_cache_bounded_eviction_and_stitch_protection(self):
        tdir = Path(self.viewer.THUMB_DIR)
        ldir = Path(self.viewer.TEL_DIR)
        sdir = Path(self.viewer.STITCH_DIR)
        tdir.mkdir(parents=True, exist_ok=True)
        ldir.mkdir(parents=True, exist_ok=True)
        sdir.mkdir(parents=True, exist_ok=True)

        now = time.time()
        # 5 old thumbs (each 100B) + 1 fresh thumb (<1h old, must be spared)
        for i in range(5):
            p = tdir / f"old{i}.jpg"
            p.write_bytes(b"x" * 100)
            os.utime(p, (now - 7200 - i * 100, now - 7200 - i * 100))
        fresh = tdir / "fresh.jpg"
        fresh.write_bytes(b"y" * 100)
        os.utime(fresh, (now - 60, now - 60))

        # 4 old tel jsons
        for i in range(4):
            p = ldir / f"t{i}.json"
            p.write_bytes(b"{}" * 50)
            os.utime(p, (now - 7200 - i * 100, now - 7200 - i * 100))

        # 1 active stitch job dir (must be spared) + 1 orphaned old stitch dir (must be removed)
        active_ex = sdir / "ex-job_active"
        active_ex.mkdir()
        (active_ex / "part.mp4").write_bytes(b"a" * 200)
        os.utime(active_ex, (now - 10000, now - 10000))
        orphan_ex = sdir / "ex-job_orphan"
        orphan_ex.mkdir()
        (orphan_ex / "junk.mp4").write_bytes(b"b" * 200)
        os.utime(orphan_ex, (now - 10000, now - 10000))

        self.viewer.STITCH_JOBS["job_active"] = {"state": "running", "path": str(sdir / "out_active.mp4")}
        try:
            with patch.object(self.viewer, "THUMB_MAX_BYTES", 250), \
                 patch.object(self.viewer, "THUMB_MAX_FILES", 10), \
                 patch.object(self.viewer, "TEL_MAX_BYTES", 150), \
                 patch.object(self.viewer, "TEL_MAX_FILES", 10):
                # Busy playback skips non-forced cleanup
                self.viewer.MEDIA_ACTIVE[0] = 1
                self.viewer._AUX_CACHE_CLEANUP_LAST[0] = 0.0
                self.assertEqual(self.viewer.cleanup_aux_caches(force=False), 0)
                self.viewer.MEDIA_ACTIVE[0] = 0

                freed = self.viewer.cleanup_aux_caches(force=True)
                self.assertGreater(freed, 0)
                self.assertTrue(fresh.exists(), "fresh thumb <1h must be preserved")
                self.assertLessEqual(sum(p.stat().st_size for p in tdir.glob("*.jpg")), 300)
                self.assertLessEqual(sum(p.stat().st_size for p in ldir.glob("*.json")), 150)
                self.assertTrue(active_ex.exists(), "active stitch job dir must never be deleted")
                self.assertFalse(orphan_ex.exists(), "orphaned old stitch dir must be pruned")
        finally:
            self.viewer.STITCH_JOBS.pop("job_active", None)


if __name__ == "__main__":
    unittest.main()
