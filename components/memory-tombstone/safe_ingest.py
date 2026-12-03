"""Hindsight admission and local deletion ledger. The ledger never stores document text."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
from urllib.parse import quote
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from local_io import atomic, locked


def home():
    return Path(os.environ.get("DSH_CHIEF_HOME", Path.home()/".dsh-chief"))


def fingerprints(text):
    normalized = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    return tuple(hashlib.sha256(s.encode()).hexdigest() for s in (text, normalized))


def load_ledger():
    file = home()/"tombstone-ledger.json"
    if not file.exists() and not file.is_symlink():
        return {"tombstones": []}
    ledger = json.loads(file.read_bytes())
    if not isinstance(ledger["tombstones"], list):
        raise ValueError("invalid ledger")
    for row in ledger["tombstones"]:
        doc = row.get("doc_id", row.get("document_id"))
        if not isinstance(doc, str) or not doc:
            raise ValueError("invalid ledger")
        for h in [row["content_sha256"], row.get("normalized_sha256", row["content_sha256"])]:
            if not isinstance(h, str) or not re.fullmatch("[0-9a-f]{64}", h):
                raise ValueError("invalid ledger")
    return ledger


def register_tombstone(bank, document_id, content, reason=""):
    if not isinstance(document_id, str) or not document_id:
        raise ValueError("document id required")
    raw, normalized = fingerprints(content)
    row = dict(bank=bank, document_id=document_id, content_sha256=raw, normalized_sha256=normalized)
    with locked(home()):
        ledger = load_ledger()
        if row not in ledger["tombstones"]:
            ledger["tombstones"].append(row)
            atomic(home()/"tombstone-ledger.json", json.dumps(ledger).encode())


def is_tombstoned(bank, document_id, content):
    hashes = set(fingerprints(content))
    for row in load_ledger()["tombstones"]:
        if (row.get("doc_id", row.get("document_id")) == document_id or
                hashes.intersection([row["content_sha256"], row.get("normalized_sha256")])):
            return row
    return None


def raw_retain(bank, document_id, content, timestamp=None, tags=None):
    base = os.environ["HINDSIGHT_BASE_URL"].rstrip("/")
    item = dict(document_id=document_id, content=content, tags=tags or [])
    if timestamp:
        item["timestamp"] = timestamp
    req = Request(base + "/v1/default/banks/" + quote(bank, safe="") + "/memories",
                  json.dumps({"async": False, "items": [item]}).encode(),
                  {"Content-Type": "application/json"})
    with urlopen(req, timeout=300) as response:
        return json.load(response)


def safe_ingest(bank, document_id, content, timestamp=None, tags=None, source_path=None):
    try:
        cfg = json.loads((home()/"config.json").read_bytes())
        if cfg.get("hindsight", {}).get("enabled") is False:
            return False, {"reason": "hindsight-disabled"}
        guard = cfg["guard"]
        texts = [content, document_id, bank, *(tags or [])]
        if source_path is not None:
            source = Path(source_path).resolve()
            texts.append(str(source_path))
            for spec in guard["sensitivePaths"]:
                if Path(spec).is_absolute():
                    root = Path(spec)
                else:
                    name, sep, tail = spec.partition(":")
                    if not sep or name not in cfg["workspaces"]["roots"]:
                        continue
                    root = Path(cfg["workspaces"]["roots"][name])/tail
                if source.is_relative_to(root.resolve()):
                    return False, {"reason": "sensitive-path"}
            if source.is_file():
                texts.append(source.read_bytes().decode("utf8"))
        for index, term in enumerate(guard["sensitiveTerms"]):
            if term and any(term in s for s in texts):
                return False, {"reason": f"sensitive-term-{index}"}
        if any(is_tombstoned(bank, document_id, s) for s in texts):
            return False, {"reason": "tombstone"}
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RuntimeError):
        return False, {"reason": "ingest-check-failed"}
    result = raw_retain(bank, document_id, content, timestamp, tags)
    return bool(result.get("success")), {"rejected": False, "retain_result": result}
