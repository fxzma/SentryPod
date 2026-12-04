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
            "version": "26.1.1",
            "date": "2026-12-01",
            "notes": ["细节调整"],
            "_base": "https://api.github.com",
        }
        with patch.object(self.viewer, "ota_latest", return_value=legacy), \
             patch.object(self.viewer, "load_settings", return_value={"auto_update": True}):
            res = self.viewer.ota_check(force=True)
        self.assertEqual(res["latest"], "26.1.1")
        self.assertGreaterEqual(len(res["history"]), 4)
        self.assertEqual(res["history"][0]["version"], "26.1.1")
        self.assertIn("26.1.0", [h["version"] for h in res["history"]])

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


if __name__ == "__main__":
    unittest.main()
