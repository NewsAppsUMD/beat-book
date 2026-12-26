"""The writing agent's loop, turn by turn, with a scripted model: what it asks
for, what it tells the reporter, and what it records. These pin the paths the
other agent tests don't reach: a model that stops without a tool, the
generate_beat_book tool, retries, and running out of turns."""

import asyncio

import pytest

from beatbook.writing import agent
from beatbook.providers.chat_provider import ChatConnectionError, ChatRateLimitError, ChatResponse, ChatServerError
from beatbook.corpus.pipeline import PipelineResult


def _result():
    stories = [{"title": f"Story {i}", "content": f"Text of story {i} about the lake. " * 10} for i in range(3)]
    topics = {"Parks": [0, 1], "Schools": [2]}
    return PipelineResult(stories=stories, topics=topics, story_topics=[["Parks"], ["Parks"], ["Schools"]],
                          broad_topics=dict(topics), specific_topics={})


def tools(*calls):
    return ChatResponse(content=[{"type": "tool_use", "id": f"t{n}", "name": name, "input": inp}
                                 for n, (name, inp) in enumerate(calls)], stop_reason="tool_use")


def text(words, stop="end_turn"):
    return ChatResponse(content=[{"type": "text", "text": words}] if words else [], stop_reason=stop)


LIST_ALL = tools(("list_stories_in_topic", {"topic": "Parks"}), ("list_stories_in_topic", {"topic": "Schools"}))
READ_ALL = tools(("read_story", {"index": 0}), ("read_story", {"index": 1}), ("read_story", {"index": 2}))
BOOK = "# Parks and Schools\n\nThe lake budget was cut."


def run(script, monkeypatch, **kw):
    """Run the agent against ``script``: one answer per model call, the last
    one repeated. An answer may be an exception to raise, or a function of the
    request. Returns everything worth comparing about the run."""
    log = {"requests": [], "events": [], "books": [], "raised": None}

    class Scripted:
        explore_model = "explorer"
        agent_model = "writer"
        label_model = normalize_model = "small"

        def create(self, **req):
            n = len(log["requests"])
            last = req["messages"][-1]["content"]
            log["requests"].append({
                "model": req["model"], "max_tokens": req["max_tokens"], "tool_choice": req.get("tool_choice"),
                "messages": len(req["messages"]), "write_prompt": req["system"] == trace["write_system_prompt"],
                "last": last if isinstance(last, str) else [b.get("content", "")[:60] for b in last],
            })
            answer = script[min(n, len(script) - 1)]
            if callable(answer):
                answer = answer(req)
            if isinstance(answer, Exception):
                raise answer
            return answer

    def event(kind):
        async def record(*args):
            log["events"].append([kind, *args])
        return record

    async def on_beat_book(name, markdown):
        log["books"].append(markdown)
        log["events"].append(["beat_book", name])

    real_sleep = asyncio.sleep
    pauses = []

    async def no_wait(seconds):
        pauses.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(agent.asyncio, "sleep", no_wait)
    monkeypatch.setattr(agent, "retry_pause", lambda attempt, exc: 7.0)
    trace = {}
    try:
        asyncio.run(agent.run_agent(
            pipeline_result=_result(), provider=Scripted(), on_message=event("message"), on_beat_book=on_beat_book,
            on_tool_status=event("tool_status"), on_agent_progress=event("progress"), trace=trace, **kw))
    except Exception as e:
        log["raised"] = type(e).__name__
    log["pauses"] = pauses
    log["trace"] = {k: ([{a: b for a, b in row.items() if a != "t"} for row in v]
                        if k in ("model_calls", "tool_calls") else v)
                    for k, v in trace.items() if not k.endswith("system_prompt")}
    return log


def said(log):
    return [e[1] for e in log["events"] if e[0] == "message"]


def test_a_build_explores_then_writes_on_the_write_model(monkeypatch):
    log = run([LIST_ALL, READ_ALL, text(BOOK)], monkeypatch)
    assert log["books"] == [BOOK]
    assert [r["model"] for r in log["requests"]] == ["explorer", "explorer", "writer"]
    assert log["requests"][-1]["tool_choice"] == {"type": "none"} and log["requests"][-1]["write_prompt"]
    assert not log["requests"][0]["write_prompt"] and log["requests"][0]["tool_choice"] is None
    assert [c["phase"] for c in log["trace"]["model_calls"]] == ["explore", "explore", "write"]
    assert log["trace"]["turns"] == 3 and [s["index"] for s in log["trace"]["stories_read"]] == [0, 1, 2]
    assert [c["tool"] for c in log["trace"]["tool_calls"]] == ["list_stories_in_topic"] * 2 + ["read_story"] * 3
    assert ["tool_status", "generate_beat_book", "Writing the beat book",
            "Drafting the full Markdown — this takes 1–3 minutes…", 0] in log["events"]
    assert ["progress", 100, "Writing the beat book"] in log["events"]
    assert log["events"][-1][0] == "beat_book"


def test_progress_counts_full_reads_against_each_topics_target(monkeypatch):
    log = run([LIST_ALL, tools(("read_story", {"index": 0})), READ_ALL, text(BOOK)], monkeypatch)
    progress = [e[1:] for e in log["events"] if e[0] == "progress"]
    assert progress[:3] == [[0, "Reviewing coverage — 1/2 topics"], [0, "Reviewing coverage — 2/2 topics"],
                            [25, "Reviewing coverage — 2/2 topics"]]


def test_a_model_that_stops_without_a_tool_is_told_to_keep_exploring(monkeypatch):
    log = run([LIST_ALL, text("I have reviewed everything."), READ_ALL, text(BOOK)], monkeypatch)
    assert log["books"] == [BOOK] and "I have reviewed everything." in said(log)
    assert log["requests"][2]["last"].startswith("You stopped without calling a tool.")
    assert log["requests"][2]["messages"] == log["requests"][1]["messages"] + 2


def test_an_exploration_turn_cut_off_at_the_output_limit_ends_the_run(monkeypatch):
    log = run([LIST_ALL, text("Thinking about it", stop="max_tokens")], monkeypatch)
    assert log["books"] == [] and len(log["requests"]) == 2
    assert any("hit its output limit mid-turn" in t for t in said(log))
    assert said(log)[-1].startswith("⚠️ Agent stopped before producing a beat book.")
    assert log["trace"]["turns"] == 2


def test_generate_beat_book_is_refused_until_the_reading_is_done(monkeypatch):
    early = tools(("generate_beat_book", {"filename": "early.md", "markdown_content": "# Too soon"}))
    log = run([LIST_ALL, early, READ_ALL, text(BOOK)], monkeypatch)
    assert log["books"] == [BOOK]
    assert log["requests"][2]["last"][0].startswith("generate_beat_book REJECTED")
    assert "markdown_content" not in log["trace"]["tool_calls"][2]["input"]


def test_a_book_handed_over_through_the_tool_is_saved_and_the_run_ends(monkeypatch):
    reads_then_book = tools(("read_story", {"index": 0}), ("read_story", {"index": 1}), ("read_story", {"index": 2}),
                            ("generate_beat_book", {"filename": "mine.md", "markdown_content": BOOK}))
    log = run([LIST_ALL, reads_then_book, text("All done.")], monkeypatch)
    assert log["books"] == [BOOK] and ["beat_book", "mine.md"] in log["events"]
    assert log["trace"]["final_write"] == {"via_tool": True}
    assert [r["model"] for r in log["requests"]] == ["explorer"] * 3      # no separate write
    assert said(log)[-1] == "All done."


def test_a_rate_limit_is_waited_out_and_the_call_made_again(monkeypatch):
    log = run([ChatRateLimitError("slow down"), LIST_ALL, READ_ALL, text(BOOK)], monkeypatch)
    assert log["books"] == [BOOK] and log["pauses"] == [7.0]
    assert any(t.startswith("⏸ Hit rate limit. Waiting 7s before retrying (attempt 1/") for t in said(log))
    assert len(log["trace"]["model_calls"]) == 3                     # the failed call is not recorded


def test_a_rate_limit_that_never_lifts_stops_the_run_quietly(monkeypatch):
    log = run([ChatRateLimitError("slow down")], monkeypatch)
    assert log["books"] == [] and log["raised"] is None
    assert len(log["requests"]) == agent.RATE_LIMIT_MAX_RETRIES + 1
    assert said(log)[-1].startswith("⚠️ Rate limit persistently exceeded")
    assert "turns" not in log["trace"]


def test_a_dropped_connection_is_retried_with_a_growing_pause(monkeypatch):
    log = run([ChatConnectionError("reset"), ChatConnectionError("reset"), LIST_ALL, READ_ALL, text(BOOK)], monkeypatch)
    assert log["books"] == [BOOK] and log["pauses"] == [5.0, 10.0]


def test_a_server_error_that_persists_is_raised_to_the_caller(monkeypatch):
    log = run([ChatServerError("500")], monkeypatch)
    assert log["raised"] == "ChatServerError" and log["books"] == []
    assert len(log["requests"]) == agent.RATE_LIMIT_MAX_RETRIES + 1


def test_a_model_that_never_finishes_reading_runs_out_of_turns(monkeypatch):
    log = run([tools(("search_stories", {"query": "lake"}))], monkeypatch)
    assert log["books"] == [] and len(log["requests"]) == 40 and log["trace"]["turns"] == 40
    assert said(log)[-1].startswith("⚠️ Agent stopped before producing a beat book.")


def test_an_empty_final_write_ends_the_run_without_a_book(monkeypatch):
    log = run([LIST_ALL, READ_ALL, text("")], monkeypatch)
    assert log["books"] == []
    assert said(log)[-2:] == ["⚠️ The model returned no Markdown on the final write. Try again.",
                              "⚠️ Agent stopped before producing a beat book. Try again, or check the server logs."]
    assert log["trace"]["final_write"] == {"continuation_rounds": 0, "truncated": False, "chars": 0}


@pytest.mark.parametrize("revising", [False, True])
def test_the_write_request_says_which_kind_of_book_to_write(monkeypatch, revising):
    kw = {"existing_book": "# Old Book\n\nThe lake is deep.\n"} if revising else {}
    book = "# Old Book\n\nThe lake is deep.\n\nIts budget was cut." if revising else BOOK
    log = run([LIST_ALL, READ_ALL, text(book)], monkeypatch, **kw)
    lead = "Now write the full revised beat book in Markdown" if revising else "Now write the full beat book in Markdown."
    assert log["requests"][-1]["last"].startswith(lead) and len(log["books"]) == 1
