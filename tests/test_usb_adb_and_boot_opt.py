"""MU300 USB ADB 开关接口与开机提速脚本回归测试。"""
from http.client import HTTPConnection
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


class UsbAdbApiAndBootOptTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.archive = self.root / "archive"
        self.archive.mkdir(parents=True)
        self.gadget = self.root / "gadget"
        (self.gadget / "configs" / "c.1").mkdir(parents=True)
        (self.gadget / "UDC").write_text("25100000.dwc3\n", encoding="utf-8")
        self.f3 = self.gadget / "configs" / "c.1" / "f3"
        self.f3.write_text("adb", encoding="utf-8")

        self.mu_usb = self.root / "mu300-usb"
        self.mu_adbd = self.root / "mu300-adbd"
        self.mu_usb.write_text("#!/bin/sh\n", encoding="utf-8")
        self.mu_adbd.write_text("#!/bin/sh\n", encoding="utf-8")
        self.adb_conf = self.root / "adb"
        self.adb_auth = self.root / "adb_auth"

        env = dict(
            TSF_ARCHIVE=str(self.archive),
            TSF_CACHE=str(self.root / "cache"),
            TSF_AUTH_FILE=str(self.root / "auth.conf"),
            TSF_SETTINGS=str(self.root / "settings.json"),
            TSF_GADGET=str(self.gadget),
            TSF_GADGET_CONFIG="c.1",
            TSF_MU300_USB_BIN=str(self.mu_usb),
            TSF_MU300_ADBD_BIN=str(self.mu_adbd),
            TSF_MU300_ADB_CONF=str(self.adb_conf),
            TSF_MU300_ADB_AUTH_CONF=str(self.adb_auth),
        )
        self.enterContext(patch.dict(os.environ, env))
        spec = importlib.util.spec_from_file_location("adb_viewer", REPO / "sentry-viewer.py")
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

    def test_get_adb_status_defaults_on_and_open(self):
        with patch.object(self.viewer, "_udc", return_value="25100000.dwc3"):
            st, data = self.req("GET", "/api/system/adb")
        self.assertEqual(st, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["supported"])
        self.assertTrue(data["enabled"])
        self.assertTrue(data["active"])
        self.assertEqual(data["auth"], "open")

    def test_post_adb_off_and_on_updates_state_and_invokes_mu300_usb(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[-1] == "off":
                self.adb_conf.write_text("off\n", encoding="utf-8")
                if self.f3.exists():
                    self.f3.unlink()
            else:
                self.adb_conf.write_text("on\n", encoding="utf-8")
                self.f3.write_text("adb", encoding="utf-8")
            return types.SimpleNamespace(returncode=0, stdout="ok", stderr="")

        with patch.object(self.viewer, "_udc", return_value="25100000.dwc3"), \
             patch.object(self.viewer, "_acquire_usb_flock", return_value=True), \
             patch.object(self.viewer, "_release_usb_flock"), \
             patch.object(self.viewer.subprocess, "run", side_effect=fake_run):
            st, data = self.req("POST", "/api/system/adb", {"enabled": False})
            self.assertEqual(st, 200)
            self.assertTrue(data["ok"])
            self.assertFalse(data["enabled"])
            self.assertFalse(data["active"])

            st2, data2 = self.req("POST", "/api/system/adb", {"enabled": True})
            self.assertEqual(st2, 200)
            self.assertTrue(data2["ok"])
            self.assertTrue(data2["enabled"])
            self.assertTrue(data2["active"])
        self.assertEqual(calls, [[str(self.mu_usb), "adb", "off"], [str(self.mu_usb), "adb", "on"]])

    def test_post_adb_refused_when_usb_manage_attached(self):
        self.viewer.usb_attached = True
        try:
            with patch.object(self.viewer, "_udc", return_value="25100000.dwc3"):
                st, data = self.req("POST", "/api/system/adb", {"enabled": False})
            self.assertEqual(st, 409)
            self.assertFalse(data["ok"])
            self.assertIn("U 盘管理", data["msg"])
        finally:
            self.viewer.usb_attached = False

    def test_boot_scripts_lf_and_fast_paths(self):
        gadget_raw = (REPO / "scripts" / "tesla-gadget.sh").read_bytes()
        self.assertNotIn(b"\r\n", gadget_raw)
        gadget_txt = gadget_raw.decode("utf-8")
        self.assertIn("_usleep 300000", gadget_txt)
        self.assertIn('_usleep 200000', gadget_txt)
        self.assertIn('BIND FAILED, rolling back', gadget_txt)
        self.assertIn('mount -t configfs configfs /sys/kernel/config', gadget_txt)

        mount_raw = (REPO / "openwrt" / "init.d" / "tsf-mount").read_bytes()
        self.assertNotIn(b"\r\n", mount_raw)
        mount_txt = mount_raw.decode("utf-8")
        self.assertIn("/dev/mmcblk1p1", mount_txt)
        self.assertIn('blkid -U "$UUID"', mount_txt)
        self.assertLess(mount_txt.index("/dev/mmcblk1p1"), mount_txt.index('blkid -U "$UUID"'))
        self.assertIn('mount -t configfs configfs /sys/kernel/config', mount_txt)

        tg_raw = (REPO / "openwrt" / "init.d" / "tesla-gadget").read_bytes()
        self.assertNotIn(b"\r\n", tg_raw)
        self.assertIn('mount -t configfs configfs /sys/kernel/config', tg_raw.decode("utf-8"))

    def test_adb_toggle_recovers_after_usb_network_disconnect(self):
        if subprocess.run(["node", "-v"], capture_output=True).returncode != 0:
            self.skipTest("node not available")
        js = (REPO / "web" / "js" / "70-notify-codec-adb.js").read_text(encoding="utf-8")
        idx = js.index("/* ---------- USB ADB")
        snippet = js[idx:]
        harness = r"""
const vm = require('vm');
const elems = {};
for (const id of ['adb-toggle','adb-badge','adb-runtime','adb-warn','adb-msg','adb-refresh']) {
  elems[id] = { id, checked: true, disabled: false, textContent: '', style: {} };
}
let calls = 0;
let confirmOpts = null;
const toasts = [];
const sandbox = {
  document: { getElementById: id => elems[id] || null },
  uiConfirm: async (opts) => { confirmOpts = opts; return true; },
  toast: m => toasts.push(m),
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  Date,
  Promise,
  AbortController,
  fetch: async (url, opt) => {
    calls++;
    if (opt && opt.method === 'POST') throw new TypeError('Failed to fetch');
    if (calls === 2) throw new TypeError('Failed to fetch');
    return { ok: true, json: async () => ({ supported: true, enabled: false, active: false, udc_state: 'configured', usb_busy: false }) };
  },
};
vm.createContext(sandbox);
vm.runInContext(SNIPPET, sandbox);
(async () => {
  await sandbox.adbToggle(false);
  if (!confirmOpts || confirmOpts.danger !== true || !String(confirmOpts.checkText || '').includes('掉盘')) {
    throw new Error('missing danger/checkText double confirmation: ' + JSON.stringify(confirmOpts));
  }
  if (elems['adb-toggle'].checked !== false) throw new Error('checkbox should stay false');
  if (!elems['adb-msg'].textContent.includes('已关闭 USB ADB')) throw new Error('unexpected msg: ' + elems['adb-msg'].textContent);
  if (!toasts.some(t => t.includes('USB ADB 已关闭'))) throw new Error('unexpected toasts: ' + JSON.stringify(toasts));
  console.log('ADB_RECONNECT_JS_OK');
})().catch(err => { console.error(err); process.exit(1); });
""".replace("SNIPPET", json.dumps(snippet))
        res = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=10)
        self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
        self.assertIn("ADB_RECONNECT_JS_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
