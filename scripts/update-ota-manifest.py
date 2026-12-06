#!/usr/bin/env python3
"""Update version.json files_sha256 manifest hashes and optionally sign version.json.sig with usign."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]


def _collect_ota_paths(repo: Path):
    viewer = (repo / "sentry-viewer.py").read_text(encoding="utf-8")
    paths = ["sentry-viewer.py"]
    for block_name in ("OTA_SIDECARS", "OTA_VPU_FILES"):
        m = re.search(rf"{block_name}\s*=\s*\((.*?)\n\)", viewer, re.S)
        if not m:
            raise RuntimeError(f"Cannot locate {block_name} in sentry-viewer.py")
        for rel in re.findall(r'\("([^"]+)"\s*,', m.group(1)):
            if rel not in paths:
                paths.append(rel)
    return paths


def compute_files_sha256(repo: Path):
    out = {}
    for rel in _collect_ota_paths(repo):
        p = repo / rel
        if not p.is_file():
            raise FileNotFoundError(f"Missing OTA file: {rel}")
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def update_manifest(repo: Path, sign_key: Path = None, require_signed: bool = False):
    manifest_path = repo / "version.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    sha_map = compute_files_sha256(repo)
    manifest["files"] = list(sha_map.keys())
    manifest["files_sha256"] = sha_map
    if sign_key or require_signed:
        manifest["signed"] = True
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    sig_path = repo / "version.json.sig"
    if sign_key:
        usign_bin = shutil.which("usign")
        if not usign_bin:
            raise RuntimeError("usign binary not found on PATH; sign on OpenWrt/Linux or pass via release helper")
        subprocess.run(
            [usign_bin, "-S", "-m", str(manifest_path), "-s", str(sign_key), "-x", str(sig_path)],
            check=True,
        )
    return manifest


def main(argv=None):
    ap = argparse.ArgumentParser(description="Refresh version.json files_sha256 and optionally sign with usign")
    ap.add_argument("--repo", default=str(REPO), help="Repository root")
    ap.add_argument("--sign-key", default="", help="Optional private usign key path (never commit!)")
    ap.add_argument("--mark-signed", action="store_true", help="Set signed=true in version.json")
    args = ap.parse_args(argv)
    m = update_manifest(Path(args.repo), Path(args.sign_key) if args.sign_key else None, args.mark_signed)
    print(f"Updated version.json ({m['version']}): {len(m['files_sha256'])} SHA-256 entries")


if __name__ == "__main__":
    main()
