"""Trusted test/demo bootstrap; never accepts worker-controlled configuration."""
import hashlib
import json
from pathlib import Path

from adapter import Adapter, sha256

BASE = Path(__file__).resolve().parent
BUNDLE = BASE / "fixtures" / "synthetic_bundle.json"
ALPHA = "project-alpha-001"
BETA = "project-beta-002"
APPROVED = "SYNTHETIC_APPROVED_CANARY_7d3a"
PROFILE = "SYNTHETIC_PROFILE_CANARY_1a6e"
SECRET = "SYNTHETIC_SECRET_CANARY_83bf"
BETA_MARKER = "SYNTHETIC_BETA_CANARY_f209"


def bootstrap(directory, *, populate=True):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fixture = json.loads(BUNDLE.read_text(encoding="utf-8"))
    documents = fixture["approved_documents"]
    policy = {k: v for k, v in fixture.items() if k != "notice"}
    policy["approved_documents"] = [
        {**{k: v for k, v in doc.items() if k != "body"}, "sha256": sha256(doc["body"])}
        for doc in documents
    ]
    policy_path = directory / "trusted-policy.json"
    policy_path.write_text(json.dumps(policy, indent=2) + "\n", encoding="utf-8")
    pin = hashlib.sha256(policy_path.read_bytes()).hexdigest()
    adapter = Adapter.provision(directory / "store", policy_path, pin)
    if populate:
        for doc in documents:
            adapter.import_document("manager", doc["project_id"], doc["doc_id"], doc["version"], doc["body"])
    return adapter, policy_path, pin, documents
