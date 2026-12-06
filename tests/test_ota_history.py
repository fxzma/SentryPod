"""Unit tests for OTA recent changelog history (backend + version.json schema + frontend rendering)."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


def _load_viewer():
    spec = importlib.util.spec_from_file_location("sentry_viewer_ota_test", REPO / "sentry-viewer.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
        spec.loader.exec_module(mod)
    return mod


class OtaHistoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.viewer = _load_viewer()

    def test_version_json_schema_and_order(self):
        manifest = json.loads((REPO / "version.json").read_text(encoding="utf-8"))
        self.assertTrue(manifest.get("version"))
        self.assertIsInstance(manifest.get("history"), list)
        self.assertGreaterEqual(len(manifest["history"]), 3)
        self.assertEqual(manifest["history"][0]["version"], manifest["version"])
        prev = None
        for entry in manifest["history"]:
            ver = entry["version"]
            self.assertTrue(ver)
            self.assertTrue(entry.get("date"))
            self.assertIsInstance(entry.get("notes"), list)
            self.assertGreater(len(entry["notes"]), 0)
            vt = self.viewer._vtuple(ver)
            if prev is not None:
                self.assertLess(vt, prev, f"history must be strictly descending: {ver}")
            prev = vt

    def test_build_history_highlights_multiple_skipped_versions(self):
        manifest = {
            "version": "26.1.3",
            "date": "2026-12-03",
            "notes": ["细节调整"],
            "history": [
                {"version": "26.1.3", "date": "2026-12-03", "notes": ["细节调整"]},
                {"version": "26.1.2", "date": "2026-12-02", "notes": ["更新页展示最近多次版本记录"]},
                {"version": "26.1.1", "date": "2026-12-01", "notes": ["细节调整"]},
                {"version": "26.1.0", "date": "2026-12-01", "notes": ["F50 硬件加速视频编解码"]},
                {"version": "26.0.55", "date": "2026-11-30", "notes": ["优化开机 USB 启动流程"]},
            ],
        }
        hist = self.viewer._build_ota_history(manifest, current_ver="26.1.0")
        self.assertEqual([h["version"] for h in hist], ["26.1.3", "26.1.2", "26.1.1", "26.1.0", "26.0.55"])
        self.assertEqual([h["is_new"] for h in hist], [True, True, True, False, False])
        self.assertEqual([h["is_current"] for h in hist], [False, False, False, True, False])

    def test_build_history_prepends_latest_if_missing_from_remote_history(self):
        manifest = {
            "version": "26.2.0",
            "date": "2026-12-05",
            "notes": ["全新功能"],
            "history": [
                {"version": "26.1.1", "date": "2026-12-01", "notes": ["细节调整"]},
            ],
        }
        hist = self.viewer._build_ota_history(manifest, current_ver="26.1.1")
        self.assertEqual([h["version"] for h in hist], ["26.2.0", "26.1.1"])
        self.assertEqual(hist[0]["notes"], ["全新功能"])
        self.assertTrue(hist[0]["is_new"])
        self.assertTrue(hist[1]["is_current"])

    def test_legacy_manifest_without_history_falls_back_to_local_history(self):
        legacy = {
            "version": "26.6.4",
            "date": "2026-12-05",
            "notes": ["细节调整"],
            "_base": "https://api.github.com",
        }
        with patch.object(self.viewer, "ota_latest", return_value=legacy), \
             patch.object(self.viewer, "load_settings", return_value={"auto_update": True}):
            res = self.viewer.ota_check(force=True)
        self.assertEqual(res["latest"], "26.6.4")
        self.assertGreaterEqual(len(res["history"]), 4)
        self.assertEqual(res["history"][0]["version"], "26.6.4")
        self.assertIn("26.6.3", [h["version"] for h in res["history"]])

    def test_offline_error_returns_local_history_without_false_new_flags(self):
        with patch.object(self.viewer, "ota_latest", side_effect=RuntimeError("network down")), \
             patch.object(self.viewer, "load_settings", return_value={"auto_update": True}):
            res = self.viewer.ota_check(force=True)
        self.assertEqual(res["error"], "network down")
        self.assertFalse(res["has_update"])
        self.assertGreaterEqual(len(res["history"]), 3)
        self.assertTrue(all(not h["is_new"] for h in res["history"]))
        self.assertTrue(any(h["is_current"] for h in res["history"]))

    def test_frontend_render_ota_history_with_node(self):
        src = (REPO / "static/app.js").read_text(encoding="utf-8")
        m_cmp = re.search(r"function cmpVer\(a, b\) \{.*?\n\}", src, re.S)
        m_ren = re.search(r"function renderOtaHistory\(j\) \{.*?\n\}", src, re.S)
        self.assertIsNotNone(m_cmp)
        self.assertIsNotNone(m_ren)
        js = f"""
const assert = require('node:assert/strict');
function esc(s) {{ return String(s == null ? '' : s).replace(/[<>&]/g, c => ({{'<':'&lt;','>':'&gt;','&':'&amp;'}}[c])); }}
function t(s) {{ return s; }}
const els = {{
  'upd-hist-list': {{ innerHTML: '' }},
  'upd-hist-meta': {{ className: '', textContent: '' }},
}};
global.document = {{ getElementById: id => els[id] || null }};
{m_cmp.group(0)}
{m_ren.group(0)}

// 1. Multiple skipped versions
renderOtaHistory({{
  current: '26.0.55',
  latest: '26.1.2',
  has_update: true,
  history: [
    {{ version: '26.1.2', date: '2026-12-02', notes: ['细节调整'], is_new: true, is_current: false }},
    {{ version: '26.1.1', date: '2026-12-01', notes: ['细节调整'], is_new: true, is_current: false }},
    {{ version: '26.1.0', date: '2026-12-01', notes: ['硬件加速 <test>'], is_new: true, is_current: false }},
    {{ version: '26.0.55', date: '2026-11-30', notes: ['开机优化'], is_new: false, is_current: true }}
  ]
}});
assert.equal(els['upd-hist-meta'].textContent, '含 3 个待更新版本');
assert.ok(els['upd-hist-meta'].className.includes('hasnew'));
assert.ok(els['upd-hist-list'].innerHTML.includes('>最新<'));
assert.ok(els['upd-hist-list'].innerHTML.includes('>待更新<'));
assert.ok(els['upd-hist-list'].innerHTML.includes('>当前版本<'));
assert.ok(els['upd-hist-list'].innerHTML.includes('&lt;test&gt;'));

// 2. Up to date
renderOtaHistory({{
  current: '26.1.1',
  latest: '26.1.1',
  has_update: false,
  history: [
    {{ version: '26.1.1', date: '2026-12-01', notes: ['细节调整'], is_new: false, is_current: true }},
    {{ version: '26.1.0', date: '2026-12-01', notes: ['硬件加速'], is_new: false, is_current: false }}
  ]
}});
assert.equal(els['upd-hist-meta'].textContent, '近 2 个版本');
assert.ok(!els['upd-hist-meta'].className.includes('hasnew'));
assert.ok(els['upd-hist-list'].innerHTML.includes('is-past'));

// 3. Offline local fallback
renderOtaHistory({{
  current: '26.1.1',
  error: 'timeout',
  history: [{{ version: '26.1.1', date: '2026-12-01', notes: ['细节调整'], is_new: false, is_current: true }}]
}});
assert.equal(els['upd-hist-meta'].textContent, '本地记录 · 近 1 个版本');

console.log('NODE_OTA_HISTORY_OK');
"""
        proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("NODE_OTA_HISTORY_OK", proc.stdout)

    def test_embedded_js_syntax_all_blocks(self):
        # 1. Check built static/app.js directly with `node --check`
        app_js = REPO / "static/app.js"
        self.assertTrue(app_js.is_file())
        proc_app = subprocess.run(["node", "--check", str(app_js)], capture_output=True, text=True, check=False)
        self.assertEqual(proc_app.returncode, 0, f"static/app.js syntax error:\n{proc_app.stderr}")
        # 2. Check all inline <script> blocks in static/index.html and sentry-viewer.py (THEME_HEAD/LOGIN_HTML)
        combined = (REPO / "static/index.html").read_text(encoding="utf-8") + "\n" + (REPO / "sentry-viewer.py").read_text(encoding="utf-8")
        scripts = [b for b in re.findall(r"<script[^>]*>(.*?)</script>", combined, re.S) if b.strip()]
        self.assertGreaterEqual(len(scripts), 3)
        for idx, block in enumerate(scripts):
            cleaned = re.sub(r"'__[A-Z0-9_]+__'", "'x'", block)
            cleaned = re.sub(r'"__[A-Z0-9_]+__"', '"x"', cleaned)
            cleaned = re.sub(r"__[A-Z0-9_]+__", "null", cleaned)
            proc = subprocess.run(["node", "--check"], input=cleaned, text=True, capture_output=True, check=False)
            self.assertEqual(proc.returncode, 0, f"JS block {idx} syntax error:\n{proc.stderr}")

    def test_ota_ensure_hls_js_self_heal_and_cache_invalidation(self):
        import tempfile
        fake_js = b"// Hls.js test bundle\nwindow.Hls={isSupported:()=>true};\n" + (b"x" * 105000)
        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"TSF_DIR": td}), \
                 patch.object(self.viewer, "_race_get", return_value=(fake_js, "https://mirror")) as mock_race:
                # 1. Missing locally -> downloads once and writes atomically
                self.assertTrue(self.viewer._ota_ensure_hls_js(check_script_dir=False))
                self.assertEqual(mock_race.call_count, 1)
                dest = Path(td) / "static" / "hls.light.min.js"
                self.assertTrue(dest.is_file())
                self.assertEqual(dest.read_bytes(), fake_js)
                # 2. Already present -> idempotent no-op with zero network calls
                self.assertFalse(self.viewer._ota_ensure_hls_js(check_script_dir=False))
                self.assertEqual(mock_race.call_count, 1)
                # 3. hls_js_representations picks up the newly healed file immediately
                reps = self.viewer.hls_js_representations()
                self.assertIsNotNone(reps)
                self.assertEqual(reps["identity"][0], fake_js)

    @staticmethod
    def _make_fake_run(files_dict, corrupt_payload_sha=False, raw_members=None):
        import hashlib, io, tarfile
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, data in (raw_members if raw_members is not None else files_dict.items()):
                ti = tarfile.TarInfo(name=name)
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))
        payload = buf.getvalue()
        psha = ("0" * 64) if corrupt_payload_sha else hashlib.sha256(payload).hexdigest()
        header = (
            "#!/bin/sh\n"
            f'PAYLOAD_SHA256="{psha}"\n'
            "echo NEVER_EXECUTED\n"
            "__TSF_PAYLOAD_BELOW__\n"
        ).encode("utf-8")
        return header + payload

    def test_run_archive_extract_security_and_url_priority(self):
        ota_mod = self.viewer._sidecar_mod("ota_updater")

        # 1. Reject missing marker, corrupted PAYLOAD_SHA256, and path traversal
        with self.assertRaisesRegex(ValueError, "归档标记"):
            ota_mod.ota_extract_run_archive(b"#!/bin/sh\necho hi\n" * 20)

        bad_sha_run = self._make_fake_run({"a.txt": b"hello"}, corrupt_payload_sha=True)
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            ota_mod.ota_extract_run_archive(bad_sha_run)

        evil_run = self._make_fake_run({}, raw_members=[("../evil.py", b"bad")])
        with self.assertRaisesRegex(ValueError, "非法路径"):
            ota_mod.ota_extract_run_archive(evil_run)

        good_run = self._make_fake_run({"version.json": b'{"version":"26.7.0"}', "sentry-viewer.py": b"print(1)"})
        extracted = ota_mod.ota_extract_run_archive(good_run)
        self.assertEqual(extracted["version.json"], b'{"version":"26.7.0"}')
        self.assertEqual(extracted["sentry-viewer.py"], b"print(1)")

        # 2. Release .run URL priority: TSF_OTA_RUN_URLS -> signed manifest run_urls -> custom OTA_SOURCES -> GH mirrors
        fake_host = types.SimpleNamespace(
            OTA_REPO="fxzma/SentryPod",
            OTA_SOURCES=[
                "https://cos.example.cn/sentrypod",
                "https://ghfast.top/https://raw.githubusercontent.com/fxzma/SentryPod/main",
                "https://gcore.jsdelivr.net/gh/fxzma/SentryPod@main",
            ],
        )
        with patch.dict(os.environ, {"TSF_OTA_RUN_URLS": "https://env-cdn.example.cn/releases"}):
            urls = ota_mod.ota_release_run_urls(
                fake_host, "26.7.0",
                manifest={"run_urls": ["https://signed-oss.example.cn/sentrypod-{version}.run", "http://insecure.invalid/x.run"]},
            )
        self.assertEqual(urls[0], "https://env-cdn.example.cn/releases/sentrypod-26.7.0.run")
        self.assertEqual(urls[1], "https://signed-oss.example.cn/sentrypod-26.7.0.run")
        self.assertEqual(urls[2], "https://cos.example.cn/sentrypod/sentrypod-26.7.0.run")
        self.assertNotIn("http://insecure.invalid/x.run", urls)
        self.assertTrue(any(u.startswith("https://ghfast.top/https://github.com/fxzma/SentryPod/releases/download/v26.7.0/sentrypod-26.7.0.run") for u in urls))
        self.assertTrue(any(u == "https://github.com/fxzma/SentryPod/releases/download/v26.7.0/sentrypod-26.7.0.run" for u in urls))

    def test_online_ota_prefers_single_file_run_and_offline_http_upload(self):
        import hashlib, tempfile, threading
        from http.client import HTTPConnection

        ota_mod = self.viewer._sidecar_mod("ota_updater")
        td = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tsf_dir = td / "tsf"
        tsf_dir.mkdir()
        live_viewer = tsf_dir / "sentry-viewer.py"
        live_sidecar = tsf_dir / "storage_allocation.py"
        old_viewer = b'APP_VERSION = "26.6.2"\n# old\n' + b"#" * 55000
        old_sidecar = b"def load_policy(): return 'old'\n" + b"#" * 1200
        live_viewer.write_bytes(old_viewer)
        live_sidecar.write_bytes(old_sidecar)

        def _make_signed_run(ver, tamper_sidecar=False, include_sig=True):
            new_viewer = (
                f'import sys, storage_allocation\nAPP_VERSION = "{ver}"\n'
                f'if "--ota-check" in sys.argv:\n'
                f'    assert storage_allocation.load_policy() == "{ver}"\n'
                f'    print("ok", APP_VERSION)\n    sys.exit(0)\n'
                f'# /api/events\n'
            ).encode("utf-8") + b"#" * 55000
            new_sidecar = f'def load_policy(): return "{ver}"\n'.encode("utf-8") + b"#" * 1200
            manifest = {
                "version": ver,
                "date": "2026-12-05",
                "signed": True,
                "notes": ["整包升级测试"],
                "files_sha256": {
                    "sentry-viewer.py": hashlib.sha256(new_viewer).hexdigest(),
                    "storage_allocation.py": hashlib.sha256(new_sidecar).hexdigest(),
                },
            }
            raw_mf = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
            files = {
                "version.json": raw_mf,
                "sentry-viewer.py": new_viewer,
                "storage_allocation.py": (b"def load_policy(): return 'tampered'\n" + b"#" * 1200) if tamper_sidecar else new_sidecar,
            }
            if include_sig:
                files["version.json.sig"] = b"untrusted comment: sig\n" + b"A" * 80 + b"\n"
            return self._make_fake_run(files), manifest, new_viewer, new_sidecar

        bak_path = str(td / "sentry-viewer.bak.py")
        bundle_path = str(td / ".ota-backup-bundle")
        state_path = str(td / "ota-state.json")

        # 1. Online ota_apply uses single-file .run bundle (0 per-file _race_get / _ota_fetch_rel calls!) & supports rollback
        run_98, mf_98, v98, sc98 = _make_signed_run("99.9.8")
        extracted_98 = ota_mod.ota_extract_run_archive(run_98)
        timers = []
        with patch.dict(os.environ, {"TSF_DIR": str(tsf_dir)}), \
             patch.object(self.viewer, "OTA_BACKUP", bak_path), \
             patch.object(self.viewer, "OTA_BACKUP_BUNDLE", bundle_path), \
             patch.object(self.viewer, "OTA_STATE", state_path), \
             patch.object(self.viewer, "OTA_SIDECARS", (("storage_allocation.py", "storage_allocation.py", b"def load_policy", 1000),)), \
             patch.object(self.viewer, "_ota_vpu_platform_eligible", return_value=False), \
             patch.object(self.viewer, "_ota_verify_manifest_sig", return_value=True), \
             patch.object(self.viewer, "ota_latest", return_value=mf_98), \
             patch.object(self.viewer, "_ota_fetch_run_bundle", return_value=(extracted_98, "https://cos.example.cn/sentrypod-99.9.8.run")), \
             patch.object(self.viewer, "_race_get", side_effect=AssertionError("per-file _race_get must not run when .run succeeds")), \
             patch.object(self.viewer, "_ota_fetch_rel", side_effect=AssertionError("per-file _ota_fetch_rel must not run when .run succeeds")), \
             patch.object(self.viewer, "_self_paths", return_value=[str(live_viewer)]), \
             patch.object(self.viewer, "__file__", str(live_viewer)), \
             patch.object(self.viewer.threading, "Timer", side_effect=lambda d, fn: types.SimpleNamespace(start=lambda: timers.append(d))):
            ok_on, msg_on = self.viewer.ota_apply()
            self.assertTrue(ok_on, msg_on)
            self.assertIn("整包升级", msg_on)
            self.assertEqual(live_viewer.read_bytes(), v98)
            self.assertEqual(live_sidecar.read_bytes(), sc98)
            st_on = json.loads(Path(state_path).read_text(encoding="utf-8"))
            self.assertEqual(st_on["source"], "online-run")
            ok_rb, _ = self.viewer.ota_rollback()
            self.assertTrue(ok_rb)
            self.assertEqual(live_viewer.read_bytes(), old_viewer)
            self.assertEqual(live_sidecar.read_bytes(), old_sidecar)

        # 2. Offline HTTP POST /api/ota/upload enforces extension, embedded sig, Ed25519 verify, anti-downgrade, & SHA-256
        prev_auth = self.viewer.AUTH_ON
        self.viewer.AUTH_ON = False
        srv = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        th.start()
        try:
            def _post_upload(fname, payload_bytes):
                boundary = "----tsfOtaBoundary7788"
                body = (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="file"; filename="{fname}"\r\n'
                    f"Content-Type: application/octet-stream\r\n\r\n"
                ).encode("utf-8") + payload_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
                conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=15)
                try:
                    conn.request("POST", "/api/ota/upload", body=body, headers={
                        "Content-Type": f"multipart/form-data; boundary={boundary}",
                        "Content-Length": str(len(body)),
                    })
                    r = conn.getresponse()
                    return r.status, json.loads(r.read().decode("utf-8"))
                finally:
                    conn.close()

            orig_run = subprocess.run
            def _fake_usign_ok(cmd, *a, **kw):
                if cmd and str(cmd[0]).endswith("usign"):
                    return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
                return orig_run(cmd, *a, **kw)

            def _fake_usign_bad(cmd, *a, **kw):
                if cmd and str(cmd[0]).endswith("usign"):
                    return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"bad sig")
                return orig_run(cmd, *a, **kw)

            with patch.dict(os.environ, {"TSF_DIR": str(tsf_dir)}), \
                 patch.object(self.viewer, "OTA_BACKUP", bak_path), \
                 patch.object(self.viewer, "OTA_BACKUP_BUNDLE", bundle_path), \
                 patch.object(self.viewer, "OTA_STATE", state_path), \
                 patch.object(self.viewer, "OTA_SIDECARS", (("storage_allocation.py", "storage_allocation.py", b"def load_policy", 1000),)), \
                 patch.object(self.viewer, "_ota_vpu_platform_eligible", return_value=False), \
                 patch.object(self.viewer, "_self_paths", return_value=[str(live_viewer)]), \
                 patch.object(self.viewer, "__file__", str(live_viewer)), \
                 patch.object(self.viewer.threading, "Timer", side_effect=lambda d, fn: types.SimpleNamespace(start=lambda: timers.append(d))):
                # (a) Wrong extension rejected
                st, j = _post_upload("notes.txt", b"hello")
                self.assertEqual(st, 400)
                self.assertFalse(j["ok"])

                # (b) Unsigned .run rejected
                run_nosig, _, _, _ = _make_signed_run("99.9.9", include_sig=False)
                st, j = _post_upload("sentrypod-99.9.9.run", run_nosig)
                self.assertEqual(st, 400)
                self.assertIn("签名清单", j["msg"])

                # (c) Bad Ed25519 signature rejected
                run_99, _, v99, sc99 = _make_signed_run("99.9.9")
                with patch.object(ota_mod.shutil, "which", return_value="/bin/usign"), \
                     patch.object(ota_mod.subprocess, "run", side_effect=_fake_usign_bad):
                    st, j = _post_upload("sentrypod-99.9.9.run", run_99)
                self.assertEqual(st, 400)
                self.assertIn("数字签名校验失败", j["msg"])

                # (d) Downgrade rejected
                run_old, _, _, _ = _make_signed_run("1.0.0")
                with patch.object(ota_mod.shutil, "which", return_value="/bin/usign"), \
                     patch.object(ota_mod.subprocess, "run", side_effect=_fake_usign_ok):
                    st, j = _post_upload("sentrypod-1.0.0.run", run_old)
                self.assertEqual(st, 400)
                self.assertIn("低于当前版本", j["msg"])

                # (e) Tampered sidecar inside signed .run rejected BEFORE modifying live files
                run_tamper, _, _, _ = _make_signed_run("99.9.9", tamper_sidecar=True)
                with patch.object(ota_mod.shutil, "which", return_value="/bin/usign"), \
                     patch.object(ota_mod.subprocess, "run", side_effect=_fake_usign_ok):
                    st, j = _post_upload("sentrypod-99.9.9.run", run_tamper)
                self.assertEqual(st, 400)
                self.assertIn("SHA-256", j["msg"])
                self.assertEqual(live_viewer.read_bytes(), old_viewer)
                self.assertEqual(live_sidecar.read_bytes(), old_sidecar)

                # (f) Valid signed .run upgrades atomically & supports rollback
                with patch.object(ota_mod.shutil, "which", return_value="/bin/usign"), \
                     patch.object(ota_mod.subprocess, "run", side_effect=_fake_usign_ok):
                    st, j = _post_upload("sentrypod-99.9.9.run", run_99)
                self.assertEqual(st, 200, j)
                self.assertTrue(j["ok"])
                self.assertIn("离线安装包升级到 99.9.9", j["msg"])
                self.assertEqual(live_viewer.read_bytes(), v99)
                self.assertEqual(live_sidecar.read_bytes(), sc99)
                st_off = json.loads(Path(state_path).read_text(encoding="utf-8"))
                self.assertEqual(st_off["source"], "offline-run")
                self.assertTrue(st_off["signed"])
        finally:
            self.viewer.AUTH_ON = prev_auth
            srv.shutdown()
            srv.server_close()
            th.join(timeout=3)

        # 3. Built Update tab UI contains offline .run upload controls
        html = (REPO / "static/index.html").read_text(encoding="utf-8")
        app_js = (REPO / "static/app.js").read_text(encoding="utf-8")
        self.assertIn('id="upd-upload-btn"', html)
        self.assertIn('id="upd-file"', html)
        self.assertIn("function otaUploadRun(", app_js)


if __name__ == "__main__":
    unittest.main()
