"""Preview cache tiering (tmpfs O(1) LRU), thermal-aware HW/SW transcode, fMP4 HLS preview parts, 480p prewarm, and stitch."""
import errno
import hashlib
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import urllib.parse

_TASKSET_CACHE = [None, False]


def _has_taskset():
    fn = shutil.which
    key = id(fn)
    if _TASKSET_CACHE[0] != key:
        _TASKSET_CACHE[0] = key
        _TASKSET_CACHE[1] = bool(fn("taskset"))
    return _TASKSET_CACHE[1]


# ---------------- Persistent RES_DIR Cleanup & tmpfs RAM Preview LRU ----------------

def res_cleanup(host):
    try:
        now = time.time()
        files = []
        total = 0
        with os.scandir(host.RES_DIR) as it:
            for entry in it:
                name = entry.name
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if (name.endswith(".tmp") or ".pub-" in name or name.endswith(".m3u8")
                        or name.startswith("sentry-3-") or name.startswith("sentry-4-")
                        or name.startswith("sentry-5-")):
                    if (name.startswith("sentry-3-") or name.startswith("sentry-4-")
                            or name.startswith("sentry-5-") or now - st.st_mtime > 1800):
                        try:
                            os.unlink(entry.path)
                        except OSError:
                            pass
                    continue
                if name.startswith("sentry-6-init-hw-"):
                    continue
                if name.startswith("sentry-6-init-"):
                    try:
                        os.unlink(entry.path)
                    except OSError:
                        pass
                    continue
                if name.endswith(".mp4") or (name.startswith("sentry-") and name.endswith((".ts", ".m4s"))):
                    files.append((st.st_mtime, st.st_size, entry.path))
                    total += st.st_size
        if total <= host.RES_MAX:
            return
        files.sort(key=lambda item: item[0])
        for _mtime, sz, path in files:
            if total <= host.RES_MAX:
                break
            try:
                os.unlink(path)
                total -= sz
            except OSError:
                pass
    except Exception:
        pass


def schedule_res_cleanup(host):
    """Run cache cleanup asynchronously so scanning thousands of parts never stalls Q_SEM."""
    now = time.monotonic()
    with host._res_cleanup_lock:
        if host._res_cleanup_running:
            return
        active_play = host.MEDIA_ACTIVE[0] > 0 or host.USER_TRANS[0] > 0 or host._part_running > 0
        cooldown = 300.0 if active_play else 120.0
        if now - host._res_cleanup_last < cooldown:
            return
        host._res_cleanup_running = True
        host._res_cleanup_last = now

    def _run():
        try:
            host.res_cleanup()
        finally:
            with host._res_cleanup_lock:
                host._res_cleanup_running = False

    threading.Thread(target=_run, daemon=True).start()


def tmpfs_preview_eligible(host):
    """Return True when /tmp is a writable tmpfs mount with >= 256 MB total capacity."""
    if host._PREVIEW_TMPFS_INFO["checked"]:
        return host._PREVIEW_TMPFS_INFO["ok"]
    ok = False
    total_mb = 0
    if os.name == "posix" and os.path.isdir("/tmp") and os.access("/tmp", os.W_OK | os.X_OK):
        is_tmpfs = False
        try:
            with open("/proc/mounts", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 3 and parts[1] == "/tmp" and parts[2] == "tmpfs":
                        is_tmpfs = True
                        break
        except OSError:
            pass
        if is_tmpfs and hasattr(os, "statvfs"):
            try:
                st = os.statvfs("/tmp")
                total_mb = int((st.f_blocks * st.f_frsize) // (1024 * 1024))
                ok = total_mb >= 256
            except OSError:
                pass
    host._PREVIEW_TMPFS_INFO.update({"checked": True, "ok": ok, "total_mb": total_mb})
    return ok


def preview_cache_dir(host):
    """Return directory for transient 1s preview segments (.m4s/.ts/per-clip init)."""
    if host.PREVIEW_CACHE_DIR:
        return os.path.abspath(host.PREVIEW_CACHE_DIR)
    if (os.name == "posix" and host.RES_DIR and not host._path_under(host.RES_DIR, "/tmp")
            and not host._path_under(host.RES_DIR, "/var/tmp") and host._tmpfs_preview_eligible()):
        return host._PREVIEW_TMPFS_DEFAULT
    return host.RES_DIR


def preview_using_ram(host, pdir=None):
    target = pdir if pdir is not None else host.preview_cache_dir()
    if not target or not host.RES_DIR:
        return False
    return os.path.abspath(target) != os.path.abspath(host.RES_DIR)


def preview_cache_budget_bytes(host, pdir=None):
    """Compute adaptive RAM cache byte cap (cached 2s to avoid per-part /proc & statvfs I/O)."""
    target = pdir if pdir is not None else host.preview_cache_dir()
    if not host._preview_using_ram(target):
        return host.RES_MAX
    if host.PREVIEW_CACHE_MAX_BYTES > 0:
        return int(host.PREVIEW_CACHE_MAX_BYTES)
    now = time.monotonic()
    key = (os.path.abspath(target), host.PREVIEW_CACHE_MAX_MB, host.PREVIEW_CACHE_LOW_MB)
    bc = host._PREVIEW_BUDGET_CACHE
    if bc["key"] == key and now - bc["t"] < 2.0 and bc["val"] > 0:
        return bc["val"]
    max_mb = max(24, int(host.PREVIEW_CACHE_MAX_MB))
    low_mb = max(24, min(max_mb, int(host.PREVIEW_CACHE_LOW_MB)))
    cap_mb = max_mb
    if os.name == "posix":
        avail_mb = host._mem_available_kb() // 1024
        tmp_free_mb = 9999
        if hasattr(os, "statvfs"):
            try:
                st = os.statvfs(target if os.path.isdir(target) else os.path.dirname(target) or "/tmp")
                tmp_total_mb = int((st.f_blocks * st.f_frsize) // (1024 * 1024))
                tmp_free_mb = int((st.f_bavail * st.f_frsize) // (1024 * 1024))
                if tmp_total_mb > 0:
                    cap_mb = min(cap_mb, max(low_mb, int(tmp_total_mb * 0.30)))
            except OSError:
                pass
        if avail_mb < 260 or tmp_free_mb < 96:
            cap_mb = min(cap_mb, 24)
        elif avail_mb < 380 or tmp_free_mb < 140:
            cap_mb = min(cap_mb, low_mb)
        elif avail_mb < 520:
            cap_mb = min(cap_mb, 96)
    val = max(24, cap_mb) * 1024 * 1024
    bc.update({"t": now, "key": key, "val": val})
    return val


def preview_lru_trim(host, pdir=None, max_bytes=None):
    """Evict oldest RAM preview segments until total bytes <= budget; unlinks outside the lock."""
    target = pdir if pdir is not None else host.preview_cache_dir()
    if not host._preview_using_ram(target):
        return 0
    budget = int(max_bytes) if max_bytes is not None else host._preview_cache_budget_bytes(target)
    min_keep = 1 if (host.PREVIEW_CACHE_MAX_BYTES > 0 or max_bytes is not None) else host._PREVIEW_LRU_MIN_KEEP
    victims = []
    with host._PREVIEW_LRU_LOCK:
        while host._PREVIEW_LRU_BYTES[0] > budget and len(host._PREVIEW_LRU) > min_keep:
            v_path, v_sz = host._PREVIEW_LRU.popitem(last=False)
            host._PREVIEW_LRU_BYTES[0] = max(0, host._PREVIEW_LRU_BYTES[0] - v_sz)
            victims.append(v_path)
    for vp in victims:
        try:
            os.unlink(vp)
        except OSError:
            pass
    return len(victims)


def preview_lru_evict_fraction(host, frac=0.5):
    """Emergency eviction (e.g. on ENOSPC) dropping the oldest fraction of RAM preview segments."""
    victims = []
    with host._PREVIEW_LRU_LOCK:
        drop_n = max(1, int(len(host._PREVIEW_LRU) * frac))
        while drop_n > 0 and len(host._PREVIEW_LRU) > 4:
            v_path, v_sz = host._PREVIEW_LRU.popitem(last=False)
            host._PREVIEW_LRU_BYTES[0] = max(0, host._PREVIEW_LRU_BYTES[0] - v_sz)
            victims.append(v_path)
            drop_n -= 1
    for vp in victims:
        try:
            os.unlink(vp)
        except OSError:
            pass
    return len(victims)


def preview_lru_seed(host, pdir):
    """One-time scan of RAM preview dir on startup/dir switch to hydrate the O(1) LRU ledger."""
    norm_dir = os.path.abspath(pdir)
    now = time.time()
    entries = []
    try:
        with os.scandir(norm_dir) as it:
            for entry in it:
                name = entry.name
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if name.endswith(".tmp") or ".pub-" in name or name.endswith(".m3u8"):
                    if now - st.st_mtime > 60:
                        try:
                            os.unlink(entry.path)
                        except OSError:
                            pass
                    continue
                if name.startswith("sentry-") and not name.startswith("sentry-6-init-hw-"):
                    entries.append((st.st_mtime, st.st_size, os.path.abspath(entry.path)))
    except OSError:
        return
    entries.sort(key=lambda item: item[0])
    with host._PREVIEW_LRU_LOCK:
        if host._PREVIEW_LRU_DIR[0] != norm_dir:
            host._PREVIEW_LRU.clear()
            host._PREVIEW_LRU_BYTES[0] = 0
            host._PREVIEW_LRU_DIR[0] = norm_dir
        for _mtime, sz, path in entries:
            if path not in host._PREVIEW_LRU:
                host._PREVIEW_LRU[path] = sz
                host._PREVIEW_LRU_BYTES[0] += sz
    host._preview_lru_trim(norm_dir)


def ensure_preview_cache_dir(host):
    """Return active preview cache dir, creating it and seeding the RAM LRU ledger once if needed."""
    pdir = host.preview_cache_dir()
    if not pdir:
        return host.RES_DIR
    norm_dir = os.path.abspath(pdir)
    need_seed = False
    if host._preview_using_ram(norm_dir):
        with host._PREVIEW_LRU_LOCK:
            need_seed = (host._PREVIEW_LRU_DIR[0] != norm_dir)
    if need_seed or not os.path.isdir(norm_dir):
        try:
            os.makedirs(norm_dir, exist_ok=True)
        except OSError:
            return host.RES_DIR
    if need_seed:
        host._preview_lru_seed(norm_dir)
    return norm_dir if host._preview_using_ram(norm_dir) else pdir


def preview_lru_record(host, path, size, pdir=None):
    """O(1) record of a newly published RAM preview segment and immediate LRU cap enforcement."""
    ap = os.path.abspath(path)
    target_dir = os.path.abspath(pdir) if pdir is not None else os.path.dirname(ap)
    if not host._preview_using_ram(target_dir):
        return
    sz = max(0, int(size or 0))
    with host._PREVIEW_LRU_LOCK:
        if host._PREVIEW_LRU_DIR[0] != target_dir:
            host._PREVIEW_LRU.clear()
            host._PREVIEW_LRU_BYTES[0] = 0
            host._PREVIEW_LRU_DIR[0] = target_dir
        old = host._PREVIEW_LRU.get(ap)
        if old is not None:
            host._PREVIEW_LRU_BYTES[0] = max(0, host._PREVIEW_LRU_BYTES[0] - old)
        host._PREVIEW_LRU[ap] = sz
        host._PREVIEW_LRU.move_to_end(ap)
        host._PREVIEW_LRU_BYTES[0] += sz
    host._preview_lru_trim(target_dir)


def preview_lru_touch(host, path, size=0, pdir=None):
    """O(1) MRU refresh on cache hit so actively played/scrubbed segments stay warm."""
    ap = os.path.abspath(path)
    target_dir = os.path.abspath(pdir) if pdir is not None else os.path.dirname(ap)
    if not host._preview_using_ram(target_dir):
        return
    with host._PREVIEW_LRU_LOCK:
        if host._PREVIEW_LRU_DIR[0] != target_dir:
            return
        if ap in host._PREVIEW_LRU:
            host._PREVIEW_LRU.move_to_end(ap)
        elif size > 0:
            host._PREVIEW_LRU[ap] = int(size)
            host._PREVIEW_LRU_BYTES[0] += int(size)


def preview_lru_remove(host, path, pdir=None):
    """O(1) removal from RAM LRU ledger when a corrupt segment is unlinked."""
    ap = os.path.abspath(path)
    target_dir = os.path.abspath(pdir) if pdir is not None else os.path.dirname(ap)
    if not host._preview_using_ram(target_dir):
        return
    with host._PREVIEW_LRU_LOCK:
        old = host._PREVIEW_LRU.pop(ap, None)
        if old is not None:
            host._PREVIEW_LRU_BYTES[0] = max(0, host._PREVIEW_LRU_BYTES[0] - old)


def is_legacy_preview_disk_file(name):
    """True for transient preview fragments left in RES_DIR before RAM tmpfs tiering."""
    if not name.startswith("sentry-"):
        return False
    if name.startswith("sentry-6-init-hw-"):
        return False
    return (
        name.endswith(".m4s")
        or name.endswith(".ts")
        or name.endswith("-init.mp4")
        or name.endswith(".m3u8")
        or name.endswith(".tmp")
        or ".pub-" in name
        or name.startswith(("sentry-3-", "sentry-4-", "sentry-5-", "sentry-6-init-"))
        or (name.startswith("sentry-6-") and name.endswith(".mp4"))
    )


def purge_legacy_disk_preview_parts(host, target_dir=None, throttle=True, initial_delay=0.0):
    """Gently remove legacy transient preview fragments from persistent RES_DIR after RAM migration."""
    d = target_dir if target_dir is not None else host.RES_DIR
    if not d or not os.path.isdir(d):
        return 0, 0
    if initial_delay > 0:
        time.sleep(initial_delay)
    removed = 0
    freed = 0
    batch = 0
    try:
        with os.scandir(d) as it:
            for entry in it:
                name = entry.name
                if not is_legacy_preview_disk_file(name):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if throttle:
                    while host.MEDIA_ACTIVE[0] > 0 or host.USER_TRANS[0] > 0 or host._part_running > 0:
                        time.sleep(0.5)
                try:
                    os.unlink(entry.path)
                    removed += 1
                    freed += st.st_size
                    batch += 1
                except OSError:
                    pass
                if throttle and batch >= 32:
                    batch = 0
                    time.sleep(0.015)
    except Exception:
        pass
    if removed > 0:
        print("preview cache migration: purged %d legacy preview fragments (%.1f MB) from %s"
              % (removed, freed / 1048576.0, d))
    return removed, freed


def start_legacy_preview_purge(host, initial_delay=8.0):
    """Launch gentle one-time background purge of legacy disk preview parts when RAM tmpfs is active."""
    if not host._preview_using_ram():
        return False
    target_dir = os.path.abspath(host.RES_DIR) if host.RES_DIR else ""
    if not target_dir or not os.path.isdir(target_dir):
        return False
    with host._LEGACY_PURGE_LOCK:
        if host._LEGACY_PURGE_RUNNING[0] or target_dir in host._LEGACY_PURGE_DONE_DIRS:
            return False
        host._LEGACY_PURGE_RUNNING[0] = True

    def _worker():
        try:
            host._purge_legacy_disk_preview_parts(target_dir=target_dir, throttle=True, initial_delay=initial_delay)
            with host._LEGACY_PURGE_LOCK:
                host._LEGACY_PURGE_DONE_DIRS.add(target_dir)
        finally:
            with host._LEGACY_PURGE_LOCK:
                host._LEGACY_PURGE_RUNNING[0] = False

    threading.Thread(target=_worker, daemon=True).start()
    return True


# ---------------- Thermal Tiers, Core Affinity & Full-Clip Variants ----------------

def variant_path(host, fp, qv, codec=None, mode=None):
    """清晰度缓存文件路径; 源文件或编解码引擎/格式一变自然换 key, 不会拿旧缓存糊弄"""
    try:
        ident, sz, _mtime_ns, mtime = host._media_stat_key(fp)
    except OSError:
        return ""
    pref_m, pref_c = host.video_codec_prefs()
    m = host.vpu_codec.normalize_decode_mode(mode if mode is not None else pref_m)
    c = host.vpu_codec.normalize_video_codec(codec if codec is not None else pref_c)
    key = hashlib.md5(("%s|%d|%d|%s|%s|%s|%s" % (ident, sz, mtime, qv, host.RES_ENC_VER, m, c)).encode()).hexdigest()
    return os.path.join(host.RES_DIR, key + ".mp4")


def variant_ready(host, fp, qv, codec=None, mode=None):
    p = host._variant_path(fp, qv, codec=codec, mode=mode)
    try:
        return bool(p) and os.path.getsize(p) > 0
    except OSError:
        return False


def read_thermal_max(host):
    readings = []
    for path in host._thermal_files:
        try:
            with open(path) as f:
                value = int(f.read()) / 1000
            if 0 < value < 150:
                readings.append(value)
        except (ValueError, OSError):
            continue
    return max(readings, default=None)


def hybrid_burst_allowed(host):
    """Allow 4s cold-start CPU-decode + VPU-encode hybrid burst only when SoC is cool (<65°C, hysteresis <62°C)."""
    with host._thermal_lock:
        now = time.monotonic()
        if host._hybrid_burst_last and now - host._hybrid_burst_last < .4:
            return not host._hybrid_burst_hold
        hot = host._read_thermal_max()
        if hot is None and os.name != "posix" and not host._thermal_files:
            host._hybrid_burst_last = now
            host._hybrid_burst_hold = False
            return True
        if hot is None:
            host._hybrid_burst_last = now
            host._hybrid_burst_hold = True
            return False
        host._thermal_value = hot
        if host._hybrid_burst_hold:
            if hot < 62.0:
                host._hybrid_burst_hold = False
        elif hot >= 65.0:
            host._hybrid_burst_hold = True
        host._hybrid_burst_last = now
        return not host._hybrid_burst_hold


def hw_thermal_tier(host):
    """Decoupled thermal budget for VPU hardware transcoding (low CPU load ~20-30%)."""
    with host._thermal_lock:
        now = time.monotonic()
        if host._hw_thermal_last and now - host._hw_thermal_last < .4:
            return host._hw_thermal_mode
        hot = host._read_thermal_max()
        if hot is None and os.name != "posix" and not host._thermal_files:
            host._hw_thermal_last = now
            host._hw_thermal_mode = 3
            return host._hw_thermal_mode
        if hot is None or hot >= 85:
            host._hw_thermal_hold = True
        if host._hw_thermal_hold:
            if hot is not None and hot < 78:
                if host._hw_thermal_cool_since is None:
                    host._hw_thermal_cool_since = now
                if now - host._hw_thermal_cool_since >= 3:
                    host._hw_thermal_hold = False
                    host._hw_thermal_cool_since = None
            else:
                host._hw_thermal_cool_since = None
        if host._hw_thermal_hold:
            host._hw_thermal_mode = 0
        elif hot >= 78 or (host._hw_thermal_mode == 2 and hot >= 75):
            host._hw_thermal_mode = 2
        else:
            host._hw_thermal_mode = 3
        host._hw_thermal_last = now
        if hot is not None:
            host._thermal_value = hot
        return host._hw_thermal_mode


def preview_cores(host):
    with host._thermal_lock:
        now = time.monotonic()
        elapsed = now - host._thermal_last
        if elapsed < .4:
            return host._thermal_mode
        hot = host._read_thermal_max()
        rising = (hot is not None and host._sw_thermal_value is not None and elapsed <= 2
                  and hot >= 65 and hot - host._sw_thermal_value >= 3 * elapsed)
        if hot is None or hot >= 78:
            host._thermal_hold = True
            host._thermal_recovering = False
        if host._thermal_hold:
            if hot is not None and hot < 70:
                if host._thermal_cool_since is None:
                    host._thermal_cool_since = now
                if now - host._thermal_cool_since >= 3:
                    host._thermal_hold = False
                    host._thermal_recovering = True
                    host._thermal_cool_since = None
            else:
                host._thermal_cool_since = None
        if host._thermal_hold:
            host._thermal_mode = 0
        elif host._thermal_recovering:
            host._thermal_mode = 2
            if hot < 65:
                if host._thermal_cool_since is None:
                    host._thermal_cool_since = now
                if now - host._thermal_cool_since >= 3:
                    host._thermal_recovering = False
                    host._thermal_cool_since = None
                    host._thermal_mode = 3
            else:
                host._thermal_cool_since = None
        elif hot >= 70 or rising or (host._thermal_mode == 2 and hot >= 67):
            host._thermal_mode = 2
        else:
            host._thermal_mode = 3
        host._thermal_last = now
        host._thermal_value = hot
        host._sw_thermal_value = hot
        return host._thermal_mode


def preview_memory_available(host):
    try:
        with open("/proc/meminfo") as info:
            for line in info:
                if line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
                    if avail_kb < 220000 and host._PREVIEW_LRU_BYTES[0] > 16 * 1024 * 1024:
                        host._preview_lru_trim(max_bytes=16 * 1024 * 1024)
                        with open("/proc/meminfo") as info2:
                            for line2 in info2:
                                if line2.startswith("MemAvailable:"):
                                    avail_kb = int(line2.split()[1])
                                    break
                    return avail_kb >= 180000
    except (OSError, ValueError):
        pass
    return True


def preview_event(host, key):
    fp, quality = key
    if host._is_img(fp):
        return "%s/%s" % (fp.cat, fp.event), quality
    return os.path.dirname(fp), quality


def jobs_discard(host, jobs, key):
    proc, tmp, _mask, _deadline = jobs.stopped.pop(key)
    if proc.poll() is None:
        host.vpu_codec.kill_proc_tree(proc)
    proc.wait()
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass


def jobs_prune(host, jobs, keys):
    events = {host.preview_event(key) for key in keys}
    now = time.monotonic()
    for key, (proc, tmp, _, deadline) in list(jobs.stopped.items()):
        out = host._variant_path(*key)
        if (host.preview_event(key) not in events or now >= deadline or proc.poll() is not None
                or not out or not tmp.startswith(out + ".") or host._variant_ready(*key)):
            jobs.discard(key)
    while jobs.stopped and not host.preview_memory_available():
        jobs.discard(next(iter(jobs.stopped)))


def jobs_park(host, jobs, key, proc, tmp, mask, deadline):
    if not any(host.preview_event(k) == host.preview_event(key) for k in host.live_keys()):
        return False
    if not host.preview_memory_available():
        return False
    host.vpu_codec.kill_proc_tree(proc, host.signal.SIGSTOP)
    jobs.stopped[key] = (proc, tmp, mask, deadline)
    return True


def little_cores(host):
    """Return sorted CPU IDs of the low-power (little) cluster on heterogeneous SoCs, or [] otherwise."""
    if host._LITTLE_CORES_CACHE is not None:
        return list(host._LITTLE_CORES_CACHE)
    if os.name != "posix":
        host._LITTLE_CORES_CACHE = ()
        return []
    caps = {}
    base = "/sys/devices/system/cpu"
    try:
        entries = os.listdir(base)
    except OSError:
        entries = ()
    for name in entries:
        if not name.startswith("cpu") or not name[3:].isdigit():
            continue
        cid = int(name[3:])
        try:
            with open(os.path.join(base, name, "cpu_capacity"), "r", encoding="utf-8") as f:
                cap = int(f.read().strip())
            if cap > 0:
                caps[cid] = cap
        except (OSError, ValueError):
            continue
    if len(caps) >= 2:
        min_cap = min(caps.values())
        max_cap = max(caps.values())
        if min_cap < max_cap * 0.75:
            threshold = (min_cap + max_cap) * 0.5
            host._LITTLE_CORES_CACHE = tuple(sorted(c for c, v in caps.items() if v < threshold))
            return list(host._LITTLE_CORES_CACHE)
    host._LITTLE_CORES_CACHE = ()
    return []


def hw_preview_affinity(host, quality, profile, hetero_hybrid=False, hyb_slot=None):
    """Return (threads_override, hw_affinity_list) for HW preview/variant pipelines."""
    prof = host.vpu_codec.normalize_power_profile(profile)
    little = host._little_cores()
    if hetero_hybrid:
        if prof == "balanced" and len(little) >= 2:
            if len(little) >= 4:
                slot = 0 if (hyb_slot is None or (int(hyb_slot) & 1) == 0) else 1
                return "2", list(little[:2] if slot == 0 else little[2:4])
            return "2", list(little)
        return "1", None
    if quality in ("360p", "480p") and prof in ("balanced", "cool") and little:
        return None, list(little)
    return None, None


def run_variant(host, cmd, wanted, jobs=None, key=None, preferred=None, hd_preview=False, startup_boost=False,
                on_poll=None, poll_interval=0.45, hw_pipeline=False, hw_affinity=None):
    count = host.hw_thermal_tier() if hw_pipeline else host.preview_cores()
    if (not count and (wanted is not None or (os.name == "posix" and host._thermal_files))) or (wanted is not None and not wanted()):
        return False
    available = sorted(os.sched_getaffinity(0))
    target = [n for n in (preferred or (4, 5, 6, 7)) if n in available] or available
    hw_target = [n for n in hw_affinity if n in available] if hw_affinity else None

    def cpu_mask(core_count):
        if hw_pipeline:
            if hw_target:
                return hw_target
            return available
        if core_count <= 0:
            return target[:2]
        if (hd_preview and startup_boost and core_count == 3 and len(target) >= 4
                and host._thermal_value is not None and host._thermal_value < 65):
            return target[:4]
        return target[:min(core_count, len(target))]

    mask = cpu_mask(count)
    launcher = 'import os,sys;os.sched_setaffinity(0,set(map(int,sys.argv[1].split(","))));os.execvp(sys.argv[2],sys.argv[2:])'
    if jobs is not None and key in jobs.stopped and jobs.stopped[key][1] != cmd[-1]:
        jobs.discard(key)
    saved = jobs.stopped.pop(key, None) if jobs is not None else None
    stderr_cap_path = None
    if saved:
        proc, _tmp, mask, deadline = saved
    else:
        if jobs is not None:
            if len(jobs.stopped) >= 6:
                requested = set(host.live_keys())
                victim = next((k for k in jobs.stopped if k not in requested), next(iter(jobs.stopped)))
                jobs.discard(victim)
            launcher = ("import ctypes,os,signal\n"
                        "if ctypes.CDLL(None).prctl(1,signal.SIGKILL,0,0,0) or os.getppid()!=%d: raise SystemExit(1)\n"
                        % os.getpid()) + launcher
        cpu_list = ','.join(map(str, mask))
        full_mask = (not jobs) and (len(mask) == len(available)) and (set(mask) == set(available))
        if full_mask:
            pin = []
        elif (preferred or hw_target) and not jobs and _has_taskset():
            pin = ['taskset', '-c', cpu_list]
        else:
            pin = [sys.executable, '-c', launcher, cpu_list]
        popen_kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.name == "posix":
            popen_kw["start_new_session"] = True
        stderr_cap_path = None
        stderr_cap_fp = None
        if not jobs and host.diag_is_recording():
            try:
                tdir = host.diag_logger.diag_tmp_dir()
                os.makedirs(tdir, exist_ok=True)
                stderr_cap_path = os.path.join(tdir, "err-%d-%d.log" % (os.getpid(), threading.get_ident()))
                stderr_cap_fp = open(stderr_cap_path, "wb")
                popen_kw["stderr"] = stderr_cap_fp
            except Exception:
                stderr_cap_path = None
                stderr_cap_fp = None
        proc = subprocess.Popen(pin + cmd, **popen_kw)
        if stderr_cap_fp is not None:
            try:
                stderr_cap_fp.close()
            except OSError:
                pass
        deadline = time.monotonic() + 900
    parked = False
    stopped_by_caller = False
    _rv_t0 = time.monotonic()
    _rv_rc = None
    try:
        if saved:
            host.vpu_codec.kill_proc_tree(proc, host.signal.SIGCONT)
        while time.monotonic() < deadline:
            try:
                wait_iv = poll_interval() if callable(poll_interval) else poll_interval
                _rv_rc = proc.wait(timeout=wait_iv)
                return _rv_rc == 0
            except subprocess.TimeoutExpired:
                if on_poll is not None:
                    on_poll(False)
                count = host.hw_thermal_tier() if hw_pipeline else host.preview_cores()
                if (not count and (wanted is not None or (os.name == "posix" and host._thermal_files))) or (wanted is not None and not wanted()):
                    if jobs is not None:
                        parked = jobs.park(key, proc, cmd[-1], mask, deadline)
                    if not parked:
                        stopped_by_caller = True
                    return False
                new_mask = cpu_mask(count)
                if new_mask != mask:
                    try:
                        tids = os.listdir('/proc/%d/task' % proc.pid)
                    except OSError:
                        tids = ()
                    for tid in tids:
                        try:
                            os.sched_setaffinity(int(tid), new_mask)
                        except (ProcessLookupError, OSError):
                            continue
                    mask = new_mask
        return False
    finally:
        if not parked and proc.poll() is None:
            host.vpu_codec.kill_proc_tree(proc)
            proc.wait()
        if not saved and stderr_cap_path:
            try:
                rc_fin = _rv_rc if _rv_rc is not None else proc.poll()
                if stopped_by_caller:
                    if host.diag_is_recording():
                        host.diag_log("DEBUG", "preview", "proc_cancelled",
                                      hw=hw_pipeline, rc=rc_fin, ms=int((time.monotonic() - _rv_t0) * 1000),
                                      bin=os.path.basename(cmd[0]) if cmd else "")
                elif rc_fin not in (0, None):
                    tail = host.diag_logger.read_stderr_tail(stderr_cap_path) if host.diag_logger else ""
                    host.diag_log("WARN", "preview", "proc_fail", tail[:320],
                                  hw=hw_pipeline, rc=rc_fin, ms=int((time.monotonic() - _rv_t0) * 1000),
                                  bin=os.path.basename(cmd[0]) if cmd else "")
                elif host.diag_is_recording():
                    host.diag_log("DEBUG", "preview", "proc_done",
                                  hw=hw_pipeline, rc=rc_fin, ms=int((time.monotonic() - _rv_t0) * 1000),
                                  bin=os.path.basename(cmd[0]) if cmd else "")
            finally:
                try:
                    os.unlink(stderr_cap_path)
                except OSError:
                    pass


def get_variant(host, fp, qv, slot=True, wanted=None, jobs=None):
    """返回 qv 清晰度的缓存文件路径; 没有就排队转码一份, 失败回退原文件。"""
    mode, codec = host.video_codec_prefs()
    out = host._variant_path(fp, qv, codec=codec, mode=mode)
    if not out:
        return fp
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out
    if not os.path.isfile(host.FFMPEG_BIN):
        return fp
    if slot:
        host.USER_TRANS[0] += 1
        try:
            got = host.Q_SEM.acquire(timeout=600)
        finally:
            host.USER_TRANS[0] = max(0, host.USER_TRANS[0] - 1)
        if not got:
            return fp
    try:
        if os.path.isfile(out) and os.path.getsize(out) > 0:
            return out
        if not host.preview_memory_available():
            return fp
        try:
            inp = host.ffmpeg_input_for(fp)
        except OSError:
            return fp
        w, h, kbps = host._preview_profile(fp, qv, codec=codec)
        tmp = out + ".%d_%d.tmp" % (os.getpid(), threading.get_ident())
        cmd, used_hw = host.vpu_codec.build_variant_cmd(
            inp, tmp, w, h, kbps, mode, codec, host.FFMPEG_BIN, host.FFPROBE_BIN, fps=24,
            fp=fp, open_media_fn=host._open_media,
        )
        try:
            _, var_hw_aff = host._hw_preview_affinity(qv, host.video_power_profile(), hetero_hybrid=False) if used_hw else (None, None)
            ok = host.run_variant(cmd, wanted, (None if used_hw else jobs), (fp, qv),
                                  hw_pipeline=used_hw, hw_affinity=var_hw_aff)
            if used_hw and not (ok and os.path.isfile(tmp) and os.path.getsize(tmp) > 0) and (wanted is None or wanted()):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                sw_cmd, _ = host.vpu_codec.build_variant_cmd(
                    inp, tmp, w, h, kbps, "sw", codec, host.FFMPEG_BIN, host.FFPROBE_BIN, fps=24,
                )
                ok = host.run_variant(sw_cmd, wanted, jobs, (fp, qv))
            if ok and os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                os.replace(tmp, out)
                host.schedule_res_cleanup()
                return out
        except Exception:
            pass
        finally:
            if jobs is None or (fp, qv) not in jobs.stopped:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        return fp
    finally:
        if slot:
            host.Q_SEM.release()


# ---------------- Live Demand & Timeline Preview Hints ----------------

def live_keys(host):
    now = time.monotonic()
    with host._live_changed:
        sessions = sorted((s for s in host._live_clients.values() if s[1] > now and s[2]),
                          key=lambda s: (len(s[2]) != 1, -s[1]))
        return list(dict.fromkeys(key for session in sessions for key in session[2]))


def preheat_allowed(host):
    with host._live_changed:
        if any(s[3] and s[1] > time.monotonic() for s in host._live_clients.values()):
            return False
    return host.preview_cores() == 3


def live_worker(host):
    retry = {}
    jobs = host.SentryPreviewJobs()
    while True:
        delay = .5
        try:
            keys = host.live_keys()
            jobs.prune(keys)
            now = time.monotonic()
            retry = {k: t for k, t in retry.items() if k in keys and t > now}
            key = next((k for k in keys if k not in retry and not host._variant_ready(*k)), None)
            if key is None:
                delay = 5 if not retry else 1
            elif not host.USER_TRANS[0] and host.preview_cores() and host.Q_SEM.acquire(blocking=False):
                try:
                    sentry = (key[0].cat == 'SentryClips') if host._is_img(key[0]) else (
                        os.path.basename(os.path.dirname(os.path.dirname(key[0]))) == 'SentryClips')
                    host.get_variant(*key, slot=False, wanted=lambda: key in host.live_keys() and not host.USER_TRANS[0],
                                     jobs=jobs if sentry else None)
                    if key not in jobs.stopped and not host._variant_ready(*key):
                        retry[key] = time.monotonic() + 3
                finally:
                    host.Q_SEM.release()
                continue
        except Exception as exc:
            print("preview worker:", type(exc).__name__, flush=True)
            delay = 2
        with host._live_changed:
            host._live_changed.wait(timeout=delay)


def playback_archive_name(host, url):
    parts = url.split("/")
    if (len(parts) != 5 or parts[:2] != ["", "media"] or parts[2] not in host.CATS
            or not all(host.safe_name(p) == p and p not in (".", "..") for p in parts[3:])
            or not parts[-1].lower().endswith(".mp4")):
        return None
    return "/archive/" + "/".join(parts[2:])


def live_demand(host, body):
    if not isinstance(body, dict):
        return None
    client, rev, paths, qv = (body.get(k) for k in ('client', 'rev', 'paths', 'q'))
    if not isinstance(client, str) or not re.fullmatch('[0-9a-f]{32}', client):
        return None
    if type(rev) is not int or not isinstance(paths, list) or len(paths) > 8 or qv not in (*host.RES_SCALE, 'orig'):
        return None
    keys, files = [], {}
    for url in paths:
        if not isinstance(url, str):
            return None
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
        name = host.playback_archive_name(path)
        if not name:
            return None
        fp = host.resolve_media_url(path)
        if not fp or qv == 'orig':
            continue
        keys.append((fp, qv))
        variant = next((q for q in dict.fromkeys((qv, '480p', '360p', '720p')) if host._variant_ready(fp, q)), None)
        files[url] = url + '?livefile=' + variant if variant else url
    with host._live_changed:
        now = time.monotonic()
        for old in [k for k, s in host._live_clients.items() if s[1] <= now]:
            del host._live_clients[old]
        prev = host._live_clients.get(client)
        if prev and rev < prev[0]:
            return {}
        if not prev and len(host._live_clients) >= 128:
            return {}
        host._live_clients[client] = (rev, now + 24, keys, not body.get('closed'))
        if keys and not host._live_worker_started:
            threading.Thread(target=host.live_worker, daemon=True).start()
            host._live_worker_started = True
        host._live_changed.notify()
    raw_watch = body.get("watch")
    if isinstance(raw_watch, str) and re.fullmatch(r"[0-9a-zA-Z_-]{1,64}", raw_watch):
        raw_gen = body.get("gen")
        gen_val = raw_gen if type(raw_gen) is int and raw_gen > 0 else 0
        if body.get("closed"):
            host._cancel_watch_streams(raw_watch, gen=gen_val, permanent=True)
        elif qv == "orig":
            host._cancel_watch_streams(raw_watch, gen=gen_val, permanent=False)
    return files


def playback_variant_state(host, fp, qv, codec=None, mode=None):
    if host._variant_ready(fp, qv, codec=codec, mode=mode):
        return "ready"
    if not os.access(host.FFMPEG_BIN, os.X_OK):
        return "failed"
    eff_mode = mode if mode is not None else host.video_codec_prefs()[0]
    if eff_mode == "hw" and host.vpu_codec.probe_vpu_status(auto_load=False)["hw_available"]:
        return "pending" if host.hw_thermal_tier() else "cooling"
    return "pending" if host.preview_cores() else "cooling"


def attach_timeline_preview_hints(host, events, cat, client_hevc=False):
    """Attach preview_spec (and prewarmed-480p tags for SentryClips/SavedClips) to /api/timeline?gaps=0."""
    if not events or not os.access(host.FFMPEG_BIN, os.X_OK):
        return
    mode, pref_codec = host.video_codec_prefs()
    eff_hw = (mode == "hw" and host.vpu_codec.probe_vpu_status(auto_load=False)["hw_available"])
    eff_mode = "hw" if eff_hw else "sw"
    if not (host.hw_thermal_tier() if eff_hw else host.preview_cores()):
        return
    prev_codec = "h265" if (pref_codec == "h265" and client_hevc) else "h264"
    events[0]["preview_spec"] = {
        "seconds": host.PREVIEW_PART_SECONDS,
        "codec": prev_codec,
        "engine": eff_mode,
        "hevc": bool(client_hevc),
        "mimes": {q: host.vpu_codec.preview_mime(q, prev_codec, hw=eff_hw) for q in host.RES_SCALE},
    }
    if cat not in ("SentryClips", "SavedClips"):
        return
    res_mp4s = set()
    if prev_codec == pref_codec and os.path.isdir(host.RES_DIR):
        try:
            with os.scandir(host.RES_DIR) as it:
                for entry in it:
                    nm = entry.name
                    if nm.endswith(".mp4") and not nm.startswith(("sentry-", "push-")):
                        try:
                            if entry.stat(follow_symlinks=False).st_size > 0:
                                res_mp4s.add(nm)
                        except OSError:
                            pass
        except OSError:
            pass
    for ev in events:
        ev_name = ev.get("name") or ""
        img_vids = None
        arc_dir = os.path.join(host.ARCHIVE, cat, ev_name) if ev_name else ""
        for item in (ev.get("videos") or ()):
            pw = []
            if res_mp4s:
                fp = None
                fname = item.get("f") or ""
                src_kind = item.get("source") or ""
                if src_kind == "image" and ev_name and fname:
                    if img_vids is None:
                        img_ev = host.IMAGE_INDEX.list_category(cat, event=ev_name).get(ev_name) or {}
                        img_vids = img_ev.get("videos") or {}
                    fp = img_vids.get(fname)
                elif src_kind == "archive" and arc_dir and fname:
                    cand = os.path.join(arc_dir, fname)
                    if os.path.isfile(cand):
                        fp = os.path.realpath(cand)
                else:
                    url = item.get("url") or ""
                    fp = host.resolve_media_url(url) if url else None
                if fp:
                    vp = host._variant_path(fp, host.PREWARM_Q, codec=prev_codec, mode=eff_mode)
                    if vp and os.path.basename(vp) in res_mp4s:
                        pw.append(host.PREWARM_Q)
            item["prewarm"] = pw


# ---------------- Preview Stream Generations, Shared Init & fMP4 Parts Scheduler ----------------

def record_watch_gen(host, watch, gen, is_preview=False):
    if not watch or not gen or gen <= 0:
        return
    changed = False
    with host._watch_gens_lock:
        if is_preview and gen > host._watch_preview_gens.get(watch, 0):
            host._watch_preview_gens[watch] = gen
            if len(host._watch_preview_gens) > 128:
                for old_k in list(host._watch_preview_gens.keys())[:64]:
                    if old_k != watch:
                        host._watch_preview_gens.pop(old_k, None)
        prev = host._watch_gens.get(watch, 0)
        if gen > prev:
            host._watch_gens[watch] = gen
            changed = True
            if len(host._watch_gens) > 128:
                for old_k in list(host._watch_gens.keys())[:64]:
                    if old_k != watch:
                        host._watch_gens.pop(old_k, None)
    if changed:
        with host._part_queue_changed:
            host._part_queue_changed.notify_all()
        with host._part_ready_changed:
            host._part_ready_changed.notify_all()


def is_watch_gen_obsolete(host, watch, gen):
    if not watch or not gen or gen <= 0:
        return False
    with host._watch_gens_lock:
        return gen < host._watch_gens.get(watch, 0)


def cancel_watch_streams(host, watch, gen=0, permanent=False):
    if not watch:
        return
    cancelled_any = False
    max_active_gen = 0
    with host._part_ready_changed:
        for s in host._active_streams:
            if s.get("watch") == watch and not s.get("cancelled"):
                s["cancelled"] = True
                cancelled_any = True
                sg = s.get("gen") or 0
                if sg > max_active_gen:
                    max_active_gen = sg
    bump = max(int(gen or 0), max_active_gen + 1 if max_active_gen > 0 else 0)
    gen_changed = False
    with host._watch_gens_lock:
        prev = host._watch_gens.get(watch, 0)
        last_prev = host._watch_preview_gens.get(watch, 0)
        eff_bump = max(bump, last_prev + 1 if last_prev > 0 else 0)
        if permanent:
            target = max(prev + 1, eff_bump, 10 ** 9)
        else:
            target = max(prev, eff_bump) if eff_bump > 0 else prev
        if target > prev:
            host._watch_gens[watch] = target
            gen_changed = True
            if len(host._watch_gens) > 128:
                for old_k in list(host._watch_gens.keys())[:64]:
                    if old_k != watch:
                        host._watch_gens.pop(old_k, None)
    if cancelled_any or gen_changed:
        with host._part_queue_changed:
            host._part_queue_changed.notify_all()
        with host._part_ready_changed:
            host._part_ready_changed.notify_all()


def preview_batch_size(host, quality, ahead, warm, startup_boost, cache_only=False, hw=False, remaining=None):
    if warm:
        return 4 if hw else 2
    if cache_only:
        return 6 if (quality == '720p' or hw) else 4
    if hw:
        return max(1, int(remaining)) if remaining is not None else 60
    sw_cap = max(12, 24 // host.PREVIEW_PART_SECONDS)
    return min(sw_cap, max(1, int(remaining))) if remaining is not None else sw_cap


def should_use_hybrid_pulse(host, fp, quality, eff_mode, transport, ahead, cache_only, profile=None):
    if eff_mode != "hw" or transport != "m4s" or ahead or cache_only:
        return False
    prof = host.vpu_codec.normalize_power_profile(profile) if profile is not None else host.video_power_profile()
    if prof == "cool":
        return False
    if not host.vpu_codec.ffmpeg_supports_hls_segment_options(host.FFMPEG_BIN):
        return False
    if host.vpu_codec.has_vpu_transcode():
        return False
    if quality not in ("360p", "480p"):
        return False
    if not host.hybrid_burst_allowed():
        return False
    try:
        inp = host.ffmpeg_input_for(fp)
    except OSError:
        return False
    if not inp or str(inp).startswith(("http://", "https://")):
        return False
    si = host.vpu_codec.probe_mp4_stream_fast(fp, open_media_fn=host._open_media)
    return host.vpu_codec.can_hybrid_sw_dec(si, inp)


def can_hetero_hybrid_offload(host, fp, quality, eff_mode, transport, cache_only, profile=None):
    if eff_mode != "hw" or transport != "m4s" or cache_only:
        return False
    prof = host.vpu_codec.normalize_power_profile(profile) if profile is not None else host.video_power_profile()
    if prof == "cool":
        return False
    if not host.vpu_codec.ffmpeg_supports_hls_segment_options(host.FFMPEG_BIN):
        return False
    if not host.vpu_codec.has_vpu_transcode():
        return False
    if quality not in ("360p", "480p"):
        return False
    if not host.hybrid_burst_allowed():
        return False
    try:
        inp = host.ffmpeg_input_for(fp)
    except OSError:
        return False
    if not inp or str(inp).startswith(("http://", "https://")):
        return False
    si = host.vpu_codec.probe_mp4_stream_fast(fp, open_media_fn=host._open_media)
    return host.vpu_codec.can_hybrid_sw_dec(si, inp)


def mark_hw_preview_failed(host, fp, quality, codec):
    c = host.vpu_codec.normalize_video_codec(codec)
    now = time.monotonic()
    with host._HW_FAILED_LOCK:
        if len(host._HW_FAILED_CLIPS) >= 64:
            expired = [k for k, exp in host._HW_FAILED_CLIPS.items() if exp <= now]
            for k in expired:
                host._HW_FAILED_CLIPS.pop(k, None)
            if len(host._HW_FAILED_CLIPS) >= 64:
                host._HW_FAILED_CLIPS.pop(next(iter(host._HW_FAILED_CLIPS)), None)
        host._HW_FAILED_CLIPS[(fp, quality, c)] = now + host._HW_FAILED_TTL


def is_hw_preview_failed(host, fp, quality, codec):
    c = host.vpu_codec.normalize_video_codec(codec)
    now = time.monotonic()
    with host._HW_FAILED_LOCK:
        exp = host._HW_FAILED_CLIPS.get((fp, quality, c))
        if exp is None:
            return False
        if exp <= now:
            host._HW_FAILED_CLIPS.pop((fp, quality, c), None)
            return False
        return True


def clear_hw_preview_failed(host):
    with host._HW_FAILED_LOCK:
        host._HW_FAILED_CLIPS.clear()


def resolve_preview_profile(host, fp, quality, codec=None):
    """Resolve target (width, height, kbps) for a clip's preview quality & codec.

    Uses fast (<0.2ms, cached) MP4 moov dimensions so HW4 (~1.544:1) clips keep their
    native aspect ratio (16-aligned width + area-scaled bitrate) while HW3 (4:3) clips
    keep exact legacy dimensions (480x352 / 640x480 / 960x720) with codec-aware bitrates.
    """
    if codec is None:
        _, codec = host.video_codec_prefs()
    src_w = src_h = 0
    if fp is not None:
        try:
            si = host.vpu_codec.probe_mp4_stream_fast(fp, open_media_fn=host._open_media)
            if si:
                src_w = int(si.get("width") or 0)
                src_h = int(si.get("height") or 0)
        except Exception:
            pass
    return host.vpu_codec.preview_target_profile(
        quality, codec=codec, src_w=src_w, src_h=src_h, base_scales=host.RES_SCALE,
    )


def shared_init_key(host, quality, codec, eff_mode, width=None, height=None, kbps=None):
    if eff_mode != "hw" or quality not in host.RES_SCALE:
        return None
    c = host.vpu_codec.normalize_video_codec(codec)
    if width is None or height is None or kbps is None:
        dw, dh, dkbps = host.vpu_codec.preview_target_profile(
            quality, codec=c, src_w=0, src_h=0, base_scales=host.RES_SCALE,
        )
        w = int(dw if width is None else width)
        h = int(dh if height is None else height)
        k = int(dkbps if kbps is None else kbps)
    else:
        w, h, k = int(width), int(height), int(kbps)
    return ("hw", c, quality, w, h, k, host.RES_ENC_VER)


def shared_init_path(host, quality, codec, eff_mode, width=None, height=None, kbps=None):
    k = host._shared_init_key(quality, codec, eff_mode, width=width, height=height, kbps=kbps)
    if not k:
        return ""
    return os.path.join(host.RES_DIR, "sentry-6-init-%s-%s-%s-%dx%d-%dk-v%s.mp4" % k)


def get_shared_init(host, quality, codec, eff_mode, width=None, height=None, kbps=None):
    k = host._shared_init_key(quality, codec, eff_mode, width=width, height=height, kbps=kbps)
    if not k:
        return None
    with host._SHARED_INIT_LOCK:
        hit = host._SHARED_INIT_MEM.get(k)
        if hit is not None:
            return hit
    path = host._shared_init_path(quality, codec, eff_mode, width=width, height=height, kbps=kbps)
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    if not host.vpu_codec.is_valid_fmp4_init(raw):
        try:
            os.unlink(path)
        except OSError:
            pass
        return None
    with host._SHARED_INIT_LOCK:
        host._SHARED_INIT_MEM[k] = raw
    return raw


def save_shared_init(host, quality, codec, eff_mode, data, width=None, height=None, kbps=None):
    k = host._shared_init_key(quality, codec, eff_mode, width=width, height=height, kbps=kbps)
    if not k or not host.vpu_codec.is_valid_fmp4_init(data):
        return False
    with host._SHARED_INIT_LOCK:
        if host._SHARED_INIT_MEM.get(k) == data:
            return True
    path = host._shared_init_path(quality, codec, eff_mode, width=width, height=height, kbps=kbps)
    if not path:
        return False
    pub_tmp = "%s.pub-%d-%d" % (path, os.getpid(), threading.get_ident())
    try:
        os.makedirs(host.RES_DIR, exist_ok=True)
        with open(pub_tmp, "wb") as wf:
            wf.write(data)
        os.replace(pub_tmp, path)
    except OSError:
        try:
            os.unlink(pub_tmp)
        except OSError:
            pass
        return False
    with host._SHARED_INIT_LOCK:
        host._SHARED_INIT_MEM[k] = data
    return True


def min_m4s_frames(part, total_parts, duration, seconds=1):
    if part < total_parts - 1:
        return max(1, int(seconds * 24) - 2)
    tail = max(0.05, float(duration) - part * seconds)
    return max(1, int(round(tail * 24)) - 2)


def min_m4s_dur_ticks(part, total_parts, duration, seconds=1):
    seg_sec = float(seconds) if part < total_parts - 1 else max(0.05, float(duration) - part * seconds)
    return max(1, int(seg_sec * 90000 * 0.60))


def valid_preview_bytes(host, data, transport, min_frames=1, min_duration_ticks=0):
    if not data:
        return False
    if transport == "init":
        return host.vpu_codec.is_valid_fmp4_init(data)
    if transport == "m4s":
        return host.vpu_codec.is_valid_fmp4_segment(data, min_frames=min_frames, min_duration_ticks=min_duration_ticks)
    if transport == "mp4" and len(data) >= 8 and data[4:8] == b"ftyp" and b"moof" not in data[:16384]:
        return False
    return True


def valid_preview_part(host, path, transport, min_frames=1, min_duration_ticks=0):
    try:
        sz = os.path.getsize(path)
        if sz <= 0:
            return False
        if transport in ("init", "m4s", "mp4"):
            read_lim = (2 * 1024 * 1024) if transport == "m4s" else (65536 if transport == "init" else 16384)
            with open(path, "rb") as f:
                head = f.read(read_lim)
            return host._valid_preview_bytes(head, transport, min_frames=min_frames, min_duration_ticks=min_duration_ticks)
        return True
    except OSError:
        return False


def encode_preview_parts(host, fp, quality, prefix, index, duration, transport, ahead, connected, warm=False,
                         startup_boost=False, cache_only=False, codec=None, hw_hint=False, stream_meta=None,
                         mode=None, hybrid_burst=False, max_parts=None):
    seconds = host.PREVIEW_PART_SECONDS
    end = max(1, math.ceil((duration - .08) / seconds))
    fast_hd = quality == '720p'
    cores = host.preview_cores()
    pref_mode, pref_codec = host.video_codec_prefs()
    out_codec = host.vpu_codec.normalize_video_codec(codec if codec is not None else pref_codec)
    hw_avail = bool(host.vpu_codec.probe_vpu_status(auto_load=False)["hw_available"])
    if mode in ("hw", "sw"):
        eff_mode = mode
    else:
        eff_mode = "hw" if (pref_mode == "hw" and hw_avail) else "sw"
    strict_hw = (eff_mode == "hw" and transport == "m4s")
    use_hw_batch = bool(hw_hint or (eff_mode == "hw" and hw_avail))
    hetero_hybrid = bool(stream_meta and stream_meta.get("hetero_hybrid"))
    remaining = max(1, end - index)
    if max_parts is not None:
        batch_size = max(1, min(int(max_parts), remaining))
    elif hybrid_burst and not hetero_hybrid:
        pulse_parts = max(1, host.HYBRID_PULSE_SECONDS // seconds)
        batch_size = min(pulse_parts, remaining)
    else:
        batch_size = host._preview_batch_size(
            quality, ahead, warm, startup_boost, cache_only=cache_only, hw=use_hw_batch, remaining=remaining
        )
    count = min(batch_size, remaining)
    for step in range(1, count):
        step_path = "%s%d.%s" % (prefix, index + step, transport)
        step_min = min_m4s_frames(index + step, end, duration, seconds) if transport == "m4s" else 1
        step_dur = min_m4s_dur_ticks(index + step, end, duration, seconds) if transport == "m4s" else 0
        if host._valid_preview_part(step_path, transport, min_frames=step_min, min_duration_ticks=step_dur):
            count = step
            break
    if stream_meta is not None:
        stream_meta["end"] = index + count
    length = duration - index * seconds if index + count == end else count * seconds
    width, height, bitrate = host._preview_profile(fp, quality, codec=out_codec)
    prof = host.vpu_codec.normalize_power_profile(
        stream_meta.get("profile") if (stream_meta and stream_meta.get("profile")) else host.video_power_profile()
    )
    hyb_slot = (stream_meta or {}).get("hyb_slot")
    if hetero_hybrid and hyb_slot is None:
        cam_slot = host.cam_of(host._media_basename(fp))
        hyb_slot = (host.CAM_ORDER6.index(cam_slot) if cam_slot in host.CAM_ORDER6 else 0) & 1
    hw_threads, hw_affinity = (
        host._hw_preview_affinity(quality, prof, hetero_hybrid=hetero_hybrid, hyb_slot=hyb_slot)
        if (eff_mode == "hw" and (hetero_hybrid or not hybrid_burst))
        else (None, None)
    )
    threads = hw_threads if hw_threads is not None else ("3" if cores >= 3 else "2")
    use_ultrafast = fast_hd or cores <= 2
    try:
        inp = host.ffmpeg_input_for(fp)
    except OSError:
        return
    run_tag = "%d-%d" % (os.getpid(), threading.get_ident())
    if transport == "m4s":
        tmp = "%s%s-%%d.m4s" % (prefix, run_tag)
        init_tmp = "%s%s-init.mp4" % (prefix, run_tag)
        playlist_tmp = "%s%s.m3u8" % (prefix, run_tag)
        init_final = prefix + "init.mp4"
    else:
        tmp = prefix + "%s-%%d.tmp" % run_tag
        init_tmp = None
        playlist_tmp = None
        init_final = None

    cmd, used_hw = host.vpu_codec.build_preview_parts_cmd(
        fp, inp, tmp, index, count, length, seconds, width, height, bitrate, transport,
        eff_mode, out_codec, host.FFMPEG_BIN, host.FFPROBE_BIN, threads=threads, use_ultrafast=use_ultrafast,
        quality=quality, open_media_fn=host._open_media,
        init_path=init_tmp, playlist_path=playlist_tmp, hybrid_sw_dec=bool(hybrid_burst),
    )
    used_xcd = bool(used_hw and cmd and "/vpu_transcode" in str(cmd[-1]))
    if strict_hw and not used_hw:
        if stream_meta is not None:
            stream_meta["hw_fallback"] = True
        host._mark_hw_preview_failed(fp, quality, out_codec)
        return
    published = set()
    init_state = {"timescale": 0, "published": False, "used_hw": used_hw, "used_xcd": used_xcd}

    def cleanup_temps():
        extra = [init_tmp, playlist_tmp] if transport == "m4s" else []
        for p in extra:
            if not p:
                continue
            for cand in (p, p + ".tmp"):
                try:
                    os.unlink(cand)
                except FileNotFoundError:
                    pass
        for part in range(index, index + count):
            p = tmp % part
            for cand in (p, p + ".tmp"):
                try:
                    os.unlink(cand)
                except FileNotFoundError:
                    pass

    def publish(finished=False):
        moved = False
        if transport == "m4s":
            if init_state["timescale"] <= 0 and init_tmp and os.path.isfile(init_tmp):
                try:
                    with open(init_tmp, "rb") as f:
                        ib = f.read()
                except OSError:
                    ib = b""
                if host.vpu_codec.is_valid_fmp4_init(ib):
                    init_state["timescale"] = host.vpu_codec.parse_fmp4_init_timescale(ib)
                    if not init_state["published"]:
                        shared_ok = False
                        if init_state["used_hw"]:
                            if init_state["used_xcd"] or not host._get_shared_init(quality, out_codec, "hw", width=width, height=height, kbps=bitrate):
                                shared_ok = host._save_shared_init(quality, out_codec, "hw", ib, width=width, height=height, kbps=bitrate)
                            else:
                                shared_ok = True
                        if shared_ok:
                            moved = True
                        else:
                            need_write = not host._valid_preview_part(init_final, "init")
                            if need_write:
                                pub_tmp = "%s.pub-%s" % (init_final, run_tag)
                                for attempt in range(2):
                                    try:
                                        with open(pub_tmp, "wb") as wf:
                                            wf.write(ib)
                                        os.replace(pub_tmp, init_final)
                                        host._preview_lru_record(init_final, len(ib))
                                        moved = True
                                        break
                                    except OSError as ex:
                                        try:
                                            os.unlink(pub_tmp)
                                        except OSError:
                                            pass
                                        if attempt == 0 and ex.errno == errno.ENOSPC and host._preview_lru_evict_fraction(0.5):
                                            continue
                                        break
                        init_state["published"] = True
            if init_state["timescale"] > 0:
                ts = init_state["timescale"]
                consec_missing = 0
                for part in range(index, index + count):
                    if part in published:
                        continue
                    part_tmp = tmp % part
                    if not os.path.isfile(part_tmp):
                        consec_missing += 1
                        if not finished and consec_missing >= 2:
                            break
                        continue
                    consec_missing = 0
                    try:
                        with open(part_tmp, "rb") as f:
                            sb = f.read()
                    except OSError:
                        continue
                    need_frames = min_m4s_frames(part, end, duration, seconds)
                    need_dur = min_m4s_dur_ticks(part, end, duration, seconds) if ts == 90000 else 0
                    if not host.vpu_codec.is_valid_fmp4_segment(sb, min_frames=need_frames, min_duration_ticks=need_dur):
                        if not finished:
                            continue
                        try:
                            os.unlink(part_tmp)
                        except OSError:
                            pass
                        continue
                    final_path = "%s%d.m4s" % (prefix, part)
                    if init_state["used_xcd"]:
                        # vpu_transcode already atomically renamed part_tmp inside pdir;
                        # zero-copy os.replace skips writing a redundant tmpfs copy + unlink.
                        for attempt in range(2):
                            try:
                                os.replace(part_tmp, final_path)
                                host._preview_lru_record(final_path, len(sb))
                                published.add(part)
                                if stream_meta is not None:
                                    stream_meta["published_count"] = len(published)
                                moved = True
                                break
                            except OSError as ex:
                                if attempt == 0 and ex.errno == errno.ENOSPC and host._preview_lru_evict_fraction(0.5):
                                    continue
                                break
                        continue
                    rebased = host.vpu_codec.rebase_fmp4_segment(
                        sb, ts, part * seconds, seq_num=part + 1
                    )
                    pub_tmp = "%s.pub-%s" % (final_path, run_tag)
                    for attempt in range(2):
                        try:
                            with open(pub_tmp, "wb") as wf:
                                wf.write(rebased)
                            os.replace(pub_tmp, final_path)
                            host._preview_lru_record(final_path, len(rebased))
                            published.add(part)
                            if stream_meta is not None:
                                stream_meta["published_count"] = len(published)
                            moved = True
                            try:
                                os.unlink(part_tmp)
                            except OSError:
                                pass
                            break
                        except OSError as ex:
                            try:
                                os.unlink(pub_tmp)
                            except OSError:
                                pass
                            if attempt == 0 and ex.errno == errno.ENOSPC and host._preview_lru_evict_fraction(0.5):
                                continue
                            break
        else:
            for part in range(index, index + count):
                if part in published:
                    continue
                part_tmp = tmp % part
                if ((finished or os.path.exists(tmp % (part + 1)))
                        and os.path.isfile(part_tmp) and host._valid_preview_part(part_tmp, transport)):
                    try:
                        final_path = "%s%d.%s" % (prefix, part, transport)
                        part_sz = os.path.getsize(part_tmp)
                        os.replace(part_tmp, final_path)
                        host._preview_lru_record(final_path, part_sz)
                        published.add(part)
                        if stream_meta is not None:
                            stream_meta["published_count"] = len(published)
                        moved = True
                    except OSError:
                        pass
        if moved:
            with host._part_ready_changed:
                host._part_ready_changed.notify_all()

    _enc_t0 = time.monotonic()
    try:
        cam = host.cam_of(host._media_basename(fp))
        camera_index = host.CAM_ORDER6.index(cam) if cam in host.CAM_ORDER6 else 0
        rot_pool = host._BIG_CORE_ROTATIONS if cores >= 3 else host._BIG_CORE_ROTATIONS_2
        preferred = rot_pool[(index + camera_index) % len(rot_pool)]
        poll_iv = (lambda: 0.01 if not published else 0.04)
        complete = host.run_variant(cmd, connected, preferred=preferred, hd_preview=fast_hd,
                                    startup_boost=fast_hd and startup_boost, on_poll=publish, poll_interval=poll_iv,
                                    hw_pipeline=used_hw, hw_affinity=(hw_affinity if used_hw else None))
        publish(complete)
        cancelled = bool(stream_meta and stream_meta.get("cancelled"))
        enc_ms = int((time.monotonic() - _enc_t0) * 1000)
        if published:
            host.diag_incr("preview_hw_ok" if used_hw else "preview_sw_ok")
            host.diag_log("DEBUG", "preview", "encode_batch",
                          q=quality, mode=("hw" if used_hw else "sw"), codec=out_codec,
                          idx=index, parts=len(published), ms=enc_ms, cancelled=cancelled)
        elif not cancelled and connected():
            host.diag_incr("preview_hw_fail" if used_hw else "preview_sw_fail")
        if used_hw and not published and not cancelled and connected() and host.hw_thermal_tier():
            host.diag_incr("preview_fallback_sw")
            host.diag_log("WARN", "preview", "hw_fallback_sw",
                          q=quality, codec=out_codec, idx=index, transport=transport, ms=enc_ms)
            if transport == "m4s":
                if stream_meta is not None:
                    stream_meta["hw_fallback"] = True
                host._mark_hw_preview_failed(fp, quality, out_codec)
            elif not complete:
                cleanup_temps()
                init_state["timescale"] = 0
                init_state["published"] = False
                init_state["used_hw"] = False
                sw_cmd, _ = host.vpu_codec.build_preview_parts_cmd(
                    fp, inp, tmp, index, count, length, seconds, width, height, bitrate, transport,
                    "sw", out_codec, host.FFMPEG_BIN, host.FFPROBE_BIN, threads=threads, use_ultrafast=use_ultrafast,
                    quality=quality, open_media_fn=host._open_media,
                    init_path=init_tmp, playlist_path=playlist_tmp,
                )
                complete = host.run_variant(sw_cmd, connected, preferred=preferred, hd_preview=fast_hd,
                                            startup_boost=fast_hd and startup_boost, on_poll=publish, poll_interval=0.04)
                publish(complete)
    finally:
        cleanup_temps()


def stream_covers(stream, prefix, transport, index, priority, want_init=False):
    if not stream or stream["done"]:
        return False
    if stream["prefix"] != prefix or stream["transport"] != transport:
        return False
    if want_init:
        return True
    if not (stream["start"] <= index < stream["end"]):
        return False
    return stream["yielded"] or index == stream["start"] or priority >= stream["priority"]


def mem_available_kb():
    try:
        with open("/proc/meminfo") as info:
            for line in info:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return 1024 * 1024


def hw_preview_slots(host, mode, quality=None, priority=2):
    if (mode == "hw" and host._encode_preview_parts is host._ORIGINAL_ENCODE_PREVIEW_PARTS
            and host.vpu_codec.probe_vpu_status(auto_load=False)["hw_available"]):
        tier = host.hw_thermal_tier()
        if tier <= 0:
            return 0
        if quality in ("360p", "480p") and tier >= 3:
            avail_kb = host._mem_available_kb()
            if avail_kb < 320000 and host._PREVIEW_LRU_BYTES[0] > 32 * 1024 * 1024:
                host._preview_lru_trim(max_bytes=32 * 1024 * 1024)
                avail_kb = host._mem_available_kb()
            if avail_kb >= 320000:
                return 4
        if quality == "720p" and tier >= 3:
            avail_kb = host._mem_available_kb()
            if avail_kb < 450000 and host._PREVIEW_LRU_BYTES[0] > 32 * 1024 * 1024:
                host._preview_lru_trim(max_bytes=32 * 1024 * 1024)
                avail_kb = host._mem_available_kb()
            if avail_kb >= 450000:
                return 4
            if avail_kb >= 320000:
                return 3
        if tier >= 2:
            return 2
    return 1


def preview_part(host, fp, quality, index, duration, transport, ahead, connected, warm=False, prime=False,
                 cache_only=False, lead_ds=999, codec=None, watch="", gen=0, want_init=False, mode=None,
                 max_parts=None, prestart_claim_sec=0.0):
    """Encode the requested time window in the same thermal and CPU slot as full previews."""
    host._record_watch_gen(watch, gen, is_preview=True)
    pref_mode, pref_codec = host.video_codec_prefs()
    out_codec = host.vpu_codec.normalize_video_codec(codec if codec is not None else pref_codec)
    hw_avail = bool(host.vpu_codec.probe_vpu_status(auto_load=False)["hw_available"])
    req_mode = mode if mode in ("hw", "sw") else None
    if req_mode == "sw":
        eff_mode_now = "sw"
    elif req_mode == "hw":
        if transport == "m4s" and not (pref_mode == "hw" and hw_avail):
            raise host.PreviewHwFallbackError("hw preview unavailable")
        eff_mode_now = "hw" if (pref_mode == "hw" and hw_avail) else "sw"
    else:
        eff_mode_now = "hw" if (pref_mode == "hw" and hw_avail) else "sw"
    key = os.path.basename(host._variant_path(fp, quality, codec=out_codec, mode=eff_mode_now))
    if not key:
        return None
    pdir = host._ensure_preview_cache_dir()
    prefix = os.path.join(pdir, "sentry-6-%s-" % key[:-4])
    init_target = prefix + "init.mp4"
    target = init_target if want_init else ("%s%d.%s" % (prefix, index, transport))
    check_transport = "init" if want_init else transport
    total_parts_all = max(1, math.ceil((duration - .08) / host.PREVIEW_PART_SECONDS))
    min_frames = min_m4s_frames(index, total_parts_all, duration, host.PREVIEW_PART_SECONDS) if check_transport == "m4s" else 1
    min_dur_ticks = min_m4s_dur_ticks(index, total_parts_all, duration, host.PREVIEW_PART_SECONDS) if check_transport == "m4s" else 0
    is_prestart = prestart_claim_sec > 0.0
    if not is_prestart and not cache_only:
        now_touch = time.monotonic()
        with host._part_ready_changed:
            for s in host._active_streams:
                if s["prefix"] == prefix and s["transport"] == transport:
                    if not s.get("claimed", True):
                        s["claimed"] = True
                    s["last_touch"] = now_touch

    def cached(allow_unlink=True):
        if want_init and eff_mode_now == "hw":
            pw, ph, pkbps = host._preview_profile(fp, quality, codec=out_codec)
            shared = host._get_shared_init(quality, out_codec, "hw", width=pw, height=ph, kbps=pkbps)
            if shared:
                return shared
        if cache_only and not want_init:
            total = total_parts_all
            missing = index
            while missing < total:
                part_path = "%s%d.%s" % (prefix, missing, transport)
                part_min = min_m4s_frames(missing, total, duration, host.PREVIEW_PART_SECONDS) if transport == "m4s" else 1
                part_dur = min_m4s_dur_ticks(missing, total, duration, host.PREVIEW_PART_SECONDS) if transport == "m4s" else 0
                if not host._valid_preview_part(part_path, transport, min_frames=part_min, min_duration_ticks=part_dur):
                    break
                missing += 1
            return missing if missing > index else None
        try:
            with open(target, "rb") as f:
                raw = f.read()
        except OSError:
            return None
        if not host._valid_preview_bytes(raw, check_transport, min_frames=min_frames, min_duration_ticks=min_dur_ticks):
            if allow_unlink:
                try:
                    os.unlink(target)
                except OSError:
                    pass
                host._preview_lru_remove(target, pdir=pdir)
            return None
        host._preview_lru_touch(target, len(raw), pdir=pdir)
        return raw

    data = cached(allow_unlink=(host._part_running == 0))
    if data:
        return data
    now = time.monotonic()
    deadline = now + 24
    outer_prestart_deadline = (now + float(prestart_claim_sec)) if is_prestart else 0.0
    priority = 3 if cache_only else (0 if (want_init or not ahead) else (1 if prime else 2))
    lead_sec = max(0, min(999, int(lead_ds))) / 10.0 if not cache_only else 999.0
    lead_rank = now + lead_sec
    ticket = (priority, object(), prefix, transport, index, lead_rank, want_init, gen)
    ticket_active = True
    with host._part_queue_changed:
        place = next((i for i, queued in enumerate(host._part_waiters)
                      if (queued[0], queued[5]) > (priority, lead_rank)), len(host._part_waiters))
        host._part_waiters.insert(place, ticket)
        host._part_queue_changed.notify_all()

    def leave_queue():
        nonlocal ticket_active
        if not ticket_active:
            return
        with host._part_queue_changed:
            if ticket_active:
                host._part_waiters.remove(ticket)
                ticket_active = False
                host._part_queue_changed.notify_all()

    def first_in_queue():
        with host._part_queue_changed:
            return bool(host._part_waiters) and host._part_waiters[0] == ticket

    def ticket_eligible_locked(max_slots):
        if host._part_running >= max_slots or not ticket_active:
            return False
        with host._part_ready_changed:
            live = list(host._active_streams)
        avail = 1 if host._part_running == 0 else (max_slots - host._part_running)
        picked = 0
        seen_keys = set()
        for q in host._part_waiters:
            if any(stream_covers(s, q[2], q[3], q[4], q[0], want_init=q[6]) for s in live):
                continue
            key_qt = (q[2], q[3])
            if key_qt in seen_keys:
                if q == ticket:
                    return False
                continue
            seen_keys.add(key_qt)
            if q == ticket:
                return True
            picked += 1
            if picked >= avail:
                return False
        return False

    def still_needed(hw_multi=False):
        if not connected() or time.monotonic() >= deadline or host._is_watch_gen_obsolete(watch, gen):
            return False
        if not hw_multi:
            return first_in_queue()
        with host._part_queue_changed:
            with host._part_ready_changed:
                live = list(host._active_streams)
            running = host._part_running
            higher = None
            for q in host._part_waiters:
                if q == ticket:
                    break
                if q[0] < priority and not any(stream_covers(s, q[2], q[3], q[4], q[0], want_init=q[6]) for s in live):
                    higher = q[0]
                    break
        if higher is not None:
            if higher >= 1 and running < host._hw_preview_slots(eff_mode_now, quality, higher):
                return True
            return False
        return True

    def release_slot(stream_obj=None):
        release_sem = False
        with host._part_queue_changed:
            if stream_obj is not None:
                with host._part_ready_changed:
                    stream_obj["done"] = True
                    if stream_obj in host._active_streams:
                        host._active_streams.remove(stream_obj)
                    host._active_stream = host._active_streams[0] if host._active_streams else None
                    host._part_ready_changed.notify_all()
            host._part_running = max(0, host._part_running - 1)
            if host._part_running == 0:
                release_sem = True
            host._part_queue_changed.notify_all()
        if release_sem:
            host.Q_SEM.release()

    host.USER_TRANS[0] += 1
    try:
        while time.monotonic() < deadline and connected() and not host._is_watch_gen_obsolete(watch, gen):
            if is_prestart and time.monotonic() >= outer_prestart_deadline:
                return None
            data = cached(allow_unlink=(host._part_running == 0))
            if data:
                return data
            with host._part_ready_changed:
                covering = next(
                    (s for s in host._active_streams if stream_covers(s, prefix, transport, index, priority, want_init=want_init)),
                    None,
                )
                if not cache_only and covering is not None:
                    if not is_prestart:
                        covering["claimed"] = True
                        covering["last_touch"] = time.monotonic()
                    if priority < covering["priority"]:
                        covering["priority"] = priority
                    host._part_ready_changed.wait(0.05)
                    if covering.get("hw_fallback") and not covering.get("cancelled"):
                        raise host.PreviewHwFallbackError("hw preview failed, fallback to sw")
                    continue
            max_slots = host._hw_preview_slots(eff_mode_now, quality, priority)
            hw_budget = max_slots > 1 or (eff_mode_now == "hw" and host._encode_preview_parts is host._ORIGINAL_ENCODE_PREVIEW_PARTS
                                          and hw_avail)
            hw_mode = max_slots > 1
            total_parts = total_parts_all
            prof = host.video_power_profile()
            use_hybrid = (
                max_parts is None
                and host._encode_preview_parts is host._ORIGINAL_ENCODE_PREVIEW_PARTS
                and host._should_use_hybrid_pulse(fp, quality, eff_mode_now, transport, ahead, cache_only, profile=prof)
            )
            hetero_eligible = (
                max_parts is None
                and not use_hybrid
                and host._encode_preview_parts is host._ORIGINAL_ENCODE_PREVIEW_PARTS
                and host._can_hetero_hybrid_offload(fp, quality, eff_mode_now, transport, cache_only, profile=prof)
            )
            pulse_parts = max(1, host.HYBRID_PULSE_SECONDS // host.PREVIEW_PART_SECONDS)

            def calc_batch_end(hw_flag, is_pulse=None):
                rem = max(1, total_parts - index)
                pulse = use_hybrid if is_pulse is None else bool(is_pulse)
                if max_parts is not None:
                    sz = max(1, min(int(max_parts), rem))
                elif pulse:
                    sz = min(pulse_parts, rem)
                else:
                    sz = host._preview_batch_size(
                        quality, ahead or cache_only, warm, prime, cache_only=cache_only, hw=hw_flag,
                        remaining=rem,
                    )
                return min(total_parts, index + sz)

            batch_end = calc_batch_end(hw_mode)
            now_stream = time.monotonic()
            prestart_deadline = (now_stream + float(prestart_claim_sec)) if is_prestart else 0.0
            stream = {
                "prefix": prefix, "transport": transport, "start": index, "end": batch_end,
                "priority": priority, "done": False, "cancelled": False, "yielded": False,
                "hw": hw_mode, "watch": watch, "gen": gen, "published_count": 0,
                "hw_fallback": False, "hybrid": use_hybrid, "hetero_hybrid": False,
                "profile": prof, "hyb_slot": None,
                "claimed": (not is_prestart), "prestart_deadline": prestart_deadline,
                "last_touch": now_stream,
            }
            need_sem = False
            claimed_slot = False
            resource_ok = True
            with host._part_queue_changed:
                if max_slots <= 0:
                    resource_ok = False
                else:
                    with host._part_ready_changed:
                        already_covered = (not cache_only) and any(
                            stream_covers(s, prefix, transport, index, priority, want_init=want_init)
                            for s in host._active_streams
                        )
                    if already_covered:
                        continue
                    if not ticket_eligible_locked(max_slots):
                        host._part_queue_changed.wait(.05)
                        continue
                    if not (host.hw_thermal_tier() if hw_budget else host.preview_cores()) or not host.preview_memory_available():
                        resource_ok = False
                    elif 0 < host._part_running < max_slots:
                        host._part_running += 1
                        with host._part_ready_changed:
                            if hetero_eligible and hw_mode:
                                hw_dec_active = sum(
                                    1 for s in host._active_streams
                                    if s.get("hw") and not s.get("hybrid") and not s.get("done") and not s.get("cancelled")
                                )
                                used_hyb_slots = {
                                    s.get("hyb_slot") for s in host._active_streams
                                    if s.get("hw") and s.get("hybrid") and not s.get("done") and not s.get("cancelled")
                                }
                                hyb_active = sum(
                                    1 for s in host._active_streams
                                    if s.get("hw") and s.get("hybrid") and not s.get("done") and not s.get("cancelled")
                                )
                                if hw_dec_active >= 2 and hyb_active < 2:
                                    stream["hybrid"] = True
                                    stream["hetero_hybrid"] = True
                                    stream["hyb_slot"] = 0 if 0 not in used_hyb_slots else 1
                                    stream["end"] = calc_batch_end(hw_mode, is_pulse=False)
                            host._active_streams.append(stream)
                            host._active_stream = host._active_streams[0]
                            host._part_ready_changed.notify_all()
                        host._part_queue_changed.notify_all()
                        claimed_slot = True
                    else:
                        need_sem = True
            if not resource_ok:
                time.sleep(.15)
                continue
            if need_sem:
                if not host.Q_SEM.acquire(timeout=.05):
                    continue
                drop_sem = False
                with host._part_queue_changed:
                    max_slots = host._hw_preview_slots(eff_mode_now, quality, priority)
                    hw_mode = max_slots > 1
                    stream["hw"] = hw_mode
                    stream["end"] = calc_batch_end(hw_mode)
                    with host._part_ready_changed:
                        already_covered = (not cache_only) and any(
                            stream_covers(s, prefix, transport, index, priority, want_init=want_init)
                            for s in host._active_streams
                        )
                    if host._part_running > 0 or already_covered or not ticket_eligible_locked(max_slots):
                        drop_sem = True
                    else:
                        host._part_running += 1
                        with host._part_ready_changed:
                            host._active_streams.append(stream)
                            host._active_stream = host._active_streams[0]
                            host._part_ready_changed.notify_all()
                        claimed_slot = True
                        if max_slots > 1:
                            host._part_queue_changed.notify_all()
                if drop_sem:
                    host.Q_SEM.release()
                    continue
            if not claimed_slot:
                continue
            data = cached()
            if data:
                release_slot(stream)
                return data

            def stream_still_needed():
                if stream.get("cancelled") or host._is_watch_gen_obsolete(watch, gen):
                    stream["cancelled"] = True
                    return False
                if not stream["claimed"] and stream["prestart_deadline"] and time.monotonic() >= stream["prestart_deadline"]:
                    stream["cancelled"] = True
                    return False
                if not stream["yielded"]:
                    if not still_needed(hw_multi=stream["hw"]):
                        stream["cancelled"] = True
                        return False
                    return True
                if not cache_only:
                    idle_sec = time.monotonic() - stream.get("last_touch", 0.0)
                    if idle_sec > host.PREVIEW_YIELDED_IDLE_SEC or (
                        host.MEDIA_ACTIVE[0] > 0 and stream["published_count"] >= 4
                        and idle_sec > host.PREVIEW_YIELDED_MEDIA_IDLE_SEC
                    ):
                        stream["cancelled"] = True
                        return False
                if not (host.hw_thermal_tier() if stream["hw"] else host.preview_cores()) or not host.preview_memory_available():
                    stream["cancelled"] = True
                    return False
                with host._part_queue_changed:
                    with host._part_ready_changed:
                        live = list(host._active_streams)
                    running = host._part_running
                    for q in host._part_waiters:
                        if q[0] == 0 and not q[6] and q[2] == prefix and q[3] == transport and not (stream["start"] <= q[4] < stream["end"]):
                            stream["cancelled"] = True
                            return False
                    head = None
                    uncovered_p0 = set()
                    uncovered_p2 = set()
                    for q in host._part_waiters:
                        if any(s is not stream and stream_covers(s, q[2], q[3], q[4], q[0], want_init=q[6]) for s in live):
                            continue
                        if head is None:
                            head = q
                        if q[2] == prefix and q[3] == transport and (q[6] or index <= q[4] < stream["end"]):
                            continue
                        if q[0] == 0:
                            uncovered_p0.add((q[2], q[3]))
                        if q[0] <= 2:
                            uncovered_p2.add((q[2], q[3]))
                    if head is None:
                        return True
                    if head[2] == prefix and head[3] == transport and (head[6] or index <= head[4] < stream["end"]):
                        return True
                    if not stream["hw"]:
                        sw_min = max(2, 4 // host.PREVIEW_PART_SECONDS)
                        if head[0] > 0 and stream["published_count"] < sw_min and head[0] >= stream["priority"]:
                            return True
                        stream["cancelled"] = True
                        return False
                    max_for_head = host._hw_preview_slots(eff_mode_now, quality, head[0])
                    hw_start_min = max(2, 4 // host.PREVIEW_PART_SECONDS)
                    hw_fair_min = max(4, 8 // host.PREVIEW_PART_SECONDS)
                    # Count peer streams already cancelling under the queue lock so N running slots
                    # only yield as many slots as distinct waiting cameras need (e.g. 2 slots for 6-cam overview).
                    yielding_peers = sum(
                        1 for s in live
                        if s is not stream and not s.get("done") and s.get("cancelled")
                    )
                    effective_running = max(0, running - yielding_peers)
                    if head[0] == 0:
                        if running >= max_for_head and (
                            stream["priority"] > 0
                            or (head[7] and stream["gen"] and head[7] > stream["gen"])
                            or (
                                stream["published_count"] >= hw_start_min
                                and yielding_peers < len(uncovered_p0)
                            )
                        ):
                            stream["cancelled"] = True
                            return False
                        return True
                    if (
                        running >= max_for_head
                        and head[0] <= 2
                        and stream["published_count"] >= hw_fair_min
                        and yielding_peers < len(uncovered_p2)
                    ):
                        stream["cancelled"] = True
                        return False
                    if head[0] >= stream["priority"] or effective_running < max_for_head:
                        return True
                    stream["cancelled"] = True
                    return False

            host.USER_TRANS[0] += 1

            def run_stream():
                try:
                    encode_fn = host._encode_preview_parts
                    if encode_fn is host._ORIGINAL_ENCODE_PREVIEW_PARTS:
                        encode_fn(fp, quality, prefix, index, duration, transport,
                                  ahead or cache_only, stream_still_needed, warm,
                                  startup_boost=prime, cache_only=cache_only, codec=out_codec,
                                  hw_hint=stream["hw"], stream_meta=stream, mode=eff_mode_now,
                                  hybrid_burst=bool(stream["hybrid"]), max_parts=max_parts)
                    else:
                        encode_fn(fp, quality, prefix, index, duration, transport,
                                  ahead or prime or cache_only, stream_still_needed, warm,
                                  startup_boost=prime)
                except Exception:
                    pass
                finally:
                    release_sem = False
                    with host._part_queue_changed:
                        with host._part_ready_changed:
                            stream["done"] = True
                            if stream in host._active_streams:
                                host._active_streams.remove(stream)
                            host._active_stream = host._active_streams[0] if host._active_streams else None
                            host._part_ready_changed.notify_all()
                        host._part_running = max(0, host._part_running - 1)
                        if host._part_running == 0:
                            release_sem = True
                        host.USER_TRANS[0] = max(0, host.USER_TRANS[0] - 1)
                        host._part_queue_changed.notify_all()
                    if release_sem:
                        host.Q_SEM.release()

            try:
                threading.Thread(target=run_stream, daemon=True).start()
            except Exception:
                with host._part_queue_changed:
                    host.USER_TRANS[0] = max(0, host.USER_TRANS[0] - 1)
                release_slot(stream)
                raise
            while time.monotonic() < deadline and connected() and not host._is_watch_gen_obsolete(watch, gen):
                if is_prestart and not stream["claimed"] and stream["prestart_deadline"] and time.monotonic() >= stream["prestart_deadline"]:
                    stream["cancelled"] = True
                    return None
                if not cache_only:
                    data = cached(allow_unlink=False)
                    if data:
                        leave_queue()
                        with host._part_ready_changed:
                            stream["yielded"] = True
                            stream["last_touch"] = time.monotonic()
                            host._part_ready_changed.notify_all()
                        if not host._preview_using_ram(pdir):
                            host.schedule_res_cleanup()
                        return data
                with host._part_ready_changed:
                    if stream["done"]:
                        break
                    host._part_ready_changed.wait(0.05)
            data = cached()
            if data:
                if not host._preview_using_ram(pdir):
                    host.schedule_res_cleanup()
                return data
            if stream.get("hw_fallback") and not stream["cancelled"]:
                raise host.PreviewHwFallbackError("hw preview failed, fallback to sw")
            if stream["done"] and not stream["cancelled"] and (host.hw_thermal_tier() if stream["hw"] else host.preview_cores()) and still_needed(hw_multi=stream["hw"]):
                raise ValueError("preview encoding failed")
    finally:
        host.USER_TRANS[0] = max(0, host.USER_TRANS[0] - 1)
        leave_queue()
    return None


def kick_preview_prestart(host, fp, quality, at_part, duration, codec, watch, gen, claim_sec=2.0):
    if host._is_watch_gen_obsolete(watch, gen):
        return False
    if host._encode_preview_parts is host._ORIGINAL_ENCODE_PREVIEW_PARTS:
        if not os.access(host.FFMPEG_BIN, os.X_OK) or not host.hw_thermal_tier():
            return False
    out_codec = host.vpu_codec.normalize_video_codec(codec)
    key = os.path.basename(host._variant_path(fp, quality, codec=out_codec, mode="hw"))
    if not key:
        return False
    prefix = os.path.join(host._ensure_preview_cache_dir(), "sentry-6-%s-" % key[:-4])
    total = max(1, math.ceil((duration - .08) / host.PREVIEW_PART_SECONDS))
    min_f = min_m4s_frames(at_part, total, duration, host.PREVIEW_PART_SECONDS)
    min_d = min_m4s_dur_ticks(at_part, total, duration, host.PREVIEW_PART_SECONDS)
    if host._valid_preview_part("%s%d.m4s" % (prefix, at_part), "m4s", min_frames=min_f, min_duration_ticks=min_d):
        return False
    dedup_key = (prefix, at_part, watch, gen)
    with host._part_ready_changed:
        if dedup_key in host._PRESTART_INFLIGHT:
            return False
        if any(stream_covers(s, prefix, "m4s", at_part, 0, want_init=False) for s in host._active_streams):
            return False
        host._PRESTART_INFLIGHT.add(dedup_key)

    def _run_prestart():
        try:
            if host._encode_preview_parts is host._ORIGINAL_ENCODE_PREVIEW_PARTS:
                if host.vpu_codec.probe_mp4_stream_fast(fp, open_media_fn=host._open_media) is None:
                    return
            host.preview_part(
                fp, quality, at_part, duration, "m4s", ahead=False,
                connected=lambda: not host._is_watch_gen_obsolete(watch, gen),
                codec=out_codec, watch=watch, gen=gen, mode="hw",
                prestart_claim_sec=claim_sec,
            )
        except Exception:
            pass
        finally:
            with host._part_ready_changed:
                host._PRESTART_INFLIGHT.discard(dedup_key)

    try:
        threading.Thread(target=_run_prestart, daemon=True).start()
        return True
    except Exception:
        with host._part_ready_changed:
            host._PRESTART_INFLIGHT.discard(dedup_key)
        return False


def spawn_variant(host, fp, qv, preheat=False):
    """后台生成 qv 缓存 (同一文件同一档位只起一个作业); 无需等待。"""
    if qv not in host.RES_SCALE or qv == "orig":
        return False
    if host._variant_ready(fp, qv):
        return False
    key = (fp, qv)
    with host._VARIANT_JOBS_LOCK:
        if key in host._VARIANT_JOBS:
            return False
        host._VARIANT_JOBS.add(key)

    def run():
        try:
            time.sleep(1.5)
            if host.Q_SEM.acquire(timeout=600):
                try:
                    host.get_variant(fp, qv, slot=False, wanted=host.preheat_allowed if preheat else lambda: True)
                finally:
                    host.Q_SEM.release()
        finally:
            with host._VARIANT_JOBS_LOCK:
                host._VARIANT_JOBS.discard(key)

    threading.Thread(target=run, daemon=True).start()
    return True


# ---------------- Background 480p Prewarm & Legacy Multi-Cam Stitch ----------------

def prewarm_targets(host, cat, name):
    if cat == "RecentClips":
        d = os.path.join(host.ARCHIVE, cat, name)
        try:
            fs = sorted(f for f in os.listdir(d) if f.lower().endswith(".mp4"))
        except OSError:
            return []
        if not fs:
            return []
        pick = next((f for f in fs if host.cam_of(f) == "front"), fs[0])
        return [os.path.join(d, pick)]
    fp, _off, _meta = host._pick_clip(cat, name)
    if not fp:
        return []
    d = os.path.dirname(fp)
    cam = host.cam_of(os.path.basename(fp))
    try:
        names = [f for f in os.listdir(d)
                 if f.lower().endswith(".mp4") and host.cam_of(f) == cam]
    except OSError:
        return [fp]
    by_group = {}
    for f in names:
        by_group[host.clip_key(f)] = f
    k = host.clip_key(os.path.basename(fp))
    if k not in by_group:
        return [fp]
    gkeys = sorted(by_group)
    gi = gkeys.index(k)
    order = [k] + gkeys[gi + 1:gi + 2] + (gkeys[gi - 1:gi] if gi > 0 else [])
    return [os.path.join(d, by_group[g]) for g in order if g in by_group]


def prewarm_pick(host):
    best = None
    for cat in host.PREWARM_CATS:
        base = os.path.join(host.ARCHIVE, cat)
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            d = os.path.join(base, name)
            if not os.path.isdir(d) or len(name) < 19:
                continue
            if host.PREWARM["skip"].get(cat + "/" + name, 0) >= 2:
                continue
            try:
                mt = os.path.getmtime(d)
            except OSError:
                continue
            if time.time() - mt < 120:
                continue
            if best is not None and mt <= best[0]:
                continue
            todo = [f for f in host._prewarm_targets(cat, name) if not host._variant_ready(f, host.PREWARM_Q)]
            if todo:
                best = (mt, cat, name, todo)
    return best


def prewarm_loop(host):
    time.sleep(45)
    while True:
        try:
            if not host.PREWARM["on"]:
                time.sleep(600)
                continue
            if not host.storage_card_ready():
                time.sleep(20)
                continue
            if host.MEDIA_ACTIVE[0] > 0 or host.USER_TRANS[0] > 0 or not host.preheat_allowed():
                time.sleep(15)
                continue
            job = host._prewarm_pick()
            if not job:
                time.sleep(12)
                continue
            _mt, cat, name, todo = job
            n = 0
            for fp in todo:
                if host.MEDIA_ACTIVE[0] > 0 or host.USER_TRANS[0] > 0:
                    break
                if not host.Q_SEM.acquire(blocking=False):
                    break
                try:
                    host.get_variant(fp, host.PREWARM_Q, slot=False, wanted=host.preheat_allowed)
                    if host._variant_ready(fp, host.PREWARM_Q):
                        n += 1
                finally:
                    host.Q_SEM.release()
                time.sleep(1)
            if n:
                host.PREWARM["done"] += n
                host.PREWARM["last"] = "%s/%s · %d 路" % (cat, name, n)
                host.PREWARM["skip"].pop(cat + "/" + name, None)
            elif host.preheat_allowed():
                key = cat + "/" + name
                host.PREWARM["skip"][key] = host.PREWARM["skip"].get(key, 0) + 1
                time.sleep(30)
        except Exception:
            time.sleep(60)


def stitch_worker(host, job_id, paths, out_path, total):
    n = len(paths)
    cols = 1 if n == 1 else (2 if n <= 4 else 3)
    cell = os.environ.get("TSF_CELL", "").lower()
    if "x" in cell:
        try:
            W, H = [int(x) for x in cell.split("x", 1)]
        except ValueError:
            W, H = 640, 360
    elif n == 2:
        W, H = 960, 540
    else:
        W, H = 640, 360
    mode, codec = host.video_codec_prefs()
    enc_args = host.vpu_codec.sw_encode_args(codec, preset="veryfast", crf=28, threads=2,
                                             extra_x264=("ref=2:bframes=0" if codec == "h264" else None))
    cmd = [host.FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y", "-filter_threads", "1"]
    for f in paths:
        cmd += ["-i", f]
    fc = []
    for i in range(n):
        fc.append(f"[{i}:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
                  f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=15[v{i}]")
    layout = "|".join("%d_%d" % ((i % cols) * W, (i // cols) * H) for i in range(n))
    fc.append("".join(f"[v{i}]" for i in range(n)) + f"xstack=inputs={n}:layout={layout}:fill=black[vout]")
    cmd += ["-filter_complex", ";".join(fc), "-map", "[vout]", "-map", "0:a?",
            *enc_args,
            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", out_path]
    try:
        pkw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if os.name == "posix":
            pkw["start_new_session"] = True
        proc = subprocess.Popen(cmd, **pkw)
        try:
            with open("/proc/%d/oom_score_adj" % proc.pid, "w") as f:
                f.write("800")
        except OSError:
            pass
        deadline = time.time() + max(600, total * 30)
        timed_out = False
        for raw in proc.stdout:
            line = raw.decode("utf-8", "ignore").strip()
            if line.startswith("out_time_us=") and total > 0:
                try:
                    done = int(line.split("=", 1)[1]) / 1000000.0
                    pct = max(0, min(99, int(done / total * 100)))
                    with host.STITCH_LOCK:
                        if job_id in host.STITCH_JOBS:
                            host.STITCH_JOBS[job_id]["pct"] = pct
                except ValueError:
                    pass
            if time.time() > deadline:
                timed_out = True
                host.vpu_codec.kill_proc_tree(proc)
                break
        err = proc.stderr.read().decode("utf-8", "ignore")
        code = proc.wait()
        with host.STITCH_LOCK:
            job = host.STITCH_JOBS.get(job_id)
            if not job:
                return
            if timed_out:
                job["state"] = "error"
                job["err"] = "合成超时(超过 %d 分钟), 请少选几路再试" % int(max(600, total * 30) // 60)
                return
            if code == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                job["state"] = "done"
                job["pct"] = 100
                job["path"] = out_path
                job["size"] = os.path.getsize(out_path)
            else:
                job["state"] = "error"
                tail = [l for l in (err or "").strip().splitlines() if l.strip()]
                job["err"] = (tail[-1] if tail else "ffmpeg 退出码 %d" % code)[:300]
    except Exception as e:
        with host.STITCH_LOCK:
            job = host.STITCH_JOBS.get(job_id)
            if job:
                job["state"] = "error"
                job["err"] = str(e)[:300]


def queue_stitch_job(host, job_id, job, worker, args, busy_message):
    with host.STITCH_LOCK:
        if any(j.get("state") == "running" for j in host.STITCH_JOBS.values()):
            return None, busy_message
        host.STITCH_JOBS[job_id] = job
    try:
        threading.Thread(target=worker, args=(job_id, *args), daemon=True).start()
    except RuntimeError:
        with host.STITCH_LOCK:
            host.STITCH_JOBS.pop(job_id, None)
        return None, "合成任务启动失败"
    return job_id, None


def start_stitch(host, cat, name, cams):
    if os.environ.get("TSF_STITCH", "0") != "1":
        return None, "设备端合成已停用(该负载会触发设备内核重启), 请使用浏览器合成或打包下载"
    if not os.path.isfile(host.FFMPEG_BIN):
        return None, "设备上未安装 ffmpeg (预期 %s)" % host.FFMPEG_BIN
    evdir = host.safe_archive_dir(os.path.join(host.ARCHIVE, cat, name))
    if not evdir or not os.path.isdir(evdir):
        return None, "事件不存在"
    files = [f for f in os.listdir(evdir) if f.lower().endswith(".mp4")]
    files = host.latest_group(files)
    if cams:
        files = [f for f in files if host.cam_of(f) in cams]
    files = host.order_files(files)
    if len(files) < 2:
        return None, "至少需要选择两路画面"
    paths = [os.path.join(evdir, f) for f in files]
    os.makedirs(host.STITCH_DIR, exist_ok=True)
    busy_message = "已有合成任务在进行, 请等待完成后再试"
    with host.STITCH_LOCK:
        if any(j.get("state") == "running" for j in host.STITCH_JOBS.values()):
            return None, busy_message
    avail = host.mem_available_mb()
    if 0 < avail < 340 and host._PREVIEW_LRU_BYTES[0] > 16 * 1024 * 1024:
        host._preview_lru_trim(max_bytes=16 * 1024 * 1024)
        avail = host.mem_available_mb()
    if 0 < avail < 300:
        return None, "设备可用内存不足(%dMB), 暂停合成以免影响录像同步" % avail
    now = time.time()
    for old_f in os.listdir(host.STITCH_DIR):
        fp_old = os.path.join(host.STITCH_DIR, old_f)
        try:
            if os.path.isfile(fp_old) and now - os.path.getmtime(fp_old) > 7200:
                os.unlink(fp_old)
        except OSError:
            pass
    job_id = "%s-%d" % (name.replace(":", "-"), int(time.time() * 1000) % 1000000)
    out_path = os.path.join(host.STITCH_DIR, job_id + ".mp4")
    total = host.probe_duration(paths[0])
    job = {"state": "running", "pct": 0, "path": None,
           "name": "%s_%d路.mp4" % (name, len(files)), "total": total}
    return host._queue_stitch_job(job_id, job, host._stitch_worker, (paths, out_path, total), busy_message)
