"""Unit and integration tests for Feishu video push optimizations:
- exFAT LastModifiedUtcOffset (UTC) decoding & trigger-clip readiness
- HW4 8-px alignment, USER_TRANS priority over prewarm, 24fps + area + filter_threads=2
- Instant alert card + deduplicated async background video delivery (vs sync on test=True)
- Streaming 64KB chunked multipart upload with live progress & cancellation
- Cross-minute multi-segment single-pass VPU HW encode export pipeline
"""
import calendar
import http.server
import importlib.util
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
from unittest import mock

if "fcntl" not in sys.modules:
    _fcntl = types.ModuleType("fcntl")
    _fcntl.LOCK_EX = 2
    _fcntl.LOCK_NB = 4
    _fcntl.LOCK_UN = 8
    _fcntl.flock = lambda *a, **kw: None
    sys.modules["fcntl"] = _fcntl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import image_media
import notify_service
import vpu_codec

SPEC = importlib.util.spec_from_file_location("sentry_viewer_fsopt", ROOT / "sentry-viewer.py")
SV = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SV)

# Reuse ExFatBuilder & encode_dos_time from test_image_media
IM_SPEC = importlib.util.spec_from_file_location("test_image_media_helper", ROOT / "tests" / "test_image_media.py")
IM_HELPER = importlib.util.module_from_spec(IM_SPEC)
IM_SPEC.loader.exec_module(IM_HELPER)


def _fake_probe(transcode=True):
    return {
        "hw_available": True,
        "hw_reason": "",
        "kernel": vpu_codec.EXPECTED_KERNEL,
        "expected_kernel": vpu_codec.EXPECTED_KERNEL,
        "chroot_bin": "/usr/sbin/chroot",
        "android_root": "/opt/mu300/android",
        "chroot_dir": "/opt/vpu-runtime",
        "loader_present": True,
        "devices": {"vsp": True, "enc0": True, "ion": True},
        "binaries": {
            "h264_dec": True, "h265_dec": True,
            "h264_enc": True, "h265_enc": True,
            "transcode": transcode,
        },
        "libs_ok": True,
    }


class _ExFatUtcBuilder(IM_HELPER.ExFatBuilder):
    """ExFatBuilder extension supporting byte 23 (LastModifiedUtcOffset)."""

    @staticmethod
    def _dir_entry_utc(name, cluster, size, *, directory=False, contiguous=True, vdl=None, mtime_dos=None, utc_off=0):
        raw = bytearray(IM_HELPER.ExFatBuilder._dir_entry(
            name, cluster, size, directory=directory, contiguous=contiguous, vdl=vdl, mtime_dos=mtime_dos
        ))
        raw[23] = utc_off & 0xFF
        struct.pack_into("<H", raw, 2, IM_HELPER.rotate_checksum(raw, 16, (2, 3)))
        return bytes(raw)

    def write_dir_utc(self, items):
        blob = b"".join(
            self._dir_entry_utc(n, cl, sz, directory=is_d, contiguous=nfc, vdl=vdl, mtime_dos=mt, utc_off=uo)
            for n, cl, sz, is_d, nfc, vdl, mt, uo in items
        )
        first, contiguous = self.write_file_data(blob, fragmented=False)
        size = max(IM_HELPER.BPS, ((len(blob) + IM_HELPER.BPS - 1) // IM_HELPER.BPS) * IM_HELPER.BPS)
        return first, size, contiguous


class FeishuPushOptimizationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.archive = self.base / "archive"
        self.res_dir = self.base / "res"
        self.stitch_dir = self.base / "stitch"
        self.archive.mkdir(parents=True, exist_ok=True)
        self.res_dir.mkdir(parents=True, exist_ok=True)
        self.stitch_dir.mkdir(parents=True, exist_ok=True)
        self.conf_path = self.base / "notify.json"
        self.state_path = self.base / "notify-state.json"

        self.patches = [
            mock.patch.object(SV, "ARCHIVE", str(self.archive)),
            mock.patch.object(SV, "RES_DIR", str(self.res_dir)),
            mock.patch.object(SV, "STITCH_DIR", str(self.stitch_dir)),
            mock.patch.object(SV, "NOTIFY_CONF", str(self.conf_path)),
            mock.patch.object(SV, "NOTIFY_STATE", str(self.state_path)),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: notify_service.drain_feishu_video_queue(timeout=3.0))

    def test_1_exfat_dos_time_utc_offset_and_trigger_clip_readiness(self):
        # 1. Pure dos_time UTC offset decoding:
        #    Tesla writes 2026-12-05 01:35:54 UTC with utc_off=0x80 (OffsetValid=1, offset=0)
        dos_utc = IM_HELPER.encode_dos_time(2026, 12, 5, 1, 35, 54)
        expected_epoch = int(calendar.timegm((2026, 12, 5, 1, 35, 54, 0, 0, 0)))
        self.assertEqual(image_media.dos_time(dos_utc, 0x80), expected_epoch)
        #    Positive offset UTC+8 (32 * 15min = 0x20 -> 0xA0) for local 09:35:54 gives exact same epoch
        dos_cst = IM_HELPER.encode_dos_time(2026, 12, 5, 9, 35, 54)
        self.assertEqual(image_media.dos_time(dos_cst, 0x80 | 32), expected_epoch)
        #    Negative offset UTC-8 (-32 in signed 7-bit = 96 = 0x60 -> 0xE0) for 2026-12-04 17:35:54 gives same epoch
        dos_pst = IM_HELPER.encode_dos_time(2026, 12, 4, 17, 35, 54)
        self.assertEqual(image_media.dos_time(dos_pst, 0x80 | (128 - 32)), expected_epoch)
        #    Valid bit unset (0x00) preserves local time.mktime behavior
        self.assertEqual(
            image_media.dos_time(dos_cst, 0x00),
            int(time.mktime((2026, 12, 5, 9, 35, 54, 0, 0, -1))),
        )

        # 2. End-to-end exFAT image with Tesla utc_off=0x80 + trigger clip finished earlier than trailing clip
        b = _ExFatUtcBuilder()
        ev_json = json.dumps({
            "timestamp": "2026-12-05T09:34:55",
            "camera": "5",  # left_repeater
            "reason": "sentry_aware_object_detection",
            "city": "测试市",
        }).encode("utf-8")
        mp4_data = IM_HELPER.build_synthetic_mp4(duration_sec=60)
        c_json, n_json = b.write_file_data(ev_json)
        c_trig, n_trig = b.write_file_data(mp4_data)
        c_trail, n_trail = b.write_file_data(mp4_data)

        mt_trig_dos = IM_HELPER.encode_dos_time(2026, 12, 5, 1, 35, 26)
        mt_trail_dos = IM_HELPER.encode_dos_time(2026, 12, 5, 1, 36, 54)
        mt_json_dos = IM_HELPER.encode_dos_time(2026, 12, 5, 1, 35, 54)

        ev_cl, ev_sz, ev_nfc = b.write_dir_utc([
            ("event.json", c_json, len(ev_json), False, n_json, len(ev_json), mt_json_dos, 0x80),
            ("2026-12-05_09-34-25-left_repeater.mp4", c_trig, len(mp4_data), False, n_trig, len(mp4_data), mt_trig_dos, 0x80),
            ("2026-12-05_09-35-26-front.mp4", c_trail, len(mp4_data), False, n_trail, len(mp4_data), mt_trail_dos, 0x80),
        ])
        sc_cl, sc_sz, sc_nfc = b.write_dir_utc([
            ("2026-12-05_09-35-57", ev_cl, ev_sz, True, ev_nfc, ev_sz, mt_json_dos, 0x80),
        ])
        tc_cl, tc_sz, tc_nfc = b.write_dir_utc([
            ("SentryClips", sc_cl, sc_sz, True, sc_nfc, sc_sz, mt_json_dos, 0x80),
        ])
        img_bytes = b.finalize([
            ("TeslaCam", tc_cl, tc_sz, True, tc_nfc, tc_sz, mt_json_dos),
        ])
        img_path = self.base / "teslacam.img"
        img_path.write_bytes(img_bytes)

        idx = image_media.ImageIndex(str(img_path))
        metas = idx.scan_event_metas(("SentryClips",))
        info = metas["SentryClips"]["2026-12-05_09-35-57"]
        self.assertTrue(info["trigger_ready"])
        self.assertEqual(info["trigger_mtime"], int(calendar.timegm((2026, 12, 5, 1, 35, 26, 0, 0, 0))))
        self.assertEqual(info["newest_mtime"], int(calendar.timegm((2026, 12, 5, 1, 36, 54, 0, 0, 0))))
        self.assertEqual(info["mtime"], int(calendar.timegm((2026, 12, 5, 1, 35, 54, 0, 0, 0))))

    def test_2_notify_scan_uses_trigger_mtime_and_pick_clip_retries_force_refresh(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": True,
            "mode": "dm",
            "app_id": "cli_demo",
            "app_secret": "sec_demo",
            "receive_id": "ou_demo",
            "media": "video",
            "delay": 20,
        })
        self.state_path.write_text(json.dumps({"init": 1, "seen": {}}), encoding="utf-8")
        now = time.time()
        ev_name = SV.datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        # Trigger clip finished 25s ago (>= delay=20), while trailing clip updated newest_mtime 2s ago!
        usb_snap = {
            "SentryClips": {
                ev_name: {
                    "meta": {"reason": "sentry_aware_object_detection", "camera": "5"},
                    "mtime": int(now - 10),
                    "newest_mtime": int(now - 2),
                    "video_count": 6,
                    "trigger_ready": True,
                    "trigger_mtime": int(now - 25),
                }
            }
        }
        pushed = []
        with mock.patch.object(SV.IMAGE_INDEX, "scan_event_metas", return_value=usb_snap), \
                mock.patch.object(SV, "notify_push", side_effect=lambda *a, **kw: (pushed.append(a) or (True, "ok"))):
            sent = SV.notify_scan()
        self.assertEqual(sent, 1, "Must fire immediately once trigger_mtime >= delay despite fresh trailing clips")
        self.assertEqual(len(pushed), 1)

        # pick_clip force=True retry when first non-forced cache lookup returns empty
        calls = []
        fake_entry = object()

        def fake_get_files(cat, name, force=False):
            calls.append(force)
            return {"2026-12-05_09-34-25-front.mp4": fake_entry} if force else {}

        with mock.patch.object(SV.IMAGE_INDEX, "get_event_files", side_effect=fake_get_files), \
                mock.patch.object(SV.IMAGE_INDEX, "get_event_meta", return_value={}):
            fp, _off, _meta = SV._pick_clip("SentryClips", "2026-12-05_09-35-57", allow_image=True)
        self.assertIs(fp, fake_entry)
        self.assertEqual(calls, [False, True])

    def test_3_hw4_8px_align_user_trans_priority_and_24fps_push_cmd(self):
        fake_ff = self.base / "ffmpeg"
        fake_ff.write_text("#!/bin/sh\n", encoding="utf-8")
        src = self.base / "hw4.mp4"
        src.write_bytes(b"mp4")

        captured = {}

        def fake_build(fp, ff_in, tmp_out, ss, dur, ow, oh, kbps, ass, fdir, mode, codec, fbin, pbin, open_media_fn=None):
            captured["ow"] = ow
            captured["oh"] = oh
            captured["kbps"] = kbps
            captured["ut_during_build"] = SV.USER_TRANS[0]
            Path(tmp_out).parent.mkdir(parents=True, exist_ok=True)
            Path(tmp_out).write_bytes(b"okmp4")
            return ["true"], True

        ut_inside_run = []

        def fake_run(cmd, timeout=300, env=None):
            ut_inside_run.append(SV.USER_TRANS[0])
            return types.SimpleNamespace(returncode=0, stderr=b"")

        # HW4 1448x938 @ 480p -> must align to 744x480 (% 8 == 0!) and bump USER_TRANS[0] during Q_SEM
        ut_before = SV.USER_TRANS[0]
        with mock.patch.object(SV, "FFMPEG_BIN", str(fake_ff)), \
                mock.patch.object(SV, "probe_duration", return_value=60.0), \
                mock.patch.object(SV, "probe_size", return_value=(1448, 938)), \
                mock.patch.object(SV, "_wm_ass", return_value=""), \
                mock.patch.object(SV, "video_codec_prefs", return_value=("hw", "h265")), \
                mock.patch.object(SV.vpu_codec, "build_push_video_cmd", side_effect=fake_build), \
                mock.patch.object(SV.vpu_codec, "run_cmd_tree", side_effect=fake_run):
            out = SV._make_push_video(str(src), 15.0, "480p", 30)
        self.assertTrue(Path(out).is_file())
        self.assertEqual((captured["ow"], captured["oh"]), (744, 480))
        self.assertEqual(captured["ow"] % 8, 0)
        self.assertEqual(captured["oh"] % 8, 0)
        self.assertEqual(ut_inside_run, [ut_before + 1], "USER_TRANS must increment around Q_SEM so prewarm yields")
        self.assertEqual(SV.USER_TRANS[0], ut_before, "USER_TRANS must decrement after run")

        # Verify real vpu_codec.build_push_video_cmd accepts HW4 744x480 & 552x360 on HW, uses 24fps + area + filter_threads=2
        si_hw4 = {"codec": "hevc", "width": 1448, "height": 938, "fps": 36.0}
        pr_pipe = _fake_probe(transcode=False)
        pr_xcd = _fake_probe(transcode=True)
        with mock.patch.object(vpu_codec, "probe_video_stream", return_value=si_hw4), \
                mock.patch.object(vpu_codec, "_get_mp4_timing", return_value=None):
            cmd_wm, used_hw = vpu_codec.build_push_video_cmd(
                str(src), str(src), str(self.base / "p1.mp4"), 0.0, 30.0, 744, 480, 1200,
                "/tmp/wm.ass", "/fonts", "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=pr_pipe,
            )
            self.assertTrue(used_hw)
            self.assertIn("scale=744:480:flags=area", cmd_wm[-1])
            self.assertIn("fps=24", cmd_wm[-1])
            self.assertIn("-filter_threads 2", cmd_wm[-1])

            cmd_xcd, used_hw2 = vpu_codec.build_push_video_cmd(
                str(src), str(src), str(self.base / "p2.mp4"), 0.0, 30.0, 552, 360, 550,
                "", "", "hw", "h265", "/usr/bin/ffmpeg", "/usr/bin/ffprobe", probe=pr_xcd,
            )
            self.assertTrue(used_hw2)
            self.assertIn("vpu_transcode", cmd_xcd[-1])
            self.assertIn("--fps 24", cmd_xcd[-1])

    def test_4_instant_card_plus_async_video_queue_and_sync_test_mode(self):
        conf = {
            "feishu_enabled": True, "mode": "dm", "media": "video",
            "app_id": "cli_a", "app_secret": "sec_b", "receive_id": "ou_123",
            "quality": "480p", "vdur": 30,
        }
        dummy_vid = self.base / "vid.mp4"
        dummy_vid.write_bytes(b"0" * 4096)

        gate = threading.Event()
        started = threading.Event()
        events = []

        def slow_make(fp, off, q, dur):
            started.set()
            gate.wait(timeout=3.0)
            events.append(("make", fp))
            return str(dummy_vid)

        def rec_dm(c, card):
            events.append(("card", bool(card.get("elements"))))
            return True

        def rec_up(c, path, dur=30, on_progress=None, cancel_ev=None):
            events.append(("upload", path))
            return "fk_async"

        def rec_media(c, fk, ik=""):
            events.append(("media", fk, ik))
            return True

        # 1. Live alert (test=False): returns IMMEDIATELY after card while video transcode is still blocked on gate!
        with mock.patch.object(SV, "_event_trigger_image", return_value=(b"\xff\xd8\xff\xe0" + b"x" * 20, "image/jpeg")), \
                mock.patch.object(SV, "_feishu_upload_bytes", return_value="img_k1"), \
                mock.patch.object(SV, "_feishu_send_dm", side_effect=rec_dm), \
                mock.patch.object(SV, "_pick_clip", return_value=("/fake/clip.mp4", 10.0, {})), \
                mock.patch.object(SV, "_make_push_video", side_effect=slow_make), \
                mock.patch.object(SV, "_feishu_upload_file", side_effect=rec_up), \
                mock.patch.object(SV, "_feishu_send_media", side_effect=rec_media):
            t0 = time.monotonic()
            ok, msg = SV._feishu_push_one(conf, "SentryClips", "2026-12-05_10-00-00", test=False)
            dt = time.monotonic() - t0
            # Duplicate enqueue while in-flight is deduplicated
            dup = notify_service.enqueue_feishu_video(SV, conf, "SentryClips", "2026-12-05_10-00-00", "img_k1", "/fake/clip.mp4", 10.0)
            self.assertFalse(dup, "In-flight event must be deduplicated")
            self.assertTrue(ok)
            self.assertIn("后台发送中", msg)
            self.assertLess(dt, 0.5, "Alert card must return immediately without waiting for video transcode")
            self.assertTrue(started.wait(timeout=2.0), "Background worker should start transcoding")
            self.assertEqual(events, [("card", True)], "Card must be sent before video completes")
            gate.set()
            self.assertTrue(notify_service.drain_feishu_video_queue(timeout=3.0))
        self.assertEqual(events, [
            ("card", True),
            ("make", "/fake/clip.mp4"),
            ("upload", str(dummy_vid)),
            ("media", "fk_async", "img_k1"),
        ])

        # 2. Manual test (test=True): sends card AND runs video synchronously to report exact result
        events.clear()
        with mock.patch.object(SV, "_event_trigger_image", return_value=(b"\xff\xd8\xff\xe0" + b"x" * 20, "image/jpeg")), \
                mock.patch.object(SV, "_feishu_upload_bytes", return_value="img_k2"), \
                mock.patch.object(SV, "_feishu_send_dm", side_effect=rec_dm), \
                mock.patch.object(SV, "_pick_clip", return_value=("/fake/clip2.mp4", 10.0, {})), \
                mock.patch.object(SV, "_make_push_video", return_value=str(dummy_vid)), \
                mock.patch.object(SV, "_feishu_upload_file", side_effect=rec_up), \
                mock.patch.object(SV, "_feishu_send_media", side_effect=rec_media):
            ok_t, msg_t = SV._feishu_push_one(conf, "SentryClips", "2026-12-05_10-01-00", test=True)
        self.assertTrue(ok_t)
        self.assertIn("已推送 30 秒视频", msg_t)
        self.assertEqual([e[0] for e in events], ["card", "upload", "media"])

    def test_5_streaming_chunked_upload_progress_and_cancel(self):
        received = {"bodies": [], "headers": [], "fail_first": True}

        class MockFeishuHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                clen = int(self.headers.get("Content-Length", "0"))
                if received["fail_first"]:
                    received["fail_first"] = False
                    # Read partial then drop connection to verify single clean retry
                    self.rfile.read(min(clen, 1024))
                    self.connection.close()
                    return
                body = self.rfile.read(clen)
                received["headers"].append(dict(self.headers))
                received["bodies"].append(body)
                resp = json.dumps({"code": 0, "data": {"file_key": "file_v2_stream_ok"}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockFeishuHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        payload_bytes = (b"TESTMP4DATA01234" * 16384)  # 256 KB (> 4 chunks of 64 KB)
        mp4 = self.base / "stream_clip.mp4"
        mp4.write_bytes(payload_bytes)
        conf = {"app_id": "a", "app_secret": "b"}

        progress_calls = []

        with mock.patch.object(SV, "FEISHU_API", f"http://127.0.0.1:{port}"), \
                mock.patch.object(SV, "_feishu_token", return_value="tok_stream"), \
                mock.patch.object(notify_service, "_FEISHU_UPLOAD_CHUNK", 32768):
            fk = SV._feishu_upload_file(
                conf, str(mp4), dur=30,
                on_progress=lambda s, tot, bps: progress_calls.append((s, tot, bps)),
            )
        self.assertEqual(fk, "file_v2_stream_ok")
        self.assertEqual(len(received["bodies"]), 1)
        raw_body = received["bodies"][0]
        self.assertIn(b'name="file_type"\r\n\r\nmp4', raw_body)
        self.assertIn(b'name="duration"\r\n\r\n30000', raw_body)
        self.assertIn(payload_bytes, raw_body, "Streamed multipart body must carry exact byte-for-byte MP4")
        self.assertEqual(progress_calls[0][:2], (0, len(payload_bytes)))
        self.assertEqual(progress_calls[-1][:2], (len(payload_bytes), len(payload_bytes)))

        # Cancellation aborts immediately without retrying
        cancel_ev = threading.Event()
        cancel_ev.set()
        with mock.patch.object(SV, "FEISHU_API", f"http://127.0.0.1:{port}"), \
                mock.patch.object(SV, "_feishu_token", return_value="tok_stream"):
            with self.assertRaises(RuntimeError) as ctx:
                SV._feishu_upload_file(conf, str(mp4), dur=30, cancel_ev=cancel_ev)
        self.assertIn("已取消", str(ctx.exception))

    def test_6_multisegment_vpu_hw_export_and_upload_progress_in_export_worker(self):
        pr = _fake_probe(transcode=True)
        ev = self.archive / "SavedClips" / "2026-12-05_07-20-00"
        ev.mkdir(parents=True, exist_ok=True)
        cam_segs = []
        for c in ("front", "back", "left_repeater", "right_repeater"):
            p1 = ev / f"2026-12-05_07-19-00-{c}.mp4"
            p2 = ev / f"2026-12-05_07-20-00-{c}.mp4"
            p1.write_bytes(b"seg1")
            p2.write_bytes(b"seg2")
            cam_segs.append([(str(p1), 45.0, 15.0), (str(p2), 0.0, 15.0)])

        # 1. Direct command builder verification (4-cam 2-seg + ASS watermark + Feishu max_kbps)
        cmd = vpu_codec.build_export_multiseg_hw_enc_cmd(
            cam_segs, str(self.base / "multi.mp4"),
            [(320, 240)] * 4, [(0, 0), (320, 0), (0, 240), (320, 240)],
            640, 480, 24, "/tmp/wm.ass", "/fonts", "h265", "480p",
            "/usr/bin/ffmpeg", lambda p: str(p), probe=pr, max_kbps=1500,
        )
        self.assertIsNotNone(cmd)
        script = cmd[-1]
        self.assertIn("concat=n=2:v=1:a=0[v0]", script)
        self.assertIn("concat=n=2:v=1:a=0[v3]", script)
        self.assertIn("xstack=inputs=4:layout=0_0|320_0|0_240|320_240:fill=black[vg]", script)
        self.assertIn("subtitles=", script)
        self.assertIn("flags=area", script)
        self.assertIn("-r 24 -pix_fmt nv12", script)
        self.assertIn("vpu_h265_enc 640 480 24", script)
        self.assertIn("-color_primaries bt709", script)
        self.assertIn("-progress pipe:1", script)

        # 2. export_worker routes cross-minute export to build_export_multiseg_hw_enc_cmd + updates upload pct/stage
        out_mp4 = self.base / "worker_multi.mp4"
        job_id = "multi-hw-push-1"
        with SV.STITCH_LOCK:
            SV.STITCH_JOBS[job_id] = {"state": "running", "pct": 0, "stage": "", "cancel": threading.Event()}

        routed = {"called": False}

        def fake_multiseg(cs, op, cells, pos, ow, oh, fps, ass, fdir, codec, q, fbin, fin_fn, max_kbps=None):
            routed["called"] = True
            routed["ow"] = ow
            routed["oh"] = oh
            routed["max_kbps"] = max_kbps
            # Simulate real VPU raw-stream copy muxer where out_time_us=N/A and total_size ticks live
            return [sys.executable, "-c", (
                f"open({op!r}, 'wb').write(b'x' * 204800); "
                "print('out_time_us=N/A\\ntotal_size=1500000\\nprogress=continue', flush=True)"
            )]

        stages_seen = []

        def fake_upload(conf, path, dur=30, on_progress=None, cancel_ev=None):
            if on_progress:
                on_progress(102400, 204800, 512000.0)
                with SV.STITCH_LOCK:
                    stages_seen.append((SV.STITCH_JOBS[job_id]["pct"], SV.STITCH_JOBS[job_id]["stage"]))
                on_progress(204800, 204800, 600000.0)
                with SV.STITCH_LOCK:
                    stages_seen.append((SV.STITCH_JOBS[job_id]["pct"], SV.STITCH_JOBS[job_id]["stage"]))
            return "fk_multi_ok"

        with mock.patch.object(SV, "probe_size", return_value=(1280, 960)), \
                mock.patch.object(SV, "video_codec_prefs", return_value=("hw", "h265")), \
                mock.patch.object(vpu_codec, "build_export_multiseg_hw_enc_cmd", side_effect=fake_multiseg), \
                mock.patch.object(SV, "notify_conf", return_value={}), \
                mock.patch.object(SV, "_dm_ready", return_value=True), \
                mock.patch.object(SV, "_feishu_upload_file", side_effect=fake_upload), \
                mock.patch.object(SV, "_feishu_send_media"), \
                mock.patch.object(SV, "_feishu_send_dm"), \
                mock.patch.object(SV, "_feishu_card", return_value={}):
            SV._export_worker(
                job_id, cam_segs, str(out_mp4), 30.0, False, q="480p",
                push_info={"cat": "SavedClips", "name": "2026-12-05_07-20-00"},
            )

        self.assertTrue(routed["called"], "Cross-minute export must use build_export_multiseg_hw_enc_cmd")
        self.assertEqual(routed["ow"] % 8, 0)
        self.assertEqual(routed["oh"] % 8, 0)
        self.assertEqual(SV.STITCH_JOBS[job_id]["state"], "done")
        self.assertEqual(len(stages_seen), 2)
        self.assertGreaterEqual(stages_seen[0][0], 91)
        self.assertIn("正在上传飞书", stages_seen[0][1])
        self.assertIn("KB/s", stages_seen[0][1])
        self.assertEqual(stages_seen[1][0], 98)


if __name__ == "__main__":
    unittest.main()
