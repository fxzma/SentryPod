#!/usr/bin/env python3
"""Zero-dependency builder compiling modular web/ sources into static/ runtime assets.

Source layout:
  web/index.html        -> static/index.html
  web/css/*.css         -> static/app.css  (concatenated in sorted filename order)
  web/js/*.js           -> static/app.js   (concatenated in sorted filename order)
  web/i18n/*.json       -> static/i18n.json (compact locale dictionary)
  web/assets/*.png      -> static/*.png     (default brand/touch icons)

Usage:
  python3 -B scripts/build-web.py          # build / refresh static/*
  python3 -B scripts/build-web.py --check  # verify static/* matches web/* (for CI)
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]


def _norm_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _concat_dir(directory: Path, pattern: str) -> bytes:
    files = sorted(p for p in directory.glob(pattern) if p.is_file())
    if not files:
        raise FileNotFoundError(f"No source files matching {pattern} in {directory}")
    parts = []
    for p in files:
        body = _norm_lf(p.read_text(encoding="utf-8")).rstrip("\n")
        parts.append(f"/* === {p.name} === */\n{body}\n")
    return "\n".join(parts).encode("utf-8")


def _build_i18n(directory: Path) -> bytes:
    files = sorted(p for p in directory.glob("*.json") if p.is_file())
    if not files:
        raise FileNotFoundError(f"No locale JSON files in {directory}")
    table = {}
    for p in files:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Locale file {p.name} must be a JSON object")
        table[p.stem] = data
    return (json.dumps(table, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")


def compute_outputs(repo: Path) -> dict:
    web_dir = repo / "web"
    html_src = web_dir / "index.html"
    if not html_src.is_file():
        raise FileNotFoundError(f"Missing {html_src}")
    index_bytes = (_norm_lf(html_src.read_text(encoding="utf-8")).rstrip("\n") + "\n").encode("utf-8")
    css_bytes = _concat_dir(web_dir / "css", "*.css")
    js_bytes = _concat_dir(web_dir / "js", "*.js")
    i18n_bytes = _build_i18n(web_dir / "i18n")
    outputs = {
        "static/index.html": index_bytes,
        "static/app.css": css_bytes,
        "static/app.js": js_bytes,
        "static/i18n.json": i18n_bytes,
    }
    assets_dir = web_dir / "assets"
    for fname in ("brand-logo.png", "apple-touch-icon.png"):
        ap = assets_dir / fname
        if not ap.is_file():
            raise FileNotFoundError(f"Missing {ap}")
        outputs["static/" + fname] = ap.read_bytes()
    return outputs


def build_web(repo: Path, check_only: bool = False, check_js: bool = False) -> dict:
    outputs = compute_outputs(repo)
    drifted = []
    summary = {}
    for rel, content in outputs.items():
        target = repo / rel
        existing = target.read_bytes() if target.is_file() else None
        sha = hashlib.sha256(content).hexdigest()[:12]
        summary[rel] = {"bytes": len(content), "sha256_12": sha, "changed": existing != content}
        if existing != content:
            drifted.append(rel)
            if not check_only:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
    if check_only and drifted:
        raise RuntimeError("static assets out of sync with web/: " + ", ".join(drifted)
                           + " (run `python3 -B scripts/build-web.py`)")
    if check_js:
        node = shutil.which("node")
        if not node:
            raise RuntimeError("node not found on PATH for --check-js")
        r = subprocess.run([node, "--check", str(repo / "static/app.js")], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("static/app.js syntax error:\n" + (r.stderr or r.stdout))
    return summary


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build static/ frontend bundles from web/ sources")
    ap.add_argument("--repo", default=str(REPO), help="Repository root")
    ap.add_argument("--check", action="store_true", help="Fail if static/* is out of date with web/*")
    ap.add_argument("--check-js", action="store_true", help="Also run `node --check static/app.js`")
    args = ap.parse_args(argv)
    try:
        info = build_web(Path(args.repo), check_only=args.check, check_js=args.check_js)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
    mode = "CHECK OK" if args.check else "BUILT"
    for rel, meta in info.items():
        mark = " (updated)" if (not args.check and meta["changed"]) else ""
        print(f"[{mode}] {rel}: {meta['bytes']} bytes [{meta['sha256_12']}]{mark}")


if __name__ == "__main__":
    main()
