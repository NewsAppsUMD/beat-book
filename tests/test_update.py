"""Updating an existing beat book: corpus reload, versions, merging stories."""

import asyncio
import json

import pytest

import book_loader
from test_transparency import HashEmbed, _pipeline_result
from test_web_research_toggle import DRAFT, LocalWriter, _isolate


def _built_book(tmp_path, monkeypatch):
    """Build a real (research-off) book into tmp_path and return its pieces."""
    jobs, store = _isolate(tmp_path, monkeypatch)
    rec = store.create_book(title="Parks", desired_stem="parks_beat_book", num_stories=4,
                            num_topics=2, selected_topics=["Parks", "Schools"], style="narrative")

    async def emit(ev):
        pass

    asyncio.run(jobs.run_generation(rec["id"], _pipeline_result(), ["Parks", "Schools"], emit,
                                    anthropic_key="", embed_client=HashEmbed(), target_words=1000,
                                    chat_provider=LocalWriter(), web_research=False))
    return jobs, store, store.get_book(rec["id"])


# ── book_loader ──────────────────────────────────────────────────────────────

def test_corpus_round_trips_from_disk(tmp_path, monkeypatch):
    _, _, book = _built_book(tmp_path, monkeypatch)
    result, embed_model = book_loader.load_corpus(book, tmp_path)
    assert [s["title"] for s in result.stories] == [f"Story {i}" for i in range(4)]
    assert result.topics == {"Parks": [0, 1], "Schools": [2, 3]}
    assert result.broad_topics == result.topics
    assert result.story_topics == [["Parks"], ["Parks"], ["Schools"], ["Schools"]]
    assert embed_model == "hash-test"
    # Empty fields are left out, as ingest does; title and content always stay.
    assert set(result.stories[0]) == {"title", "content", "content_type"}


def test_book_without_a_manifest_gets_one_topic(tmp_path, monkeypatch):
    _, _, book = _built_book(tmp_path, monkeypatch)
    (tmp_path / f"{book['stem']}.manifest.json").unlink()
    result, embed_model = book_loader.load_corpus(book, tmp_path)
    assert result.topics == {book_loader.LEGACY_TOPIC: [0, 1, 2, 3]}
    assert result.specific_topics == result.topics
    assert embed_model is None


def test_stories_the_manifest_leaves_out_are_kept(tmp_path, monkeypatch):
    _, _, book = _built_book(tmp_path, monkeypatch)
    path = tmp_path / f"{book['stem']}.manifest.json"
    manifest = json.loads(path.read_text())
    manifest["corpus"]["broad_topics"] = {"Parks": [0, 1, 1, 99, "x"], "Empty": []}
    path.write_text(json.dumps(manifest))
    result, _ = book_loader.load_corpus(book, tmp_path)
    assert result.topics == {"Parks": [0, 1], book_loader.UNASSIGNED_TOPIC: [2, 3]}
    assert result.story_topics[3] == [book_loader.UNASSIGNED_TOPIC]


def test_book_without_sources_cannot_be_reloaded(tmp_path, monkeypatch):
    _, _, book = _built_book(tmp_path, monkeypatch)
    (tmp_path / f"{book['stem']}_sources.json").unlink()
    with pytest.raises(book_loader.CorpusError, match="sources"):
        book_loader.load_corpus(book, tmp_path)


def test_sources_out_of_order_are_refused(tmp_path, monkeypatch):
    _, _, book = _built_book(tmp_path, monkeypatch)
    path = tmp_path / f"{book['stem']}_sources.json"
    sources = json.loads(path.read_text())
    sources[0]["article_id"] = "story-7"
    path.write_text(json.dumps(sources))
    with pytest.raises(book_loader.CorpusError, match="story-0"):
        book_loader.load_corpus(book, tmp_path)


# ── store: versions ──────────────────────────────────────────────────────────

def test_snapshot_copies_the_book_and_lists_the_version(tmp_path, monkeypatch):
    _, store, book = _built_book(tmp_path, monkeypatch)
    assert book.get("version") is None            # never updated: version 1
    n = store.snapshot_version(book["id"])
    assert n == 1
    saved = store.version_dir(book["stem"], 1)
    for suffix in (".md", ".draft.md", ".json", "_sources.json", ".manifest.json"):
        assert (saved / f"{book['stem']}{suffix}").read_text() == \
            (tmp_path / f"{book['stem']}{suffix}").read_text()
    assert not (saved / f"{book['stem']}.untrimmed.md").exists()      # never written for this book
    rec = store.get_book(book["id"])
    assert [(v["n"], v["kind"]) for v in rec["versions"]] == [(1, "initial")]


def test_second_snapshot_records_what_made_that_version(tmp_path, monkeypatch):
    _, store, book = _built_book(tmp_path, monkeypatch)
    store.snapshot_version(book["id"])
    store.update_book(book["id"], version=2, last_update={"kind": "stories"})
    (tmp_path / f"{book['stem']}.md").write_text("# changed\n")
    assert store.snapshot_version(book["id"]) == 2
    assert store.snapshot_version(book["id"]) == 2                    # again: replaced, not duplicated
    rec = store.get_book(book["id"])
    assert [(v["n"], v["kind"]) for v in rec["versions"]] == [(1, "initial"), (2, "stories")]
    assert (store.version_dir(book["stem"], 2) / f"{book['stem']}.md").read_text() == "# changed\n"
    assert (store.version_dir(book["stem"], 1) / f"{book['stem']}.md").read_text() == DRAFT


def test_snapshots_are_not_adopted_as_books(tmp_path, monkeypatch):
    _, store, book = _built_book(tmp_path, monkeypatch)
    store.snapshot_version(book["id"])
    assert store.adopt_orphan_files() == 0
    assert len(store.list_books()) == 1


def test_delete_versions_removes_them(tmp_path, monkeypatch):
    _, store, book = _built_book(tmp_path, monkeypatch)
    store.snapshot_version(book["id"])
    store.delete_versions(book["stem"])
    assert not store.version_dir(book["stem"], 1).exists()


def test_an_interrupted_update_leaves_the_book_ready(tmp_path, monkeypatch):
    _, store, book = _built_book(tmp_path, monkeypatch)
    store.update_book(book["id"], status="updating")
    assert store.reconcile_on_startup() == 1
    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and "unchanged" in rec["error"]


def test_store_and_app_agree_on_a_books_files():
    import app
    import store
    assert {suffix for suffix, _ in app._BOOK_FILES.values()} == set(store.FILE_SUFFIXES)


# ── update: merging stories ──────────────────────────────────────────────────

import update
from pipeline import PipelineResult


def _story(title, content="", link=""):
    s = {"title": title, "content": content or f"{title} body text"}
    if link:
        s["link"] = link
    return s


def test_merge_keeps_existing_indices_and_appends_new_stories():
    existing = [_story("A", link="https://x.com/a"), _story("B")]
    merged = update.merge_new_stories(existing, [_story("C"), _story("D")])
    assert [s["title"] for s in merged.stories] == ["A", "B", "C", "D"]
    assert merged.new_indices == [2, 3]
    assert merged.duplicates == []
    assert merged.stories[:2] == existing


def test_merge_drops_a_story_with_a_link_the_book_has():
    existing = [_story("A", link="https://News.com/story/1/")]
    new = [_story("Different headline", link="https://news.com/story/1?utm_source=email#top"),
           _story("Another", link="https://news.com/story/2")]
    merged = update.merge_new_stories(existing, new)
    assert [s["title"] for s in merged.stories] == ["A", "Another"]
    assert merged.new_indices == [1]
    assert merged.duplicates[0]["title"] == "Different headline"
    assert "link" in merged.duplicates[0]["reason"]


def test_merge_drops_a_story_with_the_same_title_and_opening():
    existing = [_story("Mayor resigns", "The mayor resigned on Monday amid a probe.")]
    new = [_story("  MAYOR  resigns ", "The mayor resigned on Monday amid a probe."),
           _story("Mayor resigns", "A different story that shares a headline.")]
    merged = update.merge_new_stories(existing, new)
    assert merged.new_indices == [1]
    assert merged.stories[1]["content"].startswith("A different story")
    assert len(merged.duplicates) == 1


def test_merge_drops_repeats_within_the_new_batch():
    merged = update.merge_new_stories([_story("A")], [_story("B", link="https://x.com/b"),
                                                       _story("B2", link="https://x.com/b")])
    assert merged.new_indices == [1] and len(merged.duplicates) == 1


def test_merge_with_nothing_new_changes_nothing():
    merged = update.merge_new_stories([_story("A")], [_story("A")])
    assert merged.new_indices == [] and len(merged.stories) == 1


# ── update: topic assignment ─────────────────────────────────────────────────

class AxisEmbed:
    """One axis per word: a text about parks, schools or the stadium points
    along that axis, so which topic is nearest is known in advance."""
    model_name = "axis-test"
    dimensions = 4
    batch_size = 64
    max_parallel = 1
    WORDS = ("park", "school", "stadium")

    def embed(self, texts):
        out = []
        for t in texts:
            low = t.lower()
            v = [float(low.count(w)) for w in self.WORDS] + [0.0]
            if not any(v):
                v[3] = 1.0
            out.append(v)
        return out


def _base_result(extra=()):
    stories = [_story("P0", "park budget"), _story("P1", "park council"),
               _story("S0", "school board"), _story("S1", "school funding"), *extra]
    topics = {"Parks": [0, 1], "Schools": [2, 3]}
    return PipelineResult(stories=stories, topics=topics,
                          story_topics=[["Parks"], ["Parks"], ["Schools"], ["Schools"]],
                          broad_topics=dict(topics), specific_topics={"Parks": [0, 1], "Schools": [2, 3]})


def test_new_stories_join_the_nearest_topic_or_new_material():
    result = _base_result([_story("New park", "a new park opens"),
                           _story("New school", "school closes"),
                           _story("Stadium", "stadium vote")])
    got = update.assign_topics(result, [4, 5, 6], AxisEmbed())
    assert got.assigned == {4: "Parks", 5: "Schools", 6: update.NEW_MATERIAL_TOPIC}
    assert got.merged.topics["Parks"] == [0, 1, 4]
    assert got.merged.topics["Schools"] == [2, 3, 5]
    assert got.merged.topics[update.NEW_MATERIAL_TOPIC] == [6]
    assert got.merged.story_topics[6] == [update.NEW_MATERIAL_TOPIC]
    assert got.merged.specific_topics["Parks"] == [0, 1, 4]
    assert got.merged.allowed_indices is None
    # The merged result keeps every existing assignment as it was.
    assert got.merged.story_topics[:4] == result.story_topics[:4]


def test_the_agent_sees_only_the_new_stories():
    result = _base_result([_story("New park", "a new park opens")])
    got = update.assign_topics(result, [4], AxisEmbed())
    assert got.scoped.topics == {"Parks": [4]}
    assert got.scoped.broad_topics == {"Parks": [4]}
    assert got.scoped.allowed_indices == frozenset({4})
    assert got.scoped.get_story(0) is None            # existing stories are out of scope
    assert got.scoped.get_story(4)["title"] == "New park"
    assert len(got.scoped.stories) == 5               # indices still address the full list


def test_a_new_story_cannot_join_a_topic_the_book_left_out():
    result = _base_result([_story("New school", "school closes")])
    got = update.assign_topics(result, [4], AxisEmbed(), candidate_topics=["Parks"])
    assert got.assigned == {4: update.NEW_MATERIAL_TOPIC}
    assert 4 not in got.merged.topics["Schools"]


def test_with_no_candidate_topics_everything_is_new_material():
    result = _base_result([_story("New park", "a new park opens")])
    got = update.assign_topics(result, [4], AxisEmbed(), candidate_topics=["Nope"])
    assert got.assigned == {4: update.NEW_MATERIAL_TOPIC}


def test_ingest_dedup_key_still_matches_for_stories():
    import ingest
    s = ingest.Story(title="Mayor  Resigns", content="Body text here")
    assert ingest._dedup_key(s) == ingest.dedup_key_for("mayor resigns", "body text here")
