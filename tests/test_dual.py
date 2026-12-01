import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

from datongling import llm
from datongling.config import load_config, provider_access
from datongling.db import Database
from datongling.schemas import ExtractionResult


@pytest.mark.parametrize("cli,flag", [("agy","--sandbox"), ("codex","--ephemeral"),
    ("claude","--no-session-persistence"), ("gemini","--approval-mode"), ("opencode","run")])
def test_commands(cli, flag):
    cmd = llm.agent_args(cli, "chosen", "hello", [])
    assert flag in cmd and "chosen" in cmd
    if cli == "codex":
        assert "read-only" in cmd and cmd[-1] == "-"
        images = llm.agent_args(cli, "default", "hello", [Path("a.png"), Path("b.png")])
        assert images[-6:] == ["-i", "a.png", "-i", "b.png", "--", "-"]


@pytest.mark.parametrize("cli,body", [
    ("agy", {"status":"SUCCESS","response":'{"ok":true}'}),
    ("claude", {"result":'{"ok":true}'}),
    ("gemini", {"response":'{"ok":true}'}),
    ("opencode", {"type":"text","part":{"text":'{"ok":true}'}}),
])
def test_output(cli, body):
    assert json.loads(llm.agent_text(cli, json.dumps(body))) == {"ok":True}


@pytest.mark.asyncio
async def test_timeout_cleans_images_and_directory(tmp_path, monkeypatch):
    marker = tmp_path / "cwd"
    survived = tmp_path / "child-survived"
    def command(cli, model, prompt, images):
        assert images[0].read_bytes() == b"png"
        marker.write_text(str(images[0].parent))
        child = "import time, pathlib; time.sleep(1.4); pathlib.Path(" + repr(str(survived)) + ").touch()"
        return ["-c", "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', "
                + repr(child) + "]); time.sleep(30)"]
    monkeypatch.setattr(llm, "agent_args", command)
    with pytest.raises(TimeoutError):
        await llm.run_agent("codex", sys.executable, "default", "test",
                            ["data:image/png;base64,cG5n"], .4)
    assert not Path(marker.read_text()).exists()
    await asyncio.sleep(1.5)
    assert not survived.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("quota", [0, 10])
async def test_http_agent_fallback(tmp_path, monkeypatch, quota):
    cfg = load_config(tmp_path)
    db = Database(tmp_path / "usage.db")
    cfg["budget"]["gpt_daily_max_calls"] = quota
    cfg["routes"]["doc_writer"] = ["gpt/paid", "codex/default"]
    cfg["providers"]["codex"]["executable_env"] = "TEST_AGENT_EXE"
    monkeypatch.setenv("TEST_AGENT_EXE", sys.executable)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    async def answer(*args):
        return '{"intent":"doc","title":"ok"}', "subscription", 18
    monkeypatch.setattr(llm, "run_agent", answer)
    transport = httpx.MockTransport(lambda req: httpx.Response(503))
    reply = await llm.Router(db, cfg, transport).call("doc_writer","test",ExtractionResult)
    assert (reply.provider, reply.model) == ("codex","subscription")
    expected = [("openai","failed")] if quota else []
    assert [(r["provider"],r["status"]) for r in db.rows("SELECT * FROM llm_usage")] == expected + [("codex","ok")]
    assert db.one("SELECT model FROM llm_usage WHERE provider='codex'")[0] == "subscription"
    assert provider_access({"base_url":"http://127.0.0.1:11434/v1"}) == "local"
    assert not provider_access({"base_url":"https://localhost.example/v1"})


@pytest.mark.asyncio
async def test_loopback_without_api_key(tmp_path):
    cfg = load_config(tmp_path)
    cfg["routes"]["doc_writer"] = ["ollama/installed-model"]
    def answer(request):
        assert request.url.host == "127.0.0.1"
        assert "Authorization" not in request.headers
        return httpx.Response(200, json={"choices":[{"message":{"content":'{"intent":"doc","title":"local"}'}}]})
    router = llm.Router(Database(tmp_path/"local.db"), cfg, httpx.MockTransport(answer))
    assert (await router.call("doc_writer", "test", ExtractionResult)).provider == "ollama"

@pytest.mark.asyncio
@pytest.mark.parametrize("cli,session_key", [("agy","conversation_id"),("gemini","session_id")])
async def test_session_cleanup_failure(monkeypatch,cli,session_key):
    async def run(executable,args,folder,env,stdin,timeout):
        if "--yes" in args or "--delete-session" in args:
            raise OSError("cleanup failed")
        assert "private body" not in args
        if cli=="agy":
            assert (folder/"request.txt").read_text("utf8")=="private body"
        data = {session_key:"a0000000-0000-0000-0000-000000000001","response":"{}"}
        return json.dumps(data).encode(),b""
    monkeypatch.setattr(llm,"run_hidden",run)
    assert (await llm.run_agent(cli,"agent.exe","model","private body",[],15))[0]=="{}"
