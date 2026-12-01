"""Unit and HTTP tests for Virtual FastStart MP4 streaming and orig readyState=2 stall recovery."""
from http.client import HTTPConnection
import importlib.util
import io
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


def _box(typ, payload):
    return struct.pack(">I4s", 8 + len(payload), typ) + payload


def _make_moov_at_end_mp4(mdat_payload=b"ABCD" * 512, trailing_free=b""):
    """Build a valid synthetic MP4 with ftyp + free + mdat + moov (stco + co64), matching Tesla dashcam layout."""
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomavc1")
    free = _box(b"free", b"")
    mdat_start = len(ftyp) + len(free)
    mdat = _box(b"mdat", mdat_payload)
    # Two sample offsets inside mdat: mdat_start + 8 and mdat_start + 8 + 1024
    orig_off1 = mdat_start + 8
    orig_off2 = mdat_start + 8 + 1024
    stco = _box(b"stco", struct.pack(">4sIII", b"\x00\x00\x00\x00", 2, orig_off1, orig_off2))
    co64 = _box(b"co64", struct.pack(">4sIQ", b"\x00\x00\x00\x00", 1, orig_off2))
    stbl = _box(b"stbl", stco + co64)
    minf = _box(b"minf", stbl)
    mdia = _box(b"mdia", minf)
    trak = _box(b"trak", mdia)
    moov = _box(b"moov", trak)
    tail = _box(b"free", trailing_free) if trailing_free else b""
    return ftyp + free + mdat + moov + tail, mdat_start, len(moov), (orig_off1, orig_off2)


def _load_viewer(env):
    spec = importlib.util.spec_from_file_location("sentry_viewer_fs_test", REPO / "sentry-viewer.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, env), \
         patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
        spec.loader.exec_module(mod)
    return mod


class VirtualFastStartTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.archive = self.root / "archive"
        (self.archive / "SentryClips" / "2026-12-01_12-00-00").mkdir(parents=True)
        self.env = {
            "TSF_ARCHIVE": str(self.archive),
            "TSF_CACHE": str(self.root / "cache"),
            "TSF_SETTINGS": str(self.root / "settings.json"),
            "TSF_AUTH": str(self.root / "auth.conf"),
        }
        self.viewer = _load_viewer(self.env)
        self.viewer.AUTH_ON = False

    def tearDown(self):
        self.td.cleanup()

    def test_faststart_moves_moov_before_mdat_and_shifts_stco_and_co64(self):
        raw_mp4, mdat_start, moov_len, (off1, off2) = _make_moov_at_end_mp4(
            mdat_payload=bytes(range(256)) * 16,
            trailing_free=b"TAIL1234",
        )
        plan = self.viewer._build_faststart_plan(io.BytesIO(raw_mp4), len(raw_mp4))
        self.assertIsNotNone(plan)
        self.assertEqual(plan.total_size, len(raw_mp4))
        self.assertEqual(plan.moov_size, moov_len)

        # Read entire virtual file in small awkward chunks to verify seam crossing
        vs = self.viewer._FastStartStream(io.BytesIO(raw_mp4), plan)
        chunks = []
        while True:
            c = vs.read(113)
            if not c:
                break
            chunks.append(c)
        virt = b"".join(chunks)
        self.assertEqual(len(virt), len(raw_mp4))

        # Verify top-level box order is now ftyp -> free -> moov -> mdat -> free(tail)
        pos = 0
        boxes = []
        while pos + 8 <= len(virt):
            ln, typ = struct.unpack_from(">I4s", virt, pos)
            boxes.append((typ, pos, ln))
            pos += ln
        self.assertEqual([b[0] for b in boxes], [b"ftyp", b"free", b"moov", b"mdat", b"free"])
        moov_pos = boxes[2][1]
        mdat_pos = boxes[3][1]
        self.assertEqual(moov_pos, mdat_start)
        self.assertEqual(mdat_pos, mdat_start + moov_len)

        # Verify stco and co64 inside moved moov point to the EXACT same payload bytes in moved mdat
        moov_bytes = virt[moov_pos:moov_pos + moov_len]
        stco_idx = moov_bytes.index(b"stco")
        cnt, new_off1, new_off2 = struct.unpack_from(">III", moov_bytes, stco_idx + 8)
        self.assertEqual(cnt, 2)
        self.assertEqual(new_off1, off1 + moov_len)
        self.assertEqual(new_off2, off2 + moov_len)
        self.assertEqual(virt[new_off1:new_off1 + 32], raw_mp4[off1:off1 + 32])
        self.assertEqual(virt[new_off2:new_off2 + 32], raw_mp4[off2:off2 + 32])

        co64_idx = moov_bytes.index(b"co64")
        cnt64, new_off64 = struct.unpack_from(">IQ", moov_bytes, co64_idx + 8)
        self.assertEqual(cnt64, 1)
        self.assertEqual(new_off64, off2 + moov_len)

        # Verify random seeks across header/mdat/tail boundaries match sequential virtual bytes
        for s_off, s_len in [(0, 64), (mdat_start - 4, 32), (mdat_pos - 10, 40), (len(virt) - 20, 20)]:
            vs.seek(s_off)
            self.assertEqual(vs.read(s_len), virt[s_off:s_off + s_len])

    def test_already_faststart_and_fmp4_return_none(self):
        # moov before mdat -> already faststart
        ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isom")
        moov = _box(b"moov", _box(b"trak", b"\x00" * 32))
        mdat = _box(b"mdat", b"\x00" * 128)
        fast_mp4 = ftyp + moov + mdat
        self.assertIsNone(self.viewer._build_faststart_plan(io.BytesIO(fast_mp4), len(fast_mp4)))

        # fragmented MP4 with moof -> never rewritten
        fmp4 = ftyp + _box(b"mdat", b"\x00" * 64) + _box(b"moof", b"\x00" * 32) + moov
        self.assertIsNone(self.viewer._build_faststart_plan(io.BytesIO(fmp4), len(fmp4)))

    def test_http_media_route_serves_faststart_with_range_support(self):
        raw_mp4, mdat_start, moov_len, _ = _make_moov_at_end_mp4(mdat_payload=b"XYZ0" * 1024)
        clip = self.archive / "SentryClips" / "2026-12-01_12-00-00" / "2026-12-01_12-00-00-front.mp4"
        clip.write_bytes(raw_mp4)

        server = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        th.start()
        try:
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/media/SentryClips/2026-12-01_12-00-00/2026-12-01_12-00-00-front.mp4",
                         headers={"Range": f"bytes=0-{mdat_start + moov_len + 15}"})
            resp = conn.getresponse()
            body = resp.read()
            hdrs = dict(resp.getheaders())
            conn.close()
            self.assertEqual(resp.status, 206)
            self.assertEqual(hdrs.get("X-TSF-FastStart"), "1")
            self.assertEqual(hdrs.get("Content-Range"), f"bytes 0-{mdat_start + moov_len + 15}/{len(raw_mp4)}")
            # First box after ftyp+free is now moov, followed immediately by mdat!
            self.assertEqual(body[mdat_start + 4:mdat_start + 8], b"moov")
            self.assertEqual(body[mdat_start + moov_len + 4:mdat_start + moov_len + 8], b"mdat")
        finally:
            server.shutdown()
            server.server_close()
            th.join(timeout=3)

    def test_frontend_recover_native_stall_and_sync_overview_with_node(self):
        src = (REPO / "sentry-viewer.py").read_text(encoding="utf-8")

        def extract(name):
            start = src.index(f"function {name}(")
            end = src.index("\n}", start) + 2
            return src[start:end]

        js = "\n".join([
            "const assert = require('node:assert/strict');",
            "let wantedPlay = true, camSel = 'front', overviewPosition = null, clipOffset = 19.4;",
            "let nowMs = 1000;",
            "global.performance = { now: () => nowMs };",
            "const nudges = [], plays = [];",
            "function videoDuration(v) { return v.duration; }",
            "function setVideoTime(v, t) { nudges.push([v.dataset.cam, t]); v.currentTime = t; }",
            "function tryPlay(v, sync) { plays.push([v.dataset.cam, !!sync]); v.paused = false; }",
            "function activeVideos() { return global._vids; }",
            "function resetPlaybackClock() {}",
            "function bufferedPosition(_v, t) { return t; }",
            "function hasPreviewLead() { return true; }",
            extract("nativeBufferedLead"),
            extract("nativeBufferedToEnd"),
            extract("recoverNativeStall"),
            extract("holdOverview"),
            extract("syncOverview"),
            """
function mkBuf(ranges) {
  return { length: ranges.length, start: i => ranges[i][0], end: i => ranges[i][1] };
}
// 1. Single-cam Chrome DEMUXER_UNDERFLOW deadlock (rs=2 with 8s buffered ahead) -> nudges after 700ms!
const v1 = {
  dataset: { cam: 'front' }, currentTime: 19.4, duration: 60, readyState: 2,
  paused: false, ended: false, seeking: false, error: null,
  buffered: mkBuf([[12.3, 28.0]]), pause() { this.paused = true; }
};
assert.equal(recoverNativeStall(v1, 1000, false), false, 'first sight only arms timer');
assert.equal(recoverNativeStall(v1, 1500, false), false, 'before 700ms does not nudge');
assert.equal(recoverNativeStall(v1, 1750, false), true, 'after 700ms with >=2.2s buffered must nudge');
assert.equal(nudges.length, 1);
assert.ok(nudges[0][1] > 19.4 && nudges[0][1] < 19.41);
assert.equal(recoverNativeStall(v1, 2000, false), false, 'cooldown prevents thrashing');

// 2. 4-cam overview: front stuck at rs=2 while paused with 12s buffered -> syncOverview nudges front while holding, then resumes!
camSel = 'all'; overviewPosition = 19.4; nudges.length = 0; plays.length = 0; nowMs = 5000;
const vFront = {
  dataset: { cam: 'front' }, currentTime: 19.4, duration: 60, readyState: 2,
  paused: true, ended: false, seeking: false, error: null,
  buffered: mkBuf([[12.3, 32.0]]), pause() { this.paused = true; }
};
const vBack = {
  dataset: { cam: 'back' }, currentTime: 19.4, duration: 60, readyState: 3,
  paused: true, ended: false, seeking: false, error: null,
  buffered: mkBuf([[18.0, 26.0]]), pause() { this.paused = true; }
};
global._vids = [vFront, vBack];
assert.equal(syncOverview(global._vids), false, 'holds while front is rs=2');
nowMs = 5800;
assert.equal(syncOverview(global._vids), false, 'nudges front in-place while paused');
assert.equal(nudges.length, 1, 'front was nudged');
// Suppose Chrome lifts front.readyState to 3 after nudge:
vFront.readyState = 3;
nowMs = 5850;
assert.equal(syncOverview(global._vids), true, 'resumes all cameras once front lifts to rs=3');
assert.equal(overviewPosition, null);
assert.deepEqual(plays, [['front', true], ['back', true]]);
console.log('ORIG_STALL_RECOVERY_OK');
"""
        ])
        proc = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
        self.assertIn("ORIG_STALL_RECOVERY_OK", proc.stdout)

        # Dedicated test: holdOverview() during in-flight tryPlay() must NOT trigger showAutoplayFallback()!
        js_race = "\n".join([
            "const assert = require('node:assert/strict');",
            "let wantedPlay = true, camSel = 'all', overviewPosition = null, clipOffset = 20, curQ = 'orig';",
            "const PREVIEW_HD_RECOVERY_SECONDS = 2;",
            "let fallbackCalls = 0, resolvePlay;",
            "function showAutoplayFallback() { fallbackCalls++; }",
            "function isWeChatBrowser() { return false; }",
            "function hasPreviewLead() { return true; }",
            "function previewReadyToPlay() { return true; }",
            "function resetPlaybackClock() {}",
            "const vRace = {",
            "  dataset: { cam: 'front' }, currentTime: 20, duration: 60, readyState: 4,",
            "  paused: true, ended: false, seeking: false, error: null, isConnected: true,",
            "  parentElement: { querySelector: () => ({ hidden: false }) },",
            "  getAttribute: k => k === 'src' ? '/media/x.mp4' : null,",
            "  pause() { this.paused = true; },",
            "  play() { return new Promise(r => { resolvePlay = r; }); }",
            "};",
            "function activeVideos() { return [vRace]; }",
            extract("clearPlayWatch"),
            extract("holdOverview"),
            extract("tryPlay"),
            """
tryPlay(vRace, true);
assert.equal(vRace.dataset.playPending, '1');
// Mid-flight, holdOverview() pauses all overview cameras before play() resolves:
holdOverview();
assert.equal(vRace.dataset.playPending, undefined, 'holdOverview must clear playPending');
assert.equal(vRace._playWatch, null, 'holdOverview must cancel play watchdog timer');
// Now the stale play() promise resolves while vRace.paused === true:
resolvePlay();
setTimeout(() => {
  assert.equal(fallbackCalls, 0, 'stale play() after holdOverview() must never trigger showAutoplayFallback');
  console.log('HOLD_OVERVIEW_RACE_OK');
}, 50);
"""
        ])
        proc2 = subprocess.run(["node", "-e", js_race], capture_output=True, text=True, check=False)
        self.assertEqual(proc2.returncode, 0, proc2.stderr or proc2.stdout)
        self.assertIn("HOLD_OVERVIEW_RACE_OK", proc2.stdout)


if __name__ == "__main__":
    unittest.main()
