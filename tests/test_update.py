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
    assert rec["status"] == "ready" and "unchanged" in rec["update_error"] and rec["error"] == ""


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


# ── update: keeping the existing book ────────────────────────────────────────

BOOK_V1 = """# Parks Beat Book

## Beat Overview

The city council voted to approve the parks department budget in March. The budget adds two new ranger positions.

## Key Sources & Players

- **Jane Doe** — parks director since 2020, reached through the department press office.
- **Sam Roe** — council finance chair who sponsored the parks budget amendment.

## Story Ideas & Angles

- Check whether the two new ranger positions were filled by the end of summer.
"""


def test_a_revision_that_only_adds_loses_nothing():
    revised = BOOK_V1.replace(
        "The budget adds two new ranger positions.",
        "The budget adds two new ranger positions. Lake maintenance funding was cut by a third in June.",
    ) + "- Ask who decided to cut the lake maintenance funding and why.\n"
    assert update.preservation_checker(BOOK_V1)(revised) == []


def test_attribution_added_to_a_sentence_is_not_a_change():
    revised = BOOK_V1.replace("voted to approve the parks department budget in March.",
                              "voted to approve the parks department budget in March (WTTW, Mar. 2026).")
    assert update.preservation_checker(BOOK_V1)(revised) == []


def test_dropped_reworded_and_removed_sections_are_reported():
    revised = (BOOK_V1
               .replace(" The budget adds two new ranger positions.", "")                 # dropped
               .replace("parks director since 2020, reached through the department press office",
                        "the parks director")                                           # reworded
               .replace("## Story Ideas & Angles", "## Ideas"))                          # heading renamed
    missing = update.preservation_checker(BOOK_V1)(revised)
    assert "The budget adds two new ranger positions." in missing
    assert any(m.startswith("- **Jane Doe**") for m in missing)
    assert "## Story Ideas & Angles" in missing
    assert not any("Sam Roe" in m for m in missing)


def test_the_checker_can_be_reused_on_several_revisions():
    check = update.preservation_checker(BOOK_V1)
    assert check("# Nothing\n") != []
    assert check(BOOK_V1) == []


def test_title_is_restored_when_the_model_rewords_it():
    revised = BOOK_V1.replace("# Parks Beat Book", "# The Parks Beat: Updated")
    fixed, changed = update.restore_title(BOOK_V1, revised)
    assert changed and fixed == BOOK_V1
    assert update.restore_title(BOOK_V1, BOOK_V1) == (BOOK_V1, False)
    fixed, changed = update.restore_title(BOOK_V1, BOOK_V1.split("\n", 2)[2])   # title missing altogether
    assert changed and fixed.startswith("# Parks Beat Book\n\n## Beat Overview")


# ── agent: revise mode ───────────────────────────────────────────────────────

def _revise_run(first_write, retry_write, **kw):
    """Run the agent in revise mode with a scripted provider. Returns what it
    handed to on_beat_book, the trace, and every request the provider saw."""
    from agent import run_agent
    from chat_provider import ChatResponse

    pr = PipelineResult(
        stories=[{"title": "Old", "content": "old story"}, {"title": "Lake cut", "content": "Lake funding was cut. " * 20}],
        topics={"Parks": [1]}, story_topics=[[], ["Parks"]],
        broad_topics={"Parks": [1]}, specific_topics={}, allowed_indices=frozenset({1}))
    seen = []

    class Scripted:
        explore_model = agent_model = label_model = normalize_model = "scripted"

        def create(self, model, messages, tools=None, tool_choice=None, system="", **kwargs):
            seen.append({"system": system, "messages": messages, "tool_choice": tool_choice})
            if tool_choice and tool_choice.get("type") == "none":
                last = messages[-1]["content"]
                text = retry_write if "missing these sentences" in last else first_write
                return ChatResponse(content=[{"type": "text", "text": text}], stop_reason="end_turn")
            return ChatResponse(content=[
                {"type": "tool_use", "id": "a", "name": "read_stories_in_topic", "input": {"topic": "Parks"}},
                {"type": "tool_use", "id": "b", "name": "read_story", "input": {"index": 1}}],
                stop_reason="tool_use")

    books, trace = [], {}

    async def on_beat_book(name, md):
        books.append(md)

    async def on_message(text):
        pass

    asyncio.run(run_agent(pipeline_result=pr, provider=Scripted(), on_message=on_message,
                          on_beat_book=on_beat_book, selected_topics=["Parks"], trace=trace,
                          existing_book=BOOK_V1, **kw))
    return books, trace, seen


REVISED_OK = BOOK_V1 + "- Ask who decided to cut the lake maintenance funding and why.\n"


def test_revise_mode_shows_the_agent_the_book_and_only_the_new_stories():
    check = update.preservation_checker(BOOK_V1)
    books, trace, seen = _revise_run(REVISED_OK, "unused", check_preserved=check)
    assert books == [REVISED_OK.strip()]
    first = seen[0]
    assert "<existing_book>" in first["messages"][0]["content"] and "Jane Doe" in first["messages"][0]["content"]
    assert "already has a beat book" in first["system"] and "Never delete, reword" in first["system"]
    assert "Do not exceed" not in first["system"]                   # the normal length cap is replaced
    assert trace["revising"] is True and trace["existing_book_words"] == len(BOOK_V1.split())
    assert trace["stories_read"] == [{"index": 1, "title": "Lake cut"}]
    assert trace["preservation"] == {"missing_first_try": 0}
    assert len(seen) == 2                                           # one exploring turn, one write


def test_a_revision_that_dropped_sentences_gets_one_chance_to_restore_them():
    check = update.preservation_checker(BOOK_V1)
    dropped = REVISED_OK.replace(" The budget adds two new ranger positions.", "")
    books, trace, seen = _revise_run(dropped, REVISED_OK, check_preserved=check)
    assert books == [REVISED_OK.strip()]
    assert trace["preservation"] == {"missing_first_try": 1, "missing_after_retry": 0}
    retry = seen[-1]["messages"]
    assert "The budget adds two new ranger positions." in retry[-1]["content"]
    assert retry[-2]["role"] == "assistant"                         # the dropped version it is correcting


def test_a_retry_that_is_no_better_is_not_used():
    check = update.preservation_checker(BOOK_V1)
    dropped = REVISED_OK.replace(" The budget adds two new ranger positions.", "")
    worse = "# Parks Beat Book\n\n## Beat Overview\n\nNothing is left of the old book at all here.\n"
    books, trace, _ = _revise_run(dropped, worse, check_preserved=check)
    assert books == [dropped.strip()]
    assert trace["preservation"]["missing_after_retry"] > trace["preservation"]["missing_first_try"]


# ── research: facts an earlier run already added ─────────────────────────────

import test_research as tr


def _desk_with(prior):
    from research_agent import FactDesk
    url = "https://example.com/indiana"
    page = ("Indiana will issue a bond to pay for the construction, as it had for the Indianapolis "
            "Colts' Lucas Oil Stadium, which will be paid off by a 12% admission tax and a "
            "specialized tax district surrounding the stadium. There will likely be taxes needed "
            "in both Lake and Porter counties.")

    class Fetcher:
        read = {url: {"text": page, "final_url": url, "title": "Indiana passes bill"}}

    desk = FactDesk(tr.DRAFT, Fetcher(), {"facts_accepted": [], "facts_rejected": []}, prior=prior)
    fact = {"fact": "Indiana will issue a bond for the stadium, repaid by a 12% admission tax and a "
                    "specialized tax district, as it did for Lucas Oil Stadium.",
            "quote": page.split(". There")[0], "url": url, "section": "Beat Overview"}
    return desk, fact, url


def test_a_fact_the_book_already_has_is_not_added_again():
    prior = [{"id": 7, "fact": "Indiana will issue a bond for the stadium, repaid by a 12% admission tax "
                               "and a specialized tax district, as it did for Lucas Oil Stadium.",
              "url": "https://example.com/indiana"}]
    desk, fact, url = _desk_with(prior)
    assert "the book already has that fact" in desk.submit(fact)
    reworded = {**fact, "fact": "Indiana will issue a bond for the Hammond stadium, as it did for Lucas "
                                "Oil Stadium, repaid by a 12% admission tax and a specialized tax district."}
    assert "a fact the book already has" in desk.submit(reworded)
    assert desk.accepted == []


def test_new_facts_are_numbered_after_the_earlier_ones():
    desk, fact, url = _desk_with([{"id": 7, "fact": "Something unrelated about taxes.", "url": "https://other.com/x"}])
    assert desk.submit(fact).startswith("Accepted as fact #8")
    assert desk.accepted[0]["id"] == 8
    assert desk.prior[0]["id"] == 7                         # earlier facts are not touched


def test_earlier_facts_are_not_inserted_a_second_time():
    desk, fact, url = _desk_with([{"id": 7, "fact": "Something unrelated about taxes.", "url": "https://other.com/x"}])
    desk.submit(fact)
    final = desk.final_markdown()
    assert "Something unrelated about taxes" not in final
    assert fact["fact"].split(",")[0] in final


def test_the_refresh_note_reaches_the_prompt():
    import research_agent as ra
    assert "This is a refresh" in ra.REFRESH_NOTE and "Don't add those facts again" in ra.REFRESH_NOTE


def test_web_claims_from_an_earlier_run_keep_their_quote_through_an_update():
    import jobs
    fact = {"id": 1, "url": "https://www.thecha.org/news/pettigrew", "final_url": "https://www.thecha.org/news/pettigrew",
            "title": "Pettigrew begins", "source_name": "Chicago Housing Authority", "quote": tr.GOOD_QUOTE,
            "text": "Pettigrew began his tenure as CHA chief executive officer on April 20, 2026 (Chicago Housing Authority, Apr 20, 2026).",
            "section": "Key Sources & Players", "after_line": "**Keith Pettigrew** — CEO"}
    existing_book = tr.rf.insert_facts(tr.DRAFT, [fact])        # the book as the last run left it
    client = HashEmbed()
    stories = [{"title": "t", "content": "The housing authority board met. " * 40}]
    manifest = {"errors": [], "stages": {}}

    async def emit(ev):
        pass

    # Without the earlier facts the matcher, given the existing book as its
    # draft, takes the web sentence for one of the reporter's own claims.
    entries, _ = asyncio.run(jobs._run_citation_step(
        stories=stories, embed_client=client, chat_provider=LocalWriter(), draft_markdown=existing_book,
        revised_markdown=existing_book, research_trace={}, manifest=dict(manifest), emit=emit))
    assert not [e for e in entries["entries"] if e.get("provenance") == "web"]

    entries, _ = asyncio.run(jobs._run_citation_step(
        stories=stories, embed_client=client, chat_provider=LocalWriter(), draft_markdown=existing_book,
        revised_markdown=existing_book, research_trace={}, manifest=dict(manifest), emit=emit,
        prior_facts=[fact]))
    web = [e for e in entries["entries"] if e.get("provenance") == "web"]
    assert len(web) == 1 and web[0]["web_basis"] == "quoted"
    assert web[0]["web_support"]["quote"] == tr.GOOD_QUOTE and web[0]["web_fact_id"] == 1
    assert entries["stats"]["web_basis"] == {"quoted": 1, "unverified": 0}
    assert entries["stats"]["research_added"] == 1


# ── run_update, end to end ───────────────────────────────────────────────────

NEW_STORIES = [
    {"title": "Lake funding cut", "content": "The parks department cut lake maintenance funding by a third in June. " * 6,
     "link": "https://news.example.com/lake"},
    {"title": "Ranger hiring", "content": "The department hired both new park rangers in August after a long search. " * 6},
]


def _scripted_agent(monkeypatch, jobs, revise):
    """Replace the writing agent: record what it was given, return revise(existing_book)."""
    calls = []

    async def fake(pipeline_result, provider, on_message, on_beat_book, *a, trace=None,
                   existing_book=None, check_preserved=None, **kw):
        calls.append({"existing": existing_book, "topics": dict(pipeline_result.topics),
                      "allowed": pipeline_result.allowed_indices, "n_stories": len(pipeline_result.stories),
                      "check": check_preserved})
        trace.update({"stories_read": [], "tool_calls": [], "model_calls": []})
        await on_beat_book("x.md", revise(existing_book))

    monkeypatch.setattr(jobs, "run_agent", fake)
    return calls


def _update(jobs, book, kind, stories=None, key="", events=None):
    events = events if events is not None else []

    async def emit(ev):
        events.append(ev)

    asyncio.run(jobs.run_update(book["id"], kind, stories, emit, key, lambda model: HashEmbed(),
                                chat_provider=LocalWriter()))
    return events


def _read(tmp_path, book, suffix):
    return (tmp_path / f"{book['stem']}{suffix}").read_text()


def test_adding_stories_revises_the_book_and_saves_the_old_one(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    calls = _scripted_agent(monkeypatch, jobs, lambda md: md + "- Ask who cut the lake maintenance funding in June.\n")
    events = _update(jobs, book, "stories", NEW_STORIES)

    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and rec["version"] == 2 and rec["update_error"] == ""
    assert rec["num_stories"] == 6 and rec["opened_at"] is None     # shown as unread again
    assert [(v["n"], v["kind"]) for v in rec["versions"]] == [(1, "initial")]
    assert rec["last_update"]["kind"] == "stories" and rec["last_update"]["stories_added"] == 2

    # The agent saw the old book, only the new stories in scope, and the full story list.
    assert calls[0]["existing"] == DRAFT
    assert calls[0]["allowed"] == frozenset({4, 5}) and calls[0]["n_stories"] == 6
    assert set(i for ix in calls[0]["topics"].values() for i in ix) == {4, 5}

    # The live files are the new version; version 1 still holds the old book.
    assert "lake maintenance funding" in _read(tmp_path, book, ".md")
    assert (store.version_dir(book["stem"], 1) / f"{book['stem']}.md").read_text() == DRAFT
    sources = json.loads(_read(tmp_path, book, "_sources.json"))
    assert [s["article_id"] for s in sources] == [f"story-{i}" for i in range(6)]
    assert [s["title"] for s in sources[:4]] == [f"Story {i}" for i in range(4)]   # old ids unchanged
    entries = json.loads(_read(tmp_path, book, ".json"))
    assert any("lake maintenance" in e["content"] for e in entries["entries"])

    manifest = json.loads(_read(tmp_path, book, ".manifest.json"))
    up = manifest["update"]
    assert (up["kind"], up["from_version"], up["to_version"]) == ("stories", 1, 2)
    assert [s["index"] for s in up["stories_added"]] == [4, 5]
    assert up["preservation"]["missing"] == [] and up["changes"]["lines_added"] >= 1
    assert manifest["corpus"]["num_stories"] == 6
    types = [e["type"] for e in events]
    assert types[0] == "status" and events[0]["status"] == "updating"
    assert {"update_started", "update_done", "beat_book"} <= set(types) and events[-1] == {"type": "status", "status": "ready"}
    assert next(e for e in events if e["type"] == "update_done")["stories_added"] == 2


def test_a_second_update_saves_the_first_as_a_version(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    _scripted_agent(monkeypatch, jobs, lambda md: md + "- First addition about the lake funding cut.\n")
    _update(jobs, book, "stories", NEW_STORIES[:1])
    _scripted_agent(monkeypatch, jobs, lambda md: md + "- Second addition about the ranger hiring in August.\n")
    _update(jobs, book, "stories", NEW_STORIES[1:])
    rec = store.get_book(book["id"])
    assert rec["version"] == 3 and rec["num_stories"] == 6
    assert [(v["n"], v["kind"]) for v in rec["versions"]] == [(1, "initial"), (2, "stories")]
    v2 = (store.version_dir(book["stem"], 2) / f"{book['stem']}.md").read_text()
    assert "First addition" in v2 and "Second addition" not in v2
    assert "Second addition" in _read(tmp_path, book, ".md")


def test_a_revision_that_loses_a_sentence_leaves_the_book_untouched(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    before = {s: _read(tmp_path, book, s) for s in (".md", ".json", "_sources.json", ".manifest.json")}
    _scripted_agent(monkeypatch, jobs, lambda md: md.replace(
        "The city council voted to approve the parks department budget in March.", "Gone.") + "- Something new here about lakes.\n")
    events = _update(jobs, book, "stories", NEW_STORIES)

    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and "dropped or changed 1" in rec["update_error"]
    assert rec.get("version") is None and rec.get("versions") is None and rec["num_stories"] == 4
    assert {s: _read(tmp_path, book, s) for s in before} == before
    assert not store.version_dir(book["stem"], 1).exists()
    failed = json.loads((tmp_path / "sandboxes" / book["id"] / "update_failed.json").read_text())
    assert failed["missing"] == ["The city council voted to approve the parks department budget in March."]
    # Tagged as the update's, so a client that connects late can tell it from a failed build.
    assert events[-2]["type"] == "error" and events[-2]["update"] is True
    assert events[-1] == {"type": "status", "status": "ready"}


def test_a_changed_title_is_put_back(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    _scripted_agent(monkeypatch, jobs, lambda md: md.replace("# Parks Beat Book", "# New Title") + "- Added lake bullet here today.\n")
    _update(jobs, book, "stories", NEW_STORIES)
    assert _read(tmp_path, book, ".md").startswith("# Parks Beat Book")
    assert json.loads(_read(tmp_path, book, ".manifest.json"))["update"]["title_restored"] is True


def test_stories_the_book_already_has_change_nothing(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    calls = _scripted_agent(monkeypatch, jobs, lambda md: md)
    same = [{"title": "Story 0", "content": "text about topic 0 council"}]
    events = _update(jobs, book, "stories", same)
    assert calls == []                                              # the agent never ran
    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and rec.get("version") is None
    unchanged = next(e for e in events if e["type"] == "update_unchanged")
    assert "already in the book" in unchanged["text"] and len(unchanged["duplicates"]) == 1


def test_a_book_whose_stories_are_gone_cannot_be_updated(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    (tmp_path / f"{book['stem']}_sources.json").unlink()
    events = _update(jobs, book, "stories", NEW_STORIES)
    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and "can't be updated" in rec["update_error"]
    assert events[-2]["type"] == "error"


def test_an_update_needs_the_key_only_for_what_uses_it(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    # Research runs on Claude by default, so refreshing it needs the key.
    monkeypatch.delenv("RESEARCH_PROVIDER", raising=False)
    events = _update(jobs, book, "research", key="")
    assert "ANTHROPIC_API_KEY" in store.get_book(book["id"])["update_error"]
    assert events[-1] == {"type": "status", "status": "ready"}


def test_refreshing_research_adds_facts_without_repeating_earlier_ones(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    fact = {"id": 1, "fact": "Parks director Jane Doe retired in September.", "quote": "Doe retired in September.",
            "quote_parts": ["Doe retired in September."], "url": "https://news.example.com/doe",
            "final_url": "https://news.example.com/doe", "title": "Doe retires", "source_name": "Example News",
            "text": "Parks director Jane Doe retired in September (Example News, Sep 2026).",
            "section": "Key Sources & Players", "after_line": "**Jane Doe** — parks director since 2020."}
    seen = {}

    async def fake_research(*, sandbox_dir, markdown_filename, trace, prior_facts=None, refresh=False, **kw):
        seen.update(prior_facts=prior_facts, refresh=refresh)
        md = (sandbox_dir / markdown_filename).read_text()
        fresh = [] if prior_facts else [fact]                       # the real FactDesk rejects a repeat
        trace.update({"facts_accepted": fresh, "facts_rejected": [], "prior_facts": list(prior_facts or [])})
        return tr.rf.insert_facts(md, fresh) if fresh else md

    monkeypatch.setattr(jobs, "run_research_agent", fake_research)
    _update(jobs, book, "research", key="k")
    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and rec["version"] == 2 and rec["last_update"]["facts_added"] == 1
    assert seen == {"prior_facts": None, "refresh": True}           # nothing earlier: the book was built without research
    assert "retired in September" in _read(tmp_path, book, ".md")
    manifest = json.loads(_read(tmp_path, book, ".manifest.json"))
    assert manifest["agent"] == {"skipped": True} and manifest["update"]["facts_added"] == 1
    entries = json.loads(_read(tmp_path, book, ".json"))
    web = [e for e in entries["entries"] if e.get("provenance") == "web"]
    assert web and web[0]["web_basis"] == "quoted"

    # A second refresh is told about the first one's fact and reads it back from the manifest.
    seen.clear()
    _update(jobs, store.get_book(book["id"]), "research", key="k")
    assert [f["id"] for f in seen["prior_facts"]] == [1]
    assert store.get_book(book["id"])["version"] == 2               # nothing new found: no new version
    manifest = json.loads(_read(tmp_path, book, ".manifest.json"))
    assert [f["id"] for f in manifest["research"]["facts_accepted"]] == [1]


def test_a_refresh_that_finds_nothing_leaves_the_book_alone(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)

    async def finds_nothing(*, sandbox_dir, markdown_filename, trace, **kw):
        trace.update({"facts_accepted": [], "facts_rejected": []})
        return (sandbox_dir / markdown_filename).read_text()

    monkeypatch.setattr(jobs, "run_research_agent", finds_nothing)
    events = _update(jobs, book, "research", key="k")
    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and rec.get("version") is None
    assert any(e["type"] == "update_unchanged" and "nothing new" in e["text"] for e in events)


# ── POST /books/{id}/updates ─────────────────────────────────────────────────

def _client(tmp_path, monkeypatch):
    import app as app_module
    from fastapi.testclient import TestClient
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(app_module, "job_queue", None)
    monkeypatch.setattr(app_module, "book_jobs", {})
    return TestClient(app_module.app), app_module, store, book


def test_endpoint_queues_a_story_update(tmp_path, monkeypatch):
    client, app_module, store, book = _client(tmp_path, monkeypatch)
    resp = client.post(f"/books/{book['id']}/updates", json={"kind": "stories", "stories": NEW_STORIES})
    assert resp.status_code == 200 and resp.json()["status"] == "updating"
    job = app_module.book_jobs[book["id"]]
    assert job.kind == "stories" and [s["title"] for s in job.new_stories] == ["Lake funding cut", "Ranger hiring"]
    assert job.new_stories[0]["link"] == "https://news.example.com/lake"
    assert "date" not in job.new_stories[0]                          # empty fields are dropped, as in /process
    assert store.get_book(book["id"])["status"] == "updating"
    # A second request while it is queued or running is refused.
    again = client.post(f"/books/{book['id']}/updates", json={"kind": "research"})
    assert again.status_code == 409


def test_endpoint_queues_a_research_refresh_with_no_stories(tmp_path, monkeypatch):
    client, app_module, store, book = _client(tmp_path, monkeypatch)
    resp = client.post(f"/books/{book['id']}/updates", json={"kind": "research"})
    assert resp.status_code == 200
    job = app_module.book_jobs[book["id"]]
    assert job.kind == "research" and job.new_stories is None


def test_endpoint_refuses_what_cannot_be_updated(tmp_path, monkeypatch):
    client, app_module, store, book = _client(tmp_path, monkeypatch)
    url = f"/books/{book['id']}/updates"
    assert client.post("/books/nope/updates", json={"kind": "research"}).status_code == 404
    assert client.post(url, json={"kind": "rewrite"}).status_code == 400
    assert client.post(url, json={"kind": "stories", "stories": []}).status_code == 400
    store.update_book(book["id"], status="generating")
    assert client.post(url, json={"kind": "research"}).status_code == 409
    store.update_book(book["id"], status="ready")
    (tmp_path / f"{book['stem']}_sources.json").unlink()
    resp = client.post(url, json={"kind": "research"})
    assert resp.status_code == 409 and "can't be updated" in resp.json()["error"]
    assert store.get_book(book["id"])["status"] == "ready"           # a refusal changes nothing
    assert book["id"] not in app_module.book_jobs


def test_versions_are_listed_and_served(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    _scripted_agent(monkeypatch, jobs, lambda md: md + "- Ask who cut the lake funding in June.\n")
    _update(jobs, book, "stories", NEW_STORIES)
    import app as app_module
    from fastapi.testclient import TestClient
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path)
    client = TestClient(app_module.app)
    listing = client.get(f"/books/{book['id']}/versions").json()
    assert listing["current"] == 2 and [v["n"] for v in listing["versions"]] == [1]
    old = client.get(f"/books/{book['id']}/versions/1/files/markdown")
    assert old.status_code == 200 and old.text == DRAFT
    assert client.get(f"/books/{book['id']}/files/markdown").text != DRAFT
    assert client.get(f"/books/{book['id']}/versions/2/files/markdown").status_code == 404   # not saved: it is the live one
    assert client.get(f"/books/{book['id']}/versions/1/files/library").status_code == 404


# ── the worker ───────────────────────────────────────────────────────────────

def _run_worker(monkeypatch, tmp_path, job):
    import jobs
    import store
    monkeypatch.setattr(store, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(store, "LIBRARY_PATH", tmp_path / "library.json")

    async def go():
        queue, table = asyncio.Queue(), {job.book_id: job}
        task = asyncio.create_task(jobs.generation_worker(queue, table))
        await queue.put(job.book_id)
        await asyncio.wait_for(queue.join(), timeout=5)
        task.cancel()

    asyncio.run(go())
    return job


def test_the_worker_hands_update_jobs_to_run_update(monkeypatch, tmp_path):
    import jobs
    calls = []

    async def fake(book_id, kind, new_stories, emit, anthropic_key, make_embed_client, chat_provider=None):
        calls.append((book_id, kind, new_stories))

    monkeypatch.setattr(jobs, "run_update", fake)
    job = jobs.BookJob(book_id="b1", kind="stories", new_stories=[{"title": "t", "content": "c"}])
    _run_worker(monkeypatch, tmp_path, job)
    assert calls == [("b1", "stories", [{"title": "t", "content": "c"}])]
    assert job.done.is_set() and job.new_stories is None


def test_an_update_that_blows_up_does_not_stop_the_worker(monkeypatch, tmp_path):
    import jobs

    async def boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(jobs, "run_update", boom)
    job = jobs.BookJob(book_id="b1", kind="research")
    _run_worker(monkeypatch, tmp_path, job)
    assert job.done.is_set()
    assert job.final_event["type"] == "error" and "Internal error" in job.final_event["text"]


def test_a_research_refresh_on_an_anthropic_chat_model_needs_the_key_even_with_local_research(tmp_path, monkeypatch):
    # The chat model also sorts unsourced claims when the book is cited again.
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    monkeypatch.setenv("RESEARCH_PROVIDER", "ollama")
    monkeypatch.setenv("CHAT_PROVIDER", "anthropic")
    events = []

    async def emit(ev):
        events.append(ev)

    asyncio.run(jobs.run_update(book["id"], "research", None, emit, "", lambda m: HashEmbed()))
    assert "ANTHROPIC_API_KEY" in store.get_book(book["id"])["update_error"]


# ── Failures that must not pass as something else ────────────────────────────

def test_a_refresh_whose_research_fails_says_so(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)

    async def breaks(**kw):
        raise RuntimeError("search is down")

    monkeypatch.setattr(jobs, "run_research_agent", breaks)
    events = _update(jobs, book, "research", key="k")
    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and rec.get("version") is None
    assert "Web research failed" in rec["update_error"] and "search is down" in rec["update_error"]
    assert not any(e["type"] == "update_unchanged" for e in events)


def test_an_update_that_cannot_save_lists_no_version(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    before = _read(tmp_path, book, ".md")
    _scripted_agent(monkeypatch, jobs, lambda existing: existing + "\n- The lake budget was cut by a third in June.\n")

    def full_disk(files):
        raise OSError("No space left on device")

    monkeypatch.setattr(jobs, "_write_files_together", full_disk)
    _update(jobs, book, "stories", NEW_STORIES)
    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and rec.get("version") is None and not rec.get("versions")
    assert "No space left" in rec["update_error"]
    assert _read(tmp_path, book, ".md") == before
    assert not store.version_dir(book["stem"], 1).exists()


def test_an_update_reads_every_new_story():
    from agent import REVISE_READ_MAX, read_targets
    topics = {"a": list(range(12)), "b": list(range(12, 18))}
    assert read_targets(topics, read_all=True) == {"a": 12, "b": 6}
    assert sum(read_targets(topics).values()) < 18                 # a build reads a share
    big = {"a": list(range(60))}
    assert read_targets(big, read_all=True) == {"a": REVISE_READ_MAX}


def test_adding_stories_never_searches_the_web_and_keeps_earlier_web_facts(tmp_path, monkeypatch):
    jobs, store, book = _built_book(tmp_path, monkeypatch)
    fact = {"id": 1, "fact": "Parks director Jane Doe retired in September.", "quote": "Doe retired in September.",
            "quote_parts": ["Doe retired in September."], "url": "https://news.example.com/doe",
            "final_url": "https://news.example.com/doe", "title": "Doe retires", "source_name": "Example News",
            "text": "Parks director Jane Doe retired in September (Example News, Sep 2026).",
            "section": "Key Sources & Players", "after_line": "**Jane Doe** — parks director since 2020."}

    async def finds_one(*, sandbox_dir, markdown_filename, trace, **kw):
        trace.update({"facts_accepted": [fact], "facts_rejected": []})
        return tr.rf.insert_facts((sandbox_dir / markdown_filename).read_text(), [fact])

    monkeypatch.setattr(jobs, "run_research_agent", finds_one)
    _update(jobs, book, "research", key="k")
    store.update_book(book["id"], web_research=True)               # a book built with web research on

    async def must_not_run(**kw):
        raise AssertionError("adding stories ran web research")

    monkeypatch.setattr(jobs, "run_research_agent", must_not_run)
    _scripted_agent(monkeypatch, jobs, lambda existing: existing + "\n- The lake budget was cut by a third in June.\n")
    events = _update(jobs, store.get_book(book["id"]), "stories", NEW_STORIES)
    rec = store.get_book(book["id"])
    assert rec["status"] == "ready" and rec["version"] == 3 and not rec.get("update_error")
    assert any(e["type"] == "research_skipped" for e in events)
    manifest = json.loads(_read(tmp_path, book, ".manifest.json"))
    assert manifest["web_research"] is False and manifest["research"]["skipped"] is True
    assert [f["id"] for f in manifest["research"]["prior_facts"]] == [1]
    web = [e for e in json.loads(_read(tmp_path, book, ".json"))["entries"] if e.get("provenance") == "web"]
    assert web and web[0]["web_basis"] == "quoted"


def test_an_update_asks_ollama_for_the_model_by_its_own_name(monkeypatch):
    """The build record stores "ollama/<model>"; Ollama answers 404 to that."""
    import embed_client as ec
    asked = []
    monkeypatch.setenv("EMBED_PROVIDER", "ollama")
    monkeypatch.setenv("OLLAMA_EMBED_MODEL", "configured-model")
    monkeypatch.setattr(ec.OllamaEmbedClient, "_probe_dimensions", lambda self: asked.append(self._model) or 8)
    client = ec._make_embed_client("ollama/qwen3-embedding:0.6b")
    assert client.model_name == "ollama/qwen3-embedding:0.6b"      # so the record round-trips
    ec._make_embed_client("qwen3-embedding:4b")                    # a name chosen in the wizard
    ec._make_embed_client("text-embedding-3-small")                # a book built on OpenAI
    ec._make_embed_client(None)
    assert asked == ["qwen3-embedding:0.6b", "qwen3-embedding:4b", "configured-model", "configured-model"]
