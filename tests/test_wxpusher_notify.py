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


class WxPusherNotifyTest(unittest.TestCase):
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
        self.assertFalse(conf["wxpusher_enabled"])
        self.assertTrue(SV._feishu_active(conf))
        self.assertFalse(SV._wxpusher_ready(conf))

    def test_wxpusher_targets_and_payload_with_wireguard_link(self):
        conf = SV.notify_save({
            "enabled": True,
            "wxpusher_enabled": True,
            "wxpusher_token": "AT_demo_token",
            "wxpusher_uids": "UID_a，UID_b  UID_c",
            "wxpusher_topics": "101, 202，bad",
            "public_url": "http://10.10.1.240:8080/",
        })
        uids, topics = SV._wxpusher_targets(conf)
        self.assertEqual(uids, ["UID_a", "UID_b", "UID_c"])
        self.assertEqual(topics, [101, 202])
        self.assertTrue(SV._wxpusher_ready(conf))
        self.assertFalse(SV._feishu_active(conf))

        payload = SV._wxpusher_payload(conf, "SentryClips", "2026-11-27_09-00-00", test=True)
        self.assertEqual(payload["appToken"], "AT_demo_token")
        self.assertEqual(payload["contentType"], 2)
        self.assertEqual(payload["uids"], ["UID_a", "UID_b", "UID_c"])
        self.assertEqual(payload["topicIds"], [101, 202])
        self.assertEqual(payload["url"], "http://10.10.1.240:8080/?ev=SentryClips/2026-11-27_09-00-00")
        self.assertIn("测试", payload["summary"])
        self.assertIn("门把手被拉动", payload["summary"])
        self.assertLessEqual(len(payload["summary"]), 100)
        self.assertIn("西安 &lt;测试&gt;", payload["content"])
        self.assertIn("打开 F50 查看完整录像", payload["content"])
        self.assertIn("WireGuard", payload["content"])

    def test_wxpusher_only_notify_push_and_error_handling(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": False,
            "wxpusher_enabled": True,
            "wxpusher_token": "AT_secret_123",
            "wxpusher_uids": "UID_owner",
            "public_url": "http://10.10.1.240:8080",
        })
        with mock.patch.object(SV, "_post_json", return_value={
            "code": 1000, "msg": "处理成功",
            "data": [{"uid": "UID_owner", "code": 1000, "status": "创建发送任务成功"}],
        }) as post_mock:
            ok, msg = SV.notify_push("SentryClips", "2026-11-27_09-00-00", test=True)
        self.assertTrue(ok)
        self.assertIn("WxPusher", msg)
        self.assertEqual(post_mock.call_count, 1)
        self.assertEqual(post_mock.call_args.args[0], SV.WXPUSHER_API)

        # Recipient-level failure inside data array is caught and reported cleanly
        with mock.patch.object(SV, "_post_json", return_value={
            "code": 1000, "msg": "处理成功",
            "data": [{"uid": "UID_bad", "code": 1002, "status": "UID不存在"}],
        }):
            ok2, msg2 = SV.notify_push("SentryClips", "2026-11-27_09-00-00", channel="wxpusher")
        self.assertFalse(ok2)
        self.assertIn("UID不存在", msg2)

    def test_dual_channel_push_is_independent(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": True,
            "mode": "group",
            "webhook": "https://open.feishu.cn/open-apis/bot/v2/hook/demo",
            "wxpusher_enabled": True,
            "wxpusher_token": "AT_secret_123",
            "wxpusher_uids": "UID_owner",
        })
        def fake_post(url, payload, **kwargs):
            if url == SV.WXPUSHER_API:
                return {"code": 1000, "data": [{"code": 1000}]}
            raise RuntimeError("feishu timeout")

        with mock.patch.object(SV, "_post_json", side_effect=fake_post):
            ok, msg = SV.notify_push("SentryClips", "2026-11-27_09-00-00")
        self.assertTrue(ok)
        self.assertIn("WxPusher", msg)
        self.assertIn("飞书推送失败", msg)

    def test_notify_status_masks_token_and_reports_readiness(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": False,
            "wxpusher_enabled": True,
            "wxpusher_token": "AT_top_secret",
            "wxpusher_uids": "UID_owner",
        })
        st = SV.notify_status()
        self.assertTrue(st["wxpusher_enabled"])
        self.assertTrue(st["wxpusher_ready"])
        self.assertTrue(st["has_wxpusher_token"])
        self.assertNotIn("wxpusher_token", st)
        self.assertFalse(st["feishu_ready"])

    def test_notify_scan_runs_for_wxpusher_without_feishu(self):
        SV.notify_save({
            "enabled": True,
            "feishu_enabled": False,
            "wxpusher_enabled": True,
            "wxpusher_token": "AT_scan_token",
            "wxpusher_uids": "UID_owner",
            "delay": 5,
        })
        # Pre-seed init=1 so the new sentry clip is treated as newly arrived
        self.state_path.write_text(json.dumps({"init": 1, "seen": {}}), encoding="utf-8")
        ev_dir = self.archive / "SentryClips" / "2026-11-27_09-00-00"
        now = SV.time.time()
        # Rename event directory to current timestamp (within 24h) and set mtime 30s ago (> delay)
        cur_name = SV.datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        cur_dir = self.archive / "SentryClips" / cur_name
        ev_dir.rename(cur_dir)
        for f in cur_dir.iterdir():
            os.utime(f, (now - 30, now - 30))
        with mock.patch.object(SV, "_post_json", return_value={
            "code": 1000, "data": [{"code": 1000, "status": "ok"}],
        }) as post_mock:
            sent = SV.notify_scan()
        self.assertEqual(sent, 1)
        self.assertEqual(post_mock.call_count, 1)
        self.assertEqual(post_mock.call_args.args[0], SV.WXPUSHER_API)


if __name__ == "__main__":
    unittest.main()
