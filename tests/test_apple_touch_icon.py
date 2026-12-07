"""Unit and HTTP tests for iOS Apple Touch Icon, Web App Manifest, and unauthenticated icon access."""
from http.client import HTTPConnection
import importlib.util
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
import zlib

REPO = Path(__file__).resolve().parents[1]


def _make_rgba_png(width, height, pixels):
    """Build a minimal valid 8-bit RGBA PNG (color_type=6) from a list of (r,g,b,a) tuples."""
    def chunk(typ, payload):
        return struct.pack(">I", len(payload)) + typ + payload + struct.pack(">I", zlib.crc32(typ + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        for x in range(width):
            rows.extend(pixels[y * width + x])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b"")


def _parse_png_ihdr_and_rgb(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    ihdr = None
    idat = bytearray()
    while pos + 8 <= len(data):
        ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
        pos += 8
        payload = data[pos:pos + ln]
        pos += ln + 4
        if typ == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", payload)
        elif typ == b"IDAT":
            idat.extend(payload)
        elif typ == b"IEND":
            break
    assert ihdr is not None
    w, h, depth, ctype, *_ = ihdr
    raw = zlib.decompress(bytes(idat))
    pixels = []
    if ctype == 2:
        stride = w * 3
        for y in range(h):
            row = raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)]
            for x in range(0, stride, 3):
                pixels.append((row[x], row[x + 1], row[x + 2]))
    return ihdr, pixels


class AppleTouchIconAndManifestTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        env = dict(
            TSF_SETTINGS=str(self.root / "settings.json"),
            TSF_AUTH=str(self.root / "auth.conf"),
        )
        self.env_patch = patch.dict(os.environ, env)
        self.env_patch.start()
        spec = importlib.util.spec_from_file_location("sentry_viewer_icon_test", REPO / "sentry-viewer.py")
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.AUTH_ON = True
        self.viewer.AUTH_USER = "admin"
        self.viewer.AUTH_SECRET = b"test-secret-bytes"
        self.viewer.BRAND_DIR = str(self.root / "brand")
        self.viewer._APPLE_ICON_CACHE.clear()
        self.viewer.homepage_representations.cache_clear()

        self.server = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.env_patch.stop()
        self.td.cleanup()

    def _req(self, method, path, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, headers=headers or {})
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, dict(resp.getheaders()), body
        finally:
            conn.close()

    def test_unauthenticated_apple_touch_icons_and_manifest_return_200(self):
        icon_paths = [
            "/apple-touch-icon.png",
            "/apple-touch-icon-precomposed.png",
            "/apple-touch-icon-180x180.png",
            "/apple-touch-icon-180x180-precomposed.png",
            "/apple-touch-icon-152x152.png",
            "/apple-touch-icon-120x120.png",
        ]
        for path in icon_paths:
            status, hdrs, body = self._req("GET", path)
            self.assertEqual(status, 200, f"GET {path} failed")
            self.assertEqual(hdrs.get("Content-Type"), "image/png")
            self.assertEqual(int(hdrs.get("Content-Length")), len(body))
            ihdr, _ = _parse_png_ihdr_and_rgb(body)
            w, h, depth, ctype, *_ = ihdr
            self.assertEqual((w, h, depth, ctype), (180, 180, 8, 2), f"{path} must be opaque 180x180 RGB PNG")

            hstatus, hhdrs, hbody = self._req("HEAD", path)
            self.assertEqual(hstatus, 200, f"HEAD {path} failed")
            self.assertEqual(hhdrs.get("Content-Type"), "image/png")
            self.assertEqual(int(hhdrs.get("Content-Length")), len(body))
            self.assertEqual(hbody, b"")

        # Manifest GET + HEAD unauthenticated
        mstatus, mhdrs, mbody = self._req("GET", "/manifest.json")
        self.assertEqual(mstatus, 200)
        self.assertIn("application/manifest+json", mhdrs.get("Content-Type", ""))
        doc = json.loads(mbody.decode("utf-8"))
        self.assertEqual(doc["name"], "SentryPod")
        self.assertEqual(doc["short_name"], "SentryPod")
        self.assertEqual(doc["start_url"], "/")
        self.assertEqual(doc["display"], "browser")
        self.assertTrue(any(ic["src"].startswith("/apple-touch-icon.png") for ic in doc["icons"]))

        mhstatus, mhhdrs, mhbody = self._req("HEAD", "/manifest.json")
        self.assertEqual(mhstatus, 200)
        self.assertEqual(int(mhhdrs.get("Content-Length")), len(mbody))
        self.assertEqual(mhbody, b"")

        # Non-icon paths remain protected when AUTH_ON=True
        estatus, _, _ = self._req("GET", "/api/events")
        self.assertEqual(estatus, 401)
        bstatus, _, _ = self._req("GET", "/apple-touch-icon-bad.txt")
        self.assertEqual(bstatus, 401)

    def test_custom_logo_locked_to_official_while_custom_name_persists_and_rgba_helper_works(self):
        # 1) Pure PNG alpha flattening helper stays intact
        rgba_png = _make_rgba_png(2, 2, [
            (0, 0, 0, 0),
            (255, 0, 0, 128),
            (0, 0, 255, 255),
            (0, 0, 0, 255),
        ])
        flat_png = self.viewer._flatten_rgba_png_on_white(rgba_png)
        ihdr, pixels = _parse_png_ihdr_and_rgb(flat_png)
        self.assertEqual(ihdr[:4], (2, 2, 8, 2))
        self.assertEqual(pixels[0], (255, 255, 255))
        self.assertEqual(pixels[1], (255, 127, 127))
        self.assertEqual(pixels[2], (0, 0, 255))
        self.assertEqual(pixels[3], (0, 0, 0))

        # 2) Scheme 2 brand lock: legacy custom logo on disk is ignored; official icons always served
        os.makedirs(self.viewer.BRAND_DIR, exist_ok=True)
        logo_path = Path(self.viewer.BRAND_DIR) / "custom.png"
        logo_path.write_bytes(rgba_png)
        self.viewer.save_settings({"brand_name": "MyTesla", "brand_logo": "custom.png"})

        status, hdrs, body = self._req("GET", "/apple-touch-icon.png")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("Content-Type"), "image/png")
        ihdr_off, _ = _parse_png_ihdr_and_rgb(body)
        self.assertEqual(ihdr_off[:2], (180, 180))

        # Manifest reflects custom brand name, while icon remains locked official 180x180
        mstatus, _, mbody = self._req("GET", "/manifest.json")
        self.assertEqual(mstatus, 200)
        doc = json.loads(mbody.decode("utf-8"))
        self.assertEqual(doc["name"], "MyTesla")
        self.assertEqual(doc["icons"][0]["src"], "/apple-touch-icon.png")
        self.assertEqual(doc["icons"][0]["sizes"], "180x180")

    def test_login_and_homepage_head_contain_apple_touch_icon_and_manifest(self):
        # Login page (unauthenticated)
        lstatus, _, lbody = self._req("GET", "/login")
        self.assertEqual(lstatus, 200)
        lhtml = lbody.decode("utf-8")
        self.assertIn('<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">', lhtml)
        self.assertIn('<meta name="apple-mobile-web-app-title" content="SentryPod">', lhtml)
        self.assertIn('<link rel="manifest" href="/manifest.json">', lhtml)

        # Homepage (authenticated via AUTH_ON=False for direct GET /)
        self.viewer.AUTH_ON = False
        hstatus, _, hbody = self._req("GET", "/")
        self.assertEqual(hstatus, 200)
        hhtml = hbody.decode("utf-8")
        self.assertIn('<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png">', hhtml)
        self.assertIn('<meta name="apple-mobile-web-app-title" content="SentryPod">', hhtml)
        self.assertIn('<link rel="manifest" href="/manifest.json">', hhtml)


if __name__ == "__main__":
    unittest.main()
