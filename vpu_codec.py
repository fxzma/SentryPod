#!/usr/bin/env python3
"""Unified Unisoc T760 (F50) hardware VPU & FFmpeg software video codec engine for SentryPod.

Supports switching between:
  - decode/transcode engine: "hw" (Unisoc T760 VPU hardware decode + hardware 1/2 scale + hardware encode,
                                   with automatic graceful fallback to SW if hardware is unavailable)
                             "sw" (FFmpeg CPU software decode/encode)
  - video output codec:      "h264" (AVC / avc1 — universal compatibility)
                             "h265" (HEVC / hvc1 — smaller files & faster VPU throughput)
"""
import bisect
from collections import OrderedDict
import json
import math
import os
import platform
import re
import shlex
import shutil
import signal
import stat
import struct
import subprocess
import threading
import time

DECODE_MODES = ("hw", "sw")
DEFAULT_DECODE_MODE = "hw"
POWER_PROFILES = ("performance", "balanced", "cool")
DEFAULT_POWER_PROFILE = "balanced"
VIDEO_CODECS = ("h264", "h265")
DEFAULT_VIDEO_CODEC = "h265"

EXPECTED_KERNEL = os.environ.get("VPU_EXPECTED_KVER") or os.environ.get("TSF_VPU_EXPECTED_KVER", "5.4.254-gb50db5b6224c")
ANDROID_ROOT = os.environ.get("VPU_ANDROID_ROOT") or os.environ.get("TSF_ANDROID_ROOT", "/opt/mu300/android")
CHROOT_CANDIDATES = ("/opt/vpu-runtime", "/opt/sentrypod-vpu")
VPU_CORE_BINARIES = ("vpu_h264_dec", "vpu_h265_dec", "vpu_h264_enc", "vpu_h265_enc")
VPU_BINARIES = VPU_CORE_BINARIES + ("vpu_transcode",)
VPU_LIBS = (
    "libmemion.so",
    "libomx_avcdec_hw_sprd.so",
    "libomx_avcenc_hw_sprd.so",
    "libomx_hevcdec_hw_sprd.so",
    "libomx_hevcenc_hw_sprd.so",
)
# Android 13 Bionic library search path inside MU300 chroot (mirrors /opt/mu300/bin/android-run;
# clean/newer MU300 images keep libc/libm/libdl only under /apex/com.android.runtime/lib64/bionic
# with an empty /linkerconfig/ld.config.txt).
ANDROID_CHROOT_LIB_DIRS = (
    "/apex/com.android.runtime/lib64/bionic",
    "/system/lib64",
    "/vendor/lib64",
    "/apex/com.android.vndk.v33/lib64",
)
ANDROID_BIONIC_LIBC_CANDIDATES = (
    "apex/com.android.runtime/lib64/bionic/libc.so",
    "system/lib64/libc.so",
    "system/lib64/bootstrap/libc.so",
)


def _vpu_chroot_ld_library_path(probe):
    """Build per-command LD_LIBRARY_PATH for chroot VPU binaries without leaking to host FFmpeg."""
    vpu_dir = (probe.get("chroot_dir") or CHROOT_CANDIDATES[0]).rstrip("/") or CHROOT_CANDIDATES[0]
    dirs = [vpu_dir]
    for d in ANDROID_CHROOT_LIB_DIRS:
        if d not in dirs:
            dirs.append(d)
    return ":".join(dirs)

# Exact RFC 6381 MSE MIME strings verified from F50 VPU & FFmpeg outputs
MIME_HW_H264 = 'video/mp4; codecs="avc1.4D4029"'
MIME_SW_H264_720 = 'video/mp4; codecs="avc1.42C01F"'
MIME_SW_H264_SD = 'video/mp4; codecs="avc1.42C01E"'
MIME_H265 = 'video/mp4; codecs="hvc1.1.6.L120.B0"'

# Explicit BT.709 TV-range color metadata matching Tesla HW3/HW4 dashcam colorimetry.
# Prevents Safari/Chrome/iOS from falling back to BT.601 on SD (<720p) streams,
# eliminating washed-out contrast and color shift across 360p/480p/720p/export.
BT709_COLOR_ARGS = (
    "-color_primaries", "bt709",
    "-color_trc", "bt709",
    "-colorspace", "bt709",
    "-color_range", "tv",
)

# Codec-aware preview bitrate baselines (kbps) for standard 4:3 frames.
# H.264 requires ~16% higher bitrate than H.265 to preserve crisp detail under VPU CBR.
PREVIEW_CODEC_KBPS = {
    "360p": {"h265": 500, "h264": 580},
    "480p": {"h265": 1200, "h264": 1400},
    "720p": {"h265": 2400, "h264": 2800},
}
_DEFAULT_PREVIEW_SCALES = {
    "360p": (480, 352, 500),
    "480p": (640, 480, 1200),
    "720p": (960, 720, 2400),
}

_LOAD_LOCK = threading.Lock()
_LAST_LOAD_ATTEMPT = 0.0
_PROBE_STATUS_CACHE = {}
_PROBE_STATUS_LOCK = threading.Lock()
_PROBE_STATUS_TTL = 5.0
_FFMPEG_CAPS_CACHE = {}
_FFMPEG_CAPS_LOCK = threading.Lock()
_PROBE_CACHE = OrderedDict()
_PROBE_CACHE_LOCK = threading.Lock()
_PROBE_CACHE_MAX = 256
_KF_CACHE = OrderedDict()
_KF_CACHE_LOCK = threading.Lock()
_KF_CACHE_MAX = 256


def normalize_decode_mode(val, default=DEFAULT_DECODE_MODE):
    s = str(val or "").strip().lower()
    if s in DECODE_MODES:
        return s
    return default


def normalize_power_profile(val, default=DEFAULT_POWER_PROFILE):
    s = str(val or "").strip().lower()
    if s in ("perf", "max", "turbo", "fast"):
        return "performance"
    if s in ("eco", "quiet", "low", "cold"):
        return "cool"
    if s in POWER_PROFILES:
        return s
    return default


def normalize_video_codec(val, default=DEFAULT_VIDEO_CODEC):
    s = str(val or "").strip().lower()
    if s in ("hevc", "h.265", "265"):
        return "h265"
    if s in ("avc", "h.264", "264"):
        return "h264"
    if s in VIDEO_CODECS:
        return s
    return default


def preview_mime(quality, codec="h264", hw=False):
    c = normalize_video_codec(codec)
    if c == "h265":
        return MIME_H265
    if hw:
        return MIME_HW_H264
    return MIME_SW_H264_720 if quality == "720p" else MIME_SW_H264_SD


def preview_target_profile(quality, codec="h265", src_w=0, src_h=0, base_scales=None):
    """Compute target (width, height, kbps) for preview transcoding.

    - Preserves exact 4:3 dimensions (480x352 / 640x480 / 960x720) for HW3 or unknown sources.
    - Adapts width (16-aligned, VPU-safe) & area-scaled bitrate for non-4:3 sources such as
      HW4 (1448x938 / 2896x1876 -> 544x352 / 736x480 / 1104x720) with zero aspect distortion.
    - Applies codec-aware bitrate scaling (H.264 gets ~16% headroom over H.265).
    - Idempotent when passed its own output (w, h), so URL-keyed shared init.mp4 always matches.
    """
    scales = base_scales if base_scales else _DEFAULT_PREVIEW_SCALES
    base_w, base_h, base_kbps = scales.get(quality) or _DEFAULT_PREVIEW_SCALES.get(quality) or (640, 480, 1200)
    base_w, base_h, base_kbps = int(base_w), int(base_h), int(base_kbps)
    c = normalize_video_codec(codec)
    kbps = float(base_kbps)
    codec_tbl = PREVIEW_CODEC_KBPS.get(quality)
    if codec_tbl and c == "h264":
        kbps = base_kbps * (float(codec_tbl["h264"]) / float(codec_tbl["h265"]))
    w, h = base_w, base_h
    sw, sh = int(src_w or 0), int(src_h or 0)
    if sw >= 128 and sh >= 96:
        ratio = float(sw) / float(sh)
        if abs(ratio - (4.0 / 3.0)) > 0.05:
            cand_w = int(round((float(h) * ratio) / 16.0)) * 16
            w = max(128, min(1920, cand_w))
            if w != base_w:
                area_ratio = float(w * h) / float(max(1, base_w * base_h))
                kbps = max(300.0, min(4500.0, kbps * area_ratio))
                kbps = round(kbps / 20.0) * 20.0
    return int(w), int(h), max(300, int(round(kbps)))


def _char_dev_rdev(path):
    try:
        st = os.stat(path)
        if not stat.S_ISCHR(st.st_mode):
            return None
        rdev = getattr(st, "st_rdev", None)
        if rdev is not None and hasattr(os, "major") and hasattr(os, "minor"):
            return (os.major(rdev), os.minor(rdev))
        return (0, 0)
    except OSError:
        return None


def _is_char_dev(path):
    return _char_dev_rdev(path) is not None


def _sysfs_misc_rdev(dev_name):
    """Return kernel (major, minor) from /sys/class/misc/<name>/dev if readable."""
    try:
        with open("/sys/class/misc/%s/dev" % dev_name, "r", encoding="ascii") as f:
            parts = f.read().strip().split(":")
        if len(parts) == 2:
            return (int(parts[0]), int(parts[1]))
    except (OSError, ValueError):
        pass
    return None


def _dev_synced(host_path, chroot_path):
    """Verify host and chroot char nodes match each other and kernel sysfs major:minor."""
    hm = _char_dev_rdev(host_path)
    if hm is None:
        return False
    cm = _char_dev_rdev(chroot_path)
    if cm is None or cm != hm:
        return False
    km = _sysfs_misc_rdev(os.path.basename(host_path))
    return km is None or km == hm


def _find_loader_script():
    candidates = [
        os.path.join(os.environ.get("TSF_DIR", "/opt/tesla-sentry"), "vpu-load.sh"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "vpu-load.sh"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "vpu-load.sh"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return ""


def _pick_chroot_vpu_dir(android_root=None):
    aroot = android_root or ANDROID_ROOT
    override = (os.environ.get("VPU_CHROOT_TARGET") or os.environ.get("TSF_VPU_CHROOT_REL") or "").strip()
    dirs = ([override] if override else []) + list(CHROOT_CANDIDATES)
    for rel in dirs:
        full = os.path.join(aroot, rel.lstrip("/"))
        if all(os.path.isfile(os.path.join(full, b)) for b in VPU_CORE_BINARIES):
            return rel
    return override or CHROOT_CANDIDATES[0]


def ensure_vpu_ready(force=False, android_root=None):
    """Ensure VPU kernel modules, synced chroot /dev nodes, and binaries are loaded (rate-limited)."""
    global _LAST_LOAD_ATTEMPT
    if os.name != "posix" or platform.system() != "Linux":
        return False
    aroot = android_root or ANDROID_ROOT
    st = probe_vpu_status(auto_load=False, android_root=aroot)
    if st["hw_available"] and not force:
        return True
    # Only invoke vpu-load.sh on matching F50 kernel with Android chroot present;
    # non-F50 Linux hosts (e.g. CI runners) can never load Unisoc T760 VPU modules.
    linker_ok = (
        os.path.lexists(os.path.join(aroot, "system/bin/linker64"))
        or os.path.isfile(os.path.join(aroot, "apex/com.android.runtime/bin/linker64"))
    )
    if st["kernel"] != EXPECTED_KERNEL or not linker_ok:
        return False
    loader = _find_loader_script()
    if not loader or not os.path.isfile("/bin/sh"):
        return False
    now = time.monotonic()
    with _LOAD_LOCK:
        if not force and (now - _LAST_LOAD_ATTEMPT) < 30.0:
            return False
        _LAST_LOAD_ATTEMPT = now
        env = dict(os.environ)
        env["VPU_ANDROID_ROOT"] = aroot
        env["VPU_EXPECTED_KVER"] = EXPECTED_KERNEL
        override = (os.environ.get("VPU_CHROOT_TARGET") or os.environ.get("TSF_VPU_CHROOT_REL") or "").strip()
        if override:
            env["VPU_CHROOT_TARGET"] = override
        try:
            r = subprocess.run(["/bin/sh", loader], capture_output=True, timeout=15, env=env)
            invalidate_vpu_probe_cache()
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            invalidate_vpu_probe_cache()
            return False


def ensure_bbr_modules(ko_dir=None, run_fn=None, modules_path="/proc/modules"):
    """Best-effort load bundled sch_fq.ko + tcp_bbr.ko ONLY on matching F50 5.4.254 kernel.

    Never attempts insmod on mismatched kernels (e.g. 6.x/7.x mainline where BBR is built-in).
    Returns list of newly loaded module names.
    """
    if os.name != "posix" or platform.system() != "Linux":
        return []
    if platform.release() != EXPECTED_KERNEL:
        return []
    candidates = []
    if ko_dir:
        candidates.append(ko_dir)
    else:
        tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
        here = os.path.dirname(os.path.abspath(__file__))
        candidates.extend([
            os.path.join(tsf_dir, "vpu", "ko"),
            os.path.join(here, "vpu", "ko"),
            os.path.join(here, "vpu-runtime", "ko"),
        ])
    src_dir = ""
    for cand in candidates:
        if os.path.isfile(os.path.join(cand, "tcp_bbr.ko")):
            src_dir = cand
            break
    if not src_dir:
        return []
    loaded_set = set()
    try:
        with open(modules_path, encoding="ascii", errors="ignore") as f:
            for line in f:
                parts = line.split()
                if parts:
                    loaded_set.add(parts[0])
    except OSError:
        pass
    insmod_bin = shutil.which("insmod") or ("/sbin/insmod" if os.path.isfile("/sbin/insmod") else "")
    if not insmod_bin:
        return []
    runner = run_fn or subprocess.run
    loaded = []
    for mod_name, fname in (("sch_fq", "sch_fq.ko"), ("tcp_bbr", "tcp_bbr.ko")):
        if mod_name in loaded_set:
            continue
        kp = os.path.join(src_dir, fname)
        if not os.path.isfile(kp):
            continue
        try:
            r = runner([insmod_bin, kp], capture_output=True, timeout=5)
            if getattr(r, "returncode", 1) == 0:
                loaded.append(mod_name)
                loaded_set.add(mod_name)
        except (OSError, subprocess.SubprocessError):
            pass
    return loaded


def invalidate_ffmpeg_probe_cache():
    """Clear cached probe_ffmpeg_capabilities() snapshots."""
    with _FFMPEG_CAPS_LOCK:
        _FFMPEG_CAPS_CACHE.clear()


def probe_ffmpeg_capabilities(ffmpeg_bin="/usr/bin/ffmpeg", force=False):
    """Probe FFmpeg binary version & -hls_segment_options support (cached by path + stat)."""
    ff_bin = str(ffmpeg_bin or "/usr/bin/ffmpeg").strip() or "/usr/bin/ffmpeg"
    st_key = None
    try:
        st = os.stat(ff_bin)
        if stat.S_ISREG(st.st_mode):
            st_key = (st.st_mtime_ns, st.st_size)
    except OSError:
        st_key = None
    cache_key = (ff_bin, st_key)
    if not force:
        with _FFMPEG_CAPS_LOCK:
            hit = _FFMPEG_CAPS_CACHE.get(cache_key)
            if hit is not None:
                return dict(hit)

    present = False
    version_line = ""
    version = ""
    hls_seg_opts = False
    reason = ""

    if st_key is None and not shutil.which(ff_bin):
        reason = "未检测到 FFmpeg 可执行文件 (%s)" % ff_bin
    else:
        try:
            r_ver = subprocess.run(
                [ff_bin, "-version"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
            )
            out_ver = (r_ver.stdout or r_ver.stderr or "").strip()
            if r_ver.returncode == 0 and out_ver:
                present = True
                version_line = out_ver.splitlines()[0].strip()[:200]
                m = re.search(r"ffmpeg\s+version\s+(\S+)", version_line, re.I)
                if m:
                    version = m.group(1)[:48]
            else:
                reason = "FFmpeg 无法正常运行 (rc=%s)" % r_ver.returncode
        except (OSError, subprocess.SubprocessError) as ex:
            reason = "FFmpeg 检测失败: %s" % ex

        if present:
            try:
                r_mux = subprocess.run(
                    [ff_bin, "-hide_banner", "-h", "muxer=hls"],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5,
                )
                mux_txt = (r_mux.stdout or "") + "\n" + (r_mux.stderr or "")
                hls_seg_opts = (r_mux.returncode == 0) and ("hls_segment_options" in mux_txt)
            except (OSError, subprocess.SubprocessError):
                hls_seg_opts = False
            if not hls_seg_opts:
                ver_hint = (" (%s)" % version) if version else ""
                reason = "FFmpeg%s 版本偏旧，缺少 hls_segment_options（需 5.0+），暂不支持混合加速" % ver_hint

    result = {
        "bin": ff_bin,
        "present": present,
        "version_line": version_line,
        "version": version,
        "hls_segment_options": hls_seg_opts,
        "hybrid_supported": bool(present and hls_seg_opts),
        "reason": reason,
    }
    with _FFMPEG_CAPS_LOCK:
        if len(_FFMPEG_CAPS_CACHE) > 16:
            _FFMPEG_CAPS_CACHE.clear()
        _FFMPEG_CAPS_CACHE[cache_key] = result
    return dict(result)


def ffmpeg_supports_hls_segment_options(ffmpeg_bin="/usr/bin/ffmpeg"):
    """Return True iff the given FFmpeg binary supports -hls_segment_options (FFmpeg >= 5.0)."""
    return bool(probe_ffmpeg_capabilities(ffmpeg_bin).get("hybrid_supported"))


def invalidate_vpu_probe_cache():
    """Clear cached probe_vpu_status() and FFmpeg capability snapshots."""
    with _PROBE_STATUS_LOCK:
        _PROBE_STATUS_CACHE.clear()
    invalidate_ffmpeg_probe_cache()


def probe_vpu_status(auto_load=False, android_root=None):
    """Probe whether Unisoc T760 VPU hardware decode/encode is available on this device (5s TTL cache)."""
    aroot = android_root or ANDROID_ROOT
    if auto_load:
        ensure_vpu_ready(force=False, android_root=aroot)

    kver = platform.release()
    override = (os.environ.get("VPU_CHROOT_TARGET") or os.environ.get("TSF_VPU_CHROOT_REL") or "").strip()
    cache_key = (aroot, kver, EXPECTED_KERNEL, override)
    now = time.monotonic()
    with _PROBE_STATUS_LOCK:
        hit = _PROBE_STATUS_CACHE.get(cache_key)
        if hit is not None and (now - hit[0]) < _PROBE_STATUS_TTL:
            res = dict(hit[1])
            res["devices"] = dict(res["devices"])
            res["binaries"] = dict(res["binaries"])
            return res

    chroot_bin = shutil.which("chroot") or ("/usr/sbin/chroot" if os.path.isfile("/usr/sbin/chroot") else "")
    # Inside Android 13 chroot, /system/bin/linker64 is often an absolute symlink to /apex/...
    linker_ok = (
        os.path.lexists(os.path.join(aroot, "system/bin/linker64"))
        or os.path.isfile(os.path.join(aroot, "apex/com.android.runtime/bin/linker64"))
    )
    bionic_ok = any(os.path.lexists(os.path.join(aroot, rel)) for rel in ANDROID_BIONIC_LIBC_CANDIDATES)
    dev_vsp = _dev_synced("/dev/sprd_vsp", os.path.join(aroot, "dev/sprd_vsp"))
    dev_enc0 = _dev_synced("/dev/vpu_enc0", os.path.join(aroot, "dev/vpu_enc0"))
    dev_enc1 = (not _is_char_dev("/dev/vpu_enc1")) or _dev_synced("/dev/vpu_enc1", os.path.join(aroot, "dev/vpu_enc1"))
    dev_ion = _dev_synced("/dev/ion", os.path.join(aroot, "dev/ion"))

    chroot_rel = _pick_chroot_vpu_dir(aroot)
    vpu_dir = os.path.join(aroot, chroot_rel.lstrip("/"))
    bins = {b: os.path.isfile(os.path.join(vpu_dir, b)) for b in VPU_BINARIES}
    libs = {lib: os.path.isfile(os.path.join(vpu_dir, lib)) for lib in VPU_LIBS}

    hw_ok = bool(
        chroot_bin and linker_ok and bionic_ok and dev_vsp and dev_enc0 and dev_enc1 and dev_ion
        and all(bins[b] for b in VPU_CORE_BINARIES) and all(libs.values())
    )
    reason = ""
    if not hw_ok:
        if os.name != "posix" or platform.system() != "Linux":
            reason = "非 Linux F50 设备环境"
        elif not linker_ok:
            reason = "未检测到 MU300 Android 运行环境 (/opt/mu300/android)"
        elif not bionic_ok:
            reason = "未检测到 Android Bionic 运行库 (libc.so)"
        elif not chroot_bin:
            reason = "系统缺少 chroot 工具"
        elif not (dev_vsp and dev_enc0 and dev_enc1 and dev_ion):
            if kver != EXPECTED_KERNEL:
                reason = "当前内核 %s 与 VPU 驱动 (%s) 不匹配" % (kver, EXPECTED_KERNEL)
            else:
                reason = "VPU 设备节点未就绪或 chroot 设备号不同步 (/dev/sprd_vsp, /dev/vpu_enc0)"
        elif not all(bins[b] for b in VPU_CORE_BINARIES):
            missing = [k for k in VPU_CORE_BINARIES if not bins[k]]
            reason = "缺少硬编解码运行程序: %s" % ", ".join(missing)
        elif not all(libs.values()):
            missing = [k for k, ok in libs.items() if not ok]
            reason = "缺少展锐 VPU 动态库: %s" % ", ".join(missing)

    result = {
        "hw_available": hw_ok,
        "hw_reason": reason,
        "kernel": kver,
        "expected_kernel": EXPECTED_KERNEL,
        "chroot_bin": chroot_bin,
        "android_root": aroot,
        "chroot_dir": chroot_rel,
        "loader_present": bool(_find_loader_script()),
        "devices": {"vsp": dev_vsp, "enc0": dev_enc0, "ion": dev_ion},
        "binaries": {
            "h264_dec": bins["vpu_h264_dec"],
            "h265_dec": bins["vpu_h265_dec"],
            "h264_enc": bins["vpu_h264_enc"],
            "h265_enc": bins["vpu_h265_enc"],
            "transcode": bins["vpu_transcode"],
        },
        "libs_ok": all(libs.values()),
    }
    with _PROBE_STATUS_LOCK:
        if len(_PROBE_STATUS_CACHE) > 8:
            _PROBE_STATUS_CACHE.clear()
        _PROBE_STATUS_CACHE[cache_key] = (now, result)
    out = dict(result)
    out["devices"] = dict(result["devices"])
    out["binaries"] = dict(result["binaries"])
    return out


def get_codec_status(settings_dict, auto_load=False, android_root=None,
                     ffmpeg_bin="/usr/bin/ffmpeg", force_ffmpeg=False):
    """Build full API payload for /api/video-codec and UI rendering."""
    mode = normalize_decode_mode((settings_dict or {}).get("video_decode_mode"))
    profile = normalize_power_profile((settings_dict or {}).get("video_power_profile"))
    codec = normalize_video_codec((settings_dict or {}).get("video_codec"))
    probe = probe_vpu_status(auto_load=(auto_load and mode == "hw"), android_root=android_root)
    ff_caps = probe_ffmpeg_capabilities(ffmpeg_bin, force=force_ffmpeg)
    hybrid_supported = bool(ff_caps.get("hybrid_supported"))
    effective_profile = profile if hybrid_supported else "cool"
    eff_mode = "hw" if (mode == "hw" and probe["hw_available"]) else "sw"
    return {
        "ok": True,
        "mode": mode,
        "profile": profile,
        "effective_profile": effective_profile,
        "hybrid_supported": hybrid_supported,
        "profile_restricted": bool(not hybrid_supported),
        "codec": codec,
        "effective_mode": eff_mode,
        "hw_available": probe["hw_available"],
        "hw_reason": probe["hw_reason"],
        "fallback_active": bool(mode == "hw" and not probe["hw_available"]),
        "ffmpeg_present": bool(ff_caps.get("present")),
        "ffmpeg_version": ff_caps.get("version") or "",
        "ffmpeg_version_line": ff_caps.get("version_line") or "",
        "ffmpeg_hls_segment_options": bool(ff_caps.get("hls_segment_options")),
        "ffmpeg_reason": ff_caps.get("reason") or "",
        "kernel": probe["kernel"],
        "expected_kernel": probe["expected_kernel"],
        "chroot_dir": probe["chroot_dir"],
        "loader_present": probe["loader_present"],
        "devices": probe["devices"],
        "binaries": probe["binaries"],
        "libs_ok": probe["libs_ok"],
        "preview_mime": {
            "360p": preview_mime("360p", codec, hw=(eff_mode == "hw")),
            "480p": preview_mime("480p", codec, hw=(eff_mode == "hw")),
            "720p": preview_mime("720p", codec, hw=(eff_mode == "hw")),
        },
    }


def kill_proc_tree(proc, sig=None, grace=0.6):
    """Send signal to a Popen process and its entire process group (safe on Windows & POSIX).

    When sig is None on POSIX, sends SIGTERM first and waits up to `grace` seconds so
    hardware VPU processes can finish their current ~3ms DMA frame and release IOVAs cleanly
    before escalating to SIGKILL. Never signals the caller's own process group.
    """
    if proc is None:
        return
    is_kill = (sig is None) or (sig == getattr(signal, "SIGKILL", None))
    pid = getattr(proc, "pid", None)
    if os.name == "posix" and hasattr(os, "killpg") and isinstance(pid, int) and pid > 0:
        try:
            pgid = os.getpgid(pid)
        except (OSError, ProcessLookupError, PermissionError):
            pgid = None
        try:
            own_pgid = os.getpgrp() if hasattr(os, "getpgrp") else None
        except OSError:
            own_pgid = None
        if pgid is not None and pgid != own_pgid:
            def _pgid_alive(g):
                try:
                    os.killpg(g, 0)
                    return True
                except ProcessLookupError:
                    return False
                except PermissionError:
                    return True
                except OSError:
                    return False

            if sig is None:
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except (OSError, ProcessLookupError, PermissionError):
                    pass
                deadline = time.monotonic() + max(0.0, float(grace or 0.0))
                leader_done = False
                while time.monotonic() < deadline:
                    try:
                        leader_done = proc.poll() is not None
                    except OSError:
                        leader_done = True
                    # Wait for the ENTIRE process group, not just the sh leader: otherwise
                    # pipeline children (ffmpeg / vpu_h265_enc) survive as orphans after sh exits.
                    if leader_done and not _pgid_alive(pgid):
                        return
                    time.sleep(0.015)
                try:
                    os.killpg(pgid, getattr(signal, "SIGKILL", signal.SIGTERM))
                except (OSError, ProcessLookupError, PermissionError):
                    pass
                if leader_done:
                    kill_deadline = time.monotonic() + 0.12
                    while time.monotonic() < kill_deadline and _pgid_alive(pgid):
                        time.sleep(0.01)
                return
            else:
                try:
                    os.killpg(pgid, sig)
                    return
                except (OSError, ProcessLookupError, PermissionError):
                    pass
    try:
        if sig is None and os.name == "posix":
            proc.terminate()
            deadline = time.monotonic() + max(0.0, float(grace or 0.0))
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    return
                time.sleep(0.015)
            proc.kill()
        elif is_kill:
            proc.kill()
        else:
            proc.send_signal(sig)
    except (OSError, ProcessLookupError):
        pass


def run_cmd_tree(cmd, timeout=300, env=None):
    """Run a command in its own POSIX session and tear down the full process tree on timeout."""
    pkw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if env is not None:
        pkw["env"] = env
    if os.name == "posix":
        pkw["start_new_session"] = True
    proc = subprocess.Popen(cmd, **pkw)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_proc_tree(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            out, err = proc.communicate()
        raise subprocess.TimeoutExpired(cmd, timeout, output=out, stderr=err)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def can_hw_half_scale(src_w, src_h, dst_w, dst_h):
    """Return (half_w, half_h) if VPU hardware 1/2 downscale can safely serve dst_w x dst_h."""
    if not (src_w and src_h and dst_w and dst_h):
        return None
    if src_w < 640 or src_h < 480:
        return None
    if (src_w % 32) != 0 or (src_h % 32) != 0:
        return None
    hw, hh = src_w // 2, src_h // 2
    if dst_w <= hw and dst_h <= hh:
        return (hw, hh)
    return None


def _parse_fps(val):
    if not val:
        return 0.0
    s = str(val).strip()
    if "/" in s:
        a, _, b = s.partition("/")
        try:
            fa, fb = float(a), float(b)
            if fb > 0 and fa > 0:
                return fa / fb
        except ValueError:
            return 0.0
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def probe_mp4_stream_fast(fp, open_media_fn=None):
    """Fast (~0.2ms) pure-Python MP4 moov video stream probe reusing _KF_CACHE, avoiding external ffprobe."""
    if fp is None:
        return None
    if open_media_fn is None and (not isinstance(fp, str) or not os.path.isfile(fp)):
        return None
    timing = _get_mp4_timing(fp, open_media_fn=open_media_fn)
    if not timing:
        return None
    codec = timing.get("codec") or ""
    w = int(timing.get("width") or 0)
    h = int(timing.get("height") or 0)
    fps = float(timing.get("fps") or 0.0)
    if codec not in ("h264", "hevc") or w < 128 or h < 96:
        return None
    if fps < 1.0 or fps > 120.0:
        fps = 36.0
    info = {"codec": codec, "width": w, "height": h, "fps": fps}
    if timing.get("bit_depth") is not None:
        info["bit_depth"] = int(timing["bit_depth"])
    if timing.get("chroma_420") is not None:
        info["chroma_420"] = bool(timing["chroma_420"])
    return info


def probe_video_stream(inp, ffprobe_bin="/usr/bin/ffprobe", fp=None, open_media_fn=None):
    """Probe (codec, width, height, fps) using fast pure-Python MP4 moov parsing with ffprobe fallback."""
    fast = probe_mp4_stream_fast(fp if fp is not None else inp, open_media_fn=open_media_fn)
    if fast is not None:
        return fast
    if not inp or not ffprobe_bin or not os.path.isfile(ffprobe_bin):
        return None
    s_inp = str(inp)
    ckey = s_inp
    is_proto = s_inp.startswith(("http://", "https://", "subfile,", "concat:", "file:"))
    if not is_proto:
        try:
            st = os.stat(s_inp)
            ckey = (s_inp, st.st_size, st.st_mtime_ns)
        except OSError:
            return None
    with _PROBE_CACHE_LOCK:
        hit = _PROBE_CACHE.get(ckey)
        if hit is not None:
            _PROBE_CACHE.move_to_end(ckey)
            return dict(hit)
    try:
        r = subprocess.run(
            [ffprobe_bin, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,width,height,r_frame_rate,avg_frame_rate,pix_fmt",
             "-of", "json", str(inp)],
            capture_output=True, text=True, timeout=8,
        )
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout or "{}")
        streams = data.get("streams") or []
        if not streams:
            return None
        st0 = streams[0]
        codec = str(st0.get("codec_name") or "").lower()
        w = int(st0.get("width") or 0)
        h = int(st0.get("height") or 0)
        fps = _parse_fps(st0.get("avg_frame_rate")) or _parse_fps(st0.get("r_frame_rate")) or 36.0
        if fps < 1.0 or fps > 120.0:
            fps = 36.0
        pix_fmt = str(st0.get("pix_fmt") or "").lower()
        info = {"codec": codec, "width": w, "height": h, "fps": fps}
        if pix_fmt:
            info["pix_fmt"] = pix_fmt
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    with _PROBE_CACHE_LOCK:
        _PROBE_CACHE[ckey] = info
        if len(_PROBE_CACHE) > _PROBE_CACHE_MAX:
            _PROBE_CACHE.popitem(last=False)
    return dict(info)


def _read_mp4_timing(fp, open_media_fn=None):
    """Parse MP4 moov (mdhd + stts + stss) to return exact per-frame start times, keyframes, and duration.

    Returns dict {"kfs": [(sample_idx, sec), ...], "starts": [sec, ...], "duration": float} or None.
    """
    if open_media_fn is not None:
        opener = lambda: open_media_fn(fp)
    elif isinstance(fp, str) and os.path.isfile(fp):
        opener = lambda: open(fp, "rb")
    else:
        return None
    try:
        with opener() as f:
            f.seek(0, 2)
            fsize = f.tell()
            pos = 0
            moov = None
            while pos + 8 <= fsize:
                f.seek(pos)
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                size, typ = struct.unpack(">I4s", hdr)
                hsz = 8
                if size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    size = struct.unpack(">Q", ext)[0]
                    hsz = 16
                elif size == 0:
                    size = fsize - pos
                if size < hsz:
                    break
                if typ == b"moov":
                    if size - hsz > 16 * 1024 * 1024:
                        return None
                    f.seek(pos + hsz)
                    moov = f.read(size - hsz)
                    break
                pos += size
            if not moov:
                return None
    except OSError:
        return None

    def iter_boxes(buf, s, e):
        i = s
        while i + 8 <= e:
            sz, typ = struct.unpack_from(">I4s", buf, i)
            hsz = 8
            if sz == 1 and i + 16 <= e:
                sz = struct.unpack_from(">Q", buf, i + 8)[0]
                hsz = 16
            elif sz == 0:
                sz = e - i
            if sz < hsz or i + sz > e:
                break
            yield typ, i + hsz, i + sz
            i += sz

    def find1(name, s, e):
        for typ, cs, ce in iter_boxes(moov, s, e):
            if typ == name:
                return cs, ce
        return None

    for typ, ts, te in iter_boxes(moov, 0, len(moov)):
        if typ != b"trak":
            continue
        mdia = find1(b"mdia", ts, te)
        if not mdia:
            continue
        minf = find1(b"minf", mdia[0], mdia[1])
        if not minf:
            continue
        stbl = find1(b"stbl", minf[0], minf[1])
        if not stbl:
            continue
        stsd = find1(b"stsd", stbl[0], stbl[1])
        if not stsd:
            continue
        avcc_pos = moov.find(b"avcC", stsd[0], stsd[1])
        hvcc_pos = moov.find(b"hvcC", stsd[0], stsd[1])
        has_avcc = avcc_pos >= 0
        has_hvcc = hvcc_pos >= 0
        if not has_avcc and not has_hvcc:
            continue
        vid_codec = "hevc" if has_hvcc else "h264"
        vid_w = 0
        vid_h = 0
        bit_depth = 8
        chroma_420 = True
        if stsd[0] + 44 <= stsd[1]:
            entry_fmt = moov[stsd[0] + 12 : stsd[0] + 16]
            if entry_fmt in (b"hvc1", b"hev1"):
                vid_codec = "hevc"
            elif entry_fmt in (b"avc1", b"avc3"):
                vid_codec = "h264"
            vid_w, vid_h = struct.unpack_from(">HH", moov, stsd[0] + 40)
        if vid_codec == "h264" and has_avcc and avcc_pos + 6 <= stsd[1] and moov[avcc_pos + 4] == 1:
            avc_prof = moov[avcc_pos + 5]
            if avc_prof == 110:
                bit_depth = 10
            elif avc_prof in (122, 244, 44):
                chroma_420 = False
        elif vid_codec == "hevc" and has_hvcc and hvcc_pos + 23 <= stsd[1] and moov[hvcc_pos + 4] == 1:
            hevc_chroma = moov[hvcc_pos + 20] & 0x03
            luma_bd = 8 + (moov[hvcc_pos + 21] & 0x07)
            chroma_bd = 8 + (moov[hvcc_pos + 22] & 0x07)
            bit_depth = max(luma_bd, chroma_bd)
            if hevc_chroma != 1:
                chroma_420 = False
        mdhd = find1(b"mdhd", mdia[0], mdia[1])
        stts = find1(b"stts", stbl[0], stbl[1])
        stss = find1(b"stss", stbl[0], stbl[1])
        if not (mdhd and stts):
            return None
        ver = moov[mdhd[0]]
        timescale = struct.unpack_from(">I", moov, mdhd[0] + (20 if ver == 1 else 12))[0]
        if not timescale:
            return None
        inv_ts = 1.0 / float(timescale)
        # Decode stts into cumulative sample start seconds
        entry_cnt = struct.unpack_from(">I", moov, stts[0] + 4)[0]
        if entry_cnt > 100000:
            return None
        starts = []
        tick = 0
        off = stts[0] + 8
        for _ in range(entry_cnt):
            if off + 8 > stts[1]:
                break
            cnt, delta = struct.unpack_from(">II", moov, off)
            off += 8
            if len(starts) + cnt > 120000:
                return None
            for _ in range(cnt):
                starts.append(tick * inv_ts)
                tick += delta
        if not starts:
            return None
        total_dur = tick * inv_ts
        avg_fps = (len(starts) / total_dur) if total_dur > 0.05 else 36.0
        if avg_fps < 1.0 or avg_fps > 120.0:
            avg_fps = 36.0
        if not stss:
            kfs = [(i, t) for i, t in enumerate(starts)]
            return {
                "kfs": kfs, "starts": starts, "duration": total_dur,
                "codec": vid_codec, "width": vid_w, "height": vid_h, "fps": avg_fps,
                "bit_depth": bit_depth, "chroma_420": chroma_420,
            }
        ss_cnt = struct.unpack_from(">I", moov, stss[0] + 4)[0]
        kfs = []
        off = stss[0] + 8
        for _ in range(ss_cnt):
            if off + 4 > stss[1]:
                break
            idx1 = struct.unpack_from(">I", moov, off)[0]  # 1-based sample index
            off += 4
            if 1 <= idx1 <= len(starts):
                kfs.append((idx1 - 1, starts[idx1 - 1]))
        if not kfs:
            return None
        kfs.sort(key=lambda item: item[1])
        return {
            "kfs": kfs, "starts": starts, "duration": total_dur,
            "codec": vid_codec, "width": vid_w, "height": vid_h, "fps": avg_fps,
            "bit_depth": bit_depth, "chroma_420": chroma_420,
        }
    return None


def _read_mp4_keyframes(fp, open_media_fn=None):
    """Parse MP4 moov (mdhd + stts + stss) to return sorted list of keyframe timestamps in seconds."""
    timing = _read_mp4_timing(fp, open_media_fn=open_media_fn)
    if not timing:
        return None
    return [t for _, t in timing["kfs"]]


def _get_mp4_timing(fp, open_media_fn=None):
    ckey = None
    if isinstance(fp, str):
        try:
            st = os.stat(fp)
            ckey = (fp, st.st_size, st.st_mtime_ns)
        except OSError:
            ckey = None
    elif hasattr(fp, "cat") and hasattr(fp, "event") and hasattr(fp, "name"):
        ckey = (fp.cat, fp.event, fp.name, getattr(fp, "size", 0), getattr(fp, "mtime_ns", 0))

    timing = None
    if ckey is not None:
        with _KF_CACHE_LOCK:
            timing = _KF_CACHE.get(ckey)
            if timing is not None:
                _KF_CACHE.move_to_end(ckey)
    if timing is None:
        timing = _read_mp4_timing(fp, open_media_fn=open_media_fn)
        if timing is not None and ckey is not None:
            with _KF_CACHE_LOCK:
                _KF_CACHE[ckey] = timing
                if len(_KF_CACHE) > _KF_CACHE_MAX:
                    _KF_CACHE.popitem(last=False)
    return timing


def find_keyframe_before(fp, start_sec, open_media_fn=None):
    """Return (kf_sec, seek_arg_sec, trim_sec) for exact frame-accurate HW seek.

    - kf_sec: timestamp of the nearest keyframe <= start_sec.
    - seek_arg_sec: safe `-ss` argument passed to ffmpeg demuxer so it always lands on kf_sec
                    (slightly past kf_sec but strictly before next keyframe).
    - trim_sec: exact seconds to skip after decoding to land on start_sec.
    """
    start_sec = max(0.0, float(start_sec or 0.0))
    if start_sec <= 0.005:
        return 0.0, 0.0, 0.0
    timing = _get_mp4_timing(fp, open_media_fn=open_media_fn)
    if not timing or not timing.get("kfs"):
        return None
    kfs = timing["kfs"]
    # Last keyframe <= start_sec + 2ms tolerance (avoids jumping 0.5s back when kf is at 1.0017s)
    best_i = 0
    for i, (_ki, t) in enumerate(kfs):
        if t <= start_sec + 0.002:
            best_i = i
        else:
            break
    kf_sec = kfs[best_i][1]
    next_kf = kfs[best_i + 1][1] if (best_i + 1) < len(kfs) else (kf_sec + 1.0)
    # Place -ss safely past kf_sec (if > 0) so ffmpeg never snaps to previous keyframe due to rounding
    if kf_sec <= 0.005:
        seek_arg = 0.0
    else:
        margin = min(0.015, max(0.002, (next_kf - kf_sec) * 0.25))
        seek_arg = kf_sec + margin
    trim_sec = max(0.0, start_sec - kf_sec)
    return kf_sec, seek_arg, trim_sec


def _fit_vfr_piecewise_knots(y, eps=0.02, max_segs=10):
    """Fit a piecewise-linear polyline to monotonic frame timestamps y[0..n-1] within eps seconds."""
    n = len(y)
    if n <= 2:
        return [(0, y[0]), (n - 1, y[-1])] if n == 2 else [(0, 0.0)]
    knots = [0, n - 1]
    while len(knots) - 1 < max_segs:
        worst_err = 0.0
        worst_idx = -1
        worst_pos = -1
        for seg_i in range(len(knots) - 1):
            a, b = knots[seg_i], knots[seg_i + 1]
            if b - a <= 1:
                continue
            ya, yb = y[a], y[b]
            slope = (yb - ya) / float(b - a)
            for k in range(a + 1, b):
                err = abs(y[k] - (ya + slope * (k - a)))
                if err > worst_err:
                    worst_err = err
                    worst_idx = k
                    worst_pos = seg_i + 1
        if worst_err <= eps or worst_idx < 0:
            break
        knots.insert(worst_pos, worst_idx)
    return [(k, y[k]) for k in knots]


def _build_vfr_setpts_expr(starts, first_idx, end_idx, local_fps, tol=0.04, fit_eps=0.02, max_segs=10):
    """Build a continuous piecewise-linear FFmpeg setpts expression when VFR drift exceeds tol seconds.

    Returns (expr_or_None, max_linear_err_sec). Uses a flat hinge formulation:
        (s0*N + (s1-s0)*max(0\\,N-n1) + ...)/TB
    which is strictly monotonic, continuous across every knot, shell/filtergraph-safe, and restores
    exact MP4 stts frame timestamps onto raw NV12 pipes without breaking continuous HW streaming.
    """
    if not starts or first_idx < 0 or first_idx >= len(starts):
        return None, 0.0
    end_clamped = min(len(starts), max(first_idx + 1, int(end_idx)))
    span_n = end_clamped - first_idx
    if span_n < 3:
        return None, 0.0
    t0 = starts[first_idx]
    y = [max(0.0, starts[first_idx + i] - t0) for i in range(span_n)]
    inv_fps = 1.0 / max(1.0, float(local_fps))
    max_lin_err = max(abs(y[i] - i * inv_fps) for i in range(span_n))
    if max_lin_err <= tol:
        return None, max_lin_err
    knots = _fit_vfr_piecewise_knots(y, eps=fit_eps, max_segs=max_segs)
    if len(knots) < 2:
        return None, max_lin_err
    slopes = []
    for i in range(len(knots) - 1):
        dn = knots[i + 1][0] - knots[i][0]
        dt = knots[i + 1][1] - knots[i][1]
        if dn <= 0:
            continue
        slope = max(1.0 / 120.0, min(1.0 / 2.0, dt / float(dn)))
        slopes.append((knots[i][0], round(slope, 6)))
    if not slopes:
        return None, max_lin_err
    terms = ["%.6f*N" % slopes[0][1]]
    for i in range(1, len(slopes)):
        ds = round(slopes[i][1] - slopes[i - 1][1], 6)
        if abs(ds) < 1e-6:
            continue
        terms.append("%+.6f*max(0\\,N-%d)" % (ds, slopes[i][0]))
    if len(terms) == 1 and abs(slopes[0][1] - inv_fps) * span_n <= tol:
        return None, max_lin_err
    return "(%s)/TB" % "".join(terms), max_lin_err


def _hw_raw_filter_prefix(plan, always_reset_pts=False):
    """Build exact pipe-safe frame-trim + VFR timestamp restoration prefix for rawvideo NV12 pipes.

    Input-side `-ss` before `-i -` on a rawvideo pipe/FIFO fails with ESPIPE whenever the trim
    exceeds FFmpeg's 32 KB AVIO read buffer (e.g. a single 640x480 NV12 frame is 460 KB), silently
    falling back to frame 0 (the preceding keyframe). Filter-side `trim=start_frame=K` is exact.
    """
    parts = []
    trim_frames = int((plan or {}).get("trim_frames") or 0)
    setpts_expr = (plan or {}).get("setpts_expr")
    if trim_frames > 0:
        parts.append("trim=start_frame=%d" % trim_frames)
    if setpts_expr:
        parts.append("settb=1/90000")
        parts.append("setpts=%s" % setpts_expr)
    elif trim_frames > 0 or always_reset_pts:
        parts.append("setpts=PTS-STARTPTS")
    return parts


def _plan_hw_window_detail(fp, start_sec, length, fallback_fps=36.0, open_media_fn=None, tail_pad=0.20):
    """Return full HW seek/trim/VFR timing dict from MP4 stts + stss tables, or None if unseekable."""
    start_sec = max(0.0, float(start_sec or 0.0))
    has_len = length is not None and float(length) > 0.0
    req_len = max(0.05, float(length)) if has_len else None
    fb_fps = max(5.0, min(120.0, float(fallback_fps or 36.0)))
    timing = _get_mp4_timing(fp, open_media_fn=open_media_fn)
    if not timing or not timing.get("kfs") or not timing.get("starts"):
        if start_sec <= 0.005:
            return {
                "kf_idx": 0, "kf_sec": 0.0, "seek_arg": 0.0,
                "first_idx": 0, "end_idx": 0, "trim_frames": 0, "trim_sec": 0.0,
                "local_fps": fb_fps,
                "demux_dur": (req_len + 0.35) if req_len is not None else None,
                "setpts_expr": None, "max_vfr_err": 0.0,
            }
        return None
    kfs = timing["kfs"]
    starts = timing["starts"]
    total_dur = max(float(timing.get("duration") or 0.0), starts[-1] + 1.0 / fb_fps)

    best_i = 0
    for i, (_ki, t) in enumerate(kfs):
        if t <= start_sec + 0.002:
            best_i = i
        else:
            break
    kf_idx, kf_sec = kfs[best_i]
    next_kf = kfs[best_i + 1][1] if (best_i + 1) < len(kfs) else (kf_sec + 1.0)
    if kf_sec <= 0.005:
        seek_arg = 0.0
    else:
        margin = min(0.015, max(0.002, (next_kf - kf_sec) * 0.25))
        seek_arg = kf_sec + margin

    if start_sec <= 0.005:
        first_idx = kf_idx
    else:
        first_idx = max(kf_idx, bisect.bisect_left(starts, start_sec - 0.002, kf_idx))
    if req_len is not None:
        end_sec = start_sec + req_len
        end_idx = bisect.bisect_left(starts, end_sec - 0.002, first_idx)
    else:
        end_sec = total_dur
        end_idx = len(starts)
    trim_frames = max(0, first_idx - kf_idx)
    win_frames = max(1, end_idx - first_idx)
    actual_start = starts[first_idx] if first_idx < len(starts) else start_sec
    actual_end = starts[end_idx] if end_idx < len(starts) else total_dur
    actual_span = max(0.04, actual_end - actual_start)
    local_fps = max(5.0, min(120.0, win_frames / actual_span))
    trim_sec_filt = trim_frames / local_fps
    setpts_expr, max_vfr_err = _build_vfr_setpts_expr(starts, first_idx, end_idx, local_fps)
    demux_dur = max(0.25, (end_sec - kf_sec) + float(tail_pad)) if req_len is not None else None
    return {
        "kf_idx": kf_idx, "kf_sec": kf_sec, "seek_arg": seek_arg,
        "first_idx": first_idx, "end_idx": end_idx, "trim_frames": trim_frames,
        "trim_sec": trim_sec_filt, "local_fps": local_fps, "demux_dur": demux_dur,
        "setpts_expr": setpts_expr, "max_vfr_err": max_vfr_err,
    }


def plan_hw_window(fp, start_sec, length, fallback_fps=36.0, open_media_fn=None):
    """Plan exact VFR-safe HW decode/filter window from MP4 stts + stss tables.

    Tesla nighttime clips frequently vary between 24 fps and 36 fps inside the same 1-minute MP4.
    Using whole-file avg_frame_rate on raw decoded NV12 frames compresses 24 fps sections by 1.4x
    and truncates the final segment of each preview batch (causing MSE gaps and refetch loops).
    Returns (kf_sec, seek_arg, trim_sec_filt, local_fps, demux_dur) or None if unseekable.
    """
    plan = _plan_hw_window_detail(
        fp, start_sec, max(0.05, float(length or 1.0)),
        fallback_fps=fallback_fps, open_media_fn=open_media_fn, tail_pad=0.20,
    )
    if plan is None:
        return None
    return plan["kf_sec"], plan["seek_arg"], plan["trim_sec"], plan["local_fps"], plan["demux_dur"]


def sw_encode_args(codec, preset="superfast", crf=None, kbps=None, threads=None, extra_x264=None,
                   profile_baseline_level=None, gop=None, sc_threshold=None, force_kf=None):
    """Build FFmpeg software video encoder argument list for h264 (libx264) or h265 (libx265)."""
    c = normalize_video_codec(codec)
    args = []
    if c == "h265":
        # libx265 supports ultrafast/superfast/veryfast; zero-latency tune avoided for compatibility
        p265 = "ultrafast" if preset == "ultrafast_zl" else preset
        args += ["-c:v", "libx265", "-pix_fmt", "yuv420p", "-tag:v", "hvc1", "-preset", p265]
        x265_params = ["log-level=none"]
        if threads:
            x265_params.append("pools=%s" % threads)
        if gop:
            # Disable B-frames & open-GOP for segmented MSE/HLS so every GOP starts with a strict IDR
            # and first packet always has pts_time=0.000000 (avoids Safari/VideoToolbox CRA stall loops).
            x265_params.append("keyint=%d:min-keyint=%d:scenecut=0:bframes=0:open-gop=0" % (int(gop), int(gop)))
        args += ["-x265-params", ":".join(x265_params)]
    else:
        args += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
        if profile_baseline_level:
            args += ["-profile:v", "baseline", "-level", str(profile_baseline_level)]
        if threads:
            args += ["-threads:v", str(threads)]
        if preset == "ultrafast_zl":
            args += ["-preset", "ultrafast", "-tune", "zerolatency"]
        else:
            args += ["-preset", preset]
        if extra_x264:
            args += ["-x264-params", extra_x264]
        if gop:
            args += ["-g", str(int(gop))]
        if sc_threshold is not None:
            args += ["-sc_threshold", str(int(sc_threshold))]

    if force_kf:
        args += ["-force_key_frames", force_kf]

    if kbps is not None:
        k = max(120, int(kbps))
        args += ["-b:v", "%dk" % k, "-maxrate", "%dk" % (k * 3 // 2), "-bufsize", "%dk" % (k * 3)]
    elif crf is not None:
        args += ["-crf", str(int(crf))]
    args += list(BT709_COLOR_ARGS)
    return args


def hw_export_bitrate_kbps(width, height, fps, codec="h264", quality="720p", max_kbps=None):
    """Choose a balanced VPU hardware CBR/VBR bitrate (kbps) for exported MP4s."""
    px = max(1, int(width) * int(height))
    fps = max(10, int(fps or 15))
    # Baseline target around 3.6 Mbps for 1280x960@30fps H.264, scaled smoothly by pixels & fps
    # without double-penalizing 480p/720p resolutions (keeps license plate edges crisp).
    ref_px = 1280.0 * 960.0
    if quality == "orig":
        base_30 = 3600.0
    elif quality in ("720p", "480p"):
        base_30 = 3400.0
    else:
        base_30 = 2400.0
    scale_px = math.pow(px / ref_px, 0.65)
    scale_fps = math.pow(fps / 30.0, 0.55)
    kbps = base_30 * scale_px * scale_fps
    if normalize_video_codec(codec) == "h265":
        kbps *= 0.85
    out_kbps = max(450, min(5500, int(round(kbps / 50.0) * 50)))
    if max_kbps is not None:
        out_kbps = min(out_kbps, max(450, int(max_kbps)))
    return out_kbps


def _vpu_dec_cmd(src_codec, src_w, src_h, scale_wh, probe):
    dec_bin = "vpu_h265_dec" if src_codec == "hevc" else "vpu_h264_dec"
    ld_path = shlex.quote(_vpu_chroot_ld_library_path(probe))
    chroot_bin = shlex.quote(probe["chroot_bin"])
    aroot = shlex.quote(probe["android_root"])
    bin_path = shlex.quote(probe["chroot_dir"].rstrip("/") + "/" + dec_bin)
    if scale_wh:
        return "LD_LIBRARY_PATH=%s %s %s %s %d %d %d %d" % (ld_path, chroot_bin, aroot, bin_path, src_w, src_h, scale_wh[0], scale_wh[1])
    return "LD_LIBRARY_PATH=%s %s %s %s %d %d" % (ld_path, chroot_bin, aroot, bin_path, src_w, src_h)


def _vpu_enc_cmd(out_codec, width, height, fps, bps, gop, probe):
    enc_bin = "vpu_h265_enc" if normalize_video_codec(out_codec) == "h265" else "vpu_h264_enc"
    ld_path = shlex.quote(_vpu_chroot_ld_library_path(probe))
    chroot_bin = shlex.quote(probe["chroot_bin"])
    aroot = shlex.quote(probe["android_root"])
    bin_path = shlex.quote(probe["chroot_dir"].rstrip("/") + "/" + enc_bin)
    # CLI signature: <width> <height> <fps> <bitrate_bps> [yuv_fmt=2(NV12)] [gop=fps]
    return "LD_LIBRARY_PATH=%s %s %s %s %d %d %d %d 2 %d" % (
        ld_path, chroot_bin, aroot, bin_path, int(width), int(height), int(fps), int(bps), int(gop)
    )


def _annexb_demux_cmd(ffmpeg_bin, inp, src_codec, ss=None, dur=None, low_latency=False):
    bsf = "hevc_mp4toannexb" if src_codec == "hevc" else "h264_mp4toannexb"
    fmt = "hevc" if src_codec == "hevc" else "h264"
    parts = [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error"]
    # NOTE: Never pass -fflags +nobuffer on input demuxers here: FFmpeg discards
    # packets read during avformat_find_stream_info(), dropping leading frames!
    if ss is not None and ss > 0.005:
        parts += ["-ss", "%.3f" % ss]
    parts += ["-i", str(inp)]
    if dur is not None and dur > 0.05:
        parts += ["-t", "%.3f" % dur]
    parts += ["-map", "0:v:0", "-an", "-c:v", "copy", "-bsf:v", bsf]
    if low_latency:
        parts += ["-flush_packets", "1"]
    parts += ["-f", fmt, "-"]
    return " ".join(shlex.quote(x) for x in parts)


def _can_hw_encode_size(width, height):
    return bool(width >= 128 and height >= 96 and (width % 8) == 0 and (height % 8) == 0)


def _can_hw_decode_stream(src_info):
    if not src_info:
        return False
    if src_info.get("codec") not in ("h264", "hevc"):
        return False
    w, h = int(src_info.get("width") or 0), int(src_info.get("height") or 0)
    if not (128 <= w <= 4096 and 96 <= h <= 4096 and (w % 2) == 0 and (h % 2) == 0):
        return False
    bd = src_info.get("bit_depth")
    if bd is not None and int(bd) != 8:
        return False
    if src_info.get("chroma_420") is False:
        return False
    pf = str(src_info.get("pix_fmt") or "").lower()
    if pf and pf not in ("yuv420p", "yuvj420p", "nv12", "nv21"):
        return False
    return True


def has_vpu_transcode(probe=None):
    """Return True when the single-process zero-copy vpu_transcode binary is available."""
    pr = probe if probe is not None else probe_vpu_status(auto_load=False)
    return bool(pr and pr.get("hw_available") and (pr.get("binaries") or {}).get("transcode"))


def _parse_local_mp4_input(inp):
    """Parse a local MP4 path or FFmpeg subfile: URI into (file_path, offset, size), or None if remote/unsupported."""
    s = str(inp or "").strip()
    if not s or s == "-" or s.startswith(("http://", "https://", "pipe:")):
        return None
    if s.startswith("subfile,"):
        # Format from image_media.ImageEntry.subfile_uri():
        #   subfile,,start,<S>,end,<E>,,:<IMG_PATH>
        idx = s.find(":", 8)
        if idx < 0:
            return None
        opts_part = s[8:idx]
        path = s[idx + 1:]
        if not path:
            return None
        tokens = [t for t in opts_part.split(",") if t != ""]
        start = end = None
        for i in range(0, len(tokens) - 1, 2):
            k, v = tokens[i], tokens[i + 1]
            if k == "start":
                try:
                    start = int(v)
                except ValueError:
                    return None
            elif k == "end":
                try:
                    end = int(v)
                except ValueError:
                    return None
        if start is None or end is None or start < 0 or end <= start:
            return None
        return path, start, end - start
    if s.lower().endswith((".webm", ".mkv", ".avi", ".ts")):
        return None
    return s, 0, 0


def _build_vpu_transcode_cmd(probe, in_path, offset, size, out_dir, args, oom_adj=300):
    """Build single-process zero-copy chroot command using host-inherited FDs (zero bind mounts, zero pipes)."""
    ld_path = shlex.quote(_vpu_chroot_ld_library_path(probe))
    chroot_bin = shlex.quote(probe["chroot_bin"])
    aroot = shlex.quote(probe["android_root"])
    bin_path = shlex.quote(probe["chroot_dir"].rstrip("/") + "/vpu_transcode")
    out_dir_use = out_dir or "."
    cli = ["--in-fd", "3", "--out-dir-fd", "4"]
    if offset:
        cli += ["--offset", str(int(offset))]
    if size:
        cli += ["--size", str(int(size))]
    cli += [str(x) for x in args]
    arg_str = " ".join(shlex.quote(x) for x in cli)
    script = (
        "unset LD_PRELOAD LD_LIBRARY_PATH; "
        "echo %d > /proc/self/oom_score_adj 2>/dev/null; "
        "mkdir -p %s 2>/dev/null; "
        "exec 3<%s; exec 4<%s; "
        "LD_LIBRARY_PATH=%s exec %s %s %s %s"
    ) % (
        int(oom_adj),
        shlex.quote(out_dir_use),
        shlex.quote(in_path),
        shlex.quote(out_dir_use),
        ld_path, chroot_bin, aroot, bin_path, arg_str,
    )
    return ["sh", "-c", script]


def build_variant_cmd(inp, tmp_out, width, height, kbps, mode, codec, ffmpeg_bin, ffprobe_bin,
                      fps=24, src_info=None, probe=None, fp=None, open_media_fn=None):
    """Build command list for full-clip quality variant transcoding (360p/480p/720p).

    Returns (cmd_list, used_hw: bool).
    """
    m = normalize_decode_mode(mode)
    c = normalize_video_codec(codec)
    w, h = int(width), int(height)
    if m == "hw":
        pr = probe if probe is not None else probe_vpu_status(auto_load=True)
        si = None
        if pr["hw_available"] and _can_hw_encode_size(w, h):
            si = src_info if src_info is not None else probe_video_stream(
                inp, ffprobe_bin, fp=(fp if fp is not None else inp), open_media_fn=open_media_fn
            )
        if pr["hw_available"] and _can_hw_decode_stream(si) and _can_hw_encode_size(w, h):
            local_in = _parse_local_mp4_input(inp) if has_vpu_transcode(pr) else None
            if local_in is not None:
                in_path, in_off, in_sz = local_in
                out_dir = os.path.dirname(str(tmp_out)) or "."
                out_name = os.path.basename(str(tmp_out))
                cmd = _build_vpu_transcode_cmd(
                    pr, in_path, in_off, in_sz, out_dir,
                    [
                        "--format", "mp4", "--codec", c, "--out-file", out_name,
                        "--width", w, "--height", h,
                        "--fps", int(fps), "--bitrate", int(kbps) * 1000,
                        "--gop-sec", "2.0",
                    ],
                    oom_adj=300,
                )
                return cmd, True
            src_w, src_h, src_fps = si["width"], si["height"], si["fps"]
            scale_wh = can_hw_half_scale(src_w, src_h, w, h)
            dec_w, dec_h = scale_wh if scale_wh else (src_w, src_h)
            demux = _annexb_demux_cmd(ffmpeg_bin, inp, si["codec"])
            dec = _vpu_dec_cmd(si["codec"], src_w, src_h, scale_wh, pr)
            plan = _plan_hw_window_detail(
                fp if fp is not None else inp, 0.0, None, fallback_fps=src_fps, open_media_fn=open_media_fn
            )
            vf_parts = _hw_raw_filter_prefix(plan, always_reset_pts=False)
            if (dec_w, dec_h) != (w, h):
                vf_parts.append("scale=%d:%d:flags=area" % (w, h))
            vf_parts.append("fps=%d" % int(fps))
            filt_fps = (plan["local_fps"] if plan else src_fps)
            filt = " ".join(shlex.quote(x) for x in [
                ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "%dx%d" % (dec_w, dec_h),
                "-r", "%.3f" % filt_fps, "-i", "-",
                "-filter_threads", "1", "-vf", ",".join(vf_parts),
                "-pix_fmt", "nv12", "-f", "rawvideo", "-",
            ])
            enc = _vpu_enc_cmd(c, w, h, fps, int(kbps) * 1000, int(fps) * 2, pr)
            raw_fmt = "hevc" if c == "h265" else "h264"
            mux_parts = [
                ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-r", str(int(fps)), "-f", raw_fmt, "-i", "-", "-map", "0:v:0",
                "-c:v", "copy",
            ]
            if c == "h265":
                mux_parts += ["-tag:v", "hvc1"]
            mux_parts += list(BT709_COLOR_ARGS) + ["-movflags", "+faststart", "-f", "mp4", "-y", str(tmp_out)]
            mux = " ".join(shlex.quote(x) for x in mux_parts)
            script = "unset LD_PRELOAD LD_LIBRARY_PATH; echo 300 > /proc/self/oom_score_adj 2>/dev/null; (%s | %s | %s | %s | %s)" % (
                demux, dec, filt, enc, mux
            )
            return ["sh", "-c", script], True

    # Software fallback or explicit SW mode
    enc_args = sw_encode_args(c, preset="superfast", kbps=kbps, threads=2)
    cmd = [
        "sh", "-c", 'echo 300 > /proc/self/oom_score_adj 2>/dev/null; exec "$0" "$@"',
        ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-filter_threads", "1", "-threads", "2", "-i", str(inp),
        "-vf", "scale=%d:%d,fps=%d" % (w, h, int(fps)),
        *enc_args,
        "-c:a", "copy", "-movflags", "+faststart", "-f", "mp4", "-y", str(tmp_out),
    ]
    return cmd, False


def _iter_mp4_boxes(buf, start=0, end=None):
    """Yield (kind_bytes, box_start, header_size, box_end) for ISO BMFF boxes in [start, end)."""
    limit = len(buf) if end is None else min(len(buf), end)
    pos = start
    while pos + 8 <= limit:
        size, kind = struct.unpack_from(">I4s", buf, pos)
        hdr = 8
        if size == 1:
            if pos + 16 > limit:
                break
            size = struct.unpack_from(">Q", buf, pos + 8)[0]
            hdr = 16
        elif size == 0:
            size = limit - pos
        if size < hdr or pos + size > limit:
            break
        yield kind, pos, hdr, pos + size
        pos += size


def parse_fmp4_init_timescale(data):
    """Extract track media timescale from an fMP4 init segment (ftyp + moov -> trak -> mdia -> mdhd)."""
    if not data or len(data) < 32:
        return 0
    for kind, bstart, bhdr, bend in _iter_mp4_boxes(data):
        if kind != b"moov":
            continue
        for k1, s1, h1, e1 in _iter_mp4_boxes(data, bstart + bhdr, bend):
            if k1 != b"trak":
                continue
            for k2, s2, h2, e2 in _iter_mp4_boxes(data, s1 + h1, e1):
                if k2 != b"mdia":
                    continue
                for k3, s3, h3, e3 in _iter_mp4_boxes(data, s2 + h2, e2):
                    if k3 != b"mdhd":
                        continue
                    pay = s3 + h3
                    if pay + 20 > e3:
                        continue
                    ver = data[pay]
                    if ver == 0 and pay + 16 <= e3:
                        return struct.unpack_from(">I", data, pay + 12)[0]
                    if ver == 1 and pay + 24 <= e3:
                        return struct.unpack_from(">I", data, pay + 20)[0]
    return 0


def is_valid_fmp4_init(data):
    """Return True if data is a complete fMP4 init segment with ftyp, moov, and valid mdhd timescale."""
    if not data or len(data) < 48 or data[4:8] != b"ftyp":
        return False
    return parse_fmp4_init_timescale(data) > 0


def _parse_trun_stats(data, pay, end):
    """Return (sample_count, total_duration_ticks) from a trun box payload."""
    if pay + 8 > end:
        return 0, 0
    flags = ((data[pay + 1] << 16) | (data[pay + 2] << 8) | data[pay + 3])
    count = struct.unpack_from(">I", data, pay + 4)[0]
    if not (flags & 0x000100) or count == 0:
        return count, 0
    pos = pay + 8
    if flags & 0x000001:
        pos += 4  # data_offset
    if flags & 0x000004:
        pos += 4  # first_sample_flags
    entry_sz = (
        (4 if (flags & 0x000100) else 0)
        + (4 if (flags & 0x000200) else 0)
        + (4 if (flags & 0x000400) else 0)
        + (4 if (flags & 0x000800) else 0)
    )
    if entry_sz <= 0 or pos + count * entry_sz > end:
        return count, 0
    total_dur = 0
    for i in range(count):
        total_dur += struct.unpack_from(">I", data, pos + i * entry_sz)[0]
    return count, total_dur


def fmp4_segment_frame_count(data):
    """Return total video sample count across all trun boxes in an fMP4 media segment (0 if invalid)."""
    if not data or len(data) < 32:
        return 0
    total = 0
    for kind, bstart, bhdr, bend in _iter_mp4_boxes(data):
        if kind != b"moof":
            continue
        for k1, s1, h1, e1 in _iter_mp4_boxes(data, bstart + bhdr, bend):
            if k1 != b"traf":
                continue
            for k2, s2, h2, e2 in _iter_mp4_boxes(data, s1 + h1, e1):
                if k2 == b"trun":
                    cnt, _ = _parse_trun_stats(data, s2 + h2, e2)
                    total += cnt
    return total


def is_valid_fmp4_segment(data, min_frames=1, min_duration_ticks=0):
    """Return True if data is a valid fMP4 media segment with moof/tfdt, non-empty mdat, and enough frames/duration."""
    if not data or len(data) < 32:
        return False
    has_moof = False
    has_tfdt = False
    has_mdat = False
    frames = 0
    dur_ticks = 0
    for kind, bstart, bhdr, bend in _iter_mp4_boxes(data):
        if kind == b"moof":
            has_moof = True
            for k1, s1, h1, e1 in _iter_mp4_boxes(data, bstart + bhdr, bend):
                if k1 == b"traf":
                    for k2, s2, h2, e2 in _iter_mp4_boxes(data, s1 + h1, e1):
                        if k2 == b"tfdt":
                            has_tfdt = True
                        elif k2 == b"trun":
                            cnt, dt = _parse_trun_stats(data, s2 + h2, e2)
                            frames += cnt
                            dur_ticks += dt
        elif kind == b"mdat" and (bend - (bstart + bhdr)) > 0:
            has_mdat = True
    if not (has_moof and has_tfdt and has_mdat and frames >= 1):
        return False
    if frames >= max(1, int(min_frames)):
        return True
    if min_duration_ticks and dur_ticks >= int(min_duration_ticks):
        return True
    return False


def rebase_fmp4_segment(data, timescale, target_sec, seq_num=None):
    """In-place rebase tfdt, sidx earliest_presentation_time, and mfhd sequence_number of an .m4s segment.

    FFmpeg's HLS fMP4 muxer always starts tfdt at 0 for each newly-spawned pipeline even when encoding
    from a mid-clip seek offset. Rewriting tfdt/sidx in-place preserves all box sizes and trun offsets
    while aligning the segment to its exact VOD playlist timeline position (target_sec).
    """
    if not data or not timescale or timescale <= 0:
        return data
    buf = bytearray(data)
    target_ticks = max(0, int(round(float(target_sec) * int(timescale))))
    for kind, bstart, bhdr, bend in _iter_mp4_boxes(buf):
        if kind == b"sidx":
            pay = bstart + bhdr
            if pay + 20 <= bend:
                ver = buf[pay]
                sidx_ts = struct.unpack_from(">I", buf, pay + 8)[0]
                if sidx_ts > 0:
                    sidx_ticks = max(0, int(round(float(target_sec) * sidx_ts)))
                    if ver == 0 and pay + 20 <= bend and sidx_ticks <= 0xFFFFFFFF:
                        struct.pack_into(">I", buf, pay + 12, sidx_ticks)
                    elif ver == 1 and pay + 28 <= bend:
                        struct.pack_into(">Q", buf, pay + 12, sidx_ticks)
        elif kind == b"moof":
            for k1, s1, h1, e1 in _iter_mp4_boxes(buf, bstart + bhdr, bend):
                if k1 == b"mfhd" and seq_num is not None:
                    pay = s1 + h1
                    if pay + 8 <= e1:
                        struct.pack_into(">I", buf, pay + 4, max(1, int(seq_num)))
                elif k1 == b"traf":
                    for k2, s2, h2, e2 in _iter_mp4_boxes(buf, s1 + h1, e1):
                        if k2 == b"tfdt":
                            pay = s2 + h2
                            if pay + 8 <= e2:
                                ver = buf[pay]
                                if ver == 0 and pay + 8 <= e2 and target_ticks <= 0xFFFFFFFF:
                                    struct.pack_into(">I", buf, pay + 4, target_ticks)
                                elif ver == 1 and pay + 12 <= e2:
                                    struct.pack_into(">Q", buf, pay + 4, target_ticks)
    return bytes(buf)


def can_hybrid_sw_dec(src_info, inp):
    """Return True when cold-start hybrid burst (A76 NEON H.264 decode + VPU HW encode) is eligible.

    Restricted to H.264 sources read from local files or direct subfile: URIs (excludes rare
    fragmented /internal/img HTTP streams and heavier HEVC sources).
    """
    if not src_info or src_info.get("codec") != "h264":
        return False
    s_inp = str(inp or "")
    if not s_inp or s_inp.startswith(("http://", "https://")):
        return False
    return True


def build_preview_parts_cmd(fp, inp, tmp_pattern, index, count, length, seconds, width, height,
                            bitrate, transport, mode, codec, ffmpeg_bin, ffprobe_bin,
                            threads="2", use_ultrafast=False, quality="480p",
                            open_media_fn=None, src_info=None, probe=None,
                            init_path=None, playlist_path=None, hybrid_sw_dec=False):
    """Build command list for segmented live preview (fMP4 HLS .m4s, legacy fMP4 .mp4, or TS .ts).

    Returns (cmd_list, used_hw: bool).
    """
    m = normalize_decode_mode(mode)
    c = normalize_video_codec(codec)
    w, h = int(width), int(height)
    start_sec = float(index * seconds)
    n_frames = max(1, math.ceil(length * 24 - 0.0001))

    if m == "hw":
        pr = probe if probe is not None else probe_vpu_status(auto_load=True)
        si = None
        if pr["hw_available"] and _can_hw_encode_size(w, h):
            si = src_info if src_info is not None else probe_video_stream(inp, ffprobe_bin, fp=fp, open_media_fn=open_media_fn)
        ff_hls_opts = (transport != "m4s") or ffmpeg_supports_hls_segment_options(ffmpeg_bin)
        use_hybrid = bool(
            hybrid_sw_dec and ff_hls_opts and pr["hw_available"]
            and _can_hw_encode_size(w, h) and can_hybrid_sw_dec(si, inp)
        )
        # Fast single-process zero-copy VPU transcoder for fMP4 HLS preview (0 pipes, true PTS, 0 VFR drift).
        # Bypassed only when the scheduler explicitly requests heterogeneous A76 CPU-decode offload (hybrid_sw_dec=True).
        if not use_hybrid and transport == "m4s" and has_vpu_transcode(pr) and _can_hw_decode_stream(si) and _can_hw_encode_size(w, h):
            local_in = _parse_local_mp4_input(inp)
            pat_str = str(tmp_pattern or "")
            pat_dir = os.path.dirname(pat_str) or "."
            pat_base = os.path.basename(pat_str)
            if local_in is not None and "%d" in pat_base:
                seg_prefix, seg_ext = pat_base.split("%d", 1)
                init_name = os.path.basename(str(init_path)) if init_path else "init.mp4"
                in_path, in_off, in_sz = local_in
                xcd_args = [
                    "--format", "hls", "--codec", c,
                    "--ss", "%.3f" % start_sec,
                    "--dur", "%.3f" % (max(0.05, float(length)) + 0.15),
                    "--start-index", int(index),
                    "--seg-sec", "%.3f" % float(seconds),
                    "--max-segs", max(1, int(count)),
                    "--width", w, "--height", h,
                    "--fps", "24", "--bitrate", int(bitrate) * 1000,
                    "--init-name", init_name,
                    "--seg-prefix", seg_prefix,
                    "--seg-ext", seg_ext,
                    "--tfdt-mode", "abs",
                ]
                return _build_vpu_transcode_cmd(pr, in_path, in_off, in_sz, pat_dir, xcd_args, oom_adj=300), True
        plan = None
        if not use_hybrid and ff_hls_opts and pr["hw_available"] and _can_hw_decode_stream(si) and _can_hw_encode_size(w, h):
            plan = _plan_hw_window_detail(
                fp, start_sec, length, fallback_fps=(si["fps"] if si else 36.0), open_media_fn=open_media_fn, tail_pad=0.20
            )
        if use_hybrid or (ff_hls_opts and pr["hw_available"] and _can_hw_decode_stream(si) and _can_hw_encode_size(w, h) and plan is not None):
            enc = _vpu_enc_cmd(c, w, h, 24, int(bitrate) * 1000, int(24 * seconds), pr)

            raw_fmt = "hevc" if c == "h265" else "h264"
            # Cap raw-stream probe latency without -fflags +nobuffer (which discards
            # all probed packets and produces 0-frame header-only fMP4s on short/tail parts).
            # 256 KB safely covers high-detail 720p IDR frames (>64 KB) without adding TTFF.
            mux_parts = [
                ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-probesize", "262144", "-analyzeduration", "50000",
                "-r", "24", "-f", raw_fmt, "-i", "-", "-map", "0:v:0", "-c:v", "copy",
                "-flush_packets", "1",
            ]
            if c == "h265" and transport != "ts":
                mux_parts += ["-tag:v", "hvc1"]
            if transport != "ts":
                mux_parts += list(BT709_COLOR_ARGS)
            if transport == "m4s":
                init_name = os.path.basename(str(init_path)) if init_path else "init.mp4"
                out_m3u8 = str(playlist_path) if playlist_path else (str(tmp_pattern) + ".m3u8")
                mux_parts += [
                    "-f", "hls", "-hls_segment_type", "fmp4",
                    "-hls_segment_options", "video_track_timescale=90000",
                    "-hls_fmp4_init_filename", init_name,
                    "-hls_time", str(seconds), "-hls_list_size", "0",
                    "-start_number", str(index),
                    "-hls_flags", "independent_segments+temp_file",
                    "-hls_segment_filename", str(tmp_pattern),
                    "-y", out_m3u8,
                ]
            else:
                mux_parts += [
                    "-f", "segment", "-segment_time_delta", "0.020833",
                    "-segment_start_number", str(index),
                ]
                if count > 1:
                    mux_parts += ["-segment_times", ",".join(str(i * seconds) for i in range(1, count))]
                else:
                    mux_parts += ["-segment_time", "86400"]
                if transport == "ts":
                    mux_parts += [
                        "-initial_offset", str(index * seconds), "-segment_format", "mpegts",
                        "-segment_format_options", "mpegts_copyts=1:mpegts_flags=+initial_discontinuity",
                    ]
                else:
                    mux_parts += [
                        "-reset_timestamps", "1", "-segment_format", "mp4",
                        "-segment_format_options", "movflags=+empty_moov+default_base_moof+frag_keyframe",
                    ]
                mux_parts += ["-y", str(tmp_pattern)]
            mux = " ".join(shlex.quote(x) for x in mux_parts)

            if use_hybrid:
                # Cold-start hybrid burst: 4x A76 NEON H.264 software decode + VPU HW encode.
                # Produces bit-for-bit identical init.mp4 (853B) to full-HW so mid-clip handoff
                # back to cool full-HW cruise is 100% seamless with zero MSE/codec reset.
                try:
                    dec_threads = "2" if int(str(threads)) >= 2 else "1"
                except (TypeError, ValueError):
                    dec_threads = "2"
                vf_hyb = "setpts=PTS-STARTPTS,fps=24:start_time=0,scale=%d:%d:flags=area,setsar=1,tpad=stop_mode=clone:stop_duration=0.25" % (w, h)
                ff_dec_parts = [
                    ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-ss", "%.3f" % start_sec, "-threads", dec_threads, "-i", str(inp),
                    "-frames:v", str(n_frames), "-map", "0:v:0", "-an", "-filter_threads", "1",
                    "-vf", vf_hyb, "-pix_fmt", "nv12", "-flush_packets", "1", "-f", "rawvideo", "-",
                ]
                ff_dec = " ".join(shlex.quote(x) for x in ff_dec_parts)
                script = "unset LD_PRELOAD LD_LIBRARY_PATH; echo 300 > /proc/self/oom_score_adj 2>/dev/null; (%s | %s | %s)" % (
                    ff_dec, enc, mux
                )
                return ["sh", "-c", script], True

            seek_arg = plan["seek_arg"]
            local_fps = plan["local_fps"]
            demux_dur = plan["demux_dur"]
            src_w, src_h = si["width"], si["height"]
            scale_wh = can_hw_half_scale(src_w, src_h, w, h)
            dec_w, dec_h = scale_wh if scale_wh else (src_w, src_h)
            demux = _annexb_demux_cmd(ffmpeg_bin, inp, si["codec"], ss=seek_arg, dur=demux_dur, low_latency=True)
            dec = _vpu_dec_cmd(si["codec"], src_w, src_h, scale_wh, pr)

            vf_parts = _hw_raw_filter_prefix(plan, always_reset_pts=True)
            vf_parts.append("fps=24:start_time=0")
            if (dec_w, dec_h) != (w, h):
                vf_parts.append("scale=%d:%d:flags=area" % (w, h))
            vf_parts.append("setsar=1")
            vf_parts.append("tpad=stop_mode=clone:stop_duration=0.25")

            filt_parts = [
                ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "%dx%d" % (dec_w, dec_h),
                "-r", "%.3f" % local_fps,
                "-i", "-", "-frames:v", str(n_frames), "-filter_threads", "1",
                "-vf", ",".join(vf_parts), "-pix_fmt", "nv12", "-flush_packets", "1", "-f", "rawvideo", "-",
            ]
            filt = " ".join(shlex.quote(x) for x in filt_parts)
            script = "unset LD_PRELOAD LD_LIBRARY_PATH; echo 300 > /proc/self/oom_score_adj 2>/dev/null; (%s | %s | %s | %s | %s)" % (
                demux, dec, filt, enc, mux
            )
            return ["sh", "-c", script], True

    # Software path (H.264 or H.265)
    level = "3.1" if quality == "720p" else "3.0"
    scale = "scale=%d:%d:flags=area,setsar=1" % (w, h)
    preset = ("ultrafast_zl" if c == "h264" else "ultrafast") if use_ultrafast else "superfast"
    enc_args = sw_encode_args(
        c, preset=preset, kbps=bitrate, threads=threads,
        profile_baseline_level=(level if c == "h264" else None),
        gop=24 * seconds, sc_threshold=0,
        force_kf="expr:gte(t,n_forced*%d)" % seconds,
    )
    cmd = [
        "sh", "-c", 'echo 300 > /proc/self/oom_score_adj 2>/dev/null; exec "$0" "$@"',
        ffmpeg_bin, "-nostdin", "-loglevel", "error", "-ss", str(index * seconds),
        "-threads", str(threads), "-i", str(inp),
        "-frames:v", str(n_frames), "-map", "0:v:0", "-an", "-filter_threads", "1",
        "-vf", "setpts=PTS-STARTPTS,fps=24:start_time=0," + scale + ",tpad=stop_mode=clone:stop_duration=0.1",
        "-r", "24",
        *enc_args,
    ]
    if transport == "m4s":
        init_name = os.path.basename(str(init_path)) if init_path else "init.mp4"
        out_m3u8 = str(playlist_path) if playlist_path else (str(tmp_pattern) + ".m3u8")
        cmd += [
            "-f", "hls", "-hls_segment_type", "fmp4",
            "-hls_fmp4_init_filename", init_name,
            "-hls_time", str(seconds), "-hls_list_size", "0",
            "-start_number", str(index),
            "-hls_flags", "independent_segments+temp_file",
            "-hls_segment_filename", str(tmp_pattern),
            "-y", out_m3u8,
        ]
    else:
        cmd += [
            "-f", "segment", "-segment_time_delta", "0.020833", "-segment_start_number", str(index),
        ]
        if count > 1:
            cmd += ["-segment_times", ",".join(str(i * seconds) for i in range(1, count))]
        else:
            cmd += ["-segment_time", "86400"]
        if transport == "ts":
            cmd += [
                "-initial_offset", str(index * seconds), "-segment_format", "mpegts",
                "-segment_format_options", "mpegts_copyts=1:mpegts_flags=+initial_discontinuity",
            ]
        else:
            cmd += [
                "-reset_timestamps", "1", "-segment_format", "mp4",
                "-segment_format_options", "movflags=+empty_moov+default_base_moof+frag_keyframe",
            ]
        cmd += ["-y", str(tmp_pattern)]
    return cmd, False


def build_push_video_cmd(fp, inp, tmp_out, ss, dur, target_w, target_h, kbps, ass_path, font_dir,
                         mode, codec, ffmpeg_bin, ffprobe_bin, open_media_fn=None, probe=None):
    """Build command list for push notification clip transcode (10-60s, optional ASS watermark).

    Returns (cmd_list, used_hw: bool).
    """
    m = normalize_decode_mode(mode)
    c = normalize_video_codec(codec)
    ow, oh = int(target_w), int(target_h)
    if m == "hw":
        pr = probe if probe is not None else probe_vpu_status(auto_load=True)
        si = None
        if pr["hw_available"] and _can_hw_encode_size(ow, oh):
            si = probe_video_stream(inp, ffprobe_bin, fp=fp, open_media_fn=open_media_fn)
        if not ass_path and has_vpu_transcode(pr) and _can_hw_decode_stream(si) and _can_hw_encode_size(ow, oh):
            local_in = _parse_local_mp4_input(inp)
            if local_in is not None:
                in_path, in_off, in_sz = local_in
                out_fps = max(15, min(24, int(round(si["fps"]))))
                out_dir = os.path.dirname(str(tmp_out)) or "."
                out_name = os.path.basename(str(tmp_out))
                cmd = _build_vpu_transcode_cmd(
                    pr, in_path, in_off, in_sz, out_dir,
                    [
                        "--format", "mp4", "--codec", c, "--out-file", out_name,
                        "--ss", "%.3f" % max(0.0, float(ss or 0.0)),
                        "--dur", "%.3f" % max(0.05, float(dur)),
                        "--width", ow, "--height", oh,
                        "--fps", out_fps, "--bitrate", int(kbps) * 1000,
                        "--gop-sec", "1.0",
                    ],
                    oom_adj=300,
                )
                return cmd, True
        plan = _plan_hw_window_detail(
            fp, ss, dur, fallback_fps=(si["fps"] if si else 36.0), open_media_fn=open_media_fn, tail_pad=1.0
        ) if (pr["hw_available"] and _can_hw_decode_stream(si)) else None
        if pr["hw_available"] and _can_hw_decode_stream(si) and _can_hw_encode_size(ow, oh) and plan is not None:
            seek_arg = plan["seek_arg"]
            local_fps = plan["local_fps"]
            demux_dur = plan["demux_dur"] if plan["demux_dur"] is not None else (float(dur) + 1.0)
            src_w, src_h, src_fps = si["width"], si["height"], si["fps"]
            out_fps = max(15, min(24, int(round(src_fps))))
            scale_wh = can_hw_half_scale(src_w, src_h, ow, oh)
            dec_w, dec_h = scale_wh if scale_wh else (src_w, src_h)
            demux = _annexb_demux_cmd(ffmpeg_bin, inp, si["codec"], ss=seek_arg, dur=demux_dur)
            dec = _vpu_dec_cmd(si["codec"], src_w, src_h, scale_wh, pr)

            vf_parts = _hw_raw_filter_prefix(plan, always_reset_pts=False)
            if (dec_w, dec_h) != (ow, oh):
                vf_parts.append("scale=%d:%d:flags=area" % (ow, oh))
            vf_parts.append("fps=%d" % out_fps)
            if ass_path:
                vf_parts.append("subtitles='%s':fontsdir='%s'" % (
                    ass_path.replace(":", "\\:").replace("'", ""),
                    (font_dir or "").replace("'", ""),
                ))
            filt_parts = [
                ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "%dx%d" % (dec_w, dec_h),
                "-r", "%.3f" % local_fps,
                "-i", "-", "-t", "%.3f" % float(dur), "-filter_threads", "2" if ass_path else "1",
                "-vf", ",".join(vf_parts), "-pix_fmt", "nv12", "-f", "rawvideo", "-",
            ]
            filt = " ".join(shlex.quote(x) for x in filt_parts)
            enc = _vpu_enc_cmd(c, ow, oh, out_fps, int(kbps) * 1000, out_fps, pr)
            raw_fmt = "hevc" if c == "h265" else "h264"
            mux_parts = [
                ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
                "-r", str(out_fps), "-f", raw_fmt, "-i", "-", "-map", "0:v:0", "-c:v", "copy",
            ]
            if c == "h265":
                mux_parts += ["-tag:v", "hvc1"]
            mux_parts += list(BT709_COLOR_ARGS) + ["-movflags", "+faststart", "-f", "mp4", "-y", str(tmp_out)]
            mux = " ".join(shlex.quote(x) for x in mux_parts)
            script = "unset LD_PRELOAD LD_LIBRARY_PATH; echo 300 > /proc/self/oom_score_adj 2>/dev/null; (%s | %s | %s | %s | %s)" % (
                demux, dec, filt, enc, mux
            )
            return ["sh", "-c", script], True

    vf = "scale=-2:%d:flags=area,fps=24" % oh
    if ass_path:
        vf += ",subtitles='%s':fontsdir='%s'" % (
            ass_path.replace(":", "\\:").replace("'", ""),
            (font_dir or "").replace("'", ""),
        )
    enc_args = sw_encode_args(c, preset="superfast", kbps=kbps, threads=4)
    cmd = [
        "sh", "-c", 'echo 300 > /proc/self/oom_score_adj 2>/dev/null; exec "$0" "$@"',
        ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "4",
        "-ss", "%.2f" % float(ss), "-t", str(dur), "-i", str(inp),
        "-vf", vf, *enc_args,
        "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-f", "mp4", "-y", str(tmp_out),
    ]
    return cmd, False


def build_export_single_hw_cmd(fp, inp, out_path, ss, seg_dur, ow, oh, fps, ass_path, font_dir,
                               codec, quality, ffmpeg_bin, ffprobe_bin, open_media_fn=None, probe=None,
                               max_kbps=None):
    """Build single-camera single-segment HW decode + optional watermark + HW encode command.

    Returns cmd list or None if HW cannot handle this input/size.
    """
    pr = probe if probe is not None else probe_vpu_status(auto_load=True)
    if not pr["hw_available"] or not _can_hw_encode_size(ow, oh):
        return None
    si = probe_video_stream(inp, ffprobe_bin, fp=fp, open_media_fn=open_media_fn)
    if not _can_hw_decode_stream(si):
        return None
    ss = max(0.0, float(ss or 0.0))
    req_dur = float(seg_dur) if (seg_dur and float(seg_dur) > 0.05) else None
    if not ass_path and has_vpu_transcode(pr):
        local_in = _parse_local_mp4_input(inp)
        if local_in is not None:
            in_path, in_off, in_sz = local_in
            kbps = hw_export_bitrate_kbps(ow, oh, fps, codec=codec, quality=quality, max_kbps=max_kbps)
            c = normalize_video_codec(codec)
            out_dir = os.path.dirname(str(out_path)) or "."
            out_name = os.path.basename(str(out_path))
            xcd_args = [
                "--format", "mp4", "--codec", c, "--out-file", out_name,
                "--ss", "%.3f" % ss,
                "--width", ow, "--height", oh,
                "--fps", int(fps), "--bitrate", int(kbps) * 1000,
                "--gop-sec", "1.0", "--progress",
            ]
            if req_dur is not None:
                xcd_args += ["--dur", "%.3f" % req_dur]
            return _build_vpu_transcode_cmd(pr, in_path, in_off, in_sz, out_dir, xcd_args, oom_adj=800)
    plan = _plan_hw_window_detail(
        fp, ss, req_dur, fallback_fps=si["fps"], open_media_fn=open_media_fn, tail_pad=1.0
    )
    if plan is None:
        return None
    seek_arg = plan["seek_arg"]
    local_fps = plan["local_fps"]
    src_w, src_h = si["width"], si["height"]
    scale_wh = can_hw_half_scale(src_w, src_h, ow, oh)
    dec_w, dec_h = scale_wh if scale_wh else (src_w, src_h)
    demux_dur = plan["demux_dur"] if req_dur is not None else None
    demux = _annexb_demux_cmd(ffmpeg_bin, inp, si["codec"], ss=seek_arg, dur=demux_dur)
    dec = _vpu_dec_cmd(si["codec"], src_w, src_h, scale_wh, pr)

    vf_parts = _hw_raw_filter_prefix(plan, always_reset_pts=False)
    if (dec_w, dec_h) != (ow, oh):
        vf_parts.append("scale=%d:%d:flags=area" % (ow, oh))
    vf_parts.append("setsar=1")
    vf_parts.append("fps=%d" % int(fps))
    if ass_path:
        vf_parts.append("subtitles='%s':fontsdir='%s'" % (
            ass_path.replace(":", "\\:").replace("'", ""),
            (font_dir or "").replace("'", ""),
        ))
    filt_parts = [
        ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "%dx%d" % (dec_w, dec_h),
        "-r", "%.3f" % local_fps,
        "-i", "-",
    ]
    if req_dur is not None:
        filt_parts += ["-t", "%.3f" % req_dur]
    filt_parts += ["-filter_threads", "1", "-vf", ",".join(vf_parts), "-pix_fmt", "nv12", "-f", "rawvideo", "-"]
    filt = " ".join(shlex.quote(x) for x in filt_parts)

    kbps = hw_export_bitrate_kbps(ow, oh, fps, codec=codec, quality=quality, max_kbps=max_kbps)
    c = normalize_video_codec(codec)
    enc = _vpu_enc_cmd(c, ow, oh, int(fps), kbps * 1000, max(15, int(fps)), pr)
    raw_fmt = "hevc" if c == "h265" else "h264"
    mux_parts = [
        ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-probesize", "262144", "-analyzeduration", "50000",
        "-r", str(int(fps)), "-f", raw_fmt, "-i", "-", "-map", "0:v:0", "-c:v", "copy",
    ]
    if c == "h265":
        mux_parts += ["-tag:v", "hvc1"]
    mux_parts += list(BT709_COLOR_ARGS) + ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", "-f", "mp4", "-y", str(out_path)]
    mux = " ".join(shlex.quote(x) for x in mux_parts)
    script = "unset LD_PRELOAD LD_LIBRARY_PATH; echo 800 > /proc/self/oom_score_adj 2>/dev/null; (%s | %s | %s | %s | %s)" % (
        demux, dec, filt, enc, mux
    )
    return ["sh", "-c", script]


def build_export_multicam_hw_cmd(cam_items, tmpdir, out_path, cells, positions, ow, oh, fps,
                                 ass_path, font_dir, codec, quality, ffmpeg_bin, ffprobe_bin,
                                 open_media_fn=None, probe=None, max_hw_dec=4, max_kbps=None):
    """Build direct single-pass multi-camera (2-6 cam) VPU-accelerated xstack + HW encode pipeline.

    cam_items: list of (fp, inp, ss, seg_dur) for each camera (single-segment per camera).
    - For 2-4 cameras: 100% pure VPU HW decode (with hardware 1/2 downscale) + single-pass xstack + VPU HW encode.
    - For 5-6 cameras: heterogeneous decode capped at `max_hw_dec` (default 4) VPU HW decoders
      (prioritizing HEVC, highest-resolution, and front/back streams) + 1-2 A76 SW decoders fed
      directly into the same single-pass xstack + VPU HW encode, avoiding single-VSP saturation
      while eliminating double-compression and cutting export temperature by >10C.
    Returns cmd list or None if HW cannot handle this configuration.
    """
    n = len(cam_items)
    if n < 2 or n > 6:
        return None
    pr = probe if probe is not None else probe_vpu_status(auto_load=True)
    if not pr["hw_available"] or not _can_hw_encode_size(ow, oh):
        return None

    hw_budget = max(0, min(n, int(max_hw_dec)))
    strict_all_hw = (n <= hw_budget)

    probed_meta = []
    for i, (fp, inp, ss, seg_dur) in enumerate(cam_items):
        si = probe_video_stream(inp, ffprobe_bin, fp=fp, open_media_fn=open_media_fn)
        ss_v = max(0.0, float(ss or 0.0))
        req_dur = float(seg_dur) if (seg_dur and float(seg_dur) > 0.05) else None
        cw, ch = cells[i]
        can_hw = _can_hw_decode_stream(si)
        if strict_all_hw and not can_hw:
            return None
        bname = (getattr(fp, "name", "") or os.path.basename(str(fp or inp))).lower()
        is_hevc = 1 if (si and si.get("codec") == "hevc") else 0
        px = (int(si.get("width") or 0) * int(si.get("height") or 0)) if si else 0
        is_primary = 1 if ("-front." in bname or "-back." in bname) else 0
        probed_meta.append({
            "idx": i, "fp": fp, "inp": inp, "ss": ss_v, "req_dur": req_dur,
            "cw": cw, "ch": ch, "si": si, "can_hw": can_hw,
            "rank": (is_hevc, px, is_primary, -i),
        })

    hw_plans = {}
    if strict_all_hw:
        for item in probed_meta:
            plan = _plan_hw_window_detail(
                item["fp"], item["ss"], item["req_dur"],
                fallback_fps=item["si"]["fps"], open_media_fn=open_media_fn, tail_pad=1.0,
            )
            if plan is None:
                return None
            hw_plans[item["idx"]] = plan
    else:
        candidates = sorted((m for m in probed_meta if m["can_hw"]), key=lambda m: m["rank"], reverse=True)
        for item in candidates:
            if len(hw_plans) >= hw_budget:
                break
            plan = _plan_hw_window_detail(
                item["fp"], item["ss"], item["req_dur"],
                fallback_fps=item["si"]["fps"], open_media_fn=open_media_fn, tail_pad=1.0,
            )
            if plan is not None:
                hw_plans[item["idx"]] = plan
        if hw_budget > 0 and not hw_plans:
            return None

    # Build POSIX shell script: FIFOs for HW-decoded cameras + direct FFmpeg inputs for SW-decoded cameras
    done_flag = os.path.join(tmpdir, "hw_done")
    err_flag = os.path.join(tmpdir, "hw_err")
    lines = [
        "unset LD_PRELOAD LD_LIBRARY_PATH",
        "echo 800 > /proc/self/oom_score_adj 2>/dev/null",
        "PIDS=''",
        "DONE_F=%s" % shlex.quote(done_flag),
        "ERR_F=%s" % shlex.quote(err_flag),
        'rm -f "$DONE_F" "$ERR_F"',
        "cleanup() { for p in $PIDS; do kill $p 2>/dev/null || true; done; }",
        "trap cleanup EXIT INT TERM",
    ]
    ff_inputs = []
    fc_parts = []
    for item in probed_meta:
        i = item["idx"]
        inp = item["inp"]
        ss_v = item["ss"]
        req_dur = item["req_dur"]
        cw, ch = item["cw"], item["ch"]
        if i in hw_plans:
            si = item["si"]
            plan = hw_plans[i]
            scale_wh = can_hw_half_scale(si["width"], si["height"], cw, ch)
            dec_w, dec_h = scale_wh if scale_wh else (si["width"], si["height"])
            fifo = os.path.join(tmpdir, "hwc%d.fifo" % i)
            lines.append("rm -f %s && mkfifo %s" % (shlex.quote(fifo), shlex.quote(fifo)))
            seek_arg = plan["seek_arg"]
            local_fps = plan["local_fps"]
            demux_dur = plan["demux_dur"] if req_dur is not None else None
            demux = _annexb_demux_cmd(ffmpeg_bin, inp, si["codec"], ss=seek_arg, dur=demux_dur)
            dec = _vpu_dec_cmd(si["codec"], si["width"], si["height"], scale_wh, pr)
            lines.append("(%s | %s > %s || { [ -f \"$DONE_F\" ] || echo %d >> \"$ERR_F\"; }) &" % (demux, dec, shlex.quote(fifo), i))
            lines.append('PIDS="$PIDS $!"')

            ff_inputs += [
                "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "%dx%d" % (dec_w, dec_h),
                "-r", "%.3f" % local_fps, "-i", fifo,
            ]

            chain = _hw_raw_filter_prefix(plan, always_reset_pts=(req_dur is not None))
            if req_dur is not None:
                chain.append("trim=duration=%.3f" % req_dur)
            if (dec_w, dec_h) != (cw, ch):
                chain.append("scale=%d:%d:force_original_aspect_ratio=increase:flags=area,crop=%d:%d" % (cw, ch, cw, ch))
            chain.append("setsar=1")
            chain.append("fps=%d" % int(fps))
            fc_parts.append("[%d:v]%s[v%d]" % (i, ",".join(chain), i))
        else:
            # Heterogeneous A76 SW decode slot for 5-6 cam export (avoids single-VSP saturation)
            ff_inputs += ["-threads", "2"]
            if ss_v > 0.005:
                ff_inputs += ["-ss", "%.3f" % ss_v]
            if req_dur is not None:
                ff_inputs += ["-t", "%.3f" % req_dur]
            ff_inputs += ["-i", str(inp)]

            chain = ["setpts=PTS-STARTPTS"]
            if req_dur is not None:
                chain.append("trim=duration=%.3f" % req_dur)
            chain.append("scale=%d:%d:force_original_aspect_ratio=increase:flags=area,crop=%d:%d" % (cw, ch, cw, ch))
            chain.append("setsar=1")
            chain.append("fps=%d" % int(fps))
            fc_parts.append("[%d:v]%s[v%d]" % (i, ",".join(chain), i))

    layout = "|".join("%d_%d" % (positions[i][0], positions[i][1]) for i in range(n))
    fc_parts.append("".join("[v%d]" % i for i in range(n)) + "xstack=inputs=%d:layout=%s:fill=black[vg]" % (n, layout))
    last = "[vg]"
    if ass_path:
        sub = "subtitles='%s':fontsdir='%s'" % (
            ass_path.replace(":", "\\:").replace("'", ""),
            (font_dir or "").replace("'", ""),
        )
        fc_parts.append("%s%s[vout]" % (last, sub))
        last = "[vout]"

    filt_threads = "2" if n >= 5 else "1"
    stack_cmd = " ".join(shlex.quote(x) for x in (
        [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-filter_threads", filt_threads]
        + ff_inputs
        + ["-filter_complex", ";".join(fc_parts), "-map", last, "-an", "-pix_fmt", "nv12", "-f", "rawvideo", "-"]
    ))
    kbps = hw_export_bitrate_kbps(ow, oh, fps, codec=codec, quality=quality, max_kbps=max_kbps)
    c = normalize_video_codec(codec)
    enc_cmd = _vpu_enc_cmd(c, ow, oh, int(fps), kbps * 1000, max(15, int(fps)), pr)
    raw_fmt = "hevc" if c == "h265" else "h264"
    mux_parts = [
        ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-probesize", "262144", "-analyzeduration", "50000",
        "-r", str(int(fps)), "-f", raw_fmt, "-i", "-", "-map", "0:v:0", "-c:v", "copy",
    ]
    if c == "h265":
        mux_parts += ["-tag:v", "hvc1"]
    mux_parts += list(BT709_COLOR_ARGS) + ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", "-f", "mp4", "-y", str(out_path)]
    mux_cmd = " ".join(shlex.quote(x) for x in mux_parts)

    lines.append("%s | %s | %s" % (stack_cmd, enc_cmd, mux_cmd))
    lines.append("RC=$?")
    lines.append(': > "$DONE_F"')
    lines.append("cleanup")
    lines.append("wait 2>/dev/null || true")
    lines.append('if [ "$RC" -eq 0 ] && [ -s "$ERR_F" ]; then RC=1; fi')
    lines.append("exit $RC")
    return ["sh", "-c", "\n".join(lines)]


def build_export_multiseg_hw_enc_cmd(cam_segs, out_path, cells, positions, ow, oh, fps,
                                     ass_path, font_dir, codec, quality, ffmpeg_bin,
                                     ffmpeg_input_fn, probe=None, max_kbps=None):
    """Build single-pass multi-segment (cross-minute, 1-6 cam) concat/xstack + VPU HW encode pipeline.

    Eliminates the slow 2-pass CPU libx265/libx264 intermediate-file fallback whenever a trim range
    spans two or more 1-minute Tesla clips (e.g. default 30s around-trigger export / Feishu push).
    Returns cmd list or None if VPU HW encode is unavailable for this output size.
    """
    n = len(cam_segs) if cam_segs else 0
    if n < 1 or n > 6 or not all(segs for segs in cam_segs):
        return None
    pr = probe if probe is not None else probe_vpu_status(auto_load=True)
    if not pr["hw_available"] or not _can_hw_encode_size(ow, oh):
        return None
    if n >= 2 and (len(cells) < n or len(positions) < n):
        return None

    fps_i = max(10, int(fps or 24))
    ff_inputs = []
    fc_parts = []
    in_idx = 0
    for i, segs in enumerate(cam_segs):
        if n == 1:
            vf_scale = "scale=%d:%d:flags=area,setsar=1" % (ow, oh)
        else:
            cw, ch = cells[i]
            vf_scale = (
                "scale=%d:%d:force_original_aspect_ratio=increase:flags=area,"
                "crop=%d:%d,setsar=1" % (cw, ch, cw, ch)
            )
        seg_pads = []
        for j, (fp, ss, seg_dur) in enumerate(segs):
            ff_inputs += ["-threads", "2"]
            if ss > 0.02:
                ff_inputs += ["-ss", "%.3f" % ss]
            if seg_dur > 0.05:
                ff_inputs += ["-t", "%.3f" % seg_dur]
            ff_inputs += ["-i", str(ffmpeg_input_fn(fp))]
            chain = [vf_scale, "fps=%d:start_time=0" % fps_i]
            if seg_dur > 0.05:
                chain.append("trim=start=0:duration=%.3f" % seg_dur)
            chain.append("setpts=PTS-STARTPTS")
            pad = "[v%d]" % i if len(segs) == 1 else "[c%ds%d]" % (i, j)
            fc_parts.append("[%d:v]%s%s" % (in_idx, ",".join(chain), pad))
            seg_pads.append(pad)
            in_idx += 1
        if len(segs) > 1:
            fc_parts.append("".join(seg_pads) + "concat=n=%d:v=1:a=0[v%d]" % (len(segs), i))

    if n == 1:
        last = "[v0]"
    else:
        layout = "|".join("%d_%d" % (positions[i][0], positions[i][1]) for i in range(n))
        fc_parts.append("".join("[v%d]" % i for i in range(n)) +
                        "xstack=inputs=%d:layout=%s:fill=black[vg]" % (n, layout))
        last = "[vg]"
    if ass_path:
        sub = "subtitles='%s':fontsdir='%s'" % (
            ass_path.replace(":", "\\:").replace("'", ""),
            (font_dir or "").replace("'", ""),
        )
        fc_parts.append("%s%s[vout]" % (last, sub))
        last = "[vout]"

    filt_threads = "2" if (n >= 2 or ass_path) else "1"
    dec_cmd = " ".join(shlex.quote(x) for x in (
        [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-filter_threads", filt_threads]
        + ff_inputs
        + ["-filter_complex", ";".join(fc_parts), "-map", last, "-an", "-r", str(fps_i), "-pix_fmt", "nv12", "-f", "rawvideo", "-"]
    ))
    kbps = hw_export_bitrate_kbps(ow, oh, fps_i, codec=codec, quality=quality, max_kbps=max_kbps)
    c = normalize_video_codec(codec)
    enc_cmd = _vpu_enc_cmd(c, ow, oh, fps_i, kbps * 1000, max(15, fps_i), pr)
    raw_fmt = "hevc" if c == "h265" else "h264"
    mux_parts = [
        ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-probesize", "262144", "-analyzeduration", "50000",
        "-r", str(fps_i), "-f", raw_fmt, "-i", "-", "-map", "0:v:0", "-c:v", "copy",
    ]
    if c == "h265":
        mux_parts += ["-tag:v", "hvc1"]
    mux_parts += list(BT709_COLOR_ARGS) + ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", "-f", "mp4", "-y", str(out_path)]
    mux_cmd = " ".join(shlex.quote(x) for x in mux_parts)

    script = "unset LD_PRELOAD LD_LIBRARY_PATH; echo 800 > /proc/self/oom_score_adj 2>/dev/null; (%s | %s | %s)" % (
        dec_cmd, enc_cmd, mux_cmd
    )
    return ["sh", "-c", script]
