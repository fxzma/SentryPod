"""Font discovery (CJK cmap inspection) and ASS telemetry watermark generator for SentryPod."""
import datetime
import hashlib
import math
import os
import struct
import time
import urllib.request


def font_cands(host, dirp, depth=1):
    """列出目录里 (最多 depth 层) 所有可能是字体的文件"""
    if not dirp or not os.path.isdir(dirp):
        return
    base = dirp.rstrip("/").count("/")
    try:
        for root, dirs, files in os.walk(dirp):
            if root.rstrip("/").count("/") - base >= depth:
                dirs[:] = []
            for n in sorted(files):
                if n.lower().endswith(host.FONT_EXTS):
                    fp = os.path.join(root, n)
                    try:
                        if os.path.getsize(fp) >= 20000:
                            yield fp
                    except OSError:
                        pass
    except OSError:
        return


def font_has_cjk(fp, chars=(0x4E2D, 0x8F66, 0x5239)):   # 中 / 车 / 刹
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


def wm_font(host):
    """水印用的中文字体 (libass 经 fontsdir 加载); 没有则返回空。
    先看 FONT_DIR, 再扫系统字体目录 —— 以前只认 FONT_DIR, 字体没装就等于静默不出水印。"""
    now = time.time()
    cache = host._FONT_CACHE
    if cache["path"] and now - cache["at"] < 20:
        if os.path.isfile(cache["path"]):
            return cache["path"]
    fp = ""
    for cand in font_cands(host, host.FONT_DIR, 1):
        if host._font_has_cjk(cand):
            fp = cand
            break
    if not fp:
        for d in host.FONT_ALTS:
            for cand in font_cands(host, d, 3):
                if host._font_has_cjk(cand):
                    fp = cand
                    break
            if fp:
                break
    cache.update({"at": now, "path": fp})
    return fp


def font_dir(host):
    """实际字体所在目录 (fontsdir 必须指向这里, 否则 libass 找不到)"""
    fp = host._wm_font()
    return os.path.dirname(fp) if fp else host.FONT_DIR


def font_reset(host):
    host._FONT_CACHE.update({"at": 0.0, "path": ""})


def wm_fontconf(host):
    """给 ffmpeg 自带的 fontconfig 一个最小配置 (OpenWrt 上没有 /etc/fonts/fonts.conf,
    会导致 libass 的字体选择整个失效, 连矢量图形都不画)。返回配置文件路径。
    目录按实际字体位置写, FONT_DIR 不可写时退到 /tmp。"""
    d = host._font_dir()
    for p in (os.path.join(host.FONT_DIR, "fonts.conf"), "/tmp/tsf-fonts.conf"):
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


def font_valid(fp, min_size=100 * 1024):
    """粗校验: TTF/OTF/TTC 的文件头 + 体积"""
    try:
        if os.path.getsize(fp) < min_size:
            return False
        with open(fp, "rb") as f:
            magic = f.read(4)
        return magic in (b"\x00\x01\x00\x00", b"true", b"ttcf", b"OTTO")
    except OSError:
        return False


def font_download(host):
    """从官方 google/fonts 仓下载中文字体 (17MB) 到 FONT_DIR; 多镜像串行重试。
    返回 (ok, msg)。"""
    os.makedirs(host.FONT_DIR, exist_ok=True)
    dst = os.path.join(host.FONT_DIR, host.FONT_NAME)
    tmp = dst + ".part"
    errs = []
    for u in host.FONT_SRC:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "tsf-font/" + host.APP_VERSION})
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
            if not host._font_valid(tmp, host.FONT_MIN) or not host._font_has_cjk(tmp):
                raise IOError("下载内容不是有效的中文字体 (%d 字节)" % n)
            os.replace(tmp, dst)
            host._font_reset()
            return True, "字体安装完成 (%.1fMB)" % (n / 1048576.0)
        except Exception as ex:
            errs.append("%s %s" % (u.split("/")[2], host._err_kind(ex)))
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return False, "字体下载失败: " + "; ".join(errs[:3])


def wm_tw(text, fs):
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


def ass_pts(pts):
    def n(v):
        return ("%.1f" % v).rstrip("0").rstrip(".")
    return "m " + " l ".join("%s %s" % (n(x), n(y)) for x, y in pts)


def ass_circle(cx, cy, r, steps=32):
    return ass_pts([(cx + r * math.cos(2 * math.pi * i / steps),
                     cy + r * math.sin(2 * math.pi * i / steps)) for i in range(steps)])


def ass_rrect(x, y, w, h, r, steps=6):
    """圆角矩形 (胶囊) 矢量路径"""
    r = min(r, w / 2.0, h / 2.0)
    pts = []
    for cx0, cy0, a0, a1 in ((x + w - r, y + r, -90, 0), (x + w - r, y + h - r, 0, 90),
                             (x + r, y + h - r, 90, 180), (x + r, y + r, 180, 270)):
        for i in range(steps + 1):
            a = math.radians(a0 + (a1 - a0) * float(i) / steps)
            pts.append((cx0 + r * math.cos(a), cy0 + r * math.sin(a)))
    return ass_pts(pts)


def ass_wheel(cx, cy, r, seg=16):
    """AP 方向盘徽标的两条矢量路径 (ASS p1 绘图): (圆形底, 方向盘图形)。
    圆环用多段四边形拼出, 不依赖 libass 的填充规则。"""
    badge = ass_circle(cx, cy, r, 24)
    ir = r * 0.60
    lw = max(1.5, r * 0.17)
    parts = []
    for i in range(seg):
        a1, a2 = 2 * math.pi * i / seg, 2 * math.pi * (i + 1) / seg
        o1 = (cx + (ir + lw / 2) * math.cos(a1), cy + (ir + lw / 2) * math.sin(a1))
        o2 = (cx + (ir + lw / 2) * math.cos(a2), cy + (ir + lw / 2) * math.sin(a2))
        i1 = (cx + (ir - lw / 2) * math.cos(a1), cy + (ir - lw / 2) * math.sin(a1))
        i2 = (cx + (ir - lw / 2) * math.cos(a2), cy + (ir - lw / 2) * math.sin(a2))
        parts.append(ass_pts([i1, o1, o2, i2]))
    b = lw / 2.0
    parts.append(ass_pts([(cx - ir, cy - b), (cx + ir, cy - b), (cx + ir, cy + b), (cx - ir, cy + b)]))
    parts.append(ass_pts([(cx - b, cy), (cx - b, cy + ir), (cx + b, cy + ir), (cx + b, cy)]))
    parts.append(ass_circle(cx, cy, max(1.4, r * 0.14), 12))
    return badge, " ".join(parts)


def wm_ass_multi(host, segments, meta, size=(1280, 720)):
    """生成跨 1~N 个相邻片段连续拼接的行车信息水印 ASS 字幕:
    segments: [(fp, ss, dur), ...], 按输出时间轴依次衔接。
    无中文字体时返回 None; 片段无 SEI 遥测时退化为「时间 + 地点」。"""
    if not host._wm_font() or not segments:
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
        tel = host.telemetry_cached(fp) or {}
        frames = tel.get("frames") or []
        try:
            t0 = datetime.datetime.strptime(host._media_basename(fp)[:19], "%Y-%m-%d_%H-%M-%S")
        except ValueError:
            t0 = None
        seg_info.append((total_dur_f, total_dur_f + seg_dur, ss, t0, frames))
        ident = fp.cache_id if host._is_img(fp) else fp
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
    thr_w = max(ph * 2, int(round(wm_tw("100%", f_pill) + ppad)))
    thr_x = x - thr_w
    x = thr_x - gap8
    brk_w = max(ph * 2, int(round(wm_tw("刹车", f_pill) + ppad)))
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
    unit_w = int(round(wm_tw("km/h", f_unit) * 1.06)) + 2
    if not narrow:
        x -= unit_w + int(round(6 * s))
    num_right = x
    R = int(round(11 * s))
    wheel_gap = int(round(9 * s))
    x -= int(round(wm_tw("000", f_num))) + wheel_gap + R * 2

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
                 % (ts(dur), ass_pts([(0, 0), (W, 0), (W, bh), (0, bh)])))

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
        shape(a, b, C_THR, ass_rrect(thr_x, yc - ph / 2.0, thr_w, ph, ph / 2.0))
        txt(a, b, "WmP", 5, thr_x + thr_w / 2.0, yc, f_pill, C_WHITE, "%d%%" % thr)
        shape(a, b, C_BRK if brk else C_BRK_OFF, ass_rrect(brk_x, yc - ph / 2.0, brk_w, ph, ph / 2.0),
              "&H00&" if brk else "&H70&")
        txt(a, b, "WmP", 5, brk_x + brk_w / 2.0, yc, f_pill, C_WHITE if brk else C_SOFT, "刹车")
        shape(a, b, C_GEAR, ass_circle(gear_cx, yc, gr, 28))
        txt(a, b, "WmP", 5, gear_cx, yc, f_gear, C_WHITE, gear)

    # 转向灯单独按灯状态切段, 避免 0.1s 油门波动触发重复重绘并保持闪烁相位连续
    if not narrow:
        rt_path = ass_pts([(rtri_x, yc - tri * 0.62), (rtri_x, yc + tri * 0.62), (rtri_x + tri, yc)])
        lt_path = ass_pts([(ltri_x + tri, yc - tri * 0.62), (ltri_x + tri, yc + tri * 0.62), (ltri_x, yc)])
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
        nw = wm_tw(str(sp), f_num) * 1.04 + 1
        disc, glyph = ass_wheel(num_right - nw - wheel_gap - R, yc, R)
        shape(a, b, C_AP_ON if on else C_AP_OFF, disc, "&H00&" if on else "&H61&")
        shape(a, b, C_WHITE if on else C_AP_GLY, glyph, layer=2)
        txt(a, b, "Wm", 6, num_right, yc, f_num, C_WHITE, str(sp))
        if not narrow:
            txt(a, b, "Wm", 4, num_right + int(round(6 * s)), yc, f_unit, C_SOFT, "km/h")

    os.makedirs(host.RES_DIR, exist_ok=True)
    p = os.path.join(host.RES_DIR, "wm-%s.ass" % hashlib.md5(
        ("%s|%dx%d|ap12-s10-g0" % (";".join(sig_parts), W, H)).encode()).hexdigest()[:16])
    with open(p, "w", encoding="utf-8") as fo:
        fo.write("\n".join(lines) + "\n")
    return p
