"""In the hosted demo each visitor's Anthropic key pays for their own work,
and is kept nowhere but in memory while it does."""

import asyncio
import os

import pytest

from helpers import HashEmbed, LocalWriter, four_story_result, isolate

KEY = "sk-ant-" + "test0key" * 4


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from beatbook import app as app_module
    isolate(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module, "job_queue", None)
    monkeypatch.setattr(app_module, "book_jobs", {})
    app_module.sessions["k1"] = app_module.SessionData(pipeline_result=four_story_result())
    yield TestClient(app_module.app), app_module
    app_module.sessions.pop("k1", None)


@pytest.fixture
def demo_client(client, monkeypatch):
    # Past the gate, which test_demo.py covers: only the key is in question here.
    from beatbook import demo
    monkeypatch.setattr(demo, "enabled", lambda: True)
    return client


def test_locally_the_servers_key_is_used_and_a_header_is_ignored(client, monkeypatch):
    http, app_module = client
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-server")
    made = http.post("/books", json={"session_id": "k1"}, headers={"X-Anthropic-Key": KEY}).json()
    assert app_module.book_jobs[made["book_id"]].anthropic_key == "from-the-server"


@pytest.mark.parametrize("key", [None, "", "nope", "sk-ant-short", KEY + " x", "sk-ant-" + "é" * 20])
def test_no_usable_key_means_no_work(demo_client, monkeypatch, key):
    http, app_module = demo_client
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-server")
    headers = {} if key is None else {"X-Anthropic-Key": key.encode()}
    for path, body in (("/books", {"session_id": "k1"}), ("/process", {"stories": []}), ("/api/check-key", {}),
                       ("/books/x/updates", {"kind": "research"}), ("/ingest/start", None)):
        r = http.post(path, json=body, headers=headers)
        assert r.status_code == 401 and r.json()["code"] == "key", path
        assert not key or key not in r.text
    assert not app_module.book_jobs


def test_the_visitors_key_reaches_the_job_and_then_is_dropped(demo_client, monkeypatch, tmp_path, capsys):
    from beatbook.jobs import stages, worker
    http, app_module = demo_client
    given = []

    def provider(api_key=None):
        given.append(api_key)
        return LocalWriter()

    async def no_research(**kw):
        given.append(kw["anthropic_api_key"])
        raise RuntimeError("research is down")

    monkeypatch.setattr(worker, "get_chat_provider", provider)
    monkeypatch.setattr(worker, "get_embed_client", lambda **kw: HashEmbed())
    monkeypatch.setattr(stages, "run_research_agent", no_research)
    made = http.post("/books", json={"session_id": "k1"}, headers={"X-Anthropic-Key": KEY}).json()
    job = app_module.book_jobs[made["book_id"]]
    assert job.anthropic_key == KEY and KEY not in repr(job)

    async def go():
        q = asyncio.Queue()
        task = asyncio.create_task(worker.generation_worker(q, app_module.book_jobs))
        await q.put(job.book_id)
        await asyncio.wait_for(q.join(), timeout=20)
        task.cancel()
    asyncio.run(go())

    assert given == [KEY, KEY]
    assert job.status == "ready" and job.anthropic_key == ""
    out = capsys.readouterr()
    assert KEY not in out.out + out.err and KEY not in str(job.events)
    files = [f for f in tmp_path.rglob("*") if f.is_file()]
    assert files and not [f for f in files if KEY.encode() in f.read_bytes()]


def test_the_host_keys_are_dropped_at_startup(monkeypatch):
    from beatbook import demo
    for name in demo._HOST_KEYS + ("OPENAI_API_KEY", "CHAT_PROVIDER", "RESEARCH_PROVIDER"):
        monkeypatch.setenv(name, "host")
    monkeypatch.delenv("DEMO_MODE", raising=False)
    demo.configure()
    assert os.environ["ANTHROPIC_API_KEY"] == "host"
    monkeypatch.setenv("DEMO_MODE", "1")
    demo.configure()
    assert not [n for n in demo._HOST_KEYS if n in os.environ]
    assert os.environ["OPENAI_API_KEY"] == "host" and os.environ["CHAT_PROVIDER"] == "anthropic"


def test_checking_a_key(demo_client, monkeypatch):
    import anthropic
    import httpx
    http, _ = demo_client
    answer = {}

    class Models:
        def list(self, limit):
            if answer.get("raise"):
                raise answer["raise"]

    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: type("C", (), {"models": Models()})())
    ask = lambda: http.post("/api/check-key", headers={"X-Anthropic-Key": KEY})
    assert ask().json() == {"ok": True}
    resp = httpx.Response(401, request=httpx.Request("GET", "https://api.anthropic.com"))
    answer["raise"] = anthropic.AuthenticationError("bad", response=resp, body=None)
    assert ask().status_code == 401
    answer["raise"] = anthropic.APIConnectionError(request=resp.request)
    assert ask().status_code == 502
