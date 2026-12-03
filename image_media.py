"""Read-only zero-copy exFAT media index and stream reader over teslacam.img."""
import datetime
import hashlib
import json
import os
import re
import struct
import threading
import time

import exfat_volume

CATS = ("SentryClips", "SavedClips", "RecentClips")
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})-")
O_BINARY = getattr(os, "O_BINARY", 0)
_READY_CACHE_MAX = 4096
_META_CACHE_MAX = 512
_DIR_CACHE_MAX = 512


def dos_time(raw):
    """exFAT 32-bit DOS timestamp -> local epoch seconds."""
    if not raw:
        return 0
    sec = (raw & 0x1F) * 2
    minute = (raw >> 5) & 0x3F
    hour = (raw >> 11) & 0x1F
    day = (raw >> 16) & 0x1F
    month = (raw >> 21) & 0x0F
    year = ((raw >> 25) & 0x7F) + 1980
    try:
        return int(time.mktime((year, month, day, hour, minute, sec, 0, 0, -1)))
    except Exception:
        return 0


def _set_checksum(buf):
    cs = 0
    for i, b in enumerate(buf):
        if i in (2, 3):
            continue
        cs = ((cs << 15) | (cs >> 1)) & 0xFFFF
        cs = (cs + b) & 0xFFFF
    return cs


def _parse_mp4_boxes(read_at, size):
    """Verify MP4 has both mdat and moov boxes and extract mvhd duration if present."""
    media = False
    moov_range = None
    offset = 0
    for _ in range(128):
        if offset + 8 > size:
            break
        head = read_at(offset, 8)
        if len(head) != 8:
            return False, None
        length, kind = struct.unpack(">I4s", head)
        header = 8
        if length == 1:
            ext = read_at(offset + 8, 8)
            if len(ext) != 8:
                return False, None
            length = struct.unpack(">Q", ext)[0]
            header = 16
        elif length == 0:
            length = size - offset
        if length < header or offset + length > size:
            return False, None
        if kind == b"moov" and length >= header + 8:
            moov_range = (offset + header, offset + length)
        elif kind == b"mdat" and length > header:
            media = True
        if media and moov_range is not None:
            break
        offset += length
    if not (media and moov_range is not None):
        return False, None

    # Extract duration from moov -> mvhd (same formula as movie_duration).
    pos, end = moov_range
    duration = None
    for _ in range(128):
        if pos + 8 > end:
            break
        head = read_at(pos, 8)
        if len(head) != 8:
            break
        length, kind = struct.unpack(">I4s", head)
        header = 8
        if length == 1:
            ext = read_at(pos + 8, 8)
            if len(ext) != 8:
                break
            length = struct.unpack(">Q", ext)[0]
            header = 16
        elif length == 0:
            length = end - pos
        if length < header or pos + length > end:
            break
        if kind == b"mvhd":
            payload = pos + header
            ver = read_at(payload, 1)
            if ver in (b"\x00", b"\x01"):
                wide = ver == b"\x01"
                raw = read_at(payload + (20 if wide else 12), 12 if wide else 8)
                if len(raw) == (12 if wide else 8):
                    scale, count = struct.unpack(">IQ" if wide else ">II", raw)
                    if scale and 0 < count < (2 ** (64 if wide else 32) - 1):
                        duration = count / scale
            break
        pos += length
    return True, duration


def mp4_has_index(read_at, size):
    ok, _ = _parse_mp4_boxes(read_at, size)
    return ok


class ImageEntry:
    """Descriptor for one complete read-only file inside an exFAT USB image."""
    __slots__ = (
        "cat", "event", "name", "img_path", "img_ino", "vol_id",
        "size", "vdl", "mtime", "first_cluster", "no_fat_chain",
        "extents", "duration",
    )

    def __init__(self, cat, event, name, img_path, img_ino, vol_id,
                 size, vdl, mtime, first_cluster, no_fat_chain, extents, duration=None):
        self.cat = cat
        self.event = event
        self.name = name
        self.img_path = img_path
        self.img_ino = img_ino
        self.vol_id = vol_id
        self.size = size
        self.vdl = vdl
        self.mtime = mtime
        self.first_cluster = first_cluster
        self.no_fat_chain = no_fat_chain
        self.extents = extents
        self.duration = duration

    @property
    def mtime_ns(self):
        return int(self.mtime) * 1_000_000_000

    @property
    def is_contiguous(self):
        return len(self.extents) == 1

    @property
    def revision(self):
        return "img:%s:%d:%d:%d" % (self.vol_id[:12], self.first_cluster, self.size, self.mtime)

    @property
    def cache_id(self):
        return "img|%s|%s/%s/%s|%d|%d" % (
            self.vol_id[:16], self.cat, self.event, self.name, self.size, self.first_cluster
        )

    @property
    def url(self):
        return "/media/%s/%s/%s" % (self.cat, self.event, self.name)

    def _identity(self):
        return (self.cat, self.event, self.name, self.vol_id, self.first_cluster, self.size, self.mtime)

    def __hash__(self):
        return hash(self._identity())

    def __eq__(self, other):
        return isinstance(other, ImageEntry) and self._identity() == other._identity()

    def subfile_uri(self):
        if not self.is_contiguous:
            return None
        start, length = self.extents[0]
        return "subfile,,start,%d,end,%d,,:%s" % (start, start + length, self.img_path)

    def __repr__(self):
        return "<ImageEntry %s/%s/%s size=%d runs=%d>" % (
            self.cat, self.event, self.name, self.size, len(self.extents)
        )


def _read_extents(fd, extents, total_size, offset, count):
    """Read [offset, offset+count) across coalesced (abs_off, length) extents."""
    if offset < 0 or count <= 0 or offset >= total_size:
        return b""
    remain = min(count, total_size - offset)
    out = bytearray()
    cur = 0
    for ext_off, ext_len in extents:
        ext_end = cur + ext_len
        if offset < ext_end:
            delta = max(0, offset - cur)
            take = min(remain, ext_len - delta)
            chunk = exfat_volume.pread(fd, take, ext_off + delta)
            if not chunk:
                break
            out.extend(chunk)
            offset += len(chunk)
            remain -= len(chunk)
            if remain <= 0 or len(chunk) < take:
                break
        cur = ext_end
    return bytes(out)


class ImageStream:
    """Thread-safe random-access file-like reader over an ImageEntry."""

    def __init__(self, entry):
        self.entry = entry
        self.fd = os.open(entry.img_path, os.O_RDONLY | O_BINARY)
        try:
            st = os.fstat(self.fd)
            if st.st_ino != entry.img_ino:
                raise FileNotFoundError("镜像已更换")
        except BaseException:
            os.close(self.fd)
            self.fd = -1
            raise
        self._pos = 0

    def seek(self, offset, whence=os.SEEK_SET):
        if whence == os.SEEK_SET:
            target = offset
        elif whence == os.SEEK_CUR:
            target = self._pos + offset
        elif whence == os.SEEK_END:
            target = self.entry.size + offset
        else:
            raise ValueError("invalid whence")
        if target < 0:
            raise OSError("negative seek")
        self._pos = target
        return self._pos

    def tell(self):
        return self._pos

    def pread(self, offset, count):
        if self.fd < 0:
            raise ValueError("I/O operation on closed stream")
        return _read_extents(self.fd, self.entry.extents, self.entry.size, offset, count)

    def read(self, size=-1):
        if self.fd < 0:
            raise ValueError("I/O operation on closed stream")
        if size is None or size < 0:
            size = max(0, self.entry.size - self._pos)
        if size == 0 or self._pos >= self.entry.size:
            return b""
        data = _read_extents(self.fd, self.entry.extents, self.entry.size, self._pos, size)
        self._pos += len(data)
        return data

    def close(self):
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class _ExFatScanner:
    """Short-lived read-only scanner over an already-opened image fd."""

    def __init__(self, fd, volume, dir_cache=None):
        self.fd = fd
        self.volume = volume
        self.vol_id = volume.get("identity", "")
        self._dir_cache = dir_cache
        self.bps = volume["bps"]
        self.csz = self.bps * volume["spc"]
        self.cl_cnt = volume["cl_cnt"]
        self.root_cl = volume["root_cl"]
        self.heap_byte = volume["heap_off"] * self.bps
        active_fat = volume["fat_off"]
        if volume["num_fats"] > 1 and (volume["flags"] & 0x1):
            active_fat += volume["fat_len"]
        self.fat_byte = active_fat * self.bps
        self.base_off = volume["offset"]
        self.vol_len = volume["length"]
        self._fat_cache = {}

    def _fat_next(self, cluster):
        block = cluster >> 10  # 1024 entries = 4096 bytes per cached FAT page
        page = self._fat_cache.get(block)
        if page is None:
            off = self.fat_byte + block * 4096
            take = min(4096, max(0, self.vol_len - off))
            page = exfat_volume.read_volume(self.fd, self.volume, take, off) if take > 0 else b""
            self._fat_cache[block] = page
        pos = (cluster & 1023) * 4
        if pos + 4 > len(page):
            return 0xFFFFFFFF
        return struct.unpack_from("<I", page, pos)[0]

    def _cluster_abs(self, cluster):
        return self.base_off + self.heap_byte + (cluster - 2) * self.csz

    def _read_cluster(self, cluster):
        if not 2 <= cluster < self.cl_cnt + 2:
            return b""
        off = self.heap_byte + (cluster - 2) * self.csz
        if off + self.csz > self.vol_len:
            return b""
        return exfat_volume.read_volume(self.fd, self.volume, self.csz, off)

    def _chain(self, first, limit):
        if first < 2:
            return []
        out = []
        c = first
        hi = self.cl_cnt + 2
        while 2 <= c < hi and len(out) < limit:
            out.append(c)
            nxt = self._fat_next(c)
            if nxt >= 0xFFFFFFF7 or nxt < 2 or nxt == c:
                break
            c = nxt
        return out

    def extents_for(self, first, size, no_fat_chain):
        """Return coalesced tuple of (abs_byte_offset, byte_length) covering size."""
        n = (size + self.csz - 1) // self.csz
        if n <= 0 or first < 2:
            return ()
        hi = self.cl_cnt + 2
        if no_fat_chain:
            if first + n > hi:
                return ()
            start = self._cluster_abs(first)
            if start + size > self.base_off + self.vol_len:
                return ()
            return ((start, size),)
        clusters = self._chain(first, n)
        if len(clusters) < n:
            return ()
        runs = []
        remain = size
        run_start = clusters[0]
        run_len = 1
        for c in clusters[1:]:
            if c == run_start + run_len:
                run_len += 1
            else:
                byte_len = min(remain, run_len * self.csz)
                runs.append((self._cluster_abs(run_start), byte_len))
                remain -= byte_len
                run_start = c
                run_len = 1
        if remain > 0:
            runs.append((self._cluster_abs(run_start), min(remain, run_len * self.csz)))
        for off, ln in runs:
            if off + ln > self.base_off + self.vol_len:
                return ()
        return tuple(runs)

    def list_dir(self, cluster, size=0, no_fat_chain=False):
        if size > 0:
            n = min(256, (size + self.csz - 1) // self.csz)
            if no_fat_chain:
                clusters = list(range(cluster, min(cluster + n, self.cl_cnt + 2)))
            else:
                clusters = self._chain(cluster, n)
        else:
            clusters = self._chain(cluster, 256)
        data = b"".join(self._read_cluster(c) for c in clusters)
        dkey = None
        if self._dir_cache is not None:
            dkey = (self.vol_id, cluster, len(data), hashlib.blake2b(data, digest_size=16).digest())
            cached_dir = self._dir_cache.get(dkey)
            if cached_dir is not None:
                return cached_dir
        entries = []
        i = 0
        total = len(data)
        while i + 32 <= total:
            et = data[i]
            if et == 0x00:
                break
            if et != 0x85:
                i += 32
                continue
            sec_count = data[i + 1]
            set_end = i + 32 * (1 + sec_count)
            if sec_count < 2 or set_end > total:
                break
            raw = data[i:set_end]
            ok = _set_checksum(raw) == struct.unpack_from("<H", raw, 2)[0]
            attrs = struct.unpack_from("<H", raw, 4)[0]
            mtime = dos_time(struct.unpack_from("<I", raw, 12)[0])
            name = ""
            first = size_ = vdl = 0
            no_chain = False
            for j in range(sec_count):
                sec = raw[32 * (1 + j):32 * (2 + j)]
                st = sec[0]
                if st == 0xC0:
                    flags = sec[1]
                    vdl = struct.unpack_from("<Q", sec, 8)[0]
                    first = struct.unpack_from("<I", sec, 20)[0]
                    size_ = struct.unpack_from("<Q", sec, 24)[0]
                    no_chain = bool(flags & 0x02)
                elif st == 0xC1:
                    name += sec[2:32].decode("utf-16-le", "ignore")
            name = name.split("\x00")[0]
            if not name or name in (".", ".."):
                i = set_end
                continue
            entries.append((name, bool(attrs & 0x10), first, size_, vdl, mtime, no_chain, ok))
            i = set_end
        out = tuple(entries)
        if dkey is not None:
            self._dir_cache[dkey] = out
        return out

    @staticmethod
    def find(entries, name):
        low = name.lower()
        for item in entries:
            if item[0].lower() == low:
                return item
        return None


class ImageIndex:
    """Thread-safe cached directory & readiness index over teslacam.img."""

    def __init__(self, img_path_fn, busy_fn=None, mounted_fn=None, ttl=1.0):
        self._img_path_fn = img_path_fn if callable(img_path_fn) else (lambda: img_path_fn)
        self._busy_fn = busy_fn or (lambda: False)
        self._mounted_fn = mounted_fn or (lambda: False)
        self.ttl = ttl
        self._lock = threading.RLock()
        self._refresh_cond = threading.Condition(self._lock)
        self._refreshing = False
        self._refresh_gen = 0
        self._last_refresh_ok = False
        self._checked_at = 0.0
        self._img_sig = None
        self._vol_id = ""
        self._img_ino = 0
        self._cats = {c: {} for c in CATS}
        self._ready_cache = {}
        self._meta_cache = {}
        self._dir_cache = {}

    def invalidate(self):
        with self._lock:
            self._checked_at = 0.0
            self._img_sig = None

    def _clear_locked(self):
        self._cats = {c: {} for c in CATS}
        self._vol_id = ""
        self._img_ino = 0
        self._img_sig = None

    def _trim_caches_locked(self):
        if len(self._ready_cache) > _READY_CACHE_MAX:
            for k in list(self._ready_cache.keys())[:len(self._ready_cache) - _READY_CACHE_MAX // 2]:
                self._ready_cache.pop(k, None)
        if len(self._meta_cache) > _META_CACHE_MAX:
            for k in list(self._meta_cache.keys())[:len(self._meta_cache) - _META_CACHE_MAX // 2]:
                self._meta_cache.pop(k, None)
        if len(self._dir_cache) > _DIR_CACHE_MAX:
            for k in list(self._dir_cache.keys())[:len(self._dir_cache) - _DIR_CACHE_MAX // 2]:
                self._dir_cache.pop(k, None)

    def refresh(self, force=False):
        if self._busy_fn() or self._mounted_fn():
            with self._lock:
                self._clear_locked()
            return False
        img_path = self._img_path_fn()
        if not img_path:
            return False
        try:
            st = os.stat(img_path)
        except OSError:
            with self._lock:
                self._clear_locked()
            return False
        sig = (img_path, st.st_ino, st.st_size, st.st_mtime_ns)
        now = time.monotonic()
        with self._refresh_cond:
            if not force:
                if self._vol_id and now - self._checked_at < self.ttl:
                    return True
                if sig == self._img_sig and self._vol_id and now - self._checked_at < 15.0:
                    return True
            # Single-flight coalescing: only one thread scans teslacam.img at a time;
            # concurrent callers wait on the leader and share the freshly-built index.
            while self._refreshing:
                gen = self._refresh_gen
                self._refresh_cond.wait(timeout=30.0)
                if self._refresh_gen != gen:
                    if not force or self._checked_at >= now:
                        return self._last_refresh_ok
            now2 = time.monotonic()
            if not force:
                if self._vol_id and now2 - self._checked_at < self.ttl:
                    return True
                if sig == self._img_sig and self._vol_id and now2 - self._checked_at < 15.0:
                    return True
            self._refreshing = True
            ready_cache = dict(self._ready_cache)
            meta_cache = dict(self._meta_cache)
            dir_cache = dict(self._dir_cache)

        fd = -1
        ok = False
        try:
            fd = os.open(img_path, os.O_RDONLY | O_BINARY)
            fst = os.fstat(fd)
            volume = exfat_volume.detect_volume(fd)
            vol_id = volume["identity"]
            scanner = _ExFatScanner(fd, volume, dir_cache=dir_cache)
            root = scanner.list_dir(scanner.root_cl)
            cam = scanner.find(root, "TeslaCam")
            new_cats = {c: {} for c in CATS}
            if cam and cam[1]:
                cat_list = scanner.list_dir(cam[2], cam[3], cam[6])
                for cat in CATS:
                    cdir = scanner.find(cat_list, cat)
                    if not cdir or not cdir[1]:
                        continue
                    cat_map = new_cats[cat]
                    if cat == "RecentClips":
                        for name, is_dir, first, size, vdl, mtime, nfc, valid in scanner.list_dir(cdir[2], cdir[3], cdir[6]):
                            if is_dir or not valid or size <= 0 or vdl < size or not name.lower().endswith(".mp4"):
                                continue
                            m = TS_RE.match(name)
                            if not m:
                                continue
                            event = m.group(1)
                            extents = scanner.extents_for(first, size, nfc)
                            if not extents:
                                continue
                            rkey = (vol_id, first, size, vdl, mtime)
                            cached = ready_cache.get(rkey)
                            if cached is None:
                                cached = _parse_mp4_boxes(
                                    lambda off, cnt, _e=extents, _s=size: _read_extents(fd, _e, _s, off, cnt),
                                    size,
                                )
                                ready_cache[rkey] = cached
                            if not cached[0]:
                                continue
                            ev = cat_map.setdefault(event, {"videos": {}, "meta": {}})
                            ev["videos"][name] = ImageEntry(
                                cat, event, name, img_path, fst.st_ino, vol_id,
                                size, vdl, mtime, first, nfc, extents, duration=cached[1],
                            )
                    else:
                        for ev_name, is_dir, ev_cl, ev_sz, _, _, ev_nfc, ev_ok in scanner.list_dir(cdir[2], cdir[3], cdir[6]):
                            if not is_dir or not ev_ok:
                                continue
                            vids = {}
                            meta = {}
                            meta_entry = None
                            thumb_entry = None
                            for name, f_dir, first, size, vdl, mtime, nfc, valid in scanner.list_dir(ev_cl, ev_sz, ev_nfc):
                                if f_dir or not valid or size <= 0:
                                    continue
                                low = name.lower()
                                if low == "event.json" and size <= 65536:
                                    extents = scanner.extents_for(first, size, nfc)
                                    if extents:
                                        meta_entry = ImageEntry(
                                            cat, ev_name, name, img_path, fst.st_ino, vol_id,
                                            size, vdl, mtime, first, nfc, extents,
                                        )
                                    mkey = (vol_id, first, size, mtime)
                                    cached_meta = meta_cache.get(mkey)
                                    if cached_meta is None:
                                        if extents:
                                            raw = _read_extents(fd, extents, size, 0, size)
                                            try:
                                                parsed = json.loads(raw.decode("utf-8", errors="ignore"))
                                                cached_meta = parsed if isinstance(parsed, dict) else {}
                                            except Exception:
                                                cached_meta = {}
                                        else:
                                            cached_meta = {}
                                        meta_cache[mkey] = cached_meta
                                    meta = cached_meta
                                elif low == "thumb.png" and size <= 2 * 1024 * 1024 and vdl >= size:
                                    extents = scanner.extents_for(first, size, nfc)
                                    if extents:
                                        thumb_entry = ImageEntry(
                                            cat, ev_name, name, img_path, fst.st_ino, vol_id,
                                            size, vdl, mtime, first, nfc, extents,
                                        )
                                elif low.endswith(".mp4") and vdl >= size:
                                    extents = scanner.extents_for(first, size, nfc)
                                    if not extents:
                                        continue
                                    rkey = (vol_id, first, size, vdl, mtime)
                                    cached = ready_cache.get(rkey)
                                    if cached is None:
                                        cached = _parse_mp4_boxes(
                                            lambda off, cnt, _e=extents, _s=size: _read_extents(fd, _e, _s, off, cnt),
                                            size,
                                        )
                                        ready_cache[rkey] = cached
                                    if not cached[0]:
                                        continue
                                    vids[name] = ImageEntry(
                                        cat, ev_name, name, img_path, fst.st_ino, vol_id,
                                        size, vdl, mtime, first, nfc, extents, duration=cached[1],
                                    )
                            if vids:
                                cat_map[ev_name] = {
                                    "videos": vids, "meta": meta,
                                    "meta_entry": meta_entry, "thumb_entry": thumb_entry,
                                }
            with self._refresh_cond:
                if self._busy_fn() or self._mounted_fn():
                    self._clear_locked()
                    ok = False
                else:
                    self._cats = new_cats
                    self._vol_id = vol_id
                    self._img_ino = fst.st_ino
                    self._img_sig = (img_path, fst.st_ino, fst.st_size, fst.st_mtime_ns)
                    self._checked_at = time.monotonic()
                    self._ready_cache.update(ready_cache)
                    self._meta_cache.update(meta_cache)
                    self._dir_cache.update(dir_cache)
                    self._trim_caches_locked()
                    ok = True
        except (OSError, ValueError):
            with self._refresh_cond:
                self._clear_locked()
                self._checked_at = time.monotonic()
                ok = False
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            with self._refresh_cond:
                self._refreshing = False
                self._refresh_gen += 1
                self._last_refresh_ok = ok
                self._refresh_cond.notify_all()
        return ok

    def list_category(self, cat, event=None, force=False):
        if cat not in CATS:
            return {}
        self.refresh(force=force)
        with self._lock:
            cmap = self._cats.get(cat) or {}
            if event is not None:
                item = cmap.get(event)
                if not item:
                    return {}
                return {event: {
                    "videos": dict(item["videos"]),
                    "meta": dict(item["meta"]),
                    "meta_entry": item.get("meta_entry"),
                    "thumb_entry": item.get("thumb_entry"),
                }}
            return {k: {
                "videos": dict(v["videos"]),
                "meta": dict(v["meta"]),
                "meta_entry": v.get("meta_entry"),
                "thumb_entry": v.get("thumb_entry"),
            } for k, v in cmap.items()}

    def get_event_files(self, cat, event):
        info = self.list_category(cat, event=event).get(event)
        return dict(info["videos"]) if info else {}

    def get_event_meta(self, cat, event):
        info = self.list_category(cat, event=event).get(event)
        return dict(info["meta"]) if info else {}

    def get_event_meta_entry(self, cat, event):
        info = self.list_category(cat, event=event).get(event)
        return info.get("meta_entry") if info else None

    def get_event_thumb(self, cat, event, max_bytes=2 * 1024 * 1024):
        """Read Tesla's event thumb.png directly from the USB exFAT image (even before MP4s finish)."""
        if cat not in CATS or cat == "RecentClips" or not event:
            return None
        if self._busy_fn() or self._mounted_fn():
            return None
        with self._lock:
            item = (self._cats.get(cat) or {}).get(event)
            entry = item.get("thumb_entry") if item else None
        if isinstance(entry, ImageEntry) and 0 < entry.size <= max_bytes and self.verify_entry(entry):
            try:
                with ImageStream(entry) as src:
                    data = src.read(max_bytes + 1)
                if data and len(data) == entry.size:
                    return data
            except OSError:
                pass
        img_path = self._img_path_fn()
        if not img_path or not os.path.isfile(img_path):
            return None
        fd = -1
        try:
            fd = os.open(img_path, os.O_RDONLY | O_BINARY)
            volume = exfat_volume.detect_volume(fd)
            scanner = _ExFatScanner(fd, volume)
            root = scanner.list_dir(scanner.root_cl)
            cam = scanner.find(root, "TeslaCam")
            if not cam or not cam[1]:
                return None
            cat_list = scanner.list_dir(cam[2], cam[3], cam[6])
            cdir = scanner.find(cat_list, cat)
            if not cdir or not cdir[1]:
                return None
            ev_list = scanner.list_dir(cdir[2], cdir[3], cdir[6])
            edir = scanner.find(ev_list, event)
            if not edir or not edir[1]:
                return None
            for fname, f_dir, first, size, vdl, _mtime, nfc, valid in scanner.list_dir(edir[2], edir[3], edir[6]):
                if f_dir or not valid or size <= 0 or size > max_bytes or vdl < size:
                    continue
                if fname.lower() == "thumb.png":
                    extents = scanner.extents_for(first, size, nfc)
                    if not extents:
                        return None
                    data = _read_extents(fd, extents, size, 0, size)
                    return data if len(data) == size else None
            return None
        except (OSError, ValueError):
            return None
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def scan_event_metas(self, cats=("SentryClips", "SavedClips")):
        """Lightweight read-only scan of TeslaCam/<cat>/<event>/event.json directly from USB image.
        Returns {cat: {ev_name: {'meta': dict, 'mtime': int, 'newest_mtime': int, 'video_count': int}}}
        or None if the USB image is unavailable/busy/mounted.
        Skips MP4 box parsing and RecentClips so 5s polling stays fast and low-overhead."""
        if self._busy_fn() or self._mounted_fn():
            return None
        img_path = self._img_path_fn()
        if not img_path or not os.path.isfile(img_path):
            return None
        result = {c: {} for c in cats if c in CATS and c != "RecentClips"}
        if not result:
            return result
        fd = -1
        try:
            fd = os.open(img_path, os.O_RDONLY | O_BINARY)
            volume = exfat_volume.detect_volume(fd)
            vol_id = volume["identity"]
            with self._lock:
                meta_cache = dict(self._meta_cache)
                dir_cache = dict(self._dir_cache)
            scanner = _ExFatScanner(fd, volume, dir_cache=dir_cache)
            root = scanner.list_dir(scanner.root_cl)
            cam = scanner.find(root, "TeslaCam")
            if not cam or not cam[1]:
                return result
            cat_list = scanner.list_dir(cam[2], cam[3], cam[6])
            new_meta_cache = {}
            for cat in result:
                cdir = scanner.find(cat_list, cat)
                if not cdir or not cdir[1]:
                    continue
                cmap = result[cat]
                for ev_name, is_dir, ev_cl, ev_sz, _, ev_mtime, ev_nfc, ev_ok in scanner.list_dir(cdir[2], cdir[3], cdir[6]):
                    if not is_dir or not ev_ok:
                        continue
                    meta = None
                    meta_mtime = 0
                    newest_mtime = ev_mtime or 0
                    video_count = 0
                    has_thumb = False
                    for fname, f_dir, first, size, vdl, mtime, nfc, valid in scanner.list_dir(ev_cl, ev_sz, ev_nfc):
                        if f_dir or not valid or size <= 0:
                            continue
                        if mtime > newest_mtime:
                            newest_mtime = mtime
                        low = fname.lower()
                        if low == "event.json" and size <= 65536 and vdl >= size:
                            meta_mtime = mtime
                            mkey = (vol_id, first, size, mtime)
                            cached_meta = meta_cache.get(mkey)
                            if cached_meta is None:
                                extents = scanner.extents_for(first, size, nfc)
                                if extents:
                                    raw = _read_extents(fd, extents, size, 0, size)
                                    try:
                                        parsed = json.loads(raw.decode("utf-8", errors="ignore"))
                                        cached_meta = parsed if isinstance(parsed, dict) else {}
                                    except Exception:
                                        cached_meta = {}
                                else:
                                    cached_meta = {}
                            if cached_meta:
                                new_meta_cache[mkey] = cached_meta
                                meta = cached_meta
                        elif low == "thumb.png" and size <= 2 * 1024 * 1024 and vdl >= size:
                            has_thumb = True
                        elif low.endswith(".mp4") and vdl >= size:
                            video_count += 1
                    if meta:
                        cmap[ev_name] = {
                            "meta": dict(meta),
                            "mtime": meta_mtime or newest_mtime,
                            "newest_mtime": newest_mtime,
                            "video_count": video_count,
                            "has_thumb": has_thumb,
                        }
            if new_meta_cache or dir_cache:
                with self._lock:
                    if new_meta_cache:
                        self._meta_cache.update(new_meta_cache)
                    self._dir_cache.update(dir_cache)
                    self._trim_caches_locked()
            return result
        except (OSError, ValueError):
            return None
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def get_file(self, cat, event, filename):
        if cat not in CATS:
            return None
        if not (self._busy_fn() or self._mounted_fn()):
            img_path = self._img_path_fn()
            if img_path:
                try:
                    st = os.stat(img_path)
                    sig = (img_path, st.st_ino, st.st_size, st.st_mtime_ns)
                    now = time.monotonic()
                    with self._lock:
                        same_img = self._img_sig is not None and self._img_sig[:3] == sig[:3]
                        hit_ttl = 60.0 if (sig == self._img_sig or cat != "RecentClips") else 15.0
                        if self._vol_id and same_img and now - self._checked_at < hit_ttl:
                            ev = (self._cats.get(cat) or {}).get(event)
                            found = ev["videos"].get(filename) if ev else None
                            if found is not None:
                                return found
                except OSError:
                    pass
        self.refresh(force=False)
        with self._lock:
            ev = (self._cats.get(cat) or {}).get(event)
            found = ev["videos"].get(filename) if ev else None
            stale = time.monotonic() - self._checked_at >= 0.25
        if found is None and stale:
            self.refresh(force=True)
            with self._lock:
                ev = (self._cats.get(cat) or {}).get(event)
                found = ev["videos"].get(filename) if ev else None
        return found

    def verify_entry(self, entry):
        """Fast check that the underlying image & exFAT volume identity are unchanged."""
        if not isinstance(entry, ImageEntry):
            return False
        if self._busy_fn() or self._mounted_fn():
            return False
        fd = -1
        try:
            fd = os.open(entry.img_path, os.O_RDONLY | O_BINARY)
            st = os.fstat(fd)
            if st.st_ino != entry.img_ino:
                self.invalidate()
                return False
            vol = exfat_volume.detect_volume(fd)
            if vol["identity"] != entry.vol_id:
                self.invalidate()
                return False
            return True
        except (OSError, ValueError):
            self.invalidate()
            return False
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def copy_to_file(self, entry, dest_path):
        """Atomically copy an ImageEntry to a regular archive file."""
        if not self.verify_entry(entry):
            raise FileNotFoundError("镜像卷已变更或不可用")
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        tmp = dest_path + ".%d.part" % os.getpid()
        written = 0
        try:
            with ImageStream(entry) as src, open(tmp, "wb") as dst:
                while True:
                    chunk = src.read(262144)
                    if not chunk:
                        break
                    dst.write(chunk)
                    written += len(chunk)
                if written != entry.size:
                    raise IOError("镜像读取不完整 %d/%d" % (written, entry.size))
                dst.flush()
                os.fsync(dst.fileno())
            if not self.verify_entry(entry):
                raise IOError("复制期间镜像卷发生变更")
            if entry.mtime > 0:
                try:
                    os.utime(tmp, (entry.mtime, entry.mtime))
                except OSError:
                    pass
            os.replace(tmp, dest_path)
            return written
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
