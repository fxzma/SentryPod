"""Check that switching camera preserves the encoder and its unpublished output."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


class CameraSwitchTest(unittest.TestCase):
    def test_switch_resume_and_leave(self):
        self.check_resume(cooling=False)

    def test_overview_thermal_pause(self):
        self.check_resume(cooling=True)

    def test_scrub_between_minutes_of_same_event(self):
        self.check_resume(cooling=False, next_minute=True)

    def check_resume(self, cooling, next_minute=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.dict(os.environ, TSF_CACHE=folder, TSF_FFMPEG=sys.executable):
                spec = importlib.util.spec_from_file_location("viewer", Path(__file__).resolve().parents[1] / "sentry-viewer.py")
                viewer = importlib.util.module_from_spec(spec)
                with patch.dict(sys.modules, {"fcntl": types.ModuleType("fcntl")} if os.name == "nt" else {}):
                    spec.loader.exec_module(viewer)
            group = root / "SentryClips" / "event"
            group.mkdir(parents=True)
            a = str(group / "2026-11-19_14-00-00-front.mp4"), "360p"
            second_name = "2026-11-19_14-01-00-back.mp4" if next_minute else "2026-11-19_14-00-00-back.mp4"
            b = str(group / second_name), "360p"
            Path(a[0]).write_bytes(b"source A")
            Path(b[0]).write_bytes(b"source B")
            selected = [a, b] if cooling else [a]
            cores = [3]
            jobs = viewer.SentryPreviewJobs()
            procs = []
            def launch(args, **kwargs):
                tmp = Path(args[-1])
                tmp.write_bytes(b"partial")
                proc = Mock()
                proc.poll.return_value = None
                def wait(timeout=None):
                    if timeout is None:
                        return 0
                    if not proc.send_signal.called:
                        if cooling:
                            cores[0] = 0
                        else:
                            selected[:] = [b if selected == [a] else a]
                        raise subprocess.TimeoutExpired(args, timeout)
                    assert tmp.read_bytes() == b"partial"
                    tmp.write_bytes(b"finished")
                    proc.poll.return_value = 0
                    return 0
                proc.wait.side_effect = wait
                procs.append(proc)
                return proc

            with (patch.object(viewer, "preview_cores", side_effect=lambda: cores[0]),
                  patch.object(viewer, "live_keys", side_effect=lambda: selected.copy()),
                  patch.object(viewer.os, "sched_getaffinity", return_value={4,5,6}, create=True),
                  patch.object(viewer, "signal", types.SimpleNamespace(SIGSTOP=19, SIGCONT=18)),
                  patch.object(viewer.subprocess, "Popen", side_effect=launch)):
                def encode(key):
                    return viewer.get_variant(*key, slot=False, wanted=lambda: key in selected, jobs=jobs)
                for key in (a, b):
                    self.assertEqual(encode(key), key[0])
                    self.assertFalse(viewer._variant_ready(*key))
                    self.assertEqual(Path(jobs.stopped[key][1]).read_bytes(), b"partial")
                    jobs.prune(selected)
                    self.assertIn(key, jobs.stopped)
                    if cooling:
                        proc = jobs.stopped[key][0]
                        self.assertEqual(encode(key), key[0])
                        self.assertEqual(proc.send_signal.call_count, 1)
                        self.assertIs(jobs.stopped[key][0], proc)
                        cores[0] = 3
                self.assertEqual(Path(encode(a)).read_bytes(), b"finished")
                self.assertEqual(len(procs), 2)
                self.assertEqual([call.args for call in procs[0].send_signal.call_args_list], [(19,), (18,)])
                procs[0].kill.assert_not_called()
                jobs.prune([])
                procs[1].kill.assert_called_once()
                self.assertFalse(jobs.stopped)
                self.assertFalse(list(Path(viewer.RES_DIR).glob("*.tmp")))


if __name__ == "__main__":
    unittest.main()
