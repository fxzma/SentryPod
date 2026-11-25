"""Locate and validate one exFAT volume without mounting or writing its image."""
import argparse
import hashlib
import json
import os
import struct
import sys
import zlib


def pread(fd, size, offset):
    if hasattr(os, 'pread'):
        return os.pread(fd, size, offset)
    # Windows diagnostics use a private descriptor, never a shared file position.
    os.lseek(fd, offset, os.SEEK_SET)
    return os.read(fd, size)


def _read(fd, size, offset, limit):
    if offset < 0 or size < 0 or offset + size > limit:
        raise ValueError('分区或文件系统范围越界')
    data = pread(fd, size, offset)
    if len(data) != size:
        raise ValueError('镜像数据不完整')
    return data


def _volume(fd, offset, available, image_size, sector_size):
    vbr = _read(fd, 512, offset, image_size)
    if vbr[3:11] != b'EXFAT   ':
        return None
    if vbr[:3] != b'\xeb\x76\x90' or vbr[510:512] != b'\x55\xaa' or any(vbr[11:64]):
        raise ValueError('exFAT 引导区无效')
    if not 9 <= vbr[108] <= 12 or vbr[109] > 25 - vbr[108]:
        raise ValueError('exFAT 扇区或簇大小无效')
    bps = 1 << vbr[108]
    spc = 1 << vbr[109]
    part, sectors = struct.unpack_from('<QQ', vbr, 64)
    fat_off, fat_len, heap_off, count, root, serial = struct.unpack_from('<IIIIII', vbr, 80)
    revision, flags = struct.unpack_from('<HH', vbr, 104)
    fats = vbr[110]
    length = sectors * bps
    if (revision != 0x100 or fats not in (1, 2) or flags & ~0xF or
            (fats == 1 and flags & 1) or length < 1 << 20 or length > available or
            fat_off < 24 or fat_len * bps < (count + 2) * 4 or
            heap_off < fat_off + fat_len * fats or
            not 1 <= count <= 0xFFFFFFF5 or not 2 <= root < count + 2 or
            heap_off + count * spc > sectors):
        raise ValueError('exFAT 文件系统参数或范围无效')
    boot = _read(fd, 12 * bps, offset, min(image_size, offset + length))
    checksum = 0
    for index, byte in enumerate(boot[:11 * bps]):
        if index not in (106, 107, 112):
            checksum = (((checksum << 31) | (checksum >> 1)) + byte) & 0xFFFFFFFF
    if boot[11 * bps:] != struct.pack('<I', checksum) * (bps // 4):
        raise ValueError('exFAT 引导区校验失败')
    identity = hashlib.sha256(vbr[:106] + vbr[108:112] + bytes([flags & 1]) +
                              struct.pack('<QQ', offset, length)).hexdigest()
    return dict(offset=offset, length=length, sector_size=sector_size, bps=bps, spc=spc,
                fat_off=fat_off, fat_len=fat_len, heap_off=heap_off, cl_cnt=count,
                root_cl=root, serial=serial, flags=flags, num_fats=fats,
                part_offset=part, identity=identity)


def _ranges(partitions, image_size):
    previous_end = 0
    for offset, length in sorted(partitions):
        if offset <= 0 or length <= 0 or offset + length > image_size or offset < previous_end:
            raise ValueError('分区重叠或范围越界')
        previous_end = offset + length
    return partitions


def _gpt(fd, image_size, sector_size):
    header = _read(fd, sector_size, sector_size, image_size)
    if header[:8] != b'EFI PART':
        raise ValueError('GPT 分区头无效')
    revision, header_size, crc, reserved = struct.unpack_from('<IIII', header, 8)
    if revision != 0x10000 or not 92 <= header_size <= sector_size or reserved:
        raise ValueError('GPT 分区头参数无效')
    checked = bytearray(header[:header_size])
    checked[16:20] = b'\0' * 4
    if zlib.crc32(checked) != crc:
        raise ValueError('GPT 分区头校验失败')
    current, backup, first, last = struct.unpack_from('<QQQQ', header, 24)
    table_lba, count, entry_size, table_crc = struct.unpack_from('<QIII', header, 72)
    sectors = image_size // sector_size
    table_bytes = count * entry_size
    if (image_size % sector_size or current != 1 or backup != sectors - 1 or
            not 2 <= first <= last < backup or table_lba < 2 or
            count < 1 or entry_size < 128 or entry_size % 128 or
            (entry_size // 128) & (entry_size // 128 - 1) or
            table_bytes > 4 << 20 or table_lba * sector_size + table_bytes > first * sector_size or
            last >= backup - (table_bytes + sector_size - 1) // sector_size):
        raise ValueError('GPT 分区表范围无效')
    table = _read(fd, table_bytes, table_lba * sector_size, image_size)
    if zlib.crc32(table) != table_crc:
        raise ValueError('GPT 分区表校验失败')
    partitions = []
    for index in range(count):
        entry = table[index * entry_size:(index + 1) * entry_size]
        if entry[:16] == b'\0' * 16:
            continue
        start, end = struct.unpack_from('<QQ', entry, 32)
        if not first <= start <= end <= last:
            raise ValueError('GPT 分区范围越界')
        partitions.append((start * sector_size, (end - start + 1) * sector_size))
    return _ranges(partitions, image_size)


def detect_volume(fd):
    """Return validated volume geometry, with a byte offset relative to the image."""
    image_size = os.fstat(fd).st_size
    first = _read(fd, 512, 0, image_size)
    if first[3:11] == b'EXFAT   ':
        return _volume(fd, 0, image_size, image_size, 1 << first[108] if 9 <= first[108] <= 12 else 512)
    if first[510:512] != b'\x55\xaa':
        raise ValueError('未找到 exFAT 或有效分区表')
    records = [first[446 + index * 16:462 + index * 16] for index in range(4)]
    protective = [entry for entry in records if entry[4] == 0xEE]
    sector_size = 512
    if protective:
        if len(protective) != 1 or any(entry[4] not in (0, 0xEE) for entry in records):
            raise ValueError('不支持混合 MBR/GPT 分区表')
        sizes = [size for size in (512, 4096)
                 if pread(fd, 8, size) == b'EFI PART']
        if len(sizes) != 1:
            raise ValueError('GPT 逻辑扇区大小无法确定')
        sector_size = sizes[0]
        partitions = _gpt(fd, image_size, sector_size)
    else:
        partitions = []
        for entry in records:
            if not entry[4]:
                continue
            if entry[0] not in (0, 0x80) or entry[4] in (0x05, 0x0F, 0x85):
                raise ValueError('不支持的 MBR 分区结构')
            start, count = struct.unpack_from('<II', entry, 8)
            partitions.append((start * 512, count * 512))
        _ranges(partitions, image_size)
    volumes = []
    for offset, length in partitions:
        if length < 512:
            continue
        volume = _volume(fd, offset, length, image_size, sector_size)
        if volume is not None:
            volumes.append(volume)
    if len(volumes) != 1:
        raise ValueError('存在多个 exFAT 分区' if volumes else '未找到 exFAT 分区')
    return volumes[0]


def read_volume(fd, volume, size, offset):
    if offset < 0 or size < 0 or offset + size > volume['length']:
        raise ValueError('exFAT 读取范围越界')
    return pread(fd, size, volume['offset'] + offset)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offset', action='store_true')
    parser.add_argument('image')
    args = parser.parse_args()
    try:
        fd = os.open(args.image, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
        try:
            volume = detect_volume(fd)
        finally:
            os.close(fd)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(volume['offset'] if args.offset else json.dumps(volume))
    return 0


if __name__ == '__main__':
    sys.exit(main())
