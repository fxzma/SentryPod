"""Unit tests for Wave 3 quality, BT.709 colorimetry, HW4 aspect adaptation, 720p 4-slot, and 5-6 cam 24fps export."""
from http.client import HTTPConnection
import importlib.util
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

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
import vpu_codec


def _box(kind, payload):
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def _make_init(timescale=90000, tag=b"iso5"):
    mdhd = _box(b"mdhd", b"\x00\x00\x00\x00" + struct.pack(">IIII", 0, 0, timescale, 0) + b"\x00\x00\x00\x00")
    return _box(b"ftyp", tag + b"\x00\x00\x00\x01" + tag + b"dash") + _box(b"moov", _box(b"trak", _box(b"mdia", mdhd)))


class Wave3QualityAndVpuTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.root / "archive"
        self.cache = self.root / "cache"
        self.archive.mkdir()
        self.cache.mkdir()
        env = dict(
            TSF_ARCHIVE=str(self.archive),
            TSF_CACHE=str(self.cache),
            TSF_FFMPEG=str(self.root / "missing-ffmpeg"),
            TSF_AUTH_FILE=str(self.root / "auth.conf"),
            TSF_SETTINGS=str(self.root / "settings.json"),
            TSF_STITCH="1",
        )
        self.enterContext(patch.dict(os.environ, env))
        viewer_path = REPO_ROOT / "sentry-viewer.py"
        spec = importlib.util.spec_from_file_location("viewer_w3", viewer_path)
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.AUTH_ON = False

        self.server = self.enterContext(self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler))
        t = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(self.server.shutdown)

    def test_preview_target_profile_hw3_hw4_codec_and_idempotency(self):
        scales = self.viewer.RES_SCALE
        # HW3 (4:3) & unknown dimensions stay exact legacy dimensions; H.264 gets ~16% bitrate headroom
        self.assertEqual(vpu_codec.preview_target_profile("360p", "h265", 1280, 960, scales), (480, 352, 500))
        self.assertEqual(vpu_codec.preview_target_profile("360p", "h264", 1280, 960, scales), (480, 352, 580))
        self.assertEqual(vpu_codec.preview_target_profile("480p", "h265", 1280, 960, scales), (640, 480, 1200))
        self.assertEqual(vpu_codec.preview_target_profile("480p", "h264", 1280, 960, scales), (640, 480, 1400))
        self.assertEqual(vpu_codec.preview_target_profile("720p", "h265", 1280, 960, scales), (960, 720, 2400))
        self.assertEqual(vpu_codec.preview_target_profile("720p", "h264", 1280, 960, scales), (960, 720, 2800))
        self.assertEqual(vpu_codec.preview_target_profile("720p", "h265", 0, 0, scales), (960, 720, 2400))

        # HW4 (1448x938 and 2896x1876, ~1.544:1) keeps native aspect ratio, 16-aligned width, scaled bitrate
        for src_w, src_h in ((1448, 938), (2896, 1876)):
            p360 = vpu_codec.preview_target_profile("360p", "h265", src_w, src_h, scales)
            p480 = vpu_codec.preview_target_profile("480p", "h265", src_w, src_h, scales)
            p720 = vpu_codec.preview_target_profile("720p", "h265", src_w, src_h, scales)
            self.assertEqual(p360[:2], (544, 352))
            self.assertEqual(p480[:2], (736, 480))
            self.assertEqual(p720[:2], (1104, 720))
            self.assertGreater(p360[2], 500)
            self.assertGreater(p480[2], 1200)
            self.assertGreater(p720[2], 2400)
            # H.264 HW4 > H.265 HW4
            p720_264 = vpu_codec.preview_target_profile("720p", "h264", src_w, src_h, scales)
            self.assertEqual(p720_264[:2], (1104, 720))
            self.assertGreater(p720_264[2], p720[2])
            # All dimensions 16-aligned & VPU-safe, and idempotent when fed back (e.g. via s=WxH)
            for q, prof in (("360p", p360), ("480p", p480), ("720p", p720)):
                w, h, kbps = prof
                self.assertEqual(w % 16, 0)
                self.assertEqual(h % 16, 0)
                self.assertEqual(vpu_codec.preview_target_profile(q, "h265", w, h, scales), prof)

        # 16:9 (1920x1080) adapts cleanly to 624x352 / 848x480 / 1280x720
        self.assertEqual(vpu_codec.preview_target_profile("720p", "h265", 1920, 1080, scales)[:2], (1280, 720))
        self.assertEqual(vpu_codec.preview_target_profile("480p", "h265", 1920, 1080, scales)[:2], (848, 480))

    def test_shared_init_dimension_isolation_between_hw3_and_hw4(self):
        ev = self.archive / "SentryClips" / "2026-12-05_10-00-00"
        ev.mkdir(parents=True)
        clip_hw3 = ev / "2026-12-05_10-00-00-front.mp4"
        clip_hw4 = ev / "2026-12-05_10-00-00-back.mp4"
        clip_hw3.write_bytes(b"hw3")
        clip_hw4.write_bytes(b"hw4")

        init_hw3 = _make_init(90000, b"hw3a")
        init_hw4 = _make_init(90000, b"hw4b")
        hw4_w, hw4_h, hw4_k = vpu_codec.preview_target_profile("480p", "h265", 1448, 938, self.viewer.RES_SCALE)
        self.assertEqual((hw4_w, hw4_h), (736, 480))

        self.viewer._SHARED_INIT_MEM.clear()
        self.assertTrue(self.viewer._save_shared_init("480p", "h265", "hw", init_hw3))
        # HW4 lookup must NOT collide with HW3 640x480 shared init
        self.assertIsNone(self.viewer._get_shared_init("480p", "h265", "hw", width=hw4_w, height=hw4_h, kbps=hw4_k))

        def fake_fast_probe(fp, open_media_fn=None):
            if str(fp).endswith("-back.mp4"):
                return {"codec": "hevc", "width": 1448, "height": 938, "fps": 36.0}
            return {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0}

        hw_probe = {"hw_available": True, "binaries": {"transcode": True}}
        url_hw3 = "/media/SentryClips/2026-12-05_10-00-00/2026-12-05_10-00-00-front.mp4"
        url_hw4 = "/media/SentryClips/2026-12-05_10-00-00/2026-12-05_10-00-00-back.mp4"

        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            with patch.object(self.viewer, "media_duration", return_value=60.0), \
                 patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
                 patch.object(vpu_codec, "probe_vpu_status", return_value=hw_probe), \
                 patch.object(vpu_codec, "probe_mp4_stream_fast", side_effect=fake_fast_probe), \
                 patch.object(self.viewer, "_kick_preview_prestart"):
                # HW3 hits global shared init with s=640x480
                conn.request("GET", "/api/playback-preview/index.m3u8?" + urllib.parse.urlencode({
                    "file": url_hw3, "q": "480p", "codec": "h265", "at": "0",
                }))
                r = conn.getresponse()
                m3u8_hw3 = r.read().decode("utf-8")
                self.assertEqual(r.status, 200)
                self.assertIn("s=640x480", m3u8_hw3)

                # HW4 is cold -> emits per-clip init URI (with at=0), never reuses HW3 shared init
                conn.request("GET", "/api/playback-preview/index.m3u8?" + urllib.parse.urlencode({
                    "file": url_hw4, "q": "480p", "codec": "h265", "at": "0",
                }))
                r = conn.getresponse()
                m3u8_hw4_cold = r.read().decode("utf-8")
                self.assertEqual(r.status, 200)
                self.assertIn("&at=0\"", m3u8_hw4_cold)
                self.assertNotIn("s=640x480", m3u8_hw4_cold)

                # Once HW4 shared init is populated, HW4 gets its own s=736x480 immutable init
                self.assertTrue(self.viewer._save_shared_init(
                    "480p", "h265", "hw", init_hw4, width=hw4_w, height=hw4_h, kbps=hw4_k
                ))
                conn.request("GET", "/api/playback-preview/index.m3u8?" + urllib.parse.urlencode({
                    "file": url_hw4, "q": "480p", "codec": "h265", "at": "0",
                }))
                r = conn.getresponse()
                m3u8_hw4_warm = r.read().decode("utf-8")
                self.assertEqual(r.status, 200)
                self.assertIn("s=736x480", m3u8_hw4_warm)

                # Fetching init.mp4 with s=640x480 vs s=736x480 returns distinct exact bytes
                conn.request("GET", "/api/playback-preview/init.mp4?q=480p&codec=h265&m=hw&v=6-6&s=640x480")
                r = conn.getresponse()
                self.assertEqual((r.status, r.read()), (200, init_hw3))
                conn.request("GET", "/api/playback-preview/init.mp4?q=480p&codec=h265&m=hw&v=6-6&s=736x480")
                r = conn.getresponse()
                self.assertEqual((r.status, r.read()), (200, init_hw4))
        finally:
            conn.close()

    def test_bt709_color_metadata_across_sw_and_hw_mux_builders(self):
        for codec in ("h264", "h265"):
            sw_args = vpu_codec.sw_encode_args(codec, preset="superfast", kbps=1200, threads=2)
            for flag in ("-color_primaries", "bt709", "-color_trc", "-colorspace", "-color_range", "tv"):
                self.assertIn(flag, sw_args)

        fake_probe_legacy = {
            "hw_available": True, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "binaries": {"transcode": False},
        }
        si = {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0}
        plan = {
            "kf_sec": 0.0, "seek_arg": 0.0, "trim_sec": 0.0, "local_fps": 36.0,
            "demux_dur": 10.0, "has_ts": False, "pts_expr": "",
        }
        with patch.object(vpu_codec, "probe_video_stream", return_value=si), \
             patch.object(vpu_codec, "_plan_hw_window_detail", return_value=plan), \
             patch.object(vpu_codec, "ffmpeg_supports_hls_segment_options", return_value=True):
            var_cmd, used_hw = vpu_codec.build_variant_cmd(
                "/tmp/a.mp4", "/tmp/out.mp4", 640, 480, 1200, "hw", "h265",
                "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_legacy,
            )
            self.assertTrue(used_hw)
            self.assertIn("-color_primaries bt709 -color_trc bt709 -colorspace bt709 -color_range tv", var_cmd[-1])

            m4s_cmd, used_hw = vpu_codec.build_preview_parts_cmd(
                "/tmp/a.mp4", "/tmp/a.mp4", "/tmp/p-%d.m4s", 0, 4, 4.0, 1, 640, 480, 1200, "m4s",
                "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_legacy,
                init_path="/tmp/init.mp4", playlist_path="/tmp/p.m3u8",
            )
            self.assertTrue(used_hw)
            self.assertIn("-color_primaries bt709", m4s_cmd[-1])

            mp4_cmd, used_hw = vpu_codec.build_preview_parts_cmd(
                "/tmp/a.mp4", "/tmp/a.mp4", "/tmp/p-%d.mp4", 0, 4, 4.0, 1, 640, 480, 1200, "mp4",
                "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_legacy,
            )
            self.assertTrue(used_hw)
            self.assertIn("-color_primaries bt709", mp4_cmd[-1])

            push_cmd, used_hw = vpu_codec.build_push_video_cmd(
                "/tmp/a.mp4", "/tmp/a.mp4", "/tmp/push.mp4", 0.0, 15.0, 640, 480, 1200, "/tmp/wm.ass", "/tmp/fonts",
                "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_legacy,
            )
            self.assertTrue(used_hw)
            self.assertIn("-color_primaries bt709", push_cmd[-1])

            sgl_cmd = vpu_codec.build_export_single_hw_cmd(
                "/tmp/a.mp4", "/tmp/a.mp4", "/tmp/sgl.mp4", 0.0, 10.0, 960, 720, 24, "/tmp/wm.ass", "/tmp/fonts",
                "h265", "720p", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_legacy,
            )
            self.assertIsNotNone(sgl_cmd)
            self.assertIn("-color_primaries bt709", sgl_cmd[-1])
            self.assertIn("flags=area", sgl_cmd[-1])

    def test_720p_dynamic_hw_preview_slots_and_lru_trim(self):
        trim_calls = []
        mem_seq = [400000, 470000]

        def fake_trim(max_bytes=0):
            trim_calls.append(max_bytes)

        with patch.object(vpu_codec, "probe_vpu_status", return_value={"hw_available": True}), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_mem_available_kb", side_effect=mem_seq), \
             patch.object(self.viewer, "_preview_lru_trim", side_effect=fake_trim):
            old_bytes = self.viewer._PREVIEW_LRU_BYTES[0]
            self.viewer._PREVIEW_LRU_BYTES[0] = 64 * 1024 * 1024
            try:
                # Starts at 400MB < 450MB -> trims LRU -> jumps to 470MB -> unlocks 4 slots!
                self.assertEqual(self.viewer._hw_preview_slots("hw", "720p", 0), 4)
                self.assertEqual(trim_calls, [32 * 1024 * 1024])
            finally:
                self.viewer._PREVIEW_LRU_BYTES[0] = old_bytes

    def test_multicam_hw_export_pure_2_4_vs_heterogeneous_5_6_and_priority(self):
        fake_probe = {
            "hw_available": True, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "binaries": {"transcode": True},
        }
        plan = {
            "kf_sec": 0.0, "seek_arg": 0.0, "trim_sec": 0.0, "local_fps": 36.0,
            "demux_dur": 11.0, "has_ts": False, "pts_expr": "",
        }
        cams6 = [
            ("/a/2026-12-05_07-21-36-left_pillar.mp4", "/a/2026-12-05_07-21-36-left_pillar.mp4", 0.0, 10.0),
            ("/a/2026-12-05_07-21-36-right_pillar.mp4", "/a/2026-12-05_07-21-36-right_pillar.mp4", 0.0, 10.0),
            ("/a/2026-12-05_07-21-36-left_repeater.mp4", "/a/2026-12-05_07-21-36-left_repeater.mp4", 0.0, 10.0),
            ("/a/2026-12-05_07-21-36-right_repeater.mp4", "/a/2026-12-05_07-21-36-right_repeater.mp4", 0.0, 10.0),
            ("/a/2026-12-05_07-21-36-front.mp4", "/a/2026-12-05_07-21-36-front.mp4", 0.0, 10.0),
            ("/a/2026-12-05_07-21-36-back.mp4", "/a/2026-12-05_07-21-36-back.mp4", 0.0, 10.0),
        ]

        def fake_probe_stream(inp, ffprobe_bin, fp=None, open_media_fn=None):
            if "front" in str(inp):
                return {"codec": "hevc", "width": 2896, "height": 1876, "fps": 36.0}
            if "back" in str(inp):
                return {"codec": "h264", "width": 1448, "height": 938, "fps": 36.0}
            if "left_repeater" in str(inp):
                return {"codec": "hevc", "width": 1448, "height": 938, "fps": 36.0}
            return {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0}

        cells6 = [(320, 240)] * 6
        pos6 = [(0, 0), (320, 0), (0, 240), (320, 240), (0, 480), (320, 480)]
        with patch.object(vpu_codec, "probe_video_stream", side_effect=fake_probe_stream), \
             patch.object(vpu_codec, "_plan_hw_window_detail", return_value=plan):
            cmd6 = vpu_codec.build_export_multicam_hw_cmd(
                cams6, "/tmp/t6", "/tmp/out6.mp4", cells6, pos6, 640, 720, 24,
                "/tmp/wm.ass", "/tmp/fonts", "h265", "720p", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
                probe=fake_probe, max_kbps=900,
            )
            self.assertIsNotNone(cmd6)
            script6 = cmd6[-1]
            # Exactly 4 HW decoder FIFOs, 2 SW inputs fed directly into xstack
            self.assertEqual(script6.count("mkfifo "), 4)
            self.assertIn("-filter_threads 2", script6)
            self.assertIn("xstack=inputs=6", script6)
            self.assertIn("-color_primaries bt709", script6)
            # HEVC front (idx 4), HEVC left_repeater (idx 2), higher-res back (idx 5), and left_pillar (idx 0) get HW FIFOs
            for hw_idx in (4, 2, 5, 0):
                self.assertIn(f"hwc{hw_idx}.fifo", script6)
            # right_pillar (idx 1) and right_repeater (idx 3) take the 2 SW A76 decode slots
            for sw_idx in (1, 3):
                self.assertNotIn(f"hwc{sw_idx}.fifo", script6)
            self.assertIn("2026-12-05_07-21-36-right_pillar.mp4", script6)
            self.assertIn("2026-12-05_07-21-36-right_repeater.mp4", script6)
            # max_kbps cap honored (clamps 1350 kbps -> 900 kbps -> 900000 bps)
            self.assertIn(" 900000 2 24", script6)

            # 4-cam stays 100% pure HW decode (4 FIFOs, -filter_threads 1)
            cmd4 = vpu_codec.build_export_multicam_hw_cmd(
                cams6[:4], "/tmp/t4", "/tmp/out4.mp4", [(480, 360)] * 4,
                [(0, 0), (480, 0), (0, 360), (480, 360)], 960, 720, 24,
                "", "/tmp/fonts", "h265", "720p", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
                probe=fake_probe,
            )
            self.assertIsNotNone(cmd4)
            self.assertEqual(cmd4[-1].count("mkfifo "), 4)
            self.assertIn("-filter_threads 1", cmd4[-1])

            # >6 cams still returns None cleanly
            self.assertIsNone(vpu_codec.build_export_multicam_hw_cmd(
                cams6 + [cams6[0]], "/tmp/t7", "/tmp/out7.mp4", [(320, 240)] * 7,
                pos6 + [(0, 720)], 640, 960, 24, "", "", "h265", "720p",
                "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe,
            ))

    def test_export_worker_uses_24fps_6cam_hw_8align_and_feishu_cap(self):
        captured = {}

        def fake_multi(cam_items, tmpdir, out_path, cells, positions, ow, oh, fps,
                       ass_path, font_dir, codec, quality, ffmpeg_bin, ffprobe_bin,
                       open_media_fn=None, probe=None, max_hw_dec=4, max_kbps=None):
            captured.update(
                n=len(cam_items), ow=ow, oh=oh, fps=fps, codec=codec,
                quality=quality, max_kbps=max_kbps, cells=cells,
            )
            # Return a harmless command that writes out_path so export_worker succeeds
            return [sys.executable, "-c", f"open({out_path!r}, 'wb').write(b'ok-mp4')"]

        ev = self.archive / "SavedClips" / "2026-12-05_07-20-00"
        ev.mkdir(parents=True)
        paths = []
        for c in ("front", "back", "left_repeater", "right_repeater", "left_pillar", "right_pillar"):
            p = ev / f"2026-12-05_07-20-00-{c}.mp4"
            p.write_bytes(b"src")
            paths.append([(str(p), 0.0, 120.0)])

        out_mp4 = self.root / "out_6cam.mp4"
        job_id = "w3-6cam-test"
        with self.viewer.STITCH_LOCK:
            self.viewer.STITCH_JOBS[job_id] = {"state": "running", "pct": 0, "cancel": threading.Event()}

        # Test HW4 6-cam 480p with Feishu push (120s -> must cap kbps < 1900 and align OW/OH % 8 == 0!)
        with patch.object(self.viewer, "probe_size", return_value=(1448, 938)), \
             patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
             patch.object(vpu_codec, "build_export_multicam_hw_cmd", side_effect=fake_multi), \
             patch.object(self.viewer, "notify_conf", return_value={}), \
             patch.object(self.viewer, "_dm_ready", return_value=True), \
             patch.object(self.viewer, "_feishu_upload_file", return_value="fk1"), \
             patch.object(self.viewer, "_feishu_send_media"), \
             patch.object(self.viewer, "_feishu_send_dm"), \
             patch.object(self.viewer, "_feishu_card", return_value={}):
            self.viewer._export_worker(
                job_id, paths, str(out_mp4), 120.0, False, q="480p",
                push_info={"cat": "SavedClips", "name": "2026-12-05_07-20-00"},
            )

        self.assertEqual(captured["n"], 6)
        self.assertEqual(captured["fps"], 24)
        self.assertEqual(captured["ow"] % 8, 0)
        self.assertEqual(captured["oh"] % 8, 0)
        self.assertIsNotNone(captured["max_kbps"])
        self.assertLessEqual(captured["max_kbps"], 1900)
        self.assertGreaterEqual(captured["max_kbps"], 450)
        self.assertEqual(self.viewer.STITCH_JOBS[job_id]["state"], "done")

        # Also verify VID_Q upgraded targets
        self.assertEqual(self.viewer.VID_Q["720p"], (720, 2200))
        self.assertEqual(self.viewer.VID_Q["480p"], (480, 1200))
        self.assertEqual(self.viewer.VID_Q["360p"], (360, 550))

    def test_vpu_transcode_binary_present_and_no_source_leaked(self):
        bin_p = REPO_ROOT / "vpu-runtime" / "bin" / "vpu_transcode"
        self.assertTrue(bin_p.is_file(), "compiled vpu_transcode binary must exist")
        head = bin_p.read_bytes()[:4]
        self.assertEqual(head, b"\x7fELF", "vpu_transcode must be a compiled ELF binary")
        for p in (REPO_ROOT / "vpu-runtime").rglob("*"):
            self.assertNotIn(p.suffix.lower(), (".c", ".h", ".cc", ".cpp"), f"source file leaked: {p}")


if __name__ == "__main__":
    unittest.main()
