"""Unit and HTTP API regression tests for VPU hardware/software video codec switching."""
from http.client import HTTPConnection
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
import urllib.parse

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import vpu_codec


def _box(typ, payload):
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def _make_minimal_mp4(timescale=36000, frame_delta=1000, total_frames=180, key_interval=18):
    """Build a minimal valid MP4 moov box with mdhd + stts + stss + avcC for keyframe parser tests."""
    mdhd = _box(b"mdhd", struct.pack(">4sIIIIHH", b"\x00\x00\x00\x00", 0, 0, timescale, frame_delta * total_frames, 0, 0))
    stsd = _box(b"stsd", b"\x00\x00\x00\x00\x00\x00\x00\x01" + _box(b"avc1", b"\x00" * 78 + _box(b"avcC", b"\x01\x4d\x40\x29\xff")))
    stts = _box(b"stts", struct.pack(">4sIII", b"\x00\x00\x00\x00", 1, total_frames, frame_delta))
    kf_indices = list(range(1, total_frames + 1, key_interval))
    stss = _box(b"stss", struct.pack(">4sI", b"\x00\x00\x00\x00", len(kf_indices)) + struct.pack(">%dI" % len(kf_indices), *kf_indices))
    stbl = _box(b"stbl", stsd + stts + stss)
    minf = _box(b"minf", stbl)
    mdia = _box(b"mdia", mdhd + minf)
    trak = _box(b"trak", mdia)
    moov = _box(b"moov", trak)
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isom")
    return ftyp + moov


class VpuCodecUnitTest(unittest.TestCase):
    def test_normalization_and_mime_strings(self):
        self.assertEqual(vpu_codec.normalize_decode_mode("HW"), "hw")
        self.assertEqual(vpu_codec.normalize_decode_mode("sw"), "sw")
        self.assertEqual(vpu_codec.normalize_decode_mode("invalid"), "hw")
        self.assertEqual(vpu_codec.normalize_video_codec("HEVC"), "h265")
        self.assertEqual(vpu_codec.normalize_video_codec("h.265"), "h265")
        self.assertEqual(vpu_codec.normalize_video_codec("h264"), "h264")
        self.assertEqual(vpu_codec.normalize_video_codec("unknown"), "h265")

        self.assertIn("hvc1.", vpu_codec.preview_mime("480p", "h265", hw=True))
        self.assertIn("avc1.4D4029", vpu_codec.preview_mime("480p", "h264", hw=True))
        self.assertIn("avc1.42C01E", vpu_codec.preview_mime("480p", "h264", hw=False))
        self.assertIn("avc1.42C01F", vpu_codec.preview_mime("720p", "h264", hw=False))

    def test_can_hw_half_scale_rules(self):
        # Tesla 1280x960 -> 640x480 / 480x360 uses VPU hardware 1/2 downscale
        self.assertEqual(vpu_codec.can_hw_half_scale(1280, 960, 640, 480), (640, 480))
        self.assertEqual(vpu_codec.can_hw_half_scale(1280, 960, 480, 360), (640, 480))
        # 720p (960x720) needs > 640x480 so uses full-res VPU decode
        self.assertIsNone(vpu_codec.can_hw_half_scale(1280, 960, 960, 720))
        # Non-32-aligned source (e.g. HW4 1448x938) disables HW 1/2 scale cleanly
        self.assertIsNone(vpu_codec.can_hw_half_scale(1448, 938, 640, 480))

    def test_find_keyframe_before_mp4(self):
        with tempfile.TemporaryDirectory() as td:
            mp4 = Path(td) / "clip.mp4"
            mp4.write_bytes(_make_minimal_mp4(timescale=36000, frame_delta=1000, total_frames=180, key_interval=18))
            # Keyframes are at 0.0, 0.5, 1.0, 1.5, 2.0, ...
            self.assertEqual(vpu_codec.find_keyframe_before(str(mp4), 0.0), (0.0, 0.0, 0.0))
            kf, seek_arg, trim = vpu_codec.find_keyframe_before(str(mp4), 2.25)
            self.assertAlmostEqual(kf, 2.0, places=3)
            self.assertGreater(seek_arg, 2.0)
            self.assertLess(seek_arg, 2.5)
            self.assertAlmostEqual(trim, 0.25, places=3)

    def test_hw_and_sw_pipeline_builders(self):
        fake_probe_ok = {
            "hw_available": True,
            "hw_reason": "",
            "kernel": vpu_codec.EXPECTED_KERNEL,
            "expected_kernel": vpu_codec.EXPECTED_KERNEL,
            "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android",
            "chroot_dir": "/opt/sentrypod-vpu",
            "loader_present": True,
            "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True},
            "libs_ok": True,
        }
        fake_probe_no = dict(fake_probe_ok, hw_available=False, hw_reason="no device")
        si_264 = {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0}
        si_265 = {"codec": "hevc", "width": 1280, "height": 960, "fps": 36.0}

        # 1. HW 480p H.265 variant uses VPU 1/2 downscale (1280 960 640 480) + vpu_h265_enc + hvc1
        cmd, used_hw = vpu_codec.build_variant_cmd(
            "/clip.mp4", "/out.tmp", 640, 480, 500, "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            src_info=si_264, probe=fake_probe_ok,
        )
        self.assertTrue(used_hw)
        script = cmd[-1]
        self.assertIn("unset LD_PRELOAD LD_LIBRARY_PATH", script)
        self.assertIn("vpu_h264_dec 1280 960 640 480", script)
        self.assertIn("vpu_h265_enc 640 480 24 500000 2 48", script)
        self.assertIn("-map 0:v:0", script)
        self.assertIn("-tag:v hvc1", script)

        # 1a. HW segmented preview uses low-latency probe/flush flags and explicit yuv_fmt=2 + gop=24
        with patch.object(vpu_codec, "ffmpeg_supports_hls_segment_options", return_value=True):
            hw_prev, used_hw_prev = vpu_codec.build_preview_parts_cmd(
                "/clip.mp4", "/clip.mp4", "/tmp/p_%d.m4s", 0, 4, 4.0, 1, 640, 480, 500, "m4s",
                "hw", "h264", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", src_info=si_264, probe=fake_probe_ok,
                init_path="/tmp/init.mp4", playlist_path="/tmp/p.m3u8",
            )
        self.assertTrue(used_hw_prev)
        self.assertIn("vpu_h264_enc 640 480 24 500000 2 24", hw_prev[-1])
        self.assertIn("-probesize 262144", hw_prev[-1])
        self.assertIn("-analyzeduration 50000", hw_prev[-1])
        self.assertIn("-flush_packets 1", hw_prev[-1])
        # Regression guard: -fflags +nobuffer discards probed packets and breaks tail/short fMP4s
        self.assertNotIn("+nobuffer", hw_prev[-1])

        # 1b. SW H.265 segmented preview disables B-frames & open-GOP so every GOP starts with strict IDR
        sw_prev, _ = vpu_codec.build_preview_parts_cmd(
            "/clip.mp4", "/clip.mp4", "/tmp/p_%d.m4s", 0, 4, 4.0, 1, 640, 480, 500, "m4s",
            "sw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_no,
            init_path="/tmp/init.mp4", playlist_path="/tmp/p.m3u8",
        )
        self.assertTrue(any("bframes=0" in str(a) and "open-gop=0" in str(a) for a in sw_prev))

        # 1c. probe_video_stream accepts FFmpeg subfile protocol without calling os.stat on the URL
        fake_ffprobe_out = json.dumps({"streams": [{"codec_name": "h264", "width": 1280, "height": 960, "avg_frame_rate": "36/1"}]})
        with patch.object(vpu_codec.os.path, "isfile", return_value=True), \
             patch.object(vpu_codec.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout=fake_ffprobe_out)):
            si_sub = vpu_codec.probe_video_stream("subfile,,start,100,end,200,,:/mnt/mmc/tesla-sentry/teslacam.img", "/usr/bin/ffprobe")
        self.assertEqual(si_sub, {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0})

        # 2. HW 720p from HEVC source uses vpu_h265_dec full-res + vpu_h264_enc
        cmd2, used_hw2 = vpu_codec.build_variant_cmd(
            "/clip.mp4", "/out.tmp", 960, 720, 900, "hw", "h264", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            src_info=si_265, probe=fake_probe_ok,
        )
        self.assertTrue(used_hw2)
        self.assertIn("vpu_h265_dec 1280 960 ", cmd2[-1])
        self.assertIn("vpu_h264_enc 960 720 24 900000", cmd2[-1])

        # 3. HW unavailable falls back to SW libx265/libx264 cleanly
        cmd_fb, used_fb = vpu_codec.build_variant_cmd(
            "/clip.mp4", "/out.tmp", 640, 480, 500, "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            src_info=si_264, probe=fake_probe_no,
        )
        self.assertFalse(used_fb)
        self.assertIn("libx265", cmd_fb)
        self.assertIn("hvc1", cmd_fb)

        # 4. Explicit SW H.264 uses libx264
        cmd_sw, used_sw = vpu_codec.build_variant_cmd(
            "/clip.mp4", "/out.tmp", 640, 480, 500, "sw", "h264", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            src_info=si_264, probe=fake_probe_ok,
        )
        self.assertFalse(used_sw)
        self.assertIn("libx264", cmd_sw)

        # 5. 4-cam HW grid uses 4 parallel VPU 1/2 downscale decoders + xstack + VPU HW encode
        with patch.object(vpu_codec, "probe_video_stream", return_value=si_264):
            cam_items = [("/c%d.mp4" % i, "/c%d.mp4" % i, 0.0, 10.0) for i in range(4)]
            cells = [(640, 480)] * 4
            pos = [(0, 0), (640, 0), (0, 480), (640, 480)]
            gcmd = vpu_codec.build_export_multicam_hw_cmd(
                cam_items, "/tmp/t", "/tmp/out.mp4", cells, pos, 1280, 960, 15, "", "",
                "h265", "orig", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_ok,
            )
        self.assertIsNotNone(gcmd)
        gscript = gcmd[-1]
        self.assertEqual(gscript.count("vpu_h264_dec 1280 960 640 480"), 4)
        self.assertIn("xstack=inputs=4", gscript)
        self.assertIn("vpu_h265_enc 1280 960 15", gscript)
        self.assertIn("-tag:v hvc1", gscript)

    def test_vpu_runtime_contains_only_compiled_artifacts_no_source(self):
        vpu_dir = REPO / "vpu-runtime"
        self.assertTrue(vpu_dir.is_dir(), "vpu-runtime directory missing")
        forbidden_ext = {".c", ".h", ".cc", ".cpp", ".hpp", ".S", ".patch", ".diff"}
        files = [p for p in vpu_dir.rglob("*") if p.is_file()]
        self.assertGreaterEqual(len(files), 12)
        for p in files:
            self.assertNotIn(p.suffix.lower(), forbidden_ext, f"Source file leaked into public repo: {p}")
            self.assertNotIn(p.name.lower(), ("makefile", "kbuild"))
        # Kernel modules must have DWARF, unneeded symbols, and non-runtime sections stripped before committing
        for ko_name in ("sprd-ion.ko", "sprd-vpu-pw-domain.ko", "vpu.ko", "sch_fq.ko", "tcp_bbr.ko"):
            ko_raw = (vpu_dir / "ko" / ko_name).read_bytes()
            self.assertEqual(ko_raw[:4], b"\x7fELF", f"Not an ELF module: {ko_name}")
            for junk in (
                b".debug_info", b".debug_line", b".debug_str",
                b".comment", b".llvm_addrsig", b".note.gnu.build-id",
                b"Ubuntu clang", b"/src/ext-bbr",
            ):
                self.assertNotIn(junk, ko_raw, f"Non-runtime section/string {junk!r} leaked in {ko_name}")
        # All compiled CLI binaries must be path-decoupled and stripped (no .symtab / DWARF / .comment / build-id)
        for bname in vpu_codec.VPU_BINARIES:
            raw = (vpu_dir / "bin" / bname).read_bytes()
            self.assertEqual(raw[:4], b"\x7fELF", f"Not an ELF binary: {bname}")
            for junk in (
                b"sentrypod", b"vpu-poc", b"private-src",
                b".symtab", b".debug_info", b".comment", b".note.gnu.build-id", b"Ubuntu clang",
            ):
                self.assertNotIn(junk, raw, f"Non-runtime symbol/section/string {junk!r} in {bname}")
            self.assertIn(b"$ORIGIN", raw, f"Missing $ORIGIN RUNPATH in {bname}")

    def test_vpu_loader_decoupled_and_dev_sync_checks_major_minor(self):
        loader = (REPO / "scripts" / "vpu-load.sh").read_text(encoding="utf-8")
        self.assertNotIn("TSF_", loader)
        self.assertNotIn("sentrypod", loader)
        self.assertIn("sync_chardev", loader)
        self.assertIn("VPU_RUNTIME_DIR", loader)
        self.assertIn("VPU_CHROOT_TARGET", loader)
        self.assertIn("VPU_DEV_MODE", loader)

        # _dev_synced must detect major:minor drift between host, chroot, and kernel sysfs
        with patch.object(vpu_codec, "_char_dev_rdev", side_effect=[(10, 112), (10, 112)]), \
             patch.object(vpu_codec, "_sysfs_misc_rdev", return_value=(10, 112)):
            self.assertTrue(vpu_codec._dev_synced("/dev/vpu_enc0", "/opt/mu300/android/dev/vpu_enc0"))
        with patch.object(vpu_codec, "_char_dev_rdev", side_effect=[(10, 112), (10, 107)]), \
             patch.object(vpu_codec, "_sysfs_misc_rdev", return_value=(10, 112)):
            self.assertFalse(vpu_codec._dev_synced("/dev/vpu_enc0", "/opt/mu300/android/dev/vpu_enc0"))
        # Also detect drift when /dev and chroot /dev are bind-mounted together but stale vs sysfs
        with patch.object(vpu_codec, "_char_dev_rdev", side_effect=[(10, 99), (10, 99)]), \
             patch.object(vpu_codec, "_sysfs_misc_rdev", return_value=(10, 112)):
            self.assertFalse(vpu_codec._dev_synced("/dev/vpu_enc0", "/opt/mu300/android/dev/vpu_enc0"))

    def test_kill_proc_tree_anti_suicide_and_run_cmd_tree_timeout(self):
        # Must NEVER call os.killpg when child shares caller's process group (anti-suicide guard)
        killpg_calls = []
        proc_calls = []

        class FakeProc:
            def __init__(self, pid):
                self.pid = pid
                self._exited = False
            def terminate(self):
                proc_calls.append("terminate")
                self._exited = True
            def kill(self):
                proc_calls.append("kill")
                self._exited = True
            def poll(self):
                return 0 if self._exited else None

        fake_os = types.SimpleNamespace(
            name="posix",
            killpg=lambda pgid, sig: killpg_calls.append((pgid, sig)),
            getpgid=lambda pid: 4242 if pid == 100 else 9999,
            getpgrp=lambda: 4242,
        )
        with patch.object(vpu_codec, "os", fake_os):
            vpu_codec.kill_proc_tree(FakeProc(100), grace=0.05)
            self.assertEqual(killpg_calls, [])
            self.assertEqual(proc_calls, ["terminate"])

            proc_calls.clear()
            vpu_codec.kill_proc_tree(FakeProc(200), grace=0.05)
            # FakeProc(200) stays alive on SIGTERM -> escalates to SIGKILL, both targeting pgid 9999
            self.assertEqual([pg for pg, _ in killpg_calls], [9999, 9999])

        # run_cmd_tree must invoke kill_proc_tree on TimeoutExpired
        killed = []
        class TimeoutProc:
            pid = 321
            returncode = -9
            def __init__(self):
                self._n = 0
            def communicate(self, timeout=None):
                self._n += 1
                if self._n == 1:
                    raise vpu_codec.subprocess.TimeoutExpired(["x"], timeout)
                return b"", b"timed out"
            def kill(self):
                pass

        with patch.object(vpu_codec.subprocess, "Popen", return_value=TimeoutProc()), \
             patch.object(vpu_codec, "kill_proc_tree", side_effect=lambda p: killed.append(p.pid)):
            with self.assertRaises(vpu_codec.subprocess.TimeoutExpired):
                vpu_codec.run_cmd_tree(["echo", "hi"], timeout=0.01)
        self.assertEqual(killed, [321])


class VideoCodecApiTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.root / "archive"
        ev = self.archive / "SentryClips" / "2026-12-01_06-00-00"
        ev.mkdir(parents=True)
        (ev / "2026-12-01_06-00-00-front.mp4").write_bytes(_make_minimal_mp4())
        (ev / "event.json").write_text("{}", encoding="utf-8")

        env = dict(
            TSF_ARCHIVE=str(self.archive),
            TSF_CACHE=str(self.root / "cache"),
            TSF_AUTH_FILE=str(self.root / "auth.conf"),
            TSF_SETTINGS=str(self.root / "settings.json"),
        )
        self.enterContext(patch.dict(os.environ, env))
        spec = importlib.util.spec_from_file_location("vc_viewer", REPO / "sentry-viewer.py")
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.AUTH_ON = False
        self._capable_ffmpeg = {
            "bin": "/usr/bin/ffmpeg", "present": True,
            "version_line": "ffmpeg version 7.0.2-static https://johnvansickle.com/ffmpeg/",
            "version": "7.0.2-static", "hls_segment_options": True,
            "hybrid_supported": True, "reason": "",
        }
        self._real_probe_ffmpeg = vpu_codec.probe_ffmpeg_capabilities
        self.enterContext(patch.object(
            vpu_codec, "probe_ffmpeg_capabilities", side_effect=lambda *a, **kw: dict(self._capable_ffmpeg)
        ))

        self.server = self.enterContext(self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler))
        t = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(self.server.shutdown)

    def req(self, method, path, body=None):
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            headers = {"Content-Type": "application/json"} if body is not None else {}
            payload = json.dumps(body).encode("utf-8") if body is not None else None
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_video_codec_get_post_persistence_and_validation(self):
        fake_probe = {
            "hw_available": True, "hw_reason": "", "kernel": "5.4.254-gb50db5b6224c",
            "expected_kernel": "5.4.254-gb50db5b6224c", "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/sentrypod-vpu",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True},
            "libs_ok": True,
        }
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value=fake_probe), \
             patch.object(self.viewer.vpu_codec, "ensure_vpu_ready", return_value=True):
            st, d0 = self.req("GET", "/api/video-codec")
            self.assertEqual(st, 200)
            self.assertEqual((d0["mode"], d0["codec"], d0["effective_mode"]), ("hw", "h265", "hw"))

            st, d1 = self.req("POST", "/api/video-codec", {"mode": "sw", "codec": "h264"})
            self.assertEqual(st, 200)
            self.assertTrue(d1["ok"])
            self.assertEqual((d1["mode"], d1["codec"], d1["effective_mode"]), ("sw", "h264", "sw"))

            # Persisted into settings.json and reflected by /api/settings
            st_s, s_data = self.req("GET", "/api/settings")
            self.assertEqual(st_s, 200)
            self.assertEqual(s_data["video_decode_mode"], "sw")
            self.assertEqual(s_data["video_codec"], "h264")

            # Switch back to hw + h265
            st2, d2 = self.req("POST", "/api/video-codec", {"mode": "hw", "codec": "h265"})
            self.assertEqual(st2, 200)
            self.assertEqual((d2["mode"], d2["codec"], d2["effective_mode"]), ("hw", "h265", "hw"))

            # Reject invalid inputs
            st_bad, bad = self.req("POST", "/api/video-codec", {"mode": "gpu"})
            self.assertEqual(st_bad, 400)
            self.assertFalse(bad["ok"])
            st_bad2, bad2 = self.req("POST", "/api/video-codec", {"codec": "vp9"})
            self.assertEqual(st_bad2, 400)
            self.assertFalse(bad2["ok"])

    def test_playback_source_hevc_negotiation_and_variant_key_separation(self):
        fp = str(self.archive / "SentryClips" / "2026-12-01_06-00-00" / "2026-12-01_06-00-00-front.mp4")
        self.viewer.save_settings({"video_decode_mode": "hw", "video_codec": "h264"})
        p_hw264 = self.viewer._variant_path(fp, "480p")
        self.viewer.save_settings({"video_decode_mode": "hw", "video_codec": "h265"})
        p_hw265 = self.viewer._variant_path(fp, "480p")
        self.viewer.save_settings({"video_decode_mode": "sw", "video_codec": "h265"})
        p_sw265 = self.viewer._variant_path(fp, "480p")
        self.assertEqual(len({p_hw264, p_hw265, p_sw265}), 3)

        fake_probe = {
            "hw_available": True, "hw_reason": "", "kernel": "5.4.254-gb50db5b6224c",
            "expected_kernel": "5.4.254-gb50db5b6224c", "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/sentrypod-vpu",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True},
            "libs_ok": True,
        }
        self.viewer.save_settings({"video_decode_mode": "hw", "video_codec": "h265"})
        url = "/media/SentryClips/2026-12-01_06-00-00/2026-12-01_06-00-00-front.mp4"
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value=fake_probe), \
             patch.object(self.viewer.os, "access", return_value=True), \
             patch.object(self.viewer, "preview_cores", return_value=3):
            st1, d_hevc = self.req("GET", f"/api/playback-source?file={url}&q=480p&parts=1&hevc=1")
            st2, d_nohevc = self.req("GET", f"/api/playback-source?file={url}&q=480p&parts=1&hevc=0")
        self.assertEqual(st1, 200)
        self.assertEqual(d_hevc["codec"], "h265")
        self.assertIn("hvc1.", d_hevc["mime"])
        self.assertEqual(d_hevc["engine"], "hw")
        self.assertEqual(st2, 200)
        self.assertEqual(d_nohevc["codec"], "h264")
        self.assertIn("avc1.4D4029", d_nohevc["mime"])

    def test_valid_preview_part_rejects_header_only_fmp4(self):
        tfdt = _box(b"tfdt", b"\x00\x00\x00\x00" + struct.pack(">I", 0))
        trun = _box(b"trun", b"\x00\x00\x00\x00" + struct.pack(">I", 24))
        empty_fmp4 = _box(b"ftyp", b"iso5\x00\x00\x02\x00iso5iso6") + _box(b"moov", b"\x00" * 16)
        valid_m4s = _box(b"moof", _box(b"traf", tfdt + trun)) + _box(b"mdat", b"\x00" * 16)
        self.assertFalse(self.viewer._valid_preview_bytes(b"", "m4s"))
        self.assertFalse(self.viewer._valid_preview_bytes(empty_fmp4, "m4s"))
        self.assertFalse(self.viewer._valid_preview_bytes(valid_m4s, "mp4"))
        self.assertTrue(self.viewer._valid_preview_bytes(valid_m4s, "m4s"))
        bad_path = self.root / "bad.m4s"
        good_path = self.root / "good.m4s"
        bad_path.write_bytes(empty_fmp4)
        good_path.write_bytes(valid_m4s)
        self.assertFalse(self.viewer._valid_preview_part(str(bad_path), "m4s"))
        self.assertTrue(self.viewer._valid_preview_part(str(good_path), "m4s"))

    def test_ota_vpu_runtime_manifest_sync_idempotency_and_elf_validation(self):
        # 1. OTA_VPU_FILES must cover every single compiled artifact under vpu-runtime/
        vpu_dir = REPO / "vpu-runtime"
        repo_rels = sorted(
            "vpu-runtime/" + p.relative_to(vpu_dir).as_posix()
            for p in vpu_dir.rglob("*") if p.is_file()
        )
        manifest_rels = sorted(entry[0] for entry in self.viewer.OTA_VPU_FILES)
        self.assertEqual(manifest_rels, repo_rels)

        # 2. Simulate full OTA VPU sync into a fresh TSF_DIR (reads real binaries from REPO)
        tsf_dir = self.root / "tsf_ota"
        tsf_dir.mkdir()
        served = {}
        for rel, _dest_rel, _minsz, _is_exec in self.viewer.OTA_VPU_FILES:
            served[rel] = (REPO / rel).read_bytes()
        served["scripts/vpu-load.sh"] = (REPO / "scripts" / "vpu-load.sh").read_bytes()

        def fake_http_get(url, timeout=10, limit=8 << 20):
            path = url.split("://", 1)[1].split("/", 1)[1].split("?", 1)[0]
            if path in served:
                return served[path]
            raise OSError("404 " + path)

        ready_calls = []
        with patch.dict(os.environ, {"TSF_DIR": str(tsf_dir), "TSF_OTA_FORCE_VPU": "1"}), \
             patch.object(self.viewer, "_http_get", side_effect=fake_http_get), \
             patch.object(self.viewer.vpu_codec, "ensure_vpu_ready", side_effect=lambda force=False: ready_calls.append(force) or True), \
             patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value={"hw_available": True}):
            self.assertTrue(self.viewer._ota_vpu_files_missing(str(tsf_dir)))
            upd1, fail1 = self.viewer._ota_sync_vpu_runtime(base="https://mirror.example", sync_loader=True)
            self.assertEqual(fail1, 0)
            self.assertEqual(len(upd1), 1 + len(self.viewer.OTA_VPU_FILES))  # vpu-load.sh + all vpu-runtime artifacts
            self.assertIn("vpu/ko/tcp_bbr.ko", upd1)
            self.assertIn("vpu/ko/sch_fq.ko", upd1)
            self.assertFalse(self.viewer._ota_vpu_files_missing(str(tsf_dir)))
            self.assertEqual(ready_calls, [True])

            # Second sync with identical bytes must be a zero-write no-op
            upd2, fail2 = self.viewer._ota_sync_vpu_runtime(base="https://mirror.example", sync_loader=True)
            self.assertEqual((upd2, fail2), ([], 0))

            # Corrupt non-ELF payload for vpu.ko must be rejected without overwriting good file
            orig_ko = (tsf_dir / "vpu" / "ko" / "vpu.ko").read_bytes()
            served["vpu-runtime/ko/vpu.ko"] = b"not-an-elf-html-error-page" * 2000
            with patch.object(self.viewer, "_race_get", side_effect=RuntimeError("no mirror")):
                upd3, fail3 = self.viewer._ota_sync_vpu_runtime(base="https://mirror.example")
            self.assertEqual(upd3, [])
            self.assertEqual(fail3, 1)
            self.assertEqual((tsf_dir / "vpu" / "ko" / "vpu.ko").read_bytes(), orig_ko)

        # 3. --ota-check must succeed when sentry-viewer.py is executed from a temp path outside TSF_DIR
        if os.name == "posix":
            tmp_copy = self.root / "tsf-ota-new.py"
            tmp_copy.write_bytes((REPO / "sentry-viewer.py").read_bytes())
            env = dict(os.environ, TSF_DIR=str(REPO))
            r = subprocess.run([sys.executable, str(tmp_copy), "--ota-check"], capture_output=True, timeout=30, env=env)
            self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
            self.assertIn(b"ok ", r.stdout.lower())

    def test_vfr_plan_hw_window_and_dual_slot_hw_preview(self):
        # Build a VFR MP4: first 10s at 24 fps (240 frames, delta=1500 @ ts=36000),
        # next 10s at 36 fps (360 frames, delta=1000 @ ts=36000) -> avg fps = 30.0.
        timescale = 36000
        mdhd = _box(b"mdhd", struct.pack(">4sIIIIHH", b"\x00\x00\x00\x00", 0, 0, timescale, 20 * timescale, 0, 0))
        stsd = _box(b"stsd", b"\x00\x00\x00\x00\x00\x00\x00\x01" + _box(b"avc1", b"\x00" * 78 + _box(b"avcC", b"\x01\x4d\x40\x29\xff")))
        stts = _box(b"stts", struct.pack(">4sIIIII", b"\x00\x00\x00\x00", 2, 240, 1500, 360, 1000))
        kf_indices = list(range(1, 241, 18)) + list(range(241, 601, 27))
        stss = _box(b"stss", struct.pack(">4sI", b"\x00\x00\x00\x00", len(kf_indices)) + struct.pack(">%dI" % len(kf_indices), *kf_indices))
        moov = _box(b"moov", _box(b"trak", _box(b"mdia", mdhd + _box(b"minf", _box(b"stbl", stsd + stts + stss)))))
        vfr_mp4 = self.root / "vfr_night.mp4"
        vfr_mp4.write_bytes(_box(b"ftyp", b"isom\x00\x00\x02\x00isom") + moov)

        # In the 24fps night section [1s..5s], local_fps must be 24.0 (NOT whole-file avg 30.0!)
        kf1, seek1, trim1, fps1, demux1 = vpu_codec.plan_hw_window(str(vfr_mp4), 1.0, 4.0, fallback_fps=30.0)
        self.assertAlmostEqual(kf1, 0.75, places=3)
        self.assertAlmostEqual(fps1, 24.0, places=2)
        self.assertAlmostEqual(trim1, 0.25, places=3)
        self.assertLess(demux1, 4.6)

        # In the 36fps bright section [12s..16s], local_fps must be 36.0
        _kf2, _seek2, _trim2, fps2, _demux2 = vpu_codec.plan_hw_window(str(vfr_mp4), 12.0, 4.0, fallback_fps=30.0)
        self.assertAlmostEqual(fps2, 36.0, places=2)

        # build_preview_parts_cmd must pass -r 24.000 (not -r 30.000) into rawvideo filt
        fake_probe = {
            "hw_available": True, "hw_reason": "", "kernel": vpu_codec.EXPECTED_KERNEL,
            "expected_kernel": vpu_codec.EXPECTED_KERNEL, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True},
            "libs_ok": True,
        }
        with patch.object(vpu_codec, "ffmpeg_supports_hls_segment_options", return_value=True):
            cmd, used_hw = vpu_codec.build_preview_parts_cmd(
                str(vfr_mp4), str(vfr_mp4), "/tmp/p_%d.m4s", 1, 4, 4.0, 1, 480, 360, 320, "m4s",
                "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
                src_info={"codec": "h264", "width": 1280, "height": 960, "fps": 30.0},
                probe=fake_probe, init_path="/tmp/init.mp4", playlist_path="/tmp/p.m3u8",
            )
        self.assertTrue(used_hw)
        self.assertIn("-r 24.000", cmd[-1])
        self.assertNotIn("-r 30.000", cmd[-1])

        # Verify HW continuous streaming batch sizing & SW bounded batch sizing (1s segments).
        self.assertEqual(self.viewer._preview_batch_size("360p", False, False, True, hw=True), 60)
        self.assertEqual(self.viewer._preview_batch_size("360p", False, False, True, hw=True, remaining=17), 17)
        self.assertEqual(self.viewer._preview_batch_size("720p", False, False, True, hw=True, remaining=20), 20)
        self.assertEqual(self.viewer._preview_batch_size("360p", True, True, False, hw=True), 4)
        self.assertEqual(self.viewer._preview_batch_size("360p", False, False, False, hw=False, remaining=30), 24)
        self.assertEqual(self.viewer._preview_batch_size("360p", False, False, False, hw=False, remaining=5), 5)

        # Verify decoupled HW thermal tiers (<78C -> 3, 78-84C -> 2, >=85C -> 0, 3s <78C recovery, missing -> 0)
        sensor = self.root / "hw_temp"
        now = [100.0]
        self.viewer._hw_thermal_last = 0
        self.viewer._hw_thermal_mode = 3
        self.viewer._hw_thermal_hold = False
        self.viewer._hw_thermal_cool_since = None
        with patch.object(self.viewer, "_thermal_files", [str(sensor)]), \
             patch.object(self.viewer.time, "monotonic", side_effect=lambda: now[0]):
            def hw_sample(temp_c, dt=1.0):
                now[0] += dt
                sensor.write_text(str(int(temp_c * 1000)), encoding="utf-8")
                return self.viewer.hw_thermal_tier()
            self.assertEqual(hw_sample(72), 3, "HW VPU stays full speed at 72C where legacy SW throttled")
            self.assertEqual(hw_sample(77), 3)
            self.assertEqual(hw_sample(79), 2, "HW VPU steps down to 2-slot at 78-84C")
            self.assertEqual(hw_sample(84), 2, "HW VPU keeps running at 84C instead of 78C SW hard stop")
            self.assertEqual(hw_sample(85), 0, "HW VPU hard-stops at >=85C")
            self.assertEqual(hw_sample(76), 0, "must wait 3s below 78C before resuming")
            self.assertEqual(hw_sample(76), 0)
            self.assertEqual(hw_sample(76), 0)
            self.assertEqual(hw_sample(76), 3, "resumes cleanly after 3s continuous <78C")
            sensor.unlink()
            now[0] += 5
            self.assertEqual(self.viewer.hw_thermal_tier(), 0, "unreadable sensor retains hard stop")

        # Verify _hw_preview_slots policy: 4 slots for cool 360p/480p (>=320MB) and cool 720p (>=450MB),
        # 3 slots for cool 720p (320-450MB), 2 slots for warm/low-mem, 0 at >=85C, 1 for SW.
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value={"hw_available": True}), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_mem_available_kb", return_value=600000):
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 0), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 1), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 2), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "480p", 0), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "480p", 1), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "720p", 0), 4)
            self.assertEqual(self.viewer._hw_preview_slots("sw", "360p", 0), 1)
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value={"hw_available": True}), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_mem_available_kb", return_value=380000):
            self.assertEqual(self.viewer._hw_preview_slots("hw", "720p", 0), 3)
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value={"hw_available": True}), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_mem_available_kb", return_value=220000):
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 0), 2)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "720p", 0), 2)
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value={"hw_available": True}), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=2), \
             patch.object(self.viewer, "_mem_available_kb", return_value=600000):
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 0), 2)
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value={"hw_available": True}), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=0), \
             patch.object(self.viewer, "_mem_available_kb", return_value=600000):
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 0), 0)

        # Dual/quad-slot HW preview scheduler: four cameras run concurrently when _hw_preview_slots == 4
        # and Q_SEM is cleanly released when all complete.
        from concurrent.futures import ThreadPoolExecutor
        ev_dir = self.root / "par_test"
        ev_dir.mkdir()
        cams = [ev_dir / f"2026-12-01_06-00-00-{c}.mp4" for c in ("front", "back", "left_repeater", "right_repeater")]
        for cp in cams:
            cp.write_bytes(b"src")
        all_in = threading.Barrier(4, timeout=4)
        concurrent_peak = [0]
        cur_active = [0]
        lock = threading.Lock()

        ok_m4s = _box(
            b"moof",
            _box(b"traf", _box(b"tfdt", b"\x00\x00\x00\x00" + struct.pack(">I", 0))
                 + _box(b"trun", b"\x00\x00\x00\x00" + struct.pack(">I", 24))),
        ) + _box(b"mdat", b"ok-part")

        def par_encode(fp, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            with lock:
                cur_active[0] += 1
                concurrent_peak[0] = max(concurrent_peak[0], cur_active[0])
            try:
                all_in.wait()
                tmp_p = Path(f"{prefix}{index}.{transport}.tmp")
                tmp_p.write_bytes(ok_m4s)
                os.replace(tmp_p, f"{prefix}{index}.{transport}")
                with self.viewer._part_ready_changed:
                    self.viewer._part_ready_changed.notify_all()
            finally:
                with lock:
                    cur_active[0] -= 1

        with patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=4), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=par_encode), \
             ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(self.viewer.preview_part, str(cp), "360p", 0, 10, "m4s", False, lambda: True) for cp in cams]
            for f in futs:
                self.assertEqual(f.result(timeout=5), ok_m4s)
        self.assertEqual(concurrent_peak[0], 4, "all four cameras must run concurrently in 4-slot HW seek burst")
        # Wait briefly for daemon stream cleanup and verify Q_SEM is free
        self.assertTrue(self.viewer.Q_SEM.acquire(timeout=2), "Q_SEM must be released after parallel HW streams exit")
        self.viewer.Q_SEM.release()

    def test_fmp4_hls_rebase_builders_and_http_endpoints(self):
        import struct

        def box(kind, payload):
            return struct.pack(">I4s", 8 + len(payload), kind) + payload

        # 1. Init segment timescale parsing & validation (v0 mdhd with timescale=12288)
        mdhd_v0 = box(b"mdhd", b"\x00\x00\x00\x00" + struct.pack(">IIII", 0, 0, 12288, 0) + b"\x00\x00\x00\x00")
        init_seg = box(b"ftyp", b"iso5\x00\x00\x00\x01iso5dash") + box(b"moov", box(b"trak", box(b"mdia", mdhd_v0)))
        self.assertTrue(vpu_codec.is_valid_fmp4_init(init_seg))
        self.assertEqual(vpu_codec.parse_fmp4_init_timescale(init_seg), 12288)
        self.assertFalse(vpu_codec.is_valid_fmp4_init(b"not-an-mp4"))

        # 2. Segment validation (including trun min_frames guard) & tfdt/sidx/mfhd rebasing (v0 & v1)
        for ver in (0, 1):
            sidx_pay = (
                bytes((ver, 0, 0, 0)) + struct.pack(">II", 1, 12288)
                + (struct.pack(">II", 0, 0) if ver == 0 else struct.pack(">QQ", 0, 0))
            )
            mfhd_pay = b"\x00\x00\x00\x00" + struct.pack(">I", 1)
            tfdt_pay = bytes((ver, 0, 0, 0)) + (struct.pack(">I", 0) if ver == 0 else struct.pack(">Q", 0))
            trun_48 = b"\x00\x00\x00\x00" + struct.pack(">I", 48)
            trun_21 = b"\x00\x00\x00\x00" + struct.pack(">I", 21)
            seg = (
                box(b"styp", b"msdh\x00\x00\x00\x00msdh")
                + box(b"sidx", sidx_pay)
                + box(b"moof", box(b"mfhd", mfhd_pay) + box(b"traf", box(b"tfdt", tfdt_pay) + box(b"trun", trun_48)))
                + box(b"mdat", b"\x00\x00\x00\x04\x65\x88\x84\x00")
            )
            seg_trunc = (
                box(b"styp", b"msdh\x00\x00\x00\x00msdh")
                + box(b"sidx", sidx_pay)
                + box(b"moof", box(b"mfhd", mfhd_pay) + box(b"traf", box(b"tfdt", tfdt_pay) + box(b"trun", trun_21)))
                + box(b"mdat", b"\x00\x00\x00\x04\x65\x88\x84\x00")
            )
            self.assertEqual(vpu_codec.fmp4_segment_frame_count(seg), 48)
            self.assertTrue(vpu_codec.is_valid_fmp4_segment(seg, min_frames=46))
            self.assertFalse(vpu_codec.is_valid_fmp4_segment(seg_trunc, min_frames=46),
                             "SIGTERM-truncated 21-frame non-final segment must be rejected")
            self.assertTrue(vpu_codec.is_valid_fmp4_segment(seg_trunc, min_frames=20),
                            "short tail segment passes when within tail expected frame budget")
            rebased = vpu_codec.rebase_fmp4_segment(seg, 12288, target_sec=20.0, seq_num=11)
            self.assertEqual(len(rebased), len(seg))
            # Check rebased tfdt == 20 * 12288 == 245760, sidx ept == 245760, mfhd seq == 11
            idx_t = rebased.find(b"tfdt")
            got_tfdt = struct.unpack_from(">I" if ver == 0 else ">Q", rebased, idx_t + 8)[0]
            self.assertEqual(got_tfdt, 20 * 12288)
            idx_s = rebased.find(b"sidx")
            got_ept = struct.unpack_from(">I" if ver == 0 else ">Q", rebased, idx_s + 16)[0]
            self.assertEqual(got_ept, 20 * 12288)
            idx_m = rebased.find(b"mfhd")
            self.assertEqual(struct.unpack_from(">I", rebased, idx_m + 8)[0], 11)

        # 3. 16-aligned 360p dimensions & m4s HLS command builder (HW & SW, H.265 & H.264)
        self.assertEqual(self.viewer.RES_SCALE["360p"], (480, 352, 500))
        self.assertEqual(self.viewer.RES_SCALE["480p"], (640, 480, 1200))
        self.assertEqual(self.viewer.RES_SCALE["720p"], (960, 720, 2400))
        for q, (w, h, _kbps) in self.viewer.RES_SCALE.items():
            self.assertEqual(w % 16, 0, f"{q} width must be 16-aligned")
            self.assertEqual(h % 16, 0, f"{q} height must be 16-aligned")
        # Crisp area downscale & balanced export bitrates for license plate legibility
        self.assertGreaterEqual(vpu_codec.hw_export_bitrate_kbps(640, 480, 30, "h265", "480p"), 1100)
        self.assertGreaterEqual(vpu_codec.hw_export_bitrate_kbps(960, 720, 30, "h265", "720p"), 1900)
        sw_cmd, used_hw = vpu_codec.build_preview_parts_cmd(
            "/tmp/a.mp4", "/tmp/a.mp4", "/tmp/p-%d.m4s", 10, 12, 24.0, 2, 480, 352, 320, "m4s",
            "sw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            init_path="/tmp/p-init.mp4", playlist_path="/tmp/p.m3u8",
        )
        self.assertFalse(used_hw)
        joined = " ".join(sw_cmd)
        self.assertIn("-hls_segment_type fmp4", joined)
        self.assertIn("-hls_fmp4_init_filename p-init.mp4", joined)
        self.assertIn("-start_number 10", joined)
        self.assertIn("flags=area", joined)
        self.assertIn("setsar=1", joined)
        self.assertIn("hvc1", joined)

        # 4. HTTP routes: /static/hls.light.min.js + HLS v7 fMP4 index.m3u8 + init.mp4 + part.m4s
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request("GET", "/static/hls.light.min.js?v=" + self.viewer.HLS_JS_VERSION,
                         headers={"Accept-Encoding": "gzip"})
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.getheader("Content-Encoding"), "gzip")
            self.assertIn("immutable", r.getheader("Cache-Control") or "")
            self.assertGreater(len(body), 50000)

            ev = self.archive / "RecentClips" / "2026-12-01_12-00-00"
            ev.mkdir(parents=True)
            clip = ev / "2026-12-01_12-00-00-front.mp4"
            clip.write_bytes(b"fake")
            url = "/media/RecentClips/2026-12-01_12-00-00/2026-12-01_12-00-00-front.mp4"
            with patch.object(self.viewer, "media_duration", return_value=60.0):
                conn.request("GET", "/api/playback-preview/index.m3u8?" + urllib.parse.urlencode({
                    "file": url, "q": "360p", "codec": "h265", "at": "20.5", "watch": "w1", "g": "7"
                }))
                r = conn.getresponse()
                m3u8 = r.read().decode("utf-8")
                self.assertEqual(r.status, 200)
                self.assertIn("#EXT-X-VERSION:7", m3u8)
                self.assertIn("#EXT-X-INDEPENDENT-SEGMENTS", m3u8)
                self.assertIn('#EXT-X-MAP:URI="init.mp4?', m3u8)
                self.assertIn("&at=20\"", m3u8)
                self.assertIn("part.m4s?", m3u8)
                self.assertIn("&part=20&ahead=0", m3u8)
                self.assertIn("&g=7", m3u8)

                # Pitfall 1 regression: SW mode MUST NEVER save/use global immutable shared init.mp4
                # (because SW switches presets under thermal throttling, changing SPS/PPS).
                self.assertFalse(self.viewer._save_shared_init("360p", "h265", "sw", init_seg))
                self.assertIsNone(self.viewer._get_shared_init("360p", "h265", "sw"))
                conn.request("GET", "/api/playback-preview/index.m3u8?" + urllib.parse.urlencode({
                    "file": url, "q": "360p", "codec": "h265", "at": "20.5", "watch": "w1", "g": "8"
                }))
                r = conn.getresponse()
                m3u8_sw = r.read().decode("utf-8")
                self.assertEqual(r.status, 200)
                self.assertIn("m=sw", m3u8_sw)
                self.assertIn("&at=20\"", m3u8_sw)
                self.assertNotIn("v=6-", m3u8_sw)
                # Explicit m=sw global init URL without file= must NOT hit shared immutable cache.
                conn.request("GET", "/api/playback-preview/init.mp4?q=360p&codec=h265&m=sw&v=6-2")
                r = conn.getresponse()
                r.read()
                self.assertEqual(r.status, 503)
                self.assertNotEqual(r.getheader("X-TSF-Init"), "shared")

                # HW mode DOES use global shared immutable init.mp4 once populated.
                self.assertTrue(self.viewer._save_shared_init("360p", "h265", "hw", init_seg))
                hw_probe = {"hw_available": True, "dec_264": True, "dec_265": True, "enc_264": True, "enc_265": True}
                with patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
                     patch.object(vpu_codec, "probe_vpu_status", return_value=hw_probe):
                    conn.request("GET", "/api/playback-preview/index.m3u8?" + urllib.parse.urlencode({
                        "file": url, "q": "360p", "codec": "h265", "at": "20.5", "watch": "w1", "g": "9"
                    }))
                    r = conn.getresponse()
                    m3u8_hw = r.read().decode("utf-8")
                    self.assertEqual(r.status, 200)
                    self.assertIn('#EXT-X-MAP:URI="init.mp4?q=360p&codec=h265&m=hw&v=6-', m3u8_hw)
                    self.assertIn("m=hw", m3u8_hw)
                    self.assertNotIn("&at=20\"", m3u8_hw)
                    conn.request("GET", "/api/playback-preview/init.mp4?q=360p&codec=h265&m=hw&v=6-2")
                    r = conn.getresponse()
                    got_init = r.read()
                    self.assertEqual(r.status, 200)
                    self.assertEqual(got_init, init_seg)
                    self.assertEqual(r.getheader("X-TSF-Init"), "shared")
                    self.assertIn("immutable", r.getheader("Cache-Control") or "")

                # Pitfall 2 regression (HTTP): stale m=hw request when HW is unavailable returns 409 + X-TSF-Fallback: sw
                # instead of silently feeding SW .m4s segments into a client holding HW init.mp4.
                conn.request("GET", "/api/playback-preview/part.m4s?" + urllib.parse.urlencode({
                    "file": url, "q": "360p", "codec": "h265", "m": "hw", "part": "20", "watch": "w1", "g": "9"
                }))
                r = conn.getresponse()
                r.read()
                self.assertEqual(r.status, 409)
                self.assertEqual(r.getheader("X-TSF-Fallback"), "sw")
                self.assertIn("no-store", r.getheader("Cache-Control") or "")

                # Pitfall 2 regression (runtime HW failure): when HW pipeline fails on an m=hw m4s segment,
                # backend must NOT mix SW bytes into the HW prefix; it returns 409 + X-TSF-Fallback: sw,
                # and subsequent index.m3u8 (even without m=, e.g. native Safari) automatically emits m=sw.
                self.viewer._clear_hw_preview_failed()
                with patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
                     patch.object(vpu_codec, "probe_vpu_status", return_value=hw_probe), \
                     patch.object(self.viewer, "preview_cores", return_value=3), \
                     patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
                     patch.object(self.viewer, "preview_memory_available", return_value=True), \
                     patch.object(vpu_codec, "build_preview_parts_cmd", return_value=(["sh", "-c", "false"], True)) as mock_build, \
                     patch.object(self.viewer, "run_variant", return_value=False) as mock_run:
                    conn.request("GET", "/api/playback-preview/part.m4s?" + urllib.parse.urlencode({
                        "file": url, "q": "360p", "codec": "h265", "m": "hw", "part": "20", "watch": "w1", "g": "10"
                    }))
                    r = conn.getresponse()
                    r.read()
                    self.assertEqual(r.status, 409)
                    self.assertEqual(r.getheader("X-TSF-Fallback"), "sw")
                    # Must NOT have invoked a second SW fallback build_preview_parts_cmd or run_variant!
                    self.assertEqual(mock_build.call_count, 1)
                    self.assertEqual(mock_run.call_count, 1)
                    # HW cache prefix must contain ZERO poisoned part files.
                    hw_key = os.path.basename(self.viewer._variant_path(str(clip), "360p", codec="h265", mode="hw"))[:-4]
                    self.assertFalse(os.path.exists(os.path.join(self.viewer.RES_DIR, f"sentry-6-{hw_key}-20.m4s")))
                    # Subsequent index.m3u8 for this failed clip auto-switches to m=sw (per-file init.mp4).
                    conn.request("GET", "/api/playback-preview/index.m3u8?" + urllib.parse.urlencode({
                        "file": url, "q": "360p", "codec": "h265", "at": "20.5", "watch": "w1", "g": "11"
                    }))
                    r = conn.getresponse()
                    m3u8_fb = r.read().decode("utf-8")
                    self.assertEqual(r.status, 200)
                    self.assertIn("m=sw", m3u8_fb)
                    self.assertIn("&at=20\"", m3u8_fb)
                    self.assertNotIn("v=6-", m3u8_fb)
                self.viewer._clear_hw_preview_failed()

                # Pitfall 2 regression (upfront used_hw=False): if build_preview_parts_cmd cannot use HW for
                # a clip in strict m=hw m4s mode, it must NOT execute SW into HW prefix and must return 409.
                with patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
                     patch.object(vpu_codec, "probe_vpu_status", return_value=hw_probe), \
                     patch.object(self.viewer, "preview_cores", return_value=3), \
                     patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
                     patch.object(self.viewer, "preview_memory_available", return_value=True), \
                     patch.object(vpu_codec, "build_preview_parts_cmd", return_value=(["ffmpeg", "-i", "x"], False)), \
                     patch.object(self.viewer, "run_variant", side_effect=AssertionError("SW must not run into HW prefix")):
                    conn.request("GET", "/api/playback-preview/part.m4s?" + urllib.parse.urlencode({
                        "file": url, "q": "360p", "codec": "h265", "m": "hw", "part": "21", "watch": "w1", "g": "12"
                    }))
                    r = conn.getresponse()
                    r.read()
                    self.assertEqual(r.status, 409)
                    self.assertEqual(r.getheader("X-TSF-Fallback"), "sw")
                self.viewer._clear_hw_preview_failed()

                # Guardrail 4: /api/playback-preview/warm-next returns cached_sec JSON using cool
                # cache_only=True low-priority warming (zero hidden video decoders on mobile).
                hw_key = os.path.basename(self.viewer._variant_path(str(clip), "360p", codec="h265", mode="hw"))[:-4]
                seg24 = (
                    _box(b"styp", b"msdh\x00\x00\x00\x00msdh")
                    + _box(b"moof", _box(b"mfhd", b"\x00\x00\x00\x00" + struct.pack(">I", 1))
                           + _box(b"traf", _box(b"tfdt", b"\x00\x00\x00\x00" + struct.pack(">I", 0))
                                  + _box(b"trun", b"\x00\x00\x00\x00" + struct.pack(">I", 24))))
                    + _box(b"mdat", b"\x00\x00\x00\x04\x65\x88\x84\x00")
                )
                for p_i in range(4):
                    Path(os.path.join(self.viewer.RES_DIR, f"sentry-6-{hw_key}-{p_i}.m4s")).write_bytes(seg24)
                with patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
                     patch.object(vpu_codec, "probe_vpu_status", return_value=hw_probe):
                    conn.request("GET", "/api/playback-preview/warm-next?" + urllib.parse.urlencode({
                        "file": url, "q": "360p", "codec": "h265", "sec": "4", "watch": "w1", "g": "12"
                    }))
                    r = conn.getresponse()
                    warm_res = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(r.status, 200)
                    self.assertTrue(warm_res["ok"])
                    self.assertEqual(warm_res["cached_sec"], 4.0)
                    self.assertEqual(warm_res["target_sec"], 4)
        finally:
            conn.close()

        # 4b. Pure-Python MP4 moov stream probe skips external ffprobe subprocess completely.
        for fmt, cfg_box, want_codec, want_w, want_h in (
            (b"avc1", _box(b"avcC", b"\x01\x4d\x40\x29\xff"), "h264", 1280, 960),
            (b"hvc1", _box(b"hvcC", b"\x01\x01\x60\x00\x00"), "hevc", 1448, 938),
        ):
            vse = b"\x00" * 24 + struct.pack(">HH", want_w, want_h) + b"\x00" * 50 + cfg_box
            mdhd = _box(b"mdhd", struct.pack(">4sIIIIHH", b"\x00\x00\x00\x00", 0, 0, 36000, 180000, 0, 0))
            stsd = _box(b"stsd", b"\x00\x00\x00\x00\x00\x00\x00\x01" + _box(fmt, vse))
            stts = _box(b"stts", struct.pack(">4sIII", b"\x00\x00\x00\x00", 1, 180, 1000))
            stss = _box(b"stss", struct.pack(">4sII", b"\x00\x00\x00\x00", 1, 1))
            mp4_p = self.root / f"fast_probe_{want_codec}.mp4"
            mp4_p.write_bytes(
                _box(b"ftyp", b"isom\x00\x00\x02\x00isom")
                + _box(b"moov", _box(b"trak", _box(b"mdia", mdhd + _box(b"minf", _box(b"stbl", stsd + stts + stss)))))
            )
            with patch.object(vpu_codec.subprocess, "run", side_effect=AssertionError("ffprobe must not run")):
                si = vpu_codec.probe_video_stream(str(mp4_p), "/nonexistent/ffprobe", fp=str(mp4_p))
            self.assertEqual(si["codec"], want_codec)
            self.assertEqual((si["width"], si["height"]), (want_w, want_h))
            self.assertAlmostEqual(si["fps"], 36.0, places=2)

        # 5. Concurrent 4-camera (init.mp4 + part.m4s = 8 simultaneous requests) slot coalescing:
        #    MUST launch exactly 4 streams (1 per camera, never 2 for one camera) so camera #4 never starves!
        self.viewer._SHARED_INIT_MEM.clear()
        sh_p = self.viewer._shared_init_path("360p", "h265", "hw")
        if sh_p and os.path.isfile(sh_p):
            os.unlink(sh_p)
        from concurrent.futures import ThreadPoolExecutor
        ev4 = self.root / "coalesce4"
        ev4.mkdir()
        cam_files = [ev4 / f"2026-12-01_12-00-00-{c}.mp4" for c in ("front", "back", "left_repeater", "right_repeater")]
        for cf in cam_files:
            cf.write_bytes(b"src")
        mdhd_v0 = box(b"mdhd", b"\x00\x00\x00\x00" + struct.pack(">IIII", 0, 0, 12288, 0) + b"\x00\x00\x00\x00")
        valid_init = box(b"ftyp", b"iso5\x00\x00\x00\x01iso5dash") + box(b"moov", box(b"trak", box(b"mdia", mdhd_v0)))
        valid_seg = (
            box(b"styp", b"msdh\x00\x00\x00\x00msdh")
            + box(b"moof", box(b"mfhd", b"\x00\x00\x00\x00" + struct.pack(">I", 1))
                  + box(b"traf", box(b"tfdt", b"\x00\x00\x00\x00" + struct.pack(">I", 0))
                        + box(b"trun", b"\x00\x00\x00\x00" + struct.pack(">I", 48))))
            + box(b"mdat", b"\x00\x00\x00\x04\x65\x88\x84\x00")
        )
        all4_in = threading.Barrier(4, timeout=4)
        enc_calls = []
        enc_lock = threading.Lock()

        def fake_m4s_encode(fp, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            with enc_lock:
                enc_calls.append(prefix)
            all4_in.wait()
            t_init = Path(prefix + "init.mp4.tmp")
            t_init.write_bytes(valid_init)
            os.replace(t_init, prefix + "init.mp4")
            t_seg = Path(f"{prefix}{index}.{transport}.tmp")
            t_seg.write_bytes(valid_seg)
            os.replace(t_seg, f"{prefix}{index}.{transport}")
            with self.viewer._part_ready_changed:
                self.viewer._part_ready_changed.notify_all()

        start_barrier = threading.Barrier(8, timeout=4)

        def req_init(cf):
            start_barrier.wait()
            return self.viewer.preview_init(str(cf), "360p", 10, 60.0, lambda: True, codec="h265", watch="w4", gen=1)

        def req_seg(cf):
            start_barrier.wait()
            return self.viewer.preview_part(str(cf), "360p", 10, 60.0, "m4s", False, lambda: True, codec="h265", watch="w4", gen=1)

        with patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=4), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=fake_m4s_encode), \
             ThreadPoolExecutor(max_workers=8) as pool:
            futs = []
            for cf in cam_files:
                futs.append(pool.submit(req_init, cf))
                futs.append(pool.submit(req_seg, cf))
            results = [f.result(timeout=5) for f in futs]
        self.assertEqual(len(enc_calls), 4, f"must spawn exactly 1 stream per camera, got {len(enc_calls)}")
        self.assertEqual(len(set(enc_calls)), 4, "all 4 unique cameras must run in parallel without starving cam #4")
        self.assertEqual(results[0], valid_init)
        self.assertEqual(results[1], valid_seg)
        self.assertTrue(self.viewer.Q_SEM.acquire(timeout=2))
        self.viewer.Q_SEM.release()

    def test_hybrid_cold_start_burst_thermal_gate_and_orphan_prestart(self):
        # 1. can_hybrid_sw_dec: allows H.264 local files and subfile: URIs, rejects HEVC and HTTP.
        h264_si = {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0}
        hevc_si = {"codec": "hevc", "width": 1448, "height": 938, "fps": 36.0}
        self.assertTrue(vpu_codec.can_hybrid_sw_dec(h264_si, "/mnt/mmc/a.mp4"))
        self.assertTrue(vpu_codec.can_hybrid_sw_dec(h264_si, "subfile,,start,0,end,100,,:/mnt/mmc/teslacam.img"))
        self.assertFalse(vpu_codec.can_hybrid_sw_dec(hevc_si, "/mnt/mmc/a.mp4"))
        self.assertFalse(vpu_codec.can_hybrid_sw_dec(h264_si, "http://127.0.0.1:8080/internal/img?f=a.mp4"))

        # 2. build_preview_parts_cmd(hybrid_sw_dec=True) builds 3-stage pipeline without vpu_dec for H.264,
        #    and falls back cleanly to 5-stage full-HW for HTTP inputs.
        fake_probe = {
            "hw_available": True, "hw_reason": "", "kernel": vpu_codec.EXPECTED_KERNEL,
            "expected_kernel": vpu_codec.EXPECTED_KERNEL, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True},
            "libs_ok": True,
        }
        cmd_hyb, hw1 = vpu_codec.build_preview_parts_cmd(
            "/mnt/mmc/a.mp4", "/mnt/mmc/a.mp4", "/tmp/p_%d.m4s", 20, 4, 4.0, 1, 480, 352, 320, "m4s",
            "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", quality="360p",
            src_info=h264_si, probe=fake_probe, init_path="/tmp/init.mp4", playlist_path="/tmp/p.m3u8",
            hybrid_sw_dec=True,
        )
        self.assertTrue(hw1)
        self.assertEqual(cmd_hyb[:2], ["sh", "-c"])
        self.assertNotIn("vpu_h264_dec", cmd_hyb[2])
        self.assertIn("vpu_h265_enc", cmd_hyb[2])
        self.assertIn("-ss 20.000", cmd_hyb[2])
        self.assertIn("-frames:v 96", cmd_hyb[2])

        # 3. Guardrail 1: hybrid_burst_allowed() enforces strict <65°C gate with <62°C hysteresis.
        readings = iter([58.0, 64.9, 65.0, 63.5, 62.0, 61.9])
        self.viewer._hybrid_burst_hold = False
        self.viewer._hybrid_burst_last = 0
        with patch.object(self.viewer, "_read_thermal_max", side_effect=lambda: next(readings)):
            for want in (True, True, False, False, False, True):
                self.viewer._hybrid_burst_last = 0
                self.assertEqual(self.viewer.hybrid_burst_allowed(), want)

        # 4. Guardrail 3: unclaimed index.m3u8 prestart stream auto-cancels after prestart_claim_sec.
        import time
        fp_pre = self.root / "prestart_orphan.mp4"
        fp_pre.write_bytes(b"src")
        cancelled_ev = threading.Event()

        def slow_encode(fp, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            t_end = time.monotonic() + 2.0
            while time.monotonic() < t_end:
                if not connected():
                    cancelled_ev.set()
                    return
                time.sleep(0.01)

        with patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=4), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=slow_encode):
            t0 = time.monotonic()
            res = self.viewer.preview_part(
                str(fp_pre), "360p", 5, 60.0, "m4s", False, lambda: True,
                codec="h265", watch="w_pre", gen=1, prestart_claim_sec=0.15,
            )
            dt = time.monotonic() - t0
        self.assertIsNone(res)
        self.assertTrue(cancelled_ev.wait(timeout=1.0), "unclaimed prestart must auto-cancel")
        self.assertLess(dt, 1.0, "unclaimed prestart must exit promptly after claim deadline")

    def test_orig_media_cancels_preview_and_idle_watchdog(self):
        import time
        watch_id = "a" * 32
        fp = str(self.archive / "SentryClips" / "2026-12-01_06-00-00" / "2026-12-01_06-00-00-front.mp4")
        valid_seg = (
            _box(b"styp", b"msdh\x00\x00\x00\x00msdh")
            + _box(b"moof", _box(b"mfhd", b"\x00\x00\x00\x00" + struct.pack(">I", 1))
                   + _box(b"traf", _box(b"tfdt", b"\x00\x00\x00\x00" + struct.pack(">I", 0))
                          + _box(b"trun", b"\x00\x00\x00\x00" + struct.pack(">I", 24))))
            + _box(b"mdat", b"\x00\x00\x00\x04\x65\x88\x84\x00")
        )

        # 1. Switching to orig (/media/...?watch=<id>&g=5) records watch gen=5 and immediately cancels g=4 preview stream.
        cancelled_on_orig = threading.Event()
        stream_started = threading.Event()

        def continuous_enc(fp_arg, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            Path(f"{prefix}{index}.{transport}").write_bytes(valid_seg)
            stream_started.set()
            t_end = time.monotonic() + 3.0
            while time.monotonic() < t_end:
                if not connected():
                    cancelled_on_orig.set()
                    return
                time.sleep(0.01)

        with patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=4), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=continuous_enc):
            seg = self.viewer.preview_part(
                fp, "360p", 0, 60.0, "m4s", False, lambda: True,
                codec="h265", watch=watch_id, gen=4,
            )
            self.assertEqual(seg, valid_seg)
            self.assertTrue(stream_started.wait(timeout=1.0))
            self.assertFalse(cancelled_on_orig.is_set())

            conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
            try:
                conn.request(
                    "GET",
                    f"/media/SentryClips/2026-12-01_06-00-00/2026-12-01_06-00-00-front.mp4?watch={watch_id}&g=5",
                    headers={"Range": "bytes=0-63"},
                )
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 206)
            finally:
                conn.close()
            self.assertTrue(cancelled_on_orig.wait(timeout=1.0), "/media/ with newer g must cancel active preview stream")
            self.assertTrue(self.viewer._is_watch_gen_obsolete(watch_id, 4))

        # Wait briefly for background encoder thread to release slot cleanly.
        self.assertTrue(self.viewer.Q_SEM.acquire(timeout=2))
        self.viewer.Q_SEM.release()

        # 2. Yielded continuous preview stream auto-cancels when idle (no client segment pulls),
        #    and cancels faster when MEDIA_ACTIVE[0] > 0 after >=4 segments published.
        fp_idle = self.root / "idle_watchdog.mp4"
        fp_idle.write_bytes(b"src")
        idle_cancelled = threading.Event()

        def idle_enc(fp_arg, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            Path(f"{prefix}{index}.{transport}").write_bytes(valid_seg)
            t_end = time.monotonic() + 3.0
            while time.monotonic() < t_end:
                if not connected():
                    idle_cancelled.set()
                    return
                time.sleep(0.01)

        with patch.object(self.viewer, "PREVIEW_YIELDED_IDLE_SEC", 0.15), \
             patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=4), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=idle_enc):
            seg2 = self.viewer.preview_part(
                str(fp_idle), "360p", 0, 60.0, "m4s", False, lambda: True,
                codec="h265", watch="b" * 32, gen=1,
            )
            self.assertEqual(seg2, valid_seg)
            self.assertTrue(idle_cancelled.wait(timeout=1.0), "yielded stream must auto-cancel after idle timeout")
        self.assertTrue(self.viewer.Q_SEM.acquire(timeout=2))
        self.viewer.Q_SEM.release()

        # 3. MEDIA_ACTIVE accelerated idle watchdog cancels once published_count >= 4.
        fp_media = self.root / "media_watchdog.mp4"
        fp_media.write_bytes(b"src")
        media_cancelled = threading.Event()

        def media_enc(fp_arg, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            Path(f"{prefix}{index}.{transport}").write_bytes(valid_seg)
            with self.viewer._part_ready_changed:
                for s in self.viewer._active_streams:
                    if s["prefix"] == prefix:
                        s["published_count"] = 4
            t_end = time.monotonic() + 3.0
            while time.monotonic() < t_end:
                if not connected():
                    media_cancelled.set()
                    return
                time.sleep(0.01)

        old_media_active = self.viewer.MEDIA_ACTIVE[0]
        self.viewer.MEDIA_ACTIVE[0] = 1
        try:
            with patch.object(self.viewer, "PREVIEW_YIELDED_IDLE_SEC", 10.0), \
                 patch.object(self.viewer, "PREVIEW_YIELDED_MEDIA_IDLE_SEC", 0.12), \
                 patch.object(self.viewer, "preview_cores", return_value=3), \
                 patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
                 patch.object(self.viewer, "_hw_preview_slots", return_value=4), \
                 patch.object(self.viewer, "_encode_preview_parts", side_effect=media_enc):
                seg3 = self.viewer.preview_part(
                    str(fp_media), "360p", 0, 60.0, "m4s", False, lambda: True,
                    codec="h265", watch="c" * 32, gen=1,
                )
                self.assertEqual(seg3, valid_seg)
                self.assertTrue(media_cancelled.wait(timeout=1.0), "MEDIA_ACTIVE must accelerate idle preview cancellation")
        finally:
            self.viewer.MEDIA_ACTIVE[0] = old_media_active
        self.assertTrue(self.viewer.Q_SEM.acquire(timeout=2))
        self.viewer.Q_SEM.release()

        # 4. Clean /media/?watch=<id> (NO &g=) cancels active preview stream without over-bumping _watch_gens
        #    on parallel requests, AND live_demand(closed=True, watch=<old_id>) cancels both HW & SW old-watch streams!
        watch_clean = "d" * 32
        cancelled_clean = threading.Event()
        started_clean = threading.Event()
        fp_clean = str(self.archive / "SentryClips" / "2026-12-01_06-00-00" / "2026-12-01_06-00-00-front.mp4")

        def enc_clean(fp_arg, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            Path(f"{prefix}{index}.{transport}").write_bytes(valid_seg)
            started_clean.set()
            t_end = time.monotonic() + 3.0
            while time.monotonic() < t_end:
                if not connected():
                    cancelled_clean.set()
                    return
                time.sleep(0.01)

        with patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=4), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=enc_clean):
            seg4 = self.viewer.preview_part(
                fp_clean, "360p", 10, 60.0, "m4s", False, lambda: True,
                codec="h265", watch=watch_clean, gen=2,
            )
            self.assertEqual(seg4, valid_seg)
            self.assertTrue(started_clean.wait(timeout=1.0))
            # Fire 4 parallel-like clean orig requests (NO &g= param)
            for _ in range(4):
                conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
                try:
                    conn.request(
                        "GET",
                        f"/media/SentryClips/2026-12-01_06-00-00/2026-12-01_06-00-00-front.mp4?watch={watch_clean}",
                        headers={"Range": "bytes=0-31"},
                    )
                    r = conn.getresponse()
                    r.read()
                    self.assertEqual(r.status, 206)
                finally:
                    conn.close()
            self.assertTrue(cancelled_clean.wait(timeout=1.0), "clean /media/?watch=<id> without &g= must cancel active stream")
            # Switching back orig -> 480p with next seekGen=4 must NOT be treated as obsolete!
            self.assertFalse(self.viewer._is_watch_gen_obsolete(watch_clean, 4),
                             "repeated clean /media/?watch= requests must not over-bump _watch_gens")
        self.assertTrue(self.viewer.Q_SEM.acquire(timeout=2))
        self.viewer.Q_SEM.release()

        # 5. Closing player or switching events (live_demand closed=True with old watchId) immediately cancels SW & HW streams.
        watch_closed = "e" * 32
        cancelled_sw = threading.Event()
        started_sw = threading.Event()

        def enc_sw(fp_arg, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            Path(f"{prefix}{index}.{transport}").write_bytes(valid_seg)
            started_sw.set()
            t_end = time.monotonic() + 3.0
            while time.monotonic() < t_end:
                if not connected():
                    cancelled_sw.set()
                    return
                time.sleep(0.01)

        with patch.object(self.viewer, "preview_cores", return_value=2), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=0), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=1), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=enc_sw):
            seg5 = self.viewer.preview_part(
                fp_clean, "360p", 12, 60.0, "m4s", False, lambda: True,
                codec="h264", watch=watch_closed, gen=1, mode="sw",
            )
            self.assertEqual(seg5, valid_seg)
            self.assertTrue(started_sw.wait(timeout=1.0))
            res_dem = self.viewer.live_demand({
                "client": "f" * 32, "rev": 1, "q": "orig", "paths": [],
                "closed": True, "watch": watch_closed,
            })
            self.assertEqual(res_dem, {})
            self.assertTrue(cancelled_sw.wait(timeout=1.0), "live_demand closed=True must immediately cancel old-watch SW stream")
            self.assertTrue(self.viewer._is_watch_gen_obsolete(watch_closed, 99), "permanent close must block late prestarts on old watchId")
        self.assertTrue(self.viewer.Q_SEM.acquire(timeout=2))
        self.viewer.Q_SEM.release()

    def test_two_slot_hw_fair_round_robin_prevents_pri2_starvation(self):
        """Bug 2 regression (720p 2-slot / thermal tier 2): a yielded pri=0 stream MUST yield
        after 8s to a waiting peer camera on pri=2 read-ahead instead of encoding to clip end.
        """
        import time
        from concurrent.futures import ThreadPoolExecutor

        def _b(kind, payload):
            return struct.pack(">I4s", 8 + len(payload), kind) + payload

        seg24 = (
            _b(b"styp", b"msdh\x00\x00\x00\x00msdh")
            + _b(b"moof", _b(b"mfhd", b"\x00\x00\x00\x00" + struct.pack(">I", 1))
                 + _b(b"traf", _b(b"tfdt", b"\x00\x00\x00\x00" + struct.pack(">I", 0))
                      + _b(b"trun", b"\x00\x00\x00\x00" + struct.pack(">I", 24))))
            + _b(b"mdat", b"\x00\x00\x00\x04\x65\x88\x84\x00")
        )
        ev = self.root / "rr720"
        ev.mkdir()
        cams = [ev / f"2026-12-01_12-00-00-{c}.mp4" for c in ("front", "back", "left_repeater", "right_repeater")]
        for cf in cams:
            cf.write_bytes(b"src")

        published_by_cam = {}
        pair_b_yielded = threading.Event()

        def fake_rr_encode(fp, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            with self.viewer._part_ready_changed:
                st = next((s for s in self.viewer._active_streams if s["prefix"] == prefix), None)
            count = 0
            for p in range(index, 60):
                if p > index and not connected():
                    if fp in (str(cams[2]), str(cams[3])):
                        pair_b_yielded.set()
                    break
                tmp_p = Path(f"{prefix}{p}.{transport}.tmp")
                tmp_p.write_bytes(seg24)
                os.replace(tmp_p, f"{prefix}{p}.{transport}")
                count += 1
                if st is not None:
                    st["published_count"] = count
                with self.viewer._part_ready_changed:
                    self.viewer._part_ready_changed.notify_all()
                time.sleep(0.015)
            published_by_cam[(fp, index)] = count

        with patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=2), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=fake_rr_encode), \
             ThreadPoolExecutor(max_workers=4) as pool:
            # Pair A (cams 0, 1) grab both 720p slots (pri=0)
            f0 = pool.submit(self.viewer.preview_part, str(cams[0]), "720p", 20, 60.0, "m4s", False, lambda: True, codec="h265", watch="w720", gen=1)
            f1 = pool.submit(self.viewer.preview_part, str(cams[1]), "720p", 20, 60.0, "m4s", False, lambda: True, codec="h265", watch="w720", gen=1)
            self.assertEqual(f0.result(timeout=3), seg24)
            self.assertEqual(f1.result(timeout=3), seg24)
            # Pair B (cams 2, 3) arrive at pri=0 -> Pair A yields at hw_start_min=4, Pair B owns both slots
            f2 = pool.submit(self.viewer.preview_part, str(cams[2]), "720p", 20, 60.0, "m4s", False, lambda: True, codec="h265", watch="w720", gen=1)
            f3 = pool.submit(self.viewer.preview_part, str(cams[3]), "720p", 20, 60.0, "m4s", False, lambda: True, codec="h265", watch="w720", gen=1)
            self.assertEqual(f2.result(timeout=3), seg24)
            self.assertEqual(f3.result(timeout=3), seg24)
            # Pair A requests next uncached segment at pri=2 (ahead=True); Pair B MUST yield at hw_fair_min=8!
            f0_next = pool.submit(self.viewer.preview_part, str(cams[0]), "720p", 35, 60.0, "m4s", True, lambda: True, codec="h265", watch="w720", gen=1)
            f1_next = pool.submit(self.viewer.preview_part, str(cams[1]), "720p", 35, 60.0, "m4s", True, lambda: True, codec="h265", watch="w720", gen=1)
            self.assertEqual(f0_next.result(timeout=4), seg24)
            self.assertEqual(f1_next.result(timeout=4), seg24)
            self.assertTrue(pair_b_yielded.wait(timeout=2), "2-slot HW Pair B must yield after 8s to pri=2 Pair A")
            for cf in (cams[2], cams[3]):
                self.assertLessEqual(published_by_cam.get((str(cf), 20), 99), 12,
                                     "2-slot HW Pair B must yield around 8s instead of encoding all 40s to clip end")
            self.viewer._record_watch_gen("w720", 2)

    def test_six_cam_quad_slot_hw_fair_yield_prevents_starvation(self):
        """6-cam overview regression (Model S/X & HW4): when 4 HW slots are full at 480p,
        cameras 5 & 6 (left_pillar / right_pillar) must NOT starve behind 60s continuous batches;
        exactly 2 running streams yield at hw_start_min=4s for pri=0 startup and around hw_fair_min=8s
        for pri=2 read-ahead while the remaining 2 keep cruising cleanly.
        """
        import time
        from concurrent.futures import ThreadPoolExecutor

        def _b(kind, payload):
            return struct.pack(">I4s", 8 + len(payload), kind) + payload

        seg24 = (
            _b(b"styp", b"msdh\x00\x00\x00\x00msdh")
            + _b(b"moof", _b(b"mfhd", b"\x00\x00\x00\x00" + struct.pack(">I", 1))
                 + _b(b"traf", _b(b"tfdt", b"\x00\x00\x00\x00" + struct.pack(">I", 0))
                      + _b(b"trun", b"\x00\x00\x00\x00" + struct.pack(">I", 24))))
            + _b(b"mdat", b"\x00\x00\x00\x04\x65\x88\x84\x00")
        )
        ev = self.root / "rr6cam"
        ev.mkdir()
        cam_names = ("front", "back", "left_repeater", "right_repeater", "left_pillar", "right_pillar")
        cams = [ev / f"2026-12-01_12-00-00-{c}.mp4" for c in cam_names]
        for cf in cams:
            cf.write_bytes(b"src")

        published_by_cam = {}
        yielded_early = []
        yield_lock = threading.Lock()

        def fake_6cam_encode(fp, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            with self.viewer._part_ready_changed:
                st = next((s for s in self.viewer._active_streams if s["prefix"] == prefix), None)
            count = 0
            for p in range(index, 60):
                if p > index and not connected():
                    with yield_lock:
                        yielded_early.append((fp, index, count))
                    break
                tmp_p = Path(f"{prefix}{p}.{transport}.tmp")
                tmp_p.write_bytes(seg24)
                os.replace(tmp_p, f"{prefix}{p}.{transport}")
                count += 1
                if st is not None:
                    st["published_count"] = count
                with self.viewer._part_ready_changed:
                    self.viewer._part_ready_changed.notify_all()
                time.sleep(0.015)
            with yield_lock:
                published_by_cam[(fp, index)] = count

        with patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_hw_preview_slots", return_value=4), \
             patch.object(self.viewer, "_encode_preview_parts", side_effect=fake_6cam_encode), \
             ThreadPoolExecutor(max_workers=6) as pool:
            # 1. First 4 cameras occupy all 4 HW slots at pri=0
            first4 = [
                pool.submit(self.viewer.preview_part, str(cams[i]), "480p", 0, 60.0, "m4s", False, lambda: True,
                            codec="h265", watch="w6cam", gen=1)
                for i in range(4)
            ]
            for f in first4:
                self.assertEqual(f.result(timeout=3), seg24)

            # 2. Cameras 5 & 6 (pillars) arrive at pri=0 -> MUST NOT wait for 60s batches!
            t0 = time.monotonic()
            pillars = [
                pool.submit(self.viewer.preview_part, str(cams[i]), "480p", 0, 60.0, "m4s", False, lambda: True,
                            codec="h265", watch="w6cam", gen=1)
                for i in (4, 5)
            ]
            for f in pillars:
                self.assertEqual(f.result(timeout=3), seg24)
            pillar_ms = (time.monotonic() - t0) * 1000.0
            self.assertLess(pillar_ms, 800.0, f"6-cam pillars starved for {pillar_ms:.0f}ms")

            with yield_lock:
                startup_yielded = [item for item in yielded_early if item[1] == 0]
            self.assertGreaterEqual(len(startup_yielded), 2, "at least 2 of first 4 slots must yield to pillars")
            self.assertLessEqual(len(startup_yielded), 2, "only 2 slots should yield for 2 waiting pillars (no over-yield)")
            for _fp, _idx, cnt in startup_yielded:
                self.assertLessEqual(cnt, 8, "yielding startup slots must release near hw_start_min=4s")

            # 3. Yielded cameras request next uncached part at pri=2 (ahead=True) -> cruising peers yield at hw_fair_min=8s
            yielded_fps = [item[0] for item in startup_yielded[:2]]
            cruising_next = [
                pool.submit(self.viewer.preview_part, yfp, "480p", 20, 60.0, "m4s", True, lambda: True,
                            codec="h265", watch="w6cam", gen=1)
                for yfp in yielded_fps
            ]
            for f in cruising_next:
                self.assertEqual(f.result(timeout=4), seg24)

            self.viewer._record_watch_gen("w6cam", 2)

    def test_hw_pipe_frame_trim_and_vfr_piecewise_setpts(self):
        # Build a realistic 60s Tesla dusk VFR MP4: 0..12s at 24fps (288 frames, delta=1500),
        # 12..60s at 36fps (1728 frames, delta=1000) @ timescale=36000 -> total 2016 frames, 60.0s.
        timescale = 36000
        mdhd = _box(b"mdhd", struct.pack(">4sIIIIHH", b"\x00\x00\x00\x00", 0, 0, timescale, 60 * timescale, 0, 0))
        stsd = _box(
            b"stsd",
            b"\x00\x00\x00\x00\x00\x00\x00\x01"
            + _box(b"avc1", b"\x00" * 24 + struct.pack(">HH", 1280, 960) + b"\x00" * 50 + _box(b"avcC", b"\x01\x4d\x40\x29\xff")),
        )
        stts = _box(b"stts", struct.pack(">4sIIIII", b"\x00\x00\x00\x00", 2, 288, 1500, 1728, 1000))
        kf_indices = list(range(1, 289, 18)) + list(range(289, 2017, 18))
        stss = _box(b"stss", struct.pack(">4sI", b"\x00\x00\x00\x00", len(kf_indices)) + struct.pack(">%dI" % len(kf_indices), *kf_indices))
        moov = _box(b"moov", _box(b"trak", _box(b"mdia", mdhd + _box(b"minf", _box(b"stbl", stsd + stts + stss)))))
        vfr_mp4 = self.root / "tesla_dusk_vfr.mp4"
        vfr_mp4.write_bytes(_box(b"ftyp", b"isom\x00\x00\x02\x00isom") + moov)

        # Also build a constant 36fps MP4 (60s, 1280x960) to verify CFR fast-path stays minimal (no settb/max).
        cfr_stts = _box(b"stts", struct.pack(">4sIII", b"\x00\x00\x00\x00", 1, 2160, 1000))
        cfr_kfs = list(range(1, 2161, 18))
        cfr_stss = _box(b"stss", struct.pack(">4sI", b"\x00\x00\x00\x00", len(cfr_kfs)) + struct.pack(">%dI" % len(cfr_kfs), *cfr_kfs))
        cfr_moov = _box(b"moov", _box(b"trak", _box(b"mdia", mdhd + _box(b"minf", _box(b"stbl", stsd + cfr_stts + cfr_stss)))))
        cfr_mp4 = self.root / "tesla_day_cfr.mp4"
        cfr_mp4.write_bytes(_box(b"ftyp", b"isom\x00\x00\x02\x00isom") + cfr_moov)

        fake_probe = {
            "hw_available": True, "hw_reason": "", "kernel": vpu_codec.EXPECTED_KERNEL,
            "expected_kernel": vpu_codec.EXPECTED_KERNEL, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True},
            "libs_ok": True,
        }
        si_vfr = {"codec": "h264", "width": 1280, "height": 960, "fps": 33.6}
        si_cfr = {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0}

        # 1. Long 56s VFR preview window [4s..60s]: kf=3.75s -> trim_frames=6, VFR drift > 2s -> piecewise setpts
        plan = vpu_codec._plan_hw_window_detail(str(vfr_mp4), 4.0, 56.0, fallback_fps=33.6)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["trim_frames"], 6)
        self.assertGreater(plan["max_vfr_err"], 2.0)
        self.assertIsNotNone(plan["setpts_expr"])
        self.assertIn("max(0\\,N-", plan["setpts_expr"])

        # Mathematically evaluate the generated setpts expression against true MP4 stts starts[first_idx + N]
        import re as _re
        timing = vpu_codec._get_mp4_timing(str(vfr_mp4))
        starts = timing["starts"]
        t0 = starts[plan["first_idx"]]
        py_expr = plan["setpts_expr"].replace("\\,", ",").replace("/TB", "")
        max_fit_err = 0.0
        for n in range(plan["end_idx"] - plan["first_idx"]):
            pred = eval(py_expr, {"__builtins__": {}}, {"N": n, "max": max})
            actual = starts[plan["first_idx"] + n] - t0
            max_fit_err = max(max_fit_err, abs(pred - actual))
        self.assertLess(max_fit_err, 0.025, f"Piecewise VFR setpts residual too large: {max_fit_err:.4f}s")

        # 2. Preview HW command MUST use filter trim=start_frame=6 + settb=1/90000 + setpts=(...)/TB,
        #    NEVER input -ss before rawvideo pipe (-i -).
        cmd_vfr, used_hw = vpu_codec.build_preview_parts_cmd(
            str(vfr_mp4), str(vfr_mp4), "/tmp/p_%d.m4s", 4, 56, 56.0, 1, 640, 480, 500, "m4s",
            "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", src_info=si_vfr, probe=fake_probe,
        )
        self.assertTrue(used_hw)
        sc = cmd_vfr[-1]
        self.assertIn("trim=start_frame=6,settb=1/90000,setpts=(", sc)
        # Ensure rawvideo filter stage has NO -ss before -i - (demux stage still has -ss seek_arg before mp4)
        filt_stage = sc.split(" | ")[2]
        self.assertNotIn(" -ss ", filt_stage)

        # 3. CFR clip at non-keyframe start (7.25s, kf=7.0s -> 9 frames) uses trim=start_frame=9 + PTS-STARTPTS, no settb
        cmd_cfr, used_hw_cfr = vpu_codec.build_preview_parts_cmd(
            str(cfr_mp4), str(cfr_mp4), "/tmp/c_%d.m4s", 7, 53, 53.0, 1, 640, 480, 500, "m4s",
            "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", src_info=si_cfr, probe=fake_probe,
        )
        self.assertTrue(used_hw_cfr)
        self.assertNotIn("settb=1/90000", cmd_cfr[-1])
        self.assertIn("setpts=PTS-STARTPTS", cmd_cfr[-1])

        # 4. Full-clip variant, push clip, single-cam export, and 4-cam multicam export all use pipe-safe trim + VFR setpts
        vcmd, vhw = vpu_codec.build_variant_cmd(
            str(vfr_mp4), "/tmp/v.mp4", 640, 480, 500, "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            src_info=si_vfr, probe=fake_probe, fp=str(vfr_mp4),
        )
        self.assertTrue(vhw)
        self.assertIn("settb=1/90000,setpts=(", vcmd[-1])

        pcmd, phw = vpu_codec.build_push_video_cmd(
            str(vfr_mp4), str(vfr_mp4), "/tmp/push.mp4", 4.0, 20.0, 640, 480, 500, "", "",
            "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe,
        )
        self.assertTrue(phw)
        self.assertIn("trim=start_frame=6,settb=1/90000,setpts=(", pcmd[-1])
        self.assertNotIn(" -ss ", pcmd[-1].split(" | ")[2])

        ecmd = vpu_codec.build_export_single_hw_cmd(
            str(vfr_mp4), str(vfr_mp4), "/tmp/exp.mp4", 4.0, 20.0, 640, 480, 24, "", "",
            "h265", "480p", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe,
        )
        self.assertIsNotNone(ecmd)
        self.assertIn("trim=start_frame=6,settb=1/90000,setpts=(", ecmd[-1])
        self.assertNotIn(" -ss ", ecmd[-1].split(" | ")[2])

        mcmd = vpu_codec.build_export_multicam_hw_cmd(
            [(str(vfr_mp4), str(vfr_mp4), 4.0, 20.0), (str(cfr_mp4), str(cfr_mp4), 4.25, 20.0)],
            "/tmp/t", "/tmp/m.mp4", [(640, 480), (640, 480)], [(0, 0), (640, 0)], 1280, 480, 24, "", "",
            "h265", "480p", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe,
        )
        self.assertIsNotNone(mcmd)
        ms = mcmd[-1]
        self.assertIn("[0:v]trim=start_frame=6,settb=1/90000,setpts=(", ms)
        self.assertIn("[1:v]trim=start_frame=9,setpts=PTS-STARTPTS,trim=duration=20.000", ms)
        # FIFO rawvideo inputs must not carry -ss or -t before -i fifo
        stack_line = [ln for ln in ms.splitlines() if "-filter_complex" in ln][0]
        pre_fc = stack_line.split("-filter_complex")[0]
        self.assertNotIn(" -ss ", pre_fc)
        self.assertNotIn(" -t ", pre_fc)

    def test_ensure_vpu_ready_skips_loader_on_non_f50_linux_host(self):
        # On non-F50 Linux hosts (e.g. Ubuntu CI runners with kernel 6.x and /usr/bin/ffprobe),
        # neither ensure_vpu_ready nor SW fallback builders may spawn vpu-load.sh or ffprobe.
        dummy = self.root / "non-mp4-stub.mp4"
        dummy.write_bytes(b"source A")
        with patch.object(vpu_codec.os, "name", "posix"), \
             patch.object(vpu_codec.platform, "system", return_value="Linux"), \
             patch.object(vpu_codec.platform, "release", return_value="6.8.0-1020-azure"), \
             patch.object(vpu_codec.os.path, "isfile", side_effect=lambda p: str(p) in ("/bin/sh", "/usr/bin/ffprobe", str(dummy)) or "vpu-load.sh" in str(p)), \
             patch.object(vpu_codec.subprocess, "run", side_effect=AssertionError("must not invoke subprocess.run on non-F50 SW fallback")):
            self.assertFalse(vpu_codec.ensure_vpu_ready(force=True, android_root=str(self.root / "no-android")))
            _, used1 = vpu_codec.build_variant_cmd(str(dummy), str(self.root / "o.mp4"), 480, 360, 320, "hw", "h264", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", fp=str(dummy))
            _, used2 = vpu_codec.build_preview_parts_cmd(str(dummy), str(dummy), str(self.root / "p_%d.m4s"), 0, 2, 2.0, 1, 480, 360, 320, "m4s", "hw", "h264", "/usr/bin/ffmpeg", "/usr/bin/ffprobe")
            _, used3 = vpu_codec.build_push_video_cmd(str(dummy), str(dummy), str(self.root / "push.mp4"), 0.0, 5.0, 640, 480, 500, "", "", "hw", "h264", "/usr/bin/ffmpeg", "/usr/bin/ffprobe")
            self.assertFalse(used1)
            self.assertFalse(used2)
            self.assertFalse(used3)

    def test_single_process_vpu_transcode_builders_and_vfr_validation(self):
        fake_probe_xcd = {
            "hw_available": True, "hw_reason": "", "kernel": vpu_codec.EXPECTED_KERNEL,
            "expected_kernel": vpu_codec.EXPECTED_KERNEL, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {
                "h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True,
                "transcode": True,
            },
            "libs_ok": True,
        }
        si_264 = {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0}

        # 1. _parse_local_mp4_input parses regular paths & subfile: URIs, rejects HTTP/webm
        self.assertEqual(vpu_codec._parse_local_mp4_input("/mnt/mmc/a.mp4"), ("/mnt/mmc/a.mp4", 0, 0))
        self.assertEqual(
            vpu_codec._parse_local_mp4_input("subfile,,start,4096,end,104096,,:/mnt/mmc/teslacam.img"),
            ("/mnt/mmc/teslacam.img", 4096, 100000),
        )
        self.assertIsNone(vpu_codec._parse_local_mp4_input("http://127.0.0.1:8080/internal/img?f=a.mp4"))
        self.assertIsNone(vpu_codec._parse_local_mp4_input("/tmp/upload.webm"))

        # 2. Preview m4s HLS uses single-process vpu_transcode (0 pipes, --in-fd 3 --out-dir-fd 4, abs tfdt)
        cmd_hls, used_hls = vpu_codec.build_preview_parts_cmd(
            "/mnt/mmc/a.mp4", "subfile,,start,8192,end,508192,,:/mnt/mmc/teslacam.img",
            "/tmp/cache/sentry-6-abc-1-2-%d.m4s", 20, 40, 40.0, 1, 640, 480, 500, "m4s",
            "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            src_info=si_264, probe=fake_probe_xcd,
            init_path="/tmp/cache/sentry-6-abc-1-2-init.mp4", playlist_path="/tmp/cache/p.m3u8",
            hybrid_sw_dec=False,
        )
        self.assertTrue(used_hls)
        s_hls = cmd_hls[-1]
        self.assertIn("/opt/vpu-runtime/vpu_transcode", s_hls)
        self.assertNotIn(" | ", s_hls)
        self.assertIn("exec 3</mnt/mmc/teslacam.img", s_hls)
        self.assertIn("exec 4</tmp/cache", s_hls)
        self.assertIn("--offset 8192", s_hls)
        self.assertIn("--size 500000", s_hls)
        self.assertIn("--format hls", s_hls)
        self.assertIn("--codec h265", s_hls)
        self.assertIn("--start-index 20", s_hls)
        self.assertIn("--tfdt-mode abs", s_hls)
        self.assertIn("--init-name sentry-6-abc-1-2-init.mp4", s_hls)
        self.assertIn("--seg-prefix sentry-6-abc-1-2-", s_hls)
        self.assertIn("--seg-ext .m4s", s_hls)

        # 2b. Heterogeneous hybrid_sw_dec=True overrides vpu_transcode for slots 3-4 with 1-thread A76
        #     decode + VPU HW encode and timescale=90000 compatible with vpu_transcode's shared init.mp4.
        cmd_het, used_het = vpu_codec.build_preview_parts_cmd(
            "/mnt/mmc/a.mp4", "subfile,,start,8192,end,508192,,:/mnt/mmc/teslacam.img",
            "/tmp/cache/sentry-6-abc-1-2-%d.m4s", 20, 40, 40.0, 1, 640, 480, 500, "m4s",
            "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", threads="1",
            src_info=si_264, probe=fake_probe_xcd,
            init_path="/tmp/cache/sentry-6-abc-1-2-init.mp4", playlist_path="/tmp/cache/p.m3u8",
            hybrid_sw_dec=True,
        )
        self.assertTrue(used_het)
        s_het = cmd_het[-1]
        self.assertNotIn("/opt/vpu-runtime/vpu_transcode", s_het)
        self.assertIn("-threads 1", s_het)
        self.assertIn("vpu_h265_enc", s_het)
        self.assertIn("-hls_segment_options video_track_timescale=90000", s_het)

        # 3. Variant, Push (no watermark), Single-cam Export (no watermark) use FastStart MP4 vpu_transcode
        cmd_var, hw_var = vpu_codec.build_variant_cmd(
            "/mnt/mmc/a.mp4", "/tmp/cache/v.mp4.tmp", 480, 352, 320, "hw", "h264",
            "/usr/bin/ffmpeg", "/usr/bin/ffprobe", fps=24, src_info=si_264, probe=fake_probe_xcd,
        )
        self.assertTrue(hw_var)
        self.assertIn("vpu_transcode", cmd_var[-1])
        self.assertIn("--format mp4", cmd_var[-1])
        self.assertIn("--codec h264", cmd_var[-1])
        self.assertIn("--out-file v.mp4.tmp", cmd_var[-1])
        self.assertNotIn(" | ", cmd_var[-1])

        wm_src = str(self.archive / "SentryClips" / "2026-12-01_06-00-00" / "2026-12-01_06-00-00-front.mp4")
        with patch.object(vpu_codec, "probe_video_stream", return_value=si_264):
            cmd_push, hw_push = vpu_codec.build_push_video_cmd(
                wm_src, wm_src, "/tmp/push.tmp", 1.0, 3.0, 640, 480, 500, "", "",
                "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_xcd,
            )
            self.assertTrue(hw_push)
            self.assertIn("vpu_transcode", cmd_push[-1])
            self.assertNotIn(" | ", cmd_push[-1])

            # With ASS watermark, push falls back to FFmpeg filter HW pipe
            cmd_push_wm, hw_push_wm = vpu_codec.build_push_video_cmd(
                wm_src, wm_src, "/tmp/push.tmp", 1.0, 3.0, 640, 480, 500, "/tmp/wm.ass", "/fonts",
                "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_xcd,
            )
            self.assertTrue(hw_push_wm)
            self.assertIn("subtitles=", cmd_push_wm[-1])

            cmd_exp = vpu_codec.build_export_single_hw_cmd(
                wm_src, wm_src, "/tmp/exp.mp4", 1.0, 3.0, 960, 720, 24, "", "",
                "h265", "720p", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_xcd,
            )
            self.assertIsNotNone(cmd_exp)
            self.assertIn("vpu_transcode", cmd_exp[-1])
            self.assertIn("--progress", cmd_exp[-1])
            self.assertIn("echo 800 > /proc/self/oom_score_adj", cmd_exp[-1])

        # 4. VFR 90kHz segment validation: 20-frame 1.0s dark VFR segment passes with min_duration_ticks,
        #    while truncated 4-frame 0.16s segment is strictly rejected.
        def _make_vfr_seg(n_frames, dur_per_frame):
            trun_pay = struct.pack(">IIi", 0x00000701, n_frames, 0)
            for _ in range(n_frames):
                trun_pay += struct.pack(">III", dur_per_frame, 1000, 0x01010000)
            return (
                _box(b"styp", b"msdh\x00\x00\x00\x00msdhmsix")
                + _box(b"moof", _box(b"mfhd", struct.pack(">II", 0, 1))
                       + _box(b"traf", _box(b"tfdt", struct.pack(">IQ", 0x01000000, 0))
                              + _box(b"trun", trun_pay)))
                + _box(b"mdat", b"\x00" * 16)
            )
        seg_dark_1s = _make_vfr_seg(20, 4500)   # 20fps x 1.0s = 90000 ticks
        seg_trunc = _make_vfr_seg(4, 3750)      # 4 frames x 41.7ms = 15000 ticks
        self.assertTrue(vpu_codec.is_valid_fmp4_segment(seg_dark_1s, min_frames=22, min_duration_ticks=54000))
        self.assertFalse(vpu_codec.is_valid_fmp4_segment(seg_trunc, min_frames=22, min_duration_ticks=54000))

        # 5. _should_use_hybrid_pulse disables legacy 4s pulse when vpu_transcode is available,
        #    while _can_hetero_hybrid_offload enables 2-HW + 2-A76-1T split on 360p/480p H.264 when cool.
        with patch.object(vpu_codec, "probe_vpu_status", return_value=fake_probe_xcd), \
             patch.object(vpu_codec, "probe_mp4_stream_fast", return_value=si_264), \
             patch.object(self.viewer, "ffmpeg_input_for", return_value="/mnt/mmc/a.mp4"):
            self.assertFalse(self.viewer._should_use_hybrid_pulse("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False, False))
            with patch.object(self.viewer, "hybrid_burst_allowed", return_value=True):
                self.assertTrue(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False))
                self.assertTrue(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "360p", "hw", "m4s", False))
                self.assertFalse(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "720p", "hw", "m4s", False))
                self.assertFalse(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "480p", "hw", "m4s", True))
            with patch.object(self.viewer, "hybrid_burst_allowed", return_value=False):
                self.assertFalse(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False))
        self.assertEqual(self.viewer.RES_ENC_VER, "6")

    def test_preview_ram_cache_tiering_lru_and_legacy_purge(self):
        # 1. tmpfs auto-detection resolves to /tmp/tsf-preview-cache only on POSIX persistent RES_DIR,
        #    while tempdir RES_DIR under /tmp stays in RES_DIR for unit-test isolation.
        with patch.object(self.viewer.os, "name", "posix"), \
             patch.object(self.viewer, "PREVIEW_CACHE_DIR", ""), \
             patch.object(self.viewer, "_tmpfs_preview_eligible", return_value=True), \
             patch.object(self.viewer, "RES_DIR", "/mnt/mmc/tesla-sentry/cache/res-cache"):
            self.assertEqual(self.viewer.preview_cache_dir(), "/tmp/tsf-preview-cache")
            self.assertTrue(self.viewer._preview_using_ram())
        with patch.object(self.viewer.os, "name", "posix"), \
             patch.object(self.viewer, "PREVIEW_CACHE_DIR", ""), \
             patch.object(self.viewer, "_tmpfs_preview_eligible", return_value=True), \
             patch.object(self.viewer, "RES_DIR", "/tmp/pytest-isolated/res"):
            self.assertEqual(self.viewer.preview_cache_dir(), "/tmp/pytest-isolated/res")
            self.assertFalse(self.viewer._preview_using_ram())

        # 2. HW preview writes .m4s ONLY to RAM preview dir (zero .m4s in RES_DIR),
        #    persists global shared HW init in RES_DIR without redundant per-clip init.mp4,
        #    and skips schedule_res_cleanup() in RAM mode.
        ram_dir = self.root / "ram_preview"
        disk_res = self.root / "disk_res"
        disk_res.mkdir(exist_ok=True)
        clip = self.archive / "SentryClips" / "2026-12-01_06-00-00" / "2026-12-01_06-00-00-front.mp4"

        def _box(btype, payload):
            return struct.pack(">I4s", 8 + len(payload), btype) + payload

        init_seg = (
            _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso5")
            + _box(b"moov", _box(b"mvhd", b"\x00" * 16) + _box(b"trak", _box(b"mdia", _box(b"mdhd", struct.pack(">4sIIIIHH", b"\x00\x00\x00\x00", 0, 0, 90000, 0, 0, 0)))) + _box(b"mvex", _box(b"trex", b"\x00" * 24)))
        )
        trun_pay = struct.pack(">IIi", 0x00000701, 24, 0) + (struct.pack(">III", 3750, 1000, 0x01010000) * 24)
        seg_90k = (
            _box(b"styp", b"msdh\x00\x00\x00\x00msdhmsix")
            + _box(b"moof", _box(b"mfhd", struct.pack(">II", 0, 1))
                   + _box(b"traf", _box(b"tfdt", struct.pack(">IQ", 0x01000000, 0))
                          + _box(b"trun", trun_pay)))
            + _box(b"mdat", b"\x00" * 32)
        )
        hw_probe = {"hw_available": True, "dec_h264": True, "dec_h265": True, "enc_h264": True, "enc_h265": True, "vpu_transcode": "/opt/vpu_transcode"}
        self.viewer._SHARED_INIT_MEM.clear()
        with self.viewer._PREVIEW_LRU_LOCK:
            self.viewer._PREVIEW_LRU.clear()
            self.viewer._PREVIEW_LRU_BYTES[0] = 0
            self.viewer._PREVIEW_LRU_DIR[0] = ""

        def _fake_build(fp, inp, tmp, index, count, *args, init_path=None, **kwargs):
            return (["fake_xcd", tmp, init_path, str(index), "/opt/vpu_transcode"], True)

        def _fake_run(cmd, connected, on_poll=None, **kwargs):
            tmp_pat, init_p, idx_s = cmd[1], cmd[2], int(cmd[3])
            Path(init_p).write_bytes(init_seg)
            Path(tmp_pat % idx_s).write_bytes(seg_90k)
            if on_poll:
                on_poll()
            return True

        with patch.object(self.viewer, "RES_DIR", str(disk_res)), \
             patch.object(self.viewer, "PREVIEW_CACHE_DIR", str(ram_dir)), \
             patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
             patch.object(vpu_codec, "probe_vpu_status", return_value=hw_probe), \
             patch.object(self.viewer, "preview_cores", return_value=3), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "preview_memory_available", return_value=True), \
             patch.object(vpu_codec, "build_preview_parts_cmd", side_effect=_fake_build), \
             patch.object(self.viewer, "run_variant", side_effect=_fake_run), \
             patch.object(self.viewer, "schedule_res_cleanup") as mock_cleanup:
            got = self.viewer.preview_part(str(clip), "480p", 0, 10.0, "m4s", False, lambda: True, codec="h265", mode="hw")
            self.assertEqual(got, seg_90k)
            mock_cleanup.assert_not_called()

            # Wait for background run_stream finally: cleanup_temps() to unlink temporary init_tmp before inspecting dir.
            deadline = time.monotonic() + 2.0
            while self.viewer._part_running > 0 and time.monotonic() < deadline:
                time.sleep(0.01)

            # RAM dir has the .m4s part and ZERO per-clip init.mp4; disk_res has ONLY global shared HW init.mp4.
            ram_files = sorted(p.name for p in ram_dir.iterdir())
            disk_files = sorted(p.name for p in disk_res.iterdir())
            self.assertEqual(len(ram_files), 1, ram_files)
            self.assertTrue(ram_files[0].endswith("-0.m4s"))
            self.assertEqual(len(disk_files), 1)
            self.assertTrue(disk_files[0].startswith("sentry-6-init-hw-h265-480p-"))
            self.assertEqual(self.viewer._PREVIEW_LRU_BYTES[0], len(seg_90k))

            # Serving HW init.mp4 hits global shared init cleanly with zero per-clip init file.
            got_init = self.viewer.preview_init(str(clip), "480p", 0, 10.0, lambda: True, codec="h265", mode="hw")
            self.assertEqual(got_init, init_seg)

            # SW mode writes per-clip init.mp4 into RAM dir (not disk_res) and tracks it in LRU.
            def _fake_build_sw(fp, inp, tmp, index, count, *args, init_path=None, **kwargs):
                return (["fake_sw", tmp, init_path, str(index)], False)

            with patch.object(vpu_codec, "build_preview_parts_cmd", side_effect=_fake_build_sw):
                got_sw = self.viewer.preview_part(str(clip), "480p", 0, 10.0, "m4s", False, lambda: True, codec="h265", mode="sw")
                self.assertTrue(vpu_codec.is_valid_fmp4_segment(got_sw, min_frames=22))
            deadline = time.monotonic() + 2.0
            while self.viewer._part_running > 0 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(any(p.name.endswith("-init.mp4") for p in ram_dir.iterdir()))
            self.assertFalse(any(p.name.endswith(".m4s") or p.name.endswith("-init.mp4") for p in disk_res.iterdir()))

        # 3. O(1) LRU ordering, MRU touch protection, and startup re-seeding with stale tmp cleanup.
        lru_dir = self.root / "lru_ram"
        lru_dir.mkdir(exist_ok=True)
        with patch.object(self.viewer, "RES_DIR", str(disk_res)), \
             patch.object(self.viewer, "PREVIEW_CACHE_DIR", str(lru_dir)), \
             patch.object(self.viewer, "PREVIEW_CACHE_MAX_BYTES", 240):
            with self.viewer._PREVIEW_LRU_LOCK:
                self.viewer._PREVIEW_LRU.clear()
                self.viewer._PREVIEW_LRU_BYTES[0] = 0
                self.viewer._PREVIEW_LRU_DIR[0] = ""
            self.viewer._ensure_preview_cache_dir()
            pa = lru_dir / "sentry-6-clip-0.m4s"
            pb = lru_dir / "sentry-6-clip-1.m4s"
            pc = lru_dir / "sentry-6-clip-2.m4s"
            pd = lru_dir / "sentry-6-clip-3.m4s"
            for p in (pa, pb, pc):
                p.write_bytes(b"x" * 100)
                self.viewer._preview_lru_record(str(p), 100)
            self.assertFalse(pa.exists())
            self.assertTrue(pb.exists() and pc.exists())
            self.assertEqual(self.viewer._PREVIEW_LRU_BYTES[0], 200)

            # Touch pb so pc becomes LRU; adding pd evicts pc while keeping pb and pd.
            self.viewer._preview_lru_touch(str(pb), 100)
            pd.write_bytes(b"y" * 100)
            self.viewer._preview_lru_record(str(pd), 100)
            self.assertFalse(pc.exists())
            self.assertTrue(pb.exists() and pd.exists())

            # Simulate restart: stale .tmp is pruned and remaining .m4s files are re-seeded.
            stale_tmp = lru_dir / "sentry-6-clip-99.tmp"
            stale_tmp.write_bytes(b"partial")
            old_t = time.time() - 120
            os.utime(stale_tmp, (old_t, old_t))
            with self.viewer._PREVIEW_LRU_LOCK:
                self.viewer._PREVIEW_LRU.clear()
                self.viewer._PREVIEW_LRU_BYTES[0] = 0
                self.viewer._PREVIEW_LRU_DIR[0] = ""
            self.viewer._ensure_preview_cache_dir()
            self.assertFalse(stale_tmp.exists())
            self.assertEqual(self.viewer._PREVIEW_LRU_BYTES[0], 200)

        # 4. Adaptive RAM budget shrinks smoothly under memory pressure.
        fake_svfs = types.SimpleNamespace(f_blocks=737 * 256, f_bavail=650 * 256, f_frsize=4096)
        with patch.object(self.viewer.os, "name", "posix"), \
             patch.object(self.viewer, "RES_DIR", str(disk_res)), \
             patch.object(self.viewer, "PREVIEW_CACHE_DIR", str(lru_dir)), \
             patch.object(self.viewer, "PREVIEW_CACHE_MAX_BYTES", 0), \
             patch.object(self.viewer, "PREVIEW_CACHE_MAX_MB", 160), \
             patch.object(self.viewer, "PREVIEW_CACHE_LOW_MB", 53), \
             patch.object(self.viewer.os, "statvfs", return_value=fake_svfs, create=True):
            for avail_mb, expected_mb in ((700, 160), (450, 96), (320, 53), (220, 24)):
                self.viewer._PREVIEW_BUDGET_CACHE["t"] = 0.0
                with patch.object(self.viewer, "_mem_available_kb", return_value=avail_mb * 1024):
                    self.assertEqual(self.viewer._preview_cache_budget_bytes(), expected_mb * 1024 * 1024)

        # 5. Legacy disk purge deletes old preview fragments while preserving persistent artifacts.
        purge_dir = self.root / "legacy_res"
        purge_dir.mkdir(exist_ok=True)
        legacy_names = [
            "sentry-6-abc123-0.m4s",
            "sentry-6-abc123-init.mp4",
            "sentry-6-abc123-1.ts",
            "sentry-5-old-0.mp4",
            "sentry-6-abc123-12-34.tmp",
            "sentry-6-abc123-12-34.m3u8",
        ]
        keep_names = [
            "sentry-6-init-hw-h265-480p-640x480-500k-v4.mp4",
            "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4.mp4",
            "push-abcdef.mp4",
            "wm-abcdef.ass",
        ]
        for nm in legacy_names + keep_names:
            (purge_dir / nm).write_bytes(b"data")
        removed, freed = self.viewer._purge_legacy_disk_preview_parts(target_dir=str(purge_dir), throttle=False)
        self.assertEqual(removed, len(legacy_names))
        self.assertEqual(freed, len(legacy_names) * 4)
        self.assertEqual(sorted(p.name for p in purge_dir.iterdir()), sorted(keep_names))

    def test_timeline_preview_spec_and_prewarm_hints(self):
        # Verify /api/timeline?gaps=0 returns preview_spec + accurate per-video prewarm flags
        # while guarding against codec mismatches (hevc=0 vs h265 prewarm) and skipping gaps=1.
        ev_dir = self.archive / "SentryClips" / "2026-12-01_06-00-00"
        front_clip = ev_dir / "2026-12-01_06-00-00-front.mp4"
        back_clip = ev_dir / "2026-12-01_06-00-00-back.mp4"
        back_clip.write_bytes(front_clip.read_bytes())

        hw_probe = {"hw_available": True, "dec_h264": True, "dec_h265": True, "enc_h264": True, "enc_h265": True, "vpu_transcode": "/opt/vpu_transcode"}
        # Pre-populate a 480p HW H.265 whole-file variant ONLY for front_clip (leave back_clip un-prewarmed).
        vp_front = Path(self.viewer._variant_path(str(front_clip), "480p", codec="h265", mode="hw"))
        vp_front.parent.mkdir(parents=True, exist_ok=True)
        vp_front.write_bytes(b"ftypmp42" + b"\x00" * 64)

        conn = HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        try:
            with patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
                 patch.object(vpu_codec, "probe_vpu_status", return_value=hw_probe), \
                 patch.object(self.viewer.os, "access", return_value=True), \
                 patch.object(self.viewer, "hw_thermal_tier", return_value=3):
                # 1) HEVC-capable client (hevc=1): preview_spec has h265 + 3 qualities, front prewarm=["480p"], back=[]
                conn.request("GET", "/api/timeline?cat=SentryClips&event=2026-12-01_06-00-00&gaps=0&hevc=1")
                r = conn.getresponse()
                body = json.loads(r.read().decode("utf-8"))
                self.assertEqual(r.status, 200)
                self.assertEqual(len(body), 1)
                sp = body[0].get("preview_spec")
                self.assertIsNotNone(sp)
                self.assertEqual(sp["codec"], "h265")
                self.assertEqual(sp["engine"], "hw")
                self.assertEqual(set(sp["mimes"].keys()), {"360p", "480p", "720p"})
                by_cam = {v["cam"]: v for v in body[0]["videos"]}
                self.assertEqual(by_cam["front"].get("prewarm"), ["480p"])
                self.assertEqual(by_cam["back"].get("prewarm"), [])

                # 2) Non-HEVC client (hevc=0): must NOT advertise H.265 prewarmed file as prewarm=["480p"]!
                conn.request("GET", "/api/timeline?cat=SentryClips&event=2026-12-01_06-00-00&gaps=0&hevc=0")
                r = conn.getresponse()
                body2 = json.loads(r.read().decode("utf-8"))
                self.assertEqual(r.status, 200)
                self.assertEqual(body2[0]["preview_spec"]["codec"], "h264")
                by_cam2 = {v["cam"]: v for v in body2[0]["videos"]}
                self.assertEqual(by_cam2["front"].get("prewarm"), [])
                self.assertEqual(by_cam2["back"].get("prewarm"), [])

                # 3) gaps=1 must NOT spend work attaching preview_spec or prewarm flags
                conn.request("GET", "/api/timeline?cat=SentryClips&event=2026-12-01_06-00-00&gaps=1&hevc=1")
                r = conn.getresponse()
                body3 = json.loads(r.read().decode("utf-8"))
                self.assertEqual(r.status, 200)
                self.assertNotIn("preview_spec", body3[0])
                self.assertNotIn("prewarm", body3[0]["videos"][0])
        finally:
            conn.close()
            try:
                vp_front.unlink()
            except OSError:
                pass

    def test_video_power_profile_api_and_ui_layout(self):
        fake_probe = {
            "hw_available": True, "hw_reason": "", "kernel": "5.4.254-gb50db5b6224c",
            "expected_kernel": "5.4.254-gb50db5b6224c", "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/sentrypod-vpu",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True},
            "libs_ok": True,
        }
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value=fake_probe), \
             patch.object(self.viewer.vpu_codec, "ensure_vpu_ready", return_value=True):
            # Default profile is balanced
            st, d0 = self.req("GET", "/api/video-codec")
            self.assertEqual(st, 200)
            self.assertEqual(d0["profile"], "balanced")
            self.assertEqual(d0["mode"], "hw")

            # Switch to performance
            st, d1 = self.req("POST", "/api/video-codec", {"mode": "hw", "profile": "performance"})
            self.assertEqual(st, 200)
            self.assertTrue(d1["ok"])
            self.assertEqual((d1["mode"], d1["profile"]), ("hw", "performance"))

            # Profile-only switch implies hw mode
            st, d2 = self.req("POST", "/api/video-codec", {"mode": "sw"})
            self.assertEqual(st, 200)
            self.assertEqual((d2["mode"], d2["profile"]), ("sw", "performance"))
            st, d3 = self.req("POST", "/api/video-codec", {"profile": "cool"})
            self.assertEqual(st, 200)
            self.assertEqual((d3["mode"], d3["profile"]), ("hw", "cool"))

            # Reflected in /api/settings
            st_s, s_data = self.req("GET", "/api/settings")
            self.assertEqual(st_s, 200)
            self.assertEqual(s_data["video_power_profile"], "cool")

            # Reject invalid profile
            st_bad, bad = self.req("POST", "/api/video-codec", {"profile": "ludicrous"})
            self.assertEqual(st_bad, 400)
            self.assertFalse(bad["ok"])

            # Restore default balanced
            st_r, dr = self.req("POST", "/api/video-codec", {"mode": "hw", "profile": "balanced"})
            self.assertEqual(st_r, 200)
            self.assertEqual(dr["profile"], "balanced")

        # UI contains Layout A 4-mode segmented controls, FFmpeg status line, and zero legacy vc-mode-hw button
        html = self.viewer.HTML
        for btn_id in ("vc-mode-perf", "vc-mode-bal", "vc-mode-cool", "vc-mode-sw", "vc-st-ffmpeg"):
            self.assertIn(f'id="{btn_id}"', html)
        self.assertNotIn('id="vc-mode-hw"', html)

    def test_power_profile_scheduler_and_little_core_affinity(self):
        fake_probe_xcd = {
            "hw_available": True, "hw_reason": "", "kernel": "5.4.254-gb50db5b6224c",
            "expected_kernel": "5.4.254-gb50db5b6224c", "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/sentrypod-vpu",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True, "transcode": True},
            "libs_ok": True,
        }
        si_264 = {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0, "duration": 60.0}

        # 1. cool disables hetero hybrid offload and legacy hybrid pulse; balanced/performance enable it
        with patch.object(vpu_codec, "probe_vpu_status", return_value=fake_probe_xcd), \
             patch.object(vpu_codec, "probe_mp4_stream_fast", return_value=si_264), \
             patch.object(self.viewer, "ffmpeg_input_for", return_value="/mnt/mmc/a.mp4"), \
             patch.object(self.viewer, "hybrid_burst_allowed", return_value=True):
            self.assertFalse(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False, profile="cool"))
            self.assertTrue(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False, profile="balanced"))
            self.assertTrue(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False, profile="performance"))
            with patch.object(vpu_codec, "has_vpu_transcode", return_value=False):
                self.assertFalse(self.viewer._should_use_hybrid_pulse("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False, False, profile="cool"))
                self.assertTrue(self.viewer._should_use_hybrid_pulse("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False, False, profile="balanced"))

        # 2. _hw_preview_affinity core pinning matrix on heterogeneous T760 ([0,1,2,3] little)
        with patch.object(self.viewer, "_little_cores", return_value=[0, 1, 2, 3]):
            self.assertEqual(self.viewer._hw_preview_affinity("480p", "balanced", hetero_hybrid=True, hyb_slot=0), ("2", [0, 1]))
            self.assertEqual(self.viewer._hw_preview_affinity("480p", "balanced", hetero_hybrid=True, hyb_slot=1), ("2", [2, 3]))
            self.assertEqual(self.viewer._hw_preview_affinity("480p", "balanced", hetero_hybrid=False), (None, [0, 1, 2, 3]))
            self.assertEqual(self.viewer._hw_preview_affinity("360p", "cool", hetero_hybrid=False), (None, [0, 1, 2, 3]))
            self.assertEqual(self.viewer._hw_preview_affinity("720p", "balanced", hetero_hybrid=False), (None, None))
            self.assertEqual(self.viewer._hw_preview_affinity("480p", "performance", hetero_hybrid=True, hyb_slot=0), ("1", None))
            self.assertEqual(self.viewer._hw_preview_affinity("480p", "performance", hetero_hybrid=False), (None, None))

        # 3. Non-heterogeneous CPU (_little_cores() == []) degrades cleanly to all cores
        with patch.object(self.viewer, "_little_cores", return_value=[]):
            self.assertEqual(self.viewer._hw_preview_affinity("480p", "balanced", hetero_hybrid=True, hyb_slot=0), ("1", None))
            self.assertEqual(self.viewer._hw_preview_affinity("480p", "cool", hetero_hybrid=False), (None, None))

        # 4. _little_cores() sysfs cpu_capacity parser handles T760 topology and symmetric CPUs
        fake_sys = self.root / "fake_sys_cpu"
        caps_t760 = {0: 363, 1: 363, 2: 363, 3: 363, 4: 1024, 5: 1024, 6: 1024, 7: 985}
        for cid, cap in caps_t760.items():
            d = fake_sys / f"cpu{cid}"
            d.mkdir(parents=True, exist_ok=True)
            (d / "cpu_capacity").write_text(str(cap), encoding="utf-8")
        real_open = open
        real_listdir = os.listdir

        def _fake_listdir(p):
            return real_listdir(fake_sys) if p == "/sys/devices/system/cpu" else real_listdir(p)

        def _fake_open(p, *a, **kw):
            sp = str(p).replace("\\", "/")
            if sp.startswith("/sys/devices/system/cpu/"):
                rel = sp[len("/sys/devices/system/cpu/"):]
                return real_open(fake_sys / rel, *a, **kw)
            return real_open(p, *a, **kw)

        saved_cache = self.viewer._LITTLE_CORES_CACHE
        try:
            self.viewer._LITTLE_CORES_CACHE = None
            with patch.object(self.viewer.os, "name", "posix"), \
                 patch.object(self.viewer.os, "listdir", side_effect=_fake_listdir), \
                 patch("builtins.open", side_effect=_fake_open):
                self.assertEqual(self.viewer._little_cores(), [0, 1, 2, 3])
            # Symmetric CPUs -> []
            for cid in range(4):
                (fake_sys / f"cpu{cid}" / "cpu_capacity").write_text("1024", encoding="utf-8")
            self.viewer._LITTLE_CORES_CACHE = None
            with patch.object(self.viewer.os, "name", "posix"), \
                 patch.object(self.viewer.os, "listdir", side_effect=_fake_listdir), \
                 patch("builtins.open", side_effect=_fake_open):
                self.assertEqual(self.viewer._little_cores(), [])
        finally:
            self.viewer._LITTLE_CORES_CACHE = saved_cache

        # 5. run_variant applies hw_affinity mask via taskset when hw_pipeline=True
        captured_cmds = []

        class _FakeProc:
            pid = 99999
            def wait(self, timeout=None):
                return 0
            def poll(self):
                return 0

        def _fake_popen(argv, **kwargs):
            captured_cmds.append(list(argv))
            return _FakeProc()

        with patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer.os, "sched_getaffinity", create=True, return_value={0, 1, 2, 3, 4, 5, 6, 7}), \
             patch.object(self.viewer.shutil, "which", return_value="/usr/bin/taskset"), \
             patch.object(self.viewer.subprocess, "Popen", side_effect=_fake_popen):
            ok1 = self.viewer.run_variant(["echo", "ok"], lambda: True, preferred=(4, 5, 6, 7), hw_pipeline=True, hw_affinity=[0, 1])
            ok2 = self.viewer.run_variant(["echo", "ok"], lambda: True, preferred=(4, 5, 6, 7), hw_pipeline=True, hw_affinity=None)
        self.assertTrue(ok1 and ok2)
        self.assertEqual(captured_cmds[0][:3], ["taskset", "-c", "0,1"])
        self.assertEqual(captured_cmds[1], ["echo", "ok"])  # full affinity mask skips redundant taskset wrapper

    def test_kill_proc_tree_waits_for_group_orphans_and_cancel_blocks_gap_race(self):
        # 1. When sh leader exits immediately on SIGTERM (poll() != None) while pipeline children
        #    in the same pgid are still alive (killpg(pgid, 0) succeeds), kill_proc_tree MUST keep
        #    waiting until grace expires and escalate SIGKILL to the whole process group.
        calls = []
        group_alive = [True]

        class _EarlyLeaderProc:
            pid = 300
            def poll(self):
                return -15  # sh exited immediately

        expected_kill = getattr(vpu_codec.signal, "SIGKILL", vpu_codec.signal.SIGTERM)
        non_zero_kills = [0]

        def _fake_killpg(pgid, sig):
            calls.append((pgid, sig))
            if sig == 0:
                if not group_alive[0]:
                    raise ProcessLookupError()
                return
            non_zero_kills[0] += 1
            if sig == expected_kill and non_zero_kills[0] >= 2:
                group_alive[0] = False

        fake_os = types.SimpleNamespace(
            name="posix",
            killpg=_fake_killpg,
            getpgid=lambda pid: 7777,
            getpgrp=lambda: 4242,
        )
        with patch.object(vpu_codec, "os", fake_os):
            vpu_codec.kill_proc_tree(_EarlyLeaderProc(), grace=0.04)
        sigs = [sig for pg, sig in calls if pg == 7777 and sig != 0]
        self.assertEqual(sigs, [vpu_codec.signal.SIGTERM, expected_kill])
        self.assertFalse(group_alive[0], "orphan pipeline children in pgid must receive SIGKILL")

        # 2. Clean orig /media/?watch=<id> (gen=0) arriving during a rapid 480P jump gap
        #    (when _active_streams is momentarily empty) must idempotently advance _watch_gens
        #    to last_preview_gen + 1 without over-bumping across parallel requests.
        w_gap = "gap_race_" + "a" * 20
        self.viewer._record_watch_gen(w_gap, 10, is_preview=True)
        for _ in range(4):
            self.viewer._cancel_watch_streams(w_gap, gen=0, permanent=False)
        self.assertTrue(self.viewer._is_watch_gen_obsolete(w_gap, 10),
                        "stale 480P g=10 must be blocked even if _active_streams was empty")
        self.assertFalse(self.viewer._is_watch_gen_obsolete(w_gap, 12),
                         "repeated clean orig requests must not over-bump past next orig->480P seekGen")

    def test_legacy_ota_self_heals_missing_bbr_modules_and_stages_new_vpu_manifest_entries(self):
        import hashlib
        import ota_updater

        # Prepare a mock TSF_DIR simulating a 26.6.1 device that already has vpu-load.sh
        # and all legacy VPU binaries, but is missing newly added sch_fq.ko & tcp_bbr.ko.
        tsf = self.root / "ota_bbr_selfheal"
        tsf.mkdir()
        (tsf / "vpu-load.sh").write_bytes(b"#!/bin/sh\n" + b"x" * 300)
        bbr_rels = {"vpu-runtime/ko/sch_fq.ko", "vpu-runtime/ko/tcp_bbr.ko"}
        elf_payloads = {}
        for rel, dest_rel, minsz, _is_exec in self.viewer.OTA_VPU_FILES:
            blob = b"\x7fELF" + rel.encode("ascii") + b"\x00" * (minsz + 64)
            elf_payloads[rel] = blob
            if rel not in bbr_rels:
                p = tsf / dest_rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(blob)

        # 1. HW mode with VPU already ready (ensure_vpu_ready=True): MUST NOT short-circuit;
        #    must download ONLY the 2 missing BBR/FQ modules and apply network tuning.
        fetched = []
        vpu_ready_calls = []
        net_tune_calls = []

        def _fake_fetch(rel, base, timeout, limit, validate):
            fetched.append(rel)
            data = elf_payloads[rel]
            self.assertTrue(validate(data), f"validator rejected {rel}")
            return data, "https://mirror.example"

        with patch.dict(os.environ, {"TSF_DIR": str(tsf)}), \
             patch.object(self.viewer, "_ota_vpu_platform_eligible", return_value=True), \
             patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
             patch.object(self.viewer.vpu_codec, "ensure_vpu_ready", side_effect=lambda force=False: (vpu_ready_calls.append(force), True)[1]), \
             patch.object(self.viewer, "_ota_fetch_rel", side_effect=_fake_fetch), \
             patch.object(self.viewer, "_apply_network_tuning", side_effect=lambda: net_tune_calls.append(1)):
            self.assertTrue(self.viewer._vpu_boot_init_once())
            self.assertEqual(set(fetched), bbr_rels, "only_missing must fetch ONLY missing BBR/FQ .ko files")
            self.assertGreaterEqual(len(vpu_ready_calls), 2, "must reload after downloading missing modules")
            self.assertEqual(len(net_tune_calls), 1, "must trigger _apply_network_tuning after BBR sync")
            self.assertFalse(self.viewer._ota_vpu_files_missing(str(tsf)))

            # Subsequent boot init must be a zero-network no-op
            fetched.clear()
            self.assertTrue(self.viewer._vpu_boot_init_once())
            self.assertEqual(fetched, [])

        # 2. SW mode (pure software decode) with missing BBR modules: must still download BBR modules
        #    and invoke _apply_network_tuning() WITHOUT calling vpu_codec.ensure_vpu_ready().
        for dest_rel in ("vpu/ko/sch_fq.ko", "vpu/ko/tcp_bbr.ko"):
            (tsf / dest_rel).unlink()
        fetched.clear()
        vpu_ready_calls.clear()
        net_tune_calls.clear()
        with patch.dict(os.environ, {"TSF_DIR": str(tsf)}), \
             patch.object(self.viewer, "_ota_vpu_platform_eligible", return_value=True), \
             patch.object(self.viewer, "video_codec_prefs", return_value=("sw", "h265")), \
             patch.object(self.viewer.vpu_codec, "ensure_vpu_ready", side_effect=lambda force=False: (vpu_ready_calls.append(force), True)[1]), \
             patch.object(self.viewer, "_ota_fetch_rel", side_effect=_fake_fetch), \
             patch.object(self.viewer, "_apply_network_tuning", side_effect=lambda: net_tune_calls.append(1)):
            self.assertTrue(self.viewer._vpu_boot_init_once())
            self.assertEqual(set(fetched), bbr_rels)
            self.assertEqual(vpu_ready_calls, [], "SW mode must not force-load VPU hardware modules")
            self.assertGreaterEqual(len(net_tune_calls), 1, "SW mode must still activate network tuning")

        # 3. Offline failure returns False so boot retry loop retries at +15s / +60s.
        (tsf / "vpu/ko/tcp_bbr.ko").unlink()
        with patch.dict(os.environ, {"TSF_DIR": str(tsf)}), \
             patch.object(self.viewer, "_ota_vpu_platform_eligible", return_value=True), \
             patch.object(self.viewer, "video_codec_prefs", return_value=("hw", "h265")), \
             patch.object(self.viewer.vpu_codec, "ensure_vpu_ready", return_value=True), \
             patch.object(self.viewer, "_ota_fetch_rel", side_effect=OSError("offline")), \
             patch.object(self.viewer, "_apply_network_tuning"):
            self.assertFalse(self.viewer._vpu_boot_init_once())

        # 4. Future-proofing ota_stage_components: new vpu-runtime/ko/*.ko in signed manifest
        #    files_sha256 is staged even when absent from the running process's OTA_VPU_FILES.
        stage_dir = self.root / "ota_stage_vpu"
        stage_dir.mkdir()
        extra_rel = "vpu-runtime/ko/extra_future.ko"
        extra_bin = b"\x7fELF" + b"FUT" + b"\x00" * 5000
        extra_sha = hashlib.sha256(extra_bin).hexdigest()
        fake_host = types.SimpleNamespace(
            OTA_SIDECARS=(),
            OTA_SIDECAR_ALLOW_CREATE=frozenset(),
            OTA_VPU_FILES=(),
            _ota_vpu_platform_eligible=lambda: True,
            _ota_fetch_rel=lambda rel, base, timeout, limit, validate: (
                (extra_bin, base) if rel == extra_rel and validate(extra_bin) else (_ for _ in ()).throw(ValueError(rel))
            ),
        )
        staged, skipped = ota_updater.ota_stage_components(
            fake_host, "https://mirror.example", str(tsf), str(stage_dir),
            manifest={"files_sha256": {extra_rel: extra_sha}},
        )
        self.assertEqual(skipped, 0)
        self.assertEqual(len(staged), 1)
        self.assertEqual(staged[0][0], "vpu/ko/extra_future.ko")
        self.assertEqual(staged[0][2], 0o644)
        self.assertTrue(staged[0][3])
        self.assertEqual(Path(staged[0][1]).read_bytes(), extra_bin)

    def test_ffmpeg_capability_probe_profile_gating_and_hybrid_fallback(self):
        # 1. Real probe_ffmpeg_capabilities parses FFmpeg 7.x vs 4.x vs missing binary and respects stat cache + force=True
        with patch.object(vpu_codec, "probe_ffmpeg_capabilities", side_effect=self._real_probe_ffmpeg):
            vpu_codec.invalidate_ffmpeg_probe_cache()
            fake_ff = self.root / "fake_ffmpeg"
            fake_ff.write_bytes(b"old-4.4")

            def _run_v4(cmd, **_kw):
                if "-version" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="ffmpeg version 4.4.4 Copyright (c) 2000-2023\n", stderr="")
                return types.SimpleNamespace(returncode=0, stdout="  -hls_ts_options <dictionary>\n", stderr="")

            def _run_v7(cmd, **_kw):
                if "-version" in cmd:
                    return types.SimpleNamespace(returncode=0, stdout="ffmpeg version 7.0.2-static https://johnvansickle.com/ffmpeg/\n", stderr="")
                return types.SimpleNamespace(returncode=0, stdout="  -hls_segment_options <dictionary>\n", stderr="")

            with patch.object(vpu_codec.subprocess, "run", side_effect=_run_v4) as mock_run:
                c4 = vpu_codec.probe_ffmpeg_capabilities(str(fake_ff))
                self.assertTrue(c4["present"])
                self.assertEqual(c4["version"], "4.4.4")
                self.assertFalse(c4["hls_segment_options"])
                self.assertFalse(c4["hybrid_supported"])
                self.assertIn("4.4.4", c4["reason"])
                # Second call hits stat-keyed cache without spawning subprocess
                calls_before = mock_run.call_count
                c4_cached = vpu_codec.probe_ffmpeg_capabilities(str(fake_ff))
                self.assertEqual(mock_run.call_count, calls_before)
                self.assertFalse(c4_cached["hybrid_supported"])

            # Replacing binary size/mtime or calling force=True invalidates cache and unlocks hybrid
            fake_ff.write_bytes(b"new-7.0.2-static-binary")
            with patch.object(vpu_codec.subprocess, "run", side_effect=_run_v7):
                c7 = vpu_codec.probe_ffmpeg_capabilities(str(fake_ff))
                self.assertTrue(c7["present"])
                self.assertEqual(c7["version"], "7.0.2-static")
                self.assertTrue(c7["hls_segment_options"])
                self.assertTrue(c7["hybrid_supported"])
                self.assertEqual(c7["reason"], "")

            # Missing binary cleanly reports present=False & hybrid_supported=False
            missing_ff = str(self.root / "no_such_ffmpeg")
            with patch.object(vpu_codec.shutil, "which", return_value=None):
                cm = vpu_codec.probe_ffmpeg_capabilities(missing_ff)
                self.assertFalse(cm["present"])
                self.assertFalse(cm["hybrid_supported"])
                self.assertIn("未检测到", cm["reason"])

        # 2. Legacy FFmpeg 4.x gates /api/video-codec, auto-clamps video_power_profile() to cool,
        #    blocks hetero_hybrid / hybrid_pulse, routes hybrid_sw_dec=True to pure vpu_transcode,
        #    and cleanly skips 5-stage FFmpeg m4s HW pipe so -hls_segment_options is NEVER emitted.
        legacy_ff = {
            "bin": "/usr/bin/ffmpeg", "present": True,
            "version_line": "ffmpeg version 4.4.4 Copyright (c) 2000-2023",
            "version": "4.4.4", "hls_segment_options": False,
            "hybrid_supported": False, "reason": "FFmpeg (4.4.4) 版本偏旧，缺少 hls_segment_options（需 5.0+）",
        }
        fake_probe_xcd = {
            "hw_available": True, "hw_reason": "", "kernel": vpu_codec.EXPECTED_KERNEL,
            "expected_kernel": vpu_codec.EXPECTED_KERNEL, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True, "transcode": True},
            "libs_ok": True,
        }
        fake_probe_no_xcd = dict(fake_probe_xcd, binaries=dict(fake_probe_xcd["binaries"], transcode=False))
        si_264 = {"codec": "h264", "width": 1280, "height": 960, "fps": 36.0}

        # Pre-seed persisted profile=performance (existing customer upgrading with FFmpeg 4.x)
        self.viewer.save_settings({"video_decode_mode": "hw", "video_power_profile": "performance", "video_codec": "h265"})

        with patch.object(vpu_codec, "probe_ffmpeg_capabilities", return_value=legacy_ff), \
             patch.object(vpu_codec, "probe_vpu_status", return_value=fake_probe_xcd), \
             patch.object(vpu_codec, "ensure_vpu_ready", return_value=True):
            # Effective runtime profile auto-clamps to 'cool'
            self.assertEqual(self.viewer.video_power_profile(), "cool")

            st, d_get = self.req("GET", "/api/video-codec")
            self.assertEqual(st, 200)
            self.assertEqual(d_get["profile"], "performance")
            self.assertEqual(d_get["effective_profile"], "cool")
            self.assertFalse(d_get["hybrid_supported"])
            self.assertTrue(d_get["profile_restricted"])
            self.assertEqual(d_get["ffmpeg_version"], "4.4.4")

            # POST switching to balanced or performance is rejected with HTTP 409
            for blocked in ("balanced", "performance"):
                st_b, d_b = self.req("POST", "/api/video-codec", {"mode": "hw", "profile": blocked})
                self.assertEqual(st_b, 409)
                self.assertFalse(d_b["ok"])
                self.assertIn("温度最低", d_b["msg"])

            # POST switching codec alone, switching to cool, or switching to sw still succeeds (200)
            st_c, d_c = self.req("POST", "/api/video-codec", {"codec": "h264"})
            self.assertEqual(st_c, 200)
            self.assertTrue(d_c["ok"])
            self.assertEqual(d_c["codec"], "h264")
            self.assertEqual(d_c["effective_profile"], "cool")

            st_cool, d_cool = self.req("POST", "/api/video-codec", {"mode": "hw", "profile": "cool"})
            self.assertEqual(st_cool, 200)
            self.assertEqual((d_cool["mode"], d_cool["profile"], d_cool["effective_profile"]), ("hw", "cool", "cool"))

            st_sw, d_sw = self.req("POST", "/api/video-codec", {"mode": "sw"})
            self.assertEqual(st_sw, 200)
            self.assertEqual(d_sw["mode"], "sw")

            # Scheduler helpers block hybrid even if profile="balanced"/"performance" is passed explicitly
            with patch.object(vpu_codec, "probe_mp4_stream_fast", return_value=si_264), \
                 patch.object(self.viewer, "ffmpeg_input_for", return_value="/mnt/mmc/a.mp4"), \
                 patch.object(self.viewer, "hybrid_burst_allowed", return_value=True):
                self.assertFalse(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "360p", "hw", "m4s", False, profile="performance"))
                self.assertFalse(self.viewer._can_hetero_hybrid_offload("/mnt/mmc/a.mp4", "480p", "hw", "m4s", False, profile="balanced"))
                with patch.object(vpu_codec, "has_vpu_transcode", return_value=False):
                    self.assertFalse(self.viewer._should_use_hybrid_pulse("/mnt/mmc/a.mp4", "360p", "hw", "m4s", False, False, profile="balanced"))

            # build_preview_parts_cmd(hybrid_sw_dec=True) on FFmpeg 4.x falls straight to pure vpu_transcode (no -hls_segment_options)
            cmd_xcd, used_xcd = vpu_codec.build_preview_parts_cmd(
                "/mnt/mmc/a.mp4", "/mnt/mmc/a.mp4", "/tmp/p-%d.m4s", 0, 10, 10.0, 1, 544, 352, 500, "m4s",
                "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
                src_info=si_264, probe=fake_probe_xcd, init_path="/tmp/init.mp4", playlist_path="/tmp/p.m3u8",
                hybrid_sw_dec=True,
            )
            self.assertTrue(used_xcd)
            self.assertIn("vpu_transcode", cmd_xcd[-1])
            self.assertNotIn("hls_segment_options", cmd_xcd[-1])

            # Rare fragmented HTTP input or missing vpu_transcode in m4s on FFmpeg 4.x skips crashing FFmpeg HW muxer cleanly
            cmd_frag, used_frag = vpu_codec.build_preview_parts_cmd(
                "/mnt/mmc/a.mp4", "http://127.0.0.1:8080/internal/img?f=a.mp4", "/tmp/p-%d.m4s", 0, 4, 4.0, 1,
                544, 352, 500, "m4s", "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
                src_info=si_264, probe=fake_probe_no_xcd, init_path="/tmp/init.mp4", playlist_path="/tmp/p.m3u8",
            )
            self.assertFalse(used_frag)
            self.assertNotIn("hls_segment_options", " ".join(str(x) for x in cmd_frag))

        # 3. After upgrading FFmpeg to 7.0.2, GET /api/video-codec?load=1 immediately unlocks balanced/performance
        with patch.object(vpu_codec, "probe_vpu_status", return_value=fake_probe_xcd), \
             patch.object(vpu_codec, "ensure_vpu_ready", return_value=True):
            st_re, d_re = self.req("GET", "/api/video-codec?load=1")
            self.assertEqual(st_re, 200)
            self.assertTrue(d_re["hybrid_supported"])
            self.assertEqual(d_re["ffmpeg_version"], "7.0.2-static")
            st_ok, d_ok = self.req("POST", "/api/video-codec", {"mode": "hw", "profile": "balanced", "codec": "h265"})
            self.assertEqual(st_ok, 200)
            self.assertTrue(d_ok["ok"])
            self.assertEqual(d_ok["effective_profile"], "balanced")

    def test_vpu_chroot_commands_inject_android_bionic_ld_library_path_without_leaking_to_host(self):
        vpu_codec = self.viewer.vpu_codec
        probe = {
            "hw_available": True,
            "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android",
            "chroot_dir": "/opt/vpu-runtime",
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True, "transcode": True},
        }
        want_ld = (
            "LD_LIBRARY_PATH=/opt/vpu-runtime:"
            "/apex/com.android.runtime/lib64/bionic:"
            "/system/lib64:/vendor/lib64:/apex/com.android.vndk.v33/lib64"
        )
        # 1. _vpu_dec_cmd and _vpu_enc_cmd apply per-command LD_LIBRARY_PATH directly on chroot (no export)
        dec_cmd = vpu_codec._vpu_dec_cmd("h264", 1280, 960, (640, 480), probe)
        enc_cmd = vpu_codec._vpu_enc_cmd("h265", 640, 480, 24, 900000, 48, probe)
        self.assertTrue(dec_cmd.startswith(want_ld + " /usr/sbin/chroot /opt/mu300/android /opt/vpu-runtime/vpu_h264_dec"))
        self.assertTrue(enc_cmd.startswith(want_ld + " /usr/sbin/chroot /opt/mu300/android /opt/vpu-runtime/vpu_h265_enc"))
        self.assertNotIn("export LD_LIBRARY_PATH", dec_cmd)
        self.assertNotIn("export LD_LIBRARY_PATH", enc_cmd)

        # 2. _build_vpu_transcode_cmd clears host LD_* first, then scopes LD_LIBRARY_PATH to exec chroot
        xcd_cmd = vpu_codec._build_vpu_transcode_cmd(probe, "/mnt/mmc/a.mp4", 0, 0, "/tmp/out", ["--format", "mp4"])
        self.assertEqual(xcd_cmd[:2], ["sh", "-c"])
        self.assertIn("unset LD_PRELOAD LD_LIBRARY_PATH;", xcd_cmd[2])
        self.assertIn(want_ld + " exec /usr/sbin/chroot /opt/mu300/android /opt/vpu-runtime/vpu_transcode", xcd_cmd[2])
        self.assertNotIn("export LD_LIBRARY_PATH", xcd_cmd[2])

        # 3. probe_vpu_status accepts clean MU300 layout where libc.so only lives under /apex/.../bionic
        aroot = self.root / "fake-mu300-android"
        (aroot / "apex/com.android.runtime/bin").mkdir(parents=True)
        (aroot / "apex/com.android.runtime/bin/linker64").write_bytes(b"\x7fELF")
        (aroot / "apex/com.android.runtime/lib64/bionic").mkdir(parents=True)
        vpu_dir = aroot / "opt/vpu-runtime"
        vpu_dir.mkdir(parents=True)
        for b in vpu_codec.VPU_BINARIES:
            (vpu_dir / b).write_bytes(b"\x7fELF")
        for lib in vpu_codec.VPU_LIBS:
            (vpu_dir / lib).write_bytes(b"\x7fELF")

        vpu_codec.invalidate_vpu_probe_cache()
        with patch.object(vpu_codec.shutil, "which", return_value="/usr/sbin/chroot"), \
             patch.object(vpu_codec, "_dev_synced", return_value=True), \
             patch.object(vpu_codec, "_is_char_dev", return_value=False), \
             patch.object(vpu_codec.os, "name", "posix"), \
             patch.object(vpu_codec.platform, "system", return_value="Linux"):
            st_missing = vpu_codec.probe_vpu_status(auto_load=False, android_root=str(aroot))
            self.assertFalse(st_missing["hw_available"])
            self.assertIn("libc.so", st_missing["hw_reason"])

            (aroot / "apex/com.android.runtime/lib64/bionic/libc.so").write_bytes(b"\x7fELF")
            vpu_codec.invalidate_vpu_probe_cache()
            st_apex = vpu_codec.probe_vpu_status(auto_load=False, android_root=str(aroot))
            self.assertTrue(st_apex["hw_available"], st_apex["hw_reason"])
            self.assertEqual(st_apex["hw_reason"], "")

    def _post_multipart(self, path, filename, payload):
        boundary = "----tsf-ff-test-boundary"
        body = (
            ("--%s\r\n" % boundary).encode("ascii")
            + ('Content-Disposition: form-data; name="file"; filename="%s"\r\n' % filename).encode("utf-8")
            + b"Content-Type: application/octet-stream\r\n\r\n"
            + payload
            + ("\r\n--%s--\r\n" % boundary).encode("ascii")
        )
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(
                "POST", path, body=body,
                headers={"Content-Type": "multipart/form-data; boundary=" + boundary},
            )
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_ffmpeg_upgrade_api_online_upload_concurrency_and_ota_sidecar(self):
        # 1. scripts/ffmpeg-system.py must be synced by OTA_SIDECARS + OTA_SIDECAR_ALLOW_CREATE
        self.assertIn(
            ("scripts/ffmpeg-system.py", "ffmpeg-system.py", b"def ensure", 2000),
            self.viewer.OTA_SIDECARS,
        )
        self.assertIn("ffmpeg-system.py", self.viewer.OTA_SIDECAR_ALLOW_CREATE)

        vpu_codec = self.viewer.vpu_codec
        fake_probe = {
            "hw_available": True, "hw_reason": "", "kernel": vpu_codec.EXPECTED_KERNEL,
            "expected_kernel": vpu_codec.EXPECTED_KERNEL, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "loader_present": True, "devices": {"vsp": True, "enc0": True, "ion": True},
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True, "transcode": True},
            "libs_ok": True,
        }
        # Reset module upgrade state cleanly
        with self.viewer._FFMPEG_UPG_LOCK:
            self.viewer._FFMPEG_UPG.update({
                "state": "idle", "phase": "", "msg": "", "source": "",
                "started_at": 0.0, "finished_at": 0.0, "ok": True,
            })

        # 2. Idle snapshot & GET /api/video-codec embedding ffmpeg_upgrade
        st0, d0 = self.req("GET", "/api/video-codec/ffmpeg-upgrade")
        self.assertEqual(st0, 200)
        self.assertEqual(d0["state"], "idle")

        caps_legacy = {
            "present": True, "version": "4.4.4", "version_line": "ffmpeg version 4.4.4",
            "hls_segment_options": False, "hybrid_supported": False, "reason": "",
        }
        caps_new = {
            "present": True, "version": "7.0.2-static", "version_line": "ffmpeg version 7.0.2-static",
            "hls_segment_options": True, "hybrid_supported": True, "reason": "",
        }
        current_caps = [caps_legacy]
        invalidated = []

        def fake_probe_ff(_bin="/usr/bin/ffmpeg", force=False):
            return dict(current_caps[0])

        def fake_invalidate():
            invalidated.append(1)

        # 3. Online upgrade parses [ffmpeg:*] progress, rejects concurrent 409, then invalidates cache & unlocks hybrid
        gate = threading.Event()
        seen_cmds = []

        class _FakeProc:
            def __init__(self, lines, rc=0, wait_gate=None):
                self._lines = list(lines)
                self._rc = rc
                self._wait_gate = wait_gate
                self.stdout = self._gen()

            def _gen(self):
                for idx, ln in enumerate(self._lines):
                    yield ln + "\n"
                    if idx == 0 and self._wait_gate is not None:
                        self._wait_gate.wait(timeout=3.0)

            def wait(self):
                return self._rc

            def kill(self):
                pass

        def fake_popen(cmd, **kw):
            seen_cmds.append(list(cmd))
            if "--upgrade-static" in cmd:
                current_caps[0] = caps_new
                return _FakeProc(
                    [
                        "[ffmpeg:download] 正在从 ghfast.top 下载… 45%",
                        "[ffmpeg:install] 正在安装到 /usr/bin…",
                    ],
                    rc=0,
                    wait_gate=gate,
                )
            if "--archive" in cmd:
                idx = cmd.index("--archive")
                arc_path = cmd[idx + 1]
                self.assertTrue(os.path.isfile(arc_path), "uploaded archive must exist while installer runs")
                if b"FAIL" in Path(arc_path).read_bytes():
                    return _FakeProc(["视频依赖检查失败：离线包不含 ARM64 可执行文件"], rc=1)
                current_caps[0] = caps_new
                return _FakeProc(["[ffmpeg:verify] 正在验证 FFmpeg…", "离线 FFmpeg/FFprobe 安装成功。"], rc=0)
            raise AssertionError("unexpected cmd: %r" % (cmd,))

        with patch.object(vpu_codec, "probe_vpu_status", return_value=fake_probe), \
             patch.object(vpu_codec, "probe_ffmpeg_capabilities", side_effect=fake_probe_ff), \
             patch.object(vpu_codec, "invalidate_ffmpeg_probe_cache", side_effect=fake_invalidate), \
             patch.object(self.viewer.subprocess, "Popen", side_effect=fake_popen):
            st_c, d_c = self.req("GET", "/api/video-codec")
            self.assertEqual(st_c, 200)
            self.assertFalse(d_c["hybrid_supported"])
            self.assertEqual(d_c["ffmpeg_upgrade"]["state"], "idle")

            st_go, d_go = self.req("POST", "/api/video-codec/ffmpeg-upgrade")
            self.assertEqual(st_go, 200)
            self.assertTrue(d_go["ok"])
            self.assertEqual(d_go["state"], "running")

            # Wait until progress line is parsed
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                _, snap = self.req("GET", "/api/video-codec/ffmpeg-upgrade")
                if snap.get("phase") == "download":
                    break
                time.sleep(0.02)
            self.assertEqual(snap["phase"], "download")
            self.assertIn("ghfast.top", snap["msg"])

            # Concurrent online or upload trigger must be rejected with 409
            st_dup, d_dup = self.req("POST", "/api/video-codec/ffmpeg-upgrade")
            self.assertEqual(st_dup, 409)
            self.assertFalse(d_dup["ok"])
            st_dup_up, d_dup_up = self._post_multipart("/api/video-codec/ffmpeg-upload", "ffmpeg.tar.xz", b"dummy")
            self.assertEqual(st_dup_up, 409)
            self.assertFalse(d_dup_up["ok"])

            # Release worker and wait for done
            gate.set()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                _, done_snap = self.req("GET", "/api/video-codec/ffmpeg-upgrade")
                if done_snap.get("state") == "done":
                    break
                time.sleep(0.02)
            self.assertEqual(done_snap["state"], "done")
            self.assertTrue(done_snap["ok"])
            self.assertTrue(done_snap["codec_status"]["hybrid_supported"])
            self.assertEqual(done_snap["codec_status"]["ffmpeg_version"], "7.0.2-static")
            self.assertGreaterEqual(len(invalidated), 1)
            self.assertIn("--upgrade-static", seen_cmds[0])

            # 4. Upload validation: reject bad extension (.zip -> 400)
            st_bad, d_bad = self._post_multipart("/api/video-codec/ffmpeg-upload", "wrong.zip", b"PK\x03\x04")
            self.assertEqual(st_bad, 400)
            self.assertFalse(d_bad["ok"])

            # 5. Valid offline .tar.xz upload runs --archive and cleans temp file afterward
            st_up, d_up = self._post_multipart(
                "/api/video-codec/ffmpeg-upload", "ffmpeg-arm64-7.0.2-static (1).tar.xz", b"OK-TARXZ"
            )
            self.assertEqual(st_up, 200)
            self.assertTrue(d_up["ok"])
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                _, up_done = self.req("GET", "/api/video-codec/ffmpeg-upgrade")
                if up_done.get("state") in ("done", "error"):
                    break
                time.sleep(0.02)
            self.assertEqual(up_done["state"], "done")
            arc_cmd = seen_cmds[-1]
            self.assertIn("--archive", arc_cmd)
            arc_tmp = arc_cmd[arc_cmd.index("--archive") + 1]
            self.assertFalse(os.path.exists(arc_tmp), "uploaded temp archive must be deleted after install")

            # 6. Failing archive surfaces clean error message and also deletes temp file
            st_fail_up, _ = self._post_multipart("/api/video-codec/ffmpeg-upload", "bad.tar.xz", b"FAIL-ARCHIVE")
            self.assertEqual(st_fail_up, 200)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                _, err_snap = self.req("GET", "/api/video-codec/ffmpeg-upgrade")
                if err_snap.get("state") == "error":
                    break
                time.sleep(0.02)
            self.assertEqual(err_snap["state"], "error")
            self.assertFalse(err_snap["ok"])
            self.assertIn("离线包不含 ARM64 可执行文件", err_snap["msg"])
            fail_tmp = seen_cmds[-1][seen_cmds[-1].index("--archive") + 1]
            self.assertFalse(os.path.exists(fail_tmp))

    def test_live_endpoints_emit_local_wall_clock_header(self):
        for ep in ("/api/timeline?cat=RecentClips&gaps=0", "/api/live/status"):
            conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
            try:
                conn.request("GET", ep)
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 200, ep)
                hdr = resp.getheader("X-TSF-Local-Now") or ""
                self.assertRegex(hdr, r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", f"{ep} header={hdr!r}")
            finally:
                conn.close()

    def test_hw_decode_stream_guards_and_multicam_error_propagation(self):
        # 1. Valid 8-bit 4:2:0 streams (HW3 & HW4 non-16-aligned 1448x938 / 2896x1876) pass
        self.assertTrue(vpu_codec._can_hw_decode_stream({"codec": "h264", "width": 1448, "height": 938, "bit_depth": 8, "chroma_420": True}))
        self.assertTrue(vpu_codec._can_hw_decode_stream({"codec": "hevc", "width": 2896, "height": 1876, "bit_depth": 8, "chroma_420": True}))
        self.assertTrue(vpu_codec._can_hw_decode_stream({"codec": "h264", "width": 1920, "height": 1080, "pix_fmt": "yuv420p"}))
        # 2. 10-bit, non-4:2:0, unsupported pix_fmt, or >4096 dimensions cleanly fall back to SW
        self.assertFalse(vpu_codec._can_hw_decode_stream({"codec": "hevc", "width": 1448, "height": 938, "bit_depth": 10, "chroma_420": True}))
        self.assertFalse(vpu_codec._can_hw_decode_stream({"codec": "h264", "width": 1448, "height": 938, "bit_depth": 8, "chroma_420": False}))
        self.assertFalse(vpu_codec._can_hw_decode_stream({"codec": "hevc", "width": 1448, "height": 938, "pix_fmt": "yuv420p10le"}))
        self.assertFalse(vpu_codec._can_hw_decode_stream({"codec": "h264", "width": 4160, "height": 2160}))

        # 3. Pure-Python MP4 moov probe detects 10-bit avcC (High10=110) and hvcC (bitDepthLumaMinus8=2)
        def _box(typ, payload):
            return struct.pack(">I4s", 8 + len(payload), typ) + payload

        def _make_mp4(name, fmt, cfg_box, w=1448, h=938):
            vse = b"\x00" * 24 + struct.pack(">HH", w, h) + b"\x00" * 50 + cfg_box
            mdhd = _box(b"mdhd", struct.pack(">4sIIIIHH", b"\x00\x00\x00\x00", 0, 0, 36000, 180000, 0, 0))
            stsd = _box(b"stsd", b"\x00\x00\x00\x00\x00\x00\x00\x01" + _box(fmt, vse))
            stts = _box(b"stts", struct.pack(">4sIII", b"\x00\x00\x00\x00", 1, 180, 1000))
            stss = _box(b"stss", struct.pack(">4sII", b"\x00\x00\x00\x00", 1, 1))
            p = self.root / name
            p.write_bytes(
                _box(b"ftyp", b"isom\x00\x00\x02\x00isom")
                + _box(b"moov", _box(b"trak", _box(b"mdia", mdhd + _box(b"minf", _box(b"stbl", stsd + stts + stss)))))
            )
            return p

        p_avc8 = _make_mp4("avc8.mp4", b"avc1", _box(b"avcC", b"\x01\x64\x00\x2a\xff"))
        p_avc10 = _make_mp4("avc10.mp4", b"avc1", _box(b"avcC", b"\x01\x6e\x00\x2a\xff"))
        p_avc422 = _make_mp4("avc422.mp4", b"avc1", _box(b"avcC", b"\x01\x7a\x00\x2a\xff"))
        hvcc_8 = bytearray(23); hvcc_8[0] = 1; hvcc_8[1] = 1; hvcc_8[16] = 0xFD; hvcc_8[17] = 0xF8; hvcc_8[18] = 0xF8
        hvcc_10 = bytearray(hvcc_8); hvcc_10[1] = 2; hvcc_10[17] = 0xFA; hvcc_10[18] = 0xFA
        p_hevc8 = _make_mp4("hevc8.mp4", b"hvc1", _box(b"hvcC", bytes(hvcc_8)))
        p_hevc10 = _make_mp4("hevc10.mp4", b"hvc1", _box(b"hvcC", bytes(hvcc_10)))

        self.assertTrue(vpu_codec._can_hw_decode_stream(vpu_codec.probe_mp4_stream_fast(str(p_avc8))))
        self.assertFalse(vpu_codec._can_hw_decode_stream(vpu_codec.probe_mp4_stream_fast(str(p_avc10))))
        self.assertFalse(vpu_codec._can_hw_decode_stream(vpu_codec.probe_mp4_stream_fast(str(p_avc422))))
        self.assertTrue(vpu_codec._can_hw_decode_stream(vpu_codec.probe_mp4_stream_fast(str(p_hevc8))))
        self.assertFalse(vpu_codec._can_hw_decode_stream(vpu_codec.probe_mp4_stream_fast(str(p_hevc10))))

        # 4. build_export_multicam_hw_cmd propagates background HW decoder failure via ERR_F/DONE_F
        fake_probe = {
            "hw_available": True, "chroot_bin": "/usr/sbin/chroot",
            "android_root": "/opt/mu300/android", "chroot_dir": "/opt/vpu-runtime",
            "binaries": {"h264_dec": True, "h265_dec": True, "h264_enc": True, "h265_enc": True, "transcode": True},
        }
        items = [(str(p_avc8), str(p_avc8), 0.0, 4.0)] * 4
        cmd = vpu_codec.build_export_multicam_hw_cmd(
            items, str(self.root), str(self.root / "out.mp4"),
            [(320, 240)] * 4, [(0, 0), (320, 0), (0, 240), (320, 240)],
            640, 480, 24, None, None, "h265", "480p", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            probe=fake_probe,
        )
        self.assertIsNotNone(cmd)
        script = cmd[-1]
        self.assertIn("DONE_F=", script)
        self.assertIn("ERR_F=", script)
        self.assertIn('if [ "$RC" -eq 0 ] && [ -s "$ERR_F" ]; then RC=1; fi', script)


if __name__ == "__main__":
    unittest.main()
