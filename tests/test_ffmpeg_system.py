"""Check system FFmpeg validation, multi-mirror upgrade, and archive atomic rollback."""
import contextlib
import importlib.util
import io
import hashlib
import json
from pathlib import Path
import tempfile
import tarfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]


class SystemMediaTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('system_media', REPO / 'scripts/ffmpeg-system.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def installed_tools(self, missing=None):
        self.enterContext(patch.object(Path, 'is_file', lambda p: p.as_posix() != missing))
        self.enterContext(patch.object(self.module.os, 'access', return_value=True))

    def command_result(self, command, **kwargs):
        if '-encoders' in command:
            return ' V..... libx264 H.264 encoder\n'
        if '-decoders' in command:
            return ' V..... h264 H.264 decoder\n'
        if '-filters' in command:
            return ''.join(' %s V->V\n' % name for name in self.module.REQUIRED_FILTERS)
        if '-show_entries' in command:
            return json.dumps({'streams': [{'codec_name': 'h264', 'width': 64, 'height': 64}]})
        return ''

    def test_missing_ffprobe_is_reported_even_with_ffmpeg_available(self):
        self.installed_tools('/usr/bin/ffprobe')
        with patch.object(self.module, 'run', side_effect=self.command_result):
            with self.assertRaisesRegex(self.module.MediaError, '/usr/bin/ffprobe'):
                self.module.check()

    def test_missing_export_filter_is_reported(self):
        self.installed_tools()
        with patch.object(self.module, 'run', return_value=' scale V->V\n'):
            with self.assertRaisesRegex(self.module.MediaError, '滤镜 pad'):
                self.module.check()

    def test_hardware_wrapper_does_not_count_as_software_h264_decoder(self):
        self.installed_tools()
        def command_result(command, **kwargs):
            if '-decoders' in command:
                return ' V..... h264_v4l2m2m (codec h264)\n'
            return self.command_result(command)
        with patch.object(self.module, 'run', side_effect=command_result):
            with self.assertRaisesRegex(self.module.MediaError, '解码器 h264'):
                self.module.check()

    def test_probe_must_recognize_encoded_video(self):
        self.installed_tools()
        def command_result(command, **kwargs):
            if '-show_entries' in command:
                return '{"streams": []}'
            return self.command_result(command)
        with patch.object(self.module, 'run', side_effect=command_result):
            with self.assertRaisesRegex(self.module.MediaError, 'FFprobe'):
                self.module.check()

    def test_check_uses_system_paths_for_encoding_probe_and_decode(self):
        self.installed_tools()
        with patch.object(self.module, 'run', side_effect=self.command_result) as command:
            self.module.check()
        calls = [c.args[0] for c in command.call_args_list]
        self.assertTrue(all(c[0] in ('/usr/bin/ffmpeg', '/usr/bin/ffprobe') for c in calls))
        self.assertTrue(any('libx264' in c for c in calls))
        self.assertTrue(any('-show_entries' in c for c in calls))
        self.assertEqual(calls[-1][-3:], ['-f', 'null', '-'])

    def prepare_install(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        targets = root / 'usr/bin'
        targets.mkdir(parents=True)
        self.enterContext(patch.object(self.module, 'FFMPEG', str(targets / 'ffmpeg')))
        self.enterContext(patch.object(self.module, 'FFPROBE', str(targets / 'ffprobe')))
        self.enterContext(patch.object(self.module.platform, 'system', return_value='Linux'))
        self.enterContext(patch.object(self.module.platform, 'machine', return_value='aarch64'))
        self.enterContext(patch.object(self.module.os, 'geteuid', return_value=0, create=True))
        original = Path.is_file
        self.enterContext(patch.object(Path, 'is_file', lambda p: p.as_posix() == '/etc/rc.common' or original(p)))
        return root, targets

    def _build_archive(self, root, name='ffmpeg-test.tar.gz', arch=b'\xb7\x00'):
        archive = root / name
        payloads = {}
        with tarfile.open(archive, 'w:gz') as tf:
            for tool in ('ffmpeg', 'ffprobe'):
                data = b'\x7fELF\x02\x01' + bytes(12) + arch + (tool * 4).encode()
                payloads[tool] = data
                info = tarfile.TarInfo('ffmpeg-7.0.2-arm64-static/' + tool)
                info.size = len(data)
                info.mode = 0o755
                tf.addfile(info, io.BytesIO(data))
        return archive, payloads

    def test_archive_install_rolls_back_original_tools_on_post_replace_failure(self):
        root, targets = self.prepare_install()
        archive, _ = self._build_archive(root)
        for name in ('ffmpeg', 'ffprobe'):
            (targets / name).write_bytes(('old ' + name).encode())
        with patch.object(self.module, 'check', side_effect=[None, self.module.MediaError('decode failed')]), \
             patch.object(self.module, 'has_hls_segment_options', return_value=True), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(self.module.MediaError, 'decode failed'):
                self.module.install_from_local_archive(archive)
        for name in ('ffmpeg', 'ffprobe'):
            self.assertEqual((targets / name).read_bytes(), ('old ' + name).encode())
        self.assertEqual(sorted(p.name for p in targets.iterdir()), ['ffmpeg', 'ffprobe'])

    def test_wrong_architecture_archive_is_rejected_before_replace(self):
        root, targets = self.prepare_install()
        archive, _ = self._build_archive(root, arch=b'\x3e\x00')  # EM_X86_64
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(self.module.MediaError, 'AArch64 ELF'):
                self.module.install_from_local_archive(archive)
        self.assertEqual(list(targets.iterdir()), [])

    def test_failed_fresh_archive_install_removes_new_tools(self):
        root, targets = self.prepare_install()
        archive, _ = self._build_archive(root)
        with patch.object(self.module, 'check', side_effect=[None, self.module.MediaError('decode failed')]), \
             patch.object(self.module, 'has_hls_segment_options', return_value=True), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(self.module.MediaError, 'decode failed'):
                self.module.install_from_local_archive(archive)
        self.assertEqual(list(targets.iterdir()), [])

    def test_default_check_and_flag_do_not_download_or_install(self):
        with patch.object(self.module, 'install_from_candidates') as dl, patch.object(self.module, 'check') as check:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.module.main([]), 0)
                self.assertEqual(self.module.main(['--check']), 0)
        dl.assert_not_called()
        self.assertEqual(check.call_count, 2)

    def test_ensure_upgrades_legacy_system_ffmpeg_best_effort_without_breaking_offline(self):
        # 1. Compliant modern system FFmpeg (with hls_segment_options) is reused directly
        with patch.object(self.module, 'check') as chk, \
             patch.object(self.module, 'has_hls_segment_options', return_value=True), \
             patch.object(self.module, 'install_from_archive') as dl:
            self.assertEqual(self.module.ensure(allow_download=True), 'system')
        chk.assert_called_once()
        dl.assert_not_called()

        # 2. Legacy system FFmpeg 4.x without hls_segment_options upgrades automatically when online
        with patch.object(self.module, 'check'), \
             patch.object(self.module, 'has_hls_segment_options', return_value=False), \
             patch.object(self.module, 'install_from_candidates') as dl:
            self.assertEqual(self.module.ensure(allow_download=True), 'downloaded')
        dl.assert_called_once()

        # 3. If online upgrade fails (e.g. blocked network), keep working system FFmpeg without aborting install
        err_buf = io.StringIO()
        with patch.object(self.module, 'check'), \
             patch.object(self.module, 'has_hls_segment_options', return_value=False), \
             patch.object(self.module, 'install_from_candidates', side_effect=self.module.MediaError('network down')), \
             contextlib.redirect_stderr(err_buf):
            self.assertEqual(self.module.ensure(allow_download=True), 'system')
        self.assertIn('hls_segment_options', err_buf.getvalue())

        # 4. Offline (--no-download) with legacy system FFmpeg 4.x still succeeds cleanly
        err_buf2 = io.StringIO()
        with patch.object(self.module, 'check'), \
             patch.object(self.module, 'has_hls_segment_options', return_value=False), \
             patch.object(self.module, 'install_from_candidates') as dl, \
             contextlib.redirect_stderr(err_buf2):
            self.assertEqual(self.module.ensure(allow_download=False), 'system')
        dl.assert_not_called()
        self.assertIn('hls_segment_options', err_buf2.getvalue())

        # 5. Explicit force_upgrade=True (--upgrade-static) fails loud so Web UI gets real error
        with patch.object(self.module, 'install_from_candidates', side_effect=self.module.MediaError('all mirrors failed')):
            with self.assertRaisesRegex(self.module.MediaError, 'all mirrors failed'):
                self.module.ensure(allow_download=True, force_upgrade=True)

    def test_download_candidates_order_and_multi_mirror_failover(self):
        with patch.dict(self.module.os.environ, {'TSF_FFMPEG_MIRROR': 'https://mirror.cn/assets'}, clear=False):
            cands = self.module.download_candidates()
        urls = [u for u, _ in cands]
        self.assertEqual(urls[0], 'https://mirror.cn/assets/' + self.module.DEFAULT_ASSET_NAME)
        self.assertTrue(urls[1].startswith('https://ghfast.top/https://github.com/fxzma/SentryPod/releases/download/ffmpeg-arm64-7.0.2/'))
        self.assertIn('https://github.com/fxzma/SentryPod/releases/download/ffmpeg-arm64-7.0.2/' + self.module.DEFAULT_ASSET_NAME, urls)
        self.assertEqual(urls[-1], self.module.DEFAULT_STATIC_URL)
        # Pinned SHA-256 applies to fixed asset mirrors, empty for rolling upstream fallback
        self.assertEqual(cands[0][1], self.module.DEFAULT_ASSET_SHA256)
        self.assertEqual(cands[1][1], self.module.DEFAULT_ASSET_SHA256)
        self.assertEqual(cands[-1][1], '')

        # Failover: first mirror fails (HTML/bad SHA), second mirror succeeds
        tried = []
        def fake_dl(url, expected_sha256='', **kw):
            tried.append((url, expected_sha256))
            if len(tried) == 1:
                raise self.module.MediaError('bad mirror')
        with patch.object(self.module, 'install_from_archive', side_effect=fake_dl), \
             contextlib.redirect_stdout(io.StringIO()):
            winner = self.module.install_from_candidates([('https://m1/a.tar.xz', 'abc'), ('https://m2/a.tar.xz', 'abc')])
        self.assertEqual(winner, 'https://m2/a.tar.xz')
        self.assertEqual(len(tried), 2)

    def test_install_from_local_archive_validates_sha_elf_and_hls_opts(self):
        root, targets = self.prepare_install()
        archive, _ = self._build_archive(root)
        good_sha = hashlib.sha256(archive.read_bytes()).hexdigest()

        # 1. Wrong SHA-256 rejected before extraction
        with self.assertRaisesRegex(self.module.MediaError, 'SHA-256'), contextlib.redirect_stdout(io.StringIO()):
            self.module.install_from_local_archive(archive, expected_sha256='0' * 64)

        # 2. Legacy FFmpeg missing hls_segment_options rejected when require_hls_opts=True
        with patch.object(self.module, 'check'), \
             patch.object(self.module, 'has_hls_segment_options', return_value=False), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(self.module.MediaError, 'hls_segment_options'):
                self.module.install_from_local_archive(archive, expected_sha256=good_sha, require_hls_opts=True)
        self.assertEqual(list(targets.iterdir()), [])

        # 3. Valid modern archive installs atomically via file:// URL too
        with patch.object(self.module, 'check'), \
             patch.object(self.module, 'has_hls_segment_options', return_value=True), \
             contextlib.redirect_stdout(io.StringIO()):
            self.module.install_from_archive(archive.as_uri(), expected_sha256=good_sha, require_hls_opts=True)
        self.assertEqual(sorted(p.name for p in targets.iterdir()), ['ffmpeg', 'ffprobe'])


if __name__ == '__main__':
    unittest.main()
