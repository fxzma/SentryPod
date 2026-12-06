"""Exercise ZIP selection, exact download quality and the shared export slot."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
from zipfile import ZipFile


class ExportRegressionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.root / "archive"
        self.category = "SentryClips"
        self.event = "2026-11-19_09-00-08"
        self.first = "2026-11-19_09-00-00"
        env = dict(TSF_ARCHIVE=str(self.archive), TSF_CACHE=str(self.root / "cache"),
                   TSF_FFMPEG=str(self.root / "missing-ffmpeg"), TSF_AUTH_FILE=str(self.root / "auth.conf"),
                   TSF_SETTINGS=str(self.root / "settings.json"))
        self.enterContext(patch.dict(os.environ, env))
        viewer_path = Path(__file__).resolve().parents[1] / "sentry-viewer.py"
        spec = importlib.util.spec_from_file_location("viewer", viewer_path)
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.AUTH_ON = False
        self.system_media_paths = (self.viewer.FFMPEG_BIN, self.viewer.FFPROBE_BIN)
        self.viewer.FFMPEG_BIN = str(self.root / 'missing-ffmpeg')

        self.event_dir = self.archive / self.category / self.event
        self.event_dir.mkdir(parents=True)
        for clip in (self.first, self.event):
            for camera in ("front", "back"):
                name = f"{clip}-{camera}.mp4"
                (self.event_dir / name).write_bytes(name.encode("ascii"))
        (self.event_dir / "event.json").write_text("{}", encoding="utf-8")

        self.server = self.enterContext(self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler))
        server_thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02})
        server_thread.start()
        self.addCleanup(server_thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, endpoint, body=None, headers=None, **query):
        if query:
            endpoint += "?" + urlencode(query)
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, endpoint, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.getheader("Content-Type"), response.read()
        finally:
            connection.close()

    def request_full(self, method, endpoint, body=None, headers=None, **query):
        if query:
            endpoint += "?" + urlencode(query)
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, endpoint, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    @property
    def zip_url(self):
        return f"/api/export/{self.category}/{self.event}"

    def test_configured_legacy_encoder_does_not_override_system_paths(self):
        self.assertEqual(self.system_media_paths, ('/usr/bin/ffmpeg', '/usr/bin/ffprobe'))

    def download_path(self, clip, camera):
        return f"/archive/{self.category}/{self.event}/{clip}-{camera}.mp4"

    def cache_variant(self, clip, camera, quality):
        original = self.event_dir / f"{clip}-{camera}.mp4"
        variant = Path(self.viewer._variant_path(str(original), quality))
        variant.parent.mkdir(parents=True, exist_ok=True)
        payload = f"{quality} {camera}".encode("ascii")
        variant.write_bytes(payload)
        return payload

    def test_zip_contains_only_cameras_from_selected_clip(self):
        status, _, data = self.request("GET", self.zip_url, clip=self.first, cams="back")
        self.assertEqual(status, 200)
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertCountEqual(archive.namelist(), [f"{self.event}/{self.first}-back.mp4", f"{self.event}/event.json"])

    def test_zip_missing_clip_does_not_select_latest(self):
        for method in ("GET", "HEAD"):
            with self.subTest(method=method):
                status, _, _ = self.request(method, self.zip_url, clip="2026-11-19_08-59-52")
                self.assertEqual(status, 404)

    def test_legacy_zip_without_clip_keeps_latest(self):
        status, _, data = self.request("GET", self.zip_url)
        self.assertEqual(status, 200)
        with ZipFile(io.BytesIO(data)) as archive:
            cameras = [name for name in archive.namelist() if name.endswith(".mp4")]
            self.assertCountEqual(cameras, [f"{self.event}/{self.event}-{cam}.mp4" for cam in ("front", "back")])

    def test_single_download_refuses_unavailable_exact_quality(self):
        path = self.download_path(self.first, "front")
        for method in ("GET", "HEAD"):
            with self.subTest(method=method):
                status, _, _ = self.request(method, "/dl", path=path, q="480p")
                self.assertEqual(status, 503)
        status, _, data = self.request("GET", "/dl", path=path)
        self.assertEqual((status, data), (200, f"{self.first}-front.mp4".encode("ascii")))

    def test_zip_does_not_mix_available_variant_with_original(self):
        self.cache_variant(self.first, "front", "480p")
        for method in ("GET", "HEAD"):
            with self.subTest(method=method):
                status, _, _ = self.request(method, self.zip_url, clip=self.first, cams="front,back", q="480p")
                self.assertEqual(status, 503)

    def test_downloads_use_cached_exact_quality(self):
        expected = self.cache_variant(self.first, "front", "480p")
        path = self.download_path(self.first, "front")
        self.assertEqual(self.request("GET", "/dl", path=path, q="480p"), (200, "video/mp4", expected))
        status, content_type, body = self.request("HEAD", self.zip_url, clip=self.first, cams="front", q="480p")
        self.assertEqual((status, content_type, body), (200, "application/zip", b""))
        status, _, data = self.request("GET", self.zip_url, clip=self.first, cams="front", q="480p")
        self.assertEqual(status, 200)
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(archive.read(f"{self.event}/{self.first}-front.mp4"), expected)

    def test_export_and_stitch_share_one_active_slot(self):
        probing = threading.Event()
        resume_export = threading.Event()
        viewer = self.viewer

        def probe_duration(path):
            if Path(path).name.startswith(self.first):
                probing.set()
                if not resume_export.wait(5):
                    raise TimeoutError("export test did not release its duration probe")
            return 4.0

        camera_names = ["front", "back"]
        files = [f"{self.first}-{camera}.mp4" for camera in camera_names]
        second_files = [f"{self.event}-{camera}.mp4" for camera in camera_names]
        with (patch.object(viewer, "FFMPEG_BIN", sys.executable),
              patch.object(viewer, "mem_available_mb", return_value=1024),
              patch.object(viewer, "probe_duration", side_effect=probe_duration),
              patch.object(viewer, "_export_worker", lambda *args: None),
              ThreadPoolExecutor(max_workers=2) as requests):
            first = requests.submit(viewer.start_export, self.category, self.event, camera_names, False, "orig", files)
            try:
                self.assertTrue(probing.wait(5), "first request did not reach the duration probe")
                second = requests.submit(viewer.start_export, self.category, self.event, camera_names, False, "orig", second_files)
                second_result = second.result(timeout=5)
            finally:
                resume_export.set()
            first_result = first.result(timeout=5)
        outcomes = [first_result, second_result]
        self.assertEqual(sum(job_id is not None for job_id, _ in outcomes), 1, outcomes)
        self.assertEqual(sum(job.get("state") == "running" for job in viewer.STITCH_JOBS.values()), 1)

    def test_streaming_zip_head_length_matches_get_and_passes_crc(self):
        status_h, headers_h, body_h = self.request_full("HEAD", self.zip_url, clip=self.first, cams="front,back")
        self.assertEqual(status_h, 200)
        self.assertEqual(body_h, b"")
        expected_len = int(headers_h.get("Content-Length") or headers_h.get("content-length"))
        status_g, headers_g, body_g = self.request_full("GET", self.zip_url, clip=self.first, cams="front,back")
        self.assertEqual(status_g, 200)
        self.assertEqual(len(body_g), expected_len)
        self.assertEqual(int(headers_g.get("Content-Length") or headers_g.get("content-length")), len(body_g))
        with ZipFile(io.BytesIO(body_g)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.read(f"{self.event}/{self.first}-front.mp4"),
                             f"{self.first}-front.mp4".encode("ascii"))
            self.assertEqual(archive.read(f"{self.event}/{self.first}-back.mp4"),
                             f"{self.first}-back.mp4".encode("ascii"))

    def test_burn_dl_supports_head_range_and_repeat_downloads(self):
        out_file = self.root / "burned.mp4"
        payload = b"0123456789abcdefghijklmnopqrstuvwxyz"
        out_file.write_bytes(payload)
        job_id = "test-job-dl"
        with self.viewer.STITCH_LOCK:
            self.viewer.STITCH_JOBS[job_id] = {
                "state": "done", "pct": 100, "path": str(out_file),
                "size": len(payload), "name": "clip_2路_30s.mp4",
                "done_at": 1e12, "push_feishu": False,
            }
        try:
            st_h, hdr_h, body_h = self.request_full("HEAD", "/api/export/burn/dl", id=job_id)
            self.assertEqual(st_h, 200)
            self.assertEqual(body_h, b"")
            self.assertEqual(int(hdr_h.get("Content-Length") or hdr_h.get("content-length")), len(payload))
            self.assertEqual((hdr_h.get("Accept-Ranges") or hdr_h.get("accept-ranges")), "bytes")

            st_r, hdr_r, body_r = self.request_full(
                "GET", "/api/export/burn/dl", headers={"Range": "bytes=4-13"}, id=job_id)
            self.assertEqual(st_r, 206)
            self.assertEqual(body_r, payload[4:14])
            self.assertEqual(hdr_r.get("Content-Range") or hdr_r.get("content-range"), f"bytes 4-13/{len(payload)}")

            st_1, _, body_1 = self.request_full("GET", "/api/export/burn/dl", id=job_id)
            st_2, _, body_2 = self.request_full("GET", "/api/export/burn/dl", id=job_id)
            self.assertEqual((st_1, body_1), (200, payload))
            self.assertEqual((st_2, body_2), (200, payload))
            self.assertTrue(out_file.is_file())
        finally:
            with self.viewer.STITCH_LOCK:
                self.viewer.STITCH_JOBS.pop(job_id, None)

    def test_cancel_export_endpoint_marks_cancelled_and_frees_slot(self):
        import json as _json
        job_id = "cancel-job-1"
        cancel_ev = threading.Event()
        with self.viewer.STITCH_LOCK:
            self.viewer.STITCH_JOBS[job_id] = {
                "state": "running", "pct": 25, "path": None,
                "out_path": str(self.root / "cancel.mp4"), "size": 0,
                "name": "x.mp4", "cancel": cancel_ev, "proc": None,
            }
        try:
            st, _, raw = self.request(
                "POST", "/api/export/cancel",
                body=_json.dumps({"id": job_id}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(st, 200)
            self.assertTrue(_json.loads(raw.decode("utf-8"))["ok"])
            self.assertTrue(cancel_ev.is_set())
            self.assertEqual(self.viewer.STITCH_JOBS[job_id]["state"], "cancelled")
        finally:
            with self.viewer.STITCH_LOCK:
                self.viewer.STITCH_JOBS.pop(job_id, None)

    def test_start_export_multi_segment_trim_and_duration_limit(self):
        viewer = self.viewer
        captured = {}

        def fake_worker(job_id, paths, out_path, total, wm, q="720p", meta=None, push_info=None):
            captured["paths"] = paths
            captured["total"] = total
            captured["q"] = q
            with viewer.STITCH_LOCK:
                viewer.STITCH_JOBS[job_id]["state"] = "done"

        segs = [
            {"cat": self.category, "event": self.event,
             "files": [f"{self.first}-front.mp4", f"{self.first}-back.mp4"], "ss": 45, "dur": 15},
            {"cat": self.category, "event": self.event,
             "files": [f"{self.event}-front.mp4", f"{self.event}-back.mp4"], "ss": 0, "dur": 20},
        ]
        with (patch.object(viewer, "FFMPEG_BIN", sys.executable),
              patch.object(viewer, "mem_available_mb", return_value=1024),
              patch.object(viewer, "probe_duration", return_value=60.0),
              patch.object(viewer, "_export_worker", side_effect=fake_worker)):
            job_id, err = viewer.start_export(
                self.category, self.event, ["front", "back"], wm=False, q="720p", segments=segs)
            self.assertIsNotNone(job_id, err)
            # Wait briefly for worker thread
            for _ in range(50):
                if "paths" in captured:
                    break
                threading.Event().wait(0.02)
            self.assertEqual(len(captured["paths"]), 2)
            self.assertEqual(len(captured["paths"][0]), 2)
            self.assertAlmostEqual(captured["paths"][0][0][1], 45.0)
            self.assertAlmostEqual(captured["paths"][0][0][2], 15.0)
            self.assertAlmostEqual(captured["paths"][0][1][1], 0.0)
            self.assertAlmostEqual(captured["paths"][0][1][2], 20.0)
            self.assertAlmostEqual(captured["total"], 35.0)
            with viewer.STITCH_LOCK:
                viewer.STITCH_JOBS.pop(job_id, None)

            # Single-segment trimmed request must also preserve ss/dur
            captured.clear()
            job_id2, err2 = viewer.start_export(
                self.category, self.event, ["front"], wm=False, q="480p",
                segments=[{"cat": self.category, "event": self.event,
                           "files": [f"{self.first}-front.mp4"], "ss": 12, "dur": 18}])
            self.assertIsNotNone(job_id2, err2)
            for _ in range(50):
                if "paths" in captured:
                    break
                threading.Event().wait(0.02)
            self.assertIsInstance(captured["paths"][0], list)
            self.assertAlmostEqual(captured["paths"][0][0][1], 12.0)
            self.assertAlmostEqual(captured["paths"][0][0][2], 18.0)
            with viewer.STITCH_LOCK:
                viewer.STITCH_JOBS.pop(job_id2, None)

            # Duration over EXPORT_MAX_DURATION is rejected cleanly
            bad_id, bad_err = viewer.start_export(
                self.category, self.event, ["front"], wm=False, q="720p",
                segments=[
                    {"cat": self.category, "event": self.event, "files": [f"{self.first}-front.mp4"], "ss": 0, "dur": 60},
                    {"cat": self.category, "event": self.event, "files": [f"{self.event}-front.mp4"], "ss": 0, "dur": 60},
                    {"cat": self.category, "event": self.event, "files": [f"{self.first}-front.mp4"], "ss": 0, "dur": 20},
                ])
            self.assertIsNone(bad_id)
            self.assertIn("超过上限", bad_err)

    def test_wm_ass_multi_generates_continuous_subtitles(self):
        fp1 = str(self.event_dir / f"{self.first}-front.mp4")
        fp2 = str(self.event_dir / f"{self.event}-front.mp4")
        with (patch.object(self.viewer, "RES_DIR", str(self.root / "res")),
              patch.object(self.viewer, "_wm_font", return_value="/fake/font.otf"),
              patch.object(self.viewer, "telemetry_cached", return_value=None)):
            ass_path = self.viewer._wm_ass_multi(
                [(fp1, 45.0, 5.0), (fp2, 0.0, 5.0)],
                {"city": "上海", "street": "测试路"},
                size=(1280, 720),
            )
            self.assertTrue(ass_path and Path(ass_path).is_file())
            text = Path(ass_path).read_text(encoding="utf-8")
            self.assertIn("2026/11/19 09:00:45", text)
            self.assertIn("2026/11/19 09:00:08", text)
            self.assertIn("上海 · 测试路", text)


if __name__ == "__main__":
    unittest.main()
