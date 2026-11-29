import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

if "fcntl" not in sys.modules:
    _fcntl = types.ModuleType("fcntl")
    _fcntl.LOCK_EX = 2
    _fcntl.LOCK_NB = 4
    _fcntl.LOCK_UN = 8
    _fcntl.flock = lambda *a, **kw: None
    sys.modules["fcntl"] = _fcntl


ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("sentry_viewer", ROOT / "sentry-viewer.py")
SV = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SV)


class PushPlusNotifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.archive = self.base / "archive"
        (self.archive / "SentryClips" / "2026-11-27_09-00-00").mkdir(parents=True)
        (self.archive / "SentryClips" / "2026-11-27_09-00-00" / "event.json").write_text(
            json.dumps({
                "timestamp": "2026-11-27T09:00:00",
                "city": "西安 <测试>",
                "street": "科技路",
                "reason": "sentry_aware_handle",
                "camera": 6,
            }, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.archive / "SentryClips" / "2026-11-27_09-00-00" / "2026-11-27_09-00-00-front.mp4").write_bytes(b"0" * 64)
        self.conf_path = self.base / "notify.json"
        self.state_path = self.base / "notify-state.json"

        self.patches = [
            mock.patch.object(SV, "ARCHIVE", str(self.archive)),
            mock.patch.object(SV, "NOTIFY_CONF", str(self.conf_path)),
            mock.patch.object(SV, "NOTIFY_STATE", str(self.state_path)),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_legacy_feishu_config_auto_enables_feishu_only(self):
        self.conf_path.write_text(json.dumps({
            "enabled": True,
            "mode": "dm",
            "app_id": "cli_test",
            "app_secret": "sec_test",
            "receive_id": "ou_123",
        }), encoding="utf-8")
        conf = SV.notify_conf()
        self.assertTrue(conf["feishu_enabled"])
        self.assertFalse(conf["pushplus_enabled"])
        self.assertTrue(SV._feishu_active(conf))
        self.assertFalse(SV._pushplus_ready(conf))

    def test_pushplus_payload_builds_rich_title_and_wireguard_link(self):
        conf = SV.notify_save({
            "enabled": True,
            "pushplus_enabled": True,
            "pushplus_token": "pp_demo_token",
            "pushplus_topic": "family_car",
            "public_url": "http://10.10.1.240:8080/",
        })
        self.assertTrue(SV._pushplus_ready(conf))
        self.assertFalse(SV._feishu_active(conf))

        payload = SV._pushplus_payload(conf, "SentryClips", "2026-11-27_09-00-00", test=True)
        self.assertEqual(payload["token"], "pp_demo_token")
        self.assertEqual(payload["template"], "html")
        self.assertEqual(payload["channel"], "wechat")
        self.assertEqual(payload["topic"], "family_car")
        self.assertIn("测试", payload["title"])
        self.assertIn("右前翼", payload["title"])
        self.assertNotIn("翼子板", payload["title"])
        self.assertIn("门把手被拉动", payload["title"])
        self.assertEqual(SV.CAM_NUM[5], "左前翼")
        self.assertEqual(SV.CAM_NUM[6], "右前翼")
        self.assertLessEqual(len(payload["title"]), 100)
        self.assertIn("西安 &lt;测试&gt;", payload["content"])
        self.assertIn('href="http://10.10.1.240:8080/?ev=SentryClips/2026-11-27_09-00-00" target="_blank"', payload["content"])
        self.assertIn("打开 SentryPod 查看完整录像", payload["content"])
        self.assertIn("WireGuard", payload["content"])
        self.assertNotIn("<img ", payload["content"])
        self.assertNotIn("路画面", payload["content"])
        self.assertNotIn("片段", payload["content"])
        card_json = json.dumps(SV._feishu_card(conf, "SentryClips", "2026-11-27_09-00-00"), ensure_ascii=False)
        self.assertNotIn("路画面", card_json)
        self.assertNotIn("片段", card_json)

        # HTTPS public_url embeds signed trigger image in PushPlus HTML card
        conf_https = SV.notify_save({"public_url": "https://car.example.com/"})
        payload_https = SV._pushplus_payload(conf_https, "SentryClips", "2026-11-27_09-00-00")
        self.assertIn('<img src="https://car.example.com/api/notify/thumb/SentryClips/2026-11-27_09-00-00/trigger.jpg?', payload_https["content"])
        SV.notify_save({"public_url": "http://10.10.1.240:8080/"})

        # Empty topic is omitted from payload for 1-to-1 delivery
        conf2 = SV.notify_save({"pushplus_topic": ""})
        payload2 = SV._pushplus_payload(conf2, "SentryClips", "2026-11-27_09-00-00")
        self.assertNotIn("topic", payload2)

    def test_pushplus_only_notify_push_and_error_translation(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": False,
            "pushplus_enabled": True,
            "pushplus_token": "pp_secret_123",
            "public_url": "http://10.10.1.240:8080",
        })
        with mock.patch.object(SV, "_post_json", return_value={
            "code": 200, "msg": "请求成功", "data": "msg123",
        }) as post_mock:
            ok, msg = SV.notify_push("SentryClips", "2026-11-27_09-00-00", test=True)
        self.assertTrue(ok)
        self.assertIn("PushPlus", msg)
        self.assertEqual(post_mock.call_count, 1)
        self.assertEqual(post_mock.call_args.args[0], SV.PUSHPLUS_API)

        # 905 real-name verification error gets clear Chinese guidance
        with mock.patch.object(SV, "_post_json", return_value={"code": 905, "msg": "unverified"}):
            ok2, msg2 = SV.notify_push("SentryClips", "2026-11-27_09-00-00", channel="pushplus")
        self.assertFalse(ok2)
        self.assertIn("未实名认证", msg2)

    def test_dual_channel_push_is_independent(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": True,
            "mode": "group",
            "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
            "pushplus_enabled": True,
            "pushplus_token": "pp_secret_123",
        })
        def fake_post(url, payload, **kwargs):
            if url == SV.PUSHPLUS_API:
                return {"code": 200, "msg": "请求成功"}
            raise RuntimeError("feishu timeout")

        with mock.patch.object(SV, "_post_json", side_effect=fake_post):
            ok, msg = SV.notify_push("SentryClips", "2026-11-27_09-00-00")
        self.assertTrue(ok)
        self.assertIn("PushPlus", msg)
        self.assertIn("飞书推送失败", msg)

    def test_notify_status_masks_token_and_reports_readiness(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": False,
            "pushplus_enabled": True,
            "pushplus_token": "pp_top_secret",
            "pushplus_topic": "grp01",
        })
        st = SV.notify_status()
        self.assertTrue(st["pushplus_enabled"])
        self.assertTrue(st["pushplus_ready"])
        self.assertTrue(st["has_pushplus_token"])
        self.assertEqual(st["pushplus_topic"], "grp01")
        self.assertNotIn("pushplus_token", st)
        self.assertFalse(st["feishu_ready"])

    def test_notify_scan_runs_for_pushplus_without_feishu(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": False,
            "pushplus_enabled": True,
            "pushplus_token": "pp_scan_token",
            "delay": 5,
        })
        self.state_path.write_text(json.dumps({"init": 1, "seen": {}}), encoding="utf-8")
        ev_dir = self.archive / "SentryClips" / "2026-11-27_09-00-00"
        now = SV.time.time()
        cur_name = SV.datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        cur_dir = self.archive / "SentryClips" / cur_name
        ev_dir.rename(cur_dir)
        for f in cur_dir.iterdir():
            os.utime(f, (now - 30, now - 30))
        with mock.patch.object(SV.IMAGE_INDEX, "scan_event_metas", return_value=None), \
                mock.patch.object(SV, "_post_json", return_value={"code": 200, "msg": "请求成功"}) as post_mock:
            sent = SV.notify_scan()
        self.assertEqual(sent, 1)
        self.assertEqual(post_mock.call_count, 1)
        self.assertEqual(post_mock.call_args.args[0], SV.PUSHPLUS_API)

    def test_usb_direct_push_fires_immediately_without_videos_or_delay(self):
        self.assertEqual(SV.NOTIFY_POLL_SECONDS, 5)
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": False,
            "pushplus_enabled": True,
            "pushplus_token": "pp_fast_token",
            "public_url": "http://10.10.1.240:8080",
            "delay": 60,
        })
        self.state_path.write_text(json.dumps({"init": 1, "seen": {}}), encoding="utf-8")
        now = SV.time.time()
        ev_name = SV.datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        old_name = (SV.datetime.datetime.now() - SV.datetime.timedelta(hours=8)).strftime("%Y-%m-%d_%H-%M-%S")
        usb_snapshot = {
            "SentryClips": {
                old_name: {
                    "meta": {"reason": "sentry_aware_object_detection", "camera": "5", "city": "示例市"},
                    "mtime": int(now - 8 * 3600),
                    "newest_mtime": int(now - 8 * 3600),
                    "video_count": 4,
                },
                ev_name: {
                    "meta": {"reason": "sentry_aware_handle", "camera": "5", "city": "示例市", "street": "示例路"},
                    "mtime": int(now),
                    "newest_mtime": int(now),
                    "video_count": 0,  # Only event.json exists; MP4s still writing
                },
            }
        }
        # Even though archive has an unseen event too, USB-direct mode only scans USB (no duplicate archive scan)
        with mock.patch.object(SV.IMAGE_INDEX, "scan_event_metas", return_value=usb_snapshot), \
                mock.patch.object(SV, "_post_json", return_value={"code": 200, "msg": "请求成功"}) as post_mock:
            sent = SV.notify_scan()
        self.assertEqual(sent, 1)
        self.assertEqual(post_mock.call_count, 1)
        payload = post_mock.call_args.args[1]
        self.assertIn("左前翼", payload["title"])
        self.assertIn("门把手被拉动", payload["title"])
        self.assertIn(f"/?ev=SentryClips/{ev_name}", payload["content"])
        self.assertNotIn("0 路画面", payload["content"])
        # Both fresh (pushed) and >6h stale (skipped) are recorded as seen
        st = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIn(f"SentryClips/{ev_name}", st["seen"])
        self.assertIn(f"SentryClips/{old_name}", st["seen"])

    def test_usb_direct_still_honors_delay_when_feishu_is_enabled(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": True,
            "mode": "group",
            "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
            "pushplus_enabled": True,
            "pushplus_token": "pp_dual_token",
            "delay": 20,
        })
        self.state_path.write_text(json.dumps({"init": 1, "seen": {}}), encoding="utf-8")
        now = SV.time.time()
        ev_name = SV.datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        usb_snapshot = {
            "SentryClips": {
                ev_name: {
                    "meta": {"reason": "sentry_aware_object_detection", "camera": "0"},
                    "mtime": int(now),
                    "newest_mtime": int(now),
                    "video_count": 0,
                }
            }
        }
        with mock.patch.object(SV.IMAGE_INDEX, "scan_event_metas", return_value=usb_snapshot), \
                mock.patch.object(SV, "_post_json", return_value={"code": 200, "msg": "请求成功"}) as post_mock:
            sent = SV.notify_scan()
        self.assertEqual(sent, 0, "Feishu enabled must still wait delay seconds for media")
        self.assertEqual(post_mock.call_count, 0)

    def test_scan_event_metas_returns_none_when_image_missing(self):
        idx = SV.image_media.ImageIndex(str(self.base / "nonexistent.img"))
        self.assertIsNone(idx.scan_event_metas(("SentryClips",)))

    def test_bark_targets_parsing_and_normalization(self):
        self.assertEqual(
            SV._bark_targets("https://api.day.app/DemoBarkKey12345/"),
            ["https://api.day.app/DemoBarkKey12345"],
        )
        # Strips Bark app copied example path/query on official host
        self.assertEqual(
            SV._bark_targets("https://api.day.app/DemoBarkKey12345/这里改成你自己的推送内容?group=test"),
            ["https://api.day.app/DemoBarkKey12345"],
        )
        # Bare device key -> official api.day.app
        self.assertEqual(
            SV._bark_targets("DemoBarkKey12345"),
            ["https://api.day.app/DemoBarkKey12345"],
        )
        # Self-hosted with port/subpath + multi-device deduplication
        self.assertEqual(
            SV._bark_targets(
                "https://api.day.app/KeyAlpha123，KeyBeta456\n"
                "http://bark.home.lan:8080/sub/MyKey789/ ; https://api.day.app/KeyAlpha123"
            ),
            [
                "https://api.day.app/KeyAlpha123",
                "https://api.day.app/KeyBeta456",
                "http://bark.home.lan:8080/sub/MyKey789",
            ],
        )
        # Invalid inputs rejected
        self.assertEqual(SV._bark_targets(""), [])
        self.assertEqual(SV._bark_targets("https://api.day.app/"), [])
        self.assertEqual(SV._bark_targets("https://api.day.app/push"), [])
        self.assertEqual(SV._bark_targets("ftp://bad.example/key123456"), [])

    def test_bark_payload_levels_group_and_deeplink(self):
        conf = SV.notify_save({
            "enabled": True,
            "bark_enabled": True,
            "bark_url": "https://api.day.app/DemoBarkKey12345",
            "bark_group": "",
            "bark_level": "auto",
            "public_url": "http://10.10.1.240:8080/",
        })
        self.assertTrue(SV._bark_ready(conf))
        # High-severity handle event upgrades to critical in auto mode
        payload_hi = SV._bark_payload(conf, "SentryClips", "2026-11-27_09-00-00", test=True)
        self.assertEqual(payload_hi["group"], "哨兵监控")
        self.assertEqual(payload_hi["level"], "critical")
        self.assertEqual(payload_hi["isArchive"], "1")
        self.assertEqual(payload_hi["url"], "http://10.10.1.240:8080/?ev=SentryClips/2026-11-27_09-00-00")
        self.assertIn("右前翼", payload_hi["title"])
        self.assertEqual(payload_hi["subtitle"], "门把手被拉动")
        self.assertIn("西安 <测试> 科技路", payload_hi["body"])
        self.assertIn("测试推送", payload_hi["body"])
        self.assertNotIn("已录", payload_hi["body"])
        self.assertNotIn("路画面", payload_hi["body"])
        self.assertIn("image", payload_hi)
        self.assertTrue(payload_hi["image"].startswith(
            "http://10.10.1.240:8080/api/notify/thumb/SentryClips/2026-11-27_09-00-00/trigger.jpg?exp="
        ))

        # Synthetic test push with empty event name omits image URL
        payload_empty = SV._bark_payload(conf, "SentryClips", "", test=True, meta_override={"reason": "sentry_aware_handle", "camera": 6})
        self.assertNotIn("image", payload_empty)

        # Routine motion event stays timeSensitive in auto mode; signed URL defaults to HD .jpg
        payload_lo = SV._bark_payload(
            conf, "SentryClips", "2026-11-27_09-00-00",
            meta_override={"reason": "sentry_aware_object_detection", "camera": 0, "city": "示例市"},
            cam_count=0,
            has_thumb=True,
        )
        self.assertEqual(payload_lo["level"], "timeSensitive")
        self.assertEqual(payload_lo["subtitle"], "侦测到物体移动")
        self.assertNotIn("0 路画面", payload_lo["body"])
        self.assertTrue(payload_lo["image"].startswith(
            "http://10.10.1.240:8080/api/notify/thumb/SentryClips/2026-11-27_09-00-00/trigger.jpg?exp="
        ))

        # Explicit custom group & passive level
        conf2 = SV.notify_save({"bark_group": "ModelY哨兵", "bark_level": "passive"})
        payload_p = SV._bark_payload(conf2, "SentryClips", "2026-11-27_09-00-00")
        self.assertEqual(payload_p["group"], "ModelY哨兵")
        self.assertEqual(payload_p["level"], "passive")

    def test_bark_send_multi_device_and_three_channel_broadcast(self):
        SV.notify_save({
            "enabled": True,
            "pushplus_enabled": True,
            "pushplus_token": "pp_secret_demo",
            "bark_enabled": True,
            "bark_url": "https://api.day.app/DemoKeyOne111, DemoKeyTwo222",
            "bark_group": "哨兵监控",
            "feishu_enabled": True,
            "mode": "group",
            "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
            "public_url": "http://10.10.1.240:8080",
        })
        called = []

        def fake_post(url, payload, **kwargs):
            called.append(url)
            if url == SV.PUSHPLUS_API:
                return {"code": 200, "msg": "请求成功"}
            if url.startswith("https://api.day.app/"):
                return {"code": 200, "message": "success"}
            raise RuntimeError("feishu timeout")

        with mock.patch.object(SV, "_post_json", side_effect=fake_post):
            ok, msg = SV.notify_push("SentryClips", "2026-11-27_09-00-00")
        self.assertTrue(ok)
        self.assertIn("PushPlus", msg)
        self.assertIn("Bark (2 台设备)", msg)
        self.assertIn("飞书推送失败", msg)
        self.assertIn("https://api.day.app/DemoKeyOne111", called)
        self.assertIn("https://api.day.app/DemoKeyTwo222", called)

        # Single-channel Bark test & error masking
        with mock.patch.object(SV, "_post_json", return_value={"code": 400, "message": "device token not found"}):
            ok_err, msg_err = SV.notify_push("SentryClips", "2026-11-27_09-00-00", channel="bark")
        self.assertFalse(ok_err)
        self.assertIn("device token not found", msg_err)
        self.assertNotIn("DemoKeyOne111", msg_err)

    def test_notify_status_masks_bark_url_and_usb_direct_fires_immediately(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": False,
            "pushplus_enabled": False,
            "bark_enabled": True,
            "bark_url": "https://api.day.app/SuperSecretBarkKey",
            "bark_group": "哨兵监控",
            "bark_level": "timeSensitive",
            "public_url": "http://10.10.1.240:8080",
            "delay": 60,
        })
        st = SV.notify_status()
        self.assertTrue(st["bark_enabled"])
        self.assertTrue(st["bark_ready"])
        self.assertTrue(st["has_bark_url"])
        self.assertEqual(st["bark_group"], "哨兵监控")
        self.assertEqual(st["bark_level"], "timeSensitive")
        self.assertNotIn("bark_url", st)

        # USB-direct scan pushes immediately for Bark-only without waiting for video files or delay
        self.state_path.write_text(json.dumps({"init": 1, "seen": {}}), encoding="utf-8")
        now = SV.time.time()
        ev_name = SV.datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        usb_snapshot = {
            "SentryClips": {
                ev_name: {
                    "meta": {"reason": "sentry_aware_door", "camera": "5", "city": "示例市", "street": "示例路"},
                    "mtime": int(now),
                    "newest_mtime": int(now),
                    "video_count": 0,
                }
            }
        }
        with mock.patch.object(SV.IMAGE_INDEX, "scan_event_metas", return_value=usb_snapshot), \
                mock.patch.object(SV, "_post_json", return_value={"code": 200, "message": "success"}) as post_mock:
            sent = SV.notify_scan()
        self.assertEqual(sent, 1)
        self.assertEqual(post_mock.call_count, 1)
        self.assertEqual(post_mock.call_args.args[0], "https://api.day.app/SuperSecretBarkKey")
        sent_payload = post_mock.call_args.args[1]
        self.assertIn("左前翼", sent_payload["title"])
        self.assertEqual(sent_payload["url"], f"http://10.10.1.240:8080/?ev=SentryClips/{ev_name}")

        # Verify standalone Bark UI elements & distinct channel cards exist in HTML
        for token in (
            'id="nt-card-pp"',
            'id="nt-card-bark"',
            'id="nt-card-fs"',
            'id="nt-ch-summary"',
            'id="nt-bark-en"',
            'id="nt-bark-fields"',
            'id="nt-bark-url" type="password"',
            'id="nt-bark-group"',
            'id="nt-bark-level"',
            "ntTest('bark')",
        ):
            self.assertIn(token, SV.HTML)

    def test_signed_notify_thumb_endpoint_serves_image_with_auth_on_and_rejects_bad_sigs(self):
        import http.client
        import threading
        import urllib.parse
        from http.server import ThreadingHTTPServer

        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
        jpg_bytes = b"\xff\xd8\xff\xe0" + b"\x00" * 40
        ev_dir = self.archive / "SentryClips" / "2026-11-27_09-00-00"
        (ev_dir / "thumb.png").write_bytes(png_bytes)

        conf = SV.notify_save({
            "enabled": True,
            "bark_enabled": True,
            "bark_url": "https://api.day.app/BarkThumbKey123",
            "public_url": "http://10.10.1.240:8080",
        })
        srv = ThreadingHTTPServer(("127.0.0.1", 0), SV.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def fetch(method, path):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path)
                resp = conn.getresponse()
                return resp.status, dict(resp.getheaders()), resp.read()
            finally:
                conn.close()

        with mock.patch.object(SV, "AUTH_ON", True), \
                mock.patch.object(SV, "AUTH_SECRET", "strong-test-secret"):
            payload = SV._bark_payload(conf, "SentryClips", "2026-11-27_09-00-00")
            img_url = payload["image"]
            u = urllib.parse.urlsplit(img_url)
            valid_path = u.path + "?" + u.query
            self.assertTrue(u.path.endswith("/trigger.jpg"))

            # 1. HD MP4 trigger frame takes priority over low-res 128x96 thumb.png when available
            fake_jpg = self.base / "hd_frame.jpg"
            fake_jpg.write_bytes(jpg_bytes)
            with mock.patch.object(SV, "_trigger_frame", return_value=(str(fake_jpg), {})) as tf_mock:
                st_hd, hdrs_hd, body_hd = fetch("GET", valid_path)
            self.assertEqual(st_hd, 200)
            self.assertEqual(hdrs_hd.get("Content-Type"), "image/jpeg")
            self.assertEqual(body_hd, jpg_bytes)
            tf_mock.assert_called_once_with("SentryClips", "2026-11-27_09-00-00", hd=True)

            # 2. When no MP4 is available, valid signed URL falls back cleanly to archive thumb.png
            with mock.patch.object(SV, "_trigger_frame", return_value=(None, {})):
                st, hdrs, body = fetch("GET", valid_path)
            self.assertEqual(st, 200)
            self.assertEqual(hdrs.get("Content-Type"), "image/png")
            self.assertEqual(body, png_bytes)

            # 3. HEAD works without returning a body (also backward-compatible with /trigger.png URLs)
            png_path = u.path.replace("/trigger.jpg", "/trigger.png") + "?" + u.query
            with mock.patch.object(SV, "_trigger_frame", return_value=(None, {})):
                st_h, hdrs_h, body_h = fetch("HEAD", png_path)
            self.assertEqual(st_h, 200)
            self.assertEqual(hdrs_h.get("Content-Length"), str(len(png_bytes)))
            self.assertEqual(body_h, b"")

            # 4. Missing / tampered / expired / cross-event signatures are rejected with 403
            self.assertEqual(fetch("GET", u.path)[0], 403)
            self.assertEqual(fetch("GET", u.path + "?exp=9999999999&sig=deadbeef")[0], 403)
            old_exp = int(SV.time.time()) - 10
            old_sig = SV._notify_thumb_sig("SentryClips", "2026-11-27_09-00-00", old_exp, conf=conf)
            self.assertEqual(fetch("GET", f"{u.path}?exp={old_exp}&sig={old_sig}")[0], 403)
            other_path = f"/api/notify/thumb/SentryClips/2026-11-28_10-00-00/trigger.jpg?{u.query}"
            self.assertEqual(fetch("GET", other_path)[0], 403)
            self.assertEqual(fetch("HEAD", u.path)[0], 403)

            # 5. USB-direct thumb.png fallback works when event is NOT in archive and MP4 unavailable
            usb_ev = "2026-11-28_12-00-00"
            usb_png = b"\x89PNG\r\n\x1a\n" + b"\x01" * 32
            usb_payload = SV._bark_payload(conf, "SentryClips", usb_ev, has_thumb=True)
            uu = urllib.parse.urlsplit(usb_payload["image"])
            with mock.patch.object(SV, "_trigger_frame", return_value=(None, {})), \
                    mock.patch.object(SV.IMAGE_INDEX, "get_event_thumb", return_value=usb_png):
                st_u, hdrs_u, body_u = fetch("GET", uu.path + "?" + uu.query)
            self.assertEqual(st_u, 200)
            self.assertEqual(hdrs_u.get("Content-Type"), "image/png")
            self.assertEqual(body_u, usb_png)

            # 6. Fresh event retries with IMAGE_INDEX.refresh(force=True) to upgrade thumb.png -> HD JPEG
            fresh_ev = SV.datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            fresh_payload = SV._bark_payload(conf, "SentryClips", fresh_ev, has_thumb=True)
            fu = urllib.parse.urlsplit(fresh_payload["image"])
            calls = {"n": 0}
            def fake_tf(cat, name, hd=False):
                calls["n"] += 1
                return (str(fake_jpg), {}) if calls["n"] >= 2 else (None, {})
            with mock.patch.object(SV, "_NOTIFY_THUMB_WAIT_INTERVAL", 0.01), \
                    mock.patch.object(SV, "_trigger_frame", side_effect=fake_tf), \
                    mock.patch.object(SV.IMAGE_INDEX, "get_event_thumb", return_value=usb_png), \
                    mock.patch.object(SV.IMAGE_INDEX, "refresh") as refresh_mock:
                st_f, hdrs_f, body_f = fetch("GET", fu.path + "?" + fu.query)
            self.assertEqual(st_f, 200)
            self.assertEqual(hdrs_f.get("Content-Type"), "image/jpeg")
            self.assertEqual(body_f, jpg_bytes)
            refresh_mock.assert_called_with(force=True)

            # 7. Normal /thumb/ endpoint remains protected by login gate
            self.assertIn(fetch("GET", "/thumb/SentryClips/2026-11-27_09-00-00/2026-11-27_09-00-00-front.mp4")[0], (302, 401))

    def test_thumb_file_hd_uses_min_1280_filter_and_separate_cache_key(self):
        mp4 = self.base / "clip.mp4"
        mp4.write_bytes(b"fake-mp4-data")
        captured = []

        def fake_run(cmd, **kw):
            captured.append(list(cmd))
            out_path = Path(cmd[-1])
            out_path.write_bytes(b"\xff\xd8\xff\xe0" + b"x" * 20)
            return mock.Mock(returncode=0)

        with mock.patch.object(SV.subprocess, "run", side_effect=fake_run):
            low = SV.thumb_file(str(mp4), 1.0)
            hd = SV.thumb_file(str(mp4), 1.0, width=SV.NOTIFY_THUMB_MAX_W, quality=SV.NOTIFY_THUMB_QUALITY)

        self.assertIsNotNone(low)
        self.assertIsNotNone(hd)
        self.assertNotEqual(low, hd)
        self.assertEqual(len(captured), 2)
        self.assertIn(f"scale={SV.THUMB_W}:-2", captured[0])
        self.assertIn("7", captured[0])
        self.assertIn(f"scale=min(iw\\,{SV.NOTIFY_THUMB_MAX_W}):-2", captured[1])
        self.assertIn(str(SV.NOTIFY_THUMB_QUALITY), captured[1])

    def test_bark_icon_follows_brand_logo_and_serves_without_auth(self):
        import http.client
        import threading
        import urllib.parse
        from http.server import ThreadingHTTPServer

        logo_png = b"\x89PNG\r\n\x1a\n" + b"\x42" * 48
        brand_dir = self.base / "brand"
        brand_dir.mkdir(parents=True, exist_ok=True)
        (brand_dir / "logo.png").write_bytes(logo_png)

        conf = SV.notify_save({
            "enabled": True,
            "bark_enabled": True,
            "bark_url": "https://api.day.app/BarkIconKey123",
            "public_url": "http://10.10.1.240:8080/",
        })
        srv = ThreadingHTTPServer(("127.0.0.1", 0), SV.Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def fetch(method, path):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path)
                resp = conn.getresponse()
                return resp.status, dict(resp.getheaders()), resp.read()
            finally:
                conn.close()

        with mock.patch.object(SV, "SETTINGS_FILE", str(self.base / "settings.json")), \
                mock.patch.object(SV, "BRAND_DIR", str(brand_dir)), \
                mock.patch.object(SV, "AUTH_ON", True):
            # Default icon without custom brand logo -> built-in RGBA PNG (.png?v=d)
            p_def = SV._bark_payload(conf, "SentryClips", "2026-11-27_09-00-00", test=True)
            self.assertEqual(p_def["icon"], "http://10.10.1.240:8080/api/brand/logo.png?v=d")
            self.assertIn("打开 SentryPod 查看录像", p_def["body"])
            self.assertIn("来自 SentryPod 的测试推送", p_def["body"])
            st_d, hdrs_d, body_d = fetch("GET", "/api/brand/logo.png?v=d")
            self.assertEqual(st_d, 200)
            self.assertEqual(hdrs_d.get("Content-Type"), "image/png")
            self.assertTrue(body_d.startswith(b"\x89PNG\r\n\x1a\n"))

            # Custom brand name + logo.png -> .png?v=<mtime> and custom brand name in body
            SV.save_settings({"brand_name": "ModelY哨兵", "brand_logo": "logo.png"})
            p_custom = SV._bark_payload(conf, "SentryClips", "2026-11-27_09-00-00", test=True)
            u = urllib.parse.urlsplit(p_custom["icon"])
            self.assertEqual(u.path, "/api/brand/logo.png")
            self.assertTrue(u.query.startswith("v="))
            self.assertNotEqual(u.query, "v=d")
            self.assertIn("打开 ModelY哨兵 查看录像", p_custom["body"])
            self.assertIn("来自 ModelY哨兵 的测试推送", p_custom["body"])

            # GET and HEAD work without login cookie when AUTH_ON=True
            st_g, hdrs_g, body_g = fetch("GET", u.path + "?" + u.query)
            self.assertEqual(st_g, 200)
            self.assertEqual(hdrs_g.get("Content-Type"), "image/png")
            self.assertEqual(body_g, logo_png)
            st_h, hdrs_h, body_h = fetch("HEAD", u.path + "?" + u.query)
            self.assertEqual(st_h, 200)
            self.assertEqual(hdrs_h.get("Content-Type"), "image/png")
            self.assertEqual(hdrs_h.get("Content-Length"), str(len(logo_png)))
            self.assertEqual(body_h, b"")

            # No public_url -> icon omitted
            conf_no_url = dict(conf, public_url="")
            self.assertNotIn("icon", SV._bark_payload(conf_no_url, "SentryClips", "2026-11-27_09-00-00"))


if __name__ == "__main__":
    unittest.main()
