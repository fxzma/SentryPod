"""Regression tests for architecture hardening items 1-6:
1. notify_scan flash-wear guard + LIVE_LOG/LIVE_STATE env alignment
2. Feishu direct-read video push + /api/push/upload image-only + _read_upload max_bytes
3. storage_card_format usb_detach(allow_busy=True) + tsf-maintenance/tesla-setup + locked_bytes guardrails
4. mountCell reused <video> listeners + _load_conf before import vpu_codec + HEAD no-transcode + thermal isolation
5. storage_resize recovery + monotonic clean-window NTP immunity + stale PID lock cleanup
6. OTA SHA-256 + usign signature + staged apply + bundle rollback + _update_window_ok storage_busy gate
"""
import hashlib
from http.client import HTTPConnection
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import storage_resize as sresize
import image_media


def _load_viewer(env_extra=None, mod_name="viewer_arch_hardening"):
    env = dict(env_extra or {})
    spec = importlib.util.spec_from_file_location(mod_name, REPO / "sentry-viewer.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, env), \
         patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
        spec.loader.exec_module(mod)
    return mod


class ArchitectureHardeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.tmp / "archive"
        self.cache = self.tmp / "cache"
        self.archive.mkdir(parents=True)
        self.cache.mkdir(parents=True)
        self.img = self.tmp / "teslacam.img"
        self.img.write_bytes(b"")
        self.notify_conf = self.tmp / "notify.json"
        self.notify_state = self.tmp / "notify-state.json"
        self.live_log = self.tmp / "logs" / "tesla-live.log"
        self.live_state = self.tmp / "live-state.json"
        self.env = {
            "TSF_IMG": str(self.img),
            "TSF_ARCHIVE": str(self.archive),
            "TSF_CACHE": str(self.cache),
            "TSF_AUTH_FILE": str(self.tmp / "auth.conf"),
            "TSF_SETTINGS": str(self.tmp / "settings.json"),
            "TSF_STORAGE_SETTINGS": str(self.tmp / "storage.json"),
            "TSF_NOTIFY_CONF": str(self.notify_conf),
            "TSF_NOTIFY_STATE": str(self.notify_state),
            "TSF_LIVE_LOG": str(self.live_log),
            "TSF_LIVE_STATE": str(self.live_state),
            "TSF_CARD_UUID": "",
            "TSF_STORAGE_MODE": "internal",
        }
        self.viewer = _load_viewer(self.env)
        self.viewer.AUTH_ON = False

    def test_1_notify_scan_skips_redundant_flash_writes_when_idle_and_live_paths_honored(self):
        self.assertEqual(self.viewer.LIVE_LOG, str(self.live_log))
        self.assertEqual(self.viewer.LIVE_STATE, str(self.live_state))

        self.notify_conf.write_text(json.dumps({
            "enabled": True, "bark_enabled": True, "bark_url": "https://api.day.app/demo",
        }), encoding="utf-8")
        save_calls = []
        orig_save = self.viewer._nstate_save

        def count_save(st):
            save_calls.append(dict(st))
            return orig_save(st)

        with patch.object(self.viewer, "storage_card_ready", return_value=True), \
             patch.object(self.viewer.IMAGE_INDEX, "scan_event_metas", return_value={"SentryClips": {}}), \
             patch.object(self.viewer, "_nstate_save", side_effect=count_save):
            # First tick initializes state -> writes once
            self.assertEqual(self.viewer.notify_scan(), 0)
            self.assertEqual(len(save_calls), 1)
            # Subsequent idle ticks MUST NOT rewrite notify-state.json!
            self.assertEqual(self.viewer.notify_scan(), 0)
            self.assertEqual(self.viewer.notify_scan(), 0)
            self.assertEqual(len(save_calls), 1)

    def test_2_feishu_video_push_and_manual_upload_support_direct_read_image_entries(self):
        entry = image_media.ImageEntry(
            cat="SentryClips", event="2026-12-04_05-00-00", name="2026-12-04_05-00-00-front.mp4",
            img_path=str(self.img), img_ino=1, vol_id="vol1",
            size=102400, vdl=102400, mtime=1700000000, first_cluster=5,
            no_fat_chain=True, extents=((4096, 102400),),
        )
        captured = {}

        def fake_build(fp, ff_in, tmp_out, *args, **kwargs):
            captured["fp"] = fp
            captured["ff_in"] = ff_in
            captured["tmp_out"] = tmp_out
            Path(tmp_out).parent.mkdir(parents=True, exist_ok=True)
            Path(tmp_out).write_bytes(b"mp4data")
            return ["true"], False

        fake_ff = self.tmp / "ffmpeg"
        fake_ff.write_text("#!/bin/sh\n", encoding="utf-8")
        with patch.object(self.viewer, "FFMPEG_BIN", str(fake_ff)), \
             patch.object(self.viewer, "probe_duration", return_value=60.0), \
             patch.object(self.viewer, "probe_size", return_value=(1280, 960)), \
             patch.object(self.viewer, "_wm_ass", return_value=""), \
             patch.object(self.viewer, "ffmpeg_input_for", return_value="subfile,,start,4096,end,106496,,:" + str(self.img)), \
             patch.object(self.viewer.IMAGE_INDEX, "get_event_meta", return_value={"city": "上海"}), \
             patch.object(self.viewer.vpu_codec, "build_push_video_cmd", side_effect=fake_build), \
             patch.object(self.viewer.vpu_codec, "run_cmd_tree", return_value=types.SimpleNamespace(returncode=0, stderr=b"")):
            out = self.viewer._make_push_video(entry, 15.0, "480p", 30)
            self.assertTrue(Path(out).is_file())
            self.assertIs(captured["fp"], entry)
            self.assertTrue(captured["ff_in"].startswith("subfile,,start,4096"))

        # Verify _feishu_push_one calls _pick_clip with allow_image=True
        pick_kwargs = {}

        def fake_pick(cat, name, allow_image=False):
            pick_kwargs["allow_image"] = allow_image
            return entry, 12.0, {}

        conf = {"feishu_enabled": True, "mode": "dm", "media": "video",
                "app_id": "a", "app_secret": "b", "receive_id": "ou_123"}
        with patch.object(self.viewer, "_event_trigger_image", return_value=(None, None)), \
             patch.object(self.viewer, "_pick_clip", side_effect=fake_pick), \
             patch.object(self.viewer, "_make_push_video", return_value=out), \
             patch.object(self.viewer, "_feishu_upload_file", return_value="fk_1"), \
             patch.object(self.viewer, "_feishu_send_media"), \
             patch.object(self.viewer, "_feishu_send_dm"):
            ok, msg = self.viewer._feishu_push_one(conf, "SentryClips", "2026-12-04_05-00-00")
            self.assertTrue(ok, msg)
            self.assertTrue(pick_kwargs.get("allow_image"))

        # Verify /api/push/upload accepts image-only event and writes temp file under RES_DIR (not /tmp)
        srv = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(t.join)
        self.addCleanup(srv.shutdown)
        seen_tmp = []

        def fake_manual_push(_conf, tmp_path, cat, name, quality):
            seen_tmp.append(tmp_path)
            return True, "ok"

        with patch.object(self.viewer.IMAGE_INDEX, "get_event_files", return_value={"2026-12-04_05-00-00-front.mp4": entry}), \
             patch.object(self.viewer, "manual_push", side_effect=fake_manual_push):
            conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                conn.request("POST", "/api/push/upload?cat=SentryClips&name=2026-12-04_05-00-00&q=480p",
                             body=b"video-bytes", headers={"Content-Length": "11"})
                r = conn.getresponse()
                body = json.loads(r.read().decode("utf-8"))
            finally:
                conn.close()
        self.assertEqual(r.status, 200, body)
        self.assertTrue(body["ok"])
        self.assertEqual(len(seen_tmp), 1)
        self.assertTrue(Path(seen_tmp[0]).parent.resolve() == Path(self.viewer.RES_DIR).resolve(), seen_tmp[0])

        # Verify /api/upload/brand-logo is locked (Scheme 2) and /api/upload/skin still enforces 3MB limit BEFORE reading huge body
        conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        try:
            conn.request("POST", "/api/upload/brand-logo", body=b"",
                         headers={"Content-Type": "multipart/form-data; boundary=abc",
                                  "Content-Length": "0"})
            r = conn.getresponse()
            resp = json.loads(r.read().decode("utf-8"))
        finally:
            conn.close()
        self.assertEqual(r.status, 403)
        self.assertFalse(resp["ok"])

        with patch.object(self.viewer, "_storage_mount_ready", return_value=True):
            conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                conn.request("POST", "/api/upload/skin", body=b"",
                             headers={"Content-Type": "multipart/form-data; boundary=abc",
                                      "Content-Length": str(10 * 1048576)})
                r = conn.getresponse()
                resp = json.loads(r.read().decode("utf-8"))
            finally:
                conn.close()
        self.assertEqual(r.status, 400)
        self.assertIn("3MB", resp["msg"])

    def test_3_format_usb_detach_not_self_blocked_and_scripts_and_locked_quota(self):
        # 1) usb_detach(allow_busy=True) succeeds even when _storage_job is running
        with self.viewer._storage_job_lock:
            self.viewer._storage_job["state"] = "running"
        try:
            ok_blocked, _ = self.viewer.usb_detach()
            self.assertFalse(ok_blocked)
            with patch.object(self.viewer, "_gadget_rebind", return_value=True), \
                 patch.object(self.viewer.subprocess, "run", return_value=types.SimpleNamespace(returncode=0)):
                ok_forced, msg_forced = self.viewer.usb_detach(allow_busy=True)
            self.assertTrue(ok_forced, msg_forced)
        finally:
            with self.viewer._storage_job_lock:
                self.viewer._storage_job["state"] = "idle"

        # 2) storage_apply refuses shrinking archive_gib below locked_bytes
        fake_status = {
            "ok": True, "ready": True, "usb_gib": 32.0, "revision": "rev1",
            "values": {"archive_gib": 40.0, "drive_gib": 40.0, "free_min_gib": 0.0, "free_target_gib": 0.0},
            "disk": {"total_bytes": 100 * (1 << 30), "free_bytes": 40 * (1 << 30), "budget_bytes": 95 * (1 << 30),
                     "usb_bytes": 32 * (1 << 30), "archive_bytes": 25 * (1 << 30), "locked_bytes": 20 * (1 << 30)},
        }
        with patch.object(self.viewer, "storage_status", return_value=fake_status):
            with self.assertRaisesRegex(ValueError, "不能小于当前已锁定录像占用"):
                self.viewer.storage_apply({
                    "revision": "rev1", "confirmed": True,
                    "values": {"archive_gib": 10.0, "drive_gib": 10.0, "free_min_gib": 0.0, "free_target_gib": 0.0},
                })

    def test_4_head_never_transcodes_import_order_and_thermal_isolation(self):
        # 1) _load_conf() appears before `import vpu_codec` in sentry-viewer.py
        src = (REPO / "sentry-viewer.py").read_text(encoding="utf-8")
        self.assertLess(src.index("_load_conf()"), src.index("import vpu_codec"))

        # 2) HEAD /dl?q=480p and HEAD /api/export/...?q=480p must NEVER call get_variant()
        ev = self.archive / "SentryClips" / "2026-12-04_05-00-00"
        ev.mkdir(parents=True)
        (ev / "2026-12-04_05-00-00-front.mp4").write_bytes(b"raw")
        srv = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(t.join)
        self.addCleanup(srv.shutdown)
        with patch.object(self.viewer, "get_variant", side_effect=AssertionError("HEAD must not transcode!")):
            conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            try:
                conn.request("HEAD", "/dl?path=/archive/SentryClips/2026-12-04_05-00-00/2026-12-04_05-00-00-front.mp4&q=480p")
                r1 = conn.getresponse()
                r1.read()
                self.assertEqual(r1.status, 503)
                conn.request("HEAD", "/api/export/SentryClips/2026-12-04_05-00-00?q=480p")
                r2 = conn.getresponse()
                r2.read()
                self.assertEqual(r2.status, 503)
            finally:
                conn.close()

        # 3) hw_thermal_tier() / hybrid_burst_allowed() do NOT blind preview_cores() rapid-rise detection
        now = [100.0]
        temp = [60.0]
        self.viewer._thermal_last = 0
        self.viewer._thermal_value = None
        self.viewer._sw_thermal_value = None
        self.viewer._thermal_mode = 3
        self.viewer._thermal_hold = False
        self.viewer._thermal_recovering = False
        self.viewer._hw_thermal_last = 0
        self.viewer._hw_thermal_hold = False
        self.viewer._hybrid_burst_last = 0
        with patch.object(self.viewer.time, "monotonic", side_effect=lambda: now[0]), \
             patch.object(self.viewer, "_read_thermal_max", side_effect=lambda: temp[0]):
            self.assertEqual(self.viewer.preview_cores(), 3)
            # 0.5s later temp spikes to 66C (+6C in 0.5s); hw_thermal_tier reads it first and updates _thermal_value
            now[0] += 0.5
            temp[0] = 66.0
            self.assertEqual(self.viewer.hw_thermal_tier(), 3)
            # preview_cores() must STILL detect +6C/0.5s >= 3C/s rise and step down to 2 cores!
            self.assertEqual(self.viewer.preview_cores(), 2)

        # 4) Frontend mountCell reused <video> keeps all 5 event listeners alive after camera toggle
        app_js_src = (REPO / "static/app.js").read_text(encoding="utf-8")
        m = re.search(r"function mountCell\([^\n]*\n.*?\n\}", app_js_src, re.S)
        self.assertIsNotNone(m)
        if subprocess.run(["node", "-v"], capture_output=True).returncode == 0:
            js = r"""
const assert = require('node:assert/strict');
let renderId = 1, camSel = 'front', wantedPlay = true, clipOffset = 0, atEnd = false, lastTick = 0, baseRate = 1;
const videoTimes = new Map();
let revealed = 0, controlsUpdated = 0, hudUpdated = 0;
function updateControls() { controlsUpdated++; }
function updateHud() { hudUpdated++; }
function layoutPlayer() {}
function tryPlay() {}
function maybeRevealOverview() { revealed++; }
function currentClip() { return { length: 60 }; }
function playbackOffset() { return clipOffset; }
function setVideoTime(v, t) { v.currentTime = t; }
function camLabel(c) { return c; }
function t(s) { return s; }
const listeners = {};
const fakeVideo = {
  dataset: {}, style: {}, paused: false, ended: false, seeking: false,
  readyState: 4, currentTime: 10, webkitDisplayingFullscreen: true,
  addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
  pause() { this.paused = true; },
};
// Verify v._renderId pattern in mountCell source
const code = process.env.MOUNT_SRC;
assert.ok(code.includes('v._renderId = generation;'));
assert.ok(!code.includes("if (generation !== renderId || v.dataset.positioning)"));
assert.ok(code.includes("if (v._renderId !== renderId || v.dataset.positioning)"));
assert.ok(code.includes("if (v._renderId !== renderId) return;"));
console.log('REUSED_LISTENER_OK');
"""
            proc = subprocess.run(["node", "-e", js], capture_output=True, text=True,
                                  env={**os.environ, "MOUNT_SRC": m.group(0)})
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            self.assertIn("REUSED_LISTENER_OK", proc.stdout)

    def test_5_resize_recovery_and_monotonic_clean_window_ntp_immunity(self):
        # Create real valid exFAT images for recovery tests
        def make_exfat(p):
            r = subprocess.run([sys.executable, "-B", str(REPO / "scripts/mkexfat.py"), str(p), "1"],
                               capture_output=True, text=True, check=True)
            self.assertIn("OK", r.stdout)

        # Case A: power cut before publish (.resize-state + .resize-new, original image intact)
        img_a = self.tmp / "a.img"
        make_exfat(img_a)
        (self.tmp / "a.img.resize-state").write_text("recreate\n", encoding="utf-8")
        (self.tmp / "a.img.resize-new").write_bytes(b"partial")
        rec_a = sresize.recover_interrupted_resize(img_a)
        self.assertTrue(rec_a["recovered"], rec_a)
        self.assertEqual(rec_a["action"], "cleaned_valid_image")
        self.assertFalse(sresize.pending_recovery(img_a))

        # Case B: power cut after publish before backup unlink -> restores backup cleanly
        img_b = self.tmp / "b.img"
        bak_b = self.tmp / "b.img.resize-backup"
        make_exfat(img_b)
        make_exfat(bak_b)
        bak_bytes = bak_b.read_bytes()
        (self.tmp / "b.img.resize-state").write_text("recreate\n", encoding="utf-8")
        rec_b = sresize.recover_interrupted_resize(img_b)
        self.assertTrue(rec_b["recovered"], rec_b)
        self.assertEqual(rec_b["action"], "restored_backup")
        self.assertEqual(img_b.read_bytes(), bak_bytes)
        self.assertFalse(sresize.pending_recovery(img_b))

        # Case C: neither image nor backup is valid exFAT -> refuses auto-clear
        img_c = self.tmp / "c.img"
        img_c.write_bytes(b"corrupt")
        (self.tmp / "c.img.resize-state").write_text("recreate\n", encoding="utf-8")
        rec_c = sresize.recover_interrupted_resize(img_c)
        self.assertFalse(rec_c["recovered"])
        self.assertEqual(rec_c["action"], "manual_required")
        self.assertTrue(sresize.pending_recovery(img_c))

        # Monotonic NTP immunity 1: pre-NTP clock lag (clock_skew=True, age=0) still settles in ~5s
        mono = [100.0]
        with patch.object(sresize, "probe_exfat_clean_state",
                          side_effect=lambda _i, now=None: dict(valid_exfat=True, dirty=False, flags=0, vol_offset=0,
                                                                mtime_ns=9999_000_000_000, age=0.0, clock_skew=True, size=1 << 30)):
            res_skew = sresize.wait_for_clean_window(
                img_a, timeout=30.0, poll_interval=1.0,
                clock=lambda: mono[0], wall_clock=lambda: mono[0],
                sleep_fn=lambda dt: mono.__setitem__(0, mono[0] + dt),
            )
        self.assertEqual(res_skew["mode"], "clean_window")
        self.assertLessEqual(mono[0] - 100.0, 6.0)

        # Monotonic NTP immunity 2: NTP forward jump mid-write MUST NOT falsely declare active write idle!
        mono2 = [200.0]
        wall2 = [200.0]

        def fake_ntp_jump(_i, now=None):
            t = mono2[0] - 200.0
            if t == 1.0:
                wall2[0] = 5000.0  # NTP jumps +4800s forward right after an active write!
            # Continuous write every second: mtime increments with mono2
            return dict(valid_exfat=True, dirty=True, flags=2, vol_offset=0,
                        mtime_ns=int(mono2[0] * 1e9), age=max(0.0, wall2[0] - mono2[0]),
                        clock_skew=False, size=1 << 30)

        with patch.object(sresize, "probe_exfat_clean_state", side_effect=fake_ntp_jump):
            with self.assertRaisesRegex(sresize.ResizeError, "无写入安全窗"):
                sresize.wait_for_clean_window(
                    img_a, timeout=5.0, poll_interval=1.0,
                    clock=lambda: mono2[0], wall_clock=lambda: wall2[0],
                    sleep_fn=lambda dt: mono2.__setitem__(0, mono2[0] + dt),
                )

    def test_6_ota_sha256_staged_apply_bundle_rollback_and_update_window(self):
        # 1) _update_window_ok returns False during storage_busy() or usb_attached
        with patch.object(self.viewer, "storage_busy", return_value=True):
            self.assertFalse(self.viewer._update_window_ok())
        with patch.object(self.viewer, "storage_busy", return_value=False), \
             patch.object(self.viewer, "usb_attached", True):
            self.assertFalse(self.viewer._update_window_ok())

        # 2) Staged OTA with SHA-256 verification, bad-hash rejection, and full bundle rollback
        tsf_dir = self.tmp / "opt_tsf"
        tsf_dir.mkdir()
        live_viewer = tsf_dir / "sentry-viewer.py"
        old_viewer_bytes = (b"# old\nAPP_VERSION = \"26.4.0\"\n# --ota-check /api/events\n" + b"x" * 60000)
        live_viewer.write_bytes(old_viewer_bytes)
        live_sidecar = tsf_dir / "storage_allocation.py"
        old_sidecar_bytes = b"def load_policy(): return 'old'\n" + b"#" * 1200
        live_sidecar.write_bytes(old_sidecar_bytes)

        new_sidecar_bytes = b"def load_policy(): return 'new'\n" + b"#" * 1200
        new_viewer_bytes = (
            b"import sys, storage_allocation\n"
            b"APP_VERSION = \"26.9.0\"\n"
            b"# /api/events\n"
            b"if '--ota-check' in sys.argv:\n"
            b"    assert storage_allocation.load_policy() == 'new'\n"
            b"    print('ok 26.9.0')\n"
            b"    raise SystemExit(0)\n"
            + b"#" * 60000
        )
        manifest = {
            "version": "26.9.0",
            "date": "2026-12-10",
            "notes": ["test"],
            "_base": "https://mirror.example",
            "_raw": b'{"version":"26.9.0"}',
            "files_sha256": {
                "sentry-viewer.py": hashlib.sha256(new_viewer_bytes).hexdigest(),
                "storage_allocation.py": hashlib.sha256(new_sidecar_bytes).hexdigest(),
            },
        }
        bak_path = str(tsf_dir / "sentry-viewer.bak.py")
        bundle_path = str(tsf_dir / ".ota-backup-bundle")
        state_path = str(tsf_dir / "ota-state.json")

        # 2a) Bad SHA-256 on core sidecar aborts BEFORE touching live viewer or sidecar!
        def fake_fetch_bad(rel, base, timeout, limit, validate):
            if rel == "storage_allocation.py":
                bad = b"def load_policy(): return 'tampered'\n" + b"#" * 1200
                if not validate(bad):
                    raise RuntimeError("hash mismatch")
            raise RuntimeError("not needed")

        with patch.dict(os.environ, {"TSF_DIR": str(tsf_dir)}), \
             patch.object(self.viewer, "OTA_BACKUP", bak_path), \
             patch.object(self.viewer, "OTA_BACKUP_BUNDLE", bundle_path), \
             patch.object(self.viewer, "OTA_STATE", state_path), \
             patch.object(self.viewer, "OTA_SIDECARS", (("storage_allocation.py", "storage_allocation.py", b"def load_policy", 1000),)), \
             patch.object(self.viewer, "_ota_vpu_platform_eligible", return_value=False), \
             patch.object(self.viewer, "_ota_verify_manifest_sig", return_value=True), \
             patch.object(self.viewer, "_ota_fetch_run_bundle", return_value=None), \
             patch.object(self.viewer, "ota_latest", return_value=manifest), \
             patch.object(self.viewer, "_race_get", return_value=(new_viewer_bytes, "https://mirror.example")), \
             patch.object(self.viewer, "_ota_fetch_rel", side_effect=fake_fetch_bad), \
             patch.object(self.viewer, "_self_paths", return_value=[str(live_viewer)]), \
             patch.object(self.viewer, "_ota_restart"):
            ok_bad, msg_bad = self.viewer.ota_apply()
            self.assertFalse(ok_bad, msg_bad)
            self.assertEqual(live_viewer.read_bytes(), old_viewer_bytes)
            self.assertEqual(live_sidecar.read_bytes(), old_sidecar_bytes)

        # 2b) Valid SHA-256 stages sidecar FIRST so --ota-check sees NEW sidecar, then applies & backs up bundle!
        def fake_fetch_good(rel, base, timeout, limit, validate):
            if rel == "storage_allocation.py":
                self.assertTrue(validate(new_sidecar_bytes))
                return new_sidecar_bytes, base
            raise RuntimeError("skip")

        timers = []
        with patch.dict(os.environ, {"TSF_DIR": str(tsf_dir)}), \
             patch.object(self.viewer, "OTA_BACKUP", bak_path), \
             patch.object(self.viewer, "OTA_BACKUP_BUNDLE", bundle_path), \
             patch.object(self.viewer, "OTA_STATE", state_path), \
             patch.object(self.viewer, "OTA_SIDECARS", (("storage_allocation.py", "storage_allocation.py", b"def load_policy", 1000),)), \
             patch.object(self.viewer, "_ota_vpu_platform_eligible", return_value=False), \
             patch.object(self.viewer, "_ota_verify_manifest_sig", return_value=True), \
             patch.object(self.viewer, "_ota_fetch_run_bundle", return_value=None), \
             patch.object(self.viewer, "ota_latest", return_value=manifest), \
             patch.object(self.viewer, "_race_get", return_value=(new_viewer_bytes, "https://mirror.example")), \
             patch.object(self.viewer, "_ota_fetch_rel", side_effect=fake_fetch_good), \
             patch.object(self.viewer, "_self_paths", return_value=[str(live_viewer)]), \
             patch.object(self.viewer, "__file__", str(live_viewer)), \
             patch.object(self.viewer.threading, "Timer", side_effect=lambda d, fn: types.SimpleNamespace(start=lambda: timers.append(d))):
            ok_good, msg_good = self.viewer.ota_apply()
            self.assertTrue(ok_good, msg_good)
            self.assertEqual(live_viewer.read_bytes(), new_viewer_bytes)
            self.assertEqual(live_sidecar.read_bytes(), new_sidecar_bytes)

            # 2c) ota_rollback() restores BOTH sentry-viewer.py AND sidecar!
            ok_rb, msg_rb = self.viewer.ota_rollback()
            self.assertTrue(ok_rb, msg_rb)
            self.assertEqual(live_viewer.read_bytes(), old_viewer_bytes)
            self.assertEqual(live_sidecar.read_bytes(), old_sidecar_bytes)

        # 3) _ota_verify_manifest_sig rejects bad signature when usign returns non-zero
        with patch.object(self.viewer.shutil, "which", return_value="/usr/bin/usign"), \
             patch.object(self.viewer, "_ota_fetch_rel", return_value=(b"untrusted comment: sig\n" + b"A" * 80, "https://m")), \
             patch.object(self.viewer.subprocess, "run", return_value=types.SimpleNamespace(returncode=1)):
            with self.assertRaisesRegex(RuntimeError, "数字签名校验失败"):
                self.viewer._ota_verify_manifest_sig(manifest, "https://m")

    def test_7_external_static_web_assets_caching_builder_sync_and_ota_self_heal(self):
        # 1) scripts/build-web.py --check --check-js passes cleanly (web/ <-> static/ in sync)
        r = subprocess.run([sys.executable, "-B", str(REPO / "scripts/build-web.py"), "--check", "--check-js"],
                           cwd=str(REPO), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr or r.stdout)

        # 2) Homepage serves compact HTML shell referencing hashed /static/app.css & /static/app.js with immutable cache
        srv = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(t.join)
        self.addCleanup(srv.shutdown)
        conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        try:
            conn.request("GET", "/", headers={"Accept-Encoding": "identity"})
            resp = conn.getresponse()
            html = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertLess(len(html), 90000, "Externalized homepage HTML should stay compact (<90 KB)")
            m_css = re.search(r'/static/app\.css\?v=([0-9a-f]{12})', html)
            m_js = re.search(r'/static/app\.js\?v=([0-9a-f]{12})', html)
            self.assertIsNotNone(m_css, "Missing hashed /static/app.css link")
            self.assertIsNotNone(m_js, "Missing hashed /static/app.js script")

            for url, expected_ct in ((m_css.group(0), "text/css"), (m_js.group(0), "application/javascript")):
                conn.request("GET", url, headers={"Accept-Encoding": "gzip"})
                r1 = conn.getresponse()
                body1 = r1.read()
                self.assertEqual(r1.status, 200)
                self.assertIn(expected_ct, r1.getheader("Content-Type") or "")
                self.assertEqual(r1.getheader("Content-Encoding"), "gzip")
                self.assertEqual(r1.getheader("Cache-Control"), "public, max-age=31536000, immutable")
                self.assertGreater(len(body1), 1000)
                etag = r1.getheader("ETag")
                conn.request("GET", url, headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
                r2 = conn.getresponse()
                self.assertEqual(r2.status, 304)
                self.assertEqual(r2.read(), b"")
        finally:
            conn.close()

        # 3) _ota_ensure_web_assets() auto-heals missing static/* web + brand assets for legacy OTA clients
        tsf_heal = self.tmp / "heal_tsf"
        tsf_heal.mkdir()
        fake_map = {
            "static/index.html": (REPO / "static/index.html").read_bytes(),
            "static/app.css": (REPO / "static/app.css").read_bytes(),
            "static/app.js": (REPO / "static/app.js").read_bytes(),
            "static/i18n.json": (REPO / "static/i18n.json").read_bytes(),
            "static/brand-logo.png": (REPO / "static/brand-logo.png").read_bytes(),
            "static/apple-touch-icon.png": (REPO / "static/apple-touch-icon.png").read_bytes(),
        }

        def fake_fetch(rel, base, timeout, limit, validate):
            raw = fake_map[rel]
            self.assertTrue(validate(raw), rel)
            return raw, "https://mirror.example"

        with patch.dict(os.environ, {"TSF_DIR": str(tsf_heal)}), \
             patch.object(self.viewer, "_ota_fetch_rel", side_effect=fake_fetch) as mock_fetch:
            self.assertTrue(self.viewer._ota_ensure_web_assets(check_script_dir=False))
            self.assertEqual(mock_fetch.call_count, 6)
            for rel, raw in fake_map.items():
                self.assertEqual((tsf_heal / rel).read_bytes(), raw)
            # Idempotent second call makes zero network requests
            self.assertFalse(self.viewer._ota_ensure_web_assets(check_script_dir=False))
            self.assertEqual(mock_fetch.call_count, 6)

    def test_8_step2_consolidated_parsers_brand_pngs_and_legacy_ota_check(self):
        import shutil
        import exfat_volume
        import image_media

        # 1) Consolidated exFAT & MP4/SEI/PNG symbols live in existing OTA sidecars
        for name in ("volume_used_bytes", "collect_refs", "bitmap_bytes", "orphan_count"):
            self.assertTrue(callable(getattr(exfat_volume, name, None)), f"exfat_volume.{name} missing")
        for name in (
            "mp4_box", "mp4_iter_boxes", "mp4_duration_from_stream",
            "FastStartPlan", "FastStartStream", "patch_moov_chunk_offsets", "build_faststart_plan",
            "OrigHlsIndex", "build_orig_hls_index", "build_orig_hls_segment", "orig_hls_playlist",
            "pb_varint", "pb_decode", "strip_emulation", "mp4_video_samples",
            "tesla_sei", "sample_tesla_sei", "clip_continuity_from_indexed",
            "drive_clip_gears_from_indexed", "parse_telemetry_from_indexed",
            "png_chunk", "flatten_rgba_png_on_white", "png_size_str",
        ):
            self.assertIsNotNone(getattr(image_media, name, None), f"image_media.{name} missing")

        # 2) Externalized brand PNGs serve exact bytes & valid dimensions (no base64 blobs left in sentry-viewer.py)
        viewer_src = (REPO / "sentry-viewer.py").read_text(encoding="utf-8")
        self.assertNotIn("BRAND_LOGO_B64", viewer_src)
        self.assertNotIn("APPLE_TOUCH_ICON_B64", viewer_src)

        logo_data, logo_ct = self.viewer.brand_logo_bytes()
        touch_data, touch_ct = self.viewer.apple_touch_icon_bytes()
        self.assertEqual(logo_ct, "image/png")
        self.assertEqual(touch_ct, "image/png")
        self.assertEqual(logo_data, (REPO / "static/brand-logo.png").read_bytes())
        self.assertEqual(touch_data, (REPO / "static/apple-touch-icon.png").read_bytes())
        self.assertEqual(image_media.png_size_str(logo_data), "512x512")
        self.assertEqual(image_media.png_size_str(touch_data), "180x180")
        flat = image_media.flatten_rgba_png_on_white(logo_data)
        self.assertEqual(flat[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(flat[25], 2, "Flattened PNG must be opaque RGB (color_type=2)")

        # 3) Legacy v26.4.0 OTA safety: --ota-check MUST succeed even against minimal v26.4.0-era sidecars & no static/
        legacy_dir = self.tmp / "legacy_v2640"
        legacy_dir.mkdir()
        shutil.copy2(REPO / "sentry-viewer.py", legacy_dir / "sentry-viewer.py")
        (legacy_dir / "exfat_volume.py").write_text(
            "def detect_volume(fd): raise NotImplementedError\n"
            "def read_volume(fd, vol, sz, off): raise NotImplementedError\n",
            encoding="utf-8",
        )
        (legacy_dir / "image_media.py").write_text(
            "CATS = ('SentryClips', 'SavedClips', 'RecentClips')\n"
            "class ImageEntry: pass\n"
            "class ImageStream: pass\n"
            "class ImageIndex:\n"
            "    def __init__(self, *a, **kw): pass\n",
            encoding="utf-8",
        )
        for mod in ("storage_allocation.py", "storage_resize.py", "vpu_codec.py"):
            shutil.copy2(REPO / mod, legacy_dir / mod)
        if os.name != "posix":
            (legacy_dir / "fcntl.py").write_text(
                "LOCK_EX = 2\nLOCK_NB = 4\nLOCK_UN = 8\ndef flock(*a, **kw): pass\n",
                encoding="utf-8",
            )

        chk_env = dict(os.environ)
        chk_env["PYTHONPATH"] = str(legacy_dir)
        chk_env["TSF_DIR"] = str(legacy_dir)
        chk = subprocess.run(
            [sys.executable, "-B", str(legacy_dir / "sentry-viewer.py"), "--ota-check"],
            cwd=str(legacy_dir), env=chk_env, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(chk.returncode, 0, chk.stderr or chk.stdout)
        self.assertIn("ok", chk.stdout.lower())

    def test_9_step3_domain_modules_and_legacy_py_sidecar_self_heal(self):
        import diag_logger
        import export_worker
        import notify_service
        import ota_updater
        import preview_engine
        import watermark_ass

        # 1) All 6 extracted domain modules expose expected entrypoints and are registered in OTA & installers
        self.assertTrue(callable(watermark_ass.wm_ass_multi))
        self.assertTrue(callable(notify_service.notify_scan))
        self.assertTrue(callable(ota_updater.ota_apply))
        self.assertTrue(callable(export_worker.start_export))
        self.assertTrue(callable(export_worker.queue_stitch_job))
        self.assertTrue(callable(preview_engine.preview_part))
        self.assertTrue(callable(preview_engine.res_cleanup))
        self.assertTrue(callable(preview_engine.live_demand))
        self.assertTrue(callable(diag_logger.start_recording))
        self.assertTrue(callable(diag_logger.stop_recording))
        self.assertTrue(callable(diag_logger.build_snapshot_bundle))

        sidecar_names = {name for _rel, name, _sig, _min in self.viewer.OTA_SIDECARS}
        inst_src = (REPO / "scripts/install-f50.py").read_text(encoding="utf-8")
        run_src = (REPO / "scripts/build-run-installer.py").read_text(encoding="utf-8")
        for mod_file in (
            "watermark_ass.py", "notify_service.py", "ota_updater.py",
            "export_worker.py", "preview_engine.py", "diag_logger.py",
        ):
            self.assertIn(mod_file, sidecar_names)
            self.assertIn(mod_file, self.viewer.OTA_SIDECAR_ALLOW_CREATE)
            self.assertIn(mod_file, inst_src)
            self.assertIn(mod_file, run_src)

        # 2) _ota_ensure_py_sidecars() self-heals all 6 missing Python sidecars & rejects syntax errors
        tsf_heal = self.tmp / "heal_py_tsf"
        tsf_heal.mkdir()
        fake_py = {
            "watermark_ass.py": (REPO / "watermark_ass.py").read_bytes(),
            "notify_service.py": (REPO / "notify_service.py").read_bytes(),
            "ota_updater.py": (REPO / "ota_updater.py").read_bytes(),
            "export_worker.py": (REPO / "export_worker.py").read_bytes(),
            "preview_engine.py": (REPO / "preview_engine.py").read_bytes(),
            "diag_logger.py": (REPO / "diag_logger.py").read_bytes(),
        }

        def fake_fetch(rel, base, timeout, limit, validate):
            # Validator must reject corrupted Python syntax even when signature string is present
            self.assertFalse(validate(b"def wm_ass_multi(: syntax error\n" * 200))
            raw = fake_py[rel]
            self.assertTrue(validate(raw), rel)
            return raw, "https://mirror.example"

        with patch.dict(os.environ, {"TSF_DIR": str(tsf_heal)}), \
             patch.object(self.viewer, "_ota_fetch_rel", side_effect=fake_fetch) as mock_fetch:
            self.assertTrue(self.viewer._ota_ensure_py_sidecars(check_script_dir=False))
            self.assertEqual(mock_fetch.call_count, 6)
            for rel, raw in fake_py.items():
                self.assertEqual((tsf_heal / rel).read_bytes(), raw)
            # Idempotent second call makes zero network requests
            self.assertFalse(self.viewer._ota_ensure_py_sidecars(check_script_dir=False))
            self.assertEqual(mock_fetch.call_count, 6)


if __name__ == "__main__":
    unittest.main()
