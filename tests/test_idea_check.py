"""Story ideas the coverage has already done: the headline list the writer
gets, and the check that runs after writing. No API calls."""

import asyncio

from beatbook.providers.chat_provider import ChatResponse
from beatbook.citations.citation_matcher import embed_source_stories
from beatbook.corpus.pipeline import PipelineResult

from beatbook.citations import idea_check as ic
from helpers import HashEmbed

STORIES = [
    {"title": "Lake funding cut by a third", "date": "2026-06-02",
     "content": "The parks department cut lake maintenance funding by a third in June. "
                "Director Jane Doe said the cut followed a budget shortfall. " * 3},
    {"title": "Who won the cannabis licenses", "date": "2026-03-10",
     "content": "The state named the first twelve cannabis license winners on Monday. "
                "Records show three of the winning firms share one out-of-state financier. " * 3},
    {"title": "Ranger hiring stalls", "date": "2026-08-19",
     "content": "The department has not filled either of the two park ranger jobs it advertised in May. " * 3},
]


def _entries(*paragraphs, section="Story Ideas & Angles"):
    out = [{"content": f"## {section}", "kind": "other", "passthrough": True, "section": section}]
    for para in paragraphs:
        for sentence in para:
            out.append({"content": sentence, "kind": "sentence", "provenance": "guidance", "section": section,
                        "supports": []})
        out.append({"content": "", "kind": "other", "passthrough": True, "section": section})
    return {"entries": out, "stats": {}}


IDEA_LICENSES = ["**Cannabis licenses.** Find out who won the first cannabis licenses and who financed the winning firms."]
IDEA_RANGERS = ["**Ranger overtime.** Ask how much overtime the remaining rangers have worked since May.",
                "Payroll records would show it."]


class Judge:
    """A scripted small model: returns the verdicts it was built with and
    records what it was sent."""
    label_model = "judge-test"

    def __init__(self, verdicts):
        self.verdicts, self.prompts = verdicts, []

    def create(self, messages=None, **kw):
        self.prompts.append(messages[0]["content"])
        return ChatResponse(content=[{"type": "tool_use", "id": "t", "name": "judge_ideas",
                                      "input": {"ideas": self.verdicts}}], stop_reason="tool_use")


def _check(entries, judge):
    index = embed_source_stories(STORIES, HashEmbed())
    return ic.check_story_ideas(entries, index, HashEmbed(), judge)


# ── The headline list ────────────────────────────────────────────────────────

def _result(topics):
    return PipelineResult(stories=STORIES, topics=topics, story_topics=[["Parks"], ["Cannabis"], ["Parks"]],
                          broad_topics=topics, specific_topics={})


def test_the_writer_gets_every_headline_in_scope_newest_first():
    from beatbook.writing.agent import coverage_list
    text = coverage_list(_result({"Parks": [0, 2]}), read_indices={0})
    lines = [l for l in text.split("\n") if l.startswith("- [")]
    assert lines == ["- [2] 2026-08-19 | Ranger hiring stalls (not read in full)",
                     "- [0] 2026-06-02 | Lake funding cut by a third"]
    assert "cannabis" not in text.lower()                      # outside the selected topics
    assert "check each idea against this list" in text
    # An update lists the whole corpus: the existing book was written from the earlier stories.
    assert len([l for l in coverage_list(_result({"Parks": [2]}), {2}, revising=True).split("\n") if l.startswith("- [")]) == 3
    assert coverage_list(_result({}), set()) == ""


def test_a_long_list_is_capped_and_says_so(monkeypatch):
    from beatbook.writing import agent
    monkeypatch.setattr(agent, "COVERAGE_LIST_MAX", 2)
    text = agent.coverage_list(_result({"All": [0, 1, 2]}), set())
    assert text.count("\n- [") == 2 and "(1 older stories are not listed.)" in text
    assert "Who won the cannabis licenses" not in text         # the oldest is the one left out


def test_the_headline_list_goes_out_with_the_request_to_write():
    from beatbook.writing.agent import run_agent
    sent = {}

    class Scripted:
        explore_model = agent_model = label_model = normalize_model = "scripted"

        def create(self, model, messages, tools=None, tool_choice=None, system="", **kw):
            if tool_choice and tool_choice.get("type") == "none":
                sent["write"] = messages[-1]["content"]
                return ChatResponse(content=[{"type": "text", "text": "# Parks\n\nThe lake budget was cut."}],
                                    stop_reason="end_turn")
            return ChatResponse(content=[
                {"type": "tool_use", "id": "a", "name": "read_stories_in_topic", "input": {"topic": "Parks"}},
                {"type": "tool_use", "id": "b", "name": "read_story", "input": {"index": 0}},
                {"type": "tool_use", "id": "c", "name": "read_story", "input": {"index": 2}}], stop_reason="tool_use")

    async def noop(*a):
        pass

    trace = {}
    asyncio.run(run_agent(pipeline_result=_result({"Parks": [0, 2]}), provider=Scripted(), on_message=noop,
                          on_beat_book=noop, selected_topics=["Parks"], trace=trace))
    assert "- [2] 2026-08-19 | Ranger hiring stalls\n" in sent["write"]        # read in full, so no note
    assert sent["write"].startswith("Now write the full beat book") and trace["coverage_list_stories"] == 2


# ── Finding the ideas ────────────────────────────────────────────────────────

def test_an_idea_is_a_paragraph_of_the_ideas_section():
    entries = _entries(IDEA_LICENSES, IDEA_RANGERS)
    entries["entries"] += _entries(["A tip about records requests that is long enough to count."],
                                   section="Reporting Tips")["entries"]
    ideas = ic.ideas_in(entries)
    assert [len(i) for i in ideas] == [1, 2] and ideas[1][1]["content"] == "Payroll records would show it."


def test_bold_lead_ins_split_ideas_and_web_facts_are_not_ideas():
    entries = _entries(IDEA_LICENSES + IDEA_RANGERS)             # one paragraph, two bold lead-ins
    entries["entries"].insert(2, {"content": "A fact the research step added about licenses in another state.",
                                  "kind": "sentence", "provenance": "web", "section": "Story Ideas & Angles"})
    assert [i[0]["content"][:12] for i in ic.ideas_in(entries)] == ["**Cannabis l", "**Ranger ove"]
    assert ic.ideas_in(_entries(["Too short."])) == []


# ── The check ────────────────────────────────────────────────────────────────

def test_a_covered_idea_is_marked_with_the_story_and_a_verified_quote():
    entries = _entries(IDEA_LICENSES, IDEA_RANGERS)
    quote = "Records show three of the winning firms share one out-of-state financier."
    judge = Judge([{"id": 0, "verdict": "covered", "story": "A", "quote": quote}, {"id": 1, "verdict": "open"}])
    info = _check(entries, judge)

    assert (info["ideas"], info["covered"], info["partial"], info["open"], info["unverified"]) == (2, 1, 0, 1, 0)
    assert info["model"] == "judge-test" and info["errors"] == []
    first = ic.ideas_in(entries)[0][0]
    assert first["idea_check"]["verdict"] == "covered"
    assert first["idea_check"]["article_title"] == "Who won the cannabis licenses"
    assert STORIES[1]["content"][first["idea_check"]["quote_offset"]:].startswith(quote)
    assert "idea_check" not in ic.ideas_in(entries)[1][0]        # an open idea carries no mark
    assert first["content"] == IDEA_LICENSES[0]                  # the book's text is untouched
    # The model saw the idea beside the closest story, which is the licenses one.
    assert "IDEA 0: Cannabis licenses." in judge.prompts[0]
    assert "Story A (2026-03-10): Who won the cannabis licenses" in judge.prompts[0]


def test_a_verdict_without_a_real_quote_is_dropped():
    for bad in ({"story": "A", "quote": "The state published a full list of every financier behind the winners."},
                {"story": "A", "quote": "license winners"},              # in the story, but too short to show anything
                {"story": "Z", "quote": "The state named the first twelve cannabis license winners on Monday."},
                {}):
        entries = _entries(IDEA_LICENSES)
        info = _check(entries, Judge([{"id": 0, "verdict": "covered", **bad}]))
        assert (info["covered"], info["open"], info["unverified"]) == (0, 1, 1), bad
        assert info["results"][0]["dropped"] == "covered"
        assert not any("idea_check" in e for e in entries["entries"])


def test_a_partial_verdict_is_recorded_but_not_marked_in_the_book():
    # On a 259-story set the model called six of seven ideas partial, each for the
    # story the idea grew from. A mark on nearly every idea says nothing.
    entries = _entries(IDEA_LICENSES)
    quote = "The state named the first twelve cannabis license winners on Monday."
    info = _check(entries, Judge([{"id": 0, "verdict": "partial", "story": "a", "quote": quote}]))
    assert info["partial"] == 1 and not any("idea_check" in e for e in entries["entries"])
    assert info["results"][0]["article_title"] == "Who won the cannabis licenses" and info["results"][0]["quote"] == quote
    assert "makes it open, not partial" in ic._PROMPT


def test_the_check_never_fails_a_build():
    class Broken:
        label_model = "broken"

        def create(self, **kw):
            raise RuntimeError("model unavailable")

    entries = _entries(IDEA_LICENSES)
    info = _check(entries, Broken())
    assert info["ideas"] == 1 and info["covered"] == info["open"] == 0 and "model unavailable" in info["errors"][0]

    class BadEmbed:
        def embed(self, texts):
            raise RuntimeError("embedding server down")

    index = embed_source_stories(STORIES, HashEmbed())
    assert "embedding server down" in ic.check_story_ideas(_entries(IDEA_LICENSES), index, BadEmbed(), Judge([]))["errors"][0]
    assert ic.check_story_ideas(_entries(IDEA_LICENSES), index, HashEmbed(), None)["errors"] == ["skipped: no model or embedding client"]
    assert ic.check_story_ideas({"entries": []}, index, HashEmbed(), Judge([]))["ideas"] == 0
    # A reply with no verdict for an idea is noted, and the idea is left unmarked.
    assert "without a verdict" in _check(_entries(IDEA_LICENSES), Judge([]))["errors"][0]


def test_many_ideas_go_to_the_model_in_batches():
    paragraphs = [[f"**Idea {i}.** Ask who financed winning cannabis license firm number {i} and why."] for i in range(8)]
    judge = Judge([{"id": i, "verdict": "open"} for i in range(8)])
    info = _check(_entries(*paragraphs), judge)
    assert len(judge.prompts) == 2 and info["open"] == 8
    assert "IDEA 6:" in judge.prompts[1] and "IDEA 0:" not in judge.prompts[1]


def test_the_data_flow_table_lists_the_check():
    from beatbook.jobs import egress
    import inspect
    assert '"stage": "Check story ideas"' in inspect.getsource(egress)
