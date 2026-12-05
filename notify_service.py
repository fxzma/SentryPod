"""Multi-channel sentry/event notification service (Feishu, PushPlus, Bark) and push video pipeline."""
from collections import deque
import datetime
import hashlib
import hmac
import html
import http.client
import json
import os
import re
import ssl
import subprocess
import threading
import time
import urllib.parse

import image_media
import storage_allocation

_TLS_CTX = None
_FEISHU_UPLOAD_CHUNK = 65536
_FEISHU_VID_LOCK = threading.Lock()
_FEISHU_VID_COND = threading.Condition(_FEISHU_VID_LOCK)
_FEISHU_VID_Q = deque()
_FEISHU_VID_INFLIGHT = set()
_FEISHU_VID_ACTIVE = 0
_FEISHU_VID_THREAD = None
_FEISHU_VID_MAX_Q = 16
_FEISHU_VID_RETRY_WAIT = 3.0


def notify_conf(host):
    c = dict(host._NC_DEFAULT)
    try:
        with open(host.NOTIFY_CONF, encoding="utf-8") as f:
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


def notify_save(host, patch):
    c = host.notify_conf()
    for k, v in (patch or {}).items():
        if k in host._NC_DEFAULT:
            c[k] = v
    try:
        os.makedirs(os.path.dirname(host.NOTIFY_CONF) or ".", exist_ok=True)
        tmp = host.NOTIFY_CONF + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False, indent=1)
        try:
            os.chmod(tmp, 0o600)          # 里面存着 app_secret, 只给 root 读
        except OSError:
            pass
        os.replace(tmp, host.NOTIFY_CONF)
    except OSError:
        pass
    return c


def nstate_load(host):
    try:
        with open(host.NOTIFY_STATE, encoding="utf-8") as f:
            j = json.load(f)
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}


def nstate_save(host, st):
    tmp = ""
    try:
        parent = os.path.dirname(host.NOTIFY_STATE) or "."
        os.makedirs(parent, exist_ok=True)
        tmp = "%s.%d.%d.tmp" % (host.NOTIFY_STATE, os.getpid(), threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, host.NOTIFY_STATE)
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


def reason_info(host, reason):
    """reason → (分类, 卡片主题色, 详情)"""
    r = str(reason or "")
    detail = host.REASON_DETAIL.get(r) or ("未标注原因" if not r else r)
    if r.startswith(("sentry_panic", "sentry_aware_accel")):
        return "遭遇袭击", "red", detail
    if r.startswith(("sentry_aware_door", "sentry_aware_handle")):
        return "车门拉动", "orange", detail
    if r.startswith("sentry_"):
        return "哨兵警觉", "blue", detail
    if r.startswith("user_interaction"):
        return "手动保存", "grey", detail
    return "其他事件", "grey", detail


def ev_files(d):
    try:
        return sorted(f for f in os.listdir(d) if f.lower().endswith(".mp4"))
    except OSError:
        return []


def pick_clip(host, cat, name, allow_image=False):
    """按 event.json 的 camera + timestamp 找出触发摄像头那一路的 mp4, 返回 (文件路径或 ImageEntry, 触发偏移秒, meta);
    对不上时回落到前视。找不到任何片段返回 (None, 0, meta)。"""
    d = os.path.join(host.ARCHIVE, cat, name)
    meta = {}
    try:
        with open(os.path.join(d, "event.json"), encoding="utf-8", errors="ignore") as f:
            meta = json.load(f) or {}
    except Exception:
        meta = {}
    files = host._ev_files(d)
    img_map = None
    if not files and allow_image and name and cat in image_media.CATS:
        img_map = host.IMAGE_INDEX.get_event_files(cat, name) or {}
        if not img_map:
            try:
                img_map = host.IMAGE_INDEX.get_event_files(cat, name, force=True) or {}
            except TypeError:
                pass
        files = sorted(img_map.keys())
        if not meta:
            meta = host.IMAGE_INDEX.get_event_meta(cat, name) or {}
            if not meta:
                try:
                    meta = host.IMAGE_INDEX.get_event_meta(cat, name, force=True) or {}
                except TypeError:
                    pass
    if not files:
        return None, 0.0, meta
    cam_key = host.CAM_SUFFIX.get(int(meta.get("camera")) if str(meta.get("camera", "")).strip().isdigit() else -1)
    ts = None
    try:
        ts = datetime.datetime.strptime(str(meta.get("timestamp"))[:19], "%Y-%m-%dT%H:%M:%S")
    except Exception:
        ts = None

    def _resolve(fn):
        return img_map[fn] if img_map is not None else os.path.join(d, fn)

    if ts is not None:
        for f in files:
            try:
                s = datetime.datetime.strptime(f[:19], "%Y-%m-%d_%H-%M-%S")
            except ValueError:
                continue
            off = (ts - s).total_seconds()
            if 0 <= off <= 70 and f.rsplit("-", 1)[-1][:-4] == cam_key:
                return _resolve(f), max(0.0, min(off, 60.0)), meta
    front = [f for f in files if f.endswith("-front.mp4")]
    return _resolve(front[0] if front else files[0]), 1.0, meta


def sniff_image_type(data):
    """校验 PNG/JPEG 文件头, 防止把半截损坏文件发给推送通道。"""
    if not data or len(data) < 12:
        return None, None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    return None, None


def event_thumb_png(host, cat, name, max_bytes=2 * 1024 * 1024):
    """优先读取车机自带的 event thumb.png (归档优先, 其次直读车机 U 盘镜像), 返回 (bytes, content_type)。"""
    if cat not in host.CATS or not name or host.safe_name(name) != name or name in (".", ".."):
        return None, None
    fp = host.safe_archive_path(os.path.join(host.ARCHIVE, cat, name, "thumb.png"))
    if fp:
        try:
            sz = os.path.getsize(fp)
            if 0 < sz <= max_bytes:
                with open(fp, "rb") as f:
                    data = f.read(max_bytes + 1)
                ct, _ext = sniff_image_type(data)
                if ct and len(data) == sz:
                    return data, ct
        except OSError:
            pass
    if cat in image_media.CATS:
        thumb_fn = getattr(host.IMAGE_INDEX, "get_event_thumb", None)
        data = thumb_fn(cat, name, max_bytes=max_bytes) if callable(thumb_fn) else None
        ct, _ext = sniff_image_type(data)
        if ct:
            return data, ct
    return None, None


def trigger_frame(host, cat, name, hd=False):
    """触发摄像头那一帧的封面图; hd=True 时按原片最高 1280px 高清抽取, 返回 (jpg 路径, meta)"""
    fp, off, meta = host._pick_clip(cat, name, allow_image=True)
    if not fp:
        return None, meta
    if hd:
        return host.thumb_file(fp, off, width=host.NOTIFY_THUMB_MAX_W, quality=host.NOTIFY_THUMB_QUALITY), meta
    return host.thumb_file(fp, off), meta


def event_trigger_image_with_quality(host, cat, name):
    """获取事件触发封面图: 优先从触发镜头原片抽高清帧 (最高 1280px JPEG, 缓存复用),
    原片暂不可用时回落车机自带 thumb.png (128x96)。返回 (bytes, content_type, is_hd)。"""
    try:
        jpg, _meta = host._trigger_frame(cat, name, hd=True)
    except TypeError:
        jpg, _meta = host._trigger_frame(cat, name)
    if jpg:
        try:
            with open(jpg, "rb") as f:
                data = f.read(2 * 1024 * 1024 + 1)
            ct, _ext = sniff_image_type(data)
            if ct:
                return data, ct, True
        except OSError:
            pass
    data, ct = host._event_thumb_png(cat, name)
    if data and ct:
        return data, ct, False
    return None, None, False


def event_trigger_image(host, cat, name):
    data, ct, _is_hd = host._event_trigger_image_with_quality(cat, name)
    return data, ct


def tls12():
    """给飞书 API 用的 SSLContext: 强制 TLS 1.2 (规避 F50 4G 链路 TLS 1.3 BAD_RECORD_MAC)。"""
    global _TLS_CTX
    if _TLS_CTX is None:
        c = ssl.create_default_context()
        try:
            c.maximum_version = ssl.TLSVersion.TLSv1_2
        except Exception:
            pass
        _TLS_CTX = c
    return _TLS_CTX


def http_post(host, url, body, headers=None, timeout=12):
    """发一个 POST, 返回响应体 bytes; TLS 抖动会自动重试 3 次。"""
    u = urllib.parse.urlsplit(url)
    last = None
    for attempt in range(3):
        conn = None
        try:
            if u.scheme == "https":
                conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=timeout,
                                                   context=host._tls12())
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


def post_json(host, url, payload, timeout=12, headers=None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    h = {"Content-Type": "application/json; charset=utf-8"}
    if headers:
        h.update(headers)
    return json.loads(host._http_post(url, body, h, timeout).decode("utf-8", "replace"))


def feishu_token(host, conf):
    tok = host._TOK
    if tok["v"] and tok["exp"] > time.time() + 60:
        return tok["v"]
    j = host._post_json(host.FEISHU_API + "/auth/v3/tenant_access_token/internal",
                        {"app_id": conf.get("app_id", ""), "app_secret": conf.get("app_secret", "")})
    if j.get("code") != 0 or not j.get("tenant_access_token"):
        raise RuntimeError("取 token 失败: %s" % (j.get("msg") or j))
    tok["v"] = j["tenant_access_token"]
    tok["exp"] = time.time() + max(600, int(j.get("expire") or 7200) - 300)
    return tok["v"]


def feishu_upload_bytes(host, conf, data, content_type="image/jpeg"):
    """上传封面图字节 (JPEG/PNG), 返回 image_key (失败抛异常)"""
    ext = "png" if content_type == "image/png" else "jpg"
    ct = "image/png" if ext == "png" else "image/jpeg"
    bd = "----tsf%s" % hashlib.md5(("%d%.6f" % (len(data), time.time())).encode()).hexdigest()
    pre = ("--%s\r\nContent-Disposition: form-data; name=\"image_type\"\r\n\r\nmessage\r\n"
           "--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"cover.%s\"\r\n"
           "Content-Type: %s\r\n\r\n" % (bd, bd, ext, ct)).encode()
    body = pre + data + ("\r\n--%s--\r\n" % bd).encode()
    raw = host._http_post(host.FEISHU_API + "/im/v1/images", body, {
        "Authorization": "Bearer " + host._feishu_token(conf),
        "Content-Type": "multipart/form-data; boundary=" + bd,
    }, timeout=30)
    j = json.loads(raw.decode("utf-8", "replace"))
    key = ((j or {}).get("data") or {}).get("image_key")
    if j.get("code") != 0 or not key:
        raise RuntimeError("上传封面失败: %s" % (j.get("msg") or j))
    return key


def feishu_upload(host, conf, jpg):
    with open(jpg, "rb") as f:
        data = f.read()
    ct, _ext = sniff_image_type(data)
    return host._feishu_upload_bytes(conf, data, ct or "image/jpeg")


def make_push_video(host, fp, off, quality="480p", dur=30):
    """把触发摄像头那一路片段, 从触发点前 5 秒起截 dur 秒, 转成体积可控的 mp4; 返回缓存路径。"""
    h, kbps = host.VID_Q.get(quality) or host.VID_Q["480p"]
    dur = max(10, min(60, int(dur or 30)))
    ss = max(0.0, float(off) - 5.0)
    try:
        clip_dur = host.probe_duration(fp) or 0.0
        if clip_dur > 0:
            dur = max(5, min(dur, int(clip_dur)))
            ss = max(0.0, min(ss, clip_dur - dur))
    except Exception:
        pass
    sw, sh = host.probe_size(fp) or (1280, 960)
    # 8-pixel aligned dimensions so HW4 (1448x938 -> 744x480 / 552x360) stays on VPU HW encode
    oh = max(96, int(round(h / 8.0)) * 8)
    ow = max(128, int(round(sw * float(oh) / max(1, sh) / 8.0)) * 8)
    max_kbps = max(450, int(27.0 * 8192.0 / max(1, dur)))
    target_kbps = min(int(kbps), max_kbps)
    ass = ""
    try:
        if dur >= 10:
            meta = {}
            try:
                if host._is_img(fp):
                    meta = host.IMAGE_INDEX.get_event_meta(fp.cat, fp.event) or {}
                    if not meta:
                        with open(os.path.join(host.ARCHIVE, fp.cat, fp.event, "event.json"),
                                  encoding="utf-8", errors="ignore") as f:
                            meta = json.load(f) or {}
                else:
                    with open(os.path.join(os.path.dirname(fp), "event.json"),
                              encoding="utf-8", errors="ignore") as f:
                        meta = json.load(f) or {}
            except Exception:
                meta = {}
            ass = host._wm_ass(fp, ss, dur, meta, size=(ow, oh)) or ""
    except Exception:
        ass = ""
    mode, codec = host.video_codec_prefs()
    ident = fp.cache_id if host._is_img(fp) else fp
    key = hashlib.md5(("%s|%d|%.2f|%s|%dx%d|%d|%d|%s|%s|%s|v2" % (
        ident, int(off), ss, quality, ow, oh, target_kbps, dur, "wm3" if ass else "-", mode, codec
    )).encode()).hexdigest()[:16]
    out = os.path.join(host.RES_DIR, "push-%s.mp4" % key)
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out
    if not os.path.isfile(host.FFMPEG_BIN):
        raise RuntimeError("设备上没有 ffmpeg")
    os.makedirs(host.RES_DIR, exist_ok=True)
    tmp = "%s.%d.%d.tmp" % (out, os.getpid(), threading.get_ident())
    ff_in = host.ffmpeg_input_for(fp)
    cmd, used_hw = host.vpu_codec.build_push_video_cmd(
        fp, ff_in, tmp, ss, dur, ow, oh, target_kbps, ass, host._font_dir(),
        mode, codec, host.FFMPEG_BIN, host.FFPROBE_BIN, open_media_fn=host._open_media,
    )
    env = dict(os.environ)
    if ass:
        fc = host._wm_fontconf()
        if fc:
            env["FONTCONFIG_FILE"] = fc
    ut = getattr(host, "USER_TRANS", None)
    if isinstance(ut, list) and ut:
        ut[0] += 1
    try:
        with host.Q_SEM:
            r = host.vpu_codec.run_cmd_tree(cmd, timeout=300, env=env)
            if used_hw and (r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                sw_cmd, _ = host.vpu_codec.build_push_video_cmd(
                    fp, ff_in, tmp, ss, dur, ow, oh, target_kbps, ass, host._font_dir(),
                    "sw", codec, host.FFMPEG_BIN, host.FFPROBE_BIN, open_media_fn=host._open_media,
                )
                r = host.vpu_codec.run_cmd_tree(sw_cmd, timeout=300, env=env)
    except subprocess.TimeoutExpired:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("转码超时 (>5 分钟)")
    finally:
        if isinstance(ut, list) and ut:
            ut[0] = max(0, ut[0] - 1)
    if r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("转码失败: %s" % (r.stderr or b"")[:100].decode("utf-8", "ignore"))
    os.replace(tmp, out)
    try:
        host.res_cleanup()
    except Exception:
        pass
    return out


def transcode_push_upload(host, src, quality="480p"):
    """把浏览器本机合成上传来的片段 (webm/mp4) 整段转成体积可控的 mp4, 供推飞书; 返回 (mp4路径, 时长秒)。"""
    h, kbps = host.VID_Q.get(quality) or host.VID_Q["480p"]
    try:
        st = os.stat(src)
    except OSError:
        raise RuntimeError("上传的片段不存在")
    mode, codec = host.video_codec_prefs()
    sw_w, sw_h = host.probe_size(src) or (1280, 960)
    oh = max(96, int(round(h / 8.0)) * 8)
    ow = max(128, int(round(sw_w * float(oh) / max(1, sw_h) / 8.0)) * 8)
    src_dur = host.probe_duration(src) or 0.0
    if src_dur > 1.0:
        kbps = min(int(kbps), max(450, int(27.0 * 8192.0 / float(src_dur))))
    key = hashlib.md5(("%d|%d|%s|%dx%d|%d|%s|%s|v2" % (
        st.st_size, int(st.st_mtime), quality, ow, oh, kbps, mode, codec
    )).encode()).hexdigest()[:16]
    out = os.path.join(host.RES_DIR, "push-manual-%s.mp4" % key)
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out, host.probe_duration(out) or 0.0
    if not os.path.isfile(host.FFMPEG_BIN):
        raise RuntimeError("设备上没有 ffmpeg")
    os.makedirs(host.RES_DIR, exist_ok=True)
    tmp = "%s.%d.%d.tmp" % (out, os.getpid(), threading.get_ident())
    cmd, used_hw = host.vpu_codec.build_variant_cmd(
        src, tmp, ow, oh, kbps, mode, codec, host.FFMPEG_BIN, host.FFPROBE_BIN, fps=24,
    )
    if not used_hw:
        enc_args = host.vpu_codec.sw_encode_args(codec, preset="superfast", kbps=kbps)
        cmd = ["sh", "-c", 'echo 300 > /proc/self/oom_score_adj 2>/dev/null; exec "$0" "$@"',
               host.FFMPEG_BIN, "-nostdin", "-hide_banner", "-loglevel", "error",
               "-i", src, "-vf", "scale=%d:%d:flags=area,fps=24" % (ow, oh),
               *enc_args,
               "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-f", "mp4", "-y", tmp]
    ut = getattr(host, "USER_TRANS", None)
    if isinstance(ut, list) and ut:
        ut[0] += 1
    try:
        with host.Q_SEM:
            r = host.vpu_codec.run_cmd_tree(cmd, timeout=900)
            if used_hw and (r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                enc_args = host.vpu_codec.sw_encode_args(codec, preset="superfast", kbps=kbps)
                sw_cmd = ["sh", "-c", 'echo 300 > /proc/self/oom_score_adj 2>/dev/null; exec "$0" "$@"',
                          host.FFMPEG_BIN, "-nostdin", "-hide_banner", "-loglevel", "error",
                          "-i", src, "-vf", "scale=%d:%d:flags=area,fps=24" % (ow, oh),
                          *enc_args,
                          "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-f", "mp4", "-y", tmp]
                r = host.vpu_codec.run_cmd_tree(sw_cmd, timeout=900)
    except subprocess.TimeoutExpired:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("转码超时 (>15 分钟)")
    finally:
        if isinstance(ut, list) and ut:
            ut[0] = max(0, ut[0] - 1)
    if r.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise RuntimeError("转码失败: %s" % (r.stderr or b"")[:120].decode("utf-8", "ignore"))
    os.replace(tmp, out)
    try:
        host.res_cleanup()
    except Exception:
        pass
    return out, host.probe_duration(out) or 0.0


def manual_push(host, conf, src, cat, name, quality="480p"):
    """把一个现成的视频文件 (浏览器合成的多路画面) 推到飞书私聊; 返回 (成功?, 提示)。"""
    if not host._dm_ready(conf):
        return False, "飞书私聊未就绪: 需要在「推送」里配好 App ID/Secret + 接收人 (群机器人 webhook 发不了视频)"
    vid, dur = host._transcode_push_upload(src, quality)
    mb = os.path.getsize(vid) / 1048576.0
    if mb > 28:
        return False, "转码后仍有 %.0fMB, 超过飞书 30MB 上限; 请选更短片段或更低清晰度" % mb
    fk = host._feishu_upload_file(conf, vid, dur)
    host._feishu_send_media(conf, fk)
    try:
        host._feishu_send_dm(conf, host._feishu_card(conf, cat, name, img_key=None))
    except Exception:
        pass
    return True, "已推送 %.0f 秒视频 (%.1fMB) 到飞书私聊" % (dur, mb)


def feishu_upload_file(host, conf, path, dur=30, on_progress=None, cancel_ev=None):
    """流式分块上传视频文件到飞书 (64KB 缓冲, 峰值内存 <128KB, 实时进度与取消支持), 返回 file_key。"""
    file_size = os.path.getsize(path)
    bd = "----tsf%s" % hashlib.md5(("%s%.6f" % (path, time.time())).encode()).hexdigest()

    def fld(k, v):
        return ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (bd, k, v)).encode("utf-8")

    prefix = (
        fld("file_type", "mp4")
        + fld("file_name", os.path.basename(path))
        + fld("duration", str(int(max(1, dur) * 1000)))
        + ("--%s\r\nContent-Disposition: form-data; name=\"file\"; filename=\"clip.mp4\"\r\n"
           "Content-Type: video/mp4\r\n\r\n" % bd).encode("utf-8")
    )
    suffix = ("\r\n--%s--\r\n" % bd).encode("utf-8")
    total_len = len(prefix) + file_size + len(suffix)

    url = host.FEISHU_API + "/im/v1/files"
    u = urllib.parse.urlsplit(url)
    req_path = (u.path or "/") + (("?" + u.query) if u.query else "")
    raw = b"{}"
    last = None
    for attempt in range(2):
        if cancel_ev is not None and cancel_ev.is_set():
            raise RuntimeError("已取消上传")
        conn = None
        try:
            tok = host._feishu_token(conf)
            if u.scheme == "https":
                conn = http.client.HTTPSConnection(u.hostname, u.port or 443, timeout=30, context=host._tls12())
            elif u.scheme == "http":
                conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=30)
            else:
                raise RuntimeError("不支持的地址: %s" % url[:40])
            conn.putrequest("POST", req_path)
            conn.putheader("Authorization", "Bearer " + tok)
            conn.putheader("Content-Type", "multipart/form-data; boundary=" + bd)
            conn.putheader("Content-Length", str(total_len))
            conn.endheaders()

            t_start = time.monotonic()
            last_cb = 0.0
            sent = 0
            if on_progress is not None:
                try:
                    on_progress(0, file_size, 0.0)
                except Exception:
                    pass
            conn.send(prefix)
            with open(path, "rb") as f:
                while True:
                    if cancel_ev is not None and cancel_ev.is_set():
                        raise RuntimeError("已取消上传")
                    chunk = f.read(_FEISHU_UPLOAD_CHUNK)
                    if not chunk:
                        break
                    conn.send(chunk)
                    sent += len(chunk)
                    if on_progress is not None:
                        now_m = time.monotonic()
                        if sent >= file_size or (now_m - last_cb) >= 0.25:
                            last_cb = now_m
                            dt = max(0.01, now_m - t_start)
                            try:
                                on_progress(sent, file_size, sent / dt)
                            except Exception:
                                pass
            if cancel_ev is not None and cancel_ev.is_set():
                raise RuntimeError("已取消上传")
            conn.send(suffix)
            if getattr(conn, "sock", None) is not None:
                try:
                    conn.sock.settimeout(60)
                except OSError:
                    pass
            r = conn.getresponse()
            raw = r.read() or b"{}"
            last = None
            break
        except (ssl.SSLError, ConnectionError, OSError, http.client.HTTPException) as ex:
            if cancel_ev is not None and cancel_ev.is_set():
                raise RuntimeError("已取消上传")
            last = ex
            if attempt < 1:
                time.sleep(0.5)
        finally:
            try:
                if conn:
                    conn.close()
            except Exception:
                pass
    if last is not None:
        raise last
    j = json.loads(raw.decode("utf-8", "replace"))
    key = ((j or {}).get("data") or {}).get("file_key")
    if j.get("code") != 0 or not key:
        raise RuntimeError("上传视频失败: %s" % (j.get("msg") or j))
    return key


def feishu_send_media(host, conf, file_key, image_key=""):
    """给本人发一条视频消息 (media)"""
    rid, rtype = host._dm_target(conf)
    content = {"file_key": file_key}
    if image_key:
        content["image_key"] = image_key
    j = host._post_json(host.FEISHU_API + "/im/v1/messages?receive_id_type=" + urllib.parse.quote(rtype),
                        {"receive_id": rid, "msg_type": "media", "content": json.dumps(content)},
                        timeout=60, headers={"Authorization": "Bearer " + host._feishu_token(conf)})
    if j.get("code") != 0:
        raise RuntimeError("%s (code=%s)" % (j.get("msg") or "发视频失败", j.get("code")))
    return True


def notify_thumb_secret(host, conf=None):
    c = conf if isinstance(conf, dict) else host.notify_conf()
    parts = [
        str(host.AUTH_SECRET or ""),
        "notify-thumb-v1",
        str(c.get("bark_url") or ""),
        str(c.get("pushplus_token") or ""),
        str(c.get("app_secret") or ""),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def notify_thumb_sig(host, cat, name, exp, conf=None):
    raw = "%s/%s/%d" % (cat, name, int(exp))
    return hmac.new(host._notify_thumb_secret(conf).encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def notify_thumb_sig_ok(host, cat, name, exp_raw, sig, conf=None):
    if cat not in host.CATS or not name or host.safe_name(name) != name or name in (".", ".."):
        return False
    try:
        exp = int(exp_raw)
    except (TypeError, ValueError):
        return False
    if exp < int(time.time()):
        return False
    expected = host._notify_thumb_sig(cat, name, exp, conf=conf)
    return hmac.compare_digest(str(sig or ""), expected)


def notify_icon_url(host, conf):
    """生成 Bark (iOS 15+) 推送图标地址：自动跟随「设置 -> 品牌」图标。"""
    base_url = (conf.get("public_url") or "").strip().rstrip("/")
    if not base_url:
        return ""
    lg = str(host.load_settings().get("brand_logo") or "").strip().lower()
    if lg.endswith((".jpg", ".jpeg")):
        ext = "jpg"
    elif lg.endswith(".webp"):
        ext = "webp"
    else:
        ext = "png"
    ver = host.brand_logo_ver() or "d"
    return "%s/api/brand/logo.%s?v=%s" % (base_url, ext, ver)


def notify_thumb_url(host, conf, cat, name, has_thumb=None):
    """生成带短期 HMAC 签名的触发封面地址，供 Bark (WireGuard/局域网) 等免 Cookie 拉取单张高清触发图。"""
    base_url = (conf.get("public_url") or "").strip().rstrip("/")
    if not base_url or not name or cat not in host.CATS or host.safe_name(name) != name or name in (".", ".."):
        return ""
    exp = int(time.time()) + host.NOTIFY_THUMB_TTL
    sig = host._notify_thumb_sig(cat, name, exp, conf=conf)
    return "%s/api/notify/thumb/%s/%s/trigger.jpg?exp=%d&sig=%s" % (
        base_url, urllib.parse.quote(cat), urllib.parse.quote(name), exp, sig,
    )


def notify_event_info(host, conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """提取告警事件通用元数据，供飞书卡片、PushPlus 微信卡片与 Bark 通知复用"""
    d = os.path.join(host.ARCHIVE, cat, name) if name else ""
    meta = dict(meta_override) if isinstance(meta_override, dict) else {}
    if not meta and d:
        try:
            with open(os.path.join(d, "event.json"), encoding="utf-8", errors="ignore") as f:
                meta = json.load(f) or {}
        except Exception:
            if cat in image_media.CATS:
                meta = host.IMAGE_INDEX.get_event_meta(cat, name) or {}
    cat_name, color, detail = host._reason_info(meta.get("reason"))
    if cat == "SavedClips" and not str(meta.get("reason", "")).startswith("sentry_"):
        cat_name, color = "手动保存", "grey"
    elif cat == "DriveClips":
        cat_name, color = "行车记录", "blue"
    elif cat == "RecentClips":
        cat_name, color = "最近 1 小时", "blue"
    cam_id = str(meta.get("camera", "")).strip()
    cam = host.CAM_NUM.get(int(cam_id)) if cam_id.isdigit() else None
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
    img_url = host._notify_thumb_url(conf, cat, name, has_thumb=has_thumb)
    return {
        "cat_name": cat_name, "color": color, "detail": detail, "cam": cam, "cam_id": cam_id,
        "when": when, "loc": loc, "title": title, "fields": fields,
        "ev_url": ev_url, "img_url": img_url,
    }


def feishu_card(host, conf, cat, name, img_key=None, test=False, meta_override=None, cam_count=None):
    """拼一张飞书卡片 (标题/时间/位置/原因/镜头/封面/查看按钮)"""
    info = host._notify_event_info(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count)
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


def pushplus_ready(conf):
    return bool(conf.get("pushplus_enabled") and str(conf.get("pushplus_token") or "").strip())


def feishu_active(host, conf):
    return bool(conf.get("feishu_enabled") and (host._dm_ready(conf) or str(conf.get("webhook") or "").strip()))


def pushplus_payload(host, conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """构造 PushPlus 微信公众号 HTML 告警卡片 (含清晰标题 + 信息表 + F50 回看链接)"""
    info = host._notify_event_info(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    accent = {"red": "#dc2626", "orange": "#d97706", "blue": "#087fa1", "grey": "#475569"}.get(info["color"], "#087fa1")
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
    brand_label = html.escape(host.brand_name() or host.BRAND_NAME_DEFAULT)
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


def pushplus_send(host, conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """发送一条 PushPlus 微信公众号告警消息; 返回 (成功?, 提示)"""
    token = str(conf.get("pushplus_token") or "").strip()
    if not token:
        return False, "微信 (PushPlus) 未配置: 请先填写 Token"
    payload = host._pushplus_payload(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    try:
        j = host._post_json(host.PUSHPLUS_API, payload, timeout=20)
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


def bark_targets(host, raw):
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
            if u.hostname.lower() == "api.day.app":
                if segs[0] == "push":
                    continue
                path = "/" + segs[0]
            else:
                path = "/" + "/".join(segs)
            url = "%s://%s%s" % (u.scheme.lower(), u.netloc, path)
        elif re.match(r"^[A-Za-z0-9_-]{8,128}$", item):
            url = "%s/%s" % (host.BARK_DEFAULT_SERVER, item)
        if url and url not in seen:
            seen.add(url)
            out.append(url)
    return out


def bark_ready(host, conf):
    return bool(conf.get("bark_enabled") and host._bark_targets(conf.get("bark_url")))


def bark_payload(host, conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """构造 Bark (iOS) POST JSON 推送载荷"""
    info = host._notify_event_info(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    level = str(conf.get("bark_level") or "timeSensitive").strip()
    if level not in host.BARK_LEVELS:
        level = "timeSensitive"
    if level == "auto":
        level = "critical" if info["color"] in ("red", "orange") else "timeSensitive"
    group = str(conf.get("bark_group") or "").strip() or "哨兵监控"
    brand_label = host.brand_name() or host.BRAND_NAME_DEFAULT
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
    icon_url = host._notify_icon_url(conf)
    if icon_url:
        payload["icon"] = icon_url
    return payload


def bark_send(host, conf, cat, name, test=False, meta_override=None, cam_count=None, has_thumb=None):
    """发送一条 Bark (iOS) 告警通知; 返回 (成功?, 提示)"""
    targets = host._bark_targets(conf.get("bark_url"))
    if not targets:
        return False, "Bark 未配置: 请先填写推送地址或 Device Key"
    payload = host._bark_payload(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb)
    ok_cnt = 0
    errs = []
    for target in targets:
        try:
            j = host._post_json(target, payload, timeout=15)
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


def _run_feishu_video_job(job):
    t0 = time.monotonic()
    conf = job["conf"]
    cat = job["cat"]
    name = job["name"]
    img_key = job["img_key"]
    fp = job["fp"]
    off = job["off"]
    diag_log = job["diag_log"]
    try:
        if fp is None:
            img_idx = job["img_idx"]
            for _ in range(2):
                time.sleep(_FEISHU_VID_RETRY_WAIT)
                if img_idx is not None and hasattr(img_idx, "refresh"):
                    try:
                        img_idx.refresh(force=True)
                    except Exception:
                        pass
                fp, off, _m = job["pick_fn"](cat, name, allow_image=True)
                if fp is not None:
                    break
        if fp is None:
            raise RuntimeError("没有可用的视频片段")
        dur = int(conf.get("vdur") or 30)
        vid = job["make_fn"](fp, off, conf.get("quality") or "480p", dur)
        mb = os.path.getsize(vid) / 1048576.0
        if mb > 29.5:
            raise RuntimeError("转码后 %.1fMB 超过飞书 30MB 上限" % mb)
        fk = job["upload_fn"](conf, vid, dur)
        job["send_media_fn"](conf, fk, img_key or "")
        if callable(diag_log):
            diag_log("INFO", "notify", "feishu_video_done",
                     "后台已推送 %d 秒视频 (%.1fMB)" % (dur, mb),
                     cat=cat, ev=name, mb=round(mb, 2), ms=int((time.monotonic() - t0) * 1000))
    except Exception as ex:
        if callable(diag_log):
            diag_log("WARN", "notify", "feishu_video_fail", str(ex)[:160],
                     cat=cat, ev=name, ms=int((time.monotonic() - t0) * 1000))


def _feishu_video_worker():
    global _FEISHU_VID_ACTIVE
    while True:
        with _FEISHU_VID_COND:
            while not _FEISHU_VID_Q:
                _FEISHU_VID_COND.wait()
            job = _FEISHU_VID_Q.popleft()
            _FEISHU_VID_ACTIVE += 1
        try:
            _run_feishu_video_job(job)
        finally:
            with _FEISHU_VID_COND:
                _FEISHU_VID_INFLIGHT.discard(job["key"])
                _FEISHU_VID_ACTIVE = max(0, _FEISHU_VID_ACTIVE - 1)
                if not _FEISHU_VID_Q and _FEISHU_VID_ACTIVE == 0:
                    _FEISHU_VID_COND.notify_all()


def enqueue_feishu_video(host, conf, cat, name, img_key="", fp=None, off=0.0):
    """将飞书视频转码与上传投递至去重后台队列, 避免阻塞告警卡片与后续事件推送。"""
    global _FEISHU_VID_THREAD
    key = "%s/%s" % (cat, name)
    job = {
        "key": key,
        "conf": dict(conf or {}),
        "cat": cat,
        "name": name,
        "img_key": img_key or "",
        "fp": fp,
        "off": float(off or 0.0),
        "pick_fn": host._pick_clip,
        "make_fn": host._make_push_video,
        "upload_fn": host._feishu_upload_file,
        "send_media_fn": host._feishu_send_media,
        "img_idx": getattr(host, "IMAGE_INDEX", None),
        "diag_log": getattr(host, "diag_log", None),
    }
    with _FEISHU_VID_COND:
        if key in _FEISHU_VID_INFLIGHT:
            return False
        while len(_FEISHU_VID_Q) >= _FEISHU_VID_MAX_Q:
            dropped = _FEISHU_VID_Q.popleft()
            _FEISHU_VID_INFLIGHT.discard(dropped["key"])
        _FEISHU_VID_INFLIGHT.add(key)
        _FEISHU_VID_Q.append(job)
        if _FEISHU_VID_THREAD is None or not _FEISHU_VID_THREAD.is_alive():
            _FEISHU_VID_THREAD = threading.Thread(
                target=_feishu_video_worker, name="feishu-video", daemon=True,
            )
            _FEISHU_VID_THREAD.start()
        _FEISHU_VID_COND.notify()
    return True


def feishu_video_pending():
    with _FEISHU_VID_LOCK:
        return len(_FEISHU_VID_Q) + _FEISHU_VID_ACTIVE


def drain_feishu_video_queue(timeout=5.0):
    """等待后台飞书视频队列空闲 (供测试与优雅退出使用)。"""
    deadline = time.monotonic() + max(0.0, float(timeout or 0.0))
    with _FEISHU_VID_COND:
        while _FEISHU_VID_Q or _FEISHU_VID_ACTIVE > 0:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            _FEISHU_VID_COND.wait(timeout=rem)
        return True


def feishu_push_one(host, conf, cat, name, test=False):
    """执行单通道飞书推送; 返回 (成功?, 提示)。
    视频模式下优先秒发带封面的告警卡片, 自动告警将视频转码与上传异步放入后台队列;
    手动测试 (test=True) 保持同步发送视频以直接反馈真实结果。"""
    dm = host._dm_ready(conf)
    hook = str(conf.get("webhook") or "").strip()
    use_dm = dm and (conf.get("mode") != "group" or not hook)
    if not use_dm and not hook:
        return False, "飞书未配置: 需要 App ID/Secret + 接收人 (私聊), 或群机器人 webhook"
    img_key = None
    warn = ""
    if conf.get("app_id") and conf.get("app_secret"):
        try:
            img_data, img_ct = host._event_trigger_image(cat, name)
            if img_data and img_ct:
                img_key = host._feishu_upload_bytes(conf, img_data, img_ct)
            else:
                warn = " (没抽到封面帧)"
        except Exception as ex:
            warn = " (封面未附上: %s)" % str(ex)[:80]
    else:
        warn = " (未配 app_id/app_secret, 只发文字卡片)"
    card = host._feishu_card(conf, cat, name, img_key=img_key, test=test)
    if use_dm and (conf.get("media") or "thumb") == "video":
        try:
            host._feishu_send_dm(conf, card)
        except Exception as ex:
            return False, "飞书推送失败: %s" % str(ex)[:140]
        fp, off, _meta = host._pick_clip(cat, name, allow_image=True)
        if not test:
            enqueue_feishu_video(host, conf, cat, name, img_key=img_key or "", fp=fp, off=off)
            return True, "已推送告警卡片到飞书私聊，视频后台发送中" + warn
        try:
            if not fp:
                raise RuntimeError("没有可用的视频片段")
            dur = int(conf.get("vdur") or 30)
            vid = host._make_push_video(fp, off, conf.get("quality") or "480p", dur)
            mb = os.path.getsize(vid) / 1048576.0
            if mb > 29.5:
                raise RuntimeError("转码后 %.1fMB 超过飞书 30MB 上限" % mb)
            fk = host._feishu_upload_file(conf, vid, dur)
            host._feishu_send_media(conf, fk, img_key or "")
            return True, "已推送 %d 秒视频 (%.1fMB) 到飞书私聊" % (dur, mb) + warn
        except Exception as ex:
            warn = " (视频没发成, 已回落封面卡片: %s)" % str(ex)[:90] + warn
            return True, "已推送到你的飞书私聊" + warn
    try:
        if use_dm:
            host._feishu_send_dm(conf, card)
            return True, "已推送到你的飞书私聊" + warn
        j = host._post_json(hook, {"msg_type": "interactive", "card": card})
        code = j.get("code", j.get("StatusCode", -1))
        if code not in (0, None):
            raise RuntimeError("%s (code=%s)" % (j.get("msg") or j.get("StatusMessage") or "发送失败", code))
    except Exception as ex:
        return False, "飞书推送失败: %s" % str(ex)[:140]
    return True, "已推送到飞书群" + warn


def dm_target(conf):
    """返回 (receive_id, receive_id_type); 没配返回 (None, None)。"""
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


def dm_ready(host, conf):
    rid, _t = host._dm_target(conf)
    return bool(rid and conf.get("app_id") and conf.get("app_secret"))


def feishu_send_dm(host, conf, card):
    """用自建应用机器人给指定用户发卡片"""
    rid, rtype = host._dm_target(conf)
    url = host.FEISHU_API + "/im/v1/messages?receive_id_type=" + urllib.parse.quote(rtype)
    payload = {"receive_id": rid, "msg_type": "interactive",
               "content": json.dumps(card, ensure_ascii=False)}
    j = host._post_json(url, payload, timeout=20,
                        headers={"Authorization": "Bearer " + host._feishu_token(conf)})
    if j.get("code") != 0:
        raise RuntimeError("%s (code=%s)" % (j.get("msg") or "发送失败", j.get("code")))
    return True


def notify_push(host, cat, name, test=False, channel=None, meta_override=None, cam_count=None, has_thumb=None):
    """推送一条告警到已启用通道 (微信 PushPlus / Bark / 飞书); channel 可指定单通道测试"""
    t0 = time.monotonic()

    def _finish(res):
        ok, msg = res
        host.diag_incr("notify_ok" if ok else "notify_fail")
        host.diag_log("INFO" if ok else "WARN", "notify", "push_done" if ok else "push_fail", msg,
                      channel=channel or "all", cat=cat, test=bool(test), ms=int((time.monotonic() - t0) * 1000))
        return res

    conf = host.notify_conf()
    if channel == "pushplus":
        return _finish(host._pushplus_send(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb))
    if channel == "bark":
        return _finish(host._bark_send(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb))
    if channel == "feishu":
        return _finish(host._feishu_push_one(conf, cat, name, test=test))
    do_pp = host._pushplus_ready(conf)
    do_bark = host._bark_ready(conf)
    do_fs = host._feishu_active(conf)
    if not do_pp and not do_bark and not do_fs:
        return _finish((False, "未配置可用推送通道: 请先开启并配置微信 (PushPlus)、Bark 或飞书"))
    results = []
    if do_pp:
        results.append(host._pushplus_send(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb))
    if do_bark:
        results.append(host._bark_send(conf, cat, name, test=test, meta_override=meta_override, cam_count=cam_count, has_thumb=has_thumb))
    if do_fs:
        results.append(host._feishu_push_one(conf, cat, name, test=test))
    if len(results) == 1:
        return _finish(results[0])
    any_ok = any(ok for ok, _m in results)
    summary = "；".join(msg for _ok, msg in results)
    return _finish((any_ok, summary))


def ev_ts(name):
    """从事件目录名 YYYY-MM-DD_HH-MM-SS 解析事件真实发生时间; 失败返回 0"""
    try:
        return time.mktime(time.strptime(name, "%Y-%m-%d_%H-%M-%S"))
    except Exception:
        return 0


def notify_scan(host):
    """直接扫描车机 U 盘镜像中的新哨兵事件 (无镜像时回退扫描归档), 读到 event.json 即推微信/Bark; 返回本轮推送条数"""
    if not host.storage_card_ready():
        return 0
    conf = host.notify_conf()
    do_pp = host._pushplus_ready(conf)
    do_bark = host._bark_ready(conf)
    do_fs = host._feishu_active(conf)
    if not conf.get("enabled") or not (do_pp or do_bark or do_fs):
        return 0
    st = host._nstate_load()
    before_state = json.dumps(st, sort_keys=True, ensure_ascii=False) if os.path.isfile(host.NOTIFY_STATE) else None
    seen = st.setdefault("seen", {})
    tries = st.setdefault("try", {})
    first = not st.get("init")
    delay = max(5, int(conf.get("delay") or 20))
    cats = ["SentryClips"] + (["SavedClips"] if conf.get("saved") else [])
    sent = 0
    usb_events = host.IMAGE_INDEX.scan_event_metas(cats)
    if usb_events is not None:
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
                ts_val = ev_ts(name)
                if ts_val and now - ts_val > 24 * 3600:
                    seen[key] = int(now)
                    continue
                if first or (ts_val and now - ts_val > 6 * 3600):
                    seen[key] = int(now)
                    continue
                if do_fs:
                    if ev_info.get("trigger_ready") and ev_info.get("trigger_mtime"):
                        check_mtime = ev_info.get("trigger_mtime")
                    else:
                        check_mtime = ev_info.get("newest_mtime") or ev_info.get("mtime") or 0
                    if check_mtime and now - check_mtime < delay:
                        continue
                ok, msg = host.notify_push(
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
        for cat in cats:
            if sent >= 3:
                break
            base = os.path.join(host.ARCHIVE, cat)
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
                ts_val = ev_ts(name)
                if ts_val and now - ts_val > 24 * 3600:
                    seen[key] = int(now)
                    continue
                if first or ((ts_val and now - ts_val > 6 * 3600) or (not ts_val and now - newest > 6 * 3600)):
                    seen[key] = int(now)
                    continue
                ok, msg = host.notify_push(cat, name)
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
        host._nstate_save(st)
    return sent


def notify_status(host):
    conf = host.notify_conf()
    st = host._nstate_load()
    rid, rtype = host._dm_target(conf)
    return {
        "enabled": bool(conf.get("enabled")),
        "feishu_enabled": bool(conf.get("feishu_enabled")),
        "feishu_ready": host._feishu_active(conf),
        "pushplus_enabled": bool(conf.get("pushplus_enabled")),
        "pushplus_ready": host._pushplus_ready(conf),
        "has_pushplus_token": bool(conf.get("pushplus_token")),
        "pushplus_topic": conf.get("pushplus_topic") or "",
        "bark_enabled": bool(conf.get("bark_enabled")),
        "bark_ready": host._bark_ready(conf),
        "has_bark_url": bool(host._bark_targets(conf.get("bark_url"))),
        "bark_group": conf.get("bark_group") or "",
        "bark_level": conf.get("bark_level") if conf.get("bark_level") in host.BARK_LEVELS else "timeSensitive",
        "mode": conf.get("mode") or "dm",
        "webhook": conf.get("webhook") or "",
        "app_id": conf.get("app_id") or "",
        "has_secret": bool(conf.get("app_secret")),
        "receive_id": rid or "",
        "receive_id_type": rtype or "",
        "dm_ready": host._dm_ready(conf),
        "public_url": conf.get("public_url") or "",
        "saved": bool(conf.get("saved")),
        "delay": int(conf.get("delay") or 20),
        "media": conf.get("media") or "thumb",
        "quality": conf.get("quality") or "480p",
        "vdur": int(conf.get("vdur") or 30),
        "last": st.get("last") or {},
        "sent_total": len(st.get("seen") or {}),
        "feishu_video_pending": feishu_video_pending(),
    }
