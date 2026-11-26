"""回归: tesla-sync.sh 在没有音频要写时不得弹出/恢复车机 U 盘。

历史 bug: 脚本由 cron 每 10 分钟执行, 无论 boombox-queue 是否为空, 都会
"停止导出 -> 挂载镜像 -> 恢复导出", 主机(车机/电脑)看到 U 盘被弹出又插回。
用户导出视频(耗时数分钟)撞上这个窗口就掉盘。修复把 has_audio 检查提前到
第一次触碰 UDC 之前, 无音频直接退出。
本测试用纯静态分析, 不需要真机 / root / chroot, 跨平台可跑。
"""
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "tesla-sync.sh"


class TestUsbNoEmptyEject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = SCRIPT.read_bytes()
        cls.text = cls.raw.decode("utf-8")
        cls.lines = cls.text.splitlines()

    def _line(self, needle):
        for i, ln in enumerate(self.lines):
            if needle in ln:
                return i
        self.fail("脚本里找不到: %s" % needle)

    def test_script_uses_unix_lf_line_endings(self):
        self.assertNotIn(b"\r\n", self.raw, "Shell 脚本必须保持 LF 换行, 避免 OpenWrt sh 报错")

    def test_no_audio_early_exit_before_first_udc_write(self):
        eject = self._line('echo "" > "$GADGET/UDC"')
        early = self._line("skip without touching USB")
        self.assertLess(early, eject,
                        "NO-AUDIO 早退必须在停止导出(UDC 写空)之前, 否则仍会空弹一次 U 盘")
        block = "\n".join(self.lines[early:early + 3])
        self.assertIn("exit 0", block, "NO-AUDIO 分支必须立即 exit 0")

    def test_has_audio_check_is_before_idle_log(self):
        detect = self._line("has_audio=0")
        log = self._line("=== sync start")
        self.assertLess(detect, log, "has_audio 检查应在 sync start 日志之前")

    def test_no_duplicate_has_audio_recheck_after_mount(self):
        mount = self._line("mount -t exfat")
        occurrences = [i for i, ln in enumerate(self.lines) if "has_audio=0" in ln]
        self.assertEqual(len(occurrences), 1, "has_audio 只应初始化一次")
        self.assertLess(occurrences[0], mount)

    def test_restore_still_exists_for_audio_path(self):
        self.assertIn("export restored", self.text)
        self.assertIn("restore", self.text)


if __name__ == "__main__":
    unittest.main()
