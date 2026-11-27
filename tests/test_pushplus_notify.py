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
        self.assertIn("打开 F50 查看完整录像", payload["content"])
        self.assertIn("WireGuard", payload["content"])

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


if __name__ == "__main__":
    unittest.main()
