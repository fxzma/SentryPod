"""Tests for detailed diagnostic log recording, forced privacy redaction, 30-min auto-stop, and HTTP APIs."""
from http.client import HTTPConnection
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import diag_logger  # noqa: E402


class DiagLoggerTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.diag_tmp = self.root / "diag-tmp"
        self.log_dir = self.root / "logs"
        self.conf_path = self.root / "tesla-sentry.conf"
        self.notify_path = self.root / "notify.json"
        self.settings_path = self.root / "settings.json"
        self.auth_path = self.root / "auth.conf"
        self.archive_dir = self.root / "archive"
        self.archive_dir.mkdir()
        self.log_dir.mkdir()

        # Populate fake configs containing sensitive secrets that MUST NEVER leak into diagnostic tar.gz
        self.conf_path.write_text(
            "TSF_STORAGE_MODE=card\n"
            "TSF_CARD_UUID=abc-123\n"
            "TSF_SECRET_TOKEN=super_secret_conf_val_9988\n",
            encoding="utf-8",
        )
        self.notify_path.write_text(json.dumps({
            "enabled": True,
            "app_id": "cli_a1b2c3d4e5f6g7h8",
            "app_secret": "MY_FEISHU_SECRET_XYZ123",
            "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/secret-hook-uuid-777",
            "pushplus_token": "pp_token_secret_abcdef0123456789",
            "bark_url": "https://api.day.app/MySuperSecretBarkKey99/",
            "receive_id": "ou_private_user_id_555",
            "empty_token": "",
        }), encoding="utf-8")
        self.settings_path.write_text(json.dumps({"ui_style": "default", "auto_update": True}), encoding="utf-8")
        self.auth_path.write_text("admin:pbkdf2$very_secret_password_hash_000\n", encoding="utf-8")
        (self.log_dir / "tesla-live.log").write_text("[2026-12-04 12:00:00] sync ok\n", encoding="utf-8")

        self.env = {
            "TSF_DIAG_TMP_DIR": str(self.diag_tmp),
            "TSF_LOG_DIR": str(self.log_dir),
            "TSF_CONF": str(self.conf_path),
            "TSF_NOTIFY_CONF": str(self.notify_path),
            "TSF_SETTINGS": str(self.settings_path),
            "TSF_AUTH_FILE": str(self.auth_path),
            "TSF_ARCHIVE": str(self.archive_dir),
            "TSF_CACHE": str(self.root / "cache"),
        }
        self.env_patch = patch.dict(os.environ, self.env)
        self.env_patch.start()
        diag_logger.reset_state_for_tests()

        spec = importlib.util.spec_from_file_location("sentry_viewer_diag_test", REPO / "sentry-viewer.py")
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.AUTH_ON = False

        self.server = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        self.port = self.server.server_address[1]
        self.th = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.th.start()

    def tearDown(self):
        diag_logger.reset_state_for_tests()
        self.server.shutdown()
        self.server.server_close()
        self.th.join(timeout=3)
        self.env_patch.stop()
        self.td.cleanup()

    def _req(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            hdrs = dict(headers or {})
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                hdrs["Content-Type"] = "application/json"
            conn.request(method, path, body=payload, headers=hdrs)
            r = conn.getresponse()
            raw = r.read()
            return r.status, {k.lower(): v for k, v in r.getheaders()}, raw
        finally:
            conn.close()

    def test_1_forced_redaction_covers_secrets_urls_and_locations(self):
        obj = {
            "app_secret": "MY_FEISHU_SECRET_XYZ123",
            "empty_secret": "",
            "bark_url": "https://api.day.app/MySuperSecretBarkKey99/",
            "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/secret-hook-uuid-777",
            "lat": "31.2304",
            "lon": "121.4737",
            "normal_flag": True,
        }
        red = diag_logger.redact_obj(obj)
        self.assertEqual(red["empty_secret"], "")
        self.assertTrue(red["normal_flag"])
        self.assertNotIn("MY_FEISHU_SECRET_XYZ123", json.dumps(red))
        self.assertNotIn("MySuperSecretBarkKey99", json.dumps(red))
        self.assertNotIn("secret-hook-uuid-777", json.dumps(red))
        self.assertNotIn("31.2304", json.dumps(red))
        self.assertTrue(red["bark_url"].startswith("https://api.day.app/***REDACTED("))
        self.assertTrue(red["webhook"].startswith("https://open.feishu.cn/***REDACTED("))

        txt = diag_logger.redact_text(
            "Authorization: Bearer abcdef1234567890\n"
            "GET /api/x?token=topsecret99&q=480p\n"
            "Cookie: tsf_sid=cookie_value_12345\n"
            "app=cli_a1b2c3d4e5f6g7h8\n"
        )
        for leak in ("abcdef1234567890", "topsecret99", "cookie_value_12345", "cli_a1b2c3d4e5f6g7h8"):
            self.assertNotIn(leak, txt)
        self.assertIn("q=480p", txt)

    def test_2_hot_recording_lifecycle_http_download_and_bundle_integrity(self):
        # Initially INFO mode, no bundle
        st, _, raw = self._req("GET", "/api/diag/status")
        self.assertEqual(st, 200)
        j0 = json.loads(raw)
        self.assertFalse(j0["recording"])
        self.assertEqual(j0["level"], "INFO")
        self.assertIsNone(j0["bundle"])

        # DEBUG events are dropped in INFO mode (zero overhead)
        self.viewer.diag_log("DEBUG", "preview", "should_drop", q="480p")
        self.assertEqual(len(diag_logger._DEBUG_RING), 0)

        # Start recording (hot switch INFO -> DEBUG)
        st, _, raw = self._req("POST", "/api/diag/start", {"note": "初始备注"})
        self.assertEqual(st, 200)
        j1 = json.loads(raw)
        self.assertTrue(j1["recording"])
        self.assertEqual(j1["level"], "DEBUG")
        self.assertEqual(j1["max_sec"], 1800)

        # Trigger some HTTP activity + DEBUG log + update note
        self._req("GET", "/api/events")
        self.viewer.diag_log("DEBUG", "preview", "encode_batch", q="720p", mode="hw", ms=125)
        self.viewer.diag_log("WARN", "preview", "hw_fallback_sw", q="720p", codec="h265")
        st, _, raw = self._req("POST", "/api/diag/note", {"note": "切 720P 四路一直转圈"})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["note"], "切 720P 四路一直转圈")

        # Stop recording (immediate INFO restore + pack .tar.gz with client log)
        client_log = {
            "env": {"ua": "Mozilla/5.0 iPhone Safari", "viewport": "390x844", "dpr": 3, "lang": "zh"},
            "events": [
                {"t": "2026-12-04 13:20:00.100", "lvl": "INFO", "tag": "diag_start", "msg": "start"},
                {"t": "2026-12-04 13:20:05.200", "lvl": "ERROR", "tag": "video_error", "msg": "code=3 decode err"},
            ],
        }
        st, _, raw = self._req("POST", "/api/diag/stop", {"note": "切 720P 四路一直转圈", "client_log": client_log})
        self.assertEqual(st, 200)
        j2 = json.loads(raw)
        self.assertFalse(j2["recording"])
        self.assertEqual(j2["level"], "INFO")
        bundle = j2["bundle"]
        self.assertIsNotNone(bundle)
        self.assertTrue(bundle["filename"].startswith("sentrypod-diag-"))
        self.assertTrue(bundle["filename"].endswith(".tar.gz"))
        self.assertTrue(bundle["download_url"].startswith("/api/diag/download?id="))
        self.assertGreater(bundle["size"], 500)

        # Invalid download id -> 404
        st_bad, _, _ = self._req("GET", "/api/diag/download?id=wrongtoken")
        self.assertEqual(st_bad, 404)

        # Valid download id -> 200 tar.gz with attachment header and zero secret leaks
        st_dl, hdrs, tar_bytes = self._req("GET", bundle["download_url"])
        self.assertEqual(st_dl, 200)
        self.assertIn("attachment; filename=\"sentrypod-diag-", hdrs.get("content-disposition", ""))
        self.assertEqual(hdrs.get("content-type"), "application/gzip")
        self.assertEqual(hdrs.get("cache-control"), "no-store")

        members = {}
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
            for m in tf.getmembers():
                if m.isfile():
                    rel = m.name.split("/", 1)[1] if "/" in m.name else m.name
                    members[rel] = tf.extractfile(m).read().decode("utf-8", "replace")

        self.assertIn("00-SUMMARY.md", members)
        self.assertIn("01-session-trace.log", members)
        self.assertIn("02-system-snapshot.json", members)
        self.assertIn("03-config-redacted/notify.json", members)
        self.assertIn("03-config-redacted/tesla-sentry.conf.txt", members)
        self.assertIn("03-config-redacted/auth-meta.json", members)
        self.assertIn("04-app-logs/tesla-live.log", members)
        self.assertIn("06-client-browser.json", members)

        self.assertIn("切 720P 四路一直转圈", members["00-SUMMARY.md"])
        self.assertIn("DIAG_SESSION_START", members["01-session-trace.log"])
        self.assertIn("DIAG_SESSION_END", members["01-session-trace.log"])
        self.assertIn("preview:encode_batch", members["01-session-trace.log"])
        self.assertIn("preview:hw_fallback_sw", members["01-session-trace.log"])
        self.assertIn("/api/events", members["01-session-trace.log"])
        self.assertIn("video_error", members["06-client-browser.json"])

        all_text = "\n".join(members.values())
        for secret in (
            "MY_FEISHU_SECRET_XYZ123",
            "secret-hook-uuid-777",
            "pp_token_secret_abcdef0123456789",
            "MySuperSecretBarkKey99",
            "ou_private_user_id_555",
            "super_secret_conf_val_9988",
            "very_secret_password_hash_000",
        ):
            self.assertNotIn(secret, all_text, f"SECRET LEAKED INTO BUNDLE: {secret}")

    def test_3_auto_timeout_preserves_bundle_and_idle_snapshot_and_auth_gate(self):
        # 1) Simulate auto-stop timer firing immediately (simulating 30-min timeout)
        fired = threading.Event()
        orig_timer = diag_logger.threading.Timer

        def fast_timer(_sec, fn):
            def _wrapped():
                fn()
                fired.set()
            return orig_timer(0.08, _wrapped)

        with patch.object(diag_logger.threading, "Timer", side_effect=fast_timer):
            diag_logger.start_recording(self.viewer._SELF, note="挂机忘关测试", max_sec=1800)
            self.assertTrue(diag_logger.is_recording())
            self.assertTrue(fired.wait(timeout=5.0), "Auto-stop timer did not fire")

        # After timeout: switched back to INFO and manual download link is retained!
        st, _, raw = self._req("GET", "/api/diag/status")
        self.assertEqual(st, 200)
        j = json.loads(raw)
        self.assertFalse(j["recording"])
        self.assertEqual(j["level"], "INFO")
        self.assertIsNotNone(j["bundle"])
        self.assertTrue(j["bundle"]["auto_stopped"])
        self.assertEqual(j["bundle"]["mode"], "timeout")

        # 2) Direct idle snapshot exports persistent blackbox ERROR records without starting recording
        self.viewer.diag_log("ERROR", "storage", "resize_fail", "simulated power cut")
        st, _, raw = self._req("POST", "/api/diag/snapshot", {"note": "事后直接导出"})
        self.assertEqual(st, 200)
        jsnap = json.loads(raw)
        self.assertFalse(jsnap["recording"])
        self.assertEqual(jsnap["bundle"]["mode"], "snapshot")
        st_dl, _, tar_bytes = self._req("GET", jsnap["bundle"]["download_url"])
        self.assertEqual(st_dl, 200)
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
            bb = tf.extractfile(next(m for m in tf.getmembers() if m.name.endswith("/04-app-logs/blackbox.log"))).read().decode("utf-8")
        self.assertIn("simulated power cut", bb)

        # 3) Auth gate protects all /api/diag/* routes (unauthenticated -> 401)
        self.viewer.AUTH_ON = True
        for method, path in (
            ("GET", "/api/diag/status"),
            ("GET", jsnap["bundle"]["download_url"]),
            ("POST", "/api/diag/start"),
            ("POST", "/api/diag/stop"),
            ("POST", "/api/diag/snapshot"),
        ):
            code, _, _ = self._req(method, path, {} if method == "POST" else None)
            self.assertEqual(code, 401, f"{method} {path} must require auth")

    def test_4_cli_fallback_and_tesla_live_log_rotation(self):
        # 1) Standalone CLI works even when viewer is down
        cli_out = self.root / "cli-diag.tar.gz"
        r = subprocess.run(
            [sys.executable, "-B", str(REPO / "diag_logger.py"), "-o", str(cli_out), "--note", "ssh离线抓取"],
            cwd=str(REPO), env={**os.environ, **self.env}, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)
        self.assertTrue(cli_out.is_file() and cli_out.stat().st_size > 300)

        # 2) tesla-live-sync.py log() rotates cleanly once size reaches LOG_MAX_BYTES
        tls_src = (REPO / "tesla-live-sync.py").read_text(encoding="utf-8")
        self.assertIn("LOG_MAX_BYTES", tls_src)
        self.assertIn('os.replace(LOG, LOG + ".1")', tls_src)

        # 3) No cross-page floating diag-mini banner; keep download entry cleanly inside #tab-diag
        html_src = (REPO / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="tab-diag"', html_src)
        self.assertIn('id="diag-dl-link"', html_src)
        self.assertNotIn('id="diag-mini"', html_src)

    def test_5_restart_resumes_recording_and_logs_media_and_timeline_cameras(self):
        # Create a 6-cam DriveClips event and a 4-cam RecentClips event
        ev6 = self.archive_dir / "DriveClips" / "2026-12-04_14-11-21"
        ev6.mkdir(parents=True)
        for cam in ("front", "back", "left_repeater", "right_repeater", "left_pillar", "right_pillar"):
            (ev6 / f"2026-12-04_14-11-21-{cam}.mp4").write_bytes(b"0" * 128)
        ev4 = self.archive_dir / "RecentClips" / "2026-12-04_18-43-31"
        ev4.mkdir(parents=True)
        for cam in ("front", "back", "left_repeater", "right_repeater"):
            (ev4 / f"2026-12-04_18-43-31-{cam}.mp4").write_bytes(b"0" * 128)

        # 1) Start recording and emit a pre-restart DEBUG event
        st, _, _ = self._req("POST", "/api/diag/start", {"note": "测试服务重启续录"})
        self.assertEqual(st, 200)
        self.viewer.diag_log("DEBUG", "drive", "pre_restart_marker", cam_n=6)

        # 2) Simulate mid-recording viewer restart (clear RAM state, keep /tmp/tsf-diag spool files)
        diag_logger.reset_state_for_tests()
        self.assertFalse(diag_logger.is_recording())
        resumed = diag_logger.restore_recording_if_active(self.viewer._SELF)
        self.assertTrue(resumed)
        self.assertTrue(diag_logger.is_recording())

        # 3) Hit /api/timeline for DriveClips -> should record cam_n=6 & pillar names in DEBUG trace
        with patch.object(self.viewer, "storage_card_ready", return_value=True), \
             patch.object(self.viewer, "movie_duration", return_value=60.0):
            st_tl, _, _ = self._req("GET", "/api/timeline?cat=DriveClips&event=2026-12-04_14-11-21&gaps=0")
            self.assertEqual(st_tl, 200)
            st_stop, _, raw_stop = self._req("POST", "/api/diag/stop", {"note": "测试服务重启续录"})
        self.assertEqual(st_stop, 200)
        bundle = json.loads(raw_stop)["bundle"]
        self.assertEqual(bundle["mode"], "recording")

        st_dl, _, tar_bytes = self._req("GET", bundle["download_url"])
        self.assertEqual(st_dl, 200)
        members = {}
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
            for m in tf.getmembers():
                if m.isfile():
                    rel = m.name.split("/", 1)[1] if "/" in m.name else m.name
                    members[rel] = tf.extractfile(m).read().decode("utf-8", "replace")

        trace = members["01-session-trace.log"]
        self.assertIn("pre_restart_marker", trace)
        self.assertIn("diag:session_resumed", trace)
        self.assertIn("timeline:serve", trace)
        self.assertIn("cam_n=6", trace)
        self.assertIn("left_pillar", trace)
        self.assertIn("right_pillar", trace)

        snap = json.loads(members["02-system-snapshot.json"])["after"]
        msum = snap.get("media_summary") or {}
        self.assertEqual(msum["DriveClips"]["events"], 1)
        self.assertEqual(msum["DriveClips"]["cam_counts"], {"6": 1})
        self.assertIn("left_pillar", msum["DriveClips"]["latest_cams"])
        self.assertEqual(msum["RecentClips"]["cam_counts"], {"4": 1})
        self.assertIn("录像镜头概览", members["00-SUMMARY.md"])
        self.assertIn("DriveClips=1(最新6路:", members["00-SUMMARY.md"])
        self.assertIn("ffmpeg", snap)
        self.assertIn("FFmpeg 环境", members["00-SUMMARY.md"])

    def test_5_cancelled_preview_proc_logs_debug_not_warn_proc_fail(self):
        # Scheduler fair-yield / clip-switch cancellation kills the subprocess via wanted() -> False;
        # it must NOT pollute WARN logs with false [preview:proc_fail] entries, whereas real crashes still log WARN.
        diag_logger.start_recording(self.viewer._SELF, note="cancel-test")
        try:
            want_calls = [0]
            def _wanted():
                want_calls[0] += 1
                return want_calls[0] <= 1

            pe = self.viewer._sidecar_mod("preview_engine")
            with patch.object(self.viewer, "preview_cores", return_value=4), \
                 patch.object(pe.os, "sched_getaffinity", return_value={0, 1, 2, 3}, create=True), \
                 patch.object(pe.os, "sched_setaffinity", return_value=None, create=True):
                ok = self.viewer.run_variant(
                    [sys.executable, "-c", "import time; time.sleep(5)"],
                    wanted=_wanted,
                    preferred=(0, 1, 2, 3),
                    poll_interval=0.02,
                )
                self.assertFalse(ok)
                info_lines = list(diag_logger._INFO_RING)
                debug_lines = [ln for _, ln in diag_logger._DEBUG_RING]
                self.assertFalse(any("preview:proc_fail" in ln for ln in info_lines), f"unexpected WARN proc_fail: {info_lines}")
                self.assertTrue(any("preview:proc_cancelled" in ln for ln in debug_lines), f"missing DEBUG proc_cancelled: {debug_lines}")

                # Genuine non-zero crash while wanted() stays True MUST still emit WARN [preview:proc_fail] with stderr
                ok_crash = self.viewer.run_variant(
                    [sys.executable, "-c", "import sys; sys.stderr.write('boom_err\\n'); sys.exit(2)"],
                    wanted=lambda: True,
                    preferred=(0, 1, 2, 3),
                    poll_interval=0.02,
                )
                self.assertFalse(ok_crash)
                info_after = list(diag_logger._INFO_RING)
                self.assertTrue(any("preview:proc_fail" in ln and "boom_err" in ln for ln in info_after), f"missing WARN proc_fail: {info_after}")
        finally:
            diag_logger.stop_recording(self.viewer._SELF)


if __name__ == "__main__":
    unittest.main()
