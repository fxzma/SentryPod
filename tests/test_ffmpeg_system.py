"""Check bundled media installation and rollback in a temporary filesystem."""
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
        bundle = root / 'media'
        bundle.mkdir()
        targets = root / 'usr/bin'
        targets.mkdir(parents=True)
        files = {}
        for name in ('ffmpeg', 'ffprobe'):
            data = b'\x7fELF\x02\x01' + bytes(12) + b'\xb7\x00' + name.encode()
            (bundle / name).write_bytes(data)
            files[name] = dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        (bundle / 'manifest.json').write_text(json.dumps(dict(platform='aarch64-linux', files=files)), encoding='utf-8')
        self.enterContext(patch.object(self.module, 'BUNDLE', bundle))
        self.enterContext(patch.object(self.module, 'FFMPEG', str(targets / 'ffmpeg')))
        self.enterContext(patch.object(self.module, 'FFPROBE', str(targets / 'ffprobe')))
        self.enterContext(patch.object(self.module.platform, 'system', return_value='Linux'))
        self.enterContext(patch.object(self.module.platform, 'machine', return_value='aarch64'))
        self.enterContext(patch.object(self.module.os, 'geteuid', return_value=0, create=True))
        original = Path.is_file
        self.enterContext(patch.object(Path, 'is_file', lambda p: p.as_posix() == '/etc/rc.common' or original(p)))
        return bundle, targets

    def test_bundle_install_replaces_both_tools_without_package_manager(self):
        bundle, targets = self.prepare_install()
        for name in ('ffmpeg', 'ffprobe'):
            (targets / name).write_bytes(b'old tool')
        with patch.object(self.module, 'check') as check, patch.object(self.module.subprocess, 'run') as command:
            self.module.install()
        command.assert_not_called()
        self.assertEqual(check.call_count, 2)
        for name in ('ffmpeg', 'ffprobe'):
            self.assertEqual((targets / name).read_bytes(), (bundle / name).read_bytes())
        self.assertEqual(sorted(p.name for p in targets.iterdir()), ['ffmpeg', 'ffprobe'])

    def test_corrupt_bundle_leaves_installed_tools_untouched(self):
        bundle, targets = self.prepare_install()
        (targets / 'ffmpeg').write_bytes(b'working encoder')
        (bundle / 'ffprobe').write_bytes(b'corrupt')
        with self.assertRaisesRegex(self.module.MediaError, '校验失败'):
            self.module.install()
        self.assertEqual((targets / 'ffmpeg').read_bytes(), b'working encoder')
        self.assertFalse((targets / 'ffprobe').exists())

    def test_failed_installed_check_restores_both_original_tools(self):
        bundle, targets = self.prepare_install()
        for name in ('ffmpeg', 'ffprobe'):
            (targets / name).write_bytes(('old ' + name).encode())
        with patch.object(self.module, 'check', side_effect=[None, self.module.MediaError('decode failed')]):
            with self.assertRaisesRegex(self.module.MediaError, 'decode failed'):
                self.module.install()
        for name in ('ffmpeg', 'ffprobe'):
            self.assertEqual((targets / name).read_bytes(), ('old ' + name).encode())
        self.assertEqual(sorted(p.name for p in targets.iterdir()), ['ffmpeg', 'ffprobe'])

    def test_replaced_system_binary_is_detected(self):
        bundle, targets = self.prepare_install()
        with patch.object(self.module, 'check'):
            self.module.install()
            (targets / 'ffprobe').write_bytes(b'package manager replacement')
            with self.assertRaisesRegex(self.module.MediaError, '已安装的视频工具校验失败'):
                self.module.verify_installed()

    def test_wrong_architecture_is_rejected_even_with_valid_hash(self):
        bundle, targets = self.prepare_install()
        path = bundle / 'ffmpeg'
        data = bytearray(path.read_bytes())
        data[18:20] = b'\x3e\x00'  # EM_X86_64
        path.write_bytes(data)
        manifest = json.loads((bundle / 'manifest.json').read_text(encoding='utf-8'))
        manifest['files']['ffmpeg']['sha256'] = hashlib.sha256(data).hexdigest()
        (bundle / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaisesRegex(self.module.MediaError, 'AArch64 ELF'):
            self.module.install()
        self.assertEqual(list(targets.iterdir()), [])

    def test_failed_fresh_install_removes_new_tools(self):
        bundle, targets = self.prepare_install()
        with patch.object(self.module, 'check', side_effect=[None, self.module.MediaError('decode failed')]):
            with self.assertRaisesRegex(self.module.MediaError, 'decode failed'):
                self.module.install()
        self.assertEqual(list(targets.iterdir()), [])

    def test_package_keeps_video_tools_outside_application_runtime(self):
        spec = importlib.util.spec_from_file_location('package', REPO / 'scripts/build-offline-package.py')
        package = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(package)
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        runtime = root / 'runtime'
        files = {}
        for name in ('bin/ffmpeg', 'bin/ffprobe', 'certs/cacert.pem', 'licenses/NOTICE.md'):
            path = runtime / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = name.encode()
            path.write_bytes(data)
            files[name] = dict(size=len(data), sha256=hashlib.sha256(data).hexdigest())
        manifest = dict(platform='aarch64-linux-musl', python='3.13', ffmpeg='7.0.2-static', dependencies=[], files=files)
        (runtime / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        def git(args):
            return b'test-commit' if 'rev-parse' in args else b''
        output = root / 'package.tar.gz'
        with patch.object(package.subprocess, 'check_output', side_effect=git), contextlib.redirect_stdout(io.StringIO()):
            package.build(root, runtime, output)
        with tarfile.open(output) as archive:
            names = archive.getnames()
            for name in ('ffmpeg', 'ffprobe'):
                self.assertIn('sentrypod/media/' + name, names)
                self.assertNotIn('sentrypod/runtime/bin/' + name, names)
            bundled = json.load(archive.extractfile('sentrypod/media/manifest.json'))
            self.assertEqual(set(bundled['files']), {'ffmpeg', 'ffprobe'})
            runtime_manifest = json.load(archive.extractfile('sentrypod/runtime/manifest.json'))
            self.assertNotIn('bin/ffmpeg', runtime_manifest['files'])

    def test_default_check_does_not_install_packages(self):
        with patch.object(self.module, 'install') as install, patch.object(self.module, 'check') as check:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.module.main([]), 0)
        install.assert_not_called()
        check.assert_called_once()

    def test_ensure_upgrades_legacy_system_ffmpeg_best_effort_without_breaking_offline(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        empty_bundle = root / 'no-media'
        self.enterContext(patch.object(self.module, 'BUNDLE', empty_bundle))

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
             patch.object(self.module, 'install_from_archive') as dl:
            self.assertEqual(self.module.ensure(allow_download=True), 'downloaded')
        dl.assert_called_once()

        # 3. If online upgrade fails (e.g. blocked network), keep working system FFmpeg without aborting install
        err_buf = io.StringIO()
        with patch.object(self.module, 'check'), \
             patch.object(self.module, 'has_hls_segment_options', return_value=False), \
             patch.object(self.module, 'install_from_archive', side_effect=self.module.MediaError('network down')), \
             contextlib.redirect_stderr(err_buf):
            self.assertEqual(self.module.ensure(allow_download=True), 'system')
        self.assertIn('hls_segment_options', err_buf.getvalue())

        # 4. Offline (--no-download) with legacy system FFmpeg 4.x still succeeds cleanly
        err_buf2 = io.StringIO()
        with patch.object(self.module, 'check'), \
             patch.object(self.module, 'has_hls_segment_options', return_value=False), \
             patch.object(self.module, 'install_from_archive') as dl, \
             contextlib.redirect_stderr(err_buf2):
            self.assertEqual(self.module.ensure(allow_download=False), 'system')
        dl.assert_not_called()
        self.assertIn('hls_segment_options', err_buf2.getvalue())


if __name__ == '__main__':
    unittest.main()
