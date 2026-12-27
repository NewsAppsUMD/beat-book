"""Separate libraries for separate visitors: nothing in one is reachable from another."""

import asyncio

import pytest

from helpers import HashEmbed, LocalWriter, four_story_result, isolate

A, B = "a" * 32, "b" * 32


@pytest.fixture
def two(tmp_path, monkeypatch):
    """A client whose requests say which of two workspaces they come from."""
    from fastapi.testclient import TestClient
    from starlette.requests import HTTPConnection
    from beatbook import app as app_module
    store = isolate(tmp_path / "default", monkeypatch)
    (tmp_path / "default").mkdir()
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(store, "_WORKSPACES", {})
    monkeypatch.setattr(app_module, "job_queue", None)
    monkeypatch.setattr(app_module, "book_jobs", {})
    monkeypatch.setattr(app_module, "ingest_jobs", {})
    a, b = store.workspace(A, create=True), store.workspace(B, create=True)

    def pick(conn: HTTPConnection):
        return {"a": a, "b": b}[conn.headers["x-test"]]

    monkeypatch.setitem(app_module.app.dependency_overrides, app_module.current_workspace, pick)
    return TestClient(app_module.app), app_module, a, b


def build(ws):
    from beatbook.jobs import build_job
    rec = ws.create_book(title="Parks", desired_stem="parks", num_stories=4, num_topics=2,
                         selected_topics=["Parks", "Schools"])

    async def emit(ev):
        pass
    asyncio.run(build_job.run_generation(rec["id"], four_story_result(), ["Parks", "Schools"], emit,
                                         anthropic_key="", embed_client=HashEmbed(), target_words=1000,
                                         chat_provider=LocalWriter(), web_research=False, ws=ws))
    return ws.get_book(rec["id"])


def test_a_build_writes_only_to_its_own_workspace(two, tmp_path):
    _, _, a, b = two
    book = build(a)
    assert book["status"] == "ready"
    assert (a.output_dir / "parks.md").is_file() and (a.sandbox_root / book["id"]).is_dir()
    assert not list(b.output_dir.iterdir())
    assert not list((tmp_path / "default").iterdir())


def test_another_workspaces_book_is_not_found(two):
    client, _, a, _ = two
    bid = build(a)["id"]
    mine, theirs = {"x-test": "a"}, {"x-test": "b"}
    assert [x["id"] for x in client.get("/books", headers=mine).json()] == [bid]
    assert client.get("/books", headers=theirs).json() == []
    for path in (f"/books/{bid}", f"/books/{bid}/files/markdown", f"/books/{bid}/versions", f"/books/{bid}/docx"):
        assert client.get(path, headers=mine).status_code == 200, path
        assert client.get(path, headers=theirs).status_code == 404, path
    assert client.patch(f"/books/{bid}", json={"title": "x"}, headers=theirs).status_code == 404
    assert client.post(f"/books/{bid}/updates", json={"kind": "research"}, headers=theirs).status_code == 404
    assert client.delete(f"/books/{bid}", headers=theirs).status_code == 404
    assert client.get(f"/books/{bid}", headers=mine).json()["title"] != "x"


def test_a_running_job_cannot_be_watched_from_another_workspace(two):
    client, app_module, a, _ = two
    rec = a.create_book(title="P", desired_stem="p", num_stories=1, num_topics=1, selected_topics=[])
    app_module.book_jobs[rec["id"]] = app_module.BookJob(
        book_id=rec["id"], workspace=a, events=[{"type": "message", "text": "private"}])
    with client.websocket_connect(f"/ws/books/{rec['id']}", headers={"x-test": "b"}) as sock:
        assert sock.receive_json() == {"type": "error", "text": "Unknown beat book."}


def test_sessions_and_ingest_jobs_stay_in_their_workspace(two):
    client, app_module, a, _ = two
    app_module._remember_session("s-own", four_story_result(), ws=a)
    app_module._remember_ingest_job(app_module.IngestJob(job_id="j1", workspace=a, done=True))
    try:
        assert client.post("/books", json={"session_id": "s-own"}, headers={"x-test": "b"}).status_code == 404
        assert client.get("/ingest/stream/j1", headers={"x-test": "b"}).status_code == 404
        assert client.get("/ingest/stream/j1", headers={"x-test": "a"}).status_code == 200
        made = client.post("/books", json={"session_id": "s-own"}, headers={"x-test": "a"}).json()
        assert app_module.book_jobs[made["book_id"]].workspace is a
    finally:
        app_module.sessions.pop("s-own", None)


def test_finished_ingest_jobs_are_dropped_past_the_cap(monkeypatch):
    from beatbook import app as app_module
    monkeypatch.setattr(app_module, "ingest_jobs", {})
    app_module._remember_ingest_job(app_module.IngestJob(job_id="running"))
    for i in range(app_module._INGEST_JOBS_CAP + 5):
        app_module._remember_ingest_job(app_module.IngestJob(job_id=f"j{i}", done=True))
    assert len(app_module.ingest_jobs) == app_module._INGEST_JOBS_CAP
    assert "running" in app_module.ingest_jobs and "j0" not in app_module.ingest_jobs


def test_workspace_ids_and_deletion(tmp_path, monkeypatch):
    from beatbook.library import store
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(store, "_WORKSPACES", {})
    for bad in ("", "..", "../" + "a" * 29, "A" * 32, "a" * 31, "a" * 32 + "\n"):
        assert store.workspace(bad, create=True) is None
    assert store.workspace(A) is None                      # not made by looking
    a = store.workspace(A, create=True)
    assert store.workspace(A) is a and store.all_workspaces() == [a]
    store.delete_workspace(A)
    assert store.workspace(A) is None and not a.output_dir.exists()
