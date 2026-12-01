#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线发布校验：逐文件清单 + SHA256 -> manifest.sha256；阻断私有串与违禁物；
校验 JSON 可解析；校验 Markdown 相对链接（忽略 http/mailto/#，不把代码块当链接）。"""

import hashlib
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PRIVATE_STRINGS = [
    r"C:\Users\PC", r"C:/Users/PC",
    r"D:\03-Tools-GongJv", r"D:/03-Tools-GongJv",
    r"D:\KimiData", r"D:/KimiData",
    "幺陆捌",
]
SESSION_RE = re.compile(r"\bsession-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
PRIVATE_KEY_RE = re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")
TOKEN_RE = re.compile(r"(?i)\b(ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}\b|\bsk-[A-Za-z0-9]{20,}\b")
RUN_ID_RE = re.compile(r"\brun-20\d{6}T\d{6}Z-[a-z0-9]{6,}\b")

BAD_NAMES = ("__pycache__", "node_modules", ".git", ".env")
BAD_SUFFIX = (".sqlite", ".sqlite3", ".db", ".jsonl", ".zstd", ".log", ".exe", ".dll", ".pyc")
BAD_PARTS = ("runs", "test-runs", "artifacts", "backups", "tmp")

LINK_RE = re.compile(r'\[([^\]]*)\]\(\s*(?:<([^>]*)>|([^)\s]*))\s*\)')


def walk():
    """遍历发布文件，但跳过 Git 自身元数据；其他违禁目录仍会被检查。"""
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for name in sorted(files):
            if name != "manifest.sha256":
                yield (Path(base) / name).relative_to(ROOT)


def is_bad(path):
    rel = str(path).replace("\\", "/")
    parts = rel.split("/")
    for part in parts:
        low = part.lower()
        if low in BAD_NAMES or low in BAD_PARTS:
            return True
        if low.startswith("tmp") or low.endswith("~") or ".bak" in low:
            return True
    if path.suffix.lower() in BAD_SUFFIX:
        return True
    return False


def check_text(path, text):
    errors = []
    for s in PRIVATE_STRINGS:
        if s in text:
            errors.append(f"private string {s!r} in {path}")
    if SESSION_RE.search(text):
        errors.append(f"real session UUID in {path}")
    if PRIVATE_KEY_RE.search(text):
        errors.append(f"private key in {path}")
    if TOKEN_RE.search(text):
        errors.append(f"token shape in {path}")
    if RUN_ID_RE.search(text):
        errors.append(f"real host run-id in {path}")
    return errors


def check_links(path, text):
    errors = []
    lines = text.split("\n")
    fence = None
    for line in lines:
        stripped = line.lstrip()
        if fence is None and stripped[:3] in ("```", "~~~"):
            fence = stripped[:3]
            continue
        if fence is not None and stripped.startswith(fence):
            fence = None
            continue
        if fence is not None:
            continue
        for m in LINK_RE.finditer(line):
            target = m.group(2) if m.group(2) is not None else m.group(3)
            if target is None or target == "" or target.startswith("#"):
                continue
            if re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:', target):
                continue
            pp = urllib.parse.unquote(target).split("#")[0].split("?")[0]
            if pp == "":
                continue
            abs_target = (path.parent / pp).resolve()
            try:
                abs_target.relative_to(ROOT)
                if not (abs_target.is_file() or abs_target.is_dir()):
                    errors.append(f"broken relative link in {path}: {target}")
            except ValueError:
                errors.append(f"link escapes repo in {path}: {target}")
    return errors


def read_manifest():
    mp = ROOT / "manifest.sha256"
    if not mp.exists():
        return None, ["manifest.sha256 missing"]
    entries = {}
    errors = []
    for ln, line in enumerate(mp.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        parts = line.split("  ")
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            errors.append(f"malformed manifest line {ln}: {line!r}")
            continue
        entries[parts[1].replace("\\", "/")] = parts[0]
    return entries, errors


def check_mode():
    entries, errors = read_manifest()
    if entries is None:
        print("CHECK FAILED:")
        for e in errors:
            print("  -", e)
        sys.exit(1)
    current = {}
    for path in walk():
        current[str(path).replace("\\", "/")] = hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
    manifest_paths = set(entries)
    current_paths = set(current)
    for p in sorted(manifest_paths - current_paths):
        errors.append(f"missing file (in manifest, not on disk): {p}")
    for p in sorted(current_paths - manifest_paths):
        errors.append(f"extra file (on disk, not in manifest): {p}")
    for p in sorted(manifest_paths & current_paths):
        if entries[p] != current[p]:
            errors.append(f"tampered file (hash mismatch): {p}")
    if errors:
        print("CHECK FAILED:")
        for e in errors:
            print("  -", e)
        sys.exit(1)
    print(f"CHECK OK: {len(current)} files match manifest.")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--check":
        check_mode()
        return
    errors = []
    manifest = {}
    n_files = 0
    for path in walk():
        if is_bad(path):
            errors.append(f"forbidden artifact: {path}")
            continue
        data = path.read_bytes()
        manifest[str(path).replace("\\", "/")] = hashlib.sha256(data).hexdigest()
        n_files += 1
        if path.suffix == ".json":
            try:
                json.loads(data.decode("utf-8"))
            except Exception as e:  # noqa
                errors.append(f"invalid JSON {path}: {e}")
        if path.suffix in (".md", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".py", ".yml", ".yaml", ".html", ".json"):
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            if str(path).replace("\\", "/") not in ("tools/verify_release.py", "tools/test_verify_release.py"):
                errors.extend(check_text(path, text))
            if path.suffix == ".md":
                errors.extend(check_links(path, text))

    (ROOT / "manifest.sha256").write_text(
        "\n".join(f"{h}  {p}" for p, h in sorted(manifest.items())) + "\n", encoding="utf-8")

    print(f"scanned {n_files} files; manifest.sha256 written ({len(manifest)} entries)")
    if errors:
        print("BLOCKED:")
        for e in errors:
            print("  -", e)
        sys.exit(1)
    print("OK: no private strings, no forbidden artifacts, no broken links.")


if __name__ == "__main__":
    main()
