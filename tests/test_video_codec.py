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
import types
import unittest
from unittest.mock import patch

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
        hw_prev, used_hw_prev = vpu_codec.build_preview_parts_cmd(
            "/clip.mp4", "/clip.mp4", "/tmp/p_%d.tmp", 0, 4, 4.0, 1, 640, 480, 500, "mp4",
            "hw", "h264", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", src_info=si_264, probe=fake_probe_ok,
        )
        self.assertTrue(used_hw_prev)
        self.assertIn("vpu_h264_enc 640 480 24 500000 2 24", hw_prev[-1])
        self.assertIn("-probesize 262144", hw_prev[-1])
        self.assertIn("-analyzeduration 50000", hw_prev[-1])
        self.assertIn("-flush_packets 1", hw_prev[-1])
        # Regression guard: -fflags +nobuffer discards probed packets and breaks tail/short fMP4s
        self.assertNotIn("+nobuffer", hw_prev[-1])

        # 1b. SW H.265 segmented preview disables B-frames so pts_time starts at 0.000000 for MSE
        sw_prev, _ = vpu_codec.build_preview_parts_cmd(
            "/clip.mp4", "/clip.mp4", "/tmp/p_%d.mp4", 0, 4, 4.0, 1, 640, 480, 500, "mp4",
            "sw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=fake_probe_no,
        )
        self.assertTrue(any("bframes=0" in str(a) for a in sw_prev))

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
            self.assertNotEqual(p.name.lower(), "makefile")
        # Kernel modules must have DWARF debug info stripped before committing to public repo
        ko_raw = (vpu_dir / "ko" / "vpu.ko").read_bytes()
        self.assertEqual(ko_raw[:4], b"\x7fELF", "Not an ELF module: vpu.ko")
        for dbg in (b".debug_info", b".debug_line", b".debug_str"):
            self.assertNotIn(dbg, ko_raw, f"Unstripped DWARF section {dbg!r} in vpu.ko")
        # All 4 compiled CLI binaries must be path-decoupled and stripped (no .symtab / DWARF)
        for bname in vpu_codec.VPU_BINARIES:
            raw = (vpu_dir / "bin" / bname).read_bytes()
            self.assertEqual(raw[:4], b"\x7fELF", f"Not an ELF binary: {bname}")
            self.assertNotIn(b"sentrypod", raw, f"Hardcoded sentrypod path in {bname}")
            self.assertNotIn(b"vpu-poc", raw, f"Hardcoded vpu-poc path in {bname}")
            self.assertNotIn(b".symtab", raw, f"Unstripped .symtab in {bname}")
            self.assertNotIn(b".debug_info", raw, f"Unstripped .debug_info in {bname}")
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
        empty_fmp4 = b"\x00\x00\x00\x18ftypiso5\x00\x00\x02\x00iso5iso6mp41\x00\x00\x00\x20moov" + b"\x00" * 24
        valid_fmp4 = empty_fmp4 + b"\x00\x00\x00\x18moof" + b"\x00" * 16 + b"\x00\x00\x00\x10mdat" + b"\x00" * 8
        self.assertFalse(self.viewer._valid_preview_bytes(b"", "mp4"))
        self.assertFalse(self.viewer._valid_preview_bytes(empty_fmp4, "mp4"))
        self.assertTrue(self.viewer._valid_preview_bytes(valid_fmp4, "mp4"))
        bad_path = self.root / "bad.mp4"
        good_path = self.root / "good.mp4"
        bad_path.write_bytes(empty_fmp4)
        good_path.write_bytes(valid_fmp4)
        self.assertFalse(self.viewer._valid_preview_part(str(bad_path), "mp4"))
        self.assertTrue(self.viewer._valid_preview_part(str(good_path), "mp4"))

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
            self.assertEqual(len(upd1), 13)  # vpu-load.sh + 12 vpu-runtime artifacts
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
        cmd, used_hw = vpu_codec.build_preview_parts_cmd(
            str(vfr_mp4), str(vfr_mp4), "/tmp/p_%d.tmp", 1, 4, 4.0, 1, 480, 360, 320, "mp4",
            "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe",
            src_info={"codec": "h264", "width": 1280, "height": 960, "fps": 30.0},
            probe=fake_probe,
        )
        self.assertTrue(used_hw)
        self.assertIn("-r 24.000", cmd[-1])
        self.assertNotIn("-r 30.000", cmd[-1])

        # Verify HW batch sizing: seek (ahead=False, prime=True) uses 3s so first 1-2s reveal immediately
        # while the 3rd second finishes in background; steady-state ahead scales to 8s and warm uses 3s.
        self.assertEqual(self.viewer._preview_batch_size("360p", False, False, True, hw=True), 3)
        self.assertEqual(self.viewer._preview_batch_size("720p", False, False, True, hw=True), 3)
        self.assertEqual(self.viewer._preview_batch_size("360p", True, False, False, hw=True), 8)
        self.assertEqual(self.viewer._preview_batch_size("360p", True, True, False, hw=True), 3)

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

        # Verify _hw_preview_slots policy: 4 slots for cool 360p/480p seek & low-water rescue (priority 0 & 1),
        # 2 slots for steady-state/720p/warm/low-mem, 0 at >=85C, 1 for SW.
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value={"hw_available": True}), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_mem_available_kb", return_value=600000):
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 0), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 1), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "480p", 0), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "480p", 1), 4)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "720p", 0), 2)
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 2), 2)
            self.assertEqual(self.viewer._hw_preview_slots("sw", "360p", 0), 1)
        with patch.object(self.viewer.vpu_codec, "probe_vpu_status", return_value={"hw_available": True}), \
             patch.object(self.viewer, "hw_thermal_tier", return_value=3), \
             patch.object(self.viewer, "_mem_available_kb", return_value=220000):
            self.assertEqual(self.viewer._hw_preview_slots("hw", "360p", 0), 2)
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

        def par_encode(fp, quality, prefix, index, duration, transport, ahead, connected, warm, startup_boost):
            with lock:
                cur_active[0] += 1
                concurrent_peak[0] = max(concurrent_peak[0], cur_active[0])
            try:
                all_in.wait()
                Path(f"{prefix}{index}.{transport}").write_bytes(b"ok-part")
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
            futs = [pool.submit(self.viewer.preview_part, str(cp), "360p", 0, 10, "mp4", False, lambda: True) for cp in cams]
            for f in futs:
                self.assertEqual(f.result(timeout=5), b"ok-part")
        self.assertEqual(concurrent_peak[0], 4, "all four cameras must run concurrently in 4-slot HW seek burst")
        # Wait briefly for daemon stream cleanup and verify Q_SEM is free
        self.assertTrue(self.viewer.Q_SEM.acquire(timeout=2), "Q_SEM must be released after parallel HW streams exit")
        self.viewer.Q_SEM.release()


if __name__ == "__main__":
    unittest.main()
