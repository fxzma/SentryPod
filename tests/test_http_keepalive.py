"""Tests for HTTP/1.1 Keep-Alive, TCP_NODELAY, framing guardrails, and BoundedServer soft-limit downgrade."""
from http.client import HTTPConnection
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


class HttpKeepAliveTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.archive = self.root / "archive"
        ev = self.archive / "SentryClips" / "2026-12-01_10-00-00"
        ev.mkdir(parents=True)
        self.clip_name = "2026-12-01_10-00-00-front.mp4"
        self.clip_bytes = bytes(range(256)) * 16  # 4096 bytes
        (ev / self.clip_name).write_bytes(self.clip_bytes)

        env = {
            "TSF_ARCHIVE": str(self.archive),
            "TSF_CACHE": str(self.root / "cache"),
            "TSF_SETTINGS": str(self.root / "settings.json"),
            "TSF_AUTH": str(self.root / "auth.conf"),
        }
        self.env_patch = patch.dict(os.environ, env)
        self.env_patch.start()
        spec = importlib.util.spec_from_file_location("sentry_viewer_ka_test", REPO / "sentry-viewer.py")
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.AUTH_ON = False
        self.viewer.BRAND_DIR = str(self.root / "brand")
        self.viewer.SKIN_DIR = str(self.root / "skins")
        self.viewer.homepage_representations.cache_clear()

        self.server = None
        self.th = None

    def _start_server(self, handler_cls=None, soft_limit=None):
        cls = handler_cls or self.viewer.Handler
        self.server = self.viewer.BoundedServer(("127.0.0.1", 0), cls)
        if soft_limit is not None:
            self.server.keep_alive_soft_limit = soft_limit
        self.port = self.server.server_address[1]
        self.th = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.th.start()

    def tearDown(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.th is not None:
            self.th.join(timeout=3)
        self.env_patch.stop()
        self.td.cleanup()

    def _wait_idle_workers(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.server._active_workers == 0:
                return True
            time.sleep(0.02)
        return self.server._active_workers == 0

    def test_single_socket_reused_across_routes_and_methods(self):
        self._start_server()
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            # 1. GET /
            conn.request("GET", "/", headers={"Accept-Encoding": "identity"})
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.version, 11)
            self.assertEqual((r.getheader("Connection") or "").lower(), "keep-alive")
            self.assertEqual(r.getheader("Keep-Alive"), "timeout=8, max=99")
            self.assertGreater(len(body), 100)
            sock_name = conn.sock.getsockname()

            # 2. GET /static/hls.light.min.js (200)
            conn.request("GET", "/static/hls.light.min.js", headers={"Accept-Encoding": "gzip"})
            r = conn.getresponse()
            _ = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(conn.sock.getsockname(), sock_name)
            self.assertEqual(r.getheader("Keep-Alive"), "timeout=8, max=98")
            hls_etag = r.getheader("ETag")
            self.assertTrue(hls_etag)

            # 3. GET /static/hls.light.min.js (304 Not Modified)
            conn.request("GET", "/static/hls.light.min.js", headers={"Accept-Encoding": "gzip", "If-None-Match": hls_etag})
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 304)
            self.assertEqual(body, b"")
            self.assertEqual(conn.sock.getsockname(), sock_name)
            self.assertEqual((r.getheader("Connection") or "").lower(), "keep-alive")

            # 4. GET /api/events (200)
            conn.request("GET", "/api/events", headers={"Accept-Encoding": "identity"})
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(conn.sock.getsockname(), sock_name)
            ev_etag = r.getheader("ETag")
            self.assertIn("SentryClips", json.loads(body.decode("utf-8")))

            # 5. GET /api/events (304)
            conn.request("GET", "/api/events", headers={"Accept-Encoding": "identity", "If-None-Match": ev_etag})
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 304)
            self.assertEqual(body, b"")
            self.assertEqual(conn.sock.getsockname(), sock_name)

            # 6. HEAD /media/...
            media_path = f"/media/SentryClips/2026-12-01_10-00-00/{self.clip_name}"
            conn.request("HEAD", media_path)
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(body, b"")
            self.assertEqual(r.getheader("Content-Length"), str(len(self.clip_bytes)))
            self.assertEqual(conn.sock.getsockname(), sock_name)

            # 7. GET /media/... with Range (206)
            conn.request("GET", media_path, headers={"Range": "bytes=0-63"})
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 206)
            self.assertEqual(body, self.clip_bytes[:64])
            self.assertEqual(conn.sock.getsockname(), sock_name)

            # 8. POST /api/live/demand with drained JSON body
            payload = b'{"client":"0123456789abcdef0123456789abcdef","rev":1,"q":"orig","paths":[],"closed":true}'
            conn.request("POST", "/api/live/demand", body=payload, headers={"Content-Type": "application/json"})
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual(conn.sock.getsockname(), sock_name)
            self.assertEqual((r.getheader("Connection") or "").lower(), "keep-alive")

            # 9. GET /api/skin -> 204 No Content without Content-Length
            conn.request("GET", "/api/skin")
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 204)
            self.assertEqual(body, b"")
            self.assertIsNone(r.getheader("Content-Length"))
            self.assertEqual(conn.sock.getsockname(), sock_name)

            # 10. Follow-up GET /api/ver confirms stream is 100% framed
            conn.request("GET", "/api/ver")
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 200)
            self.assertIn("v", json.loads(body.decode("utf-8")))
            self.assertEqual(conn.sock.getsockname(), sock_name)
            self.assertEqual(r.getheader("Keep-Alive"), "timeout=8, max=90")
        finally:
            conn.close()
        self.assertTrue(self._wait_idle_workers())

    def test_unauthenticated_head_401_sends_no_body_and_keeps_framing(self):
        self.viewer.AUTH_ON = True
        self._start_server()
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("HEAD", f"/media/SentryClips/2026-12-01_10-00-00/{self.clip_name}")
            r = conn.getresponse()
            body = r.read()
            self.assertEqual(r.status, 401)
            self.assertEqual(body, b"")
            sock_name = conn.sock.getsockname()

            # Same socket must cleanly serve the next request with zero leftover bytes
            conn.request("GET", "/login")
            r2 = conn.getresponse()
            body2 = r2.read()
            self.assertEqual(r2.status, 200)
            self.assertEqual(conn.sock.getsockname(), sock_name)
            self.assertIn(b"login", body2.lower())
        finally:
            conn.close()

    def test_unread_post_body_and_chunked_force_connection_close(self):
        self._start_server()
        # 1. POST to unknown route leaves Content-Length body unread -> must send Connection: close
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("POST", "/api/nonexistent-keepalive-probe", body=b"x" * 128,
                         headers={"Content-Type": "application/octet-stream"})
            r = conn.getresponse()
            _ = r.read()
            self.assertEqual(r.status, 404)
            self.assertEqual((r.getheader("Connection") or "").lower(), "close")
            self.assertTrue(r.will_close)
        finally:
            conn.close()

        # 2. Transfer-Encoding: chunked request -> must force Connection: close
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(
                b"POST /api/nonexistent-chunked HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Transfer-Encoding: chunked\r\n"
                b"\r\n0\r\n\r\n"
            )
            resp = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp += chunk
            self.assertIn(b"HTTP/1.1 404", resp)
            self.assertIn(b"Connection: close", resp)

    def test_http10_and_explicit_client_close(self):
        self._start_server()
        # HTTP/1.1 with Connection: close
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/ver", headers={"Connection": "close"})
            r = conn.getresponse()
            _ = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual((r.getheader("Connection") or "").lower(), "close")
            self.assertTrue(r.will_close)
        finally:
            conn.close()

        # Raw HTTP/1.0 without Connection: keep-alive
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(b"GET /api/ver HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")
            resp = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp += chunk
            self.assertIn(b"HTTP/1.1 200", resp)
            self.assertIn(b"Connection: close", resp)

    def test_soft_limit_downgrades_to_connection_close(self):
        # soft_limit=1 means even 1 active worker triggers Connection: close
        self._start_server(soft_limit=1)
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/ver")
            r = conn.getresponse()
            _ = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual((r.getheader("Connection") or "").lower(), "close")
            self.assertIsNone(r.getheader("Keep-Alive"))
            self.assertTrue(r.will_close)
        finally:
            conn.close()
        self.assertTrue(self._wait_idle_workers())

    def test_max_requests_cap_closes_cleanly(self):
        class CappedHandler(self.viewer.Handler):
            keep_alive_max_requests = 2

        self._start_server(handler_cls=CappedHandler)
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/ver")
            r1 = conn.getresponse()
            _ = r1.read()
            self.assertEqual(r1.status, 200)
            self.assertEqual((r1.getheader("Connection") or "").lower(), "keep-alive")
            self.assertEqual(r1.getheader("Keep-Alive"), "timeout=8, max=1")
            sock_name = conn.sock.getsockname()

            conn.request("GET", "/api/ver")
            self.assertEqual(conn.sock.getsockname(), sock_name)
            r2 = conn.getresponse()
            _ = r2.read()
            self.assertEqual(r2.status, 200)
            self.assertEqual((r2.getheader("Connection") or "").lower(), "close")
            self.assertTrue(r2.will_close)
            self.assertIsNone(conn.sock)
        finally:
            conn.close()
        self.assertTrue(self._wait_idle_workers())

    def test_idle_keepalive_timeout_reclaims_worker(self):
        class FastIdleHandler(self.viewer.Handler):
            keep_alive_timeout = 0.2

        self._start_server(handler_cls=FastIdleHandler)
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/ver")
            r = conn.getresponse()
            _ = r.read()
            self.assertEqual(r.status, 200)
            self.assertEqual((r.getheader("Connection") or "").lower(), "keep-alive")
            # Keep underlying socket idle past keep_alive_timeout; server must close cleanly
            conn.sock.settimeout(2.0)
            eof = conn.sock.recv(16)
            self.assertEqual(eof, b"")
        finally:
            conn.close()
        self.assertTrue(self._wait_idle_workers())

    def test_tcp_nodelay_enabled_on_accepted_socket(self):
        nodelay_seen = []

        class ProbeHandler(self.viewer.Handler):
            def setup(self):
                super().setup()
                try:
                    nodelay_seen.append(self.connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
                except OSError:
                    nodelay_seen.append(-1)

        self._start_server(handler_cls=ProbeHandler)
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/ver")
            r = conn.getresponse()
            _ = r.read()
            self.assertEqual(r.status, 200)
        finally:
            conn.close()
        self.assertTrue(nodelay_seen and nodelay_seen[0] != 0)

    def test_aborted_stream_and_sse_close_cleanly(self):
        # Create a 512 KB clip so server streams multiple chunks
        big = self.archive / "SentryClips" / "2026-12-01_10-00-00" / "2026-12-01_10-00-00-back.mp4"
        big.write_bytes(b"A" * (512 * 1024))
        self._start_server()
        # 1. Aborted partial read of large /media/ stream must free worker cleanly
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
            s.sendall(
                b"GET /media/SentryClips/2026-12-01_10-00-00/2026-12-01_10-00-00-back.mp4 HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n\r\n"
            )
            head = s.recv(512)
            self.assertIn(b"HTTP/1.1 200", head)
        self.assertTrue(self._wait_idle_workers())

        # 2. SSE /api/live/ready explicitly returns Connection: close
        was_listening = self.viewer._live_ready_listening.is_set()
        self.viewer._live_ready_listening.set()
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
                s.sendall(b"GET /api/live/ready HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                data = s.recv(1024)
                self.assertIn(b"HTTP/1.1 200", data)
                self.assertIn(b"text/event-stream", data)
                self.assertIn(b"Connection: close", data)
        finally:
            if not was_listening:
                self.viewer._live_ready_listening.clear()
        # SSE waits up to wake/keepalive tick; server remains healthy for new requests immediately
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/ver")
            r = conn.getresponse()
            _ = r.read()
            self.assertEqual(r.status, 200)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
