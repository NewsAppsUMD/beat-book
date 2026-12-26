"""Which request rules each Claude model gets, and what the writing and
research steps send to a 5.6 model and to Sonnet 4.6. No API calls."""

import asyncio

import pytest

from beatbook.providers import model_caps
from beatbook.providers.chat_provider import AnthropicChatProvider, ChatRefusedError, ChatResponse
from beatbook.corpus.pipeline import PipelineResult
from helpers import CHA_DRAFT as DRAFT, FakeBlock as B, FakeStream, fake_http

TOOL = {"name": "remove_units", "description": "Name the units to remove.",
        "input_schema": {"type": "object",
                         "properties": {"remove": {"type": "array", "items": {"type": "integer"}}},
                         "required": ["remove"]}}
FORCED = {"type": "tool", "name": "remove_units"}


# ── The rules ────────────────────────────────────────────────────────────────

def test_the_56_models_get_the_new_rules():
    for model in ("claude-sonnet-5-6", "claude-opus-5-6", "claude-sonnet-5-5", "us.anthropic.claude-opus-5-6"):
        c = model_caps.caps(model)
        assert c.thinks and c.takes_effort and c.system_messages and c.known
        assert not c.allows_forced_tool and not c.allows_sampling


def test_older_models_keep_the_old_rules():
    for model in ("claude-sonnet-4-6", "claude-haiku-4-5-20251001", "claude-opus-4-6"):
        c = model_caps.caps(model)
        assert c.allows_forced_tool and c.allows_sampling
        assert not c.thinks and not c.takes_effort and not c.server_fallback


def test_models_in_between_take_effort_but_still_allow_a_forced_tool():
    assert model_caps.caps("claude-opus-4-8").allows_forced_tool
    assert model_caps.caps("claude-opus-4-8").takes_effort and not model_caps.caps("claude-opus-4-8").thinks
    assert model_caps.caps("claude-sonnet-5").thinks and not model_caps.caps("claude-sonnet-5").system_messages
    haiku = model_caps.caps("claude-haiku-5-5")
    assert haiku.thinks and haiku.allows_forced_tool and not haiku.allows_sampling


def test_a_model_this_code_has_not_heard_of_is_treated_as_new():
    c = model_caps.caps("claude-something-9")
    assert not c.known and not c.allows_forced_tool and not c.server_fallback


def test_settings_and_their_defaults(monkeypatch):
    assert model_caps.write_model() == "claude-sonnet-5-6" == model_caps.research_model()
    assert model_caps.effort() == "low"
    monkeypatch.setenv("ANTHROPIC_WRITE_MODEL", "claude-opus-5-6")
    assert model_caps.research_model() == "claude-opus-5-6"          # research follows the writing model
    monkeypatch.setenv("ANTHROPIC_RESEARCH_MODEL", "claude-sonnet-4-6")
    assert model_caps.research_model() == "claude-sonnet-4-6"
    monkeypatch.setenv("ANTHROPIC_EFFORT", "Medium")
    assert model_caps.effort() == "medium" and model_caps.effort_for("claude-sonnet-4-6") is None
    monkeypatch.setenv("ANTHROPIC_EFFORT", "extreme")                # a typo never raises the effort
    assert model_caps.effort() == "low"
    assert model_caps.needs_data_retention("claude-opus-5-6")
    assert not model_caps.needs_data_retention("claude-sonnet-5-6")


def test_only_a_simple_schema_is_made_strict():
    strict = model_caps.strict_tool(TOOL)
    assert strict["strict"] is True and strict["input_schema"]["additionalProperties"] is False
    assert "strict" not in TOOL                                      # the original is untouched
    optional = {"name": "t", "input_schema": {"type": "object", "properties": {"a": {"type": "string"}}}}
    nested = {"name": "t", "input_schema": {"type": "object", "required": ["a"],
                                            "properties": {"a": {"type": "object"}}}}
    assert model_caps.strict_tool(optional) is optional and model_caps.strict_tool(nested) is nested


# ── The writing model's requests ─────────────────────────────────────────────

def _provider(message):
    """An AnthropicChatProvider whose client records requests and answers
    ``message``. Returns it with the list of (endpoint, kwargs) it saw."""
    provider = AnthropicChatProvider(api_key="k")
    seen = []

    def endpoint(name):
        class Messages:
            @staticmethod
            def stream(**kw):
                seen.append((name, kw))
                return FakeStream(message)
        return Messages

    provider._client = B(messages=endpoint("messages"), beta=B(messages=endpoint("beta")))
    return provider, seen


def _ok(**kw):
    return B(stop_reason="end_turn", usage=None, model="m", content=[B(type="text", text="done")], **kw)


def test_sonnet_56_gets_low_effort_room_to_think_and_no_forced_call():
    provider, seen = _provider(_ok())
    provider.create(model="claude-sonnet-5-6", system="", messages=[{"role": "user", "content": "Trim it."}],
                    tools=[TOOL], tool_choice=FORCED, max_tokens=2048, think=True)
    endpoint, kw = seen[0]
    assert endpoint == "beta" and kw["betas"] == [model_caps.FALLBACK_BETA] and kw["fallbacks"] == "default"
    assert kw["output_config"] == {"effort": "low"}
    assert "thinking" not in kw and "temperature" not in kw          # always on; never "disabled"
    assert kw["max_tokens"] == 2048 + model_caps.THINKING_HEADROOM["low"]
    assert kw["tool_choice"] == {"type": "auto"}
    assert kw["tools"][0]["strict"] is True
    assert kw["messages"][-1]["content"][-1]["text"].endswith(model_caps.call_tool_line("remove_units"))


def test_effort_and_the_fallback_are_settings(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_EFFORT", "medium")
    monkeypatch.setenv("ANTHROPIC_REFUSAL_FALLBACK", "off")
    provider, seen = _provider(_ok())
    provider.create(model="claude-opus-5-6", system="s", messages=[{"role": "user", "content": "Write."}],
                    max_tokens=1000)
    endpoint, kw = seen[0]
    assert endpoint == "messages" and "fallbacks" not in kw and "betas" not in kw
    assert kw["output_config"] == {"effort": "medium"}
    assert kw["max_tokens"] == 1000 + model_caps.THINKING_HEADROOM["medium"]


def test_sonnet_46_requests_are_what_they_were():
    provider, seen = _provider(_ok())
    provider.create(model="claude-sonnet-4-6", system="", messages=[{"role": "user", "content": "Trim it."}],
                    tools=[TOOL], tool_choice=FORCED, max_tokens=2048)
    endpoint, kw = seen[0]
    assert endpoint == "messages"
    assert kw == {
        "model": "claude-sonnet-4-6", "max_tokens": 2048,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Trim it.", "cache_control": {"type": "ephemeral"}}]}],
        "tools": [{**TOOL, "cache_control": {"type": "ephemeral"}}],
        "tool_choice": FORCED,
    }
    # Thinking on 4.6 is still opt-in, and still never sent with a forced tool.
    provider.create(model="claude-sonnet-4-6", system="", messages=[{"role": "user", "content": "Write."}],
                    max_tokens=100, think=True)
    assert seen[1][1]["thinking"] == {"type": "adaptive"} and seen[1][1]["max_tokens"] == 100


def test_a_refusal_is_an_error_not_an_empty_answer():
    provider, _ = _provider(B(stop_reason="refusal", usage=None, model="claude-sonnet-5-5", content=[],
                              stop_details=B(category="cyber")))
    with pytest.raises(ChatRefusedError, match="cyber"):
        provider.create(model="claude-sonnet-5-6", system="", messages=[{"role": "user", "content": "x"}])


def test_a_tool_call_that_never_matched_its_schema_is_not_returned():
    provider, _ = _provider(B(stop_reason="schema_enforcement_failed", usage=None, model="m", content=[
        B(type="text", text="Here goes"), B(type="tool_use", id="t", name="remove_units", input={"remove": [1]})]))
    resp = provider.create(model="claude-sonnet-5-6", system="", messages=[{"role": "user", "content": "x"}],
                           tools=[TOOL], tool_choice=FORCED)
    assert resp.tool_calls == [] and resp.text == "Here goes"


def test_the_answering_model_is_reported():
    provider, _ = _provider(_ok())
    resp = provider.create(model="claude-sonnet-5-6", system="", messages=[{"role": "user", "content": "x"}])
    assert resp.model == "m"


# ── The final write ──────────────────────────────────────────────────────────

def _write_run(answers):
    """Run the writing agent with a provider whose final-write answers are
    scripted. Returns the books saved, the messages shown, and the write requests."""
    from beatbook.writing.agent import run_agent

    pr = PipelineResult(stories=[{"title": "Lake cut", "content": "Lake funding was cut. " * 20}],
                        topics={"Parks": [0]}, story_topics=[["Parks"]],
                        broad_topics={"Parks": [0]}, specific_topics={})
    writes, books, said = [], [], []

    class Scripted:
        explore_model = agent_model = label_model = normalize_model = "scripted"

        def create(self, model, messages, tools=None, tool_choice=None, system="", max_tokens=0, **kw):
            if tool_choice and tool_choice.get("type") == "none":
                writes.append({"max_tokens": max_tokens, "messages": messages})
                answer = answers[min(len(writes) - 1, len(answers) - 1)]
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return ChatResponse(content=[
                {"type": "tool_use", "id": "a", "name": "read_stories_in_topic", "input": {"topic": "Parks"}},
                {"type": "tool_use", "id": "b", "name": "read_story", "input": {"index": 0}}],
                stop_reason="tool_use")

    async def on_beat_book(name, md):
        books.append(md)

    async def on_message(text):
        said.append(text)

    asyncio.run(run_agent(pipeline_result=pr, provider=Scripted(), on_message=on_message,
                          on_beat_book=on_beat_book, selected_topics=["Parks"], trace={}))
    return books, said, writes


def test_a_write_that_spent_its_budget_thinking_is_asked_again_with_more_room():
    books, said, writes = _write_run([
        ChatResponse(content=[], stop_reason="max_tokens"),
        ChatResponse(content=[{"type": "text", "text": "# Parks\n\nThe lake budget was cut."}], stop_reason="end_turn"),
    ])
    assert books == ["# Parks\n\nThe lake budget was cut."]
    assert writes[1]["max_tokens"] == writes[0]["max_tokens"] * 2
    assert writes[1]["messages"] == writes[0]["messages"]            # nothing to continue from
    assert any("more room" in text for text in said)


def test_a_write_cut_off_mid_book_is_still_continued():
    books, _, writes = _write_run([
        ChatResponse(content=[{"type": "text", "text": "# Parks\n\nThe lake "}], stop_reason="max_tokens"),
        ChatResponse(content=[{"type": "text", "text": "budget was cut."}], stop_reason="end_turn"),
    ])
    assert books == ["# Parks\n\nThe lake budget was cut."]
    assert writes[1]["max_tokens"] == writes[0]["max_tokens"] and len(writes[1]["messages"]) == len(writes[0]["messages"]) + 2


def test_a_declined_write_stops_without_a_book():
    books, said, writes = _write_run([ChatRefusedError("claude-sonnet-5-6 declined this request.")])
    assert books == [] and len(writes) == 1                           # not retried
    assert any("declined" in text for text in said)


def test_narrative_style_asks_for_paragraphs_outside_the_calendar():
    from beatbook.writing.prompts import STYLE_PRESETS
    style = STYLE_PRESETS["narrative"]
    assert "no bullets and no numbered lists" in style and "Calendar & Recurring Events" in style
    assert "roster of named sources" not in style              # the old wording allowed those lists
    assert "bullet points" in STYLE_PRESETS["scannable"]       # the other styles keep theirs


# ── Research ─────────────────────────────────────────────────────────────────

def _research(tmp_path, monkeypatch, script):
    from beatbook.research import research_agent as ra
    fake_http(monkeypatch, {})
    (tmp_path / "book.md").write_text(DRAFT)
    sent = []

    def endpoint(name):
        class Messages:
            @staticmethod
            def stream(**kw):
                sent.append((name, kw))
                return FakeStream(script[min(len(sent) - 1, len(script) - 1)])
        return Messages

    monkeypatch.setattr(ra, "Anthropic", lambda **kw: B(messages=endpoint("messages"),
                                                        beta=B(messages=endpoint("beta"))))
    trace = {}
    out = asyncio.run(ra.run_research_agent(tmp_path, "book.md", "key", trace=trace))
    return out, trace, sent


def _never_finalizes():
    from beatbook.research import research_agent as ra
    return [
        B(stop_reason="end_turn", usage=None, content=[B(type="text", text="Nothing to add.")]),
        B(stop_reason="tool_use", usage=None, content=[
            B(type="tool_use", id="fin", name=ra.FINALIZE_TOOL_NAME, input={"summary": "No gaps found."})]),
    ]


def test_research_on_sonnet_56_sends_effort_and_asks_for_the_summary_in_words(tmp_path, monkeypatch):
    from beatbook.research import research_agent as ra
    out, trace, sent = _research(tmp_path, monkeypatch, _never_finalizes())
    assert trace["model"] == "claude-sonnet-5-6" and trace["summary"] == "No gaps found."
    for endpoint, kw in sent:
        assert endpoint == "beta" and kw["fallbacks"] == "default"
        assert "temperature" not in kw and "thinking" not in kw
        assert kw["output_config"] == {"effort": "low"}
    first, last = sent[0][1], sent[-1][1]
    assert first["max_tokens"] == ra.MAX_TOKENS_PER_TURN + model_caps.THINKING_HEADROOM["low"]
    assert last["tool_choice"] == {"type": "auto"}
    finalize = next(t for t in last["tools"] if t.get("name") == ra.FINALIZE_TOOL_NAME)
    assert finalize["strict"] is True
    assert model_caps.call_tool_line(ra.FINALIZE_TOOL_NAME) in str(last["messages"][-1]["content"])


def test_research_on_sonnet_46_is_unchanged(tmp_path, monkeypatch):
    from beatbook.research import research_agent as ra
    monkeypatch.setenv("ANTHROPIC_RESEARCH_MODEL", "claude-sonnet-4-6")
    out, trace, sent = _research(tmp_path, monkeypatch, _never_finalizes())
    assert trace["model"] == "claude-sonnet-4-6"
    for endpoint, kw in sent:
        assert endpoint == "messages" and kw["temperature"] == 0.2
        assert "output_config" not in kw and "fallbacks" not in kw
    assert sent[0][1]["max_tokens"] == ra.MAX_TOKENS_PER_TURN
    assert sent[-1][1]["tool_choice"] == {"type": "tool", "name": ra.FINALIZE_TOOL_NAME}
    assert all("strict" not in t for t in sent[-1][1]["tools"])


def _fetch_every_turn():
    from beatbook.research import research_agent as ra
    return [B(stop_reason="tool_use", usage=None, content=[
        B(type="tool_use", id="t", name=ra.FETCH_TOOL_NAME, input={"url": "https://example.org/none"})])]


def test_notes_are_system_messages_on_56_and_tool_result_text_on_46(tmp_path, monkeypatch):
    from beatbook.research import research_agent as ra
    monkeypatch.setattr(ra, "MAX_TURNS", 3)
    out, trace, sent = _research(tmp_path, monkeypatch, _fetch_every_turn())
    noted = sent[1][1]["messages"]                                   # the turn the wrap-up note goes out on
    assert noted[-1]["role"] == "system" and noted[-2]["role"] == "user"
    assert all(b["type"] == "tool_result" for b in noted[-2]["content"])
    # The finalize turn: the note and the request for the call share one closing system message.
    last = sent[-1][1]["messages"]
    assert last[-1]["role"] == "system" and model_caps.call_tool_line(ra.FINALIZE_TOOL_NAME) in last[-1]["content"]

    monkeypatch.setenv("ANTHROPIC_RESEARCH_MODEL", "claude-sonnet-4-6")
    out, trace, sent = _research(tmp_path, monkeypatch, _fetch_every_turn())
    noted = sent[1][1]["messages"]
    assert noted[-1]["role"] == "user" and noted[-1]["content"][-1]["type"] == "text"
    assert not any(m["role"] == "system" for m in sent[-1][1]["messages"])


def test_a_declined_research_turn_ends_research_and_keeps_the_book(tmp_path, monkeypatch):
    out, trace, sent = _research(tmp_path, monkeypatch, [
        B(stop_reason="refusal", usage=None, content=[], stop_details=B(category="bio"))])
    assert out == DRAFT and trace["refused"] is True and trace["stop"] == "refusal"
    assert len(sent) == 1 and not trace.get("finalize_turn")         # no second request
