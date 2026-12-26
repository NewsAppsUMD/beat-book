"""Building a beat book with web research turned off."""

import asyncio

from beatbook.jobs import build_job
from beatbook.jobs import stages
from helpers import PARKS_DRAFT as DRAFT, HashEmbed, LocalWriter, four_story_result, isolate


def test_book_builds_without_research_or_an_anthropic_key(tmp_path, monkeypatch):
    store = isolate(tmp_path, monkeypatch)

    async def must_not_run(**kw):
        raise AssertionError("web research ran although it was turned off")
    monkeypatch.setattr(stages, "run_research_agent", must_not_run)

    rec = store.create_book(title="Parks", desired_stem="parks_beat_book", num_stories=4,
                            num_topics=2, selected_topics=["Parks", "Schools"], style="narrative")
    events = []

    async def emit(ev):
        events.append(ev)

    asyncio.run(build_job.run_generation(rec["id"], four_story_result(), ["Parks", "Schools"], emit,
                                    anthropic_key="", embed_client=HashEmbed(), target_words=1000,
                                    chat_provider=LocalWriter(), web_research=False))
    book = store.get_book(rec["id"])
    assert book["status"] == "ready" and book["web_research"] is False
    types = [e["type"] for e in events]
    assert "research_skipped" in types and "research_started" not in types
    import json
    manifest = json.loads((tmp_path / f"{book['stem']}.manifest.json").read_text())
    assert manifest["web_research"] is False and manifest["research"] == {"skipped": True}
    assert manifest["providers"]["research"]["skipped"] is True
    assert "Add web research" not in [r["stage"] for r in manifest["egress"]["rows"]]
    assert (tmp_path / f"{book['stem']}.md").read_text() == DRAFT      # the draft, unchanged


def test_research_still_needs_the_key(tmp_path, monkeypatch):
    store = isolate(tmp_path, monkeypatch)
    rec = store.create_book(title="Parks", desired_stem="parks_beat_book", num_stories=4,
                            num_topics=2, selected_topics=["Parks"], style="narrative")

    async def emit(ev):
        pass

    asyncio.run(build_job.run_generation(rec["id"], four_story_result(), ["Parks"], emit, anthropic_key="",
                                    embed_client=HashEmbed(), chat_provider=LocalWriter(), web_research=True))
    book = store.get_book(rec["id"])
    assert book["status"] == "failed" and "web research needs it" in book["error"]


def test_egress_plan_leaves_out_research_when_off():
    from beatbook.jobs.egress import egress_plan
    assert "Add web research" in [r["stage"] for r in egress_plan()]
    assert "Add web research" not in [r["stage"] for r in egress_plan(web_research=False)]
