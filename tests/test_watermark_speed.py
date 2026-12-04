"""导出行车水印 0.1s 平滑车速、转向灯独立切段与退出全屏图标对称性回归测试。"""
import importlib.util
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


class WatermarkSpeedTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.viewer_path = Path(__file__).resolve().parents[1] / "sentry-viewer.py"
        spec = importlib.util.spec_from_file_location("wm_viewer", self.viewer_path)
        self.viewer = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
            spec.loader.exec_module(self.viewer)
        self.viewer.RES_DIR = str(self.root / "res")
        Path(self.viewer.RES_DIR).mkdir(parents=True)

    def _fake_telemetry(self, fps=36.0, dur=2.0, start=36.0, end=0.0, thr_ramp=False, turn=0):
        """线性减速的遥测帧: 每秒降 (start-end)/dur km/h, 每帧只降 <1。"""
        frames = []
        n = int(fps * dur)
        for k in range(n + 1):
            t = k / fps
            ratio = min(1.0, t / dur) if dur > 0 else 1.0
            spd = max(0.0, start + (end - start) * ratio)
            thr = int(round(80 * ratio)) if thr_ramp else 0
            frames.append([round(t, 2), "D", round(spd, 1), thr, 0.0, 0, turn, 0,
                           0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        return {"fps": fps, "count": n + 1, "duration": dur, "frames": frames,
                "max_speed": max(start, end), "avg_speed": (start + end) / 2, "brake_ratio": 0.0}

    def _speed_dialogues(self, ass_path):
        """从 ASS 里抽出车速 Dialogue (an6 右锚那行) 的 (start秒, 整数车速)。"""
        out = []
        for line in Path(ass_path).read_text(encoding="utf-8").splitlines():
            if not line.startswith("Dialogue:") or "\\an6" not in line:
                continue
            head = line.split(",", 9)
            start = self._ass_sec(head[1])
            tail = re.search(r"}([^{}]*)$", line.rstrip())
            if tail and tail.group(1).strip().lstrip("-").isdigit():
                out.append((start, int(tail.group(1))))
        return out

    @staticmethod
    def _ass_sec(s):
        h, m, sec = s.strip().split(":")
        return int(h) * 3600 + int(m) * 60 + float(sec)

    def test_speed_steps_are_linear_not_whole_second_jumps(self):
        tel = self._fake_telemetry(dur=2.0, start=36.0, end=0.0)
        tail_t = tel["frames"][-1][0]
        for k in range(1, int(8 * tel["fps"])):
            tel["frames"].append([round(tail_t + k / tel["fps"], 2), "P", 0.0, 0, 0.0, 0, 0, 0,
                                  0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        tel["duration"] = 10.0
        fp = str(self.root / "2026-11-23_00-40-24-front.mp4")
        Path(fp).write_bytes(b"")
        with patch.object(self.viewer, "telemetry_cached", return_value=tel), \
             patch.object(self.viewer, "_wm_font", return_value=str(self.root / "font.ttf")):
            ass = self.viewer._wm_ass(fp, 0, 10, {}, size=(1280, 720))
        self.assertTrue(ass, "必须生成 ASS 字幕")

        rows = self._speed_dialogues(ass)
        self.assertGreater(len(rows), 15, "2 秒急刹 + 静止应有多段车速变化, 不是整秒台阶")

        speeds = [v for _, v in rows]
        jumps = [abs(b - a) for a, b in zip(speeds, speeds[1:])]
        self.assertLessEqual(max(jumps), 2, "车速出现大跨度跳变: %r" % jumps)
        self.assertEqual(max(speeds), 36)
        self.assertEqual(min(speeds), 0)

        starts = [t for t, _ in rows]
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertLessEqual(min(gaps), 0.11, "水印时间粒度仍为整秒: %r" % gaps[:10])

    def test_multi_segment_turn_signal_decoupled_from_throttle_changes(self):
        tel1 = self._fake_telemetry(dur=3.0, start=10.0, end=28.0, thr_ramp=True, turn=0)
        tel2 = self._fake_telemetry(dur=3.0, start=28.0, end=10.0, thr_ramp=True, turn=0)
        fp1 = str(self.root / "2026-11-23_00-40-00-front.mp4")
        fp2 = str(self.root / "2026-11-23_00-41-00-front.mp4")
        Path(fp1).write_bytes(b"")
        Path(fp2).write_bytes(b"")
        tel_map = {fp1: tel1, fp2: tel2}
        with patch.object(self.viewer, "telemetry_cached", side_effect=lambda p: tel_map[p]), \
             patch.object(self.viewer, "_wm_font", return_value=str(self.root / "font.ttf")):
            ass = self.viewer._wm_ass_multi([(fp1, 0, 3), (fp2, 0, 3)], {}, size=(1280, 720))
        self.assertTrue(ass)
        text = Path(ass).read_text(encoding="utf-8")
        # 全程无转向灯时, 暗灰三角底色 (&H005F544A&) 只需整段绘制一次 (左+右 = 2 行), 不能随 0.1s 油门重绘
        tri_off_lines = [ln for ln in text.splitlines() if "&H005F544A&" in ln]
        self.assertEqual(len(tri_off_lines), 2, f"转向灯底色被油门变化重复切段: {len(tri_off_lines)} 行")

        rows = self._speed_dialogues(ass)
        speeds = [v for _, v in rows]
        self.assertGreaterEqual(max(speeds), 27)
        self.assertLessEqual(min(speeds), 11)
        self.assertLessEqual(max(abs(b - a) for a, b in zip(speeds, speeds[1:])), 2)

    def test_exit_fullscreen_svg_icon_is_four_corner_inward_symmetric(self):
        src = (self.viewer_path.parent / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("'M4 9H9V4M20 9H15V4M4 15H9V20M20 15H15V20'", src)
        self.assertNotIn("'M9 9H4V4m11 5h5V4M4 15h5v5m11-5h-5v5'", src)


if __name__ == "__main__":
    unittest.main()
