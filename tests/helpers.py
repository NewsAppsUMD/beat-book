"""Stand-ins and fixtures shared by the test files: a deterministic embedder,
a small corpus, fake Anthropic and HTTP clients, an isolated library, and a
book built into it. Anything used by one test file only stays in that file."""

import asyncio
import hashlib
import re

import numpy as np

from beatbook.providers.chat_provider import ChatResponse


class HashEmbed:
    """Deterministic bag-of-words embedder: texts sharing words score high."""
    model_name = "hash-test"
    dimensions = 256
    batch_size = 64
    max_parallel = 1

    def embed(self, texts):
        out = []
        for t in texts:
            v = np.zeros(self.dimensions, dtype=np.float32)
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                if len(w) < 3:
                    continue
                h = int(hashlib.md5(w.encode()).hexdigest(), 16)
                v[h % self.dimensions] += 1.0
            if not v.any():
                v[0] = 1.0
            out.append(v.tolist())
        return out


def four_story_result():
    from beatbook.corpus.pipeline import PipelineResult
    stories = [{"title": f"Story {i}", "content": f"text about topic {i} council"} for i in range(4)]
    topics = {"Parks": [0, 1], "Schools": [2, 3]}
    return PipelineResult(
        stories=stories, topics=topics,
        story_topics=[["Parks"], ["Parks"], ["Schools"], ["Schools"]],
        broad_topics=dict(topics), specific_topics={},
    )


class FakeBlock:
    def __init__(self, **kw): self.__dict__.update(kw)


class FakeStream:
    def __init__(self, message): self.message = message
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def __iter__(self): return iter([])
    def get_final_message(self): return self.message


def fake_http(monkeypatch, routes):
    """Route page_fetcher's httpx client through a MockTransport."""
    import httpx
    from beatbook.research import page_fetcher as pf
    calls = []
    def handler(request):
        calls.append(str(request.url))
        status, headers, body = routes[str(request.url)]
        return httpx.Response(status, headers=headers, content=body)
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(pf, "_is_blocked_ip", lambda host: host.startswith("10.") or host == "internal")
    monkeypatch.setattr(pf, "_firecrawl_available", lambda: False)
    return calls


PARKS_DRAFT = ("# Parks Beat Book\n\n*A guide*\n\n## Beat Overview\n\n"
         "The city council voted to approve the parks department budget in March.\n\n"
         "## Key Sources & Players\n\n- **Jane Doe** — parks director since 2020.\n")


class LocalWriter:
    """Stands in for an Ollama chat provider: no Anthropic key involved."""
    explore_model = agent_model = write_model = label_model = normalize_model = "local-test"

    def create(self, **kw):
        return ChatResponse(content=[{"type": "text", "text": "{}"}], stop_reason="end_turn")


def isolate(tmp_path, monkeypatch):
    from beatbook.jobs import stages
    from beatbook.library import store
    monkeypatch.setattr(store, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(store, "LIBRARY_PATH", tmp_path / "library.json")

    async def replay(pipeline_result, provider, on_message, on_beat_book, *a, trace=None, **kw):
        if trace is not None:
            trace.update({"stories_read": [], "tool_calls": [], "model_calls": []})
        await on_beat_book("draft.md", PARKS_DRAFT)
    monkeypatch.setattr(stages, "run_agent", replay)
    return store


INVITE = "press-pass"


def enter_demo(tmp_path, monkeypatch):
    """The app as a hosted demo, and a function that lets one more browser in.
    It returns that browser's client and its workspace."""
    from fastapi.testclient import TestClient
    from beatbook import app as app_module
    from beatbook import demo
    from beatbook.library import store
    isolate(tmp_path / "default", monkeypatch)
    (tmp_path / "default").mkdir(exist_ok=True)
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("INVITE_CODES", f"other, {INVITE}")
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    for name in ("book_jobs", "ingest_jobs"):
        monkeypatch.setattr(app_module, name, {})
    monkeypatch.setattr(app_module, "job_queue", None)
    monkeypatch.setattr(store, "_WORKSPACES", {})
    monkeypatch.setattr(demo, "_wrong_codes", {})

    def browser():
        client = TestClient(app_module.app, headers={"X-Beatbook": "1"})
        assert client.post("/api/enter", json={"code": INVITE}).status_code == 200
        return client, store.workspace(client.cookies[demo.COOKIE].partition(".")[0])
    return browser


def built_book(tmp_path, monkeypatch):
    """Build a real (research-off) book into tmp_path and return its pieces."""
    from beatbook.jobs import build_job
    store = isolate(tmp_path, monkeypatch)
    rec = store.create_book(title="Parks", desired_stem="parks_beat_book", num_stories=4,
                            num_topics=2, selected_topics=["Parks", "Schools"], style="narrative")

    async def emit(ev):
        pass

    asyncio.run(build_job.run_generation(rec["id"], four_story_result(), ["Parks", "Schools"], emit,
                                    anthropic_key="", embed_client=HashEmbed(), target_words=1000,
                                    chat_provider=LocalWriter(), web_research=False))
    return store, store.get_book(rec["id"])


NEW_STORIES = [
    {"title": "Lake funding cut", "content": "The parks department cut lake maintenance funding by a third in June. " * 6,
     "link": "https://news.example.com/lake"},
    {"title": "Ranger hiring", "content": "The department hired both new park rangers in August after a long search. " * 6},
]


def update_book(book, kind, stories=None, key="", events=None):
    from beatbook.jobs import update_job
    events = events if events is not None else []

    async def emit(ev):
        events.append(ev)

    asyncio.run(update_job.run_update(book["id"], kind, stories, emit, key, lambda model: HashEmbed(),
                                chat_provider=LocalWriter()))
    return events


CHA_DRAFT = """# CHA Beat Book

## Beat Overview

The Chicago Housing Authority is run by a board appointed by the mayor.

## Key Sources & Players

- **Keith Pettigrew** — CEO of the Chicago Housing Authority, appointed over the mayor's objection.
- **Matthew Brewer** — former board chair who certified the appointment.

## Calendar & Recurring Events

| When | What |
|---|---|
| Monthly | CHA board meeting at agency headquarters |
"""

# A sentence that is on the fake CHA page word for word, for facts the quote check accepts.
GOOD_QUOTE = "Keith Pettigrew officially began his tenure as Chief Executive Officer of the Chicago Housing Authority on April 20, 2026."
