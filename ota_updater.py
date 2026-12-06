"""OTA manifest fetching, history assembly, usign Ed25519 verification, staged apply, and bundle rollback."""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
import urllib.request

import storage_allocation

# 远端 version.json 尚无 history 字段（或离线检查失败）时的兜底近期历史
LOCAL_OTA_HISTORY = (
    {
        "version": "26.6.6",
        "date": "2026-12-06",
        "notes": [
            "优化特斯拉车机非 P 挡状态下的播放提示与进度控制，无法正常输出画面时自动暂停并提示「请挂入P档后观看」，挂入 P 挡后轻触即可继续观看",
            "修复部分车型多路合成导出及飞书推送视频出现绿色花屏的问题，同时改善异常录像片段的兼容与容错处理，减少画面边缘绿边与偶发异常",
        ],
    },
    {
        "version": "26.6.5",
        "date": "2026-12-06",
        "notes": [
            "优化首页状态与存储空间展示，直观呈现录制与归档状态并在「实时预览」联动状态点，右侧合并为可点击的双色容量条直达存储分配",
            "适配特斯拉车机浏览器布局，收紧顶栏与播放区留白、保持筛选栏单行显示，首屏展示更多录像且播放画面更大",
            "在主页顶部名称右下角显示小号版本号并自动静默检查更新，有新版本时以绿色向上小箭头提示；实时预览改为按当前时间前推 1 分钟起播，衔接更连贯",
            "修复多路回看已缓冲仍长时间停留在「缓冲中」、车机与手机窄画幅行车遥测文字重叠，以及清晰度切换按钮在车机上显示方框占位的问题",
        ],
    },
    {
        "version": "26.6.4",
        "date": "2026-12-05",
        "notes": [
            "在「设置 → 视频」新增网页端一键升级与上传离线包更新系统视频工具，更新完成后无需重启即可解锁「均衡」与「性能最强」模式",
            "放开车机虚拟 U 盘 128 GB 容量上限，支持按实际可用空间最高分配至 2047 GB，快捷按钮按容量自适应且插车免格式化即用",
            "改善全新安装与更新过程中系统视频工具的获取成功率，支持多路国内镜像自动切换与完整性校验",
        ],
    },
    {
        "version": "26.6.3",
        "date": "2026-12-05",
        "notes": [
            "恢复播放画面右下角 5 秒路面颠簸波形与可展开三轴加速度悬浮面板，移除画面顶部重复的时间与加速度显示",
            "优化手机竖屏顶部状态栏对齐与定宽间距，数值与空值切换稳定不跳动",
            "降低实时预览起播与新分钟镜头补入等待，首个镜头就绪即可先播并平滑对齐其余镜头",
            "新增网页端「离线包升级」（支持上传官方 .run 安装包验签升级与一键回滚），改善国内弱网在线升级成功率，并统一仅发布单文件 .run 安装包",
            "在「设置 → 视频」与诊断报告中增加系统视频工具版本检测，版本更新后可点击刷新即时解锁档位",
            "修复部分新版固件硬件加速无法启用及旧版系统视频工具多路全览随机缺画面问题，并改善软解 H.265 预览的画面衔接稳定性",
        ],
    },
    {
        "version": "26.6.2",
        "date": "2026-12-05",
        "notes": [
            "改善 4G / 5G 弱网与跨网远程访问下的视频传输表现，降低满载拉流时的排队延迟，减少回看、下载原画及飞书视频上传时的掉速与波动",
        ],
    },
    {
        "version": "26.6.1",
        "date": "2026-12-05",
        "notes": [
            "优化飞书视频告警送达节奏，触发后先即时发送带封面的告警卡片，视频在后台独立完成处理与上传，不阻塞后续告警",
            "加快飞书视频推送与跨分钟片段合成速度，适配新款宽画幅车型在 360P / 480P 推送时的处理效率",
            "改善飞书视频上传体验，手动推送时实时显示已上传体积与当前速率并支持中途取消，同时降低内存占用与弱网超时等待",
            "修复飞书告警等待时间判断偏差，以及导出与推送飞书时合成进度停留在 5% 的问题",
        ],
    },
    {
        "version": "26.6.0",
        "date": "2026-12-05",
        "notes": [
            "优化回看回拖、单/多路切换与倍速播放衔接，暂停/拖动/导出时停止后台拉取，降低播放页耗电",
            "修正 360P/480P/720P 画面偏灰问题并提高清晰度，宽画幅车型在线预览保持原生比例，加快 720P 多路加载",
            "提高合成导出默认流畅度，改善 5–6 路合成导出速度与温升，飞书导出推送自动控制体积不超限",
            "优化列表加载、原画下载、6 路实时预览与旧封面/临时文件清理，修复手机多路切原画一秒一卡及遥测详情无法复制问题",
        ],
    },
    {
        "version": "26.5.1",
        "date": "2026-12-05",
        "notes": [
            "取消电脑宽屏与高分屏播放区固定宽度限制，大幅增大 1080p 6 路及 2K/4K/带鱼屏观看面积，底栏进度条自动贴合画面左右边缘",
            "优化 4G/5G 移动网络与跨网远程访问下的视频传输流畅度与上行速度，改善多路并发排队延迟与速率波动",
            "修复手机竖屏播放页底栏错位，恢复右侧固定清晰度/倍速/全屏、左侧单行可左滑拉出低频操作的紧凑布局",
        ],
    },
    {
        "version": "26.5.0",
        "date": "2026-12-04",
        "notes": [
            "全新升级画面上下柔雾式纯白单色行车遥测显示（双微弧表、挡位、转向/方向盘转角刻度、辅助驾驶与常驻三轴 G 值），各数据位固定防串位并适配手机与全屏",
            "移除播放页次级顶部操作栏，将列表/返回/来源/导出与更多详情自然整合进底部时间轴与控条，显著增大视频观看面积",
            "修复 6 路新车型「行车记录」仅显示 4 路的问题（完整保留 6 路并自动补全近期缺失 B 柱），并增强详细日志录制的重启自动续录能力",
        ],
    },
    {
        "version": "26.4.6",
        "date": "2026-12-04",
        "notes": [
            "取消固定镜头切换栏，支持点击画面在单路与四/六宫格间直接切换（哨兵优先打开触发镜头，其余默认前视，角落保留轻量全览入口）",
            "6 路车型手机竖屏六宫格自动对称成对排列，G 值悬浮仪表默认收起为角落小胶囊不遮挡画面",
            "消除播放画面多余大黑边并修复手机横屏上下裁切，优化缓冲流光提示、多路渐进出画与 360P 切进度防抖",
        ],
    },
    {
        "version": "26.4.5",
        "date": "2026-12-04",
        "notes": [
            "修复 Model S / X 与 HW4 等 6 路车型在 480P / 360P 全览回看时后两路画面长时间等待或加载超时的问题，现可快速同步出画并流畅拖动续播",
        ],
    },
    {
        "version": "26.4.4",
        "date": "2026-12-04",
        "notes": [
            "显著提升 480P 与 720P 在线回看及导出清晰度，车牌号与路标细节更锐利，同时 360P 弱网画质更干净；起播速度、四路流畅度与发热表现保持不变，更新后自动刷新生效",
            "移除录制详细日志后的跨页面浮动提示条，录制与诊断包下载统一保留在「设置 → 详细日志录制」页内，避免刷新后重复弹出打扰",
        ],
    },
    {
        "version": "26.4.3",
        "date": "2026-12-04",
        "notes": [
            "新增「详细日志录制」与一键导出脱敏诊断包：按需开启记录、复现后关闭自动下载（附兼容手机/车机的手动下载按钮），满 30 分钟自动停止保留，平时零损耗且不含密码与录像画面",
            "完善项目安装教程（含普通车主与 AI 助手指南）及问题排查说明，进一步控制设备日常日志占用空间",
        ],
    },
    {
        "version": "26.4.2",
        "date": "2026-12-04",
        "notes": [
            "提升主界面再次打开、刷新列表与切换主题的加载速度，车机热点和远程弱网下呈现更轻快、更省流量",
            "优化视频回看、导出、事件通知与在线升级的整体运行稳定性，旧版本设备可直接平滑在线升级",
        ],
    },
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


def vtuple(v):
    out = []
    for x in re.split(r"[.\-+]", str(v)):
        out.append(int(x) if x.isdigit() else 0)
    return tuple(out) or (0,)


def api_manifest(host, timeout=5):
    """GitHub API 实时读 version.json (返回 base64 内容), 不受 raw/镜像 CDN 缓存影响。"""
    try:
        url = "https://api.github.com/repos/%s/contents/version.json?ref=main" % host.OTA_REPO
        req = urllib.request.Request(url, headers={
            "User-Agent": "tsf-ota/" + host.APP_VERSION,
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


def ota_latest(host, force=False):
    """读仓库 version.json (含版本号/日期/更新说明), 并发竞速多个源, 结果缓存 10 分钟"""
    now = time.time()
    if not force and host._OTA_CACHE["data"] and now - host._OTA_CACHE["t"] < 600:
        return host._OTA_CACHE["data"]

    def ok(raw):
        try:
            j = json.loads(raw.decode("utf-8", "replace"))
            return bool(str(j.get("version") or "").strip())
        except Exception:
            return False

    fresh = []

    def api_worker():
        j = host._api_manifest()
        if j and str(j.get("version") or "").strip():
            fresh.append(j)

    apith = threading.Thread(target=api_worker, daemon=True)
    apith.start()

    raced = None
    base = None
    err = ""
    try:
        res = host._race_get("/version.json?ts=%d" % int(now), timeout=6, limit=256 << 10,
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
        best = 0
        for i in range(1, len(parsed)):
            if vtuple(parsed[i][1].get("version")) > vtuple(parsed[best][1].get("version")):
                best = i
        base, raced = parsed[best]
    else:
        j2 = host._api_manifest(timeout=6)
        if j2 and str(j2.get("version") or "").strip():
            raced, base = j2, "https://api.github.com"
        else:
            raise RuntimeError(err or "下载源返回的清单无法解析")
    stale = vtuple(raced.get("version")) < vtuple(host.APP_VERSION)
    if not fresh and apith.is_alive():
        apith.join(timeout=2.5 if stale else 1.2)
    if not fresh and stale:
        j2 = host._api_manifest(timeout=3)
        if j2 and str(j2.get("version") or "").strip():
            fresh.append(j2)
    if fresh:
        j, base = fresh[0], "https://api.github.com"
    else:
        j = raced
    j["_base"] = base
    host._OTA_CACHE.update({"t": now, "data": j})
    return j


def normalize_ota_notes(raw):
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x or "").strip()]
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    return []


def build_ota_history(host, manifest, current_ver=None, limit=None):
    """构建最近多个版本的更新记录（新版本在前），远端无 history 或离线时使用内置近期历史兜底。"""
    if limit is None:
        limit = host.OTA_HISTORY_LIMIT
    cur_t = vtuple(current_ver or host.APP_VERSION)
    latest = str((manifest or {}).get("version") or "").strip()
    latest_date = str((manifest or {}).get("date") or "").strip()
    latest_notes = normalize_ota_notes((manifest or {}).get("notes"))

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
                "notes": normalize_ota_notes(item.get("notes")),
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
        latest_t = vtuple(latest) if latest else None
        for item in host._LOCAL_OTA_HISTORY:
            ver = item["version"]
            if ver in by_ver:
                continue
            if latest_t is not None and vtuple(ver) > latest_t:
                continue
            if latest_t is None and vtuple(ver) > cur_t:
                continue
            by_ver[ver] = {
                "version": ver,
                "date": item["date"],
                "notes": list(item["notes"]),
            }

    ordered = sorted(by_ver.values(), key=lambda x: vtuple(x["version"]), reverse=True)
    newer_cnt = sum(1 for x in ordered if vtuple(x["version"]) > cur_t)
    cap = min(max(limit, newer_cnt + 1), 12)
    out = []
    for item in ordered[:cap]:
        vt = vtuple(item["version"])
        out.append({
            "version": item["version"],
            "date": item["date"],
            "notes": item["notes"],
            "is_new": vt > cur_t,
            "is_current": vt == cur_t,
        })
    return out


def ota_check(host, force=False):
    cur = host.APP_VERSION
    out = {"ok": True, "current": cur, "latest": "", "date": "", "notes": [], "history": [],
           "has_update": False, "source": "", "error": "",
           "rollback_ready": os.path.isfile(host.OTA_BACKUP),
           "auto": host.load_settings().get("auto_update", True),
           "auto_checked": host.AUTO_UPD["last_check"], "auto_msg": host.AUTO_UPD["last_result"]}
    try:
        j = host.ota_latest(force)
    except Exception as ex:
        out["error"] = str(ex)
        out["history"] = host._build_ota_history({}, cur)
        return out
    latest = str(j.get("version"))
    notes = normalize_ota_notes(j.get("notes"))
    out.update({"latest": latest, "date": j.get("date") or "", "notes": notes,
                "history": host._build_ota_history(j, cur),
                "has_update": vtuple(latest) > vtuple(cur),
                "source": urllib.parse.urlsplit(j["_base"]).netloc})
    return out


def self_paths(host):
    """需要一起覆盖的程序文件 (只认正式安装位置; 临时副本只改它自己)"""
    here = os.path.realpath(host.__file__)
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


def write_each(paths, data):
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
        os.replace(tmp, p)
        try:
            storage_allocation.sync_directory(d)
        except OSError:
            pass


def ota_sha256_ok(data, expected_hex):
    if not expected_hex:
        return True
    exp = str(expected_hex).strip().lower()
    if len(exp) != 64 or any(c not in "0123456789abcdef" for c in exp):
        return False
    return hmac.compare_digest(hashlib.sha256(data).hexdigest().lower(), exp)


def ota_usign_pubkey(host):
    try:
        if host.OTA_USIGN_PUBKEY_FILE and os.path.isfile(host.OTA_USIGN_PUBKEY_FILE):
            txt = open(host.OTA_USIGN_PUBKEY_FILE, encoding="utf-8").read()
            if txt.strip():
                return txt
    except OSError:
        pass
    return host.OTA_USIGN_PUBKEY


_RUN_PAYLOAD_MARKER = b"__TSF_PAYLOAD_BELOW__"
_RUN_MAX_FILES = 200
_RUN_MAX_UNCOMPRESSED = 16 << 20
_PUBLIC_RAW_HOSTS = frozenset((
    "raw.githubusercontent.com",
    "cdn.jsdelivr.net",
    "gcore.jsdelivr.net",
    "fastly.jsdelivr.net",
    "ghfast.top",
    "ghproxy.net",
    "gh-proxy.org",
    "gh-proxy.com",
    "api.github.com",
))


def ota_extract_run_archive(run_bytes):
    """Safely parse a SentryPod .run (or raw .tar.gz) in memory WITHOUT executing its shell header.

    Returns dict[repo_rel_path -> bytes]. Rejects corrupted payloads, symlinks, path traversal,
    and oversized decompression bombs.
    """
    if not isinstance(run_bytes, (bytes, bytearray)) or len(run_bytes) < 128:
        raise ValueError("升级包内容为空或格式无效")
    raw = bytes(run_bytes)
    if raw[:2] == b"\x1f\x8b":
        payload = raw
    else:
        head_scan = raw[:32768]
        idx = head_scan.find(_RUN_PAYLOAD_MARKER)
        if idx < 0:
            raise ValueError("不是有效的 SentryPod .run 安装包（缺少归档标记）")
        nl = raw.find(b"\n", idx)
        if nl < 0 or nl + 1 >= len(raw):
            raise ValueError("安装包载荷截断，请重新下载")
        header = raw[:nl + 1]
        payload = raw[nl + 1:]
        m_sha = re.search(rb'PAYLOAD_SHA256="([0-9a-fA-F]{64})"', header)
        if m_sha:
            exp_psha = m_sha.group(1).decode("ascii").lower()
            if hashlib.sha256(payload).hexdigest().lower() != exp_psha:
                raise ValueError("安装包载荷 SHA-256 校验失败，文件可能已损坏")
    if len(payload) < 64 or payload[:2] != b"\x1f\x8b":
        raise ValueError("安装包内嵌载荷不是有效的 gzip 归档")

    files = {}
    total_bytes = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tf:
            members = tf.getmembers()
            if len(members) > _RUN_MAX_FILES:
                raise ValueError("升级包文件数超出安全上限")
            for m in members:
                if not m.isfile():
                    continue
                name = (m.name or "").replace("\\", "/").strip()
                while name.startswith("./"):
                    name = name[2:]
                name = name.lstrip("/")
                parts = [p for p in name.split("/") if p]
                if not parts or any(p in (".", "..") for p in parts):
                    raise ValueError("升级包包含非法路径: %s" % m.name)
                rel = "/".join(parts)
                if m.size < 0 or m.size > (8 << 20):
                    raise ValueError("升级包单个文件超出大小上限: %s" % rel)
                total_bytes += m.size
                if total_bytes > _RUN_MAX_UNCOMPRESSED:
                    raise ValueError("升级包解压体积超出安全上限")
                fp = tf.extractfile(m)
                if fp is None:
                    continue
                data = fp.read(m.size + 1)
                if len(data) != m.size:
                    raise ValueError("升级包文件读取长度异常: %s" % rel)
                files[rel] = data
    except ValueError:
        raise
    except Exception as ex:
        raise ValueError("解压升级包失败: %s" % ex) from ex
    if not files:
        raise ValueError("升级包内没有可安装文件")
    return files


def ota_verify_manifest_sig_bytes(host, raw_manifest, sig_data, require_sig=True):
    """Verify raw version.json bytes against version.json.sig via OpenWrt usign (Ed25519)."""
    if not isinstance(raw_manifest, (bytes, bytearray)) or not raw_manifest:
        if require_sig:
            raise RuntimeError("更新清单缺少原始字节，无法校验数字签名")
        return False
    usign_bin = shutil.which("usign")
    if not usign_bin:
        if require_sig:
            raise RuntimeError("设备缺少 usign 工具，无法校验更新清单签名")
        return False
    if not isinstance(sig_data, (bytes, bytearray)) or len(sig_data) < 40 or b"untrusted comment:" not in sig_data:
        if require_sig:
            raise RuntimeError("未获取到有效的更新清单签名 (version.json.sig)，已拒绝升级")
        return False
    pubkey = host._ota_usign_pubkey()
    if not pubkey or not pubkey.strip():
        if require_sig:
            raise RuntimeError("缺少 OTA 验签公钥，已拒绝升级")
        return False
    with tempfile.TemporaryDirectory(prefix="tsf-usign-") as td:
        msg_p = os.path.join(td, "version.json")
        sig_p = os.path.join(td, "version.json.sig")
        pub_p = os.path.join(td, "ota.pub")
        with open(msg_p, "wb") as f:
            f.write(raw_manifest)
        with open(sig_p, "wb") as f:
            f.write(sig_data)
        with open(pub_p, "w", encoding="utf-8", newline="\n") as f:
            f.write(pubkey.rstrip("\r\n") + "\n")
        r = subprocess.run([usign_bin, "-V", "-q", "-p", pub_p, "-m", msg_p, "-x", sig_p],
                           capture_output=True, timeout=10)
        if r.returncode != 0:
            raise RuntimeError("更新清单数字签名校验失败，已拒绝安装")
    return True


def ota_verify_manifest_sig(host, manifest, base):
    """Verify version.json.sig via OpenWrt usign (Ed25519) when present or required."""
    require_sig = (os.environ.get("TSF_OTA_REQUIRE_SIG") == "1") or bool((manifest or {}).get("signed"))
    raw = (manifest or {}).get("_raw")
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        if require_sig:
            raise RuntimeError("更新清单缺少原始字节，无法校验数字签名")
        return False
    if not shutil.which("usign"):
        if require_sig:
            raise RuntimeError("设备缺少 usign 工具，无法校验更新清单签名")
        return False
    sig_data = None
    try:
        sig_data, _ = host._ota_fetch_rel(
            "version.json.sig", base, timeout=8, limit=4096,
            validate=lambda d: len(d) >= 40 and b"untrusted comment:" in d,
        )
    except Exception:
        if require_sig:
            raise RuntimeError("未获取到更新清单签名 (version.json.sig)，已拒绝升级")
        return False
    return ota_verify_manifest_sig_bytes(host, raw, sig_data, require_sig=require_sig)


def ota_release_run_urls(host, version, manifest=None):
    """Build ordered candidate URLs for single-file sentrypod-<version>.run download.

    Priority:
      1. Explicit TSF_OTA_RUN_URLS env var (custom domestic CDN / COS / OSS)
      2. Signed manifest['run_urls'] (https:// only, protected by Ed25519 version.json.sig)
      3. Custom non-GitHub bases in host.OTA_SOURCES (<base>/sentrypod-<version>.run)
      4. Accelerated GitHub Releases mirrors + direct GitHub Releases URL
    """
    ver = str(version or "").strip().lstrip("v")
    if not ver:
        return []
    fname = "sentrypod-%s.run" % ver
    urls = []

    def _add(u):
        s = str(u or "").strip()
        if not s or not s.startswith(("https://", "http://")):
            return
        if s not in urls:
            urls.append(s)

    raw_env = os.environ.get("TSF_OTA_RUN_URLS", "")
    for item in raw_env.split(","):
        it = item.strip()
        if not it:
            continue
        if "{version}" in it:
            _add(it.replace("{version}", ver))
        elif it.endswith(".run"):
            _add(it)
        else:
            _add(it.rstrip("/") + "/" + fname)

    if isinstance((manifest or {}).get("run_urls"), list):
        for item in manifest["run_urls"]:
            s = str(item or "").strip()
            if s.startswith("https://"):
                _add(s.replace("{version}", ver))

    for base in (getattr(host, "OTA_SOURCES", ()) or ()):
        b = str(base or "").strip().rstrip("/")
        if not b:
            continue
        netloc = urllib.parse.urlsplit(b).netloc.lower()
        if netloc and netloc not in _PUBLIC_RAW_HOSTS:
            _add(b + "/" + fname)

    repo = getattr(host, "OTA_REPO", "fxzma/SentryPod")
    gh_rel = "https://github.com/%s/releases/download/v%s/%s" % (repo, ver, fname)
    for prefix in (
        "https://ghfast.top/",
        "https://ghproxy.net/",
        "https://gh-proxy.org/",
        "https://gh-proxy.com/",
        "",
    ):
        _add(prefix + gh_rel)
    return urls


def ota_race_urls(host, urls, timeout=35, limit=16 << 20, validate=None):
    """Concurrently race explicit full URLs and return (data, matched_url) for first valid response."""
    order = [u for u in (urls or ()) if u]
    if not order:
        return None
    lock = threading.Lock()
    winner = [None]
    done = [0]

    def _worker(u):
        try:
            data = host._http_get(u, timeout=timeout, limit=limit)
            if data and (validate is None or validate(data)):
                with lock:
                    if winner[0] is None:
                        winner[0] = (data, u)
        except Exception:
            pass
        finally:
            with lock:
                done[0] += 1

    for u in order:
        threading.Thread(target=_worker, args=(u,), daemon=True).start()
    deadline = time.time() + timeout + 1.0
    while time.time() < deadline:
        with lock:
            if winner[0] is not None or done[0] >= len(order):
                return winner[0]
        time.sleep(0.05)
    with lock:
        return winner[0]


def ota_fetch_run_bundle(host, latest, manifest):
    """Try downloading & verifying the single-file sentrypod-<latest>.run release bundle.

    Returns (archive_files_dict, matched_url) or None when unavailable (caller falls back per-file).
    """
    urls = ota_release_run_urls(host, latest, manifest=manifest)
    if not urls:
        return None
    sha_map = (manifest or {}).get("files_sha256") if isinstance((manifest or {}).get("files_sha256"), dict) else {}
    viewer_sha = sha_map.get("sentry-viewer.py")
    run_sha = str((manifest or {}).get("run_sha256") or "").strip().lower()
    extracted_holder = [None]
    lock = threading.Lock()

    def _validate_run(data):
        if len(data) < 100000:
            return False
        if run_sha and not ota_sha256_ok(data, run_sha):
            return False
        try:
            files = ota_extract_run_archive(data)
        except Exception:
            return False
        vdata = files.get("sentry-viewer.py")
        if not vdata or len(vdata) < 50000:
            return False
        if b"APP_VERSION" not in vdata or b"--ota-check" not in vdata or b"/api/events" not in vdata:
            return False
        if viewer_sha and not ota_sha256_ok(vdata, viewer_sha):
            return False
        m = re.search(rb'APP_VERSION\s*=\s*"([^"]+)"', vdata)
        if not m or m.group(1).decode("utf-8", "replace") != str(latest):
            return False
        with lock:
            if extracted_holder[0] is None:
                extracted_holder[0] = files
        return True

    hit = ota_race_urls(host, urls, timeout=30, limit=16 << 20, validate=_validate_run)
    if not hit:
        return None
    raw_run, matched_url = hit
    files = extracted_holder[0]
    if files is None:
        try:
            files = ota_extract_run_archive(raw_run)
        except Exception:
            return None
    return files, matched_url


def ota_resolve_manifest_dest(rel):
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


def ota_vpu_platform_eligible(host, android_root=None):
    """仅 F50 厂商 5.4.254 内核且具备 Android Bionic chroot 的设备需要同步 VPU 运行时二进制。"""
    if os.environ.get("TSF_OTA_FORCE_VPU") == "1":
        return True
    if os.name != "posix" or host.vpu_codec is None:
        return False
    try:
        kver = os.uname().release
    except (AttributeError, OSError):
        return False
    if kver != host.vpu_codec.EXPECTED_KERNEL:
        return False
    aroot = android_root or host.vpu_codec.ANDROID_ROOT
    return (
        os.path.lexists(os.path.join(aroot, "system/bin/linker64"))
        or os.path.isfile(os.path.join(aroot, "apex/com.android.runtime/bin/linker64"))
    )


def ota_vpu_files_missing(host, tsf_dir=None):
    d = tsf_dir or os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isfile(os.path.join(d, "vpu-load.sh")):
        return True
    for _rel, dest_rel, minsz, _is_exec in host.OTA_VPU_FILES:
        p = os.path.join(d, dest_rel)
        try:
            if os.path.getsize(p) < minsz:
                return True
        except OSError:
            return True
    return False


def ota_sync_vpu_runtime(host, base=None, sync_loader=False, force_reload=False, only_missing=False, load_vpu=True):
    """同步 F50 硬件 VPU / BBR 运行时产物 (vpu-runtime/{ko,bin,lib}) 并按需加载驱动与网络模块。"""
    if not host._ota_vpu_platform_eligible():
        return [], 0
    d = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isdir(d):
        return [], len(host.OTA_VPU_FILES)
    if not host._OTA_VPU_SYNC_LOCK.acquire(blocking=False):
        return [], 0
    updated, failed = [], 0
    ko_updated = False
    cur_base = base
    try:
        if sync_loader:
            ld_dest = os.path.join(d, "vpu-load.sh")
            if not os.path.isfile(ld_dest) or os.path.getsize(ld_dest) < 200:
                try:
                    data, cur_base = host._ota_fetch_rel(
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

        for rel, dest_rel, minsz, is_exec in host.OTA_VPU_FILES:
            dest = os.path.join(d, dest_rel)
            if only_missing and os.path.isfile(dest):
                try:
                    if os.path.getsize(dest) >= minsz:
                        continue
                except OSError:
                    pass
            try:
                data, cur_base = host._ota_fetch_rel(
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

        if load_vpu and ko_updated and os.name == "posix" and os.path.isfile("/proc/modules"):
            try:
                mods = open("/proc/modules", encoding="ascii", errors="ignore").read()
                if any(line.startswith("vpu ") for line in mods.splitlines()):
                    subprocess.run(["rmmod", "vpu"], capture_output=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                pass

        if load_vpu and host.vpu_codec is not None and (updated or force_reload or not host.vpu_codec.probe_vpu_status(auto_load=False)["hw_available"]):
            try:
                host.vpu_codec.ensure_vpu_ready(force=True)
            except Exception as ex:
                print("ota vpu ensure_vpu_ready skip: %s" % ex)
        if updated and hasattr(host, "_apply_network_tuning"):
            try:
                host._apply_network_tuning()
            except Exception:
                pass
    finally:
        host._OTA_VPU_SYNC_LOCK.release()
    return updated, failed


def ota_sidecars(host, base):
    """主程序升级后顺带更新配套脚本; 返回 (已更新列表, 跳过/失败数)。"""
    d = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isdir(d):
        return [], len(host.OTA_SIDECARS)
    updated, failed = [], 0
    for rel, name, sig, minsz in host.OTA_SIDECARS:
        dest = os.path.join(d, name)
        if not os.path.isfile(dest) and name not in host.OTA_SIDECAR_ALLOW_CREATE:
            failed += 1
            continue
        limit = (2 << 20) if name.startswith("static/") else (512 << 10)
        try:
            data = host._http_get("%s/%s?ts=%d" % (base, rel, int(time.time())),
                                  timeout=8, limit=limit)
            if len(data) < minsz or sig not in data:
                raise ValueError("内容校验未通过")
            if os.path.isfile(dest):
                with open(dest, "rb") as f:
                    if f.read() == data:
                        continue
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
                    host.hls_js_representations.cache_clear()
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
    try:
        vpu_upd, vpu_fail = host._ota_sync_vpu_runtime(base=base, force_reload=("vpu-load.sh" in updated))
        updated.extend(vpu_upd)
        failed += vpu_fail
    except Exception as ex:
        print("ota vpu runtime sync error:", ex)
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


def ota_hls_js_present(host, check_script_dir=True):
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    candidates = [os.path.join(tsf_dir, "static", "hls.light.min.js")]
    if check_script_dir:
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(host.__file__)), "static", "hls.light.min.js"))
    for p in candidates:
        try:
            if os.path.isfile(p) and os.path.getsize(p) >= 100000:
                return True
        except OSError:
            pass
    return False


def ota_ensure_hls_js(host, base=None, check_script_dir=True):
    if host._ota_hls_js_present(check_script_dir=check_script_dir):
        return False
    tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
    if not os.path.isdir(tsf_dir):
        return False
    dest = os.path.join(tsf_dir, "static", "hls.light.min.js")
    tmp = dest + ".ota-tmp"
    try:
        if base:
            data = host._http_get("%s/static/hls.light.min.js?ts=%d" % (base, int(time.time())),
                                  timeout=20, limit=512 << 10)
            if len(data) < 100000 or b"Hls" not in data:
                raise ValueError("内容校验未通过")
        else:
            data, _ = host._race_get(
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
            host._hls_js_representations_cached.cache_clear()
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


def ota_restart():
    """优先交给 procd 的 init 脚本重启 (找不到就原地 exec)"""
    cands = []
    for p in ("/etc/init.d/tesla-viewer", "/etc/init.d/sentry-viewer"):
        if os.path.isfile(p):
            try:
                txt = open(p, encoding="utf-8", errors="ignore").read()
                score = (2 if "procd_set_param" in txt else 0) + (1 if "sentry-viewer.py" in txt else 0)
            except OSError:
                score = 0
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


def _ota_collect_component_specs(host, manifest=None):
    """Build normalized (sha_map, sidecar_specs, vpu_specs) from host defaults + signed manifest."""
    sha_map = {}
    if isinstance((manifest or {}).get("files_sha256"), dict):
        for k, v in manifest["files_sha256"].items():
            if isinstance(k, str) and isinstance(v, str) and len(v.strip()) == 64:
                sha_map[k.strip().lstrip("/")] = v.strip().lower()

    sidecar_specs = list(host.OTA_SIDECARS)
    vpu_specs = list(host.OTA_VPU_FILES)
    known_rels = {rel for rel, _n, _s, _m in sidecar_specs}
    known_vpu_rels = {rel for rel, _d, _m, _e in vpu_specs}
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
        dest_rel = ota_resolve_manifest_dest(r)
        if not dest_rel:
            continue
        if dest_rel.startswith("vpu/"):
            if r in sha_map:
                vpu_specs.append((r, dest_rel, 4096, dest_rel.startswith("vpu/bin/")))
                known_vpu_rels.add(r)
            continue
        sig = b"#!/bin/sh" if dest_rel.endswith(".sh") else b""
        sidecar_specs.append((r, dest_rel, sig, 64))
        known_rels.add(r)
    return sha_map, sidecar_specs, vpu_specs


def ota_stage_components_from_archive(host, archive_files, tsf_dir, stage_dir, manifest=None):
    """Stage and strictly verify all changed sidecars and eligible VPU binaries from an in-memory .run archive."""
    sha_map, sidecar_specs, vpu_specs = _ota_collect_component_specs(host, manifest=manifest)
    staged = []
    skipped = 0
    core_static = (
        "static/index.html", "static/app.css", "static/app.js",
        "static/i18n.json", "static/brand-logo.png", "static/apple-touch-icon.png",
    )
    for rel, name, sig, minsz in sidecar_specs:
        dest = os.path.join(tsf_dir, name)
        allow_create = (name in host.OTA_SIDECAR_ALLOW_CREATE) or (rel in sha_map)
        if not os.path.isfile(dest) and not allow_create:
            skipped += 1
            continue
        expected_sha = sha_map.get(rel)
        if expected_sha and os.path.isfile(dest):
            try:
                with open(dest, "rb") as f:
                    if ota_sha256_ok(f.read(), expected_sha):
                        continue
            except OSError:
                pass
        data = archive_files.get(rel)
        ok_data = (
            isinstance(data, (bytes, bytearray))
            and len(data) >= minsz
            and (not sig or sig in data)
            and ota_sha256_ok(data, expected_sha)
        )
        if not ok_data:
            if expected_sha and (name.endswith(".py") or name in core_static):
                raise RuntimeError("升级包中核心组件 %s 缺失或 SHA-256 校验失败" % name)
            skipped += 1
            continue
        if os.path.isfile(dest):
            try:
                with open(dest, "rb") as f:
                    if f.read() == data:
                        continue
            except OSError:
                pass
        sp = os.path.join(stage_dir, name)
        os.makedirs(os.path.dirname(sp), exist_ok=True)
        with open(sp, "wb") as f:
            f.write(data)
        mode = 0o755 if name.endswith(".sh") else 0o644
        staged.append((name, sp, mode, False, expected_sha))

    if host._ota_vpu_platform_eligible():
        for rel, dest_rel, minsz, is_exec in vpu_specs:
            dest = os.path.join(tsf_dir, dest_rel)
            expected_sha = sha_map.get(rel)
            if expected_sha and os.path.isfile(dest):
                try:
                    with open(dest, "rb") as f:
                        if ota_sha256_ok(f.read(), expected_sha):
                            continue
                except OSError:
                    pass
            data = archive_files.get(rel)
            ok_vpu = (
                isinstance(data, (bytes, bytearray))
                and len(data) >= minsz
                and data[:4] == b"\x7fELF"
                and ota_sha256_ok(data, expected_sha)
            )
            if not ok_vpu:
                if expected_sha:
                    raise RuntimeError("升级包中硬件加速组件 %s 缺失或 SHA-256 校验失败" % dest_rel)
                skipped += 1
                continue
            if os.path.isfile(dest):
                try:
                    with open(dest, "rb") as f:
                        if f.read() == data:
                            continue
                except OSError:
                    pass
            sp = os.path.join(stage_dir, dest_rel)
            os.makedirs(os.path.dirname(sp), exist_ok=True)
            with open(sp, "wb") as f:
                f.write(data)
            staged.append((dest_rel, sp, 0o755 if is_exec else 0o644, True, expected_sha))
    return staged, skipped


def ota_stage_components(host, base, tsf_dir, stage_dir, manifest=None):
    """Download and verify all changed sidecars and eligible VPU binaries into stage_dir BEFORE modifying live files."""
    sha_map, sidecar_specs, vpu_specs = _ota_collect_component_specs(host, manifest=manifest)

    staged = []
    skipped = 0
    cur_base = base
    core_static = (
        "static/index.html", "static/app.css", "static/app.js",
        "static/i18n.json", "static/brand-logo.png", "static/apple-touch-icon.png",
    )
    for rel, name, sig, minsz in sidecar_specs:
        dest = os.path.join(tsf_dir, name)
        allow_create = (name in host.OTA_SIDECAR_ALLOW_CREATE) or (rel in sha_map)
        if not os.path.isfile(dest) and not allow_create:
            skipped += 1
            continue
        expected_sha = sha_map.get(rel)
        if expected_sha and os.path.isfile(dest):
            try:
                with open(dest, "rb") as f:
                    if ota_sha256_ok(f.read(), expected_sha):
                        continue
            except OSError:
                pass
        limit = (2 << 20) if name.startswith("static/") else (1 << 20)
        try:
            data, cur_base = host._ota_fetch_rel(
                rel, cur_base, timeout=12, limit=limit,
                validate=lambda b, m=minsz, s=sig, h=expected_sha: (
                    len(b) >= m and (not s or s in b) and ota_sha256_ok(b, h)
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
            if expected_sha and (name.endswith(".py") or name in core_static):
                raise RuntimeError("核心组件 %s 下载或校验失败: %s" % (name, ex))
            skipped += 1
            print("ota sidecar skip %s: %s" % (name, ex))

    if host._ota_vpu_platform_eligible():
        for rel, dest_rel, minsz, is_exec in vpu_specs:
            dest = os.path.join(tsf_dir, dest_rel)
            expected_sha = sha_map.get(rel)
            if expected_sha and os.path.isfile(dest):
                try:
                    with open(dest, "rb") as f:
                        if ota_sha256_ok(f.read(), expected_sha):
                            continue
                except OSError:
                    pass
            try:
                data, cur_base = host._ota_fetch_rel(
                    rel, cur_base, timeout=20, limit=2 << 20,
                    validate=lambda b, m=minsz, h=expected_sha: (
                        len(b) >= m and b[:4] == b"\x7fELF" and ota_sha256_ok(b, h)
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


def ota_backup_bundle(host, tsf_dir, staged_items):
    """Save pre-upgrade copies of all staged sidecars/VPU files so ota_rollback() can restore a consistent set."""
    bundle_dir = host.OTA_BACKUP_BUNDLE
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


def ota_restore_bundle(host, tsf_dir):
    """Restore backed-up sidecars/VPU files from OTA_BACKUP_BUNDLE during ota_rollback()."""
    meta_path = os.path.join(host.OTA_BACKUP_BUNDLE, "bundle.json")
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
            src = os.path.join(host.OTA_BACKUP_BUNDLE, "files", rel)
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


def _ota_finalize_staged_install(host, latest, data, staged_items, skipped, stage_dir, tsf_dir,
                                 sig_verified, has_sha_map, source_label="online"):
    """Shared py_compile, --ota-check, backup, atomic swap, service reload, and restart tail."""
    tmp = os.path.join(stage_dir, "sentry-viewer.py")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        r = subprocess.run([sys.executable or "python3", "-m", "py_compile", tmp],
                           capture_output=True, timeout=90)
        if r.returncode != 0:
            return False, "语法校验失败: " + r.stderr.decode("utf-8", "replace")[-160:]
        chk_env = dict(os.environ)
        here_dir = os.path.dirname(os.path.realpath(host.__file__))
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

    here = os.path.realpath(host.__file__)
    try:
        os.makedirs(os.path.dirname(host.OTA_BACKUP) or ".", exist_ok=True)
        shutil.copy2(here, host.OTA_BACKUP)
        if os.path.isdir(tsf_dir) and staged_items:
            host._ota_backup_bundle(tsf_dir, staged_items)
    except Exception as ex:
        return False, "备份旧版本失败: %s" % ex

    prev = host.APP_VERSION
    upd = []
    ko_updated = False
    vpu_updated = False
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
                    host.hls_js_representations.cache_clear()
                except Exception:
                    pass
            elif dest_rel.startswith("static/"):
                host._refresh_web_asset_caches()
            if dest_rel == "vpu/ko/vpu.ko":
                ko_updated = True
            if is_vpu:
                vpu_updated = True
        host._write_each(host._self_paths(), data)
    except Exception as ex:
        return False, "写入失败: %s" % ex

    if ko_updated and os.name == "posix" and os.path.isfile("/proc/modules"):
        try:
            with open("/proc/modules", encoding="ascii", errors="ignore") as f:
                mods = f.read()
            if any(line.startswith("vpu ") for line in mods.splitlines()):
                subprocess.run(["rmmod", "vpu"], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
    if host.vpu_codec is not None and (vpu_updated or "vpu-load.sh" in upd):
        try:
            host.vpu_codec.ensure_vpu_ready(force=True)
        except Exception as ex:
            print("ota vpu ensure_vpu_ready skip: %s" % ex)
        if hasattr(host, "_apply_network_tuning"):
            try:
                host._apply_network_tuning()
            except Exception:
                pass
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
        with open(host.OTA_STATE, "w", encoding="utf-8") as f:
            json.dump({"applied": latest, "prev": prev, "at": int(time.time()),
                       "signed": bool(sig_verified), "sha256": bool(has_sha_map),
                       "source": source_label}, f)
    except OSError:
        pass
    if source_label == "offline-run":
        verb = "已通过离线安装包重装/修复" if vtuple(latest) == vtuple(prev) else "已通过离线安装包升级到"
        msg = "%s %s, 服务正在重启…" % (verb, latest)
    elif source_label == "online-run":
        msg = "已通过整包升级到 %s, 服务正在重启…" % latest
    else:
        msg = "已升级到 %s, 服务正在重启…" % latest
    if upd:
        vpu_n = sum(1 for x in upd if x.startswith("vpu/"))
        shown = [x for x in upd if not x.startswith("vpu/")]
        if vpu_n:
            shown.append("vpu-runtime(%d项)" % vpu_n)
        msg += " 配套组件已更新: " + ", ".join(shown)
    if skipped:
        msg += " (%d 项源不可用, 保持原文件)" % skipped
    host.diag_log("INFO", "ota", "apply_done", target=latest, prev=prev, updated=len(upd), skipped=skipped, src=source_label)
    threading.Timer(1.2, host._ota_restart).start()
    return True, msg


def ota_apply(host):
    """下载、校验、暂存并原子安装最新版（优先单文件 .run 整包，不可用时无缝回退逐文件拉取）。"""
    if not host._OTA_APPLY_LOCK.acquire(blocking=False):
        return False, "已有升级任务正在进行，请稍候"
    host.diag_incr("ota_apply")
    host.diag_log("INFO", "ota", "apply_start", current=host.APP_VERSION)
    stage_dir = None
    try:
        try:
            j = host.ota_latest(True)
        except Exception as ex:
            host.diag_incr("ota_fail")
            host.diag_log("ERROR", "ota", "apply_fail", str(ex), stage="manifest")
            return False, "检查更新失败: %s" % ex
        latest = str(j.get("version"))
        if not vtuple(latest) > vtuple(host.APP_VERSION):
            return False, "当前已是最新版本 (%s)" % host.APP_VERSION
        try:
            sig_verified = host._ota_verify_manifest_sig(j, j.get("_base"))
        except Exception as ex:
            host.diag_incr("ota_fail")
            host.diag_log("ERROR", "ota", "apply_fail", str(ex), stage="verify_sig", target=latest)
            return False, str(ex)
        sha_map = j.get("files_sha256") if isinstance(j.get("files_sha256"), dict) else {}
        viewer_sha = sha_map.get("sentry-viewer.py")

        tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
        stage_parent = tsf_dir if os.path.isdir(tsf_dir) else tempfile.gettempdir()
        stage_dir = tempfile.mkdtemp(prefix=".ota-stage.", dir=stage_parent)

        # Fast path: fetch single-file sentrypod-<latest>.run (~1 MB) so 40+ file fetches collapse into 1.
        run_hit = None
        if hasattr(host, "_ota_fetch_run_bundle"):
            try:
                run_hit = host._ota_fetch_run_bundle(latest, j)
            except Exception:
                run_hit = None

        if run_hit is not None:
            archive_files, matched_url = run_hit
            data = archive_files["sentry-viewer.py"]
            staged_items, skipped = [], 0
            if os.path.isdir(tsf_dir):
                try:
                    staged_items, skipped = ota_stage_components_from_archive(
                        host, archive_files, tsf_dir, stage_dir, manifest=j,
                    )
                except Exception as ex:
                    host.diag_log("WARN", "ota", "run_bundle_stage_fallback", str(ex), url=matched_url)
                    shutil.rmtree(stage_dir, ignore_errors=True)
                    stage_dir = tempfile.mkdtemp(prefix=".ota-stage.", dir=stage_parent)
                    run_hit = None
            if run_hit is not None:
                return _ota_finalize_staged_install(
                    host, latest, data, staged_items, skipped, stage_dir, tsf_dir,
                    sig_verified, bool(sha_map), source_label="online-run",
                )

        # Fallback path: per-file download (pin jsdelivr @main -> @v<latest> when possible to avoid stale CDN cache).
        try:
            data, base = host._race_get(
                "/sentry-viewer.py?ts=%d" % int(time.time()), timeout=60, limit=8 << 20,
                validate=lambda d: len(d) > 50000 and b"APP_VERSION" in d and ota_sha256_ok(d, viewer_sha),
            )
        except Exception as ex:
            return False, "下载失败: %s" % ex
        if len(data) < 50000:
            return False, "下载不完整 (%d 字节)" % len(data)
        if b"APP_VERSION" not in data or b"--ota-check" not in data or b"/api/events" not in data:
            return False, "文件校验失败: 不是有效的查看器程序"
        if viewer_sha and not ota_sha256_ok(data, viewer_sha):
            return False, "主程序 SHA-256 校验失败，已拒绝安装"
        m = re.search(rb'APP_VERSION\s*=\s*"([^"]+)"', data)
        if not m or m.group(1).decode() != latest:
            return False, "版本校验失败 (文件 %s / 清单 %s)" % (m.group(1).decode() if m else "?", latest)

        if isinstance(base, str) and "jsdelivr.net/" in base and base.endswith("@main"):
            base = base[:-5] + "@v" + latest

        staged_items, skipped = [], 0
        if os.path.isdir(tsf_dir):
            try:
                staged_items, skipped = host._ota_stage_components(base, tsf_dir, stage_dir, manifest=j)
            except Exception as ex:
                return False, str(ex)

        return _ota_finalize_staged_install(
            host, latest, data, staged_items, skipped, stage_dir, tsf_dir,
            sig_verified, bool(sha_map), source_label="online",
        )
    finally:
        if stage_dir:
            shutil.rmtree(stage_dir, ignore_errors=True)
        host._OTA_APPLY_LOCK.release()


def ota_apply_run_bytes(host, run_bytes, filename=""):
    """Verify & atomically apply an offline uploaded official .run installer WITHOUT executing its shell header."""
    if not host._OTA_APPLY_LOCK.acquire(blocking=False):
        return False, "已有升级任务正在进行，请稍候"
    host.diag_incr("ota_apply")
    host.diag_log("INFO", "ota", "offline_apply_start", current=host.APP_VERSION, file=os.path.basename(str(filename or "")))
    stage_dir = None
    try:
        try:
            archive_files = ota_extract_run_archive(run_bytes)
        except Exception as ex:
            host.diag_incr("ota_fail")
            host.diag_log("ERROR", "ota", "offline_apply_fail", str(ex), stage="extract")
            return False, str(ex)

        raw_manifest = archive_files.get("version.json")
        sig_data = archive_files.get("version.json.sig")
        if not raw_manifest or not sig_data:
            host.diag_incr("ota_fail")
            return False, "离线安装包缺少官方签名清单 (version.json / version.json.sig)，请使用官方发布的 .run 安装包"

        try:
            sig_verified = ota_verify_manifest_sig_bytes(host, raw_manifest, sig_data, require_sig=True)
        except Exception as ex:
            host.diag_incr("ota_fail")
            host.diag_log("ERROR", "ota", "offline_apply_fail", str(ex), stage="verify_sig")
            return False, str(ex)

        try:
            manifest = json.loads(raw_manifest.decode("utf-8", "replace"))
            if not isinstance(manifest, dict):
                raise ValueError("invalid manifest json")
        except Exception:
            host.diag_incr("ota_fail")
            return False, "离线安装包内的版本清单格式无效"

        latest = str(manifest.get("version") or "").strip()
        if not latest:
            host.diag_incr("ota_fail")
            return False, "离线安装包缺少版本号"
        if vtuple(latest) < vtuple(host.APP_VERSION):
            return False, "离线安装包版本 (v%s) 低于当前版本 (v%s)，已拒绝降级；如需退回上一版请使用「回滚」" % (
                latest, host.APP_VERSION,
            )

        sha_map = manifest.get("files_sha256") if isinstance(manifest.get("files_sha256"), dict) else {}
        viewer_sha = sha_map.get("sentry-viewer.py")
        if not sha_map or not viewer_sha:
            host.diag_incr("ota_fail")
            return False, "离线安装包清单缺少完整性校验哈希 (files_sha256)，已拒绝安装"

        data = archive_files.get("sentry-viewer.py")
        if not data or len(data) < 50000:
            host.diag_incr("ota_fail")
            return False, "离线安装包缺少有效的主程序 (sentry-viewer.py)"
        if b"APP_VERSION" not in data or b"--ota-check" not in data or b"/api/events" not in data:
            host.diag_incr("ota_fail")
            return False, "文件校验失败: 不是有效的查看器程序"
        if not ota_sha256_ok(data, viewer_sha):
            host.diag_incr("ota_fail")
            return False, "主程序 SHA-256 校验失败，已拒绝安装"
        m = re.search(rb'APP_VERSION\s*=\s*"([^"]+)"', data)
        if not m or m.group(1).decode("utf-8", "replace") != latest:
            host.diag_incr("ota_fail")
            return False, "版本校验失败 (文件 %s / 清单 %s)" % (m.group(1).decode("utf-8", "replace") if m else "?", latest)

        tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
        stage_parent = tsf_dir if os.path.isdir(tsf_dir) else tempfile.gettempdir()
        stage_dir = tempfile.mkdtemp(prefix=".ota-stage.", dir=stage_parent)

        staged_items, skipped = [], 0
        if os.path.isdir(tsf_dir):
            try:
                staged_items, skipped = ota_stage_components_from_archive(
                    host, archive_files, tsf_dir, stage_dir, manifest=manifest,
                )
            except Exception as ex:
                host.diag_incr("ota_fail")
                return False, str(ex)

        return _ota_finalize_staged_install(
            host, latest, data, staged_items, skipped, stage_dir, tsf_dir,
            sig_verified, True, source_label="offline-run",
        )
    finally:
        if stage_dir:
            shutil.rmtree(stage_dir, ignore_errors=True)
        host._OTA_APPLY_LOCK.release()


def ota_rollback(host):
    if not host._OTA_APPLY_LOCK.acquire(blocking=False):
        return False, "已有升级或回滚任务正在进行，请稍候"
    host.diag_log("WARN", "ota", "rollback", current=host.APP_VERSION)
    try:
        if not os.path.isfile(host.OTA_BACKUP):
            return False, "没有可用的备份 (还没升级过)"
        try:
            with open(host.OTA_BACKUP, "rb") as f:
                data = f.read()
        except OSError as ex:
            return False, "读取备份失败: %s" % ex
        if len(data) < 50000:
            return False, "备份文件不完整, 已放弃回滚"
        tsf_dir = os.environ.get("TSF_DIR", "/opt/tesla-sentry")
        restored = host._ota_restore_bundle(tsf_dir) if os.path.isdir(tsf_dir) else []
        try:
            host._write_each(host._self_paths(), data)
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
        threading.Timer(1.0, host._ota_restart).start()
        extra = ("（含 %d 项配套组件）" % len(restored)) if restored else ""
        return True, "已回滚到上一版本%s, 服务正在重启…" % extra
    finally:
        host._OTA_APPLY_LOCK.release()
