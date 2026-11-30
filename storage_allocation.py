"""Shared storage budgets and durable settings; sizes are integer GiB."""
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

GIB = 1 << 30
CACHE_GIB = 4
FIELDS = ('archive_gib', 'drive_gib', 'free_min_gib', 'free_target_gib')
POLICY_FIELDS = ('archive_sentry', 'archive_saved', 'archive_recent')


def settings_path():
    return Path(os.environ.get('TSF_STORAGE_SETTINGS') or
                Path(__file__).resolve().with_name('storage.json'))


def defaults():
    return dict(archive_gib=int(os.environ.get('TSF_ARCHIVE_TOTAL_GB', '34')),
                drive_gib=int(os.environ.get('TSF_DRIVE_MAX_GB', '12')),
                free_min_gib=int(os.environ.get('TSF_FREE_MIN_MB', '4096')) / 1024,
                free_target_gib=int(os.environ.get('TSF_FREE_TARGET_MB', '10240')) / 1024)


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


def validate_values(values, usb_gib):
    if not isinstance(values, dict) or not set(FIELDS).issubset(values):
        raise ValueError('存储参数不完整')
    extra = set(values) - set(FIELDS)
    if not extra.issubset(set(POLICY_FIELDS)):
        raise ValueError('存储参数不完整')
    if extra:
        validate_policy({name: values[name] for name in extra})
    for value in (*(values[name] for name in FIELDS), usb_gib):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 1 <= value <= 4096 or int(value) != value:
            raise ValueError('容量须为大于 0 的整数 GiB')
    if usb_gib > 128:
        raise ValueError('U 盘容量须在 1～128 GiB 范围内')
    if values['drive_gib'] > values['archive_gib']:
        raise ValueError('行车记录容量不能超过归档总容量')
    if values['free_min_gib'] > values['free_target_gib']:
        raise ValueError('最低空闲空间不能超过安全预留空间')
    return {name: int(values[name]) for name in FIELDS}


def required_bytes(values, usb_gib, cache_gib=CACHE_GIB):
    return (usb_gib + values['archive_gib'] + cache_gib + values['free_target_gib']) * GIB


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if math.isnan(value) or math.isinf(value):
        return None
    return float(value)


def _positive_int(value, fallback, limit=4096):
    num = _finite_number(value)
    if num is None or num < 1:
        num = _finite_number(fallback)
    if num is None or num < 1:
        return 1
    return max(1, min(limit, int(round(num))))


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
            result[name] = max(1, min(4096, int(round(num))))
    if result['archive_gib'] > 0 and result['drive_gib'] > result['archive_gib']:
        result['drive_gib'] = result['archive_gib']
    result['free_min_gib'] = _positive_int(saved.get('free_min_gib'), fallback.get('free_min_gib', 4))
    result['free_target_gib'] = _positive_int(saved.get('free_target_gib'), fallback.get('free_target_gib', 10))
    if result['free_min_gib'] > result['free_target_gib']:
        result['free_target_gib'] = result['free_min_gib']
    return result


def normalize_for_disk(saved, disk, corrupt=False):
    """Normalize legacy or out-of-range storage values into safe positive integer GiB within disk budget."""
    fallback = defaults()
    src = saved if isinstance(saved, dict) else {}
    usb_gib = max(1, min(128, int(round(max(0, disk.get('usb_bytes', 0)) / GIB)) or 1))
    cache_gib = max(0, int(disk.get('cache_gib', CACHE_GIB)))
    budget_gib = max(1, int(max(0, disk.get('budget_bytes', 0)) // GIB))
    used_drive_gib = int(math.ceil(max(0, disk.get('drive_bytes', 0)) / GIB))

    free_min = _positive_int(src.get('free_min_gib'), fallback.get('free_min_gib', 4))
    free_target = _positive_int(src.get('free_target_gib'), fallback.get('free_target_gib', 10))
    if free_min > free_target:
        free_target = free_min
    max_reserve = max(1, budget_gib - usb_gib - cache_gib - 1)
    if free_target > max_reserve:
        free_target = max_reserve
    if free_min > free_target:
        free_min = free_target

    max_archive = max(1, min(4096, budget_gib - usb_gib - cache_gib - free_target))
    raw_archive = _finite_number(src.get('archive_gib'))
    if raw_archive is not None and raw_archive >= 1:
        archive_gib = max(1, min(max_archive, int(round(raw_archive))))
    else:
        # Legacy 0 ('unlimited') or missing archive_gib maps to all remaining card headroom.
        archive_gib = max_archive

    raw_drive = _finite_number(src.get('drive_gib'))
    if raw_drive is not None and raw_drive >= 1:
        drive_gib = max(1, min(archive_gib, int(round(raw_drive))))
    else:
        suggested = max(1, int(round(archive_gib * 0.7)))
        drive_gib = max(1, min(archive_gib, max(used_drive_gib, suggested)))

    values = dict(archive_gib=archive_gib, drive_gib=drive_gib,
                  free_min_gib=free_min, free_target_gib=free_target)
    if corrupt:
        notice = '检测到原存储配置文件格式异常，已按当前存储卡自动生成建议配额；核对后点击「保存归档设置」即可覆盖修复，也可直接调整 U 盘容量。'
    else:
        zeros = [name for name in FIELDS if _finite_number(src.get(name)) == 0]
        if zeros:
            detail = '、'.join(f'{name}=0' for name in zeros)
            notice = (f'检测到旧版存储配置（{detail} 表示不限制），已按当前存储卡空间自动换算为建议配额；'
                      '核对后点击「保存归档设置」即可固化为新格式，也可直接调整 U 盘容量。')
        else:
            notice = '检测到旧版或不完整的存储配置，已按当前存储卡自动补齐有效配额；核对后点击「保存归档设置」即可更新，也可直接调整 U 盘容量。'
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
            zeros = [name for name in FIELDS if _finite_number(saved.get(name)) == 0]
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


def snapshot(image, archive, cache):
    image, archive, cache = Path(image), Path(archive), Path(cache)
    info = image.stat()
    if archive.stat().st_dev != info.st_dev:
        raise ValueError('镜像和归档须位于同一数据盘')
    filesystem = os.statvfs(image.parent)
    image_allocated = getattr(info, 'st_blocks', (info.st_size + 511) // 512) * 512
    seen = {(info.st_dev, info.st_ino)}
    archive_used, archive_allocated = tree_usage(archive, seen)
    cache_parent = cache
    while not cache_parent.exists() and cache_parent != cache_parent.parent:
        cache_parent = cache_parent.parent
    cache_on_card = cache_parent.stat().st_dev == info.st_dev
    cache_allocated = 0
    if cache_on_card:
        for name in ('res-cache', 'thumbs', 'stitch-tmp', 'tel-cache'):
            cache_allocated += tree_usage(cache / name, seen)[1]
    free = filesystem.f_bavail * filesystem.f_frsize
    return dict(total_bytes=filesystem.f_blocks * filesystem.f_frsize, free_bytes=free,
                budget_bytes=free + image_allocated + archive_allocated + cache_allocated,
                usb_bytes=info.st_size, archive_bytes=archive_used,
                drive_bytes=tree_usage(archive / 'DriveClips')[0], cache_gib=CACHE_GIB if cache_on_card else 0)


def check_budget(values, usb_gib, disk):
    if required_bytes(values, usb_gib, disk.get('cache_gib', CACHE_GIB)) > disk['budget_bytes']:
        raise ValueError('容量分配超过可用预算（包含缓存预算和安全预留空间）')
