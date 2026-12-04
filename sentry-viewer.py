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
APP_VERSION = "26.4.1"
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
OTA_SOURCES = [s.strip().rstrip("/") for s in os.environ.get("TSF_OTA_SOURCES", _OTA_DEFAULT).split(",") if s.strip()]
OTA_BACKUP = os.environ.get("TSF_OTA_BACKUP", "/opt/tesla-sentry/sentry-viewer.bak.py")
OTA_STATE = os.environ.get("TSF_OTA_STATE", "/opt/tesla-sentry/ota-state.json")
OTA_SRC_PREF = os.path.join(os.path.dirname(OTA_STATE) or ".", "ota-src.json")  # 记住上次最快的源
OTA_HISTORY_LIMIT = 8  # 更新页默认展示的近期版本条数上限
# 远端 version.json 尚无 history 字段（或离线检查失败）时的兜底近期历史
_LOCAL_OTA_HISTORY = (
    {
        "version": "26.4.1",
        "date": "2026-12-04",
        "notes": [
            "修复待机期间通知状态反复写入机身存储的问题，并恢复同步状态的实时显示",
            "修复未锁定哨兵录像的飞书视频推送与手动分享异常，以及单摄与四路切换后的播放控制问题",
            "修复存储卡格式化、慢速插卡自动补挂与旧版迁移异常，并增强异常断电自愈、锁定上限保护及在线升级校验回滚",
        ],
    },
    {
        "version": "26.4.0",
        "date": "2026-12-04",
        "notes": [
            "全部分类录像（含最近 1 小时、哨兵、手动保存、行车记录）统一支持锁定保护与列表锁定标记，取消锁定后不自动删除",
            "存储分配简化为「车机 U 盘」与「归档区」两部分，移除多余归档开关，支持一键占满归档区并展示已锁定占用",
            "优化手机端存储分配页面布局与触控体验，修复底部操作栏超框/留白过高、切容量跳动及窄段标签截断问题",
        ],
    },
    {
        "version": "26.3.2",
        "date": "2026-12-03",
        "notes": [
            "修复从 480P 等画质反复跳转后切回原画偶发长时间缓冲或卡住的问题，改善桌面端与 iPhone 原画衔接稳定性",
            "首次安装及安装向导未自定义密码时，默认登录密码统一设为 admin（建议登录后修改）",
        ],
    },
    {
        "version": "26.3.1",
        "date": "2026-12-03",
        "notes": [
            "设置页「视频编解码」细分为性能最强 / 均衡推荐 / 温度最低 / 纯软解四档，默认均衡模式兼顾流畅起播与更低发热",
            "显著减少在线回看对 TF 存储卡的反复擦写并自动清理旧临时文件，延长卡寿命并释放可用空间",
            "进一步加快点开录像、切换画质与跨段跳转的起播响应，回看更跟手",
        ],
    },
    {
        "version": "26.3.0",
        "date": "2026-12-03",
        "notes": [
            "大幅提升在线回看、拖动进度条与切换响应速度，长时间观看机身发热显著降低",
            "优化原画打开与切换视角体验，远程及局域网访问更跟手",
            "修复 iPhone 原画加载慢、点跳进度条等待久及画面反复跳动的问题",
        ],
    },
    {
        "version": "26.2.1",
        "date": "2026-12-02",
        "notes": [
            "增强外置 TF 卡异常重启后的自动补挂与虚拟 U 盘恢复能力，避免行车途中长时间缺录",
            "修复行车保留配额设为 0 仍归档及软解多路起播轮转边界问题",
        ],
    },
    {
        "version": "26.2.0",
        "date": "2026-12-02",
        "notes": [
            "全面升级在线回看与流式播放，单路/四路起播、拖动跳转与跨分钟衔接更流畅、不闪黑",
            "修复四路硬解回看与导出画面不同步，解决傍晚/地库等场景下前后左右镜头错位",
            "修复四画面 720P 跳转卡顿、原画等待慢及夜间录像偶发卡死问题",
            "大幅提升主页刷新与录像列表加载速度，更新页支持查看最近多次版本记录",
            "修复 iOS 添加到主屏幕图标显示异常",
        ],
    },
    {
        "version": "26.1.1",
        "date": "2026-12-01",
        "notes": ["细节调整"],
    },
    {
        "version": "26.1.0",
        "date": "2026-12-01",
        "notes": [
            "F50 硬件加速视频编解码（默认硬解 H.265），回看、四路全览与导出更流畅、发热更低",
            "全新可视化滑块分配存储空间，支持 0.1 GB 精细调节并取消外置卡多余预留限制",
            "车机 U 盘调整容量自动识别车机写入状态，空闲时自动切换不影响录像",
            "支持 F50 256G 存储版机身存储、双存储分工，以及无卡访问和网页管理 TF 卡",
            "在线升级同步维护硬件加速组件，并提升播放与导出稳定性",
        ],
    },
    {
        "version": "26.0.55",
        "date": "2026-11-30",
        "notes": ["优化开机 USB 启动流程，插车机一次出盘，减少反复断连重连"],
    },
    {
        "version": "26.0.54",
        "date": "2026-11-29",
        "notes": ["优化哨兵回看起播流畅度与磁盘空间管理稳定性"],
    },
)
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


def _vtuple(v):
    out = []
    for x in re.split(r"[.\-+]", str(v)):
        out.append(int(x) if x.isdigit() else 0)
    return tuple(out) or (0,)


def _api_manifest(timeout=5):
    """GitHub API 实时读 version.json (返回 base64 内容), 不受 raw/镜像 CDN 缓存影响。
    国内不可达时静默失败, 由调用方退回原有的多源竞速结果。"""
    try:
        url = "https://api.github.com/repos/%s/contents/version.json?ref=main" % OTA_REPO
        req = urllib.request.Request(url, headers={
            "User-Agent": "tsf-ota/" + APP_VERSION,
            "Accept": "application/vnd.github+json",
            "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            outer = json.loads(r.read(256 << 10).decode("utf-8", "replace"))
        raw = base64.b64decode(outer["content"])
        j = json.loads(raw.decode("utf-8", "replace"))
        if isinstance(j, dict):
            j["_raw"] = raw
        return j
    except Exception:
        return None


def ota_latest(force=False):
    """读仓库 version.json (含版本号/日期/更新说明), 并发竞速多个源, 结果缓存 10 分钟"""
    now = time.time()
    if not force and _OTA_CACHE["data"] and now - _OTA_CACHE["t"] < 600:
        return _OTA_CACHE["data"]

    def ok(raw):
        try:
            j = json.loads(raw.decode("utf-8", "replace"))
            return bool(str(j.get("version") or "").strip())
        except Exception:
            return False

    # raw / ghfast / jsDelivr 的 CDN 会缓存旧清单数分钟, 导致「更新」页显示过期的
    # 版本号与更新说明。并行再问一次 GitHub API (实时, 无 CDN 缓存), 拿到就优先用。
    fresh = []

    def api_worker():
        j = _api_manifest()
        if j and str(j.get("version") or "").strip():
            fresh.append(j)

    apith = threading.Thread(target=api_worker, daemon=True)
    apith.start()

    raced = None
    base = None
    err = ""
    try:
        res = _race_get("/version.json?ts=%d" % int(now), timeout=6, limit=256 << 10,
                        validate=ok, collect=True, grace=1.5)
    except RuntimeError as ex:
        res, err = [], str(ex)
    parsed = []
    for b, r in res:
        try:
            jj = json.loads(r.decode("utf-8", "replace"))
        except Exception:
            continue
        if isinstance(jj, dict) and str(jj.get("version") or "").strip():
            jj["_raw"] = r
            parsed.append((b, jj))
    if parsed:
        # 镜像 CDN 会缓存旧清单 (实测 ghfast.top 拿到过 2.8.10 而仓库已是 2.8.13),
        # 所以不取"第一个成功的", 而是取版本号最大的那个; 同版本时 _race_get 已按源优先级排好
        best = 0
        for i in range(1, len(parsed)):
            if _vtuple(parsed[i][1].get("version")) > _vtuple(parsed[best][1].get("version")):
                best = i
        base, raced = parsed[best]
    else:
        # 一个源都没给出可用清单: 走 GitHub API 兜底, 再不行就把各源的失败原因报上去
        j2 = _api_manifest(timeout=6)
        if j2 and str(j2.get("version") or "").strip():
            raced, base = j2, "https://api.github.com"
        else:
            raise RuntimeError(err or "下载源返回的清单无法解析")
    # jsDelivr 等镜像的 @main 缓存可能停留在很旧的版本: 比本机还旧就多等一会儿实时源
    stale = _vtuple(raced.get("version")) < _vtuple(APP_VERSION)
    if not fresh and apith.is_alive():
        apith.join(timeout=2.5 if stale else 1.2)
    if not fresh and stale:
        j2 = _api_manifest(timeout=3)
        if j2 and str(j2.get("version") or "").strip():
            fresh.append(j2)
    if fresh:
        j, base = fresh[0], "https://api.github.com"
    else:
        j = raced
    j["_base"] = base
    _OTA_CACHE.update({"t": now, "data": j})
    return j


def _normalize_ota_notes(raw):
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def _build_ota_history(manifest, current_ver=None, limit=OTA_HISTORY_LIMIT):
    """构建最近多个版本的更新记录（新版本在前），便于跨版本升级时一次看清累计变化。
    远端 version.json 提供 history 时以远端为准；旧清单或离线时使用内置近期历史兜底。"""
    cur_t = _vtuple(current_ver or APP_VERSION)
    latest = str((manifest or {}).get("version") or "").strip()
    latest_date = str((manifest or {}).get("date") or "").strip()
    latest_notes = _normalize_ota_notes((manifest or {}).get("notes"))

    by_ver = {}
    raw_hist = (manifest or {}).get("history")
    has_remote_hist = False
    if isinstance(raw_hist, list):
        for item in raw_hist:
            if not isinstance(item, dict):
                continue
            ver = str(item.get("version") or "").strip()
            if not ver or ver in by_ver:
                continue
            has_remote_hist = True
            by_ver[ver] = {
                "version": ver,
                "date": str(item.get("date") or "").strip(),
                "notes": _normalize_ota_notes(item.get("notes")),
            }

    if latest:
        if latest not in by_ver:
            by_ver[latest] = {
                "version": latest,
                "date": latest_date,
                "notes": latest_notes,
            }
        else:
            if not by_ver[latest]["date"] and latest_date:
                by_ver[latest]["date"] = latest_date
            if not by_ver[latest]["notes"] and latest_notes:
                by_ver[latest]["notes"] = latest_notes

    if not has_remote_hist:
        latest_t = _vtuple(latest) if latest else None
        for item in _LOCAL_OTA_HISTORY:
            ver = item["version"]
            if ver in by_ver:
                continue
            if latest_t is not None and _vtuple(ver) > latest_t:
                continue
            if latest_t is None and _vtuple(ver) > cur_t:
                continue
            by_ver[ver] = {
                "version": ver,
                "date": item["date"],
                "notes": list(item["notes"]),
            }

    ordered = sorted(by_ver.values(), key=lambda x: _vtuple(x["version"]), reverse=True)
    newer_cnt = sum(1 for x in ordered if _vtuple(x["version"]) > cur_t)
    cap = min(max(limit, newer_cnt + 1), 12)
    out = []
    for item in ordered[:cap]:
        vt = _vtuple(item["version"])
        out.append({
            "version": item["version"],
            "date": item["date"],
            "notes": item["notes"],
            "is_new": vt > cur_t,
            "is_current": vt == cur_t,
        })
    return out


def ota_check(force=False):
    cur = APP_VERSION
    out = {"ok": True, "current": cur, "latest": "", "date": "", "notes": [], "history": [],
           "has_update": False, "source": "", "error": "",
           "rollback_ready": os.path.isfile(OTA_BACKUP),
           "auto": load_settings().get("auto_update", True),
           "auto_checked": AUTO_UPD["last_check"], "auto_msg": AUTO_UPD["last_result"]}
    try:
        j = ota_latest(force)
    except Exception as ex:
        out["error"] = str(ex)
        out["history"] = _build_ota_history({}, cur)
        return out
    latest = str(j.get("version"))
    notes = _normalize_ota_notes(j.get("notes"))
    out.update({"latest": latest, "date": j.get("date") or "", "notes": notes,
                "history": _build_ota_history(j, cur),
                "has_update": _vtuple(latest) > _vtuple(cur),
                "source": urllib.parse.urlsplit(j["_base"]).netloc})
    return out


def _self_paths():
    """需要一起覆盖的程序文件 (只认正式安装位置; 临时副本只改它自己)"""
    here = os.path.realpath(__file__)
    known = ("/opt/tesla-sentry/sentry-viewer.py", "/root/sentry-viewer.py")
    paths = [here]
    if here not in known:
        return paths
    for p in known:
        try:
            rp = os.path.realpath(p)
        except OSError:
            continue
        if os.path.isfile(rp) and rp not in paths:
            paths.append(rp)
    return paths


def _write_each(paths, data):
    for p in paths:
        d = os.path.dirname(p) or "."
        tmp = os.path.join(d, ".ota-tmp.%d.%d.py" % (os.getpid(), threading.get_ident()))
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, p)          # 原子替换, 不会出现半个文件
        try:
            storage_allocation.sync_directory(d)
        except OSError:
            pass


_OTA_APPLY_LOCK = threading.Lock()
OTA_BACKUP_BUNDLE = os.path.join(os.path.dirname(OTA_BACKUP) or "/opt/tesla-sentry", ".ota-backup-bundle")
OTA_USIGN_PUBKEY = (
    "untrusted comment: SentryPod OTA signing key\n"
    "RWSlxrcp22W2qHddjoFItRdSEf6mGlL3gWZm9GiWYA22o4efZTS5lWqi\n"
)
OTA_USIGN_PUBKEY_FILE = os.environ.get("TSF_OTA_PUBKEY", "/etc/tesla-sentry-ota.pub")


def _ota_sha256_ok(data, expected_hex):
    if not expected_hex:
        return True
    exp = str(expected_hex).strip().lower()
    if len(exp) != 64 or any(c not in "0123456789abcdef" for c in exp):
        return False
    return hmac.compare_digest(hashlib.sha256(data).hexdigest().lower(), exp)


def _ota_usign_pubkey():
    try:
        if OTA_USIGN_PUBKEY_FILE and os.path.isfile(OTA_USIGN_PUBKEY_FILE):
            txt = open(OTA_USIGN_PUBKEY_FILE, encoding="utf-8").read()
            if txt.strip():
                return txt
    except OSError:
        pass
    return OTA_USIGN_PUBKEY


def _ota_verify_manifest_sig(manifest, base):
    """Verify version.json.sig via OpenWrt usign (Ed25519) when present or required.

    - If version.json.sig is fetched: signature MUST verify cleanly (tampered/forged manifest is always rejected).
    - If TSF_OTA_REQUIRE_SIG=1 or manifest['signed'] is True: missing signature or missing usign rejects OTA.
    - Legacy unsigned manifests (no version.json.sig and not marked signed) pass gracefully for backwards compatibility.
    """
    require_sig = (os.environ.get("TSF_OTA_REQUIRE_SIG") == "1") or bool((manifest or {}).get("signed"))
    raw = (manifest or {}).get("_raw")
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        if require_sig:
            raise RuntimeError("更新清单缺少原始字节，无法校验数字签名")
        return False
    usign_bin = shutil.which("usign")
    if not usign_bin:
        if require_sig:
            raise RuntimeError("设备缺少 usign 工具，无法校验更新清单签名")
        return False
    sig_data = None
    try:
        sig_data, _ = _ota_fetch_rel(
            "version.json.sig", base, timeout=8, limit=4096,
            validate=lambda d: len(d) >= 40 and b"untrusted comment:" in d,
        )
    except Exception:
        if require_sig:
            raise RuntimeError("未获取到更新清单签名 (version.json.sig)，已拒绝升级")
        return False
    pubkey = _ota_usign_pubkey()
    if not pubkey or not pubkey.strip():
        if require_sig:
            raise RuntimeError("缺少 OTA 验签公钥，已拒绝升级")
        return False
    with tempfile.TemporaryDirectory(prefix="tsf-usign-") as td:
        msg_p = os.path.join(td, "version.json")
        sig_p = os.path.join(td, "version.json.sig")
        pub_p = os.path.join(td, "ota.pub")
        with open(msg_p, "wb") as f:
            f.write(raw)
        with open(sig_p, "wb") as f:
            f.write(sig_data)
        with open(pub_p, "w", encoding="utf-8", newline="\n") as f:
            f.write(pubkey.rstrip("\r\n") + "\n")
        r = subprocess.run([usign_bin, "-V", "-q", "-p", pub_p, "-m", msg_p, "-x", sig_p],
                           capture_output=True, timeout=10)
        if r.returncode != 0:
            raise RuntimeError("更新清单数字签名校验失败，已拒绝安装")
    return True


def _ota_resolve_manifest_dest(rel):
    """Map a safe repo-relative path from manifest files/files_sha256 to a TSF_DIR destination path."""
    if not isinstance(rel, str):
        return None
    clean = rel.strip().lstrip("/")
    if not clean or "\\" in clean or ".." in clean.split("/"):
        return None
    if clean == "sentry-viewer.py":
        return None
    if clean.startswith("scripts/") and clean.count("/") == 1:
        name = clean.split("/", 1)[1]
        return name if name else None
    if clean.startswith("vpu-runtime/"):
        sub = clean[len("vpu-runtime/"):]
        return ("vpu/" + sub) if sub else None
    if clean.startswith("static/") and clean.count("/") == 1:
        return clean
    if "/" not in clean and clean.endswith(".py"):
        return clean
    return None


# OTA 配套脚本: (仓库相对路径, 设备文件名, 特征串, 最小字节数)
# 旧版 OTA 只替换 sentry-viewer.py, 导致改了归档/同步脚本后老设备点"更新"永远不生效。
OTA_SIDECARS = (
    ("exfat_volume.py", "exfat_volume.py", b"def detect_volume", 2000),
    ("image_media.py", "image_media.py", b"class ImageIndex", 2000),
    ("storage_allocation.py", "storage_allocation.py", b"def load_policy", 1000),
    ("storage_resize.py", "storage_resize.py", b"def resize", 1000),
    ("vpu_codec.py", "vpu_codec.py", b"def probe_vpu_status", 1000),
    ("scripts/vpu-load.sh", "vpu-load.sh", b"#!/bin/sh", 200),
    ("scripts/prepare-card.py", "prepare-card.py", b"def discover_cards", 2000),
    ("scripts/mu300-usb-boot.py", "mu300-usb-boot.py", b"def apply", 1000),
    ("scripts/tesla-gadget.sh", "tesla-gadget.sh", b"#!/bin/sh", 200),
    ("scripts/tesla-usb-start.sh", "tesla-usb-start.sh", b"#!/bin/sh", 200),
    ("scripts/tesla-sync.sh", "tesla-sync.sh", b"#!/bin/sh", 200),
    ("scripts/usb-selfheal.sh", "usb-selfheal.sh", b"#!/bin/sh", 200),
    ("scripts/tesla-img.sh", "tesla-img.sh", b"#!/bin/sh", 200),
    ("scripts/tsf-check.sh", "tsf-check.sh", b"#!/bin/sh", 200),
    ("scripts/tsf-storage.sh", "tsf-storage.sh", b"#!/bin/sh", 100),
    ("scripts/tsf-maintenance.sh", "tsf-maintenance.sh", b"#!/bin/sh", 200),
    ("tesla-live-sync.py", "tesla-live-sync.py", b"def do_sync", 2000),
    ("static/hls.light.min.js", "static/hls.light.min.js", b"Hls", 100000),
    ("static/index.html", "static/index.html", b"<!DOCTYPE html>", 10000),
    ("static/app.css", "static/app.css", b"box-sizing", 20000),
    ("static/app.js", "static/app.js", b"function mountCell", 50000),
    ("static/i18n.json", "static/i18n.json", b'"en":{', 20000),
)
OTA_SIDECAR_ALLOW_CREATE = frozenset((
    "exfat_volume.py", "image_media.py", "storage_resize.py", "vpu_codec.py", "vpu-load.sh",
    "prepare-card.py", "mu300-usb-boot.py", "tesla-usb-start.sh", "static/hls.light.min.js",
    "static/index.html", "static/app.css", "static/app.js", "static/i18n.json",
))
# F50 硬件 VPU 运行时二进制清单: (仓库相对路径, 设备 TSF_DIR 下相对路径, 最小字节数, 是否可执行)
# 仅在 F50 5.4.254 + Android chroot 平台上自动同步 (~660 KB 全部已裁剪调试符号), 非目标平台静默跳过。
OTA_VPU_FILES = (
    ("vpu-runtime/ko/sprd-ion.ko", "vpu/ko/sprd-ion.ko", 8000, False),
    ("vpu-runtime/ko/sprd-vpu-pw-domain.ko", "vpu/ko/sprd-vpu-pw-domain.ko", 8000, False),
    ("vpu-runtime/ko/vpu.ko", "vpu/ko/vpu.ko", 30000, False),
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
    """仅 F50 厂商 5.4.254 内核且具备 Android Bionic chroot 的设备需要同步 VPU 运行时二进制。"""
    if os.environ.get("TSF_OTA_FORCE_VPU") == "1":
        return True
    if os.name != "posix" or vpu_codec is None:
        return False
    try:
        kver = os.uname().release
    except (AttributeError, OSError):
        return False
    if kver != vpu_codec.EXPECTED_KERNEL:
        return False
    aroot = android_root or vpu_codec.ANDROID_ROOT
    return (
        os.path.lexists(os.path.join(aroot, "system/bin/linker64"))
        or os.path.isfile(os.path.join(aroot, "apex/com.android.runtime/bin/linker64"))
    )


def _ota_vpu_files_missing(tsf_dir=None):
    d = tsf_dir or os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isfile(os.path.join(d, "vpu-load.sh")):
        return True
    for _rel, dest_rel, minsz, _is_exec in OTA_VPU_FILES:
        p = os.path.join(d, dest_rel)
        try:
            if os.path.getsize(p) < minsz:
                return True
        except OSError:
            return True
    return False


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


def _ota_sync_vpu_runtime(base=None, sync_loader=False, force_reload=False):
    """同步 F50 硬件 VPU 编译产物 (vpu-runtime/{ko,bin,lib}) 并按需加载驱动与 chroot 运行库。

    返回 (已更新相对路径列表, 失败数)。单文件失败不阻断主流程，内容一致跳过写入。
    """
    if not _ota_vpu_platform_eligible():
        return [], 0
    d = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isdir(d):
        return [], len(OTA_VPU_FILES)
    if not _OTA_VPU_SYNC_LOCK.acquire(blocking=False):
        return [], 0
    updated, failed = [], 0
    ko_updated = False
    cur_base = base
    try:
        if sync_loader:
            ld_dest = os.path.join(d, "vpu-load.sh")
            if not os.path.isfile(ld_dest) or os.path.getsize(ld_dest) < 200:
                try:
                    data, cur_base = _ota_fetch_rel(
                        "scripts/vpu-load.sh", cur_base, timeout=12, limit=256 << 10,
                        validate=lambda b: len(b) >= 200 and b"#!/bin/sh" in b[:64],
                    )
                    tmp = ld_dest + ".ota-tmp"
                    with open(tmp, "wb") as f:
                        f.write(data)
                    try:
                        os.chmod(tmp, 0o755)
                    except OSError:
                        pass
                    os.replace(tmp, ld_dest)
                    updated.append("vpu-load.sh")
                except Exception as ex:
                    failed += 1
                    print("ota vpu-load.sh skip: %s" % ex)

        for rel, dest_rel, minsz, is_exec in OTA_VPU_FILES:
            dest = os.path.join(d, dest_rel)
            try:
                data, cur_base = _ota_fetch_rel(
                    rel, cur_base, timeout=20, limit=2 << 20,
                    validate=lambda b, m=minsz: len(b) >= m and b[:4] == b"\x7fELF",
                )
                if os.path.isfile(dest):
                    with open(dest, "rb") as f:
                        if f.read() == data:
                            continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                tmp = dest + ".ota-tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                try:
                    os.chmod(tmp, 0o755 if is_exec else 0o644)
                except OSError:
                    pass
                os.replace(tmp, dest)
                updated.append(dest_rel)
                if dest_rel == "vpu/ko/vpu.ko":
                    ko_updated = True
            except Exception as ex:
                failed += 1
                try:
                    os.unlink(dest + ".ota-tmp")
                except OSError:
                    pass
                print("ota vpu skip %s: %s" % (dest_rel, ex))

        # 若 vpu.ko 已更新且当前空闲（rmmod 成功），顺手安全热重载；忙碌则留待重启自动生效
        if ko_updated and os.name == "posix" and os.path.isfile("/proc/modules"):
            try:
                mods = open("/proc/modules", encoding="ascii", errors="ignore").read()
                if any(line.startswith("vpu ") for line in mods.splitlines()):
                    subprocess.run(["rmmod", "vpu"], capture_output=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass

        if vpu_codec is not None and (updated or force_reload or not vpu_codec.probe_vpu_status(auto_load=False)["hw_available"]):
            try:
                vpu_codec.ensure_vpu_ready(force=True)
            except Exception as ex:
                print("ota vpu ensure_vpu_ready skip: %s" % ex)
    finally:
        _OTA_VPU_SYNC_LOCK.release()
    return updated, failed


def _ota_sidecars(base):
    """主程序升级后顺带更新配套脚本; 返回 (已更新列表, 跳过/失败数)。
    覆盖已有配套文件，允许补齐核心模块; 单个失败不阻断主升级。"""
    d = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isdir(d):
        return [], len(OTA_SIDECARS)
    updated, failed = [], 0
    for rel, name, sig, minsz in OTA_SIDECARS:
        dest = os.path.join(d, name)
        if not os.path.isfile(dest) and name not in OTA_SIDECAR_ALLOW_CREATE:
            failed += 1
            continue
        try:
            data = _http_get("%s/%s?ts=%d" % (base, rel, int(time.time())),
                             timeout=8, limit=512 << 10)
            if len(data) < minsz or sig not in data:
                raise ValueError("内容校验未通过")
            if os.path.isfile(dest):
                with open(dest, "rb") as f:
                    if f.read() == data:
                        continue                  # 内容一致, 不重写也不重启
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".ota-tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            try:
                os.chmod(tmp, 0o755 if name.endswith(".sh") else 0o644)
            except OSError:
                pass
            os.replace(tmp, dest)
            if name == "static/hls.light.min.js":
                try:
                    hls_js_representations.cache_clear()
                except Exception:
                    pass
            updated.append(name)
        except Exception as ex:
            failed += 1
            try:
                os.unlink(dest + ".ota-tmp")
            except OSError:
                pass
            print("ota sidecar skip %s: %s" % (name, ex))
    # 同步 F50 硬件 VPU 运行时二进制产物 (vpu-runtime/{ko,bin,lib}) 并刷新 chroot 运行库
    try:
        vpu_upd, vpu_fail = _ota_sync_vpu_runtime(base=base, force_reload=("vpu-load.sh" in updated))
        updated.extend(vpu_upd)
        failed += vpu_fail
    except Exception as ex:
        print("ota vpu runtime sync error:", ex)
    # 在线同步脚本换了必须重启常驻进程, 否则跑的还是旧代码
    if any(n in updated for n in ("tesla-live-sync.py", "exfat_volume.py", "storage_allocation.py")):
        try:
            if os.path.isfile("/etc/init.d/tesla-live"):
                subprocess.Popen(["/etc/init.d/tesla-live", "restart"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif shutil.which("systemctl"):
                subprocess.Popen(["systemctl", "restart", "tesla-live.service"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    return updated, failed


def _ota_hls_js_present(check_script_dir=True):
    """Return True if a valid static/hls.light.min.js (>=100 KB) already exists locally."""
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    candidates = [os.path.join(tsf_dir, "static", "hls.light.min.js")]
    if check_script_dir:
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "hls.light.min.js"))
    for p in candidates:
        try:
            if os.path.isfile(p) and os.path.getsize(p) >= 100000:
                return True
        except OSError:
            pass
    return False


def _ota_ensure_hls_js(base=None, check_script_dir=True):
    """Ensure static/hls.light.min.js exists locally so older OTA clients (<=26.1.1) auto-heal after upgrade."""
    if _ota_hls_js_present(check_script_dir=check_script_dir):
        return False
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isdir(tsf_dir):
        return False
    dest = os.path.join(tsf_dir, "static", "hls.light.min.js")
    tmp = dest + ".ota-tmp"
    try:
        if base:
            data = _http_get("%s/static/hls.light.min.js?ts=%d" % (base, int(time.time())),
                             timeout=20, limit=512 << 10)
            if len(data) < 100000 or b"Hls" not in data:
                raise ValueError("内容校验未通过")
        else:
            data, _ = _race_get(
                "/static/hls.light.min.js?ts=%d" % int(time.time()),
                timeout=20, limit=512 << 10,
                validate=lambda d: len(d) >= 100000 and b"Hls" in d,
            )
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(tmp, "wb") as f:
            f.write(data)
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, dest)
        try:
            _hls_js_representations_cached.cache_clear()
        except Exception:
            pass
        print("ota boot self-heal: synced static/hls.light.min.js (%d bytes)" % len(data))
        return True
    except Exception as ex:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        print("ota boot self-heal skip static/hls.light.min.js:", ex)
        return False


_OTA_WEB_ASSETS_LOCK = threading.Lock()
_OTA_WEB_ASSET_SPECS = (
    ("index.html", b"<!DOCTYPE html>", 10000),
    ("app.css", b"box-sizing", 20000),
    ("app.js", b"function mountCell", 50000),
    ("i18n.json", b'"en":{', 20000),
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
    """优先交给 procd 的 init 脚本重启 (找不到就原地 exec)"""
    here = os.path.realpath(__file__)
    d = os.path.dirname(here)
    cands = []
    for name in ("tesla-viewer", "sentry-viewer"):
        p = "/etc/init.d/" + name
        if not os.path.isfile(p):
            continue
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                txt = f.read()
        except OSError:
            txt = ""
        score = 2 if here in txt else (1 if ("sentry-viewer.py" in txt or (d and d in txt)) else 0)
        cands.append((score, p))
    cands.sort(reverse=True)
    if cands and cands[0][0] > 0:
        try:
            subprocess.Popen([cands[0][1], "restart"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return
        except Exception:
            pass
    try:
        os.execv(sys.executable, [sys.executable] + sys.argv)
    except Exception:
        os._exit(1)


def _ota_stage_components(base, tsf_dir, stage_dir, manifest=None):
    """Download and verify all changed sidecars and eligible VPU binaries into stage_dir BEFORE modifying live files.

    Returns (staged_items, skipped_count) where each staged item is (dest_rel, stage_path, mode, is_vpu, sha_expected).
    """
    sha_map = {}
    if isinstance((manifest or {}).get("files_sha256"), dict):
        for k, v in manifest["files_sha256"].items():
            if isinstance(k, str) and isinstance(v, str) and len(v.strip()) == 64:
                sha_map[k.strip().lstrip("/")] = v.strip().lower()

    # Build combined sidecar plan: known OTA_SIDECARS + any extra safe paths advertised in manifest.
    sidecar_specs = list(OTA_SIDECARS)
    known_rels = {rel for rel, _n, _s, _m in sidecar_specs}
    known_vpu_rels = {rel for rel, _d, _m, _e in OTA_VPU_FILES}
    manifest_rels = []
    if isinstance((manifest or {}).get("files"), list):
        manifest_rels.extend(manifest["files"])
    manifest_rels.extend(sha_map.keys())
    for mrel in manifest_rels:
        if not isinstance(mrel, str):
            continue
        r = mrel.strip().lstrip("/")
        if not r or r == "sentry-viewer.py" or r in known_rels or r in known_vpu_rels:
            continue
        dest_rel = _ota_resolve_manifest_dest(r)
        if not dest_rel or dest_rel.startswith("vpu/"):
            continue
        sig = b"#!/bin/sh" if dest_rel.endswith(".sh") else b""
        sidecar_specs.append((r, dest_rel, sig, 64))
        known_rels.add(r)

    staged = []
    skipped = 0
    cur_base = base
    for rel, name, sig, minsz in sidecar_specs:
        dest = os.path.join(tsf_dir, name)
        allow_create = (name in OTA_SIDECAR_ALLOW_CREATE) or (rel in sha_map)
        if not os.path.isfile(dest) and not allow_create:
            skipped += 1
            continue
        expected_sha = sha_map.get(rel)
        # Fast-skip unchanged file when manifest gives exact SHA-256 and on-disk file already matches!
        if expected_sha and os.path.isfile(dest):
            try:
                with open(dest, "rb") as f:
                    if _ota_sha256_ok(f.read(), expected_sha):
                        continue
            except OSError:
                pass
        limit = (2 << 20) if name.startswith("static/") else (1 << 20)
        try:
            data, cur_base = _ota_fetch_rel(
                rel, cur_base, timeout=12, limit=limit,
                validate=lambda b, m=minsz, s=sig, h=expected_sha: (
                    len(b) >= m and (not s or s in b) and _ota_sha256_ok(b, h)
                ),
            )
            if os.path.isfile(dest):
                with open(dest, "rb") as f:
                    if f.read() == data:
                        continue
            sp = os.path.join(stage_dir, name)
            os.makedirs(os.path.dirname(sp), exist_ok=True)
            with open(sp, "wb") as f:
                f.write(data)
            mode = 0o755 if name.endswith(".sh") else 0o644
            staged.append((name, sp, mode, False, expected_sha))
        except Exception as ex:
            if expected_sha and (name.endswith(".py") or name in ("static/index.html", "static/app.css", "static/app.js", "static/i18n.json")):
                raise RuntimeError("核心组件 %s 下载或校验失败: %s" % (name, ex))
            skipped += 1
            print("ota sidecar skip %s: %s" % (name, ex))

    if _ota_vpu_platform_eligible():
        for rel, dest_rel, minsz, is_exec in OTA_VPU_FILES:
            dest = os.path.join(tsf_dir, dest_rel)
            expected_sha = sha_map.get(rel)
            if expected_sha and os.path.isfile(dest):
                try:
                    with open(dest, "rb") as f:
                        if _ota_sha256_ok(f.read(), expected_sha):
                            continue
                except OSError:
                    pass
            try:
                data, cur_base = _ota_fetch_rel(
                    rel, cur_base, timeout=20, limit=2 << 20,
                    validate=lambda b, m=minsz, h=expected_sha: (
                        len(b) >= m and b[:4] == b"\x7fELF" and _ota_sha256_ok(b, h)
                    ),
                )
                if os.path.isfile(dest):
                    with open(dest, "rb") as f:
                        if f.read() == data:
                            continue
                sp = os.path.join(stage_dir, dest_rel)
                os.makedirs(os.path.dirname(sp), exist_ok=True)
                with open(sp, "wb") as f:
                    f.write(data)
                staged.append((dest_rel, sp, 0o755 if is_exec else 0o644, True, expected_sha))
            except Exception as ex:
                skipped += 1
                print("ota vpu skip %s: %s" % (dest_rel, ex))
    return staged, skipped


def _ota_backup_bundle(tsf_dir, staged_items):
    """Save pre-upgrade copies of all staged sidecars/VPU files so ota_rollback() can restore a consistent set."""
    bundle_dir = OTA_BACKUP_BUNDLE
    tmp_dir = bundle_dir + ".tmp.%d" % os.getpid()
    try:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        os.makedirs(tmp_dir, exist_ok=True)
        entries = []
        for dest_rel, _sp, mode, _is_vpu, _sha in staged_items:
            live = os.path.join(tsf_dir, dest_rel)
            existed = os.path.isfile(live)
            rec = {"rel": dest_rel, "existed": existed, "mode": mode}
            if existed:
                bpath = os.path.join(tmp_dir, "files", dest_rel)
                os.makedirs(os.path.dirname(bpath), exist_ok=True)
                shutil.copy2(live, bpath)
                try:
                    rec["mode"] = stat.S_IMODE(os.stat(live).st_mode)
                except OSError:
                    pass
            entries.append(rec)
        with open(os.path.join(tmp_dir, "bundle.json"), "w", encoding="utf-8") as f:
            json.dump({"files": entries, "at": int(time.time())}, f)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        shutil.rmtree(bundle_dir, ignore_errors=True)
        os.replace(tmp_dir, bundle_dir)
    except OSError:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _ota_restore_bundle(tsf_dir):
    """Restore backed-up sidecars/VPU files from OTA_BACKUP_BUNDLE during ota_rollback()."""
    meta_path = os.path.join(OTA_BACKUP_BUNDLE, "bundle.json")
    if not os.path.isfile(meta_path):
        return []
    restored = []
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f) or {}
    except Exception:
        return []
    for rec in meta.get("files") or []:
        rel = rec.get("rel") or ""
        if not rel or ".." in rel.split("/") or rel.startswith("/"):
            continue
        dest = os.path.join(tsf_dir, rel)
        if rec.get("existed"):
            src = os.path.join(OTA_BACKUP_BUNDLE, "files", rel)
            if not os.path.isfile(src):
                continue
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                tmp = dest + ".ota-rb.%d" % os.getpid()
                shutil.copy2(src, tmp)
                try:
                    os.chmod(tmp, int(rec.get("mode") or 0o644))
                except OSError:
                    pass
                os.replace(tmp, dest)
                restored.append(rel)
            except OSError:
                pass
        else:
            try:
                if os.path.isfile(dest):
                    os.unlink(dest)
                    restored.append(rel)
            except OSError:
                pass
    return restored


def ota_apply():
    """下载、校验、暂存并原子安装最新版; 返回 (成功?, 提示/错误)"""
    if not _OTA_APPLY_LOCK.acquire(blocking=False):
        return False, "已有升级任务正在进行，请稍候"
    stage_dir = None
    try:
        try:
            j = ota_latest(True)
        except Exception as ex:
            return False, "检查更新失败: %s" % ex
        latest = str(j.get("version"))
        if not _vtuple(latest) > _vtuple(APP_VERSION):
            return False, "当前已是最新版本 (%s)" % APP_VERSION
        # 0) 校验清单数字签名（若远端提供 version.json.sig 或强制验签开启）
        try:
            sig_verified = _ota_verify_manifest_sig(j, j.get("_base"))
        except Exception as ex:
            return False, str(ex)
        sha_map = j.get("files_sha256") if isinstance(j.get("files_sha256"), dict) else {}
        viewer_sha = sha_map.get("sentry-viewer.py")
        # 下载也走多源竞速: 清单来源的镜像突然挂了, 其它源照样能补位
        try:
            data, base = _race_get(
                "/sentry-viewer.py?ts=%d" % int(time.time()), timeout=60, limit=8 << 20,
                validate=lambda d: len(d) > 50000 and b"APP_VERSION" in d and _ota_sha256_ok(d, viewer_sha),
            )
        except Exception as ex:
            return False, "下载失败: %s" % ex
        # 1) 完整性校验: 大小 + 特征串 + SHA-256 + 内嵌版本号必须与清单一致
        if len(data) < 50000:
            return False, "下载不完整 (%d 字节)" % len(data)
        if b"APP_VERSION" not in data or b"--ota-check" not in data or b"/api/events" not in data:
            return False, "文件校验失败: 不是有效的查看器程序"
        if viewer_sha and not _ota_sha256_ok(data, viewer_sha):
            return False, "主程序 SHA-256 校验失败，已拒绝安装"
        m = re.search(rb'APP_VERSION\s*=\s*"([^"]+)"', data)
        if not m or m.group(1).decode() != latest:
            return False, "版本校验失败 (文件 %s / 清单 %s)" % (m.group(1).decode() if m else "?", latest)

        tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
        stage_parent = tsf_dir if os.path.isdir(tsf_dir) else (tempfile.gettempdir())
        stage_dir = tempfile.mkdtemp(prefix=".ota-stage.", dir=stage_parent)

        # 2) 先将全部配套脚本与 VPU 二进制下载并校验到暂存目录，全部合格再做自检与切换
        staged_items, skipped = [], 0
        if os.path.isdir(tsf_dir):
            try:
                staged_items, skipped = _ota_stage_components(base, tsf_dir, stage_dir, manifest=j)
            except Exception as ex:
                return False, str(ex)

        # 3) 语法 + 启动自检: PYTHONPATH 优先指向 stage_dir，确保新主程序能导入新配套模块
        tmp = os.path.join(stage_dir, "sentry-viewer.py")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            r = subprocess.run([sys.executable or "python3", "-m", "py_compile", tmp],
                               capture_output=True, timeout=90)
            if r.returncode != 0:
                return False, "语法校验失败: " + r.stderr.decode("utf-8", "replace")[-160:]
            chk_env = dict(os.environ)
            here_dir = os.path.dirname(os.path.realpath(__file__))
            prev_pp = chk_env.get("PYTHONPATH", "")
            chk_env["PYTHONPATH"] = os.pathsep.join(
                p for p in (stage_dir, here_dir, prev_pp) if p
            )
            r = subprocess.run([sys.executable or "python3", tmp, "--ota-check"],
                               capture_output=True, timeout=90, env=chk_env)
            if r.returncode != 0 or b"ok" not in (r.stdout or b"").lower():
                return False, "启动自检失败: " + (r.stderr or r.stdout).decode("utf-8", "replace")[-160:]
        except Exception as ex:
            return False, "校验异常: %s" % ex

        # 4) 备份旧版主程序与全部待覆盖配套文件 (完整回滚用)
        here = os.path.realpath(__file__)
        try:
            os.makedirs(os.path.dirname(OTA_BACKUP) or ".", exist_ok=True)
            shutil.copy2(here, OTA_BACKUP)
            if os.path.isdir(tsf_dir) and staged_items:
                _ota_backup_bundle(tsf_dir, staged_items)
        except Exception as ex:
            return False, "备份旧版本失败: %s" % ex

        prev = APP_VERSION
        upd = []
        ko_updated = False
        vpu_updated = False
        # 5) 原子切换: 先切换已校验的配套模块，再原子替换主程序
        try:
            for dest_rel, sp, mode, is_vpu, _sha in staged_items:
                dest = os.path.join(tsf_dir, dest_rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                try:
                    os.chmod(sp, mode)
                except OSError:
                    pass
                os.replace(sp, dest)
                try:
                    storage_allocation.sync_directory(os.path.dirname(dest))
                except OSError:
                    pass
                upd.append(dest_rel)
                if dest_rel == "static/hls.light.min.js":
                    try:
                        hls_js_representations.cache_clear()
                    except Exception:
                        pass
                elif dest_rel.startswith("static/"):
                    _refresh_web_asset_caches()
                if dest_rel == "vpu/ko/vpu.ko":
                    ko_updated = True
                if is_vpu:
                    vpu_updated = True
            _write_each(_self_paths(), data)
        except Exception as ex:
            return False, "写入失败: %s" % ex

        # 若 vpu.ko 已更新且空闲，尝试安全热重载；并重启变更过的常驻同步进程
        if ko_updated and os.name == "posix" and os.path.isfile("/proc/modules"):
            try:
                with open("/proc/modules", encoding="ascii", errors="ignore") as f:
                    mods = f.read()
                if any(line.startswith("vpu ") for line in mods.splitlines()):
                    subprocess.run(["rmmod", "vpu"], capture_output=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass
        if vpu_codec is not None and (vpu_updated or "vpu-load.sh" in upd):
            try:
                vpu_codec.ensure_vpu_ready(force=True)
            except Exception as ex:
                print("ota vpu ensure_vpu_ready skip: %s" % ex)
        if any(n in upd for n in ("tesla-live-sync.py", "exfat_volume.py", "storage_allocation.py")):
            try:
                if os.path.isfile("/etc/init.d/tesla-live"):
                    subprocess.Popen(["/etc/init.d/tesla-live", "restart"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif shutil.which("systemctl"):
                    subprocess.Popen(["systemctl", "restart", "tesla-live.service"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

        try:
            with open(OTA_STATE, "w", encoding="utf-8") as f:
                json.dump({"applied": latest, "prev": prev, "at": int(time.time()),
                           "signed": bool(sig_verified), "sha256": bool(sha_map)}, f)
        except OSError:
            pass
        msg = "已升级到 %s, 服务正在重启…" % latest
        if upd:
            vpu_n = sum(1 for x in upd if x.startswith("vpu/"))
            shown = [x for x in upd if not x.startswith("vpu/")]
            if vpu_n:
                shown.append("vpu-runtime(%d项)" % vpu_n)
            msg += " 配套组件已更新: " + ", ".join(shown)
        if skipped:
            msg += " (%d 项源不可用, 保持原文件)" % skipped
        threading.Timer(1.2, _ota_restart).start()
        return True, msg
    finally:
        if stage_dir:
            shutil.rmtree(stage_dir, ignore_errors=True)
        _OTA_APPLY_LOCK.release()


def ota_rollback():
    if not _OTA_APPLY_LOCK.acquire(blocking=False):
        return False, "已有升级或回滚任务正在进行，请稍候"
    try:
        if not os.path.isfile(OTA_BACKUP):
            return False, "没有可用的备份 (还没升级过)"
        try:
            with open(OTA_BACKUP, "rb") as f:
                data = f.read()
        except OSError as ex:
            return False, "读取备份失败: %s" % ex
        if len(data) < 50000:
            return False, "备份文件不完整, 已放弃回滚"
        tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
        restored = _ota_restore_bundle(tsf_dir) if os.path.isdir(tsf_dir) else []
        try:
            _write_each(_self_paths(), data)
        except Exception as ex:
            return False, "写入失败: %s" % ex
        if any(n in restored for n in ("tesla-live-sync.py", "exfat_volume.py", "storage_allocation.py")):
            try:
                if os.path.isfile("/etc/init.d/tesla-live"):
                    subprocess.Popen(["/etc/init.d/tesla-live", "restart"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                elif shutil.which("systemctl"):
                    subprocess.Popen(["systemctl", "restart", "tesla-live.service"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass
        threading.Timer(1.0, _ota_restart).start()
        extra = ("（含 %d 项配套组件）" % len(restored)) if restored else ""
        return True, "已回滚到上一版本%s, 服务正在重启…" % extra
    finally:
        _OTA_APPLY_LOCK.release()


# ---------- 自动更新 ----------
# 设置存在 settings.json (与 auth.conf 同目录), 默认开启: 每 5 分钟看一次有没有新版本,
# 有就等"没人在看视频/没有导出任务"的窗口自动升级 (升级只重启本服务, 约 5 秒)
SETTINGS_FILE = os.environ.get("TSF_SETTINGS", "/opt/tesla-sentry/settings.json")
AUTO_UPD = {"last_check": 0, "last_result": "", "last_apply": 0, "next_try": 0}

# ---- 标题栏标识 (logo + 名称): 默认内置这张图, 设置里可换成自己的 ----
BRAND_DIR = os.path.join(os.path.dirname(SETTINGS_FILE) or "/opt/tesla-sentry", "brand")
BRAND_NAME_MAX = 24
BRAND_NAME_DEFAULT = "SentryPod"
# 512x512 RGBA PNG (SentryPod 高填充圆角透明底双胶囊图标); 内嵌避免设备上没有图片文件
BRAND_LOGO_B64 = (
    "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"
    "oyznngTfWksYhjtFSnYlxNVqlXK5TLFYpFwuUSyVKZVKlEtlSuUSxWIRG1ryhTz5fJ58Lvqcz5PP5ygUCmRzOXLZ7JSp2NX3EwTB"
    "lOGQIZABEBJ/IfazAsDiuu7UMmAjwX+K4BtjpsS4Wq2yffsYa9euZd26dTzxxBOsjT6vWbOW4eFhgiDY7UecctnVh+M4DA0NsXz5"
    "MpYta3wsXbqU5cuXsXzZMubOnUsul8PzPBmCVtpkK+WQ+AvRbTc2Y6j7Pocsms+hyxdjre1JAYkFPxbnZiYmJrj33nu5865f8atf"
    "/Yrf/ua3bNm6lUq5TKlcplKpYIwhlUqRSqWeEiXY1eNdpRGaxdz3fer1OkEQkMlmyedyZLNZ5s2dy7HHHsvJJ5/EKaeewrHHHstA"
    "f/9O329sMqanJIQMgMRfCLGTAajVfZYvWcjyJQt7zgDEExCbRb9er/O7++7j5ptv4bbbbuOee37Dli1bGB+fwHEM2Wy2cVp3Xdym"
    "MP3upynaPY5Y2NX1bs77x7UAYRgSBAGVSoUgCOjv72fRokWcdOIJnHzyyZxyyikcd9zvUSgUdjID02sIhAyAxF8IgQHqQcDhhy5h"
    "0UFze8IANIf3Y0qlEv/7v7/kpz/7GTfffAsPPvggY2NjuK5LNpvF8zw8z8VapiIFe6runw2jFhOf7OMoQcMQhPT397FkyRLOPPNF"
    "vOylL+H0008nnU5P/T3f99XtIQMg8RdC7MxRhy9naLCvqw3AroT/rrvu4lvf/jbXX38Djz32OKVSiWw2RyaTnsqzJ3lPQlyb0GwI"
    "SqUS+XyeZzzjKF76kpfy0peexXHHHTf1vMZRgV0VGAoZAIm/ED2WBjj+mFVkM+meCPOPjm7nW9/6Fl+/9lruuOMOxsbGyeVyZDIZ"
    "XNed+vOdeP8wxuC6DkEQUi6XqVarDA4OcuKJJ3D2y17Geeedy5IlS6auSxxREDIAEn8heu19Yy3ZdIoTjj0CxzFdJ/zNArdhw5N8"
    "5corufLKq3j44YfxPI98Po/neQRB0HX3jLiN0Pd9SqUStVqdZcuW8IpXvILXv+5iVq9eLSMgAyDxF6J33zshQwN9HH3kSrqtjS8W"
    "tIcffoQvfelLfPWar7Fu3RPk842K+ubK/24nNgPVapXJYpEFBx3Eeeedyxvf8AZOOOF4GQEZAIm/EL3YArh44TwOW3FIV/xMQRBM"
    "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"
)

# 180x180 不透明纯白底 RGB PNG (iOS 主屏幕 Apple Touch Icon，避免透明四角被系统填黑)
APPLE_TOUCH_ICON_B64 = (
    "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"
    "AAAASUVORK5CYII="
)


def load_settings():
    d = {
        "auto_update": True, "ui_style": "default", "brand_name": "", "brand_logo": "",
        "video_decode_mode": vpu_codec.DEFAULT_DECODE_MODE,
        "video_power_profile": vpu_codec.DEFAULT_POWER_PROFILE,
        "video_codec": vpu_codec.DEFAULT_VIDEO_CODEC,
    }
    try:
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            j = json.load(f)
        if isinstance(j, dict):
            if "auto_update" in j:
                d["auto_update"] = bool(j["auto_update"])
            st = str(j.get("ui_style") or "")
            if st in ("default", "apple", "claude", "pixel"):
                d["ui_style"] = st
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
    return d


def video_codec_prefs():
    """Return persisted (decode_mode, video_codec): ('hw'|'sw', 'h264'|'h265')."""
    s = load_settings()
    return (
        vpu_codec.normalize_decode_mode(s.get("video_decode_mode")),
        vpu_codec.normalize_video_codec(s.get("video_codec")),
    )


def video_power_profile():
    """Return persisted HW power/thermal profile: 'performance' | 'balanced' | 'cool'."""
    return vpu_codec.normalize_power_profile(load_settings().get("video_power_profile"))


def video_codec_status(auto_load=False):
    return vpu_codec.get_codec_status(load_settings(), auto_load=auto_load)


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
    _clear_hw_preview_failed()
    if patch.get("video_decode_mode") == "hw":
        vpu_codec.ensure_vpu_ready(force=True)
    st = video_codec_status(auto_load=False)
    p_lbl = _POWER_PROFILE_LABELS.get(st.get("profile"), "均衡模式")
    m_lbl = ("硬件加速·%s" % p_lbl) if st["mode"] == "hw" else "纯软解 (CPU)"
    c_lbl = "H.265 (HEVC)" if st["codec"] == "h265" else "H.264 (AVC)"
    if st["fallback_active"]:
        msg = "已保存（%s · %s），当前设备硬解未就绪将自动回退软解" % (m_lbl, c_lbl)
    else:
        msg = "已切换为 %s · %s" % (m_lbl, c_lbl)
    return True, msg, st, 200


def save_settings(patch):
    d = load_settings()
    d.update(patch or {})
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
    """当前标题图标: 有自定义就用自定义, 没有就用内置默认图。
    永远返回一张图, 前端不用为 404 做兜底 (img 破图比没有更难看)。"""
    lg = load_settings().get("brand_logo") or ""
    if lg:
        fp = os.path.join(BRAND_DIR, lg)
        if os.path.isfile(fp):
            try:
                with open(fp, "rb") as f:
                    return f.read(), ("image/png" if lg.lower().endswith(".png") else
                                      "image/webp" if lg.lower().endswith(".webp") else "image/jpeg")
            except OSError:
                pass
    try:
        return base64.b64decode(BRAND_LOGO_B64), "image/png"
    except (ValueError, TypeError):
        return b"", "image/png"


_APPLE_ICON_RE = re.compile(r"^/apple-touch-icon(?:-\d+x\d+)?(?:-precomposed)?\.png$")
_APPLE_ICON_CACHE = {}  # (path, mtime_ns, size) -> (bytes, content_type)


def _is_apple_touch_icon_path(path):
    return bool(_APPLE_ICON_RE.match(path or ""))


def _png_chunk(typ, payload):
    return struct.pack(">I", len(payload)) + typ + payload + struct.pack(">I", zlib.crc32(typ + payload) & 0xFFFFFFFF)


def _flatten_rgba_png_on_white(data):
    """将非隔行 8-bit RGBA PNG 合成到纯白不透明底 (RGB color_type=2)，避免 iOS 主屏幕把透明四角涂黑。
    其他格式或超大图像直接原样返回，绝不抛错。"""
    try:
        if not data or len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
            return data
        pos = 8
        w = h = bit_depth = color_type = comp = filt = interlace = None
        idat_parts = []
        while pos + 8 <= len(data):
            ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
            pos += 8
            if pos + ln + 4 > len(data):
                return data
            payload = data[pos:pos + ln]
            pos += ln + 4
            if typ == b"IHDR" and ln == 13:
                w, h, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", payload)
            elif typ == b"IDAT":
                idat_parts.append(payload)
            elif typ == b"IEND":
                break
        if w is None or bit_depth != 8 or color_type != 6 or comp != 0 or filt != 0 or interlace != 0:
            return data
        if w <= 0 or h <= 0 or w * h > 1024 * 1024:
            return data
        raw = zlib.decompress(b"".join(idat_parts))
        stride = w * 4
        if len(raw) < h * (stride + 1):
            return data
        prev = bytearray(stride)
        out = bytearray()
        idx = 0
        for _ in range(h):
            ftype = raw[idx]
            idx += 1
            line = raw[idx:idx + stride]
            idx += stride
            row = bytearray(stride)
            if ftype == 0:
                row[:] = line
            elif ftype == 1:
                for i in range(stride):
                    a = row[i - 4] if i >= 4 else 0
                    row[i] = (line[i] + a) & 0xFF
            elif ftype == 2:
                for i in range(stride):
                    row[i] = (line[i] + prev[i]) & 0xFF
            elif ftype == 3:
                for i in range(stride):
                    a = row[i - 4] if i >= 4 else 0
                    row[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
            elif ftype == 4:
                for i in range(stride):
                    a = row[i - 4] if i >= 4 else 0
                    b = prev[i]
                    c = prev[i - 4] if i >= 4 else 0
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    row[i] = (line[i] + pr) & 0xFF
            else:
                return data
            prev = row
            out.append(0)
            for i in range(0, stride, 4):
                a = row[i + 3]
                if a == 255:
                    out.extend(row[i:i + 3])
                elif a == 0:
                    out.extend((255, 255, 255))
                else:
                    inv = 255 - a
                    out.append((row[i] * a + 255 * inv + 127) // 255)
                    out.append((row[i + 1] * a + 255 * inv + 127) // 255)
                    out.append((row[i + 2] * a + 255 * inv + 127) // 255)
        ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
        return (b"\x89PNG\r\n\x1a\n"
                + _png_chunk(b"IHDR", ihdr)
                + _png_chunk(b"IDAT", zlib.compress(bytes(out), 6))
                + _png_chunk(b"IEND", b""))
    except Exception:
        return data


def apple_touch_icon_bytes():
    """iOS Safari 主屏幕/分享图标：默认返回内置 180x180 纯白不透明底 PNG；
    若有自定义品牌 Logo，透明 PNG 会自动铺纯白底后缓存返回。"""
    lg = load_settings().get("brand_logo") or ""
    if lg:
        fp = os.path.join(BRAND_DIR, lg)
        try:
            st = os.stat(fp)
            if stat.S_ISREG(st.st_mode):
                key = (fp, st.st_mtime_ns, st.st_size)
                cached = _APPLE_ICON_CACHE.get(key)
                if cached is not None:
                    return cached
                with open(fp, "rb") as f:
                    raw = f.read()
                low = lg.lower()
                ct = "image/png" if low.endswith(".png") else ("image/webp" if low.endswith(".webp") else "image/jpeg")
                if ct == "image/png":
                    raw = _flatten_rgba_png_on_white(raw)
                _APPLE_ICON_CACHE.clear()
                _APPLE_ICON_CACHE[key] = (raw, ct)
                return raw, ct
        except OSError:
            pass
    try:
        return base64.b64decode(APPLE_TOUCH_ICON_B64), "image/png"
    except (ValueError, TypeError):
        return brand_logo_bytes()


def _png_size_str(data, fallback="180x180"):
    if data and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        if w > 0 and h > 0:
            return "%dx%d" % (w, h)
    return fallback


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
    """自定义图标的 mtime, 前端拿它当 ?v= 破缓存 (同名覆盖也能立刻刷新)"""
    lg = load_settings().get("brand_logo") or ""
    if lg:
        try:
            return int(os.path.getmtime(os.path.join(BRAND_DIR, lg)))
        except OSError:
            return 0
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
  --amberbg:rgba(245,158,11,.14); --amber:#eab063; --amberb:#f7c67e; --amberline:rgba(245,158,11,.22);
}
html[data-theme="light"], html[data-theme="light"] .stylepick [data-style="default"]:not(.on) .sw {
  color-scheme: light;
  --bg:#f4f8fb; --headbg:#fff; --panel:#fff; --panel2:#edf4f8; --chipbg:#edf4f8;
  --line:#dce5eb; --line2:#e8eef2; --text:#1e2933; --muted:#536878; --muted2:#596d7c;
  --accent:#087fa1; --accent-text:#086782; --blue:#087fa1; --selected:#e6f3f8; --danger:#b33b3b; --danger-text:#9f3039;
  --shadow:none; --headline:#0f172a0d;
  --amberbg:rgba(245,158,11,.16); --amber:#9a5b00; --amberb:#875000; --amberline:rgba(245,158,11,.34);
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
  --amberbg:rgba(255,236,39,.16); --amber:#ffec27; --amberb:#ffec27; --amberline:#ffec27;
}
/* 浅色: 纸白面板 + 深靛硬边框, 像 8-bit 游戏说明书; 蓝在浅底上要压深一档才够对比 */
html[data-style="pixel"][data-theme="light"], html[data-theme="light"] .stylepick [data-style="pixel"]:not(.on) .sw {
  color-scheme: light;
  --bg:#f4f4f4; --headbg:#ffffff; --panel:#ffffff; --panel2:#f2f2f4; --chipbg:#ffffff;
  --line:#1a1c2c; --line2:#1a1c2c; --text:#1a1c2c; --muted:#5c6284; --muted2:#626783;
  --accent:#ff004d; --blue:#0074c9; --shadow:4px 4px 0 #1a1c2c; --headline:#00000000;
  --accent-text:#b00043; --selected:#f8e7ed;
  --pxshadow:#1a1c2c; --pxhi:#ffec27; --pxink:#1a1c2c; --pxdot:#dfe1ea;
  --amberbg:rgba(255,236,39,.42); --amber:#7a5f00; --amberb:#5c4700; --amberline:#c2a000;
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
_CARD_CACHE = {"t": 0.0, "mount": None, "state": None}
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
        info = pc.probe_blkid(src)
        uuid = info.get("uuid", "")
        label = info.get("label", "")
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
    def box(stream, pos, limit):
        stream.seek(pos)
        length, kind = struct.unpack(">I4s", stream.read(8))
        header = 8
        if length == 1:
            length, = struct.unpack(">Q", stream.read(8))
            header = 16
        if length == 0:
            length = limit - pos
        if length < header or pos + length > limit:
            raise ValueError("invalid MP4 box")
        return kind, pos + header, pos + length

    try:
        with open(path, "rb") as stream:
            pos, end = 0, size
            while pos + 8 <= end:
                kind, payload, nxt = box(stream, pos, end)
                if kind == b"moov":
                    pos, end = payload, nxt
                    while pos + 8 <= end:
                        kind, payload, pos = box(stream, pos, end)
                        if kind == b"mvhd":
                            stream.seek(payload)
                            version = stream.read(1)
                            if version not in (b"\x00", b"\x01"):
                                return None
                            wide = version == b"\x01"
                            stream.seek(payload + (20 if wide else 12))
                            scale, count = struct.unpack(">IQ" if wide else ">II",
                                                         stream.read(12 if wide else 8))
                            if scale and 0 < count < (2 ** (64 if wide else 32) - 1):
                                return count / scale
                            return None
                    return None
                pos = nxt
    except (OSError, ValueError, struct.error):
        pass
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
_PRUNED_CACHE = {"mtime_ns": -1, "size": -1, "data": frozenset()}
_PRUNED_CACHE_LOCK = threading.Lock()


def _invalidate_pruned_cache():
    with _PRUNED_CACHE_LOCK:
        _PRUNED_CACHE["mtime_ns"] = -1
        _PRUNED_CACHE["size"] = -1


def _pruned_events():
    try:
        st = os.stat(PRUNED_FILE)
    except OSError:
        with _PRUNED_CACHE_LOCK:
            _PRUNED_CACHE["mtime_ns"] = -1
            _PRUNED_CACHE["size"] = -1
            _PRUNED_CACHE["data"] = frozenset()
        return frozenset()
    with _PRUNED_CACHE_LOCK:
        if _PRUNED_CACHE["mtime_ns"] == st.st_mtime_ns and _PRUNED_CACHE["size"] == st.st_size:
            return _PRUNED_CACHE["data"]
    try:
        with open(PRUNED_FILE, encoding="utf-8", errors="ignore") as stream:
            data = frozenset(line.strip() for line in stream if "/" in line)
    except OSError:
        data = frozenset()
    with _PRUNED_CACHE_LOCK:
        _PRUNED_CACHE["mtime_ns"] = st.st_mtime_ns
        _PRUNED_CACHE["size"] = st.st_size
        _PRUNED_CACHE["data"] = data
    return data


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


_MP4_FASTSTART_CONTAINERS = frozenset((b"moov", b"trak", b"mdia", b"minf", b"stbl"))
_FASTSTART_CACHE = OrderedDict()
_FASTSTART_LOCK = threading.Lock()
_FASTSTART_CACHE_MAX = 32


class _FastStartPlan:
    __slots__ = ("header", "mdat_orig_start", "moov_orig_end", "moov_size", "total_size")

    def __init__(self, header, mdat_orig_start, moov_orig_end, moov_size, total_size):
        self.header = header
        self.mdat_orig_start = mdat_orig_start
        self.moov_orig_end = moov_orig_end
        self.moov_size = moov_size
        self.total_size = total_size


class _FastStartStream:
    """零拷贝虚拟 FastStart MP4 流：将文件尾部的 moov 动态前移到 mdat 之前，
    总文件长度不变、不写磁盘、不转码，兼容普通归档文件与 U 盘镜像直读流。"""
    __slots__ = ("_raw", "_plan", "_pos", "faststart")

    def __init__(self, raw_stream, plan):
        self._raw = raw_stream
        self._plan = plan
        self._pos = 0
        self.faststart = True

    def seek(self, pos, whence=os.SEEK_SET):
        if whence == os.SEEK_SET:
            npos = pos
        elif whence == os.SEEK_CUR:
            npos = self._pos + pos
        elif whence == os.SEEK_END:
            npos = self._plan.total_size + pos
        else:
            raise ValueError("unsupported whence")
        self._pos = max(0, min(self._plan.total_size, int(npos)))
        return self._pos

    def read(self, n=-1):
        p = self._plan
        pos = self._pos
        if pos >= p.total_size:
            return b""
        rem = (p.total_size - pos) if (n is None or n < 0) else min(int(n), p.total_size - pos)
        if rem <= 0:
            return b""
        out = bytearray()
        hdr_end = len(p.header)
        mdat_virt_end = p.moov_orig_end
        while rem > 0 and pos < p.total_size:
            if pos < hdr_end:
                take = min(rem, hdr_end - pos)
                out.extend(p.header[pos:pos + take])
                pos += take
                rem -= take
            elif pos < mdat_virt_end:
                take = min(rem, mdat_virt_end - pos)
                self._raw.seek(pos - p.moov_size)
                chunk = self._raw.read(take)
                if not chunk:
                    break
                out.extend(chunk)
                pos += len(chunk)
                rem -= len(chunk)
            else:
                take = min(rem, p.total_size - pos)
                self._raw.seek(pos)
                chunk = self._raw.read(take)
                if not chunk:
                    break
                out.extend(chunk)
                pos += len(chunk)
                rem -= len(chunk)
        self._pos = pos
        return bytes(out)

    def close(self):
        self._raw.close()


def _patch_moov_chunk_offsets(buf, delta, start, end, mdat_orig_start, moov_orig_start):
    """递归遍历 moov 内部容器，将指向 [mdat_orig_start, moov_orig_start) 的 stco/co64 偏移加上 +delta。"""
    pos = start
    patched = 0
    while pos + 8 <= end:
        ln, typ = struct.unpack_from(">I4s", buf, pos)
        hdr = 8
        if ln == 1:
            if pos + 16 > end:
                return None
            ln = struct.unpack_from(">Q", buf, pos + 8)[0]
            hdr = 16
        elif ln == 0:
            ln = end - pos
        if ln < hdr or pos + ln > end:
            return None
        body_start = pos + hdr
        body_end = pos + ln
        if typ in _MP4_FASTSTART_CONTAINERS:
            sub = _patch_moov_chunk_offsets(buf, delta, body_start, body_end, mdat_orig_start, moov_orig_start)
            if sub is None:
                return None
            patched += sub
        elif typ == b"stco":
            if body_start + 8 > body_end:
                return None
            count = struct.unpack_from(">I", buf, body_start + 4)[0]
            if body_start + 8 + count * 4 > body_end:
                return None
            off = body_start + 8
            for _ in range(count):
                val = struct.unpack_from(">I", buf, off)[0]
                if mdat_orig_start <= val < moov_orig_start:
                    nval = val + delta
                    if nval > 0xFFFFFFFF:
                        return None
                    struct.pack_into(">I", buf, off, nval)
                    patched += 1
                off += 4
        elif typ == b"co64":
            if body_start + 8 > body_end:
                return None
            count = struct.unpack_from(">I", buf, body_start + 4)[0]
            if body_start + 8 + count * 8 > body_end:
                return None
            off = body_start + 8
            for _ in range(count):
                val = struct.unpack_from(">Q", buf, off)[0]
                if mdat_orig_start <= val < moov_orig_start:
                    struct.pack_into(">Q", buf, off, val + delta)
                    patched += 1
                off += 8
        pos = body_end
    return patched


def _build_faststart_plan(raw_stream, size):
    """解析顶层 MP4 Box，仅当 moov 位于 mdat 之后时生成零拷贝 FastStart 映射计划。"""
    if size < 64:
        return None
    pos = 0
    mdat_start = None
    moov_start = None
    moov_end = None
    boxes_seen = 0
    while pos + 8 <= size and boxes_seen < 64:
        raw_stream.seek(pos)
        hdr = raw_stream.read(16)
        if len(hdr) < 8:
            return None
        ln, typ = struct.unpack_from(">I4s", hdr, 0)
        hdr_len = 8
        if ln == 1:
            if len(hdr) < 16:
                return None
            ln = struct.unpack_from(">Q", hdr, 8)[0]
            hdr_len = 16
        elif ln == 0:
            ln = size - pos
        if ln < hdr_len or pos + ln > size:
            return None
        if typ == b"moof":
            return None  # 已经是分片 fMP4，无需重写
        if typ == b"mdat" and mdat_start is None:
            mdat_start = pos
        elif typ == b"moov":
            if mdat_start is None:
                return None  # moov 已在 mdat 之前，本身就是 faststart
            if moov_start is not None:
                return None  # 异常多 moov，原样回退
            moov_start = pos
            moov_end = pos + ln
        pos += ln
        boxes_seen += 1
    if mdat_start is None or moov_start is None:
        return None
    moov_size = moov_end - moov_start
    if mdat_start <= 0 or mdat_start > 65536 or moov_size <= 16 or moov_size > 2 * 1024 * 1024:
        return None
    raw_stream.seek(0)
    prefix = raw_stream.read(mdat_start)
    if len(prefix) != mdat_start:
        return None
    raw_stream.seek(moov_start)
    moov_buf = bytearray(raw_stream.read(moov_size))
    if len(moov_buf) != moov_size:
        return None
    patched = _patch_moov_chunk_offsets(moov_buf, moov_size, 0, moov_size, mdat_start, moov_start)
    if not patched:
        return None
    return _FastStartPlan(prefix + bytes(moov_buf), mdat_start, moov_end, moov_size, size)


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
        return _FastStartStream(raw, plan)
    raw.seek(0)
    return raw


_ORIG_HLS_CACHE = OrderedDict()
_ORIG_HLS_LOCK = threading.Lock()
_ORIG_HLS_CACHE_MAX = 64
ORIG_HLS_TARGET_SEC = max(0.5, min(6.0, float(os.environ.get("TSF_ORIG_HLS_SEC", "1.5"))))
_MP4_IDENTITY_MATRIX = struct.pack(">9I", 0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000)


def _mp4_box(box_type, payload):
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _mp4_iter_boxes(buf, start, end):
    pos = start
    while pos + 8 <= end:
        ln, typ = struct.unpack_from(">I4s", buf, pos)
        hdr = 8
        if ln == 1:
            if pos + 16 > end:
                return
            ln = struct.unpack_from(">Q", buf, pos + 8)[0]
            hdr = 16
        elif ln == 0:
            ln = end - pos
        if ln < hdr or pos + ln > end:
            return
        yield typ, pos + hdr, pos + ln, pos, pos + ln
        pos += ln


class _OrigHlsIndex:
    """纯 Python 无损原画 fMP4 HLS 切片索引（零转码、零落盘，供 iOS Safari MSE 原画秒播/秒跳）。"""
    __slots__ = (
        "rev", "timescale", "total_ticks", "duration", "codec", "init_bytes",
        "sizes", "durs", "offsets", "cto", "sync_set", "segments", "target_duration",
    )

    def __init__(self, rev, timescale, total_ticks, codec, init_bytes,
                 sizes, durs, offsets, cto, sync_set, segments):
        self.rev = rev
        self.timescale = timescale
        self.total_ticks = total_ticks
        self.duration = total_ticks / float(timescale)
        self.codec = codec
        self.init_bytes = init_bytes
        self.sizes = sizes
        self.durs = durs
        self.offsets = offsets
        self.cto = cto
        self.sync_set = sync_set
        self.segments = tuple(segments)
        max_dur = max((seg[3] / float(timescale) for seg in segments), default=1.0)
        self.target_duration = max(1, int(math.ceil(max_dur)))


def _build_orig_hls_index(raw_stream, size, rev):
    """解析常规 MP4 的 moov 元数据，生成 CMAF init.mp4 与按关键帧对齐的 ~1.5s 无损分片表。"""
    if size < 64:
        return None
    pos = 0
    moov_start = None
    moov_end = None
    boxes_seen = 0
    while pos + 8 <= size and boxes_seen < 64:
        raw_stream.seek(pos)
        hdr = raw_stream.read(16)
        if len(hdr) < 8:
            return None
        ln, typ = struct.unpack_from(">I4s", hdr, 0)
        hdr_len = 8
        if ln == 1:
            if len(hdr) < 16:
                return None
            ln = struct.unpack_from(">Q", hdr, 8)[0]
            hdr_len = 16
        elif ln == 0:
            ln = size - pos
        if ln < hdr_len or pos + ln > size:
            return None
        if typ == b"moof":
            return None  # 已是分片 MP4
        if typ == b"moov":
            if moov_start is not None:
                return None
            moov_start = pos
            moov_end = pos + ln
        pos += ln
        boxes_seen += 1
    if moov_start is None:
        return None
    moov_size = moov_end - moov_start
    if moov_size <= 16 or moov_size > 4 * 1024 * 1024:
        return None
    raw_stream.seek(moov_start)
    moov_buf = raw_stream.read(moov_size)
    if len(moov_buf) != moov_size:
        return None
    # 找到第一个视频轨道 (hdlr == 'vide')
    moov_body_start = 16 if struct.unpack_from(">I", moov_buf, 0)[0] == 1 else 8
    video_trak = None
    for typ, bs, be, _, _ in _mp4_iter_boxes(moov_buf, moov_body_start, moov_size):
        if typ != b"trak":
            continue
        is_vide = False
        for t2, bs2, be2, _, _ in _mp4_iter_boxes(moov_buf, bs, be):
            if t2 == b"mdia":
                for t3, bs3, be3, _, _ in _mp4_iter_boxes(moov_buf, bs2, be2):
                    if t3 == b"hdlr" and be3 - bs3 >= 12 and moov_buf[bs3 + 8:bs3 + 12] == b"vide":
                        is_vide = True
                        break
                break
        if is_vide:
            video_trak = (bs, be)
            break
    if video_trak is None:
        return None

    tkhd_matrix = _MP4_IDENTITY_MATRIX
    width_fp = 0
    height_fp = 0
    timescale = 0
    stbl_span = None
    for typ, bs, be, _, _ in _mp4_iter_boxes(moov_buf, video_trak[0], video_trak[1]):
        if typ == b"tkhd" and be - bs >= 84:
            ver = moov_buf[bs]
            if ver == 0 and be - bs >= 84:
                tkhd_matrix = moov_buf[bs + 36:bs + 72]
                width_fp, height_fp = struct.unpack_from(">II", moov_buf, bs + 76)
            elif ver == 1 and be - bs >= 96:
                tkhd_matrix = moov_buf[bs + 48:bs + 84]
                width_fp, height_fp = struct.unpack_from(">II", moov_buf, bs + 88)
        elif typ == b"mdia":
            for t2, bs2, be2, _, _ in _mp4_iter_boxes(moov_buf, bs, be):
                if t2 == b"mdhd" and be2 - bs2 >= 20:
                    ver = moov_buf[bs2]
                    if ver == 0 and be2 - bs2 >= 20:
                        timescale = struct.unpack_from(">I", moov_buf, bs2 + 12)[0]
                    elif ver == 1 and be2 - bs2 >= 32:
                        timescale = struct.unpack_from(">I", moov_buf, bs2 + 20)[0]
                elif t2 == b"minf":
                    for t3, bs3, be3, _, _ in _mp4_iter_boxes(moov_buf, bs2, be2):
                        if t3 == b"stbl":
                            stbl_span = (bs3, be3)
                            break
    if not (0 < timescale <= 10000000) or stbl_span is None:
        return None

    stbl_boxes = {}
    for typ, bs, be, _, _ in _mp4_iter_boxes(moov_buf, stbl_span[0], stbl_span[1]):
        if typ not in stbl_boxes:
            stbl_boxes[typ] = (bs, be)
    for req in (b"stsd", b"stsz", b"stts", b"stsc"):
        if req not in stbl_boxes:
            return None
    if b"stco" not in stbl_boxes and b"co64" not in stbl_boxes:
        return None

    # 1) stsd: 校验编码并保留首条视频描述（HW4 hev1 改写为 iOS 兼容的 hvc1）
    s_bs, s_be = stbl_boxes[b"stsd"]
    if s_be - s_bs < 16:
        return None
    stsd_cnt = struct.unpack_from(">I", moov_buf, s_bs + 4)[0]
    if stsd_cnt < 1:
        return None
    e_len, e_typ = struct.unpack_from(">I4s", moov_buf, s_bs + 8)
    if e_len < 86 or s_bs + 8 + e_len > s_be:
        return None
    if e_typ not in (b"avc1", b"avc3", b"hvc1", b"hev1"):
        return None
    entry_bytes = bytearray(moov_buf[s_bs + 8:s_bs + 8 + e_len])
    want_cfg = b"avcC" if e_typ in (b"avc1", b"avc3") else b"hvcC"
    cfg_payload = None
    for c_typ, c_bs, c_be, _, _ in _mp4_iter_boxes(entry_bytes, 86, len(entry_bytes)):
        if c_typ == want_cfg:
            cfg_payload = bytes(entry_bytes[c_bs:c_be])
            break
    if not cfg_payload:
        return None
    if e_typ == b"hev1":
        entry_bytes[4:8] = b"hvc1"
        e_typ = b"hvc1"
    if want_cfg == b"avcC" and len(cfg_payload) >= 4:
        codec_str = "avc1.%02x%02x%02x" % (cfg_payload[1], cfg_payload[2], cfg_payload[3])
    else:
        codec_str = e_typ.decode("ascii", "ignore")
    if width_fp == 0 or height_fp == 0:
        w16, h16 = struct.unpack_from(">HH", entry_bytes, 32)
        if w16 > 0 and h16 > 0:
            width_fp, height_fp = w16 << 16, h16 << 16
    stsd_box = _mp4_box(b"stsd", struct.pack(">II", 0, 1) + bytes(entry_bytes))

    # 2) stsz: 帧大小表
    z_bs, z_be = stbl_boxes[b"stsz"]
    if z_be - z_bs < 12:
        return None
    uniform_sz, sample_count = struct.unpack_from(">II", moov_buf, z_bs + 4)
    if sample_count < 1 or sample_count > 300000:
        return None
    if uniform_sz != 0:
        sizes = array.array("I", [uniform_sz]) * sample_count
    else:
        if z_bs + 12 + sample_count * 4 > z_be:
            return None
        sizes = array.array("I", struct.unpack_from(">%dI" % sample_count, moov_buf, z_bs + 12))

    # 3) stts: 解码时长表
    t_bs, t_be = stbl_boxes[b"stts"]
    if t_be - t_bs < 8:
        return None
    t_cnt = struct.unpack_from(">I", moov_buf, t_bs + 4)[0]
    if t_bs + 8 + t_cnt * 8 > t_be:
        return None
    durs = array.array("I")
    for i in range(t_cnt):
        cnt, delta = struct.unpack_from(">II", moov_buf, t_bs + 8 + i * 8)
        rem = sample_count - len(durs)
        if rem <= 0:
            break
        if cnt > rem:
            cnt = rem
        if cnt > 0:
            durs.extend([delta] * cnt)
    if len(durs) != sample_count:
        return None
    # 特斯拉原片末帧 stts delta 常为 0；CMAF / iOS ManagedMediaSource 要求帧时长 > 0，
    # 末帧按前一非零帧时长补齐（异常中间 0 帧保底 1 tick），确保 DTS 严格递增。
    last_nz = 0
    for i in range(sample_count):
        dv = durs[i]
        if dv > 0:
            last_nz = dv
        else:
            durs[i] = last_nz if (i == sample_count - 1 and last_nz > 0) else 1

    # 4) ctts (可选): 渲染偏移表 (B 帧视频)
    cto = None
    if b"ctts" in stbl_boxes:
        c_bs, c_be = stbl_boxes[b"ctts"]
        if c_be - c_bs < 8:
            return None
        c_ver = moov_buf[c_bs]
        c_cnt = struct.unpack_from(">I", moov_buf, c_bs + 4)[0]
        if c_bs + 8 + c_cnt * 8 > c_be:
            return None
        c_fmt = ">Ii" if c_ver == 1 else ">II"
        cto_arr = array.array("i")
        has_nonzero = False
        for i in range(c_cnt):
            cnt, val = struct.unpack_from(c_fmt, moov_buf, c_bs + 8 + i * 8)
            if val > 0x7FFFFFFF or val < -0x80000000:
                return None
            rem = sample_count - len(cto_arr)
            if rem <= 0:
                break
            if cnt > rem:
                cnt = rem
            if cnt > 0:
                if val != 0:
                    has_nonzero = True
                cto_arr.extend([val] * cnt)
        if len(cto_arr) != sample_count:
            return None
        if has_nonzero:
            cto = cto_arr

    # 5) stco / co64 + stsc: 每帧精确文件偏移
    if b"co64" in stbl_boxes:
        o_bs, o_be = stbl_boxes[b"co64"]
        if o_be - o_bs < 8:
            return None
        o_cnt = struct.unpack_from(">I", moov_buf, o_bs + 4)[0]
        if o_cnt < 1 or o_bs + 8 + o_cnt * 8 > o_be:
            return None
        chunk_offsets = struct.unpack_from(">%dQ" % o_cnt, moov_buf, o_bs + 8)
    else:
        o_bs, o_be = stbl_boxes[b"stco"]
        if o_be - o_bs < 8:
            return None
        o_cnt = struct.unpack_from(">I", moov_buf, o_bs + 4)[0]
        if o_cnt < 1 or o_bs + 8 + o_cnt * 4 > o_be:
            return None
        chunk_offsets = struct.unpack_from(">%dI" % o_cnt, moov_buf, o_bs + 8)

    sc_bs, sc_be = stbl_boxes[b"stsc"]
    if sc_be - sc_bs < 8:
        return None
    sc_cnt = struct.unpack_from(">I", moov_buf, sc_bs + 4)[0]
    if sc_cnt < 1 or sc_bs + 8 + sc_cnt * 12 > sc_be:
        return None
    stsc_entries = [
        struct.unpack_from(">III", moov_buf, sc_bs + 8 + i * 12)
        for i in range(sc_cnt)
    ]
    offsets = array.array("Q", [0]) * sample_count
    s_idx = 0
    n_chunks = len(chunk_offsets)
    for k, (first_c, spc, _sdi) in enumerate(stsc_entries):
        if first_c < 1 or spc < 1:
            return None
        c_start = first_c - 1
        c_end = (stsc_entries[k + 1][0] - 1) if (k + 1 < sc_cnt) else n_chunks
        if c_start > c_end or c_end > n_chunks:
            return None
        for ci in range(c_start, c_end):
            off = chunk_offsets[ci]
            for _ in range(spc):
                if s_idx >= sample_count:
                    break
                sz = sizes[s_idx]
                if off + sz > size:
                    return None
                offsets[s_idx] = off
                off += sz
                s_idx += 1
            if s_idx >= sample_count:
                break
        if s_idx >= sample_count:
            break
    if s_idx != sample_count:
        return None

    # 6) stss: 关键帧表 (无 stss 代表全关键帧)
    if b"stss" in stbl_boxes:
        k_bs, k_be = stbl_boxes[b"stss"]
        if k_be - k_bs < 8:
            return None
        k_cnt = struct.unpack_from(">I", moov_buf, k_bs + 4)[0]
        if k_cnt < 1 or k_bs + 8 + k_cnt * 4 > k_be:
            return None
        raw_sync = struct.unpack_from(">%dI" % k_cnt, moov_buf, k_bs + 8)
        sync_indices = sorted({s - 1 for s in raw_sync if 1 <= s <= sample_count})
        if not sync_indices:
            return None
        if sync_indices[0] > 0:
            # 特斯拉车机偶发在 GOP 中间切分 1 分钟文件（如 stss[0]=18，片头带 ~0.5s 无参考帧的孤儿 P 帧）。
            # 跳过片头不可解码的孤儿 P 帧并将其时长并入首个真实关键帧，确保首片从 tfdt=0 合法 IDR 起播无空洞，
            # 同时后续所有帧与其余三路镜头保持精确时间轴对齐，不再误退 415 整文件直读。
            first_sync = sync_indices[0]
            lead_ticks = 0
            for si in range(first_sync):
                lead_ticks += durs[si]
            if lead_ticks > int(round(5.0 * timescale)) or durs[first_sync] + lead_ticks > 0xFFFFFFFF:
                return None
            durs[first_sync] += lead_ticks
        sync_set = frozenset(sync_indices)
    else:
        sync_indices = list(range(sample_count))
        sync_set = None

    # 7) 按关键帧边界聚合 ~ORIG_HLS_TARGET_SEC (默认 1.5s) 切片，尾部 <0.35s 并入前片
    gops = []
    dts = 0
    n_gops = len(sync_indices)
    for gi in range(n_gops):
        g0 = sync_indices[gi]
        g1 = sync_indices[gi + 1] if (gi + 1 < n_gops) else sample_count
        gdur = 0
        for si in range(g0, g1):
            gdur += durs[si]
        gops.append((g0, g1, dts, gdur))
        dts += gdur
    total_ticks = dts
    if total_ticks <= 0:
        return None
    target_ticks = max(1, int(round(ORIG_HLS_TARGET_SEC * timescale)))
    min_tail_ticks = max(1, int(round(0.35 * timescale)))
    segments = []
    seg_s0, seg_s1, seg_dts, seg_dur = gops[0]
    for g0, g1, _gdts, gdur in gops[1:]:
        if seg_dur >= target_ticks:
            segments.append((seg_s0, seg_s1, seg_dts, seg_dur))
            seg_s0, seg_s1, seg_dts, seg_dur = g0, g1, _gdts, gdur
        else:
            seg_s1 = g1
            seg_dur += gdur
    if segments and seg_dur < min_tail_ticks:
        p0, _p1, pdts, pdur = segments[-1]
        segments[-1] = (p0, seg_s1, pdts, pdur + seg_dur)
    else:
        segments.append((seg_s0, seg_s1, seg_dts, seg_dur))

    # 8) 预构造 CMAF init.mp4 (ftyp + empty moov + mvex/trex)
    ftyp = _mp4_box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso5iso6mp41cmfc")
    mvhd = _mp4_box(
        b"mvhd",
        struct.pack(">IIIIIIH10s", 0, 0, 0, timescale, 0, 0x00010000, 0x0100, b"\x00" * 10)
        + _MP4_IDENTITY_MATRIX
        + b"\x00" * 24
        + struct.pack(">I", 2),
    )
    tkhd = _mp4_box(
        b"tkhd",
        struct.pack(">IIIIII8sHHHH", 3, 0, 0, 1, 0, 0, b"\x00" * 8, 0, 0, 0, 0)
        + tkhd_matrix
        + struct.pack(">II", width_fp, height_fp),
    )
    mdhd = _mp4_box(b"mdhd", struct.pack(">IIIIIHH", 0, 0, 0, timescale, 0, 0x55C4, 0))
    hdlr = _mp4_box(b"hdlr", struct.pack(">II4s12s", 0, 0, b"vide", b"\x00" * 12) + b"VideoHandler\x00")
    vmhd = _mp4_box(b"vmhd", struct.pack(">IHHHH", 1, 0, 0, 0, 0))
    dinf = _mp4_box(b"dinf", _mp4_box(b"dref", struct.pack(">II", 0, 1) + _mp4_box(b"url ", struct.pack(">I", 1))))
    stbl = _mp4_box(
        b"stbl",
        stsd_box
        + _mp4_box(b"stts", struct.pack(">II", 0, 0))
        + _mp4_box(b"stsc", struct.pack(">II", 0, 0))
        + _mp4_box(b"stsz", struct.pack(">III", 0, 0, 0))
        + _mp4_box(b"stco", struct.pack(">II", 0, 0)),
    )
    minf = _mp4_box(b"minf", vmhd + dinf + stbl)
    mdia = _mp4_box(b"mdia", mdhd + hdlr + minf)
    trak = _mp4_box(b"trak", tkhd + mdia)
    mvex = _mp4_box(b"mvex", _mp4_box(b"trex", struct.pack(">IIIIII", 0, 1, 1, 0, 0, 0)))
    init_bytes = ftyp + _mp4_box(b"moov", mvhd + trak + mvex)

    return _OrigHlsIndex(
        rev, timescale, total_ticks, codec_str, init_bytes,
        sizes, durs, offsets, cto, sync_set, segments,
    )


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
    """按切片索引直读原片 mdat 对应字节，零转码封装为标准 CMAF styp+moof+mdat 分片。"""
    start_idx, end_idx, base_dts, _dur_ticks = idx.segments[seg_idx]
    count = end_idx - start_idx
    sizes = idx.sizes
    durs = idx.durs
    offsets = idx.offsets
    cto = idx.cto
    sync_set = idx.sync_set

    has_cto = False
    cto_signed = False
    if cto is not None:
        for i in range(start_idx, end_idx):
            cv = cto[i]
            if cv != 0:
                has_cto = True
                if cv < 0:
                    cto_signed = True
                    break

    styp = _mp4_box(b"styp", b"msdh" + struct.pack(">I", 0) + b"msdhmsixcmfc")
    mfhd = _mp4_box(b"mfhd", struct.pack(">II", 0, seg_idx + 1))
    tfhd = _mp4_box(b"tfhd", struct.pack(">II", 0x020000, 1))
    tfdt = _mp4_box(b"tfdt", struct.pack(">IQ", 0x01000000, base_dts))

    trun_flags = 0x000001 | 0x000100 | 0x000200 | 0x000400 | (0x000800 if has_cto else 0)
    trun_ver = 1 if cto_signed else 0
    entry_size = 16 if has_cto else 12
    trun_box_len = 20 + count * entry_size
    traf_box_len = 8 + len(tfhd) + len(tfdt) + trun_box_len
    moof_box_len = 8 + len(mfhd) + traf_box_len
    data_offset = moof_box_len + 8

    trun_buf = bytearray(trun_box_len)
    struct.pack_into(">I4sIIi", trun_buf, 0, trun_box_len, b"trun", (trun_ver << 24) | trun_flags, count, data_offset)
    pos = 20
    if has_cto:
        efmt = ">IIIi" if cto_signed else ">IIII"
        for i in range(start_idx, end_idx):
            sflags = 0x02000000 if (sync_set is None or i in sync_set) else 0x01010000
            struct.pack_into(efmt, trun_buf, pos, durs[i], sizes[i], sflags, cto[i])
            pos += 16
    else:
        for i in range(start_idx, end_idx):
            sflags = 0x02000000 if (sync_set is None or i in sync_set) else 0x01010000
            struct.pack_into(">III", trun_buf, pos, durs[i], sizes[i], sflags)
            pos += 12

    moof = _mp4_box(b"moof", mfhd + _mp4_box(b"traf", tfhd + tfdt + bytes(trun_buf)))

    # 合并连续字节区间: TeslaCam stco_cnt=1 时整个分片合并为 1 次 seek + 1 次顺序 read
    runs = []
    total_payload = 0
    cur_off = -1
    cur_len = 0
    for i in range(start_idx, end_idx):
        off = offsets[i]
        sz = sizes[i]
        total_payload += sz
        if cur_len > 0 and off == cur_off + cur_len:
            cur_len += sz
        else:
            if cur_len > 0:
                runs.append((cur_off, cur_len))
            cur_off = off
            cur_len = sz
    if cur_len > 0:
        runs.append((cur_off, cur_len))

    chunks = [styp, moof, struct.pack(">I4s", 8 + total_payload, b"mdat")]
    for run_off, run_len in runs:
        raw_stream.seek(run_off)
        buf = raw_stream.read(run_len)
        if len(buf) != run_len:
            raise OSError("short read building orig-hls segment")
        chunks.append(buf)
    return b"".join(chunks)


def _orig_hls_playlist(idx, file_url, watch="", at=0.0):
    fields = {"file": file_url, "rev": idx.rev}
    if watch:
        fields["watch"] = watch
    base_q = urllib.parse.urlencode(fields)
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:7",
        "#EXT-X-PLAYLIST-TYPE:VOD",
        "#EXT-X-TARGETDURATION:%d" % idx.target_duration,
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-INDEPENDENT-SEGMENTS",
    ]
    if at and at > 0.0:
        clamped = max(0.0, min(float(at), max(0.0, idx.duration - 0.01)))
        if clamped > 0.0:
            lines.append("#EXT-X-START:TIME-OFFSET=%.4f,PRECISE=YES" % clamped)
    lines.append('#EXT-X-MAP:URI="init.mp4?%s"' % base_q)
    ts = float(idx.timescale)
    for seg_i, (_s0, _s1, _dts, dur_ticks) in enumerate(idx.segments):
        lines.append("#EXTINF:%.6f," % (dur_ticks / ts))
        lines.append("part.m4s?%s&seg=%d" % (base_q, seg_i))
    lines.append("#EXT-X-ENDLIST")
    return ("\n".join(lines) + "\n").encode("utf-8")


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
    """只读按 exFAT 规范走一遍目录树。
    返回 (引用簇集合, 位图簇链, FAT 数组, 几何 dict)。
    任何结构异常直接抛出 —— 调用方放弃本次操作, 绝不带着疑问写盘。"""
    volume = exfat_volume.detect_volume(fd)
    # The optional raw metadata writer has only been validated for bare volumes.
    if volume['offset']:
        raise ValueError('分区镜像不支持空间回收')
    vbr = exfat_volume.read_volume(fd, volume, 512, 0)
    g = {
        "bps": 1 << vbr[108],
        "spc": 1 << vbr[109],
        "fat_off": struct.unpack_from("<I", vbr, 80)[0],
        "fat_len": struct.unpack_from("<I", vbr, 84)[0],
        "heap_off": struct.unpack_from("<I", vbr, 88)[0],
        "cl_cnt": struct.unpack_from("<I", vbr, 92)[0],
        "root_cl": struct.unpack_from("<I", vbr, 96)[0],
    }
    g["csz"] = g["bps"] * g["spc"]
    g["cl_max"] = g["cl_cnt"] + 2
    fat_raw = os.pread(fd, g["fat_len"] * g["bps"], g["fat_off"] * g["bps"])
    if len(fat_raw) < g["fat_len"] * g["bps"]:
        raise ValueError("short FAT")
    fat = struct.unpack("<%dI" % (len(fat_raw) // 4), fat_raw)

    def rd_cl(c):
        if c < 2 or c >= g["cl_max"]:
            raise ValueError("cluster out of range: %d" % c)
        d = os.pread(fd, g["csz"], (g["heap_off"] + (c - 2) * g["spc"]) * g["bps"])
        if len(d) < g["csz"]:
            raise ValueError("short cluster read")
        return d

    def chain(c):
        out, seen = [], set()
        while 2 <= c < g["cl_max"]:
            if c in seen:
                raise ValueError("FAT loop at %d" % c)
            seen.add(c)
            out.append(c)
            nxt = fat[c]
            if nxt >= 0xFFFFFFF7:
                return out
            if nxt < 2:
                raise ValueError("broken chain at %d" % c)
            c = nxt
        raise ValueError("chain out of range")

    refs = set()

    def add_entry(clusters):
        for c in clusters:
            if not (2 <= c < g["cl_max"]):
                raise ValueError("ref cluster out of range: %d" % c)
        refs.update(clusters)

    def walk_dir(cl, nochain, size, depth):
        """遍历一个目录: 记录自身占用 + 解析里面的文件/子目录"""
        if depth > 8:
            raise ValueError("dir nesting too deep")
        if nochain:
            n = max(1, (size + g["csz"] - 1) // g["csz"])
            if cl + n > g["cl_max"]:
                raise ValueError("no-chain dir beyond volume")
            cls = list(range(cl, cl + n))
        else:
            cls = chain(cl)
        add_entry(cls)
        data = b"".join(rd_cl(c) for c in cls)
        i = 0
        while i + 32 <= len(data):
            t = data[i]
            if t == 0:
                break
            if t in (0x81, 0x82, 0x83):     # 位图/大小写表/卷标只在根目录出现, 单项即完
                i += 32
                continue
            if t == 0x85:                    # 活着的文件/目录项集
                nsec = data[i + 1]
                end = i + 32 * (1 + nsec)
                if nsec < 2 or end > len(data):
                    raise ValueError("bad entry set")
                raw = data[i:end]
                attrs = struct.unpack_from("<H", raw, 4)[0]
                fc, dl, noch = 0, 0, False
                for j in range(nsec):
                    sec = raw[32 * (1 + j):32 * (2 + j)]
                    st = sec[0]
                    if st == 0xC0:
                        noch = bool(sec[1] & 0x02)
                        fc = struct.unpack_from("<I", sec, 20)[0]
                        dl = struct.unpack_from("<Q", sec, 24)[0]
                    elif st == 0xC1:
                        pass                # 名字内容不影响簇引用
                if attrs & 0x10:            # 子目录
                    walk_dir(fc, noch, dl, depth + 1)
                else:                       # 文件
                    n = (dl + g["csz"] - 1) // g["csz"]
                    if fc and n:
                        if noch:
                            if fc + n > g["cl_max"]:
                                raise ValueError("no-chain file beyond volume")
                            add_entry(range(fc, fc + n))
                        else:
                            add_entry(chain(fc))
                i = end
            else:
                i += 32                     # 死项/未知项: 车机自己的删除标记, 不碰
    # 根目录单独走一遍: 先抽出位图/大小写表两个元数据文件的簇链
    root_cls = chain(g["root_cl"])
    add_entry(root_cls)
    root_data = b"".join(rd_cl(c) for c in root_cls)
    bm_cls = up_cls = None
    i = 0
    while i + 32 <= len(root_data):
        t = root_data[i]
        if t == 0:
            break
        if t in (0x81, 0x82):
            cl = struct.unpack_from("<I", root_data, i + 20)[0]
            if t == 0x81:
                bm_cls = cl
            else:
                up_cls = cl
            i += 32
            continue
        if t == 0x83:
            i += 32
            continue
        if t == 0x85:
            nsec = root_data[i + 1]
            end = i + 32 * (1 + nsec)
            if nsec < 2 or end > len(root_data):
                raise ValueError("bad root entry set")
            raw = root_data[i:end]
            attrs = struct.unpack_from("<H", raw, 4)[0]
            fc, dl, noch = 0, 0, False
            for j in range(nsec):
                sec = raw[32 * (1 + j):32 * (2 + j)]
                st = sec[0]
                if st == 0xC0:
                    noch = bool(sec[1] & 0x02)
                    fc = struct.unpack_from("<I", sec, 20)[0]
                    dl = struct.unpack_from("<Q", sec, 24)[0]
            if attrs & 0x10:
                walk_dir(fc, noch, dl, 1)
            else:
                n = (dl + g["csz"] - 1) // g["csz"]
                if fc and n:
                    if noch:
                        if fc + n > g["cl_max"]:
                            raise ValueError("no-chain file beyond volume")
                        add_entry(range(fc, fc + n))
                    else:
                        add_entry(chain(fc))
            i = end
        else:
            i += 32
    if bm_cls is None or up_cls is None:
        raise ValueError("root missing bitmap/upcase entry")
    bm_chain = chain(bm_cls)
    up_chain = chain(up_cls)
    refs.update(bm_chain)
    refs.update(up_chain)
    return refs, bm_chain, fat, g


def _exf_bitmap_bytes(fd, bm_chain, g):
    data = b"".join(os.pread(fd, g["csz"], (g["heap_off"] + (c - 2) * g["spc"]) * g["bps"])
                    for c in bm_chain)
    if len(data) < len(bm_chain) * g["csz"]:
        raise ValueError("short bitmap read")
    return data


def _exf_orphan_count(bm_data, refs, g):
    """位图标记了、但目录树没引用的簇数"""
    n = 0
    cl_max = g["cl_max"]
    for c in range(2, cl_max):
        if (bm_data[(c - 2) >> 3] >> ((c - 2) & 7)) & 1 and c not in refs:
            n += 1
    return n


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
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def archive_delete_file(path):
    with _storage_edit_lock:
        check_recording_write([path])
        os.remove(path)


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
                raw = sock.recv(256)
                try:
                    msg = json.loads(raw)
                    clip, ready_at = msg["clip"], float(msg["ready_at"])
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}", clip) or not math.isfinite(ready_at):
                        continue
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue
                IMAGE_INDEX.invalidate()
                with _live_ready:
                    if _live_ready_notice is None or clip > _live_ready_notice[0]:
                        _live_ready_notice = (clip, ready_at)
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


def _proc_running(needle):
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open("/proc/%s/cmdline" % pid, "rb") as f:
                    if needle.encode() in f.read():
                        return True
            except Exception:
                continue
    except Exception:
        pass
    return False


_ARC_SIZE_CACHE = {"t": None, "v": 0}
_ARC_SIZE_LOCK = threading.Lock()

_BITCOUNT = bytes(bin(i).count("1") for i in range(256))
_IMG_USED_CACHE = {"t": 0.0, "path": "", "v": None}


def _exfat_used(path):
    """exFAT 镜像里「实际写入」了多少字节 = 已分配簇 × 簇大小。

    镜像文件是预分配的 (st_blocks ≈ 标称容量), 用宿主盘上的占用来画进度条会一直是
    100%, 所以这里读卷内 Allocation Bitmap (根目录里 type=0x81 的目录项) 数已用簇。
    位图只覆盖簇堆, 通常几十~几百 KB, 读一次几毫秒。失败返回 None 交给上层兜底。
    """
    now = time.time()
    v = None
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
        volume = exfat_volume.detect_volume(fd)
        if (_IMG_USED_CACHE['v'] is not None and _IMG_USED_CACHE['path'] == path and
                _IMG_USED_CACHE.get('identity') == volume['identity'] and
                now - _IMG_USED_CACHE['t'] < 60):
            return _IMG_USED_CACHE['v']
        def read_at(size, offset):
            return exfat_volume.read_volume(fd, volume, size, offset)
        vbr = read_at(512, 0)
        if len(vbr) >= 512 and vbr[3:11] == b"EXFAT   ":
            bps = 1 << vbr[108]
            csize = bps << vbr[109]
            heap = struct.unpack_from("<I", vbr, 88)[0] * bps
            ccnt = struct.unpack_from("<I", vbr, 92)[0]
            root = struct.unpack_from("<I", vbr, 96)[0]
            fat_off = struct.unpack_from("<I", vbr, 80)[0]
            fat_len = struct.unpack_from("<I", vbr, 84)[0]
            nfats = vbr[110]
            flags = struct.unpack_from("<H", vbr, 106)[0]
            fat_at = (fat_off + (fat_len if (nfats > 1 and (flags & 0x1)) else 0)) * bps
            hi = ccnt + 2

            def nextc(c):
                e = read_at(4, fat_at + c * 4)
                return struct.unpack("<I", e)[0] if len(e) == 4 else 0xFFFFFFFF

            # 根目录簇链里找 Allocation Bitmap 目录项
            bm_cl = bm_len = 0
            c, guard = root, 0
            while 2 <= c < hi and guard < 8192 and not bm_cl:
                buf = read_at(csize, heap + (c - 2) * csize)
                if not buf:
                    break
                for i in range(0, len(buf) - 31, 32):
                    et = buf[i]
                    if et == 0x00:
                        break
                    if et == 0x81:
                        bm_cl = struct.unpack_from("<I", buf, i + 20)[0]
                        bm_len = struct.unpack_from("<Q", buf, i + 24)[0]
                        break
                c = nextc(c)
                guard += 1
                if c >= 0xFFFFFFF7:
                    break
            if bm_cl:
                need = min((ccnt + 7) // 8, bm_len or (ccnt + 7) // 8)
                got, c, guard = 0, bm_cl, 0
                used = 0
                while got < need and 2 <= c < hi and guard < 65536:
                    n = min(csize, need - got)
                    buf = read_at(n, heap + (c - 2) * csize)
                    if not buf:
                        break
                    for b in buf:
                        used += _BITCOUNT[b]
                    got += len(buf)
                    c = nextc(c)
                    guard += 1
                    if c >= 0xFFFFFFF7:
                        break
                if got:
                    v = used * csize
    except Exception:
        v = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    # 只在成功时缓存, 解析失败下次再试 (可能是镜像还没建好)
    if v is not None:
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


def live_status():
    """车机在线只读同步的健康状态 (给页面显示心跳)"""
    running = _proc_running(LIVE_SCRIPT)
    pending = 0
    try:
        with open(LIVE_STATE) as f:
            pending = len(json.load(f).get("__pending__", {}))
    except Exception:
        pass
    ago, last = None, ""
    try:
        st = os.stat(LIVE_LOG)
        ago = int(time.time() - st.st_mtime)
        with open(LIVE_LOG, "rb") as f:
            f.seek(max(0, st.st_size - 2048))
            lines = [l for l in f.read().decode("utf-8", "replace").splitlines() if l.strip()]
        for line in reversed(lines):
            if "已同步" in line or "实时片段就绪" in line:
                last = line.split("] ", 1)[-1]
                break
        if not last and lines:
            last = lines[-1].split("] ", 1)[-1]
    except Exception:
        pass
    card_st = storage_card_state_code()
    return {"running": running, "pending": pending, "ago": ago, "last": last,
            "disk": disk_usage(), "sys": sys_status(),
            "storage_ready": card_st == "ready", "storage_state": card_st}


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
# 限制单路流媒体 socket 发送缓冲 (Linux 内核会翻倍到 ~256KB): 防止 4 路并发原画把 txQ 顶到 5MB+ 造成 bufferbloat 与切段废读
MEDIA_SNDBUF = int(os.environ.get("TSF_MEDIA_SNDBUF", str(131072)))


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
                                "-ss", ss, "-i", inp, "-frames:v", "1",
                                "-vf", vf, "-q:v", str(q), tmp],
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
RES_SCALE = {"360p": (480, 352, 320), "480p": (640, 480, 500), "720p": (960, 720, 900)}  # 宽,高(16对齐),kbps
# 编码参数版本号: 参与缓存 key。改码率/帧率/同步管道等参数时 +1, 旧缓存自动失效重新生成。
RES_ENC_VER = "4"   # v4: 单进程零拷贝 vpu_transcode（真 PTS 透传、0 管道、90kHz 精确 VFR fMP4）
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
    try:
        now = time.time()
        files = []
        total = 0
        with os.scandir(RES_DIR) as it:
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
        if total <= RES_MAX:
            return
        files.sort(key=lambda item: item[0])
        for _mtime, sz, path in files:
            if total <= RES_MAX:
                break
            try:
                os.unlink(path)
                total -= sz
            except OSError:
                pass
    except Exception:
        pass


def schedule_res_cleanup():
    """Run cache cleanup asynchronously so scanning thousands of parts never stalls Q_SEM."""
    global _res_cleanup_running, _res_cleanup_last
    now = time.monotonic()
    with _res_cleanup_lock:
        if _res_cleanup_running:
            return
        active_play = MEDIA_ACTIVE[0] > 0 or USER_TRANS[0] > 0 or _part_running > 0
        cooldown = 300.0 if active_play else 120.0
        if now - _res_cleanup_last < cooldown:
            return
        _res_cleanup_running = True
        _res_cleanup_last = now

    def _run():
        global _res_cleanup_running
        try:
            res_cleanup()
        finally:
            with _res_cleanup_lock:
                _res_cleanup_running = False

    threading.Thread(target=_run, daemon=True).start()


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
    """Return True when /tmp is a writable tmpfs mount with >= 256 MB total capacity."""
    if _PREVIEW_TMPFS_INFO["checked"]:
        return _PREVIEW_TMPFS_INFO["ok"]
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
    _PREVIEW_TMPFS_INFO.update({"checked": True, "ok": ok, "total_mb": total_mb})
    return ok


def preview_cache_dir():
    """Return directory for transient 1s preview segments (.m4s/.ts/per-clip init).

    Uses RAM tmpfs (/tmp/tsf-preview-cache) on real Linux/OpenWrt devices when RES_DIR lives
    on persistent storage, and falls back to RES_DIR on Windows or tempdir-based unit tests
    unless PREVIEW_CACHE_DIR is explicitly configured.
    """
    if PREVIEW_CACHE_DIR:
        return os.path.abspath(PREVIEW_CACHE_DIR)
    if (os.name == "posix" and RES_DIR and not _path_under(RES_DIR, "/tmp")
            and not _path_under(RES_DIR, "/var/tmp") and _tmpfs_preview_eligible()):
        return _PREVIEW_TMPFS_DEFAULT
    return RES_DIR


def _preview_using_ram(pdir=None):
    target = pdir if pdir is not None else preview_cache_dir()
    if not target or not RES_DIR:
        return False
    return os.path.abspath(target) != os.path.abspath(RES_DIR)


def _preview_cache_budget_bytes(pdir=None):
    """Compute adaptive RAM cache byte cap (cached 2s to avoid per-part /proc & statvfs I/O)."""
    target = pdir if pdir is not None else preview_cache_dir()
    if not _preview_using_ram(target):
        return RES_MAX
    if PREVIEW_CACHE_MAX_BYTES > 0:
        return int(PREVIEW_CACHE_MAX_BYTES)
    now = time.monotonic()
    key = (os.path.abspath(target), PREVIEW_CACHE_MAX_MB, PREVIEW_CACHE_LOW_MB)
    if _PREVIEW_BUDGET_CACHE["key"] == key and now - _PREVIEW_BUDGET_CACHE["t"] < 2.0 and _PREVIEW_BUDGET_CACHE["val"] > 0:
        return _PREVIEW_BUDGET_CACHE["val"]
    max_mb = max(24, int(PREVIEW_CACHE_MAX_MB))
    low_mb = max(24, min(max_mb, int(PREVIEW_CACHE_LOW_MB)))
    cap_mb = max_mb
    if os.name == "posix":
        avail_mb = _mem_available_kb() // 1024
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
    _PREVIEW_BUDGET_CACHE.update({"t": now, "key": key, "val": val})
    return val


def _preview_lru_trim(pdir=None, max_bytes=None):
    """Evict oldest RAM preview segments until total bytes <= budget; unlinks outside the lock."""
    target = pdir if pdir is not None else preview_cache_dir()
    if not _preview_using_ram(target):
        return 0
    budget = int(max_bytes) if max_bytes is not None else _preview_cache_budget_bytes(target)
    min_keep = 1 if (PREVIEW_CACHE_MAX_BYTES > 0 or max_bytes is not None) else _PREVIEW_LRU_MIN_KEEP
    victims = []
    with _PREVIEW_LRU_LOCK:
        while _PREVIEW_LRU_BYTES[0] > budget and len(_PREVIEW_LRU) > min_keep:
            v_path, v_sz = _PREVIEW_LRU.popitem(last=False)
            _PREVIEW_LRU_BYTES[0] = max(0, _PREVIEW_LRU_BYTES[0] - v_sz)
            victims.append(v_path)
    for vp in victims:
        try:
            os.unlink(vp)
        except OSError:
            pass
    return len(victims)


def _preview_lru_evict_fraction(frac=0.5):
    """Emergency eviction (e.g. on ENOSPC) dropping the oldest fraction of RAM preview segments."""
    victims = []
    with _PREVIEW_LRU_LOCK:
        drop_n = max(1, int(len(_PREVIEW_LRU) * frac))
        while drop_n > 0 and len(_PREVIEW_LRU) > 4:
            v_path, v_sz = _PREVIEW_LRU.popitem(last=False)
            _PREVIEW_LRU_BYTES[0] = max(0, _PREVIEW_LRU_BYTES[0] - v_sz)
            victims.append(v_path)
            drop_n -= 1
    for vp in victims:
        try:
            os.unlink(vp)
        except OSError:
            pass
    return len(victims)


def _preview_lru_seed(pdir):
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
    with _PREVIEW_LRU_LOCK:
        if _PREVIEW_LRU_DIR[0] != norm_dir:
            _PREVIEW_LRU.clear()
            _PREVIEW_LRU_BYTES[0] = 0
            _PREVIEW_LRU_DIR[0] = norm_dir
        for _mtime, sz, path in entries:
            if path not in _PREVIEW_LRU:
                _PREVIEW_LRU[path] = sz
                _PREVIEW_LRU_BYTES[0] += sz
    _preview_lru_trim(norm_dir)


def _ensure_preview_cache_dir():
    """Return active preview cache dir, creating it and seeding the RAM LRU ledger once if needed."""
    pdir = preview_cache_dir()
    if not pdir:
        return RES_DIR
    norm_dir = os.path.abspath(pdir)
    need_seed = False
    if _preview_using_ram(norm_dir):
        with _PREVIEW_LRU_LOCK:
            need_seed = (_PREVIEW_LRU_DIR[0] != norm_dir)
    if need_seed or not os.path.isdir(norm_dir):
        try:
            os.makedirs(norm_dir, exist_ok=True)
        except OSError:
            return RES_DIR
    if need_seed:
        _preview_lru_seed(norm_dir)
    return norm_dir if _preview_using_ram(norm_dir) else pdir


def _preview_lru_record(path, size, pdir=None):
    """O(1) record of a newly published RAM preview segment and immediate LRU cap enforcement."""
    ap = os.path.abspath(path)
    target_dir = os.path.abspath(pdir) if pdir is not None else os.path.dirname(ap)
    if not _preview_using_ram(target_dir):
        return
    sz = max(0, int(size or 0))
    with _PREVIEW_LRU_LOCK:
        if _PREVIEW_LRU_DIR[0] != target_dir:
            _PREVIEW_LRU.clear()
            _PREVIEW_LRU_BYTES[0] = 0
            _PREVIEW_LRU_DIR[0] = target_dir
        old = _PREVIEW_LRU.get(ap)
        if old is not None:
            _PREVIEW_LRU_BYTES[0] = max(0, _PREVIEW_LRU_BYTES[0] - old)
        _PREVIEW_LRU[ap] = sz
        _PREVIEW_LRU.move_to_end(ap)
        _PREVIEW_LRU_BYTES[0] += sz
    _preview_lru_trim(target_dir)


def _preview_lru_touch(path, size=0, pdir=None):
    """O(1) MRU refresh on cache hit so actively played/scrubbed segments stay warm."""
    ap = os.path.abspath(path)
    target_dir = os.path.abspath(pdir) if pdir is not None else os.path.dirname(ap)
    if not _preview_using_ram(target_dir):
        return
    with _PREVIEW_LRU_LOCK:
        if _PREVIEW_LRU_DIR[0] != target_dir:
            return
        if ap in _PREVIEW_LRU:
            _PREVIEW_LRU.move_to_end(ap)
        elif size > 0:
            _PREVIEW_LRU[ap] = int(size)
            _PREVIEW_LRU_BYTES[0] += int(size)


def _preview_lru_remove(path, pdir=None):
    """O(1) removal from RAM LRU ledger when a corrupt segment is unlinked."""
    ap = os.path.abspath(path)
    target_dir = os.path.abspath(pdir) if pdir is not None else os.path.dirname(ap)
    if not _preview_using_ram(target_dir):
        return
    with _PREVIEW_LRU_LOCK:
        old = _PREVIEW_LRU.pop(ap, None)
        if old is not None:
            _PREVIEW_LRU_BYTES[0] = max(0, _PREVIEW_LRU_BYTES[0] - old)


def _is_legacy_preview_disk_file(name):
    """True for transient preview fragments left in RES_DIR before RAM tmpfs tiering.

    Strictly preserves global shared HW init (sentry-6-init-hw-*.mp4), prewarmed whole-file
    MP4s (<md5>.mp4), push videos (push-*.mp4), and watermark subtitles (wm-*.ass).
    """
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


def _purge_legacy_disk_preview_parts(target_dir=None, throttle=True, initial_delay=0.0):
    """Gently remove legacy transient preview fragments from persistent RES_DIR after RAM migration."""
    d = target_dir if target_dir is not None else RES_DIR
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
                if not _is_legacy_preview_disk_file(name):
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if throttle:
                    while MEDIA_ACTIVE[0] > 0 or USER_TRANS[0] > 0 or _part_running > 0:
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


def _start_legacy_preview_purge(initial_delay=8.0):
    """Launch gentle one-time background purge of legacy disk preview parts when RAM tmpfs is active."""
    if not _preview_using_ram():
        return False
    target_dir = os.path.abspath(RES_DIR) if RES_DIR else ""
    if not target_dir or not os.path.isdir(target_dir):
        return False
    with _LEGACY_PURGE_LOCK:
        if _LEGACY_PURGE_RUNNING[0] or target_dir in _LEGACY_PURGE_DONE_DIRS:
            return False
        _LEGACY_PURGE_RUNNING[0] = True

    def _worker():
        try:
            _purge_legacy_disk_preview_parts(target_dir=target_dir, throttle=True, initial_delay=initial_delay)
            with _LEGACY_PURGE_LOCK:
                _LEGACY_PURGE_DONE_DIRS.add(target_dir)
        finally:
            with _LEGACY_PURGE_LOCK:
                _LEGACY_PURGE_RUNNING[0] = False

    threading.Thread(target=_worker, daemon=True).start()
    return True


# ---------- 归档滚动窗口 + 磁盘空间兜底 ----------
# 车机 U 盘里的 RecentClips 本身就是"滚动缓冲": 只留最近约 1 小时, 更旧的由车机自己覆盖。
# 但盒子这边过去是每来一段就抄一份、永久留着, 而哨兵开着时车整夜不睡, 4 路约 140MB/分钟
# (8.4GB/小时), 一晚上就能吃掉几十 GB —— 这才是盒子镜像被撑爆的真正原因。
# 现在让盒子副本按同样窗口滚动: 只留最近 ROLL_MIN 分钟, 更旧的从盒子归档里删掉。
# 车机 U 盘那份完全不碰 (同步脚本只读 U 盘, 靠 exFAT 解析器读, 从不删源文件);
# SentryClips / SavedClips 属于哨兵事件 + 用户主动保存的录像, 由下方 BOX_KEEP_DAYS /
# BOX_MAX_GB 定期清理管理 (只删盒子归档副本, 车机 U 盘那份同样不碰)。
RECENT_ROLL_MIN = int(os.environ.get("TSF_RECENT_ROLL_MIN", "60"))    # 归档滚动窗口(分钟), 0=关闭滚动
FREE_MIN_MB = int(os.environ.get("TSF_FREE_MIN_MB", str(storage_allocation.DEFAULT_CARD_FREE_MIN_MIB)))       # 剩余低于此值暂停新增同步
FREE_TARGET_MB = int(os.environ.get("TSF_FREE_TARGET_MB", str(storage_allocation.DEFAULT_CARD_FREE_MIN_MIB))) # 兜底清理恢复目标
RECENT_KEEP_MIN = int(os.environ.get("TSF_RECENT_KEEP_MIN", "60"))    # 兜底清理时最近 N 分钟必留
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
    _invalidate_pruned_cache()
    IMAGE_INDEX.invalidate()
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
        previous = (None, None, None)
        seed = max((name for name in self.records if not names or name < names[0]), default=None)
        records = {seed: self.records[seed]} if seed else {}
        if seed:
            previous = records[seed]["end"]
        used = _dir_size(retained)
        changed = False
        full = False
        for name in names:
            files = [os.path.join(recent, name, "%s-%s.mp4" % (name, cam)) for cam in DRIVE_CAMERAS]
            stats = None
            from_image = False
            try:
                cand_stats = [os.stat(p) for p in files]
                if all(stat.S_ISREG(st.st_mode) and st.st_size > 0 for st in cand_stats):
                    stats = cand_stats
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
                entries = [vids.get("%s-%s.mp4" % (name, cam)) for cam in DRIVE_CAMERAS]
                if not all(e is not None and e.size > 0 for e in entries):
                    continue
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
            if (kind != "drive" or "DriveClips/" + name in pruned
                    or os.path.exists(os.path.join(retained, name))):
                continue
            if DRIVE_MAX_GB <= 0 or size > int(round(float(DRIVE_MAX_GB) * (1 << 30))):
                full = True
                continue
            if from_image:
                avail_mb = free_mb(ARCHIVE)
                if 0 <= avail_mb < FREE_MIN_MB:
                    continue
                staging = tempfile.mkdtemp(dir=ARCHIVE, prefix=".drive-copy-")
                try:
                    for entry in entries:
                        IMAGE_INDEX.copy_to_file(entry, os.path.join(staging, entry.name))
                    fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    os.rename(staging, os.path.join(retained, name))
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
                    os.rename(staging, os.path.join(retained, name))
                finally:
                    if os.path.isdir(staging):
                        shutil.rmtree(staging)
            used += size
            changed = True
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


def roll_recent():
    """盒子侧 RecentClips 按滚动窗口自动淘汰 (只删盒子归档, 不碰车机 U 盘)"""
    rd = os.path.join(ARCHIVE, "RecentClips")
    if RECENT_ROLL_MIN <= 0 or not os.path.isdir(rd):
        return 0
    evs = []
    for e in os.listdir(rd):
        dt = _ev_dt(e)
        if dt:                       # 非时间戳命名的目录一律不动
            evs.append((dt, e))
    if not evs:
        return 0
    evs.sort()
    anchor = evs[-1][0]
    img_newest = None
    for e in IMAGE_INDEX.list_category("RecentClips"):
        dt = _ev_dt(e)
        if dt and (img_newest is None or dt > img_newest):
            img_newest = dt
    if img_newest and img_newest > anchor:
        anchor = img_newest
    elif len(evs) < 2:
        return 0
    locks = recording_locks()
    cutoff = anchor - datetime.timedelta(minutes=RECENT_ROLL_MIN)
    n = 0
    for dt, e in evs:
        if dt < cutoff:
            if "RecentClips/" + e in locks:
                continue
            p = os.path.join(rd, e)
            shutil.rmtree(p, ignore_errors=True)
            if not os.path.isdir(p):
                n += 1
    return n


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
        _invalidate_pruned_cache()
        return True
    except OSError:
        return False


def _evict_res_cache_for_space(target_free_mb):
    """When disk free space dips below the safety floor, evict transcode cache before touching recordings."""
    try:
        if not os.path.isdir(RES_DIR) or not os.path.isdir(ARCHIVE):
            return 0
        if os.stat(RES_DIR).st_dev != os.stat(ARCHIVE).st_dev:
            return 0
        files = []
        with os.scandir(RES_DIR) as it:
            for entry in it:
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if (stat.S_ISREG(st.st_mode)
                        and not entry.name.startswith("sentry-6-init-hw-")
                        and entry.name.endswith((".mp4", ".ts", ".m4s"))):
                    files.append((st.st_mtime, st.st_size, entry.path))
        files.sort(key=lambda item: item[0])
        freed = 0
        for _mtime, sz, path in files:
            avail = free_mb(ARCHIVE)
            if avail < 0 or avail >= target_free_mb:
                break
            try:
                os.unlink(path)
                freed += sz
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
    c = dict(_NC_DEFAULT)
    try:
        with open(NOTIFY_CONF, encoding="utf-8") as f:
            j = json.load(f)
        if isinstance(j, dict):
            c.update(j)
            # 向后兼容旧版 notify.json (无 feishu_enabled 字段时, 只要配了飞书凭据或 webhook 即自动视为启用飞书)
            if "feishu_enabled" not in j:
                c["feishu_enabled"] = bool(
                    (c.get("receive_id") and c.get("app_id") and c.get("app_secret"))
                    or str(c.get("webhook") or "").strip()
                )
    except Exception:
        pass
    return c


def notify_save(patch):
    c = notify_conf()
    for k, v in (patch or {}).items():
        if k in _NC_DEFAULT:
            c[k] = v
    try:
        os.makedirs(os.path.dirname(NOTIFY_CONF) or ".", exist_ok=True)
        tmp = NOTIFY_CONF + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False, indent=1)
        try:
            os.chmod(tmp, 0o600)          # 里面存着 app_secret, 只给 root 读
        except OSError:
            pass
        os.replace(tmp, NOTIFY_CONF)
    except OSError:
        pass
    return c


def _nstate_load():
    try:
        with open(NOTIFY_STATE, encoding="utf-8") as f:
            j = json.load(f)
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}


def _nstate_save(st):
    tmp = ""
    try:
        parent = os.path.dirname(NOTIFY_STATE) or "."
        os.makedirs(parent, exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (NOTIFY_STATE, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, NOTIFY_STATE)
        tmp = ""
        try:
            storage_allocation.sync_directory(parent)
        except OSError:
            pass
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _reason_info(reason):
    """reason → (分类, 卡片主题色, 详情)"""
    r = str(reason or "")
    detail = REASON_DETAIL.get(r) or ("未标注原因" if not r else r)
    if r.startswith(("sentry_panic", "sentry_aware_accel")):
        return "遭遇袭击", "red", detail
    if r.startswith(("sentry_aware_door", "sentry_aware_handle")):
        return "车门拉动", "orange", detail
    if r.startswith("sentry_"):
        return "哨兵警觉", "blue", detail
    if r.startswith("user_interaction"):
        return "手动保存", "grey", detail
    return "其他事件", "grey", detail


def _ev_files(d):
    try:
        return sorted(f for f in os.listdir(d) if f.lower().endswith(".mp4"))
    except OSError:
        return []


def _pick_clip(cat, name, allow_image=False):
    """按 event.json 的 camera + timestamp 找出触发摄像头那一路的 mp4, 返回 (文件路径或 ImageEntry, 触发偏移秒, meta);
    对不上时回落到前视。找不到任何片段返回 (None, 0, meta)。"""
    d = os.path.join(ARCHIVE, cat, name)
    meta = {}
    try:
        with open(os.path.join(d, "event.json"), encoding="utf-8", errors="ignore") as f:
            meta = json.load(f) or {}
    except Exception:
        meta = {}
    files = _ev_files(d)
    img_map = None
    if not files and allow_image and name and cat in image_media.CATS:
        img_map = IMAGE_INDEX.get_event_files(cat, name) or {}
        files = sorted(img_map.keys())
        if not meta:
            meta = IMAGE_INDEX.get_event_meta(cat, name) or {}
    if not files:
        return None, 0.0, meta
    cam_key = CAM_SUFFIX.get(int(meta.get("camera")) if str(meta.get("camera", "")).strip().isdigit() else -1)
    ts = None
    try:
        ts = datetime.datetime.strptime(str(meta.get("timestamp"))[:19], "%Y-%m-%dT%H:%M:%S")
    except Exception:
        ts = None
    def _resolve(fn):
        return img_map[fn] if img_map is not None else os.path.join(d, fn)
    if ts is not None:
        for f in files:                       # 文件名前 19 位是片段开始时间, 与 timestamp 同一时基
            try:
                s = datetime.datetime.strptime(f[:19], "%Y-%m-%d_%H-%M-%S")
            except ValueError:
                continue
            off = (ts - s).total_seconds()
            if 0 <= off <= 70 and f.rsplit("-", 1)[-1][:-4] == cam_key:
                return _resolve(f), max(0.0, min(off, 60.0)), meta
    front = [f for f in files if f.endswith("-front.mp4")]
    return _resolve(front[0] if front else files[0]), 1.0, meta


def _sniff_image_type(data):
    """校验 PNG/JPEG 文件头, 防止把半截损坏文件发给推送通道。"""
    if not data or len(data) < 12:
        return None, None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    return None, None


def _event_thumb_png(cat, name, max_bytes=2 * 1024 * 1024):
    """优先读取车机自带的 event thumb.png (归档优先, 其次直读车机 U 盘镜像), 返回 (bytes, content_type)。"""
    if cat not in CATS or not name or safe_name(name) != name or name in (".", ".."):
        return None, None
    fp = safe_archive_path(os.path.join(ARCHIVE, cat, name, "thumb.png"))
    if fp:
        try:
            sz = os.path.getsize(fp)
            if 0 < sz <= max_bytes:
                with open(fp, "rb") as f:
                    data = f.read(max_bytes + 1)
                ct, _ext = _sniff_image_type(data)
                if ct and len(data) == sz:
                    return data, ct
        except OSError:
            pass
    if cat in image_media.CATS:
        thumb_fn = getattr(IMAGE_INDEX, "get_event_thumb", None)
        data = thumb_fn(cat, name, max_bytes=max_bytes) if callable(thumb_fn) else None
        ct, _ext = _sniff_image_type(data)
        if ct:
            return data, ct
    return None, None


def _trigger_frame(cat, name, hd=False):
    """触发摄像头那一帧的封面图; hd=True 时按原片最高 1280px 高清抽取, 返回 (jpg 路径, meta)"""
    fp, off, meta = _pick_clip(cat, name, allow_image=True)
    if not fp:
        return None, meta
    if hd:
        return thumb_file(fp, off, width=NOTIFY_THUMB_MAX_W, quality=NOTIFY_THUMB_QUALITY), meta
    return thumb_file(fp, off), meta


def _event_trigger_image_with_quality(cat, name):
    """获取事件触发封面图: 优先从触发镜头原片抽高清帧 (最高 1280px JPEG, 缓存复用),
    原片暂不可用时回落车机自带 thumb.png (128x96)。返回 (bytes, content_type, is_hd)。"""
    try:
        jpg, _meta = _trigger_frame(cat, name, hd=True)
    except TypeError:
        jpg, _meta = _trigger_frame(cat, name)
    if jpg:
        try:
            with open(jpg, "rb") as f:
                data = f.read(2 * 1024 * 1024 + 1)
            ct, _ext = _sniff_image_type(data)
            if ct:
                return data, ct, True
        except OSError:
            pass
    data, ct = _event_thumb_png(cat, name)
    if data and ct:
        return data, ct, False
    return None, None, False


def _event_trigger_image(cat, name):
    """获取事件触发封面图: 优先高清原片抽帧, 缺失时回落车机自带 thumb.png。"""
    data, ct, _is_hd = _event_trigger_image_with_quality(cat, name)
    return data, ct


def _post_json(url, payload, timeout=12, headers=None):
    """POST JSON 并解析返回。
    注意: 这里用 http.client 而不是 urllib — urllib 会给请求带上 Connection: close,
    飞书网关对这种短连接 POST 会直接断链 (SSL BAD_RECORD_MAC), 实测 http.client 正常。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    h = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        h.update(headers)
    return json.loads(_http_post(url, body, h, timeout).decode("utf-8", "replace"))


def _tls12():
    """给飞书 API 用的 SSLContext: 强制 TLS 1.2。
    实测在 F50 的 4G 链路上 TLS 1.3 会随机丢/坏记录 (SSLV3_ALERT_BAD_RECORD_MAC, 约 1/3 概率),
    同一请求降到 TLS 1.2 后 100% 成功, 所以对飞书固定用 1.2。"""
    global _TLS_CTX
    if _TLS_CTX is None:
        c = ssl.create_default_context()
        try:
            c.maximum_version = ssl.TLSVersion.TLSv1_2
        except Exception:
            pass
        _TLS_CTX = c
    return _TLS_CTX


_TLS_CTX = None


def _http_post(url, body, headers=None, timeout=12):
    """发一个 POST, 返回响应体 bytes; HTTP 4xx/5xx 也照常返回内容 (里面有飞书的错误码)
    TLS 抖动会自动重试 3 次 (每次新建连接)。"""
    u = urllib.parse.urlsplit(url)
    last = None
    for attempt in range(3):
        conn = None
        try:
            if u.scheme == "https":
                conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout,
                                                   context=_tls12())
            elif u.scheme == "http":
                conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
            else:
                raise RuntimeError("不支持的地址: %s" % url[:40])
            path = (u.path or "/") + (("?" + u.query) if u.query else "")
            conn.request("POST", path, body=body, headers=dict(headers or {}))
            r = conn.getresponse()
            return r.read() or b"{}"
        except (ssl.SSLError, ConnectionError, OSError) as ex:
            last = ex
            if attempt < 2:
                time.sleep(0.4 * (attempt + 1))
        finally:
            try:
                if conn:
                    conn.close()
            except Exception:
                pass
    raise last if last else RuntimeError("POST 失败")


def _feishu_token(conf):
    if _TOK["v"] and _TOK["exp"] > time.time() + 60:
        return _TOK["v"]
    j = _post_json(FEISHU_API + "/auth/v3/tenant_access_token/internal",
                   {"app_id": conf.get("app_id", ""), "app_secret": conf.get("app_secret", "")})
    if j.get("code") != 0 or not j.get("tenant_access_token"):
        raise RuntimeError("取 token 失败: %s" % (j.get("msg") or j))
    _TOK["v"] = j["tenant_access_token"]
    _TOK["exp"] = time.time() + max(600, int(j.get("expire") or 7200) - 300)
    return _TOK["v"]


def _feishu_upload_bytes(conf, data, content_type="image/jpeg"):
    """上传封面图字节 (JPEG/PNG), 返回 image_key (失败抛异常)"""
    ext = "png" if content_type == "image/png" else "jpg"
    ct = "image/png" if ext == "png" else "image/jpeg"
    bd = "----tsf%s" % hashlib.md5(("%d%.6f" % (len(data), time.time())).encode()).hexdigest()
    pre = ("--%s\r\nContent-Disposition: form-data; name=\"image_type\"\r\n\r\nmessage\r\n"
           "--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"cover.%s\"\r\n"
           "Content-Type: %s\r\n\r\n" % (bd, bd, ext, ct)).encode()
    body = pre + data + ("\r\n--%s--\r\n" % bd).encode()
    raw = _http_post(FEISHU_API + "/im/v1/images", body, {
        "Authorization": "Bearer " + _feishu_token(conf),
        "Content-Type": "multipart/form-data; boundary=" + bd,
    }, timeout=30)
    j = json.loads(raw.decode("utf-8", "replace"))
    key = ((j or {}).get("data") or {}).get("image_key")
    if j.get("code") != 0 or not key:
        raise RuntimeError("上传封面失败: %s" % (j.get("msg") or j))
    return key


def _feishu_upload(conf, jpg):
    """上传封面图文件, 返回 image_key (失败抛异常)"""
    with open(jpg, "rb") as f:
        data = f.read()
    ct, _ext = _sniff_image_type(data)
    return _feishu_upload_bytes(conf, data, ct or "image/jpeg")


VID_Q = {"720p": (720, 1500), "480p": (480, 800), "360p": (360, 500)}   # 输出高度, 目标码率 kbps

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
    "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://gcore.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://fastly.jsdelivr.net/gh/google/fonts@main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://ghfast.top/https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
    "https://raw.githubusercontent.com/google/fonts/main/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf",
)
FONT_MIN = 2 * 1024 * 1024          # 有效的中文字体至少几 MB, 小于这个说明下到的是错误页
_FONT_CACHE = {"at": 0.0, "path": ""}
FONT_LOCK = threading.Lock()


def _font_cands(dirp, depth=1):
    """列出目录里 (最多 depth 层) 所有可能是字体的文件"""
    if not dirp or not os.path.isdir(dirp):
        return
    base = dirp.rstrip("/").count("/")
    try:
        for root, dirs, files in os.walk(dirp):
            if root.rstrip("/").count("/") - base >= depth:
                dirs[:] = []
            for n in sorted(files):
                if n.lower().endswith(FONT_EXTS):
                    fp = os.path.join(root, n)
                    try:
                        if os.path.getsize(fp) >= 20000:
                            yield fp
                    except OSError:
                        pass
    except OSError:
        return


def _font_has_cjk(fp, chars=(0x4E2D, 0x8F66, 0x5239)):   # 中 / 车 / 刹
    """查 cmap 里有没有这几个常用汉字。
    系统字体目录里常有纯拉丁字体, 拿它烧中文只会得到一排方块, 比没有还难看。"""
    try:
        with open(fp, "rb") as f:
            d = f.read(24 * 1024 * 1024)
        if len(d) < 12:
            return False
        base = 0
        if d[:4] == b"ttcf":                 # 字体集合 (.ttc): 表目录在第一个 face 的偏移处
            if len(d) < 16:
                return False
            base = struct.unpack(">I", d[12:16])[0]
            if base + 12 > len(d):
                return False
        numt = struct.unpack(">H", d[base + 4:base + 6])[0]
        cmap = 0
        for i in range(min(numt, 128)):
            o = base + 12 + i * 16
            if d[o:o + 4] == b"cmap":
                cmap = struct.unpack(">I", d[o + 8:o + 12])[0]
                break
        if not cmap or cmap + 4 > len(d):
            return False
        nsub = struct.unpack(">H", d[cmap + 2:cmap + 4])[0]
        best = 0
        for i in range(min(nsub, 32)):
            o = cmap + 4 + i * 8
            plat, enc, off = struct.unpack(">HHI", d[o:o + 8])
            if plat == 3 and enc in (1, 10):
                best = cmap + off
                break
            if plat == 0 and not best:
                best = cmap + off
        if not best or best + 4 > len(d):
            return False
        fmt = struct.unpack(">H", d[best:best + 2])[0]

        def has(cp):
            try:
                if fmt == 4:
                    segx2 = struct.unpack(">H", d[best + 6:best + 8])[0]
                    seg = segx2 // 2
                    ends = struct.unpack(">%dH" % seg, d[best + 14:best + 14 + segx2])
                    starts = struct.unpack(">%dH" % seg, d[best + 16 + segx2:best + 16 + segx2 * 2])
                    for k in range(seg):
                        if starts[k] <= cp <= ends[k]:
                            return True
                    return False
                if fmt == 12:
                    ng = struct.unpack(">I", d[best + 12:best + 16])[0]
                    for k in range(min(ng, 20000)):
                        o2 = best + 16 + k * 12
                        s0, e0 = struct.unpack(">II", d[o2:o2 + 8])
                        if s0 <= cp <= e0:
                            return True
                    return False
            except (struct.error, IndexError):
                return False
            return False

        return all(has(c) for c in chars)
    except (OSError, struct.error):
        return False


def _wm_font():
    """水印用的中文字体 (libass 经 fontsdir 加载); 没有则返回空。
    先看 FONT_DIR, 再扫系统字体目录 —— 以前只认 FONT_DIR, 字体没装就等于静默不出水印。"""
    now = time.time()
    if _FONT_CACHE["path"] and now - _FONT_CACHE["at"] < 20:
        if os.path.isfile(_FONT_CACHE["path"]):
            return _FONT_CACHE["path"]
    fp = ""
    for cand in _font_cands(FONT_DIR, 1):
        if _font_has_cjk(cand):
            fp = cand
            break
    if not fp:
        for d in FONT_ALTS:
            for cand in _font_cands(d, 3):
                if _font_has_cjk(cand):
                    fp = cand
                    break
            if fp:
                break
    _FONT_CACHE.update({"at": now, "path": fp})
    return fp


def _font_dir():
    """实际字体所在目录 (fontsdir 必须指向这里, 否则 libass 找不到)"""
    fp = _wm_font()
    return os.path.dirname(fp) if fp else FONT_DIR


def _font_reset():
    _FONT_CACHE.update({"at": 0.0, "path": ""})


def _wm_fontconf():
    """给 ffmpeg 自带的 fontconfig 一个最小配置 (OpenWrt 上没有 /etc/fonts/fonts.conf,
    会导致 libass 的字体选择整个失效, 连矢量图形都不画)。返回配置文件路径。
    目录按实际字体位置写, FONT_DIR 不可写时退到 /tmp。"""
    d = _font_dir()
    for p in (os.path.join(FONT_DIR, "fonts.conf"), "/tmp/tsf-fonts.conf"):
        try:
            pd = os.path.dirname(p)
            if pd:
                os.makedirs(pd, exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write('<?xml version="1.0"?>\n'
                        '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n'
                        '<fontconfig>\n  <dir>%s</dir>\n  <cachedir>/tmp/fccache</cachedir>\n'
                        '</fontconfig>\n' % d)
            return p
        except OSError:
            continue
    return ""


def _font_valid(fp, min_size=100 * 1024):
    """粗校验: TTF/OTF/TTC 的文件头 + 体积"""
    try:
        if os.path.getsize(fp) < min_size:
            return False
        with open(fp, "rb") as f:
            magic = f.read(4)
        return magic in (b"\x00\x01\x00\x00", b"true", b"ttcf", b"OTTO")
    except OSError:
        return False


def _font_download():
    """从官方 google/fonts 仓下载中文字体 (17MB) 到 FONT_DIR; 多镜像串行重试。
    返回 (ok, msg)。"""
    os.makedirs(FONT_DIR, exist_ok=True)
    dst = os.path.join(FONT_DIR, FONT_NAME)
    tmp = dst + ".part"
    errs = []
    for u in FONT_SRC:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "tsf-font/" + APP_VERSION})
            n = 0
            with urllib.request.urlopen(req, timeout=45) as r, open(tmp, "wb") as fo:
                while True:
                    b = r.read(262144)
                    if not b:
                        break
                    fo.write(b)
                    n += len(b)
                    if n > 40 * 1024 * 1024:
                        raise IOError("文件异常大")
            if not _font_valid(tmp, FONT_MIN) or not _font_has_cjk(tmp):
                raise IOError("下载内容不是有效的中文字体 (%d 字节)" % n)
            os.replace(tmp, dst)
            _font_reset()
            return True, "字体安装完成 (%.1fMB)" % (n / 1048576.0)
        except Exception as ex:
            errs.append("%s %s" % (u.split("/")[2], _err_kind(ex)))
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return False, "字体下载失败: " + "; ".join(errs[:3])


def _wm_tw(text, fs):
    """粗略估算文字宽度 (只用于胶囊宽度与槽位排布, 差几 px 不影响观感)"""
    w = 0.0
    for ch in str(text):
        if ord(ch) > 0x2E80:
            w += 1.0
        elif ch == " ":
            w += 0.28
        elif ch in "·:":
            w += 0.33
        elif ch == "%":
            w += 0.92
        elif ch.isdigit():
            w += 0.57
        elif ch.isupper():
            w += 0.68
        else:
            w += 0.52
    return w * fs


def _ass_pts(pts):
    def n(v):
        return ("%.1f" % v).rstrip("0").rstrip(".")
    return "m " + " l ".join("%s %s" % (n(x), n(y)) for x, y in pts)


def _ass_circle(cx, cy, r, steps=32):
    return _ass_pts([(cx + r * math.cos(2 * math.pi * i / steps),
                      cy + r * math.sin(2 * math.pi * i / steps)) for i in range(steps)])


def _ass_rrect(x, y, w, h, r, steps=6):
    """圆角矩形 (胶囊) 矢量路径"""
    r = min(r, w / 2.0, h / 2.0)
    pts = []
    for cx0, cy0, a0, a1 in ((x + w - r, y + r, -90, 0), (x + w - r, y + h - r, 0, 90),
                             (x + r, y + h - r, 90, 180), (x + r, y + r, 180, 270)):
        for i in range(steps + 1):
            a = math.radians(a0 + (a1 - a0) * float(i) / steps)
            pts.append((cx0 + r * math.cos(a), cy0 + r * math.sin(a)))
    return _ass_pts(pts)


def _ass_wheel(cx, cy, r, seg=16):
    """AP 方向盘徽标的两条矢量路径 (ASS p1 绘图): (圆形底, 方向盘图形)。
    圆环用多段四边形拼出, 不依赖 libass 的填充规则。"""
    badge = _ass_circle(cx, cy, r, 24)
    ir = r * 0.60
    lw = max(1.5, r * 0.17)
    parts = []
    for i in range(seg):
        a1, a2 = 2 * math.pi * i / seg, 2 * math.pi * (i + 1) / seg
        o1 = (cx + (ir + lw / 2) * math.cos(a1), cy + (ir + lw / 2) * math.sin(a1))
        o2 = (cx + (ir + lw / 2) * math.cos(a2), cy + (ir + lw / 2) * math.sin(a2))
        i1 = (cx + (ir - lw / 2) * math.cos(a1), cy + (ir - lw / 2) * math.sin(a1))
        i2 = (cx + (ir - lw / 2) * math.cos(a2), cy + (ir - lw / 2) * math.sin(a2))
        parts.append(_ass_pts([i1, o1, o2, i2]))
    b = lw / 2.0
    parts.append(_ass_pts([(cx - ir, cy - b), (cx + ir, cy - b), (cx + ir, cy + b), (cx - ir, cy + b)]))
    parts.append(_ass_pts([(cx - b, cy), (cx - b, cy + ir), (cx + b, cy + ir), (cx + b, cy)]))
    parts.append(_ass_circle(cx, cy, max(1.4, r * 0.14), 12))
    return badge, " ".join(parts)


def _wm_ass(fp, ss, dur, meta, size=(1280, 720)):
    """生成与网页播放器同款的行车信息水印 ASS 字幕 (单片段入口, 复用多片段引擎)。"""
    return _wm_ass_multi([(fp, ss, dur)], meta, size=size)


def _wm_ass_multi(segments, meta, size=(1280, 720)):
    """生成跨 1~N 个相邻片段连续拼接的行车信息水印 ASS 字幕:
    segments: [(fp, ss, dur), ...], 按输出时间轴依次衔接。
    无中文字体时返回 None; 片段无 SEI 遥测时退化为「时间 + 地点」。"""
    if not _wm_font() or not segments:
        return None
    meta = meta or {}
    loc = " · ".join(x for x in (meta.get("city") or "", meta.get("street") or "") if x).strip()

    def _fr_at(frames, ct):
        lo, hi, ans = 0, len(frames) - 1, frames[0]
        while lo <= hi:
            mid = (lo + hi) >> 1
            if frames[mid][0] <= ct:
                ans = frames[mid]
                lo = mid + 1
            else:
                hi = mid - 1
        return ans

    # 为每个输入片段预加载 SEI 与基准时间, 再按输出整秒逐秒采样
    seg_info = []
    total_dur_f = 0.0
    sig_parts = []
    for fp, ss, seg_dur in segments:
        seg_dur = max(0.0, float(seg_dur or 0.0))
        if seg_dur < 0.05:
            continue
        ss = max(0.0, float(ss or 0.0))
        tel = telemetry_cached(fp) or {}
        frames = tel.get("frames") or []
        try:
            t0 = datetime.datetime.strptime(_media_basename(fp)[:19], "%Y-%m-%d_%H-%M-%S")
        except ValueError:
            t0 = None
        seg_info.append((total_dur_f, total_dur_f + seg_dur, ss, t0, frames))
        ident = fp.cache_id if _is_img(fp) else fp
        sig_parts.append("%s|%.2f|%.2f|t%d" % (ident, ss, seg_dur, len(frames)))
        total_dur_f += seg_dur

    dur = int(math.ceil(total_dur_f))
    if dur < 1 or not seg_info:
        return None
    W, H = size if size else (1280, 720)
    W, H = max(320, int(W)), max(240, int(H))
    s = min(H / 720.0, W / 900.0)
    narrow = W < 560
    if narrow:
        s = max(s, 0.72)

    pad = int(round(14 * s))
    bh = int(round(46 * s))
    yc = bh // 2
    f_date, f_loc = max(9, int(round(14 * s))), max(8, int(round(13 * s)))
    f_pill = max(9, int(round(12 * s)))
    f_num = max(12, int(round(22 * s)))
    f_unit = max(9, int(round(11 * s)))
    f_gear = max(9, int(round(14 * s)))
    ph = int(round(24 * s))
    ppad = int(round(18 * s))
    gap8, gap12 = int(round(8 * s)), int(round(12 * s))

    x = W - pad
    thr_w = max(ph * 2, int(round(_wm_tw("100%", f_pill) + ppad)))
    thr_x = x - thr_w
    x = thr_x - gap8
    brk_w = max(ph * 2, int(round(_wm_tw("刹车", f_pill) + ppad)))
    brk_x = x - brk_w
    x = brk_x - gap12
    gr = int(round(13 * s))
    gear_cx = x - gr
    x = gear_cx - gr - int(round(10 * s))
    tri = int(round(9 * s))
    if not narrow:
        rtri_x = x - tri
        x = rtri_x - int(round(7 * s))
        ltri_x = x - tri
        x = ltri_x - gap12
    unit_w = int(round(_wm_tw("km/h", f_unit) * 1.06)) + 2
    if not narrow:
        x -= unit_w + int(round(6 * s))
    num_right = x
    R = int(round(11 * s))
    wheel_gap = int(round(9 * s))
    x -= int(round(_wm_tw("000", f_num))) + wheel_gap + R * 2

    C_WHITE, C_SOFT = "&H00FFFFFF&", "&H00F8F3EE&"
    C_THR, C_BRK, C_BRK_OFF = "&H00E07A1F&", "&H003A45FF&", "&H00322820&"
    C_GEAR, C_TRI_ON, C_TRI_OFF = "&H0059C734&", "&H000B9EF5&", "&H005F544A&"
    C_AP_ON, C_AP_OFF, C_AP_GLY = "&H00F67C2F&", "&H00382E26&", "&H00D6CCC3&"

    def esc(v):
        return str(v).replace("\\", "").replace("{", "").replace("}", "").replace("\n", " ")

    def ts(n):
        n = max(0.0, float(n))
        return "%d:%02d:%05.2f" % (int(n // 3600), int(n % 3600 // 60), n % 60)

    lines = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: %d" % W, "PlayResY: %d" % H,
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        "Style: Wm,Noto Sans SC,%d,&H00FFFFFF,&H00FFFFFF,&H78000000,&H60000000,1,0,0,0,100,100,0,0,1,1,1,7,0,0,0,1" % f_date,
        "Style: WmP,Noto Sans SC,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,1,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1" % f_pill,
        "Style: WmV,Noto Sans SC,%d,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1" % f_pill,
        "",
        "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    def shape(a, b, color, path, alpha="&H00&", layer=1):
        lines.append("Dialogue: %d,%s,%s,WmV,,0,0,0,,{\\an7\\pos(0,0)\\p1\\bord0\\shad0\\1c%s\\1a%s}%s{\\p0}"
                     % (layer, ts(a), ts(b), color, alpha, path))

    def txt(a, b, style, an, px, py, fs, color, s_text):
        lines.append("Dialogue: 2,%s,%s,%s,,0,0,0,,{\\an%d\\pos(%d,%d)\\fs%d\\1c%s}%s"
                     % (ts(a), ts(b), style, an, int(px), int(py), fs, color, esc(s_text)))

    def txt_raw(a, b, an, px, py, fs, body):
        lines.append("Dialogue: 2,%s,%s,Wm,,0,0,0,,{\\an%d\\pos(%d,%d)\\fs%d}%s"
                     % (ts(a), ts(b), an, int(px), int(py), fs, body))

    lines.append("Dialogue: 0,0:00:00.00,%s,,WmV,0,0,0,,{\\an7\\pos(0,0)\\bord0\\shad0"
                 "\\1c&H1A120D&\\alpha&HD9&\\p1}%s{\\p0}"
                 % (ts(dur), _ass_pts([(0, 0), (W, 0), (W, bh), (0, bh)])))

    def sample_at(sec):
        chosen = seg_info[-1]
        for s_item in seg_info:
            if sec < s_item[1] - 1e-6:
                chosen = s_item
                break
        o0, _o1, ss, t0, frames = chosen
        local_t = ss + max(0.0, sec - o0)
        dt = (t0 + datetime.timedelta(seconds=local_t)) if t0 is not None else None
        frame = _fr_at(frames, local_t) if frames else None
        return dt, frame

    # 日期时间按整秒采样; 遥测按 0.1s 采样以平滑呈现急刹/加速, 同值区间自动合并
    date_samples = [sample_at(n)[0] for n in range(dur)]
    TEL_STEP = 0.1
    tel_n = max(1, int(round(dur / TEL_STEP)))
    tel_samples = [sample_at(i * TEL_STEP)[1] for i in range(tel_n)]

    def spans(keyf):
        i = 0
        while i < tel_n:
            k = keyf(i)
            j = i
            while j + 1 < tel_n and keyf(j + 1) == k:
                j += 1
            yield round(i * TEL_STEP, 2), min(float(dur), round((j + 1) * TEL_STEP, 2)), k
            i = j + 1

    def blink(a, b, period=0.4):
        k = int(math.floor(a / period))
        cur = float(a)
        while cur < b - 1e-6:
            nxt = min(float(b), (k + 1) * period)
            if nxt > cur and k % 2 == 0:
                yield cur, nxt
            cur = nxt
            k += 1

    for n in range(dur):
        dt = date_samples[n]
        date_s = dt.strftime("%m/%d %H:%M:%S" if narrow else "%Y/%m/%d %H:%M:%S") if dt is not None else ""
        seg = []
        if date_s:
            seg.append("{\\1c%s}%s" % (C_WHITE, esc(date_s)))
        if loc:
            seg.append("{\\fs%d\\1c%s}%s" % (f_loc, C_SOFT, esc(loc)))
        if seg:
            txt_raw(n, n + 1, 4, pad, yc, f_date, "  ".join(seg))

    for a, b, k in spans(lambda n: (
            (int(round(tel_samples[n][3])), bool(tel_samples[n][5]), tel_samples[n][1])
            if tel_samples[n] is not None else None)):
        if k is None:
            continue
        thr, brk, gear = k
        shape(a, b, C_THR, _ass_rrect(thr_x, yc - ph / 2.0, thr_w, ph, ph / 2.0))
        txt(a, b, "WmP", 5, thr_x + thr_w / 2.0, yc, f_pill, C_WHITE, "%d%%" % thr)
        shape(a, b, C_BRK if brk else C_BRK_OFF, _ass_rrect(brk_x, yc - ph / 2.0, brk_w, ph, ph / 2.0),
              "&H00&" if brk else "&H70&")
        txt(a, b, "WmP", 5, brk_x + brk_w / 2.0, yc, f_pill, C_WHITE if brk else C_SOFT, "刹车")
        shape(a, b, C_GEAR, _ass_circle(gear_cx, yc, gr, 28))
        txt(a, b, "WmP", 5, gear_cx, yc, f_gear, C_WHITE, gear)

    # 转向灯单独按灯状态切段, 避免 0.1s 油门波动触发重复重绘并保持闪烁相位连续
    if not narrow:
        rt_path = _ass_pts([(rtri_x, yc - tri * 0.62), (rtri_x, yc + tri * 0.62), (rtri_x + tri, yc)])
        lt_path = _ass_pts([(ltri_x + tri, yc - tri * 0.62), (ltri_x + tri, yc + tri * 0.62), (ltri_x, yc)])
        for a, b, turn in spans(lambda n: tel_samples[n][6] if tel_samples[n] is not None else None):
            if turn is None:
                continue
            shape(a, b, C_TRI_OFF, rt_path)
            shape(a, b, C_TRI_OFF, lt_path)
            if turn in (1, 2):
                pth = rt_path if turn == 2 else lt_path
                for ga, gb in blink(a, b):
                    shape(ga, gb, C_TRI_ON, pth, layer=2)

    for a, b, k in spans(lambda n: (
            (max(0, int(round(tel_samples[n][2]))), int(tel_samples[n][7] or 0) in (1, 2, 3))
            if tel_samples[n] is not None else None)):
        if k is None:
            continue
        sp, on = k
        nw = _wm_tw(str(sp), f_num) * 1.04 + 1
        disc, glyph = _ass_wheel(num_right - nw - wheel_gap - R, yc, R)
        shape(a, b, C_AP_ON if on else C_AP_OFF, disc, "&H00&" if on else "&H61&")
        shape(a, b, C_WHITE if on else C_AP_GLY, glyph, layer=2)
        txt(a, b, "Wm", 6, num_right, yc, f_num, C_WHITE, str(sp))
        if not narrow:
            txt(a, b, "Wm", 4, num_right + int(round(6 * s)), yc, f_unit, C_SOFT, "km/h")

    os.makedirs(RES_DIR, exist_ok=True)
    p = os.path.join(RES_DIR, "wm-%s.ass" % hashlib.md5(
        ("%s|%dx%d|ap12-s10-g0" % (";".join(sig_parts), W, H)).encode()).hexdigest()[:16])
    with open(p, "w", encoding="utf-8") as fo:
        fo.write("\n".join(lines) + "\n")
    return p


def _make_push_video(fp, off, quality="480p", dur=30):
    """把触发摄像头那一路片段, 从触发点前 5 秒起截 dur 秒, 转成体积可控的 mp4; 返回缓存路径。
    有行车遥测(SEI)且设备上有字体时, 烧录与网页同款的行车信息水印 (手动保存的行车片段即有遥测;
    停车哨兵片段没有, 不烧)。"""
    h, kbps = VID_Q.get(quality) or VID_Q["480p"]
    dur = max(10, min(60, int(dur or 30)))
    ss = max(0.0, float(off) - 5.0)       # 触发点前 5 秒, 能看到"人走过来"的过程
    # 手动保存的片段: 触发点常在片段末尾, "前5秒起截"会只剩几秒。
    # 按实际时长钳制: 起点往前挪, 保证凑满 dur 秒且不越过片段末尾。
    try:
        clip_dur = probe_duration(fp) or 0.0
        if clip_dur > 0:
            dur = max(5, min(dur, int(clip_dur)))
            ss = max(0.0, min(ss, clip_dur - dur))
    except Exception:
        pass
    sw, sh = probe_size(fp) or (1280, 960)
    ow = max(2, int(round(sw * float(h) / max(1, sh) / 2.0)) * 2)
    ass = ""
    try:
        if dur >= 10:
            meta = {}
            try:
                if _is_img(fp):
                    meta = IMAGE_INDEX.get_event_meta(fp.cat, fp.event) or {}
                    if not meta:
                        with open(os.path.join(ARCHIVE, fp.cat, fp.event, "event.json"), encoding="utf-8", errors="ignore") as f:
                            meta = json.load(f) or {}
                else:
                    with open(os.path.join(os.path.dirname(fp), "event.json"), encoding="utf-8", errors="ignore") as f:
                        meta = json.load(f) or {}
            except Exception:
                meta = {}
            # 单路是 scale=-2:h, 真实宽度由源宽高比决定 (特斯拉原片 4:3 → 720p 只有 960 宽)。
            # ASS 的 PlayRes 必须等于真实输出尺寸, 否则 x 坐标会被按比例压缩而字号不变。
            ass = _wm_ass(fp, ss, dur, meta, size=(ow, h)) or ""
    except Exception:
        ass = ""
    mode, codec = video_codec_prefs()
    ident = fp.cache_id if _is_img(fp) else fp
    key = hashlib.md5(("%s|%d|%.2f|%s|%d|%s|%s|%s" % (ident, int(off), ss, quality, dur, "wm3" if ass else "-", mode, codec)).encode()).hexdigest()[:16]
    out = os.path.join(RES_DIR, "push-%s.mp4" % key)
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out
    if not os.path.isfile(FFMPEG_BIN):
        raise RuntimeError("设备上没有 ffmpeg")
    os.makedirs(RES_DIR, exist_ok=True)
    tmp = "%s.%d.%d.tmp" % (out, os.getpid(), threading.get_ident())
    ff_in = ffmpeg_input_for(fp)
    cmd, used_hw = vpu_codec.build_push_video_cmd(
        fp, ff_in, tmp, ss, dur, ow, h, kbps, ass, _font_dir(),
        mode, codec, FFMPEG_BIN, FFPROBE_BIN, open_media_fn=_open_media,
    )
    env = dict(os.environ)
    if ass:
        fc = _wm_fontconf()
        if fc:
            env["FONTCONFIG_FILE"] = fc
    try:
        with Q_SEM:        # 与点播转码共用并发闸门: 设备上 ffmpeg 总数恒定, 叠加会触发内核 lockup 重启
            r = vpu_codec.run_cmd_tree(cmd, timeout=300, env=env)
            if used_hw and (r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                sw_cmd, _ = vpu_codec.build_push_video_cmd(
                    fp, ff_in, tmp, ss, dur, ow, h, kbps, ass, _font_dir(),
                    "sw", codec, FFMPEG_BIN, FFPROBE_BIN, open_media_fn=_open_media,
                )
                r = vpu_codec.run_cmd_tree(sw_cmd, timeout=300, env=env)
    except subprocess.TimeoutExpired:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("转码超时 (>5 分钟)")
    if r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("转码失败: %s" % (r.stderr or b"")[:100].decode("utf-8", "ignore"))
    os.replace(tmp, out)
    try:
        res_cleanup()          # 推送视频也走同一个缓存目录, 超 2GB 从最旧删
    except Exception:
        pass
    return out


def _transcode_push_upload(src, quality="480p"):
    """把浏览器本机合成上传来的片段 (webm/mp4) 整段转成体积可控的 mp4, 供推飞书;
    返回 (mp4路径, 时长秒)。单路输入, 负载与推送转码同级, 设备可承受。"""
    h, kbps = VID_Q.get(quality) or VID_Q["480p"]
    try:
        st = os.stat(src)
    except OSError:
        raise RuntimeError("上传的片段不存在")
    mode, codec = video_codec_prefs()
    key = hashlib.md5(("%d|%d|%s|%s|%s" % (st.st_size, int(st.st_mtime), quality, mode, codec)).encode()).hexdigest()[:16]
    out = os.path.join(RES_DIR, "push-manual-%s.mp4" % key)
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out, probe_duration(out) or 0.0
    if not os.path.isfile(FFMPEG_BIN):
        raise RuntimeError("设备上没有 ffmpeg")
    os.makedirs(RES_DIR, exist_ok=True)
    tmp = "%s.%d.%d.tmp" % (out, os.getpid(), threading.get_ident())
    sw_w, sw_h = probe_size(src) or (1280, 960)
    ow = max(2, int(round(sw_w * float(h) / max(1, sw_h) / 2.0)) * 2)
    cmd, used_hw = vpu_codec.build_variant_cmd(
        src, tmp, ow, h, kbps, mode, codec, FFMPEG_BIN, FFPROBE_BIN, fps=24,
    )
    if not used_hw:
        enc_args = vpu_codec.sw_encode_args(codec, preset="superfast", kbps=kbps)
        cmd = ["sh", "-c", 'echo 300 > /proc/self/oom_score_adj 2>/dev/null; exec "$0" "$@"',
               FFMPEG_BIN, "-nostdin", "-hide_banner", "-loglevel", "error",
               "-i", src, "-vf", "scale=-2:%d" % h,
               *enc_args,
               "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-f", "mp4", "-y", tmp]
    try:
        with Q_SEM:        # 与点播转码共用并发闸门, 防止多路 ffmpeg 叠加触发内核 lockup 重启
            r = vpu_codec.run_cmd_tree(cmd, timeout=900)
            if used_hw and (r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                enc_args = vpu_codec.sw_encode_args(codec, preset="superfast", kbps=kbps)
                sw_cmd = ["sh", "-c", 'echo 300 > /proc/self/oom_score_adj 2>/dev/null; exec "$0" "$@"',
                          FFMPEG_BIN, "-nostdin", "-hide_banner", "-loglevel", "error",
                          "-i", src, "-vf", "scale=-2:%d" % h,
                          *enc_args,
                          "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-f", "mp4", "-y", tmp]
                r = vpu_codec.run_cmd_tree(sw_cmd, timeout=900)
    except subprocess.TimeoutExpired:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("转码超时 (>15 分钟)")
    if r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("转码失败: %s" % (r.stderr or b"")[:120].decode("utf-8", "ignore"))
    os.replace(tmp, out)
    try:
        res_cleanup()
    except Exception:
        pass
    return out, probe_duration(out) or 0.0


def manual_push(conf, src, cat, name, quality="480p"):
    """把一个现成的视频文件 (浏览器合成的多路画面) 推到飞书私聊; 返回 (成功?, 提示)。
    src 会被整段转码后上传, 推完发送事件卡片 (带查看按钮)。"""
    if not _dm_ready(conf):
        return False, "飞书私聊未就绪: 需要在「推送」里配好 App ID/Secret + 接收人 (群机器人 webhook 发不了视频)"
    vid, dur = _transcode_push_upload(src, quality)
    mb = os.path.getsize(vid) / 1048576.0
    if mb > 28:
        return False, "转码后仍有 %.0fMB, 超过飞书 30MB 上限; 请选更短片段或更低清晰度" % mb
    fk = _feishu_upload_file(conf, vid, dur)
    _feishu_send_media(conf, fk)
    try:
        _feishu_send_dm(conf, _feishu_card(conf, cat, name, img_key=None))
    except Exception:
        pass
    return True, "已推送 %.0f 秒视频 (%.1fMB) 到飞书私聊" % (dur, mb)


def _feishu_upload_file(conf, path, dur=30):
    """上传视频文件到飞书, 返回 file_key"""
    with open(path, "rb") as f:
        data = f.read()
    bd = "----tsf%s" % hashlib.md5(("%s%.6f" % (path, time.time())).encode()).hexdigest()

    def fld(k, v):
        return ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (bd, k, v)).encode()

    body = (fld("file_type", "mp4") + fld("file_name", os.path.basename(path))
            + fld("duration", str(int(max(1, dur) * 1000)))
            + ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"clip.mp4\"\r\n"
               "Content-Type: video/mp4\r\n\r\n" % bd).encode()
            + data + ("\r\n--%s--\r\n" % bd).encode())
    raw = _http_post(FEISHU_API + "/im/v1/files", body, {
        "Authorization": "Bearer " + _feishu_token(conf),
        "Content-Type": "multipart/form-data; boundary=" + bd,
    }, timeout=180)
    j = json.loads(raw.decode("utf-8", "replace"))
    key = ((j or {}).get("data") or {}).get("file_key")
    if j.get("code") != 0 or not key:
        raise RuntimeError("上传视频失败: %s" % (j.get("msg") or j))
    return key


def _feishu_send_media(conf, file_key, image_key=""):
    """给本人发一条视频消息 (media)"""
    rid, rtype = _dm_target(conf)
    content = {"file_key": file_key}
    if image_key:
        content["image_key"] = image_key
    j = _post_json(FEISHU_API + "/im/v1/messages?receive_id_type=" + urllib.parse.quote(rtype),
                   {"receive_id": rid, "msg_type": "media", "content": json.dumps(content)},
                   timeout=60, headers={"Authorization": "Bearer " + _feishu_token(conf)})
    if j.get("code") != 0:
        raise RuntimeError("%s (code=%s)" % (j.get("msg") or "发视频失败", j.get("code")))
    return True


NOTIFY_THUMB_TTL = 24 * 3600
_NOTIFY_THUMB_WAIT_RETRIES = 2
_NOTIFY_THUMB_WAIT_INTERVAL = 0.8


def _notify_thumb_secret(conf=None):
    c = conf if isinstance(conf, dict) else notify_conf()
    parts = [
        str(AUTH_SECRET or ""),
        "notify-thumb-v1",
        str(c.get("bark_url") or ""),
        str(c.get("pushplus_token") or ""),
        str(c.get("app_secret") or ""),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _notify_thumb_sig(cat, name, exp, conf=None):
    raw = "%s/%s/%d" % (cat, name, int(exp))
    return hmac.new(_notify_thumb_secret(conf).encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def _notify_thumb_sig_ok(cat, name, exp_raw, sig, conf=None):
    if cat not in CATS or not name or safe_name(name) != name or name in (".", ".."):
        return False
    try:
        exp = int(exp_raw)
    except (TypeError, ValueError):
        return False
    if exp < int(time.time()):
        return False
    expected = _notify_thumb_sig(cat, name, exp, conf=conf)
    return hmac.compare_digest(str(sig or ""), expected)


def _notify_icon_url(conf):
    """生成 Bark (iOS 15+) 推送图标地址：自动跟随「设置 -> 品牌」图标，并附带 mtime 版本号便于本地缓存与换图刷新。"""
    base_url = (conf.get("public_url") or "").strip().rstrip("/")
    if not base_url:
        return ""
    lg = str(load_settings().get("brand_logo") or "").strip().lower()
    if lg.endswith((".jpg", ".jpeg")):
        ext = "jpg"
    elif lg.endswith(".webp"):
        ext = "webp"
    else:
        ext = "png"
    ver = brand_logo_ver() or "d"
    return "%s/api/brand/logo.%s?v=%s" % (base_url, ext, ver)


def _notify_thumb_url(conf, cat, name, has_thumb=None):
    """生成带短期 HMAC 签名的触发封面地址，供 Bark (WireGuard/局域网) 等免 Cookie 拉取单张高清触发图。"""
    base_url = (conf.get("public_url") or "").strip().rstrip("/")
    if not base_url or not name or cat not in CATS or safe_name(name) != name or name in (".", ".."):
        return ""
    exp = int(time.time()) + NOTIFY_THUMB_TTL
    sig = _notify_thumb_sig(cat, name, exp, conf=conf)
    return "%s/api/notify/thumb/%s/%s/trigger.jpg?exp=%d&sig=%s" % (
        base_url, urllib.parse.quote(cat), urllib.parse.quote(name), exp, sig,
    )


def _notify_event_info(conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """提取告警事件通用元数据，供飞书卡片、PushPlus 微信卡片与 Bark 通知复用"""
    d = os.path.join(ARCHIVE, cat, name) if name else ""
    meta = dict(meta_override) if isinstance(meta_override, dict) else {}
    if not meta and d:
        try:
            with open(os.path.join(d, "event.json"), encoding="utf-8", errors="ignore") as f:
                meta = json.load(f) or {}
        except Exception:
            if cat in image_media.CATS:
                meta = IMAGE_INDEX.get_event_meta(cat, name) or {}
    cat_name, color, detail = _reason_info(meta.get("reason"))
    if cat == "SavedClips" and not str(meta.get("reason", "")).startswith("sentry_"):
        cat_name, color = "手动保存", "grey"
    elif cat == "DriveClips":
        cat_name, color = "行车记录", "blue"
    elif cat == "RecentClips":
        cat_name, color = "最近 1 小时", "blue"
    cam_id = str(meta.get("camera", "")).strip()
    cam = CAM_NUM.get(int(cam_id)) if cam_id.isdigit() else None
    when = str(meta.get("timestamp") or name or datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S"))[:19].replace("T", " ").replace("_", " ")
    try:
        dt = datetime.datetime.strptime(when, "%Y-%m-%d %H:%M:%S")
        when = "%d月%d日 %02d:%02d:%02d" % (dt.month, dt.day, dt.hour, dt.minute, dt.second)
    except Exception:
        pass
    loc = " ".join(x for x in (meta.get("city") or "", meta.get("street") or "") if x).strip() or "位置未知"
    title = ("🧪 [测试] " if test else "🚨 ") + cat_name + (" · " + cam if cam else "")
    fields = [("时间", when), ("位置", loc), ("触发原因", detail)]
    if cam:
        fields.append(("触发镜头", "%s (#%s)" % (cam, cam_id)))
    base_url = (conf.get("public_url") or "").strip().rstrip("/")
    ev_url = ""
    if base_url:
        ev_url = ("%s/?ev=%s/%s" % (base_url, urllib.parse.quote(cat), urllib.parse.quote(name))) if name else base_url
    img_url = _notify_thumb_url(conf, cat, name, has_thumb=has_thumb)
    return {
        "cat_name": cat_name, "color": color, "detail": detail, "cam": cam, "cam_id": cam_id,
        "when": when, "loc": loc, "title": title, "fields": fields,
        "ev_url": ev_url, "img_url": img_url,
    }


def _feishu_card(conf, cat, name, img_key=None, test=False, meta_override=None, cam_count=None):
    """拼一张飞书卡片 (标题/时间/位置/原因/镜头/封面/查看按钮)"""
    info = _notify_event_info(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count)
    els = []
    if img_key:
        els.append({"tag": "img", "img_key": img_key, "alt": {"tag": "plain_text", "content": "触发画面"}})
    fields = info["fields"]
    for i in range(0, len(fields), 2):
        els.append({"tag": "div", "fields": [
            {"is_short": True, "text": {"tag": "lark_md", "content": "**%s**\n%s" % (k, v)}}
            for k, v in fields[i:i + 2]]})
    if info["ev_url"]:
        els.append({"tag": "action", "actions": [
            {"tag": "button", "text": {"tag": "plain_text", "content": "查看录像"},
             "url": info["ev_url"], "type": "primary"}]})
    if test:
        els.append({"tag": "note", "elements": [{"tag": "plain_text", "content": "这是一条测试推送"}]})
    return {
        "config": {"wide_screen": True},
        "header": {"template": info["color"], "title": {"tag": "plain_text", "content": info["title"]}},
        "elements": els,
    }


def _pushplus_ready(conf):
    return bool(conf.get("pushplus_enabled") and str(conf.get("pushplus_token") or "").strip())


def _feishu_active(conf):
    return bool(conf.get("feishu_enabled") and (_dm_ready(conf) or str(conf.get("webhook") or "").strip()))


def _pushplus_payload(conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """构造 PushPlus 微信公众号 HTML 告警卡片 (含清晰标题 + 信息表 + F50 回看链接)"""
    info = _notify_event_info(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    accent = {"red": "#dc2626", "orange": "#d97706", "blue": "#087fa1", "grey": "#475569"}.get(info["color"], "#087fa1")
    # 免费实名版微信模板消息卡片优先展示 title, 把触发原因直接放进 title 一眼可见
    title = info["title"]
    if info["detail"] and info["detail"] not in title:
        title = "%s · %s" % (title, info["detail"])
    rows_html = []
    for k, v in info["fields"]:
        rows_html.append(
            "<tr>"
            "<td style=\"padding:7px 10px 7px 0;color:#64748b;font-size:13px;white-space:nowrap;vertical-align:top;\">%s</td>"
            "<td style=\"padding:7px 0;color:#0f172a;font-size:14px;font-weight:600;word-break:break-word;\">%s</td>"
            "</tr>" % (html.escape(str(k)), html.escape(str(v)))
        )
    img_block = ""
    if info["img_url"].lower().startswith("https://"):
        safe_img = html.escape(info["img_url"], quote=True)
        img_block = (
            "<div style=\"margin-bottom:10px;\">"
            "<img src=\"%s\" alt=\"触发画面\" style=\"display:block;width:100%%;border-radius:8px;background:#0f172a;\">"
            "</div>" % safe_img
        )
    brand_label = html.escape(brand_name() or BRAND_NAME_DEFAULT)
    link_block = ""
    if info["ev_url"]:
        safe_url = html.escape(info["ev_url"], quote=True)
        link_block = (
            "<div style=\"margin-top:16px;\">"
            "<a href=\"%s\" target=\"_blank\" rel=\"noopener\" style=\"display:block;text-align:center;padding:11px 16px;border-radius:8px;"
            "background:%s;color:#ffffff;text-decoration:none;font-size:14px;font-weight:600;\">打开 %s 查看完整录像</a>"
            "<div style=\"margin-top:8px;font-size:12px;color:#64748b;line-height:1.5;word-break:break-all;\">"
            "需连接家庭 Wi-Fi 或开启 WireGuard；若微信拦截可点右上角「在默认浏览器打开」或复制下方链接：<br>"
            "<a href=\"%s\" target=\"_blank\" rel=\"noopener\" style=\"color:%s;text-decoration:underline;user-select:all;-webkit-user-select:all;\">%s</a></div>"
            "</div>" % (safe_url, accent, brand_label, safe_url, accent, safe_url)
        )
    foot = "<div style=\"margin-top:14px;padding-top:10px;border-top:1px solid #e2e8f0;font-size:12px;color:#94a3b8;\">这是一条来自 %s 的测试推送</div>" % brand_label if test else ""
    body_html = (
        "<div style=\"font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Segoe UI',sans-serif;max-width:520px;margin:0 auto;padding:4px 2px;\">"
        "<div style=\"background:%s;color:#ffffff;padding:12px 14px;border-radius:10px 10px 0 0;font-size:16px;font-weight:700;\">%s</div>"
        "<div style=\"background:#ffffff;border:1px solid #e2e8f0;border-top:0;border-radius:0 0 10px 10px;padding:12px 14px;\">"
        "%s<table style=\"width:100%%;border-collapse:collapse;\">%s</table>"
        "%s%s"
        "</div></div>" % (accent, html.escape(info["title"]), img_block, "".join(rows_html), link_block, foot)
    )
    payload = {
        "token": str(conf.get("pushplus_token") or "").strip(),
        "title": title[:100],
        "content": body_html,
        "template": "html",
        "channel": "wechat",
    }
    topic = str(conf.get("pushplus_topic") or "").strip()
    if topic:
        payload["topic"] = topic
    return payload


def _pushplus_send(conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """发送一条 PushPlus 微信公众号告警消息; 返回 (成功?, 提示)"""
    token = str(conf.get("pushplus_token") or "").strip()
    if not token:
        return False, "微信 (PushPlus) 未配置: 请先填写 Token"
    payload = _pushplus_payload(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    try:
        j = _post_json(PUSHPLUS_API, payload, timeout=20)
        code = j.get("code")
        if code != 200:
            if code == 905:
                raise RuntimeError("PushPlus 账号未实名认证 (code=905)，请先在 pushplus.plus 完成实名")
            if code in (900, 901):
                raise RuntimeError("PushPlus Token 无效或已失效 (code=%s)" % code)
            raise RuntimeError("%s (code=%s)" % (j.get("msg") or "发送失败", code))
    except Exception as ex:
        return False, "微信推送失败: %s" % str(ex)[:140]
    topic = str(conf.get("pushplus_topic") or "").strip()
    return True, "已推送到微信 (PushPlus%s)" % ((" · 群组 " + topic) if topic else "")


def _bark_targets(raw):
    """解析 Bark 推送地址或 Device Key（支持官方 URL、自建服务器 URL、纯 Key 及逗号/换行分隔多设备）"""
    text = str(raw or "").strip()
    if not text:
        return []
    out = []
    seen = set()
    for part in re.split(r"[,，;\s]+", text):
        item = part.strip()
        if not item:
            continue
        url = ""
        if "://" in item:
            u = urllib.parse.urlsplit(item)
            if u.scheme not in ("http", "https") or not u.hostname:
                continue
            segs = [s for s in (u.path or "").split("/") if s]
            if not segs:
                continue
            # 官方 api.day.app 兼容用户直接粘贴 App 示例链接 (含 /示例内容 或查询参数), 仅保留 /<device_key>
            if u.hostname.lower() == "api.day.app":
                if segs[0] == "push":
                    continue
                path = "/" + segs[0]
            else:
                path = "/" + "/".join(segs)
            url = "%s://%s%s" % (u.scheme.lower(), u.netloc, path)
        elif re.match(r"^[A-Za-z0-9_-]{8,128}$", item):
            url = "%s/%s" % (BARK_DEFAULT_SERVER, item)
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _bark_ready(conf):
    return bool(conf.get("bark_enabled") and _bark_targets(conf.get("bark_url")))


def _bark_payload(conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """构造 Bark (iOS) POST JSON 推送载荷"""
    info = _notify_event_info(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    level = str(conf.get("bark_level") or "timeSensitive").strip()
    if level not in BARK_LEVELS:
        level = "timeSensitive"
    if level == "auto":
        level = "critical" if info["color"] in ("red", "orange") else "timeSensitive"
    group = str(conf.get("bark_group") or "").strip() or "哨兵监控"
    brand_label = brand_name() or BRAND_NAME_DEFAULT
    lines = ["%s · %s" % (info["when"], info["loc"])]
    if info["ev_url"]:
        lines.append("轻点通知打开 %s 查看录像" % brand_label)
    if test:
        lines.append("这是一条来自 %s 的测试推送" % brand_label)
    payload = {
        "title": info["title"],
        "body": "\n".join(lines),
        "group": group,
        "level": level,
        "isArchive": "1",
    }
    if info["detail"] and info["detail"] not in info["title"]:
        payload["subtitle"] = info["detail"]
    if info["ev_url"]:
        payload["url"] = info["ev_url"]
    if info["img_url"]:
        payload["image"] = info["img_url"]
    icon_url = _notify_icon_url(conf)
    if icon_url:
        payload["icon"] = icon_url
    return payload


def _bark_send(conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """发送一条 Bark (iOS) 告警通知; 返回 (成功?, 提示)"""
    targets = _bark_targets(conf.get("bark_url"))
    if not targets:
        return False, "Bark 未配置: 请先填写推送地址或 Device Key"
    payload = _bark_payload(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    ok_cnt = 0
    errs = []
    for target in targets:
        try:
            j = _post_json(target, payload, timeout=15)
            code = j.get("code")
            if code != 200:
                raise RuntimeError("%s (code=%s)" % (j.get("message") or j.get("msg") or "发送失败", code))
            ok_cnt += 1
        except Exception as ex:
            errs.append(str(ex)[:120])
    if ok_cnt == 0:
        return False, "Bark 推送失败: %s" % errs[0]
    if errs:
        return True, "已推送到 Bark (%d/%d 台设备，失败: %s)" % (ok_cnt, len(targets), errs[0][:60])
    if len(targets) > 1:
        return True, "已推送到 Bark (%d 台设备)" % ok_cnt
    return True, "已推送到 Bark (iOS)"


def _feishu_push_one(conf, cat, name, test=False):
    """执行单通道飞书推送; 返回 (成功?, 提示)"""
    dm = _dm_ready(conf)
    hook = str(conf.get("webhook") or "").strip()
    use_dm = dm and (conf.get("mode") != "group" or not hook)
    if not use_dm and not hook:
        return False, "飞书未配置: 需要 App ID/Secret + 接收人 (私聊), 或群机器人 webhook"
    img_key = None
    warn = ""
    if conf.get("app_id") and conf.get("app_secret"):
        try:
            img_data, img_ct = _event_trigger_image(cat, name)
            if img_data and img_ct:
                img_key = _feishu_upload_bytes(conf, img_data, img_ct)
            else:
                warn = " (没抽到封面帧)"
        except Exception as ex:
            warn = " (封面未附上: %s)" % str(ex)[:80]
    else:
        warn = " (未配 app_id/app_secret, 只发文字卡片)"
    # 视频模式: 先把触发摄像头那一路上传成视频消息, 再补一条精简卡片(带查看按钮)
    if use_dm and (conf.get("media") or "thumb") == "video":
        try:
            fp, off, _meta = _pick_clip(cat, name, allow_image=True)
            if not fp:
                raise RuntimeError("没有可用的视频片段")
            dur = int(conf.get("vdur") or 30)
            vid = _make_push_video(fp, off, conf.get("quality") or "480p", dur)
            fk = _feishu_upload_file(conf, vid, dur)
            _feishu_send_media(conf, fk, img_key or "")
            try:
                _feishu_send_dm(conf, _feishu_card(conf, cat, name, img_key=None, test=test))
            except Exception:
                pass
            mb = os.path.getsize(vid) / 1048576.0
            return True, "已推送 %d 秒视频 (%.1fMB) 到飞书私聊" % (dur, mb) + warn
        except Exception as ex:
            warn = " (视频没发成, 已回落封面卡片: %s)" % str(ex)[:90]
    card = _feishu_card(conf, cat, name, img_key=img_key, test=test)
    try:
        if use_dm:
            _feishu_send_dm(conf, card)
            return True, "已推送到你的飞书私聊" + warn
        j = _post_json(hook, {"msg_type": "interactive", "card": card})
        code = j.get("code", j.get("StatusCode", -1))
        if code not in (0, None):
            raise RuntimeError("%s (code=%s)" % (j.get("msg") or j.get("StatusMessage") or "发送失败", code))
    except Exception as ex:
        return False, "飞书推送失败: %s" % str(ex)[:140]
    return True, "已推送到飞书群" + warn


def _dm_target(conf):
    """返回 (receive_id, receive_id_type); 没配返回 (None, None)。
    自动识别: ou_/on_ → open_id, oc_ → chat_id, 含 @ → email"""
    rid = str(conf.get("receive_id") or "").strip()
    if not rid:
        return None, None
    t = str(conf.get("receive_id_type") or "").strip()
    if not t:
        if rid.startswith("oc_"):
            t = "chat_id"
        elif "@" in rid:
            t = "email"
        else:
            t = "open_id"
    return rid, t


def _dm_ready(conf):
    rid, _t = _dm_target(conf)
    return bool(rid and conf.get("app_id") and conf.get("app_secret"))


def _feishu_send_dm(conf, card):
    """用自建应用机器人给指定用户发卡片 — 只进你和机器人的单聊, 别人看不到"""
    rid, rtype = _dm_target(conf)
    url = FEISHU_API + "/im/v1/messages?receive_id_type=" + urllib.parse.quote(rtype)
    payload = {"receive_id": rid, "msg_type": "interactive",
               "content": json.dumps(card, ensure_ascii=False)}
    j = _post_json(url, payload, timeout=20,
                   headers={"Authorization": "Bearer " + _feishu_token(conf)})
    if j.get("code") != 0:
        raise RuntimeError("%s (code=%s)" % (j.get("msg") or "发送失败", j.get("code")))
    return True


NOTIFY_POLL_SECONDS = 5


def notify_push(cat, name, test=False, channel=None, meta_override=None, cam_count=None, has_thumb=None):
    """推送一条告警到已启用通道 (微信 PushPlus / Bark / 飞书); channel 可指定单通道测试"""
    conf = notify_conf()
    if channel == "pushplus":
        return _pushplus_send(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    if channel == "bark":
        return _bark_send(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    if channel == "feishu":
        return _feishu_push_one(conf, cat, name, test=test)
    do_pp = _pushplus_ready(conf)
    do_bark = _bark_ready(conf)
    do_fs = _feishu_active(conf)
    if not do_pp and not do_bark and not do_fs:
        return False, "未配置可用推送通道: 请先开启并配置微信 (PushPlus)、Bark 或飞书"
    results = []
    if do_pp:
        results.append(_pushplus_send(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb))
    if do_bark:
        results.append(_bark_send(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb))
    if do_fs:
        results.append(_feishu_push_one(conf, cat, name, test=test))
    if len(results) == 1:
        return results[0]
    any_ok = any(ok for ok, _m in results)
    summary = "；".join(msg for _ok, msg in results)
    return any_ok, summary


def _ev_ts(name):
    """从事件目录名 YYYY-MM-DD_HH-MM-SS 解析事件真实发生时间; 失败返回 0"""
    try:
        return time.mktime(time.strptime(name, "%Y-%m-%d_%H-%M-%S"))
    except Exception:
        return 0


def notify_scan():
    """直接扫描车机 U 盘镜像中的新哨兵事件 (无镜像时回退扫描归档), 读到 event.json 即推微信/Bark; 返回本轮推送条数"""
    if not storage_card_ready():
        return 0
    conf = notify_conf()
    do_pp = _pushplus_ready(conf)
    do_bark = _bark_ready(conf)
    do_fs = _feishu_active(conf)
    if not conf.get("enabled") or not (do_pp or do_bark or do_fs):
        return 0
    st = _nstate_load()
    before_state = json.dumps(st, sort_keys=True, ensure_ascii=False) if os.path.isfile(NOTIFY_STATE) else None
    seen = st.setdefault("seen", {})
    tries = st.setdefault("try", {})
    first = not st.get("init")
    delay = max(5, int(conf.get("delay") or 20))
    cats = ["SentryClips"] + (["SavedClips"] if conf.get("saved") else [])
    sent = 0
    usb_events = IMAGE_INDEX.scan_event_metas(cats)
    if usb_events is not None:
        # U 盘镜像可用时仅直读 U 盘事件，避免重复扫描归档区并消除归档拷贝延迟
        for cat in cats:
            if sent >= 3:
                break
            cmap = usb_events.get(cat) or {}
            for name in sorted(cmap):
                if not re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", name):
                    continue
                key = cat + "/" + name
                if key in seen:
                    continue
                ev_info = cmap[name]
                now = time.time()
                ev_ts = _ev_ts(name)
                if ev_ts and now - ev_ts > 24 * 3600:
                    seen[key] = int(now)         # 历史事件(>24h), 不推
                    continue
                if first or (ev_ts and now - ev_ts > 6 * 3600):
                    seen[key] = int(now)         # 首次启用或超过 6h 的旧事件不补推
                    continue
                # 飞书通道需抽帧/视频，按 delay 等片段写稳；纯微信/Bark 读到 event.json 即时推送
                if do_fs:
                    newest = ev_info.get("newest_mtime") or ev_info.get("mtime") or 0
                    if newest and now - newest < delay:
                        continue
                ok, msg = notify_push(
                    cat, name,
                    meta_override=ev_info.get("meta"),
                    cam_count=ev_info.get("video_count") or 0,
                    has_thumb=ev_info.get("has_thumb"),
                )
                st["last"] = {"at": int(time.time()), "ok": ok, "msg": msg, "ev": key}
                if ok:
                    sent += 1
                    seen[key] = int(now)
                    tries.pop(key, None)
                else:
                    tries[key] = tries.get(key, 0) + 1
                    if tries[key] >= 3:
                        seen[key] = int(now)
                        tries.pop(key, None)
                if sent >= 3:
                    break
    else:
        # 无车机 U 盘镜像时的归档目录兜底扫描
        for cat in cats:
            if sent >= 3:
                break
            base = os.path.join(ARCHIVE, cat)
            if not os.path.isdir(base):
                continue
            for name in sorted(os.listdir(base)):
                if not re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}$", name):
                    continue
                key = cat + "/" + name
                if key in seen:
                    continue
                d = os.path.join(base, name)
                newest = 0.0
                try:
                    for f in os.listdir(d):
                        newest = max(newest, os.path.getmtime(os.path.join(d, f)))
                except OSError:
                    continue
                now = time.time()
                if now - newest < delay:
                    continue
                ev_ts = _ev_ts(name)
                if ev_ts and now - ev_ts > 24 * 3600:
                    seen[key] = int(now)
                    continue
                if first or now - newest > 6 * 3600:
                    seen[key] = int(now)
                    continue
                ok, msg = notify_push(cat, name)
                st["last"] = {"at": int(time.time()), "ok": ok, "msg": msg, "ev": key}
                if ok:
                    sent += 1
                    seen[key] = int(now)
                    tries.pop(key, None)
                else:
                    tries[key] = tries.get(key, 0) + 1
                    if tries[key] >= 3:
                        seen[key] = int(now)
                        tries.pop(key, None)
                if sent >= 3:
                    break
    if first:
        st["init"] = 1
    if len(seen) > 3000:
        for k in sorted(seen, key=lambda x: seen.get(x) or 0)[:len(seen) - 2000]:
            seen.pop(k, None)
    if json.dumps(st, sort_keys=True, ensure_ascii=False) != before_state:
        _nstate_save(st)
    return sent


def notify_loop():
    time.sleep(NOTIFY_POLL_SECONDS)
    while True:
        try:
            notify_scan()
        except Exception:
            pass
        time.sleep(NOTIFY_POLL_SECONDS)


def notify_status():
    conf = notify_conf()
    st = _nstate_load()
    rid, rtype = _dm_target(conf)
    return {
        "enabled": bool(conf.get("enabled")),
        "feishu_enabled": bool(conf.get("feishu_enabled")),
        "feishu_ready": _feishu_active(conf),
        "pushplus_enabled": bool(conf.get("pushplus_enabled")),
        "pushplus_ready": _pushplus_ready(conf),
        "has_pushplus_token": bool(conf.get("pushplus_token")),
        "pushplus_topic": conf.get("pushplus_topic") or "",
        "bark_enabled": bool(conf.get("bark_enabled")),
        "bark_ready": _bark_ready(conf),
        "has_bark_url": bool(_bark_targets(conf.get("bark_url"))),
        "bark_group": conf.get("bark_group") or "",
        "bark_level": conf.get("bark_level") if conf.get("bark_level") in BARK_LEVELS else "timeSensitive",
        "mode": conf.get("mode") or "dm",
        "webhook": conf.get("webhook") or "",
        "app_id": conf.get("app_id") or "",
        "has_secret": bool(conf.get("app_secret")),
        "receive_id": rid or "",
        "receive_id_type": rtype or "",
        "dm_ready": _dm_ready(conf),
        "public_url": conf.get("public_url") or "",
        "saved": bool(conf.get("saved")),
        "delay": int(conf.get("delay") or 20),
        "media": conf.get("media") or "thumb",
        "quality": conf.get("quality") or "480p",
        "vdur": int(conf.get("vdur") or 30),
        "last": st.get("last") or {},
        "sent_total": len(st.get("seen") or {}),
    }


def _variant_path(fp, qv, codec=None, mode=None):
    """清晰度缓存文件路径; 源文件或编解码引擎/格式一变自然换 key, 不会拿旧缓存糊弄"""
    try:
        ident, sz, _mtime_ns, mtime = _media_stat_key(fp)
    except OSError:
        return ""
    pref_m, pref_c = video_codec_prefs()
    m = vpu_codec.normalize_decode_mode(mode if mode is not None else pref_m)
    c = vpu_codec.normalize_video_codec(codec if codec is not None else pref_c)
    key = hashlib.md5(("%s|%d|%d|%s|%s|%s|%s" % (ident, sz, mtime, qv, RES_ENC_VER, m, c)).encode()).hexdigest()
    return os.path.join(RES_DIR, key + ".mp4")


def _variant_ready(fp, qv, codec=None, mode=None):
    p = _variant_path(fp, qv, codec=codec, mode=mode)
    try:
        return bool(p) and os.path.getsize(p) > 0
    except OSError:
        return False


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
    readings = []
    for path in _thermal_files:
        try:
            with open(path) as f:
                value = int(f.read()) / 1000
            if 0 < value < 150:
                readings.append(value)
        except (ValueError, OSError):
            continue
    return max(readings, default=None)


def hybrid_burst_allowed():
    """Allow 4s cold-start CPU-decode + VPU-encode hybrid burst only when SoC is cool (<65°C, hysteresis <62°C).

    Prevents the ~+19°C transient burst junction spike from ever touching the 78°C HW throttle tier
    during hot summer cabin standby.
    """
    global _hybrid_burst_last, _hybrid_burst_hold, _thermal_value
    with _thermal_lock:
        now = time.monotonic()
        if _hybrid_burst_last and now - _hybrid_burst_last < .4:
            return not _hybrid_burst_hold
        hot = _read_thermal_max()
        if hot is None and os.name != "posix" and not _thermal_files:
            _hybrid_burst_last = now
            _hybrid_burst_hold = False
            return True
        if hot is None:
            _hybrid_burst_last = now
            _hybrid_burst_hold = True
            return False
        _thermal_value = hot
        if _hybrid_burst_hold:
            if hot < 62.0:
                _hybrid_burst_hold = False
        elif hot >= 65.0:
            _hybrid_burst_hold = True
        _hybrid_burst_last = now
        return not _hybrid_burst_hold


def hw_thermal_tier():
    """Decoupled thermal budget for VPU hardware transcoding (low CPU load ~20-30%).

    Returns:
      3: full speed (< 78°C; allows 4-slot seek/low-water burst + 2-slot steady-state)
      2: warm throttle (78-84°C; caps to 2 slots)
      0: hard safety stop (>= 85°C or missing thermal sensors; resumes after 3s < 78°C)
    """
    global _hw_thermal_last, _hw_thermal_mode, _hw_thermal_hold, _hw_thermal_cool_since, _thermal_value
    with _thermal_lock:
        now = time.monotonic()
        if _hw_thermal_last and now - _hw_thermal_last < .4:
            return _hw_thermal_mode
        hot = _read_thermal_max()
        if hot is None and os.name != "posix" and not _thermal_files:
            _hw_thermal_last = now
            _hw_thermal_mode = 3
            return _hw_thermal_mode
        if hot is None or hot >= 85:
            _hw_thermal_hold = True
        if _hw_thermal_hold:
            if hot is not None and hot < 78:
                if _hw_thermal_cool_since is None:
                    _hw_thermal_cool_since = now
                if now - _hw_thermal_cool_since >= 3:
                    _hw_thermal_hold = False
                    _hw_thermal_cool_since = None
            else:
                _hw_thermal_cool_since = None
        if _hw_thermal_hold:
            _hw_thermal_mode = 0
        elif hot >= 78 or (_hw_thermal_mode == 2 and hot >= 75):
            _hw_thermal_mode = 2
        else:
            _hw_thermal_mode = 3
        _hw_thermal_last = now
        if hot is not None:
            _thermal_value = hot
        return _hw_thermal_mode


def preview_cores():
    global _thermal_last, _thermal_value, _sw_thermal_value, _thermal_mode, _thermal_hold, _thermal_recovering, _thermal_cool_since
    with _thermal_lock:
        now = time.monotonic()
        elapsed = now - _thermal_last
        if elapsed < .4:
            return _thermal_mode
        hot = _read_thermal_max()
        rising = (hot is not None and _sw_thermal_value is not None and elapsed <= 2
                  and hot >= 65 and hot - _sw_thermal_value >= 3 * elapsed)
        if hot is None or hot >= 78:
            _thermal_hold = True
            _thermal_recovering = False
        if _thermal_hold:
            if hot is not None and hot < 70:
                if _thermal_cool_since is None:
                    _thermal_cool_since = now
                if now - _thermal_cool_since >= 3:
                    _thermal_hold = False
                    _thermal_recovering = True
                    _thermal_cool_since = None
            else:
                _thermal_cool_since = None
        if _thermal_hold:
            _thermal_mode = 0
        elif _thermal_recovering:
            # Resume at reduced load; require a second stable cool interval before
            # returning to normal throughput and the existing startup boost.
            _thermal_mode = 2
            if hot < 65:
                if _thermal_cool_since is None:
                    _thermal_cool_since = now
                if now - _thermal_cool_since >= 3:
                    _thermal_recovering = False
                    _thermal_cool_since = None
                    _thermal_mode = 3
            else:
                _thermal_cool_since = None
        elif hot >= 70 or rising or (_thermal_mode == 2 and hot >= 67):
            _thermal_mode = 2
        else:
            _thermal_mode = 3
        _thermal_last, _thermal_value, _sw_thermal_value = now, hot, hot
        return _thermal_mode


def preview_memory_available():
    try:
        with open("/proc/meminfo") as info:
            for line in info:
                if line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
                    if avail_kb < 220000 and _PREVIEW_LRU_BYTES[0] > 16 * 1024 * 1024:
                        _preview_lru_trim(max_bytes=16 * 1024 * 1024)
                        with open("/proc/meminfo") as info2:
                            for line2 in info2:
                                if line2.startswith("MemAvailable:"):
                                    avail_kb = int(line2.split()[1])
                                    break
                    return avail_kb >= 180000
    except (OSError, ValueError):
        pass
    return True


def preview_event(key):
    fp, quality = key
    if _is_img(fp):
        return "%s/%s" % (fp.cat, fp.event), quality
    return os.path.dirname(fp), quality


class SentryPreviewJobs:
    """Only the demand worker owns these stopped encoders. Q_SEM still limits running encoders."""
    def __init__(self):
        self.stopped = {}

    def discard(self, key):
        proc, tmp, _mask, _deadline = self.stopped.pop(key)
        if proc.poll() is None:
            vpu_codec.kill_proc_tree(proc)
        proc.wait()
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass

    def prune(self, keys):
        events = {preview_event(key) for key in keys}
        now = time.monotonic()
        for key, (proc, tmp, _, deadline) in list(self.stopped.items()):
            out = _variant_path(*key)
            if (preview_event(key) not in events or now >= deadline or proc.poll() is not None
                    or not out or not tmp.startswith(out + ".") or _variant_ready(*key)):
                self.discard(key)
        while self.stopped and not preview_memory_available():
            self.discard(next(iter(self.stopped)))

    def park(self, key, proc, tmp, mask, deadline):
        if not any(preview_event(k) == preview_event(key) for k in live_keys()):
            return False
        if not preview_memory_available():
            return False
        vpu_codec.kill_proc_tree(proc, signal.SIGSTOP)
        self.stopped[key] = (proc, tmp, mask, deadline)
        return True


_LITTLE_CORES_CACHE = None


def _little_cores():
    """Return sorted CPU IDs of the low-power (little) cluster on heterogeneous SoCs, or [] otherwise."""
    global _LITTLE_CORES_CACHE
    if _LITTLE_CORES_CACHE is not None:
        return list(_LITTLE_CORES_CACHE)
    if os.name != "posix":
        _LITTLE_CORES_CACHE = ()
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
            _LITTLE_CORES_CACHE = tuple(sorted(c for c, v in caps.items() if v < threshold))
            return list(_LITTLE_CORES_CACHE)
    _LITTLE_CORES_CACHE = ()
    return []


def _hw_preview_affinity(quality, profile, hetero_hybrid=False, hyb_slot=None):
    """Return (threads_override, hw_affinity_list) for HW preview/variant pipelines."""
    prof = vpu_codec.normalize_power_profile(profile)
    little = _little_cores()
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


def run_variant(cmd, wanted, jobs=None, key=None, preferred=None, hd_preview=False, startup_boost=False,
                on_poll=None, poll_interval=0.45, hw_pipeline=False, hw_affinity=None):
    count = hw_thermal_tier() if hw_pipeline else preview_cores()
    if (not count and (wanted is not None or (os.name == "posix" and _thermal_files))) or (wanted is not None and not wanted()):
        return False
    available = sorted(os.sched_getaffinity(0))
    target = [n for n in (preferred or (4, 5, 6, 7)) if n in available] or available
    hw_target = [n for n in hw_affinity if n in available] if hw_affinity else None
    def cpu_mask(core_count):
        if hw_pipeline:
            if hw_target:
                return hw_target
            # HW / hybrid pipelines run up to 4 concurrent multi-process chains (demux/dec/enc/mux);
            # let Linux EAS schedule across all available big+little cores instead of cramming
            # 12-20 processes onto 4 cores (saves ~260ms on 4th-camera cold seek).
            return available
        if core_count <= 0:
            return target[:2]
        if (hd_preview and startup_boost and core_count == 3 and len(target) >= 4
                and _thermal_value is not None and _thermal_value < 65):
            return target[:4]
        return target[:min(core_count, len(target))]

    mask = cpu_mask(count)
    launcher = 'import os,sys;os.sched_setaffinity(0,set(map(int,sys.argv[1].split(","))));os.execvp(sys.argv[2],sys.argv[2:])'
    if jobs is not None and key in jobs.stopped and jobs.stopped[key][1] != cmd[-1]:
        jobs.discard(key)
    saved = jobs.stopped.pop(key, None) if jobs is not None else None
    if saved:
        proc, _tmp, mask, deadline = saved
    else:
        if jobs is not None:
            # Allow all six cameras to swap places. Evict only when starting a seventh job.
            if len(jobs.stopped) >= 6:
                requested = set(live_keys())
                victim = next((k for k in jobs.stopped if k not in requested), next(iter(jobs.stopped)))
                jobs.discard(victim)
            # A stopped child must also exit if the viewer is killed or restarted.
            launcher = ("import ctypes,os,signal\n"
                        "if ctypes.CDLL(None).prctl(1,signal.SIGKILL,0,0,0) or os.getppid()!=%d: raise SystemExit(1)\n"
                        % os.getpid()) + launcher
        cpu_list = ','.join(map(str, mask))
        pin = [sys.executable, '-c', launcher, cpu_list]
        if (preferred or hw_target) and not jobs and shutil.which('taskset'):
            pin = ['taskset', '-c', cpu_list]
        popen_kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if os.name == "posix":
            popen_kw["start_new_session"] = True
        proc = subprocess.Popen(pin + cmd, **popen_kw)
        deadline = time.monotonic() + 900
    parked = False
    try:
        if saved:
            vpu_codec.kill_proc_tree(proc, signal.SIGCONT)
        while time.monotonic() < deadline:
            try:
                return proc.wait(timeout=poll_interval) == 0
            except subprocess.TimeoutExpired:
                if on_poll is not None:
                    on_poll(False)
                count = hw_thermal_tier() if hw_pipeline else preview_cores()
                if (not count and (wanted is not None or (os.name == "posix" and _thermal_files))) or (wanted is not None and not wanted()):
                    # A thermal hold must stop CPU use without erasing the partial Sentry preview.
                    if jobs is not None:
                        parked = jobs.park(key, proc, cmd[-1], mask, deadline)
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
            vpu_codec.kill_proc_tree(proc)
            proc.wait()


def get_variant(fp, qv, slot=True, wanted=None, jobs=None):
    """返回 qv 清晰度的缓存文件路径; 没有就排队转码一份 (最多2个并发), 失败回退原文件。
    slot=False 表示调用方自己已持有 Q_SEM 名额 (后台预热用, 免得跟用户请求抢两个槽)"""
    mode, codec = video_codec_prefs()
    out = _variant_path(fp, qv, codec=codec, mode=mode)
    if not out:
        return fp
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out
    if not os.path.isfile(FFMPEG_BIN):
        return fp
    if slot:
        # 排队等空闲转码槽 (最多 10 分钟, 超时回退原文件); 期间的等待要让预热线程看见
        USER_TRANS[0] += 1
        try:
            got = Q_SEM.acquire(timeout=600)
        finally:
            USER_TRANS[0] = max(0, USER_TRANS[0] - 1)
        if not got:
            return fp
    try:
        if os.path.isfile(out) and os.path.getsize(out) > 0:  # 别人刚转完
            return out
        if not preview_memory_available():
            return fp
        try:
            inp = ffmpeg_input_for(fp)
        except OSError:
            return fp
        w, h, kbps = RES_SCALE[qv]
        tmp = out + ".%d_%d.tmp" % (os.getpid(), threading.get_ident())
        # 子进程把 oom_score_adj 调回正数 (父进程是 -300 会被继承), OOM 时优先杀转码而不是主服务
        cmd, used_hw = vpu_codec.build_variant_cmd(
            inp, tmp, w, h, kbps, mode, codec, FFMPEG_BIN, FFPROBE_BIN, fps=24,
            fp=fp, open_media_fn=_open_media,
        )
        try:
            # Never SIGSTOP-park hardware VPU pipelines (pausing mid-session can hold VPU locks).
            _, var_hw_aff = _hw_preview_affinity(qv, video_power_profile(), hetero_hybrid=False) if used_hw else (None, None)
            ok = run_variant(cmd, wanted, (None if used_hw else jobs), (fp, qv),
                             hw_pipeline=used_hw, hw_affinity=var_hw_aff)
            if used_hw and not (ok and os.path.isfile(tmp) and os.path.getsize(tmp) > 0) and (wanted is None or wanted()):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                sw_cmd, _ = vpu_codec.build_variant_cmd(
                    inp, tmp, w, h, kbps, "sw", codec, FFMPEG_BIN, FFPROBE_BIN, fps=24,
                )
                ok = run_variant(sw_cmd, wanted, jobs, (fp, qv))
            if ok and os.path.isfile(tmp) and os.path.getsize(tmp) > 0:
                os.replace(tmp, out)
                schedule_res_cleanup()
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
            Q_SEM.release()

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
    now = time.monotonic()
    with _live_changed:
        sessions = sorted((s for s in _live_clients.values() if s[1] > now and s[2]),
                          key=lambda s: (len(s[2]) != 1, -s[1]))
        return list(dict.fromkeys(key for session in sessions for key in session[2]))


def preheat_allowed():
    with _live_changed:
        if any(s[3] and s[1] > time.monotonic() for s in _live_clients.values()):
            return False
    return preview_cores() == 3


def live_worker():
    retry = {}
    jobs = SentryPreviewJobs()
    while True:
        delay = .5
        try:
            keys = live_keys()
            jobs.prune(keys)
            now = time.monotonic()
            retry = {k: t for k, t in retry.items() if k in keys and t > now}
            key = next((k for k in keys if k not in retry and not _variant_ready(*k)), None)
            if key is None:
                delay = 5 if not retry else 1
            elif not USER_TRANS[0] and preview_cores() and Q_SEM.acquire(blocking=False):
                try:
                    sentry = (key[0].cat == 'SentryClips') if _is_img(key[0]) else (
                        os.path.basename(os.path.dirname(os.path.dirname(key[0]))) == 'SentryClips')
                    get_variant(*key, slot=False, wanted=lambda: key in live_keys() and not USER_TRANS[0],
                                jobs=jobs if sentry else None)
                    if key not in jobs.stopped and not _variant_ready(*key):
                        retry[key] = time.monotonic() + 3
                finally:
                    Q_SEM.release()
                continue
        except Exception as exc:
            print("preview worker:", type(exc).__name__, flush=True)
            delay = 2
        with _live_changed:
            _live_changed.wait(timeout=delay)


def playback_archive_name(url):
    parts = url.split("/")
    if (len(parts) != 5 or parts[:2] != ["", "media"] or parts[2] not in CATS
            or not all(safe_name(p) == p and p not in (".", "..") for p in parts[3:])
            or not parts[-1].lower().endswith(".mp4")):
        return None
    return "/archive/" + "/".join(parts[2:])


def live_demand(body):
    global _live_worker_started
    if not isinstance(body, dict):
        return None
    client, rev, paths, qv = (body.get(k) for k in ('client', 'rev', 'paths', 'q'))
    if not isinstance(client, str) or not re.fullmatch('[0-9a-f]{32}', client):
        return None
    if type(rev) is not int or not isinstance(paths, list) or len(paths) > 8 or qv not in (*RES_SCALE, 'orig'):
        return None
    keys, files = [], {}
    for url in paths:
        if not isinstance(url, str):
            return None
        path = urllib.parse.unquote(urllib.parse.urlsplit(url).path)
        name = playback_archive_name(path)
        if not name:
            return None
        fp = resolve_media_url(path)
        if not fp or qv == 'orig':
            continue
        keys.append((fp, qv))
        variant = next((q for q in dict.fromkeys((qv,'480p','360p','720p')) if _variant_ready(fp,q)), None)
        files[url] = url + '?livefile=' + variant if variant else url
    with _live_changed:
        now = time.monotonic()
        for old in [k for k, s in _live_clients.items() if s[1] <= now]:
            del _live_clients[old]
        prev = _live_clients.get(client)
        if prev and rev < prev[0]:
            return {}
        if not prev and len(_live_clients) >= 128:
            return {}
        _live_clients[client] = (rev, now + 24, keys, not body.get('closed'))
        if keys and not _live_worker_started:
            threading.Thread(target=live_worker, daemon=True).start()
            _live_worker_started = True
        _live_changed.notify()
    raw_watch = body.get("watch")
    if isinstance(raw_watch, str) and re.fullmatch(r"[0-9a-zA-Z_-]{1,64}", raw_watch):
        raw_gen = body.get("gen")
        gen_val = raw_gen if type(raw_gen) is int and raw_gen > 0 else 0
        if body.get("closed"):
            _cancel_watch_streams(raw_watch, gen=gen_val, permanent=True)
        elif qv == "orig":
            _cancel_watch_streams(raw_watch, gen=gen_val, permanent=False)
    return files


def playback_variant_state(fp, qv, codec=None, mode=None):
    if _variant_ready(fp, qv, codec=codec, mode=mode):
        return "ready"
    if not os.access(FFMPEG_BIN, os.X_OK):
        return "failed"
    eff_mode = mode if mode is not None else video_codec_prefs()[0]
    if eff_mode == "hw" and vpu_codec.probe_vpu_status(auto_load=False)["hw_available"]:
        return "pending" if hw_thermal_tier() else "cooling"
    return "pending" if preview_cores() else "cooling"


def _attach_timeline_preview_hints(events, cat, client_hevc=False):
    """Attach preview_spec (and prewarmed-480p tags for SentryClips/SavedClips) to /api/timeline?gaps=0.

    Eliminates 4x serial /api/playback-source RTTs on event open, clip switches, and quality changes
    while keeping prewarmed whole-file 480p variants zero-probe instant hits.
    """
    if not events or not os.access(FFMPEG_BIN, os.X_OK):
        return
    mode, pref_codec = video_codec_prefs()
    eff_hw = (mode == "hw" and vpu_codec.probe_vpu_status(auto_load=False)["hw_available"])
    eff_mode = "hw" if eff_hw else "sw"
    if not (hw_thermal_tier() if eff_hw else preview_cores()):
        return
    prev_codec = "h265" if (pref_codec == "h265" and client_hevc) else "h264"
    events[0]["preview_spec"] = {
        "seconds": PREVIEW_PART_SECONDS,
        "codec": prev_codec,
        "engine": eff_mode,
        "hevc": bool(client_hevc),
        "mimes": {q: vpu_codec.preview_mime(q, prev_codec, hw=eff_hw) for q in RES_SCALE},
    }
    if cat not in ("SentryClips", "SavedClips"):
        return
    res_mp4s = set()
    if prev_codec == pref_codec and os.path.isdir(RES_DIR):
        try:
            with os.scandir(RES_DIR) as it:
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
        arc_dir = os.path.join(ARCHIVE, cat, ev_name) if ev_name else ""
        for item in (ev.get("videos") or ()):
            pw = []
            if res_mp4s:
                fp = None
                fname = item.get("f") or ""
                src_kind = item.get("source") or ""
                if src_kind == "image" and ev_name and fname:
                    if img_vids is None:
                        img_ev = IMAGE_INDEX.list_category(cat, event=ev_name).get(ev_name) or {}
                        img_vids = img_ev.get("videos") or {}
                    fp = img_vids.get(fname)
                elif src_kind == "archive" and arc_dir and fname:
                    cand = os.path.join(arc_dir, fname)
                    if os.path.isfile(cand):
                        fp = os.path.realpath(cand)
                else:
                    url = item.get("url") or ""
                    fp = resolve_media_url(url) if url else None
                if fp:
                    vp = _variant_path(fp, PREWARM_Q, codec=prev_codec, mode=eff_mode)
                    if vp and os.path.basename(vp) in res_mp4s:
                        pw.append(PREWARM_Q)
            item["prewarm"] = pw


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
    if not watch or not gen or gen <= 0:
        return
    changed = False
    with _watch_gens_lock:
        if is_preview and gen > _watch_preview_gens.get(watch, 0):
            _watch_preview_gens[watch] = gen
            if len(_watch_preview_gens) > 128:
                for old_k in list(_watch_preview_gens.keys())[:64]:
                    if old_k != watch:
                        _watch_preview_gens.pop(old_k, None)
        prev = _watch_gens.get(watch, 0)
        if gen > prev:
            _watch_gens[watch] = gen
            changed = True
            if len(_watch_gens) > 128:
                for old_k in list(_watch_gens.keys())[:64]:
                    if old_k != watch:
                        _watch_gens.pop(old_k, None)
    if changed:
        with _part_queue_changed:
            _part_queue_changed.notify_all()
        with _part_ready_changed:
            _part_ready_changed.notify_all()


def _is_watch_gen_obsolete(watch, gen):
    if not watch or not gen or gen <= 0:
        return False
    with _watch_gens_lock:
        return gen < _watch_gens.get(watch, 0)


def _cancel_watch_streams(watch, gen=0, permanent=False):
    """Immediately cancel active/queued preview streams for `watch` (HW and SW).
    When `permanent=True` (player closed / switched to a new watchId), also advance
    `_watch_gens[watch]` past any in-flight prestart so no late thread can spin up.
    When `permanent=False` (same watchId switched to orig), idempotently advance
    `_watch_gens` to `max(gen, max_active_gen + 1, last_preview_gen + 1)` so even
    if `_active_streams` is momentarily empty during a rapid jump gap, late 480P
    requests are blocked while parallel `/media/?watch=` calls never over-bump.
    """
    if not watch:
        return
    cancelled_any = False
    max_active_gen = 0
    with _part_ready_changed:
        for s in _active_streams:
            if s.get("watch") == watch and not s.get("cancelled"):
                s["cancelled"] = True
                cancelled_any = True
                sg = s.get("gen") or 0
                if sg > max_active_gen:
                    max_active_gen = sg
    bump = max(int(gen or 0), max_active_gen + 1 if max_active_gen > 0 else 0)
    gen_changed = False
    with _watch_gens_lock:
        prev = _watch_gens.get(watch, 0)
        last_prev = _watch_preview_gens.get(watch, 0)
        eff_bump = max(bump, last_prev + 1 if last_prev > 0 else 0)
        if permanent:
            target = max(prev + 1, eff_bump, 10 ** 9)
        else:
            target = max(prev, eff_bump) if eff_bump > 0 else prev
        if target > prev:
            _watch_gens[watch] = target
            gen_changed = True
            if len(_watch_gens) > 128:
                for old_k in list(_watch_gens.keys())[:64]:
                    if old_k != watch:
                        _watch_gens.pop(old_k, None)
    if cancelled_any or gen_changed:
        with _part_queue_changed:
            _part_queue_changed.notify_all()
        with _part_ready_changed:
            _part_ready_changed.notify_all()


def _preview_batch_size(quality, ahead, warm, startup_boost, cache_only=False, hw=False, remaining=None):
    if warm:
        return 4 if hw else 2
    if cache_only:
        return 6 if (quality == '720p' or hw) else 4
    if hw:
        # Continuous HW VPU streaming: encode from requested seek segment all the way
        # to clip end (or first already-cached segment) in one warm pipeline, eliminating
        # repeated cold-start cliffs.
        return max(1, int(remaining)) if remaining is not None else 60
    # SW mode (single CPU slot): run continuously up to 24s when uncontested,
    # and yield fairly after publishing >=4s if a peer camera needs the CPU slot.
    sw_cap = max(12, 24 // PREVIEW_PART_SECONDS)
    return min(sw_cap, max(1, int(remaining))) if remaining is not None else sw_cap


def _should_use_hybrid_pulse(fp, quality, eff_mode, transport, ahead, cache_only, profile=None):
    """Return True if this urgent cold-start request should run a 4s hybrid (CPU sw_dec + VPU hw_enc) burst."""
    if eff_mode != "hw" or transport != "m4s" or ahead or cache_only:
        return False
    prof = vpu_codec.normalize_power_profile(profile) if profile is not None else video_power_profile()
    if prof == "cool":
        return False
    if vpu_codec.has_vpu_transcode():
        return False
    if quality not in ("360p", "480p"):
        return False
    if not hybrid_burst_allowed():
        return False
    try:
        inp = ffmpeg_input_for(fp)
    except OSError:
        return False
    if not inp or str(inp).startswith(("http://", "https://")):
        return False
    si = vpu_codec.probe_mp4_stream_fast(fp, open_media_fn=_open_media)
    return vpu_codec.can_hybrid_sw_dec(si, inp)


def _can_hetero_hybrid_offload(fp, quality, eff_mode, transport, cache_only, profile=None):
    """Return True when slots 3-4 of 4-cam 360p/480p HW playback may offload H.264 decode to CPU hybrid.

    - cool:        always False (pure 4x vpu_transcode on little cores, lowest temperature).
    - balanced:    2 vpu_transcode (little cores) + 2 A55 little-core 2T hybrid (0-1 / 2-3), auto-fallback >=65°C.
    - performance: 2 vpu_transcode + 2 A76-1T floating hybrid, auto-fallback >=65°C.
    """
    if eff_mode != "hw" or transport != "m4s" or cache_only:
        return False
    prof = vpu_codec.normalize_power_profile(profile) if profile is not None else video_power_profile()
    if prof == "cool":
        return False
    if not vpu_codec.has_vpu_transcode():
        return False
    if quality not in ("360p", "480p"):
        return False
    if not hybrid_burst_allowed():
        return False
    try:
        inp = ffmpeg_input_for(fp)
    except OSError:
        return False
    if not inp or str(inp).startswith(("http://", "https://")):
        return False
    si = vpu_codec.probe_mp4_stream_fast(fp, open_media_fn=_open_media)
    return vpu_codec.can_hybrid_sw_dec(si, inp)


_SHARED_INIT_LOCK = threading.Lock()
_SHARED_INIT_MEM = {}
_HW_FAILED_LOCK = threading.Lock()
_HW_FAILED_CLIPS = {}
_HW_FAILED_TTL = 120.0


class PreviewHwFallbackError(ValueError):
    """Raised when an m=hw fMP4 HLS stream cannot be encoded in HW and must reload as m=sw."""


def _mark_hw_preview_failed(fp, quality, codec):
    c = vpu_codec.normalize_video_codec(codec)
    now = time.monotonic()
    with _HW_FAILED_LOCK:
        if len(_HW_FAILED_CLIPS) >= 64:
            expired = [k for k, exp in _HW_FAILED_CLIPS.items() if exp <= now]
            for k in expired:
                _HW_FAILED_CLIPS.pop(k, None)
            if len(_HW_FAILED_CLIPS) >= 64:
                _HW_FAILED_CLIPS.pop(next(iter(_HW_FAILED_CLIPS)), None)
        _HW_FAILED_CLIPS[(fp, quality, c)] = now + _HW_FAILED_TTL


def _is_hw_preview_failed(fp, quality, codec):
    c = vpu_codec.normalize_video_codec(codec)
    now = time.monotonic()
    with _HW_FAILED_LOCK:
        exp = _HW_FAILED_CLIPS.get((fp, quality, c))
        if exp is None:
            return False
        if exp <= now:
            _HW_FAILED_CLIPS.pop((fp, quality, c), None)
            return False
        return True


def _clear_hw_preview_failed():
    with _HW_FAILED_LOCK:
        _HW_FAILED_CLIPS.clear()


def _shared_init_key(quality, codec, eff_mode):
    # Only HW VPU init.mp4 is globally immutable per (codec, quality). SW mode dynamically
    # switches presets (superfast <-> ultrafast/ultrafast_zl) under thermal throttling, which
    # changes SPS/PPS headers, so SW must always use per-clip init.mp4 instead of global cache.
    if eff_mode != "hw" or quality not in RES_SCALE:
        return None
    w, h, kbps = RES_SCALE[quality]
    c = vpu_codec.normalize_video_codec(codec)
    return ("hw", c, quality, w, h, kbps, RES_ENC_VER)


def _shared_init_path(quality, codec, eff_mode):
    k = _shared_init_key(quality, codec, eff_mode)
    if not k:
        return ""
    return os.path.join(RES_DIR, "sentry-6-init-%s-%s-%s-%dx%d-%dk-v%s.mp4" % k)


def _get_shared_init(quality, codec, eff_mode):
    """Return cached global fMP4 init.mp4 bytes for (mode, codec, quality) in <0.1ms if available."""
    k = _shared_init_key(quality, codec, eff_mode)
    if not k:
        return None
    with _SHARED_INIT_LOCK:
        hit = _SHARED_INIT_MEM.get(k)
        if hit is not None:
            return hit
    path = _shared_init_path(quality, codec, eff_mode)
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    if not vpu_codec.is_valid_fmp4_init(raw):
        try:
            os.unlink(path)
        except OSError:
            pass
        return None
    with _SHARED_INIT_LOCK:
        _SHARED_INIT_MEM[k] = raw
    return raw


def _save_shared_init(quality, codec, eff_mode, data):
    """Persist and cache a validated global fMP4 init.mp4 so subsequent clips hit browser/RAM cache in 0ms."""
    k = _shared_init_key(quality, codec, eff_mode)
    if not k or not vpu_codec.is_valid_fmp4_init(data):
        return False
    with _SHARED_INIT_LOCK:
        if _SHARED_INIT_MEM.get(k) == data:
            return True
    path = _shared_init_path(quality, codec, eff_mode)
    if not path:
        return False
    pub_tmp = "%s.pub-%d-%d" % (path, os.getpid(), threading.get_ident())
    try:
        os.makedirs(RES_DIR, exist_ok=True)
        with open(pub_tmp, "wb") as wf:
            wf.write(data)
        os.replace(pub_tmp, path)
    except OSError:
        try:
            os.unlink(pub_tmp)
        except OSError:
            pass
        return False
    with _SHARED_INIT_LOCK:
        _SHARED_INIT_MEM[k] = data
    return True


def _min_m4s_frames(part, total_parts, duration, seconds=PREVIEW_PART_SECONDS):
    """Minimum expected frame count for an fMP4 HLS segment so SIGTERM-flushed partial segments are never cached."""
    if part < total_parts - 1:
        return max(1, int(seconds * 24) - 2)
    tail = max(0.05, float(duration) - part * seconds)
    return max(1, int(round(tail * 24)) - 2)


def _min_m4s_dur_ticks(part, total_parts, duration, seconds=PREVIEW_PART_SECONDS):
    """Minimum expected 90kHz trun duration for a VFR fMP4 HLS segment from vpu_transcode."""
    seg_sec = float(seconds) if part < total_parts - 1 else max(0.05, float(duration) - part * seconds)
    return max(1, int(seg_sec * 90000 * 0.60))


def _valid_preview_bytes(data, transport, min_frames=1, min_duration_ticks=0):
    if not data:
        return False
    if transport == "init":
        return vpu_codec.is_valid_fmp4_init(data)
    if transport == "m4s":
        return vpu_codec.is_valid_fmp4_segment(data, min_frames=min_frames, min_duration_ticks=min_duration_ticks)
    # Reject empty header-only fMP4 segments (ftyp+moov with zero moof/mdat samples)
    # so they can never poison the preview cache or trap MSE in a refetch loop.
    if transport == "mp4" and len(data) >= 8 and data[4:8] == b"ftyp" and b"moof" not in data[:16384]:
        return False
    return True


def _valid_preview_part(path, transport, min_frames=1, min_duration_ticks=0):
    try:
        sz = os.path.getsize(path)
        if sz <= 0:
            return False
        if transport in ("init", "m4s", "mp4"):
            read_lim = (2 * 1024 * 1024) if transport == "m4s" else (65536 if transport == "init" else 16384)
            with open(path, "rb") as f:
                head = f.read(read_lim)
            return _valid_preview_bytes(head, transport, min_frames=min_frames, min_duration_ticks=min_duration_ticks)
        return True
    except OSError:
        return False


def _encode_preview_parts(fp, quality, prefix, index, duration, transport, ahead, connected, warm=False,
                          startup_boost=False, cache_only=False, codec=None, hw_hint=False, stream_meta=None,
                          mode=None, hybrid_burst=False, max_parts=None):
    seconds = PREVIEW_PART_SECONDS
    end = max(1, math.ceil((duration - .08) / seconds))
    fast_hd = quality == '720p'
    cores = preview_cores()
    pref_mode, pref_codec = video_codec_prefs()
    out_codec = vpu_codec.normalize_video_codec(codec if codec is not None else pref_codec)
    hw_avail = bool(vpu_codec.probe_vpu_status(auto_load=False)["hw_available"])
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
        pulse_parts = max(1, HYBRID_PULSE_SECONDS // seconds)
        batch_size = min(pulse_parts, remaining)
    else:
        batch_size = _preview_batch_size(
            quality, ahead, warm, startup_boost, cache_only=cache_only, hw=use_hw_batch, remaining=remaining
        )
    count = min(batch_size, remaining)
    for step in range(1, count):
        step_path = "%s%d.%s" % (prefix, index + step, transport)
        step_min = _min_m4s_frames(index + step, end, duration, seconds) if transport == "m4s" else 1
        step_dur = _min_m4s_dur_ticks(index + step, end, duration, seconds) if transport == "m4s" else 0
        if _valid_preview_part(step_path, transport, min_frames=step_min, min_duration_ticks=step_dur):
            count = step
            break
    if stream_meta is not None:
        stream_meta["end"] = index + count
    length = duration - index * seconds if index + count == end else count * seconds
    width, height, bitrate = RES_SCALE[quality]
    prof = vpu_codec.normalize_power_profile(
        stream_meta.get("profile") if (stream_meta and stream_meta.get("profile")) else video_power_profile()
    )
    hyb_slot = (stream_meta or {}).get("hyb_slot")
    if hetero_hybrid and hyb_slot is None:
        cam_slot = cam_of(_media_basename(fp))
        hyb_slot = (CAM_ORDER6.index(cam_slot) if cam_slot in CAM_ORDER6 else 0) & 1
    hw_threads, hw_affinity = (
        _hw_preview_affinity(quality, prof, hetero_hybrid=hetero_hybrid, hyb_slot=hyb_slot)
        if (eff_mode == "hw" and (hetero_hybrid or not hybrid_burst))
        else (None, None)
    )
    threads = hw_threads if hw_threads is not None else ("3" if cores >= 3 else "2")
    use_ultrafast = fast_hd or cores <= 2
    try:
        inp = ffmpeg_input_for(fp)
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

    cmd, used_hw = vpu_codec.build_preview_parts_cmd(
        fp, inp, tmp, index, count, length, seconds, width, height, bitrate, transport,
        eff_mode, out_codec, FFMPEG_BIN, FFPROBE_BIN, threads=threads, use_ultrafast=use_ultrafast,
        quality=quality, open_media_fn=_open_media,
        init_path=init_tmp, playlist_path=playlist_tmp, hybrid_sw_dec=bool(hybrid_burst),
    )
    used_xcd = bool(used_hw and cmd and "/vpu_transcode" in str(cmd[-1]))
    if strict_hw and not used_hw:
        # Never run SW FFmpeg into an HW m4s prefix (browser expects HW VPU init.mp4).
        if stream_meta is not None:
            stream_meta["hw_fallback"] = True
        _mark_hw_preview_failed(fp, quality, out_codec)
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
                if vpu_codec.is_valid_fmp4_init(ib):
                    init_state["timescale"] = vpu_codec.parse_fmp4_init_timescale(ib)
                    if not init_state["published"]:
                        shared_ok = False
                        if init_state["used_hw"]:
                            if init_state["used_xcd"] or not _get_shared_init(quality, out_codec, "hw"):
                                shared_ok = _save_shared_init(quality, out_codec, "hw", ib)
                            else:
                                shared_ok = True
                        if shared_ok:
                            # Global shared HW init.mp4 in RES_DIR serves all clips of this
                            # (codec, quality); skip writing redundant per-clip init.mp4 files.
                            moved = True
                        else:
                            need_write = not _valid_preview_part(init_final, "init")
                            if need_write:
                                pub_tmp = "%s.pub-%s" % (init_final, run_tag)
                                for attempt in range(2):
                                    try:
                                        with open(pub_tmp, "wb") as wf:
                                            wf.write(ib)
                                        os.replace(pub_tmp, init_final)
                                        _preview_lru_record(init_final, len(ib))
                                        moved = True
                                        break
                                    except OSError as ex:
                                        try:
                                            os.unlink(pub_tmp)
                                        except OSError:
                                            pass
                                        if attempt == 0 and ex.errno == errno.ENOSPC and _preview_lru_evict_fraction(0.5):
                                            continue
                                        break
                        init_state["published"] = True
            if init_state["timescale"] > 0:
                ts = init_state["timescale"]
                for part in range(index, index + count):
                    if part in published:
                        continue
                    part_tmp = tmp % part
                    # With -hls_flags temp_file, part_tmp appears only after FFmpeg atomically
                    # closes and renames .tmp -> .m4s.
                    if not os.path.isfile(part_tmp):
                        continue
                    try:
                        with open(part_tmp, "rb") as f:
                            sb = f.read()
                    except OSError:
                        continue
                    need_frames = _min_m4s_frames(part, end, duration, seconds)
                    need_dur = _min_m4s_dur_ticks(part, end, duration, seconds) if ts == 90000 else 0
                    if not vpu_codec.is_valid_fmp4_segment(sb, min_frames=need_frames, min_duration_ticks=need_dur):
                        # Reject SIGTERM-flushed partial segments so truncated holes never poison the cache.
                        if not finished:
                            continue
                        try:
                            os.unlink(part_tmp)
                        except OSError:
                            pass
                        continue
                    # Only vpu_transcode emits clip-absolute 90kHz tfdt; FFmpeg HLS (including
                    # heterogeneous hybrid_sw_dec with timescale=90000) resets tfdt to 0 per seek
                    # and must always be rebased to part * seconds.
                    rebased = sb if init_state["used_xcd"] else vpu_codec.rebase_fmp4_segment(
                        sb, ts, part * seconds, seq_num=part + 1
                    )
                    final_path = "%s%d.m4s" % (prefix, part)
                    pub_tmp = "%s.pub-%s" % (final_path, run_tag)
                    for attempt in range(2):
                        try:
                            with open(pub_tmp, "wb") as wf:
                                wf.write(rebased)
                            os.replace(pub_tmp, final_path)
                            _preview_lru_record(final_path, len(rebased))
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
                            if attempt == 0 and ex.errno == errno.ENOSPC and _preview_lru_evict_fraction(0.5):
                                continue
                            break
        else:
            for part in range(index, index + count):
                if part in published:
                    continue
                part_tmp = tmp % part
                # FFmpeg closes a segment before opening its successor. Publish each closed
                # segment immediately so HTTP callers do not wait for the entire batch.
                if ((finished or os.path.exists(tmp % (part + 1)))
                        and os.path.isfile(part_tmp) and _valid_preview_part(part_tmp, transport)):
                    try:
                        final_path = "%s%d.%s" % (prefix, part, transport)
                        part_sz = os.path.getsize(part_tmp)
                        os.replace(part_tmp, final_path)
                        _preview_lru_record(final_path, part_sz)
                        published.add(part)
                        if stream_meta is not None:
                            stream_meta["published_count"] = len(published)
                        moved = True
                    except OSError:
                        pass
        if moved:
            with _part_ready_changed:
                _part_ready_changed.notify_all()

    try:
        # Rotate across the big A76 cores (4..7) so heat stays distributed across thermal zones
        # while avoiding asymmetric big+little thread stalls.
        cam = cam_of(_media_basename(fp))
        camera_index = CAM_ORDER6.index(cam) if cam in CAM_ORDER6 else 0
        rot_pool = _BIG_CORE_ROTATIONS if cores >= 3 else _BIG_CORE_ROTATIONS_2
        preferred = rot_pool[(index + camera_index) % len(rot_pool)]
        complete = run_variant(cmd, connected, preferred=preferred, hd_preview=fast_hd,
                               startup_boost=fast_hd and startup_boost, on_poll=publish, poll_interval=0.04,
                               hw_pipeline=used_hw, hw_affinity=(hw_affinity if used_hw else None))
        publish(complete)
        cancelled = bool(stream_meta and stream_meta.get("cancelled"))
        if used_hw and not published and not cancelled and connected() and hw_thermal_tier():
            if transport == "m4s":
                # Do NOT silently mix SW .m4s segments into an m=hw stream/cache prefix: the
                # browser already holds the HW init.mp4 (avcC/hvcC). Signal 409 so the client
                # cleanly reloads this camera as an isolated m=sw stream with SW init.mp4.
                if stream_meta is not None:
                    stream_meta["hw_fallback"] = True
                _mark_hw_preview_failed(fp, quality, out_codec)
            elif not complete:
                cleanup_temps()
                init_state["timescale"] = 0
                init_state["published"] = False
                init_state["used_hw"] = False
                sw_cmd, _ = vpu_codec.build_preview_parts_cmd(
                    fp, inp, tmp, index, count, length, seconds, width, height, bitrate, transport,
                    "sw", out_codec, FFMPEG_BIN, FFPROBE_BIN, threads=threads, use_ultrafast=use_ultrafast,
                    quality=quality, open_media_fn=_open_media,
                    init_path=init_tmp, playlist_path=playlist_tmp,
                )
                complete = run_variant(sw_cmd, connected, preferred=preferred, hd_preview=fast_hd,
                                       startup_boost=fast_hd and startup_boost, on_poll=publish, poll_interval=0.04)
                publish(complete)
    finally:
        cleanup_temps()


def _stream_covers(stream, prefix, transport, index, priority, want_init=False):
    if not stream or stream["done"]:
        return False
    if stream["prefix"] != prefix or stream["transport"] != transport:
        return False
    if want_init:
        return True
    if not (stream["start"] <= index < stream["end"]):
        return False
    return stream["yielded"] or index == stream["start"] or priority >= stream["priority"]


def _mem_available_kb():
    try:
        with open("/proc/meminfo") as info:
            for line in info:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1])
    except (OSError, ValueError):
        pass
    return 1024 * 1024


def _hw_preview_slots(mode, quality=None, priority=2):
    """Allow parallel HW VPU preview pipelines using decoupled HW thermal tiers.

    - 360p/480p continuous streams when HW thermal tier == 3 (< 78°C) and MemAvailable >= 320 MB:
      up to 4 concurrent HW pipelines so all 4 cameras finish their clip continuously without
      preempting each other.
    - 720p or warm HW (78-84°C): up to 2 concurrent HW pipelines.
    - Hard HW thermal stop (>= 85°C): 0 slots.
    - SW mode (or mocked unit tests): strictly 1 slot under legacy SW thermal control.
    """
    if (mode == "hw" and _encode_preview_parts is _ORIGINAL_ENCODE_PREVIEW_PARTS
            and vpu_codec.probe_vpu_status(auto_load=False)["hw_available"]):
        tier = hw_thermal_tier()
        if tier <= 0:
            return 0
        if quality in ("360p", "480p") and tier >= 3:
            avail_kb = _mem_available_kb()
            if avail_kb < 320000 and _PREVIEW_LRU_BYTES[0] > 32 * 1024 * 1024:
                _preview_lru_trim(max_bytes=32 * 1024 * 1024)
                avail_kb = _mem_available_kb()
            if avail_kb >= 320000:
                return 4
        if tier >= 2:
            return 2
    return 1


def preview_part(fp, quality, index, duration, transport, ahead, connected, warm=False, prime=False, cache_only=False,
                 lead_ds=999, codec=None, watch="", gen=0, want_init=False, mode=None,
                 max_parts=None, prestart_claim_sec=0.0):
    """Encode the requested time window in the same thermal and CPU slot as full previews."""
    global _active_stream, _part_running
    _record_watch_gen(watch, gen, is_preview=True)
    pref_mode, pref_codec = video_codec_prefs()
    out_codec = vpu_codec.normalize_video_codec(codec if codec is not None else pref_codec)
    hw_avail = bool(vpu_codec.probe_vpu_status(auto_load=False)["hw_available"])
    req_mode = mode if mode in ("hw", "sw") else None
    if req_mode == "sw":
        eff_mode_now = "sw"
    elif req_mode == "hw":
        if transport == "m4s" and not (pref_mode == "hw" and hw_avail):
            raise PreviewHwFallbackError("hw preview unavailable")
        eff_mode_now = "hw" if (pref_mode == "hw" and hw_avail) else "sw"
    else:
        eff_mode_now = "hw" if (pref_mode == "hw" and hw_avail) else "sw"
    key = os.path.basename(_variant_path(fp, quality, codec=out_codec, mode=eff_mode_now))
    if not key:
        return None
    pdir = _ensure_preview_cache_dir()
    prefix = os.path.join(pdir, "sentry-6-%s-" % key[:-4])
    init_target = prefix + "init.mp4"
    target = init_target if want_init else ("%s%d.%s" % (prefix, index, transport))
    check_transport = "init" if want_init else transport
    total_parts_all = max(1, math.ceil((duration - .08) / PREVIEW_PART_SECONDS))
    min_frames = _min_m4s_frames(index, total_parts_all, duration, PREVIEW_PART_SECONDS) if check_transport == "m4s" else 1
    min_dur_ticks = _min_m4s_dur_ticks(index, total_parts_all, duration, PREVIEW_PART_SECONDS) if check_transport == "m4s" else 0
    is_prestart = prestart_claim_sec > 0.0
    if not is_prestart and not cache_only:
        # Mark any matching active stream as claimed & recently touched by a real HTTP client even
        # if part=index already finished and hits cached() below, so it never gets killed as orphan
        # or idle while the player is actively draining segments.
        now_touch = time.monotonic()
        with _part_ready_changed:
            for s in _active_streams:
                if s["prefix"] == prefix and s["transport"] == transport:
                    if not s.get("claimed", True):
                        s["claimed"] = True
                    s["last_touch"] = now_touch

    def cached(allow_unlink=True):
        if want_init and eff_mode_now == "hw":
            shared = _get_shared_init(quality, out_codec, "hw")
            if shared:
                return shared
        if cache_only and not want_init:
            total = total_parts_all
            missing = index
            while missing < total:
                part_path = "%s%d.%s" % (prefix, missing, transport)
                part_min = _min_m4s_frames(missing, total, duration, PREVIEW_PART_SECONDS) if transport == "m4s" else 1
                part_dur = _min_m4s_dur_ticks(missing, total, duration, PREVIEW_PART_SECONDS) if transport == "m4s" else 0
                if not _valid_preview_part(part_path, transport, min_frames=part_min, min_duration_ticks=part_dur):
                    break
                missing += 1
            return missing if missing > index else None
        try:
            with open(target, "rb") as f:
                raw = f.read()
        except OSError:
            return None
        if not _valid_preview_bytes(raw, check_transport, min_frames=min_frames, min_duration_ticks=min_dur_ticks):
            if allow_unlink:
                try:
                    os.unlink(target)
                except OSError:
                    pass
                _preview_lru_remove(target, pdir=pdir)
            return None
        _preview_lru_touch(target, len(raw), pdir=pdir)
        return raw

    data = cached(allow_unlink=(_part_running == 0))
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
    with _part_queue_changed:
        place = next((i for i, queued in enumerate(_part_waiters)
                      if (queued[0], queued[5]) > (priority, lead_rank)), len(_part_waiters))
        _part_waiters.insert(place, ticket)
        _part_queue_changed.notify_all()

    def leave_queue():
        nonlocal ticket_active
        if not ticket_active:
            return
        with _part_queue_changed:
            if ticket_active:
                _part_waiters.remove(ticket)
                ticket_active = False
                _part_queue_changed.notify_all()

    def first_in_queue():
        with _part_queue_changed:
            return bool(_part_waiters) and _part_waiters[0] == ticket

    def ticket_eligible_locked(max_slots):
        if _part_running >= max_slots or not ticket_active:
            return False
        with _part_ready_changed:
            live = list(_active_streams)
        avail = 1 if _part_running == 0 else (max_slots - _part_running)
        picked = 0
        seen_keys = set()
        for q in _part_waiters:
            if any(_stream_covers(s, q[2], q[3], q[4], q[0], want_init=q[6]) for s in live):
                continue
            key_qt = (q[2], q[3])
            if key_qt in seen_keys:
                # Coalesce simultaneous init.mp4 + part.m4s requests for the same camera onto
                # a single slot so one camera can never steal 2 slots and starve the 4th camera.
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
        if not connected() or time.monotonic() >= deadline or _is_watch_gen_obsolete(watch, gen):
            return False
        if not hw_multi:
            return first_in_queue()
        with _part_queue_changed:
            with _part_ready_changed:
                live = list(_active_streams)
            running = _part_running
            higher = None
            for q in _part_waiters:
                if q == ticket:
                    break
                if q[0] < priority and not any(_stream_covers(s, q[2], q[3], q[4], q[0], want_init=q[6]) for s in live):
                    higher = q[0]
                    break
        if higher is not None:
            if higher >= 1 and running < _hw_preview_slots(eff_mode_now, quality, higher):
                return True
            return False
        return True

    def release_slot(stream_obj=None):
        global _active_stream, _part_running
        release_sem = False
        with _part_queue_changed:
            if stream_obj is not None:
                with _part_ready_changed:
                    stream_obj["done"] = True
                    if stream_obj in _active_streams:
                        _active_streams.remove(stream_obj)
                    _active_stream = _active_streams[0] if _active_streams else None
                    _part_ready_changed.notify_all()
            _part_running = max(0, _part_running - 1)
            if _part_running == 0:
                release_sem = True
            _part_queue_changed.notify_all()
        if release_sem:
            Q_SEM.release()

    USER_TRANS[0] += 1
    try:
        while time.monotonic() < deadline and connected() and not _is_watch_gen_obsolete(watch, gen):
            if is_prestart and time.monotonic() >= outer_prestart_deadline:
                return None
            data = cached(allow_unlink=(_part_running == 0))
            if data:
                return data
            with _part_ready_changed:
                covering = next(
                    (s for s in _active_streams if _stream_covers(s, prefix, transport, index, priority, want_init=want_init)),
                    None,
                )
                if not cache_only and covering is not None:
                    if not is_prestart:
                        covering["claimed"] = True
                        covering["last_touch"] = time.monotonic()
                    if priority < covering["priority"]:
                        covering["priority"] = priority
                    _part_ready_changed.wait(0.05)
                    if covering.get("hw_fallback") and not covering.get("cancelled"):
                        raise PreviewHwFallbackError("hw preview failed, fallback to sw")
                    continue
            max_slots = _hw_preview_slots(eff_mode_now, quality, priority)
            hw_budget = max_slots > 1 or (eff_mode_now == "hw" and _encode_preview_parts is _ORIGINAL_ENCODE_PREVIEW_PARTS
                                          and hw_avail)
            hw_mode = max_slots > 1
            total_parts = total_parts_all
            prof = video_power_profile()
            use_hybrid = (
                max_parts is None
                and _encode_preview_parts is _ORIGINAL_ENCODE_PREVIEW_PARTS
                and _should_use_hybrid_pulse(fp, quality, eff_mode_now, transport, ahead, cache_only, profile=prof)
            )
            hetero_eligible = (
                max_parts is None
                and not use_hybrid
                and _encode_preview_parts is _ORIGINAL_ENCODE_PREVIEW_PARTS
                and _can_hetero_hybrid_offload(fp, quality, eff_mode_now, transport, cache_only, profile=prof)
            )
            pulse_parts = max(1, HYBRID_PULSE_SECONDS // PREVIEW_PART_SECONDS)

            def calc_batch_end(hw_flag, is_pulse=None):
                rem = max(1, total_parts - index)
                pulse = use_hybrid if is_pulse is None else bool(is_pulse)
                if max_parts is not None:
                    sz = max(1, min(int(max_parts), rem))
                elif pulse:
                    sz = min(pulse_parts, rem)
                else:
                    sz = _preview_batch_size(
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
            with _part_queue_changed:
                if max_slots <= 0:
                    resource_ok = False
                else:
                    with _part_ready_changed:
                        already_covered = (not cache_only) and any(
                            _stream_covers(s, prefix, transport, index, priority, want_init=want_init)
                            for s in _active_streams
                        )
                    if already_covered:
                        continue
                    if not ticket_eligible_locked(max_slots):
                        _part_queue_changed.wait(.05)
                        continue
                    if not (hw_thermal_tier() if hw_budget else preview_cores()) or not preview_memory_available():
                        resource_ok = False
                    elif 0 < _part_running < max_slots:
                        # Atomically claim the HW slot AND publish stream into _active_streams
                        # under the same lock so a concurrent init.mp4/part.m4s for this camera
                        # immediately coalesces instead of spawning a duplicate pipeline.
                        _part_running += 1
                        with _part_ready_changed:
                            if hetero_eligible and hw_mode:
                                hw_dec_active = sum(
                                    1 for s in _active_streams
                                    if s.get("hw") and not s.get("hybrid") and not s.get("done") and not s.get("cancelled")
                                )
                                used_hyb_slots = {
                                    s.get("hyb_slot") for s in _active_streams
                                    if s.get("hw") and s.get("hybrid") and not s.get("done") and not s.get("cancelled")
                                }
                                hyb_active = sum(
                                    1 for s in _active_streams
                                    if s.get("hw") and s.get("hybrid") and not s.get("done") and not s.get("cancelled")
                                )
                                if hw_dec_active >= 2 and hyb_active < 2:
                                    stream["hybrid"] = True
                                    stream["hetero_hybrid"] = True
                                    stream["hyb_slot"] = 0 if 0 not in used_hyb_slots else 1
                                    stream["end"] = calc_batch_end(hw_mode, is_pulse=False)
                            _active_streams.append(stream)
                            _active_stream = _active_streams[0]
                            _part_ready_changed.notify_all()
                        _part_queue_changed.notify_all()
                        claimed_slot = True
                    else:
                        need_sem = True
            if not resource_ok:
                time.sleep(.15)
                continue
            if need_sem:
                if not Q_SEM.acquire(timeout=.05):
                    continue
                drop_sem = False
                with _part_queue_changed:
                    max_slots = _hw_preview_slots(eff_mode_now, quality, priority)
                    hw_mode = max_slots > 1
                    stream["hw"] = hw_mode
                    stream["end"] = calc_batch_end(hw_mode)
                    with _part_ready_changed:
                        already_covered = (not cache_only) and any(
                            _stream_covers(s, prefix, transport, index, priority, want_init=want_init)
                            for s in _active_streams
                        )
                    if _part_running > 0 or already_covered or not ticket_eligible_locked(max_slots):
                        drop_sem = True
                    else:
                        _part_running += 1
                        with _part_ready_changed:
                            _active_streams.append(stream)
                            _active_stream = _active_streams[0]
                            _part_ready_changed.notify_all()
                        claimed_slot = True
                        if max_slots > 1:
                            _part_queue_changed.notify_all()
                if drop_sem:
                    Q_SEM.release()
                    continue
            if not claimed_slot:
                continue
            data = cached()
            if data:
                release_slot(stream)
                return data

            def stream_still_needed():
                if stream.get("cancelled") or _is_watch_gen_obsolete(watch, gen):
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
                    if idle_sec > PREVIEW_YIELDED_IDLE_SEC or (
                        MEDIA_ACTIVE[0] > 0 and stream["published_count"] >= 4
                        and idle_sec > PREVIEW_YIELDED_MEDIA_IDLE_SEC
                    ):
                        stream["cancelled"] = True
                        return False
                if not (hw_thermal_tier() if stream["hw"] else preview_cores()) or not preview_memory_available():
                    stream["cancelled"] = True
                    return False
                with _part_queue_changed:
                    with _part_ready_changed:
                        live = list(_active_streams)
                    running = _part_running
                    # If this exact camera jumped outside our continuous stream range, cancel immediately.
                    for q in _part_waiters:
                        if q[0] == 0 and not q[6] and q[2] == prefix and q[3] == transport and not (stream["start"] <= q[4] < stream["end"]):
                            stream["cancelled"] = True
                            return False
                    head = next(
                        (q for q in _part_waiters
                         if not any(s is not stream and _stream_covers(s, q[2], q[3], q[4], q[0], want_init=q[6]) for s in live)),
                        None,
                    )
                if head is None:
                    return True
                if head[2] == prefix and head[3] == transport and (head[6] or index <= head[4] < stream["end"]):
                    return True
                if not stream["hw"]:
                    # SW single-slot fairness: yield immediately to a 0-frame urgent camera
                    # (head[0] == 0), while letting this stream finish >=4s before yielding to
                    # lower/equal-priority read-ahead peers (head[0] > 0).
                    sw_min = max(2, 4 // PREVIEW_PART_SECONDS)
                    if head[0] > 0 and stream["published_count"] < sw_min and head[0] >= stream["priority"]:
                        return True
                    stream["cancelled"] = True
                    return False
                # HW multi-slot: sibling cameras from the same seek (head[0] == 0, same gen)
                # must NEVER kill each other when 4 slots are available. Only preempt a yielded
                # HW stream when slots are full and:
                # (a) this stream is lower-priority or from an older generation, OR
                # (b) slots < 4 (720p 2-slot or thermal tier 2): yield after 4s to a 0-frame
                #     cold-start sibling (head[0] == 0), and yield after 8s to a peer camera
                #     waiting on pri=2 read-ahead (head[0] <= 2) so the other pair never starves.
                max_for_head = _hw_preview_slots(eff_mode_now, quality, head[0])
                hw_start_min = max(2, 4 // PREVIEW_PART_SECONDS)
                hw_fair_min = max(4, 8 // PREVIEW_PART_SECONDS)
                if head[0] == 0:
                    if running >= max_for_head and (
                        stream["priority"] > 0
                        or (head[7] and stream["gen"] and head[7] > stream["gen"])
                        or (max_for_head < 4 and stream["published_count"] >= hw_start_min)
                    ):
                        stream["cancelled"] = True
                        return False
                    return True
                if running >= max_for_head and max_for_head < 4 and head[0] <= 2 and stream["published_count"] >= hw_fair_min:
                    stream["cancelled"] = True
                    return False
                if head[0] >= stream["priority"] or running < max_for_head:
                    return True
                stream["cancelled"] = True
                return False

            USER_TRANS[0] += 1

            def run_stream():
                global _active_stream, _part_running
                try:
                    encode_fn = _encode_preview_parts
                    if encode_fn is _ORIGINAL_ENCODE_PREVIEW_PARTS:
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
                    with _part_queue_changed:
                        with _part_ready_changed:
                            stream["done"] = True
                            if stream in _active_streams:
                                _active_streams.remove(stream)
                            _active_stream = _active_streams[0] if _active_streams else None
                            _part_ready_changed.notify_all()
                        _part_running = max(0, _part_running - 1)
                        if _part_running == 0:
                            release_sem = True
                        USER_TRANS[0] = max(0, USER_TRANS[0] - 1)
                        _part_queue_changed.notify_all()
                    if release_sem:
                        Q_SEM.release()

            try:
                threading.Thread(target=run_stream, daemon=True).start()
            except Exception:
                with _part_queue_changed:
                    USER_TRANS[0] = max(0, USER_TRANS[0] - 1)
                release_slot(stream)
                raise
            while time.monotonic() < deadline and connected() and not _is_watch_gen_obsolete(watch, gen):
                if is_prestart and not stream["claimed"] and stream["prestart_deadline"] and time.monotonic() >= stream["prestart_deadline"]:
                    stream["cancelled"] = True
                    return None
                if not cache_only:
                    data = cached(allow_unlink=False)
                    if data:
                        leave_queue()
                        with _part_ready_changed:
                            stream["yielded"] = True
                            stream["last_touch"] = time.monotonic()
                            _part_ready_changed.notify_all()
                        if not _preview_using_ram(pdir):
                            schedule_res_cleanup()
                        return data
                with _part_ready_changed:
                    if stream["done"]:
                        break
                    _part_ready_changed.wait(0.05)
            data = cached()
            if data:
                if not _preview_using_ram(pdir):
                    schedule_res_cleanup()
                return data
            if stream.get("hw_fallback") and not stream["cancelled"]:
                raise PreviewHwFallbackError("hw preview failed, fallback to sw")
            if stream["done"] and not stream["cancelled"] and (hw_thermal_tier() if stream["hw"] else preview_cores()) and still_needed(hw_multi=stream["hw"]):
                raise ValueError("preview encoding failed")
    finally:
        USER_TRANS[0] = max(0, USER_TRANS[0] - 1)
        leave_queue()
    return None


def preview_init(fp, quality, at_index, duration, connected, codec=None, watch="", gen=0, mode=None):
    """Return fMP4 HLS init.mp4 for this clip, coalescing with any active stream or starting at at_index."""
    return preview_part(
        fp, quality, at_index, duration, "m4s", ahead=False, connected=connected,
        codec=codec, watch=watch, gen=gen, want_init=True, mode=mode,
    )


def _kick_preview_prestart(fp, quality, at_part, duration, codec, watch, gen, claim_sec=2.0):
    """Non-blocking background pre-start triggered on index.m3u8 so encoding overlaps the client RTT.

    Protected by a strict 2.0s orphan-claim deadline: if no real part.m4s/init.mp4 request claims
    the stream within claim_sec (or if watch/gen advances), the stream auto-cancels immediately.
    """
    if _is_watch_gen_obsolete(watch, gen):
        return False
    if _encode_preview_parts is _ORIGINAL_ENCODE_PREVIEW_PARTS:
        if not os.access(FFMPEG_BIN, os.X_OK) or not hw_thermal_tier():
            return False
    out_codec = vpu_codec.normalize_video_codec(codec)
    key = os.path.basename(_variant_path(fp, quality, codec=out_codec, mode="hw"))
    if not key:
        return False
    prefix = os.path.join(_ensure_preview_cache_dir(), "sentry-6-%s-" % key[:-4])
    total = max(1, math.ceil((duration - .08) / PREVIEW_PART_SECONDS))
    min_f = _min_m4s_frames(at_part, total, duration, PREVIEW_PART_SECONDS)
    min_d = _min_m4s_dur_ticks(at_part, total, duration, PREVIEW_PART_SECONDS)
    if _valid_preview_part("%s%d.m4s" % (prefix, at_part), "m4s", min_frames=min_f, min_duration_ticks=min_d):
        return False
    dedup_key = (prefix, at_part, watch, gen)
    with _part_ready_changed:
        if dedup_key in _PRESTART_INFLIGHT:
            return False
        if any(_stream_covers(s, prefix, "m4s", at_part, 0, want_init=False) for s in _active_streams):
            return False
        _PRESTART_INFLIGHT.add(dedup_key)

    def _run_prestart():
        try:
            if _encode_preview_parts is _ORIGINAL_ENCODE_PREVIEW_PARTS:
                if vpu_codec.probe_mp4_stream_fast(fp, open_media_fn=_open_media) is None:
                    return
            preview_part(
                fp, quality, at_part, duration, "m4s", ahead=False,
                connected=lambda: not _is_watch_gen_obsolete(watch, gen),
                codec=out_codec, watch=watch, gen=gen, mode="hw",
                prestart_claim_sec=claim_sec,
            )
        except Exception:
            pass
        finally:
            with _part_ready_changed:
                _PRESTART_INFLIGHT.discard(dedup_key)

    try:
        threading.Thread(target=_run_prestart, daemon=True).start()
        return True
    except Exception:
        with _part_ready_changed:
            _PRESTART_INFLIGHT.discard(dedup_key)
        return False


_ORIGINAL_ENCODE_PREVIEW_PARTS = _encode_preview_parts


def spawn_variant(fp, qv, preheat=False):
    """后台生成 qv 缓存 (同一文件同一档位只起一个作业); 无需等待。"""
    if qv not in RES_SCALE or qv == "orig":
        return False
    if _variant_ready(fp, qv):
        return False
    key = (fp, qv)
    with _VARIANT_JOBS_LOCK:
        if key in _VARIANT_JOBS:
            return False
        _VARIANT_JOBS.add(key)

    def run():
        try:
            # 稍等一下再开工: 首帧刚发出去时别立刻起 ffmpeg 抢本地磁盘 IO,
            # 否则回退原画那一帧反而会被拖慢
            time.sleep(1.5)
            # 自己排队拿转码槽, 不计入 USER_TRANS —— 否则后台作业排队期间
            # prewarm_loop 会一直误判「用户正在等转码」而无限让位
            if Q_SEM.acquire(timeout=600):
                try:
                    get_variant(fp, qv, slot=False, wanted=preheat_allowed if preheat else lambda: True)
                finally:
                    Q_SEM.release()
        finally:
            with _VARIANT_JOBS_LOCK:
                _VARIANT_JOBS.discard(key)

    threading.Thread(target=run, daemon=True).start()
    return True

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


def _cam_of(f):
    """片段文件名末尾是方位: 2026-11-08_19-43-36-front.mp4 -> front"""
    return cam_of(f)


def _prewarm_targets(cat, name):
    """只预热「触发摄像头」那一路 (触发段 + 前后各一段)。
    默认播放器就是单路, 其他方位等用户点按钮时再按需转 —— 以前每段转满 6 路、
    三段共 12 个文件, 现在只要 3 个, 同一个事件省 3/4 的 CPU 和缓存。"""
    if cat == "RecentClips":
        # 行车记录 / 准实时预览: 没有 event.json, 每分钟一个新目录, 4 路同组。
        # 只转默认那一路 (front), 其余等用户点; 全览由前端 /api/kick 补。
        d = os.path.join(ARCHIVE, cat, name)
        try:
            fs = sorted(f for f in os.listdir(d) if f.lower().endswith(".mp4"))
        except OSError:
            return []
        if not fs:
            return []
        pick = next((f for f in fs if _cam_of(f) == "front"), fs[0])
        return [os.path.join(d, pick)]
    fp, _off, _meta = _pick_clip(cat, name)
    if not fp:
        return []
    d = os.path.dirname(fp)
    cam = _cam_of(os.path.basename(fp))
    try:
        names = [f for f in os.listdir(d)
                 if f.lower().endswith(".mp4") and _cam_of(f) == cam]
    except OSError:
        return [fp]
    by_group = {}
    for f in names:
        by_group[clip_key(f)] = f
    k = clip_key(os.path.basename(fp))
    if k not in by_group:
        return [fp]
    gkeys = sorted(by_group)
    gi = gkeys.index(k)
    # 顺序 = 观看概率: 触发段 → 下一段 (播放向前推进) → 上一段
    order = [k] + gkeys[gi + 1:gi + 2] + (gkeys[gi - 1:gi] if gi > 0 else [])
    return [os.path.join(d, by_group[g]) for g in order if g in by_group]


def _prewarm_pick():
    """挑一个还有 480p 没转的事件 (新的优先), 返回 (mtime, cat, name, [待转文件])"""
    best = None
    for cat in PREWARM_CATS:
        base = os.path.join(ARCHIVE, cat)
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            d = os.path.join(base, name)
            if not os.path.isdir(d) or len(name) < 19:
                continue
            if PREWARM["skip"].get(cat + "/" + name, 0) >= 2:
                continue                       # 连续转不出来的事件不再死磕
            try:
                mt = os.path.getmtime(d)
            except OSError:
                continue
            if time.time() - mt < 120:         # 可能还在同步, 先别动
                continue
            if best is not None and mt <= best[0]:
                continue                       # 已经有更新的事件排在前面
            todo = [f for f in _prewarm_targets(cat, name) if not _variant_ready(f, PREWARM_Q)]
            if todo:
                best = (mt, cat, name, todo)
    return best


# 预热白名单: 只有哨兵 + 手动保存。行车记录 (RecentClips) 每分钟新增一段、很快滚动删除,
# 预转出来的缓存几乎立刻作废, 只会让设备一直满载转码、SoC 长期高温, 所以不预热。
# 用户真的点开行车记录/实时预览时, /media 仍会按需后台转码 (不挡首帧)。
def prewarm_loop():
    """后台把新哨兵/手动保存事件的触发段转成 480p; 有人看视频时让位"""
    time.sleep(45)                             # 开机先让同步和服务稳定
    while True:
        try:
            if not PREWARM["on"]:
                time.sleep(600)
                continue
            if not storage_card_ready():
                time.sleep(20)
                continue
            if MEDIA_ACTIVE[0] > 0 or USER_TRANS[0] > 0 or not preheat_allowed():
                time.sleep(15)                 # 有人在用, 别抢
                continue
            job = _prewarm_pick()
            if not job:
                time.sleep(12)                 # 都转好了, 短轮询以便接住新的哨兵/保存事件
                continue
            _mt, cat, name, todo = job
            n = 0
            for fp in todo:
                if MEDIA_ACTIVE[0] > 0 or USER_TRANS[0] > 0:
                    break                      # 用户来了, 剩下的下次再做
                if not Q_SEM.acquire(blocking=False):
                    break                      # 转码槽被用户占着, 让位
                try:
                    get_variant(fp, PREWARM_Q, slot=False, wanted=preheat_allowed)
                    if _variant_ready(fp, PREWARM_Q):
                        n += 1
                finally:
                    Q_SEM.release()
                time.sleep(1)
            if n:
                PREWARM["done"] += n
                PREWARM["last"] = "%s/%s · %d 路" % (cat, name, n)
                PREWARM["skip"].pop(cat + "/" + name, None)
            elif preheat_allowed():
                key = cat + "/" + name
                PREWARM["skip"][key] = PREWARM["skip"].get(key, 0) + 1
                time.sleep(30)
        except Exception:
            time.sleep(60)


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


def _stitch_worker(job_id, paths, out_path, total):
    n = len(paths)
    cols = 1 if n == 1 else (2 if n <= 4 else 3)
    # 每格分辨率: 默认 640x360 (4 路整幅 1280x720)。设备只有 1.4G 内存,
    # 输出 1080p 时 4 路 1080p 解码 + x264 帧缓存会把内存吃光导致整机失联。
    # 需要更高画质时用环境变量 TSF_CELL=800x450 之类覆盖。
    cell = os.environ.get("TSF_CELL", "").lower()
    if "x" in cell:
        try:
            W, H = [int(x) for x in cell.split("x", 1)]
        except ValueError:
            W, H = 640, 360
    elif n == 2:
        W, H = 960, 540      # 两路时整幅 1920x540, 负载可控
    else:
        W, H = 640, 360
    mode, codec = video_codec_prefs()
    enc_args = vpu_codec.sw_encode_args(codec, preset="veryfast", crf=28, threads=2,
                                        extra_x264=("ref=2:bframes=0" if codec == "h264" else None))
    cmd = [FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y",
           "-filter_threads", "1"]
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
        # 万一仍然吃爆内存, 让内核优先杀 ffmpeg, 保住 init/viewer 不被 OOM 带走
        try:
            with open("/proc/%d/oom_score_adj" % proc.pid, "w") as f:
                f.write("800")
        except OSError:
            pass
        deadline = time.time() + max(600, total * 30)  # 超时保护, 防止任务永久卡住
        timed_out = False
        for raw in proc.stdout:
            line = raw.decode("utf-8", "ignore").strip()
            if line.startswith("out_time_us=") and total > 0:
                try:
                    done = int(line.split("=", 1)[1]) / 1000000.0
                    pct = max(0, min(99, int(done / total * 100)))
                    with STITCH_LOCK:
                        if job_id in STITCH_JOBS:
                            STITCH_JOBS[job_id]["pct"] = pct
                except ValueError:
                    pass
            if time.time() > deadline:
                timed_out = True
                vpu_codec.kill_proc_tree(proc)
                break
        err = proc.stderr.read().decode("utf-8", "ignore")
        code = proc.wait()
        with STITCH_LOCK:
            job = STITCH_JOBS.get(job_id)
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
        with STITCH_LOCK:
            job = STITCH_JOBS.get(job_id)
            if job:
                job["state"] = "error"
                job["err"] = str(e)[:300]


def _queue_stitch_job(job_id, job, worker, args, busy_message):
    with STITCH_LOCK:
        if any(j.get("state") == "running" for j in STITCH_JOBS.values()):
            return None, busy_message
        STITCH_JOBS[job_id] = job
    try:
        threading.Thread(target=worker, args=(job_id, *args), daemon=True).start()
    except RuntimeError:
        with STITCH_LOCK:
            STITCH_JOBS.pop(job_id, None)
        return None, "合成任务启动失败"
    return job_id, None


def start_stitch(cat, name, cams):
    """创建合成任务, 返回 (job_id, 错误信息)"""
    # 本机 (F50) 整个系统跑在 loop 镜像上, 实测 ffmpeg 多路 1080p 解码+编码会触发
    # 内核 soft/hard lockup -> panic=5 自动重启, 已用 2/4 路真实素材复现两次。
    # 前端默认走浏览器本机合成, 这里仅保留 TSF_STITCH=1 的实验开关。
    if os.environ.get("TSF_STITCH", "0") != "1":
        return None, "设备端合成已停用(该负载会触发设备内核重启), 请使用浏览器合成或打包下载"
    if not os.path.isfile(FFMPEG_BIN):
        return None, "设备上未安装 ffmpeg (预期 %s)" % FFMPEG_BIN
    evdir = safe_archive_dir(os.path.join(ARCHIVE, cat, name))
    if not evdir or not os.path.isdir(evdir):
        return None, "事件不存在"
    files = [f for f in os.listdir(evdir) if f.lower().endswith(".mp4")]
    files = latest_group(files)  # 只取最新一组片段, 24 个片段全拼会直接压垮设备
    if cams:
        files = [f for f in files if cam_of(f) in cams]
    files = order_files(files)
    if len(files) < 2:
        return None, "至少需要选择两路画面"
    paths = [os.path.join(evdir, f) for f in files]
    os.makedirs(STITCH_DIR, exist_ok=True)
    # 内存与并发保护: 设备只有 1.4G, 同时跑两个合成会直接 OOM 拖垮整机
    busy_message = "已有合成任务在进行, 请等待完成后再试"
    with STITCH_LOCK:
        if any(j.get("state") == "running" for j in STITCH_JOBS.values()):
            return None, busy_message
    avail = mem_available_mb()
    if 0 < avail < 340 and _PREVIEW_LRU_BYTES[0] > 16 * 1024 * 1024:
        _preview_lru_trim(max_bytes=16 * 1024 * 1024)
        avail = mem_available_mb()
    if 0 < avail < 300:
        return None, "设备可用内存不足(%dMB), 暂停合成以免影响录像同步" % avail
    now = time.time()
    for old_f in os.listdir(STITCH_DIR):
        fp_old = os.path.join(STITCH_DIR, old_f)
        try:
            if os.path.isfile(fp_old) and now - os.path.getmtime(fp_old) > 7200:
                os.unlink(fp_old)
        except OSError:
            pass
    job_id = "%s-%d" % (name.replace(":", "-"), int(time.time() * 1000) % 1000000)
    out_path = os.path.join(STITCH_DIR, job_id + ".mp4")
    total = probe_duration(paths[0])
    job = {"state": "running", "pct": 0, "path": None,
           "name": "%s_%d路.mp4" % (name, len(files)), "total": total}
    return _queue_stitch_job(job_id, job, _stitch_worker, (paths, out_path, total), busy_message)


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
    """清理超过 15 分钟或超出最新 3 份的已完成导出产物, 防止占用缓存盘。"""
    now = time.time()
    to_unlink = []
    with STITCH_LOCK:
        done_ids = []
        for jid, job in list(STITCH_JOBS.items()):
            st = job.get("state")
            if st == "running":
                continue
            done_at = job.get("done_at") or job.get("started_at") or 0
            if now - done_at > EXPORT_RETENTION_SECONDS:
                p = job.get("path")
                if p:
                    to_unlink.append(p)
                STITCH_JOBS.pop(jid, None)
            elif st == "done" and job.get("path"):
                done_ids.append((done_at, jid))
        done_ids.sort(reverse=True)
        for _t, jid in done_ids[3:]:
            job = STITCH_JOBS.pop(jid, None)
            if job and job.get("path"):
                to_unlink.append(job["path"])
    for p in to_unlink:
        try:
            if os.path.isfile(p):
                os.unlink(p)
        except OSError:
            pass


def cancel_export(job_id):
    """取消正在进行的导出/合成任务并立即终止 FFmpeg 子进程。"""
    proc = None
    out_path = None
    with STITCH_LOCK:
        job = STITCH_JOBS.get(job_id)
        if not job:
            return False, "任务不存在"
        ev = job.get("cancel")
        if ev is not None:
            ev.set()
        proc = job.get("proc")
        if job.get("state") == "running":
            job["state"] = "cancelled"
            job["stage"] = "已取消"
            job["done_at"] = time.time()
            out_path = job.get("out_path")
    if proc is not None:
        vpu_codec.kill_proc_tree(proc)
    if out_path:
        try:
            if os.path.isfile(out_path):
                os.unlink(out_path)
        except OSError:
            pass
    return True, "已取消合成"


def _ffrun(cmd, timeout=900, job_id=None, cancel_ev=None):
    if cancel_ev is not None and cancel_ev.is_set():
        return -2, "已取消"
    try:
        pkw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if os.name == "posix":
            pkw["start_new_session"] = True
        p = subprocess.Popen(cmd, **pkw)
    except Exception as ex:
        return -1, str(ex)
    if job_id:
        with STITCH_LOCK:
            job = STITCH_JOBS.get(job_id)
            if job:
                job["proc"] = p
    try:
        with open("/proc/%d/oom_score_adj" % p.pid, "w") as f:
            f.write("800")            # 内存吃紧时先杀 ffmpeg, 保住主服务
    except OSError:
        pass
    try:
        if cancel_ev is not None and cancel_ev.is_set():
            vpu_codec.kill_proc_tree(p)
            return -2, "已取消"
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        vpu_codec.kill_proc_tree(p)
        return -1, "转码超时"
    finally:
        if job_id:
            with STITCH_LOCK:
                job = STITCH_JOBS.get(job_id)
                if job and job.get("proc") is p:
                    job["proc"] = None
    if cancel_ev is not None and cancel_ev.is_set():
        return -2, "已取消"
    return p.returncode, (err or b"").decode("utf-8", "ignore")[-300:]


def _export_worker(job_id, paths, out_path, total, wm, q="720p", meta=None, push_info=None):
    # 兼容旧调用 (paths 为 [fp, ...]) 和新多段裁切调用 (paths 为 [[(fp, ss, dur), ...], ...])
    if paths and not isinstance(paths[0], (list, tuple)):
        cam_segs = [[(fp, 0.0, float(total or 0.0))] for fp in paths]
    else:
        cam_segs = [list(segs) for segs in paths]
    n = len(cam_segs)
    tmpdir = os.path.join(STITCH_DIR, "ex-" + job_id.replace("/", "_"))
    os.makedirs(tmpdir, exist_ok=True)
    with STITCH_LOCK:
        job = STITCH_JOBS.get(job_id)
        cancel_ev = job.get("cancel") if job else None

    def is_cancelled():
        return bool(cancel_ev is not None and cancel_ev.is_set())

    def setpct(v, stage=None):
        with STITCH_LOCK:
            job = STITCH_JOBS.get(job_id)
            if job and job.get("state") == "running":
                job["pct"] = max(0, min(99, int(v)))
                if stage is not None:
                    job["stage"] = stage

    def fail(msg):
        with STITCH_LOCK:
            job = STITCH_JOBS.get(job_id)
            if job and job.get("state") != "cancelled":
                job["state"] = "error"
                job["err"] = (msg or "ffmpeg 失败")[:300]
                job["done_at"] = time.time()

    def build_trim_inputs(segs, vf_per_seg):
        """构造单路 1~N 段裁切拼接的 ffmpeg 输入参数与 filter_complex 片段。"""
        in_args = []
        fc_parts = []
        for idx, (fp, ss, seg_dur) in enumerate(segs):
            if ss > 0.02:
                in_args += ["-ss", "%.3f" % ss]
            if seg_dur > 0.05:
                in_args += ["-t", "%.3f" % seg_dur]
            in_args += ["-i", ffmpeg_input_for(fp)]
            fc_parts.append("[%d:v]%s,setpts=PTS-STARTPTS[s%d]" % (idx, vf_per_seg, idx))
        if len(segs) == 1:
            return in_args, fc_parts, "[s0]"
        fc_parts.append("".join("[s%d]" % idx for idx in range(len(segs))) +
                        "concat=n=%d:v=1:a=0[vcat]" % len(segs))
        return in_args, fc_parts, "[vcat]"

    try:
        if is_cancelled() or not cam_segs or not cam_segs[0]:
            return
        first_fp = cam_segs[0][0][0]
        sw, sh = probe_size(first_fp) or (1280, 960)
        sw, sh = max(2, int(sw)), max(2, int(sh))
        target = EXPORT_Q.get(q, 720)                 # 0 = 原画
        fps = 15
        if q == "orig":
            fps = max(15, min(30, int(round(probe_fps(first_fp)) or 15)))
        cell = []
        pos = []
        if n == 1:
            OH = target or sh
            OH -= OH % 2
            OW = max(2, int(round(sw * float(OH) / sh / 2.0)) * 2)
        else:
            cols, rows = 2, (n + 1) // 2
            base = target or min(960, sh)
            CH = max(2, (base // rows) - (base // rows) % 2)
            CW = max(2, int(round(sw * float(CH) / sh / 2.0)) * 2)
            px = CW * cols * CH * rows
            if px > 1400000:
                k = math.sqrt(1400000.0 / px)
                CH = max(2, int(round(CH * k / 2.0)) * 2)
                CW = max(2, int(round(sw * float(CH) / sh / 2.0)) * 2)
            OW, OH = CW * cols, CH * rows
            cell = [(CW, CH)] * n
            pos = [((i % 2) * CW, (i // 2) * CH) for i in range(n)]
            if n == 3:
                cell[2] = (CW * 2, CH)
                pos[2] = (0, CH)

        enc_cap = 86 if push_info else 99
        step1_cap = 62 if push_info else 70
        mode, codec = video_codec_prefs()

        ass = ""
        if wm:
            try:
                ev_meta = dict(meta) if isinstance(meta, dict) else {}
                if not ev_meta and isinstance(first_fp, str):
                    try:
                        with open(os.path.join(os.path.dirname(first_fp), "event.json"),
                                  encoding="utf-8", errors="ignore") as f:
                            ev_meta = json.load(f) or {}
                    except Exception:
                        ev_meta = {}
                wm_segs = [(fp, ss, seg_dur if seg_dur > 0 else (probe_duration(fp) or 0))
                           for fp, ss, seg_dur in cam_segs[0]]
                ass = _wm_ass_multi(wm_segs, ev_meta, size=(OW, OH)) or ""
            except Exception:
                ass = ""
        if wm and not ass:
            fail("水印生成失败 (设备缺少中文字体?) — 请点「安装字体」后重试")
            return

        env = dict(os.environ)
        if ass:
            fcnf = _wm_fontconf()
            if fcnf:
                env["FONTCONFIG_FILE"] = fcnf

        def _run_progress_cmd(run_cmd, base_pct, span_pct):
            pkw = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
            if os.name == "posix":
                pkw["start_new_session"] = True
            p = subprocess.Popen(run_cmd, **pkw)
            with STITCH_LOCK:
                job = STITCH_JOBS.get(job_id)
                if job:
                    job["proc"] = p
            try:
                with open("/proc/%d/oom_score_adj" % p.pid, "w") as f:
                    f.write("800")
            except OSError:
                pass
            deadline = time.time() + max(600, (total or 60) * 40)
            try:
                for raw in p.stdout:
                    if is_cancelled():
                        vpu_codec.kill_proc_tree(p)
                        break
                    line = raw.decode("utf-8", "ignore").strip()
                    if line.startswith("out_time_us=") and total:
                        try:
                            done = int(line.split("=", 1)[1]) / 1000000.0
                            setpct(base_pct + min(span_pct, done / float(total) * span_pct))
                        except ValueError:
                            pass
                    if time.time() > deadline:
                        vpu_codec.kill_proc_tree(p)
                        break
                err_txt = p.stderr.read().decode("utf-8", "ignore")
                rc = p.wait()
            finally:
                with STITCH_LOCK:
                    job = STITCH_JOBS.get(job_id)
                    if job and job.get("proc") is p:
                        job["proc"] = None
            return rc, err_txt

        # 优先尝试单遍 VPU 硬件加速管线（单路直出或 2-4 路 VPU 硬件 1/2 缩放 + xstack + 硬编）
        hw_done = False
        if mode == "hw" and all(len(segs) == 1 for segs in cam_segs):
            hw_cmd = None
            if n == 1:
                fp0, ss0, dur0 = cam_segs[0][0]
                hw_cmd = vpu_codec.build_export_single_hw_cmd(
                    fp0, ffmpeg_input_for(fp0), out_path, ss0, dur0, OW, OH, fps,
                    ass, _font_dir(), codec, q, FFMPEG_BIN, FFPROBE_BIN, open_media_fn=_open_media,
                )
            elif 2 <= n <= 4:
                cam_items = [(segs[0][0], ffmpeg_input_for(segs[0][0]), segs[0][1], segs[0][2]) for segs in cam_segs]
                hw_cmd = vpu_codec.build_export_multicam_hw_cmd(
                    cam_items, tmpdir, out_path, cell, pos, OW, OH, fps,
                    ass, _font_dir(), codec, q, FFMPEG_BIN, FFPROBE_BIN, open_media_fn=_open_media,
                )
            if hw_cmd:
                c_tag = "H.265" if codec == "h265" else "H.264"
                setpct(5, "正在 VPU 硬件加速合成 %s MP4…" % c_tag)
                code, err = _run_progress_cmd(hw_cmd, 5, max(1, enc_cap - 5))
                if is_cancelled():
                    try:
                        if os.path.isfile(out_path):
                            os.unlink(out_path)
                    except OSError:
                        pass
                    return
                if code == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
                    hw_done = True
                else:
                    try:
                        if os.path.isfile(out_path):
                            os.unlink(out_path)
                    except OSError:
                        pass

        if not hw_done:
            # 软件编码路径（用户选 CPU 软解、多段拼接或硬解异常回退）
            small = []
            if n > 1:
                enc_step1 = vpu_codec.sw_encode_args(codec, preset="veryfast", crf=24, threads=2)
                for i, segs in enumerate(cam_segs):
                    if is_cancelled():
                        return
                    setpct(i / float(n) * step1_cap, "正在处理第 %d/%d 路画面…" % (i + 1, n))
                    sp = os.path.join(tmpdir, "c%d.mp4" % i)
                    cw, ch = cell[i] if i < len(cell) else (CW, CH)
                    vf = ("scale=%d:%d:force_original_aspect_ratio=increase,"
                          "crop=%d:%d,setsar=1,fps=%d" % (cw, ch, cw, ch, fps))
                    in_args, fc_parts, out_pad = build_trim_inputs(segs, vf)
                    cmd_one = ([FFMPEG_BIN, "-nostdin", "-hide_banner", "-loglevel", "error", "-threads", "2"]
                               + in_args + ["-filter_complex", ";".join(fc_parts), "-map", out_pad, "-an",
                                            *enc_step1, "-threads", "2", "-y", sp])
                    code, err = _ffrun(cmd_one, timeout=600, job_id=job_id, cancel_ev=cancel_ev)
                    if is_cancelled():
                        return
                    if code != 0 or not os.path.isfile(sp):
                        fail(err or ("第 %d 路降采样失败" % (i + 1)))
                        return
                    small.append(sp)
                    setpct((i + 1) / float(n) * step1_cap)

            if is_cancelled():
                return

            setpct(step1_cap if n > 1 else 5, "正在编码输出 MP4…")
            cmd = [FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y", "-filter_threads", "1"]
            fc = []
            if n == 1:
                vf_one = "scale=%d:%d,setsar=1,fps=%d" % (OW, OH, fps)
                in_args, fc_parts, last = build_trim_inputs(cam_segs[0], vf_one)
                cmd += in_args
                fc += fc_parts
            else:
                for f in small:
                    cmd += ["-i", f]
                for i in range(n):
                    fc.append("[%d:v]setsar=1[v%d]" % (i, i))
                cells = "|".join("%d_%d" % (pos[i][0], pos[i][1]) for i in range(n))
                fc.append("".join("[v%d]" % i for i in range(n)) +
                          "xstack=inputs=%d:layout=%s:fill=black[vg]" % (n, cells))
                last = "[vg]"
            if ass:
                sub = "subtitles='%s':fontsdir='%s'" % (ass.replace(":", "\\:").replace("'", ""),
                                                        _font_dir().replace("'", ""))
                fc.append("%s%s[vout]" % (last, sub))
                last = "[vout]"
            enc_final = vpu_codec.sw_encode_args(codec, preset="veryfast", crf=25, threads=2)
            cmd += ["-filter_complex", ";".join(fc), "-map", last, "-an",
                    *enc_final, "-threads", "2", "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", out_path]
            base_pct = step1_cap if n > 1 else 5
            span_pct = max(1, enc_cap - base_pct)
            code, err = _run_progress_cmd(cmd, base_pct, span_pct)
            if is_cancelled():
                try:
                    if os.path.isfile(out_path):
                        os.unlink(out_path)
                except OSError:
                    pass
                return
            if not (code == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0):
                tail = [x for x in (err or "").strip().splitlines() if x.strip()]
                fail(tail[-1] if tail else ("ffmpeg 退出码 %d" % code))
                return

        out_size = os.path.getsize(out_path)
        done_msg = ""
        if push_info:
            setpct(90, "合成完成，正在推送到飞书私聊…")
            conf = notify_conf()
            mb = out_size / 1048576.0
            if not _dm_ready(conf):
                fail("飞书私聊未就绪：请在「设置 → 推送」配好 App ID/Secret 与接收人")
                return
            if mb > 29.5:
                with STITCH_LOCK:
                    job = STITCH_JOBS.get(job_id)
                    if job:
                        job["path"] = out_path
                        job["size"] = out_size
                fail("合成视频 %.1fMB 超过飞书 30MB 上限，请缩短时间段或降低清晰度（可点下方直接下载本地）" % mb)
                return
            try:
                fk = _feishu_upload_file(conf, out_path, max(1, int(round(total or 30))))
                _feishu_send_media(conf, fk)
                try:
                    _feishu_send_dm(conf, _feishu_card(conf, push_info["cat"], push_info["name"],
                                                       img_key=None, meta_override=meta, cam_count=n))
                except Exception:
                    pass
                done_msg = "已推送 %.0f 秒视频 (%.1fMB) 到飞书私聊" % (max(1, round(total or 0)), mb)
            except Exception as ex:
                with STITCH_LOCK:
                    job = STITCH_JOBS.get(job_id)
                    if job:
                        job["path"] = out_path
                        job["size"] = out_size
                fail("飞书推送失败: %s" % str(ex)[:160])
                return

        with STITCH_LOCK:
            job = STITCH_JOBS.get(job_id)
            if job and job.get("state") != "cancelled":
                job["state"] = "done"
                job["pct"] = 100
                job["path"] = out_path
                job["size"] = out_size
                job["stage"] = "已完成"
                job["msg"] = done_msg
                job["done_at"] = time.time()
    except Exception as ex:
        fail(str(ex))
    finally:
        try:
            for f in os.listdir(tmpdir):
                os.unlink(os.path.join(tmpdir, f))
            os.rmdir(tmpdir)
        except OSError:
            pass


def start_export(cat, name, cams, wm=True, q="720p", files=None, segments=None,
                 ss=None, dur=None, push_feishu=False):
    """创建「服务端合成/裁剪/带水印/推飞书」任务, 返回 (job_id, 错误)。
    支持单段 (cat, name, files, ss, dur) 及跨相邻多段 segments=[{cat, event, files, ss, dur}, ...]。"""
    _prune_export_jobs()
    if not os.path.isfile(FFMPEG_BIN):
        return None, "设备上没有 ffmpeg, 无法生成 mp4"
    if wm and not _wm_font():
        return None, ("设备缺少中文字体, 水印烧不进去: 请先点「安装字体」(约 17MB) 再导出, "
                      "或取消勾选水印直接导出视频")
    if push_feishu and not _dm_ready(notify_conf()):
        return None, "飞书私聊未就绪: 请先在「设置 → 推送」配置 App ID/Secret 和接收人"

    def _resolve_seg_files(s_cat, s_event, s_files, s_cams):
        if s_cat not in CATS or safe_name(s_event) != s_event or s_event in (".", ".."):
            return None, None, "事件不存在"
        evdir = safe_archive_dir(os.path.join(ARCHIVE, s_cat, s_event))
        avail_names = set()
        if evdir and os.path.isdir(evdir):
            for f in os.listdir(evdir):
                if f.lower().endswith(".mp4") and safe_name(f) == f:
                    avail_names.add(f)
        if s_cat in image_media.CATS:
            avail_names.update(IMAGE_INDEX.get_event_files(s_cat, s_event).keys())
        if not avail_names:
            return None, None, "事件不存在"
        if isinstance(s_files, list) and s_files:
            picked = []
            for f in s_files:
                b = safe_name(str(f))
                if not b or not b.lower().endswith(".mp4") or b not in avail_names:
                    continue
                if s_cams and cam_of(b) not in s_cams:
                    continue
                if b not in picked:
                    picked.append(b)
            chosen = order_files(picked) if picked else []
        else:
            chosen = latest_group(sorted(avail_names))
            if s_cams:
                chosen = [f for f in chosen if cam_of(f) in s_cams]
            chosen = order_files(chosen)
        if not chosen:
            return None, None, "没有可导出的片段"
        ev_meta = {}
        if evdir and os.path.isfile(os.path.join(evdir, "event.json")):
            try:
                with open(os.path.join(evdir, "event.json"), encoding="utf-8", errors="ignore") as jf:
                    ev_meta = json.load(jf) or {}
            except Exception:
                ev_meta = {}
        elif s_cat in image_media.CATS:
            ev_meta = IMAGE_INDEX.get_event_meta(s_cat, s_event) or {}
        return chosen, ev_meta, ""

    raw_segs = []
    if isinstance(segments, list) and segments:
        if len(segments) > 3:
            return None, "单次最多拼接 3 个连续片段 (约 2 分钟以内)"
        raw_segs = segments
    else:
        raw_segs = [{"cat": cat, "event": name, "files": files, "ss": ss, "dur": dur}]

    meta = {}
    per_cam = {}  # cam -> [(fp, ss, dur), ...]
    total = 0.0
    first_cat, first_name = cat, name
    for idx, seg in enumerate(raw_segs):
        if not isinstance(seg, dict):
            return None, "片段参数错误"
        s_cat = str(seg.get("cat") or cat or "")
        s_ev = str(seg.get("event") or seg.get("name") or name or "")
        if idx == 0:
            first_cat, first_name = s_cat, s_ev
        chosen, ev_meta, err = _resolve_seg_files(s_cat, s_ev, seg.get("files"), cams)
        if err:
            return None, err
        if not meta and ev_meta:
            meta = ev_meta
        seg_paths = [(cam_of(f), resolve_media_source(s_cat, s_ev, f)) for f in chosen]
        if not all(p for _, p in seg_paths):
            return None, "片段已失效, 请刷新后重试"
        try:
            s_ss = max(0.0, float(seg.get("ss") or 0.0))
        except (TypeError, ValueError):
            s_ss = 0.0
        raw_dur = seg.get("dur")
        clip_len = probe_duration(seg_paths[0][1]) or 60.0
        if raw_dur is not None and raw_dur != "":
            try:
                s_dur = max(0.5, float(raw_dur))
            except (TypeError, ValueError):
                s_dur = max(1.0, clip_len - s_ss)
        else:
            s_dur = max(1.0, clip_len - s_ss)
        if clip_len > 0:
            s_ss = min(s_ss, max(0.0, clip_len - 0.5))
            s_dur = min(s_dur, max(0.5, clip_len - s_ss))
        total += s_dur
        for c_name, fp in seg_paths:
            per_cam.setdefault(c_name, []).append((fp, s_ss, s_dur))

    if total > EXPORT_MAX_DURATION:
        return None, "导出时长 %.0f 秒超过上限 (%d 秒), 请缩短时间范围" % (total, EXPORT_MAX_DURATION)
    cam_order = CAM_ORDER6 if len(per_cam) >= 6 else CAM_ORDER4
    ordered_cams = sorted(per_cam.keys(), key=lambda c: (cam_order.index(c) if c in cam_order else 99, c))
    cam_segs = [per_cam[c] for c in ordered_cams]
    if not cam_segs:
        return None, "没有可导出的片段"

    busy_message = "已有导出/合成任务在进行, 请等它完成或先取消"
    with STITCH_LOCK:
        if any(j.get("state") == "running" for j in STITCH_JOBS.values()):
            return None, busy_message
    avail = mem_available_mb()
    if 0 < avail < 300 and _PREVIEW_LRU_BYTES[0] > 16 * 1024 * 1024:
        _preview_lru_trim(max_bytes=16 * 1024 * 1024)
        avail = mem_available_mb()
    if 0 < avail < 260:
        return None, "设备可用内存不足(%dMB), 稍后再试" % avail
    os.makedirs(STITCH_DIR, exist_ok=True)
    now = time.time()
    for old in os.listdir(STITCH_DIR):
        p = os.path.join(STITCH_DIR, old)
        try:
            if os.path.isfile(p) and now - os.path.getmtime(p) > 3600:
                os.unlink(p)
        except OSError:
            pass
    job_id = "%s-ex%d" % (first_name.replace(":", "-"), int(now * 1000) % 1000000)
    out_path = os.path.join(STITCH_DIR, job_id + ".mp4")
    trimmed = bool(
        len(raw_segs) > 1 or ss or dur or any(
            (seg.get("ss") or 0) > 0.02 or (seg.get("dur") is not None and seg.get("dur") != "")
            for seg in raw_segs
        )
    )
    dur_tag = "_%ds" % int(round(total)) if trimmed else ""
    job = {
        "state": "running", "pct": 0, "path": None, "out_path": out_path, "size": 0,
        "name": "%s_%d路%s.mp4" % (first_name, len(cam_segs), dur_tag),
        "stage": "准备合成…", "msg": "", "push_feishu": bool(push_feishu),
        "started_at": now, "done_at": 0, "cancel": threading.Event(), "proc": None,
    }
    push_info = {"cat": first_cat, "name": first_name} if push_feishu else None
    worker_paths = [segs[0][0] for segs in cam_segs] if not trimmed else cam_segs
    return _queue_stitch_job(job_id, job, _export_worker,
                             (worker_paths, out_path, total, bool(wm), q, meta, push_info), busy_message)


# ---------- 行车遥测: 解码视频 SEI 里的 SeiMetadata protobuf ----------
# Tesla 在车辆行驶中录制的片段里, 每帧塞一条 SEI(type 6) NAL,
# payload 以 magic 0x42 0x42 0x69 开头, 后跟 protobuf:
#   1 version, 2 gear(0P/1D/2R/3N), 3 frame_seq, 4 speed_mps, 5 油门%,
#   6 方向盘角度, 7/8 左右转向灯, 9 刹车, 10 AP状态, 11/12 经纬度,
#   13 航向, 14/15/16 三轴加速度
TEL_DIR = os.environ.get("TSF_CACHE", "/opt/mu300") + "/tel-cache"
TEL_SEM = threading.BoundedSemaphore(int(os.environ.get("TSF_TEL_CONN", "1")))


def _pb_varint(b, i):
    r = 0
    s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        if not x & 0x80:
            return r, i
        s += 7


def _pb_decode(b):
    out = {}
    i = 0
    n = len(b)
    while i < n:
        try:
            key, i = _pb_varint(b, i)
        except (IndexError, ValueError):
            break
        fn, wt = key >> 3, key & 7
        try:
            if wt == 0:
                out[fn], i = _pb_varint(b, i)
            elif wt == 5:
                out[fn] = struct.unpack("<f", b[i:i + 4])[0]
                i += 4
            elif wt == 1:
                out[fn] = struct.unpack("<d", b[i:i + 8])[0]
                i += 8
            elif wt == 2:
                ln, j = _pb_varint(b, i)
                i = j + ln
            else:
                return None
        except (IndexError, struct.error, ValueError):
            return None
    return out if i == n else None


def _strip_emulation(b):
    out = bytearray()
    zeros = 0
    for x in b:
        if zeros >= 2 and x == 3:
            zeros = 0
            continue
        out.append(x)
        zeros = zeros + 1 if x == 0 else 0
    return bytes(out)


def _mp4_video_samples(fp, max_samples=4000, with_duration=False, with_timing=False):
    """解析 moov, 返回 [(offset, size), ...] 与 lenSize; 失败返回 None"""
    with _open_media(fp) as f:
        f.seek(0, 2)
        fsize = f.tell()
        pos = 0
        moov_rng = None
        while pos + 8 <= fsize:
            f.seek(pos)
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            size = struct.unpack(">I", hdr[:4])[0]
            typ = hdr[4:8]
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
                moov_rng = (pos + hsz, pos + size)
                break
            pos += size
        if not moov_rng:
            return None
        f.seek(moov_rng[0])
        moov = f.read(moov_rng[1] - moov_rng[0])

    def boxes(buf, start, end):
        out = []
        i = start
        while i + 8 <= end:
            if i + 8 > len(buf) and len(buf) < fsize:
                return None  # 需要 moov 全量, 由调用方重新读
            size = struct.unpack(">I", buf[i:i + 4])[0]
            typ = buf[i + 4:i + 8]
            hdr = 8
            if size == 1:
                size = struct.unpack(">Q", buf[i + 8:i + 16])[0]
                hdr = 16
            elif size == 0:
                size = end - i
            if size < hdr:
                break
            out.append((typ, i + hdr, i + size))
            i += size
        return out
    mv_s, mv_e = 0, len(moov)

    def find1(name, s, e):
        for typ, cs, ce in boxes(moov, s, e):
            if typ == name:
                return cs, ce
        return None

    duration = 0.0
    if with_duration:
        mvhd = find1(b"mvhd", mv_s, mv_e)
        if mvhd:
            start = mvhd[0]
            if moov[start] == 0:
                scale, ticks = struct.unpack_from(">II", moov, start + 12)
            else:
                scale, ticks = struct.unpack_from(">IQ", moov, start + 20)
            if scale and 0 < ticks <= scale * 120:
                duration = ticks / scale

    stbl = None
    for typ, ts, te in boxes(moov, mv_s, mv_e):
        if typ != b"trak":
            continue
        r = find1(b"mdia", ts, te)
        if not r:
            continue
        r2 = find1(b"minf", r[0], r[1])
        if not r2:
            continue
        r3 = find1(b"stbl", r2[0], r2[1])
        if not r3:
            continue
        stsd = find1(b"stsd", r3[0], r3[1])
        if stsd and moov.find(b"avcC", stsd[0], stsd[1]) > 0:
            stbl = r3
            break
    if not stbl:
        if with_timing:
            return None
        return ([], 0, duration) if with_duration else None
    s, e = stbl
    stsd = find1(b"stsd", s, e)
    avc = moov.find(b"avcC", stsd[0], stsd[1])
    len_size = (moov[avc + 8] & 3) + 1
    a = find1(b"stsz", s, e)[0]
    uniform = struct.unpack(">I", moov[a + 4:a + 8])[0]
    n = struct.unpack(">I", moov[a + 8:a + 12])[0]
    if uniform:
        sizes = [uniform] * n
        buf = b""
    else:
        take = min(n, max_samples * 2)
        sizes = list(struct.unpack(">%dI" % take, moov[a + 12:a + 12 + 4 * take]))
    ca = find1(b"stco", s, e)[0]
    nch = struct.unpack(">I", moov[ca + 4:ca + 8])[0]
    chunks = struct.unpack(">%dI" % nch, moov[ca + 8:ca + 8 + 4 * nch])
    sa = find1(b"stsc", s, e)[0]
    ns = struct.unpack(">I", moov[sa + 4:sa + 8])[0]
    stsc = struct.unpack(">%dIII" % ns, moov[sa + 8:sa + 8 + 12 * ns])
    offs = []
    si = 0
    for ci in range(nch):
        run = None
        for k in range(ns):
            if stsc[k * 3] - 1 <= ci:
                run = stsc[k * 3:k * 3 + 3]
        per = run[1] if run else 1
        o = chunks[ci]
        for _ in range(per):
            if si >= len(sizes) or len(offs) >= max_samples:
                break
            offs.append((o, sizes[si]))
            o += sizes[si]
            si += 1
    if with_timing:
        # A truncated sample index, reordered frames or trimmed media cannot establish an edge sequence.
        mdhd, stts, ctts = find1(b"mdhd", r[0], r[1]), find1(b"stts", s, e), find1(b"ctts", s, e)
        if len(offs) != n or not mdhd or not stts or ctts or moov[mdhd[0]] not in (0, 1):
            return None
        scale = struct.unpack_from(">I", moov, mdhd[0] + (20 if moov[mdhd[0]] else 12))[0]
        if not scale:
            return None
        edts = find1(b"edts", ts, te)
        elst = find1(b"elst", *edts) if edts else None
        if elst:
            version = moov[elst[0]]
            entries = struct.unpack_from(">I", moov, elst[0] + 4)[0]
            if version not in (0, 1) or entries != 1:
                return None
            media_time = struct.unpack_from(">q" if version else ">i", moov, elst[0] + (16 if version else 12))[0]
            if media_time != 0:
                return None
        deltas = []
        count = struct.unpack_from(">I", moov, stts[0] + 4)[0]
        for index in range(count):
            samples, ticks = struct.unpack_from(">II", moov, stts[0] + 8 + index * 8)
            if samples > n - len(deltas):
                return None
            deltas.extend([ticks / scale] * samples)
        if len(deltas) != n:
            return None
        return offs, len_size, deltas
    return (offs, len_size, duration) if with_duration else (offs, len_size)


def _tesla_sei(nal):
    if not nal or nal[0] & 31 != 6:
        return None
    for i in range(3, min(len(nal), 100)):
        if nal[i] == 0x42:
            continue
        if nal[i] == 0x69:
            return _pb_decode(_strip_emulation(nal[i + 1:-1]))
        break
    return None


@lru_cache(maxsize=4096)
def clip_continuity(path, size, mtime_ns):
    """Read original edge SEI and sample timing, without decoding or transcoding."""
    try:
        indexed = _mp4_video_samples(path, with_timing=True)
        if not indexed:
            return None
        offsets, prefix, deltas = indexed
        if len(offsets) < 8:
            return None
        edges = []
        with _open_media(path) as stream:
            for indexes in (range(min(32, len(offsets))), range(max(0, len(offsets) - 32), len(offsets))):
                sequences = []
                for index in indexes:
                    pos, length = offsets[index]
                    end = pos + length
                    sequence = None
                    while pos + prefix < end:
                        stream.seek(pos)
                        header = stream.read(prefix + 1)
                        if len(header) != prefix + 1:
                            return None
                        length = int.from_bytes(header[:prefix], "big")
                        payload = pos + prefix
                        pos = payload + length
                        if not length or pos > end:
                            return None
                        if header[-1] & 31 != 6 or length > 65536:
                            continue
                        stream.seek(payload)
                        message = _tesla_sei(stream.read(length))
                        if message and message.get(1) == 1:
                            sequence = message.get(3, 0)
                            break
                    if not isinstance(sequence, int) or sequence < 0:
                        return None
                    sequences.append(sequence)
                if any(b != a + 1 for a, b in zip(sequences, sequences[1:])):
                    return None
                steps = [deltas[i] for i in indexes if deltas[i] > 0]
                if len(steps) < 7:
                    return None
                step = statistics.median(steps)
                if not .005 <= step <= 1:
                    return None
                edges.append((sequences[0], sequences[-1], step))
        return {"first": edges[0][0], "last": edges[1][1],
                "head_step": edges[0][2], "tail_step": edges[1][2]}
    except (OSError, IndexError, TypeError, ValueError, struct.error):
        return None


def drive_clip_gears(path):
    """从前视原片采样 SEI，无需启动解码器。只保存时间和挡位变化。"""
    try:
        indexed = _mp4_video_samples(path, with_duration=True)
        if not indexed:
            return 60, []
        offsets, prefix, duration = indexed
        gears = []
        if not duration or not offsets:
            return duration or 60, gears
        stride = max(1, int(len(offsets) / duration / 4))
        indexes = list(range(0, len(offsets) - 1, stride)) + [len(offsets) - 1]
        with _open_media(path) as stream:
            for i in indexes:
                start, size = offsets[i]
                stop = start + size
                pos = start
                stream.seek(start)
                head = stream.read(min(1024, size))
                while pos + prefix < stop:
                    idx = pos - start
                    if idx + prefix + 1 <= len(head):
                        length = int.from_bytes(head[idx:idx + prefix], "big")
                        nal_type = head[idx + prefix] & 31
                    else:
                        stream.seek(pos)
                        header = stream.read(prefix + 1)
                        if len(header) != prefix + 1:
                            break
                        length = int.from_bytes(header[:-1], "big")
                        nal_type = header[-1] & 31
                    payload = pos + prefix
                    pos = payload + length
                    if not length or pos > stop:
                        break
                    if nal_type != 6 or length > 4096:
                        continue
                    if pos - start <= len(head):
                        nal = head[payload - start:pos - start]
                    else:
                        stream.seek(payload)
                        nal = stream.read(length)
                    msg = _tesla_sei(nal)
                    if msg and 3 in msg:
                        # Proto3 省略零值，只有确认是 Tesla SEI 后才将缺省值解释为 P (0)。
                        # D/R 挡静止 (|v| <= DRIVE_MOVING_KMH, 如自动驻车 Hold) 记为 4,
                        # 以便与 P 挡一并累计 5 分钟停车切段, 同时不影响短时等红灯。
                        gear = msg.get(2, 0)
                        if gear in (1, 2) and abs(msg.get(4, 0.0)) * 3.6 <= DRIVE_MOVING_KMH:
                            gear = 4
                        if gear in (0, 1, 2, 4) and (not gears or gears[-1][1] != gear):
                            gears.append([round(i * duration / len(offsets), 3), gear])
                        break
        return round(duration, 3), gears
    except (IndexError, TypeError, ValueError, struct.error):
        return 60, []


def _sample_tesla_sei(f, o, ln, len_size):
    """Read only the leading NAL headers of an MP4 video sample to extract Tesla SEI without loading the full video slice."""
    f.seek(o)
    head = f.read(min(1024, ln))
    if not head:
        return None
    pos = 0
    while pos + len_size < ln:
        if pos + len_size + 1 <= len(head):
            n2 = int.from_bytes(head[pos:pos + len_size], "big")
            nal_hdr = head[pos + len_size]
        elif pos < 4096:
            f.seek(o + pos)
            hdr = f.read(len_size + 1)
            if len(hdr) != len_size + 1:
                break
            n2 = int.from_bytes(hdr[:-1], "big")
            nal_hdr = hdr[-1]
        else:
            break
        payload_off = pos + len_size
        next_pos = payload_off + n2
        if n2 <= 0 or next_pos > ln:
            break
        nal_type = nal_hdr & 0x1F
        if nal_type == 6 and n2 <= 4096:
            if next_pos <= len(head):
                nal = head[payload_off:next_pos]
            else:
                f.seek(o + payload_off)
                nal = f.read(n2)
            msg = _tesla_sei(nal)
            if msg and (1 in msg or 3 in msg):
                return msg
        elif nal_type in (1, 5) and n2 > 4096:
            # Reached the coded video slice; Tesla SEI always precedes the slice payload.
            break
        pos = next_pos
    return None


def parse_telemetry(fp, stride=3):
    """从 mp4 SEI 提取遥测, 返回 dict 或 None(无SEI)"""
    r = _mp4_video_samples(fp)
    if not r:
        return None
    offs, len_size = r
    dur = media_duration(fp) or probe_duration(fp)
    if not dur or len(offs) < 2:
        return None
    fps = len(offs) / float(dur)
    fsize = _media_size(fp)
    frames = []
    gear_map = {0: "P", 1: "D", 2: "R", 3: "N"}
    checked = 0
    with _open_media(fp) as f, TEL_SEM:
        for k in range(0, len(offs), stride):
            o, ln = offs[k]
            if o + ln > fsize:
                continue
            checked += 1
            msg = _sample_tesla_sei(f, o, ln, len_size)
            if not msg:
                # Early-exit for clips without SEI (e.g. parked/RecentClips) after checking head + 2 sentinels.
                if not frames and checked == 12:
                    has_later = False
                    for probe_k in (len(offs) // 2, len(offs) - 1):
                        if probe_k <= k:
                            continue
                        po, pln = offs[probe_k]
                        if po + pln <= fsize and _sample_tesla_sei(f, po, pln, len_size):
                            has_later = True
                            break
                    if not has_later:
                        return None
                continue
            spd = msg.get(4, 0.0) * 3.6
            frames.append([
                round(k / fps, 2),
                gear_map.get(msg.get(2, 0), "P"),
                round(spd, 1),
                int(round(msg.get(5, 0.0))),
                round(msg.get(6, 0.0), 1),
                1 if msg.get(9) else 0,
                1 if msg.get(7) else (2 if msg.get(8) else 0),
                int(msg.get(10, 0)),
                round(msg.get(11, 0.0), 6),
                round(msg.get(12, 0.0), 6),
                round(msg.get(13, 0.0), 1),
                round(msg.get(14, 0.0), 2),
                round(msg.get(15, 0.0), 2),
                round(msg.get(16, 0.0), 2),
            ])
    if not frames:
        return None
    speeds = [f[2] for f in frames]
    brakes = sum(1 for f in frames if f[5])
    return {
        "fps": round(fps, 2),
        "count": len(offs),
        "duration": round(dur, 2),
        "max_speed": max(speeds),
        "avg_speed": round(sum(speeds) / len(speeds), 1),
        "brake_ratio": round(brakes * 100.0 / len(frames), 1),
        "frames": frames,
    }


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
    esc_brand = (bname or BRAND_NAME_DEFAULT).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    icon_q = ("?v=%d" % bver) if bver else ""
    logo_q = "?v=%s" % (bver if bver else "d")
    brand_init = json.dumps({"custom": bcustom or "", "logo": blogo or "", "ver": int(bver or 0)}, ensure_ascii=False, separators=(",", ":"))
    html = (tmpl.replace("__DEVICE_STYLE__", style).replace("__CAT_NAMES__", json.dumps(CAT_NAMES, ensure_ascii=False))
            .replace("__LANGS__", LANG_JS).replace("__APP_VER__", VIEWER_BUILD)
            .replace("__HLS_VER__", HLS_JS_VERSION)
            .replace("__CSS_VER__", css_ver).replace("__JS_VER__", js_ver)
            .replace("__L_BRAND__", esc_brand).replace("__ICON_Q__", icon_q)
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
    keep_alive_max_requests = 100   # 单连接最多复用 100 次后平滑换线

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
            getattr(self, mname)()
            if self._req_body_incomplete():
                self.close_connection = True
            self.wfile.flush()
        except (socket.timeout, TimeoutError, BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            self.close_connection = True
            return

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
        watch = playback_watch(query)
        try:
            gen = int(query.get("g", ["0"])[0] or 0)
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
            urls = query.get("file", [])[:4]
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
                shared = _get_shared_init(quality, eff_codec, "hw")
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
            fields = {"file": url, "q": quality, "m": playlist_mode}
            if part_codec:
                fields["codec"] = part_codec
            if watch:
                fields["watch"] = watch
            if gen > 0:
                fields["g"] = str(gen)
            params = urllib.parse.urlencode(fields)
            if playlist_mode == "hw" and _get_shared_init(quality, eff_codec, "hw"):
                init_uri = "init.mp4?" + urllib.parse.urlencode({
                    "q": quality, "codec": eff_codec, "m": "hw", "v": "6-" + RES_ENC_VER,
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
                ahead = int(index != at_part)
                playlist.extend((
                    "#EXTINF:%.6f," % length,
                    "part.m4s?" + params + "&part=%d&ahead=%d" % (index, ahead),
                ))
            playlist.append("#EXT-X-ENDLIST")
            if playlist_mode == "hw":
                _kick_preview_prestart(fp, quality, at_part, duration, eff_codec, watch, gen)
            return self._send(200, ("\n".join(playlist) + "\n").encode(), "application/vnd.apple.mpegurl",
                              cache="no-store", extra_headers={"X-TSF-Source": src_tag})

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
        transport = "m4s" if path.endswith(".m4s") else ("ts" if path.endswith(".ts") else "mp4")
        if transport == "m4s" and explicit_mode == "hw" and not eff_hw:
            return self._send(
                409, b"hw preview fallback to sw", "text/plain",
                cache="no-store", extra_headers={"X-TSF-Source": src_tag, "X-TSF-Fallback": "sw"},
            )
        pri_raw = query.get("pri", [""])[0]
        if pri_raw == "0":
            ahead = False
            prime = False
        elif pri_raw == "1":
            ahead = True
            prime = True
        else:
            ahead = query.get("ahead") == ["1"]
            prime = transport in ("mp4", "m4s") and query.get("prime") == ["1"]
        cache_only = query.get("cache_only") == ["1"]
        try:
            lead_ds = int(query.get("lead", ["999"])[0])
        except ValueError:
            lead_ds = 999
        try:
            data = preview_part(fp, quality, int(index), duration, transport, ahead, connected,
                                warm=ahead and not prime and query.get("warm") == ["1"], prime=prime,
                                cache_only=cache_only, lead_ds=lead_ds, codec=part_codec,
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
        if cache_only:
            # The next clip will request these bytes when its decoder is attached.
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Preview-Next-Part", str(data))
            self.send_header("X-TSF-Source", src_tag)
            self.end_headers()
            return
        self._send(200, data, "video/mp2t" if transport == "ts" else "video/mp4",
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
        watch = playback_watch(query)
        try:
            gen = int(query.get("g", ["0"])[0] or 0)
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
            body = _orig_hls_playlist(idx, url, watch=watch, at=at)
            return self._send(
                200, body, "application/vnd.apple.mpegurl", cache="no-store",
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
            if MEDIA_SNDBUF > 0 and length > 65536:
                try:
                    self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, MEDIA_SNDBUF)
                except OSError:
                    pass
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
            blogo = st.get("brand_logo") or ""
            css_ver = static_asset_representations("app.css")[1] or VIEWER_BUILD
            js_ver = static_asset_representations("app.js")[1] or VIEWER_BUILD
            variants = homepage_representations(
                st["ui_style"], bcustom or BRAND_NAME_DEFAULT, brand_logo_ver(), bcustom, blogo, css_ver, js_ver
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

    def _json(self, obj, code=200, etag_cache=False):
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
            self._send(code, gz, "application/json; charset=utf-8",
                       extra_headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
        else:
            self._send(code, raw, "application/json; charset=utf-8")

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
        elif path == "/api/stitch/dl":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            jid = q.get("id", [""])[0]
            job = STITCH_JOBS.get(jid)
            if not job or job.get("state") != "done" or not os.path.isfile(job.get("path") or ""):
                self._send(404, b"not ready")
                return
            fp = job["path"]
            fname = job.get("name") or "stitch.mp4"
            size = os.path.getsize(fp)
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % urllib.parse.quote(fname))
            self.end_headers()
            sent_stitch = 0
            try:
                with open(fp, "rb") as f:
                    while True:
                        chunk = f.read(262144)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        sent_stitch += len(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                self.close_connection = True
            if sent_stitch != size:
                self.close_connection = True
            with STITCH_LOCK:
                STITCH_JOBS.pop(jid, None)
            try:
                os.unlink(fp)
            except OSError:
                pass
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
                    f.seek(start)
                    remain = length
                    while remain > 0:
                        chunk = f.read(min(262144, remain))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remain -= len(chunk)
                if remain > 0:
                    self.close_connection = True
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
            if query.get("gaps", ["1"])[0] == "0":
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
            self._json(events)
        elif re.fullmatch(r"/api/(?:playback-preview|sentry-preview)/(?:init\.mp4|part\.m4s|part\.mp4|part\.ts|index\.m3u8|warm-next)", path):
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
            self._json(list_events(trips=True), etag_cache=True)
        elif path == "/api/live/ready":
            self._serve_live_ready()
        elif path == "/api/live/status":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            fresh = query.get("fresh", ["0"])[0] == "1"
            folder, newest, clips, oldest, latest_cameras = live_latest(force=fresh)
            self._json({"ok": True, "folder": folder, "clips": clips, "oldest": oldest,
                        "latest_cameras": latest_cameras,
                        "age": round(newest - time.time(), 1) if newest else -1,
                        "car_age": round(usb_img_age(), 1)})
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
            self._json({"ok": True, **tel})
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
                        "brand_logo": st_s.get("brand_logo", ""),
                        "brand_logo_v": brand_logo_ver(),
                        "video_decode_mode": st_s.get("video_decode_mode", vpu_codec.DEFAULT_DECODE_MODE),
                        "video_power_profile": st_s.get("video_power_profile", vpu_codec.DEFAULT_POWER_PROFILE),
                        "video_codec": st_s.get("video_codec", vpu_codec.DEFAULT_VIDEO_CODEC),
                        "auto_checked": AUTO_UPD["last_check"], "auto_msg": AUTO_UPD["last_result"]})
        elif path == "/api/video-codec":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            force_load = q.get("load", ["0"])[0] == "1"
            if force_load:
                if _ota_vpu_platform_eligible() and _ota_vpu_files_missing():
                    _ota_sync_vpu_runtime(base=None, sync_loader=True, force_reload=True)
                else:
                    vpu_codec.ensure_vpu_ready(force=True)
            self._json(video_codec_status(auto_load=not force_load))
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
                if MEDIA_SNDBUF > 0 and length > 65536:
                    try:
                        self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, MEDIA_SNDBUF)
                    except OSError:
                        pass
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
                # 写循环兼顾两件事:
                # 1) select 实时检测对端 FIN/RST (客户端 seek/切视角中止连接后 <1ms 立刻释放 MEDIA_SEM);
                # 2) 原画/成品播放时浏览器缓存满窗口或切后台会暂停读 socket 5~20s, 不再因 5s 写超时
                #    提前切断 206 流导致 ERR_CONTENT_LENGTH_MISMATCH; 仅在连续 25s (高并发 10s) 零进展
                #    或总时长超 300s 时才兜底回收死连接。
                try:
                    self.connection.settimeout(2)
                except OSError:
                    pass
                peer_dead = False
                stream.seek(start)
                remain = length
                now = time.monotonic()
                deadline = now + 300
                last_write = now
                while remain > 0:
                    chunk = stream.read(min(65536, remain))
                    if not chunk:
                        break
                    view = memoryview(chunk)
                    sent = 0
                    while sent < len(view):
                        try:
                            r, w, _ = select.select([self.connection], [self.connection], [], 1.0)
                            if r:
                                if not self.connection.recv(1, socket.MSG_PEEK):
                                    peer_dead = True     # 对端 FIN
                                    break
                        except (ConnectionResetError, OSError):
                            peer_dead = True
                            break
                        now = time.monotonic()
                        stall_limit = 10.0 if MEDIA_ACTIVE[0] >= 12 else 25.0
                        if not w:
                            if now - last_write > stall_limit or now > deadline:
                                peer_dead = True
                                break
                            continue
                        try:
                            n = self.connection.send(view[sent:])
                        except (BrokenPipeError, ConnectionResetError, socket.timeout, TimeoutError, OSError):
                            peer_dead = True
                            break
                        if n <= 0:
                            peer_dead = True
                            break
                        sent += n
                        last_write = time.monotonic()
                        if watch:
                            playback_bytes(watch, n)
                    if peer_dead:
                        self.close_connection = True
                        break
                    remain -= sent
                    if time.monotonic() > deadline:
                        self.close_connection = True
                        break     # 链路太慢, 交还线程给别的请求
                if remain > 0 or peer_dead:
                    self.close_connection = True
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
                    clip, ready_at = payload
                    body = json.dumps({"clip": clip, "ready_at": ready_at}).encode("ascii")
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
        if path == "/api/ota/rollback":
            ok, msg = ota_rollback()
            self._json({"ok": ok, "msg": msg})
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
        if path == "/api/stitch":
            body = self._read_json()
            if body == "TOOBIG":
                self._json({"ok": False, "error": "请求体过大 (上限 1MB)"}, 413)
                return
            if not isinstance(body, dict):
                self._json({"ok": False, "error": "参数错误"}, 400)
                return
            jid, err = start_stitch(body.get("cat") or "", body.get("name") or "", body.get("cams") or [])
            if not jid:
                self._json({"ok": False, "error": err}, 400)
                return
            self._json({"ok": True, "id": jid})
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
            fn, data, _f = self._read_upload(max_bytes=3 * 1048576 + 65536)
            if fn == "TOOBIG":
                self._json({"ok": False, "msg": "文件超过 3MB"}, 400)
                return
            ext = os.path.splitext(fn or "")[1].lower()
            if ext == ".jpeg":
                ext = ".jpg"
            if not data or ext not in (".jpg", ".png", ".webp"):
                self._json({"ok": False, "msg": "仅支持 png/jpg/webp"}, 400)
                return
            try:
                os.makedirs(BRAND_DIR, exist_ok=True)
                brand_clear_files()          # 换格式时旧文件不能留着, 否则会两份并存
                with open(os.path.join(BRAND_DIR, "logo" + ext), "wb") as f:
                    f.write(data)
            except OSError as ex:
                self._json({"ok": False, "msg": "写入失败: %s" % ex}, 500)
                return
            save_settings({"brand_logo": "logo" + ext})
            self._json({"ok": True, "msg": "图标已更新", "logo": "logo" + ext})
        elif path == "/api/brand/reset":
            save_settings({"brand_name": "", "brand_logo": ""})
            brand_clear_files()
            self._json({"ok": True, "msg": "已恢复默认图标与名称"})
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
            mode, _ = video_codec_prefs()
            if mode != "hw" or not _ota_vpu_platform_eligible():
                return
            if not vpu_codec.ensure_vpu_ready(force=True) and _ota_vpu_files_missing():
                _ota_sync_vpu_runtime(base=None, sync_loader=True, force_reload=True)
        except Exception as ex:
            print("vpu boot init skip:", ex)

    def _hls_boot_init():
        try:
            for delay in (0, 15, 60):
                if delay:
                    time.sleep(delay)
                hls_ok = _ota_hls_js_present() or _ota_ensure_hls_js()
                web_ok = _ota_web_assets_present() or _ota_ensure_web_assets()
                if hls_ok and web_ok:
                    return
        except Exception as ex:
            print("web asset boot init skip:", ex)

    if _preview_using_ram():
        _ensure_preview_cache_dir()
        _start_legacy_preview_purge(initial_delay=8.0)
    threading.Thread(target=_vpu_boot_init, daemon=True).start()
    threading.Thread(target=_hls_boot_init, daemon=True).start()
    threading.Thread(target=disk_guard, daemon=True).start()
    threading.Thread(target=health_logger, daemon=True).start()
    threading.Thread(target=notify_loop, daemon=True).start()
    threading.Thread(target=auto_update_loop, daemon=True).start()
    threading.Thread(target=prewarm_loop, daemon=True).start()
    threading.Thread(target=listen_live_ready, daemon=True).start()
    srv.serve_forever()
