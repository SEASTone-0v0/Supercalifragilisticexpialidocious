"""Scan a working tree, exact Git index, or every tree reachable from HEAD."""
import argparse
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import unicodedata

RULES = {
    "home": r"(?:[a-z]:[/\\]+(?:users|documents and settings)[/\\]+|/(?:home|users)/)[^/\\\s\"'<>]+",
    "token": r"\b(?:(?:gh[pousr]|github_pat)_[\w-]{16,}|sk-[\w-]{16,}|AKIA[A-Z0-9]{16}|xox[baprs]-[\w-]{12,}|eyJ[\w-]{8,}\.eyJ[\w-]+\.[\w-]+)\b",
    "key": r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----",
    "phone": r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)",
    "mail": r"[\w.%+-]+@(?:[a-z0-9-]+\.)+[a-z]{2,}",
    "port": r"(?:localhost|127\.0\.0\.1|\[::1\]):\d+",
}
PATTERNS = [(key, re.compile(expr, re.I)) for key, expr in RULES.items()]


def fold(value):
    return unicodedata.normalize("NFKC", value).casefold()


def findings(line, terms):
    value = fold(line)
    for key, pattern in PATTERNS:
        for match in pattern.finditer(value):
            hit = match.group()
            if key == "mail" and hit.rsplit("@", 1)[1] in {"example.org", "example.net", "example.com"}:
                continue
            yield key, hit
    for term in terms:
        if term in value:
            yield "private", term


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def paths(*args):
    return [os.fsdecode(x) for x in git(*args).split(b"\0") if x]


def scan(name, data, terms):
    parts = PurePosixPath(fold(name)).parts
    hits = list(findings(name, terms))
    label = "<path>" if hits or not name.isprintable() else name
    if "local" in parts or "config.json" in parts or "denylist.txt" in parts:
        hits.append(("runtime", parts[-1]))
    rows = [(0, rule, hit) for rule, hit in hits]
    try:
        content = data.decode("utf-8-sig")
        if "\0" in content:
            raise ValueError
    except (UnicodeError, ValueError):
        rows.append((0, "binary", ""))
    else:
        for i, line in enumerate(content.splitlines(), 1):
            rows.extend((i, rule, hit) for rule, hit in findings(line, terms))
    for i, rule, hit in rows:
        print(f"{label}:{i}:{rule}:{hit[:2] if len(hit)>2 else '**'}+{len(hit)}")
    return bool(rows)


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group(required=True)
    for mode in ("check", "staged", "history"):
        modes.add_argument("--" + mode, action="store_true")
    args = parser.parse_args()
    root = Path(os.fsdecode(git("rev-parse", "--show-toplevel")).strip())
    os.chdir(root)
    external = os.environ.get("DSH_RELEASE_DENYLIST")
    home = Path(os.environ.get("DSH_CHIEF_HOME", Path.home()/".dsh-chief"))
    source = Path(external or home/"denylist.txt").resolve()
    if source.is_relative_to(root.resolve()):
        raise ValueError
    terms = []
    if external or source.exists():
        terms = [fold(x.strip()) for x in source.read_text(encoding="utf-8-sig").splitlines() if x.strip()]
    failed = False
    if args.history:
        seen = set()
        for commit in git("rev-list", "HEAD").decode().splitlines():
            failed |= scan("<commit>", git("show", "-s", "--format=%an%n%ae%n%cn%n%ce%n%B", commit), terms)
            for entry in paths("ls-tree", "-rz", commit):
                meta, name = entry.split("\t", 1)
                oid = meta.split()[-1]
                if (name, oid) not in seen:
                    failed |= scan(name, git("cat-file", "blob", oid), terms)
                    seen.add((name, oid))
    else:
        flags = ["--cached"] if args.staged else ["--cached", "--others", "--exclude-standard"]
        for name in paths("ls-files", "-z", *flags):
            if args.staged:
                data = git("show", ":" + name)
            else:
                p = Path(name)
                if p.is_symlink():
                    data = os.fsencode(os.readlink(p))
                elif p.exists():
                    data = p.read_bytes()
                else:
                    continue
            failed |= scan(name, data, terms)
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError):
        sys.exit("release scan incomplete")
