#!/usr/bin/env python3
"""Install the verified bundled FFmpeg tools at fixed system paths."""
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
import tempfile

FFMPEG = '/usr/bin/ffmpeg'
FFPROBE = '/usr/bin/ffprobe'
REQUIRED_FILTERS = ('scale', 'pad', 'fps', 'xstack', 'setsar', 'subtitles')
BUNDLE = Path(__file__).resolve().parents[1] / 'media'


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


def install():
    if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
        raise MediaError('视频依赖安装仅支持 F50 ARM64 Linux')
    if os.geteuid() != 0:
        raise MediaError('请用 root 执行')
    if not Path('/etc/rc.common').is_file():
        raise MediaError('视频依赖安装需要 OpenWrt 固件')
    files = check_bundle()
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
            verify_installed()
        except BaseException:
            for name in reversed(replaced):
                if name in saved:
                    saved[name].replace(targets[name])
                else:
                    targets[name].unlink()
            raise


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
    mode.add_argument('--bundle-check', action='store_true', help='检查随包视频工具，不安装')
    mode.add_argument('--verify-installed', action='store_true', help='核对安装文件与随包版本')
    args = parser.parse_args(argv)
    try:
        if args.install:
            install()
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
