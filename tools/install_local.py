"""Initialize a private home and install three DSH plugin bundles."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import subprocess
import tempfile

from local_io import atomic, locked
from shadow_backups import list_backups, restore

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ("runtime-components/dsh-chief-identity", "runtime-components/dsh-global-watch",
           "components/model-routing")
DASHBOARD = "管家看板.html"


def manifest(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


def remove(path):
    if os.path.isjunction(path):
        path.rmdir()
    elif path.is_symlink():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def validate(value, spec):
    types = {"object": dict, "array": list, "integer": int, "number": (int, float),
             "boolean": bool, "string": str}
    if not isinstance(value, types[spec["type"]]) or (type(value) is bool and spec["type"] != "boolean"):
        raise ValueError("invalid config type")
    if "enum" in spec and value not in spec["enum"]:
        raise ValueError("invalid config choice")
    if isinstance(value, dict):
        if not set(spec.get("required", [])) <= value.keys():
            raise ValueError("missing config field")
        for key, item in value.items():
            child = spec.get("properties", {}).get(key, spec.get("additionalProperties"))
            if not child:
                raise ValueError("unknown config field")
            validate(item, child)
    elif isinstance(value, list):
        for item in value:
            validate(item, spec["items"])
    elif isinstance(value, str) and len(value) < spec.get("minLength", 0):
        raise ValueError("empty field")
    elif isinstance(value, (int, float)) and not spec.get("minimum", value) <= value <= spec.get("maximum", value):
        raise ValueError("config value outside limits")


def validate_bundle(folder):
    pkg = json.loads((folder/"package.json").read_bytes())
    if (pkg.get("type") != "module" or not (folder/pkg["main"]).is_file()
            or not (folder/pkg["dsh"]["bundle"]["patch"]).is_file()):
        raise ValueError("incomplete plugin bundle")


def register_links(dest, names, args):
    prefix = ["plugin"] + (["--profile", args.profile] if args.profile else []) + ["add"]
    # PowerShell's double-quoted literal, including variables and backticks in paths.
    def quoted(value):
        return '"' + value.replace('`', '``').replace('$', '`$').replace('"', '`"') + '"'
    links = ["link:" + str(dest/name) for name in names]
    for link in links:
        profile = " --profile " + quoted(args.profile) if args.profile else ""
        print("dsh plugin" + profile + " add " + quoted(link), flush=True)
    binary = args.dsh_bin or (not args.no_dsh_cli and shutil.which("dsh"))
    if binary and not args.dry_run:
        for link in links:
            subprocess.run([binary, *prefix, link], check=True)


def verify_bundle(dest, name, receipt):
    path = dest/name
    linked = path.is_junction() or path.is_symlink()
    if (receipt["mode"] not in ("copy", "junction") or not path.is_dir()
            or linked != (receipt["mode"] == "junction")
            or linked and path.resolve() != Path(receipt["generation"])/name
            or manifest(path) != receipt["hashes"][name]):
        raise ValueError("installed bundle changed or missing")
    validate_bundle(path)


def doctor(home):
    report = {}
    def check(name, action, fix):
        try:
            action()
            report[name] = {"ok": True}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            report[name] = {"ok": False, "fix": fix}

    def config():
        cfg = json.loads((home/"config.json").read_bytes())
        validate(cfg, json.loads((ROOT/"config.schema.json").read_bytes()))
        return cfg

    def mount(name):
        receipt = json.loads((home/"installation.json").read_bytes())
        verify_bundle(Path(receipt["dir"]), name, receipt)

    def lock():
        with locked(home, timeout=0, create=False):
            pass

    def snapshot():
        cfg = config()
        data = json.loads((home/cfg["board"].get("snapshotPath", "board-snapshot.json")).read_bytes())
        cards = data.get("tasks", data.get("cards")) if isinstance(data, dict) else data
        if not isinstance(cards, list):
            raise ValueError("invalid board snapshot")

    def morning():
        text = (home/"board-data.js").read_text(encoding="utf-8-sig").strip()
        if not text.startswith("window.DSH_BOARD_DATA = ") or not text.endswith(";"):
            raise ValueError("invalid board data")
        data = json.loads(text.removeprefix("window.DSH_BOARD_DATA = ")[:-1])
        if not data.get("generatedAt") or not (home/"handoff.md").read_text(encoding="utf-8-sig").strip():
            raise ValueError("missing morning products")

    report["python"] = {"ok": sys.version_info >= (3, 12), "version": sys.version.split()[0]}
    if not report["python"]["ok"]:
        report["python"]["fix"] = "Use Python 3.12 or later."
    check("config", config, "Check config.json against config.schema.json.")
    for src in PLUGINS:
        name = Path(src).name
        check(name, lambda: mount(name), "Verify installation.json and the installed bundle; rerun sync.")
    check("lock", lock, "Wait for the active operation or initialize the home.")
    check("snapshot", snapshot, "Export the Team task list to the configured snapshotPath.")
    check("morning", morning, "Run morning-scan.py to refresh board-data.js and handoff.md.")
    ok = all(row["ok"] for row in report.values())
    print(json.dumps(dict(ok=ok, checks=report)))
    return 0 if ok else 1


def run(args):
    home = Path(os.environ.get("DSH_CHIEF_HOME", Path.home()/".dsh-chief")).resolve()
    if home.is_relative_to(ROOT) and home != ROOT/"local":
        raise ValueError("choose an external home or local/")
    if args.command == "doctor":
        return doctor(home)
    if args.command == "backups":
        cfg = json.loads((home/"config.json").read_bytes())
        print(json.dumps(list_backups(home, cfg)))
        return
    if args.command == "restore":
        if not args.id:
            raise ValueError("restore requires a snapshot ID")
        with contextlib.nullcontext() if args.dry_run else locked(home):
            cfg = json.loads((home/"config.json").read_bytes())
            validate(cfg, json.loads((ROOT/"config.schema.json").read_bytes()))
            restore(home, cfg, args.id, args.target, args.dry_run)
        return
    with contextlib.nullcontext() if args.dry_run else locked(home):
        if args.command == "init":
            sources = [(ROOT/"config.example.json", home/"config.json"), (ROOT/DASHBOARD, home/DASHBOARD)]
            templates = ROOT/"templates"
            for p in templates.rglob("*.example.md"):
                sources.append((p, home/p.relative_to(templates).with_suffix("").with_suffix(".md")))
            for src, dest in sources:
                if not dest.exists():
                    if args.dry_run:
                        print("init", dest.relative_to(home))
                    else:
                        atomic(dest, src.read_bytes())
            if not args.dry_run:
                validate(json.loads((home/"config.json").read_bytes()), json.loads((ROOT/"config.schema.json").read_bytes()))
            return
        validate(json.loads((home/"config.json").read_bytes()), json.loads((ROOT/"config.schema.json").read_bytes()))
        receipt = home/"installation.json"
        old = json.loads(receipt.read_bytes()) if receipt.exists() else {}
        location = args.dsh_plugins_dir or old.get("dir")
        if not location:
            raise ValueError("supply --dsh-plugins-dir")
        dest = Path(location).resolve()
        if (dest.is_relative_to(ROOT) or dest.is_relative_to(home) or home.is_relative_to(dest)
                or (old and old["dir"] != str(dest))):
            raise ValueError("conflicting install location")
        if args.command == "verify" and not old:
            raise ValueError("no installation receipt")
        names = [Path(src).name for src in PLUGINS]
        for name in names:
            path = dest/name
            if old:
                verify_bundle(dest, name, old)
            elif os.path.lexists(path):
                raise ValueError("unmanaged bundle exists")
        if args.dry_run:
            for name in names:
                print(args.command, name)
            if args.command == "sync":
                register_links(dest, names, args)
            return
        if args.command == "verify" or (args.command == "uninstall" and not old):
            return
        dest.mkdir(parents=True, exist_ok=True)
        generation = None
        moved, installed = [], []
        with tempfile.TemporaryDirectory(prefix=".chief-", dir=dest) as scratch:
            stage = Path(scratch)
            try:
                if args.command == "sync":
                    generation = Path(tempfile.mkdtemp(prefix="bundle-", dir=home))
                    hashes = {}
                    for src, name in zip(PLUGINS, names):
                        bundle = generation/name
                        shutil.copytree(ROOT/src, bundle, ignore=shutil.ignore_patterns("test*", "__pycache__"))
                        validate_bundle(bundle)
                        patch = bundle/"cordis.patch.yml"
                        with patch.open("a", encoding="utf-8") as f:
                            f.write("      config:\n        chiefHome: " + json.dumps(str(home)) + "\n")
                        hashes[name] = manifest(bundle)
                        target = stage/name
                        if args.mode == "copy":
                            shutil.copytree(bundle, target)
                        elif os.name == "nt":
                            import _winapi
                            _winapi.CreateJunction(str(bundle), str(target))
                        else:
                            target.symlink_to(bundle, target_is_directory=True)
                for name in names:
                    if old:
                        (dest/name).rename(stage/("old-"+name))
                        moved.append(name)
                    if generation:
                        (stage/name).rename(dest/name)
                        installed.append(name)
                if generation:
                    state = dict(dir=str(dest), generation=str(generation), mode=args.mode, hashes=hashes)
                    atomic(receipt, json.dumps(state).encode())
                else:
                    receipt.unlink()
            except BaseException:
                for name in reversed(installed):
                    remove(dest/name)
                for name in reversed(moved):
                    (stage/("old-"+name)).rename(dest/name)
                if generation:
                    remove(generation)
                raise
        if old:
            prior = Path(old["generation"])
            if prior.parent == home and prior.name.startswith("bundle-"):
                remove(prior)
        # An interrupted CLI run can be retried against the same stable bundle paths.
        if args.command == "sync":
            if not (home/DASHBOARD).exists():
                atomic(home/DASHBOARD, (ROOT/DASHBOARD).read_bytes())
            register_links(dest, names, args)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["init", "sync", "verify", "uninstall", "doctor", "backups", "restore"])
    p.add_argument("id", nargs="?")
    p.add_argument("--target", type=Path)
    p.add_argument("--dsh-plugins-dir")
    cli = p.add_mutually_exclusive_group()
    cli.add_argument("--dsh-bin")
    cli.add_argument("--no-dsh-cli", action="store_true")
    p.add_argument("--profile")
    p.add_argument("--mode", choices=["junction", "copy"], default="junction")
    p.add_argument("--dry-run", action="store_true")
    try:
        args = p.parse_args()
        if args.command != "restore" and (args.id is not None or args.target is not None):
            p.error("snapshot ID and --target require restore")
        sys.exit(run(args))
    except subprocess.CalledProcessError as e:
        sys.exit(f"dsh plugin add failed ({e.returncode}); retry sync after resolving the CLI error")
    except (OSError, ValueError, KeyError) as e:
        sys.exit(str(e) if isinstance(e, ValueError) else "local installation failed")
