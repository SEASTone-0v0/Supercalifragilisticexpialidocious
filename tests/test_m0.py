import hashlib
import importlib
import io
import subprocess
import sys
import tarfile
import tomllib
from importlib.metadata import version
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def test_legacy_tag():
    assert git("rev-parse", "refs/tags/legacy-partial").strip() == (
        b"4f836428c57abd9b41205e93c00afc089aa8fc67"
    )


def test_archive_manifest():
    ref = "refs/heads/legacy-archive"
    paths = git("ls-tree", "-rz", "--name-only", ref).decode().split("\0")[:-1]
    assert len(paths) == 356
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", ref))) as archive:
        manifest = archive.extractfile("manifest.sha256").read().decode()
        expected = {}
        for line in manifest.splitlines():
            digest, name = line.split("  ", 1)
            expected[name] = digest
        assert set(expected) == set(paths) - {"manifest.sha256"}
        for name, digest in expected.items():
            assert hashlib.sha256(archive.extractfile(name).read()).hexdigest() == digest, name


def test_clean_room():
    assert not list(ROOT.rglob(".venv"))
    paths = git("ls-tree", "-rz", "--name-only", "legacy-archive").decode().split("\0")[:-1]
    for name in set(paths) - {".gitignore", "README.md"}:
        assert not (ROOT / name).exists(), name
    if (ROOT / "README.md").exists():
        assert (ROOT / "README.md").read_bytes() != git("show", "legacy-partial:README.md")
    modules = {p.stem for p in (ROOT / "datongling").glob("*.py")}
    assert "__main__" in modules
    assert modules <= {
        "__main__", "config", "db", "schemas", "llm", "ingest", "timeparse", "engine",
        "renderers", "scheduler", "exporter", "web_local", "adapters", "templates",
    }


def test_configuration():
    cfg = tomllib.loads((ROOT / "config.example.toml").read_text("utf-8"))
    assert cfg["app"]["timezone"] == "Asia/Shanghai"
    assert cfg["briefing"] == {"morning": "08:30", "evening": "21:30"}
    assert cfg["budget"] == {"gpt_daily_max_calls": 10, "gpt_daily_max_tokens": 80000}
    assert cfg["web"]["host"] == "127.0.0.1" and cfg["web"]["port"] == 18765
    assert cfg["onebot"]["ws_url"] == "ws://127.0.0.1:3001"
    assert cfg["wecom"]["ws_url"] == "wss://openws.work.weixin.qq.com"
    assert cfg["whitelist"] == {"qq_users": [], "qq_groups": [], "wecom_users": []}
    chains = {role: [item.split("/", 1)[0] for item in chain]
              for role, chain in cfg["routes"].items()}
    agents = ["codex", "agy", "claude", "gemini_cli", "opencode"]
    assert chains == {
        "fast_extract": ["deepseek", "kimi", "gemini"] + agents,
        "multimodal_long": ["gemini", "kimi", "codex"],
        "doc_writer": ["kimi", "deepseek", "gemini"] + agents,
        "heavy_ace": ["gpt", "deepseek", "gemini"] + agents,
    }
    providers = cfg["providers"]
    assert set(providers) == {"deepseek", "kimi", "gemini", "gpt", "ollama", *agents}
    env_keys = {p["api_key_env"] for p in providers.values() if "api_key_env" in p}
    for section in ("web", "onebot", "wecom"):
        env_keys.update(v for k, v in cfg[section].items() if k.endswith("_env"))
    assert dotenv_values(ROOT / ".env.example") == dict.fromkeys(env_keys, "")


def test_runtime():
    assert sys.version_info[:2] == (3, 12)
    for name in ("httpx", "websockets", "aiohttp", "pydantic", "dotenv", "trafilatura",
                 "pymupdf", "dateparser", "tzdata", "docx", "openpyxl", "fpdf", "markdown_it",
                 "icalendar"):
        importlib.import_module(name)
    from aibot import WSClient, WSClientOptions

    assert version("wecom-aibot-python-sdk") == "1.0.1"
    assert callable(WSClient) and callable(WSClientOptions)
    result = subprocess.check_output([sys.executable, "-m", "datongling", "--version"],
                                     cwd=ROOT, text=True)
    assert result.strip() == f"datongling {version('datongling')}"
