"""Jina as an embedding provider, and the cap on what a demo's host pays."""

import json

import httpx
import pytest

from beatbook.providers import embed_client as ec
from helpers import HashEmbed, enter_demo, four_story_result


@pytest.fixture
def jina(monkeypatch):
    """Answers from the front of ``replies``; records what was asked."""
    asked, replies = [], []

    def post(url, json, headers, timeout):
        asked.append((url, json, headers))
        status, body = replies.pop(0) if replies else (200, {"data": [
            {"index": i, "embedding": [float(i)]} for i in reversed(range(len(json["input"])))]})
        return httpx.Response(status, json=body)
    monkeypatch.setattr(ec.httpx, "post", post)
    monkeypatch.setattr(ec.time, "sleep", lambda s: None)
    monkeypatch.setenv("EMBED_PROVIDER", "jina")
    monkeypatch.setenv("JINA_API_KEY", "jina_test")
    monkeypatch.setenv("EMBED_CACHE", "off")
    monkeypatch.delenv("JINA_EMBED_MODEL", raising=False)
    return asked, replies


def test_vectors_come_back_in_the_order_asked(jina):
    asked, _ = jina
    client = ec.get_embed_client()
    assert client.embed(["a", "", "c"]) == [[0.0], [1.0], [2.0]] and client.embed([]) == []
    url, body, headers = asked[0]
    assert url == "https://api.jina.ai/v1/embeddings" and headers["Authorization"] == "Bearer jina_test"
    assert body == {"model": "jina-embeddings-v5-text-small", "task": "text-matching", "dimensions": 1024,
                    "truncate": True, "input": ["a", " ", "c"]}


def test_a_rate_limit_is_waited_out_and_other_errors_are_explained(jina):
    asked, replies = jina
    client = ec.get_embed_client()
    replies += [(429, {"detail": "slow down"})] * 2
    assert client.embed(["a"]) == [[0.0]] and len(asked) == 3
    replies.append((402, {"detail": "Insufficient balance", "code": "AUTHZ_INSUFFICIENT_BALANCE"}))
    with pytest.raises(RuntimeError, match="402.*Insufficient balance") as e:
        client.embed(["a"])
    assert "jina_test" not in str(e.value)
    replies += [(429, {})] * 6
    with pytest.raises(RuntimeError, match="429"):
        client.embed(["a"])


def test_jina_needs_its_key_and_is_named_where_material_goes(jina, monkeypatch):
    from beatbook.jobs.egress import egress_plan
    row = next(r for r in egress_plan() if r["stage"] == "Match citations")
    assert row["to"] == {"host": "api.jina.ai", "service": "Jina", "local": False}
    assert ec._ollama_model_name("jina-embeddings-v5-text-small") is None
    monkeypatch.delenv("JINA_API_KEY")
    with pytest.raises(RuntimeError, match="JINA_API_KEY"):
        ec.get_embed_client()


def test_only_what_is_sent_is_metered(tmp_path, monkeypatch):
    from beatbook.providers import embed_cache
    sent = []
    monkeypatch.setattr(embed_cache, "CACHE_DIR", tmp_path)
    monkeypatch.delenv("EMBED_CACHE", raising=False)
    monkeypatch.setattr(ec, "_make_embed_client", lambda m=None: HashEmbed())
    client = ec.get_embed_client(on_tokens=sent.append)
    client.embed(["x" * 400])
    client.embed(["x" * 400])
    assert sent == [101]


def test_the_hosts_daily_spend_is_capped(tmp_path, monkeypatch):
    from beatbook import app as app_module, demo
    let_in = enter_demo(tmp_path, monkeypatch)
    (a, ws_a), (b, ws_b) = let_in(), let_in()
    monkeypatch.setenv("DEMO_EMBED_TOKENS_PER_WORKSPACE", "100")
    monkeypatch.setenv("DEMO_EMBED_TOKENS_PER_DAY", "150")
    key = {"X-Anthropic-Key": "sk-ant-" + "test0key" * 4}

    def make(client, ws):
        app_module._remember_session("m1", four_story_result(), ws=ws)
        return client.post("/books", json={"session_id": "m1"}, headers=key)
    demo.embed_meter(ws_a)(100)
    assert "today's share" in make(a, ws_a).json()["error"]
    r = a.post("/process", json={"stories": [{"title": "t", "content": "c"}]}, headers=key)
    assert r.status_code == 429
    assert make(b, ws_b).status_code == 200
    app_module.book_jobs.clear()
    demo.embed_meter(ws_b)(50)
    assert "for today" in make(b, ws_b).json()["error"]
    saved = json.loads((tmp_path / "embed_spend.json").read_text())
    (tmp_path / "embed_spend.json").write_text(json.dumps({**saved, "day": "2000-01-01"}))
    assert make(b, ws_b).status_code == 200         # a new day
    monkeypatch.setenv("DEMO_MODE", "0")
    assert demo.embed_meter(ws_a) is None
