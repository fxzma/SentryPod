"""Copy and verify a replacement exFAT image while the caller owns the USB locks."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from storage_allocation import GIB, sync_directory


class ResizeError(RuntimeError):
    def __init__(self, message, needs_recovery=False):
        super().__init__(message)
        self.needs_recovery = needs_recovery


def command(args):
    result = subprocess.run([str(arg) for arg in args], capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise ResizeError('%s 失败：%s' % (args[0], result.stderr.strip()[-200:]))
    return result.stdout.strip()


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            digest.update(chunk)
    return digest.digest()


def pending_recovery(image):
    return any(Path(str(image) + suffix).exists() for suffix in ('.resize-state', '.resize-new', '.resize-backup'))


def copy_verified(source, destination, progress):
    files = []
    directories = []
    for path in source.rglob('*'):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ResizeError('U 盘含不支持的文件类型，未修改原镜像')
        if path.is_dir():
            directories.append(path.relative_to(source))
        else:
            files.append((path, path.stat()))
    total = sum(info.st_size for _, info in files)
    if shutil.disk_usage(destination).free < total + (len(files) + len(directories)) * 131072 + (16 << 20):
        raise ResizeError('新的 U 盘容量放不下现有文件')
    for relative in sorted(directories, key=lambda item: len(item.parts)):
        (destination / relative).mkdir(exist_ok=True)
    copied = 0
    for path, info in files:
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with path.open('rb') as reader, target.open('xb') as writer:
            for chunk in iter(lambda: reader.read(1 << 20), b''):
                writer.write(chunk)
                digest.update(chunk)
                copied += len(chunk)
                progress('复制文件', min(90, int(copied * 90 / max(1, total))))
            writer.flush()
            os.fsync(writer.fileno())
        if target.stat().st_size != info.st_size or file_hash(target) != digest.digest():
            raise ResizeError('文件校验失败，未替换原镜像')
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
    return len(files)


def resize(image, size_gib, reserve_gib, losetup, gadget, udc, mkexfat, progress):
    """Keep the old image until copy, verification and USB rebinding all succeed.

    Interrupted operations leave named recovery files rather than overwriting them.
    The caller must hold both the in-process USB lock and the cross-process lock.
    """
    image, gadget = Path(image), Path(gadget)
    temporary = image.with_name(image.name + '.resize-new')
    backup = image.with_name(image.name + '.resize-backup')
    marker = image.with_name(image.name + '.resize-state')
    binding = gadget / 'UDC'
    lun = gadget / 'functions/mass_storage.0/lun.0/file'
    if pending_recovery(image):
        raise ResizeError('发现上次调整留下的镜像，请先检查恢复文件')
    if image.is_symlink() or not image.is_file() or not Path(mkexfat).is_file():
        raise ResizeError('镜像或创建工具不可用')
    if binding.read_text().strip() != udc or lun.read_text().strip() != str(image):
        raise ResizeError('USB 导出状态不匹配，未调整容量')
    workspace = Path(tempfile.mkdtemp(prefix='.tsf-resize-', dir=image.parent))
    source, target = workspace / 'source', workspace / 'target'
    source.mkdir()
    target.mkdir()
    loops = []
    mounts = []
    disconnected = False
    created = False
    published = False
    success = False
    marked = False
    try:
        with marker.open('x', encoding='utf-8') as stream:
            marked = True
            stream.write(str(workspace) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        sync_directory(image.parent)
        progress('检查现有文件', 0)
        binding.write_text('\n', encoding='ascii')
        disconnected = True
        if binding.read_text().strip():
            raise ResizeError('未能断开车机导出')
        lun.write_text('\n', encoding='utf-8')
        loop = command([losetup, '-f'])
        if not loop.startswith('/dev/loop') or not loop[9:].isdigit():
            raise ResizeError('没有可用 loop 设备')
        command([losetup, '-r', loop, image])
        loops.append(loop)
        command(['mount', '-t', 'exfat', '-o', 'ro', loop, source])
        mounts.append(source)
        # Includes cluster slack, metadata and the current free-space reserve.
        used = sum(path.stat().st_size + 131072 for path in source.rglob('*') if path.is_file())
        if size_gib * GIB < used + (128 << 20):
            raise ResizeError('新的 U 盘容量放不下现有文件')
        if shutil.disk_usage(image.parent).free < used + (128 << 20) + reserve_gib * GIB:
            raise ResizeError('剩余空间不足以保留旧镜像并迁移文件')
        with temporary.open('xb'):
            created = True
        progress('创建新镜像', 0)
        command([sys.executable, '-B', mkexfat, temporary, str(size_gib)])
        with temporary.open('rb') as stream:
            header = stream.read(11)
        if header[3:11] != b'EXFAT   ' or temporary.stat().st_size != size_gib * GIB:
            raise ResizeError('新镜像校验失败')
        loop = command([losetup, '-f'])
        if not loop.startswith('/dev/loop') or not loop[9:].isdigit() or loop in loops:
            raise ResizeError('没有第二个可用 loop 设备')
        command([losetup, loop, temporary])
        loops.append(loop)
        command(['mount', '-t', 'exfat', loop, target])
        mounts.append(target)
        copy_verified(source, target, progress)
        progress('完成校验', 95)
        while mounts:
            command(['umount', mounts[-1]])
            mounts.pop()
        while loops:
            command([losetup, '-d', loops[-1]])
            loops.pop()
        with temporary.open('r+b') as stream:
            os.fsync(stream.fileno())
        os.link(image, backup)
        sync_directory(image.parent)
        os.replace(temporary, image)
        published = True
        sync_directory(image.parent)
        progress('恢复车机导出', 98)
        lun.write_text(str(image) + '\n', encoding='utf-8')
        binding.write_text(udc + '\n', encoding='ascii')
        if binding.read_text().strip() != udc or lun.read_text().strip() != str(image):
            raise ResizeError('USB 导出恢复失败')
        disconnected = False
        backup.unlink()
        sync_directory(image.parent)
        success = True
        progress('容量调整完成', 100)
    finally:
        # Do not re-export a mounted image or delete a file still attached to a loop.
        try:
            while mounts:
                command(['umount', mounts[-1]])
                mounts.pop()
            while loops:
                command([losetup, '-d', loops[-1]])
                loops.pop()
        except Exception as exc:
            raise ResizeError('卸载失败，车机导出保持关闭；请检查恢复文件：%s' % exc, needs_recovery=True) from exc
        try:
            if not success:
                if published and backup.exists():
                    binding.write_text('\n', encoding='ascii')
                    lun.write_text('\n', encoding='utf-8')
                    os.replace(backup, image)
                    sync_directory(image.parent)
                    disconnected = True
                elif backup.exists():
                    backup.unlink()
                if disconnected:
                    lun.write_text(str(image) + '\n', encoding='utf-8')
                    binding.write_text(udc + '\n', encoding='ascii')
                    if binding.read_text().strip() != udc or lun.read_text().strip() != str(image):
                        raise ResizeError('车机导出恢复失败')
                if created and temporary.exists():
                    temporary.unlink()
        except Exception as exc:
            raise ResizeError('镜像已保留，请检查恢复文件：%s' % exc, needs_recovery=True) from exc
        source.rmdir()
        target.rmdir()
        workspace.rmdir()
        if marked:
            marker.unlink()
            sync_directory(image.parent)
