"""Shared storage budgets and durable settings; USB is integer GiB, archive supports 0.1 GiB precision."""
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

GIB = 1 << 30
MIB = 1 << 20
CACHE_GIB = 0
DEFAULT_CARD_FREE_MIN_MIB = 512
INTERNAL_OS_RESERVE_GIB = 8
STORAGE_MODES = ('card', 'internal', 'hybrid')
POOL_NAMES = ('card', 'internal')
ROLE_KEYS = ('img', 'archive', 'cache')
FIELDS = ('archive_gib', 'drive_gib', 'free_min_gib', 'free_target_gib')
POLICY_FIELDS = ('archive_sentry', 'archive_saved', 'archive_recent')
_BUDGET_TOLERANCE_BYTES = 65536


def _clean_gib(value):
    rounded = round(float(value), 1)
    if abs(rounded - round(rounded)) <= 1e-9:
        return int(round(rounded))
    return rounded


def budget_gib_tenths(budget_bytes):
    """Floor available bytes to exact 0.1 GiB so dragging to 100% leaves 0.0 GB unallocated without overflow."""
    tenths = (max(0, int(budget_bytes)) * 10) // GIB
    return _clean_gib(tenths / 10.0)


def normalize_storage_layout(storage_mode='card', roles=None):
    """Normalize storage_mode ('card'|'internal'|'hybrid') and 3 role targets ('img'|'archive'|'cache')."""
    mode = str(storage_mode or 'card').strip().lower()
    if mode == 'local':
        mode = 'internal'
    if mode not in STORAGE_MODES:
        raise ValueError('无效的存储模式（支持 card / internal / hybrid）')
    if mode == 'card':
        return 'card', {'img': 'card', 'archive': 'card', 'cache': 'card'}
    if mode == 'internal':
        return 'internal', {'img': 'internal', 'archive': 'internal', 'cache': 'internal'}
    src = roles if isinstance(roles, dict) else {}
    defaults_map = {'img': 'internal', 'archive': 'card', 'cache': 'internal'}
    norm = {}
    for key in ROLE_KEYS:
        val = str(src.get(key) or defaults_map[key]).strip().lower()
        if val not in POOL_NAMES:
            raise ValueError(f'无效的存储位置（{key}={val}），仅支持 internal 或 card')
        norm[key] = val
    uniq = set(norm.values())
    if uniq == {'internal'}:
        return 'internal', norm
    if uniq == {'card'}:
        return 'card', norm
    return 'hybrid', norm


def settings_path():
    return Path(os.environ.get('TSF_STORAGE_SETTINGS') or
                Path(__file__).resolve().with_name('storage.json'))


def _env_gib(name, fallback):
    raw = os.environ.get(name)
    if raw is None or raw == '':
        return fallback
    try:
        val = float(raw)
        if math.isnan(val) or math.isinf(val) or val < 0:
            return fallback
        return _clean_gib(val)
    except ValueError:
        return fallback


def defaults():
    return dict(archive_gib=_env_gib('TSF_ARCHIVE_TOTAL_GB', 34),
                drive_gib=_env_gib('TSF_DRIVE_MAX_GB', 12),
                free_min_gib=0,
                free_target_gib=0)


def policy_defaults():
    return dict(archive_sentry=True,
                archive_saved=True,
                archive_recent=os.environ.get('TSF_ARCHIVE_RECENT', '0') == '1')


def validate_policy(policy):
    if not isinstance(policy, dict):
        raise ValueError('归档策略参数无效')
    if 'archive_drive' in policy and policy['archive_drive'] is not True:
        raise ValueError('行车记录必须保存到归档区，不支持关闭')
    allowed = set(POLICY_FIELDS) | {'archive_drive'}
    if not set(policy).issubset(allowed):
        raise ValueError('归档策略参数无效')
    result = policy_defaults()
    for name in POLICY_FIELDS:
        if name in policy:
            if not isinstance(policy[name], bool):
                raise ValueError('归档开关参数须为布尔值')
            result[name] = policy[name]
    return result


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return float(value)


def _is_tenth_step(value):
    return abs(round(value * 10.0) - value * 10.0) <= 1e-6


def validate_values(values, usb_gib):
    if not isinstance(values, dict) or not {'archive_gib', 'drive_gib'}.issubset(values):
        raise ValueError('存储参数不完整')
    extra = set(values) - set(FIELDS)
    if not extra.issubset(set(POLICY_FIELDS)):
        raise ValueError('存储参数不完整')
    if extra:
        validate_policy({name: values[name] for name in extra})

    usb_num = _finite_number(usb_gib)
    if usb_num is None or int(usb_num) != usb_num or not 1 <= usb_num <= 128:
        raise ValueError('U 盘容量须为 1～128 的整数 GiB')

    cleaned = {}
    for name in ('archive_gib', 'drive_gib'):
        num = _finite_number(values.get(name))
        if num is None or not 1.0 <= num <= 4096.0 or not _is_tenth_step(num):
            raise ValueError('归档容量须为 ≥ 1 GiB 的有效数值（最小步进 0.1 GiB）')
        cleaned[name] = _clean_gib(num)

    for name in ('free_min_gib', 'free_target_gib'):
        raw = values.get(name, 0)
        num = _finite_number(raw)
        if num is None or not 0.0 <= num <= 4096.0 or not _is_tenth_step(num):
            raise ValueError('预留空间须为 ≥ 0 GiB 的有效数值（最小步进 0.1 GiB）')
        cleaned[name] = _clean_gib(num)

    if cleaned['drive_gib'] > cleaned['archive_gib'] + 1e-9:
        raise ValueError('行车记录容量不能超过归档总容量')
    if cleaned['free_min_gib'] > cleaned['free_target_gib'] + 1e-9:
        raise ValueError('最低空闲空间不能超过安全预留空间')
    return cleaned


def required_bytes(values, usb_gib, cache_gib=CACHE_GIB):
    total_gib = float(usb_gib) + float(values['archive_gib']) + float(cache_gib) + float(values.get('free_target_gib', 0))
    return int(round(total_gib * GIB))


def _nonneg_gib(value, fallback=0, limit=4096.0):
    num = _finite_number(value)
    if num is None or num < 0:
        num = _finite_number(fallback)
    if num is None or num < 0:
        return 0
    return _clean_gib(max(0.0, min(limit, round(num, 1))))


def load(path=None):
    values = defaults()
    try:
        saved = json.loads(Path(path or settings_path()).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return values
    return validate_values(saved, 1)


def load_runtime_limits(path=None):
    """Load limits for background cleanup without silently tightening legacy 0 ('unlimited') caps."""
    fallback = defaults()
    try:
        raw = Path(path or settings_path()).read_text(encoding='utf-8')
    except FileNotFoundError:
        saved = fallback
    else:
        try:
            saved = json.loads(raw)
        except ValueError as exc:
            raise ValueError('存储配置文件格式损坏') from exc
        if not isinstance(saved, dict):
            raise ValueError('存储配置文件格式损坏')
    try:
        return validate_values(saved, 1)
    except ValueError:
        pass

    result = {}
    for name in ('archive_gib', 'drive_gib'):
        num = _finite_number(saved.get(name))
        if num is None or num < 0:
            num = _finite_number(fallback.get(name))
        if num is None or num <= 0:
            result[name] = 0
        else:
            result[name] = _clean_gib(max(1.0, min(4096.0, round(num, 1))))
    if result['archive_gib'] > 0 and result['drive_gib'] > result['archive_gib']:
        result['drive_gib'] = result['archive_gib']
    result['free_min_gib'] = _nonneg_gib(saved.get('free_min_gib'), fallback.get('free_min_gib', 0))
    result['free_target_gib'] = _nonneg_gib(saved.get('free_target_gib'), fallback.get('free_target_gib', 0))
    if result['free_min_gib'] > result['free_target_gib']:
        result['free_target_gib'] = result['free_min_gib']
    return result


def normalize_for_disk(saved, disk, corrupt=False):
    """Normalize legacy or out-of-range storage values into safe valid GiB quotas within disk budget."""
    fallback = defaults()
    src = saved if isinstance(saved, dict) else {}
    usb_gib = max(1, min(128, int(round(max(0, disk.get('usb_bytes', 0)) / GIB)) or 1))
    pools = disk.get('pools') if isinstance(disk, dict) else None
    roles = disk.get('roles') if isinstance(disk, dict) else None
    if isinstance(pools, dict) and isinstance(roles, dict) and roles.get('archive') in pools:
        arc_pool_name = roles['archive']
        arc_pool = pools[arc_pool_name]
        usb_on_arc = usb_gib if roles.get('img') == arc_pool_name else 0
        cache_gib = max(0, float(arc_pool.get('cache_gib', CACHE_GIB if roles.get('cache') == arc_pool_name else 0)))
        budget_gib = max(1.0, budget_gib_tenths(arc_pool.get('budget_bytes', 0)))
    else:
        usb_on_arc = usb_gib
        cache_gib = max(0, float(disk.get('cache_gib', CACHE_GIB)))
        budget_gib = max(1.0, budget_gib_tenths(disk.get('budget_bytes', 0)))
    used_drive_gib = _clean_gib(math.ceil(max(0, disk.get('drive_bytes', 0)) * 10 / GIB) / 10.0)

    free_min = _nonneg_gib(src.get('free_min_gib'), fallback.get('free_min_gib', 0))
    free_target = _nonneg_gib(src.get('free_target_gib'), fallback.get('free_target_gib', 0))
    if free_min > free_target:
        free_target = free_min
    max_reserve = _clean_gib(max(0.0, round(budget_gib - usb_on_arc - cache_gib - 1.0, 1)))
    if free_target > max_reserve:
        free_target = max_reserve
    if free_min > free_target:
        free_min = free_target

    max_archive = _clean_gib(max(1.0, min(4096.0, round(budget_gib - usb_on_arc - cache_gib - free_target, 1))))
    raw_archive = _finite_number(src.get('archive_gib'))
    if raw_archive is not None and raw_archive >= 1.0:
        archive_gib = _clean_gib(max(1.0, min(max_archive, round(raw_archive, 1))))
    else:
        # Legacy 0 ('unlimited') or missing archive_gib maps to all remaining headroom.
        archive_gib = max_archive

    raw_drive = _finite_number(src.get('drive_gib'))
    if raw_drive is not None and raw_drive >= 1.0:
        drive_gib = _clean_gib(max(1.0, min(archive_gib, round(raw_drive, 1))))
    else:
        suggested = _clean_gib(max(1.0, round(archive_gib * 0.7, 1)))
        drive_gib = _clean_gib(max(1.0, min(archive_gib, max(used_drive_gib, suggested))))

    values = dict(archive_gib=archive_gib, drive_gib=drive_gib,
                  free_min_gib=free_min, free_target_gib=free_target)
    if corrupt:
        notice = '检测到原存储配置文件格式异常，已按当前存储空间自动生成建议配额；核对后点击「应用分配」即可覆盖修复。'
    else:
        zeros = [name for name in ('archive_gib', 'drive_gib') if _finite_number(src.get(name)) == 0]
        if zeros:
            detail = '、'.join(f'{name}=0' for name in zeros)
            notice = (f'检测到旧版存储配置（{detail} 表示不限制），已按当前存储空间自动换算为建议配额；'
                      '核对后点击「应用分配」即可固化为新格式。')
        else:
            notice = '检测到旧版或不完整的存储配置，已按当前存储空间自动补齐有效配额；核对后点击「应用分配」即可更新。'
    return values, notice


def load_for_disk(disk, path=None):
    """Load validated storage values for Web UI/API, gracefully adapting legacy 0 or incomplete configs."""
    target = Path(path or settings_path())
    try:
        raw = target.read_text(encoding='utf-8')
    except FileNotFoundError:
        saved = defaults()
        try:
            return validate_values(saved, 1), ''
        except ValueError:
            return normalize_for_disk(saved, disk, corrupt=False)
    try:
        saved = json.loads(raw)
    except ValueError:
        return normalize_for_disk({}, disk, corrupt=True)
    if not isinstance(saved, dict):
        return normalize_for_disk({}, disk, corrupt=True)
    try:
        return validate_values(saved, 1), ''
    except ValueError:
        return normalize_for_disk(saved, disk, corrupt=False)


def inspect_legacy_file(path=None):
    """Return a short diagnostic message if an existing storage.json needs legacy compatibility."""
    target = Path(path or settings_path())
    if not target.is_file():
        return ''
    try:
        saved = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 'storage.json 格式损坏或无法解析'
    try:
        validate_values(saved, 1)
        return ''
    except ValueError as exc:
        if isinstance(saved, dict):
            zeros = [name for name in ('archive_gib', 'drive_gib') if _finite_number(saved.get(name)) == 0]
            if zeros:
                return '旧版配置包含 ' + '、'.join(f'{name}=0' for name in zeros) + '（不限制）'
        return str(exc)


def load_policy(path=None):
    try:
        saved = json.loads(Path(path or settings_path()).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return policy_defaults()
    if not isinstance(saved, dict):
        raise ValueError('归档策略配置损坏')
    subset = {name: saved[name] for name in POLICY_FIELDS if name in saved}
    return validate_policy(subset)


def load_policy_compatible(path=None):
    """Load archive policy without failing on malformed legacy storage.json files."""
    try:
        return load_policy(path)
    except (OSError, ValueError, TypeError):
        pass
    result = policy_defaults()
    try:
        saved = json.loads(Path(path or settings_path()).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return result
    if not isinstance(saved, dict):
        return result
    for name in POLICY_FIELDS:
        if name in saved:
            val = saved[name]
            if isinstance(val, bool):
                result[name] = val
            elif isinstance(val, (int, float)) and val in (0, 1):
                result[name] = bool(val)
            elif isinstance(val, str) and val.strip().lower() in ('1', 'true', 'yes', 'on', '0', 'false', 'no', 'off'):
                result[name] = val.strip().lower() in ('1', 'true', 'yes', 'on')
    return result


def revision(values, image, policy=None):
    info = Path(image).stat()
    payload = [values, info.st_dev, info.st_ino, info.st_size] if policy is None else [
        values, policy, info.st_dev, info.st_ino, info.st_size
    ]
    body = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def sync_directory(path):
    if os.name == 'nt':
        return
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save(values, path=None, policy=None):
    destination = Path(path or settings_path())
    destination.parent.mkdir(parents=True, exist_ok=True)
    data = values if policy is None else {**values, **validate_policy(policy)}
    fd, temporary = tempfile.mkstemp(prefix='.storage-', dir=destination.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        sync_directory(destination.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def tree_usage(path, seen=None):
    """Count hardlinked files once; exclude symlinks and use allocated blocks for budget."""
    seen = seen if seen is not None else set()
    logical = allocated = 0
    if not Path(path).exists():
        return logical, allocated
    for root, dirs, files in os.walk(path):
        dirs[:] = [name for name in dirs if not Path(root, name).is_symlink()]
        for name in files:
            target = Path(root, name)
            try:
                info = target.lstat()
            except FileNotFoundError:
                continue
            if target.is_symlink() or not target.is_file() or (info.st_dev, info.st_ino) in seen:
                continue
            seen.add((info.st_dev, info.st_ino))
            logical += info.st_size
            allocated += getattr(info, 'st_blocks', (info.st_size + 511) // 512) * 512
    return logical, allocated


def _existing_anchor(path):
    cur = Path(path)
    while not cur.exists() and cur != cur.parent:
        cur = cur.parent
    return cur


def _pool_snapshot(pool_name, anchor, image, archive, cache, roles, os_reserve_gib=0):
    fs = os.statvfs(anchor)
    total_bytes = fs.f_blocks * fs.f_frsize
    free_bytes = fs.f_bavail * fs.f_frsize
    seen = set()
    img_alloc = 0
    usb_bytes = 0
    if roles['img'] == pool_name and image.exists():
        info = image.stat()
        usb_bytes = info.st_size
        img_alloc = getattr(info, 'st_blocks', (info.st_size + 511) // 512) * 512
        seen.add((info.st_dev, info.st_ino))
    arc_used = arc_alloc = drive_used = 0
    if roles['archive'] == pool_name:
        arc_used, arc_alloc = tree_usage(archive, seen)
        drive_used = tree_usage(archive / 'DriveClips')[0]
    cache_alloc = 0
    cache_on_pool = (roles['cache'] == pool_name)
    if cache_on_pool:
        for name in ('res-cache', 'thumbs', 'stitch-tmp', 'tel-cache'):
            cache_alloc += tree_usage(cache / name, seen)[1]
    os_reserve_bytes = max(0, int(os_reserve_gib)) * GIB
    raw_budget = free_bytes + img_alloc + arc_alloc + cache_alloc
    budget_bytes = max(0, raw_budget - os_reserve_bytes)
    return dict(
        pool=pool_name,
        total_bytes=total_bytes,
        free_bytes=free_bytes,
        os_reserve_gib=max(0, int(os_reserve_gib)),
        budget_bytes=budget_bytes,
        budget_gib=budget_gib_tenths(budget_bytes),
        usb_bytes=usb_bytes,
        archive_bytes=arc_used,
        drive_bytes=drive_used,
        cache_bytes=cache_alloc,
        cache_gib=CACHE_GIB if cache_on_pool else 0,
        roles=[k for k in ROLE_KEYS if roles[k] == pool_name],
    )


def snapshot(image, archive, cache, storage_mode=None, roles=None, internal_reserve_gib=INTERNAL_OS_RESERVE_GIB):
    image, archive, cache = Path(image), Path(archive), Path(cache)
    info = image.stat()
    if storage_mode is not None or roles is not None:
        mode, norm_roles = normalize_storage_layout(storage_mode or 'card', roles)
    else:
        mode, norm_roles = 'card', {'img': 'card', 'archive': 'card', 'cache': 'card'}

    if mode == 'hybrid':
        pool_anchors = {}
        for role_key, target_path in (('img', image.parent), ('archive', archive), ('cache', cache)):
            pname = norm_roles[role_key]
            if pname not in pool_anchors:
                pool_anchors[pname] = _existing_anchor(target_path)
        pools = {
            'internal': _pool_snapshot('internal', pool_anchors['internal'], image, archive, cache,
                                       norm_roles, os_reserve_gib=internal_reserve_gib),
            'card': _pool_snapshot('card', pool_anchors['card'], image, archive, cache,
                                   norm_roles, os_reserve_gib=0),
        }
        arc_pool = pools[norm_roles['archive']]
        return dict(
            storage_mode='hybrid',
            roles=norm_roles,
            pools=pools,
            split_img_archive=(norm_roles['img'] != norm_roles['archive']),
            os_reserve_gib=max(0, int(internal_reserve_gib)),
            total_bytes=arc_pool['total_bytes'],
            free_bytes=arc_pool['free_bytes'],
            budget_bytes=arc_pool['budget_bytes'],
            budget_gib=arc_pool['budget_gib'],
            usb_bytes=info.st_size,
            archive_bytes=arc_pool['archive_bytes'],
            drive_bytes=arc_pool['drive_bytes'],
            cache_bytes=arc_pool['cache_bytes'],
            cache_gib=arc_pool['cache_gib'],
        )

    if archive.stat().st_dev != info.st_dev:
        raise ValueError('镜像和归档须位于同一数据盘')
    filesystem = os.statvfs(image.parent)
    image_allocated = getattr(info, 'st_blocks', (info.st_size + 511) // 512) * 512
    seen = {(info.st_dev, info.st_ino)}
    archive_used, archive_allocated = tree_usage(archive, seen)
    cache_parent = _existing_anchor(cache)
    cache_on_pool = cache_parent.stat().st_dev == info.st_dev
    cache_allocated = 0
    if cache_on_pool:
        for name in ('res-cache', 'thumbs', 'stitch-tmp', 'tel-cache'):
            cache_allocated += tree_usage(cache / name, seen)[1]
    free = filesystem.f_bavail * filesystem.f_frsize
    os_res_gib = max(0, int(internal_reserve_gib)) if mode == 'internal' else 0
    budget = max(0, free + image_allocated + archive_allocated + cache_allocated - os_res_gib * GIB)
    return dict(
        storage_mode=mode,
        roles=norm_roles,
        os_reserve_gib=os_res_gib,
        total_bytes=filesystem.f_blocks * filesystem.f_frsize,
        free_bytes=free,
        budget_bytes=budget,
        budget_gib=budget_gib_tenths(budget),
        usb_bytes=info.st_size,
        archive_bytes=archive_used,
        drive_bytes=tree_usage(archive / 'DriveClips')[0],
        cache_bytes=cache_allocated,
        cache_gib=CACHE_GIB if cache_on_pool else 0,
    )


def check_budget(values, usb_gib, disk):
    pools = disk.get('pools') if isinstance(disk, dict) else None
    roles = disk.get('roles') if isinstance(disk, dict) else None
    if isinstance(pools, dict) and isinstance(roles, dict):
        for pname in ('internal', 'card'):
            pool = pools.get(pname)
            if not pool:
                continue
            need_gib = 0.0
            if roles.get('img') == pname:
                need_gib += float(usb_gib)
            if roles.get('archive') == pname:
                need_gib += float(values['archive_gib']) + float(values.get('free_target_gib', 0))
            if roles.get('cache') == pname:
                need_gib += float(pool.get('cache_gib', CACHE_GIB))
            if int(round(need_gib * GIB)) > int(pool['budget_bytes']) + _BUDGET_TOLERANCE_BYTES:
                if pname == 'internal':
                    res_gib = pool.get('os_reserve_gib', INTERNAL_OS_RESERVE_GIB)
                    raise ValueError('机身内部存储容量分配超过可用预算（已扣留 %d GiB 系统保留空间）' % res_gib)
                raise ValueError('外置 TF 卡容量分配超过可用预算')
        return
    if required_bytes(values, usb_gib, disk.get('cache_gib', CACHE_GIB)) > int(disk['budget_bytes']) + _BUDGET_TOLERANCE_BYTES:
        if disk.get('os_reserve_gib', 0) > 0:
            raise ValueError('机身内部存储容量分配超过可用预算（已扣留 %d GiB 系统保留空间）' %
                             disk['os_reserve_gib'])
        raise ValueError('容量分配超过可用预算')
