"""Tests for homepage startup optimization: /api/events gzip + ETag 304 and inline brand HTML."""
import gzip
from http.client import HTTPConnection
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


class HomepagePerfTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.archive = self.root / "archive"
        # Create enough SentryClips entries so /api/events exceeds 1 KB gzip threshold
        for i in range(12):
            ev = self.archive / "SentryClips" / f"2026-12-01_10-{i:02d}-00"
            ev.mkdir(parents=True)
            for cam in ("front", "back", "left_repeater", "right_repeater"):
                (ev / f"2026-12-01_10-{i:02d}-00-{cam}.mp4").write_bytes(b"\x00" * 64)
        env = {
            "TSF_ARCHIVE": str(self.archive),
            "TSF_CACHE": str(self.root / "cache"),
            "TSF_SETTINGS": str(self.root / "settings.json"),
            "TSF_AUTH": str(self.root / "auth.conf"),
        }
        self.env_patch = patch.dict(os.environ, env)
        self.env_patch.start()
        spec = importlib.util.spec_from_file_location("sentry_viewer_perf_test", REPO / "sentry-viewer.py")
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.AUTH_ON = False
        self.viewer.BRAND_DIR = str(self.root / "brand")
        self.viewer.homepage_representations.cache_clear()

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

    def test_api_events_gzip_and_etag_304(self):
        # 1. Plain identity request
        st_id, hdr_id, body_id = self._req("/api/events", {"Accept-Encoding": "identity"})
        self.assertEqual(st_id, 200)
        self.assertNotIn("content-encoding", hdr_id)
        self.assertIn("etag", hdr_id)
        self.assertEqual(hdr_id.get("cache-control"), "private, no-cache")
        parsed_id = json.loads(body_id.decode("utf-8"))
        self.assertEqual(len(parsed_id["SentryClips"]), 12)

        # 2. Gzip request: dramatically smaller, distinct ETag, identical decoded JSON
        st_gz, hdr_gz, body_gz = self._req("/api/events", {"Accept-Encoding": "gzip"})
        self.assertEqual(st_gz, 200)
        self.assertEqual(hdr_gz.get("content-encoding"), "gzip")
        self.assertLess(len(body_gz), len(body_id) / 3)
        self.assertNotEqual(hdr_gz["etag"], hdr_id["etag"])
        self.assertEqual(json.loads(gzip.decompress(body_gz).decode("utf-8")), parsed_id)

        # 3. Conditional revalidation with matching ETag -> 304 Not Modified (0 bytes)
        st_304, hdr_304, body_304 = self._req(
            "/api/events", {"Accept-Encoding": "gzip", "If-None-Match": hdr_gz["etag"]}
        )
        self.assertEqual(st_304, 304)
        self.assertEqual(body_304, b"")
        self.assertEqual(hdr_304.get("etag"), hdr_gz["etag"])

        # 4. Adding a new recording immediately changes ETag and returns 200 with fresh list
        new_ev = self.archive / "SentryClips" / "2026-12-01_11-00-00"
        new_ev.mkdir(parents=True)
        (new_ev / "2026-12-01_11-00-00-front.mp4").write_bytes(b"\x00" * 64)
        st_new, hdr_new, body_new = self._req(
            "/api/events", {"Accept-Encoding": "gzip", "If-None-Match": hdr_gz["etag"]}
        )
        self.assertEqual(st_new, 200)
        self.assertNotEqual(hdr_new["etag"], hdr_gz["etag"])
        self.assertEqual(len(json.loads(gzip.decompress(body_new).decode("utf-8"))["SentryClips"]), 13)

    def test_homepage_inlines_brand_scheme2_and_locked_official_logo(self):
        os.makedirs(self.viewer.BRAND_DIR, exist_ok=True)
        (Path(self.viewer.BRAND_DIR) / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        self.viewer.save_settings({"brand_name": "MyPod", "brand_logo": "logo.png"})
        self.assertEqual(self.viewer.brand_logo_ver(), 0)
        st, hdrs, body = self._req("/", {"Accept-Encoding": "identity"})
        self.assertEqual(st, 200)
        html = body.decode("utf-8")
        self.assertIn('<img class="blogo" id="blogo" src="/api/brand/logo?v=d"', html)
        self.assertIn('<span class="brand-lockup" id="brand-lockup"><span id="bname">MyPod</span>', html)
        self.assertIn('<span class="bver-brand">SentryPod</span>', html)
        self.assertIn('"custom":"MyPod"', html)
        self.assertNotIn("__LOGO_Q__", html)
        self.assertNotIn("__BRAND_INIT__", html)
        self.assertNotIn("__BRAND_DEFAULT_CLS__", html)

        # Default name adds is-default so SentryPod is not duplicated in subline
        self.viewer.save_settings({"brand_name": ""})
        st2, _, body2 = self._req("/", {"Accept-Encoding": "identity"})
        self.assertEqual(st2, 200)
        html2 = body2.decode("utf-8")
        self.assertIn('<span class="brand-lockup is-default" id="brand-lockup"><span id="bname">SentryPod</span>', html2)

    def test_live_status_reports_usb_and_archive_write_activity(self):
        now = time.time()
        img = self.root / "usb.img"
        img.write_bytes(b"\x00" * 16)
        os.utime(img, (now - 5, now - 5))
        live_log = self.root / "tesla-live.log"
        live_log.write_text(
            f"[{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now - 6))}] 实时片段就绪(直读镜像): 2026-12-07_12-00-00\n",
            encoding="utf-8",
        )
        live_state = self.root / "live-state.json"
        live_state.write_text('{"__pending__":{"a":1}}', encoding="utf-8")
        orig_img, orig_log, orig_state = self.viewer.IMG, self.viewer.LIVE_LOG, self.viewer.LIVE_STATE
        orig_proc = self.viewer._proc_running
        orig_card = self.viewer.storage_card_state_code
        orig_disk, orig_sys = self.viewer.disk_usage, self.viewer.sys_status
        try:
            self.viewer.IMG = str(img)
            self.viewer.LIVE_LOG = str(live_log)
            self.viewer.LIVE_STATE = str(live_state)
            self.viewer._proc_running = lambda s: s == self.viewer.LIVE_SCRIPT
            self.viewer.storage_card_state_code = lambda: "ready"
            self.viewer.disk_usage = lambda: None
            self.viewer.sys_status = lambda: {}
            st = self.viewer.live_status()
            self.assertTrue(st["usb_writing"])
            self.assertTrue(st["arc_writing"])
            self.assertIsNotNone(st["usb_ago"])
            self.assertLessEqual(st["usb_ago"], 10)

            # Idle case: old img mtime, old log, no pending, old archive dirs
            old = now - 600
            os.utime(img, (old, old))
            live_log.write_text(
                f"[{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(old))}] 实时片段就绪(直读镜像): 2026-12-07_10-00-00\n",
                encoding="utf-8",
            )
            os.utime(live_log, (old, old))
            live_state.write_text('{}', encoding="utf-8")
            for p in [Path(self.viewer.ARCHIVE)] + list(Path(self.viewer.ARCHIVE).iterdir()):
                os.utime(p, (old, old))
            st_idle = self.viewer.live_status()
            self.assertFalse(st_idle["usb_writing"])
            self.assertFalse(st_idle["arc_writing"])
        finally:
            self.viewer.IMG, self.viewer.LIVE_LOG, self.viewer.LIVE_STATE = orig_img, orig_log, orig_state
            self.viewer._proc_running = orig_proc
            self.viewer.storage_card_state_code = orig_card
            self.viewer.disk_usage, self.viewer.sys_status = orig_disk, orig_sys


if __name__ == "__main__":
    unittest.main()
