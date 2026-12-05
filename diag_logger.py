"""Zero-overhead diagnostic recorder, forced privacy redactor, and .tar.gz bundle builder.

Design principles:
- Normal operation (level=INFO): zero flash wear during playback/idle; only keeps an in-memory
  ring buffer plus a tiny low-frequency persistent blackbox.log for ERROR/boot/crash/OTA/resize.
- Detailed recording (level=DEBUG): hot-toggled with zero restart, captures before/after snapshots
  and rich in-memory + tmpfs trace, auto-stops after 30 minutes (retaining the packed bundle),
  and produces a privacy-redacted sentrypod-diag-YYYYMMDD-HHMMSS.tar.gz ready for auto or manual
  <a download> retrieval (iOS Safari / in-car browser safe).
- Standalone CLI fallback: `python3 -B /opt/tesla-sentry/diag_logger.py -o /tmp/diag.tar.gz`.
"""
import argparse
from collections import deque
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback

MAX_RECORD_SEC = 1800  # 30 minutes hard auto-stop cap
INFO_RING_MAX = 600
DEBUG_RING_MAX = 8000
DEBUG_MAX_BYTES = 4 * 1024 * 1024  # 4 MiB RAM cap for debug session
BLACKBOX_MAX_BYTES = 128 * 1024    # 128 KiB x 2 persistent blackbox cap
LOG_TAIL_MAX_BYTES = 256 * 1024    # Per-log cap inside diagnostic bundle
CLIENT_EVENTS_MAX = 400
CLIENT_PAYLOAD_MAX_BYTES = 256 * 1024

_LOCK = threading.RLock()
_SPOOL_LOCK = threading.Lock()
_BOOT_MONO = time.monotonic()
_BOOT_WALL = time.time()

_INFO_RING = deque(maxlen=INFO_RING_MAX)
_DEBUG_RING = deque()
_DEBUG_BYTES = 0

_REC_STATE = {
    "active": False,
    "session_id": "",
    "started_wall": 0.0,
    "started_mono": 0.0,
    "max_sec": MAX_RECORD_SEC,
    "note": "",
    "before_snapshot": None,
    "before_counters": None,
    "timer": None,
}

_LATEST_BUNDLE = None  # dict with id, filename, path, size, created_at, created_ts, duration_sec, auto_stopped, mode, note

_COUNTERS = {
    "http_4xx": 0,
    "http_5xx": 0,
    "http_slow": 0,
    "preview_hw_ok": 0,
    "preview_hw_fail": 0,
    "preview_sw_ok": 0,
    "preview_sw_fail": 0,
    "preview_fallback_sw": 0,
    "preview_cache_hit": 0,
    "export_ok": 0,
    "export_fail": 0,
    "notify_ok": 0,
    "notify_fail": 0,
    "ota_check": 0,
    "ota_apply": 0,
    "ota_fail": 0,
    "errors": 0,
    "warnings": 0,
}

_LEVEL_RANK = {"DEBUG": 10, "INFO": 20, "WARN": 30, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_BLACKBOX_DOMAINS_EVENTS = frozenset((
    ("boot", "viewer_start"),
    ("boot", "startup_self_heal"),
    ("storage", "resize_start"),
    ("storage", "resize_done"),
    ("storage", "resize_fail"),
    ("storage", "format_start"),
    ("storage", "format_done"),
    ("storage", "format_fail"),
    ("ota", "apply_start"),
    ("ota", "apply_done"),
    ("ota", "apply_fail"),
    ("ota", "rollback"),
    ("vpu", "init_fail"),
    ("usb", "rebind"),
    ("diag", "uncaught_exception"),
))

# ---------------- Forced Privacy Redaction ----------------

_SECRET_KEY_SUBSTRINGS = (
    "secret", "token", "password", "passwd", "pwd", "cookie", "authorization",
    "auth_hash", "apikey", "api_key", "bark_key", "bark_url", "webhook",
    "private_key", "privkey", "preshared", "session_token", "session_key", "tsf_sid",
    "passphrase", "psk", "wifi_pass", "ssid", "app_secret", "pushplus",
    "receive_id", "open_id", "chat_id", "user_id",
)
_LOCATION_KEY_EXACT = frozenset((
    "lat", "lon", "lng", "latitude", "longitude", "est_lat", "est_lon",
    "street", "city", "vin", "plate", "license_plate",
))

_RE_AUTH_HEADER = re.compile(r"(?i)\b(authorization|cookie|set-cookie)\s*[:=]\s*([^\r\n]+)")
_RE_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/=]{8,}")
_RE_QUERY_SECRET = re.compile(r"(?i)([?&](?:token|key|secret|password|passwd|pwd|auth|session|sig|bark_key)=)([^&\s\"'#]+)")
_RE_URL_CRED = re.compile(r"(https?://)([^:@/\s]+):([^@/\s]+)@")
_RE_FEISHU_HOOK = re.compile(r"(https?://[^/\s]+/open-apis/bot/v2/hook/)([A-Za-z0-9_\-]{8,})")
_RE_FEISHU_APP = re.compile(r"\b(cli_[A-Za-z0-9]{10,})\b")
_RE_BARK_URL = re.compile(r"(https?://api\.day\.app/)([^/\s\"'?]+)")
_RE_PEM_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.S)
_RE_CONF_SECRET = re.compile(
    r"(?im)^(\s*(?:TSF_)?[A-Z0-9_]*(?:PASS|PASSWORD|SECRET|TOKEN|KEY|COOKIE|WEBHOOK|BARK|PSK)[A-Z0-9_]*\s*=\s*)(.+)$"
)

_KERNEL_RELEVANT_RE = re.compile(
    r"(?i)\b(?:usb|udc|gadget|mass_storage|f_mass_storage|dwc[23]|musb|xhci|ehci|"
    r"mmc\d*|mmcblk|sd[a-z]\d*|blk|loop\d*|ext4|exfat|fat|vpu|ion|sprd[-_]vpu|sprd[-_]ion|"
    r"oom|out of memory|killed process|thermal|throttl|hung_task|soft lockup|"
    r"segfault|kernel panic|oops|call trace|voltage|under-voltage|watchdog|reboot|reset)\b"
)


def _redact_marker(val):
    s = str(val)
    if not s:
        return ""
    h = hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:4]
    return "***REDACTED(len=%d,sha=%s)***" % (len(s), h)


def _redact_url_preserve_host(val):
    s = str(val or "").strip()
    if not s:
        return ""
    m = re.match(r"^(https?://[^/\s?#]+)(.*)$", s)
    if m and m.group(2):
        return m.group(1) + "/" + _redact_marker(m.group(2))
    return _redact_marker(s)


def redact_text(text):
    """Scrub credentials, tokens, cookies, webhooks, and private keys from free-form text."""
    if not text:
        return ""
    s = str(text)
    s = _RE_PEM_BLOCK.sub("***REDACTED_PRIVATE_KEY***", s)
    s = _RE_URL_CRED.sub(lambda m: m.group(1) + m.group(2) + ":" + _redact_marker(m.group(3)) + "@", s)
    s = _RE_FEISHU_HOOK.sub(lambda m: m.group(1) + _redact_marker(m.group(2)), s)
    s = _RE_BARK_URL.sub(lambda m: m.group(1) + _redact_marker(m.group(2)), s)
    s = _RE_FEISHU_APP.sub(lambda m: _redact_marker(m.group(1)), s)
    s = _RE_AUTH_HEADER.sub(lambda m: m.group(1) + ": " + _redact_marker(m.group(2).strip()), s)
    s = _RE_BEARER.sub(lambda m: m.group(1) + " " + _redact_marker(m.group(0)), s)
    s = _RE_QUERY_SECRET.sub(lambda m: m.group(1) + _redact_marker(m.group(2)), s)
    s = _RE_CONF_SECRET.sub(lambda m: m.group(1) + _redact_marker(m.group(2).strip().strip('"').strip("'")), s)
    return s


def redact_obj(obj, parent_key=""):
    """Deep-redact sensitive fields in dicts/lists while keeping structure and empty-vs-set visibility."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            is_secret = any(sub in kl for sub in _SECRET_KEY_SUBSTRINGS)
            is_loc = kl in _LOCATION_KEY_EXACT
            if is_secret or is_loc:
                if isinstance(v, (dict, list)):
                    out[k] = redact_obj(v, parent_key=kl)
                elif v is None or v == "":
                    out[k] = v
                elif isinstance(v, bool):
                    out[k] = v
                elif "url" in kl or "webhook" in kl or (isinstance(v, str) and v.startswith(("http://", "https://"))):
                    out[k] = _redact_url_preserve_host(v)
                else:
                    out[k] = _redact_marker(v)
            else:
                out[k] = redact_obj(v, parent_key=kl)
        return out
    if isinstance(obj, list):
        return [redact_obj(x, parent_key=parent_key) for x in obj]
    if isinstance(obj, str):
        if any(sub in parent_key for sub in _SECRET_KEY_SUBSTRINGS):
            return _redact_url_preserve_host(obj) if obj.startswith(("http://", "https://")) else _redact_marker(obj)
        return redact_text(obj)
    return obj


# ---------------- Paths & Helpers ----------------

def diag_tmp_dir():
    env_dir = os.environ.get("TSF_DIAG_TMP_DIR", "").strip()
    if env_dir:
        return env_dir
    if os.name == "posix" and os.path.isdir("/tmp"):
        return "/tmp/tsf-diag"
    return os.path.join(tempfile.gettempdir(), "tsf-diag")


def _ensure_dir(path):
    os.makedirs(path, exist_ok=True)
    return path


def _resolve_log_dir(host=None):
    env_dir = os.environ.get("TSF_LOG_DIR", "").strip()
    if env_dir:
        return env_dir
    if host is not None:
        live_log = getattr(host, "LIVE_LOG", "")
        if live_log:
            d = os.path.dirname(str(live_log))
            if d:
                return d
        internal = getattr(host, "INTERNAL_DATA", "")
        if internal:
            return os.path.join(str(internal), "logs")
    return os.path.join(diag_tmp_dir(), "logs")


def _blackbox_path(host=None):
    return os.path.join(_resolve_log_dir(host), "blackbox.log")


def _session_meta_path():
    return os.path.join(diag_tmp_dir(), "session.json")


def _latest_meta_path():
    return os.path.join(diag_tmp_dir(), "latest.json")


def _append_rotated(path, line, max_bytes=BLACKBOX_MAX_BYTES):
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.isfile(path) and os.path.getsize(path) >= max_bytes:
            bak = path + ".1"
            try:
                os.replace(path, bak)
            except OSError:
                pass
        with open(path, "a", encoding="utf-8", errors="replace") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _format_kv(kv):
    if not kv:
        return ""
    parts = []
    for k, v in kv.items():
        if v is None:
            continue
        kl = str(k).lower()
        if any(sub in kl for sub in _SECRET_KEY_SUBSTRINGS) or kl in _LOCATION_KEY_EXACT:
            val_s = _redact_marker(v) if str(v) else ""
        else:
            val_s = redact_text(str(v))
        val_s = val_s.replace("\r", " ").replace("\n", "\\n")
        if len(val_s) > 320:
            val_s = val_s[:317] + "..."
        if any(ch in val_s for ch in (" ", "\t", '"')):
            val_s = json.dumps(val_s, ensure_ascii=False)
        parts.append("%s=%s" % (k, val_s))
    return " ".join(parts)


# ---------------- Public Fast-Path Logging API ----------------

def is_recording():
    """Fast check whether detailed DEBUG recording is currently active."""
    return bool(_REC_STATE["active"])


def current_level():
    return "DEBUG" if _REC_STATE["active"] else "INFO"


def incr(name, delta=1):
    with _LOCK:
        _COUNTERS[name] = _COUNTERS.get(name, 0) + delta


def log_event(host, level, domain, event, msg="", **kv):
    """Structured event logger. Fast-returns when level=DEBUG and not recording."""
    lvl = str(level or "INFO").upper()
    if lvl == "WARNING":
        lvl = "WARN"
    if lvl == "DEBUG" and not _REC_STATE["active"]:
        return
    now = time.time()
    ts_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + (".%03d" % int((now % 1) * 1000))
    clean_msg = redact_text(str(msg or "")).replace("\r", " ").replace("\n", "\\n")
    if len(clean_msg) > 500:
        clean_msg = clean_msg[:497] + "..."
    kv_str = _format_kv(kv)
    line = "[%s] %-5s [%s:%s]%s%s" % (
        ts_str, lvl, domain, event,
        (" " + clean_msg) if clean_msg else "",
        (" " + kv_str) if kv_str else "",
    )
    global _DEBUG_BYTES
    write_blackbox = (lvl in ("ERROR", "CRITICAL")) or ((domain, event) in _BLACKBOX_DOMAINS_EVENTS)
    spool_debug = False
    with _LOCK:
        if lvl in ("ERROR", "CRITICAL"):
            _COUNTERS["errors"] = _COUNTERS.get("errors", 0) + 1
        elif lvl == "WARN":
            _COUNTERS["warnings"] = _COUNTERS.get("warnings", 0) + 1
        if lvl != "DEBUG":
            _INFO_RING.append(line)
        if _REC_STATE["active"]:
            spool_debug = True
            bsize = len(line.encode("utf-8", "replace")) + 1
            _DEBUG_RING.append((bsize, line))
            _DEBUG_BYTES += bsize
            while (len(_DEBUG_RING) > DEBUG_RING_MAX or _DEBUG_BYTES > DEBUG_MAX_BYTES) and _DEBUG_RING:
                old_sz, _ = _DEBUG_RING.popleft()
                _DEBUG_BYTES -= old_sz
    if spool_debug:
        _append_session_trace(line)
    if write_blackbox:
        _append_rotated(_blackbox_path(host), line)


def log_exception(host, domain, event, exc=None, msg="", **kv):
    """Record an exception with concise traceback into ring + persistent blackbox."""
    tb_txt = ""
    if exc is not None:
        tb_txt = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    else:
        tb_txt = traceback.format_exc()
    tb_lines = [ln.rstrip() for ln in tb_txt.splitlines() if ln.strip()][-10:]
    summary = "%s: %s" % (type(exc).__name__, exc) if exc is not None else (tb_lines[-1] if tb_lines else "exception")
    full_msg = ("%s | %s" % (msg, summary)) if msg else summary
    log_event(host, "ERROR", domain, event, full_msg, tb=" | ".join(tb_lines[-4:]), **kv)


def log_http(host, method, raw_path, status, elapsed_ms, err=""):
    """Zero-overhead HTTP request observer.

    In INFO mode: only logs slow (>=3000ms), 5xx, or unexpected 4xx (excluding 401 auth gate).
    In DEBUG recording mode: logs every non-/api/diag/ request with timing & status.
    """
    st = int(status or 0)
    ms = int(round(elapsed_ms))
    if st >= 500:
        incr("http_5xx")
    elif st >= 400 and st != 401:
        incr("http_4xx")
    if ms >= 3000:
        incr("http_slow")

    path_only = raw_path.split("?", 1)[0] if raw_path else ""
    if path_only.startswith("/api/diag/"):
        return
    # Skip routine fast 200 OK 2-second system-status heartbeats so real user actions stand out clearly
    if path_only == "/api/system-status" and st == 200 and ms < 1000 and not err:
        return
    if st >= 500 or err:
        log_event(host, "ERROR", "http", "req_err", err or ("status=%d" % st),
                  method=method, path=redact_text(raw_path or ""), status=st, ms=ms)
    elif st >= 400 and st != 401:
        log_event(host, "WARN", "http", "req_4xx", method=method, path=redact_text(raw_path or ""), status=st, ms=ms)
    elif ms >= 3000:
        log_event(host, "WARN", "http", "req_slow", method=method, path=redact_text(raw_path or ""), status=st, ms=ms)
    elif _REC_STATE["active"]:
        log_event(host, "DEBUG", "http", "req", method=method, path=redact_text(raw_path or ""), status=st, ms=ms)


def read_stderr_tail(path, max_lines=15, max_bytes=2048):
    """Read tail of a temporary subprocess stderr capture file (safe & redacted)."""
    try:
        if not path or not os.path.isfile(path):
            return ""
        sz = os.path.getsize(path)
        with open(path, "rb") as f:
            if sz > max_bytes:
                f.seek(sz - max_bytes)
            raw = f.read(max_bytes)
        lines = [ln.strip() for ln in raw.decode("utf-8", "replace").splitlines() if ln.strip()]
        return redact_text(" | ".join(lines[-max_lines:]))
    except OSError:
        return ""


def install_excepthooks(host):
    """Install process-wide uncaught exception hooks that write to blackbox.log."""
    orig_sys = sys.excepthook

    def _sys_hook(exc_type, exc_val, exc_tb):
        try:
            tb_txt = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
            tail = " | ".join([ln.strip() for ln in tb_txt.splitlines() if ln.strip()][-6:])
            log_event(host, "CRITICAL", "diag", "uncaught_exception",
                      "%s: %s" % (getattr(exc_type, "__name__", exc_type), exc_val), tb=tail)
        except Exception:
            pass
        if callable(orig_sys):
            orig_sys(exc_type, exc_val, exc_tb)

    sys.excepthook = _sys_hook

    if hasattr(threading, "excepthook"):
        orig_th = threading.excepthook

        def _th_hook(args):
            try:
                tb_txt = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
                tail = " | ".join([ln.strip() for ln in tb_txt.splitlines() if ln.strip()][-6:])
                tname = getattr(args.thread, "name", "thread")
                log_event(host, "ERROR", "diag", "uncaught_exception",
                          "thread=%s %s: %s" % (tname, getattr(args.exc_type, "__name__", args.exc_type), args.exc_value),
                          tb=tail)
            except Exception:
                pass
            if callable(orig_th):
                orig_th(args)

        threading.excepthook = _th_hook


# ---------------- System Snapshot & Log Collectors ----------------

def _run_quick(cmd, timeout=3.0, max_bytes=512 * 1024):
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        out = r.stdout or b""
        if len(out) > max_bytes:
            out = out[-max_bytes:]
        return r.returncode, out.decode("utf-8", "replace")
    except Exception as ex:
        return -1, "[unavailable: %s]" % ex


def _read_text_tail(path, max_bytes=LOG_TAIL_MAX_BYTES):
    try:
        if not path or not os.path.isfile(path):
            return None
        sz = os.path.getsize(path)
        with open(path, "rb") as f:
            if sz > max_bytes:
                f.seek(sz - max_bytes)
                prefix = b"...[truncated earlier %d bytes]...\n" % (sz - max_bytes)
                raw = prefix + f.read(max_bytes)
            else:
                raw = f.read()
        return raw.decode("utf-8", "replace")
    except OSError as ex:
        return "[read error: %s]" % ex


def _read_proc_meminfo():
    out = {}
    try:
        with open("/proc/meminfo", encoding="ascii", errors="ignore") as f:
            for ln in f:
                if ":" not in ln:
                    continue
                k, v = ln.split(":", 1)
                if k in ("MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached", "Shmem", "SwapTotal", "SwapFree"):
                    out[k] = v.strip()
    except OSError:
        pass
    return out


def _read_thermal_zones():
    zones = {}
    base = "/sys/class/thermal"
    try:
        for name in sorted(os.listdir(base)):
            if not name.startswith("thermal_zone"):
                continue
            tp = os.path.join(base, name, "temp")
            ty = os.path.join(base, name, "type")
            try:
                val = int(open(tp, encoding="ascii").read().strip())
                tname = open(ty, encoding="ascii").read().strip() if os.path.isfile(ty) else name
                zones["%s(%s)" % (name, tname)] = round(val / 1000.0 if val > 1000 else float(val), 1)
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return zones


def _read_disk_usage(paths):
    out = {}
    seen = set()
    for p in paths:
        if not p or p in seen:
            continue
        seen.add(p)
        try:
            if not os.path.exists(p):
                continue
            if hasattr(os, "statvfs"):
                st = os.statvfs(p)
                total = st.f_blocks * st.f_frsize
                avail = st.f_bavail * st.f_frsize
                used = max(0, total - st.f_bfree * st.f_frsize)
            else:
                du = shutil.disk_usage(p)
                total, used, avail = du.total, du.used, du.free
            out[p] = {
                "total_mb": round(total / (1024 * 1024), 1),
                "used_mb": round(used / (1024 * 1024), 1),
                "avail_mb": round(avail / (1024 * 1024), 1),
                "used_pct": round((used * 100.0 / total), 1) if total else 0.0,
            }
        except OSError:
            continue
    return out


def _collect_processes():
    procs = []
    if not os.path.isdir("/proc"):
        return procs
    interesting = ("python", "ffmpeg", "vpu", "tesla", "sentry", "tsf", "dropbear", "crond", "logd", "procd")
    try:
        for pid in sorted(os.listdir("/proc"), key=lambda x: int(x) if x.isdigit() else 0):
            if not pid.isdigit():
                continue
            try:
                cmdline = open("/proc/%s/cmdline" % pid, "rb").read().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
                comm = open("/proc/%s/comm" % pid, encoding="utf-8", errors="replace").read().strip()
                text = cmdline or comm
                low = text.lower()
                if any(k in low for k in interesting):
                    procs.append({"pid": int(pid), "comm": comm, "cmd": redact_text(text)[:220]})
            except OSError:
                continue
    except OSError:
        pass
    return procs


def _collect_udc_info(host=None):
    info = {"udc_list": {}, "gadget_lun_file": "", "usb_attached": None}
    if host is not None:
        info["usb_attached"] = getattr(host, "usb_attached", None)
    try:
        if os.path.isdir("/sys/class/udc"):
            for name in sorted(os.listdir("/sys/class/udc")):
                st_p = "/sys/class/udc/%s/state" % name
                try:
                    info["udc_list"][name] = open(st_p, encoding="ascii").read().strip()
                except OSError:
                    info["udc_list"][name] = "unknown"
    except OSError:
        pass
    gadget_dir = getattr(host, "GADGET_DIR", "/sys/kernel/config/usb_gadget/linux") if host is not None else "/sys/kernel/config/usb_gadget/linux"
    for rel in ("functions/mass_storage.0/lun.0/file", "functions/mass_storage.usb0/lun.0/file", "UDC"):
        p = os.path.join(gadget_dir, rel)
        try:
            if os.path.isfile(p):
                info[rel.replace("/", "_")] = open(p, encoding="utf-8", errors="replace").read().strip()
        except OSError:
            pass
    return info


def _collect_integrity(host=None):
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if host is not None:
        script_dir = getattr(host, "_SCRIPT_DIR", "")
        if not os.path.isdir(tsf_dir) and script_dir and os.path.isdir(script_dir):
            tsf_dir = script_dir
    files = [
        "sentry-viewer.py", "tesla-live-sync.py", "exfat_volume.py", "image_media.py",
        "storage_allocation.py", "storage_resize.py", "vpu_codec.py",
        "watermark_ass.py", "notify_service.py", "ota_updater.py",
        "export_worker.py", "preview_engine.py", "diag_logger.py",
        "static/index.html", "static/app.css", "static/app.js", "static/i18n.json",
        "static/hls.light.min.js", "static/brand-logo.png", "static/apple-touch-icon.png",
        "vpu/bin/vpu_transcode", "vpu/ko/vpu.ko",
    ]
    out = {"tsf_dir": tsf_dir, "files": {}}
    for rel in files:
        p = os.path.join(tsf_dir, rel)
        if os.path.isfile(p):
            try:
                raw = open(p, "rb").read()
                out["files"][rel] = {
                    "ok": True,
                    "bytes": len(raw),
                    "sha12": hashlib.sha256(raw).hexdigest()[:12],
                }
            except OSError as ex:
                out["files"][rel] = {"ok": False, "error": str(ex)}
        else:
            out["files"][rel] = {"ok": False}
    return out


def _preview_cache_stats(host=None):
    pdir = ""
    using_ram = None
    budget_bytes = None
    try:
        if host is not None and hasattr(host, "preview_cache_dir"):
            pdir = host.preview_cache_dir()
            using_ram = host._preview_using_ram(pdir)
            budget_bytes = host._preview_cache_budget_bytes(pdir)
    except Exception:
        pass
    if not pdir:
        pdir = "/tmp/tsf-preview-cache"
    count = 0
    total_bytes = 0
    try:
        if os.path.isdir(pdir):
            with os.scandir(pdir) as it:
                for ent in it:
                    try:
                        if ent.is_file(follow_symlinks=False):
                            count += 1
                            total_bytes += ent.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
    except OSError:
        pass
    return {
        "dir": pdir,
        "using_ram": using_ram,
        "budget_mb": round(budget_bytes / (1024 * 1024), 1) if budget_bytes else None,
        "files": count,
        "used_mb": round(total_bytes / (1024 * 1024), 2),
    }


def _collect_media_summary(host=None):
    """Privacy-safe per-category camera count & lens summary (no filenames, timestamps, or GPS)."""
    if host is None or not hasattr(host, "list_events"):
        return {}
    try:
        ev_map = host.list_events(durations=False, trips=False)
    except Exception:
        return {}
    if not isinstance(ev_map, dict):
        return {}
    summary = {}
    for cat in ("RecentClips", "DriveClips", "SentryClips", "SavedClips"):
        items = ev_map.get(cat) or []
        if not isinstance(items, list):
            continue
        cam_hist = {}
        sources = set()
        latest_cams = []
        for idx, ev in enumerate(items):
            if not isinstance(ev, dict):
                continue
            vids = ev.get("videos") or []
            cams = sorted({str(v.get("cam") or "") for v in vids if isinstance(v, dict) and v.get("cam")})
            key = str(len(cams))
            cam_hist[key] = cam_hist.get(key, 0) + 1
            for v in vids:
                if isinstance(v, dict) and v.get("source"):
                    sources.add(str(v["source"]))
            if idx == 0:
                latest_cams = cams
        summary[cat] = {
            "events": len(items),
            "cam_counts": cam_hist,
            "latest_cams": latest_cams,
            "sources": sorted(sources),
        }
    return summary


def collect_system_snapshot(host=None):
    """Collect a safe, fast, redacted system snapshot for diagnostics."""
    now = time.time()
    uptime_sys = None
    try:
        uptime_sys = round(float(open("/proc/uptime", encoding="ascii").read().split()[0]), 1)
    except (OSError, ValueError, IndexError):
        pass
    loadavg = ""
    try:
        loadavg = open("/proc/loadavg", encoding="ascii").read().strip()
    except OSError:
        pass

    app_ver = getattr(host, "APP_VERSION", "unknown") if host is not None else "cli"
    storage_mode = (getattr(host, "STORAGE_MODE", "") if host is not None else os.environ.get("TSF_STORAGE_MODE", "")) or "card"
    card_mnt = getattr(host, "CARD_MNT", "/mnt/mmc") if host is not None else os.environ.get("TSF_CARD_MNT", "/mnt/mmc")
    archive_dir = getattr(host, "ARCHIVE", "/archive") if host is not None else os.environ.get("TSF_ARCHIVE", "/archive")
    internal_data = getattr(host, "INTERNAL_DATA", "/opt/tesla-sentry/data") if host is not None else os.environ.get("TSF_INTERNAL_DATA", "/opt/tesla-sentry/data")
    img_path = getattr(host, "IMG", "") if host is not None else os.environ.get("TSF_IMG", "")

    vpu_info = {}
    try:
        vc = getattr(host, "vpu_codec", None) if host is not None else None
        if vc is not None and hasattr(vc, "probe_vpu_status"):
            vpu_info["probe"] = vc.probe_vpu_status()
        if host is not None and hasattr(host, "video_codec_prefs"):
            mode, codec = host.video_codec_prefs()
            vpu_info["prefs"] = {"mode": mode, "codec": codec}
        if host is not None and hasattr(host, "video_power_profile"):
            vpu_info["power_profile"] = host.video_power_profile()
    except Exception as ex:
        vpu_info["error"] = str(ex)

    ffmpeg_info = {}
    try:
        ff_bin = getattr(host, "FFMPEG_BIN", "/usr/bin/ffmpeg") if host is not None else "/usr/bin/ffmpeg"
        vc = getattr(host, "vpu_codec", None) if host is not None else None
        if vc is not None and hasattr(vc, "probe_ffmpeg_capabilities"):
            ffmpeg_info = vc.probe_ffmpeg_capabilities(ff_bin)
        else:
            rc_ff, out_ff = _run_quick([ff_bin, "-version"], timeout=2.0, max_bytes=4096)
            first_ln = out_ff.splitlines()[0].strip()[:200] if out_ff else ""
            ffmpeg_info = {"bin": ff_bin, "present": rc_ff == 0, "version_line": first_ln}
    except Exception as ex:
        ffmpeg_info = {"error": str(ex)}

    thermal_zones = _read_thermal_zones()
    thermal_state = {"zones": thermal_zones}
    if thermal_zones:
        thermal_state["max_c"] = max(thermal_zones.values())
    try:
        if host is not None:
            if hasattr(host, "_read_thermal_max"):
                thermal_state["max_c"] = host._read_thermal_max()
            if hasattr(host, "hw_thermal_tier"):
                thermal_state["hw_tier"] = host.hw_thermal_tier()
            if hasattr(host, "preview_cores"):
                thermal_state["sw_cores"] = host.preview_cores()
            if hasattr(host, "hybrid_burst_allowed"):
                thermal_state["hybrid_burst_allowed"] = host.hybrid_burst_allowed()
            if hasattr(host, "_little_cores"):
                thermal_state["little_cores"] = host._little_cores()
    except Exception as ex:
        thermal_state["error"] = str(ex)

    img_info = {"path": img_path, "exists": bool(img_path and os.path.isfile(img_path))}
    if img_info["exists"]:
        try:
            st = os.stat(img_path)
            img_info["size_gb"] = round(st.st_size / (1024 ** 3), 2)
            img_info["allocated_gb"] = round((getattr(st, "st_blocks", 0) * 512) / (1024 ** 3), 2)
            img_info["mtime"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))
        except OSError:
            pass
    if img_path:
        img_info["pending_resize_files"] = [
            sfx for sfx in (".resize-state", ".resize-new", ".resize-backup")
            if os.path.exists(img_path + sfx)
        ]

    mounts_filtered = []
    try:
        for ln in open("/proc/mounts", encoding="utf-8", errors="ignore"):
            if any(k in ln for k in ("/tmp", "/opt", "/mnt", "mmc", "loop", "configfs", "archive", "mu300")):
                mounts_filtered.append(redact_text(ln.strip()))
    except OSError:
        pass

    with _LOCK:
        counters_copy = dict(_COUNTERS)

    return {
        "captured_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "captured_ts": round(now, 3),
        "app_version": app_ver,
        "viewer_uptime_sec": round(time.monotonic() - _BOOT_MONO, 1),
        "system_uptime_sec": uptime_sys,
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "loadavg": loadavg,
        },
        "memory": _read_proc_meminfo(),
        "thermal": thermal_state,
        "vpu": vpu_info,
        "ffmpeg": ffmpeg_info,
        "preview_cache": _preview_cache_stats(host),
        "storage": {
            "mode": storage_mode,
            "card_ready": bool(host.storage_card_ready()) if (host is not None and hasattr(host, "storage_card_ready")) else None,
            "img": img_info,
            "disk_usage": _read_disk_usage(["/tmp", "/opt/tesla-sentry", internal_data, card_mnt, archive_dir]),
            "mounts": mounts_filtered,
        },
        "usb_gadget": _collect_udc_info(host),
        "media_summary": _collect_media_summary(host),
        "processes": _collect_processes(),
        "integrity": _collect_integrity(host),
        "counters": counters_copy,
    }


def _collect_redacted_configs(host=None):
    files = {}
    conf_file = getattr(host, "CONF_FILE", "/etc/tesla-sentry.conf") if host is not None else os.environ.get("TSF_CONF", "/etc/tesla-sentry.conf")
    settings_file = getattr(host, "SETTINGS_FILE", "/opt/tesla-sentry/settings.json") if host is not None else os.environ.get("TSF_SETTINGS", "/opt/tesla-sentry/settings.json")
    notify_file = getattr(host, "NOTIFY_CONF", "/opt/tesla-sentry/notify.json") if host is not None else os.environ.get("TSF_NOTIFY_CONF", "/opt/tesla-sentry/notify.json")
    ota_state = getattr(host, "OTA_STATE", "/opt/tesla-sentry/ota-state.json") if host is not None else os.environ.get("TSF_OTA_STATE", "/opt/tesla-sentry/ota-state.json")
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    storage_file = os.environ.get("TSF_STORAGE_FILE", os.path.join(tsf_dir, "storage.json"))
    install_file = os.path.join(tsf_dir, "installation.json")

    if conf_file and os.path.isfile(conf_file):
        files["tesla-sentry.conf.txt"] = redact_text(_read_text_tail(conf_file, 64 * 1024) or "")

    for name, path in (
        ("settings.json", settings_file),
        ("notify.json", notify_file),
        ("storage.json", storage_file),
        ("installation.json", install_file),
        ("ota-state.json", ota_state),
    ):
        if path and os.path.isfile(path):
            raw = _read_text_tail(path, 128 * 1024)
            if raw is not None:
                try:
                    parsed = json.loads(raw)
                    files[name] = json.dumps(redact_obj(parsed), ensure_ascii=False, indent=2) + "\n"
                except ValueError:
                    files[name] = redact_text(raw)

    # Auth metadata only — NEVER password or hash!
    auth_meta = {
        "auth_on": getattr(host, "AUTH_ON", None) if host is not None else None,
        "auth_file_exists": bool(host is not None and getattr(host, "AUTH_FILE", "") and os.path.isfile(getattr(host, "AUTH_FILE", ""))),
    }
    files["auth-meta.json"] = json.dumps(auth_meta, ensure_ascii=False, indent=2) + "\n"

    # Crontab filtered to SentryPod entries
    cron_p = "/etc/crontabs/root"
    if os.path.isfile(cron_p):
        lines = [redact_text(ln) for ln in (_read_text_tail(cron_p, 32 * 1024) or "").splitlines()
                 if any(k in ln.lower() for k in ("tsf", "tesla", "sentry", "wg-home"))]
        if lines:
            files["crontab.txt"] = "\n".join(lines) + "\n"
    return files


def _collect_app_logs(host=None):
    logs = {}
    with _LOCK:
        info_lines = list(_INFO_RING)
    logs["viewer-info-ring.log"] = "\n".join(info_lines) + ("\n" if info_lines else "")

    bb_path = _blackbox_path(host)
    for suf in ("", ".1"):
        p = bb_path + suf
        txt = _read_text_tail(p, BLACKBOX_MAX_BYTES)
        if txt:
            logs["blackbox.log" + suf] = redact_text(txt)

    # Persistent health.log (memory/load/ffmpeg per minute)
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    health_p = os.path.join(tsf_dir, "health.log")
    if os.path.isfile(health_p):
        htxt = _read_text_tail(health_p, 128 * 1024)
        if htxt:
            hlines = htxt.splitlines()[-500:]
            logs["health.log"] = "\n".join(hlines) + "\n"

    log_dir = _resolve_log_dir(host)
    live_log = getattr(host, "LIVE_LOG", os.path.join(log_dir, "tesla-live.log")) if host is not None else os.path.join(log_dir, "tesla-live.log")
    candidates = [
        ("tesla-live.log", live_log),
        ("tesla-live.log.1", live_log + ".1"),
        ("tesla-gadget.log", os.path.join(log_dir, "tesla-gadget.log")),
        ("tesla-sync.log", os.path.join(log_dir, "tesla-sync.log")),
    ]
    for name, p in candidates:
        txt = _read_text_tail(p, LOG_TAIL_MAX_BYTES)
        if txt:
            logs[name] = redact_text(txt)

    # Small F50 /tmp/mu300-*.log boot diagnostics if present
    mu_parts = []
    if os.path.isdir("/tmp"):
        for fn in sorted(os.listdir("/tmp")):
            if fn.startswith("mu300-") and fn.endswith(".log"):
                txt = _read_text_tail(os.path.join("/tmp", fn), 16 * 1024)
                if txt and txt.strip():
                    mu_parts.append("=== /tmp/%s ===\n%s" % (fn, redact_text(txt.strip())))
    if mu_parts:
        logs["mu300-boot.log"] = "\n\n".join(mu_parts) + "\n"
    return logs


def _collect_os_filtered_logs():
    out = {}
    if os.name != "posix":
        out["os-logs-note.txt"] = "Non-POSIX host (%s): logread/dmesg skipped.\n" % platform.system()
        return out

    if shutil.which("logread"):
        rc, txt = _run_quick(["logread"], timeout=4.0, max_bytes=1500 * 1024)
        if rc == 0 and txt:
            svc_lines = []
            kern_lines = []
            for ln in txt.splitlines():
                if " kern." in ln:
                    is_kerr = any(lvl in ln for lvl in (" kern.err ", " kern.crit ", " kern.alert ", " kern.emerg "))
                    if _KERNEL_RELEVANT_RE.search(ln) or (is_kerr and "sprd-wlan" not in ln):
                        kern_lines.append(redact_text(ln))
                else:
                    svc_lines.append(redact_text(ln))
            out["logread-services.log"] = "\n".join(svc_lines[-1500:]) + ("\n" if svc_lines else "")
            out["logread-kernel-relevant.log"] = "\n".join(kern_lines[-1500:]) + ("\n" if kern_lines else "")

    if shutil.which("dmesg"):
        rc, txt = _run_quick(["dmesg"], timeout=3.0, max_bytes=1024 * 1024)
        if rc == 0 and txt:
            rel = [redact_text(ln) for ln in txt.splitlines() if _KERNEL_RELEVANT_RE.search(ln)]
            out["dmesg-relevant.log"] = "\n".join(rel[-1000:]) + ("\n" if rel else "")
    return out


def _sanitize_client_payload(raw_client):
    if not isinstance(raw_client, dict):
        return {}
    safe = {}
    env = raw_client.get("env")
    if isinstance(env, dict):
        safe["env"] = redact_obj({
            k: env.get(k) for k in (
                "ua", "platform", "lang", "viewport", "screen", "dpr",
                "online", "connection", "tz", "client_ts", "theme", "ui_style",
                "quality", "view_mode", "page_url_path",
            ) if k in env
        })
    events = raw_client.get("events")
    if isinstance(events, list):
        trimmed = events[-CLIENT_EVENTS_MAX:]
        safe["events"] = [redact_obj(e) for e in trimmed if isinstance(e, (dict, str))]
    safe["dropped_events"] = int(raw_client.get("dropped_events") or 0)
    # Trim if oversized
    encoded = json.dumps(safe, ensure_ascii=False).encode("utf-8", "replace")
    if len(encoded) > CLIENT_PAYLOAD_MAX_BYTES and isinstance(safe.get("events"), list):
        safe["events"] = safe["events"][-100:]
        safe["truncated_for_size"] = True
    return safe


def _build_summary_md(meta, before_snap, after_snap, session_lines, client_data):
    snap = after_snap or before_snap or {}
    lines = [
        "# SentryPod 诊断报告摘要 (00-SUMMARY)",
        "",
        "- **生成时间**: %s" % meta.get("created_at", ""),
        "- **程序版本**: v%s" % snap.get("app_version", "unknown"),
        "- **采集方式**: %s" % meta.get("mode_label", meta.get("mode", "")),
        "- **录制时长**: %s 秒%s" % (
            meta.get("duration_sec", 0),
            "（满 30 分钟自动停止并保留）" if meta.get("auto_stopped") else "",
        ),
        "- **用户故障备注**: %s" % (redact_text(meta.get("note") or "") or "（未填写）"),
        "- **隐私脱敏**: 已自动隐藏全部密码、Cookie、推送密钥及位置字段，不含任何录像与图片。",
        "",
        "## 1. 设备运行概览",
        "- **平台 / 内核**: %s %s (%s) / Python %s" % (
            snap.get("platform", {}).get("system", "?"),
            snap.get("platform", {}).get("release", "?"),
            snap.get("platform", {}).get("machine", "?"),
            snap.get("platform", {}).get("python", "?"),
        ),
        "- **负载 / 运行时长**: load=`%s` | 系统运行 `%ss` | 查看器运行 `%ss`" % (
            snap.get("platform", {}).get("loadavg", "?"),
            snap.get("system_uptime_sec", "?"),
            snap.get("viewer_uptime_sec", "?"),
        ),
        "- **内存**: Available=`%s` / Total=`%s`" % (
            snap.get("memory", {}).get("MemAvailable", "?"),
            snap.get("memory", {}).get("MemTotal", "?"),
        ),
        "- **温度与调度**: max=`%s°C` | hw_tier=`%s` | sw_cores=`%s` | hybrid_burst=`%s`" % (
            snap.get("thermal", {}).get("max_c", "?"),
            snap.get("thermal", {}).get("hw_tier", "?"),
            snap.get("thermal", {}).get("sw_cores", "?"),
            snap.get("thermal", {}).get("hybrid_burst_allowed", "?"),
        ),
        "- **视频编解码 / VPU**: prefs=`%s` | profile=`%s` | probe=`%s`" % (
            snap.get("vpu", {}).get("prefs", {}),
            snap.get("vpu", {}).get("power_profile", "?"),
            snap.get("vpu", {}).get("probe", {}),
        ),
        "- **FFmpeg 环境**: version=`%s` | hls_segment_options=`%s` | hybrid_ok=`%s`" % (
            (snap.get("ffmpeg") or {}).get("version_line") or (snap.get("ffmpeg") or {}).get("version") or "?",
            (snap.get("ffmpeg") or {}).get("hls_segment_options", "?"),
            (snap.get("ffmpeg") or {}).get("hybrid_supported", "?"),
        ),
        "- **预览 RAM 缓存**: `%s` (using_ram=`%s`, used=`%s MB` / budget=`%s MB`, files=`%s`)" % (
            snap.get("preview_cache", {}).get("dir", "?"),
            snap.get("preview_cache", {}).get("using_ram", "?"),
            snap.get("preview_cache", {}).get("used_mb", "?"),
            snap.get("preview_cache", {}).get("budget_mb", "?"),
            snap.get("preview_cache", {}).get("files", "?"),
        ),
        "- **存储与 U 盘**: mode=`%s` | card_ready=`%s` | usb_attached=`%s` | udc=`%s`" % (
            snap.get("storage", {}).get("mode", "?"),
            snap.get("storage", {}).get("card_ready", "?"),
            snap.get("usb_gadget", {}).get("usb_attached", "?"),
            snap.get("usb_gadget", {}).get("udc_list", {}),
        ),
    ]

    # Disk usage summary
    du = snap.get("storage", {}).get("disk_usage") or {}
    if du:
        lines.append("- **磁盘占用**: " + " ; ".join(
            "%s=%s/%sMB(%s%%)" % (k, v.get("used_mb"), v.get("total_mb"), v.get("used_pct"))
            for k, v in du.items()
        ))

    # Media camera-count summary (privacy-safe: only counts & lens slots)
    msum = snap.get("media_summary") or {}
    if msum:
        mparts = []
        for cat in ("RecentClips", "DriveClips", "SentryClips", "SavedClips"):
            info = msum.get(cat)
            if not isinstance(info, dict):
                continue
            cnt = int(info.get("events") or 0)
            lc = info.get("latest_cams") or []
            hist = info.get("cam_counts") or {}
            srcs = "/".join(info.get("sources") or []) or "-"
            if cnt > 0:
                mparts.append("%s=%d(最新%d路:%s 分布:%s 源:%s)" % (
                    cat, cnt, len(lc), ",".join(lc) or "-",
                    ",".join("%s路x%d" % (k, v) for k, v in sorted(hist.items())), srcs,
                ))
            else:
                mparts.append("%s=0" % cat)
        if mparts:
            lines.append("- **录像镜头概览**: " + " | ".join(mparts))

    # Missing core files highlight
    integ = (snap.get("integrity") or {}).get("files") or {}
    missing = [k for k, v in integ.items() if not v.get("ok")]
    lines.append("- **核心文件完整性**: %s" % ("全部存在" if not missing else ("缺失: " + ", ".join(missing))))

    # Counters delta if before_snap exists
    lines.extend(["", "## 2. 计数统计"])
    after_c = snap.get("counters") or {}
    before_c = (before_snap or {}).get("counters") if before_snap else None
    if before_c:
        deltas = {k: after_c.get(k, 0) - before_c.get(k, 0) for k in after_c if after_c.get(k, 0) != before_c.get(k, 0)}
        lines.append("- **录制期间增量**: `%s`" % (json.dumps(deltas, ensure_ascii=False) if deltas else "{}"))
    lines.append("- **累计计数**: `%s`" % json.dumps(after_c, ensure_ascii=False))

    # Client browser summary
    if client_data:
        cenv = client_data.get("env") or {}
        cev = client_data.get("events") or []
        cerr = [e for e in cev if isinstance(e, dict) and str(e.get("lvl", "")).upper() in ("ERR", "ERROR", "WARN")]
        lines.extend([
            "",
            "## 3. 客户端浏览器概览",
            "- **UA**: `%s`" % cenv.get("ua", "?"),
            "- **视口 / DPR / 语言**: `%s` / `%s` / `%s`" % (
                cenv.get("viewport", "?"), cenv.get("dpr", "?"), cenv.get("lang", "?"),
            ),
            "- **前端事件总数**: %d 条（其中异常/告警 %d 条）" % (len(cev), len(cerr)),
        ])
        for e in cerr[-10:]:
            lines.append("  - `%s`" % json.dumps(e, ensure_ascii=False)[:240])

    # Highlight WARN/ERROR lines from session trace or info ring
    err_lines = [ln for ln in session_lines if (" ERROR " in ln or " CRIT" in ln or " WARN " in ln)]
    lines.extend(["", "## 4. 最近异常与告警（最多 25 条）"])
    if err_lines:
        for ln in err_lines[-25:]:
            lines.append("- `%s`" % ln[:320])
    else:
        lines.append("- 无记录到的异常或告警。")

    lines.append("")
    return "\n".join(lines)


def _tar_add_bytes(tf, arcname, data, mtime):
    if isinstance(data, str):
        data = data.encode("utf-8", "replace")
    ti = tarfile.TarInfo(name=arcname)
    ti.size = len(data)
    ti.mtime = int(mtime)
    ti.mode = 0o644
    tf.addfile(ti, io.BytesIO(data))


def _persist_latest_meta(bundle_info):
    try:
        tdir = _ensure_dir(diag_tmp_dir())
        p = os.path.join(tdir, "latest.json")
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(bundle_info, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except OSError:
        pass


def _load_latest_meta():
    global _LATEST_BUNDLE
    with _LOCK:
        if _LATEST_BUNDLE and os.path.isfile(_LATEST_BUNDLE.get("path", "")):
            return dict(_LATEST_BUNDLE)
        try:
            p = _latest_meta_path()
            if os.path.isfile(p):
                data = json.loads(open(p, encoding="utf-8").read())
                if isinstance(data, dict) and data.get("path") and os.path.isfile(data["path"]):
                    _LATEST_BUNDLE = data
                    return dict(data)
        except (OSError, ValueError):
            pass
        _LATEST_BUNDLE = None
        return None


def _bundle_public_view(info):
    if not info:
        return None
    return {
        "id": info["id"],
        "filename": info["filename"],
        "size": info["size"],
        "created_at": info["created_at"],
        "created_ts": info["created_ts"],
        "duration_sec": info.get("duration_sec", 0),
        "auto_stopped": bool(info.get("auto_stopped", False)),
        "mode": info.get("mode", "snapshot"),
        "note": info.get("note", ""),
        "download_url": "/api/diag/download?id=" + info["id"],
    }


def _cleanup_old_bundles(tdir, keep_path=""):
    try:
        for fn in os.listdir(tdir):
            if fn.startswith("sentrypod-diag-") and fn.endswith(".tar.gz"):
                full = os.path.join(tdir, fn)
                if full != keep_path:
                    try:
                        os.unlink(full)
                    except OSError:
                        pass
    except OSError:
        pass


def _build_bundle_file(host, mode, duration_sec, auto_stopped, note, before_snap, session_lines, client_raw=None, out_path=None):
    now = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    filename = "sentrypod-diag-%s.tar.gz" % stamp
    root_dir = "sentrypod-diag-%s" % stamp

    after_snap = collect_system_snapshot(host)
    client_data = _sanitize_client_payload(client_raw)
    configs = _collect_redacted_configs(host)
    app_logs = _collect_app_logs(host)
    os_logs = _collect_os_filtered_logs()

    mode_label = {
        "recording": "详细日志录制（DEBUG）",
        "timeout": "详细日志录制（满 30 分钟自动停止）",
        "snapshot": "即时诊断快照（INFO）",
        "cli": "SSH 命令行离线导出",
    }.get(mode, mode)

    meta = {
        "filename": filename,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "created_ts": int(now),
        "duration_sec": int(round(duration_sec)),
        "auto_stopped": bool(auto_stopped),
        "mode": mode,
        "mode_label": mode_label,
        "note": redact_text(str(note or "").strip())[:300],
    }

    summary_md = _build_summary_md(meta, before_snap, after_snap, session_lines, client_data)
    trace_body = "\n".join(session_lines) + ("\n" if session_lines else "")

    tdir = _ensure_dir(diag_tmp_dir()) if not out_path else os.path.dirname(os.path.abspath(out_path))
    if tdir:
        os.makedirs(tdir, exist_ok=True)
    target = out_path or os.path.join(tdir, filename)
    tmp_target = target + ".%d.tmp" % os.getpid()

    with tarfile.open(tmp_target, "w:gz", compresslevel=6) as tf:
        _tar_add_bytes(tf, root_dir + "/00-SUMMARY.md", summary_md, now)
        _tar_add_bytes(tf, root_dir + "/01-session-trace.log", trace_body, now)
        _tar_add_bytes(
            tf,
            root_dir + "/02-system-snapshot.json",
            json.dumps({"meta": meta, "before": before_snap, "after": after_snap}, ensure_ascii=False, indent=2) + "\n",
            now,
        )
        for name, content in sorted(configs.items()):
            _tar_add_bytes(tf, root_dir + "/03-config-redacted/" + name, content, now)
        for name, content in sorted(app_logs.items()):
            _tar_add_bytes(tf, root_dir + "/04-app-logs/" + name, content, now)
        for name, content in sorted(os_logs.items()):
            _tar_add_bytes(tf, root_dir + "/05-os-filtered/" + name, content, now)
        if client_data:
            _tar_add_bytes(
                tf,
                root_dir + "/06-client-browser.json",
                json.dumps(client_data, ensure_ascii=False, indent=2) + "\n",
                now,
            )

    os.replace(tmp_target, target)
    size = os.path.getsize(target)
    if not out_path:
        _cleanup_old_bundles(tdir, keep_path=target)

    bundle_info = {
        "id": secrets.token_hex(12),
        "filename": os.path.basename(target),
        "path": target,
        "size": size,
        "created_at": meta["created_at"],
        "created_ts": meta["created_ts"],
        "duration_sec": meta["duration_sec"],
        "auto_stopped": meta["auto_stopped"],
        "mode": meta["mode"],
        "note": meta["note"],
    }
    if not out_path:
        global _LATEST_BUNDLE
        with _LOCK:
            _LATEST_BUNDLE = bundle_info
        _persist_latest_meta(bundle_info)
    return bundle_info


# ---------------- Recording Session Control API ----------------

def _session_meta_path():
    return os.path.join(diag_tmp_dir(), "session.json")


def _session_trace_path():
    return os.path.join(diag_tmp_dir(), "session-trace.log")


def _append_session_trace(line):
    """Spool active DEBUG session lines into tmpfs so mid-recording restarts keep prior logs."""
    p = _session_trace_path()
    try:
        with _SPOOL_LOCK:
            _ensure_dir(os.path.dirname(p))
            try:
                if os.path.isfile(p) and os.path.getsize(p) >= DEBUG_MAX_BYTES:
                    with open(p, "rb") as rf:
                        rf.seek(-min(os.path.getsize(p), DEBUG_MAX_BYTES // 2), os.SEEK_END)
                        tail = rf.read()
                    nl = tail.find(b"\n")
                    if nl >= 0:
                        tail = tail[nl + 1:]
                    tmp = p + ".trim"
                    with open(tmp, "wb") as wf:
                        wf.write(tail)
                    os.replace(tmp, p)
            except OSError:
                pass
            with open(p, "a", encoding="utf-8", errors="replace", newline="\n") as f:
                f.write(line + "\n")
    except OSError:
        pass


def _clear_session_trace_file():
    p = _session_trace_path()
    try:
        with _SPOOL_LOCK:
            if os.path.isfile(p):
                os.unlink(p)
    except OSError:
        pass


def _load_session_trace_lines():
    p = _session_trace_path()
    lines = []
    total = 0
    try:
        with _SPOOL_LOCK:
            if not os.path.isfile(p):
                return []
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                raw_lines = [ln.rstrip("\r\n") for ln in f if ln.strip()]
        for ln in raw_lines[-DEBUG_RING_MAX:]:
            bsz = len(ln.encode("utf-8", "replace")) + 1
            lines.append((bsz, ln))
            total += bsz
        while total > DEBUG_MAX_BYTES and lines:
            old_sz, _ = lines.pop(0)
            total -= old_sz
    except OSError:
        return []
    return lines


def _save_session_meta():
    try:
        tdir = _ensure_dir(diag_tmp_dir())
        p = os.path.join(tdir, "session.json")
        if not _REC_STATE["active"]:
            if os.path.isfile(p):
                os.unlink(p)
            return
        payload = {
            "active": True,
            "session_id": _REC_STATE["session_id"],
            "started_wall": _REC_STATE["started_wall"],
            "max_sec": _REC_STATE["max_sec"],
            "note": _REC_STATE["note"],
        }
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, p)
    except OSError:
        pass


def restore_recording_if_active(host):
    """Resume an interrupted DEBUG recording session after a mid-recording viewer restart."""
    global _DEBUG_BYTES
    p = _session_meta_path()
    if not os.path.isfile(p):
        return False
    try:
        with open(p, encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return False
    if not isinstance(meta, dict) or not meta.get("active"):
        return False

    now_wall = time.time()
    now_mono = time.monotonic()
    started_wall = float(meta.get("started_wall") or 0.0)
    max_sec = max(10, min(MAX_RECORD_SEC, int(meta.get("max_sec") or MAX_RECORD_SEC)))
    elapsed = max(0.0, now_wall - started_wall) if started_wall > 0 else 0.0
    # Guard against clock jumps > 24h on boot without RTC/NTP
    if elapsed > 86400.0:
        elapsed = 0.0
    remaining = max_sec - elapsed
    sid = str(meta.get("session_id") or time.strftime("%Y%m%d-%H%M%S", time.localtime(now_wall)))
    clean_note = redact_text(str(meta.get("note") or "").strip())[:300]
    restored = _load_session_trace_lines()

    with _LOCK:
        if _REC_STATE["active"]:
            return True
        _DEBUG_RING.clear()
        _DEBUG_BYTES = 0
        for bsz, ln in restored:
            _DEBUG_RING.append((bsz, ln))
            _DEBUG_BYTES += bsz
        _REC_STATE.update({
            "active": True,
            "session_id": sid,
            "started_wall": started_wall or now_wall,
            "started_mono": now_mono - min(elapsed, float(max_sec)),
            "max_sec": max_sec,
            "note": clean_note,
            "before_snapshot": None,
            "before_counters": None,
            "timer": None,
        })

    log_event(
        host, "WARN", "diag", "session_resumed",
        "viewer restarted during active recording; restored prior trace",
        session_id=sid, restored_lines=len(restored), elapsed_sec=int(round(elapsed)),
        remaining_sec=max(0, int(round(remaining))),
    )
    if remaining <= 5.0:
        stop_recording(host, auto_stopped=True)
        return False

    def _on_timeout():
        try:
            stop_recording(host, auto_stopped=True)
        except Exception:
            pass

    with _LOCK:
        if _REC_STATE["active"] and _REC_STATE.get("timer") is None:
            t = threading.Timer(remaining, _on_timeout)
            t.daemon = True
            _REC_STATE["timer"] = t
            t.start()
    return True


def start_recording(host, note="", max_sec=MAX_RECORD_SEC):
    """Hot-switch logging to DEBUG with zero restart and start 30-min auto-stop timer."""
    global _DEBUG_BYTES
    cap_sec = max(10, min(MAX_RECORD_SEC, int(max_sec or MAX_RECORD_SEC)))
    clean_note = redact_text(str(note or "").strip())[:300]

    # Collect before-snapshot outside the state lock
    before_snap = collect_system_snapshot(host)

    with _LOCK:
        if _REC_STATE["active"]:
            if clean_note:
                _REC_STATE["note"] = clean_note
                _save_session_meta()
            return get_status(host)

        old_timer = _REC_STATE.get("timer")
        if old_timer is not None:
            try:
                old_timer.cancel()
            except Exception:
                pass

        now_wall = time.time()
        now_mono = time.monotonic()
        sid = time.strftime("%Y%m%d-%H%M%S", time.localtime(now_wall))
        _DEBUG_RING.clear()
        _DEBUG_BYTES = 0
        _clear_session_trace_file()
        _REC_STATE.update({
            "active": True,
            "session_id": sid,
            "started_wall": now_wall,
            "started_mono": now_mono,
            "max_sec": cap_sec,
            "note": clean_note,
            "before_snapshot": before_snap,
            "before_counters": dict(_COUNTERS),
            "timer": None,
        })
        _save_session_meta()

        def _on_timeout():
            try:
                stop_recording(host, auto_stopped=True)
            except Exception:
                pass

        t = threading.Timer(cap_sec, _on_timeout)
        t.daemon = True
        _REC_STATE["timer"] = t
        t.start()

    log_event(
        host, "INFO", "diag", "session_start",
        "===== DIAG_SESSION_START (DEBUG) =====",
        session_id=sid, max_sec=cap_sec, note=clean_note or "-",
    )
    return get_status(host)


def update_note(host, note=""):
    clean_note = redact_text(str(note or "").strip())[:300]
    with _LOCK:
        if _REC_STATE["active"]:
            _REC_STATE["note"] = clean_note
            _save_session_meta()
    return get_status(host)


def stop_recording(host, note=None, client_log=None, auto_stopped=False):
    """Immediately switch back to INFO, pack .tar.gz bundle, and keep it for download."""
    global _DEBUG_BYTES
    with _LOCK:
        if not _REC_STATE["active"]:
            st = get_status(host)
            st["ok"] = True
            return st

        old_timer = _REC_STATE.get("timer")
        if old_timer is not None:
            try:
                old_timer.cancel()
            except Exception:
                pass
        _REC_STATE["timer"] = None

        sid = _REC_STATE["session_id"]
        elapsed = max(0.0, time.monotonic() - _REC_STATE["started_mono"])
        if note is not None:
            _REC_STATE["note"] = redact_text(str(note).strip())[:300]
        final_note = _REC_STATE["note"]
        before_snap = _REC_STATE["before_snapshot"]

    # Mark end boundary while still appending to trace, then immediately restore INFO!
    log_event(
        host, "INFO", "diag",
        "session_timeout" if auto_stopped else "session_stop",
        "===== DIAG_SESSION_END (INFO) =====",
        session_id=sid, duration_sec=int(round(elapsed)), auto_stopped=bool(auto_stopped),
    )

    with _LOCK:
        session_lines = [ln for _sz, ln in _DEBUG_RING]
        _REC_STATE["active"] = False
        _REC_STATE["session_id"] = ""
        _REC_STATE["started_wall"] = 0.0
        _REC_STATE["started_mono"] = 0.0
        _REC_STATE["before_snapshot"] = None
        _REC_STATE["before_counters"] = None
        _DEBUG_RING.clear()
        _DEBUG_BYTES = 0
        _save_session_meta()
        _clear_session_trace_file()

    bundle_info = _build_bundle_file(
        host=host,
        mode="timeout" if auto_stopped else "recording",
        duration_sec=elapsed,
        auto_stopped=auto_stopped,
        note=final_note,
        before_snap=before_snap,
        session_lines=session_lines,
        client_raw=client_log,
    )
    st = get_status(host)
    st["ok"] = True
    st["bundle"] = _bundle_public_view(bundle_info)
    return st


def build_snapshot_bundle(host, note="", client_log=None):
    """Export an immediate diagnostic bundle without requiring recording to be turned on."""
    with _LOCK:
        if _REC_STATE["active"]:
            session_lines = [ln for _sz, ln in _DEBUG_RING]
            before_snap = _REC_STATE["before_snapshot"]
            elapsed = max(0.0, time.monotonic() - _REC_STATE["started_mono"])
            eff_note = note if note else _REC_STATE["note"]
        else:
            session_lines = list(_INFO_RING)
            before_snap = None
            elapsed = 0.0
            eff_note = note

    bundle_info = _build_bundle_file(
        host=host,
        mode="snapshot",
        duration_sec=elapsed,
        auto_stopped=False,
        note=eff_note,
        before_snap=before_snap,
        session_lines=session_lines,
        client_raw=client_log,
    )
    st = get_status(host)
    st["ok"] = True
    st["bundle"] = _bundle_public_view(bundle_info)
    return st


def get_status(host=None):
    bundle = _load_latest_meta()
    with _LOCK:
        active = bool(_REC_STATE["active"])
        elapsed = int(round(max(0.0, time.monotonic() - _REC_STATE["started_mono"]))) if active else 0
        max_sec = int(_REC_STATE["max_sec"] or MAX_RECORD_SEC)
        remaining = max(0, max_sec - elapsed) if active else 0
        return {
            "ok": True,
            "recording": active,
            "level": "DEBUG" if active else "INFO",
            "session_id": _REC_STATE["session_id"] if active else "",
            "started_ts": int(_REC_STATE["started_wall"]) if active else 0,
            "elapsed_sec": elapsed,
            "max_sec": max_sec,
            "remaining_sec": remaining,
            "note": _REC_STATE["note"] if active else "",
            "bundle": _bundle_public_view(bundle),
            "counters": dict(_COUNTERS),
        }


def resolve_download(bundle_id):
    """Validate token and return (path, filename, size) for streaming download, or None."""
    bid = str(bundle_id or "").strip()
    if not bid:
        return None
    info = _load_latest_meta()
    if not info:
        return None
    if not hmac.compare_digest(str(info.get("id") or ""), bid):
        return None
    path = info.get("path") or ""
    if not path or not os.path.isfile(path):
        return None
    return path, info["filename"], os.path.getsize(path)


def reset_state_for_tests():
    """Helper for unit tests to cleanly reset in-memory recorder state."""
    global _DEBUG_BYTES, _LATEST_BUNDLE
    with _LOCK:
        t = _REC_STATE.get("timer")
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
        _REC_STATE.update({
            "active": False, "session_id": "", "started_wall": 0.0,
            "started_mono": 0.0, "max_sec": MAX_RECORD_SEC, "note": "",
            "before_snapshot": None, "before_counters": None, "timer": None,
        })
        _INFO_RING.clear()
        _DEBUG_RING.clear()
        _DEBUG_BYTES = 0
        _LATEST_BUNDLE = None
        for k in list(_COUNTERS.keys()):
            _COUNTERS[k] = 0


def _load_conf_for_cli(path="/etc/tesla-sentry.conf"):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k.startswith("TSF_") and v and k not in os.environ:
                    os.environ[k] = v
    except OSError:
        pass


def main(argv=None):
    _load_conf_for_cli()
    ap = argparse.ArgumentParser(description="Export a redacted SentryPod diagnostic .tar.gz bundle via CLI")
    ap.add_argument("-o", "--output", default="", help="Output .tar.gz path (default: /tmp/tsf-diag/sentrypod-diag-*.tar.gz)")
    ap.add_argument("--note", default="", help="Optional symptom description")
    args = ap.parse_args(argv)
    info = _build_bundle_file(
        host=None,
        mode="cli",
        duration_sec=0.0,
        auto_stopped=False,
        note=args.note,
        before_snap=None,
        session_lines=list(_INFO_RING),
        client_raw=None,
        out_path=args.output or None,
    )
    print(json.dumps({"ok": True, "path": info["path"], "size": info["size"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
