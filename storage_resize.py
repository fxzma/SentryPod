"""Recreate an empty exFAT image inside a clean VolumeDirty==0 window after caller confirmation."""
from contextlib import contextmanager
import os
from pathlib import Path
import struct
import subprocess
import sys
import time

import exfat_volume
from storage_allocation import GIB, sync_directory

EXFAT_VOLUME_DIRTY_BIT = 0x0002
CLEAN_QUIET_SECONDS = 2.5          # Minimum quiet settle after dirty 1->0 before disconnecting
CLEAN_CONFIRM_SECONDS = 2.0        # Consecutive clean confirmation window (no mtime change)
CLEAN_SAFE_END_SECONDS = 40.0      # Inside active 60s cycle, stop entering once >=40s elapsed (avoid tail collision)
CLEAN_IDLE_SECONDS = 65.0          # Past one full 60s cycle with dirty==0 -> car is idle / paused
CLEAN_STALE_DIRTY_IDLE_SECONDS = 120.0  # >2 full cycles frozen mtime -> stale dirty bit from prior hard power-off
CLEAN_WAIT_TIMEOUT_SECONDS = 140.0  # Covers full 66s 10-min long-DIRTY cycle + next 60s cycle + settle
CLEAN_POLL_INTERVAL = 1.0


class ResizeError(RuntimeError):
    def __init__(self, message, needs_recovery=False):
        super().__init__(message)
        self.needs_recovery = needs_recovery


def probe_exfat_clean_state(image, now=None):
    """Read-only probe of teslacam.img mtime and exFAT VolumeFlags.VolumeDirty (offset +0x6A, bit 1)."""
    image = Path(image)
    st = image.stat()
    now_wall = time.time() if now is None else float(now)
    raw_age = now_wall - st.st_mtime
    age = max(0.0, raw_age)
    clock_skew = raw_age < -1.0
    fd = os.open(str(image), os.O_RDONLY | getattr(os, 'O_BINARY', 0))
    try:
        try:
            vol = exfat_volume.detect_volume(fd)
        except ValueError:
            return dict(valid_exfat=False, dirty=False, flags=0, vol_offset=0,
                        mtime_ns=st.st_mtime_ns, age=age, clock_skew=clock_skew, size=st.st_size)
        raw_flags = exfat_volume.read_volume(fd, vol, 2, 106)
        flags = struct.unpack('<H', raw_flags)[0]
        return dict(valid_exfat=True, dirty=bool(flags & EXFAT_VOLUME_DIRTY_BIT),
                    flags=flags, vol_offset=vol['offset'],
                    mtime_ns=st.st_mtime_ns, age=age, clock_skew=clock_skew, size=st.st_size)
    finally:
        os.close(fd)


def wait_for_clean_window(
    image,
    progress=None,
    timeout=CLEAN_WAIT_TIMEOUT_SECONDS,
    poll_interval=CLEAN_POLL_INTERVAL,
    quiet_seconds=CLEAN_QUIET_SECONDS,
    confirm_seconds=CLEAN_CONFIRM_SECONDS,
    safe_end_seconds=CLEAN_SAFE_END_SECONDS,
    idle_seconds=CLEAN_IDLE_SECONDS,
    stale_dirty_idle_seconds=CLEAN_STALE_DIRTY_IDLE_SECONDS,
    deadline=None,
    clock=None,
    wall_clock=None,
    sleep_fn=None,
):
    """Wait (read-only) for Tesla's 55s VolumeDirty==0 clean window before disconnecting USB export.

    - Active recording cycle: waits out 5-6s burst or 66s 10-minute long-DIRTY cycle, avoids the
      last ~15s tail of an active 55s window, and enters cleanly with ~15-52s of zero-write margin.
    - Idle / parked / bench F50: confirms clean & frozen mtime for confirm_seconds (~2s), then proceeds.
    - Non-exFAT / unformatted image: returns immediately so recovery/initialization is never blocked.
    """
    mono = clock or time.monotonic
    wall = wall_clock or time.time
    sleeper = sleep_fn or time.sleep
    start = mono()
    end = (start + float(timeout)) if deadline is None else float(deadline)
    confirm_since = None
    confirm_mtime = None
    saw_dirty = False
    last_mtime_ns = None
    unchanged_since = start
    observed_write_at = None

    while True:
        state = probe_exfat_clean_state(image, now=wall())
        if not state['valid_exfat']:
            return dict(state, mode='non_exfat')

        now_m = mono()
        elapsed = max(0.0, now_m - start)
        pct = min(18, 2 + int(elapsed / max(1.0, float(timeout)) * 16))
        dirty = state['dirty']
        mtime_ns = state['mtime_ns']
        if last_mtime_ns is None:
            last_mtime_ns = mtime_ns
            unchanged_since = now_m
        elif mtime_ns != last_mtime_ns:
            last_mtime_ns = mtime_ns
            unchanged_since = now_m
            observed_write_at = now_m
        # Monotonic guard against pre-NTP clock lag (clock_skew) and mid-wait NTP forward steps:
        # once a write is observed, rely on monotonic elapsed since that write rather than wall clock.
        if observed_write_at is not None:
            age = max(0.0, now_m - observed_write_at)
        elif state.get('clock_skew'):
            age = max(0.0, now_m - unchanged_since)
        else:
            age = state['age']

        if dirty:
            saw_dirty = True
            if age >= stale_dirty_idle_seconds:
                if confirm_mtime != mtime_ns or confirm_since is None:
                    confirm_mtime = mtime_ns
                    confirm_since = now_m
                elif now_m - confirm_since >= confirm_seconds:
                    return dict(state, mode='stale_dirty_idle')
                if progress:
                    progress('检测到长期无写入（残留脏标记），正在二次确认空闲…', pct)
            else:
                confirm_since = None
                confirm_mtime = None
                if progress:
                    progress('等待车机完成写盘进入 55 秒安全窗（已等待 %ds）' % int(elapsed), pct)
        else:
            in_safe_active = (quiet_seconds <= age <= safe_end_seconds)
            in_idle = (age >= idle_seconds)
            if in_safe_active or in_idle:
                if confirm_mtime != mtime_ns or confirm_since is None:
                    confirm_mtime = mtime_ns
                    confirm_since = now_m
                elif now_m - confirm_since >= confirm_seconds:
                    mode = 'idle' if in_idle else ('after_dirty' if saw_dirty else 'clean_window')
                    if progress:
                        progress('已进入 55 秒无写入安全窗，开始调整容量', 19)
                    return dict(state, mode=mode)
                if progress:
                    msg = ('车机写入已结束，确认进入 55 秒安全窗…' if saw_dirty
                           else '正在确认车机处于 55 秒无写入安全窗…')
                    progress(msg, pct)
            elif age < quiet_seconds:
                confirm_since = now_m
                confirm_mtime = mtime_ns
                if progress:
                    progress('车机刚写完，等待 %.0f 秒稳定后切入安全窗…' % max(1.0, quiet_seconds - age), pct)
            else:
                # age in (safe_end_seconds, idle_seconds): tail of the 55s window, next 60s burst imminent!
                confirm_since = None
                confirm_mtime = None
                if progress:
                    progress('临近下一轮车机写盘，等待写完后切入新 55 秒安全窗（已等待 %ds）' % int(elapsed), pct)

        if mono() >= end:
            raise ResizeError(
                '等待 %d 秒未检测到车机无写入安全窗（车机持续写盘中），已安全取消，未影响现有 U 盘与录像'
                % max(1, int(round(timeout)))
            )
        remaining = end - mono()
        sleeper(min(float(poll_interval), max(0.0, remaining)))


def confirm_still_clean(image, window_state, safe_end_seconds=CLEAN_SAFE_END_SECONDS,
                        idle_seconds=CLEAN_IDLE_SECONDS, stale_dirty_idle_seconds=CLEAN_STALE_DIRTY_IDLE_SECONDS,
                        now=None):
    """Instant re-check under exclusive USB lock so a burst write right before lock acquisition is never cut off."""
    if not isinstance(window_state, dict) or not window_state.get('valid_exfat'):
        return True
    cur = probe_exfat_clean_state(image, now=now)
    if not cur['valid_exfat']:
        return True
    if cur['mtime_ns'] != window_state.get('mtime_ns'):
        return False
    if cur['dirty']:
        return window_state.get('mode') == 'stale_dirty_idle' and cur['age'] >= stale_dirty_idle_seconds
    return cur['age'] <= safe_end_seconds + 2.0 or cur['age'] >= idle_seconds


def command(args):
    result = subprocess.run([str(arg) for arg in args], capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise ResizeError('%s 失败：%s' % (args[0], result.stderr.strip()[-200:]))
    return result.stdout.strip()


def pending_recovery(image):
    return any(Path(str(image) + suffix).exists() for suffix in ('.resize-state', '.resize-new', '.resize-backup'))


def _is_real_configfs(gadget):
    try:
        return Path(gadget).as_posix().startswith('/sys/kernel/config/usb_gadget/')
    except Exception:
        return False


def _config_dir(gadget):
    configs = Path(gadget) / 'configs'
    if not configs.is_dir():
        return None
    preferred = os.environ.get('TSF_GADGET_CONFIG', 'c.1')
    if (configs / preferred).is_dir():
        return configs / preferred
    for child in sorted(configs.iterdir()):
        if child.is_dir():
            return child
    return None


def _find_mass_storage_link(conf_dir):
    if conf_dir is None:
        return None
    for name in ('massstorage', 'mass_storage.0'):
        cand = conf_dir / name
        if os.path.lexists(cand):
            return cand
    for child in conf_dir.iterdir():
        if 'mass' in child.name.lower() and os.path.lexists(child):
            return child
    return None


def _ensure_mass_storage_ready(gadget, image):
    """Ensure mass_storage.0 function dir, lun.0/file, and configs/<c>/massstorage link all exist."""
    gadget = Path(gadget)
    func_dir = gadget / 'functions/mass_storage.0'
    lun_dir = func_dir / 'lun.0'
    lun = lun_dir / 'file'
    if not lun_dir.is_dir():
        if _is_real_configfs(gadget):
            func_dir.mkdir(parents=True, exist_ok=True)
        else:
            lun_dir.mkdir(parents=True, exist_ok=True)
    removable = lun_dir / 'removable'
    if removable.is_file():
        try:
            removable.write_text('1\n', encoding='ascii')
        except OSError:
            pass
    lun.write_text(str(image) + '\n', encoding='utf-8')
    conf_dir = _config_dir(gadget)
    if conf_dir is not None and _find_mass_storage_link(conf_dir) is None:
        link = conf_dir / 'massstorage'
        link.symlink_to(func_dir)
    return lun


def _verify_mass_storage_bound(gadget, udc, image):
    gadget = Path(gadget)
    binding = gadget / 'UDC'
    lun = gadget / 'functions/mass_storage.0/lun.0/file'
    if not binding.is_file() or binding.read_text().strip() != udc:
        return False
    if not lun.is_file() or lun.read_text().strip() != str(image):
        return False
    conf_dir = _config_dir(gadget)
    if conf_dir is not None and _find_mass_storage_link(conf_dir) is None:
        return False
    return True


@contextmanager
def _platform_usb_rebind_lock(gadget, timeout=30.0):
    """Coordinate with MU300 platform USB/ADB/NCM rebind scripts so they cannot strip mass_storage."""
    if not _is_real_configfs(gadget):
        yield
        return
    lock_dir = Path(os.environ.get('MU300_USB_LOCK', '/run/mu300-usb-rebind.lock'))
    if not lock_dir.parent.is_dir():
        yield
        return
    held = False
    deadline = time.monotonic() + timeout
    while True:
        try:
            lock_dir.mkdir()
            held = True
            try:
                (lock_dir / 'pid').write_text(str(os.getpid()) + '\n', encoding='ascii')
            except OSError:
                pass
            break
        except FileExistsError:
            # Reclaim stale lock directory left behind by a crashed/killed script (matches tesla-gadget.sh).
            if os.name == 'posix':
                try:
                    raw_pid = (lock_dir / 'pid').read_text(encoding='ascii').strip()
                    if raw_pid.isdigit():
                        try:
                            os.kill(int(raw_pid), 0)
                        except ProcessLookupError:
                            try:
                                (lock_dir / 'pid').unlink()
                            except OSError:
                                pass
                            try:
                                lock_dir.rmdir()
                                continue
                            except OSError:
                                pass
                        except PermissionError:
                            pass
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                raise ResizeError('平台 USB 重绑锁繁忙，请稍后重试')
            time.sleep(0.5)
        except OSError:
            break
    try:
        yield
    finally:
        if held:
            try:
                (lock_dir / 'pid').unlink()
            except OSError:
                pass
            try:
                lock_dir.rmdir()
            except OSError:
                pass


def _settle(gadget):
    if _is_real_configfs(gadget):
        time.sleep(0.25)


def _is_valid_exfat_file(path):
    """Return True if path exists as a regular non-symlink file with a valid exFAT volume header."""
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        return False
    fd = -1
    try:
        fd = os.open(str(p), os.O_RDONLY | getattr(os, 'O_BINARY', 0))
        exfat_volume.detect_volume(fd)
        return True
    except (OSError, ValueError):
        return False
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def recover_interrupted_resize(image, gadget=None, udc=None):
    """Safely recover durable .resize-* artifacts left by an abrupt power cut during resize().

    Recovery rules (strictly non-destructive):
    - Pre-publish power loss (backup missing, or backup shares inode with image): verify image is valid
      exFAT, then remove incomplete .resize-new / duplicate .resize-backup / .resize-state.
    - Mid-publish power loss (backup has a distinct inode and is valid exFAT): restore backup -> image
      so the image stays consistent with storage.json and old recordings are preserved.
    - Post-backup-unlink power loss (backup gone, image valid exFAT): clean .resize-state.
    - If neither image nor backup is valid exFAT: keep markers untouched and report manual_required.
    """
    image = Path(image)
    if not pending_recovery(image):
        return dict(recovered=False, pending=False, action='none')
    temporary = image.with_name(image.name + '.resize-new')
    backup = image.with_name(image.name + '.resize-backup')
    marker = image.with_name(image.name + '.resize-state')

    def _unlink_if_exists(p):
        try:
            if p.exists() or p.is_symlink():
                p.unlink()
        except OSError:
            pass

    def _do_recover():
        img_ok = _is_valid_exfat_file(image)
        bak_exists = backup.exists() and not backup.is_symlink()
        bak_ok = _is_valid_exfat_file(backup) if bak_exists else False
        same_inode = False
        if img_ok and bak_exists:
            try:
                st_i, st_b = image.stat(), backup.stat()
                same_inode = (st_i.st_ino != 0 and st_i.st_ino == st_b.st_ino and st_i.st_dev == st_b.st_dev)
            except OSError:
                same_inode = False

        if bak_exists and same_inode and img_ok:
            _unlink_if_exists(backup)
            _unlink_if_exists(temporary)
            _unlink_if_exists(marker)
            sync_directory(image.parent)
            action = 'cleaned_pre_publish'
        elif bak_ok:
            os.replace(backup, image)
            _unlink_if_exists(temporary)
            _unlink_if_exists(marker)
            sync_directory(image.parent)
            action = 'restored_backup'
        elif img_ok:
            _unlink_if_exists(backup)
            _unlink_if_exists(temporary)
            _unlink_if_exists(marker)
            sync_directory(image.parent)
            action = 'cleaned_valid_image'
        else:
            return dict(recovered=False, pending=True, action='manual_required')

        if gadget and udc:
            g = Path(gadget)
            binding = g / 'UDC'
            if binding.is_file():
                try:
                    binding.write_text('\n', encoding='ascii')
                    _settle(g)
                    _ensure_mass_storage_ready(g, image)
                    bind_controller(binding, udc)
                except Exception:
                    pass
        return dict(recovered=True, pending=False, action=action)

    if gadget:
        with _platform_usb_rebind_lock(Path(gadget)):
            return _do_recover()
    return _do_recover()


def bind_controller(binding, udc):
    """A platform USB watchdog may already have rebound the same controller."""
    try:
        binding.write_text(udc + '\n', encoding='ascii')
    except OSError:
        if binding.read_text().strip() != udc:
            raise
    if binding.read_text().strip() != udc:
        raise ResizeError('USB 控制器绑定失败')


def resize(image, size_gib, gadget, udc, mkexfat, progress, wait_clean=True):
    """Replace USB contents with an empty disk, keeping the old inode for rollback.

    When wait_clean is True (default), waits read-only for Tesla's 55s VolumeDirty==0 clean
    window before disconnecting USB export. Interrupted operations leave named recovery files
    rather than overwriting them. No video files are copied and archives outside the image are untouched.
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
    if not binding.is_file() or not lun.is_file() or binding.read_text().strip() != udc or lun.read_text().strip() != str(image):
        raise ResizeError('USB 导出状态不匹配，未调整容量')
    if wait_clean:
        wait_for_clean_window(image, progress=progress)
    disconnected = False
    created = False
    published = False
    success = False
    marked = False
    with _platform_usb_rebind_lock(gadget):
        try:
            with marker.open('x', encoding='utf-8') as stream:
                marked = True
                stream.write('recreate\n')
                stream.flush()
                os.fsync(stream.fileno())
            sync_directory(image.parent)
            progress('准备调整容量', 0)
            binding.write_text('\n', encoding='ascii')
            _settle(gadget)
            disconnected = True
            if binding.read_text().strip():
                raise ResizeError('未能断开车机导出')
            lun.write_text('\n', encoding='utf-8')
            if lun.read_text().strip():
                raise ResizeError('未能解除录像镜像绑定')
            # Keep other USB functions connected while the replacement is created.
            # The F50 platform may automatically rebind an unbound controller.
            bind_controller(binding, udc)
            with temporary.open('xb'):
                created = True
            progress('创建空白 U 盘', 20)
            command([sys.executable, '-B', mkexfat, temporary, str(size_gib)])
            with temporary.open('rb') as stream:
                header = stream.read(11)
            if header[3:11] != b'EXFAT   ' or temporary.stat().st_size != size_gib * GIB:
                raise ResizeError('新镜像校验失败')
            progress('完成校验', 90)
            with temporary.open('r+b') as stream:
                os.fsync(stream.fileno())
            # A hard link retains the old inode without copying its video data.
            os.link(image, backup)
            sync_directory(image.parent)
            os.replace(temporary, image)
            published = True
            sync_directory(image.parent)
            progress('恢复车机导出', 98)
            binding.write_text('\n', encoding='ascii')
            _settle(gadget)
            _ensure_mass_storage_ready(gadget, image)
            bind_controller(binding, udc)
            if not _verify_mass_storage_bound(gadget, udc, image):
                raise ResizeError('USB 导出恢复失败')
            disconnected = False
            backup.unlink()
            sync_directory(image.parent)
            success = True
            progress('容量调整完成', 100)
        finally:
            try:
                if not success:
                    if published and backup.exists():
                        binding.write_text('\n', encoding='ascii')
                        _settle(gadget)
                        if lun.is_file():
                            lun.write_text('\n', encoding='utf-8')
                        os.replace(backup, image)
                        sync_directory(image.parent)
                        disconnected = True
                    elif backup.exists():
                        backup.unlink()
                    if disconnected:
                        binding.write_text('\n', encoding='ascii')
                        _settle(gadget)
                        _ensure_mass_storage_ready(gadget, image)
                        bind_controller(binding, udc)
                        if not _verify_mass_storage_bound(gadget, udc, image):
                            raise ResizeError('车机导出恢复失败')
                    if created and temporary.exists():
                        temporary.unlink()
            except Exception as exc:
                raise ResizeError('镜像已保留，请检查恢复文件：%s' % exc, needs_recovery=True) from exc
            if marked:
                marker.unlink()
                sync_directory(image.parent)
