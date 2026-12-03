"""Shadow snapshot format shared by the installer and the offline dashboard."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import secrets

from local_io import atomic, local_time
from privacy import redactor

DAY = re.compile(r"[0-9]{8}")
NAME = re.compile(r"([0-9a-f]{12})__(.+)\.([0-9]{6})(?:\.([1-9][0-9]*))?", re.DOTALL)


def plain(path):
    return path.is_file() and not path.is_symlink() and not path.is_junction()


def backup_root(home):
    root = home.resolve()/"backups"
    if root.resolve() != root:
        raise ValueError("backup directory is redirected")
    return root


@dataclass
class Snapshot:
    path: Path
    size: int
    mtime_ns: int

    def metadata(self):
        match = NAME.fullmatch(self.path.name)
        if not match:
            return None
        fingerprint, label, clock, seq = match.groups()
        ident = "-".join(filter(None, [self.path.parent.name, clock, seq, fingerprint]))
        if len(ident) > 64:
            return None
        sidecar = Path(str(self.path)+".path")
        if plain(sidecar):
            try:
                label = Path(sidecar.read_text(encoding="utf-8")).name or label
            except (ValueError, OSError):
                pass
        saved = datetime.fromtimestamp(self.mtime_ns/1e9, timezone.utc)
        return dict(id=ident, fileName=label, sizeBytes=self.size, savedAt=saved.isoformat())


def inventory(home):
    root = backup_root(home)
    entries = []
    if root.exists():
        for day in root.iterdir():
            if not DAY.fullmatch(day.name) or not day.is_dir() or day.is_symlink() or day.is_junction():
                continue
            for file in day.iterdir():
                if file.suffix in {".sha256", ".path"} or not plain(file):
                    continue
                try:
                    st = file.stat()
                except FileNotFoundError:
                    continue  # The host may prune while the dashboard is reading.
                entries.append(Snapshot(file, st.st_size, st.st_mtime_ns))
    return sorted(entries, key=lambda snap: (snap.mtime_ns, snap.path.name), reverse=True)


def verified_bytes(path):
    digest = Path(str(path)+".sha256")
    if not plain(digest):
        raise ValueError("missing snapshot checksum")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest.read_text(encoding="ascii").strip():
        raise ValueError("snapshot checksum mismatch")
    return data


def list_backups(home, cfg):
    clean = redactor(home, cfg)
    result = []
    for snap in inventory(home):
        if row := snap.metadata():
            row["fileName"] = clean(row["fileName"], 255)
            try:
                verified_bytes(snap.path)
                row["checksum"] = "ok"
            except (OSError, ValueError):
                row["checksum"] = "invalid" if Path(str(snap.path)+".sha256").exists() else "missing"
            result.append(row)
    return result


def save_current(home, target, cfg):
    opts = cfg["guard"]["backup"]
    quota = opts["maxMB"] * 1048576
    if target.stat().st_size > quota:
        raise ValueError("current file exceeds backup quota")
    now = datetime.now(timezone.utc)
    stamp = local_time(now, cfg["budget"]["timezone"])
    folder = backup_root(home)/stamp.strftime("%Y%m%d")
    if folder.resolve() != folder:
        raise ValueError("backup directory is redirected")
    folder.mkdir(parents=True, exist_ok=True)
    source = str(target)
    if os.name == "nt":
        source = source.lower()
    digest = hashlib.sha1(source.encode()).hexdigest()[:12]
    label = target.name.encode()[:200].decode("utf-8", "ignore")
    stem = f"{digest}__{label}.{stamp:%H%M%S}"
    data = target.read_bytes()
    if len(data) > quota:
        raise ValueError("current file exceeds backup quota")
    while True:
        dest = folder/f"{stem}.{(1 << 64) | secrets.randbits(64)}"
        try:
            stream = dest.open("xb")
            break
        except FileExistsError:
            continue
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        atomic(Path(str(dest)+".path"), source.encode())
        atomic(Path(str(dest)+".sha256"), hashlib.sha256(data).hexdigest().encode())
    except BaseException:
        discard(dest)
        raise
    return dest


def discard(path):
    for suffix in ("", ".sha256", ".path"):
        Path(str(path)+suffix).unlink(missing_ok=True)


def prune(home, opts, newest):
    quota = opts["maxMB"] * 1048576
    saved = inventory(home)
    total = sum(s.size for s in saved)
    cutoff = newest.stat().st_mtime - opts["ttlDays"] * 86400
    for snap in reversed(saved):
        if snap.path == newest:
            continue
        if total <= quota and snap.mtime_ns/1e9 >= cutoff:
            continue
        discard(snap.path)
        total -= snap.size


def restore(home, cfg, ident, target, dry_run):
    root = backup_root(home)
    paths = []
    for snap in inventory(home):
        row = snap.metadata()
        if row and (row["id"] == ident or Path(ident) in
                    (snap.path.relative_to(root), snap.path.relative_to(home))):
            paths.append(snap.path)
    if len(paths) != 1:
        raise ValueError("unknown or ambiguous snapshot")
    path, = paths
    data = verified_bytes(path)
    if target is None:
        sidecar = Path(str(path)+".path")
        if not plain(sidecar):
            raise ValueError("snapshot has no original path; supply --target")
        target = Path(sidecar.read_text(encoding="utf-8"))
        if not target.is_absolute():
            raise ValueError("invalid original path; supply --target")
    dest = Path(target).resolve()
    roots = [home, *(Path(p).resolve() for p in cfg["workspaces"]["roots"].values())]
    if (not any(dest.is_relative_to(r) for r in roots) or dest.is_relative_to(root)
            or dest == home/".chief.lock" or dest.exists() and not dest.is_file()):
        raise ValueError("target outside allowed files")
    if not dry_run:
        prior = save_current(home, dest, cfg) if dest.exists() else None
        try:
            atomic(dest, data)
        except BaseException:
            if prior is not None:
                discard(prior)
            raise
        if prior is not None:
            prune(home, cfg["guard"]["backup"], prior)
