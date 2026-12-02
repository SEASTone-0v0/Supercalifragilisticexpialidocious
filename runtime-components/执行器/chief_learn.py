"""Update local habits or register a user-approved S11 playbook."""
import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"tools"))
from local_io import atomic, locked


class CapacityError(ValueError):
    pass


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def check_sensitive(text, terms):
    value = normalized(text)
    if any(normalized(term) in value for term in terms if term.strip()):
        raise ValueError("sensitive term")


def cell(value):
    if value and ("<!--" in value or "-->" in value):
        raise ValueError("table cells cannot contain HTML comment delimiters")
    if not value or not value.strip() or "|" in value or not value.isprintable():
        raise ValueError("expected a single nonempty table cell")
    return value.strip()


def save_lines(lines):
    return ("\n".join(lines).rstrip("\n") + "\n").encode()


def habit(args, home, terms):
    path = home/"habits.md"
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    category, trigger = cell(args.category), cell(args.trigger)
    key = (normalized(category), normalized(trigger))
    old = (key[0], normalized(cell(args.replace))) if isinstance(args.replace, str) else key
    positions = {}
    for i, line in enumerate(lines):
        if not line.startswith("|"):
            continue
        row = [s.strip() for s in line.strip("|").split("|")]
        if row == ["类别", "触发条件", "规则"] or all(s == "---" for s in row):
            continue
        if len(row) != 3:
            raise ValueError("malformed habit table")
        entry = normalized(row[0]), normalized(row[1])
        if entry in positions:
            raise ValueError("duplicate habit key")
        positions[entry] = i
    if args.delete:
        if args.rule:
            raise ValueError("delete does not take a rule")
        if key in positions:
            lines.pop(positions[key])
    else:
        rule = cell(args.rule)
        check_sensitive(" ".join((category, trigger, rule)), terms)
        row = f"| {category} | {trigger} | {rule} |"
        if args.replace and old not in positions:
            raise ValueError("habit to replace is missing")
        if old != key and key in positions:
            raise ValueError("replacement collides with another habit")
        if old in positions:
            lines[positions[old]] = row
        else:
            if len(positions) >= 25:
                raise CapacityError
            lines.append(row)
    data = save_lines(lines)
    if len(data) > 2304 and not args.delete:
        raise CapacityError
    atomic(path, data)


def playbook(args, home, terms):
    text = Path(args.path).read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    if not lines or len(lines) > 60 or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("expected frontmatter and at most 60 lines")
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        name, sep, value = line.partition(":")
        if not sep or name in fields:
            raise ValueError("invalid frontmatter")
        fields[name] = cell(value.strip())
    key = fields.get("id", "")
    if not re.fullmatch("[a-z][a-z0-9_-]{0,47}", key) or key == "index" or Path(key).is_reserved():
        raise ValueError("invalid playbook id")
    if fields.get("tier") not in {"fast", "code", "deep"}:
        raise ValueError("invalid tier")
    trigger = fields.get("trigger")
    if not trigger or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fields.get("verified_on", "")):
        raise ValueError("trigger and ISO verification date required")
    date.fromisoformat(fields["verified_on"])
    headings = ["背景", "问题", "处置", "结果", "复现"]
    sections = [i for i in range(end+1, len(lines)) if lines[i].startswith("## ")]
    if [lines[i][3:].strip() for i in sections] != headings:
        raise ValueError("expected the five template sections")
    for start, stop in zip(sections, sections[1:] + [len(lines)]):
        if not any(line.strip() for line in lines[start+1:stop]):
            raise ValueError("empty playbook section")
    check_sensitive(text, terms)
    folder = home/"playbooks"
    index = folder/"INDEX.md"
    entries = index.read_text(encoding="utf-8-sig").splitlines()
    prefix = f"- [{key}]({key}.md) "
    row = prefix + trigger
    matches = [i for i, line in enumerate(entries) if line.startswith(prefix)]
    if len(matches) > 1:
        raise ValueError("duplicate index entry")
    if matches:
        entries[matches[0]] = row
    elif sum(s.startswith("- ") for s in entries) >= 20:
        raise CapacityError
    else:
        entries.append(row)
    target = folder/(key+".md")
    previous = target.read_bytes() if target.exists() else None
    atomic(target, text.encode())
    try:
        atomic(index, save_lines(entries))
    except OSError:
        if previous is None:
            target.unlink()
        else:
            atomic(target, previous)
        raise


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True)
    habits = commands.add_parser("habit").add_subparsers(required=True)
    update = habits.add_parser("upsert")
    for field in ("category", "trigger"):
        update.add_argument("--"+field, required=True)
    update.add_argument("--rule")
    mode = update.add_mutually_exclusive_group()
    mode.add_argument("--delete", action="store_true")
    mode.add_argument("--replace", nargs="?", const=True, metavar="OLD_TRIGGER")
    update.set_defaults(action=habit)
    register = commands.add_parser("playbook").add_subparsers(required=True).add_parser("register")
    register.add_argument("path")
    register.set_defaults(action=playbook)
    args = parser.parse_args()
    home = Path(os.environ.get("DSH_CHIEF_HOME", Path.home()/".dsh-chief"))
    with locked(home):
        terms = json.loads((home/"config.json").read_bytes())["guard"]["sensitiveTerms"]
        if not isinstance(terms, list) or not all(isinstance(x, str) for x in terms):
            raise ValueError("invalid sensitiveTerms")
        args.action(args, home, terms)


if __name__ == "__main__":
    try:
        main()
    except CapacityError:
        print("请先合并现有条目。", file=sys.stderr)
        sys.exit(3)
    except (ValueError, KeyError, TypeError, OSError):
        sys.exit("Invalid input, configuration, or local file.")
