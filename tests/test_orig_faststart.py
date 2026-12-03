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


def _make_slicable_mp4(codec=b"avc1", n_frames=108, gop=18, fps=36, timescale=10000, moov_at_end=True, with_ctts=False, first_sync=1):
    """Build a complete synthetic MP4 with full video track tables suitable for _build_orig_hls_index."""
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomavc1")
    frame_payloads = [
        (b"\x00\x00\x00\x08" + struct.pack(">II", i, 0xA5A50000 | i) + bytes([i % 251]) * (120 + (i % 17) * 8))
        for i in range(n_frames)
    ]
    mdat_body = b"".join(frame_payloads)
    mdat = _box(b"mdat", mdat_body)

    cfg_type = b"avcC" if codec in (b"avc1", b"avc3") else b"hvcC"
    cfg_payload = b"\x01\x4d\x40\x28\xff\xe1\x00\x04\x67\x4d\x40\x28\x01\x00\x04\x68\xee\x3c\x80"
    cfg_box = _box(cfg_type, cfg_payload)
    # 78-byte VisualSampleEntry fields + config box
    vse_fields = (
        b"\x00" * 6 + struct.pack(">H", 1) + b"\x00" * 16
        + struct.pack(">HHII", 1280, 960, 0x00480000, 0x00480000)
        + b"\x00" * 4 + struct.pack(">H", 1) + b"\x00" * 32 + struct.pack(">HH", 0x0018, 0xFFFF)
    )
    assert len(vse_fields) == 78
    stsd = _box(b"stsd", struct.pack(">II", 0, 1) + _box(codec, vse_fields + cfg_box))
    delta = int(round(timescale / fps))
    stts = _box(b"stts", struct.pack(">IIII", 0, 1, n_frames, delta))
    ctts_box = b""
    if with_ctts:
        entries = b"".join(struct.pack(">Ii", 1, (delta if i % 2 == 0 else -delta)) for i in range(n_frames))
        ctts_box = _box(b"ctts", struct.pack(">II", 0x01000000, n_frames) + entries)
    stsz = _box(b"stsz", struct.pack(">III", 0, 0, n_frames) + struct.pack(f">{n_frames}I", *[len(p) for p in frame_payloads]))
    stsc = _box(b"stsc", struct.pack(">IIIII", 0, 1, 1, n_frames, 1))
    sync_1based = list(range(first_sync, n_frames + 1, gop))
    stss = _box(b"stss", struct.pack(">II", 0, len(sync_1based)) + struct.pack(f">{len(sync_1based)}I", *sync_1based))

    def _build_moov(mdat_data_offset):
        stco = _box(b"stco", struct.pack(">III", 0, 1, mdat_data_offset))
        stbl = _box(b"stbl", stsd + stts + ctts_box + stss + stsc + stsz + stco)
        minf = _box(b"minf", stbl)
        hdlr = _box(b"hdlr", struct.pack(">II4s12s", 0, 0, b"vide", b"\x00" * 12) + b"Video\x00")
        mdhd = _box(b"mdhd", struct.pack(">IIIIIHH", 0, 0, 0, timescale, n_frames * delta, 0x55C4, 0))
        mdia = _box(b"mdia", mdhd + hdlr + minf)
        matrix = struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)
        tkhd = _box(
            b"tkhd",
            struct.pack(">IIIIII8sHHHH", 3, 0, 0, 1, 0, n_frames * delta, b"\x00" * 8, 0, 0, 0, 0)
            + matrix + struct.pack(">II", 1280 << 16, 960 << 16),
        )
        trak = _box(b"trak", tkhd + mdia)
        return _box(b"moov", trak)

    if moov_at_end:
        moov = _build_moov(len(ftyp) + 8)
        raw = ftyp + mdat + moov
    else:
        dummy_moov = _build_moov(0)
        moov = _build_moov(len(ftyp) + len(dummy_moov) + 8)
        raw = ftyp + moov + mdat
    return raw, frame_payloads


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
            self.assertTrue(hdrs.get("ETag", "").startswith('"m-'))
            self.assertTrue(bool(hdrs.get("Last-Modified")))
            # First box after ftyp+free is now moov, followed immediately by mdat!
            self.assertEqual(body[mdat_start + 4:mdat_start + 8], b"moov")
            self.assertEqual(body[mdat_start + moov_len + 4:mdat_start + moov_len + 8], b"mdat")

            etag = hdrs["ETag"]
            last_mod = hdrs["Last-Modified"]
            media_url = "/media/SentryClips/2026-12-01_12-00-00/2026-12-01_12-00-00-front.mp4"

            # 1) If-None-Match (without Range) returns 304 Not Modified on Keep-Alive socket
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", media_url, headers={"If-None-Match": etag})
            r304 = conn.getresponse()
            self.assertEqual(r304.status, 304)
            self.assertEqual(r304.read(), b"")
            self.assertEqual(r304.getheader("ETag"), etag)

            # 2) Matching If-Range serves 206; mismatched If-Range falls back to full 200
            conn.request("GET", media_url, headers={"Range": "bytes=0-15", "If-Range": etag})
            r206 = conn.getresponse()
            self.assertEqual(r206.status, 206)
            self.assertEqual(len(r206.read()), 16)

            conn.request("GET", media_url, headers={"Range": "bytes=0-15", "If-Range": last_mod})
            r206_dt = conn.getresponse()
            self.assertEqual(r206_dt.status, 206)
            self.assertEqual(len(r206_dt.read()), 16)

            conn.request("GET", media_url, headers={"Range": "bytes=0-15", "If-Range": '"m-stale"'})
            r200 = conn.getresponse()
            self.assertEqual(r200.status, 200)
            self.assertEqual(len(r200.read()), len(raw_mp4))
            conn.close()

            # 3) /media/ serves Virtual FastStart uniformly (iOS orig uses /api/orig-hls/ directly)
            chrome_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0"
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", media_url, headers={"Range": f"bytes=0-{len(raw_mp4) - 1}", "User-Agent": chrome_ua})
            rc = conn.getresponse()
            rc_body = rc.read()
            self.assertEqual(rc.status, 206)
            self.assertEqual(rc.getheader("X-TSF-FastStart"), "1")
            self.assertEqual(rc.getheader("ETag"), etag)
            self.assertEqual(rc_body[mdat_start + 4:mdat_start + 8], b"moov")
            conn.close()

            # 4) /api/timeline?gaps=1 returns 202 immediately when MEDIA_ACTIVE >= 3 or USER_TRANS >= 2
            prev_active = self.viewer.MEDIA_ACTIVE[0]
            prev_trans = self.viewer.USER_TRANS[0]
            self.viewer.MEDIA_ACTIVE[0] = 4
            try:
                conn = HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/timeline?cat=SentryClips&event=2026-12-01_12-00-00&gaps=1")
                rg = conn.getresponse()
                body_g = rg.read()
                self.assertEqual(rg.status, 202)
                self.assertIn(b"pending", body_g)

                self.viewer.MEDIA_ACTIVE[0] = 0
                self.viewer.USER_TRANS[0] = 2
                conn.request("GET", "/api/timeline?cat=SentryClips&event=2026-12-01_12-00-00&gaps=1")
                rg2 = conn.getresponse()
                body_g2 = rg2.read()
                conn.close()
                self.assertEqual(rg2.status, 202)
                self.assertIn(b"pending", body_g2)
            finally:
                self.viewer.MEDIA_ACTIVE[0] = prev_active
                self.viewer.USER_TRANS[0] = prev_trans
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

        # Dedicated test: IS_IOS disables Chromium +5ms nudge and strictly requires readyState>=3 (pre-VPU 54ca5a3 behavior)
        js_ios = "\n".join([
            "const assert = require('node:assert/strict');",
            "const IS_IOS = true;",
            "let wantedPlay = true, camSel = 'all', overviewPosition = null, clipOffset = 35.0, curQ = 'orig';",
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
const vA = {
  dataset: { cam: 'front' }, currentTime: 35.0, duration: 60, readyState: 2,
  paused: true, ended: false, seeking: false, error: null, _nativeFresh: true,
  buffered: mkBuf([[34.5, 37.2]]), pause() { this.paused = true; }
};
const vB = {
  dataset: { cam: 'back' }, currentTime: 35.0, duration: 60, readyState: 3,
  paused: true, ended: false, seeking: false, error: null,
  buffered: mkBuf([[34.8, 42.0]]), pause() { this.paused = true; }
};
// 1) recoverNativeStall must NEVER nudge on iOS
assert.equal(recoverNativeStall(vA, 1000, true), false);
assert.equal(recoverNativeStall(vA, 3000, true), false);
assert.equal(nudges.length, 0);

// 2) syncOverview on iOS holds when readyState===2 (prevents premature play -> onwaiting -> rewind bounce loop!)
global._vids = [vA, vB];
overviewPosition = 35.0;
assert.equal(syncOverview(global._vids), false, 'iOS must hold until readyState>=3 even if _nativeFresh/lead>0.8');
assert.equal(nudges.length, 0, 'iOS syncOverview must never apply Chromium +5ms nudge');
assert.equal(plays.length, 0);

// 3) Once readyState reaches 3, resumes cleanly without any +5ms nudge
vA.readyState = 3;
assert.equal(syncOverview(global._vids), true);
assert.equal(nudges.length, 0);
assert.deepEqual(plays, [['front', true], ['back', true]]);
console.log('IOS_ORIG_SYNC_OK');
"""
        ])
        proc3 = subprocess.run(["node", "-e", js_ios], capture_output=True, text=True, check=False)
        self.assertEqual(proc3.returncode, 0, proc3.stderr or proc3.stdout)
        self.assertIn("IOS_ORIG_SYNC_OK", proc3.stdout)

    def test_orig_hls_slicer_unit_avc_hevc_ctts_and_http_routes(self):
        # 1) H.264 moov-at-tail (Tesla HW3 style): 108 frames @ 36fps = 3.0s, GOP=18 (0.5s) -> 2 segments of 1.5s
        raw_avc, frames_avc = _make_slicable_mp4(codec=b"avc1", n_frames=108, gop=18, fps=36, moov_at_end=True)
        idx = self.viewer._build_orig_hls_index(io.BytesIO(raw_avc), len(raw_avc), "rev_avc")
        self.assertIsNotNone(idx)
        self.assertEqual(idx.codec, "avc1.4d4028")
        self.assertEqual(len(idx.segments), 2)
        self.assertEqual(idx.segments[0][:2], (0, 54))
        self.assertEqual(idx.segments[1][:2], (54, 108))
        self.assertEqual(idx.segments[0][2], 0)
        self.assertEqual(idx.segments[1][2], idx.segments[0][3])
        self.assertIn(b"mvex", idx.init_bytes)
        self.assertIn(b"trex", idx.init_bytes)
        self.assertIn(b"avcC", idx.init_bytes)

        # Verify bit-exact sample reconstruction + exact trun data_offset for every segment
        rebuilt_frames = []
        for seg_i, (s0, s1, exp_dts, _dur) in enumerate(idx.segments):
            seg = self.viewer._build_orig_hls_segment(io.BytesIO(raw_avc), idx, seg_i)
            top = list(self.viewer._mp4_iter_boxes(seg, 0, len(seg)))
            self.assertEqual([t[0] for t in top], [b"styp", b"moof", b"mdat"])
            moof_bs, moof_be, moof_start, _ = top[1][1:]
            mdat_bs, mdat_be = top[2][1], top[2][2]
            moof_children = {t: (bs, be) for t, bs, be, _, _ in self.viewer._mp4_iter_boxes(seg, moof_bs, moof_be)}
            self.assertIn(b"mfhd", moof_children)
            self.assertIn(b"traf", moof_children)
            traf_children = {t: (bs, be) for t, bs, be, _, _ in self.viewer._mp4_iter_boxes(seg, *moof_children[b"traf"])}
            tfdt_bs, _ = traf_children[b"tfdt"]
            tfdt_ver_flags, base_dts = struct.unpack_from(">IQ", seg, tfdt_bs)
            self.assertEqual(tfdt_ver_flags >> 24, 1)
            self.assertEqual(base_dts, exp_dts)
            trun_bs, _ = traf_children[b"trun"]
            _vf, cnt, data_off = struct.unpack_from(">IIi", seg, trun_bs)
            self.assertEqual(cnt, s1 - s0)
            self.assertEqual(moof_start + data_off, mdat_bs)
            cur = mdat_bs
            for j in range(cnt):
                _d, sz, sflags = struct.unpack_from(">III", seg, trun_bs + 12 + j * 12)
                if j == 0:
                    self.assertEqual(sflags, 0x02000000)  # segment starts on IDR keyframe
                rebuilt_frames.append(seg[cur:cur + sz])
                cur += sz
            self.assertEqual(cur, mdat_be)
        self.assertEqual(rebuilt_frames, frames_avc)

        # 2) H.265 hev1 + signed ctts -> rewritten to hvc1 (iOS compatible) + trun version 1 signed CTO
        raw_hevc, frames_hevc = _make_slicable_mp4(
            codec=b"hev1", n_frames=54, gop=18, fps=36, moov_at_end=False, with_ctts=True
        )
        idx_h = self.viewer._build_orig_hls_index(io.BytesIO(raw_hevc), len(raw_hevc), "rev_hevc")
        self.assertIsNotNone(idx_h)
        self.assertEqual(idx_h.codec, "hvc1")
        self.assertIn(b"hvc1", idx_h.init_bytes)
        self.assertNotIn(b"hev1", idx_h.init_bytes)
        seg_h = self.viewer._build_orig_hls_segment(io.BytesIO(raw_hevc), idx_h, 0)
        self.assertIn(b"trun", seg_h)
        self.assertIn(frames_hevc[0], seg_h)
        self.assertIn(frames_hevc[-1], seg_h)

        # 2b) Mid-GOP TeslaCam clip (stss[0]=18, 17 leading orphan P-frames ~0.47s before first IDR):
        #     must slice cleanly (NOT 415!), starting Seg 0 at sample 17 with tfdt=0 while preserving
        #     exact total duration and exact wall-clock sync for all subsequent frames/segments!
        raw_mid, frames_mid = _make_slicable_mp4(codec=b"avc1", n_frames=108, gop=18, fps=36, timescale=36000, first_sync=18)
        idx_mid = self.viewer._build_orig_hls_index(io.BytesIO(raw_mid), len(raw_mid), "rev_mid")
        self.assertIsNotNone(idx_mid)
        self.assertEqual(idx_mid.segments[0][0], 17)
        self.assertEqual(idx_mid.segments[0][2], 0)
        self.assertEqual(idx_mid.total_ticks, 108 * 1000)
        self.assertEqual(idx_mid.durs[17], 18 * 1000)  # 17 orphan P-frames + IDR frame 17
        seg_mid0 = self.viewer._build_orig_hls_segment(io.BytesIO(raw_mid), idx_mid, 0)
        self.assertNotIn(frames_mid[0], seg_mid0)
        self.assertIn(frames_mid[17], seg_mid0)
        # Excessive leading gap (>5s before first IDR) is still rejected as unslicable (415)
        raw_late, _ = _make_slicable_mp4(codec=b"avc1", n_frames=216, gop=18, fps=36, timescale=36000, first_sync=200)
        self.assertIsNone(self.viewer._build_orig_hls_index(io.BytesIO(raw_late), len(raw_late), "rev_late"))

        # 3) HTTP end-to-end test: index.m3u8, init.mp4 (+ 304 + 206), part.m4s (+ 304 + 206 + 404), and 415 fallback
        ev_dir = self.archive / "SentryClips" / "2026-12-01_12-00-00"
        good_clip = ev_dir / "2026-12-01_12-00-00-front.mp4"
        good_clip.write_bytes(raw_avc)
        bad_clip = ev_dir / "2026-12-01_12-00-00-back.mp4"
        bad_raw, _, _, _ = _make_moov_at_end_mp4()  # stub moov lacking stsd/stsz -> unslicable -> 415
        bad_clip.write_bytes(bad_raw)

        server = self.viewer.BoundedServer(("127.0.0.1", 0), self.viewer.Handler)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        th.start()
        try:
            good_u = "/media/SentryClips/2026-12-01_12-00-00/2026-12-01_12-00-00-front.mp4"
            bad_u = "/media/SentryClips/2026-12-01_12-00-00/2026-12-01_12-00-00-back.mp4"
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", f"/api/orig-hls/index.m3u8?file={good_u}&at=1.6&watch=w1")
            rm = conn.getresponse()
            m3u8 = rm.read().decode("utf-8")
            self.assertEqual(rm.status, 200)
            self.assertEqual(rm.getheader("X-TSF-Orig-HLS"), "1")
            self.assertIn("#EXT-X-VERSION:7", m3u8)
            self.assertIn("#EXT-X-START:TIME-OFFSET=1.6000,PRECISE=YES", m3u8)
            self.assertIn('#EXT-X-MAP:URI="init.mp4?', m3u8)
            self.assertIn("&seg=0", m3u8)
            self.assertIn("&seg=1", m3u8)

            init_match = re.search(r'URI="(init\.mp4[^"]+)"', m3u8)
            self.assertIsNotNone(init_match)
            conn.request("GET", "/api/orig-hls/" + init_match.group(1))
            ri = conn.getresponse()
            init_data = ri.read()
            init_etag = ri.getheader("ETag")
            self.assertEqual(ri.status, 200)
            self.assertEqual(init_data, idx.init_bytes)

            conn.request("GET", "/api/orig-hls/" + init_match.group(1), headers={"If-None-Match": init_etag})
            ri304 = conn.getresponse()
            self.assertEqual(ri304.status, 304)
            self.assertEqual(ri304.read(), b"")

            seg_match = re.search(r"(part\.m4s\?[^\n]+&seg=1)", m3u8)
            self.assertIsNotNone(seg_match)
            conn.request("GET", "/api/orig-hls/" + seg_match.group(1))
            rs = conn.getresponse()
            seg_data = rs.read()
            seg_etag = rs.getheader("ETag")
            self.assertEqual(rs.status, 200)
            self.assertEqual(rs.getheader("X-TSF-Orig-HLS"), "1")
            self.assertIn(frames_avc[54], seg_data)
            self.assertIn(frames_avc[-1], seg_data)

            conn.request("GET", "/api/orig-hls/" + seg_match.group(1), headers={"Range": "bytes=0-31"})
            rs206 = conn.getresponse()
            self.assertEqual(rs206.status, 206)
            self.assertEqual(rs206.read(), seg_data[:32])

            conn.request("GET", "/api/orig-hls/" + seg_match.group(1), headers={"If-None-Match": seg_etag})
            rs304 = conn.getresponse()
            self.assertEqual(rs304.status, 304)
            self.assertEqual(rs304.read(), b"")

            conn.request("GET", f"/api/orig-hls/part.m4s?file={good_u}&seg=99")
            r404 = conn.getresponse()
            r404.read()
            self.assertEqual(r404.status, 404)

            conn.request("GET", f"/api/orig-hls/index.m3u8?file={bad_u}")
            r415 = conn.getresponse()
            r415.read()
            self.assertEqual(r415.status, 415)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            th.join(timeout=3)

    def test_frontend_orig_hls_stream_ios_and_fallback_with_node(self):
        src = (REPO / "sentry-viewer.py").read_text(encoding="utf-8")
        start = src.index("function origHlsStream(")
        end = src.index("\n}", start) + 2
        fn_src = src[start:end]

        js = "\n".join([
            "const assert = require('node:assert/strict');",
            "const watchId = 'w99', PREVIEW_START_SECONDS = 0.55;",
            "let seekGen = 3, camSel = 'all', wantedPlay = true, baseRate = 1;",
            "let syncCalls = 0, tryPlayCalls = 0, bufUpdates = 0, failCalls = 0;",
            "function updateBufferedTimeline() { bufUpdates++; }",
            "function syncOverview() { syncCalls++; }",
            "function activeVideos() { return [v]; }",
            "function tryPlay() { tryPlayCalls++; }",
            "function hasPreviewLead() { return true; }",
            "function videoDuration() { return 60; }",
            "function setVideoTime(el, t) { el.currentTime = t; }",
            "function maybeRevealOverview() {}",
            "const hlsInstances = [];",
            "class FakeHls {",
            "  static isSupported() { return true; }",
            "  static Events = { FRAG_BUFFERED: 'fragBuffered', ERROR: 'error' };",
            "  static ErrorTypes = { NETWORK_ERROR: 'net', MEDIA_ERROR: 'media' };",
            "  constructor(cfg) { this.cfg = cfg; this.handlers = {}; this.destroyed = false; hlsInstances.push(this); }",
            "  on(ev, fn) { this.handlers[ev] = fn; }",
            "  loadSource(url) { this.loadedUrl = url; }",
            "  attachMedia(el) { this.media = el; }",
            "  destroy() { this.destroyed = true; }",
            "  startLoad() { this.restarted = (this.restarted || 0) + 1; }",
            "  recoverMediaError() { this.recovered = (this.recovered || 0) + 1; }",
            "}",
            "global.window = { Hls: FakeHls, ManagedMediaSource: function() {} };",
            fn_src,
            """
function mkVideo() {
  const listeners = {};
  const statusEl = { hidden: false };
  return {
    dataset: { seekTarget: '47.25' },
    currentTime: 0,
    src: '',
    attrs: {},
    parentElement: { querySelector: () => statusEl },
    statusEl,
    loaded: 0,
    setAttribute(k, val) { this.attrs[k] = val; },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    load() { this.loaded++; },
  };
}
// 1) Normal iOS ManagedMediaSource orig HLS attach + FRAG_BUFFERED sync + paused scrub hide
const v = mkVideo();
const ac = new AbortController();
const res = origHlsStream(v, { url: '/media/RecentClips/a/f.mp4' }, 47.25, ac.signal, () => failCalls++);
assert.equal(res, '__hls__');
assert.equal(v.disableRemotePlayback, true, 'must disable remote playback for ManagedMediaSource');
assert.equal(v.dataset.mse, '1');
assert.equal(v.dataset.hls, '1');
assert.equal(v.dataset.origHls, '1');
assert.equal(v.dataset.startBuffer, '1');
assert.equal(hlsInstances.length, 1);
const h1 = hlsInstances[0];
assert.equal(h1.cfg.startPosition, 47.25);
assert.equal(h1.cfg.maxBufferLength, 8);
assert.ok(h1.loadedUrl.startsWith('/api/orig-hls/index.m3u8?'));
assert.ok(h1.loadedUrl.includes('at=47.25'));
h1.handlers.fragBuffered();
assert.equal(bufUpdates, 1);
assert.equal(syncCalls, 1);
// Paused scrub clears startBuffer and hides status overlay
wantedPlay = false;
h1.handlers.fragBuffered();
assert.equal(v.dataset.startBuffer, undefined);
assert.equal(v.statusEl.hidden, true);
ac.abort();
assert.equal(h1.destroyed, true);
assert.equal(v._hls, null);

// 2) HTTP 415 from /api/orig-hls/ immediately falls back to direct MP4 without calling failed()
const v2 = mkVideo();
const ac2 = new AbortController();
camSel = 'front';
origHlsStream(v2, { url: '/media/SentryClips/b/f.mp4' }, 10, ac2.signal, () => failCalls++);
const h2 = hlsInstances[1];
assert.equal(h2.cfg.maxBufferLength, 16, '1-cam uses deeper 16s buffer');
h2.handlers.error('error', { fatal: false, response: { code: 415 } });
assert.equal(h2.destroyed, true);
assert.equal(v2.dataset.mse, undefined);
assert.equal(v2.dataset.origHls, undefined);
assert.equal(v2.src, '/media/SentryClips/b/f.mp4?watch=w99');
assert.equal(v2.loaded, 1);
assert.equal(failCalls, 0);
console.log('ORIG_HLS_FRONTEND_OK');
"""
        ])
        proc4 = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=False)
        self.assertEqual(proc4.returncode, 0, proc4.stderr or proc4.stdout)
        self.assertIn("ORIG_HLS_FRONTEND_OK", proc4.stdout)


if __name__ == "__main__":
    unittest.main()
