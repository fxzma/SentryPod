#!/usr/bin/env python3
"""Check the bundled ARM64 runtime without installing or touching services/USB."""
import importlib
from pathlib import Path
import subprocess
import sys


def check(runtime):
    for name in ('ssl', 'fcntl', 'http.server', 'zipfile', 'threading', 'ctypes', 'sqlite3',
                 'bz2', 'lzma', 'zlib', 'multiprocessing', 'hashlib', 'socket'):
        importlib.import_module(name)
    expected = str(runtime / 'bin/python3')
    if sys.executable != expected:
        raise RuntimeError('Child Python path does not use the bundled launcher')
    child = subprocess.check_output([sys.executable, '-c', 'import sys; print(sys.executable)'], text=True, timeout=30)
    if child.strip() != expected:
        raise RuntimeError('Child Python cannot restart through the bundled loader')
    for name in ('blkid', 'flock'):
        subprocess.run([str(runtime / 'bin' / name), '--version'], check=True, capture_output=True)
    print('随包运行环境检查通过：Python、子进程和磁盘工具。')


if __name__ == '__main__':
    check(Path(__file__).resolve().parents[1] / 'runtime')
