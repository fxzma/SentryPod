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
import urllib.parse
import urllib.request

FFMPEG = '/usr/bin/ffmpeg'
FFPROBE = '/usr/bin/ffprobe'
REQUIRED_FILTERS = ('scale', 'pad', 'fps', 'xstack', 'setsar', 'subtitles')
BUNDLE = Path(__file__).resolve().parents[1] / 'media'

DEFAULT_REPO = 'fxzma/SentryPod'
DEFAULT_ASSET_TAG = 'ffmpeg-arm64-7.0.2'
DEFAULT_ASSET_NAME = 'ffmpeg-arm64-7.0.2-static.tar.xz'
DEFAULT_ASSET_SHA256 = '8ffc73af841d181b69a9fdefb0589eb3fcb7620e392cff1c8437cba580e5cdf7'
DEFAULT_MIRROR_PREFIXES = (
    'https://ghfast.top/',
    'https://gh-proxy.org/',
    'https://gh-proxy.com/',
    'https://ghproxy.net/',
)
DEFAULT_STATIC_URL = 'https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-arm64-static.tar.xz'
MAX_ARCHIVE_BYTES = 96 << 20
MAX_BINARY_BYTES = 128 << 20


class MediaError(RuntimeError):
    pass


def _emit_progress(stage, detail, progress_cb=None):
    msg = '[ffmpeg:%s] %s' % (stage, detail)
    if progress_cb is not None:
        try:
            progress_cb(stage, detail)
        except Exception:
            pass
    print(msg, flush=True)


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


def _assert_target_platform():
    if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
        raise MediaError('视频依赖安装仅支持 F50 ARM64 Linux')
    if os.geteuid() != 0:
        raise MediaError('请用 root 执行')
    if not Path('/etc/rc.common').is_file():
        raise MediaError('视频依赖安装需要 OpenWrt 固件')


def _pick_work_parent(min_free_bytes=160 << 20):
    """Prefer a spacious writable directory on the target filesystem instead of filling /tmp tmpfs."""
    candidates = [
        Path(FFMPEG).parent,
        Path('/opt/tesla-sentry'),
        Path('/mnt/mmc/tesla-sentry/cache'),
        Path(tempfile.gettempdir()),
    ]
    for cand in candidates:
        try:
            if cand.is_dir() and os.access(str(cand), os.W_OK):
                if shutil.disk_usage(str(cand)).free >= min_free_bytes:
                    return str(cand)
        except OSError:
            continue
    return None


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
    _assert_target_platform()
    files = check_bundle()
    _atomic_install_pair(files, verify_fn=verify_installed)


def _sha256_file(path):
    hasher = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while True:
            chunk = stream.read(262144)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _extract_and_install_archive(archive_path, expected_sha256='', require_hls_opts=True, progress_cb=None):
    archive = Path(archive_path)
    if not archive.is_file():
        raise MediaError('离线 FFmpeg 安装包不存在：' + str(archive))
    size = archive.stat().st_size
    if size <= 0 or size > MAX_ARCHIVE_BYTES:
        raise MediaError('FFmpeg 安装包体积异常（上限 %d MB）' % (MAX_ARCHIVE_BYTES >> 20))
    if expected_sha256:
        _emit_progress('verify', '正在校验安装包 SHA-256…', progress_cb)
        got = _sha256_file(archive)
        if got.lower() != expected_sha256.strip().lower():
            raise MediaError('静态 FFmpeg 安装包 SHA-256 校验失败')

    work_parent = _pick_work_parent()
    with tempfile.TemporaryDirectory(prefix='.tsf-ffmpeg-ext-', dir=work_parent) as tmpdir:
        tmp = Path(tmpdir)
        extracted = {}
        _emit_progress('extract', '正在解压并验证 AArch64 可执行文件…', progress_cb)
        try:
            with tarfile.open(archive, 'r:*') as tf:
                for member in tf.getmembers():
                    if not member.isfile() or member.issym() or member.islnk():
                        continue
                    base = Path(member.name).name
                    if base not in ('ffmpeg', 'ffprobe') or base in extracted:
                        continue
                    if member.size <= 0 or member.size > MAX_BINARY_BYTES:
                        raise MediaError('安装包内 %s 体积异常' % base)
                    target = tmp / base
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    with src, target.open('wb') as dst:
                        shutil.copyfileobj(src, dst)
                    os.chmod(target, 0o755)
                    _check_arm64_elf(target, base)
                    extracted[base] = target
                    if len(extracted) == 2:
                        break
        except MediaError:
            raise
        except Exception as exc:
            raise MediaError('解压静态 FFmpeg 失败：%s' % exc) from exc

        if set(extracted) != {'ffmpeg', 'ffprobe'}:
            raise MediaError('安装包中缺少 ffmpeg 或 ffprobe 可执行文件')

        _emit_progress('check', '正在校验编解码器、滤镜与混合加速能力…', progress_cb)
        check(str(extracted['ffmpeg']), str(extracted['ffprobe']))
        if require_hls_opts and not has_hls_segment_options(str(extracted['ffmpeg'])):
            raise MediaError('安装包内的 FFmpeg 版本偏旧（缺少 hls_segment_options），请使用 5.0 及以上静态构建')

        _emit_progress('install', '正在原子替换 /usr/bin/ffmpeg 与 ffprobe…', progress_cb)
        _atomic_install_pair(extracted, verify_fn=check)
        _emit_progress('done', 'FFmpeg 静态工具升级完成', progress_cb)


def install_from_local_archive(archive_path, expected_sha256='', require_hls_opts=True, progress_cb=None):
    """Validate and atomically install ffmpeg/ffprobe from a local .tar.xz/.tar.gz archive."""
    _assert_target_platform()
    _extract_and_install_archive(
        archive_path,
        expected_sha256=expected_sha256,
        require_hls_opts=require_hls_opts,
        progress_cb=progress_cb,
    )


def _source_label(url):
    parsed = urllib.parse.urlsplit(str(url or ''))
    if parsed.scheme in ('', 'file'):
        return 'local'
    return parsed.netloc or str(url)


def download_candidates(download_url='', expected_sha256=''):
    """Return ordered list of (url, pinned_sha256) download candidates."""
    raw_url = (download_url or os.environ.get('TSF_FFMPEG_URL') or '').strip()
    raw_sha = (expected_sha256 or os.environ.get('TSF_FFMPEG_SHA256') or '').strip()
    out = []
    seen = set()

    def _add(u, sha):
        u = str(u or '').strip()
        if not u or u in seen:
            return
        seen.add(u)
        out.append((u, str(sha or '').strip()))

    if raw_url:
        for item in raw_url.split(','):
            u = item.strip()
            if not u:
                continue
            sha = raw_sha
            if not sha and u.endswith('/' + DEFAULT_ASSET_NAME) and DEFAULT_REPO in u:
                sha = DEFAULT_ASSET_SHA256
            _add(u, sha)
        return out

    repo = (os.environ.get('TSF_OTA_REPO') or DEFAULT_REPO).strip() or DEFAULT_REPO
    gh_url = 'https://github.com/%s/releases/download/%s/%s' % (repo, DEFAULT_ASSET_TAG, DEFAULT_ASSET_NAME)
    pin_sha = raw_sha or (DEFAULT_ASSET_SHA256 if repo == DEFAULT_REPO else '')

    custom_mirror = (os.environ.get('TSF_FFMPEG_MIRROR') or '').strip().rstrip('/')
    if custom_mirror:
        if custom_mirror.endswith(('.tar.xz', '.tar.gz', '.txz', '.tgz')):
            _add(custom_mirror, pin_sha)
        else:
            _add(custom_mirror + '/' + DEFAULT_ASSET_NAME, pin_sha)

    for prefix in DEFAULT_MIRROR_PREFIXES:
        _add(prefix + gh_url, pin_sha)
    _add(gh_url, pin_sha)
    if not raw_sha:
        _add(DEFAULT_STATIC_URL, '')
    return out


def install_from_archive(url, expected_sha256='', require_hls_opts=True, progress_cb=None, timeout=25):
    """Download (or open local file://) ARM64 static FFmpeg tar.xz/tar.gz, validate, and install atomically."""
    _assert_target_platform()
    u = str(url or '').strip()
    if u.startswith('file://'):
        local_path = urllib.request.url2pathname(urllib.parse.urlsplit(u).path)
        install_from_local_archive(local_path, expected_sha256=expected_sha256,
                                   require_hls_opts=require_hls_opts, progress_cb=progress_cb)
        return
    if not u.startswith(('http://', 'https://')) and Path(u).is_file():
        install_from_local_archive(u, expected_sha256=expected_sha256,
                                   require_hls_opts=require_hls_opts, progress_cb=progress_cb)
        return

    work_parent = _pick_work_parent()
    with tempfile.TemporaryDirectory(prefix='.tsf-ffmpeg-dl-', dir=work_parent) as tmpdir:
        tmp = Path(tmpdir)
        archive = tmp / 'ffmpeg-static.tar'
        label = _source_label(u)
        _emit_progress('download', '正在从 %s 下载静态 FFmpeg…' % label, progress_cb)
        req = urllib.request.Request(u, headers={'User-Agent': 'sentrypod-ffmpeg/1.0'})
        hasher = hashlib.sha256()
        total_read = 0
        last_pct = -1
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp, archive.open('wb') as out:
                ctype = (resp.headers.get('Content-Type') or '').lower() if getattr(resp, 'headers', None) else ''
                if 'text/html' in ctype:
                    raise MediaError('镜像源返回了非压缩包页面（%s）' % label)
                total_len = 0
                try:
                    total_len = int((resp.headers.get('Content-Length') or '0').strip()) if getattr(resp, 'headers', None) else 0
                except ValueError:
                    total_len = 0
                if total_len > MAX_ARCHIVE_BYTES:
                    raise MediaError('远端安装包超过体积上限')
                while True:
                    chunk = resp.read(262144)
                    if not chunk:
                        break
                    total_read += len(chunk)
                    if total_read > MAX_ARCHIVE_BYTES:
                        raise MediaError('下载数据超过体积上限')
                    out.write(chunk)
                    hasher.update(chunk)
                    if total_len > 0:
                        pct = min(100, int(total_read * 100 / total_len))
                        if pct >= last_pct + 15 or pct == 100:
                            last_pct = pct
                            _emit_progress(
                                'download',
                                '正在从 %s 下载… %d%% (%.1f / %.1f MB)' % (
                                    label, pct, total_read / 1048576.0, total_len / 1048576.0
                                ),
                                progress_cb,
                            )
        except MediaError:
            raise
        except Exception as exc:
            raise MediaError('下载静态 FFmpeg 失败（%s）：%s' % (label, exc)) from exc

        if expected_sha256 and hasher.hexdigest().lower() != expected_sha256.strip().lower():
            raise MediaError('静态 FFmpeg 下载包 SHA-256 校验失败（%s）' % label)
        _extract_and_install_archive(
            archive,
            expected_sha256='',  # already verified while streaming
            require_hls_opts=require_hls_opts,
            progress_cb=progress_cb,
        )


def install_from_candidates(candidates, require_hls_opts=True, progress_cb=None):
    """Try multiple mirror/fallback URLs in order until one verifies and installs cleanly."""
    if not candidates:
        raise MediaError('未配置可用的 FFmpeg 下载源')
    errors = []
    total = len(candidates)
    for idx, (url, sha) in enumerate(candidates, 1):
        label = _source_label(url)
        _emit_progress('source', '尝试下载源 (%d/%d)：%s' % (idx, total, label), progress_cb)
        try:
            install_from_archive(url, expected_sha256=sha, require_hls_opts=require_hls_opts, progress_cb=progress_cb)
            return url
        except MediaError as exc:
            errors.append('%s: %s' % (label, exc))
            if idx < total:
                _emit_progress('retry', '%s 不可用，自动切换下一个下载源…' % label, progress_cb)
    raise MediaError('全部 FFmpeg 下载源均失败：' + '；'.join(errors[-3:]))


def has_hls_segment_options(ffmpeg=None):
    ffmpeg = ffmpeg or FFMPEG
    try:
        out = run([ffmpeg, '-hide_banner', '-h', 'muxer=hls'], timeout=15)
    except MediaError:
        return False
    return 'hls_segment_options' in out


def ensure(download_url='', expected_sha256='', allow_download=True, force_upgrade=False, progress_cb=None):
    """Ensure compliant /usr/bin/ffmpeg & /usr/bin/ffprobe exist (bundle -> system -> multi-mirror download)."""
    if (BUNDLE / 'manifest.json').is_file() and not force_upgrade:
        install()
        return 'bundle'
    candidates = download_candidates(download_url=download_url, expected_sha256=expected_sha256)
    if force_upgrade:
        if not allow_download:
            raise MediaError('已禁用联网下载，无法在线升级 FFmpeg')
        install_from_candidates(candidates, require_hls_opts=True, progress_cb=progress_cb)
        return 'downloaded'
    try:
        check()
    except MediaError:
        if not allow_download:
            raise
        install_from_candidates(candidates, require_hls_opts=True, progress_cb=progress_cb)
        return 'downloaded'
    if has_hls_segment_options():
        return 'system'
    if allow_download:
        try:
            install_from_candidates(candidates, require_hls_opts=True, progress_cb=progress_cb)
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
    mode.add_argument('--ensure', action='store_true', help='确保系统具备达标 FFmpeg（优先随包 -> 复用达标系统版 -> 多源下载静态包）')
    mode.add_argument('--upgrade-static', action='store_true', help='通过多源加速强制下载校验并安装 ARM64 静态 FFmpeg 7.0.2')
    mode.add_argument('--archive', default='', help='从本地 .tar.xz / .tar.gz 离线包校验并原子安装 FFmpeg/FFprobe')
    mode.add_argument('--bundle-check', action='store_true', help='检查随包视频工具，不安装')
    mode.add_argument('--verify-installed', action='store_true', help='核对安装文件与随包版本')
    parser.add_argument('--url', default='', help='指定自定义 ARM64 静态 FFmpeg 下载地址（支持逗号分隔多源或 file:// 本地路径）')
    parser.add_argument('--sha256', default='', help='指定下载包或离线包的期望 SHA-256 校验值')
    parser.add_argument('--no-download', action='store_true', help='与 --ensure 搭配使用，仅检查随包或系统版，不联网下载')
    args = parser.parse_args(argv)
    try:
        if args.install:
            install()
        elif args.archive:
            install_from_local_archive(args.archive, expected_sha256=args.sha256, require_hls_opts=True)
            print('离线 FFmpeg/FFprobe 安装成功。')
            return 0
        elif args.upgrade_static:
            ensure(download_url=args.url, expected_sha256=args.sha256, allow_download=True, force_upgrade=True)
            print('静态 FFmpeg/FFprobe 升级完成。')
            return 0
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
