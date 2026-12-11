#!/usr/bin/env python3
"""Tesla 哨兵视频查看器 - 单文件, 纯标准库, 无依赖
功能: 多路播放器(4路/6路自适应) / 时间线 / 皮肤上传 / 锁车语音上传(经归档同步写入车机U盘)
访问: http://<f50-ip>:8080
"""
import array
import base64
import glob
import gzip
import datetime
import email.utils
import errno
import json
import os
import re
import html
import hmac
import hashlib
import importlib
import importlib.util
from functools import lru_cache
from pathlib import Path
from collections import OrderedDict
import math
import shutil
import signal
import struct
import statistics
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
import socket
import stat
import select
import http.client
import ssl
import zipfile
import zlib
import tempfile
import sys
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
# ---- 配置加载兜底 ----
# OpenWrt procd 不会把 init.d 脚本里 export 的变量传给服务进程 (实测 /proc/PID/environ 为空),
# 而 systemd 的 EnvironmentFile 会全量注入 —— 两边行为不一致会让"照 README 改 conf 不生效"。
# 必须在 import 配套模块 (vpu_codec 等) 及读取任何 TSF_* 之前, 把 conf 里尚未出现在环境变量中的项补进 os.environ。
# 优先级: 显式环境变量 > /etc/tesla-sentry.conf > 代码默认值; 空值按"用默认"处理。
def _load_conf(path="/etc/tesla-sentry.conf"):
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


_load_conf()

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
_TSF_IMPORT_DIR = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
if _TSF_IMPORT_DIR and os.path.isdir(_TSF_IMPORT_DIR) and _TSF_IMPORT_DIR not in sys.path:
    sys.path.append(_TSF_IMPORT_DIR)
import storage_allocation
import storage_resize
import exfat_volume
import image_media
try:
    import vpu_codec
except ModuleNotFoundError:
    if "--ota-check" in sys.argv:
        vpu_codec = None  # 允许旧版 OTA 先通过 --ota-check, 随后由配套同步/启动自愈补齐 vpu_codec.py
    else:
        raise

class _ModuleProxy:
    """Live view over this module's globals (works even under importlib without sys.modules registration)."""
    __slots__ = ("_ns",)

    def __init__(self, ns):
        object.__setattr__(self, "_ns", ns)

    def __getattr__(self, name):
        ns = object.__getattribute__(self, "_ns")
        if name in ns:
            return ns[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        object.__getattribute__(self, "_ns")[name] = value


_SELF = _ModuleProxy(globals())


def _try_import_sidecar(name):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError:
        return None


watermark_ass = _try_import_sidecar("watermark_ass")
notify_service = _try_import_sidecar("notify_service")
ota_updater = _try_import_sidecar("ota_updater")
export_worker = _try_import_sidecar("export_worker")
preview_engine = _try_import_sidecar("preview_engine")
diag_logger = _try_import_sidecar("diag_logger")


def diag_is_recording():
    mod = diag_logger
    return bool(mod is not None and mod.is_recording())


def diag_log(level, domain, event, msg="", **kv):
    mod = diag_logger
    if mod is not None:
        try:
            mod.log_event(_SELF, level, domain, event, msg, **kv)
        except Exception:
            pass


def diag_log_exception(domain, event, exc=None, msg="", **kv):
    mod = diag_logger
    if mod is not None:
        try:
            mod.log_exception(_SELF, domain, event, exc=exc, msg=msg, **kv)
        except Exception:
            pass


def diag_incr(name, delta=1):
    mod = diag_logger
    if mod is not None:
        try:
            mod.incr(name, delta=delta)
        except Exception:
            pass


def diag_log_http(method, raw_path, status, elapsed_ms, err=""):
    mod = diag_logger
    if mod is not None:
        try:
            mod.log_http(_SELF, method, raw_path, status, elapsed_ms, err=err)
        except Exception:
            pass

# 路径/端口优先取环境变量 (缺失时已由 _load_conf 从 conf 补齐), 便于装到非 F50 设备上时改归档区、端口等
CONF_FILE = os.environ.get("TSF_CONF", "/etc/tesla-sentry.conf")
CARD_MNT = (os.environ.get("TSF_CARD_MNT", "/mnt/mmc").rstrip("/") or "/mnt/mmc")
CARD_UUID = os.environ.get("TSF_CARD_UUID", "").strip()
CARD_ROOT = Path(os.environ.get("TSF_CARD_ROOT", "/"))
STORAGE_MODE = os.environ.get("TSF_STORAGE_MODE", "").strip().lower()
INTERNAL_DATA = (os.environ.get("TSF_INTERNAL_DATA", "/opt/tesla-sentry/data").rstrip("/") or "/opt/tesla-sentry/data")
ARCHIVE = os.environ.get("TSF_ARCHIVE", "/archive")
SKIN_DIR = os.path.join(ARCHIVE, ".skins")
AUDIO_Q = os.path.join(ARCHIVE, "boombox-queue")
AUDIO_DONE = os.path.join(ARCHIVE, "boombox-done")
FILES_DIR = os.path.join(ARCHIVE, "files")
PORT = int(os.environ.get("TSF_PORT", "8080"))
CATS = ["SentryClips", "SavedClips", "RecentClips", "DriveClips"]
# ===== 多语言表 (由 web/i18n/*.json 构建生成 static/i18n.json, key 为中文原文) =====
LANG_NAMES = [("zh", "中文"), ("en", "English"), ("de", "Deutsch"), ("fr", "Français"),
              ("it", "Italiano"), ("es", "Español"), ("nl", "Nederlands"), ("ru", "Русский"),
              ("ja", "日本語"), ("ko", "한국어")]


def _static_search_paths(rel):
    """Return candidate paths for a static/ asset (TSF_DIR first, then script directory)."""
    clean = str(rel or "").lstrip("/")
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    out = [os.path.join(tsf_dir, "static", clean)]
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", clean)
    if here not in out:
        out.append(here)
    return out


def _load_i18n_table():
    table = {c: {} for c, _ in LANG_NAMES if c != "zh"}
    for p in _static_search_paths("i18n.json"):
        try:
            if os.path.isfile(p) and os.path.getsize(p) > 0:
                with open(p, encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for c in list(table.keys()):
                        if isinstance(raw.get(c), dict):
                            table[c] = raw[c]
                    return table
        except (OSError, ValueError):
            pass
    return table


LANG_TABLE = _load_i18n_table()


def tr(s, lang="en"):
    """把中文 UI 文案翻成 lang (查不到回落到英文, 再回落到原文)"""
    if not s or lang == "zh":
        return s
    m = LANG_TABLE.get(lang) or {}
    return m.get(s) or (LANG_TABLE.get("en") or {}).get(s) or s


def lang_from_accept(hdr, default="zh"):
    """从 Accept-Language 里挑一个我们支持的语言"""
    codes = [c for c, _ in LANG_NAMES]
    for part in (hdr or "").split(","):
        tag = part.split(";")[0].strip().lower()
        if not tag:
            continue
        if tag in codes:
            return tag
        two = tag.split("-")[0]
        if two in codes:
            return two
    return default


CAT_NAMES = {"SentryClips": "哨兵录像", "SavedClips": "手动保存",
             "RecentClips": "最近1小时", "DriveClips": "行车记录"}
LANG_JS = json.dumps([[c, n] for c, n in LANG_NAMES], ensure_ascii=False, separators=(",", ":"))
MAX_UPLOAD = 100 * 1024 * 1024  # 通用文件上传上限 100MB (皮肤/音频有自己的更小限制)
MAX_JSON = 1024 * 1024          # 普通 JSON 接口请求体上限 1MB (文件管理/改密码/推送配置等)
SOCK_TIMEOUT = 30               # 单连接读写超时秒数, 防慢连接长期占线程

# ---------------- 版本与在线升级 (OTA) ----------------
# 升级方式: 从 GitHub 仓库拉 version.json (清单) 比对版本号, 再下 sentry-viewer.py 覆盖本机文件并重启。
# 国内直连 raw.githubusercontent 与 fastly/testingcf.jsdelivr 会被 RST 或 TLS 干扰 (实测 1 秒内断开),
# 下面这几个是逐个实测能通的 (数字为实测耗时); 全部并发竞速, 任一可用即可, 抖动时互相补位。
APP_VERSION = "27.0.1"
VIEWER_BUILD = APP_VERSION
OTA_REPO = os.environ.get("TSF_OTA_REPO", "fxzma/SentryPod")
_OTA_DEFAULT = ",".join([
    "https://ghfast.top/https://raw.githubusercontent.com/%s/main" % OTA_REPO,       # 1.1s
    "https://gcore.jsdelivr.net/gh/%s@main" % OTA_REPO,                              # 1.1s
    "https://ghproxy.net/https://raw.githubusercontent.com/%s/main" % OTA_REPO,      # 2.4s
    "https://gh-proxy.org/https://raw.githubusercontent.com/%s/main" % OTA_REPO,     # 3.2s
    "https://gh-proxy.com/https://raw.githubusercontent.com/%s/main" % OTA_REPO,     # 时通时断, 兜底
    "https://raw.githubusercontent.com/%s/main" % OTA_REPO,                          # 海外线路
    "https://cdn.jsdelivr.net/gh/%s@main" % OTA_REPO,                                # 海外线路
])
_OTA_MIRROR = os.environ.get("TSF_OTA_MIRROR", "").strip().rstrip("/")
OTA_SOURCES = [s.strip().rstrip("/") for s in os.environ.get("TSF_OTA_SOURCES", _OTA_DEFAULT).split(",") if s.strip()]
if _OTA_MIRROR and _OTA_MIRROR not in OTA_SOURCES:
    OTA_SOURCES.insert(0, _OTA_MIRROR)
OTA_BACKUP = os.environ.get("TSF_OTA_BACKUP", "/opt/tesla-sentry/sentry-viewer.bak.py")
OTA_STATE = os.environ.get("TSF_OTA_STATE", "/opt/tesla-sentry/ota-state.json")
OTA_SRC_PREF = os.path.join(os.path.dirname(OTA_STATE) or ".", "ota-src.json")  # 记住上次最快的源
OTA_HISTORY_LIMIT = 8  # 更新页默认展示的近期版本条数上限
# 远端 version.json 尚无 history 字段（或离线检查失败）时的兜底近期历史
_LOCAL_OTA_HISTORY = getattr(ota_updater, "LOCAL_OTA_HISTORY", ())
_OTA_CACHE = {"t": 0.0, "data": None}


def _http_get(url, timeout=10, limit=8 << 20):
    req = urllib.request.Request(url, headers={"User-Agent": "tsf-ota/" + APP_VERSION, "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(limit)


def _src_order():
    """上次成功的源排最前 (竞速同时成功时优先选它)"""
    order = list(OTA_SOURCES)
    try:
        with open(OTA_SRC_PREF, encoding="utf-8") as f:
            good = json.load(f).get("last_good")
        if good in order:
            order.remove(good)
            order.insert(0, good)
    except Exception:
        pass
    return order


def _err_kind(ex):
    """把网络异常翻成一句人话, 更新页里直接能看出是哪个源被墙/超时/被劫持"""
    s = str(ex)
    if isinstance(ex, urllib.error.HTTPError):
        return "HTTP %d" % ex.code
    if isinstance(ex, socket.timeout) or "timed out" in s:
        return "超时"
    if "RemoteDisconnected" in s or "Connection reset" in s or "reset by peer" in s or "EOF occurred" in s:
        return "连接被阻断"
    if "CERTIFICATE_VERIFY_FAILED" in s or "certificate verify failed" in s:
        return "证书被劫持"
    if "Name does not resolve" in s or "Name or service not known" in s or "getaddrinfo" in s:
        return "DNS 解析失败"
    if "BAD_RECORD_MAC" in s or "WRONG_VERSION_NUMBER" in s or "SSL" in s or "TLS" in s:
        return "TLS 被干扰"
    if "IncompleteRead" in s or "incomplete" in s.lower():
        return "下载中断"
    return type(ex).__name__


def _race_get(path, timeout, limit, validate=None, collect=False, grace=1.0):
    """并发竞速所有下载源, 单个源被墙/超时不影响其它源。
    collect=False: 谁先返回【通过校验】的数据就用谁, 返回 (data, base)。
    collect=True:  返回 [(base, data), ...] 全部成功的源 —— 首次成功后最多再等 grace 秒
                   就收工, 由调用方按版本号挑最新的 (镜像 CDN 常缓存旧清单)。
    全挂时抛错, 并把每个源的失败原因列出来。"""
    lock = threading.Lock()
    got, bad, done = [], {}, [0]
    first_ok = [0.0]

    def worker(base):
        try:
            data = _http_get(base + path, timeout=timeout, limit=limit)
            if data and (validate is None or validate(data)):
                with lock:
                    got.append((base, data))
                    if not first_ok[0]:
                        first_ok[0] = time.time()
            else:
                with lock:
                    bad[base] = "内容校验失败"
        except Exception as ex:
            with lock:
                bad[base] = _err_kind(ex)
        finally:
            with lock:
                done[0] += 1

    order = _src_order()
    for base in order:
        threading.Thread(target=worker, args=(base,), daemon=True).start()
    deadline = time.time() + timeout + 1.5
    while time.time() < deadline:
        with lock:
            n_ok, n_done, t0 = len(got), done[0], first_ok[0]
        if n_done >= len(order):
            break
        if not collect and n_ok:
            break
        if collect and n_ok and t0 and time.time() > t0 + grace:
            break
        time.sleep(0.05)
    with lock:
        results, fails = list(got), dict(bad)
    if not results:
        detail = " · ".join("%s %s" % (urllib.parse.urlsplit(b).netloc, fails.get(b, "无响应"))
                            for b in order)
        raise RuntimeError("所有下载源均不可用 (%s)" % detail)
    results.sort(key=lambda x: order.index(x[0]))
    base = results[0][0]
    try:   # 记住本次最快的源
        with open(OTA_SRC_PREF, "w", encoding="utf-8") as f:
            json.dump({"last_good": base, "at": int(time.time())}, f)
    except OSError:
        pass
    return results if collect else (results[0][1], base)


_OTA_APPLY_LOCK = threading.Lock()
OTA_BACKUP_BUNDLE = os.path.join(os.path.dirname(OTA_BACKUP) or "/opt/tesla-sentry", ".ota-backup-bundle")
OTA_USIGN_PUBKEY = (
    "untrusted comment: SentryPod OTA signing key\n"
    "RWSlxrcp22W2qHddjoFItRdSEf6mGlL3gWZm9GiWYA22o4efZTS5lWqi\n"
)
OTA_USIGN_PUBKEY_FILE = os.environ.get("TSF_OTA_PUBKEY", "/etc/tesla-sentry-ota.pub")


def _vtuple(v):
    return _sidecar_mod("ota_updater").vtuple(v)


def ota_latest(force=False):
    return _sidecar_mod("ota_updater").ota_latest(_SELF, force=force)


def _build_ota_history(manifest, current_ver=None, limit=OTA_HISTORY_LIMIT):
    return _sidecar_mod("ota_updater").build_ota_history(_SELF, manifest, current_ver=current_ver, limit=limit)


def ota_check(force=False):
    return _sidecar_mod("ota_updater").ota_check(_SELF, force=force)


def _self_paths():
    return _sidecar_mod("ota_updater").self_paths(_SELF)


def _ota_verify_manifest_sig(manifest, base):
    return _sidecar_mod("ota_updater").ota_verify_manifest_sig(_SELF, manifest, base)


# OTA 配套脚本: (仓库相对路径, 设备文件名, 特征串, 最小字节数)
# 旧版 OTA 只替换 sentry-viewer.py, 导致改了归档/同步脚本后老设备点"更新"永远不生效。
OTA_SIDECARS = (
    ("exfat_volume.py", "exfat_volume.py", b"def detect_volume", 2000),
    ("image_media.py", "image_media.py", b"class ImageIndex", 2000),
    ("storage_allocation.py", "storage_allocation.py", b"def load_policy", 1000),
    ("storage_resize.py", "storage_resize.py", b"def resize", 1000),
    ("vpu_codec.py", "vpu_codec.py", b"def probe_vpu_status", 1000),
    ("watermark_ass.py", "watermark_ass.py", b"def wm_ass_multi", 2000),
    ("notify_service.py", "notify_service.py", b"def notify_scan", 2000),
    ("ota_updater.py", "ota_updater.py", b"def ota_apply", 2000),
    ("export_worker.py", "export_worker.py", b"def start_export", 2000),
    ("preview_engine.py", "preview_engine.py", b"def preview_part", 2000),
    ("diag_logger.py", "diag_logger.py", b"def start_recording", 2000),
    ("scripts/vpu-load.sh", "vpu-load.sh", b"#!/bin/sh", 200),
    ("scripts/ffmpeg-system.py", "ffmpeg-system.py", b"def ensure", 2000),
    ("scripts/mkexfat.py", "mkexfat.py", b"def boot_checksum", 2000),
    ("scripts/prepare-card.py", "prepare-card.py", b"def discover_cards", 2000),
    ("scripts/mu300-usb-boot.py", "mu300-usb-boot.py", b"def apply", 1000),
    ("scripts/tesla-gadget.sh", "tesla-gadget.sh", b"#!/bin/sh", 200),
    ("scripts/tesla-usb-start.sh", "tesla-usb-start.sh", b"#!/bin/sh", 200),
    ("scripts/tesla-sync.sh", "tesla-sync.sh", b"#!/bin/sh", 200),
    ("scripts/usb-selfheal.sh", "usb-selfheal.sh", b"#!/bin/sh", 200),
    ("scripts/tsf-storage.sh", "tsf-storage.sh", b"#!/bin/sh", 100),
    ("scripts/tsf-maintenance.sh", "tsf-maintenance.sh", b"#!/bin/sh", 200),
    ("tesla-live-sync.py", "tesla-live-sync.py", b"def do_sync", 2000),
    ("static/hls.light.min.js", "static/hls.light.min.js", b"Hls", 100000),
    ("static/index.html", "static/index.html", b"<!DOCTYPE html>", 10000),
    ("static/app.css", "static/app.css", b"box-sizing", 20000),
    ("static/app.js", "static/app.js", b"function mountCell", 50000),
    ("static/i18n.json", "static/i18n.json", b'"en":{', 20000),
    ("static/brand-logo.png", "static/brand-logo.png", b"\x89PNG\r\n\x1a\n", 4000),
    ("static/apple-touch-icon.png", "static/apple-touch-icon.png", b"\x89PNG\r\n\x1a\n", 1000),
)
OTA_SIDECAR_ALLOW_CREATE = frozenset((
    "exfat_volume.py", "image_media.py", "storage_resize.py", "vpu_codec.py", "vpu-load.sh", "ffmpeg-system.py", "mkexfat.py",
    "watermark_ass.py", "notify_service.py", "ota_updater.py", "export_worker.py", "preview_engine.py", "diag_logger.py",
    "prepare-card.py", "mu300-usb-boot.py", "tesla-usb-start.sh", "static/hls.light.min.js",
    "static/index.html", "static/app.css", "static/app.js", "static/i18n.json",
    "static/brand-logo.png", "static/apple-touch-icon.png",
))
# F50 硬件 VPU 运行时二进制清单: (仓库相对路径, 设备 TSF_DIR 下相对路径, 最小字节数, 是否可执行)
# 仅在 F50 5.4.254 + Android chroot 平台上自动同步 (~660 KB 全部已裁剪调试符号), 非目标平台静默跳过。
OTA_VPU_FILES = (
    ("vpu-runtime/ko/sprd-ion.ko", "vpu/ko/sprd-ion.ko", 8000, False),
    ("vpu-runtime/ko/sprd-vpu-pw-domain.ko", "vpu/ko/sprd-vpu-pw-domain.ko", 8000, False),
    ("vpu-runtime/ko/vpu.ko", "vpu/ko/vpu.ko", 30000, False),
    ("vpu-runtime/ko/sch_fq.ko", "vpu/ko/sch_fq.ko", 10000, False),
    ("vpu-runtime/ko/tcp_bbr.ko", "vpu/ko/tcp_bbr.ko", 8000, False),
    ("vpu-runtime/bin/vpu_h264_dec", "vpu/bin/vpu_h264_dec", 8000, True),
    ("vpu-runtime/bin/vpu_h265_dec", "vpu/bin/vpu_h265_dec", 8000, True),
    ("vpu-runtime/bin/vpu_h264_enc", "vpu/bin/vpu_h264_enc", 8000, True),
    ("vpu-runtime/bin/vpu_h265_enc", "vpu/bin/vpu_h265_enc", 8000, True),
    ("vpu-runtime/bin/vpu_transcode", "vpu/bin/vpu_transcode", 30000, True),
    ("vpu-runtime/lib/libmemion.so", "vpu/lib/libmemion.so", 8000, False),
    ("vpu-runtime/lib/libomx_avcdec_hw_sprd.so", "vpu/lib/libomx_avcdec_hw_sprd.so", 40000, False),
    ("vpu-runtime/lib/libomx_avcenc_hw_sprd.so", "vpu/lib/libomx_avcenc_hw_sprd.so", 40000, False),
    ("vpu-runtime/lib/libomx_hevcdec_hw_sprd.so", "vpu/lib/libomx_hevcdec_hw_sprd.so", 30000, False),
    ("vpu-runtime/lib/libomx_hevcenc_hw_sprd.so", "vpu/lib/libomx_hevcenc_hw_sprd.so", 30000, False),
)
_OTA_VPU_SYNC_LOCK = threading.Lock()


def _ota_vpu_platform_eligible(android_root=None):
    return _sidecar_mod("ota_updater").ota_vpu_platform_eligible(_SELF, android_root=android_root)


def _ota_vpu_files_missing(tsf_dir=None):
    return _sidecar_mod("ota_updater").ota_vpu_files_missing(_SELF, tsf_dir=tsf_dir)


def _ota_fetch_rel(rel, base, timeout, limit, validate):
    """优先从指定镜像 base 拉取文件，失败或无镜像时自动多源竞速。"""
    ts = int(time.time())
    if base and base.startswith("http") and "api.github.com" not in base:
        try:
            data = _http_get("%s/%s?ts=%d" % (base.rstrip("/"), rel.lstrip("/"), ts),
                             timeout=timeout, limit=limit)
            if validate(data):
                return data, base
        except Exception:
            pass
    return _race_get("/%s?ts=%d" % (rel.lstrip("/"), ts), timeout=timeout, limit=limit, validate=validate)


def _ota_sync_vpu_runtime(base=None, sync_loader=False, force_reload=False, only_missing=False, load_vpu=True):
    return _sidecar_mod("ota_updater").ota_sync_vpu_runtime(
        _SELF, base=base, sync_loader=sync_loader, force_reload=force_reload,
        only_missing=only_missing, load_vpu=load_vpu,
    )


def _vpu_boot_init_once():
    """Ensure VPU/BBR runtime artifacts exist and are loaded on eligible F50 5.4.254 devices.
    Returns True when complete (no further retry needed)."""
    if not _ota_vpu_platform_eligible():
        return True
    mode, _ = video_codec_prefs()
    is_hw = (mode == "hw")
    missing = _ota_vpu_files_missing()
    vpu_ready = bool(vpu_codec.ensure_vpu_ready(force=True)) if is_hw else True
    if missing or (is_hw and not vpu_ready):
        _ota_sync_vpu_runtime(
            base=None,
            sync_loader=True,
            force_reload=is_hw,
            only_missing=bool(missing and vpu_ready),
            load_vpu=is_hw,
        )
        if not is_hw:
            try:
                _apply_network_tuning()
            except Exception:
                pass
        return not _ota_vpu_files_missing()
    return True


def _ota_hls_js_present(check_script_dir=True):
    return _sidecar_mod("ota_updater").ota_hls_js_present(_SELF, check_script_dir=check_script_dir)


def _ota_ensure_hls_js(base=None, check_script_dir=True):
    return _sidecar_mod("ota_updater").ota_ensure_hls_js(_SELF, base=base, check_script_dir=check_script_dir)


_OTA_PY_SIDECARS_LOCK = threading.Lock()
_OTA_PY_SIDECAR_SPECS = (
    ("watermark_ass", b"def wm_ass_multi", 2000),
    ("notify_service", b"def notify_scan", 2000),
    ("ota_updater", b"def ota_apply", 2000),
    ("export_worker", b"def start_export", 2000),
    ("preview_engine", b"def preview_part", 2000),
    ("diag_logger", b"def start_recording", 2000),
)


def _ota_py_sidecar_present(mod_name, minsz=2000, check_script_dir=True):
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    fname = mod_name + ".py"
    cands = [os.path.join(tsf_dir, fname)]
    if check_script_dir:
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), fname)
        if here not in cands:
            cands.append(here)
    for p in cands:
        try:
            if os.path.isfile(p) and os.path.getsize(p) >= minsz:
                return True
        except OSError:
            pass
    return False


def _ota_py_sidecars_present(check_script_dir=True):
    return all(_ota_py_sidecar_present(n, m, check_script_dir=check_script_dir) for n, _s, m in _OTA_PY_SIDECAR_SPECS)


def _ota_ensure_py_sidecars(base=None, check_script_dir=True, only=None):
    """Ensure newly split Python domain sidecars exist locally so legacy OTA clients (<=26.4.0) auto-heal."""
    global _LOCAL_OTA_HISTORY
    wanted = set(only) if only else None
    specs = [item for item in _OTA_PY_SIDECAR_SPECS if wanted is None or item[0] in wanted]
    if not specs:
        return False
    if all(_ota_py_sidecar_present(n, m, check_script_dir=check_script_dir) for n, _s, m in specs):
        return False
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isdir(tsf_dir):
        return False
    if not _OTA_PY_SIDECARS_LOCK.acquire(blocking=False):
        return False
    synced = 0
    cur_base = base
    try:
        for mod_name, sig, minsz in specs:
            if _ota_py_sidecar_present(mod_name, minsz, check_script_dir=check_script_dir):
                continue
            rel = mod_name + ".py"
            dest = os.path.join(tsf_dir, rel)
            tmp = dest + ".ota-tmp"
            try:
                def _valid_py(d, m=minsz, s=sig, fn=rel):
                    if len(d) < m or s not in d:
                        return False
                    try:
                        compile(d.decode("utf-8"), fn, "exec")
                        return True
                    except Exception:
                        return False

                data, cur_base = _ota_fetch_rel(rel, cur_base, timeout=20, limit=1 << 20, validate=_valid_py)
                with open(tmp, "wb") as f:
                    f.write(data)
                try:
                    os.chmod(tmp, 0o644)
                except OSError:
                    pass
                os.replace(tmp, dest)
                synced += 1
                print("ota boot self-heal: synced %s (%d bytes)" % (rel, len(data)))
            except Exception as ex:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                print("ota boot self-heal skip %s:" % rel, ex)
        if synced:
            if tsf_dir not in sys.path:
                sys.path.insert(0, tsf_dir)
            importlib.invalidate_caches()
            for mod_name, _sig, _minsz in specs:
                if globals().get(mod_name) is None:
                    mod = _try_import_sidecar(mod_name)
                    if mod is not None:
                        globals()[mod_name] = mod
                        if mod_name == "ota_updater" and not _LOCAL_OTA_HISTORY:
                            _LOCAL_OTA_HISTORY = getattr(mod, "LOCAL_OTA_HISTORY", ())
        return synced > 0
    finally:
        _OTA_PY_SIDECARS_LOCK.release()


def _sidecar_mod(name):
    """Return loaded domain sidecar module, attempting lazy import / legacy OTA self-heal if absent."""
    global _LOCAL_OTA_HISTORY
    mod = globals().get(name)
    if mod is not None:
        return mod
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if tsf_dir and os.path.isdir(tsf_dir) and tsf_dir not in sys.path:
        sys.path.insert(0, tsf_dir)
    importlib.invalidate_caches()
    mod = _try_import_sidecar(name)
    if mod is None:
        _ota_ensure_py_sidecars(only=(name,))
        importlib.invalidate_caches()
        mod = _try_import_sidecar(name)
    if mod is None:
        raise RuntimeError("缺少核心配套模块 %s.py，请检查设备联网或重新安装" % name)
    globals()[name] = mod
    if name == "ota_updater" and not _LOCAL_OTA_HISTORY:
        _LOCAL_OTA_HISTORY = getattr(mod, "LOCAL_OTA_HISTORY", ())
    return mod


_OTA_WEB_ASSETS_LOCK = threading.Lock()
_OTA_WEB_ASSET_SPECS = (
    ("index.html", b"<!DOCTYPE html>", 10000),
    ("app.css", b"box-sizing", 20000),
    ("app.js", b"function mountCell", 50000),
    ("i18n.json", b'"en":{', 20000),
    ("brand-logo.png", b"\x89PNG\r\n\x1a\n", 4000),
    ("apple-touch-icon.png", b"\x89PNG\r\n\x1a\n", 1000),
)


def _ota_web_asset_present(name, minsz, check_script_dir=True):
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    cands = [os.path.join(tsf_dir, "static", name)]
    if check_script_dir:
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", name)
        if here not in cands:
            cands.append(here)
    for p in cands:
        try:
            if os.path.isfile(p) and os.path.getsize(p) >= minsz:
                return True
        except OSError:
            pass
    return False


def _ota_web_assets_present(check_script_dir=True):
    return all(_ota_web_asset_present(n, m, check_script_dir=check_script_dir) for n, _s, m in _OTA_WEB_ASSET_SPECS)


def _refresh_web_asset_caches():
    global HTML
    try:
        _static_asset_representations_cached.cache_clear()
    except Exception:
        pass
    try:
        homepage_representations.cache_clear()
    except Exception:
        pass
    try:
        fresh_i18n = _load_i18n_table()
        if any(fresh_i18n.values()):
            LANG_TABLE.update(fresh_i18n)
            language_representations.cache_clear()
    except Exception:
        pass
    try:
        fresh_html = _load_html_template()
        if fresh_html:
            HTML = fresh_html
    except Exception:
        pass
    try:
        _STATIC_BIN_CACHE.clear()
    except Exception:
        pass


def _ota_ensure_web_assets(base=None, check_script_dir=True):
    """Ensure static/{index.html,app.css,app.js,i18n.json} exist locally so legacy OTA clients (<=26.4.0) auto-heal."""
    if _ota_web_assets_present(check_script_dir=check_script_dir):
        return False
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isdir(tsf_dir):
        return False
    if not _OTA_WEB_ASSETS_LOCK.acquire(blocking=False):
        return False
    synced = 0
    cur_base = base
    try:
        for name, sig, minsz in _OTA_WEB_ASSET_SPECS:
            if _ota_web_asset_present(name, minsz, check_script_dir=check_script_dir):
                continue
            rel = "static/" + name
            dest = os.path.join(tsf_dir, "static", name)
            tmp = dest + ".ota-tmp"
            try:
                data, cur_base = _ota_fetch_rel(
                    rel, cur_base, timeout=20, limit=2 << 20,
                    validate=lambda d, m=minsz, s=sig: len(d) >= m and s in d,
                )
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(tmp, "wb") as f:
                    f.write(data)
                try:
                    os.chmod(tmp, 0o644)
                except OSError:
                    pass
                os.replace(tmp, dest)
                synced += 1
                print("ota boot self-heal: synced %s (%d bytes)" % (rel, len(data)))
            except Exception as ex:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                print("ota boot self-heal skip %s:" % rel, ex)
        if synced:
            _refresh_web_asset_caches()
        return synced > 0
    finally:
        _OTA_WEB_ASSETS_LOCK.release()


def _ota_restart():
    return _sidecar_mod("ota_updater").ota_restart()


def _ota_stage_components(base, tsf_dir, stage_dir, manifest=None):
    return _sidecar_mod("ota_updater").ota_stage_components(_SELF, base, tsf_dir, stage_dir, manifest=manifest)


def _ota_fetch_run_bundle(latest, manifest):
    return _sidecar_mod("ota_updater").ota_fetch_run_bundle(_SELF, latest, manifest)


def ota_apply():
    return _sidecar_mod("ota_updater").ota_apply(_SELF)


def ota_apply_upload(run_bytes, filename=""):
    return _sidecar_mod("ota_updater").ota_apply_run_bytes(_SELF, run_bytes, filename=filename)


def ota_rollback():
    return _sidecar_mod("ota_updater").ota_rollback(_SELF)


# ---------- 自动更新 ----------
# 设置存在 settings.json (与 auth.conf 同目录), 默认开启: 每 5 分钟看一次有没有新版本,
# 有就等"没人在看视频/没有导出任务"的窗口自动升级 (升级只重启本服务, 约 5 秒)
SETTINGS_FILE = os.environ.get("TSF_SETTINGS", "/opt/tesla-sentry/settings.json")
AUTO_UPD = {"last_check": 0, "last_result": "", "last_apply": 0, "next_try": 0}

# ---- 标题栏标识 (logo + 名称): 默认内置这张图, 设置里可换成自己的 ----
BRAND_DIR = os.path.join(os.path.dirname(SETTINGS_FILE) or "/opt/tesla-sentry", "brand")
BRAND_NAME_MAX = 24
BRAND_NAME_DEFAULT = "SentryPod"
_STATIC_BIN_CACHE = {}


def _load_static_binary(rel):
    """Load an externalized binary static asset (e.g. brand-logo.png) from TSF_DIR/static or repo static/."""
    cached = _STATIC_BIN_CACHE.get(rel)
    if cached:
        return cached
    for candidate in _static_search_paths(rel):
        try:
            if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
                with open(candidate, "rb") as f:
                    data = f.read()
                if data:
                    _STATIC_BIN_CACHE[rel] = data
                    return data
        except OSError:
            pass
    return b""


_SETTINGS_CACHE_LOCK = threading.Lock()
_SETTINGS_CACHE = {"key": None, "val": None}


def _invalidate_settings_cache():
    with _SETTINGS_CACHE_LOCK:
        _SETTINGS_CACHE["key"] = None
        _SETTINGS_CACHE["val"] = None


def load_settings():
    d = {
        "auto_update": True, "ui_style": "default", "brand_name": "", "brand_logo": "",
        "video_decode_mode": vpu_codec.DEFAULT_DECODE_MODE,
        "video_power_profile": vpu_codec.DEFAULT_POWER_PROFILE,
        "video_codec": vpu_codec.DEFAULT_VIDEO_CODEC,
    }
    try:
        st = os.stat(SETTINGS_FILE)
        skey = (SETTINGS_FILE, st.st_ino, st.st_size, st.st_mtime_ns)
    except OSError:
        skey = (SETTINGS_FILE, None, None, None)
    with _SETTINGS_CACHE_LOCK:
        if _SETTINGS_CACHE["key"] == skey and _SETTINGS_CACHE["val"] is not None:
            return dict(_SETTINGS_CACHE["val"])
    if skey[1] is not None:
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                j = json.load(f)
            if isinstance(j, dict):
                if "auto_update" in j:
                    d["auto_update"] = bool(j["auto_update"])
                st_ui = str(j.get("ui_style") or "")
                if st_ui in ("default", "apple", "claude", "pixel"):
                    d["ui_style"] = st_ui
                # 自定义标题名: 只留纯文本 (页面与登录页都会用到, 不让 HTML 混进来)
                nm = str(j.get("brand_name") or "").strip()[:BRAND_NAME_MAX]
                nm = nm.replace("<", "").replace(">", "").replace("&", "").replace('"', "").replace("'", "")
                if nm:
                    d["brand_name"] = nm
                # 自定义图标: 只认 BRAND_DIR 里的裸文件名, 带路径的一律丢弃
                lg = str(j.get("brand_logo") or "")
                if lg and "/" not in lg and "\\" not in lg and lg.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    d["brand_logo"] = lg
                if "video_decode_mode" in j:
                    d["video_decode_mode"] = vpu_codec.normalize_decode_mode(j.get("video_decode_mode"))
                if "video_power_profile" in j:
                    d["video_power_profile"] = vpu_codec.normalize_power_profile(j.get("video_power_profile"))
                if "video_codec" in j:
                    d["video_codec"] = vpu_codec.normalize_video_codec(j.get("video_codec"))
        except (OSError, ValueError):
            pass
    with _SETTINGS_CACHE_LOCK:
        _SETTINGS_CACHE["key"] = skey
        _SETTINGS_CACHE["val"] = dict(d)
    return d


def video_codec_prefs():
    """Return persisted (decode_mode, video_codec): ('hw'|'sw', 'h264'|'h265')."""
    s = load_settings()
    return (
        vpu_codec.normalize_decode_mode(s.get("video_decode_mode")),
        vpu_codec.normalize_video_codec(s.get("video_codec")),
    )


def video_power_profile():
    """Return effective HW power/thermal profile: 'performance' | 'balanced' | 'cool'.

    Automatically clamps to 'cool' (pure 4-slot vpu_transcode) when the system FFmpeg
    lacks -hls_segment_options support required for heterogeneous hybrid offload.
    """
    prof = vpu_codec.normalize_power_profile(load_settings().get("video_power_profile"))
    if prof != "cool" and not vpu_codec.ffmpeg_supports_hls_segment_options(FFMPEG_BIN):
        return "cool"
    return prof


def video_codec_status(auto_load=False, force_ffmpeg=False):
    st = vpu_codec.get_codec_status(
        load_settings(), auto_load=auto_load, ffmpeg_bin=FFMPEG_BIN, force_ffmpeg=force_ffmpeg
    )
    st["ffmpeg_upgrade"] = ffmpeg_upgrade_snapshot(include_codec=False)
    return st


_POWER_PROFILE_LABELS = {
    "performance": "性能最强",
    "balanced": "均衡模式",
    "cool": "温度最低",
}


def video_codec_set(mode=None, codec=None, profile=None):
    patch = {}
    if mode is not None:
        raw_m = str(mode).strip().lower()
        if raw_m not in vpu_codec.DECODE_MODES:
            return False, "无效的解码引擎参数（仅支持 hw 或 sw）", video_codec_status(), 400
        patch["video_decode_mode"] = raw_m
    if profile is not None:
        raw_p = str(profile).strip().lower()
        if raw_p not in vpu_codec.POWER_PROFILES:
            return False, "无效的性能模式参数（仅支持 performance、balanced 或 cool）", video_codec_status(), 400
        if raw_p in ("performance", "balanced") and not vpu_codec.ffmpeg_supports_hls_segment_options(FFMPEG_BIN):
            st_cur = video_codec_status(auto_load=False)
            ver_tag = ("（%s）" % st_cur["ffmpeg_version"]) if st_cur.get("ffmpeg_version") else ""
            return (
                False,
                "当前系统 FFmpeg%s 版本偏旧，不支持混合加速，仅可选择「温度最低」或「纯软解」；升级 FFmpeg 至 5.0+ 后可解锁" % ver_tag,
                st_cur,
                409,
            )
        patch["video_power_profile"] = raw_p
        if mode is None:
            patch["video_decode_mode"] = "hw"
    if codec is not None:
        raw_c = str(codec).strip().lower()
        if raw_c not in ("h264", "h265", "avc", "hevc"):
            return False, "无效的编码格式参数（仅支持 h264 或 h265）", video_codec_status(), 400
        patch["video_codec"] = vpu_codec.normalize_video_codec(raw_c)
    if not patch:
        return False, "未提供 mode、profile 或 codec 参数", video_codec_status(), 400
    save_settings(patch)
    vpu_codec.invalidate_vpu_probe_cache()
    _clear_hw_preview_failed()
    if patch.get("video_decode_mode") == "hw":
        vpu_codec.ensure_vpu_ready(force=True)
    st = video_codec_status(auto_load=False)
    eff_prof = st.get("effective_profile") or st.get("profile")
    p_lbl = _POWER_PROFILE_LABELS.get(eff_prof, "均衡模式")
    m_lbl = ("硬件加速·%s" % p_lbl) if st["mode"] == "hw" else "纯软解 (CPU)"
    c_lbl = "H.265 (HEVC)" if st["codec"] == "h265" else "H.264 (AVC)"
    if st["fallback_active"]:
        msg = "已保存（%s · %s），当前设备硬解未就绪将自动回退软解" % (m_lbl, c_lbl)
    elif st["mode"] == "hw" and st.get("profile_restricted") and st.get("profile") != "cool":
        msg = "已切换为 %s · %s（FFmpeg 版本偏旧，已自动限制为温度最低纯硬解）" % (m_lbl, c_lbl)
    else:
        msg = "已切换为 %s · %s" % (m_lbl, c_lbl)
    return True, msg, st, 200


_FFMPEG_UPG_LOCK = threading.Lock()
_FFMPEG_UPG = {
    "state": "idle",
    "phase": "",
    "msg": "",
    "source": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "ok": True,
}
_FFMPEG_UPLOAD_MAX = 64 * 1048576
_FFMPEG_ARCHIVE_SUFFIXES = (".tar.xz", ".txz", ".tar.gz", ".tgz")
_FFMPEG_UPG_TIMEOUT = 600
_FFMPEG_PROG_RE = re.compile(r"^\[ffmpeg:([a-z0-9_-]+)\]\s*(.+)$")


def _find_ffmpeg_system_script():
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    candidates = [
        os.path.join(tsf_dir, "ffmpeg-system.py"),
        os.path.join(_SCRIPT_DIR, "ffmpeg-system.py"),
        os.path.join(_SCRIPT_DIR, "scripts", "ffmpeg-system.py"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return ""


def _pick_ffmpeg_upload_dir():
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    candidates = [
        os.path.dirname(os.path.abspath(FFMPEG_BIN)),
        tsf_dir,
        tempfile.gettempdir(),
    ]
    min_free = 80 * 1048576
    fallback = tempfile.gettempdir()
    for d in candidates:
        if not d or not os.path.isdir(d) or not os.access(d, os.W_OK):
            continue
        try:
            if shutil.disk_usage(d).free >= min_free:
                return d
        except OSError:
            continue
        fallback = d
    return fallback


def ffmpeg_upgrade_snapshot(include_codec=False):
    with _FFMPEG_UPG_LOCK:
        snap = dict(_FFMPEG_UPG)
    snap["ok"] = snap.get("state") != "error"
    if include_codec and snap.get("state") == "done":
        snap["codec_status"] = video_codec_status(auto_load=False)
    return snap


def _ffmpeg_upgrade_err_from_lines(lines, rc):
    for line in reversed(lines):
        if "视频依赖检查失败：" in line:
            return line.split("视频依赖检查失败：", 1)[1].strip() or line
    for line in reversed(lines):
        s = line.strip()
        if s and not s.startswith("[ffmpeg:"):
            return s
    return "升级脚本执行失败（退出码 %s）" % rc


def ffmpeg_upgrade_start(archive_path=None, filename=""):
    script = _find_ffmpeg_system_script()
    if not script:
        if archive_path:
            try:
                os.unlink(archive_path)
            except OSError:
                pass
        snap = ffmpeg_upgrade_snapshot(include_codec=False)
        return False, "未找到 ffmpeg-system.py 升级脚本，请先更新系统版本", snap, 500

    src_tag = ("upload:" + filename) if archive_path else "online"
    init_msg = ("正在校验并安装离线包：%s…" % filename) if archive_path else "正在连接镜像源下载 FFmpeg 7.0.2…"
    with _FFMPEG_UPG_LOCK:
        if _FFMPEG_UPG["state"] == "running":
            snap = dict(_FFMPEG_UPG, ok=False)
            return False, "FFmpeg 升级正在进行中，请稍候", snap, 409
        _FFMPEG_UPG.update({
            "state": "running",
            "phase": "prepare",
            "msg": init_msg,
            "source": src_tag,
            "started_at": time.time(),
            "finished_at": 0.0,
            "ok": True,
        })
        snap = dict(_FFMPEG_UPG)

    cmd = [sys.executable, "-B", script]
    if archive_path:
        cmd.extend(["--archive", archive_path])
    else:
        cmd.append("--upgrade-static")

    diag_log("INFO", "ffmpeg", "upgrade_start", source=src_tag)

    def _worker():
        proc = None
        watchdog = None
        timed_out = [False]
        tail = []
        rc = -1
        try:
            env = dict(os.environ, PYTHONUNBUFFERED="1")
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
            )

            def _kill_timeout():
                timed_out[0] = True
                try:
                    proc.kill()
                except OSError:
                    pass

            watchdog = threading.Timer(_FFMPEG_UPG_TIMEOUT, _kill_timeout)
            watchdog.daemon = True
            watchdog.start()
            if proc.stdout is not None:
                for raw in proc.stdout:
                    line = raw.strip()
                    if not line:
                        continue
                    tail.append(line)
                    if len(tail) > 12:
                        tail.pop(0)
                    m = _FFMPEG_PROG_RE.match(line)
                    if m:
                        stage, detail = m.group(1), m.group(2).strip()
                        with _FFMPEG_UPG_LOCK:
                            if _FFMPEG_UPG["state"] == "running":
                                _FFMPEG_UPG["phase"] = stage
                                _FFMPEG_UPG["msg"] = detail
            rc = proc.wait()
            if timed_out[0]:
                err_msg = "FFmpeg 升级超时，请检查网络连接或改用离线包安装"
                with _FFMPEG_UPG_LOCK:
                    _FFMPEG_UPG.update({
                        "state": "error", "phase": "error", "msg": err_msg,
                        "finished_at": time.time(), "ok": False,
                    })
                diag_log("WARN", "ffmpeg", "upgrade_timeout", source=src_tag)
            elif rc == 0:
                vpu_codec.invalidate_ffmpeg_probe_cache()
                _clear_hw_preview_failed()
                st = video_codec_status(auto_load=False, force_ffmpeg=True)
                ver = st.get("ffmpeg_version") or ""
                if st.get("hybrid_supported"):
                    done_msg = "FFmpeg 已升级至 %s，已解锁均衡与性能最强模式" % (ver or "新版")
                else:
                    done_msg = "FFmpeg 已更新（%s），请刷新检查兼容性" % (ver or "完成")
                with _FFMPEG_UPG_LOCK:
                    _FFMPEG_UPG.update({
                        "state": "done", "phase": "done", "msg": done_msg,
                        "finished_at": time.time(), "ok": True,
                    })
                diag_log("INFO", "ffmpeg", "upgrade_done", source=src_tag, version=ver,
                         hybrid=bool(st.get("hybrid_supported")))
            else:
                err_msg = _ffmpeg_upgrade_err_from_lines(tail, rc)
                with _FFMPEG_UPG_LOCK:
                    _FFMPEG_UPG.update({
                        "state": "error", "phase": "error", "msg": err_msg,
                        "finished_at": time.time(), "ok": False,
                    })
                diag_log("WARN", "ffmpeg", "upgrade_fail", source=src_tag, rc=rc, err=err_msg[:240])
        except Exception as exc:
            err_msg = "FFmpeg 升级异常：%s" % exc
            with _FFMPEG_UPG_LOCK:
                _FFMPEG_UPG.update({
                    "state": "error", "phase": "error", "msg": err_msg,
                    "finished_at": time.time(), "ok": False,
                })
            diag_log("WARN", "ffmpeg", "upgrade_exception", source=src_tag, err=str(exc)[:240])
        finally:
            if watchdog is not None:
                watchdog.cancel()
            if proc is not None and proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if archive_path:
                try:
                    os.unlink(archive_path)
                except OSError:
                    pass

    threading.Thread(target=_worker, name="ffmpeg-upgrade", daemon=True).start()
    return True, init_msg, snap, 200


def save_settings(patch):
    d = load_settings()
    d.update(patch or {})
    _invalidate_settings_cache()
    try:
        os.makedirs(os.path.dirname(SETTINGS_FILE) or ".", exist_ok=True)
        tmp = SETTINGS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, SETTINGS_FILE)
    except OSError:
        pass
    return d


def brand_logo_bytes():
    """标题图标固定使用官方 SentryPod 图标 (static/brand-logo.png)，不允许自定义覆盖。"""
    data = _load_static_binary("brand-logo.png")
    if not data:
        try:
            if _ota_ensure_web_assets():
                data = _load_static_binary("brand-logo.png")
        except Exception:
            pass
    return data, "image/png"


_APPLE_ICON_RE = re.compile(r"^/apple-touch-icon(?:-\d+x\d+)?(?:-precomposed)?\.png$")
_APPLE_ICON_CACHE = {}  # (path, mtime_ns, size) -> (bytes, content_type)


def _is_apple_touch_icon_path(path):
    return bool(_APPLE_ICON_RE.match(path or ""))


def _flatten_rgba_png_on_white(data):
    """将非隔行 8-bit RGBA PNG 合成到纯白不透明底 (RGB color_type=2)，委托 image_media 实现。"""
    return image_media.flatten_rgba_png_on_white(data)


def apple_touch_icon_bytes():
    """iOS Safari 主屏幕/分享图标：固定返回官方内置 180x180 纯白不透明底 PNG。"""
    data = _load_static_binary("apple-touch-icon.png")
    if not data:
        try:
            if _ota_ensure_web_assets():
                data = _load_static_binary("apple-touch-icon.png")
        except Exception:
            pass
    if data:
        return data, "image/png"
    return brand_logo_bytes()


def _png_size_str(data, fallback="180x180"):
    return image_media.png_size_str(data, fallback=fallback)


def web_manifest_bytes():
    """Web App Manifest，兼容 iOS / Android 主屏幕快捷方式与系统分享卡片。
    使用 display=browser 保证添加到主屏幕后以标准浏览器标签页打开（保留地址栏与正常视频自动播放），
    不进入无地址栏的独立 WebClip 容器。"""
    name = brand_name() or BRAND_NAME_DEFAULT
    ver = brand_logo_ver()
    q = ("?v=%d" % ver) if ver else ""
    touch_data, touch_ct = apple_touch_icon_bytes()
    logo_data, logo_ct = brand_logo_bytes()
    doc = {
        "name": name,
        "short_name": name,
        "start_url": "/",
        "scope": "/",
        "display": "browser",
        "background_color": "#151d25",
        "theme_color": "#151d25",
        "icons": [
            {"src": "/apple-touch-icon.png" + q, "sizes": _png_size_str(touch_data, "180x180"), "type": touch_ct, "purpose": "any"},
            {"src": "/api/brand/logo.png" + q, "sizes": _png_size_str(logo_data, "512x512"), "type": logo_ct, "purpose": "any"},
        ],
    }
    return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def brand_name():
    """自定义标题名; 空串表示用默认名 (前端按语言取默认值)"""
    return load_settings().get("brand_name") or ""


def brand_logo_ver():
    """官方图标固定随应用发布，不随自定义文件变化。"""
    return 0


def brand_clear_files():
    _APPLE_ICON_CACHE.clear()
    try:
        for f in os.listdir(BRAND_DIR):
            try:
                os.remove(os.path.join(BRAND_DIR, f))
            except OSError:
                pass
    except OSError:
        pass


def _update_window_ok():
    """自动升级前探一下: 有人在拉视频/正在导出/正在调容格式化或管理U盘时先不动"""
    try:
        if MEDIA_ACTIVE[0] > 0:
            return False
    except Exception:
        pass
    if storage_busy() or usb_attached:
        return False
    with STITCH_LOCK:
        if any(j.get("state") == "running" for j in STITCH_JOBS.values()):
            return False
    return True


def auto_update_loop():
    time.sleep(90)                       # 开机先让同步与服务稳定
    while True:
        try:
            if not load_settings().get("auto_update", True):
                time.sleep(300)
                continue
            if time.time() < AUTO_UPD["next_try"]:
                time.sleep(60)
                continue
            j = ota_check(False)
            AUTO_UPD["last_check"] = int(time.time())
            if j.get("error"):
                AUTO_UPD["last_result"] = "检查失败: " + j["error"]
                AUTO_UPD["next_try"] = time.time() + 1800
                time.sleep(60)
                continue
            if not j.get("has_update"):
                AUTO_UPD["last_result"] = "已是最新 (%s)" % APP_VERSION
                AUTO_UPD["next_try"] = time.time() + 1800
                time.sleep(60)
                continue
            AUTO_UPD["last_result"] = "发现 v%s, 等待空闲后自动升级" % j.get("latest")
            for _ in range(30):          # 最多等 30 分钟的空闲窗口
                if _update_window_ok():
                    break
                time.sleep(60)
            if not _update_window_ok():
                AUTO_UPD["next_try"] = time.time() + 1800
                time.sleep(60)
                continue
            ok, msg = ota_apply()
            AUTO_UPD["last_apply"] = int(time.time())
            AUTO_UPD["last_result"] = ("自动升级: " if ok else "自动升级失败: ") + str(msg)
            if ok:
                time.sleep(30)           # ota_apply 已安排 1.2s 后重启, 进程会被替换
            AUTO_UPD["next_try"] = time.time() + 1800
            time.sleep(60)
        except Exception as ex:
            AUTO_UPD["last_result"] = "自动更新异常: %s" % ex
            AUTO_UPD["next_try"] = time.time() + 1800
            time.sleep(120)











THEME_HEAD = r"""<meta name="color-scheme" content="light dark">
<script>
const STYLE_KEY = 'tsf_style';
const STYLE_LIST = ['default', 'apple', 'claude', 'pixel'];
const systemDarkTheme = window.matchMedia && matchMedia('(prefers-color-scheme: dark)');
let themeMode = 'auto', initialStyle = '__DEVICE_STYLE__';
try {
  const savedMode = localStorage.getItem('tsf_theme');
  if (savedMode === 'light' || savedMode === 'dark') themeMode = savedMode;
  const savedStyle = localStorage.getItem(STYLE_KEY);
  if (STYLE_LIST.includes(savedStyle)) initialStyle = savedStyle;
} catch (e) {}
function paintTheme() {
  document.documentElement.dataset.theme = themeMode === 'auto'
    ? (systemDarkTheme && systemDarkTheme.matches ? 'dark' : 'light') : themeMode;
}
function cycleTheme() {
  themeMode = { auto:'light', light:'dark', dark:'auto' }[themeMode];
  try { localStorage.setItem('tsf_theme', themeMode); } catch (e) {}
  paintTheme();
  if (typeof updateThemeButton === 'function') updateThemeButton();
}
paintTheme();
if (initialStyle !== 'default') document.documentElement.dataset.style = initialStyle;
if (systemDarkTheme) {
  const followSystem = () => { if (themeMode === 'auto') paintTheme(); };
  if (systemDarkTheme.addEventListener) systemDarkTheme.addEventListener('change', followSystem);
  else if (systemDarkTheme.addListener) systemDarkTheme.addListener(followSystem);
}
</script><style>
:root, .stylepick [data-style="default"]:not(.on) .sw {
  color-scheme: dark;
  --bg:#151d25; --headbg:#1b2630; --panel:#1b2630; --panel2:#243340; --chipbg:#243340;
  --line:#344653; --line2:#2a3b48; --text:#e5edf3; --muted:#a4b5c2; --muted2:#96aab9;
  --accent:#1598ba; --accent-text:#70c6dd; --blue:#53b3d2; --selected:#173d4c; --danger:#db6565; --danger-text:#ffa6a6;
  --shadow:none; --headline:#ffffff0d;
  /* 播放器子页面专用 */
  --stage:#0d1117;                        /* 视频区域始终深色, 两种主题都不变 */
  --amberbg:rgba(245,158,11,.14); --amber:#eab063; --amberline:rgba(245,158,11,.22);
}
html[data-theme="light"], html[data-theme="light"] .stylepick [data-style="default"]:not(.on) .sw {
  color-scheme: light;
  --bg:#f4f8fb; --headbg:#fff; --panel:#fff; --panel2:#edf4f8; --chipbg:#edf4f8;
  --line:#dce5eb; --line2:#e8eef2; --text:#1e2933; --muted:#536878; --muted2:#596d7c;
  --accent:#087fa1; --accent-text:#086782; --blue:#087fa1; --selected:#e6f3f8; --danger:#b33b3b; --danger-text:#9f3039;
  --shadow:none; --headline:#0f172a0d;
  --amberbg:rgba(245,158,11,.16); --amber:#9a5b00; --amberline:rgba(245,158,11,.34);
}
html[data-style="apple"], .stylepick [data-style="apple"]:not(.on) .sw {
  --bg:#f5f5f7; --headbg:rgba(255,255,255,.78); --panel:#ffffff; --panel2:#f0f0f2; --chipbg:#ffffff;
  --line:#e6e6eb; --line2:#d6d6dc; --text:#1d1d1f; --muted:#606067; --muted2:#65656a;
  --accent:#ff3b30; --blue:#0071e3; --shadow:0 1px 2px #00000008, 0 10px 28px #0000000f; --headline:#00000000;
  --accent-text:#a7302c; --selected:#fceae9;
}
html[data-style="apple"][data-theme="dark"], html[data-theme="dark"] .stylepick [data-style="apple"]:not(.on) .sw {
  --bg:#000000; --headbg:rgba(28,28,30,.78); --panel:#1c1c1e; --panel2:#2c2c2e; --chipbg:#1c1c1e;
  --line:#2c2c2e; --line2:#3a3a3c; --text:#f5f5f7; --muted:#a1a1a6; --muted2:#a0a0a7;
  --accent:#ff453a; --blue:#0a84ff; --shadow:0 10px 28px #00000066; --headline:#ffffff00;
  --accent-text:#ff9b92; --selected:#39282b;
}
html[data-style="claude"], .stylepick [data-style="claude"]:not(.on) .sw {
  --bg:#faf9f5; --headbg:rgba(250,249,245,.86); --panel:#ffffff; --panel2:#f2efe7; --chipbg:#fffdf8;
  --line:#e8e3d7; --line2:#ddd6c8; --text:#1f1e1d; --muted:#6b6862; --muted2:#67635a;
  --accent:#c96442; --blue:#b8563a; --shadow:0 1px 0 #00000006; --headline:#00000000;
  --accent-text:#954127; --selected:#f6e9df;
}
html[data-style="claude"][data-theme="dark"], html[data-theme="dark"] .stylepick [data-style="claude"]:not(.on) .sw {
  --bg:#1f1e1d; --headbg:rgba(31,30,29,.86); --panel:#262521; --panel2:#302e29; --chipbg:#262521;
  --line:#35322c; --line2:#423e36; --text:#f0eee6; --muted:#a8a49a; --muted2:#a39f94;
  --accent:#d97757; --blue:#d97757; --shadow:none; --headline:#ffffff00;
  --accent-text:#efa88d; --selected:#3d3029;
}
html[data-style="pixel"], .stylepick [data-style="pixel"]:not(.on) .sw {
  color-scheme: dark;
  --bg:#1a1c2c; --headbg:#1a1c2c; --panel:#242947; --panel2:#2d3355; --chipbg:#242947;
  --line:#414a78; --line2:#525c8f; --text:#f2f3f7; --muted:#a6abcc; --muted2:#a5abcf;
  --accent:#ff004d; --blue:#29adff; --shadow:4px 4px 0 #0a0b12; --headline:#00000000;
  --accent-text:#ff87aa; --selected:#382736;
  --pxshadow:#0a0b12; --pxhi:#ffec27; --pxink:#1a1c2c; --pxdot:#2b3152;
  --amberbg:rgba(255,236,39,.16); --amber:#ffec27; --amberline:#ffec27;
}
/* 浅色: 纸白面板 + 深靛硬边框, 像 8-bit 游戏说明书; 蓝在浅底上要压深一档才够对比 */
html[data-style="pixel"][data-theme="light"], html[data-theme="light"] .stylepick [data-style="pixel"]:not(.on) .sw {
  color-scheme: light;
  --bg:#f4f4f4; --headbg:#ffffff; --panel:#ffffff; --panel2:#f2f2f4; --chipbg:#ffffff;
  --line:#1a1c2c; --line2:#1a1c2c; --text:#1a1c2c; --muted:#5c6284; --muted2:#626783;
  --accent:#ff004d; --blue:#0074c9; --shadow:4px 4px 0 #1a1c2c; --headline:#00000000;
  --accent-text:#b00043; --selected:#f8e7ed;
  --pxshadow:#1a1c2c; --pxhi:#ffec27; --pxink:#1a1c2c; --pxdot:#dfe1ea;
  --amberbg:rgba(255,236,39,.42); --amber:#7a5f00; --amberline:#c2a000;
}
html { background-color:var(--bg); overflow-y:auto; scrollbar-gutter:stable; }
html.overlay-open { overflow-y:auto; scrollbar-gutter:stable; overscroll-behavior:none; }
:is(:root:fullscreen,:root:-webkit-full-screen,:root:has(.player.expanded)) { overflow:hidden; scrollbar-gutter:auto; }
</style>"""


def _load_html_template():
    """Load HTML shell from static/index.html and inline THEME_HEAD (anti-FOUC)."""
    for p in _static_search_paths("index.html"):
        try:
            if os.path.isfile(p) and os.path.getsize(p) > 0:
                with open(p, encoding="utf-8") as f:
                    return f.read().replace("__THEME_HEAD__", THEME_HEAD)
        except OSError:
            pass
    return ""


HTML = _load_html_template()


_PREPARE_CARD_MOD = None
_CARD_CACHE = {"t": 0.0, "mount": None, "state": None, "blkid": {}}
_CARD_CACHE_LOCK = threading.Lock()
_CARD_VIRTUAL_PREFIXES = ("loop", "ram", "zram", "mtd", "dm-", "nbd", "sr", "fd", "md", "pmem")


def _path_under(path, root):
    if not path or not root:
        return False
    p = os.path.normpath(str(path)).replace("\\", "/")
    r = os.path.normpath(str(root)).replace("\\", "/").rstrip("/")
    return p == r or p.startswith(r + "/")


def _card_fs_path(logical_path):
    """Map logical POSIX mount path under CARD_ROOT (no-op when CARD_ROOT is '/')."""
    if str(CARD_ROOT).replace("\\", "/") == "/":
        return str(logical_path)
    p = str(logical_path)
    if p.startswith("/") and not p.startswith(str(CARD_ROOT)):
        return str(CARD_ROOT / p.lstrip("/"))
    return p


def _invalidate_card_cache():
    with _CARD_CACHE_LOCK:
        _CARD_CACHE["t"] = 0.0
        _CARD_CACHE["mount"] = None
        _CARD_CACHE["state"] = None
        _CARD_CACHE["blkid"] = {}


def _load_prepare_card():
    global _PREPARE_CARD_MOD
    if _PREPARE_CARD_MOD is not None:
        return _PREPARE_CARD_MOD
    base = Path(__file__).resolve().parent
    for cand in (base / "prepare-card.py", base / "scripts" / "prepare-card.py"):
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("tsf_prepare_card", cand)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _PREPARE_CARD_MOD = mod
            return mod
    return None


def _parse_proc_mounts(root=None):
    base = Path(root) if root is not None else CARD_ROOT
    mounts = []
    try:
        text = (base / "proc/mounts").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return mounts
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 4:
            mounts.append({
                "source": parts[0],
                "target": parts[1],
                "fstype": parts[2],
                "options": parts[3].split(","),
            })
    return mounts


def _effective_storage_layout():
    mode = (globals().get("STORAGE_MODE") or os.environ.get("TSF_STORAGE_MODE", "")).strip().lower()
    if mode == "internal":
        return "internal", {"img": "internal", "archive": "internal", "cache": "internal"}
    if mode == "hybrid":
        img_val = globals().get("IMG") or os.environ.get("TSF_IMG", "")
        cache_val = os.environ.get("TSF_CACHE", "")
        roles = {
            "img": os.environ.get("TSF_IMG_POOL", "").strip().lower() or ("card" if _path_under(img_val, CARD_MNT) else "internal"),
            "archive": os.environ.get("TSF_ARCHIVE_POOL", "").strip().lower() or ("card" if _path_under(ARCHIVE, CARD_MNT) else "internal"),
            "cache": os.environ.get("TSF_CACHE_POOL", "").strip().lower() or ("card" if _path_under(cache_val, CARD_MNT) else "internal"),
        }
        try:
            return storage_allocation.normalize_storage_layout("hybrid", roles)
        except ValueError:
            return "hybrid", {"img": "internal", "archive": "card", "cache": "internal"}
    return "card", {"img": "card", "archive": "card", "cache": "card"}


def _uses_external_card():
    if not (CARD_ROOT / "proc/mounts").is_file():
        return False
    mode, _ = _effective_storage_layout()
    if mode == "internal":
        return False
    if mode == "hybrid":
        return True
    img_val = globals().get("IMG") or os.environ.get("TSF_IMG", "")
    return bool(CARD_UUID or _path_under(img_val, CARD_MNT) or _path_under(ARCHIVE, CARD_MNT))


def _mounted_card_info():
    """Return dict for external ext4 card mounted at CARD_MNT, or None if absent/unmounted/mismatched."""
    if not _uses_external_card():
        return {"device": "", "mountpoint": CARD_MNT, "fstype": "local", "uuid": "", "label": "", "external": False}
    mounts = _parse_proc_mounts(CARD_ROOT)
    entry = next((m for m in mounts if m["target"] == CARD_MNT), None)
    if not entry:
        return None
    if entry["fstype"] != "ext4" or "rw" not in entry["options"]:
        return None
    src = entry["source"]
    if not src.startswith("/dev/"):
        return None
    dev_name = os.path.basename(src)
    if dev_name.startswith(_CARD_VIRTUAL_PREFIXES):
        return None
    uuid = ""
    label = ""
    pc = _load_prepare_card()
    if pc is not None:
        bkey = (src, entry["target"], entry["fstype"], tuple(entry["options"]), str(CARD_ROOT), id(pc.probe_blkid))
        with _CARD_CACHE_LOCK:
            b_hit = _CARD_CACHE["blkid"].get(bkey)
        if b_hit is not None:
            uuid, label = b_hit
        else:
            info = pc.probe_blkid(src)
            uuid = info.get("uuid", "")
            label = info.get("label", "")
            with _CARD_CACHE_LOCK:
                if len(_CARD_CACHE["blkid"]) > 8:
                    _CARD_CACHE["blkid"].clear()
                _CARD_CACHE["blkid"][bkey] = (uuid, label)
    if CARD_UUID and uuid and uuid != CARD_UUID:
        return None
    total_bytes = free_bytes = 0
    try:
        mnt_fs_path = CARD_MNT if CARD_ROOT == Path("/") else str(CARD_ROOT / CARD_MNT.lstrip("/"))
        if os.path.isdir(mnt_fs_path):
            usage = shutil.disk_usage(mnt_fs_path)
            total_bytes, free_bytes = usage.total, usage.free
        elif os.path.isdir(CARD_MNT):
            usage = shutil.disk_usage(CARD_MNT)
            total_bytes, free_bytes = usage.total, usage.free
    except OSError:
        pass
    gib = float(1 << 30)
    return {
        "device": src,
        "mountpoint": CARD_MNT,
        "fstype": "ext4",
        "uuid": uuid or CARD_UUID,
        "label": label,
        "external": True,
        "total_bytes": total_bytes,
        "free_bytes": free_bytes,
        "size_gib": round(total_bytes / gib, 1) if total_bytes else 0,
        "free_gib": round(free_bytes / gib, 1) if free_bytes else 0,
    }


def _storage_mount_ready():
    if not _uses_external_card():
        return True
    now = time.monotonic()
    with _CARD_CACHE_LOCK:
        if now - _CARD_CACHE["t"] < 1.5 and _CARD_CACHE["mount"] is not None:
            return bool(_CARD_CACHE["mount"])
    info = _mounted_card_info()
    with _CARD_CACHE_LOCK:
        _CARD_CACHE["t"] = now
        _CARD_CACHE["mount"] = info or False
    return bool(info)


def storage_card_ready():
    mode, _ = _effective_storage_layout()
    img_val = globals().get("IMG") or os.environ.get("TSF_IMG", "")
    if mode == "internal":
        return bool(img_val and os.path.isfile(img_val))
    if not _storage_mount_ready():
        return False
    if _uses_external_card():
        return bool(img_val and os.path.isfile(img_val))
    return True


def storage_card_state_code():
    if storage_card_ready():
        return "ready"
    if _storage_mount_ready():
        return "card_mounted_no_image"
    now = time.monotonic()
    with _CARD_CACHE_LOCK:
        if now - _CARD_CACHE["t"] < 5.0 and _CARD_CACHE["state"]:
            return _CARD_CACHE["state"]
    state = "no_card"
    pc = _load_prepare_card()
    if pc is not None:
        try:
            cards = pc.discover_cards(root=CARD_ROOT, data_mount=CARD_MNT)
            usable = [c for c in cards if c.get("safe_to_format")]
            if any(c.get("status") == "mountable_ext4" for c in usable):
                state = "mountable_ext4"
            elif any(c.get("status") == "needs_format" for c in usable):
                state = "needs_format"
        except Exception:
            pass
    with _CARD_CACHE_LOCK:
        _CARD_CACHE["state"] = state
    return state


def ensure_dirs():
    if not _storage_mount_ready():
        return
    for d in (SKIN_DIR, AUDIO_Q, AUDIO_DONE, FILES_DIR, ARCHIVE):
        os.makedirs(d, exist_ok=True)
    for c in CATS:
        os.makedirs(os.path.join(ARCHIVE, c), exist_ok=True)


def safe_name(name):
    name = os.path.basename(name or "")
    return name if re.match(r'^[\w\-. ]{1,80}$', name) else None


@lru_cache(maxsize=4096)
def movie_duration(path, size, mtime_ns):
    """Read only MP4 box headers; size and modification time invalidate the cache."""
    try:
        with open(path, "rb") as stream:
            return image_media.mp4_duration_from_stream(stream, size)
    except (OSError, ValueError, struct.error):
        return None


def drive_groups(events):
    """Group existing drive clips by recording continuity and starting date."""
    groups = []
    for event in sorted(events, key=lambda item: item["name"]):
        start = _ev_dt(event["name"])
        duration = max((video.get("duration") or 0 for video in event["videos"]), default=0) or 60
        end = start + datetime.timedelta(seconds=duration) if start else None
        previous = groups[-1] if groups else None
        if (previous is None or start is None or previous["end"] is None
                or event["name"][:10] != previous["events"][0]["name"][:10]
                or start > previous["end"] + datetime.timedelta(seconds=DRIVE_MAX_GAP)):
            groups.append({"events": [event], "end": end})
        else:
            previous["events"].append(event)
            previous["end"] = max(previous["end"], end)
    return list(reversed(groups))


def list_events(category=None, event=None, durations=False, trips=False):
    cats_list = [category] if category in CATS else CATS
    if not storage_card_ready():
        return {c: [] for c in cats_list}
    out = {}
    try:
        locks = recording_locks()
        lock_unknown = False
    except ValueError:
        locks, lock_unknown = set(), True
    for cat in cats_list:
        base = os.path.join(ARCHIVE, cat)
        by_event = {}
        if os.path.isdir(base):
            for name in os.listdir(base):
                d = os.path.join(base, name)
                if (event is not None and name != event) or not os.path.isdir(d):
                    continue
                vids = {}
                total = 0
                try:
                    names = sorted(os.listdir(d))
                except OSError:
                    continue
                for f in names:
                    if f.lower().endswith(".mp4"):
                        cam = f.rsplit("-", 1)[-1][:-4] if "-" in f else f
                        item = {"url": f"/media/{cat}/{name}/{f}", "cam": cam, "f": f, "source": "archive"}
                        try:
                            path = os.path.join(d, f)
                            st = os.stat(path)
                            total += st.st_size
                            if durations or cat == "DriveClips":
                                item["duration"] = movie_duration(path, st.st_size, st.st_mtime_ns)
                                item["revision"] = "%d:%d" % (st.st_size, st.st_mtime_ns)
                                item["size"] = st.st_size
                        except OSError:
                            pass
                        vids[f] = item
                meta = {}
                ej = os.path.join(d, "event.json")
                if os.path.isfile(ej):
                    try:
                        with open(ej, "r", encoding="utf-8", errors="ignore") as jf:
                            meta = json.load(jf)
                    except Exception:
                        meta = {}
                by_event[name] = {"videos": vids, "size": total, "meta": meta, "in_archive": bool(vids)}
        if cat in image_media.CATS:
            img_events = IMAGE_INDEX.list_category(cat, event=event)
            for name, info in img_events.items():
                if event is not None and name != event:
                    continue
                ev = by_event.setdefault(name, {"videos": {}, "size": 0, "meta": {}, "in_archive": False})
                for f, entry in info["videos"].items():
                    if f in ev["videos"]:
                        continue
                    cam = f.rsplit("-", 1)[-1][:-4] if "-" in f else f
                    item = {"url": entry.url, "cam": cam, "f": f, "source": "image"}
                    if durations or cat == "DriveClips":
                        item["duration"] = entry.duration
                        item["revision"] = entry.revision
                        item["size"] = entry.size
                    ev["videos"][f] = item
                    ev["size"] += entry.size
                if not ev["meta"] and info.get("meta"):
                    ev["meta"] = dict(info["meta"])
        events = []
        for name in sorted(by_event, reverse=True):
            ev = by_event[name]
            vids = [ev["videos"][f] for f in sorted(ev["videos"])]
            events.append({"name": name, "videos": vids, "size": ev["size"], "meta": ev["meta"],
                           "in_archive": bool(ev.get("in_archive")),
                           "locked": cat + "/" + name in locks, "lock_unknown": lock_unknown})
        if cat == "DriveClips" and trips:
            summaries = []
            for group in drive_groups(events):
                members = group["events"]
                summaries.append({"name": members[0]["name"], "meta": members[0]["meta"],
                                  "videos": [video for member in members for video in member["videos"]],
                                  "size": sum(member["size"] for member in members),
                                  "clips": [member["name"] for member in members],
                                  "in_archive": any(member.get("in_archive") for member in members),
                                  "locked": any(member["locked"] for member in members),
                                  "lock_unknown": lock_unknown,
                                  "end": group["end"].strftime("%Y-%m-%d_%H-%M-%S") if group["end"] else ""})
            events = summaries
        out[cat] = events
    return out


_EVENTS_SNAP_LOCK = threading.Lock()
_EVENTS_SNAP_GEN = [0]
_EVENTS_SNAP_CACHE = {}
EVENTS_CACHE_TTL = 20.0


def invalidate_events_cache():
    """Invalidate the cached /api/events JSON/gzip/ETag snapshot."""
    with _EVENTS_SNAP_LOCK:
        _EVENTS_SNAP_GEN[0] += 1
        _EVENTS_SNAP_CACHE.clear()


def _events_cache_signature():
    """Cheap directory/lock/image signature (<1ms) to skip full list_events() scans on unchanged /api/events polls."""
    gen = _EVENTS_SNAP_GEN[0]
    if not storage_card_ready():
        return (gen, "not-ready", ARCHIVE, id(list_events))
    locks_path = os.path.join(ARCHIVE, ".recording-locks.json")
    try:
        lst = os.stat(locks_path)
        locks_sig = (lst.st_mtime_ns, lst.st_size)
    except OSError:
        locks_sig = None
    cat_sigs = []
    for cat in CATS:
        base = os.path.join(ARCHIVE, cat)
        try:
            bst = os.stat(base)
            names = sorted(os.listdir(base))
        except OSError:
            cat_sigs.append((cat, None))
            continue
        # Check mtime/nlink of only the newest 2 event folders so rapid camera backfills or event.json writes
        # inside newly created events invalidate immediately without stat'ing hundreds of older clips.
        recent_mtimes = []
        for nm in names[-2:]:
            try:
                nst = os.stat(os.path.join(base, nm))
                recent_mtimes.append((nm, nst.st_mtime_ns, nst.st_nlink))
            except OSError:
                recent_mtimes.append((nm, None))
        cat_sigs.append((cat, bst.st_ino, bst.st_mtime_ns, tuple(names), tuple(recent_mtimes)))
    img_sig = IMAGE_INDEX.snapshot_version() if hasattr(IMAGE_INDEX, "snapshot_version") else None
    return (gen, "ready", ARCHIVE, id(list_events), locks_sig, tuple(cat_sigs), img_sig)


def _get_events_snapshot():
    """Return cached serialized/gzipped /api/events payload + ETags, rebuilding only when signature or TTL expires."""
    sig = _events_cache_signature()
    now = time.monotonic()
    with _EVENTS_SNAP_LOCK:
        entry = _EVENTS_SNAP_CACHE.get("events")
        if entry is not None and entry["sig"] == sig and (now - entry["at"]) < EVENTS_CACHE_TTL:
            return entry
    raw = json.dumps(list_events(trips=True), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    raw_sha = hashlib.sha256(raw).hexdigest()
    gz_body = gzip.compress(raw, compresslevel=4, mtime=0) if len(raw) >= 1024 else None
    etag_id = '"ev-id-' + raw_sha[:24] + '"'
    etag_gz = ('"ev-gz-' + hashlib.sha256(gz_body).hexdigest()[:24] + '"') if gz_body is not None else etag_id
    built = {
        "sig": sig,
        "at": time.monotonic(),
        "raw": raw,
        "gz": gz_body,
        "etag_id": etag_id,
        "etag_gz": etag_gz,
    }
    with _EVENTS_SNAP_LOCK:
        if _EVENTS_SNAP_GEN[0] == sig[0]:
            _EVENTS_SNAP_CACHE["events"] = built
    return built


def recording_gap(before, after, interval, duration):
    """Use a stable camera sequence, otherwise a conservative whole-second clock bound."""
    if not duration or not math.isfinite(duration) or interval <= 0:
        return {"basis": "unknown"}
    clock_gap = interval - duration
    if before and after:
        missing = after["first"] - before["last"] - 1
        first_step, last_step = after["head_step"], before["tail_step"]
        if missing >= 0 and max(first_step, last_step) <= min(first_step, last_step) * 1.2:
            seconds = missing * (first_step + last_step) / 2
            # Filenames have one-second resolution. Reject resets, pauses and unrelated recordings.
            if seconds <= 5 and abs(seconds - clock_gap) <= 1 + max(first_step, last_step) * 2:
                minimum = max(0, missing * min(first_step, last_step) - 2 * max(first_step, last_step))
                return {"basis": "sequence", "seconds": seconds, "minimum": minimum,
                        "missing_frames": missing}
    minimum = clock_gap - 1
    if minimum > 1.5:
        return {"basis": "clock", "seconds": clock_gap, "minimum": minimum}
    return {"basis": "unknown"}


TIMELINE_GAP_LOCK = threading.Lock()


def annotate_timeline_gaps(events, connected=lambda: True, deadline=None, yield_every=0):
    previous = {}
    videos = sorted((video for event in events for video in event["videos"]), key=lambda video: video["f"])
    slow_reads = 0
    for video in videos:
        if not connected():
            return False
        if deadline is not None and time.monotonic() >= deadline:
            return False
        key = video["f"][:19]
        start = _ev_dt(key)
        if not start:
            continue
        info = None
        src = resolve_media_url(video["url"])
        if src:
            t0 = time.monotonic() if (yield_every > 0 or deadline is not None) else 0.0
            try:
                if _is_img(src):
                    info = clip_continuity(src, src.size, src.mtime_ns)
                else:
                    st = os.stat(src)
                    info = clip_continuity(src, st.st_size, st.st_mtime_ns)
            except OSError:
                pass
            if yield_every > 0 and (time.monotonic() - t0) >= 0.003:
                slow_reads += 1
                if slow_reads % yield_every == 0:
                    time.sleep(0.015)
        prior = previous.get(video["cam"])
        if prior:
            prior_video, prior_start, prior_info = prior
            gap = recording_gap(prior_info, info, (start - prior_start).total_seconds(), prior_video.get("duration"))
            video["gap_before"] = dict(gap, previous=prior_video["f"][:19])
        previous[video["cam"]] = (video, start, info)
    return True


def _map_archive(p):
    """前端与深链固定用 /archive/... 作为虚拟前缀; 归档区可配置时映射到实际目录"""
    if ARCHIVE != "/archive" and (p == "/archive" or p.startswith("/archive/")):
        return ARCHIVE + p[len("/archive"):]
    return p


def safe_archive_dir(p):
    """校验目录必须落在归档区内 (防路径逃逸), 返回 realpath 或 None"""
    p = _map_archive((p or "").strip())
    if not p.startswith(ARCHIVE):
        return None
    rp = os.path.realpath(p)
    root = os.path.realpath(ARCHIVE)
    if rp != root and not rp.startswith(root + os.sep):
        return None
    return rp


def safe_archive_path(p):
    """校验文件路径必须落在归档区内且真实存在"""
    p = _map_archive((p or "").strip())
    if not p.startswith(ARCHIVE):
        return None
    rp = os.path.realpath(p)
    if not rp.startswith(os.path.realpath(ARCHIVE) + os.sep) or not os.path.isfile(rp):
        return None
    return rp


# ---------- 车机U盘(镜像)临时管理 ----------
IMG = os.environ.get("TSF_IMG", "/root/teslacam.img")
MNT = os.environ.get("TSF_MNT", "/tmp/teslamnt")
LOOPDEV = os.environ.get("TSF_LOOP", "/dev/loop3")
LOSETUP = os.environ.get("TSF_LOSETUP") or (
    "/opt/mu300/busybox-bin/losetup"
    if os.path.exists("/opt/mu300/busybox-bin/losetup")
    else "losetup"  # 通用发行版走 PATH (util-linux)
)
GADGET_DIR = os.environ.get("TSF_GADGET", "/sys/kernel/config/usb_gadget/linux")
USB_AUTO_DETACH = 300  # 秒, 无操作自动恢复导出
# 跨进程 U 盘互斥: 网页挂载(排他) / tesla-sync.sh(排他) / usb-selfheal.sh(排他) /
# tesla-live-sync.py(共享) 共用同一锁文件; 排他锁在整个挂载周期内持有。
# 设备实测 BusyBox flock 与 Python fcntl.flock 可互锁。
USB_LOCK_FILE = os.environ.get("TSF_USB_LOCK", "/tmp/tsf-usb.lock")

usb_lock = threading.Lock()
usb_attached = False
usb_timer = None
_usb_flock_fd = None

# ---------- 零拷贝直读镜像 (Mode B): RecentClips 零拷贝 + 事件即时可播 ----------
INTERNAL_IMG_TOKEN = os.urandom(24).hex()
_BOUND_PORT = [PORT]
IMAGE_INDEX = image_media.ImageIndex(
    lambda: IMG,
    busy_fn=lambda: storage_busy(),
    mounted_fn=lambda: usb_attached or os.path.ismount(MNT),
    ttl=float(os.environ.get("TSF_IMG_INDEX_TTL", "5.0")),
)


def _is_img(src):
    return isinstance(src, image_media.ImageEntry)


def _source_tag(src):
    return "image" if _is_img(src) else "archive"


def _media_size(src):
    return src.size if _is_img(src) else os.path.getsize(src)


def _media_basename(src):
    return src.name if _is_img(src) else os.path.basename(src)


def _media_stat_key(src):
    if _is_img(src):
        return src.cache_id, src.size, src.mtime_ns, src.mtime
    st = os.stat(src)
    return src, st.st_size, st.st_mtime_ns, st.st_mtime


def media_duration(src):
    if _is_img(src):
        return src.duration
    st = os.stat(src)
    return movie_duration(src, st.st_size, st.st_mtime_ns)


def _open_media(src):
    if _is_img(src):
        if not IMAGE_INDEX.verify_entry(src):
            raise FileNotFoundError("镜像卷不可用或已变更")
        return image_media.ImageStream(src)
    return open(src, "rb")


_FASTSTART_CACHE = OrderedDict()
_FASTSTART_LOCK = threading.Lock()
_FASTSTART_CACHE_MAX = 32
_FastStartPlan = getattr(image_media, "FastStartPlan", None)
_FastStartStream = getattr(image_media, "FastStartStream", None)


def _build_faststart_plan(raw_stream, size):
    return image_media.build_faststart_plan(raw_stream, size)


def _open_media_faststart(src, size=None):
    """打开媒体流；若是 moov 在文件尾的 MP4（如特斯拉原画），透明包装为零拷贝 FastStart 流。"""
    raw = _open_media(src)
    try:
        ident, sz, mtime_ns, _ = _media_stat_key(src)
        if size is not None and sz != size:
            return raw
        ckey = (ident, sz, mtime_ns)
    except OSError:
        return raw
    with _FASTSTART_LOCK:
        hit = ckey in _FASTSTART_CACHE
        plan = _FASTSTART_CACHE.get(ckey)
        if hit:
            _FASTSTART_CACHE.move_to_end(ckey)
    if not hit:
        try:
            plan = _build_faststart_plan(raw, sz)
        except Exception:
            plan = None
        with _FASTSTART_LOCK:
            _FASTSTART_CACHE[ckey] = plan
            if len(_FASTSTART_CACHE) > _FASTSTART_CACHE_MAX:
                _FASTSTART_CACHE.popitem(last=False)
    if plan is not None:
        return image_media.FastStartStream(raw, plan)
    raw.seek(0)
    return raw


_ORIG_HLS_CACHE = OrderedDict()
_ORIG_HLS_LOCK = threading.Lock()
_ORIG_HLS_CACHE_MAX = 64
ORIG_HLS_TARGET_SEC = max(0.5, min(6.0, float(os.environ.get("TSF_ORIG_HLS_SEC", "1.5"))))
_OrigHlsIndex = getattr(image_media, "OrigHlsIndex", None)


def _mp4_iter_boxes(buf, start, end):
    return image_media.mp4_iter_boxes(buf, start, end)


def _build_orig_hls_index(raw_stream, size, rev):
    return image_media.build_orig_hls_index(raw_stream, size, rev, target_sec=ORIG_HLS_TARGET_SEC)


def _get_orig_hls_index(src):
    """带 LRU 缓存获取指定 MP4 的无损原画 HLS 切片索引（不可切片时缓存 None）。"""
    ident, sz, mtime_ns, _ = _media_stat_key(src)
    ckey = (ident, sz, mtime_ns)
    with _ORIG_HLS_LOCK:
        hit = ckey in _ORIG_HLS_CACHE
        idx = _ORIG_HLS_CACHE.get(ckey)
        if hit:
            _ORIG_HLS_CACHE.move_to_end(ckey)
    if hit:
        return idx
    rev = hashlib.sha1(("%s|%d|%d" % (ident, sz, mtime_ns)).encode("utf-8", "ignore")).hexdigest()[:16]
    idx = None
    raw = None
    try:
        raw = _open_media(src)
        idx = _build_orig_hls_index(raw, sz, rev)
    except Exception:
        idx = None
    finally:
        if raw is not None:
            try:
                raw.close()
            except Exception:
                pass
    with _ORIG_HLS_LOCK:
        _ORIG_HLS_CACHE[ckey] = idx
        if len(_ORIG_HLS_CACHE) > _ORIG_HLS_CACHE_MAX:
            _ORIG_HLS_CACHE.popitem(last=False)
    return idx


def _build_orig_hls_segment(raw_stream, idx, seg_idx):
    return image_media.build_orig_hls_segment(raw_stream, idx, seg_idx)


def _orig_hls_playlist(idx, file_url, watch="", at=0.0):
    return image_media.orig_hls_playlist(idx, file_url, watch=watch, at=at)


def ffmpeg_input_for(src):
    if not _is_img(src):
        return src
    if not IMAGE_INDEX.verify_entry(src):
        raise FileNotFoundError("镜像卷不可用或已变更")
    uri = src.subfile_uri()
    if uri:
        return uri
    query = urllib.parse.urlencode({
        "cat": src.cat, "ev": src.event, "f": src.name, "tok": INTERNAL_IMG_TOKEN,
    })
    return "http://127.0.0.1:%d/internal/img?%s" % (_BOUND_PORT[0], query)


def playback_media_parts(url):
    path = urllib.parse.unquote(urllib.parse.urlsplit(url or "").path)
    parts = path.split("/")
    if (len(parts) != 5 or parts[:2] != ["", "media"] or parts[2] not in CATS
            or not all(safe_name(p) == p and p not in (".", "..") for p in parts[3:])
            or not parts[-1].lower().endswith(".mp4")):
        return None
    return parts[2], parts[3], parts[4]


def resolve_media_source(cat, event, filename):
    if (cat not in CATS or safe_name(event) != event or event in (".", "..")
            or safe_name(filename) != filename or filename in (".", "..")):
        return None
    fp = safe_archive_path(os.path.join(ARCHIVE, cat, event, filename))
    if fp:
        return fp
    if cat in image_media.CATS:
        entry = IMAGE_INDEX.get_file(cat, event, filename)
        if entry is not None and IMAGE_INDEX.verify_entry(entry):
            return entry
    return None


def resolve_media_url(url):
    parts = playback_media_parts(url)
    if not parts:
        return None
    return resolve_media_source(*parts)


def resolve_archive_media(p):
    fp = safe_archive_path(p)
    if fp:
        return fp
    mapped = _map_archive((p or "").strip())
    norm = os.path.normpath(mapped)
    arc_norm = os.path.normpath(ARCHIVE)
    if not norm.startswith(arc_norm + os.sep):
        return None
    rel = norm[len(arc_norm) + 1:].replace("\\", "/")
    parts = rel.split("/")
    if len(parts) == 3 and parts[0] in image_media.CATS:
        return resolve_media_source(parts[0], parts[1], parts[2])
    return None


def _acquire_usb_flock(exclusive=True):
    """拿跨进程锁, 失败立即返回 False (不排队, 由调用方跳过或重试)"""
    global _usb_flock_fd
    if _usb_flock_fd is not None:
        return True
    fd = None
    try:
        fd = os.open(USB_LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except OSError:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        return False
    _usb_flock_fd = fd
    return True


def _release_usb_flock():
    global _usb_flock_fd
    fd, _usb_flock_fd = _usb_flock_fd, None
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def _udc():
    configured = os.environ.get("TSF_UDC", "").strip()
    if configured:
        return configured if os.path.isdir(os.path.join("/sys/class/udc", configured)) else None
    try:
        return os.listdir("/sys/class/udc")[0]
    except Exception:
        return None


def _gadget_rebind(bind):
    """Switch mass_storage LUN safely under MU300_USB_LOCK so platform watchdog cannot expose IMG while mounted RW."""
    udc = _udc()
    if not udc:
        return False
    udc_path = os.path.join(GADGET_DIR, "UDC")
    lun_path = os.path.join(GADGET_DIR, "functions", "mass_storage.0", "lun.0", "file")
    try:
        with storage_resize._platform_usb_rebind_lock(Path(GADGET_DIR)):
            if os.path.isfile(lun_path):
                with open(udc_path, "w") as f:
                    f.write("")
                time.sleep(0.25)
                with open(lun_path, "w", encoding="utf-8") as f:
                    f.write((IMG + "\n") if bind else "\n")
                # Keep other USB functions (NCM/ADB) alive while LUN is cleared, and restore on attach.
                try:
                    with open(udc_path, "w") as f:
                        f.write(udc)
                except OSError:
                    with open(udc_path, "r") as f:
                        if f.read().strip() != udc:
                            raise
                return True
            with open(udc_path, "w") as f:
                f.write(udc if bind else "")
            return True
    except Exception:
        return False


def usb_attach():
    """临时断开车机读取, 挂载镜像到 MNT (读写). 返回 (ok, msg)"""
    global usb_attached, usb_timer
    if not storage_card_ready():
        return False, "未检测到已就绪的 TF 存储卡，请先在「设置 → 存储分配」挂载或格式化 TF 卡"
    if storage_busy():
        return False, "正在调整 U 盘容量"
    with usb_lock:
        if storage_busy():
            return False, "正在调整 U 盘容量"
        if usb_attached and os.path.ismount(MNT):
            return True, "already"
        # 先拿跨进程锁再动 UDC/LUN: 归档/自愈正在操作镜像时直接让开, 不抢 loop 与挂载点。
        # 在线同步只短暂持共享锁, 等它放开即可, 避免用户偶发"点不动 U盘管理"。
        for _ in range(6):
            if _acquire_usb_flock():
                break
            time.sleep(0.4)
        else:
            return False, "U盘正被其它任务占用 (归档/自愈/同步), 稍后再试"
        try:
            os.makedirs(MNT, exist_ok=True)
        except OSError as ex:
            _release_usb_flock()
            return False, "创建挂载点失败: " + str(ex)
        if not _gadget_rebind(False):
            _release_usb_flock()
            return False, '无法暂停车机 U 盘访问'
        time.sleep(1)
        loop_attached = False
        try:
            with open(IMG, 'rb') as image:
                volume = exfat_volume.detect_volume(image.fileno())
            r = subprocess.run([LOSETUP, '-o', str(volume['offset']), LOOPDEV, IMG],
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError('losetup 失败: ' + r.stderr.strip()[-120:])
            loop_attached = True
            r = subprocess.run(['mount', '-t', 'exfat', LOOPDEV, MNT], capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError('挂载失败: ' + r.stderr.strip()[-120:])
        except (OSError, ValueError, RuntimeError) as exc:
            if loop_attached:
                try:
                    subprocess.run([LOSETUP, '-d', LOOPDEV], capture_output=True)
                except OSError:
                    pass
            _gadget_rebind(True)
            _release_usb_flock()
            return False, '读取 U 盘失败: ' + str(exc)
        usb_attached = True
        IMAGE_INDEX.invalidate()
        # 无操作自动恢复
        if usb_timer:
            usb_timer.cancel()
        usb_timer = threading.Timer(USB_AUTO_DETACH, usb_detach_safe)
        usb_timer.daemon = True
        usb_timer.start()
        return True, "attached"


def usb_detach(allow_busy=False):
    """卸载镜像并恢复车机导出. 返回 (ok, msg)"""
    global usb_attached, usb_timer
    if not allow_busy and storage_busy():
        return False, "正在调整 U 盘容量"
    with usb_lock:
        if not allow_busy and storage_busy():
            return False, "正在调整 U 盘容量"
        if usb_timer:
            usb_timer.cancel()
            usb_timer = None
        if os.path.ismount(MNT):
            subprocess.run(["sync"], capture_output=True)
            for _ in range(3):
                r = subprocess.run(["umount", MNT], capture_output=True, text=True)
                if r.returncode == 0:
                    break
                time.sleep(2)
            else:
                return False, "卸载失败, 有进程占用 " + MNT
        subprocess.run([LOSETUP, "-d", LOOPDEV], capture_output=True)
        _gadget_rebind(True)
        usb_attached = False
        IMAGE_INDEX.invalidate()
        _release_usb_flock()   # 挂载周期结束才释放, 失败路径继续持锁
        return True, "detached"


def usb_detach_safe():
    try:
        ok, msg = usb_detach()
        print("auto detach:", ok, msg)
    except Exception as e:
        print("auto detach error:", e)


def usb_img_age():
    """车机最后一次写U盘镜像距今的秒数; 读不到返回 -1"""
    try:
        return time.time() - os.path.getmtime(IMG)
    except OSError:
        return -1


# ---------- MU300 USB ADB 开关 (不改动启动协调器, 直接复用固件 mu300-usb) ----------
MU300_USB_BIN = os.environ.get("TSF_MU300_USB_BIN", "/opt/mu300/bin/mu300-usb")
MU300_ADBD_BIN = os.environ.get("TSF_MU300_ADBD_BIN", "/opt/mu300/bin/mu300-adbd")
MU300_ADB_CONF = os.environ.get("TSF_MU300_ADB_CONF", "/etc/mu300/adb")
MU300_ADB_AUTH_CONF = os.environ.get("TSF_MU300_ADB_AUTH_CONF", "/etc/mu300/adb_auth")
GADGET_CONFIG = os.environ.get("TSF_GADGET_CONFIG", "c.1")


def _read_text_first(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return f.read().strip()
    except OSError:
        return default


def _adb_f3_path():
    return os.path.join(GADGET_DIR, "configs", GADGET_CONFIG, "f3")


def usb_adb_status():
    """读取 MU300 USB ADB 持久化配置与当前 gadget 挂载状态。"""
    supported = os.path.isfile(MU300_USB_BIN) and os.path.isfile(MU300_ADBD_BIN)
    conf_val = _read_text_first(MU300_ADB_CONF, "")
    # MU300 固件约定: /etc/mu300/adb 缺失时默认开启, 写入 off 才关闭
    enabled = (conf_val != "off") if supported else False
    auth_val = _read_text_first(MU300_ADB_AUTH_CONF, "")
    auth = auth_val if auth_val in ("open", "keys") else ("open" if supported else "")
    active = os.path.lexists(_adb_f3_path()) if supported else False
    udc = _udc()
    udc_state = _read_text_first(os.path.join("/sys/class/udc", udc, "state"), "") if udc else ""
    busy = bool(usb_attached or os.path.ismount(MNT) or storage_busy())
    return {
        "ok": True,
        "supported": supported,
        "enabled": enabled,
        "active": active,
        "auth": auth,
        "usb_busy": busy,
        "udc_state": udc_state,
    }


def usb_adb_set(enable):
    """通过 MU300 原生 mu300-usb 切换 USB ADB 开关, 全程与 U 盘管理/容量调整互斥。"""
    enable = bool(enable)
    st0 = usb_adb_status()
    if not st0["supported"]:
        return False, "当前设备不支持 MU300 USB ADB 开关", st0, 400
    if storage_busy():
        return False, "正在调整 U 盘容量，请稍后再试", st0, 409
    with usb_lock:
        if storage_busy():
            return False, "正在调整 U 盘容量，请稍后再试", usb_adb_status(), 409
        if usb_attached or os.path.ismount(MNT):
            return False, "当前处于车机 U 盘管理模式，请先恢复车机导出后再切换 ADB", usb_adb_status(), 409
        for _ in range(6):
            if _acquire_usb_flock():
                break
            time.sleep(0.4)
        else:
            return False, "U 盘正被其它任务占用（归档/自愈/同步），请稍后再试", usb_adb_status(), 409
        try:
            action = "on" if enable else "off"
            try:
                r = subprocess.run([MU300_USB_BIN, "adb", action], capture_output=True, text=True, timeout=15)
            except (OSError, subprocess.SubprocessError) as ex:
                return False, "执行 mu300-usb 失败: %s" % ex, usb_adb_status(), 500
            if r.returncode != 0:
                detail = (r.stderr or r.stdout or "").strip().splitlines()
                return False, "切换 ADB 失败: %s" % (detail[-1] if detail else ("exit %d" % r.returncode)), usb_adb_status(), 500
            # mu300-usb 在后台重启/停止 mu300-adbd 并重绑 UDC; 持锁等待 gadget 恢复及主机重枚举完成
            f3 = _adb_f3_path()
            udc = _udc()
            udc_file = os.path.join(GADGET_DIR, "UDC")
            udc_state_file = os.path.join("/sys/class/udc", udc, "state") if udc else ""
            rebound_at = None
            for _ in range(28):
                f3_ok = (os.path.lexists(f3) == enable)
                udc_ok = (not udc) or (_read_text_first(udc_file, "") == udc)
                if f3_ok and udc_ok:
                    if not udc_state_file or _read_text_first(udc_state_file, "") == "configured":
                        break
                    if rebound_at is None:
                        rebound_at = time.monotonic()
                    elif time.monotonic() - rebound_at >= 2.0:
                        break
                time.sleep(0.25)
            st = usb_adb_status()
            msg = (
                "已开启 USB ADB（USB 已重连并加载 ADB，重启后保持开启）"
                if enable else
                "已关闭 USB ADB（USB 已重连并移除 ADB，重启/更新后保持关闭）"
            )
            return True, msg, st, 200
        finally:
            _release_usb_flock()


# ---------- 车机U盘「幽灵占用」回收 (位图自愈) ----------
# 深检发现: exFAT 分配位图里会积累「已标记占用、但没有任何目录项引用」的簇 ——
# 缩容/中断写入时代的残留 + 偶发的删除残留。车机和网页据此把死数据当真实占用,
# 容量被幽灵数据慢慢吃掉 (实测曾达 4.5GB), 却没有任何入口能清掉。
# 修法与 Windows chkdsk 同款: 空闲窗口内按规范重走目录树, 收集全部被引用的簇,
# 把位图里未被引用的簇清零 (同簇的 FAT 陈旧项一并归零)。目录项一个不碰。
# 安全窗口与归档同步同款: 车机 10 分钟没写 + 跨进程排他锁 + 短暂停止 USB 导出。
# 默认关闭: 该逻辑尚未完成离线回归, 不该在自动维护循环里改写车机镜像。
# 需要在已有设备上手动启用时, 在启动环境里显式设 TSF_RECLAIM_MIN_MB=1024 等正值。
RECLAIM_MIN_MB = int(os.environ.get("TSF_RECLAIM_MIN_MB", "0"))       # 0=关闭; >0 时才动手
RECLAIM_IDLE_S = int(os.environ.get("TSF_RECLAIM_IDLE_S", "600"))    # 与 tesla-sync.sh 的空闲门槛一致
RECLAIM_EVERY_S = 4 * 3600                                            # 两次回收至少间隔 4 小时
_reclaim_ts = [0.0]


def _exf_collect_refs(fd):
    """只读按 exFAT 规范走一遍目录树（统一委托 exfat_volume.collect_refs）。"""
    return exfat_volume.collect_refs(fd)


def _exf_bitmap_bytes(fd, bm_chain, g):
    return exfat_volume.bitmap_bytes(fd, bm_chain, g)


def _exf_orphan_count(bm_data, refs, g):
    """位图标记了、但目录树没引用的簇数"""
    return exfat_volume.orphan_count(bm_data, refs, g)


def reclaim_ghost_allocations():
    """回收位图里的幽灵占用。返回释放的字节数 (0 = 本次没动手)。"""
    if storage_busy() or RECLAIM_MIN_MB <= 0 or not os.path.exists(IMG):
        return 0
    now = time.time()
    if now - _reclaim_ts[0] < RECLAIM_EVERY_S:
        return 0
    # 网页正在管理U盘(镜像已挂载)时不掺和; 车机最近还在写时不动刀
    if os.path.ismount(MNT):
        return 0
    if usb_img_age() < RECLAIM_IDLE_S:
        return 0
    # 第一遍: 不打扰车机的只读探查, 先量出幽灵量够不够门槛
    try:
        fd = os.open(IMG, os.O_RDONLY)
        try:
            refs, bm_chain, fat, g = _exf_collect_refs(fd)
            bm_data = _exf_bitmap_bytes(fd, bm_chain, g)
            ghosts = _exf_orphan_count(bm_data, refs, g)
        finally:
            os.close(fd)
    except Exception as e:
        print("reclaim probe skip:", e)
        return 0
    if ghosts * g["csz"] < RECLAIM_MIN_MB * 1048576:
        return 0
    # 够门槛: 走与归档同步同款的安全窗口 (进程内互斥 + 跨进程排他锁 + 停止导出)
    _reclaim_ts[0] = now
    with usb_lock:
        if storage_busy() or os.path.ismount(MNT):
            return 0
        for _ in range(6):
            if _acquire_usb_flock():
                break
            time.sleep(0.4)
        else:
            print("reclaim skip: usb busy (web/archive/selfheal)")
            return 0
        try:
            if not _gadget_rebind(False):
                return 0
            time.sleep(1)
            fd = os.open(IMG, os.O_RDWR)
            try:
                # 停止导出后状态已稳定: 以这一遍的结果为准 (避免用探查时的旧账)
                refs, bm_chain, fat, g = _exf_collect_refs(fd)
                bm_data = _exf_bitmap_bytes(fd, bm_chain, g)
                ghosts = _exf_orphan_count(bm_data, refs, g)
                if ghosts * g["csz"] < RECLAIM_MIN_MB * 1048576:
                    return 0
                # 1) 重写分配位图: 引用簇置位, 其余清零
                nbytes = (g["cl_cnt"] + 7) // 8
                if nbytes > len(bm_chain) * g["csz"]:
                    raise ValueError("bitmap region too small")
                new_bm = bytearray(nbytes)
                for c in refs:
                    new_bm[(c - 2) >> 3] |= 1 << ((c - 2) & 7)
                # 2) 清掉被释放簇上的 FAT 陈旧项, 让 FAT 与位图一致
                cl_max = g["cl_max"]
                dirty = [c for c in range(2, cl_max)
                         if fat[c] != 0 and c not in refs]
                fat_out = None
                if dirty:
                    fat_list = list(fat)
                    for c in dirty:
                        fat_list[c] = 0
                    fat_out = struct.pack("<%dI" % len(fat_list), *fat_list)
                # 内容全部在内存备好后再落盘 (避免写一半失败留下半新半旧的位图)
                off = 0
                for c in bm_chain:
                    os.pwrite(fd, bytes(new_bm[off:off + g["csz"]]),
                              (g["heap_off"] + (c - 2) * g["spc"]) * g["bps"])
                    off += g["csz"]
                if fat_out:
                    os.pwrite(fd, fat_out, g["fat_off"] * g["bps"])
                os.fsync(fd)
                IMAGE_INDEX.invalidate()
                print("reclaim: freed %d clusters (%.2f GB), fat cleaned %d"
                      % (ghosts, ghosts * g["csz"] / 1073741824, len(dirty)))
                return ghosts * g["csz"]
            finally:
                os.close(fd)
        except Exception as e:
            print("reclaim error (no write?):", e)
            return 0
        finally:
            _gadget_rebind(True)            # 无论成败都恢复导出
            time.sleep(1)
            _release_usb_flock()



def live_latest(force=False):
    """只读取切换预览所需的最新片段和上一组完整片段 (合并归档与直读镜像)。"""
    base = os.path.join(ARCHIVE, "RecentClips")
    img_recent = IMAGE_INDEX.list_category("RecentClips", force=force)
    group_set = set(name for name in img_recent if re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", name))
    try:
        with os.scandir(base) as dirs:
            for d in dirs:
                if d.is_dir(follow_symlinks=False) and re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", d.name):
                    group_set.add(d.name)
    except OSError:
        pass
    groups = sorted(group_set, reverse=True)
    if not groups:
        return "", 0.0, [], "", []
    first = None
    newest = 0.0
    complete = []
    for name in groups:
        vmap = {}
        modified = 0.0
        try:
            with os.scandir(os.path.join(base, name)) as files:
                for entry in files:
                    f = entry.name
                    if not f.lower().endswith(".mp4") or not safe_name(f) or not entry.is_file(follow_symlinks=False):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if st.st_size <= 0:
                        continue
                    modified = max(modified, st.st_mtime)
                    vmap[f] = {"url": f"/media/RecentClips/{name}/{f}", "cam": cam_of(f), "f": f, "source": "archive"}
        except OSError:
            pass
        img_ev = img_recent.get(name)
        if img_ev:
            for f, entry in img_ev["videos"].items():
                if f in vmap or not safe_name(f):
                    continue
                modified = max(modified, float(entry.mtime or 0))
                vmap[f] = {"url": entry.url, "cam": cam_of(f), "f": f, "source": "image"}
        if not vmap:
            continue
        videos = [vmap[f] for f in sorted(vmap)]
        clip = {"name": name, "videos": videos}
        if first is None:
            first, newest = clip, modified
        if set(CAM_ORDER4).issubset(v["cam"] for v in videos):
            complete.append(clip)
            if len(complete) == 2:
                break
    if first:
        return first["name"], newest, complete or [first], groups[-1], [v["cam"] for v in first["videos"]]
    return "", 0.0, [], "", []


def usb_real(p):
    """校验镜像内相对路径, 返回挂载点下真实绝对路径或 None"""
    p = (p or "").strip().strip("/")
    if not p:
        return MNT
    rp = os.path.realpath(os.path.join(MNT, p))
    if rp != MNT and not rp.startswith(MNT + "/"):
        return None
    return rp


# ---------- 文件管理器: 批量操作 (多选删除/移动/复制/重命名) ----------
def recording_locks():
    try:
        with open(os.path.join(ARCHIVE, ".recording-locks.json"), encoding="utf-8") as stream:
            values = json.load(stream)
        if not isinstance(values, list) or not all(
                isinstance(key, str) and len(key.split('/')) == 2
                and key.split('/')[0] in ("SentryClips", "SavedClips", "DriveClips", "RecentClips")
                and _fm_name(key.split('/')[1]) for key in values):
            raise ValueError()
        return set(values)
    except FileNotFoundError:
        return set()
    except (OSError, ValueError):
        raise ValueError("无法读取录像锁定状态")


def _atomic_copy_image_event_to_archive(cat, item):
    """Atomically materialize an image event (videos + event.json) into ARCHIVE/<cat>/<item>."""
    img_files = IMAGE_INDEX.get_event_files(cat, item)
    meta_entry = IMAGE_INDEX.get_event_meta_entry(cat, item)
    cat_dir = os.path.join(ARCHIVE, cat)
    os.makedirs(cat_dir, exist_ok=True)
    evdir = os.path.join(cat_dir, item)
    copied = False
    if not os.path.isdir(evdir):
        if not img_files and meta_entry is None:
            return False
        staging = tempfile.mkdtemp(dir=cat_dir, prefix=".lock-copy-")
        try:
            for fname, entry in img_files.items():
                IMAGE_INDEX.copy_to_file(entry, os.path.join(staging, fname))
                copied = True
            if meta_entry is not None:
                IMAGE_INDEX.copy_to_file(meta_entry, os.path.join(staging, "event.json"))
            storage_allocation.sync_directory(staging)
            os.rename(staging, evdir)
            storage_allocation.sync_directory(cat_dir)
        finally:
            if os.path.isdir(staging):
                shutil.rmtree(staging, ignore_errors=True)
        return copied
    for fname, entry in img_files.items():
        dest = os.path.join(evdir, fname)
        if not os.path.isfile(dest):
            fd, tmp = tempfile.mkstemp(dir=evdir, prefix=".lock-part-")
            os.close(fd)
            try:
                IMAGE_INDEX.copy_to_file(entry, tmp)
                os.replace(tmp, dest)
                copied = True
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
    if meta_entry is not None:
        mdest = os.path.join(evdir, "event.json")
        if not os.path.isfile(mdest):
            fd, tmp = tempfile.mkstemp(dir=evdir, prefix=".lock-meta-")
            os.close(fd)
            try:
                IMAGE_INDEX.copy_to_file(meta_entry, tmp)
                os.replace(tmp, mdest)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
    if copied:
        storage_allocation.sync_directory(evdir)
    return copied


def recording_action(body):
    """Manage the exact event/trip the user saw, serialized with quota cleanup."""
    if not isinstance(body, dict):
        raise ValueError("参数错误")
    cat, name, action = (body.get(key) for key in ("cat", "event", "action"))
    if cat not in ("SentryClips", "SavedClips", "DriveClips", "RecentClips") or action not in ("lock", "delete"):
        raise ValueError("此录像不支持该操作")
    if not isinstance(name, str) or not _fm_name(name):
        raise ValueError("录像无效")
    with _storage_edit_lock:
        if storage_busy():
            raise ValueError("正在调整存储容量，请稍后重试")
        events = list_events(cat, trips=True)[cat]
        event = next((item for item in events if item["name"] == name), None)
        if not event:
            raise ValueError("录像不存在，请刷新列表")
        names = event.get("clips", [name])
        if body.get("clips") != names:
            raise ValueError("录像片段已变化，请重新打开后操作")
        paths = [os.path.join(ARCHIVE, cat, item) for item in names]
        if any(os.path.realpath(path) != os.path.abspath(path) for path in paths):
            raise ValueError("录像路径无效")
        keys = {cat + '/' + item for item in names}
        locks = recording_locks()
        def _has_archive_video(path):
            try:
                return os.path.isdir(path) and any(f.lower().endswith(".mp4") for f in os.listdir(path))
            except OSError:
                return False

        if action == "lock":
            locked = body.get("locked")
            if not isinstance(locked, bool):
                raise ValueError("锁定参数错误")
            was_in_archive = any(_has_archive_video(path) for path in paths)
            copied_from_image = False
            if locked:
                need_bytes = 0
                if cat in ("SentryClips", "SavedClips", "RecentClips"):
                    # 锁定仍在镜像中未归档的录像时, 先计算待拷贝字节数
                    for item in names:
                        evdir = os.path.join(ARCHIVE, cat, item)
                        img_files = IMAGE_INDEX.get_event_files(cat, item)
                        for fname, entry in img_files.items():
                            if not os.path.isfile(os.path.join(evdir, fname)):
                                need_bytes += max(0, int(getattr(entry, "size", 0) or 0))
                        meta_entry = IMAGE_INDEX.get_event_meta_entry(cat, item)
                        if meta_entry is not None and not os.path.isfile(os.path.join(evdir, "event.json")):
                            need_bytes += max(0, int(getattr(meta_entry, "size", 0) or 0))
                # 全分类统一校验归档锁定配额（含 DriveClips 及已落归档区的未锁定录像），避免锁定写爆归档上限
                if ARCHIVE_TOTAL_GB > 0:
                    budget = int(round(float(ARCHIVE_TOTAL_GB) * (1 << 30)))
                    reserve = min(1 << 30, int(budget * 0.1)) if ARCHIVE_TOTAL_GB >= 2.0 else 0
                    locked_after_existing = storage_allocation.locked_usage(ARCHIVE, locks | keys)
                    if locked_after_existing + need_bytes > budget - reserve:
                        raise ValueError("归档区已锁定空间接近上限，请先解锁删除部分录像或调大归档容量")
                if need_bytes > 0 and cat in ("SentryClips", "SavedClips", "RecentClips"):
                    avail_mb = free_mb(ARCHIVE)
                    need_mb = (need_bytes + (1 << 20) - 1) // (1 << 20)
                    if 0 <= avail_mb and avail_mb - need_mb < FREE_MIN_MB:
                        _evict_res_cache_for_space(FREE_MIN_MB + need_mb)
                        roll_archive_total()
                        avail_mb = free_mb(ARCHIVE)
                        if 0 <= avail_mb and avail_mb - need_mb < FREE_MIN_MB:
                            raise ValueError("归档区可用空间不足，请先解锁删除部分录像或调大归档容量")
                if cat in ("SentryClips", "SavedClips", "RecentClips"):
                    for item in names:
                        if _atomic_copy_image_event_to_archive(cat, item):
                            copied_from_image = True
                    if copied_from_image:
                        with _ARC_SIZE_LOCK:
                            _ARC_SIZE_CACHE["t"] = None
            locks = locks | keys if locked else locks - keys
            storage_allocation.save(sorted(locks), os.path.join(ARCHIVE, ".recording-locks.json"))
            invalidate_events_cache()
            in_archive = was_in_archive or copied_from_image or any(_has_archive_video(path) for path in paths)
            msg = "已锁定" if locked else "已解锁"
            return dict(ok=True, locked=locked, in_archive=in_archive, msg=msg)
        if locks & keys:
            raise ValueError("请先解锁录像")
        if not any(_has_archive_video(path) for path in paths):
            raise ValueError("该录像为只读 U 盘直读，无法直接删除")
        # The synchronizer reads tombstones inside its shared USB lock. Taking
        # the exclusive lock prevents an in-flight copy from reviving deletion.
        with usb_lock:
            if usb_attached or _usb_flock_fd is not None or not _acquire_usb_flock():
                raise ValueError("录像正在同步，请稍后重试")
            done = 0
            removing = False
            try:
                if cat == "DriveClips":
                    for item in names:
                        if not _tombstone(cat, item):
                            raise OSError("无法保存删除状态")
                removing = True
                for path in paths:
                    if os.path.isdir(path):
                        shutil.rmtree(path)
                    done += 1
                if os.path.isdir(os.path.join(ARCHIVE, cat)):
                    storage_allocation.sync_directory(os.path.join(ARCHIVE, cat))
                still_in_image = (cat in image_media.CATS
                                  and any(bool(IMAGE_INDEX.get_event_files(cat, item)) for item in names))
                msg = "已删除归档副本（车机 U 盘原件保留）" if still_in_image else "已删除"
                return dict(ok=True, done=done, still_in_image=still_in_image, msg=msg)
            except OSError:
                return dict(ok=False, done=done, msg="删除未完成，请刷新后重试")
            finally:
                _release_usb_flock()
                if removing:
                    with _ARC_SIZE_LOCK:
                        _ARC_SIZE_CACHE["t"] = None
                    invalidate_events_cache()


def check_recording_write(paths):
    """Shared by all archive file mutations; callers hold _storage_edit_lock."""
    protected = [os.path.realpath(os.path.join(ARCHIVE, key)) for key in recording_locks()]
    protected.extend(os.path.realpath(os.path.join(ARCHIVE, name)) for name in ('.recording-locks.json', '.pruned'))
    for path in paths:
        source = os.path.realpath(path)
        if any(source == locked or source.startswith(locked + os.sep) or locked.startswith(source + os.sep)
               for locked in protected):
            raise ValueError("请先解锁录像")


def archive_upload(directory, name, data):
    with _storage_edit_lock:
        destination = os.path.join(directory, name)
        check_recording_write([destination])
        os.makedirs(directory, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix='.upload-', dir=directory)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # Do not truncate an inode also linked from a protected drive trip.
            os.replace(temporary, destination)
            storage_allocation.sync_directory(directory)
            invalidate_events_cache()
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def archive_delete_file(path):
    with _storage_edit_lock:
        check_recording_write([path])
        os.remove(path)
        invalidate_events_cache()


# 清空 TeslaCam 时保留这几个直属目录, 车机继续录制时会直接往里写
FM_KEEP_ROOTS = ("RecentClips", "SavedClips", "SentryClips")


def _fm_name(s):
    """重命名用的安全文件名: 允许中文, 禁止路径分隔符与控制字符"""
    s = (s or "").strip()
    if not s or len(s) > 120 or s in (".", ".."):
        return None
    if "/" in s or "\\" in s or "\x00" in s or any(ord(c) < 32 for c in s):
        return None
    return s


def _fm_root(area):
    """返回该区域根目录的真实绝对路径; 区域不可用返回 None"""
    if area == "usb":
        if not usb_attached or not os.path.ismount(MNT):
            return None
        return os.path.realpath(MNT)
    if area == "archive":
        return os.path.realpath(ARCHIVE)
    return None


def _fm_resolve(area, p, root, must_exist=True):
    """把前端传来的路径解析为 root 内的真实绝对路径; 越界/根目录/不存在返回 None"""
    if area == "usb":
        rp = usb_real((p or "").strip().strip("/"))
        rp = os.path.realpath(rp) if rp else None
    else:
        q = _map_archive((p or "").strip())
        if not q.startswith(ARCHIVE):
            return None
        rp = os.path.realpath(q)
    if not rp or rp == root or not rp.startswith(root + "/"):
        return None
    if must_exist and not os.path.lexists(rp):
        return None
    return rp


def _fm_dest_dir(area, p, root):
    """移动/复制的目标目录, 允许根目录本身; 不存在或越界返回 None"""
    if area == "usb":
        rp = usb_real((p or "").strip().strip("/"))
        rp = os.path.realpath(rp) if rp else None
    else:
        q = _map_archive((p or "").strip())
        if not q.startswith(ARCHIVE):
            return None
        rp = os.path.realpath(q)
    if not rp or (rp != root and not rp.startswith(root + "/")) or not os.path.isdir(rp):
        return None
    return rp


def _fm_purge_teslacam(root):
    """清空 TeslaCam 内全部录像, 保留 TeslaCam 与三个标准直属目录, 不动其他根目录"""
    base = usb_real("TeslaCam")
    base = os.path.realpath(base) if base else None
    if not base or not base.startswith(root + "/") or not os.path.isdir(base):
        return False, "TeslaCam 目录不存在", 0, [], {}
    stat = {"n": 0, "freed": 0}

    def walk(d, top=False):
        try:
            entries = os.listdir(d)
        except OSError:
            return
        for e in entries:
            p = os.path.join(d, e)
            try:
                if os.path.isdir(p) and not os.path.islink(p):
                    walk(p)
                    if not (top and e in FM_KEEP_ROOTS):
                        try:
                            os.rmdir(p)
                        except OSError:
                            pass
                else:
                    sz = os.path.getsize(p)
                    os.remove(p)
                    stat["n"] += 1
                    stat["freed"] += sz
            except OSError:
                pass

    walk(base, top=True)
    subprocess.run(["sync"], capture_output=True)
    freed = stat["freed"]
    if freed >= 1073741824:
        sz = "%.2f GB" % (freed / 1073741824.0)
    elif freed >= 1048576:
        sz = "%.1f MB" % (freed / 1048576.0)
    else:
        sz = "%.1f KB" % (freed / 1024.0)
    msg = "已清空 TeslaCam: 删除 %d 个文件, 释放 %s (其他根目录未改动)" % (stat["n"], sz)
    return True, msg, stat["n"], [], {"freed": freed}


def fm_action(area, op, items, dest, name):
    """文件管理器批量操作入口, 返回 (ok, msg, done, failed, extra)"""
    root = _fm_root(area)
    if not root:
        return False, ("车机U盘未连接, 请先点「连接车机U盘」" if area == "usb" else "区域参数错误"), 0, [], {}
    if op == "purge_teslacam":
        if area != "usb":
            return False, "清空 TeslaCam 仅在车机U盘区域可用", 0, [], {}
        return _fm_purge_teslacam(root)
    if not isinstance(items, list) or not items:
        return False, "没有选中任何文件", 0, [], {}
    if len(items) > 200:
        return False, "单次最多操作 200 项", 0, [], {}

    srcs = []
    for it in items:
        rp = _fm_resolve(area, str(it), root)
        if not rp:
            return False, "路径无效或不存在: %s" % it, 0, [], {}
        srcs.append(rp)
    # 父目录先于子项处理时子项会消失, 按深度降序删更稳
    srcs.sort(key=lambda x: x.count(os.sep), reverse=True)
    if area == "archive" and op in ("delete", "move", "rename"):
        try:
            check_recording_write(srcs)
        except ValueError as exc:
            return False, str(exc), 0, [], {}
    done, failed = 0, []

    def fail(s, why):
        failed.append(os.path.basename(s) + ": " + why)

    def finish(msg):
        if area == "usb":
            subprocess.run(["sync"], capture_output=True)
        if done > 0:
            invalidate_events_cache()
        tail = (", %d 项失败" % len(failed)) if failed else ""
        return done > 0, msg + tail, done, failed, {}

    if op == "delete":
        for s in srcs:
            try:
                if os.path.isdir(s) and not os.path.islink(s):
                    shutil.rmtree(s)
                else:
                    os.remove(s)
                done += 1
            except FileNotFoundError:
                done += 1
            except OSError as ex:
                fail(s, ex.strerror or str(ex))
        return finish("已删除 %d 项" % done)

    if op == "rename":
        if len(srcs) != 1:
            return False, "重命名只能选中一项", 0, [], {}
        nn = _fm_name(name)
        if not nn:
            return False, "新名称无效", 0, [], {}
        s = srcs[0]
        d = os.path.join(os.path.dirname(s), nn)
        if os.path.lexists(d):
            return False, "目标名称已存在: " + nn, 0, [], {}
        try:
            os.rename(s, d)
            done = 1
            return finish("已重命名为 " + nn)
        except OSError as ex:
            return False, "重命名失败: " + (ex.strerror or str(ex)), 0, [], {}

    if op in ("move", "copy"):
        dd = _fm_dest_dir(area, dest, root)
        if not dd:
            return False, "目标目录不存在或不在允许范围内", 0, [], {}
        if area == "archive":
            try:
                check_recording_write([os.path.join(dd, os.path.basename(source)) for source in srcs])
            except ValueError as exc:
                return False, str(exc), 0, [], {}
        verb = "移动" if op == "move" else "复制"
        for s in srcs:
            d = os.path.join(dd, os.path.basename(s))
            if os.path.lexists(d):
                fail(s, "目标已存在")
                continue
            if os.path.isdir(s) and (d == s or d.startswith(s + "/")):
                fail(s, "不能%s到自身内部" % verb)
                continue
            try:
                if op == "move":
                    shutil.move(s, d)
                elif os.path.isdir(s):
                    shutil.copytree(s, d, symlinks=True)
                else:
                    shutil.copy2(s, d)
                done += 1
            except (OSError, shutil.Error) as ex:
                fail(s, str(ex)[-80:])
        return finish("已%s %d 项" % (verb, done))

    return False, "未知操作: %s" % op, 0, [], {}


def _range_bounds(hdr, size):
    """解析 Range 头, 返回 (start, end) / None(整体) / 'BAD'(格式错) / 'UNSAT'(越界)
    iOS/Safari 的下载器会先发 bytes=-N (取尾部) 探一下 moov, 必须支持,
    否则连接会被直接掐断, 手机端只会存到前一小段 (表现为"下载下来只有 1 秒")。"""
    if not hdr:
        return None
    m = re.match(r"bytes=(\d*)-(\d*)$", (hdr or "").strip())
    if not m:
        return "BAD"
    a, b = m.group(1), m.group(2)
    if a == "" and b == "":
        return "BAD"
    if a == "":                       # bytes=-N: 最后 N 字节
        n = int(b)
        if n <= 0 or size <= 0:
            return "UNSAT"
        return (max(0, size - n), size - 1)
    start = int(a)
    if start >= size:
        return "UNSAT"
    end = int(b) if b else size - 1
    if end < start:
        return "UNSAT"
    return (start, min(end, size - 1))


def _export_variant(fp, quality, allow_transcode=True):
    if quality not in RES_SCALE:
        return fp
    if not allow_transcode:
        return _variant_path(fp, quality) if _variant_ready(fp, quality) else None
    variant = get_variant(fp, quality)
    return variant if variant != fp else None


_SENDFILE_CHUNK = 262144


def _stream_write_range(handler, stream, start, length, watch="", deadline_sec=300, use_media_stall=True):
    """Stream [start, start+length) from stream to handler.connection.
    Uses non-blocking chunked os.sendfile() zero-copy when fd-backed (regular file,
    ImageStream extents, or FastStartStream mdat), falling back cleanly to userspace
    read/send otherwise. Preserves <1ms peer-FIN detection, stall/deadline limits,
    real-time playback_bytes accounting, and Keep-Alive socket state."""
    length = max(0, int(length))
    if length <= 0:
        return True
    try:
        handler.wfile.flush()
    except OSError:
        pass
    sock = getattr(handler, "connection", None)
    if sock is None or not callable(getattr(sock, "send", None)):
        # Minimal mock-handler fallback (e.g. unit tests passing BytesIO wfile without a live socket).
        stream.seek(start)
        remain = length
        while remain > 0:
            chunk = stream.read(min(65536, remain))
            if not chunk:
                break
            try:
                handler.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                handler.close_connection = True
                return False
            remain -= len(chunk)
            if watch:
                playback_bytes(watch, len(chunk))
        if remain > 0:
            handler.close_connection = True
            return False
        return True
    sendfile_fn = getattr(os, "sendfile", None)
    sock_fd = -1
    if sock is not None and not hasattr(sock, "cipher") and callable(getattr(sock, "fileno", None)):
        try:
            sock_fd = sock.fileno()
        except (OSError, ValueError):
            sock_fd = -1

    # Build zero-copy segment plan when sendfile is available on this platform/socket.
    segments = None
    if sendfile_fn is not None and sock_fd >= 0:
        if hasattr(stream, "iter_segments"):
            segments = stream.iter_segments(start, length)
        elif hasattr(stream, "iter_fd_ranges"):
            segments = [("file", fd, off, seg_len) for fd, off, seg_len in stream.iter_fd_ranges(start, length)]
        elif callable(getattr(stream, "fileno", None)):
            try:
                raw_fd = stream.fileno()
                if raw_fd >= 0:
                    segments = [("file", raw_fd, int(start), length)]
            except (OSError, ValueError, AttributeError):
                segments = None

    now = time.monotonic()
    deadline = now + deadline_sec
    last_write = [now]
    peer_dead = [False]
    sent_total = [0]

    def _stall_limit():
        if use_media_stall:
            return 10.0 if MEDIA_ACTIVE[0] >= 12 else 25.0
        return 60.0

    def _wait_ready():
        try:
            r, w, _ = select.select([sock], [sock], [], 1.0)
            if r:
                if not sock.recv(1, socket.MSG_PEEK):
                    peer_dead[0] = True
                    return False
        except (ConnectionResetError, OSError):
            peer_dead[0] = True
            return False
        cur = time.monotonic()
        if not w:
            if cur - last_write[0] > _stall_limit() or cur > deadline:
                peer_dead[0] = True
            return False
        return True

    def _send_bytes_view(view):
        sent = 0
        total = len(view)
        while sent < total:
            if not _wait_ready():
                if peer_dead[0]:
                    return False
                continue
            try:
                n = sock.send(view[sent:])
            except BlockingIOError:
                continue
            except (BrokenPipeError, ConnectionResetError, OSError) as ex:
                if getattr(ex, "errno", None) in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EINTR):
                    continue
                peer_dead[0] = True
                return False
            if n <= 0:
                peer_dead[0] = True
                return False
            sent += n
            sent_total[0] += n
            last_write[0] = time.monotonic()
            if watch:
                playback_bytes(watch, n)
        return True

    def _send_fd_fallback(fd, offset, rem):
        while rem > 0:
            try:
                chunk = exfat_volume.pread(fd, min(65536, rem), offset)
            except OSError:
                peer_dead[0] = True
                return False
            if not chunk:
                return False
            if not _send_bytes_view(memoryview(chunk)):
                return False
            offset += len(chunk)
            rem -= len(chunk)
            if time.monotonic() > deadline:
                peer_dead[0] = True
                return False
        return True

    prev_timeout = None
    has_timeout = False
    if sock is not None:
        try:
            prev_timeout = sock.gettimeout()
            has_timeout = True
            sock.setblocking(False)
        except (AttributeError, OSError):
            has_timeout = False
    try:
        if segments is not None:
            for seg in segments:
                if seg[0] == "bytes":
                    if not _send_bytes_view(seg[1]):
                        break
                else:
                    _, fd, off, rem = seg
                    while rem > 0:
                        if not _wait_ready():
                            if peer_dead[0]:
                                break
                            continue
                        try:
                            n = sendfile_fn(sock_fd, fd, off, min(_SENDFILE_CHUNK, rem))
                        except BlockingIOError:
                            continue
                        except OSError as ex:
                            err = getattr(ex, "errno", None)
                            if err in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EINTR):
                                continue
                            if err in (errno.EINVAL, errno.ENOSYS, errno.ENOTSOCK, errno.ESPIPE,
                                       getattr(errno, "EOPNOTSUPP", -1)):
                                if not _send_fd_fallback(fd, off, rem):
                                    peer_dead[0] = True
                                rem = 0
                                break
                            peer_dead[0] = True
                            break
                        if n <= 0:
                            break
                        off += n
                        rem -= n
                        sent_total[0] += n
                        last_write[0] = time.monotonic()
                        if watch:
                            playback_bytes(watch, n)
                        if time.monotonic() > deadline:
                            peer_dead[0] = True
                            break
                if peer_dead[0] or time.monotonic() > deadline:
                    peer_dead[0] = True
                    break
        else:
            stream.seek(start)
            remain = length
            while remain > 0:
                chunk = stream.read(min(65536, remain))
                if not chunk:
                    break
                if not _send_bytes_view(memoryview(chunk)):
                    break
                remain -= len(chunk)
                if time.monotonic() > deadline:
                    peer_dead[0] = True
                    break
    except (BrokenPipeError, ConnectionResetError, OSError):
        peer_dead[0] = True
    finally:
        if has_timeout and sock is not None:
            try:
                sock.settimeout(prev_timeout)
            except (AttributeError, OSError):
                pass
    ok = (not peer_dead[0]) and sent_total[0] >= length
    if not ok:
        handler.close_connection = True
    return ok


def serve_file(self, fp, head_only=False, source_tag=""):
    """流式发送文件 (支持 Range / HEAD), 兼容归档文件与直读镜像条目"""
    fn = _media_basename(fp)
    ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else ""
    ct = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp",
          "css": "text/css", "html": "text/html", "htm": "text/html", "txt": "text/plain",
          "json": "application/json", "pdf": "application/pdf", "svg": "image/svg+xml",
          "mp4": "video/mp4", "mp3": "audio/mpeg", "wav": "audio/wav"}.get(ext, "application/octet-stream")
    try:
        size = _media_size(fp)
    except OSError:
        self._send(404, b"not found")
        return
    rb = _range_bounds(self.headers.get("Range"), size)
    if rb in ("BAD", "UNSAT"):
        self.send_response(416 if rb == "UNSAT" else 400)
        if rb == "UNSAT":
            self.send_header("Content-Range", "bytes */%d" % size)
        self.send_header("Content-Length", "0")
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        return
    if rb:
        start, end = rb
    else:
        start, end = 0, size - 1
    length = max(0, end - start + 1)
    stream = None
    if not head_only:
        try:
            stream = _open_media(fp)
        except OSError:
            self._send(404, b"not found")
            return
    try:
        self.send_response(206 if rb else 200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if source_tag:
            self.send_header("X-TSF-Source", source_tag)
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % urllib.parse.quote(fn))
        if rb:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        if head_only:
            return
        _stream_write_range(self, stream, start, length, deadline_sec=1800, use_media_stall=False)
    finally:
        if stream is not None:
            stream.close()


LIVE_SCRIPT = "tesla-live-sync.py"
LIVE_READY_SOCKET = "/root/.tesla-live-ready.sock"
_live_ready = threading.Condition()
_live_ready_notice = None
_live_ready_listening = threading.Event()
_live_ready_slots = threading.BoundedSemaphore(6)


def listen_live_ready():
    global _live_ready_notice
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        try:
            try:
                st = os.lstat(LIVE_READY_SOCKET)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
                    raise OSError("live ready socket path already in use")
                os.unlink(LIVE_READY_SOCKET)
            sock.bind(LIVE_READY_SOCKET)
            os.chmod(LIVE_READY_SOCKET, 0o600)
        except OSError as exc:
            print("live ready notifications unavailable: %s" % exc)
            return
        _live_ready_listening.set()
        try:
            while True:
                raw = sock.recv(512)
                try:
                    msg = json.loads(raw)
                    clip, ready_at = msg["clip"], float(msg["ready_at"])
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", clip) or not math.isfinite(ready_at):
                        continue
                    raw_cams = msg.get("cams")
                    cams = tuple(sorted(c for c in raw_cams if isinstance(c, str))) if isinstance(raw_cams, list) else ()
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue
                IMAGE_INDEX.invalidate()
                invalidate_events_cache()
                with _live_ready:
                    prev = _live_ready_notice
                    if (prev is None
                            or clip > prev[0]
                            or (clip == prev[0] and cams != prev[1] and len(cams) >= len(prev[1]))):
                        _live_ready_notice = (clip, cams, ready_at)
                        _live_ready.notify_all()
        finally:
            _live_ready_listening.clear()
_DEFAULT_LOG_DIR = os.environ.get("TSF_LOG_DIR", "").strip()
LIVE_LOG = (os.environ.get("TSF_LIVE_LOG", "").strip()
            or (os.path.join(_DEFAULT_LOG_DIR, "tesla-live.log") if _DEFAULT_LOG_DIR else "/root/tesla-live.log"))
LIVE_STATE = (os.environ.get("TSF_LIVE_STATE", "").strip()
              or (os.path.join(os.path.dirname(IMG), "live-state.json")
                  if IMG and os.path.dirname(IMG) not in ("", "/opt/tesla-sentry")
                  else "/root/.tesla-live-state.json"))


_PROC_PID_CACHE = {}
_PROC_PID_LOCK = threading.Lock()


def _proc_running(needle):
    target = needle.encode()
    with _PROC_PID_LOCK:
        cached_pid = _PROC_PID_CACHE.get(needle)
    if cached_pid:
        try:
            with open("/proc/%s/cmdline" % cached_pid, "rb") as f:
                if target in f.read():
                    return True
        except Exception:
            pass
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    if target in f.read():
                        with _PROC_PID_LOCK:
                            _PROC_PID_CACHE[needle] = pid
                        return True
            except Exception:
                continue
    except Exception:
        pass
    with _PROC_PID_LOCK:
        if _PROC_PID_CACHE.get(needle) == cached_pid:
            _PROC_PID_CACHE.pop(needle, None)
    return False


_ARC_SIZE_CACHE = {"t": None, "v": 0}
_ARC_SIZE_LOCK = threading.Lock()

_IMG_USED_CACHE = {"t": 0.0, "path": "", "v": None}


def _exfat_used(path):
    """exFAT 镜像里「实际写入」了多少字节 = 已分配簇 × 簇大小（委托 exfat_volume.volume_used_bytes）。"""
    now = time.time()
    v = None
    volume = None
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
        volume = exfat_volume.detect_volume(fd)
        if (_IMG_USED_CACHE['v'] is not None and _IMG_USED_CACHE['path'] == path and
                _IMG_USED_CACHE.get('identity') == volume['identity'] and
                now - _IMG_USED_CACHE['t'] < 60):
            return _IMG_USED_CACHE['v']
        v = exfat_volume.volume_used_bytes(fd, volume)
    except Exception:
        v = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    # 只在成功时缓存, 解析失败下次再试 (可能是镜像还没建好)
    if v is not None and volume is not None:
        _IMG_USED_CACHE.update(t=now, path=path, v=v, identity=volume['identity'])
    return v



def archive_size():
    """归档区实际占用。os.walk 在文件多的时候要几十~几百毫秒, 而存储卡每 10 秒轮询一次,
    所以做 60 秒缓存, 别让面板把设备拖慢。"""
    with _ARC_SIZE_LOCK:
        now = time.monotonic()
        cached_at = _ARC_SIZE_CACHE["t"]
        if cached_at is not None and now - cached_at < 60:
            return _ARC_SIZE_CACHE["v"]
        size = _dir_size(ARCHIVE, deduplicate=True) if os.path.isdir(ARCHIVE) else 0
        _ARC_SIZE_CACHE.update(t=now, v=size)
        return size


_SYS_CACHE = {"t": 0.0, "v": {}, "cpu": None}
_SYS_LOCK = threading.Lock()


def sys_status():
    """前台轮询共享采样；相邻快照的差值给出 CPU 占用。"""
    with _SYS_LOCK:
        now = time.monotonic()
        if _SYS_CACHE["v"] and now - _SYS_CACHE["t"] < 1:
            return _SYS_CACHE["v"]
        data, cpu = _read_system_status(_SYS_CACHE["cpu"])
        _SYS_CACHE.update(t=now, v=data, cpu=cpu)
        return data


def _read_system_status(previous_cpu):
    d = {"cpu_temp": None, "cpu_pct": None, "mem_total": 0, "mem_used": 0}
    # CPU 温度: thermal_zone 里取读数合理的热区最大值 (SoC 通常只有一两个)
    temps = []
    for thermal_file in glob.glob('/sys/class/thermal/thermal_zone*/temp'):
        try:
            with open(thermal_file) as f:
                v = int(f.read().strip())
        except (OSError, ValueError):
            continue
        if 20000 < v < 150000:            # 20~150°C 之外当它是坏传感器
            temps.append(v / 1000.0)
    if temps:
        d["cpu_temp"] = round(max(temps), 1)
    cpu = None
    try:
        with open("/proc/stat") as f:
            # guest and guest_nice are already included in user and nice.
            vals = [int(x) for x in f.readline().split()[1:9]]
        cpu = (sum(vals), vals[3] + (vals[4] if len(vals) > 4 else 0))
        if previous_cpu and cpu[0] > previous_cpu[0]:
            busy = 1 - (cpu[1] - previous_cpu[1]) / (cpu[0] - previous_cpu[0])
            d["cpu_pct"] = round(max(0.0, min(100.0, busy * 100)), 1)
    except (OSError, ValueError, IndexError):
        pass
    # 内存: MemTotal - MemAvailable (MemAvailable 才是内核估计的真正可用量)
    try:
        mi = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, _, v = line.partition(":")
                mi[k] = int(v.strip().split()[0]) * 1024
        d["mem_total"] = mi.get("MemTotal", 0)
        avail = mi.get("MemAvailable", mi.get("MemFree", 0))
        d["mem_used"] = max(0, mi.get("MemTotal", 0) - avail)
    except Exception:
        pass
    return d, cpu


_PLAYBACK_BYTES = OrderedDict()
_PLAYBACK_BYTES_LOCK = threading.Lock()


def playback_watch(query):
    watch = query.get("watch", [""])[0]
    return watch if re.fullmatch(r"[0-9a-f]{32}", watch) else ""


def playback_bytes(watch, sent=0):
    """Count delivered media payload per open player, in bounded process memory."""
    with _PLAYBACK_BYTES_LOCK:
        total = _PLAYBACK_BYTES.pop(watch, 0) + sent
        _PLAYBACK_BYTES[watch] = total
        if len(_PLAYBACK_BYTES) > 512:
            _PLAYBACK_BYTES.popitem(last=False)
        return total


def disk_usage():
    """存储卡三行数据: 虚拟U盘(卷内已写入) / 归档区 / 整盘总占用

    三者口径不同, 不能相加:
      虚拟U盘 = 镜像内部已分配空间 / 镜像标称容量 (镜像文件在宿主盘上是整份预分配的,
                用宿主占用来画会永远是 100%)
      归档区  = 盒子上的历史副本 / 配置的归档总量上限
      总占用  = 整块宿主盘已用 / 容量"""
    if not storage_card_ready():
        return None
    d = {}
    # 虚拟U盘: 稀疏镜像文件在宿主盘上的真实占用; 标称容量另给 (两者通常不等)
    try:
        im = os.stat(IMG)
        d["img_nominal"] = im.st_size
        d["img_real"] = getattr(im, "st_blocks", 0) * 512
    except OSError:
        d["img_nominal"] = d["img_real"] = 0
    # 虚拟U盘「已写入」: 挂载时直接读 exFAT 的 statvfs (含文件系统开销, 最准),
    # 没挂载时按 Allocation Bitmap 数已分配簇; 都失败才退回宿主盘实占
    d["img_used"] = None
    if os.path.ismount(MNT):
        try:
            st = os.statvfs(MNT)
            if st.f_blocks > 0:
                d["img_used"] = (st.f_blocks - st.f_bavail) * st.f_frsize
        except OSError:
            pass
    if d["img_used"] is None:
        d["img_used"] = _exfat_used(IMG)
    d["arc_used"] = archive_size()
    # 整盘 = 镜像文件所在分区; 双存储模式下归档盘单独读 statvfs
    d["disk_total"] = d["disk_used"] = d["disk_free"] = 0
    for p in (os.path.dirname(IMG) or "/", ARCHIVE):
        try:
            hf = os.statvfs(p)
        except OSError:
            continue
        if hf.f_blocks <= 0:
            continue
        fr = hf.f_frsize
        d["disk_total"] = hf.f_blocks * fr
        d["disk_free"] = hf.f_bavail * fr
        d["disk_used"] = (hf.f_blocks - hf.f_bavail) * fr
        break
    d["arc_free"] = d["disk_free"]
    try:
        af = os.statvfs(ARCHIVE)
        if af.f_blocks > 0:
            d["arc_free"] = af.f_bavail * af.f_frsize
    except OSError:
        pass
    # 页面展示和清理策略使用同一个归档总量上限
    d["arc_limit"] = ARCHIVE_TOTAL_GB * (1 << 30) if ARCHIVE_TOTAL_GB > 0 else d["arc_used"] + d["arc_free"]
    # 兼容旧字段: 挂载时 = 车载U盘 (exFAT) 内部用量, 否则 = 整盘
    d["src"], d["used"], d["total"] = "loop", d["disk_used"], d["disk_total"]
    for p, usb in ((MNT, True), (ARCHIVE, False)):
        if usb and not os.path.ismount(MNT):
            # MNT 目录本身常驻 (tmpfs), 未挂载镜像时 statvfs 会读到 tmpfs 的
            # 小容量 (如 0.7G), 必须跳过
            continue
        try:
            st = os.statvfs(p)
        except OSError:
            continue
        if st.f_blocks <= 0:
            continue
        fr = st.f_frsize
        d["src"] = "usb" if usb else "loop"
        d["used"] = (st.f_blocks - st.f_bavail) * fr
        d["total"] = st.f_blocks * fr
        break
    if d["disk_total"] <= 0 and d["arc_used"] <= 0:
        return None
    return d


def _parse_live_log_ts(line):
    if not line or not line.startswith("[") or len(line) < 21 or line[20] != "]":
        return None
    try:
        return time.mktime(time.strptime(line[1:20], "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def live_status():
    """车机在线只读同步的健康状态与实时写入心跳"""
    now = time.time()
    running = _proc_running(LIVE_SCRIPT)
    pending = 0
    try:
        with open(LIVE_STATE) as f:
            pending = len(json.load(f).get("__pending__", {}))
    except Exception:
        pass
    ago, last = None, ""
    last_live_ts = None
    last_sync_ts = None
    try:
        st = os.stat(LIVE_LOG)
        ago = max(0, int(now - st.st_mtime))
        with open(LIVE_LOG, "rb") as f:
            f.seek(max(0, st.st_size - 4096))
            lines = [l for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]
        for line in reversed(lines):
            if "已同步" in line:
                if last_sync_ts is None:
                    last_sync_ts = _parse_live_log_ts(line)
                if not last:
                    last = line.split("] ", 1)[-1]
            elif "实时片段就绪" in line:
                if last_live_ts is None:
                    last_live_ts = _parse_live_log_ts(line)
                if not last:
                    last = line.split("] ", 1)[-1]
            if last and last_sync_ts is not None and last_live_ts is not None:
                break
        if not last and lines:
            last = lines[-1].split("] ", 1)[-1]
    except Exception:
        pass
    img_ago = None
    try:
        img_ago = max(0, int(now - os.stat(IMG).st_mtime))
    except OSError:
        pass
    live_clip_ago = max(0, int(now - last_live_ts)) if last_live_ts is not None else None
    sync_ago = max(0, int(now - last_sync_ts)) if last_sync_ts is not None else None
    arc_dir_ago = None
    for sub in ("", "DriveClips", "SentryClips", "SavedClips", "RecentClips"):
        p = os.path.join(ARCHIVE, sub) if sub else ARCHIVE
        try:
            d_ago = max(0, int(now - os.stat(p).st_mtime))
            if arc_dir_ago is None or d_ago < arc_dir_ago:
                arc_dir_ago = d_ago
        except OSError:
            pass
    card_st = storage_card_state_code()
    card_ready = card_st == "ready"
    usb_ago_candidates = [x for x in (img_ago, live_clip_ago, ago) if x is not None]
    usb_ago = min(usb_ago_candidates) if usb_ago_candidates else None
    arc_ago_candidates = [x for x in (sync_ago, arc_dir_ago) if x is not None]
    arc_ago = min(arc_ago_candidates) if arc_ago_candidates else None
    usb_writing = bool(
        card_ready and running and (
            (img_ago is not None and img_ago <= 30)
            or (live_clip_ago is not None and live_clip_ago <= 75)
        )
    )
    arc_writing = bool(
        card_ready and (
            pending > 0
            or _proc_running("tesla-archive")
            or (sync_ago is not None and sync_ago <= 20)
            or (arc_dir_ago is not None and arc_dir_ago <= 15)
        )
    )
    return {"running": running, "pending": pending, "ago": ago, "last": last,
            "usb_ago": usb_ago, "arc_ago": arc_ago,
            "usb_writing": usb_writing, "arc_writing": arc_writing,
            "disk": disk_usage(), "sys": sys_status(),
            "storage_ready": card_ready, "storage_state": card_st}


def active_skin():
    ap = os.path.join(SKIN_DIR, "active.json")
    try:
        with open(ap) as f:
            return json.load(f).get("skin")
    except Exception:
        return None


# ---------------- 多路合成导出 (ffmpeg) ----------------
FFMPEG_BIN = "/usr/bin/ffmpeg"
FFPROBE_BIN = "/usr/bin/ffprobe"
STITCH_DIR = os.environ.get("TSF_CACHE", "/opt/mu300") + "/stitch-tmp"  # 不用 /tmp: tmpfs 占内存, 大视频会挤爆 RAM
STITCH_JOBS = {}
STITCH_LOCK = threading.Lock()
# 视频流并发上限: 事件多的时候浏览器会一口气请求上百个预览, 不限流会拖死设备
MEDIA_SEM = threading.BoundedSemaphore(int(os.environ.get("TSF_MEDIA_CONN", "16")))  # 媒体流并发上限: 4路视频+封面+接口要同时走, 太小会让新请求排队
MEDIA_ACTIVE = [0]        # 正在推送的视频流数量: 自动升级要等它归零, 别打断正在看的人
# 控制单路流媒体内核未发送队列低水位 (优先 TCP_NOTSENT_LOWAT=128KB):
# 既保留 Linux TCP 发送窗口自动调优 (最高 tcp_wmem 4MB, 跑满高延迟远程上行),
# 又防止 4~6 路并发原画把未发送队列堆到数 MB 造成 bufferbloat 与切段废读。
MEDIA_SNDBUF = int(os.environ.get("TSF_MEDIA_SNDBUF", str(131072)))
NET_TUNE_ENABLED = os.environ.get("TSF_NET_TUNE", "1").strip().lower() not in ("0", "false", "no", "off")
NET_BBR_ENABLED = os.environ.get("TSF_NET_BBR", "1").strip().lower() not in ("0", "false", "no", "off")


def _tune_media_socket(conn, length):
    """Bound unsent kernel queue via TCP_NOTSENT_LOWAT without disabling TCP send-window auto-tuning."""
    if MEDIA_SNDBUF <= 0 or length <= 65536 or conn is None:
        return ""
    tcp_notsent = getattr(socket, "TCP_NOTSENT_LOWAT", None)
    if tcp_notsent is not None:
        try:
            conn.setsockopt(socket.IPPROTO_TCP, tcp_notsent, MEDIA_SNDBUF)
            return "tcp_notsent_lowat"
        except OSError:
            pass
    try:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, MEDIA_SNDBUF)
        return "so_sndbuf"
    except OSError:
        return ""


def _write_proc_sysctl(rel_path, value, *, only_if_in=None, min_int=None, proc_root="/proc/sys"):
    """Safely update a single Linux /proc/sys knob; returns True if changed."""
    full = os.path.join(proc_root, rel_path.lstrip("/"))
    try:
        with open(full, "r", encoding="ascii", errors="ignore") as f:
            cur = f.read().strip()
    except OSError:
        return False
    target = str(value).strip()
    if cur == target:
        return False
    if only_if_in is not None and cur not in only_if_in:
        return False
    if min_int is not None:
        try:
            if int(cur) >= int(min_int):
                return False
        except ValueError:
            return False
    try:
        with open(full, "w", encoding="ascii") as f:
            f.write(target + "\n")
        return True
    except OSError:
        return False


def _apply_network_tuning(proc_root="/proc/sys", sys_net_root="/sys/class/net", run_fn=None, tc_bin=None, force=False, ko_dir=None):
    """Apply zero-risk Linux TCP, BBR+FQ pacing & fq_codel uplink tuning on boot (idempotent, respects custom QoS/SQM)."""
    res = {"sysctls": [], "qdiscs": []}
    if not force:
        if not NET_TUNE_ENABLED or os.name != "posix" or not sys.platform.startswith("linux"):
            return res
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            return res

    # 0) Best-effort load bundled sch_fq.ko + tcp_bbr.ko on matching F50 5.4.254 kernel when BBR isn't already available
    avail_cc_path = os.path.join(proc_root, "net", "ipv4", "tcp_available_congestion_control")

    def _read_avail_cc():
        try:
            with open(avail_cc_path, "r", encoding="ascii", errors="ignore") as f:
                return set(f.read().split())
        except OSError:
            return set()

    avail_cc = _read_avail_cc()
    if NET_BBR_ENABLED and "bbr" not in avail_cc and (proc_root == "/proc/sys" or ko_dir is not None):
        if vpu_codec is not None and hasattr(vpu_codec, "ensure_bbr_modules"):
            try:
                if vpu_codec.ensure_bbr_modules(ko_dir=ko_dir, run_fn=run_fn):
                    avail_cc = _read_avail_cc()
            except Exception:
                pass
    bbr_ready = bool(NET_BBR_ENABLED and "bbr" in avail_cc)

    # 1) Keep cwnd warm between 1s Keep-Alive HLS segments; enable blackhole-only MTU probing;
    #    raise UDP/socket max ceiling to 1 MiB for WireGuard/Tailscale/QUIC bursts; prefer fq+bbr when available.
    knobs = [
        ("net/ipv4/tcp_slow_start_after_idle", "0", None, None),
        ("net/ipv4/tcp_mtu_probing", "1", ("0",), None),
        ("net/core/wmem_max", "1048576", None, 1048576),
        ("net/core/rmem_max", "1048576", None, 1048576),
    ]
    for rel, val, only_in, min_v in knobs:
        if _write_proc_sysctl(rel, val, only_if_in=only_in, min_int=min_v, proc_root=proc_root):
            res["sysctls"].append("%s=%s" % (rel.replace("/", "."), val))

    # Activate fq pacing + BBR when available (on F50 5.4.254 via bundled .ko or 6.x/7.x mainline built-in);
    # otherwise fall back cleanly to fq_codel over pfifo_fast.
    target_qdisc = "fq_codel"
    if bbr_ready:
        if _write_proc_sysctl("net/core/default_qdisc", "fq", only_if_in=("pfifo_fast", "fq_codel"), proc_root=proc_root):
            res["sysctls"].append("net.core.default_qdisc=fq")
        try:
            with open(os.path.join(proc_root, "net", "core", "default_qdisc"), "r", encoding="ascii", errors="ignore") as f:
                if f.read().strip() == "fq":
                    target_qdisc = "fq"
        except OSError:
            pass
        if target_qdisc != "fq":
            if _write_proc_sysctl("net/core/default_qdisc", "fq_codel", only_if_in=("pfifo_fast",), proc_root=proc_root):
                res["sysctls"].append("net.core.default_qdisc=fq_codel")
        if _write_proc_sysctl("net/ipv4/tcp_congestion_control", "bbr", only_if_in=("cubic", "reno"), proc_root=proc_root):
            res["sysctls"].append("net.ipv4.tcp_congestion_control=bbr")
    else:
        if _write_proc_sysctl("net/core/default_qdisc", "fq_codel", only_if_in=("pfifo_fast",), proc_root=proc_root):
            res["sysctls"].append("net.core.default_qdisc=fq_codel")

    # 2) Upgrade active cellular/Wi-Fi/ethernet interfaces from default qdisc (never touch custom cake/htb/hfsc).
    tc_path = tc_bin if tc_bin is not None else (shutil.which("tc") or ("/sbin/tc" if os.path.isfile("/sbin/tc") else ""))
    runner = run_fn or subprocess.run
    if tc_path and os.path.isdir(sys_net_root):
        prefixes = ("sipa_eth", "seth_lte", "rmnet", "wwan", "wlan", "usb", "eth")
        replace_from = ("qdisc pfifo_fast ", "qdisc fq_codel ") if target_qdisc == "fq" else ("qdisc pfifo_fast ",)
        try:
            ifaces = sorted(os.listdir(sys_net_root))
        except OSError:
            ifaces = []
        for dev in ifaces:
            if not dev.startswith(prefixes):
                continue
            try:
                with open(os.path.join(sys_net_root, dev, "operstate"), encoding="ascii", errors="ignore") as f:
                    oper = f.read().strip()
                if oper not in ("up", "unknown"):
                    continue
                qshow = runner([tc_path, "qdisc", "show", "dev", dev], capture_output=True, text=True, timeout=3)
                qout = qshow.stdout or ""
                if qshow.returncode != 0 or not any(tok in qout for tok in replace_from):
                    continue
                qrep = runner([tc_path, "qdisc", "replace", "dev", dev, "root", target_qdisc], capture_output=True, text=True, timeout=3)
                if qrep.returncode == 0:
                    res["qdiscs"].append(dev)
            except (OSError, subprocess.SubprocessError):
                continue

    if res["sysctls"] or res["qdiscs"]:
        diag_log("INFO", "net", "tune_applied", sysctls=",".join(res["sysctls"]) or "-", qdiscs=",".join(res["qdiscs"]) or "-")
    return res


def _if_range_matches(header_val, etag, last_mod, mtime_sec):
    """RFC 9110 §13.1.5 If-Range 校验: 强匹配 ETag 或 HTTP-date 匹配 Last-Modified。"""
    val = (header_val or "").strip()
    if not val:
        return True
    if val.startswith('"') or val.startswith("W/"):
        return not val.startswith("W/") and val == etag
    if val == last_mod:
        return True
    try:
        dt = email.utils.parsedate_to_datetime(val)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return int(dt.timestamp()) >= int(mtime_sec)
    except (TypeError, ValueError, OverflowError):
        pass
    return False
THUMB_DIR = os.environ.get("TSF_CACHE", "/opt/mu300") + "/thumbs"
THUMB_SEM = threading.BoundedSemaphore(2)
THUMB_W = 400
THUMB_MAX_BYTES = max(16, int(os.environ.get("TSF_THUMB_MAX_MB", "256"))) * 1024 * 1024
THUMB_MAX_FILES = max(200, int(os.environ.get("TSF_THUMB_MAX_FILES", "8000")))
TEL_MAX_BYTES = max(8, int(os.environ.get("TSF_TEL_MAX_MB", "128"))) * 1024 * 1024
TEL_MAX_FILES = max(200, int(os.environ.get("TSF_TEL_MAX_FILES", "4000")))
AUX_CACHE_CLEANUP_INTERVAL = max(300, int(os.environ.get("TSF_AUX_CACHE_CLEANUP_SEC", "1800")))
_AUX_CACHE_CLEANUP_LAST = [0.0]
NOTIFY_THUMB_MAX_W = 1280               # 推送触发封面最大宽度 (HW3 原生 1280x960 无损保留, HW4 等比压到 1280px 控体积)
NOTIFY_THUMB_QUALITY = 4                # 推送封面 JPEG 质量 (实测 F50 1280x960 约 100KB / 110ms)


def thumb_file(fp, ss_t=1.0, width=None, quality=7):
    """抽指定秒数那一帧并缓存在 eMMC, 返回 jpg 路径; 抽不出来返回 None。
    默认供列表缩略图 (/thumb, 400px q=7) 使用; 传入 width/quality 时供高清推送封面缓存复用。"""
    try:
        ident, sz, _mtime_ns, mtime = _media_stat_key(fp)
    except OSError:
        return None
    custom = (width is not None and int(width) != THUMB_W) or int(quality) != 7
    if custom:
        w = max(64, int(width or THUMB_W))
        q = max(2, min(31, int(quality)))
        raw_key = "%s|%d|%d|%g|w%d|q%d" % (ident, sz, int(mtime), ss_t, w, q)
        vf = "scale=min(iw\\,%d):-2" % w
    else:
        q = 7
        raw_key = "%s|%d|%d|%g" % (ident, sz, int(mtime), ss_t)
        vf = "scale=%d:-2" % THUMB_W
    key = hashlib.md5(raw_key.encode()).hexdigest()
    out = os.path.join(THUMB_DIR, key + ".jpg")
    try:                               # 0 字节是上次 ffmpeg 失败留下的残骸, 视为无效缓存
        if os.path.getsize(out) == 0:
            os.remove(out)
    except OSError:
        pass
    if os.path.isfile(out):
        return out
    try:
        os.makedirs(THUMB_DIR, exist_ok=True)
    except OSError:
        pass
    tmp = os.path.join(THUMB_DIR, "%s.%d.tmp.jpg" % (key, threading.get_ident()))
    if not THUMB_SEM.acquire(timeout=12):
        return None
    try:
        if os.path.isfile(out):
            return out
        try:
            inp = ffmpeg_input_for(fp)
        except OSError:
            return None
        # 指定秒数可能落在片段末尾之外(触发帧偏移略超时长), 逐级回落
        for ss in ("%.1f" % ss_t, "1", "0"):
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
                subprocess.run([FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y",
                                "-threads", "2", "-ss", ss, "-i", inp, "-frames:v", "1",
                                "-vf", vf, "-threads", "2", "-q:v", str(q), tmp],
                               capture_output=True, timeout=30)
                if os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                    os.replace(tmp, out)
                    return out
            except Exception:
                pass
        return None
    finally:
        THUMB_SEM.release()
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
# ---------- 在线清晰度: 按需转码 + eMMC 缓存 (设备端单任务串行, 防止重转码打崩内核) ----------
# 源 1280x960 (4:3); 用固定目标码率: 公网 5G 上行只有 ~120KB/s, CRF 模式码率不可控会传不完
# 8 核 T760 实测: -threads 8 + superfast 比 2 线程快一倍 (20s->10s/分钟片段), 内存峰值充足 (720p 后仍余 ~980MB)
RES_SCALE = {"360p": (480, 352, 500), "480p": (640, 480, 1200), "720p": (960, 720, 2400)}  # 宽,高(16对齐),kbps(H.265基准)
# 编码参数版本号: 参与缓存 key。改码率/帧率/同步管道等参数时 +1, 旧缓存自动失效重新生成。
RES_ENC_VER = "6"   # v6: Exact Area NEON 下采样 + BT.709 色彩对齐 + HW4 原生画幅自适应 + 720p/H.264 码率分级
RES_DIR = os.environ.get("TSF_CACHE", "/opt/mu300") + "/res-cache"
if not (_path_under(RES_DIR, CARD_MNT) or _path_under(RES_DIR, _card_fs_path(CARD_MNT))) or _storage_mount_ready():
    try:
        os.makedirs(RES_DIR, exist_ok=True)
    except OSError:
        pass
Q_SEM = threading.BoundedSemaphore(1)
USER_TRANS = [0]      # 正在排队/占用转码槽的用户请求数; 后台预热看到 >0 就让位
RES_MAX = 2 * 1024 * 1024 * 1024  # 清晰度缓存总量上限 2GB, 超了从最旧开始删


_res_cleanup_lock = threading.Lock()
_res_cleanup_running = False
_res_cleanup_last = 0.0


def res_cleanup():
    return _sidecar_mod("preview_engine").res_cleanup(_SELF)


def schedule_res_cleanup():
    return _sidecar_mod("preview_engine").schedule_res_cleanup(_SELF)


# ---------- 预览切片冷热分层: 瞬时 1s 切片进内存 tmpfs + O(1) 内存 LRU ----------
# 1s 预览切片 (.m4s/.ts/单文件 init.mp4) 属于瞬时消费数据, 放 TF 卡会累积数万个 ~60KB 小文件,
# 既损耗闪存又拖慢 scandir 清理。在具备 >=256MB tmpfs /tmp 的设备上将其隔离至 RAM 目录,
# 由内存 OrderedDict LRU 按 O(1) 淘汰并随 MemAvailable 自适应收缩; 持久化大文件(整片预热
# MP4 / 推送 MP4 / 水印字幕 / 全局共享 HW init.mp4)继续保留在 RES_DIR。
PREVIEW_CACHE_DIR = os.environ.get("TSF_PREVIEW_CACHE_DIR", "").strip()
PREVIEW_CACHE_MAX_MB = max(32, min(512, int(os.environ.get("TSF_PREVIEW_RAM_MB", "160"))))
PREVIEW_CACHE_LOW_MB = max(24, min(64, PREVIEW_CACHE_MAX_MB // 3))
PREVIEW_CACHE_MAX_BYTES = 0  # 可选精确字节上限(主要用于单测)
_PREVIEW_TMPFS_DEFAULT = "/tmp/tsf-preview-cache"
_PREVIEW_TMPFS_INFO = {"checked": False, "ok": False, "total_mb": 0}
_PREVIEW_LRU_LOCK = threading.Lock()
_PREVIEW_LRU = OrderedDict()  # path -> size_bytes (最旧在前, 最新在后)
_PREVIEW_LRU_BYTES = [0]
_PREVIEW_LRU_DIR = [""]
_PREVIEW_LRU_MIN_KEEP = 16
_PREVIEW_BUDGET_CACHE = {"t": 0.0, "key": None, "val": 0}
_LEGACY_PURGE_LOCK = threading.Lock()
_LEGACY_PURGE_RUNNING = [False]
_LEGACY_PURGE_DONE_DIRS = set()


def _tmpfs_preview_eligible():
    return _sidecar_mod("preview_engine").tmpfs_preview_eligible(_SELF)


def preview_cache_dir():
    return _sidecar_mod("preview_engine").preview_cache_dir(_SELF)


def _preview_using_ram(pdir=None):
    return _sidecar_mod("preview_engine").preview_using_ram(_SELF, pdir=pdir)


def _preview_cache_budget_bytes(pdir=None):
    return _sidecar_mod("preview_engine").preview_cache_budget_bytes(_SELF, pdir=pdir)


def _preview_lru_trim(pdir=None, max_bytes=None):
    return _sidecar_mod("preview_engine").preview_lru_trim(_SELF, pdir=pdir, max_bytes=max_bytes)


def _ensure_preview_cache_dir():
    return _sidecar_mod("preview_engine").ensure_preview_cache_dir(_SELF)


def _preview_lru_record(path, size, pdir=None):
    return _sidecar_mod("preview_engine").preview_lru_record(_SELF, path, size, pdir=pdir)


def _preview_lru_touch(path, size=0, pdir=None):
    return _sidecar_mod("preview_engine").preview_lru_touch(_SELF, path, size=size, pdir=pdir)


def _purge_legacy_disk_preview_parts(target_dir=None, throttle=True, initial_delay=0.0):
    return _sidecar_mod("preview_engine").purge_legacy_disk_preview_parts(_SELF, target_dir=target_dir, throttle=throttle, initial_delay=initial_delay)


def _start_legacy_preview_purge(initial_delay=8.0):
    return _sidecar_mod("preview_engine").start_legacy_preview_purge(_SELF, initial_delay=initial_delay)


# ---------- 归档滚动窗口 + 磁盘空间兜底 ----------
# 车机 U 盘里的 RecentClips 本身就是"滚动缓冲": 只留最近约 1 小时, 更旧的由车机自己覆盖。
# 但盒子这边过去是每来一段就抄一份、永久留着, 而哨兵开着时车整夜不睡, 4 路约 140MB/分钟
# (8.4GB/小时), 一晚上就能吃掉几十 GB —— 这才是盒子镜像被撑爆的真正原因。
# 现在让盒子副本按同样窗口滚动: 只留最近 ROLL_MIN 分钟, 更旧的从盒子归档里删掉。
# 车机 U 盘那份完全不碰 (同步脚本只读 U 盘, 靠 exFAT 解析器读, 从不删源文件);
# SentryClips / SavedClips 属于哨兵事件 + 用户主动保存的录像, 由下方 BOX_KEEP_DAYS /
# BOX_MAX_GB 定期清理管理 (只删盒子归档副本, 车机 U 盘那份同样不碰)。
FREE_MIN_MB = int(os.environ.get("TSF_FREE_MIN_MB", str(storage_allocation.DEFAULT_CARD_FREE_MIN_MIB)))       # 剩余低于此值暂停新增同步
FREE_TARGET_MB = int(os.environ.get("TSF_FREE_TARGET_MB", str(storage_allocation.DEFAULT_CARD_FREE_MIN_MIB))) # 兜底清理恢复目标
# 盒子侧 SentryClips / SavedClips 归档清理:
# 车机 U 盘那份永远不碰, 这里只清盒子归档副本。
# 正常由 storage.json 中用户配置的共享配额 (ARCHIVE_TOTAL_GB - DRIVE_MAX_GB) 统一管理;
# BOX_KEEP_DAYS / BOX_MAX_GB 默认为 0 (关闭旧版固定 14天/12GB 隐藏上限), 仅在未设总量上限或显式覆盖时生效。
BOX_KEEP_DAYS = int(os.environ.get("TSF_BOX_KEEP_DAYS", "0"))
BOX_MAX_GB = float(os.environ.get("TSF_BOX_MAX_GB", "0"))
ARCHIVE_TOTAL_GB = float(os.environ.get("TSF_ARCHIVE_TOTAL_GB", "34"))
DISK_GUARD_INTERVAL = max(30, int(os.environ.get("TSF_DISK_GUARD_INTERVAL", "60")))
PRUNED_FILE = os.path.join(ARCHIVE, ".pruned")                        # 墓碑: 每行 "分类/事件名", 同步端跳过
DRIVE_STATE = os.path.join(ARCHIVE, ".drive-retention.json")
DRIVE_CAMERAS = ("front", "back", "left_repeater", "right_repeater")
DRIVE_OPTIONAL_CAMERAS = ("left_pillar", "right_pillar")
DRIVE_ALL_CAMERAS = DRIVE_CAMERAS + DRIVE_OPTIONAL_CAMERAS
DRIVE_PARK_SECONDS = 300
DRIVE_MAX_GAP = 10
DRIVE_MOVING_KMH = 0.5
DRIVE_STATE_VERSION = 2
DRIVE_MAX_GB = float(os.environ.get("TSF_DRIVE_MAX_GB", "12"))

_storage_edit_lock = threading.RLock()
_storage_job_lock = threading.Lock()
_storage_job = {"state": "idle", "message": "", "percent": 0}
if storage_resize.pending_recovery(IMG):
    _storage_job.update(state='recovery', message='发现未完成的容量调整，请检查恢复文件')


def refresh_storage_settings():
    global ARCHIVE_TOTAL_GB, DRIVE_MAX_GB, FREE_MIN_MB, FREE_TARGET_MB, BOX_MAX_GB, BOX_KEEP_DAYS
    try:
        values = storage_allocation.load_runtime_limits()
    except (OSError, ValueError, TypeError):
        return
    ARCHIVE_TOTAL_GB = values['archive_gib']
    DRIVE_MAX_GB = values['archive_gib'] if values['archive_gib'] > 0 else values['drive_gib']
    raw_min_mb = int(round(values['free_min_gib'] * 1024))
    raw_target_mb = int(round(values['free_target_gib'] * 1024))
    s_mode, s_roles = _effective_storage_layout()
    on_internal = (s_mode == "internal") or (s_mode == "hybrid" and s_roles.get("archive") == "internal")
    floor_mb = storage_allocation.INTERNAL_OS_RESERVE_GIB * 1024 if on_internal else storage_allocation.DEFAULT_CARD_FREE_MIN_MIB
    FREE_MIN_MB = max(raw_min_mb, floor_mb)
    FREE_TARGET_MB = max(raw_target_mb, floor_mb)
    if ARCHIVE_TOTAL_GB > 0:
        BOX_MAX_GB = 0
        BOX_KEEP_DAYS = 0


refresh_storage_settings()


def storage_job():
    with _storage_job_lock:
        return dict(_storage_job)


def storage_busy():
    return storage_job()['state'] in ('running', 'recovery')


def _card_allocation_preview(pc, free_bytes, total_bytes):
    if pc is None or not total_bytes:
        return None
    try:
        return pc.recommend_allocation(free_bytes, total_bytes)
    except Exception:
        return None


def storage_card_info(scan_cards=False):
    """Describe storage pool readiness and candidate external TF cards (internal flash strictly protected from format)."""
    pc = _load_prepare_card()
    mode, roles = _effective_storage_layout()
    mounted = _mounted_card_info()
    has_mkfs = bool(shutil.which("mkfs.ext4") or shutil.which("mke2fs"))
    internal_meta = None
    if mode in ("internal", "hybrid") and pc is not None:
        try:
            internal_meta = pc.discover_internal_storage(root=CARD_ROOT, internal_data=INTERNAL_DATA)
        except Exception:
            internal_meta = None
    if mode == "internal":
        has_img = os.path.isfile(IMG)
        return {
            "state": "ready" if has_img else "card_mounted_no_image",
            "ready": has_img, "mounted": True, "external": False,
            "storage_mode": "internal", "roles": roles,
            "mountpoint": INTERNAL_DATA, "configured_uuid": "",
            "device": (internal_meta or {}).get("device") or "/dev/loop0",
            "fstype": (internal_meta or {}).get("fstype") or "ext4",
            "uuid": "",
            "size_gib": (internal_meta or {}).get("total_gib", 0),
            "free_gib": (internal_meta or {}).get("free_gib", 0),
            "os_reserve_gib": storage_allocation.INTERNAL_OS_RESERVE_GIB,
            "internal": internal_meta,
            "has_image": has_img, "cards": [], "has_mkfs": has_mkfs,
        }
    if mounted and mounted.get("external") is False:
        return {
            "state": "ready", "ready": True, "mounted": True, "external": False,
            "storage_mode": mode, "roles": roles,
            "mountpoint": CARD_MNT, "configured_uuid": CARD_UUID, "device": "",
            "fstype": "local", "uuid": "", "size_gib": 0, "has_image": os.path.isfile(IMG),
            "cards": [], "has_mkfs": has_mkfs,
        }
    if mounted:
        has_img = os.path.isfile(IMG)
        if has_img:
            return {
                "state": "ready", "ready": True, "mounted": True, "external": True,
                "storage_mode": mode, "roles": roles,
                "mountpoint": CARD_MNT, "configured_uuid": CARD_UUID,
                "device": mounted["device"], "fstype": "ext4",
                "uuid": mounted.get("uuid", ""), "label": mounted.get("label", ""),
                "size_gib": mounted.get("size_gib", 0), "free_gib": mounted.get("free_gib", 0),
                "internal": internal_meta,
                "has_image": True, "cards": [], "has_mkfs": has_mkfs,
            }
        alloc = _card_allocation_preview(pc, mounted.get("free_bytes", 0), mounted.get("total_bytes", 0))
        return {
            "state": "card_mounted_no_image", "ready": False, "mounted": True, "external": True,
            "storage_mode": mode, "roles": roles,
            "mountpoint": CARD_MNT, "configured_uuid": CARD_UUID,
            "device": mounted["device"], "fstype": "ext4",
            "uuid": mounted.get("uuid", ""), "label": mounted.get("label", ""),
            "size_gib": mounted.get("size_gib", 0), "free_gib": mounted.get("free_gib", 0),
            "internal": internal_meta,
            "allocation": alloc, "has_image": False, "cards": [], "has_mkfs": has_mkfs,
        }
    usable = []
    if pc is not None:
        try:
            all_cards = pc.discover_cards(root=CARD_ROOT, data_mount=CARD_MNT)
            for c in all_cards:
                if not c.get("safe_to_format"):
                    continue
                item = dict(c)
                est_free = int(c.get("size_bytes", 0) * 0.93)
                item["allocation"] = _card_allocation_preview(pc, est_free, c.get("size_bytes", 0))
                usable.append(item)
        except Exception:
            usable = []
    if any(c.get("status") == "mountable_ext4" for c in usable):
        state = "mountable_ext4"
    elif any(c.get("status") == "needs_format" for c in usable):
        state = "needs_format"
    else:
        state = "no_card"
    return {
        "state": state, "ready": False, "mounted": False, "external": True,
        "storage_mode": mode, "roles": roles,
        "mountpoint": CARD_MNT, "configured_uuid": CARD_UUID,
        "device": "", "fstype": "", "uuid": "", "size_gib": 0,
        "internal": internal_meta,
        "has_image": False, "cards": usable, "has_mkfs": has_mkfs,
    }


def _update_sentry_conf(updates, conf_path=None):
    """Atomically update or append TSF_* keys in /etc/tesla-sentry.conf without dropping comments."""
    target = Path(conf_path or CONF_FILE)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    if target.is_file():
        lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
    remaining = {k: str(v) for k, v in updates.items() if v is not None}
    out = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            key = s.split("=", 1)[0].strip()
            if key in remaining:
                out.append(f"{key}={remaining.pop(key)}")
                continue
        out.append(line)
    for key, val in remaining.items():
        out.append(f"{key}={val}")
    text = "\n".join(out).rstrip("\n") + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".conf-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, str(target))
        storage_allocation.sync_directory(str(target.parent))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _apply_runtime_card_paths(uuid, data_mount, img_path, arc_path, cache_path, log_dir):
    global CARD_UUID, CARD_MNT, IMG, ARCHIVE, SKIN_DIR, AUDIO_Q, AUDIO_DONE, FILES_DIR
    global RES_DIR, THUMB_DIR, STITCH_DIR, TEL_DIR, PRUNED_FILE, DRIVE_STATE, LIVE_LOG, LIVE_STATE
    CARD_UUID = str(uuid or "").strip()
    CARD_MNT = (str(data_mount or "/mnt/mmc").rstrip("/") or "/mnt/mmc")
    IMG = str(img_path)
    ARCHIVE = str(arc_path)
    SKIN_DIR = os.path.join(ARCHIVE, ".skins")
    AUDIO_Q = os.path.join(ARCHIVE, "boombox-queue")
    AUDIO_DONE = os.path.join(ARCHIVE, "boombox-done")
    FILES_DIR = os.path.join(ARCHIVE, "files")
    PRUNED_FILE = os.path.join(ARCHIVE, ".pruned")
    DRIVE_STATE = os.path.join(ARCHIVE, ".drive-retention.json")
    RES_DIR = os.path.join(str(cache_path), "res-cache")
    THUMB_DIR = os.path.join(str(cache_path), "thumbs")
    STITCH_DIR = os.path.join(str(cache_path), "stitch-tmp")
    TEL_DIR = os.path.join(str(cache_path), "tel-cache")
    LIVE_LOG = os.path.join(str(log_dir), "tesla-live.log")
    LIVE_STATE = os.path.join(os.path.dirname(IMG), "live-state.json")
    os.environ.update({
        "TSF_CARD_UUID": CARD_UUID,
        "TSF_CARD_MNT": CARD_MNT,
        "TSF_IMG": IMG,
        "TSF_ARCHIVE": ARCHIVE,
        "TSF_CACHE": str(cache_path),
        "TSF_LOG_DIR": str(log_dir),
        "TSF_LIVE_LOG": LIVE_LOG,
        "TSF_LIVE_STATE": LIVE_STATE,
    })
    _invalidate_card_cache()
    IMAGE_INDEX.invalidate()
    invalidate_events_cache()
    with _ARC_SIZE_LOCK:
        _ARC_SIZE_CACHE["t"] = None
    ensure_dirs()
    for d in (str(cache_path), str(log_dir), RES_DIR):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
    refresh_storage_settings()
    _start_legacy_preview_purge(initial_delay=5.0)


def _resolve_mkexfat_script():
    base = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(base, "mkexfat.py"), os.path.join(base, "scripts", "mkexfat.py")):
        if os.path.isfile(cand):
            return cand
    raise ValueError("缺少 mkexfat.py，无法创建虚拟 U 盘镜像")


def _select_card_preset(alloc, preset_name):
    if not alloc or not alloc.get("compatible"):
        raise ValueError((alloc or {}).get("reason") or "存储卡可用空间不足")
    presets = alloc.get("presets") or {}
    key = preset_name if preset_name in presets else "balanced"
    chosen = presets.get(key) or alloc.get("recommended")
    if not chosen:
        raise ValueError("无法计算推荐存储配额")
    return chosen


def _start_storage_services():
    """Start USB mass-storage export and live sync after a TF card becomes ready."""
    base = os.path.dirname(os.path.abspath(__file__))
    usb_start = os.path.join(base, "tesla-usb-start.sh")
    gadget_sh = os.path.join(base, "tesla-gadget.sh")
    try:
        if os.path.isfile(usb_start):
            subprocess.Popen(["/bin/sh", usb_start], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif os.path.isfile(gadget_sh):
            subprocess.Popen(["/bin/sh", gadget_sh, "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass
    _ensure_live_sync_running()


def _stop_storage_services_for_format():
    """Stop live sync and release any active USB export before formatting a TF card."""
    try:
        if os.path.isfile("/etc/init.d/tesla-live"):
            subprocess.run(["/etc/init.d/tesla-live", "stop"], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass
    if usb_attached or os.path.ismount(MNT):
        ok_det, det_msg = usb_detach(allow_busy=True)
        if not ok_det:
            raise RuntimeError("释放 U 盘管理挂载失败：" + str(det_msg))
    base = os.path.dirname(os.path.abspath(__file__))
    gadget_sh = os.path.join(base, "tesla-gadget.sh")
    try:
        if os.path.isfile(gadget_sh):
            subprocess.run(["/bin/sh", gadget_sh, "off"], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        pass


def storage_status():
    card = storage_card_info()
    mode, roles = _effective_storage_layout()
    if not card["ready"]:
        return dict(ok=True, ready=False, storage_mode=mode, roles=roles, card=card, values=None,
                    policy=storage_allocation.load_policy_compatible(),
                    disk=None, revision="", job=storage_job(), usb_gib=0, legacy_notice="")
    snap_mode = mode if mode in ("internal", "hybrid") else None
    disk = storage_allocation.snapshot(
        IMG, ARCHIVE, os.environ.get('TSF_CACHE', '/opt/mu300'),
        storage_mode=snap_mode, roles=(roles if snap_mode else None),
    )
    values, legacy_notice = storage_allocation.load_for_disk(disk)
    values = dict(values, drive_gib=values['archive_gib'])
    policy = storage_allocation.load_policy_compatible()
    disk['usb_used_bytes'] = _exfat_used(IMG)
    try:
        disk['locked_bytes'] = storage_allocation.locked_usage(ARCHIVE, recording_locks())
    except ValueError:
        disk['locked_bytes'] = 0
    return dict(ok=True, ready=True, storage_mode=mode, roles=roles, card=card, values=values, policy=policy, disk=disk,
                revision=storage_allocation.revision(values, IMG),
                job=storage_job(), usb_gib=disk['usb_bytes'] / storage_allocation.GIB,
                legacy_notice=legacy_notice)


def storage_card_mount(body):
    """Mount an existing ext4 TF card (losslessly reusing existing recordings/image, or initializing image if empty)."""
    if not isinstance(body, dict):
        body = {}
    if storage_busy():
        raise ValueError("正在执行存储维护任务，请稍后重试")
    pc = _load_prepare_card()
    if pc is None:
        raise ValueError("缺少 prepare-card.py，无法挂载存储卡")
    preset_name = str(body.get("preset") or "balanced")
    with _storage_edit_lock:
        if storage_busy():
            raise ValueError("正在执行存储维护任务，请稍后重试")
        mounted = _mounted_card_info()
        dev = str(body.get("device") or "").strip()
        if mounted and mounted.get("external"):
            uuid = mounted.get("uuid", "")
            alloc = _card_allocation_preview(pc, mounted.get("free_bytes", 0), mounted.get("total_bytes", 0))
        else:
            if not dev:
                raise ValueError("请指定要挂载的 ext4 分区设备（如 /dev/mmcblk1p1）")
            res = pc.mount_existing_ext4(dev, data_mount=CARD_MNT, root=CARD_ROOT)
            uuid = res.get("uuid", "")
            alloc = res.get("allocation")
        mode, roles = _effective_storage_layout()
        fs_mnt = _card_fs_path(CARD_MNT)
        fs_data_home = os.path.join(fs_mnt, "tesla-sentry")
        fs_canon_arc = os.path.join(fs_data_home, "archive")
        fs_legacy_arc = os.path.join(fs_mnt, "archive")
        use_legacy_arc = (mode == "card") and (not os.path.isdir(fs_canon_arc)) and os.path.isdir(fs_legacy_arc)
        fs_card_img = os.path.join(fs_data_home, "teslacam.img")
        fs_card_arc = fs_legacy_arc if use_legacy_arc else fs_canon_arc
        fs_card_cache = os.path.join(fs_data_home, "cache")
        fs_card_logs = os.path.join(fs_data_home, "logs")
        fs_int_home = _card_fs_path(INTERNAL_DATA)
        os.makedirs(fs_data_home, exist_ok=True)
        if mode == "hybrid":
            fs_img = (os.path.join(fs_int_home, "teslacam.img") if roles["img"] == "internal" else fs_card_img)
            fs_arc = (os.path.join(fs_int_home, "archive") if roles["archive"] == "internal" else fs_card_arc)
            fs_cache = (os.path.join(fs_int_home, "cache") if roles["cache"] == "internal" else fs_card_cache)
            fs_logs = os.path.join(fs_int_home, "logs")
            for d in (os.path.dirname(fs_img), fs_arc, fs_cache, fs_logs):
                os.makedirs(d, exist_ok=True)
        else:
            fs_img, fs_arc, fs_cache, fs_logs = fs_card_img, fs_card_arc, fs_card_cache, fs_card_logs
            for d in (fs_data_home, fs_arc, fs_cache, fs_logs):
                os.makedirs(d, exist_ok=True)
        if not os.path.isfile(fs_img):
            chosen = _select_card_preset(alloc, preset_name)
            mkexfat = _resolve_mkexfat_script()
            r = subprocess.run([sys.executable, "-B", mkexfat, fs_img, str(chosen["size_gb"])],
                               capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                raise ValueError("创建车机虚拟 U 盘镜像失败：" + (r.stderr or r.stdout or "").strip()[-200:])
            values = dict(archive_gib=chosen["archive_gb"], drive_gib=chosen["drive_gb"],
                          free_min_gib=chosen["free_min_gb"], free_target_gib=chosen["free_target_gb"])
            storage_allocation.save(values, policy=storage_allocation.load_policy_compatible())
        logical_home = CARD_MNT.rstrip("/") + "/tesla-sentry"
        if mode == "hybrid":
            base_of = lambda p: INTERNAL_DATA if p == "internal" else logical_home
            conf_updates = {
                "TSF_STORAGE_MODE": "hybrid",
                "TSF_INTERNAL_DATA": INTERNAL_DATA,
                "TSF_IMG_POOL": roles["img"],
                "TSF_ARCHIVE_POOL": roles["archive"],
                "TSF_CACHE_POOL": roles["cache"],
                "TSF_CARD_UUID": uuid,
                "TSF_CARD_MNT": CARD_MNT,
                "TSF_IMG": base_of(roles["img"]) + "/teslacam.img",
                "TSF_ARCHIVE": base_of(roles["archive"]) + "/archive",
                "TSF_CACHE": base_of(roles["cache"]) + "/cache",
                "TSF_LOG_DIR": INTERNAL_DATA + "/logs",
                "TSF_LIVE_LOG": INTERNAL_DATA + "/logs/tesla-live.log",
                "TSF_LIVE_STATE": INTERNAL_DATA + "/live-state.json",
            }
        else:
            logical_arc = (CARD_MNT.rstrip("/") + "/archive") if use_legacy_arc else (logical_home + "/archive")
            conf_updates = {
                "TSF_CARD_UUID": uuid,
                "TSF_CARD_MNT": CARD_MNT,
                "TSF_IMG": logical_home + "/teslacam.img",
                "TSF_ARCHIVE": logical_arc,
                "TSF_CACHE": logical_home + "/cache",
                "TSF_LOG_DIR": logical_home + "/logs",
                "TSF_LIVE_LOG": logical_home + "/logs/tesla-live.log",
                "TSF_LIVE_STATE": logical_home + "/live-state.json",
            }
        _update_sentry_conf(conf_updates)
        _apply_runtime_card_paths(uuid, CARD_MNT, fs_img, fs_arc, fs_cache, fs_logs)
        _start_storage_services()
        return storage_status()


def storage_card_format(body):
    """Format an external TF card to MBR/ext4 in a background job, create teslacam.img, and keep all internal configs."""
    if not isinstance(body, dict):
        raise ValueError("参数错误")
    disk = str(body.get("disk") or "").strip()
    confirm = str(body.get("confirm") or "").strip()
    preset_name = str(body.get("preset") or "balanced")
    if not disk or confirm != disk:
        raise ValueError("请输入完整磁盘名（如 %s）二次确认后再格式化" % (disk or "mmcblk1"))
    if storage_busy():
        raise ValueError("已有存储维护任务正在执行")
    pc = _load_prepare_card()
    if pc is None:
        raise ValueError("缺少 prepare-card.py，无法格式化存储卡")
    with _storage_edit_lock:
        if storage_busy():
            raise ValueError("已有存储维护任务正在执行")
        cards = pc.discover_cards(root=CARD_ROOT, data_mount=CARD_MNT)
        target = next((c for c in cards if c["name"] == disk), None)
        if not target:
            raise ValueError("未检测到外置存储卡：" + disk)
        if not target.get("safe_to_format"):
            raise ValueError("安全护栏拒绝格式化 %s：%s" % (disk, target.get("block_reason") or "受保护磁盘"))
        with _storage_job_lock:
            _storage_job.update(state="running", message="准备格式化外置 TF 卡 /dev/" + disk, percent=5)

        def update(message, percent):
            with _storage_job_lock:
                _storage_job.update(message=message, percent=percent)

        def work():
            try:
                with _storage_edit_lock:
                    update("正在停止存储服务并释放旧挂载", 15)
                    _stop_storage_services_for_format()
                    usb_locked = False
                    try:
                        need_flock = (os.name == "posix" and hasattr(fcntl, "flock")
                                      and os.path.isdir(os.path.dirname(USB_LOCK_FILE) or "."))
                        if need_flock:
                            for _ in range(5):
                                if _acquire_usb_flock():
                                    usb_locked = True
                                    break
                                time.sleep(0.4)
                            if not usb_locked:
                                raise RuntimeError("U 盘正被其他任务占用，无法格式化，请稍后重试")
                        else:
                            try:
                                usb_locked = bool(_acquire_usb_flock())
                            except Exception:
                                usb_locked = False
                        update("正在分区并格式化 /dev/%s 为 ext4" % disk, 35)
                        res = pc.format_card_ext4(disk, confirm, data_mount=CARD_MNT, root=CARD_ROOT)
                        chosen = _select_card_preset(res.get("allocation"), preset_name)
                        mode, roles = _effective_storage_layout()
                        fs_mnt = _card_fs_path(CARD_MNT)
                        fs_data_home = os.path.join(fs_mnt, "tesla-sentry")
                        fs_int_home = _card_fs_path(INTERNAL_DATA)
                        os.makedirs(fs_data_home, exist_ok=True)
                        if mode == "hybrid":
                            fs_img = (os.path.join(fs_int_home, "teslacam.img") if roles["img"] == "internal"
                                      else os.path.join(fs_data_home, "teslacam.img"))
                            fs_arc = (os.path.join(fs_int_home, "archive") if roles["archive"] == "internal"
                                      else os.path.join(fs_data_home, "archive"))
                            fs_cache = (os.path.join(fs_int_home, "cache") if roles["cache"] == "internal"
                                        else os.path.join(fs_data_home, "cache"))
                            fs_logs = os.path.join(fs_int_home, "logs")
                            for d in (os.path.dirname(fs_img), fs_arc, fs_cache, fs_logs):
                                os.makedirs(d, exist_ok=True)
                        else:
                            fs_img = os.path.join(fs_data_home, "teslacam.img")
                            fs_arc = os.path.join(fs_data_home, "archive")
                            fs_cache = os.path.join(fs_data_home, "cache")
                            fs_logs = os.path.join(fs_data_home, "logs")
                            for d in (fs_data_home, fs_arc, fs_cache, fs_logs):
                                os.makedirs(d, exist_ok=True)
                        if not (mode == "hybrid" and roles["img"] == "internal" and os.path.isfile(fs_img)):
                            update("正在创建 %d GB 车机虚拟 U 盘镜像" % chosen["size_gb"], 65)
                            mkexfat = _resolve_mkexfat_script()
                            r = subprocess.run([sys.executable, "-B", mkexfat, fs_img, str(chosen["size_gb"])],
                                               capture_output=True, text=True, timeout=180)
                            if r.returncode != 0:
                                raise ValueError("创建车机虚拟 U 盘镜像失败：" + (r.stderr or r.stdout or "").strip()[-200:])
                        update("正在保存存储配额并启动服务", 85)
                        values = dict(archive_gib=chosen["archive_gb"], drive_gib=chosen["drive_gb"],
                                      free_min_gib=chosen["free_min_gb"], free_target_gib=chosen["free_target_gb"])
                        storage_allocation.save(values, policy=storage_allocation.load_policy_compatible())
                        uuid = res.get("uuid", "")
                        logical_home = CARD_MNT.rstrip("/") + "/tesla-sentry"
                        if mode == "hybrid":
                            base_of = lambda p: INTERNAL_DATA if p == "internal" else logical_home
                            conf_updates = {
                                "TSF_STORAGE_MODE": "hybrid",
                                "TSF_INTERNAL_DATA": INTERNAL_DATA,
                                "TSF_IMG_POOL": roles["img"],
                                "TSF_ARCHIVE_POOL": roles["archive"],
                                "TSF_CACHE_POOL": roles["cache"],
                                "TSF_CARD_UUID": uuid,
                                "TSF_CARD_MNT": CARD_MNT,
                                "TSF_IMG": base_of(roles["img"]) + "/teslacam.img",
                                "TSF_ARCHIVE": base_of(roles["archive"]) + "/archive",
                                "TSF_CACHE": base_of(roles["cache"]) + "/cache",
                                "TSF_LOG_DIR": INTERNAL_DATA + "/logs",
                                "TSF_LIVE_LOG": INTERNAL_DATA + "/logs/tesla-live.log",
                                "TSF_LIVE_STATE": INTERNAL_DATA + "/live-state.json",
                            }
                        else:
                            conf_updates = {
                                "TSF_CARD_UUID": uuid,
                                "TSF_CARD_MNT": CARD_MNT,
                                "TSF_IMG": logical_home + "/teslacam.img",
                                "TSF_ARCHIVE": logical_home + "/archive",
                                "TSF_CACHE": logical_home + "/cache",
                                "TSF_LOG_DIR": logical_home + "/logs",
                                "TSF_LIVE_LOG": logical_home + "/logs/tesla-live.log",
                                "TSF_LIVE_STATE": logical_home + "/live-state.json",
                            }
                        _update_sentry_conf(conf_updates)
                        _apply_runtime_card_paths(uuid, CARD_MNT, fs_img, fs_arc, fs_cache, fs_logs)
                    finally:
                        if usb_locked:
                            try:
                                _release_usb_flock()
                            except Exception:
                                pass
                    _start_storage_services()
                with _storage_job_lock:
                    _storage_job.update(state="done", message="TF 存储卡格式化与初始化完成", percent=100)
            except Exception as exc:
                _invalidate_card_cache()
                with _storage_job_lock:
                    _storage_job.update(state="error", message=str(exc))

        try:
            threading.Thread(target=work, daemon=True, name="storage-card-format").start()
        except Exception:
            with _storage_job_lock:
                _storage_job.update(state="error", message="无法启动格式化任务，请稍后重试")
            raise
        return dict(ok=True, job=storage_job())


def storage_apply(body):
    if not isinstance(body, dict) or not isinstance(body.get('values'), dict):
        raise ValueError('存储参数不完整')
    if storage_busy():
        raise ValueError('正在调整 U 盘容量')
    with _storage_edit_lock:
        if storage_busy():
            raise ValueError('正在调整 U 盘容量')
        current = storage_status()
        if body.get('revision') != current['revision']:
            return dict(ok=False, msg='存储配置已变化，请重新加载', conflict=True)
        values = storage_allocation.validate_values(body['values'], current['usb_gib'])
        values['drive_gib'] = values['archive_gib']
        if 'policy' in body:
            storage_allocation.validate_policy(body['policy'])
        storage_allocation.check_budget(values, current['usb_gib'], current['disk'])
        locked_bytes = int(current['disk'].get('locked_bytes') or 0)
        if locked_bytes > 0 and values['archive_gib'] * storage_allocation.GIB < locked_bytes:
            raise ValueError('归档容量不能小于当前已锁定录像占用（%.1f GB），请先解锁部分录像'
                             % (locked_bytes / storage_allocation.GIB))
        old = current['values']
        affects_old = (
            values['archive_gib'] < old['archive_gib']
            or values['free_target_gib'] > old['free_target_gib']
            or values['free_min_gib'] > old['free_min_gib']
        )
        if affects_old and body.get('confirmed') is not True:
            over = max(0.0, current['disk']['archive_bytes'] / storage_allocation.GIB - values['archive_gib'])
            return dict(ok=False, confirm=True, msg='保存后可能按时间从旧到新清理超出上限的未锁定录像，是否继续？',
                        archive_over_gib=round(over, 2), drive_over_gib=round(over, 2),
                        other_over_gib=0.0)
        storage_allocation.save(values)
        refresh_storage_settings()
        return storage_status()


def _ensure_live_sync_running():
    """Ensure tesla-live sync daemon is running after USB resize completes."""
    try:
        if _proc_running(LIVE_SCRIPT):
            return False
        if os.path.isfile("/etc/init.d/tesla-live"):
            subprocess.Popen(["/etc/init.d/tesla-live", "start"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    except Exception:
        pass
    return False


def storage_start_resize(body):
    # Old pages only acknowledged pausing recording and must never authorize erasure.
    if not isinstance(body, dict) or body.get('clear_confirmed') is not True:
        raise ValueError('请确认清空车机 U 盘中的全部内容后再调整容量')
    if storage_busy():
        raise ValueError('已有容量调整任务')
    with _storage_edit_lock:
        if storage_busy():
            raise ValueError('已有容量调整任务')
        current = storage_status()
        if body.get('revision') != current['revision']:
            raise ValueError('存储配置已变化，请重新加载')
        size = body.get('usb_gib')
        has_new_values = 'values' in body and body['values'] is not None
        has_new_policy = 'policy' in body and body['policy'] is not None
        target_values = (storage_allocation.validate_values(body['values'], size)
                         if has_new_values else storage_allocation.validate_values(current['values'], size))
        target_values['drive_gib'] = target_values['archive_gib']
        if has_new_policy:
            storage_allocation.validate_policy(body['policy'])
        storage_allocation.check_budget(target_values, size, current['disk'])
        locked_bytes = int(current['disk'].get('locked_bytes') or 0)
        if locked_bytes > 0 and target_values['archive_gib'] * storage_allocation.GIB < locked_bytes:
            raise ValueError('归档容量不能小于当前已锁定录像占用（%.1f GB），请先解锁部分录像'
                             % (locked_bytes / storage_allocation.GIB))
        if size * storage_allocation.GIB == current['disk']['usb_bytes']:
            raise ValueError('U 盘容量未改变')
        if usb_attached or os.path.ismount(MNT):
            raise ValueError('请先结束 U 盘文件管理并恢复车机导出')
        with _storage_job_lock:
            _storage_job.update(state='running', message='正在等待车机 55 秒无写入安全窗', percent=2)
        def update(message, percent):
            with _storage_job_lock:
                _storage_job.update(message=message, percent=percent)
        def work():
            recovery = False
            try:
                deadline = time.monotonic() + storage_resize.CLEAN_WAIT_TIMEOUT_SECONDS
                while True:
                    # Phase 1: Read-only wait for Tesla's 55s VolumeDirty==0 clean window (does not block live-sync).
                    win = storage_resize.wait_for_clean_window(IMG, progress=update, deadline=deadline)
                    # Phase 2: Acquire exclusive USB locks and re-verify still clean before disconnecting UDC.
                    with _storage_edit_lock, usb_lock:
                        if usb_attached or os.path.ismount(MNT) or not _acquire_usb_flock():
                            raise ValueError('U 盘正被其他任务占用，请稍后重试')
                        try:
                            if not storage_resize.confirm_still_clean(IMG, win):
                                update('检测到新一轮车机写盘，继续等待下一个 55 秒安全窗…', 5)
                                continue
                            script = os.path.join(os.path.dirname(__file__), 'mkexfat.py')
                            if not os.path.isfile(script):
                                script = os.path.join(os.path.dirname(__file__), 'scripts', 'mkexfat.py')
                            storage_resize.resize(
                                IMG, int(size), GADGET_DIR, _udc(), script, update, wait_clean=False
                            )
                            if has_new_values or has_new_policy:
                                update('正在保存新的存储配额', 95)
                                storage_allocation.save(target_values)
                                refresh_storage_settings()
                        except storage_resize.ResizeError as exc:
                            recovery = getattr(exc, 'needs_recovery', False)
                            raise
                        finally:
                            IMAGE_INDEX.invalidate()
                            if not recovery:
                                _release_usb_flock()
                    break
                if not recovery:
                    _ensure_live_sync_running()
                with _storage_job_lock:
                    _storage_job.update(state='done', message='容量调整完成', percent=100)
            except Exception as exc:
                recovery = recovery or storage_resize.pending_recovery(IMG)
                with _storage_job_lock:
                    _storage_job.update(state='recovery' if recovery else 'error', message=str(exc))
        try:
            threading.Thread(target=work, daemon=True, name='storage-resize').start()
        except Exception:
            with _storage_job_lock:
                _storage_job.update(state='error', message='无法启动容量调整，请稍后重试')
            raise
        return dict(ok=True, job=storage_job())


def drive_classify(start, duration, gears, previous):
    """按录像时间衔接挡位与静止状态。返回整组分类、片尾时刻及后续片段需要的状态。
    状态码: 0=P挡, 1=D挡行驶, 2=R挡行驶, 4=D/R挡静止(如自动驻车Hold, |v|<=0.5km/h)。
    连续处于 P 挡或静止(0/4)满 DRIVE_PARK_SECONDS(300s) 即判定停车并切分行程。"""
    end = start + duration
    prior_end, driving, parked_at = previous
    if prior_end is None or start > prior_end + DRIVE_MAX_GAP:
        driving = parked_at = None

    def status(t):
        if parked_at is not None and t - parked_at >= DRIVE_PARK_SECONDS:
            return "parked"
        return "drive" if driving else "unknown"

    seen = set()
    cursor = start
    for offset, gear in gears:
        at = start + offset
        if at > cursor:
            seen.add(status(cursor))
        if gear in (1, 2):
            driving, parked_at = True, None
        elif gear in (0, 4) and parked_at is None:
            parked_at = at
        cursor = at
    seen.add(status(cursor))
    kind = "drive" if "drive" in seen else ("unknown" if "unknown" in seen else "parked")
    return kind, (max(end, prior_end or end), driving, parked_at)


def _expand_drive_locks_within_budget(locks):
    """Expand locked DriveClips trips to newly recorded clips of the same trip while respecting archive lock headroom."""
    if not any(key.startswith('DriveClips/') for key in locks):
        return locks
    expanded = set(locks)
    cap = None
    if ARCHIVE_TOTAL_GB > 0:
        budget = int(round(float(ARCHIVE_TOTAL_GB) * (1 << 30)))
        reserve = min(1 << 30, int(budget * 0.1)) if ARCHIVE_TOTAL_GB >= 2.0 else 0
        cap = max(0, budget - reserve)
    for trip in drive_groups(list_events("DriveClips")["DriveClips"]):
        tkeys = {'DriveClips/' + event['name'] for event in trip['events']}
        if not (tkeys & locks):
            continue
        new_keys = tkeys - expanded
        if not new_keys:
            continue
        if cap is not None:
            cand = expanded | new_keys
            if storage_allocation.locked_usage(ARCHIVE, cand) > cap:
                continue
        expanded.update(new_keys)
    if expanded != locks:
        storage_allocation.save(sorted(expanded), os.path.join(ARCHIVE, '.recording-locks.json'))
        return expanded
    return locks


DRIVE_COPY_BUSY_BPS = max(4 * 1024 * 1024, int(os.environ.get("TSF_DRIVE_COPY_BUSY_MBPS", "8")) * 1024 * 1024)
DRIVE_COPY_BURST_BPS = max(4 * 1024 * 1024, int(os.environ.get("TSF_DRIVE_COPY_BURST_MBPS", "6")) * 1024 * 1024)
DRIVE_COPY_URGENT_AGE_SEC = 2100.0  # >35 min old in 60-min RecentClips window: never throttle (protect footage!)


def _make_drive_copy_throttle(clip_dt=None, newest_dt=None):
    """Pace DriveArchive disk copies during foreground playback while staying well above
    Tesla's 6-cam write rate (~3.5 MB/s) and disabling pacing if a clip nears the 60-min overwrite edge."""
    if clip_dt is not None and newest_dt is not None:
        try:
            if (newest_dt - clip_dt).total_seconds() >= DRIVE_COPY_URGENT_AGE_SEC:
                return None
        except Exception:
            pass

    def _throttle(chunk_bytes, io_elapsed):
        active_play = MEDIA_ACTIVE[0] > 0 or USER_TRANS[0] > 0 or _part_running > 0
        if not active_play:
            return 0.0
        target_bps = DRIVE_COPY_BURST_BPS if (MEDIA_ACTIVE[0] >= 4 or _part_running >= 2) else DRIVE_COPY_BUSY_BPS
        target_sec = chunk_bytes / float(target_bps)
        return max(0.0, min(0.08, target_sec - max(0.0, io_elapsed)))

    return _throttle


def _drive_copy_image_entry(entry, dst_path, clip_dt=None, newest_dt=None):
    throttle = _make_drive_copy_throttle(clip_dt, newest_dt)
    drop_src = False
    if clip_dt is not None and newest_dt is not None:
        try:
            drop_src = (newest_dt - clip_dt).total_seconds() >= 120.0
        except Exception:
            drop_src = False
    try:
        return IMAGE_INDEX.copy_to_file(
            entry, dst_path, throttle_fn=throttle, drop_cache=True, drop_src_cache=drop_src
        )
    except TypeError:
        return IMAGE_INDEX.copy_to_file(entry, dst_path)


class DriveArchive:
    def __init__(self):
        try:
            with open(DRIVE_STATE, encoding="utf-8") as stream:
                self.records = json.load(stream)
            if not isinstance(self.records, dict):
                self.records = {}
        except (OSError, ValueError):
            self.records = {}
        self.limit_reported = False

    def rotate(self, retained, used):
        """优先整段行程淘汰；单次长行程超过配额时，从最早的分钟片段开始清理。"""
        locks = _expand_drive_locks_within_budget(recording_locks())
        limit = int(round(float(DRIVE_MAX_GB) * (1 << 30)))
        if limit <= 0 or used <= limit:
            return used
        events = [event for event in list_events("DriveClips")["DriveClips"]
                  if re.fullmatch(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d", event["name"])
                  and _ev_dt(event["name"])
                  and not os.path.islink(os.path.join(retained, event["name"]))]
        trips = list(reversed(drive_groups(events)))
        removed = 0
        for index, trip in enumerate(trips):
            if used <= limit:
                break
            newest_trip = index == len(trips) - 1
            # 永远保留最新片段；正常写入前已排除单片超过配额的情况。
            candidates = trip["events"][:-1] if newest_trip else trip["events"]
            for event in candidates:
                name = event["name"]
                if "DriveClips/" + name in locks:
                    continue
                path = os.path.join(retained, name)
                size = _dir_size(path)
                if not _tombstone("DriveClips", name):
                    raise OSError("无法记录行车记录清理状态")
                shutil.rmtree(path)
                used -= size
                removed += 1
                if newest_trip and used <= limit:
                    break
        if removed:
            print("行车记录已清理 %d 个旧片段" % removed, flush=True)
        return used

    def review(self):
        recent = os.path.join(ARCHIVE, "RecentClips")
        retained = os.path.join(ARCHIVE, "DriveClips")
        try:
            with open(PRUNED_FILE, encoding="utf-8") as stream:
                pruned = {line.strip() for line in stream}
        except FileNotFoundError:
            pruned = set()
        os.makedirs(retained, exist_ok=True)
        img_recent = IMAGE_INDEX.list_category("RecentClips")
        name_set = set(n for n in img_recent
                       if re.fullmatch(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d", n) and _ev_dt(n))
        if os.path.isdir(recent):
            for n in os.listdir(recent):
                if re.fullmatch(r"\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d", n) and _ev_dt(n):
                    name_set.add(n)
        names = sorted(name_set)
        newest_dt = _ev_dt(names[-1]) if names else None
        previous = (None, None, None)
        seed = max((name for name in self.records if not names or name < names[0]), default=None)
        records = {seed: self.records[seed]} if seed else {}
        if seed:
            previous = records[seed]["end"]
        used = _dir_size(retained)
        changed = False
        full = False
        for name in names:
            base_files = [os.path.join(recent, name, "%s-%s.mp4" % (name, cam)) for cam in DRIVE_CAMERAS]
            files = []
            cams_found = []
            stats = None
            from_image = False
            try:
                cand_stats = [os.stat(p) for p in base_files]
                if all(stat.S_ISREG(st.st_mode) and st.st_size > 0 for st in cand_stats):
                    files = list(base_files)
                    cams_found = list(DRIVE_CAMERAS)
                    stats = list(cand_stats)
                    for cam in DRIVE_OPTIONAL_CAMERAS:
                        opt_p = os.path.join(recent, name, "%s-%s.mp4" % (name, cam))
                        try:
                            opt_st = os.stat(opt_p)
                        except OSError:
                            continue
                        if stat.S_ISREG(opt_st.st_mode) and opt_st.st_size > 0:
                            files.append(opt_p)
                            cams_found.append(cam)
                            stats.append(opt_st)
            except FileNotFoundError:
                stats = None
            if stats is not None:
                signature = [[st.st_mtime_ns, st.st_size] for st in stats]
                front_src = files[0]
                size = sum(st.st_size for st in stats)
            else:
                img_ev = img_recent.get(name)
                if not img_ev:
                    continue
                vids = img_ev["videos"]
                base_entries = [vids.get("%s-%s.mp4" % (name, cam)) for cam in DRIVE_CAMERAS]
                if not all(e is not None and e.size > 0 for e in base_entries):
                    continue
                entries = list(base_entries)
                cams_found = list(DRIVE_CAMERAS)
                for cam in DRIVE_OPTIONAL_CAMERAS:
                    opt_e = vids.get("%s-%s.mp4" % (name, cam))
                    if opt_e is not None and opt_e.size > 0:
                        entries.append(opt_e)
                        cams_found.append(cam)
                from_image = True
                signature = [["img", e.vol_id, e.first_cluster, e.size, e.mtime] for e in entries]
                front_src = entries[0]
                size = sum(e.size for e in entries)
            cached = self.records.get(name)
            if cached and cached.get("v") == DRIVE_STATE_VERSION and cached["files"] == signature:
                duration, gears = cached["info"]
            else:
                duration, gears = drive_clip_gears(front_src)
            start = (_ev_dt(name) - datetime.datetime(1970, 1, 1)).total_seconds()
            kind, previous = drive_classify(start, duration, gears, previous)
            records[name] = {"v": DRIVE_STATE_VERSION, "files": signature, "info": [duration, gears],
                             "end": list(previous), "kind": kind}
            if kind != "drive" or "DriveClips/" + name in pruned:
                continue
            dest_dir = os.path.join(retained, name)
            max_bytes = int(round(float(DRIVE_MAX_GB) * (1 << 30))) if DRIVE_MAX_GB > 0 else 0
            if os.path.exists(dest_dir):
                # 已有旧 4 路归档目录且源片段仍在 RecentClips 时，自动补齐缺失的可选镜头（如 HW4 左右 B 柱）
                if not os.path.isdir(dest_dir) or len(cams_found) <= len(DRIVE_CAMERAS):
                    continue
                if from_image:
                    missing_entries = [
                        e for e in entries
                        if not (os.path.isfile(os.path.join(dest_dir, e.name))
                                and os.path.getsize(os.path.join(dest_dir, e.name)) > 0)
                    ]
                    if not missing_entries:
                        continue
                    extra_size = sum(e.size for e in missing_entries)
                    if max_bytes <= 0 or (_dir_size(dest_dir) + extra_size) > max_bytes:
                        full = True
                        continue
                    avail_mb = free_mb(ARCHIVE)
                    if 0 <= avail_mb < FREE_MIN_MB:
                        continue
                    added_cams = []
                    clip_dt = _ev_dt(name)
                    for entry in missing_entries:
                        target = os.path.join(dest_dir, entry.name)
                        tmp_path = os.path.join(dest_dir, ".tmp.%d.%s" % (os.getpid(), entry.name))
                        try:
                            _drive_copy_image_entry(entry, tmp_path, clip_dt=clip_dt, newest_dt=newest_dt)
                            os.replace(tmp_path, target)
                            added_cams.append(cam_of(entry.name))
                        finally:
                            if os.path.exists(tmp_path):
                                try:
                                    os.unlink(tmp_path)
                                except OSError:
                                    pass
                    fd = os.open(dest_dir, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    used += extra_size
                    changed = True
                    diag_log("DEBUG", "drive", "backfill_cams", name=name, src="image",
                             added=",".join(added_cams), cam_n=len(cams_found), bytes=extra_size)
                else:
                    missing_pairs = [
                        (p, st) for p, st in zip(files, stats)
                        if not (os.path.isfile(os.path.join(dest_dir, os.path.basename(p)))
                                and os.path.getsize(os.path.join(dest_dir, os.path.basename(p))) > 0)
                    ]
                    if not missing_pairs:
                        continue
                    extra_size = sum(st.st_size for _, st in missing_pairs)
                    if max_bytes <= 0 or (_dir_size(dest_dir) + extra_size) > max_bytes:
                        full = True
                        continue
                    added_cams = []
                    linked_targets = []
                    try:
                        for p, source_stat in missing_pairs:
                            target = os.path.join(dest_dir, os.path.basename(p))
                            os.link(p, target)
                            linked_targets.append(target)
                            linked_stat = os.stat(target)
                            if (not os.path.samestat(linked_stat, source_stat)
                                    or (linked_stat.st_size, linked_stat.st_mtime_ns)
                                    != (source_stat.st_size, source_stat.st_mtime_ns)):
                                raise OSError("行车片段正在更新")
                            added_cams.append(cam_of(os.path.basename(p)))
                        fd = os.open(dest_dir, os.O_RDONLY | os.O_DIRECTORY)
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                    except OSError:
                        for target in linked_targets:
                            try:
                                os.unlink(target)
                            except OSError:
                                pass
                        raise
                    used += extra_size
                    changed = True
                    diag_log("DEBUG", "drive", "backfill_cams", name=name, src="archive",
                             added=",".join(added_cams), cam_n=len(cams_found), bytes=extra_size)
                continue
            if max_bytes <= 0 or size > max_bytes:
                full = True
                continue
            if from_image:
                avail_mb = free_mb(ARCHIVE)
                if 0 <= avail_mb < FREE_MIN_MB:
                    continue
                staging = tempfile.mkdtemp(dir=ARCHIVE, prefix=".drive-copy-")
                clip_dt = _ev_dt(name)
                try:
                    for entry in entries:
                        _drive_copy_image_entry(
                            entry, os.path.join(staging, entry.name),
                            clip_dt=clip_dt, newest_dt=newest_dt,
                        )
                    fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    os.rename(staging, dest_dir)
                finally:
                    if os.path.isdir(staging):
                        shutil.rmtree(staging)
            else:
                staging = tempfile.mkdtemp(dir=ARCHIVE, prefix=".drive-link-")
                try:
                    for p in files:
                        target = os.path.join(staging, os.path.basename(p))
                        os.link(p, target)
                    for p, source_stat in zip(files, stats):
                        target = os.path.join(staging, os.path.basename(p))
                        linked_stat = os.stat(target)
                        if (not os.path.samestat(linked_stat, source_stat)
                                or (linked_stat.st_size, linked_stat.st_mtime_ns)
                                != (source_stat.st_size, source_stat.st_mtime_ns)):
                            raise OSError("行车片段正在更新")
                    fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    os.rename(staging, dest_dir)
                finally:
                    if os.path.isdir(staging):
                        shutil.rmtree(staging)
            used += size
            changed = True
            diag_log("DEBUG", "drive", "archive_clip", name=name, src=("image" if from_image else "archive"),
                     cam_n=len(cams_found), cams=",".join(cams_found), bytes=size)
        if changed:
            fd = os.open(retained, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        # 四路新文件已完整链接并发布后，才允许清理旧归档。失败后的超额也会在下次检查重试。
        remaining = self.rotate(retained, used)
        changed = changed or remaining != used
        if changed:
            invalidate_events_cache()
            fd = os.open(retained, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        if full and not self.limit_reported:
            print("行车记录片段超过容量限制", flush=True)
        self.limit_reported = full
        if records == self.records:
            return
        fd, tmp = tempfile.mkstemp(dir=ARCHIVE, prefix=".drive-state-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(records, stream, separators=(",", ":"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, DRIVE_STATE)
        finally:
            if os.path.isfile(tmp):
                os.unlink(tmp)
        self.records = records


def free_mb(p):
    try:
        if hasattr(os, "statvfs"):
            st = os.statvfs(p)
            return st.f_bavail * st.f_frsize // 1048576
        return shutil.disk_usage(p).free // 1048576
    except OSError:
        return -1


def _ev_dt(name):
    """事件目录名就是片段起始时间 (2026-11-05_08-00-23)。
    用文件名里的车机时间来比较, 不受盒子时区设错的影响"""
    try:
        return datetime.datetime.strptime(name[:19], "%Y-%m-%d_%H-%M-%S")
    except ValueError:
        return None


def _dir_size(p, deduplicate=False):
    sz = 0
    seen = set()
    for root, _, files in os.walk(p):
        for f in files:
            try:
                st = os.stat(os.path.join(root, f))
            except OSError:
                pass
            else:
                if deduplicate and st.st_nlink > 1:
                    inode = (st.st_dev, st.st_ino)
                    if inode in seen:
                        continue
                    seen.add(inode)
                sz += st.st_size
    return sz


def _tombstone(cat, ev):
    """记录已清理的事件, 同步端读到就跳过, 防止 删除→重抄 死循环"""
    try:
        with open(PRUNED_FILE, "a", encoding="utf-8") as f:
            f.write("%s/%s\n" % (cat, ev))
            f.flush()
            os.fsync(f.fileno())
        return True
    except OSError:
        return False


def _prune_bounded_cache_dir(directory, max_bytes, max_files, suffixes, min_age_sec=3600):
    """Evict stale temp files and oldest cached entries when directory exceeds byte or file-count cap."""
    try:
        if not directory or not os.path.isdir(directory):
            return 0
        now = time.time()
        files = []
        total = 0
        freed = 0
        with os.scandir(directory) as it:
            for entry in it:
                name = entry.name
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if name.endswith(".tmp") or ".tmp." in name:
                    if now - st.st_mtime > 1800:
                        try:
                            os.unlink(entry.path)
                            freed += st.st_size
                        except OSError:
                            pass
                    continue
                if suffixes and not name.endswith(suffixes):
                    continue
                files.append((st.st_mtime, st.st_size, entry.path))
                total += st.st_size
        count = len(files)
        if total <= max_bytes and count <= max_files:
            return freed
        files.sort(key=lambda item: item[0])
        for mtime, sz, path in files:
            if total <= max_bytes and count <= max_files:
                break
            if min_age_sec > 0 and (now - mtime) < min_age_sec:
                continue
            try:
                os.unlink(path)
                total -= sz
                count -= 1
                freed += sz
            except OSError:
                pass
        return freed
    except Exception:
        return 0


def _prune_stale_stitch_tmp(min_age_sec=7200):
    """Remove orphaned export scratch dirs/files in STITCH_DIR not referenced by active/retained STITCH_JOBS."""
    try:
        if not STITCH_DIR or not os.path.isdir(STITCH_DIR):
            return 0
        keep_names = set()
        keep_paths = set()
        with STITCH_LOCK:
            for jid, job in STITCH_JOBS.items():
                keep_names.add("ex-" + jid.replace("/", "_"))
                for k in ("path", "out_path"):
                    p = job.get(k)
                    if p:
                        keep_paths.add(os.path.abspath(p))
        now = time.time()
        freed = 0
        with os.scandir(STITCH_DIR) as it:
            for entry in it:
                if entry.name in keep_names or os.path.abspath(entry.path) in keep_paths:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if now - st.st_mtime < min_age_sec:
                    continue
                try:
                    if stat.S_ISDIR(st.st_mode):
                        sz = _dir_size(entry.path)
                        shutil.rmtree(entry.path, ignore_errors=True)
                        if not os.path.exists(entry.path):
                            freed += sz
                    elif stat.S_ISREG(st.st_mode):
                        os.unlink(entry.path)
                        freed += st.st_size
                except OSError:
                    pass
        return freed
    except Exception:
        return 0


def cleanup_aux_caches(force=False):
    """Low-frequency background bounding of THUMB_DIR, TEL_DIR, and stale STITCH_DIR leftovers."""
    now = time.monotonic()
    if not force:
        if MEDIA_ACTIVE[0] > 0 or USER_TRANS[0] > 0 or _part_running > 0:
            return 0
        if now - _AUX_CACHE_CLEANUP_LAST[0] < AUX_CACHE_CLEANUP_INTERVAL:
            return 0
    _AUX_CACHE_CLEANUP_LAST[0] = now
    freed = 0
    freed += _prune_bounded_cache_dir(THUMB_DIR, THUMB_MAX_BYTES, THUMB_MAX_FILES, (".jpg", ".jpeg", ".png"))
    freed += _prune_bounded_cache_dir(TEL_DIR, TEL_MAX_BYTES, TEL_MAX_FILES, (".json",))
    freed += _prune_stale_stitch_tmp()
    return freed


def _evict_res_cache_for_space(target_free_mb):
    """When disk free space dips below the safety floor, evict transcode + aux caches before touching recordings."""
    try:
        if not os.path.isdir(ARCHIVE):
            return 0
        arc_dev = os.stat(ARCHIVE).st_dev
        freed = 0

        def _evict_dir(directory, pred):
            nonlocal freed
            if not directory or not os.path.isdir(directory):
                return
            try:
                if os.stat(directory).st_dev != arc_dev:
                    return
            except OSError:
                return
            files = []
            with os.scandir(directory) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISREG(st.st_mode) and pred(entry.name):
                        files.append((st.st_mtime, st.st_size, entry.path))
            files.sort(key=lambda item: item[0])
            for _mtime, sz, path in files:
                avail = free_mb(ARCHIVE)
                if avail < 0 or avail >= target_free_mb:
                    break
                try:
                    os.unlink(path)
                    freed += sz
                except OSError:
                    pass

        _evict_dir(RES_DIR, lambda n: (not n.startswith("sentry-6-init-hw-")) and n.endswith((".mp4", ".ts", ".m4s")))
        avail = free_mb(ARCHIVE)
        if 0 <= avail < target_free_mb:
            _evict_dir(THUMB_DIR, lambda n: n.endswith((".jpg", ".jpeg", ".png", ".tmp")))
        avail = free_mb(ARCHIVE)
        if 0 <= avail < target_free_mb:
            _evict_dir(TEL_DIR, lambda n: n.endswith((".json", ".tmp")))
        avail = free_mb(ARCHIVE)
        if 0 <= avail < target_free_mb and STITCH_DIR and os.path.isdir(STITCH_DIR):
            try:
                if os.stat(STITCH_DIR).st_dev == arc_dev:
                    freed += _prune_stale_stitch_tmp(min_age_sec=1800)
            except OSError:
                pass
        return freed
    except Exception:
        return 0


def roll_box():
    """可选旧版天数/单类上限清理（仅在显式配置 TSF_BOX_KEEP_DAYS / TSF_BOX_MAX_GB 时生效）。"""
    n = 0
    locks = recording_locks()
    if BOX_KEEP_DAYS > 0 or BOX_MAX_GB > 0:
        for cat in ("SentryClips", "SavedClips"):
            base = os.path.join(ARCHIVE, cat)
            if not os.path.isdir(base):
                continue
            evs = []
            for e in os.listdir(base):
                dt = _ev_dt(e)
                if dt:
                    evs.append((dt, e))
            if not evs:
                continue
            evs.sort()
            sized = []
            for dt, e in evs:
                p = os.path.join(base, e)
                try:
                    if time.time() - os.path.getmtime(p) < 3600:
                        continue
                    sized.append((dt, e, p, _dir_size(p)))
                except OSError:
                    continue
            if BOX_KEEP_DAYS > 0:
                cutoff = evs[-1][0] - datetime.timedelta(days=BOX_KEEP_DAYS)
                for dt, e, p, _sz in sized:
                    if dt < cutoff and os.path.isdir(p) and cat + '/' + e not in locks:
                        shutil.rmtree(p, ignore_errors=True)
                        if not os.path.isdir(p):
                            n += 1
            if BOX_MAX_GB > 0:
                left = [(dt, e, p, sz) for dt, e, p, sz in sized if os.path.isdir(p)]
                left.sort()
                total = sum(sz for _, _, _, sz in left)
                budget = int(round(float(BOX_MAX_GB) * (1 << 30)))
                for dt, e, p, sz in left:
                    if total <= budget:
                        break
                    if cat + '/' + e in locks:
                        continue
                    shutil.rmtree(p, ignore_errors=True)
                    if not os.path.isdir(p):
                        total -= sz
                        n += 1
    if n:
        with _ARC_SIZE_LOCK:
            _ARC_SIZE_CACHE["t"] = None
        invalidate_events_cache()
    return n


def roll_archive_total(recent_ready=True):
    """统一归档区总量清理：按时间从旧到新跨全部分类淘汰未锁定录像，已锁定录像永久保留。"""
    if ARCHIVE_TOTAL_GB <= 0:
        return 0
    locks = _expand_drive_locks_within_budget(recording_locks())

    rows = []
    seen_inodes = set()
    total = 0
    drive_newest = None
    for cat in ("SentryClips", "SavedClips", "RecentClips", "DriveClips"):
        base = os.path.join(ARCHIVE, cat)
        if not os.path.isdir(base):
            continue
        for e in sorted(os.listdir(base)):
            dt = _ev_dt(e)
            p = os.path.join(base, e)
            if not dt or not os.path.isdir(p) or os.path.islink(p):
                continue
            if cat == "DriveClips" and (drive_newest is None or dt > drive_newest[0]):
                drive_newest = (dt, e)
            sz = 0
            unique_sz = 0
            partial = False
            for root, _, files in os.walk(p):
                for f in files:
                    if f.endswith(".part") or f.startswith(".lock-"):
                        partial = True
                    try:
                        st = os.stat(os.path.join(root, f))
                        inode = (st.st_dev, st.st_ino)
                        sz += st.st_size
                        if inode not in seen_inodes:
                            seen_inodes.add(inode)
                            unique_sz += st.st_size
                    except OSError:
                        pass
            total += unique_sz
            if not partial:
                rows.append((dt, cat, e, p, sz))
    rows.sort(key=lambda x: x[0])
    budget = int(round(float(ARCHIVE_TOTAL_GB) * (1 << 30)))
    s_mode, s_roles = _effective_storage_layout()
    if s_mode == "internal" or (s_mode == "hybrid" and s_roles.get("archive") == "internal"):
        eff_free_target_mb = max(FREE_TARGET_MB, storage_allocation.INTERNAL_OS_RESERVE_GIB * 1024)
    else:
        eff_free_target_mb = max(FREE_TARGET_MB, storage_allocation.DEFAULT_CARD_FREE_MIN_MIB)
    avail0 = free_mb(ARCHIVE)
    if 0 <= avail0 < eff_free_target_mb:
        _evict_res_cache_for_space(eff_free_target_mb)
    newest_drive_name = drive_newest[1] if drive_newest else ""
    n = 0
    for _, cat, e, p, sz in rows:
        available = free_mb(ARCHIVE)
        if total <= budget and (available < 0 or available >= eff_free_target_mb):
            break
        if cat + '/' + e in locks:
            continue
        if cat == "DriveClips" and e == newest_drive_name:
            continue
        if cat == "DriveClips" and not _tombstone(cat, e):
            continue
        shutil.rmtree(p, ignore_errors=True)
        if not os.path.isdir(p):
            total = max(0, total - sz)
            n += 1
    if n:
        with _ARC_SIZE_LOCK:
            _ARC_SIZE_CACHE["t"] = None
        invalidate_events_cache()
    return n


def health_logger():
    """每分钟记一条 内存/负载/ffmpeg 进程数 到持久日志 (环形, 最多 2000 行)。
    内核 lockup 重启会把 dmesg 清空, 这里是唯一能复盘"死前发生了什么"的证据。"""
    fp = "/opt/tesla-sentry/health.log"
    while True:
        try:
            mem = load = "?"
            with open("/proc/meminfo", encoding="ascii") as f:
                for ln in f:
                    if ln.startswith("MemAvailable"):
                        mem = "%dMB" % (int(ln.split()[1]) // 1024)
                        break
            with open("/proc/loadavg", encoding="ascii") as f:
                load = " ".join(f.read().split()[:3])
            ff = 0
            try:
                for pid in os.listdir("/proc"):
                    if not pid.isdigit():
                        continue
                    try:
                        with open("/proc/%s/comm" % pid, encoding="ascii") as f:
                            if f.read().strip() == "ffmpeg":
                                ff += 1
                    except OSError:
                        continue
            except OSError:
                pass
            with open(fp, "a", encoding="utf-8") as f:
                f.write("%s mem=%s load=%s ffmpeg=%d\n" % (
                    time.strftime("%m-%d %H:%M"), mem, load, ff))
            if os.path.getsize(fp) > 300 * 1024:      # 环形截断, 只留最近 ~2000 行
                try:
                    with open(fp, encoding="utf-8") as f:
                        tail = f.readlines()[-2000:]
                    with open(fp, "w", encoding="utf-8") as f:
                        f.writelines(tail)
                except OSError:
                    pass
        except Exception:
            pass
        time.sleep(60)


def disk_guard_cycle(drive):
    with _storage_edit_lock:
        if not storage_card_ready() or storage_busy() or os.environ.get('TSF_ARCHIVE_MAINTENANCE') == '1':
            return
        refresh_storage_settings()
        recent_ready = False
        try:
            drive.review()
            recent_ready = True
        except Exception as ex:
            print("行车记录检查失败: %s" % ex, flush=True)
        try:   # 可选旧版天数/单类上限清理
            roll_box()
        except Exception:
            pass
        try:   # 统一归档区总量上限与空间兜底（跨全部分类淘汰最旧未锁定录像）
            roll_archive_total(recent_ready)
        except Exception:
            pass
        try:   # 车机U盘幽灵占用回收 (位图自愈, 空闲窗口内才动手)
            reclaim_ghost_allocations()
        except Exception:
            pass
        try:   # 低频清理缩略图/遥测/孤儿导出缓存，防止长期运行无界增长
            cleanup_aux_caches(force=False)
        except Exception:
            pass


def disk_guard():
    drive = DriveArchive()
    while True:
        disk_guard_cycle(drive)
        time.sleep(DISK_GUARD_INTERVAL)


# ---------- 飞书推送: 哨兵触发时把信息和触发画面推到群里 ----------
# 机器人 webhook 只能发文字卡片; 要带封面图必须配「自建应用」的 app_id/app_secret
# (应用需开机器人能力 + im:message/im:resource 权限), 由本程序换取 token 上传图片拿 img_key。
NOTIFY_CONF = os.environ.get("TSF_NOTIFY_CONF", "/opt/tesla-sentry/notify.json")
NOTIFY_STATE = os.environ.get("TSF_NOTIFY_STATE", "/opt/tesla-sentry/notify-state.json")
FEISHU_API = "https://open.feishu.cn/open-apis"
PUSHPLUS_API = "https://www.pushplus.plus/send"
BARK_DEFAULT_SERVER = "https://api.day.app"
BARK_LEVELS = ("timeSensitive", "auto", "active", "critical", "passive")
_NC_DEFAULT = {
    "enabled": False, "feishu_enabled": False, "mode": "dm", "webhook": "", "app_id": "", "app_secret": "",
    "receive_id": "", "receive_id_type": "", "public_url": "", "saved": False, "delay": 20,
    "media": "thumb", "quality": "480p", "vdur": 30,
    "pushplus_enabled": False, "pushplus_token": "", "pushplus_topic": "",
    "bark_enabled": False, "bark_url": "", "bark_group": "", "bark_level": "timeSensitive",
}
_TOK = {"v": "", "exp": 0}
CAM_NUM = {0: "前视", 3: "左B柱", 4: "右B柱", 5: "左前翼", 6: "右前翼", 7: "后视"}
CAM_SUFFIX = {0: "front", 3: "left_pillar", 4: "right_pillar",
              5: "left_repeater", 6: "right_repeater", 7: "back"}
REASON_DETAIL = {
    "sentry_aware_object_detection": "侦测到物体移动",
    "sentry_aware_accel": "侦测到碰撞/震动",
    "sentry_aware_door": "车门被拉动",
    "sentry_aware_handle": "门把手被拉动",
    "sentry_panic": "遭遇袭击 (紧急报警)",
    "sentry_trigger": "哨兵模式触发",
    "user_interaction_honk": "按喇叭保存",
    "user_interaction_dashcam_saved": "手动保存",
    "user_interaction_dashcam_menu": "行车记录仪菜单保存",
    "user_interaction_dashcam_icon_tapped": "点击行车记录仪图标",
}


def notify_conf():
    return _sidecar_mod("notify_service").notify_conf(_SELF)


def notify_save(patch):
    return _sidecar_mod("notify_service").notify_save(_SELF, patch)


def _nstate_save(st):
    return _sidecar_mod("notify_service").nstate_save(_SELF, st)


def _pick_clip(cat, name, allow_image=False):
    return _sidecar_mod("notify_service").pick_clip(_SELF, cat, name, allow_image=allow_image)


def _trigger_frame(cat, name, hd=False):
    return _sidecar_mod("notify_service").trigger_frame(_SELF, cat, name, hd=hd)


def _event_trigger_image_with_quality(cat, name):
    return _sidecar_mod("notify_service").event_trigger_image_with_quality(_SELF, cat, name)


def _event_trigger_image(cat, name):
    return _sidecar_mod("notify_service").event_trigger_image(_SELF, cat, name)


def _post_json(url, payload, timeout=12, headers=None):
    return _sidecar_mod("notify_service").post_json(_SELF, url, payload, timeout=timeout, headers=headers)


def _feishu_token(conf):
    return _sidecar_mod("notify_service").feishu_token(_SELF, conf)


def _feishu_upload_bytes(conf, data, content_type="image/jpeg"):
    return _sidecar_mod("notify_service").feishu_upload_bytes(_SELF, conf, data, content_type=content_type)


VID_Q = {"720p": (720, 2200), "480p": (480, 1200), "360p": (360, 550)}   # 输出高度, 目标码率 kbps

FONT_DIR = os.environ.get("TSF_FONTS") or "/opt/tesla-sentry/fonts"
FONT_EXTS = (".ttf", ".otf", ".ttc")
# 字体兜底搜索: 有的盒子把中文字体装在系统目录里, 只要找得到就能烧水印,
# 不必非得放在我们的 FONT_DIR (install.sh 那步失败过很多次, 用户直接覆盖 py 升级也不会带字体)
FONT_ALTS = (
    "/usr/share/fonts", "/usr/lib/fonts", "/usr/local/share/fonts",
    "/opt/usr/share/fonts", "/system/fonts", "/opt/etc/fonts",
)
FONT_NAME = "NotoSansSC.ttf"
FONT_SRC = (
    "https://ghfast.top/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://gcore.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://gh-proxy.org/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://gh-proxy.com/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://fastly.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
)
FONT_MIN = 2 * 1024 * 1024          # 有效的中文字体至少几 MB, 小于这个说明下到的是错误页
_FONT_CACHE = {"at": 0.0, "path": ""}
FONT_LOCK = threading.Lock()


def _font_has_cjk(fp, chars=(0x4E2D, 0x8F66, 0x5239)):
    return _sidecar_mod("watermark_ass").font_has_cjk(fp, chars=chars)


def _wm_font():
    return _sidecar_mod("watermark_ass").wm_font(_SELF)


def _font_dir():
    return _sidecar_mod("watermark_ass").font_dir(_SELF)


def _font_reset():
    return _sidecar_mod("watermark_ass").font_reset(_SELF)


def _wm_fontconf():
    return _sidecar_mod("watermark_ass").wm_fontconf(_SELF)


def _font_valid(fp, min_size=100 * 1024):
    return _sidecar_mod("watermark_ass").font_valid(fp, min_size=min_size)


def _font_download():
    return _sidecar_mod("watermark_ass").font_download(_SELF)


def _wm_ass(fp, ss, dur, meta, size=(1280, 720)):
    return _wm_ass_multi([(fp, ss, dur)], meta, size=size)


def _wm_ass_multi(segments, meta, size=(1280, 720)):
    return _sidecar_mod("watermark_ass").wm_ass_multi(_SELF, segments, meta, size=size)


def _make_push_video(fp, off, quality="480p", dur=30):
    return _sidecar_mod("notify_service").make_push_video(_SELF, fp, off, quality=quality, dur=dur)


def manual_push(conf, src, cat, name, quality="480p"):
    return _sidecar_mod("notify_service").manual_push(_SELF, conf, src, cat, name, quality=quality)


def _feishu_upload_file(conf, path, dur=30, on_progress=None, cancel_ev=None):
    return _sidecar_mod("notify_service").feishu_upload_file(
        _SELF, conf, path, dur=dur, on_progress=on_progress, cancel_ev=cancel_ev,
    )


def _feishu_send_media(conf, file_key, image_key=""):
    return _sidecar_mod("notify_service").feishu_send_media(_SELF, conf, file_key, image_key=image_key)


NOTIFY_THUMB_TTL = 24 * 3600
_NOTIFY_THUMB_WAIT_RETRIES = 2
_NOTIFY_THUMB_WAIT_INTERVAL = 0.8


def _notify_thumb_sig(cat, name, exp, conf=None):
    return _sidecar_mod("notify_service").notify_thumb_sig(_SELF, cat, name, exp, conf=conf)


def _notify_thumb_sig_ok(cat, name, exp_raw, sig, conf=None):
    return _sidecar_mod("notify_service").notify_thumb_sig_ok(_SELF, cat, name, exp_raw, sig, conf=conf)


def _feishu_card(conf, cat, name, img_key=None, test=False, meta_override=None, cam_count=None):
    return _sidecar_mod("notify_service").feishu_card(
        _SELF, conf, cat, name, img_key=img_key, test=test, meta_override=meta_override, cam_count=cam_count,
    )


def _pushplus_ready(conf):
    return _sidecar_mod("notify_service").pushplus_ready(conf)


def _feishu_active(conf):
    return _sidecar_mod("notify_service").feishu_active(_SELF, conf)


def _pushplus_payload(conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    return _sidecar_mod("notify_service").pushplus_payload(
        _SELF, conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb,
    )


def _bark_targets(raw):
    return _sidecar_mod("notify_service").bark_targets(_SELF, raw)


def _bark_ready(conf):
    return _sidecar_mod("notify_service").bark_ready(_SELF, conf)


def _bark_payload(conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    return _sidecar_mod("notify_service").bark_payload(
        _SELF, conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb,
    )


def _feishu_push_one(conf, cat, name, test=False):
    return _sidecar_mod("notify_service").feishu_push_one(_SELF, conf, cat, name, test=test)


def _dm_ready(conf):
    return _sidecar_mod("notify_service").dm_ready(_SELF, conf)


def _feishu_send_dm(conf, card):
    return _sidecar_mod("notify_service").feishu_send_dm(_SELF, conf, card)


NOTIFY_POLL_SECONDS = 5


def notify_push(cat, name, test=False, channel=None, meta_override=None, cam_count=None, has_thumb=None):
    return _sidecar_mod("notify_service").notify_push(
        _SELF, cat, name, test=test, channel=channel,
        meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb,
    )


def _ev_ts(name):
    return _sidecar_mod("notify_service").ev_ts(name)


def notify_scan():
    return _sidecar_mod("notify_service").notify_scan(_SELF)


def notify_loop():
    time.sleep(NOTIFY_POLL_SECONDS)
    while True:
        try:
            notify_scan()
        except Exception:
            pass
        time.sleep(NOTIFY_POLL_SECONDS)


def notify_status():
    return _sidecar_mod("notify_service").notify_status(_SELF)


def _variant_path(fp, qv, codec=None, mode=None):
    return _sidecar_mod("preview_engine").variant_path(_SELF, fp, qv, codec=codec, mode=mode)


def _variant_ready(fp, qv, codec=None, mode=None):
    return _sidecar_mod("preview_engine").variant_ready(_SELF, fp, qv, codec=codec, mode=mode)


_thermal_lock = threading.Lock()
_thermal_files = glob.glob('/sys/class/thermal/thermal_zone*/temp')
_thermal_last = 0
_thermal_value = None
_sw_thermal_value = None
_thermal_mode = 0
_thermal_hold = False
_thermal_recovering = False
_thermal_cool_since = None
_hw_thermal_last = 0
_hw_thermal_mode = 3
_hw_thermal_hold = False
_hw_thermal_cool_since = None
_hybrid_burst_last = 0
_hybrid_burst_hold = False


def _read_thermal_max():
    return _sidecar_mod("preview_engine").read_thermal_max(_SELF)


def hybrid_burst_allowed():
    return _sidecar_mod("preview_engine").hybrid_burst_allowed(_SELF)


def hw_thermal_tier():
    return _sidecar_mod("preview_engine").hw_thermal_tier(_SELF)


def preview_cores():
    return _sidecar_mod("preview_engine").preview_cores(_SELF)


def preview_memory_available():
    return _sidecar_mod("preview_engine").preview_memory_available(_SELF)


class SentryPreviewJobs:
    """Only the demand worker owns these stopped encoders. Q_SEM still limits running encoders."""
    def __init__(self):
        self.stopped = {}

    def discard(self, key):
        return _sidecar_mod("preview_engine").jobs_discard(_SELF, self, key)

    def prune(self, keys):
        return _sidecar_mod("preview_engine").jobs_prune(_SELF, self, keys)

    def park(self, key, proc, tmp, mask, deadline):
        return _sidecar_mod("preview_engine").jobs_park(_SELF, self, key, proc, tmp, mask, deadline)


_LITTLE_CORES_CACHE = None


def _little_cores():
    return _sidecar_mod("preview_engine").little_cores(_SELF)


def _hw_preview_affinity(quality, profile, hetero_hybrid=False, hyb_slot=None):
    return _sidecar_mod("preview_engine").hw_preview_affinity(_SELF, quality, profile, hetero_hybrid=hetero_hybrid, hyb_slot=hyb_slot)


def run_variant(cmd, wanted, jobs=None, key=None, preferred=None, hd_preview=False, startup_boost=False,
                on_poll=None, poll_interval=0.45, hw_pipeline=False, hw_affinity=None):
    return _sidecar_mod("preview_engine").run_variant(_SELF, cmd, wanted, jobs=jobs, key=key, preferred=preferred, hd_preview=hd_preview, startup_boost=startup_boost, on_poll=on_poll, poll_interval=poll_interval, hw_pipeline=hw_pipeline, hw_affinity=hw_affinity)


def get_variant(fp, qv, slot=True, wanted=None, jobs=None):
    return _sidecar_mod("preview_engine").get_variant(_SELF, fp, qv, slot=slot, wanted=wanted, jobs=jobs)

# 后台转码作业去重: 同一个 (源片, 画质) 只排一次队。
# 媒体播放请求不再同步等 ffmpeg —— 首帧先用原画顶上, 缓存转好后下一次请求
# 自动命中压缩档。以前 /media 里直接 get_variant() 会把响应头压到转码结束才发,
# 浏览器连 moov 都拿不到, 未预热的文件要点开后干等 10~25 秒。
_VARIANT_JOBS = set()
_VARIANT_JOBS_LOCK = threading.Lock()

_live_changed = threading.Condition()
_live_clients = {}
_live_worker_started = False


def live_keys():
    return _sidecar_mod("preview_engine").live_keys(_SELF)


def playback_archive_name(url):
    return _sidecar_mod("preview_engine").playback_archive_name(_SELF, url)


def live_demand(body):
    return _sidecar_mod("preview_engine").live_demand(_SELF, body)


def playback_variant_state(fp, qv, codec=None, mode=None):
    return _sidecar_mod("preview_engine").playback_variant_state(_SELF, fp, qv, codec=codec, mode=mode)


def _attach_timeline_preview_hints(events, cat, client_hevc=False):
    return _sidecar_mod("preview_engine").attach_timeline_preview_hints(_SELF, events, cat, client_hevc=client_hevc)


PREVIEW_PART_SECONDS = 1
HYBRID_PULSE_SECONDS = 4
PREVIEW_YIELDED_IDLE_SEC = 8.0
PREVIEW_YIELDED_MEDIA_IDLE_SEC = 2.0
_part_cleanup_at = 0
_part_queue_changed = threading.Condition()
_part_waiters = []
_part_ready_changed = threading.Condition()
_active_stream = None
_active_streams = []
_part_running = 0
_PRESTART_INFLIGHT = set()
_watch_gens_lock = threading.Lock()
_watch_gens = {}
_watch_preview_gens = {}
_BIG_CORE_ROTATIONS = ((4, 5, 6, 7), (5, 6, 7, 4), (6, 7, 4, 5), (7, 4, 5, 6))
_BIG_CORE_ROTATIONS_2 = ((4, 5, 6, 7), (6, 7, 4, 5), (4, 6, 5, 7), (5, 7, 4, 6))


def _record_watch_gen(watch, gen, is_preview=False):
    return _sidecar_mod("preview_engine").record_watch_gen(_SELF, watch, gen, is_preview=is_preview)


def _is_watch_gen_obsolete(watch, gen):
    return _sidecar_mod("preview_engine").is_watch_gen_obsolete(_SELF, watch, gen)


def _cancel_watch_streams(watch, gen=0, permanent=False):
    return _sidecar_mod("preview_engine").cancel_watch_streams(_SELF, watch, gen=gen, permanent=permanent)


def _preview_batch_size(quality, ahead, warm, startup_boost, cache_only=False, hw=False, remaining=None):
    return _sidecar_mod("preview_engine").preview_batch_size(_SELF, quality, ahead, warm, startup_boost, cache_only=cache_only, hw=hw, remaining=remaining)


def _should_use_hybrid_pulse(fp, quality, eff_mode, transport, ahead, cache_only, profile=None):
    return _sidecar_mod("preview_engine").should_use_hybrid_pulse(_SELF, fp, quality, eff_mode, transport, ahead, cache_only, profile=profile)


def _can_hetero_hybrid_offload(fp, quality, eff_mode, transport, cache_only, profile=None):
    return _sidecar_mod("preview_engine").can_hetero_hybrid_offload(_SELF, fp, quality, eff_mode, transport, cache_only, profile=profile)


_SHARED_INIT_LOCK = threading.Lock()
_SHARED_INIT_MEM = {}
_HW_FAILED_LOCK = threading.Lock()
_HW_FAILED_CLIPS = {}
_HW_FAILED_TTL = 120.0


class PreviewHwFallbackError(ValueError):
    """Raised when an m=hw fMP4 HLS stream cannot be encoded in HW and must reload as m=sw."""


def _is_hw_preview_failed(fp, quality, codec):
    return _sidecar_mod("preview_engine").is_hw_preview_failed(_SELF, fp, quality, codec)


def _clear_hw_preview_failed():
    return _sidecar_mod("preview_engine").clear_hw_preview_failed(_SELF)


def _preview_profile(fp, quality, codec=None):
    return _sidecar_mod("preview_engine").resolve_preview_profile(_SELF, fp, quality, codec=codec)


def _shared_init_path(quality, codec, eff_mode, width=None, height=None, kbps=None):
    return _sidecar_mod("preview_engine").shared_init_path(_SELF, quality, codec, eff_mode, width=width, height=height, kbps=kbps)


def _get_shared_init(quality, codec, eff_mode, width=None, height=None, kbps=None):
    return _sidecar_mod("preview_engine").get_shared_init(_SELF, quality, codec, eff_mode, width=width, height=height, kbps=kbps)


def _save_shared_init(quality, codec, eff_mode, data, width=None, height=None, kbps=None):
    return _sidecar_mod("preview_engine").save_shared_init(_SELF, quality, codec, eff_mode, data, width=width, height=height, kbps=kbps)


def _min_m4s_frames(part, total_parts, duration, seconds=PREVIEW_PART_SECONDS):
    return _sidecar_mod("preview_engine").min_m4s_frames(part, total_parts, duration, seconds=seconds)


def _min_m4s_dur_ticks(part, total_parts, duration, seconds=PREVIEW_PART_SECONDS):
    return _sidecar_mod("preview_engine").min_m4s_dur_ticks(part, total_parts, duration, seconds=seconds)


def _valid_preview_bytes(data, transport, min_frames=1, min_duration_ticks=0):
    return _sidecar_mod("preview_engine").valid_preview_bytes(_SELF, data, transport, min_frames=min_frames, min_duration_ticks=min_duration_ticks)


def _valid_preview_part(path, transport, min_frames=1, min_duration_ticks=0):
    return _sidecar_mod("preview_engine").valid_preview_part(_SELF, path, transport, min_frames=min_frames, min_duration_ticks=min_duration_ticks)


def _encode_preview_parts(fp, quality, prefix, index, duration, transport, ahead, connected, warm=False,
                          startup_boost=False, cache_only=False, codec=None, hw_hint=False, stream_meta=None,
                          mode=None, hybrid_burst=False, max_parts=None):
    return _sidecar_mod("preview_engine").encode_preview_parts(_SELF, fp, quality, prefix, index, duration, transport, ahead, connected, warm=warm, startup_boost=startup_boost, cache_only=cache_only, codec=codec, hw_hint=hw_hint, stream_meta=stream_meta, mode=mode, hybrid_burst=hybrid_burst, max_parts=max_parts)


def _mem_available_kb():
    return _sidecar_mod("preview_engine").mem_available_kb()


def _hw_preview_slots(mode, quality=None, priority=2):
    return _sidecar_mod("preview_engine").hw_preview_slots(_SELF, mode, quality=quality, priority=priority)


def preview_part(fp, quality, index, duration, transport, ahead, connected, warm=False, prime=False, cache_only=False,
                 lead_ds=999, codec=None, watch="", gen=0, want_init=False, mode=None,
                 max_parts=None, prestart_claim_sec=0.0):
    return _sidecar_mod("preview_engine").preview_part(_SELF, fp, quality, index, duration, transport, ahead, connected, warm=warm, prime=prime, cache_only=cache_only, lead_ds=lead_ds, codec=codec, watch=watch, gen=gen, want_init=want_init, mode=mode, max_parts=max_parts, prestart_claim_sec=prestart_claim_sec)


def preview_init(fp, quality, at_index, duration, connected, codec=None, watch="", gen=0, mode=None):
    """Return fMP4 HLS init.mp4 for this clip, coalescing with any active stream or starting at at_index."""
    return preview_part(
        fp, quality, at_index, duration, "m4s", ahead=False, connected=connected,
        codec=codec, watch=watch, gen=gen, want_init=True, mode=mode,
    )


def _kick_preview_prestart(fp, quality, at_part, duration, codec, watch, gen, claim_sec=2.0):
    return _sidecar_mod("preview_engine").kick_preview_prestart(_SELF, fp, quality, at_part, duration, codec, watch, gen, claim_sec=claim_sec)


_ORIGINAL_ENCODE_PREVIEW_PARTS = _encode_preview_parts


def spawn_variant(fp, qv, preheat=False):
    return _sidecar_mod("preview_engine").spawn_variant(_SELF, fp, qv, preheat=preheat)

CAM_ORDER6 = ["left_pillar", "front", "right_pillar", "left_repeater", "back", "right_repeater"]
CAM_ORDER4 = ["front", "back", "left_repeater", "right_repeater"]


def cam_of(f):
    return f.rsplit("-", 1)[-1][:-4] if "-" in f else f


def clip_key(f):
    """文件名里的片段组标识: '2026-11-01_12-41-49-front.mp4' -> '2026-11-01_12-41-49'
    一个事件目录里常有 10 分钟的多组片段 (每组 4-6 路), 需要按组区分"""
    base = f[:-4] if f.lower().endswith(".mp4") else f
    return base.rsplit("-", 1)[0] if "-" in base else base


def latest_group(names):
    """取时间戳最新的一组片段 (与事件时间最接近的一组)"""
    if not names:
        return []
    groups = {}
    for f in names:
        groups.setdefault(clip_key(f), []).append(f)
    return groups[max(groups)]


def order_files(names):
    """按方位顺序排列 mp4: 6 路左右分列/前后居中, 4 路前后一排、左右B柱一排 (与前端 camSort 一致)"""
    order = CAM_ORDER6 if len(names) >= 6 else CAM_ORDER4
    return sorted(names, key=lambda f: (order.index(cam_of(f)) if cam_of(f) in order else 99, f))


# ---------- 新事件 480p 预热: 点开秒开 ----------
# 实测 (T760 / 8 核): 一段 60 秒的 1280x960 转 480p 要 17~18 秒 (360p 约 16 秒)。
# 播放器默认单路 480p (与飞书推送/导出的默认档位一致), 所以只转那一路:
#   * 触发段 + 前后各一段, 每事件 3 个文件 (~10MB), 不再是 12 个 (整组 4~6 路 x 3 段)
#   * 单路串行, 且只借 Q_SEM 一个名额: 有人在看视频 / 有人在等转码就让位
#   * 最近 2 分钟还在写的事件跳过, 免得转半截文件
PREWARM = {"on": os.environ.get("TSF_PREWARM", "1") != "0", "done": 0, "last": "", "skip": {}}
PREWARM_CATS = ("SentryClips", "SavedClips")
PREWARM_Q = "480p"


# 预热白名单: 只有哨兵 + 手动保存。行车记录 (RecentClips) 每分钟新增一段、很快滚动删除,
# 预转出来的缓存几乎立刻作废, 只会让设备一直满载转码、SoC 长期高温, 所以不预热。
# 用户真的点开行车记录/实时预览时, /media 仍会按需后台转码 (不挡首帧)。
def prewarm_loop():
    return _sidecar_mod("preview_engine").prewarm_loop(_SELF)


def probe_duration(path):
    if _is_img(path) and path.duration:
        return float(path.duration)
    try:
        inp = ffmpeg_input_for(path)
        out = subprocess.run([FFPROBE_BIN, "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", inp],
                             capture_output=True, timeout=20).stdout.decode().strip()
        return float(out)
    except Exception:
        return 0.0


def probe_size(path):
    """返回视频 (宽, 高); 失败返回 None。水印 ASS 的 PlayResX/PlayResY 必须等于输出尺寸,
    否则 libass 会按 帧宽/PlayResX 压缩 x 坐标而字号不变, 元素之间会互相压叠。"""
    try:
        inp = ffmpeg_input_for(path)
        out = subprocess.run([FFPROBE_BIN, "-v", "error", "-select_streams", "v:0",
                              "-show_entries", "stream=width,height",
                              "-of", "csv=s=x:p=0", inp],
                             capture_output=True, timeout=20).stdout.decode().strip()
        w, h = out.replace("\r", "").splitlines()[0].split("x")[:2]
        return int(w), int(h)
    except Exception:
        return None


def probe_fps(path):
    """返回视频帧率 (float); 失败返回 0。原画导出时用来保留源帧率。"""
    try:
        inp = ffmpeg_input_for(path)
        out = subprocess.run([FFPROBE_BIN, "-v", "error", "-select_streams", "v:0",
                              "-show_entries", "stream=r_frame_rate",
                              "-of", "default=nw=1:nk=1", inp],
                             capture_output=True, timeout=20).stdout.decode().strip()
        num, _, den = out.partition("/")
        v = float(num) / (float(den) if den else 1.0)
        return v if 0 < v < 240 else 0.0
    except Exception:
        return 0.0


def mem_available_mb():
    """读取 MemAvailable, 用于合成前的内存兜底检查"""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    return -1


# ---------- 服务端"带水印导出": 给 iOS / 微信 一份标准 H.264 mp4 ----------
# 为什么不用浏览器合成: iOS Safari 的 MediaRecorder 只认 video/webm (微信发不出去),
# iOS 26 起录 mp4 还会被截断(实测只留前几秒)。所以苹果设备改由设备端 ffmpeg 出片。
# 负载控制: 多路时先逐路单独降采样成小文件(同时只解 1 路 1080p), 再拼小文件,
# 避免 2~4 路 1080p 同时解码触发内核 lockup。
# 0 表示"原画": 按源分辨率出片 (单路 1280x960 就是 1280x960, 不再降到 720 行)
EXPORT_Q = {"720p": 720, "480p": 480, "360p": 360, "orig": 0}


EXPORT_RETENTION_SECONDS = 900  # 合成产物保留 15 分钟, 支持 iOS/Safari Range 重试与重复下载
EXPORT_MAX_DURATION = 125       # 单次合成最长约 2 分钟 (防小盒子过热或长时间占满 CPU)


def _prune_export_jobs():
    return _sidecar_mod("export_worker").prune_export_jobs(_SELF)


def cancel_export(job_id):
    return _sidecar_mod("export_worker").cancel_export(_SELF, job_id)


def _export_worker(job_id, paths, out_path, total, wm, q="720p", meta=None, push_info=None):
    return _sidecar_mod("export_worker").export_worker(
        _SELF, job_id, paths, out_path, total, wm, q=q, meta=meta, push_info=push_info,
    )


def start_export(cat, name, cams, wm=True, q="720p", files=None, segments=None,
                 ss=None, dur=None, push_feishu=False):
    return _sidecar_mod("export_worker").start_export(
        _SELF, cat, name, cams, wm=wm, q=q, files=files, segments=segments,
        ss=ss, dur=dur, push_feishu=push_feishu,
    )


# ---------- 行车遥测: 解码视频 SEI 里的 SeiMetadata protobuf ----------
# Tesla 在车辆行驶中录制的片段里, 每帧塞一条 SEI(type 6) NAL,
# payload 以 magic 0x42 0x42 0x69 开头, 后跟 protobuf:
#   1 version, 2 gear(0P/1D/2R/3N), 3 frame_seq, 4 speed_mps, 5 油门%,
#   6 方向盘角度, 7/8 左右转向灯, 9 刹车, 10 AP状态, 11/12 经纬度,
#   13 航向, 14/15/16 三轴加速度
TEL_DIR = os.environ.get("TSF_CACHE", "/opt/mu300") + "/tel-cache"
TEL_SEM = threading.BoundedSemaphore(int(os.environ.get("TSF_TEL_CONN", "1")))


def _pb_varint(b, i):
    return image_media.pb_varint(b, i)


def _mp4_video_samples(fp, max_samples=4000, with_duration=False, with_timing=False):
    """解析 moov, 返回 [(offset, size), ...] 与 lenSize; 失败返回 None"""
    with _open_media(fp) as f:
        return image_media.mp4_video_samples(
            f, max_samples=max_samples, with_duration=with_duration, with_timing=with_timing,
        )


def _tesla_sei(nal):
    return image_media.tesla_sei(nal)


@lru_cache(maxsize=4096)
def clip_continuity(path, size, mtime_ns):
    """Read original edge SEI and sample timing, without decoding or transcoding."""
    try:
        indexed = _mp4_video_samples(path, with_timing=True)
        if not indexed or len(indexed[0]) < 8:
            return None
        with _open_media(path) as stream:
            return image_media.clip_continuity_from_indexed(stream, indexed, sei_fn=_tesla_sei)
    except (OSError, IndexError, TypeError, ValueError, struct.error):
        return None


def drive_clip_gears(path):
    """从前视原片采样 SEI，无需启动解码器。只保存时间和挡位变化。"""
    try:
        indexed = _mp4_video_samples(path, with_duration=True)
        if not indexed:
            return 60, []
        offsets, _prefix, duration = indexed
        if not duration or not offsets:
            return duration or 60, []
        with _open_media(path) as stream:
            return image_media.drive_clip_gears_from_indexed(
                stream, indexed, moving_kmh=DRIVE_MOVING_KMH, sei_fn=_tesla_sei,
            )
    except (IndexError, TypeError, ValueError, struct.error):
        return 60, []


def parse_telemetry(fp, stride=3):
    """从 mp4 SEI 提取遥测, 返回 dict 或 None(无SEI)"""
    r = _mp4_video_samples(fp)
    if not r:
        return None
    offs, len_size = r
    dur = media_duration(fp) or probe_duration(fp)
    if not dur or len(offs) < 2:
        return None
    fsize = _media_size(fp)
    with _open_media(fp) as f, TEL_SEM:
        return image_media.parse_telemetry_from_indexed(
            f, offs, len_size, fsize, dur, stride=stride, sei_fn=_tesla_sei,
        )


def telemetry_cached(fp):
    os.makedirs(TEL_DIR, exist_ok=True)
    try:
        ident, sz, mtime_ns, _mtime = _media_stat_key(fp)
    except OSError:
        return None
    key = hashlib.md5(("%s|%d|%d|g0" % (ident, mtime_ns, sz)).encode()).hexdigest()
    cache = os.path.join(TEL_DIR, key + ".json")
    if os.path.isfile(cache):
        try:
            with open(cache, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if isinstance(cached, dict) and cached.get("_no_sei"):
                return None
            if isinstance(cached, dict) and cached.get("frames"):
                return cached
        except Exception:
            pass
    parsed_ok = False
    try:
        result = parse_telemetry(fp)
        parsed_ok = True
    except Exception:
        result = None
    if parsed_ok:
        try:
            tmp = cache + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(result if result else {"_no_sei": True}, f, separators=(",", ":"))
            os.replace(tmp, cache)
        except OSError:
            pass
    return result


# ---------- 访问认证 ----------
# 默认关闭; 只要配了密码 (auth.conf 里的 pass= 或 sha256=) 就全站开启。
# 除登录页外, 页面/媒体流/下载/接口全部要过认证; 用 HMAC 签名 cookie (默认 30 天) 记住登录,
# 这样 <video>、缩略图、zip 下载这些子请求不会反复弹窗; 同时兼容 HTTP Basic 方便 curl。
# 配置文件: /opt/tesla-sentry/auth.conf  (user= / pass= / sha256= / secret= / ttl=)
AUTH_FILE = os.environ.get("TSF_AUTH_FILE", "/opt/tesla-sentry/auth.conf")


AUTH_CONF_ERR = None   # 非空 = auth.conf 异常, 启动时拒绝运行, 避免静默变成无认证


def _auth_conf():
    """读 auth.conf。文件不存在 = 用户主动关闭认证 (保留这个用法);
    文件存在却读不了 / 读不出凭据 = 配置损坏, 记下来由启动流程拒绝运行。"""
    global AUTH_CONF_ERR
    d = {}
    try:
        with open(AUTH_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                d[k.strip().lower()] = v.strip()
    except FileNotFoundError:
        pass
    except OSError as ex:
        AUTH_CONF_ERR = "auth.conf 读取失败: %s" % ex
    return d


_AC = _auth_conf()
AUTH_USER = os.environ.get("TSF_AUTH_USER") or _AC.get("user") or "admin"
AUTH_PASS = os.environ.get("TSF_AUTH_PASS") or _AC.get("pass") or ""
AUTH_SHA = (os.environ.get("TSF_AUTH_SHA256") or _AC.get("sha256") or "").strip().lower()
AUTH_SECRET = (os.environ.get("TSF_AUTH_SECRET") or _AC.get("secret") or "") or ("tsf-v1|" + (AUTH_SHA or AUTH_PASS))
AUTH_TTL = int(os.environ.get("TSF_AUTH_TTL") or _AC.get("ttl") or 30 * 86400)
AUTH_ON = bool(AUTH_SHA or AUTH_PASS)
if (AUTH_CONF_ERR is None and os.path.exists(AUTH_FILE) and not AUTH_ON
        and not (os.environ.get("TSF_AUTH_PASS") or os.environ.get("TSF_AUTH_SHA256"))):
    AUTH_CONF_ERR = "auth.conf 存在但没有 pass= / sha256=, 内容可能已损坏"
FAILS = {}                       # ip -> [失败次数, 首次失败时间]
FAIL_LOCK = threading.Lock()


def pw_ok(pw):
    if AUTH_SHA:
        return hmac.compare_digest(hashlib.sha256(pw.encode()).hexdigest(), AUTH_SHA)
    return hmac.compare_digest((pw or "").encode(), AUTH_PASS.encode())


def auth_set_pass(old, new):
    """改网页登录密码; 返回 (成功?, 提示)。成功后重写 auth.conf 与内存凭据,
    并换一个随机 secret → 其它设备上的旧 cookie 立刻失效, 只有本机(前端会用新密码重新登录)继续。"""
    global AUTH_PASS, AUTH_SHA, AUTH_SECRET, AUTH_ON
    if os.environ.get("TSF_AUTH_PASS") or os.environ.get("TSF_AUTH_SHA256"):
        return False, "密码由环境变量 TSF_AUTH_PASS 控制, 改文件不生效"
    if AUTH_ON and not pw_ok(old or ""):
        return False, "原密码不对"
    n = (new or "").strip()
    if len(n) < 6:
        return False, "新密码至少 6 位"
    if AUTH_ON and hmac.compare_digest(n.encode(), (AUTH_PASS or "").encode()):
        return False, "新密码不能和原密码一样"
    try:
        with open(AUTH_FILE, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    newsec = hashlib.sha256(os.urandom(32)).hexdigest()
    out, has_pass, has_sec = [], False, False
    for ln in lines:
        s = ln.strip()
        k = s.split("=", 1)[0].strip().lower() if ("=" in s and not s.startswith("#")) else ""
        if k == "pass":
            out.append("pass=" + n)
            has_pass = True
        elif k == "sha256":
            continue                       # 老写法统一换成 pass=
        elif k == "secret":
            out.append("secret=" + newsec)
            has_sec = True
        else:
            out.append(ln)
    if not has_pass:
        out.append("pass=" + n)
    if not has_sec:
        out.append("secret=" + newsec)
    try:
        os.makedirs(os.path.dirname(AUTH_FILE) or ".", exist_ok=True)
        tmp = AUTH_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, AUTH_FILE)
    except OSError as ex:
        return False, "写入失败: %s" % str(ex)[:80]
    AUTH_PASS, AUTH_SHA, AUTH_SECRET, AUTH_ON = n, "", newsec, True
    return True, "密码已更新, 其它设备需要重新登录"


def sess_token(exp):
    raw = "%s|%d" % (AUTH_USER, exp)
    sig = hmac.new(AUTH_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()[:32]
    return "%d.%s" % (exp, sig)


def sess_ok(tok):
    try:
        exp = int(tok.split(".", 1)[0])
    except (ValueError, AttributeError):
        return False
    if exp < time.time():
        return False
    return hmac.compare_digest(tok, sess_token(exp))


def fail_check(ip, inc):
    """同一 IP 10 分钟内连错 8 次就锁 5 分钟, 防爆破"""
    now = time.time()
    with FAIL_LOCK:
        cnt, t0 = FAILS.get(ip, [0, now])
        if now - t0 > 600:
            cnt, t0 = 0, now
        if inc:
            cnt += 1
        FAILS[ip] = [cnt, t0]
        return cnt >= 8


LOGIN_HTML = """<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<link rel="icon" href="/favicon.ico__ICON_Q__">
<link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png__ICON_Q__">
<meta name="apple-mobile-web-app-title" content="__L_BRAND__">
<link rel="manifest" href="/manifest.json__ICON_Q__">
<title>__L_LOGIN__ · __L_BRAND__</title>
""" + THEME_HEAD + """
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
 background:var(--bg);color:var(--text);font:15px/1.5 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;padding:24px}
.card{width:100%;max-width:340px;background:var(--panel);border:1px solid var(--line);border-radius:12px;
 padding:26px 22px 22px;box-shadow:var(--shadow)}
.logo{display:flex;align-items:center;gap:10px;margin-bottom:18px}
.dot{width:34px;height:34px;object-fit:cover;border-radius:8px}
h1{font-size:16px;margin:0;font-weight:600;letter-spacing:.2px}
p.sub{margin:2px 0 0;font-size:12px;color:var(--muted)}
label{display:block;font-size:12px;color:var(--muted);margin:12px 0 6px}
input{width:100%;padding:11px 12px;border-radius:6px;border:1px solid var(--muted2);background:var(--panel2);
 color:var(--text);font:inherit}
input:focus-visible,button:focus-visible{outline:2px solid var(--accent-text);outline-offset:2px}
button{width:100%;margin-top:18px;padding:12px;border:0;border-radius:6px;cursor:pointer;
 background:var(--accent-text);color:var(--panel);font:inherit;font-weight:600}
button:active{background:var(--text)}
html[data-style="pixel"] :is(.card,input,button){border-radius:0}
.err{margin-top:12px;font-size:13px;color:var(--danger-text);min-height:18px}
.foot{margin-top:16px;font-size:11px;color:var(--muted2);text-align:center}
</style></head><body>
<form class="card" method="post" action="/login">
  <div class="logo"><img class="dot" src="/api/brand/logo" alt="">
    <div><h1>__L_BRAND__</h1><p class="sub">SentryPod · Tesla Dashcam Hub</p></div></div>
  <label>__L_USER__</label>
  <input name="u" autocomplete="username" autocapitalize="none" autocorrect="off" value="__USER__">
  <label>__L_PASS__</label>
  <input name="p" type="password" autocomplete="current-password" autofocus>
  <input type="hidden" name="next" value="__NEXT__">
  <button type="submit">__L_LOGIN__</button>
  <div class="err">__MSG__</div>
  <div class="foot">__L_FOOT__</div>
</form></body></html>"""


def text_representations(body):
    variants = {"identity": body, "gzip": gzip.compress(body, compresslevel=6, mtime=0)}
    return {coding: (data, '"' + hashlib.sha256(data).hexdigest() + '"') for coding, data in variants.items()}


_JSON_CACHE_LOCK = threading.Lock()
_JSON_ETAG_CACHE = {}


@lru_cache(maxsize=8)
def _static_asset_representations_cached(path, mtime_ns, size):
    try:
        with open(path, "rb") as f:
            raw = f.read()
        if raw:
            ver = hashlib.sha256(raw).hexdigest()[:12]
            return text_representations(raw), ver
    except OSError:
        pass
    return None, ""


def static_asset_representations(rel):
    for p in _static_search_paths(rel):
        try:
            st = os.stat(p)
            if stat.S_ISREG(st.st_mode) and st.st_size > 0:
                reps, ver = _static_asset_representations_cached(p, st.st_mtime_ns, st.st_size)
                if reps:
                    return reps, ver
        except OSError:
            pass
    return None, ""


@lru_cache(maxsize=8)
def homepage_representations(style, bname=BRAND_NAME_DEFAULT, bver=0, bcustom="", blogo="", css_ver="", js_ver=""):
    tmpl = HTML or _load_html_template()
    if not css_ver:
        css_ver = static_asset_representations("app.css")[1] or VIEWER_BUILD
    if not js_ver:
        js_ver = static_asset_representations("app.js")[1] or VIEWER_BUILD
    eff_name = (bname or BRAND_NAME_DEFAULT).strip() or BRAND_NAME_DEFAULT
    esc_brand = eff_name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    is_default = (not (bcustom or "").strip()) or eff_name.lower() == BRAND_NAME_DEFAULT.lower()
    brand_def_cls = " is-default" if is_default else ""
    icon_q = ("?v=%d" % bver) if bver else ""
    logo_q = "?v=%s" % (bver if bver else "d")
    brand_init = json.dumps({"custom": (bcustom or "").strip(), "logo": "", "ver": int(bver or 0)}, ensure_ascii=False, separators=(",", ":"))
    html = (tmpl.replace("__DEVICE_STYLE__", style).replace("__CAT_NAMES__", json.dumps(CAT_NAMES, ensure_ascii=False))
            .replace("__LANGS__", LANG_JS).replace("__APP_VER__", VIEWER_BUILD)
            .replace("__HLS_VER__", HLS_JS_VERSION)
            .replace("__CSS_VER__", css_ver).replace("__JS_VER__", js_ver)
            .replace("__L_BRAND__", esc_brand).replace("__BRAND_DEFAULT_CLS__", brand_def_cls)
            .replace("__ICON_Q__", icon_q)
            .replace("__LOGO_Q__", logo_q).replace("__BRAND_INIT__", brand_init))
    return text_representations(html.encode("utf-8"))


@lru_cache(maxsize=len(LANG_TABLE))
def language_representations(code):
    # Ship the selected translations with any missing English fallback entries filled in.
    selected = LANG_TABLE[code]
    english = LANG_TABLE["en"]
    dictionary = english.copy()
    dictionary.update({k: v for k, v in selected.items() if v})
    dictionary["视频接收速度"], dictionary["本次累计"] = {
        "en": ("Video receive rate", "Session total"), "de": ("Videoempfangsrate", "Sitzung gesamt"),
        "fr": ("Débit vidéo", "Total de la session"), "it": ("Velocità di ricezione video", "Totale sessione"),
        "es": ("Velocidad de recepción de vídeo", "Total de la sesión"), "nl": ("Video-ontvangstsnelheid", "Sessietotaal"),
        "ru": ("Скорость приёма видео", "Всего за сеанс"), "ja": ("動画の通信速度", "今回の通信量"),
        "ko": ("동영상 전송 속도", "세션 합계"),
    }[code]
    for label, key in (("哨兵录像", "哨兵告警"), ("车机 U 盘文件", "车机U盘"),
                       ("盒子归档", "归档区"), ("外观与背景", "网页背景")):
        dictionary[label] = selected.get(label) or selected.get(key) or english.get(key) or label
    return text_representations(json.dumps(dictionary, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


HLS_JS_VERSION = "1.7.4"


@lru_cache(maxsize=2)
def _hls_js_representations_cached(path, mtime_ns, size):
    try:
        with open(path, "rb") as f:
            raw = f.read()
        if raw:
            return text_representations(raw)
    except OSError:
        pass
    return None


def hls_js_representations():
    candidates = (
        os.path.join(os.environ.get("TSF_DIR", "/opt/tesla-sentry"), "static", "hls.light.min.js"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "hls.light.min.js"),
    )
    for p in candidates:
        try:
            st = os.stat(p)
            if stat.S_ISREG(st.st_mode) and st.st_size > 0:
                reps = _hls_js_representations_cached(p, st.st_mtime_ns, st.st_size)
                if reps:
                    return reps
        except OSError:
            pass
    return None


hls_js_representations.cache_clear = _hls_js_representations_cached.cache_clear


def text_encoding(header):
    if not header:
        return "identity"
    weights = {}
    for item in header.lower().split(","):
        coding, *params = item.strip().split(";")
        if coding.strip() not in ("gzip", "identity", "*"):
            continue
        weight = 1.0
        for param in params:
            name, _, value = param.strip().partition("=")
            if name.strip() == "q":
                try:
                    parsed = float(value)
                    weight = parsed if 0 <= parsed <= 1 else 0
                except ValueError:
                    weight = 0
        weights[coding.strip()] = weight
    gz = weights.get("gzip", weights.get("*", 0))
    identity = weights.get("identity", 0 if weights.get("*") == 0 else 1)
    if gz > 0 and ("identity" not in weights or gz >= identity):
        return "gzip"
    return "identity" if identity > 0 else None


class _CountingReader:
    """Thin wrapper over BaseHTTPRequestHandler.rfile to ensure POST/DELETE bodies are fully drained before Keep-Alive reuse."""
    __slots__ = ("_raw", "bytes_read")

    def __init__(self, raw):
        self._raw = raw
        self.bytes_read = 0

    def reset_count(self):
        self.bytes_read = 0

    def read(self, size=-1):
        data = self._raw.read(size)
        if data:
            self.bytes_read += len(data)
        return data

    def readline(self, limit=-1):
        data = self._raw.readline(limit)
        if data:
            self.bytes_read += len(data)
        return data

    def read1(self, size=-1):
        data = self._raw.read1(size)
        if data:
            self.bytes_read += len(data)
        return data

    def readinto(self, b):
        n = self._raw.readinto(b)
        if n:
            self.bytes_read += n
        return n

    def close(self):
        return self._raw.close()

    def __getattr__(self, name):
        return getattr(self._raw, name)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True  # 启用 TCP_NODELAY, 消除 Keep-Alive 下小包/分片头的 40ms Nagle 延迟
    timeout = SOCK_TIMEOUT          # 首次请求/活跃传输超时, 避免慢连接或半包长期占用线程
    keep_alive_timeout = 8.0        # Keep-Alive 复用空闲超时, 过期静默回收不刷日志
    keep_alive_max_requests = 1000  # 单连接最多复用 1000 次后平滑换线, 避免多路 1s 分片每 100s 断连重握

    def log_message(self, fmt, *args):
        pass

    def setup(self):
        self._ka_reqs = 0
        self._resp_status = 0
        self._resp_has_cl = False
        self._resp_has_conn = False
        self._req_body_expected = 0
        super().setup()
        self.rfile = _CountingReader(self.rfile)

    def _req_body_incomplete(self):
        exp = getattr(self, "_req_body_expected", 0)
        if exp < 0:
            return True
        if exp == 0:
            return False
        return getattr(self.rfile, "bytes_read", 0) < exp

    def send_response(self, code, message=None):
        self._resp_status = int(code)
        self._resp_has_cl = False
        self._resp_has_conn = False
        super().send_response(code, message)

    def send_header(self, keyword, value):
        kl = str(keyword).lower()
        if kl == "content-length":
            self._resp_has_cl = True
        elif kl == "connection":
            self._resp_has_conn = True
            if "close" in str(value).lower():
                self.close_connection = True
        super().send_header(keyword, value)

    def end_headers(self):
        status = getattr(self, "_resp_status", 0)
        bodyless = (getattr(self, "command", "") == "HEAD") or (status in (204, 304)) or (100 <= status < 200)
        if not bodyless and not getattr(self, "_resp_has_cl", False):
            self.close_connection = True
        if self._req_body_incomplete():
            self.close_connection = True
        if getattr(self, "_ka_reqs", 0) >= self.keep_alive_max_requests:
            self.close_connection = True
        ka_ok = getattr(self.server, "keep_alive_allowed", None)
        if callable(ka_ok) and not ka_ok():
            self.close_connection = True
        if not getattr(self, "_resp_has_conn", False):
            if self.close_connection:
                super().send_header("Connection", "close")
            else:
                rem = max(0, self.keep_alive_max_requests - getattr(self, "_ka_reqs", 0))
                super().send_header("Connection", "keep-alive")
                super().send_header("Keep-Alive", "timeout=%d, max=%d" % (max(1, int(self.keep_alive_timeout)), rem))
        super().end_headers()

    def handle_one_request(self):
        self.close_connection = True
        self._resp_status = 0
        self._resp_has_cl = False
        self._resp_has_conn = False
        self._req_body_expected = 0
        if hasattr(self.rfile, "reset_count"):
            self.rfile.reset_count()
        try:
            idle_to = self.keep_alive_timeout if getattr(self, "_ka_reqs", 0) > 0 else self.timeout
            try:
                self.connection.settimeout(idle_to)
            except OSError:
                pass
            self.raw_requestline = self.rfile.readline(65537)
            if len(self.raw_requestline) > 65536:
                self.requestline = ""
                self.request_version = ""
                self.command = ""
                self.send_error(414)
                return
            if not self.raw_requestline:
                self.close_connection = True
                return
            if not self.parse_request():
                return
            te = (self.headers.get("Transfer-Encoding") or "").strip()
            cl_raw = self.headers.get("Content-Length")
            if te:
                self._req_body_expected = -1
            elif cl_raw is not None:
                try:
                    cl_val = int(cl_raw.strip())
                    self._req_body_expected = cl_val if cl_val >= 0 else -1
                except ValueError:
                    self._req_body_expected = -1
            if hasattr(self.rfile, "reset_count"):
                self.rfile.reset_count()
            self._ka_reqs = getattr(self, "_ka_reqs", 0) + 1
            try:
                self.connection.settimeout(self.timeout)
            except OSError:
                pass
            mname = "do_" + self.command
            if not hasattr(self, mname):
                self.close_connection = True
                self.send_error(501, "Unsupported method (%r)" % self.command)
                return
            req_t0 = time.monotonic()
            req_err = ""
            try:
                getattr(self, mname)()
            except (socket.timeout, TimeoutError, BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                raise
            except Exception as ex:
                req_err = "%s: %s" % (type(ex).__name__, ex)
                diag_log_exception("http", "handler_exception", ex, method=self.command, path=getattr(self, "path", ""))
                raise
            finally:
                diag_log_http(
                    getattr(self, "command", ""),
                    getattr(self, "path", ""),
                    getattr(self, "_resp_status", 0),
                    (time.monotonic() - req_t0) * 1000.0,
                    err=req_err,
                )
            if self._req_body_incomplete():
                self.close_connection = True
            self.wfile.flush()
        except (socket.timeout, TimeoutError, BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            self.close_connection = True
            return

    def _req_hint(self, query, key, header_name, default=""):
        """Read volatile scheduling/watch hint from X-TSF-* header first, falling back to query param."""
        hv = (self.headers.get(header_name) or "").strip()
        if hv:
            return hv
        return query.get(key, [default])[0]

    def _req_watch(self, query):
        hv = (self.headers.get("X-TSF-Watch") or "").strip()
        if hv and re.fullmatch(r"[0-9a-f]{32}", hv):
            return hv
        return playback_watch(query)

    def _send_m3u8(self, body, extra_headers=None):
        """Send HLS playlist with gzip compression when client supports it (>=512B)."""
        hdrs = dict(extra_headers or {})
        enc = text_encoding(",".join(self.headers.get_all("Accept-Encoding", [])))
        if enc == "gzip" and len(body) >= 512:
            body = gzip.compress(body, compresslevel=4, mtime=0)
            hdrs["Content-Encoding"] = "gzip"
            hdrs["Vary"] = "Accept-Encoding"
        return self._send(200, body, "application/vnd.apple.mpegurl", cache="no-store", extra_headers=hdrs)

    def _playback_preview(self, path):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        quality = query.get("q", [""])[0]
        if quality not in RES_SCALE:
            return self._send(400, b"invalid preview", "text/plain")
        req_codec = query.get("codec", [""])[0].strip().lower()
        part_codec = req_codec if req_codec in vpu_codec.VIDEO_CODECS else None
        req_mode = query.get("m", [""])[0].strip().lower()
        explicit_mode = req_mode if req_mode in ("hw", "sw") else None
        mode, pref_codec = video_codec_prefs()
        w_q, h_q, _kbps_q = RES_SCALE[quality]
        eff_hw = (
            mode == "hw"
            and vpu_codec.probe_vpu_status(auto_load=False)["hw_available"]
            and vpu_codec._can_hw_encode_size(w_q, h_q)
        )
        eff_mode = "sw" if explicit_mode == "sw" else ("hw" if eff_hw else "sw")
        eff_codec = part_codec or pref_codec
        watch = self._req_watch(query)
        try:
            gen = int(self._req_hint(query, "g", "X-TSF-Gen", "0") or 0)
        except ValueError:
            gen = 0

        def connected():
            try:
                readable = select.select([self.connection], [], [], 0)[0]
                return not readable or bool(self.connection.recv(1, socket.MSG_PEEK))
            except OSError:
                return False

        # Low-priority server-side next-minute cache pre-warm (single lightweight HTTP request,
        # zero extra hidden <video>/hls.js decoders on mobile, runs strictly in cool Full-HW / SW
        # priority=3 and yields immediately if the user seeks).
        if path.endswith("/warm-next"):
            urls = query.get("file", [])[:6]
            if not urls:
                return self._json({"ok": False, "cached_sec": 0}, 400)
            try:
                target_sec = max(1, min(12, int(query.get("sec", ["4"])[0] or 4)))
            except ValueError:
                target_sec = 4
            seconds = PREVIEW_PART_SECONDS
            target_parts = max(1, math.ceil(target_sec / seconds))
            items = []
            for u in urls:
                if not playback_archive_name(u):
                    continue
                fpi = resolve_media_url(u)
                if not fpi:
                    continue
                try:
                    duri = media_duration(fpi)
                except OSError:
                    continue
                if duri and 0 < duri <= 3600:
                    items.append((fpi, duri))
            if not items:
                return self._json({"ok": True, "cached_sec": 0, "target_sec": target_sec})
            warm_mode = "sw" if explicit_mode == "sw" else ("hw" if eff_hw else "sw")

            def _cached_parts_for(fpi, duri, m_use):
                tot = max(1, math.ceil((duri - .08) / seconds))
                cap = min(tot, target_parts)
                k_name = os.path.basename(_variant_path(fpi, quality, codec=eff_codec, mode=m_use))
                if not k_name:
                    return 0, cap, tot
                pfx = os.path.join(_ensure_preview_cache_dir(), "sentry-6-%s-" % k_name[:-4])
                done = 0
                while done < cap:
                    mf = _min_m4s_frames(done, tot, duri, seconds)
                    md = _min_m4s_dur_ticks(done, tot, duri, seconds)
                    if not _valid_preview_part("%s%d.m4s" % (pfx, done), "m4s", min_frames=mf, min_duration_ticks=md):
                        break
                    done += 1
                return done, cap, tot

            work = []
            for fpi, duri in items:
                m_use = "sw" if (warm_mode == "hw" and _is_hw_preview_failed(fpi, quality, eff_codec)) else warm_mode
                done, cap, _tot = _cached_parts_for(fpi, duri, m_use)
                if done < cap:
                    work.append((fpi, duri, m_use, done, cap - done))

            if work and connected() and not _is_watch_gen_obsolete(watch, gen):
                def _warm_one(fpi, duri, m_use, start_i, need_n):
                    try:
                        preview_part(
                            fpi, quality, start_i, duri, "m4s", ahead=True, connected=connected,
                            warm=True, cache_only=True, codec=part_codec, watch=watch, gen=gen,
                            mode=m_use, max_parts=need_n,
                        )
                    except Exception:
                        pass

                if len(work) == 1 or warm_mode != "hw":
                    for w_args in work:
                        if not connected() or _is_watch_gen_obsolete(watch, gen):
                            break
                        _warm_one(*w_args)
                else:
                    threads = [threading.Thread(target=_warm_one, args=w_args, daemon=True) for w_args in work]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join(timeout=18.0)

            if not connected():
                return
            min_sec = None
            for fpi, duri in items:
                m_use = "sw" if (warm_mode == "hw" and _is_hw_preview_failed(fpi, quality, eff_codec)) else warm_mode
                done, _cap, _tot = _cached_parts_for(fpi, duri, m_use)
                sec_val = min(duri, done * seconds)
                min_sec = sec_val if min_sec is None else min(min_sec, sec_val)
            return self._json({"ok": True, "cached_sec": round(min_sec or 0.0, 2), "target_sec": target_sec})

        # Fast path for global shared HW fMP4 init.mp4 (0ms RAM hit + browser immutable cache;
        # eliminates 4 extra HTTP requests contending on Chrome's 5 remaining HTTP/1.1 slots).
        # SW mode is intentionally excluded because thermal throttling changes SW presets/SPS.
        if path.endswith("/init.mp4"):
            if explicit_mode == "hw" and not eff_hw:
                return self._send(
                    409, b"hw preview fallback to sw", "text/plain",
                    cache="no-store", extra_headers={"X-TSF-Fallback": "sw"},
                )
            if eff_mode == "hw":
                s_raw = query.get("s", [""])[0].strip()
                shared = None
                if s_raw:
                    sm = re.fullmatch(r"([0-9]{3,4})x([0-9]{3,4})", s_raw)
                    if sm:
                        cw_q, ch_q = int(sm.group(1)), int(sm.group(2))
                        if 128 <= cw_q <= 4096 and 96 <= ch_q <= 2160 and (cw_q % 8) == 0 and (ch_q % 8) == 0:
                            sw_q, sh_q, skbps = vpu_codec.preview_target_profile(
                                quality, eff_codec, cw_q, ch_q, base_scales=RES_SCALE,
                            )
                            shared = _get_shared_init(quality, eff_codec, "hw", width=sw_q, height=sh_q, kbps=skbps)
                elif not query.get("file", [""])[0]:
                    shared = _get_shared_init(quality, eff_codec, "hw")
                else:
                    fp_fast = resolve_media_url(query.get("file", [""])[0])
                    if fp_fast:
                        sw_q, sh_q, skbps = _preview_profile(fp_fast, quality, eff_codec)
                        shared = _get_shared_init(quality, eff_codec, "hw", width=sw_q, height=sh_q, kbps=skbps)
                if shared:
                    return self._send(
                        200, shared, "video/mp4", watch=watch,
                        cache="public, max-age=31536000, immutable",
                        extra_headers={"X-TSF-Init": "shared"},
                    )

        url = query.get("file", [""])[0]
        name = playback_archive_name(url)
        if not name:
            if path.endswith("/init.mp4"):
                return self._send(503, b"init warming", "text/plain")
            return self._send(400, b"invalid preview", "text/plain")
        fp = resolve_media_url(url)
        if not fp:
            return self._send(404, b"missing", "text/plain")
        src_tag = _source_tag(fp)
        try:
            duration = media_duration(fp)
        except OSError:
            return self._send(404, b"missing", "text/plain")
        if not duration or not 0 < duration <= 3600:
            return self._send(422, b"invalid duration", "text/plain")
        seconds = PREVIEW_PART_SECONDS
        total = max(1, math.ceil((duration - .08) / seconds))
        if path.endswith("/index.m3u8"):
            try:
                at = max(0.0, min(float(query.get("at", [0])[0]), duration))
            except ValueError:
                return self._send(400, b"invalid offset", "text/plain")
            at_part = min(total - 1, max(0, int(at / seconds)))
            playlist_mode = eff_mode
            if explicit_mode is None and playlist_mode == "hw" and _is_hw_preview_failed(fp, quality, eff_codec):
                playlist_mode = "sw"
            header_hints = query.get("hdr") == ["1"]
            fields = {"file": url, "q": quality, "m": playlist_mode}
            if part_codec:
                fields["codec"] = part_codec
            if not header_hints:
                if watch:
                    fields["watch"] = watch
                if gen > 0:
                    fields["g"] = str(gen)
            params = urllib.parse.urlencode(fields)
            pw, ph, pkbps = _preview_profile(fp, quality, eff_codec)
            if playlist_mode == "hw" and _get_shared_init(quality, eff_codec, "hw", width=pw, height=ph, kbps=pkbps):
                init_uri = "init.mp4?" + urllib.parse.urlencode({
                    "q": quality, "codec": eff_codec, "m": "hw", "v": "6-" + RES_ENC_VER,
                    "s": "%dx%d" % (pw, ph),
                })
            else:
                init_uri = "init.mp4?%s&at=%d" % (params, at_part)
            playlist = [
                "#EXTM3U",
                "#EXT-X-VERSION:7",
                "#EXT-X-PLAYLIST-TYPE:VOD",
                "#EXT-X-TARGETDURATION:%d" % seconds,
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-INDEPENDENT-SEGMENTS",
                "#EXT-X-START:TIME-OFFSET=%.4f,PRECISE=YES" % at,
                '#EXT-X-MAP:URI="%s"' % init_uri,
            ]
            for index in range(total):
                length = duration - index * seconds if index + 1 == total else seconds
                if header_hints:
                    seg_uri = "part.m4s?" + params + "&part=%d" % index
                else:
                    ahead = int(index != at_part)
                    seg_uri = "part.m4s?" + params + "&part=%d&ahead=%d" % (index, ahead)
                playlist.extend((
                    "#EXTINF:%.6f," % length,
                    seg_uri,
                ))
            playlist.append("#EXT-X-ENDLIST")
            if playlist_mode == "hw":
                _kick_preview_prestart(fp, quality, at_part, duration, eff_codec, watch, gen)
            return self._send_m3u8(("\n".join(playlist) + "\n").encode(), extra_headers={"X-TSF-Source": src_tag})

        if path.endswith("/init.mp4"):
            try:
                at_part = max(0, min(total - 1, int(query.get("at", ["0"])[0] or 0)))
            except ValueError:
                at_part = 0
            try:
                data = preview_init(fp, quality, at_part, duration, connected,
                                    codec=part_codec, watch=watch, gen=gen, mode=explicit_mode)
            except PreviewHwFallbackError:
                return self._send(
                    409, b"hw preview fallback to sw", "text/plain",
                    cache="no-store", extra_headers={"X-TSF-Source": src_tag, "X-TSF-Fallback": "sw"},
                )
            except (OSError, ValueError):
                return self._send(422, b"preview init failed", "text/plain")
            if not connected():
                return
            if data is None:
                return self._send(503, b"preview unavailable", "text/plain")
            return self._send(200, data, "video/mp4", watch=watch, cache="private, max-age=3600",
                              extra_headers={"X-TSF-Source": src_tag})

        index = query.get("part", [""])[0]
        if not re.fullmatch(r"[0-9]{1,4}", index) or int(index) >= total:
            return self._send(400, b"invalid part", "text/plain")
        transport = "m4s"
        if explicit_mode == "hw" and not eff_hw:
            return self._send(
                409, b"hw preview fallback to sw", "text/plain",
                cache="no-store", extra_headers={"X-TSF-Source": src_tag, "X-TSF-Fallback": "sw"},
            )
        pri_raw = self._req_hint(query, "pri", "X-TSF-Pri", "")
        if pri_raw == "0":
            ahead = False
            prime = False
        elif pri_raw == "1":
            ahead = True
            prime = True
        else:
            ahead = self._req_hint(query, "ahead", "X-TSF-Ahead", "0") == "1"
            prime = self._req_hint(query, "prime", "X-TSF-Prime", "0") == "1"
        try:
            lead_ds = int(self._req_hint(query, "lead", "X-TSF-Lead", "999"))
        except ValueError:
            lead_ds = 999
        try:
            data = preview_part(fp, quality, int(index), duration, transport, ahead, connected,
                                warm=ahead and not prime and query.get("warm") == ["1"], prime=prime,
                                cache_only=False, lead_ds=lead_ds, codec=part_codec,
                                watch=watch, gen=gen, mode=explicit_mode)
        except PreviewHwFallbackError:
            return self._send(
                409, b"hw preview fallback to sw", "text/plain",
                cache="no-store", extra_headers={"X-TSF-Source": src_tag, "X-TSF-Fallback": "sw"},
            )
        except (OSError, ValueError):
            return self._send(422, b"preview encoding failed", "text/plain")
        if not connected():
            self.close_connection = True
            return
        if data is None:
            return self._send(503, b"preview unavailable", "text/plain")
        self._send(200, data, "video/mp4",
                   watch=watch, cache="private, max-age=600",
                   extra_headers={"X-TSF-Source": src_tag})

    def _orig_hls(self, path):
        """纯 Python 无损原画 fMP4 HLS 服务（零转码、零落盘，彻底解决 iOS Safari 渐进 MP4 顺序补全与回跳循环）。"""
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        url = query.get("file", [""])[0]
        if not playback_media_parts(url):
            return self._send(400, b"invalid orig-hls", "text/plain")
        fp = resolve_media_url(url)
        if not fp:
            return self._send(404, b"missing", "text/plain")
        src_tag = _source_tag(fp)
        watch = self._req_watch(query)
        try:
            gen = int(self._req_hint(query, "g", "X-TSF-Gen", "0") or 0)
        except ValueError:
            gen = 0
        if watch and path.endswith("/index.m3u8"):
            if gen > 0:
                _record_watch_gen(watch, gen)
            _cancel_watch_streams(watch, gen=gen, permanent=False)
        try:
            idx = _get_orig_hls_index(fp)
        except OSError:
            return self._send(404, b"missing", "text/plain")
        if idx is None:
            return self._send(415, b"orig hls unsupported", "text/plain", cache="no-store",
                              extra_headers={"X-TSF-Source": src_tag})

        if path.endswith("/index.m3u8"):
            try:
                at = max(0.0, float(query.get("at", ["0"])[0] or 0.0))
            except ValueError:
                at = 0.0
            body = _orig_hls_playlist(idx, url, watch=("" if query.get("hdr") == ["1"] else watch), at=at)
            return self._send_m3u8(
                body,
                extra_headers={"X-TSF-Source": src_tag, "X-TSF-Orig-HLS": "1", "X-TSF-Codec": idx.codec},
            )

        def _send_bytes_range(data, etag, cache_ctrl, extra_hdrs):
            size = len(data)
            rng = self.headers.get("Range")
            if not rng:
                inm = ",".join(self.headers.get_all("If-None-Match", [])).split(",")
                if any(v.strip() in (etag, "*") for v in inm):
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", cache_ctrl)
                    self.end_headers()
                    return
                start, end = 0, size - 1
            else:
                mm = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
                if not mm:
                    self._send(416, b"bad range", "text/plain")
                    return
                s1, s2 = mm.group(1), mm.group(2)
                if s1 == "":
                    n = int(s2 or 0)
                    start, end = max(0, size - n), size - 1
                else:
                    start = int(s1)
                    end = int(s2) if s2 else size - 1
                if start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                if end < start:
                    end = size - 1
            length = end - start + 1
            _tune_media_socket(self.connection, length)
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_ctrl)
            for hk, hv in extra_hdrs.items():
                self.send_header(hk, hv)
            if rng:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            view = memoryview(data)[start:end + 1]
            off = 0
            try:
                self.connection.settimeout(2)
            except OSError:
                pass
            deadline = time.monotonic() + 60
            last_write = time.monotonic()
            while off < length:
                chunk = view[off:off + 65536]
                sent = 0
                while sent < len(chunk):
                    try:
                        r, w, _ = select.select([self.connection], [self.connection], [], 1.0)
                        if r:
                            if not self.connection.recv(1, socket.MSG_PEEK):
                                self.close_connection = True
                                return
                    except (ConnectionResetError, OSError):
                        self.close_connection = True
                        return
                    if not w:
                        now = time.monotonic()
                        if now - last_write >= 15 or now >= deadline:
                            self.close_connection = True
                            return
                        continue
                    try:
                        n = self.connection.send(chunk[sent:])
                    except (BrokenPipeError, ConnectionResetError, TimeoutError, socket.timeout, OSError):
                        self.close_connection = True
                        return
                    if not n:
                        self.close_connection = True
                        return
                    sent += n
                    last_write = time.monotonic()
                    if watch:
                        playback_bytes(watch, n)
                off += len(chunk)

        if path.endswith("/init.mp4"):
            etag = '"oh-i-%s"' % idx.rev
            _send_bytes_range(
                idx.init_bytes, etag, "private, max-age=3600",
                {"X-TSF-Source": src_tag, "X-TSF-Orig-HLS": "1", "X-TSF-Codec": idx.codec},
            )
            return

        seg_raw = query.get("seg", [""])[0]
        if not re.fullmatch(r"[0-9]{1,4}", seg_raw):
            return self._send(400, b"invalid seg", "text/plain")
        seg_i = int(seg_raw)
        if seg_i >= len(idx.segments):
            return self._send(404, b"seg out of range", "text/plain")
        etag = '"oh-s-%s-%d"' % (idx.rev, seg_i)
        if not self.headers.get("Range"):
            inm = ",".join(self.headers.get_all("If-None-Match", [])).split(",")
            if any(v.strip() in (etag, "*") for v in inm):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, max-age=600")
                self.end_headers()
                return
        if not MEDIA_SEM.acquire(timeout=15):
            return self._send(503, b"busy", "text/plain")
        MEDIA_ACTIVE[0] += 1
        try:
            raw = None
            try:
                raw = _open_media(fp)
                seg_bytes = _build_orig_hls_segment(raw, idx, seg_i)
            except OSError:
                return self._send(404, b"missing", "text/plain")
            finally:
                if raw is not None:
                    try:
                        raw.close()
                    except Exception:
                        pass
            _send_bytes_range(
                seg_bytes, etag, "private, max-age=600",
                {"X-TSF-Source": src_tag, "X-TSF-Orig-HLS": "1"},
            )
        finally:
            MEDIA_ACTIVE[0] -= 1
            MEDIA_SEM.release()

    # ---- 认证 ----
    def _cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return ""

    def _cookie_secure(self):
        """只有走 HTTPS (反代传 X-Forwarded-Proto 或显式开启) 才加 Secure;
        纯 HTTP 直连加了会导致浏览器不回传 cookie、谁都登录不上。"""
        if os.environ.get("TSF_COOKIE_SECURE") == "1":
            return "; Secure"
        if (self.headers.get("X-Forwarded-Proto") or "").strip().lower() == "https":
            return "; Secure"
        return ""

    def _authed(self):
        if not AUTH_ON:
            return True
        if sess_ok(self._cookie("tsf_sess")):
            return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            ip = self.client_address[0] if self.client_address else "?"
            if fail_check(ip, False):        # 与登录页共用限速: 锁定期不再校验密码
                return False
            try:
                u, _, p = base64.b64decode(h[6:]).decode("utf-8", "replace").partition(":")
            except Exception:
                fail_check(ip, True)
                return False
            if hmac.compare_digest(u.encode(), AUTH_USER.encode()) and pw_ok(p):
                with FAIL_LOCK:
                    FAILS.pop(ip, None)
                return True
            fail_check(ip, True)
            return False
        return False

    def _login_page(self, msg="", nxt="/", code=200):
        lang = lang_from_accept(self.headers.get("Accept-Language") or "", "zh")
        days = str(max(1, AUTH_TTL // 86400))
        foot = tr("仅限本人访问", lang) + " · " + tr("登录状态保留", lang) + " " + days + " " + tr("天", lang)
        bver = brand_logo_ver()
        icon_q = ("?v=%d" % bver) if bver else ""
        html = (LOGIN_HTML.replace("__DEVICE_STYLE__", load_settings()["ui_style"])
                .replace("__USER__", AUTH_USER)
                .replace("__NEXT__", nxt.replace('"', "&quot;"))
                .replace("__MSG__", tr(msg, lang))
                .replace("__ICON_Q__", icon_q)
                .replace("__L_BRAND__", (brand_name() or BRAND_NAME_DEFAULT)
                 .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))
                .replace("__L_USER__", tr("用户名", lang))
                .replace("__L_PASS__", tr("密码", lang))
                .replace("__L_LOGIN__", tr("登录", lang))
                .replace("__L_FOOT__", foot))
        if lang != "zh":
            html = html.replace('<html lang="zh">', '<html lang="%s">' % lang)
        self._send(code, html.encode())

    def _do_login(self):
        n = min(int(self.headers.get("Content-Length") or 0), 4096)
        try:
            f = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "ignore"))
        except Exception:
            f = {}
        nxt = (f.get("next", ["/"])[0] or "/")
        if not nxt.startswith("/") or nxt.startswith("//"):
            nxt = "/"
        ip = self.client_address[0] if self.client_address else "?"
        if fail_check(ip, False):
            self._login_page("尝试次数过多，请 5 分钟后再试", nxt, 429)
            return
        if f.get("u", [""])[0] == AUTH_USER and pw_ok(f.get("p", [""])[0]):
            fail_check(ip, False)
            with FAIL_LOCK:
                FAILS.pop(ip, None)
            exp = int(time.time()) + AUTH_TTL
            self.send_response(302)
            self.send_header("Location", nxt)
            self.send_header("Set-Cookie",
                             "tsf_sess=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax%s"
                             % (sess_token(exp), AUTH_TTL, self._cookie_secure()))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        fail_check(ip, True)
        time.sleep(0.4)          # 轻微延迟, 拖慢暴力破解
        self._login_page("用户名或密码不对", nxt, 401)

    def _gate(self):
        """未登录: 页面跳登录页, 媒体/接口直接 401。返回 True 表示可继续"""
        if not AUTH_ON:
            return True
        p = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if (p in ("/login", "/logout", "/api/brand/logo", "/api/brand/logo.png", "/api/brand/logo.jpg",
                  "/api/brand/logo.webp", "/favicon.ico", "/manifest.json",
                  "/static/hls.light.min.js", "/static/app.css", "/static/app.js")
                or _is_apple_touch_icon_path(p)):
            return True
        if self._authed():
            return True
        if p in ("/", "/index.html") or "text/html" in (self.headers.get("Accept") or ""):
            self.send_response(302)
            self.send_header("Location", "/login?next=" + urllib.parse.quote(self.path or "/"))
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._send(401, "unauthorized".encode(), "text/plain; charset=utf-8")
        return False

    def _viewer_text(self, path):
        if path in ("/", "/index.html"):
            if not (HTML or _load_html_template()):
                _ota_ensure_web_assets()
            st = load_settings()
            bcustom = st.get("brand_name") or ""
            css_ver = static_asset_representations("app.css")[1] or VIEWER_BUILD
            js_ver = static_asset_representations("app.js")[1] or VIEWER_BUILD
            variants = homepage_representations(
                st["ui_style"], bcustom or BRAND_NAME_DEFAULT, brand_logo_ver(), bcustom, "", css_ver, js_ver
            )
            ctype = "text/html; charset=utf-8"
            policy = "private, no-cache"
        elif path.startswith("/i18n/"):
            match = re.fullmatch(r"/i18n/([a-z]{2})\.json", path)
            if not match or match[1] not in LANG_TABLE:
                self.send_error(404)
                return True
            if not LANG_TABLE.get(match[1]):
                _ota_ensure_web_assets()
            variants = language_representations(match[1])
            ctype = "application/json; charset=utf-8"
            version = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("v")
            policy = "private, max-age=31536000, immutable" if version == [VIEWER_BUILD] else "private, no-cache"
        elif path in ("/static/app.css", "/static/app.js"):
            rel = path[len("/static/"):]
            variants, asset_ver = static_asset_representations(rel)
            if not variants:
                _ota_ensure_web_assets()
                variants, asset_ver = static_asset_representations(rel)
            if not variants:
                self._send(404, b"not found", "text/plain", cache="no-store")
                return True
            ctype = "text/css; charset=utf-8" if rel.endswith(".css") else "application/javascript; charset=utf-8"
            version = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("v")
            policy = "public, max-age=31536000, immutable" if (asset_ver and version == [asset_ver]) else "public, max-age=3600"
        elif path == "/static/hls.light.min.js":
            variants = hls_js_representations()
            if not variants:
                self._send(404, b"not found", "text/plain", cache="no-store")
                return True
            ctype = "application/javascript; charset=utf-8"
            version = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("v")
            policy = "public, max-age=31536000, immutable" if version == [HLS_JS_VERSION] else "public, max-age=86400"
        else:
            return False
        encoding = text_encoding(",".join(self.headers.get_all("Accept-Encoding", [])))
        if encoding is None:
            self.send_response(406)
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True
        body, etag = variants[encoding]
        validators = ",".join(self.headers.get_all("If-None-Match", [])).split(",")
        unchanged = any(tag.strip() in ("*", etag, "W/" + etag) for tag in validators)
        self.send_response(304 if unchanged else 200)
        self.send_header("Cache-Control", policy)
        self.send_header("ETag", etag)
        self.send_header("Vary", "Accept-Encoding")
        if not unchanged:
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if encoding == "gzip":
                self.send_header("Content-Encoding", encoding)
        self.end_headers()
        if not unchanged and self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True
        return True

    def _send(self, code, body, ctype="text/html; charset=utf-8", watch="", cache="", extra_headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if code != 204 and not (100 <= code < 200):
            self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for hk, hv in extra_headers.items():
                self.send_header(hk, hv)
        # 页面/接口一律禁止缓存: 之前 HTML 没有任何缓存头, iOS Safari 会把旧页面留在内存里,
        # 升级后手机上仍然显示旧界面 (典型症状: 已经改了样式, 手机上还是老样子)
        if cache:
            self.send_header("Cache-Control", cache)
        elif "text/html" in ctype or "application/json" in ctype:
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        self.end_headers()
        if self.command == "HEAD" or code in (204, 304) or (100 <= code < 200):
            return
        try:
            if watch:
                view = memoryview(body)
                for start in range(0, len(view), 65536):
                    chunk = view[start:start + 65536]
                    self.wfile.write(chunk)
                    playback_bytes(watch, len(chunk))
            else:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True
            raise

    def _json(self, obj, code=200, etag_cache=False, extra_headers=None):
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        enc = text_encoding(",".join(self.headers.get_all("Accept-Encoding", [])))
        use_gz = (enc == "gzip") and len(raw) >= 1024
        if etag_cache and code == 200:
            raw_sha = hashlib.sha256(raw).hexdigest()
            with _JSON_CACHE_LOCK:
                hit = _JSON_ETAG_CACHE.get("events")
                if hit and hit[0] == raw_sha:
                    gz_body, etag_id, etag_gz = hit[1], hit[2], hit[3]
                else:
                    gz_body = gzip.compress(raw, compresslevel=4, mtime=0) if len(raw) >= 1024 else None
                    etag_id = '"ev-id-' + raw_sha[:24] + '"'
                    etag_gz = ('"ev-gz-' + hashlib.sha256(gz_body).hexdigest()[:24] + '"') if gz_body is not None else etag_id
                    _JSON_ETAG_CACHE["events"] = (raw_sha, gz_body, etag_id, etag_gz)
            body = gz_body if (use_gz and gz_body is not None) else raw
            etag = etag_gz if (use_gz and gz_body is not None) else etag_id
            validators = ",".join(self.headers.get_all("If-None-Match", [])).split(",")
            unchanged = any(tag.strip() in ("*", etag, "W/" + etag) for tag in validators)
            self.send_response(304 if unchanged else 200)
            self.send_header("Cache-Control", "private, no-cache")
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            if extra_headers:
                for hk, hv in extra_headers.items():
                    self.send_header(hk, hv)
            if not unchanged:
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                if use_gz and gz_body is not None:
                    self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            if not unchanged and self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True
            return
        if use_gz:
            gz = gzip.compress(raw, compresslevel=4, mtime=0)
            hdrs = {"Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
            if extra_headers:
                hdrs.update(extra_headers)
            self._send(code, gz, "application/json; charset=utf-8", extra_headers=hdrs)
        else:
            self._send(code, raw, "application/json; charset=utf-8", extra_headers=extra_headers)

    def _read_json(self, limit=MAX_JSON):
        """读 JSON 请求体: 超过上限返回 "TOOBIG", 解析失败返回 None, 空体返回 {}。
        不用裸 rfile.read(Content-Length), 免得一个大包把 1.4G 内存吃满。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return None
        if n > limit:
            return "TOOBIG"
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8", "ignore") or "{}")
        except Exception:
            return None

    def _read_upload(self, max_bytes=None):
        """解析 multipart: 返回 (文件名, 文件数据, 普通字段dict)"""
        ctype = self.headers.get("Content-Type", "")
        mm = re.search(r'boundary=([^;]+)', ctype)
        if "multipart/form-data" not in ctype or not mm:
            return None, None, {}
        boundary = mm.group(1).strip('"').encode()
        length = int(self.headers.get("Content-Length", 0))
        cap = MAX_UPLOAD if max_bytes is None else min(MAX_UPLOAD, int(max_bytes))
        if length > cap:
            return "TOOBIG", None, {}
        body = self.rfile.read(length)
        fields = {}
        file_fn = None
        file_data = None
        for part in body.split(b"--" + boundary):
            i = part.find(b"\r\n\r\n")
            if i == -1:
                continue
            headers = part[:i].decode("utf-8", "replace")
            data = part[i + 4:]
            if data.endswith(b"\r\n"):
                data = data[:-2]
            nm = re.search(r'name="([^"]*)"', headers)
            if 'filename="' in headers:
                fn = re.search(r'filename="([^"]*)"', headers)
                if fn and fn.group(1) and data:
                    file_fn, file_data = fn.group(1), data
            elif nm and nm.group(1):
                fields[nm.group(1)] = data.decode("utf-8", "replace").strip()
        return file_fn, file_data, fields

    def _serve_internal_img(self, head_only=False):
        """仅限本机回环的碎片镜像直读代理 (供 ffmpeg/ffprobe 读非连续簇文件, 不占 MEDIA_SEM)。"""
        peer = self.client_address[0] if self.client_address else ""
        if peer not in ("127.0.0.1", "::1"):
            return self._send(403, b"" if head_only else b"forbidden", "text/plain")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        tok = query.get("tok", [""])[0]
        if not tok or not hmac.compare_digest(tok, INTERNAL_IMG_TOKEN):
            return self._send(403, b"" if head_only else b"forbidden", "text/plain")
        cat = query.get("cat", [""])[0]
        ev = query.get("ev", [""])[0]
        fn = query.get("f", [""])[0]
        if (cat not in image_media.CATS or safe_name(ev) != ev or ev in (".", "..")
                or safe_name(fn) != fn or fn in (".", "..")):
            return self._send(400, b"" if head_only else b"bad request", "text/plain")
        entry = IMAGE_INDEX.get_file(cat, ev, fn)
        if entry is None or not IMAGE_INDEX.verify_entry(entry):
            return self._send(404, b"" if head_only else b"not found", "text/plain")
        size = entry.size
        rb = _range_bounds(self.headers.get("Range"), size)
        if rb in ("BAD", "UNSAT"):
            self.send_response(416 if rb == "UNSAT" else 400)
            if rb == "UNSAT":
                self.send_header("Content-Range", "bytes */%d" % size)
            self.send_header("Content-Length", "0")
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            return
        start, end = rb if rb else (0, size - 1)
        length = max(0, end - start + 1)
        stream = None
        if not head_only:
            try:
                stream = image_media.ImageStream(entry)
            except OSError:
                return self._send(404, b"not found", "text/plain")
        try:
            self.send_response(206 if rb else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            if rb:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.end_headers()
            if head_only:
                return
            stream.seek(start)
            remain = length
            while remain > 0:
                chunk = stream.read(min(65536, remain))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True
                    return
                remain -= len(chunk)
            if remain > 0:
                self.close_connection = True
        finally:
            if stream is not None:
                stream.close()

    def _serve_archive_download(self, head_only=False):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        fp = resolve_archive_media(query.get("path", [""])[0])
        if not fp:
            return self._send(404, b"" if head_only else b"not found", "text/plain")
        src_tag = _source_tag(fp)
        out = _export_variant(fp, query.get("q", [""])[0], allow_transcode=not head_only)
        if not out:
            return self._send(503, b"" if head_only else "所选画质暂不可用".encode(), "text/plain; charset=utf-8")
        serve_file(self, out, head_only=head_only, source_tag=src_tag)

    def _serve_zip_download(self, path, head_only=False):
        route = re.fullmatch(r"/api/export/([\w-]+)/([\w\-. ]+)/?", path)
        if not route:
            return self._send(404, b"" if head_only else b"not found", "text/plain")
        cat, event = route.groups()
        if cat not in CATS or safe_name(event) != event or event in (".", ".."):
            return self._send(404, b"" if head_only else b"not found", "text/plain")
        archive_event = os.path.join(ARCHIVE, cat, event)
        evdir = safe_archive_dir(archive_event)
        name_set = set()
        if evdir and os.path.isdir(evdir):
            try:
                for f in os.listdir(evdir):
                    if f.lower().endswith(".mp4") and safe_name(f) == f:
                        name_set.add(f)
            except FileNotFoundError:
                pass
        if cat in image_media.CATS:
            name_set.update(IMAGE_INDEX.get_event_files(cat, event).keys())
        if not name_set:
            return self._send(404, b"" if head_only else b"not found", "text/plain")

        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query, keep_blank_values=True)
        cams = [c.strip() for c in query.get("cams", [""])[0].split(",") if c.strip()]
        quality = query.get("q", [""])[0]
        filenames = sorted(name_set)
        if "clip" in query:
            clip = query["clip"][0]
            filenames = [f for f in filenames if clip_key(f) == clip]
        else:
            filenames = latest_group(filenames)
        filenames = [f for f in filenames if not cams or cam_of(f) in cams]
        if not filenames:
            return self._send(404, b"" if head_only else b"no matching videos", "text/plain")

        files = []
        for name in filenames:
            fp = resolve_media_source(cat, event, name)
            if not fp:
                return self._send(404, b"" if head_only else b"not found", "text/plain")
            out = _export_variant(fp, quality, allow_transcode=not head_only)
            if not out:
                return self._send(503, b"" if head_only else "所选画质暂不可用".encode(), "text/plain; charset=utf-8")
            files.append((out, event + "/" + name))

        suffix = "_" + "-".join(cams) if cams and len(cams) < 6 else ""
        attachment = 'attachment; filename="%s"' % urllib.parse.quote(event + suffix + ".zip")

        metadata = safe_archive_path(os.path.join(archive_event, "event.json"))
        if metadata:
            files.append((metadata, event + "/event.json"))
        elif cat in image_media.CATS:
            meta_entry = IMAGE_INDEX.get_event_meta_entry(cat, event)
            if meta_entry is not None and IMAGE_INDEX.verify_entry(meta_entry):
                files.append((meta_entry, event + "/event.json"))

        # 流式 ZIP_STORED (data descriptor + 预计算精确 Content-Length): 零 /tmp 内存盘占用, 首字节即发
        entries = []
        total_size = 22  # End of central directory
        try:
            for fp, arcname in files:
                nb = arcname.encode("utf-8")
                sz = _media_size(fp)
                try:
                    mtime = (fp.mtime_ns / 1e9) if _is_img(fp) else os.path.getmtime(fp)
                    lt = time.localtime(mtime)
                    dos_time = (lt.tm_hour << 11) | (lt.tm_min << 5) | (lt.tm_sec // 2)
                    dos_date = ((max(1980, lt.tm_year) - 1980) << 9) | (lt.tm_mon << 5) | lt.tm_mday
                except (OSError, ValueError):
                    dos_time, dos_date = 0, 0x0021
                entries.append((fp, nb, sz, dos_time, dos_date))
                total_size += (30 + len(nb)) + sz + 16 + (46 + len(nb))
        except OSError:
            return self._send(404, b"" if head_only else b"not found", "text/plain")

        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(total_size))
        self.send_header("Content-Disposition", attachment)
        self.end_headers()
        if head_only:
            return

        cd_records = []
        offset = 0
        try:
            for fp, nb, sz, dos_time, dos_date in entries:
                local_hdr = struct.pack("<IHHHHHIIIHH", 0x04034b50, 20, 0x0808, 0,
                                        dos_time, dos_date, 0, 0, 0, len(nb), 0) + nb
                self.wfile.write(local_hdr)
                local_off = offset
                offset += len(local_hdr)
                crc = 0
                remain = sz
                with _open_media(fp) as src:
                    while remain > 0:
                        chunk = src.read(min(262144, remain))
                        if not chunk:
                            break
                        crc = zlib.crc32(chunk, crc)
                        self.wfile.write(chunk)
                        remain -= len(chunk)
                if remain > 0:
                    self.close_connection = True
                    return
                offset += sz
                crc &= 0xFFFFFFFF
                desc = struct.pack("<IIII", 0x08074b50, crc, sz, sz)
                self.wfile.write(desc)
                offset += len(desc)
                cd_records.append(struct.pack("<IHHHHHHIIIHHHHHII", 0x02014b50, 20, 20, 0x0808, 0,
                                              dos_time, dos_date, crc, sz, sz, len(nb), 0, 0, 0, 0, 0,
                                              local_off) + nb)
            cd_offset = offset
            cd_size = 0
            for rec in cd_records:
                self.wfile.write(rec)
                cd_size += len(rec)
            eocd = struct.pack("<IHHHHIIH", 0x06054b50, 0, 0, len(cd_records), len(cd_records),
                               cd_size, cd_offset, 0)
            self.wfile.write(eocd)
        except (BrokenPipeError, ConnectionResetError, ConnectionError, OSError):
            self.close_connection = True
            return

    def do_HEAD(self):
        """只回头部: iOS/安卓下载器在真正下载前常先 HEAD 探大小, 不支持会退化成"边播边存"的残缺文件"""
        def hdr_only(code, extra=None):
            self.send_response(code)
            headers = dict(extra or [])
            headers.setdefault("Content-Length", "0")
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()

        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if path == "/internal/img":
            self._serve_internal_img(head_only=True)
            return
        if path.startswith("/api/notify/thumb/"):
            self._serve_notify_thumb(path, head_only=True)
            return
        if path in ("/api/brand/logo", "/api/brand/logo.png", "/api/brand/logo.jpg", "/api/brand/logo.webp", "/favicon.ico"):
            data, ct = brand_logo_bytes()
            hdr_only(200, [("Content-Type", ct), ("Content-Length", str(len(data))),
                           ("Cache-Control", "public, max-age=86400")])
            return
        if _is_apple_touch_icon_path(path):
            data, ct = apple_touch_icon_bytes()
            hdr_only(200, [("Content-Type", ct), ("Content-Length", str(len(data))),
                           ("Cache-Control", "public, max-age=86400")])
            return
        if path == "/manifest.json":
            data = web_manifest_bytes()
            hdr_only(200, [("Content-Type", "application/manifest+json; charset=utf-8"),
                           ("Content-Length", str(len(data))),
                           ("Cache-Control", "public, max-age=3600")])
            return
        if not self._gate():
            return
        if self._viewer_text(path):
            return
        if path == "/dl":
            self._serve_archive_download(head_only=True)
            return
        m = re.match(r"^/media/([\w-]+)/([\w\-. ]+)/([\w\-. ]+)$", path)
        if m:
            fp = resolve_media_source(m.group(1), m.group(2), m.group(3))
            if not fp:
                hdr_only(404)
                return
            src_tag = _source_tag(fp)
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            quality = query.get("q", ["orig"])[0]
            if quality in RES_SCALE and "exact" in query:
                if not _variant_ready(fp, quality):
                    hdr_only(409)
                    return
                fp = _variant_path(fp, quality)
            try:
                size = str(_media_size(fp))
            except OSError:
                hdr_only(404)
                return
            hdr_only(200, [("Content-Type", "video/mp4"), ("Content-Length", size),
                           ("Accept-Ranges", "bytes"), ("X-TSF-Source", src_tag)])
            return
        if path == "/api/export/burn/dl":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            jid = q.get("id", [""])[0]
            with STITCH_LOCK:
                job = dict(STITCH_JOBS.get(jid) or {})
            fp = job.get("path") or ""
            if not job or not fp or not os.path.isfile(fp):
                hdr_only(404)
                return
            try:
                size = str(os.path.getsize(fp))
            except OSError:
                hdr_only(404)
                return
            fname = job.get("name") or "teslacam.mp4"
            hdr_only(200, [("Content-Type", "video/mp4"), ("Content-Length", size),
                           ("Accept-Ranges", "bytes"),
                           ("Content-Disposition", 'attachment; filename="teslacam.mp4"; filename*=UTF-8\'\'%s'
                            % urllib.parse.quote(fname))])
            return
        if path.startswith("/api/export/"):
            self._serve_zip_download(path, head_only=True)
            return
        hdr_only(405)

    def do_GET(self):
        path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if path == "/internal/img":
            self._serve_internal_img(head_only=False)
            return
        if path == "/login":
            if not AUTH_ON:
                self.send_response(302)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            self._login_page("", q.get("next", ["/"])[0])
            return
        if path == "/logout":
            self.send_response(302)
            self.send_header("Location", "/login")
            self.send_header("Set-Cookie", "tsf_sess=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax%s" % self._cookie_secure())
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/api/ver":
            # 版本探针: 前端刷新时对比, 服务端升级了就自动重载, 不用手动清缓存
            body = json.dumps({"v": VIEWER_BUILD}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/api/notify/thumb/"):
            self._serve_notify_thumb(path, head_only=False)
            return
        if not self._gate():
            return
        if self._viewer_text(path):
            return
        if path == "/api/stitch/status":
            _prune_export_jobs()
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            jid = q.get("id", [""])[0]
            with STITCH_LOCK:
                job = dict(STITCH_JOBS.get(jid) or {}) if jid else {}
            if not job:
                self._json({"state": "error", "err": "任务不存在或已过期"}, 404)
                return
            self._json({
                "state": job["state"], "pct": job.get("pct", 0),
                "err": job.get("err", ""), "size": job.get("size", 0),
                "stage": job.get("stage", ""), "msg": job.get("msg", ""),
                "name": job.get("name", ""), "push_feishu": bool(job.get("push_feishu")),
                "has_file": bool(job.get("path") and os.path.isfile(job.get("path") or "")),
            })
        elif path == "/api/export/burn/dl":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            jid = q.get("id", [""])[0]
            with STITCH_LOCK:
                job = dict(STITCH_JOBS.get(jid) or {})
            fp = job.get("path") or ""
            if not job or not fp or not os.path.isfile(fp):
                self._send(404, b"not ready")
                return
            fname = job.get("name") or "teslacam.mp4"
            try:
                size = os.path.getsize(fp)
            except OSError:
                self._send(404, b"gone")
                return
            rb = _range_bounds(self.headers.get("Range"), size)
            if rb in ("BAD", "UNSAT"):
                self.send_response(416 if rb == "UNSAT" else 400)
                if rb == "UNSAT":
                    self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                return
            start, end = rb if rb else (0, size - 1)
            length = max(0, end - start + 1)
            self.send_response(206 if rb else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if rb:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            # ASCII 兜底文件名 + UTF-8 原名: iOS 下载器对百分号编码的中文名会显示成乱码
            self.send_header("Content-Disposition",
                             'attachment; filename="teslacam.mp4"; filename*=UTF-8\'\'%s'
                             % urllib.parse.quote(fname))
            self.end_headers()
            try:
                with open(fp, "rb") as f:
                    _stream_write_range(self, f, start, length, deadline_sec=1800, use_media_stall=False)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True
                return
        elif path == "/api/timeline":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            cat = query.get("cat", [""])[0]
            event = query.get("event", [""])[0]
            if cat not in CATS or (cat != "RecentClips" and not event):
                self._json({"error": "invalid category or event"}, 400)
                return
            events = list_events(cat, None if cat in ("RecentClips", "DriveClips") else event, True)[cat]
            if cat == "DriveClips":
                selected = next((group for group in drive_groups(events)
                                 if any(member["name"] == event for member in group["events"])), None)
                events = ([dict(member, trip=selected["events"][0]["name"]) for member in selected["events"]]
                          if selected else [])
            gaps_mode = query.get("gaps", ["1"])[0]
            if gaps_mode == "0":
                _attach_timeline_preview_hints(events, cat, client_hevc=(query.get("hevc", ["0"])[0] == "1"))
            else:
                active_play = MEDIA_ACTIVE[0] + max(USER_TRANS[0], _part_running)
                if MEDIA_ACTIVE[0] >= 3 or USER_TRANS[0] >= 2 or _part_running >= 2 or active_play >= 3:
                    self._json({"pending": True}, 202)
                    return
                if not TIMELINE_GAP_LOCK.acquire(blocking=False):
                    self._json({"pending": True}, 202)
                    return
                def connected():
                    if MEDIA_ACTIVE[0] >= 3 or USER_TRANS[0] >= 2 or _part_running >= 2:
                        return False
                    try:
                        readable = select.select([self.connection], [], [], 0)[0]
                        return not readable or bool(self.connection.recv(1, socket.MSG_PEEK))
                    except OSError:
                        return False
                try:
                    busy = active_play > 0
                    budget = 1.2 if busy else 4.0
                    complete = annotate_timeline_gaps(
                        events,
                        connected,
                        deadline=time.monotonic() + budget,
                        yield_every=2 if busy else 4,
                    )
                finally:
                    TIMELINE_GAP_LOCK.release()
                if not complete:
                    self._json({"pending": True}, 202)
                    return
            if diag_is_recording():
                _cams = sorted({v.get("cam", "") for ev in events for v in (ev.get("videos") or []) if v.get("cam")})
                _srcs = sorted({v.get("source", "") for ev in events for v in (ev.get("videos") or []) if v.get("source")})
                diag_log("DEBUG", "timeline", "serve", cat=cat, ev=event or "-", clips=len(events),
                         cam_n=len(_cams), cams=",".join(_cams), src=",".join(_srcs), gaps=gaps_mode)
            if gaps_mode == "only":
                gap_map = {}
                for ev in events:
                    for v in (ev.get("videos") or []):
                        gb = v.get("gap_before")
                        if gb and v.get("url") and v.get("revision") is not None:
                            gap_map[v["url"] + "|" + str(v["revision"])] = gb
                self._json({"gaps": gap_map})
                return
            self._json(events, extra_headers={"X-TSF-Local-Now": time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime())})
        elif re.fullmatch(r"/api/playback-preview/(?:init\.mp4|part\.m4s|index\.m3u8|warm-next)", path):
            try:
                self._playback_preview(path)
            except ConnectionError:
                self.close_connection = True  # A seek or camera change cancels the obsolete HTTP response.
        elif re.fullmatch(r"/api/orig-hls/(?:index\.m3u8|init\.mp4|part\.m4s)", path):
            try:
                self._orig_hls(path)
            except ConnectionError:
                self.close_connection = True
        elif path == "/api/playback-source":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            url = query.get("file", [""])[0]
            name = playback_archive_name(url)
            quality = query.get("q", [""])[0]
            if not name or quality not in RES_SCALE:
                self._json({"state": "missing"}, 400)
                return
            fp = resolve_media_url(url)
            if not fp:
                self._json({"state": "missing"}, 404)
                return
            mode, pref_codec = video_codec_prefs()
            eff_hw = (mode == "hw" and vpu_codec.probe_vpu_status(auto_load=True)["hw_available"])
            client_hevc = query.get("hevc", ["0"])[0] == "1"
            prev_codec = "h265" if (pref_codec == "h265" and client_hevc) else "h264"
            prev_mime = vpu_codec.preview_mime(quality, prev_codec, hw=eff_hw)
            state = playback_variant_state(fp, quality, codec=prev_codec, mode=("hw" if eff_hw else "sw"))
            if state in ("pending", "cooling") and query.get("parts") == ["1"]:
                self._json({
                    "state": "parts", "seconds": PREVIEW_PART_SECONDS, "format": "hls-fmp4",
                    "codec": prev_codec, "mime": prev_mime, "engine": ("hw" if eff_hw else "sw"),
                })
            else:
                self._json({
                    "state": state, "codec": prev_codec, "mime": prev_mime,
                    "engine": ("hw" if eff_hw else "sw"),
                })
        elif path == "/api/events":
            snap = _get_events_snapshot()
            enc = text_encoding(",".join(self.headers.get_all("Accept-Encoding", [])))
            use_gz = (enc == "gzip") and (snap["gz"] is not None)
            body = snap["gz"] if use_gz else snap["raw"]
            etag = snap["etag_gz"] if use_gz else snap["etag_id"]
            validators = ",".join(self.headers.get_all("If-None-Match", [])).split(",")
            unchanged = any(tag.strip() in ("*", etag, "W/" + etag) for tag in validators)
            self.send_response(304 if unchanged else 200)
            self.send_header("Cache-Control", "private, no-cache")
            self.send_header("ETag", etag)
            self.send_header("Vary", "Accept-Encoding")
            if not unchanged:
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                if use_gz:
                    self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            if not unchanged and self.command != "HEAD":
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    self.close_connection = True
        elif path == "/api/live/ready":
            self._serve_live_ready()
        elif path == "/api/live/status":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            fresh = query.get("fresh", ["0"])[0] == "1"
            folder, newest, clips, oldest, latest_cameras = live_latest(force=fresh)
            self._json({"ok": True, "folder": folder, "clips": clips, "oldest": oldest,
                        "latest_cameras": latest_cameras,
                        "age": round(newest - time.time(), 1) if newest else -1,
                        "car_age": round(usb_img_age(), 1)},
                       extra_headers={"X-TSF-Local-Now": time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime())})
        elif path == "/api/telemetry":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            p = q.get("path", [""])[0]
            fp = resolve_archive_media(p) if p else None
            if not fp:
                self._json({"ok": False, "reason": "bad-path"}, 404)
                return
            tel = telemetry_cached(fp)
            if not tel:
                self._json({"ok": False, "reason": "no-sei"})
                return
            raw = json.dumps({"ok": True, **tel}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            enc = text_encoding(",".join(self.headers.get_all("Accept-Encoding", [])))
            use_gz = (enc == "gzip") and len(raw) >= 1024
            etag = '"tel-%s-%s"' % ("gz" if use_gz else "id", hashlib.sha256(raw).hexdigest()[:24])
            validators = ",".join(self.headers.get_all("If-None-Match", [])).split(",")
            if any(tag.strip() in ("*", etag, "W/" + etag) for tag in validators):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("Vary", "Accept-Encoding")
                self.end_headers()
                return
            extra = {"ETag": etag, "Vary": "Accept-Encoding"}
            if use_gz:
                raw = gzip.compress(raw, compresslevel=4, mtime=0)
                extra["Content-Encoding"] = "gzip"
            self._send(200, raw, "application/json; charset=utf-8",
                       cache="private, max-age=3600", extra_headers=extra)
        elif path == "/api/system-status":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            watch = playback_watch(query)
            result = {"sys": sys_status()}
            if watch:
                result["video_bytes"] = playback_bytes(watch)
            self._json(result)
        elif path == "/api/live":
            self._json(live_status())
        elif path == "/api/auth/info":
            self._json({"user": AUTH_USER, "on": AUTH_ON})
        elif path == "/api/notify":
            self._json(notify_status())
        elif path == "/api/ota/check":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            self._json(ota_check(force=q.get("force", ["0"])[0] == "1"))
        elif path == "/api/diag/status":
            self._json(_sidecar_mod("diag_logger").get_status(_SELF))
        elif path == "/api/diag/download":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            bid = q.get("id", [""])[0]
            hit = _sidecar_mod("diag_logger").resolve_download(bid)
            if not hit:
                self._json({"ok": False, "msg": "诊断包不存在或已过期，请重新生成"}, 404)
                return
            fp_dl, fname, fsize = hit
            self.send_response(200)
            self.send_header("Content-Type", "application/gzip")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % fname)
            self.send_header("Content-Length", str(fsize))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with open(fp_dl, "rb") as f:
                _stream_write_range(self, f, 0, fsize, deadline_sec=600, use_media_stall=False)
        elif path in ("/api/storage", "/api/storage/job"):
            try:
                self._json(dict(ok=True, job=storage_job()) if path.endswith('/job') else storage_status())
            except (OSError, ValueError, TypeError) as exc:
                self._json(dict(ok=False, msg='无法读取存储分配：' + str(exc)), 400)
        elif path == "/api/settings":
            st_s = load_settings()
            self._json({"ok": True, "auto_update": st_s.get("auto_update", True),
                        "ui_style": st_s.get("ui_style", "default"),
                        "brand_name": brand_name(), "brand_default": BRAND_NAME_DEFAULT,
                        "brand_logo": "",
                        "brand_logo_v": brand_logo_ver(),
                        "video_decode_mode": st_s.get("video_decode_mode", vpu_codec.DEFAULT_DECODE_MODE),
                        "video_power_profile": st_s.get("video_power_profile", vpu_codec.DEFAULT_POWER_PROFILE),
                        "video_codec": st_s.get("video_codec", vpu_codec.DEFAULT_VIDEO_CODEC),
                        "auto_checked": AUTO_UPD["last_check"], "auto_msg": AUTO_UPD["last_result"]})
        elif path == "/api/video-codec":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            force_load = q.get("load", ["0"])[0] == "1"
            if force_load:
                vpu_codec.invalidate_vpu_probe_cache()
                if _ota_vpu_platform_eligible() and _ota_vpu_files_missing():
                    _ota_sync_vpu_runtime(base=None, sync_loader=True, force_reload=True)
                else:
                    vpu_codec.ensure_vpu_ready(force=True)
            self._json(video_codec_status(auto_load=not force_load, force_ffmpeg=force_load))
        elif path == "/api/video-codec/ffmpeg-upgrade":
            self._json(ffmpeg_upgrade_snapshot(include_codec=True))
        elif path == "/api/system/adb":
            self._json(usb_adb_status())
        elif path == "/api/font":
            fp = _wm_font()
            self._json({"ok": bool(fp), "path": fp, "name": os.path.basename(fp) if fp else "",
                        "size": os.path.getsize(fp) if fp else 0,
                        "dir": os.path.dirname(fp) if fp else FONT_DIR,
                        "install_dir": FONT_DIR})
        elif path == "/api/prewarm":
            # 480p 预热进度 (调试/自检用): done=累计转好路数, last=最近做的事件
            self._json({"on": PREWARM["on"], "done": PREWARM["done"], "last": PREWARM["last"],
                        "q": PREWARM_Q, "busy_users": USER_TRANS[0],
                        "media_active": MEDIA_ACTIVE[0]})
        elif path in ("/api/brand/logo", "/api/brand/logo.png", "/api/brand/logo.jpg", "/api/brand/logo.webp", "/favicon.ico"):
            data, ct = brand_logo_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(data)))
            # 图标不大 (默认 10KB), 允许缓存省流量; 换图后前端会带 ?v= 破缓存
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
        elif _is_apple_touch_icon_path(path):
            data, ct = apple_touch_icon_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
        elif path == "/manifest.json":
            data = web_manifest_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
        elif path == "/api/skins":
            skins = sorted(f for f in os.listdir(SKIN_DIR)
                           if f != "active.json" and os.path.isfile(os.path.join(SKIN_DIR, f))) if os.path.isdir(SKIN_DIR) else []
            self._json({"skins": skins, "active": active_skin()})
        elif path == "/api/skin":
            s = active_skin()
            if s and s.endswith(".css") and os.path.isfile(os.path.join(SKIN_DIR, s)):
                with open(os.path.join(SKIN_DIR, s), "rb") as f:
                    self._send(200, f.read(), "text/css; charset=utf-8")
            else:
                self._send(204, b"", "text/css")
        elif path.startswith("/skin-media/"):
            fn = safe_name(path[len("/skin-media/"):])
            fp = os.path.join(SKIN_DIR, fn) if fn else ""
            if fn and os.path.isfile(fp):
                ext = fn.rsplit(".", 1)[-1].lower()
                ct = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                      "webp": "image/webp", "css": "text/css"}.get(ext, "application/octet-stream")
                with open(fp, "rb") as f:
                    self._send(200, f.read(), ct)
            else:
                self._send(404, b"not found")
        elif path == "/api/audio":
            q = sorted(f for f in os.listdir(AUDIO_Q) if os.path.isfile(os.path.join(AUDIO_Q, f))) if os.path.isdir(AUDIO_Q) else []
            d = sorted(f for f in os.listdir(AUDIO_DONE) if os.path.isfile(os.path.join(AUDIO_DONE, f))) if os.path.isdir(AUDIO_DONE) else []
            self._json({"queue": q, "done": d})
        elif path == "/api/browse":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            d = safe_archive_dir(q.get("dir", [""])[0])
            if not d or not os.path.isdir(d):
                self._json({"ok": False, "msg": "目录不存在或不在 /archive 内"}, 404)
                return
            dirs, files = [], []
            for e in sorted(os.listdir(d)):
                ep = os.path.join(d, e)
                if os.path.isdir(ep):
                    dirs.append(e)
                elif os.path.isfile(ep):
                    files.append({"name": e, "size": os.path.getsize(ep)})
            relative = os.path.relpath(d, os.path.realpath(ARCHIVE))
            virtual_dir = "/archive" if relative == "." else "/archive/" + relative.replace(os.sep, "/")
            self._json({"ok": True, "dir": d, "virtual_dir": virtual_dir, "dirs": dirs, "files": files})
        elif path == "/api/usb/browse":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            fp = usb_real(q.get("dir", [""])[0])
            if not usb_attached or not os.path.ismount(MNT):
                self._json({"ok": False, "attached": False, "msg": "车机U盘未连接"})
                return
            if fp is None or not os.path.isdir(fp):
                self._json({"ok": False, "attached": True, "msg": "目录不存在"}, 404)
                return
            dirs, files = [], []
            for e in sorted(os.listdir(fp)):
                ep = os.path.join(fp, e)
                if os.path.isdir(ep):
                    dirs.append(e)
                elif os.path.isfile(ep):
                    files.append({"name": e, "size": os.path.getsize(ep)})
            rel = os.path.relpath(fp, MNT).replace("\\", "/")
            self._json({"ok": True, "attached": True, "dir": "" if rel == "." else rel,
                        "dirs": dirs, "files": files})
        elif path == "/usbdl":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            fp = usb_real(q.get("path", [""])[0])
            if not fp or not os.path.isfile(fp):
                self._send(404, b"not found")
                return
            serve_file(self, fp)
        elif path == "/dl":
            self._serve_archive_download()
        elif path.startswith("/api/export/"):
            self._serve_zip_download(path)
        elif path.startswith("/thumb/"):
            self._serve_thumb(path)
        else:
            m = re.match(r"^/media/([\w-]+)/([\w\-. ]+)/([\w\-. ]+)$", path)
            if not m:
                self._send(404, b"not found")
                return
            fp = resolve_media_source(m.group(1), m.group(2), m.group(3))
            if not fp:
                self._send(404, b"not found")
                return
            src_tag = _source_tag(fp)
            # 清晰度: ?q=360p/480p/720p 时返回按需转码的缓存副本 (失败回退原文件)
            params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            watch = playback_watch(params)
            try:
                media_gen = int(params.get("g", ["0"])[0] or 0)
            except (TypeError, ValueError):
                media_gen = 0
            qv = params.get("q", ["orig"])[0]
            if watch:
                if media_gen > 0:
                    _record_watch_gen(watch, media_gen)
                if qv == "orig":
                    _cancel_watch_streams(watch, gen=media_gen, permanent=False)
            variant_note = ""
            if "livefile" in params:
                variant = params["livefile"][0]
                if variant not in RES_SCALE or not _variant_ready(fp, variant):
                    self._send(410, b"expired")
                    return
                fp = _variant_path(fp, variant)
            elif qv in RES_SCALE and qv != "orig":
                if _variant_ready(fp, qv):
                    fp = _variant_path(fp, qv)
                elif "exact" in params:
                    self._send(409, b"preview unavailable")
                    return
                else:
                    # 缓存还没生成: 立即发首帧, 转码交给后台。
                    # 不能在这里 get_variant() —— 那会同步等 ffmpeg 转完(10~25s)
                    # 才发响应头, 浏览器一直停在「缓冲中」, 这正是首次点开慢的根因。
                    spawn_variant(fp, qv)
                    # 优先拿任意已转好的压缩档顶上: 转码产物都是 faststart
                    # (moov 在文件头), 首帧 ~0.3s; Tesla 原片 moov 在文件尾,
                    # 浏览器要再绕一趟读尾部索引, 首帧要 3~6 秒。
                    alt = next((a for a in ("480p", "360p", "720p")
                                if a != qv and _variant_ready(fp, a)), None)
                    if alt:
                        fp = _variant_path(fp, alt)
                        variant_note = "alt:" + alt
                    else:
                        variant_note = "orig"      # 一档都没有, 才回退原画
            try:
                media_ident, size, media_mtime_ns, media_mtime = _media_stat_key(fp)
            except OSError:
                self._send(404, b"not found")
                return
            rng = self.headers.get("Range")
            if rng:
                # 支持三种形式: bytes=a-b / bytes=a- / bytes=-n (尾部 n 字节)
                mm2 = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
                if not mm2:
                    self._send(416, b"bad range")
                    return
                s1, s2 = mm2.group(1), mm2.group(2)
                if s1 == "":
                    # 尾部范围: 浏览器读 mp4 moov 时常用, 不支持会让视频一直卡在 readyState 0
                    n = int(s2 or 0)
                    start = max(0, size - n)
                    end = size - 1
                else:
                    start = int(s1)
                    end = int(s2) if s2 else size - 1
                if start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, size - 1)
                if end < start:
                    end = size - 1
            else:
                start, end = 0, size - 1
            length = end - start + 1
            # 并发限流: 浏览器一次会为几十个缩略图发请求, 不限流会把设备拖死
            if not MEDIA_SEM.acquire(timeout=20):
                self._send(503, b"busy")
                return
            MEDIA_ACTIVE[0] += 1
            stream = None
            try:
                try:
                    stream = _open_media_faststart(fp, size)
                except OSError:
                    self._send(404, b"not found")
                    return
                fs_flag = "fs1" if getattr(stream, "faststart", False) else "raw"
                media_etag = '"m-%s"' % hashlib.sha1(
                    ("%s|%d|%d|%s" % (media_ident, size, media_mtime_ns, fs_flag)).encode("utf-8", "ignore")
                ).hexdigest()[:20]
                last_mod = self.date_time_string(media_mtime)
                cache_ctrl = "no-store" if (variant_note or "livefile" in params) else "private, max-age=600"
                if not rng:
                    inm = ",".join(self.headers.get_all("If-None-Match", [])).split(",")
                    if any(v.strip() in (media_etag, "*") for v in inm):
                        self.send_response(304)
                        self.send_header("ETag", media_etag)
                        self.send_header("Last-Modified", last_mod)
                        self.send_header("Cache-Control", cache_ctrl)
                        self.end_headers()
                        return
                else:
                    if_range = self.headers.get("If-Range")
                    if if_range and not _if_range_matches(if_range, media_etag, last_mod, media_mtime):
                        rng = None
                        start, end = 0, size - 1
                        length = size
                _tune_media_socket(self.connection, length)
                self.send_response(206 if rng else 200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", media_etag)
                self.send_header("Last-Modified", last_mod)
                self.send_header("X-TSF-Source", src_tag)
                if getattr(stream, "faststart", False):
                    self.send_header("X-TSF-FastStart", "1")
                self.send_header("Cache-Control", cache_ctrl)
                if variant_note:
                    self.send_header("X-TSF-Variant", variant_note)   # 本次暂用替代档/原画, 后台正在转目标档
                if rng:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                # 分块零拷贝发送 (Linux 走非阻塞 os.sendfile, 其他平台/内存流平滑回退):
                # 1) select 实时检测对端 FIN/RST (客户端 seek/切视角中止连接后 <1ms 立刻释放 MEDIA_SEM);
                # 2) 原画/成品播放时浏览器缓存满窗口或切后台会暂停读 socket 5~20s, 仅在连续 25s (高并发 10s)
                #    零进展或总时长超 300s 时才兜底回收死连接;
                # 3) 按 256KB 分块保持 playback_bytes 实时记账且释放 Python GIL。
                _stream_write_range(self, stream, start, length, watch=watch,
                                    deadline_sec=300, use_media_stall=True)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True
            finally:
                if stream is not None:
                    stream.close()
                MEDIA_ACTIVE[0] = max(0, MEDIA_ACTIVE[0] - 1)
                MEDIA_SEM.release()

    def _serve_live_ready(self):
        if not _live_ready_listening.is_set() or not _live_ready_slots.acquire(blocking=False):
            self._send(204, b"")
            return
        try:
            self.close_connection = True
            self.connection.settimeout(5)
            with _live_ready:
                seen = _live_ready_notice
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b"retry: 3000\n: connected\n\n")
            self.wfile.flush()
            while True:
                with _live_ready:
                    changed = _live_ready.wait_for(lambda: _live_ready_notice != seen, timeout=10)
                    payload = _live_ready_notice
                if not _live_ready_listening.is_set() or not self._authed():
                    return
                if changed:
                    clip, cams, ready_at = payload
                    body_obj = {"clip": clip, "ready_at": ready_at}
                    if cams:
                        body_obj["cams"] = list(cams)
                    body = json.dumps(body_obj).encode("ascii")
                    self.wfile.write(b"event: recent\ndata: " + body + b"\n\n")
                    seen = payload
                else:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except OSError:
            pass
        finally:
            _live_ready_slots.release()

    def _serve_notify_thumb(self, path, head_only=False):
        """推送封面短期签名直出接口: 供 Bark (iOS NotificationServiceExtension) 经 WireGuard/局域网免 Cookie 拉取单张触发缩略图。"""
        def _err(code, body):
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        m = re.match(r"^/api/notify/thumb/(SentryClips|SavedClips|DriveClips|RecentClips)/([^/]+)/trigger\.(png|jpg)$", path)
        if not m:
            _err(404, b"not found")
            return
        cat, name = m.group(1), m.group(2)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        exp_raw = q.get("exp", [""])[0]
        sig = q.get("sig", [""])[0]
        if not _notify_thumb_sig_ok(cat, name, exp_raw, sig):
            _err(403, b"forbidden")
            return
        data, ct, is_hd = _event_trigger_image_with_quality(cat, name)
        if not is_hd and cat in ("SentryClips", "SavedClips"):
            ev_ts = _ev_ts(name)
            if ev_ts and 0 <= time.time() - ev_ts <= 90:
                for _ in range(_NOTIFY_THUMB_WAIT_RETRIES):
                    time.sleep(_NOTIFY_THUMB_WAIT_INTERVAL)
                    try:
                        IMAGE_INDEX.refresh(force=True)
                    except Exception:
                        pass
                    hd_data, hd_ct, hd_ok = _event_trigger_image_with_quality(cat, name)
                    if hd_ok and hd_data:
                        data, ct, is_hd = hd_data, hd_ct, True
                        break
                    if not data and hd_data:
                        data, ct = hd_data, hd_ct
        if not data or not ct:
            _err(404, b"no thumb")
            return
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True

    def _serve_thumb(self, path):
        """列表缩略图: 用 ffmpeg 抽指定秒数一帧 (?t=秒, 默认 1), 结果按 (路径/镜像标识+大小+mtime+t) 哈希缓存在 eMMC"""
        parts = path[len("/thumb/"):].split("/")
        if len(parts) != 3:
            self._send(404, b"not found")
            return
        cat, name, fn = [urllib.parse.unquote(p) for p in parts]
        fp = resolve_media_source(cat, name, fn)
        if not fp:
            self._send(404, b"not found")
            return
        src_tag = _source_tag(fp)
        try:
            ss_t = max(0.0, min(float(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("t", ["1"])[0]), 3600.0))
        except ValueError:
            ss_t = 1.0
        out = thumb_file(fp, ss_t)
        if not out:
            self._send(404, b"no thumb")
            return
        try:
            with open(out, "rb") as f:
                data = f.read()
        except OSError:
            self._send(404, b"not found")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-TSF-Source", src_tag)
        self.send_header("Cache-Control", "max-age=604800")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            self.close_connection = True

    def do_POST(self):
        p = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
        if p == "/login" and AUTH_ON:
            self._do_login()
            return
        if not self._gate():
            return
        if p == "/api/recording":
            origin = self.headers.get('Origin')
            if (self.headers.get('X-TSF-Recording') != '1' or
                    self.headers.get('Sec-Fetch-Site') == 'cross-site' or
                    (origin and urllib.parse.urlsplit(origin).netloc != self.headers.get('Host'))):
                self._json(dict(ok=False, msg='请求来源校验失败'), 403)
                return
            try:
                result = recording_action(self._read_json())
                self._json(result, 200 if result['ok'] else 409)
            except (OSError, ValueError, TypeError) as exc:
                # Validations have stable, user-facing messages; filesystem
                # failures must not expose device paths or implementation data.
                self._json(dict(ok=False, msg=str(exc) if isinstance(exc, ValueError) else '操作失败，请稍后重试'), 409)
            return
        if p in ("/api/storage", "/api/storage/resize", "/api/storage/card/scan", "/api/storage/card/mount", "/api/storage/card/format"):
            origin = self.headers.get('Origin')
            if (self.headers.get('X-TSF-Storage') != '1' or
                    self.headers.get('Sec-Fetch-Site') == 'cross-site' or
                    (origin and urllib.parse.urlsplit(origin).netloc != self.headers.get('Host'))):
                self._json(dict(ok=False, msg='请求来源校验失败'), 403)
                return
            try:
                body = self._read_json()
                if p.endswith('/card/scan'):
                    _invalidate_card_cache()
                    result = storage_status()
                elif p.endswith('/card/mount'):
                    result = storage_card_mount(body)
                elif p.endswith('/card/format'):
                    result = storage_card_format(body)
                elif p.endswith('/resize'):
                    result = storage_start_resize(body)
                else:
                    result = storage_apply(body)
                self._json(result, 200 if result['ok'] else 409)
            except (OSError, ValueError, TypeError) as exc:
                self._json(dict(ok=False, msg=str(exc)), 400)
            return
        path = urllib.parse.unquote(self.path)
        if p == "/api/fm":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "msg": "请求体过大 (上限 1MB)"}, 413)
                return
            if not isinstance(body, dict):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            try:
                with _storage_edit_lock:
                    ok, msg, done, failed, extra = fm_action(
                        str(body.get("area") or ""), str(body.get("op") or ""),
                        body.get("items") or [], body.get("dest") or "", body.get("name") or "")
            except Exception as ex:
                self._json({"ok": False, "msg": "操作失败: %s" % ex}, 500)
                return
            j = {"ok": ok, "msg": msg, "done": done, "failed": failed}
            j.update(extra)
            self._json(j)
            return
        if path == "/api/live/demand":
            files = live_demand(self._read_json())
            self._json({"files": files or {}}, 400 if files is None else 200)
            return
        if path == "/api/kick":
            # 前端播到当前段一半/打开事件时, 让服务端把相邻段的当前清晰度先转好。
            # 走 get_variant(slot=True) → 计入 USER_TRANS, 预热线程自动让位;
            # Q_SEM(并发2)串住所有转码, 不会把设备打死。已转好的直接跳过。
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "msg": "请求体过大"}, 413)
                return
            if not isinstance(body, dict):
                body = {}
            qv = str(body.get("q") or "")
            paths = body.get("paths") if isinstance(body.get("paths"), list) else []
            started, skipped = 0, 0
            if qv in RES_SCALE:
                for p in paths[:10]:
                    if not isinstance(p, str):
                        skipped += 1
                        continue
                    # 前端发来的是媒体 URL /media/{cat}/{name}/{file} 或归档路径
                    raw_p = urllib.parse.unquote(p).split("?")[0]
                    fp = resolve_media_url(raw_p) if raw_p.startswith("/media/") else resolve_archive_media(raw_p)
                    if not fp or not _media_basename(fp).lower().endswith(".mp4"):
                        skipped += 1
                        continue
                    # 预转白名单: 只有哨兵 / 手动保存。行车记录片段滚动淘汰, 预转的缓存
                    # 马上作废, 只会让设备持续满载转码; 在服务端兜住, 旧版页面缓存也拦得住。
                    # 注意: 只管「提前预转」, 用户真点开时 /media 的按需转码不受影响。
                    cat_name = fp.cat if _is_img(fp) else os.path.relpath(fp, ARCHIVE).replace(os.sep, "/").split("/", 1)[0]
                    if cat_name not in ("SentryClips", "SavedClips"):
                        skipped += 1
                        continue
                    if _variant_ready(fp, qv):
                        skipped += 1
                        continue
                    # 后台排队生成, 同一个文件只排一次; 请求立刻返回, 不占用连接
                    if spawn_variant(fp, qv, preheat=True):
                        started += 1
                    else:
                        skipped += 1
            self._json({"ok": True, "started": started, "skipped": skipped})
            return
        if path == "/api/auth/pass":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "msg": "请求体过大 (上限 1MB)"}, 413)
                return
            if not isinstance(body, dict):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            ok, msg = auth_set_pass(str(body.get("old") or ""), str(body.get("new") or ""))
            self._json({"ok": ok, "msg": msg, "user": AUTH_USER})
            return
        if path == "/api/notify/save":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "msg": "请求体过大 (上限 1MB)"}, 413)
                return
            if not isinstance(body, dict):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            patch = {}
            for k in ("enabled", "saved", "feishu_enabled", "pushplus_enabled", "bark_enabled"):
                if k in body:
                    patch[k] = bool(body.get(k))
            for k in ("mode", "media", "quality", "webhook", "app_id", "receive_id",
                      "receive_id_type", "public_url", "pushplus_topic", "bark_group", "bark_level"):
                if k in body:
                    patch[k] = str(body.get(k) or "").strip()
            if str(body.get("app_secret") or "").strip():
                patch["app_secret"] = str(body["app_secret"]).strip()
            if str(body.get("pushplus_token") or "").strip():
                patch["pushplus_token"] = str(body["pushplus_token"]).strip()
            if str(body.get("bark_url") or "").strip():
                raw_bark = str(body["bark_url"]).strip()
                if not _bark_targets(raw_bark):
                    self._json({"ok": False, "msg": "Bark 推送地址格式不正确，请填写 https://api.day.app/你的Key 或有效 Device Key"}, 400)
                    return
                patch["bark_url"] = raw_bark
            if "delay" in body:
                try:
                    patch["delay"] = max(5, min(600, int(body["delay"])))
                except (TypeError, ValueError):
                    pass
            if "vdur" in body:
                try:
                    patch["vdur"] = max(10, min(60, int(body["vdur"])))
                except (TypeError, ValueError):
                    pass
            if str(patch.get("quality") or "") not in ("360p", "480p", "720p"):
                patch.pop("quality", None)
            if str(patch.get("media") or "") not in ("thumb", "video"):
                patch.pop("media", None)
            if "bark_level" in patch and patch["bark_level"] not in BARK_LEVELS:
                patch.pop("bark_level", None)
            conf = notify_save(patch)
            warns = []
            if conf.get("pushplus_enabled") and not _pushplus_ready(conf):
                warns.append("微信 (PushPlus) 需填写 Token")
            if conf.get("bark_enabled") and not _bark_ready(conf):
                warns.append("Bark 需填写有效的推送地址或 Device Key")
            if conf.get("feishu_enabled") and not _feishu_active(conf):
                warns.append("飞书需填 App ID/Secret + 接收人 (私聊) 或群机器人 webhook")
            any_ready = _pushplus_ready(conf) or _bark_ready(conf) or _feishu_active(conf)
            if not warns and any_ready and not (conf.get("public_url") or "").strip():
                warns.append("填「查看链接前缀」(如 WireGuard 内网地址) 后，消息内可一键打开对应录像")
            elif not warns and conf.get("enabled") and not any_ready:
                warns.append("总开关已开启，但尚未启用可用的微信、Bark 或飞书通道")
            warn = "；".join(warns)
            self._json({"ok": True, "msg": "已保存", "status": notify_status(), "warn": warn})
            return
        if path == "/api/notify/test":
            body = {}
            if int(self.headers.get("Content-Length", 0) or 0) > 0:
                parsed = self._read_json()
                if isinstance(parsed, dict):
                    body = parsed
            channel = str(body.get("channel") or "").strip() or None
            if channel not in (None, "pushplus", "bark", "feishu"):
                self._json({"ok": False, "msg": "不支持的推送通道"}, 400)
                return
            cat, name = "SentryClips", ""
            meta_override = None
            cam_count = None
            has_thumb = None
            usb_metas = IMAGE_INDEX.scan_event_metas(("SentryClips",))
            if usb_metas:
                usb_cands = sorted(e for e in (usb_metas.get("SentryClips") or {})
                                   if re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", e))
                if usb_cands:
                    name = usb_cands[-1]
                    meta_override = usb_metas["SentryClips"][name].get("meta")
                    cam_count = usb_metas["SentryClips"][name].get("video_count") or 0
                    has_thumb = usb_metas["SentryClips"][name].get("has_thumb")
            if not name:
                try:
                    base = os.path.join(ARCHIVE, "SentryClips")
                    cands = sorted(e for e in os.listdir(base)
                                   if re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", e))
                    name = cands[-1] if cands else ""
                except OSError:
                    pass
            if not name:
                conf_now = notify_conf()
                if channel in ("pushplus", "bark") or (
                    channel is None and (_pushplus_ready(conf_now) or _bark_ready(conf_now)) and not _feishu_active(conf_now)
                ):
                    meta_override = {
                        "reason": "sentry_aware_object_detection",
                        "camera": 6,
                        "city": "测试位置",
                        "street": "哨兵推送连通性测试",
                    }
                else:
                    self._json({"ok": False, "msg": "归档里还没有哨兵事件, 无法生成测试卡片"}, 400)
                    return
            ok, msg = notify_push(cat, name, test=True, channel=channel, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
            self._json({"ok": ok, "msg": msg})
            return
        if urllib.parse.urlsplit(self.path).path == "/api/push/upload":
            # 手动推送: 浏览器本机合成的片段 (webm/mp4 裸流) 上传到设备, 转码后推飞书私聊
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            cat = q.get("cat", [""])[0]
            name = q.get("name", [""])[0]
            quality = q.get("q", ["480p"])[0]
            if quality not in ("360p", "480p", "720p", "orig"):
                quality = "480p"
            length = int(self.headers.get("Content-Length", 0) or 0)
            if not name or not re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", name):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            if length <= 0 or length > 300 * 1048576:
                self._json({"ok": False, "msg": "片段为空或超过 300MB"}, 400)
                return
            evdir = safe_archive_dir(os.path.join(ARCHIVE, cat, name)) if cat in CATS else None
            has_event = bool(evdir and os.path.isdir(evdir)) or (
                cat in image_media.CATS and bool(IMAGE_INDEX.get_event_files(cat, name))
            )
            if not has_event:
                self._json({"ok": False, "msg": "事件不存在"}, 400)
                return
            os.makedirs(RES_DIR, exist_ok=True)
            tmp = os.path.join(RES_DIR, ".push-upload.%d.%d.tmp" % (os.getpid(), threading.get_ident()))
            try:
                with open(tmp, "wb") as f:
                    rem = length
                    while rem > 0:
                        chunk = self.rfile.read(min(1 << 20, rem))
                        if not chunk:
                            break
                        f.write(chunk)
                        rem -= len(chunk)
                ok, msg = manual_push(notify_conf(), tmp, cat, name, quality)
            except Exception as ex:
                ok, msg = False, "推送失败: %s" % str(ex)[:160]
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            self._json({"ok": ok, "msg": msg})
            return
        if path == "/api/ota/apply":
            ok, msg = ota_apply()
            self._json({"ok": ok, "msg": msg})
            return
        if path == "/api/ota/upload":
            fn, data, _fields = self._read_upload(max_bytes=16 * 1048576 + 65536)
            if fn == "TOOBIG":
                self._json({"ok": False, "msg": "上传安装包过大（上限 16 MB）"}, 413)
                return
            if not fn or not data:
                self._json({"ok": False, "msg": "未收到有效的安装包文件"}, 400)
                return
            low = fn.lower()
            if not (low.endswith(".run") or low.endswith(".tar.gz") or low.endswith(".tgz")):
                self._json({"ok": False, "msg": "请选择官方发布的 .run 安装包文件"}, 400)
                return
            ok, msg = ota_apply_upload(data, filename=fn)
            self._json({"ok": ok, "msg": msg}, 200 if ok else 400)
            return
        if path == "/api/ota/rollback":
            ok, msg = ota_rollback()
            self._json({"ok": ok, "msg": msg})
            return
        if path == "/api/diag/start":
            body = self._read_json()
            if body == "TOOBIG" or not isinstance(body, dict):
                body = {}
            res = _sidecar_mod("diag_logger").start_recording(
                _SELF,
                note=str(body.get("note") or ""),
                max_sec=body.get("max_sec") or 1800,
            )
            self._json(res)
            return
        if path == "/api/diag/stop":
            body = self._read_json()
            if body == "TOOBIG" or not isinstance(body, dict):
                body = {}
            res = _sidecar_mod("diag_logger").stop_recording(
                _SELF,
                note=(body.get("note") if "note" in body else None),
                client_log=body.get("client_log"),
            )
            self._json(res)
            return
        if path == "/api/diag/note":
            body = self._read_json()
            if body == "TOOBIG" or not isinstance(body, dict):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            res = _sidecar_mod("diag_logger").update_note(_SELF, note=str(body.get("note") or ""))
            self._json(res)
            return
        if path == "/api/diag/snapshot":
            body = self._read_json()
            if body == "TOOBIG" or not isinstance(body, dict):
                body = {}
            res = _sidecar_mod("diag_logger").build_snapshot_bundle(
                _SELF,
                note=str(body.get("note") or ""),
                client_log=body.get("client_log"),
            )
            self._json(res)
            return
        if path == "/api/ui/style":
            body = self._read_json()
            if body == "TOOBIG" or not isinstance(body, dict):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            st = str(body.get("style") or "")
            if st not in ("default", "apple", "claude", "pixel"):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            save_settings({"ui_style": st})
            self._json({"ok": True, "style": st})
            return
        if path == "/api/ota/auto":
            body = self._read_json()
            if body == "TOOBIG" or not isinstance(body, dict):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            on = bool(body.get("on"))
            save_settings({"auto_update": on})
            if on:
                AUTO_UPD["next_try"] = 0        # 刚打开就尽快检查一次, 不用等下一轮
            self._json({"ok": True, "auto": on})
            return
        if path == "/api/font/dl":
            # 一键从官方 google/fonts 装中文字体 (17MB, 多镜像串行重试)
            if not FONT_LOCK.acquire(False):
                self._json({"ok": False, "msg": "字体正在安装中, 请稍等"}, 409)
                return
            try:
                ok, msg = _font_download()
            finally:
                FONT_LOCK.release()
            self._json({"ok": ok, "msg": msg}, 200 if ok else 500)
            return
        if path == "/api/font/upload":
            fn, data, _f = self._read_upload()
            if fn == "TOOBIG":
                self._json({"ok": False, "msg": "字体文件过大 (上限 100MB)"}, 413)
                return
            if not data or not fn or not str(fn).lower().endswith(FONT_EXTS):
                self._json({"ok": False, "msg": "仅支持 ttf / otf / ttc 字体文件"}, 400)
                return
            try:
                os.makedirs(FONT_DIR, exist_ok=True)
                base = safe_name(os.path.basename(str(fn))) or FONT_NAME
                if not base.lower().endswith(FONT_EXTS):
                    base = FONT_NAME
                dst = os.path.join(FONT_DIR, base)
                with open(dst + ".part", "wb") as f:
                    f.write(data)
                os.replace(dst + ".part", dst)
                if not _font_valid(dst):
                    os.unlink(dst)
                    self._json({"ok": False, "msg": "这不是有效的字体文件"}, 400)
                    return
                _font_reset()
                self._json({"ok": True, "msg": "字体已安装 (%.1fMB)" % (len(data) / 1048576.0)})
            except OSError as ex:
                self._json({"ok": False, "msg": "写入失败: %s" % ex}, 500)
            return
        if path == "/api/export/burn":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "error": "请求体过大 (上限 1MB)"}, 413)
                return
            if not isinstance(body, dict):
                self._json({"ok": False, "error": "参数错误"}, 400)
                return
            jid, err = start_export(body.get("cat") or "", body.get("name") or "",
                                    body.get("cams") or [], body.get("wm", True),
                                    body.get("q") or "720p", body.get("files"),
                                    segments=body.get("segments"), ss=body.get("ss"), dur=body.get("dur"),
                                    push_feishu=bool(body.get("push_feishu")))
            if not jid:
                self._json({"ok": False, "error": err}, 400)
                return
            self._json({"ok": True, "id": jid})
            return
        if path == "/api/export/cancel":
            body = self._read_json()
            jid = body.get("id") if isinstance(body, dict) else ""
            ok, msg = cancel_export(str(jid or ""))
            self._json({"ok": ok, "msg": msg}, 200 if ok else 404)
            return
        if path == "/api/upload/skin":
            if not _storage_mount_ready():
                self._json({"ok": False, "msg": "未检测到已就绪的 TF 存储卡，请先在「设置 → 存储分配」挂载或格式化 TF 卡"}, 409)
                return
            fn, data, _f = self._read_upload(max_bytes=3 * 1048576 + 65536)
            if fn == "TOOBIG":
                self._json({"ok": False, "msg": "文件超过 3MB"}, 400)
                return
            fn = safe_name(fn)
            if not fn or not data or not fn.lower().endswith((".css", ".jpg", ".jpeg", ".png", ".webp")):
                self._json({"ok": False, "msg": "仅支持 css/jpg/png/webp"}, 400)
                return
            with open(os.path.join(SKIN_DIR, fn), "wb") as f:
                f.write(data)
            activated = False
            if fn.endswith(".css"):
                with open(os.path.join(SKIN_DIR, "active.json"), "w") as f:
                    json.dump({"skin": fn}, f)
                activated = True
            self._json({"ok": True, "msg": ("皮肤已上传并应用" if activated else "图片已上传, 请在 CSS 中用 /skin-media/" + fn), "activated": activated})
        elif path == "/api/brand/name":
            body = self._read_json()
            if body == "TOOBIG" or not isinstance(body, dict):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            nm = str(body.get("name") or "").strip()[:BRAND_NAME_MAX]
            nm = nm.replace("<", "").replace(">", "").replace("&", "").replace('"', "").replace("'", "")
            save_settings({"brand_name": nm})
            self._json({"ok": True, "name": nm or BRAND_NAME_DEFAULT})
        elif path == "/api/upload/brand-logo":
            self._json({"ok": False, "msg": "官方图标已锁定，仅支持自定义设备名称"}, 403)
        elif path == "/api/brand/reset":
            save_settings({"brand_name": "", "brand_logo": ""})
            brand_clear_files()
            self._json({"ok": True, "msg": "已恢复默认名称"})
        elif path == "/api/upload/audio":
            if not _storage_mount_ready():
                self._json({"ok": False, "msg": "未检测到已就绪的 TF 存储卡，请先在「设置 → 存储分配」挂载或格式化 TF 卡"}, 409)
                return
            fn, data, _f = self._read_upload(max_bytes=3 * 1048576 + 65536)
            if fn == "TOOBIG":
                self._json({"ok": False, "msg": "文件超过 3MB (车机要求 <1MB)"}, 400)
                return
            fn = safe_name(fn)
            if not fn or not data or not fn.lower().endswith((".wav", ".mp3")):
                self._json({"ok": False, "msg": "仅支持 wav/mp3"}, 400)
                return
            if len(data) > 1024 * 1024:
                self._json({"ok": False, "msg": "车机要求单个音频 <1MB, 请裁剪后重试"}, 400)
                return
            with open(os.path.join(AUDIO_Q, fn), "wb") as f:
                f.write(data)
            self._json({"ok": True, "msg": "已加入队列, 归档同步时写入车机U盘"})
        elif path == "/api/usb/attach":
            ok, msg = usb_attach()
            self._json({"ok": ok, "msg": "车机U盘已连接 (已临时断开车机读取, 5分钟无操作自动恢复)" if ok and msg != "already" else ("已处于管理状态" if ok else msg)})
        elif path == "/api/usb/detach":
            ok, msg = usb_detach()
            self._json({"ok": ok, "msg": "已恢复车机导出" if ok else msg})
        elif path == "/api/video-codec":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "msg": "请求体过大"}, 413)
                return
            if not isinstance(body, dict):
                self._json({"ok": False, "msg": "参数错误"}, 400)
                return
            ok, msg, st, code = video_codec_set(
                mode=body.get("mode") if "mode" in body else None,
                codec=body.get("codec") if "codec" in body else None,
                profile=body.get("profile") if "profile" in body else None,
            )
            st["ok"] = ok
            st["msg"] = msg
            self._json(st, code)
        elif path == "/api/video-codec/ffmpeg-upgrade":
            ok, msg, snap, code = ffmpeg_upgrade_start()
            snap["ok"] = ok
            snap["msg"] = msg
            self._json(snap, code)
        elif path == "/api/video-codec/ffmpeg-upload":
            fn, data, _fields = self._read_upload(max_bytes=_FFMPEG_UPLOAD_MAX + 65536)
            if fn == "TOOBIG":
                self._json({"ok": False, "msg": "离线包超过 64 MB 上限，请确认是否选错文件"}, 413)
                return
            clean_fn = os.path.basename(fn or "").strip()[:120]
            low_fn = clean_fn.lower()
            matched_ext = ""
            for ext in _FFMPEG_ARCHIVE_SUFFIXES:
                if low_fn.endswith(ext):
                    matched_ext = ext
                    break
            if not clean_fn or not data or not matched_ext:
                self._json({"ok": False, "msg": "请选择 .tar.xz / .txz / .tar.gz / .tgz 格式的 FFmpeg 离线包"}, 400)
                return
            if len(data) > _FFMPEG_UPLOAD_MAX:
                self._json({"ok": False, "msg": "离线包超过 64 MB 上限，请确认是否选错文件"}, 413)
                return
            with _FFMPEG_UPG_LOCK:
                if _FFMPEG_UPG["state"] == "running":
                    self._json(dict(_FFMPEG_UPG, ok=False, msg="FFmpeg 升级正在进行中，请稍候"), 409)
                    return
            up_dir = _pick_ffmpeg_upload_dir()
            tmp_path = ""
            try:
                fd, tmp_path = tempfile.mkstemp(prefix=".tsf-ff-up-", suffix=matched_ext, dir=up_dir)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                except Exception:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    raise
            except OSError as exc:
                if tmp_path:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                self._json({"ok": False, "msg": "保存上传文件失败：%s" % exc}, 500)
                return
            ok, msg, snap, code = ffmpeg_upgrade_start(archive_path=tmp_path, filename=clean_fn)
            if not ok and tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            snap["ok"] = ok
            snap["msg"] = msg
            self._json(snap, code)
        elif path == "/api/system/adb":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "msg": "请求体过大"}, 413)
                return
            if not isinstance(body, dict) or "enabled" not in body:
                self._json({"ok": False, "msg": "缺少 enabled 参数"}, 400)
                return
            ok, msg, st, code = usb_adb_set(bool(body.get("enabled")))
            st["ok"] = ok
            st["msg"] = msg
            self._json(st, code)
        elif path == "/api/upload/usb":
            fn, data, fields = self._read_upload()
            if fn == "TOOBIG":
                self._json({"ok": False, "msg": "文件超过 100MB 上限"}, 400)
                return
            fn = safe_name(fn)
            if not fn or not data:
                self._json({"ok": False, "msg": "无效的文件"}, 400)
                return
            if not usb_attached or not os.path.ismount(MNT):
                self._json({"ok": False, "msg": "车机U盘未连接, 请先点「连接车机U盘」"}, 400)
                return
            dest = usb_real(fields.get("path"))
            if dest is None or not os.path.isdir(dest):
                self._json({"ok": False, "msg": "目标目录不存在"}, 400)
                return
            with open(os.path.join(dest, fn), "wb") as f:
                f.write(data)
            subprocess.run(["sync"], capture_output=True)
            rel = os.path.relpath(dest, MNT).replace("\\", "/")
            self._json({"ok": True, "msg": f"已上传到 U盘/{'' if rel == '.' else rel + '/' }{fn} ({len(data)//1024} KB)"})
        elif path == "/api/upload/file":
            if not _storage_mount_ready():
                self._json({"ok": False, "msg": "未检测到已就绪的 TF 存储卡，请先在「设置 → 存储分配」挂载或格式化 TF 卡"}, 409)
                return
            fn, data, fields = self._read_upload()
            if fn == "TOOBIG":
                self._json({"ok": False, "msg": "文件超过 100MB 上限"}, 400)
                return
            fn = safe_name(fn)
            if not fn or not data:
                self._json({"ok": False, "msg": "无效的文件"}, 400)
                return
            req_path = (fields.get("path") or "").strip()
            dest_dir = safe_archive_dir(req_path)
            if req_path and not dest_dir:
                self._json({"ok": False, "msg": "目标路径无效 (必须在 /archive 内)"}, 400)
                return
            if not dest_dir:
                dest_dir = FILES_DIR
            try:
                archive_upload(dest_dir, fn, data)
            except (OSError, ValueError) as exc:
                self._json(dict(ok=False, msg=str(exc) if isinstance(exc, ValueError) else '上传失败'), 409)
                return
            self._json({"ok": True, "msg": f"已上传到 {dest_dir}/{fn} ({len(data)//1024} KB)"})
        elif path == "/api/skin/activate":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "msg": "请求体过大 (上限 1MB)"}, 413)
                return
            name = safe_name(body.get("name") if isinstance(body, dict) else None)
            if name and os.path.isfile(os.path.join(SKIN_DIR, name)):
                with open(os.path.join(SKIN_DIR, "active.json"), "w") as f:
                    json.dump({"skin": name}, f)
                self._json({"ok": True})
            else:
                self._json({"ok": False, "msg": "皮肤不存在"}, 404)
        elif path == "/api/audio/setlockchime":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "msg": "请求体过大 (上限 1MB)"}, 413)
                return
            name = safe_name(body.get("name") if isinstance(body, dict) else None)
            src = os.path.join(AUDIO_Q, name) if name else ""
            if name and os.path.isfile(src):
                with open(src, "rb") as f:
                    data = f.read()
                if not name.lower().endswith(".wav"):
                    self._json({"ok": False, "msg": "锁车音必须是 WAV (mp3 只能当喇叭音效)"})
                    return
                with open(os.path.join(AUDIO_Q, "LockChime.wav"), "wb") as f:
                    f.write(data)
                self._json({"ok": True})
            else:
                self._json({"ok": False, "msg": "文件不存在"}, 404)
        else:
            self._send(404, b"not found")

    def do_DELETE(self):
        if not self._gate():
            return
        path = urllib.parse.unquote(self.path)
        if path.startswith("/api/skin/"):
            name = safe_name(path[len("/api/skin/"):])
            fp = os.path.join(SKIN_DIR, name) if name else ""
            if name and os.path.isfile(fp):
                os.remove(fp)
                if active_skin() == name:
                    os.remove(os.path.join(SKIN_DIR, "active.json"))
                self._json({"ok": True})
            else:
                self._json({"ok": False, "msg": "not found"}, 404)
        elif path.startswith("/api/audio/"):
            name = safe_name(path[len("/api/audio/"):].split("?")[0])
            done = "done=1" in self.path
            base = AUDIO_DONE if done else AUDIO_Q
            fp = os.path.join(base, name) if name else ""
            if name and os.path.isfile(fp) and name != "LockChime.wav":
                os.remove(fp)
                self._json({"ok": True})
            else:
                self._json({"ok": False, "msg": "not found"}, 404)
        elif path.startswith("/api/usb"):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            fp = usb_real(q.get("path", [""])[0])
            if not fp or not os.path.isfile(fp) or fp == MNT:
                self._json({"ok": False, "msg": "not found"}, 404)
                return
            os.remove(fp)
            subprocess.run(["sync"], capture_output=True)
            self._json({"ok": True})
        elif path.startswith("/api/file"):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            fp = safe_archive_path(q.get("path", [""])[0])
            if fp:
                try:
                    archive_delete_file(fp)
                except (OSError, ValueError) as exc:
                    self._json(dict(ok=False, msg=str(exc) if isinstance(exc, ValueError) else '删除失败'), 409)
                    return
                self._json({"ok": True})
            else:
                self._json({"ok": False, "msg": "not found"}, 404)
        else:
            self._send(404, b"not found")


class BoundedServer(ThreadingHTTPServer):
    """限并发的线程式服务: 设备只有 1.4G 内存, 无限开线程会被慢连接拖垮。
    启用 HTTP/1.1 Keep-Alive 时通过 keep_alive_soft_limit 自适应降级为短连接, 避免多标签页空闲连接占满槽位。"""
    daemon_threads = True
    max_workers = 64
    keep_alive_soft_limit = 36
    # TCP accept 队列。socketserver 默认只有 5 —— 手机打开播放页会瞬间连上来
    # 4 路视频 + 封面 + 接口, 超过 5 的连接会被内核直接丢掉, 客户端要等 1s/2s/4s 重传,
    # 表现就是「有时秒开, 有时卡两三秒才出画面」。放宽到 128 让内核替我们排队。
    request_queue_size = 128

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _BOUND_PORT[0] = self.server_address[1]
        self._slots = threading.BoundedSemaphore(self.max_workers)
        self._active_lock = threading.Lock()
        self._active_workers = 0

    def keep_alive_allowed(self):
        return self._active_workers < self.keep_alive_soft_limit

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            try:
                request.close()
            except OSError:
                pass
            return
        with self._active_lock:
            self._active_workers += 1
        try:
            super().process_request(request, client_address)
        except Exception:
            with self._active_lock:
                self._active_workers = max(0, self._active_workers - 1)
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._active_lock:
                self._active_workers = max(0, self._active_workers - 1)
            self._slots.release()



# === SentryPod Go One-Hop Migration Bridge (v27.0.1) ===
import hashlib as _gb_hashlib
import io as _gb_io
import json as _gb_json
import os as _gb_os
import re as _gb_re
import shutil as _gb_shutil
import subprocess as _gb_subprocess
import tarfile as _gb_tarfile
import tempfile as _gb_tempfile
import threading as _gb_threading
import time as _gb_time
import urllib.request as _gb_urlreq

GO_BRIDGE_VERSION = "27.0.1"
GO_BRIDGE_RUN_SHA256 = "92b47b554c4e757b730661b44836dea0f522e75871c97f22e920a2d5df0bc7f9"


def _go_bridge_atomic_write(dest, data, mode=0o644):
    parent = _gb_os.path.dirname(dest) or "."
    _gb_os.makedirs(parent, exist_ok=True)
    tmp = _gb_os.path.join(parent, ".go-mig.%d.%d.tmp" % (_gb_os.getpid(), _gb_threading.get_ident()))
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        try:
            _gb_os.fsync(f.fileno())
        except OSError:
            pass
    try:
        _gb_os.chmod(tmp, mode)
    except OSError:
        pass
    _gb_os.replace(tmp, dest)


def _go_bridge_run_urls():
    custom = _gb_os.environ.get("TSF_GO_MIGRATE_RUN_URLS", "") or _gb_os.environ.get("TSF_OTA_RUN_URLS", "")
    fname = "sentrypod-%s.run" % GO_BRIDGE_VERSION
    urls = []
    if custom.strip():
        for raw in custom.split(","):
            u = raw.strip()
            if not u:
                continue
            if "{version}" in u:
                u = u.replace("{version}", GO_BRIDGE_VERSION)
            elif not u.endswith(".run"):
                u = u.rstrip("/") + "/" + fname
            if u not in urls:
                urls.append(u)
    if urls:
        return urls
    gh_rel = "https://github.com/%s/releases/download/v%s/%s" % (OTA_REPO, GO_BRIDGE_VERSION, fname)
    for prefix in ("https://ghfast.top/", "https://ghproxy.net/", "https://gh-proxy.org/", "https://gh-proxy.com/", ""):
        urls.append(prefix + gh_rel)
    return urls


def _go_bridge_fetch_run(urls, timeout=45):
    want = GO_BRIDGE_RUN_SHA256.lower()
    lock = _gb_threading.Lock()
    winner = [None]
    done = [0]

    def _worker(u):
        try:
            req = _gb_urlreq.Request(u, headers={"User-Agent": "SentryPod-Bridge/%s" % GO_BRIDGE_VERSION})
            with _gb_urlreq.urlopen(req, timeout=timeout) as resp:
                buf = bytearray()
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > (24 << 20):
                        return
                data = bytes(buf)
            if len(data) >= 100000 and _gb_hashlib.sha256(data).hexdigest().lower() == want:
                with lock:
                    if winner[0] is None:
                        winner[0] = (data, u)
        except Exception:
            pass
        finally:
            with lock:
                done[0] += 1

    for u in urls:
        _gb_threading.Thread(target=_worker, args=(u,), daemon=True).start()
    deadline = _gb_time.time() + timeout + 1.0
    while _gb_time.time() < deadline:
        with lock:
            if winner[0] is not None or done[0] >= len(urls):
                return winner[0]
        _gb_time.sleep(0.1)
    with lock:
        return winner[0]


def _go_bridge_extract_run(raw_bytes):
    marker = b"__TSF_PAYLOAD_BELOW__"
    idx = raw_bytes[:32768].find(marker)
    if idx < 0:
        raise ValueError("missing payload marker")
    nl = raw_bytes.find(b"\n", idx)
    if nl < 0 or nl + 1 >= len(raw_bytes):
        raise ValueError("truncated payload header")
    header = raw_bytes[:nl + 1]
    payload = raw_bytes[nl + 1:]
    m = _gb_re.search(rb'PAYLOAD_SHA256="([0-9a-fA-F]{64})"', header)
    if m and _gb_hashlib.sha256(payload).hexdigest().lower() != m.group(1).decode("ascii").lower():
        raise ValueError("payload sha256 mismatch")
    files = {}
    total = 0
    with _gb_tarfile.open(fileobj=_gb_io.BytesIO(payload), mode="r:gz") as tf:
        members = tf.getmembers()
        if len(members) > 200:
            raise ValueError("too many files in run archive")
        for mem in members:
            if not mem.isfile():
                continue
            rel = (mem.name or "").replace("\\", "/").strip()
            while rel.startswith("./"):
                rel = rel[2:]
            rel = rel.lstrip("/")
            parts = [p for p in rel.split("/") if p]
            if not parts or any(p in (".", "..") for p in parts):
                raise ValueError("unsafe path in run archive: %s" % mem.name)
            rel = "/".join(parts)
            if mem.size < 0 or mem.size > (24 << 20):
                raise ValueError("file too large: %s" % rel)
            total += mem.size
            if total > (32 << 20):
                raise ValueError("archive uncompressed size exceeded")
            fp = tf.extractfile(mem)
            if fp is not None:
                files[rel] = fp.read()
    return files


def _go_bridge_verify_usign(raw_man, sig_data):
    if _gb_os.environ.get("TSF_GO_MIGRATE_SKIP_USIGN") == "1":
        return True
    usign_bin = _gb_shutil.which("usign")
    if not usign_bin:
        return True  # Already pinned by Ed25519-signed GO_BRIDGE_RUN_SHA256
    td = _gb_tempfile.mkdtemp(prefix="tsf-usign-")
    try:
        mp = _gb_os.path.join(td, "version.json")
        sp = _gb_os.path.join(td, "version.json.sig")
        pp = _gb_os.path.join(td, "ota.pub")
        with open(mp, "wb") as f:
            f.write(raw_man)
        with open(sp, "wb") as f:
            f.write(sig_data)
        with open(pp, "w", encoding="utf-8") as f:
            f.write(OTA_USIGN_PUBKEY)
        r = _gb_subprocess.run([usign_bin, "-V", "-m", mp, "-p", pp, "-x", sp], capture_output=True, timeout=10)
        if r.returncode != 0:
            raise ValueError("usign verification failed")
        return True
    finally:
        _gb_shutil.rmtree(td, ignore_errors=True)


def _go_migrate_once():
    root = _gb_os.environ.get("TSF_GO_MIGRATE_ROOT", "").strip() or "/"
    is_real_root = (root == "/")
    tsf_rel = _gb_os.environ.get("TSF_DIR", "/opt/tesla-sentry").lstrip("/")
    tsf_dir = _gb_os.path.join(root, tsf_rel)
    init_dir = _gb_os.path.join(root, "etc", "init.d")
    go_bin_dst = _gb_os.path.join(tsf_dir, "sentrypod")
    viewer_init = _gb_os.path.join(init_dir, "tesla-viewer")
    live_init = _gb_os.path.join(init_dir, "tesla-live")

    if _gb_os.path.isfile(go_bin_dst) and _gb_os.path.isfile(viewer_init):
        try:
            if "sentrypod" in open(viewer_init, encoding="utf-8", errors="ignore").read():
                if _gb_os.environ.get("TSF_GO_MIGRATE_SKIP_EXEC") != "1":
                    chk = _gb_subprocess.run([go_bin_dst, "--ota-check"], capture_output=True, text=True, timeout=15)
                    if chk.returncode == 0 and GO_BRIDGE_VERSION in (chk.stdout or ""):
                        return True
        except Exception:
            pass

    lock_fd = None
    if _gb_os.name == "posix" and is_real_root:
        try:
            import fcntl as _fcntl
            lock_fd = open("/tmp/tsf-go-migrate.lock", "w")
            _fcntl.flock(lock_fd.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        except Exception:
            if lock_fd:
                try:
                    lock_fd.close()
                except Exception:
                    pass
            return False

    stage_dir = None
    try:
        hit = _go_bridge_fetch_run(_go_bridge_run_urls(), timeout=45)
        if not hit:
            print("[go-bridge] failed to download sentrypod-%s.run, will retry" % GO_BRIDGE_VERSION)
            return False
        run_bytes, matched_url = hit
        files = _go_bridge_extract_run(run_bytes)
        raw_man = files.get("version.json") or b""
        sig_data = files.get("version.json.sig") or b""
        if not raw_man or not sig_data:
            raise ValueError("missing embedded version.json/sig")
        _go_bridge_verify_usign(raw_man, sig_data)
        man = _gb_json.loads(raw_man.decode("utf-8"))
        if str(man.get("version") or "").strip() != GO_BRIDGE_VERSION:
            raise ValueError("embedded version mismatch")
        sha_map = man.get("files_sha256") or {}
        for rel, exp in sha_map.items():
            raw = files.get(rel)
            if raw is None or _gb_hashlib.sha256(raw).hexdigest().lower() != str(exp).lower():
                raise ValueError("embedded sha256 mismatch: %s" % rel)
        go_bin = files.get("sentrypod") or b""
        if len(go_bin) < (1 << 20) or not go_bin.startswith(b"\x7fELF"):
            raise ValueError("invalid Go ELF binary in run bundle")

        _gb_os.makedirs(tsf_dir, exist_ok=True)
        stage_dir = _gb_tempfile.mkdtemp(prefix=".go-migrate.", dir=tsf_dir)
        stage_bin = _gb_os.path.join(stage_dir, "sentrypod")
        with open(stage_bin, "wb") as f:
            f.write(go_bin)
        try:
            _gb_os.chmod(stage_bin, 0o755)
        except OSError:
            pass
        if _gb_os.environ.get("TSF_GO_MIGRATE_SKIP_EXEC") != "1":
            r = _gb_subprocess.run([stage_bin, "--ota-check"], capture_output=True, text=True, timeout=30)
            if r.returncode != 0 or "ok" not in (r.stdout or "").lower():
                raise ValueError("Go binary --ota-check failed: %s" % ((r.stdout or "") + (r.stderr or ""))[:160])

        vpu_eligible = (_gb_os.environ.get("TSF_OTA_FORCE_VPU") == "1") or (is_real_root and _ota_vpu_platform_eligible())
        vpu_updated = False
        for rel, data in files.items():
            if rel in ("storage_allocation.py", "exfat_volume.py"):
                _go_bridge_atomic_write(_gb_os.path.join(tsf_dir, rel), data, 0o644)
            elif rel.startswith("static/") and rel.count("/") == 1:
                _go_bridge_atomic_write(_gb_os.path.join(tsf_dir, rel), data, 0o644)
            elif rel.startswith("scripts/") and rel.count("/") == 1:
                name = rel.split("/", 1)[1]
                _go_bridge_atomic_write(_gb_os.path.join(tsf_dir, name), data, 0o755)
            elif vpu_eligible and rel.startswith("vpu-runtime/") and data[:4] == b"\x7fELF":
                sub = rel[len("vpu-runtime/"):]
                mode = 0o755 if sub.startswith("bin/") else 0o644
                _go_bridge_atomic_write(_gb_os.path.join(tsf_dir, "vpu", sub), data, mode)
                vpu_updated = True

        _go_bridge_atomic_write(go_bin_dst, go_bin, 0o755)

        for svc_name in ("tesla-viewer", "tesla-live"):
            init_bytes = files.get("openwrt/init.d/" + svc_name)
            if init_bytes:
                _go_bridge_atomic_write(_gb_os.path.join(init_dir, svc_name), init_bytes.replace(b"\r\n", b"\n"), 0o755)

        try:
            st = _gb_json.dumps({
                "applied": GO_BRIDGE_VERSION,
                "prev": "26.6.8",
                "at": int(_gb_time.time()),
                "signed": True,
                "sha256": True,
                "source": "py-to-go-bridge",
            }).encode("utf-8")
            _go_bridge_atomic_write(_gb_os.path.join(tsf_dir, ".ota-state.json"), st, 0o644)
        except OSError:
            pass

        print("[go-bridge] migrated to Go v%s from %s" % (GO_BRIDGE_VERSION, matched_url))
        if is_real_root:
            if vpu_updated and vpu_codec is not None:
                try:
                    vpu_codec.ensure_vpu_ready(force=True)
                except Exception:
                    pass
            if _gb_os.path.isfile(live_init):
                try:
                    _gb_subprocess.run([live_init, "restart"], capture_output=True, timeout=15)
                except Exception:
                    pass
            if _gb_os.path.isfile(viewer_init):
                try:
                    _gb_subprocess.Popen([viewer_init, "restart"], stdout=_gb_subprocess.DEVNULL,
                                         stderr=_gb_subprocess.DEVNULL, start_new_session=True)
                except Exception:
                    pass
        return True
    except Exception as ex:
        print("[go-bridge] migration error: %s" % ex)
        return False
    finally:
        if stage_dir and _gb_os.path.isdir(stage_dir):
            _gb_shutil.rmtree(stage_dir, ignore_errors=True)
        if lock_fd:
            try:
                lock_fd.close()
            except Exception:
                pass


def _go_migration_boot_loop():
    forced = _gb_os.environ.get("TSF_GO_MIGRATE_FORCE") == "1"
    if not forced:
        if _gb_os.name != "posix":
            return
        try:
            if _gb_os.uname().machine not in ("aarch64", "arm64"):
                return
        except AttributeError:
            return
        if not _gb_os.path.isfile("/etc/rc.common"):
            return
    for delay in (2, 15, 60, 180, 600, 1800):
        _gb_time.sleep(delay)
        if _go_migrate_once():
            return

if __name__ == "__main__":
    # OTA 自检: 只验证模块能完整加载 (常量/函数定义无误), 不启动服务、不碰硬件
    if "--ota-check" in sys.argv:
        print("ok %s" % APP_VERSION)
        sys.exit(0)
    if AUTH_CONF_ERR:
        print("FATAL: %s" % AUTH_CONF_ERR)
        print("为避免无认证暴露, 服务不启动。修复 %s 后重启 (或重跑 install.sh 重新生成密码)。" % AUTH_FILE)
        sys.exit(2)
    ensure_dirs()
    # 降低自身被 OOM 杀掉的概率 (合成任务会自己调高优先级先死)
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("-300")
    except OSError:
        pass
    # 先绑定端口: 若已有实例在跑, 重复实例会在这里直接退出,
    # 不会执行下面的"启动自愈"而误拆别人正在管理的挂载点
    try:
        srv = BoundedServer(("0.0.0.0", PORT), Handler)
    except OSError:
        print("port %d in use, another instance running? exit." % PORT)
        sys.exit(0)
    print(f"Sentry viewer on 0.0.0.0:{PORT}")
    print("auth: %s (%s)" % ("ON, user=" + AUTH_USER if AUTH_ON else "OFF - 公网可直接访问!", AUTH_FILE))
    if diag_logger is not None:
        diag_logger.install_excepthooks(_SELF)
        try:
            diag_logger.restore_recording_if_active(_SELF)
        except Exception as ex:
            print("diag restore skip:", ex)
    diag_log("INFO", "boot", "viewer_start", version=APP_VERSION, port=PORT, storage_mode=STORAGE_MODE or "card", auth=AUTH_ON)
    # 启动自愈: 仅在 TF 存储卡与虚拟镜像已就绪时检查, 避免无卡待机态误触 UDC 或循环设备。
    if storage_card_ready():
        # 若上次退出时镜像仍处于管理挂载状态或扩容中途断电残留 .resize-*，先在排他锁下安全自愈。
        # 短暂重试拿锁, 避免与正在进行的归档/同步互相拆台; 拿不到就完全不碰 U 盘。
        for _ in range(6):
            if _acquire_usb_flock():
                break
            time.sleep(0.4)
        if _usb_flock_fd is not None:
            try:
                was_mounted = os.path.ismount(MNT)
                if was_mounted:
                    subprocess.run(["umount", MNT], capture_output=True)
                    subprocess.run([LOSETUP, "-d", LOOPDEV], capture_output=True)
                recovered = False
                if storage_resize.pending_recovery(IMG):
                    rec = storage_resize.recover_interrupted_resize(IMG, GADGET_DIR, _udc())
                    print("startup resize recovery:", rec)
                    recovered = bool(rec.get("recovered"))
                if was_mounted and not recovered:
                    _gadget_rebind(True)
            except OSError as ex:
                print("startup self-heal skipped: %s" % ex)
            finally:
                _release_usb_flock()
        else:
            print("startup self-heal skipped: usb lock held by another process")
    else:
        print("storage card not ready: running in internal-only standby mode")
    def _vpu_boot_init():
        try:
            for delay in (0, 15, 60):
                if delay:
                    time.sleep(delay)
                if _vpu_boot_init_once():
                    return
        except Exception as ex:
            print("vpu boot init skip:", ex)

    def _hls_boot_init():
        try:
            for delay in (0, 15, 60):
                if delay:
                    time.sleep(delay)
                py_ok = _ota_py_sidecars_present() or _ota_ensure_py_sidecars()
                hls_ok = _ota_hls_js_present() or _ota_ensure_hls_js()
                web_ok = _ota_web_assets_present() or _ota_ensure_web_assets()
                if py_ok and hls_ok and web_ok:
                    return
        except Exception as ex:
            print("web asset boot init skip:", ex)

    def _net_boot_init():
        try:
            for delay in (0, 20):
                if delay:
                    time.sleep(delay)
                _apply_network_tuning()
        except Exception as ex:
            print("net boot tune skip:", ex)

    if _preview_using_ram():
        _ensure_preview_cache_dir()
        _start_legacy_preview_purge(initial_delay=8.0)
    threading.Thread(target=_net_boot_init, daemon=True).start()
    threading.Thread(target=_vpu_boot_init, daemon=True).start()
    threading.Thread(target=_hls_boot_init, daemon=True).start()
    threading.Thread(target=disk_guard, daemon=True).start()
    threading.Thread(target=health_logger, daemon=True).start()
    threading.Thread(target=notify_loop, daemon=True).start()
    threading.Thread(target=auto_update_loop, daemon=True).start()
    threading.Thread(target=prewarm_loop, daemon=True).start()
    threading.Thread(target=listen_live_ready, daemon=True).start()
    threading.Thread(target=_go_migration_boot_loop, daemon=True).start()
    srv.serve_forever()
