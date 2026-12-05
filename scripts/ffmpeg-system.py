#!/usr/bin/env python3
"""Verify and install AArch64 FFmpeg/FFprobe binaries at fixed system paths."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

FFMPEG = '/usr/bin/ffmpeg'
FFPROBE = '/usr/bin/ffprobe'
REQUIRED_FILTERS = ('scale', 'pad', 'fps', 'xstack', 'setsar', 'subtitles')
BUNDLE = Path(__file__).resolve().parents[1] / 'media'
DEFAULT_STATIC_URL = 'https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-arm64-static.tar.xz'


class MediaError(RuntimeError):
    pass


def run(command, timeout=60):
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except OSError as exc:
        raise MediaError('%s 无法运行：%s' % (command[0], exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError('%s 执行超时' % command[0]) from exc
    if result.returncode:
        detail = (result.stderr.strip() or result.stdout.strip())[-1500:]
        raise MediaError('%s 失败（退出码 %d）：%s' % (command[0], result.returncode, detail))
    return result.stdout


def bundle_files():
    if not (BUNDLE / 'manifest.json').is_file():
        raise MediaError('缺少视频运行包，请使用完整安装包')
    manifest = json.loads((BUNDLE / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('platform') != 'aarch64-linux' or set(manifest['files']) != {'ffmpeg', 'ffprobe'}:
        raise MediaError('视频运行包不完整或平台不匹配')
    files = {}
    for name, info in manifest['files'].items():
        path = BUNDLE / name
        if not path.is_file() or path.is_symlink():
            raise MediaError('视频运行包缺少文件：' + name)
        data = path.read_bytes()
        if len(data) != info['size'] or hashlib.sha256(data).hexdigest() != info['sha256']:
            raise MediaError('视频运行包校验失败：' + name)
        # ELF64, little endian, EM_AARCH64. ARM64 and aarch64 name the same ISA.
        if data[:6] != b'\x7fELF\x02\x01' or data[18:20] != b'\xb7\x00':
            raise MediaError('视频工具不是 AArch64 ELF：' + name)
        files[name] = path
    return files


def check_bundle():
    files = bundle_files()
    check(str(files['ffmpeg']), str(files['ffprobe']))
    return files


def _atomic_install_pair(files, verify_fn=None):
    targets = {'ffmpeg': Path(FFMPEG), 'ffprobe': Path(FFPROBE)}
    required = sum(path.stat().st_size for path in files.values())
    required += sum(path.stat().st_size for path in targets.values() if path.is_file())
    if shutil.disk_usage(Path(FFMPEG).parent).free < required + (16 << 20):
        raise MediaError('/usr/bin 所在分区空闲空间不足')
    # Stage on the destination filesystem; a failed replacement restores both tools.
    with tempfile.TemporaryDirectory(prefix='.tsf-media-', dir=Path(FFMPEG).parent) as directory:
        stage = Path(directory)
        saved = {}
        replaced = []
        try:
            for name, target in targets.items():
                if target.is_symlink() or (target.exists() and not target.is_file()):
                    raise MediaError('视频工具目标不是普通文件：' + str(target))
                if target.exists():
                    backup = stage / (name + '.old')
                    shutil.copy2(target, backup)
                    saved[name] = backup
                temporary = stage / name
                shutil.copyfile(files[name], temporary)
                os.chmod(temporary, 0o755)
            for name, target in targets.items():
                (stage / name).replace(target)
                replaced.append(name)
            (verify_fn or check)()
        except BaseException:
            for name in reversed(replaced):
                if name in saved:
                    saved[name].replace(targets[name])
                else:
                    targets[name].unlink()
            raise


def _check_arm64_elf(path, label):
    data = path.read_bytes()[:20]
    if len(data) < 20 or data[:6] != b'\x7fELF\x02\x01' or data[18:20] != b'\xb7\x00':
        raise MediaError('视频工具不是 AArch64 ELF：' + label)


def install():
    if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
        raise MediaError('视频依赖安装仅支持 F50 ARM64 Linux')
    if os.geteuid() != 0:
        raise MediaError('请用 root 执行')
    if not Path('/etc/rc.common').is_file():
        raise MediaError('视频依赖安装需要 OpenWrt 固件')
    files = check_bundle()
    _atomic_install_pair(files, verify_fn=verify_installed)


def install_from_archive(url, expected_sha256=''):
    """Download an ARM64 static FFmpeg tar.xz/tar.gz, validate ELF & codecs, and install atomically."""
    if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
        raise MediaError('视频依赖安装仅支持 F50 ARM64 Linux')
    if os.geteuid() != 0:
        raise MediaError('请用 root 执行')
    if not Path('/etc/rc.common').is_file():
        raise MediaError('视频依赖安装需要 OpenWrt 固件')
    with tempfile.TemporaryDirectory(prefix='tsf-ffmpeg-dl-') as tmpdir:
        tmp = Path(tmpdir)
        archive = tmp / 'ffmpeg-static.tar'
        req = urllib.request.Request(url, headers={'User-Agent': 'f50-bootstrap/1.0'})
        hasher = hashlib.sha256()
        try:
            with urllib.request.urlopen(req, timeout=120) as resp, archive.open('wb') as out:
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    out.write(chunk)
                    hasher.update(chunk)
        except Exception as exc:
            raise MediaError('下载静态 FFmpeg 失败（%s）：%s' % (url, exc)) from exc
        if expected_sha256 and hasher.hexdigest().lower() != expected_sha256.strip().lower():
            raise MediaError('静态 FFmpeg 下载包 SHA-256 校验失败')
        extracted = {}
        try:
            with tarfile.open(archive, 'r:*') as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    base = Path(member.name).name
                    if base in ('ffmpeg', 'ffprobe') and base not in extracted:
                        target = tmp / base
                        with tf.extractfile(member) as src, target.open('wb') as dst:
                            shutil.copyfileobj(src, dst)
                        os.chmod(target, 0o755)
                        _check_arm64_elf(target, base)
                        extracted[base] = target
        except MediaError:
            raise
        except Exception as exc:
            raise MediaError('解压静态 FFmpeg 失败：%s' % exc) from exc
        if set(extracted) != {'ffmpeg', 'ffprobe'}:
            raise MediaError('下载包中缺少 ffmpeg 或 ffprobe 可执行文件')
        check(str(extracted['ffmpeg']), str(extracted['ffprobe']))
        _atomic_install_pair(extracted, verify_fn=check)


def has_hls_segment_options(ffmpeg=None):
    ffmpeg = ffmpeg or FFMPEG
    try:
        out = run([ffmpeg, '-hide_banner', '-h', 'muxer=hls'], timeout=15)
    except MediaError:
        return False
    return 'hls_segment_options' in out


def ensure(download_url='', expected_sha256='', allow_download=True):
    """Ensure compliant /usr/bin/ffmpeg & /usr/bin/ffprobe exist (bundle -> system -> download)."""
    if (BUNDLE / 'manifest.json').is_file():
        install()
        return 'bundle'
    url = (download_url or os.environ.get('TSF_FFMPEG_URL') or DEFAULT_STATIC_URL).strip()
    sha = (expected_sha256 or os.environ.get('TSF_FFMPEG_SHA256') or '').strip()
    try:
        check()
    except MediaError:
        if not allow_download:
            raise
        install_from_archive(url, expected_sha256=sha)
        return 'downloaded'
    if has_hls_segment_options():
        return 'system'
    if allow_download:
        try:
            install_from_archive(url, expected_sha256=sha)
            return 'downloaded'
        except MediaError as exc:
            print(
                '提示：系统 FFmpeg 缺少 hls_segment_options（版本低于 5.0），自动升级静态构建失败（%s）；'
                '将保留现有系统版，硬件混合加速将自动限制为「温度最低」纯硬解。' % exc,
                file=sys.stderr,
            )
            return 'system'
    print(
        '提示：系统 FFmpeg 缺少 hls_segment_options（版本低于 5.0），硬件混合加速将自动限制为「温度最低」纯硬解。',
        file=sys.stderr,
    )
    return 'system'


def check(ffmpeg=None, ffprobe=None):
    ffmpeg = ffmpeg or FFMPEG
    ffprobe = ffprobe or FFPROBE
    for binary in (ffmpeg, ffprobe):
        if not Path(binary).is_file() or not os.access(binary, os.X_OK):
            raise MediaError('缺少可执行文件：' + binary)
        run([binary, '-version'], timeout=20)
    missing = []
    encoders = run([ffmpeg, '-hide_banner', '-encoders'])
    decoders = run([ffmpeg, '-hide_banner', '-decoders'])
    if not re.search(r'^\s*\S+\s+libx264\s', encoders, re.MULTILINE):
        missing.append('编码器 libx264')
    if not re.search(r'^\s*\S+\s+h264\s', decoders, re.MULTILINE):
        missing.append('解码器 h264')
    filters = run([ffmpeg, '-hide_banner', '-filters'])
    for name in REQUIRED_FILTERS:
        if not re.search(r'\s' + name + r'\s', filters):
            missing.append('滤镜 ' + name)
    if missing:
        raise MediaError('系统 FFmpeg 缺少：' + '、'.join(missing))
    with tempfile.TemporaryDirectory(prefix='tsf-ffmpeg-check-') as directory:
        video = str(Path(directory) / 'check.mp4')
        run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
             'color=size=64x64:rate=1', '-frames:v', '1', '-threads', '1',
             '-c:v', 'libx264', '-pix_fmt', 'yuv420p', video])
        data = json.loads(run([ffprobe, '-v', 'error', '-select_streams', 'v:0',
                              '-show_entries', 'stream=codec_name,width,height', '-of', 'json', video]))
        streams = data.get('streams', [])
        if len(streams) != 1 or (streams[0].get('codec_name'), streams[0].get('width'),
                                 streams[0].get('height')) != ('h264', 64, 64):
            raise MediaError('FFprobe 未能正确识别 H.264 检查文件')
        run([ffmpeg, '-nostdin', '-v', 'error', '-i', video, '-f', 'null', '-'])


def verify_installed():
    files = bundle_files()
    for name, target in (('ffmpeg', FFMPEG), ('ffprobe', FFPROBE)):
        if hashlib.sha256(Path(target).read_bytes()).digest() != hashlib.sha256(files[name].read_bytes()).digest():
            raise MediaError('已安装的视频工具校验失败：' + target)
    check()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--install', action='store_true', help='安装随包视频工具到 /usr/bin 并检查')
    mode.add_argument('--ensure', action='store_true', help='确保系统具备达标 FFmpeg（优先随包 -> 复用达标系统版 -> 下载静态包）')
    mode.add_argument('--bundle-check', action='store_true', help='检查随包视频工具，不安装')
    mode.add_argument('--verify-installed', action='store_true', help='核对安装文件与随包版本')
    parser.add_argument('--url', default='', help='与 --ensure 搭配使用，指定 ARM64 静态 FFmpeg tar.xz/tar.gz 地址')
    parser.add_argument('--sha256', default='', help='与 --ensure --url 搭配使用，校验下载包 SHA-256')
    parser.add_argument('--no-download', action='store_true', help='与 --ensure 搭配使用，仅检查随包或系统版，不联网下载')
    args = parser.parse_args(argv)
    try:
        if args.install:
            install()
        elif args.ensure:
            source = ensure(download_url=args.url, expected_sha256=args.sha256, allow_download=not args.no_download)
            print('系统 FFmpeg/FFprobe 已就绪（来源：%s）。' % source)
            return 0
        elif args.bundle_check:
            check_bundle()
        elif args.verify_installed:
            verify_installed()
        else:
            check()
    except (MediaError, OSError, ValueError, KeyError, TypeError) as exc:
        print('视频依赖检查失败：%s' % exc, file=sys.stderr)
        return 1
    print('视频依赖检查通过。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
