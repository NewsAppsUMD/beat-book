"""Folders, and stacking books that were built from the same stories."""

import json

import pytest

import source_groups as sg
from test_transparency import _pipeline_result
from test_web_research_toggle import _isolate


def _stories(n, prefix="Story"):
    return [{"title": f"{prefix} {i}", "content": f"Text of {prefix.lower()} {i}."} for i in range(n)]


def _book(store, title="Parks", **kw):
    return store.create_book(title=title, desired_stem="parks_beat_book", num_stories=4, num_topics=1,
                             selected_topics=["Parks"], **kw)


# ── Story fingerprints ───────────────────────────────────────────────────────

def test_a_story_key_ignores_spacing_and_case_but_not_wording():
    a = {"title": "Lake funding cut", "content": "The parks department cut funding."}
    assert sg.story_key(a) == sg.story_key({"title": " lake  FUNDING cut", "content": "The parks\ndepartment cut funding. "})
    assert sg.story_key(a) != sg.story_key({**a, "content": "The parks department restored funding."})
    assert sg.fingerprint([a, dict(a), "not a story"]) == [sg.story_key(a)]


def test_a_rebuild_with_a_story_added_matches_but_a_different_beat_does_not():
    base = sg.fingerprint(_stories(10))
    groups = {"g1": base, "g2": sg.fingerprint(_stories(10, "Other"))}
    assert sg.closest_group(base, groups) == "g1"
    assert sg.closest_group(sg.fingerprint(_stories(11)), groups) == "g1"             # 10 of 11 shared
    assert sg.closest_group(sg.fingerprint(_stories(5) + _stories(5, "New")), groups) is None
    assert sg.closest_group([], groups) is None and sg.closest_group(base, {}) is None


# ── Source groups in the library ─────────────────────────────────────────────

def test_books_from_the_same_stories_share_a_group(tmp_path, monkeypatch):
    _, store = _isolate(tmp_path, monkeypatch)
    first = _book(store, source_keys=sg.fingerprint(_stories(10)))
    again = _book(store, "Parks, in depth", source_keys=sg.fingerprint(_stories(11)))
    other = _book(store, "Schools", source_keys=sg.fingerprint(_stories(10, "School")))
    assert first["source_group"] == again["source_group"] != other["source_group"]
    assert "source_group" not in _book(store, "No keys")
    # Adding stories later changes the book, not the group it was filed under.
    store.update_book(first["id"], num_stories=40)
    assert store.get_book(first["id"])["source_group"] == first["source_group"]


def test_existing_books_are_grouped_from_their_saved_stories(tmp_path, monkeypatch):
    _, store = _isolate(tmp_path, monkeypatch)
    for i, (title, stories, model) in enumerate([("Parks", _stories(6), "claude-sonnet-4-6"),
                                                 ("Parks again", _stories(6), "claude-sonnet-5-6"),
                                                 ("Schools", _stories(6, "School"), "")]):
        rec = _book(store, title)
        store.update_book(rec["id"], status="ready", created_at=100 + i)
        (tmp_path / f"{rec['stem']}_sources.json").write_text(json.dumps(stories))
        if model:
            (tmp_path / f"{rec['stem']}.manifest.json").write_text(json.dumps({"providers": {"chat": {"write_model": model}}}))
    queued = _book(store, "Still queued")                      # no files yet: left alone

    assert store.backfill_source_groups() == 3
    parks, again, schools = [b for b in reversed(store.list_books()) if b["id"] != queued["id"]]
    assert parks["source_group"] == again["source_group"] != schools["source_group"]
    assert [parks["write_model"], again["write_model"], schools["write_model"]] == ["claude-sonnet-4-6", "claude-sonnet-5-6", ""]
    assert "source_group" not in store.get_book(queued["id"])
    assert store.backfill_source_groups() == 0                 # nothing left to do on the next start


# ── Folders ──────────────────────────────────────────────────────────────────

def test_folders_are_created_renamed_and_listed_by_name(tmp_path, monkeypatch):
    _, store = _isolate(tmp_path, monkeypatch)
    z, a = store.create_folder("  Zoning   desk "), store.create_folder("City Hall")
    assert z["name"] == "Zoning desk"
    assert [f["name"] for f in store.list_folders()] == ["City Hall", "Zoning desk"]
    assert store.rename_folder(a["id"], "Annapolis")["name"] == "Annapolis"
    assert store.rename_folder(a["id"], "annapolis")["name"] == "annapolis"       # its own name is not a clash
    assert store.rename_folder("nope", "X") is None
    for bad, why in [("", "needs a name"), ("ZONING DESK", "already a folder"), ("x" * 61, "at most 60")]:
        with pytest.raises(store.FolderError, match=why):
            store.create_folder(bad)
    assert (tmp_path / "folders.json").exists()


def test_moving_a_book_does_not_mark_it_as_changed(tmp_path, monkeypatch):
    _, store = _isolate(tmp_path, monkeypatch)
    folder, book = store.create_folder("City Hall"), _book(store)
    moved = store.move_book(book["id"], folder["id"])
    assert moved["folder_id"] == folder["id"] and moved["updated_at"] == book["updated_at"]
    assert "folder_id" not in store.move_book(book["id"], None)
    with pytest.raises(store.FolderError, match="no longer exists"):
        store.move_book(book["id"], "nope")
    assert store.move_book("nope", None) is None


def test_deleting_a_folder_keeps_its_books(tmp_path, monkeypatch):
    _, store = _isolate(tmp_path, monkeypatch)
    folder = store.create_folder("City Hall")
    ids = [_book(store, t, folder_id=folder["id"])["id"] for t in ("One", "Two")]
    assert store.delete_folder(folder["id"]) == 2
    assert store.list_folders() == [] and len(store.list_books()) == 2
    assert all("folder_id" not in store.get_book(i) for i in ids)
    assert store.delete_folder(folder["id"]) is None


def test_a_new_build_is_filed_with_earlier_builds_of_the_same_stories(tmp_path, monkeypatch):
    _, store = _isolate(tmp_path, monkeypatch)
    hall, desk = store.create_folder("City Hall"), store.create_folder("Desk")
    keys = sg.fingerprint(_stories(8))
    first = _book(store, source_keys=keys, folder_id=hall["id"])
    assert _book(store, "Second", source_keys=keys)["folder_id"] == hall["id"]            # follows the first
    assert _book(store, "Chosen", source_keys=keys, folder_id=desk["id"])["folder_id"] == desk["id"]
    # The builds are now split across two folders, so there is no one place to follow.
    assert "folder_id" not in _book(store, "Fourth", source_keys=keys)
    assert "folder_id" not in _book(store, "Gone", source_keys=keys, folder_id="nope")
    assert "folder_id" not in _book(store, "Other beat", source_keys=sg.fingerprint(_stories(8, "X")))
    assert first["folder_id"] == hall["id"]


# ── Endpoints ────────────────────────────────────────────────────────────────

def _client(tmp_path, monkeypatch):
    import app as app_module
    from fastapi.testclient import TestClient
    _, store = _isolate(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(app_module, "job_queue", None)
    monkeypatch.setattr(app_module, "book_jobs", {})
    return TestClient(app_module.app), app_module, store


def test_folder_endpoints(tmp_path, monkeypatch):
    client, _, store = _client(tmp_path, monkeypatch)
    folder = client.post("/folders", json={"name": "City Hall"}).json()
    assert client.post("/folders", json={"name": "city hall"}).status_code == 400
    assert client.post("/folders", json={}).json()["error"] == "A folder needs a name."
    assert client.patch(f"/folders/{folder['id']}", json={"name": "Annapolis"}).json()["name"] == "Annapolis"
    assert client.patch("/folders/nope", json={"name": "X"}).status_code == 404

    book = _book(store)
    assert client.patch(f"/books/{book['id']}", json={"folder_id": folder["id"]}).json()["folder_id"] == folder["id"]
    # Renaming a book says nothing about its folder, so the folder stays.
    assert client.patch(f"/books/{book['id']}", json={"title": "Parks 2"}).json()["folder_id"] == folder["id"]
    assert client.patch(f"/books/{book['id']}", json={"folder_id": "nope"}).status_code == 400
    assert "folder_id" not in client.patch(f"/books/{book['id']}", json={"folder_id": None}).json()

    client.patch(f"/books/{book['id']}", json={"folder_id": folder["id"]})
    assert client.delete(f"/folders/{folder['id']}").json() == {"ok": True, "books_unfiled": 1}
    assert client.get("/folders").json() == [] and len(client.get("/books").json()) == 1
    assert client.delete(f"/folders/{folder['id']}").status_code == 404


def test_a_new_book_is_grouped_and_filed_when_it_is_created(tmp_path, monkeypatch):
    client, app_module, store = _client(tmp_path, monkeypatch)
    app_module.sessions["s1"] = app_module.SessionData(pipeline_result=_pipeline_result())
    try:
        folder = store.create_folder("City Hall")
        new = lambda **kw: store.get_book(client.post("/books", json={"session_id": "s1", "selected_topics": ["Parks"], **kw}).json()["book_id"])
        first, second = new(folder_id=folder["id"]), new()
        assert first["source_group"] == second["source_group"]
        assert first["folder_id"] == second["folder_id"] == folder["id"]
    finally:
        app_module.sessions.pop("s1", None)
