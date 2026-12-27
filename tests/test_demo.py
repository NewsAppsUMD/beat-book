"""The hosted demo: who gets in, what one visitor may use, and how long it is kept."""

import asyncio
import io
import json
import os
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from helpers import INVITE, enter_demo, four_story_result

KEY = {"X-Anthropic-Key": "sk-ant-" + "test0key" * 4}


@pytest.fixture
def let_in(tmp_path, monkeypatch):
    return enter_demo(tmp_path, monkeypatch)


@pytest.fixture
def stranger(let_in):
    from fastapi.testclient import TestClient
    from beatbook import app as app_module
    return TestClient(app_module.app, headers={"X-Beatbook": "1"})


def session(ws, name="d1"):
    from beatbook import app as app_module
    app_module._remember_session(name, four_story_result(), ws=ws)
    return {"session_id": name}


# ── The gate ─────────────────────────────────────────────────────────────────

def test_without_demo_mode_there_is_no_gate(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from beatbook import app as app_module
    from helpers import isolate
    isolate(tmp_path, monkeypatch)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    client = TestClient(app_module.app)
    assert client.get("/books").status_code == 200
    assert client.get("/api/demo-config").json() == {"demo": False}
    assert client.post("/api/enter", json={"code": INVITE}).status_code == 404
    assert client.delete("/api/workspace").status_code == 404
    assert "content-security-policy" not in client.get("/").headers


def test_a_stranger_sees_only_the_front_page(stranger):
    for path in ("/", "/static/app.js", "/api/demo-config", "/api/version", "/healthz"):
        r = stranger.get(path)
        assert r.status_code == 200 and "content-security-policy" in r.headers, path
    for method, path in (("GET", "/books"), ("GET", "/folders"), ("GET", "/api/egress-plan"), ("GET", "/openapi.json"),
                         ("POST", "/process"), ("POST", "/api/check-key"), ("DELETE", "/api/workspace")):
        r = stranger.request(method, path)
        assert r.status_code == 401 and r.json()["code"] == "gate", path
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with stranger.websocket_connect("/ws/books/x"):
            pass


def test_the_code_gives_each_browser_its_own_workspace(let_in, stranger):
    (a, ws_a), (b, ws_b) = let_in(), let_in()
    assert ws_a is not ws_b
    ws_a.create_book(title="Mine", desired_stem="mine", num_stories=1, num_topics=1, selected_topics=[])
    assert [x["title"] for x in a.get("/books").json()] == ["Mine"] and b.get("/books").json() == []
    assert a.post("/api/enter", json={"code": INVITE.upper() + " "}).status_code == 200    # back in the same one
    assert len(a.get("/books").json()) == 1
    config = a.get("/api/demo-config").json()
    assert config["entered"] and config["expires_at"] > time.time() + 6 * 86400 and config["limits"]["max_books"] == 3
    assert stranger.get("/api/demo-config").json()["entered"] is False


def test_a_cookie_cannot_be_made_up(let_in, stranger):
    from beatbook import demo
    _, ws = let_in()
    for value in (ws.id, ws.id + ".", ws.id + "." + "0" * 64, "../x." + "0" * 64, "."):
        stranger.cookies.set(demo.COOKIE, value)
        assert stranger.get("/books").status_code == 401, value


def test_the_cookie_is_locked_down(stranger):
    r = stranger.post("/api/enter", json={"code": INVITE}, headers={"X-Forwarded-Proto": "https"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie


def test_guessing_codes_is_cut_off(stranger, monkeypatch):
    from beatbook import demo
    for _ in range(demo._MAX_WRONG):
        assert stranger.post("/api/enter", json={"code": "guess"}).status_code == 401
    assert stranger.post("/api/enter", json={"code": INVITE}).status_code == 429
    now = time.time()
    monkeypatch.setattr(demo.time, "time", lambda: now + demo._WINDOW + 1)
    assert stranger.post("/api/enter", json={"code": INVITE}).status_code == 200


def test_no_codes_set_means_nobody_gets_in(stranger, monkeypatch):
    monkeypatch.setenv("INVITE_CODES", " , ")
    for code in ("", " ", ","):
        assert stranger.post("/api/enter", json={"code": code}).status_code == 401


def test_another_site_cannot_act_for_a_visitor(let_in):
    client, ws = let_in()
    assert client.post("/folders", json={"name": "x"}, headers={"X-Beatbook": ""}).status_code == 403
    assert client.post("/folders", json={"name": "x"}).status_code == 200
    from starlette.websockets import WebSocketDisconnect
    rec = ws.create_book(title="t", desired_stem="t", num_stories=1, num_topics=1, selected_topics=[])
    with client.websocket_connect(f"/ws/books/{rec['id']}", headers={"Origin": "http://testserver"}) as sock:
        assert sock.receive_json()["type"] == "status"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws/books/{rec['id']}", headers={"Origin": "https://evil.example"}):
            pass


# ── Limits ───────────────────────────────────────────────────────────────────

def test_an_upload_too_large_is_cut_off(let_in, monkeypatch):
    monkeypatch.setenv("DEMO_MAX_UPLOAD_MB", "1")
    client, _ = let_in()
    big = b"x" * (2 * 1_048_576 + 1)
    declared = client.post("/ingest/start", files={"files": ("a.txt", big)}, headers=KEY)

    def pieces():
        for i in range(0, len(big), 65536):
            yield big[i:i + 65536]
    undeclared = client.post("/process", content=pieces(), headers={**KEY, "Content-Type": "application/json"})
    for r in (declared, undeclared):
        assert r.status_code == 413 and "1 MB" in r.json()["error"]


def test_one_over_each_count_is_refused_and_the_most_is_taken(let_in, monkeypatch):
    from beatbook import app as app_module
    client, ws = let_in()

    async def nothing(*a, **kw):
        pass
    monkeypatch.setattr(app_module, "_run_ingest_job", nothing)
    for name, value in (("MAX_FILES", 2), ("MAX_URLS", 2), ("MAX_STORIES", 2), ("MAX_STORY_CHARS", 100)):
        monkeypatch.setenv(f"DEMO_{name}", str(value))

    def upload(files, urls):
        app_module.ingest_jobs.clear()
        return client.post("/ingest/start", files=[("files", (f"{i}.txt", b"x")) for i in range(files)] or None,
                           data={"urls": "\n".join(f"https://x.example/{i}" for i in range(urls))}, headers=KEY)
    assert upload(2, 2).status_code == 200
    assert upload(3, 0).status_code == 429 and upload(0, 3).status_code == 429
    assert upload(1, 0).status_code == 200
    assert client.post("/ingest/start", data={"urls": "https://x.example"}, headers=KEY).status_code == 429   # still busy

    monkeypatch.setattr(app_module, "get_embed_client", lambda **kw: None)
    monkeypatch.setattr(app_module, "run_pipeline", lambda *a: four_story_result())

    def process(n, chars=5):
        return client.post("/process", json={"stories": [{"title": "t", "content": "x" * chars}] * n}, headers=KEY)
    assert '"done"' in process(2, 50).text
    assert process(3).status_code == 429 and process(2, 51).status_code == 429
    assert '"done"' in process(1).text              # the refused ones didn't hold the turn


def test_books_builds_and_the_queue_are_limited(let_in, monkeypatch):
    from beatbook import app as app_module
    monkeypatch.setenv("DEMO_MAX_BOOKS", "2")
    monkeypatch.setenv("DEMO_MAX_QUEUE", "2")
    (a, ws_a), (b, ws_b), (c, ws_c) = let_in(), let_in(), let_in()
    make = lambda client, ws: client.post("/books", json=session(ws), headers=KEY)
    first = make(a, ws_a)
    assert first.status_code == 200
    assert "still being worked on" in make(a, ws_a).json()["error"]
    assert make(b, ws_b).status_code == 200
    assert "busy" in make(c, ws_c).json()["error"]
    app_module.book_jobs[first.json()["book_id"]].done.set()
    assert make(c, ws_c).status_code == 200
    for j in app_module.book_jobs.values():
        j.done.set()
    second = make(a, ws_a).json()["book_id"]
    app_module.book_jobs[second].done.set()
    assert "Delete one" in make(a, ws_a).json()["error"]
    ws_a.update_book(second, status="failed")       # a failed build doesn't use up a place
    assert make(a, ws_a).status_code == 200


def test_adding_stories_counts_the_ones_already_in_the_book(let_in, monkeypatch):
    monkeypatch.setenv("DEMO_MAX_STORIES", "5")
    client, ws = let_in()
    rec = ws.create_book(title="t", desired_stem="t", num_stories=4, num_topics=1, selected_topics=[])
    ws.update_book(rec["id"], status="ready")
    for suffix in (".md", "_sources.json"):
        (ws.output_dir / f"t{suffix}").write_text("[]")
    add = lambda n: client.post(f"/books/{rec['id']}/updates", headers=KEY, json={
        "kind": "stories", "stories": [{"title": "t", "content": "c"}] * n})
    assert add(2).status_code == 429
    assert ws.get_book(rec["id"])["status"] == "ready"
    assert add(1).status_code == 200


def test_file_and_page_limits_apply_only_in_the_demo(monkeypatch):
    from beatbook.corpus import ingest
    monkeypatch.delenv("DEMO_MODE", raising=False)
    assert (ingest.max_file_bytes(), ingest.ocr_max_pages()) == (25 * 1_048_576, 100)
    monkeypatch.setenv("DEMO_MODE", "1")
    assert (ingest.max_file_bytes(), ingest.ocr_max_pages()) == (5 * 1_048_576, 20)
    with pytest.raises(ingest.IngestError, match="limit is 5 MB"):
        ingest.extract_text("a.txt", b"x" * (5 * 1_048_576 + 1))


def test_waiting_books_are_told_their_place():
    from beatbook.jobs.worker import BookJob, _tell_the_queue, jobs_ahead

    async def go():
        jobs = {i: BookJob(book_id=i) for i in "abc"}
        jobs["a"], jobs["b"] = jobs["a"], jobs["b"]
        q = asyncio.Queue()
        jobs["c"].subscribers.add(q)
        assert [jobs_ahead(jobs, j) for j in jobs.values()] == [0, 1, 2]
        jobs["a"].done.set()
        await _tell_the_queue(jobs)
        assert q.get_nowait() == {"type": "queue_position", "ahead": 1} and not jobs["c"].events
    asyncio.run(go())


# ── Expiry ───────────────────────────────────────────────────────────────────

def test_an_unused_workspace_is_deleted_and_a_busy_one_is_not(let_in, tmp_path, monkeypatch):
    from beatbook import app as app_module
    from beatbook.jobs.worker import BookJob
    (_, idle), (_, busy), (active, used) = let_in(), let_in(), let_in()
    session(idle, "gone")
    app_module.book_jobs["b"] = BookJob(book_id="b", workspace=busy)
    old = time.time() - 8 * 86400
    for ws in (idle, busy, used):
        os.utime(ws.output_dir / ".last_used", (old, old))
    active.get("/books")                            # using it keeps it

    async def one_sweep(_seconds):
        raise asyncio.CancelledError
    monkeypatch.setattr(app_module.asyncio, "sleep", one_sweep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(app_module._sweep_forever())
    assert not idle.output_dir.exists() and "gone" not in app_module.sessions
    assert busy.output_dir.exists() and used.output_dir.exists()


def test_a_visitor_can_delete_everything_now(let_in):
    from beatbook import app as app_module
    client, ws = let_in()
    made = client.post("/books", json=session(ws), headers=KEY).json()
    assert client.delete("/api/workspace").status_code == 409
    app_module.book_jobs[made["book_id"]].done.set()
    assert client.delete("/api/workspace").status_code == 200
    assert not ws.output_dir.exists() and not app_module.book_jobs
    assert client.get("/books").status_code == 401


def test_the_server_starts_and_stops_as_a_demo(let_in, monkeypatch):
    from fastapi.testclient import TestClient
    from beatbook import app as app_module, demo
    for name in demo._HOST_KEYS + ("OPENAI_API_KEY", "CHAT_PROVIDER", "RESEARCH_PROVIDER"):
        monkeypatch.setenv(name, "host")            # so the test's own changes are undone
    _, ws = let_in()
    rec = ws.create_book(title="t", desired_stem="t", num_stories=1, num_topics=1, selected_topics=[])
    with TestClient(app_module.app) as client:
        assert client.get("/healthz").json() == {"ok": True}
    assert "ANTHROPIC_API_KEY" not in os.environ
    assert ws.get_book(rec["id"])["status"] == "failed"      # interrupted by the restart


# ── Fetching what a visitor names ────────────────────────────────────────────

@pytest.fixture
def site():
    """A web server on this machine: exactly what a visitor must not reach."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"secret")

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()
    server.server_close()


def test_private_addresses_are_refused():
    from beatbook.corpus.ingest import _is_public
    for ip in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "::1", "fdaa::3", "fe80::1%en0",
               "::ffff:10.0.0.1", "64:ff9b::a00:1", "224.0.0.1", "nonsense"):
        assert not _is_public(ip), ip
    assert _is_public("8.8.8.8") and _is_public("2606:4700:4700::1111")


def test_a_name_that_changes_its_address_after_the_check_is_still_refused(site):
    import httpx
    from beatbook.corpus import ingest
    with pytest.raises(ingest.IngestError, match="private"):
        ingest.fetch_url(site)
    with pytest.raises(httpx.ConnectError, match="private"):
        ingest.http_get(site, lambda host: False)            # the first check fooled


def test_redirects_are_checked_and_long_pages_cut_off(monkeypatch):
    import httpx
    from beatbook.corpus import ingest
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.setenv("DEMO_MAX_FILE_MB", "1")
    pages = {"/in": (302, {"location": "http://10.0.0.1/x"}, b""), "/big": (200, {}, b"x" * 1_048_577),
             "/ok": (302, {"location": "/story.pdf"}, b""), "/story.pdf": (200, {"content-type": "application/pdf"}, b"hi")}
    asked, real = [], httpx.Client

    def handler(request):
        asked.append(request.url.host)
        status, headers, body = pages[request.url.path]
        return httpx.Response(status, headers=headers, content=body)
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(ingest, "_is_blocked_ip", lambda host: host.startswith("10."))
    with pytest.raises(ingest.IngestError, match="private"):
        ingest.fetch_url("https://news.example/in")
    assert "10.0.0.1" not in asked
    with pytest.raises(ingest.IngestError, match="size limit"):
        ingest.fetch_url("https://news.example/big")
    assert ingest.fetch_url("https://news.example/ok") == ("story.pdf", b"hi")


def test_a_file_that_unpacks_to_something_enormous_is_refused(monkeypatch):
    from beatbook.corpus import ingest
    monkeypatch.setattr(ingest, "MAX_UNZIPPED_BYTES", 1000)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", b"0" * 5000)
    with pytest.raises(ingest.IngestError, match="too large"):
        ingest.extract_text("a.docx", buf.getvalue())


def test_caches_are_trimmed(tmp_path, monkeypatch):
    from beatbook.providers import embed_cache
    from beatbook.research import page_fetcher as pf
    from helpers import HashEmbed
    monkeypatch.setattr(embed_cache, "CACHE_DIR", tmp_path / "e")
    monkeypatch.setattr(pf, "CACHE_DIR", tmp_path / "p")
    embed_cache.trim(), pf.trim_cache()             # nothing there yet
    cache = embed_cache.CachingEmbedClient(HashEmbed())
    cache.embed(["council vote"])
    embed_cache.trim()
    cache.embed(["council vote"])
    assert cache.hits == 1
    embed_cache.trim(max_bytes=0)
    cache.embed(["council vote"])
    assert cache.misses == 2
    pf._cache_put("https://a.example", {"fetched_at": 0})
    pf._cache_put("https://b.example", {"fetched_at": time.time()})
    os.utime(pf._cache_path("https://a.example"), (0, 0))
    pf.trim_cache()
    assert [json.loads(f.read_text())["fetched_at"] > 0 for f in (tmp_path / "p").iterdir()] == [True]


def test_the_demo_says_that_the_server_keeps_your_material(monkeypatch):
    from beatbook.jobs.egress import egress_summary
    monkeypatch.delenv("DEMO_MODE", raising=False)
    assert not egress_summary()["hosted"] and "Keep your stories and books" not in str(egress_summary())
    monkeypatch.setenv("DEMO_MODE", "1")
    hosted = egress_summary()
    assert hosted["hosted"] and hosted["rows"][0]["stage"] == "Keep your stories and books"
    assert "this machine" not in str(hosted["rows"])
