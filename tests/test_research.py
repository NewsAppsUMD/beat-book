"""Tests for the quoted-facts research design: fact checks, attribution,
insertion, the agent loop (scripted client, no network), and mapping web
claims back to their quotes."""

import asyncio
import json

import pytest

import research_facts as rf
from test_transparency import HashEmbed, _FakeBlock as B, _FakeStream, _fake_http

PAGE = ("Keith Pettigrew officially began his tenure as Chief Executive Officer of the Chicago "
        "Housing Authority on April 20, 2026. A native of Washington, D.C., Pettigrew grew up in "
        "public housing at Barry Farm. He previously led the Alexandria Redevelopment and Housing "
        "Authority, where the vacancy rate stayed below 3 percent and the agency issued 4,000 "
        "vouchers in six months.")

DRAFT = """# CHA Beat Book

## Beat Overview

The Chicago Housing Authority is run by a board appointed by the mayor.

## Key Sources & Players

- **Keith Pettigrew** — CEO of the Chicago Housing Authority, appointed over the mayor's objection.
- **Matthew Brewer** — former board chair who certified the appointment.

## Calendar & Recurring Events

| When | What |
|---|---|
| Monthly | CHA board meeting at agency headquarters |
"""


# ── check_fact ─────────────────────────────────────────────────────────────

def test_fact_backed_by_verbatim_quote_is_accepted():
    quote = "Keith Pettigrew officially began his tenure as Chief Executive Officer of the Chicago Housing Authority on April 20, 2026."
    assert rf.check_fact("Pettigrew began his tenure as CHA chief executive officer on April 20, 2026.", quote, PAGE) is None


def test_quote_matching_ignores_curly_quotes_dashes_and_markdown():
    page = "The board said it was “disappointed” — and **reserved the right** to appeal the [ruling](https://x.org)."
    quote = 'The board said it was "disappointed" - and reserved the right to appeal the ruling.'
    assert rf.check_fact("The board said it was disappointed and reserved the right to appeal the ruling.", quote, page) is None


@pytest.mark.parametrize("fact,quote,reason", [
    ("Pettigrew grew up in public housing at Barry Farm in Washington.",
     "Pettigrew grew up in public housing at Barry Farm in Washington, D.C., in the 1970s.", "does not appear"),
    ("The agency issued 5,000 vouchers in six months under Pettigrew.",
     "the agency issued 4,000 vouchers in six months.", "not in the quote: 5000"),
    ("Pettigrew was fired by the board after a dispute with the mayor over his contract.",
     "Pettigrew grew up in public housing at Barry Farm.", "says more than the quote"),
    ("Pettigrew grew up in public housing (CHA press release, Apr 2026).",
     "Pettigrew grew up in public housing at Barry Farm.", "leave the attribution off"),
    ("Grew up there.", "Pettigrew grew up in public housing at Barry Farm.", "too short"),
])
def test_bad_facts_are_rejected_with_a_reason(fact, quote, reason):
    why = rf.check_fact(fact, quote, PAGE)
    assert why is not None and reason in why


# ── Attribution ────────────────────────────────────────────────────────────

def test_attribution_uses_model_name_only_when_it_matches_the_page():
    attr, name = rf.attribution_for("Chicago Housing Authority", "Apr 20, 2026",
                                    "https://www.thecha.org/news/x", "Pettigrew begins | Chicago Housing Authority")
    assert attr == "(Chicago Housing Authority, Apr 20, 2026)"
    attr, name = rf.attribution_for("Chicago Tribune", "Apr 2026",
                                    "https://www.thecha.org/news/x", "Pettigrew begins | Chicago Housing Authority")
    assert name == "Chicago Housing Authority"          # model's name didn't match the page
    attr, _ = rf.attribution_for("", "sometime last spring", "https://www.loevy.com/p", "Press release",
                                 now=1790000000)
    assert attr.startswith("(loevy.com, retrieved ")


def test_a_publisher_named_on_the_page_or_by_the_hosts_initials_is_kept():
    cover = "Issue Papers\n2027 Legislative Session\nDEPARTMENT OF LEGISLATIVE SERVICES 2026\n" + "Body text. " * 600
    url = "https://dls.maryland.gov/pubs/prod/issue_papers.pdf"
    for given in ("Department of Legislative Services", "Maryland Department of Legislative Services"):
        assert rf.attribution_for(given, "Dec 2026", url, "Issue Papers", page_text=cover)[1] == given
    # Initials alone are enough when the page text gives no help.
    assert rf.name_matches_page("Maryland State Archives", "https://msa.maryland.gov/x", "2027 Session")
    # An outlet the page only cites mid-text is not its publisher.
    cited = "Body text. " * 300 + "The Baltimore Sun first reported the vote. " + "Body text. " * 300
    assert rf.attribution_for("Baltimore Sun", "", url, "Issue Papers", page_text=cited)[1] == "dls.maryland.gov"
    assert not rf.name_matches_page("Services", url, "Issue Papers", cover)      # one word is not a phrase


def test_the_fallback_name_reads_the_title_properly():
    assert rf._site_from_title("Committee Assignments for 2027 &#8211; Conduit Street") == "Conduit Street"
    assert rf._site_from_title("Maryland General Assembly - 2027 Session") == "Maryland General Assembly"
    assert rf._site_from_title("Pettigrew begins | Chicago Housing Authority") == "Chicago Housing Authority"
    assert rf._site_from_title("Issue Papers") == ""


def test_an_aside_in_the_source_name_does_not_cost_it_the_match():
    # LegiStorm republishes GAO summaries. The model named the page honestly, with
    # an aside, and the app replaced it with a name built from the title: GAO.
    url = "https://www.legistorm.com/reports/view/gao/109596/Addressing_Legal_Barriers.html"
    title = "Nuclear Waste: Addressing Legal and Regulatory Barriers - Government Accountability Office (GAO) report"
    assert rf.attribution_for("LegiStorm (GAO report summary)", "Oct 16, 2026", url, title) == \
        ("(LegiStorm, Oct 16, 2026)", "LegiStorm")
    # The aside is not a way to pass off a name the page does not have.
    assert rf.attribution_for("GAO (via LegiStorm)", "", url, "Report")[1] == "legistorm.com"
    # A name that matches whole is kept as before, less the brackets.
    assert rf.attribution_for("Government Accountability Office (GAO)", "", "https://www.gao.gov/p",
                              "Report | Government Accountability Office (GAO)")[1] == "Government Accountability Office"


def test_app_written_attributions_are_recognized():
    import citation_matcher as cm
    assert cm.attributed_sources("x (loevy.com, retrieved Sep 2026).") == ["loevy.com"]


# ── Insertion ──────────────────────────────────────────────────────────────

def _lines_in_order(sub, full):
    it = iter(full.split("\n"))
    return all(any(line == x for x in it) for line in sub.split("\n"))


def test_insertion_never_changes_existing_lines():
    facts = [
        {"text": "He started April 20, 2026 (Chicago Housing Authority, Apr 20, 2026).",
         "section": "Key Sources & Players", "after_line": "**Keith Pettigrew** — CEO"},
        {"text": "The board has ten members (Chicago Housing Authority, Sep 2026).",
         "section": "Beat Overview", "after_line": "The Chicago Housing Authority is run"},
        {"text": "Jawanza Malone chairs the board (Chicago Housing Authority, Sep 2026).",
         "section": "Key Sources & Players", "after_line": ""},
        {"text": "Meetings are streamed online (Chicago Housing Authority, Sep 2026).",
         "section": "Calendar & Recurring Events", "after_line": "| Monthly | CHA board meeting"},
    ]
    out = rf.insert_facts(DRAFT, facts)
    assert _lines_in_order(DRAFT, out)                      # every draft line survives, in order
    lines = out.split("\n")
    i = lines.index("- **Keith Pettigrew** — CEO of the Chicago Housing Authority, appointed over the mayor's objection.")
    assert lines[i + 1] == "  - He started April 20, 2026 (Chicago Housing Authority, Apr 20, 2026)."
    assert "- Jawanza Malone chairs the board (Chicago Housing Authority, Sep 2026)." in lines
    assert lines.index("- Jawanza Malone chairs the board (Chicago Housing Authority, Sep 2026).") > \
        lines.index("- **Matthew Brewer** — former board chair who certified the appointment.")
    j = lines.index("The Chicago Housing Authority is run by a board appointed by the mayor.")
    assert lines[j + 1] == "" and lines[j + 2].startswith("The board has ten members")
    assert lines.index("Meetings are streamed online (Chicago Housing Authority, Sep 2026).") > \
        lines.index("| Monthly | CHA board meeting at agency headquarters |")


def test_placement_errors_are_explained():
    assert "no section or subsection named" in rf.find_placement(DRAFT, "Budget", "")
    # An unmatched after_line no longer rejects: the fact goes at section end.
    assert rf.find_placement(DRAFT, "Beat Overview", "Nothing like this line") is None
    assert "placed at the end of the section" in rf.placement_note(DRAFT, "Beat Overview", "Nothing like this line")
    assert rf.find_placement(DRAFT, "beat overview", "") is None      # case-insensitive heading


GROUPED = """# Statehouse Beat Book

## Beat Overview

The legislature meets from January to April.

---

## Key Sources & Players

**State leadership**
- **Gov. Wes Moore:** Supports the school plan but proposes cuts.
- **Bill Ferguson and Adrienne Jones:** presiding officers of the two chambers.

**Advocates and experts**
- **Common Cause Maryland:** Voting rights.
- **Maryland Tech Council:** Supports data centers.

## Background & Context

The school plan grew from a state commission.
"""


def test_a_fact_with_no_line_named_goes_with_the_line_it_is_about():
    section = "Key Sources & Players"
    speaker = "Joseline Pena-Melnyk was elected House speaker, succeeding Adrienne Jones."
    assert rf.related_line(GROUPED, section, speaker).startswith("**Bill Ferguson and Adrienne Jones:**")
    # One shared word is enough when it names who the bullet is about.
    assert rf.related_line(GROUPED, section, "Moore won a second term in November.").startswith("**Gov. Wes Moore:**")
    # "Maryland" leads two bullets, so neither stands out; nor does a fact about something else.
    assert rf.related_line(GROUPED, section, "Maryland has 24 school districts.") == ""
    assert rf.related_line(GROUPED, section, "The comptroller sits on the Board of Public Works.") == ""
    # After closing prose the end of the section is a fair place, unless a lead-in names the subject.
    assert rf.related_line(GROUPED, "Background & Context", "The state commission on the school plan met in 2016.") == ""
    prose = GROUPED.replace("- **", "**")
    assert rf.related_line(prose, section, "Moore won a second term in November.").startswith("**Gov. Wes Moore:**")
    assert rf.related_line(prose, section, "The two chambers have presiding officers.") == ""
    assert rf.related_line(GROUPED, "No such section", speaker) == ""


def test_a_fact_at_the_end_of_a_section_stays_above_its_closing_rule():
    out = rf.insert_facts(GROUPED, [{"text": "Session ended April 13 (WYPR, Apr 2026).",
                                     "section": "Beat Overview", "after_line": ""}])
    lines = out.split("\n")
    assert lines.index("Session ended April 13 (WYPR, Apr 2026).") < lines.index("---")
    assert _lines_in_order(GROUPED, out)


def test_the_desk_places_an_unanchored_fact_and_says_where(tmp_path, monkeypatch):
    import research_agent as ra
    page = "Joseline Pena-Melnyk was elected House speaker on Tuesday, succeeding Adrienne Jones, who remains a delegate."
    url = "https://example.org/speaker"
    fetcher = B(read={url: {"text": page, "final_url": url, "title": "New speaker", "sentences": []}})
    trace = {"facts_accepted": [], "facts_rejected": []}
    desk = ra.FactDesk(GROUPED, fetcher, trace)
    fact = {"fact": "Joseline Pena-Melnyk was elected House speaker, succeeding Adrienne Jones.",
            "quote": page, "url": url, "source_name": "Example", "section": "Key Sources & Players"}
    reply = desk.submit(dict(fact))
    assert reply.startswith("Accepted") and "placed after the line that begins" in reply
    assert trace["facts_accepted"][0]["placed_by"] == "related_line"
    lines = desk.final_markdown().split("\n")
    i = lines.index("- **Bill Ferguson and Adrienne Jones:** presiding officers of the two chambers.")
    assert lines[i + 1].startswith("  - Joseline Pena-Melnyk was elected House speaker")
    # Nothing related: the end of the section, and the reply says so.
    page2 = "The comptroller sits on the Board of Public Works, which approves state contracts."
    fetcher.read["https://example.org/bpw"] = {"text": page2, "final_url": "https://example.org/bpw", "title": "BPW", "sentences": []}
    reply = desk.submit({"fact": "The comptroller sits on the Board of Public Works.", "quote": page2,
                         "url": "https://example.org/bpw", "source_name": "Example", "section": "Key Sources & Players"})
    assert "placed at the end of the section" in reply


def test_the_prompt_states_the_search_and_fetch_limits():
    import research_agent as ra
    prompt = ra.SYSTEM_PROMPT_TEMPLATE.format(suggested_sources="", max_turns=ra.MAX_TURNS,
                                              max_searches=ra.WEB_SEARCH_MAX_USES, max_fetches=ra.WEB_FETCH_MAX_USES)
    assert f"{ra.WEB_SEARCH_MAX_USES} searches and {ra.WEB_FETCH_MAX_USES} page fetches" in prompt
    assert ra.WEB_SEARCH_MAX_USES == 12 == ra.build_tools()[0]["max_uses"]


# ── The agent loop ─────────────────────────────────────────────────────────

GOOD_QUOTE = "Keith Pettigrew officially began his tenure as Chief Executive Officer of the Chicago Housing Authority on April 20, 2026."


def _run(tmp_path, monkeypatch, script, draft=DRAFT):
    import research_agent as ra
    import page_fetcher as pf
    monkeypatch.setattr(pf, "CACHE_DIR", tmp_path / "cache")
    html = f"<html><head><title>Pettigrew begins | Chicago Housing Authority</title></head><body><p>{PAGE}</p></body></html>".encode()
    calls = _fake_http(monkeypatch, {"https://www.thecha.org/news/pettigrew": (200, {"content-type": "text/html"}, html)})
    (tmp_path / "book.md").write_text(draft)
    sent = []

    class Client:
        class messages:
            @staticmethod
            def stream(**kw):
                sent.append(kw)
                return _FakeStream(script[min(len(sent) - 1, len(script) - 1)])

        class beta:                 # models with a refusal fallback use the beta endpoint
            pass
    Client.beta.messages = Client.messages
    monkeypatch.setattr(ra, "Anthropic", lambda **kw: Client())
    trace = {}
    out = asyncio.run(ra.run_research_agent(tmp_path, "book.md", "key", trace=trace))
    return out, trace, sent, calls


def test_loop_inserts_only_verified_facts(tmp_path, monkeypatch):
    import research_agent as ra
    submit = lambda i, **kw: B(type="tool_use", id=f"f{i}", name=ra.SUBMIT_TOOL_NAME, input=kw)
    script = [
        B(stop_reason="tool_use", usage=None, content=[
            B(type="server_tool_use", id="s1", name="web_search", input={"query": "Pettigrew CHA"}),
            B(type="web_search_tool_result", tool_use_id="s1", content=[
                B(url="https://www.thecha.org/news/pettigrew", title="Pettigrew begins", page_age=""),
                B(url="https://www.wbez.org/snippet-only", title="Snippet", page_age="")]),
            B(type="tool_use", id="t1", name=ra.FETCH_TOOL_NAME, input={"url": "https://www.thecha.org/news/pettigrew"}),
        ]),
        B(stop_reason="tool_use", usage=None, content=[
            submit(1, fact="Pettigrew began his tenure as CHA chief executive officer on April 20, 2026.",
                   quote=GOOD_QUOTE, url="https://www.thecha.org/news/pettigrew",
                   source_name="Chicago Housing Authority", published="Apr 20, 2026",
                   section="Key Sources & Players", after_line="**Keith Pettigrew** — CEO"),
            submit(2, fact="Pettigrew grew up in public housing in Chicago's Cabrini-Green.",
                   quote="Pettigrew grew up in public housing at Cabrini-Green.",
                   url="https://www.thecha.org/news/pettigrew", source_name="CHA", section="Key Sources & Players"),
            submit(3, fact="The CHA board voted 6 to 4 to approve Pettigrew's contract terms.",
                   quote="The CHA board voted 6 to 4 to approve the contract.",
                   url="https://www.wbez.org/snippet-only", source_name="WBEZ", section="Beat Overview"),
            B(type="tool_use", id="fin", name=ra.FINALIZE_TOOL_NAME, input={"summary": "Added Pettigrew's start date."}),
        ]),
    ]
    out, trace, sent, calls = _run(tmp_path, monkeypatch, script)
    assert _lines_in_order(DRAFT, out)
    assert "  - Pettigrew began his tenure as CHA chief executive officer on April 20, 2026 (Chicago Housing Authority, Apr 20, 2026)." in out
    assert "Cabrini" not in out and "6 to 4" not in out
    assert [f["id"] for f in trace["facts_accepted"]] == [1]
    reasons = [r["reason"] for r in trace["facts_rejected"]]
    assert any("does not appear" in r for r in reasons) and any("not been fetched" in r for r in reasons)
    assert trace["finalized"] and trace["summary"] == "Added Pettigrew's start date."
    assert json.loads((tmp_path / "facts.json").read_text())[0]["quote"] == GOOD_QUOTE
    # The build timeline: every action, in order, pointing at its record.
    assert [(e["turn"], e["kind"], e.get("i")) for e in trace["events"]] == [
        (1, "search", 0), (1, "fetch", 0),
        (2, "fact_accepted", 0), (2, "fact_rejected", 0), (2, "fact_rejected", 1), (2, "finalize", None),
    ]
    times = [e["t"] for e in trace["events"]]
    assert times == sorted(times) and all(isinstance(c["t"], float) for c in trace["model_calls"])
    assert (tmp_path / "book.md").read_text() == out
    names = [t["name"] for t in sent[0]["tools"]]
    assert names == ["web_search", "fetch_page", "submit_fact", "finalize_research"]
    assert "BEGIN BEAT BOOK" in sent[0]["messages"][0]["content"][0]["text"]


def test_loop_records_summary_when_model_never_finalizes(tmp_path, monkeypatch):
    import research_agent as ra
    script = [
        B(stop_reason="end_turn", usage=None, content=[B(type="text", text="Nothing to add.")]),
        B(stop_reason="tool_use", usage=None, content=[
            B(type="tool_use", id="fin", name=ra.FINALIZE_TOOL_NAME, input={"summary": "No gaps found."})]),
    ]
    out, trace, sent, _ = _run(tmp_path, monkeypatch, script)
    assert out == DRAFT and trace["finalize_turn"] and trace["summary"] == "No gaps found."
    # Sonnet 5.6 refuses a forced call, so it is asked for in words (see test_model_caps).
    assert sent[-1]["tool_choice"] == {"type": "auto"}


def test_repeated_search_blocks_are_counted_once():
    import research_agent as ra
    trace = {"web_searches": [], "web_results": []}
    turn = [B(type="server_tool_use", id="s1", name="web_search", input={"query": "q"}),
            B(type="web_search_tool_result", tool_use_id="s1", content=[B(url="https://a.org", title="A", page_age="")])]
    ra._record_web_activity(turn, trace)
    ra._record_web_activity(turn, trace)
    assert trace["web_searches"] == ["q"] and len(trace["web_results"]) == 1


def test_wrap_up_note_goes_on_trailing_user_message_only():
    import research_agent as ra
    msgs = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "x", "content": "ok"}]}]
    assert ra._append_user_note(msgs, "note") and msgs[-1]["content"][-1]["text"] == "note"
    assert not ra._append_user_note([{"role": "assistant", "content": []}], "note")


# ── Back to the reader: every web claim maps to a quote ────────────────────

def test_every_web_claim_maps_to_its_quote_and_no_story_claim_is_lost():
    import citation_matcher as cm
    import jobs
    fact = {"id": 1, "url": "https://www.thecha.org/news/pettigrew", "final_url": "https://www.thecha.org/news/pettigrew",
            "title": "Pettigrew begins", "source_name": "Chicago Housing Authority", "quote": GOOD_QUOTE,
            "text": "Pettigrew began his tenure as CHA chief executive officer on April 20, 2026 (Chicago Housing Authority, Apr 20, 2026).",
            "section": "Key Sources & Players", "after_line": "**Keith Pettigrew** — CEO"}
    final = rf.insert_facts(DRAFT, [fact])
    client = HashEmbed()
    index = cm.embed_source_stories([{"title": "t", "content": "The housing authority board met. " * 40}], client)
    entries = cm.markdown_to_beatbook_entries(final, index, client, draft_markdown=DRAFT)
    counts = jobs.tag_web_facts(entries, {"facts_accepted": [fact]})
    assert counts == {"quoted": 1, "unverified": 0}
    web = [e for e in entries["entries"] if e.get("provenance") == "web"]
    assert web[0]["web_support"]["quote"] == GOOD_QUOTE
    assert entries["stats"]["research_replaced"] == 0


def test_multi_sentence_fact_placed_as_a_bullet_maps_to_its_quote():
    import citation_matcher as cm
    import jobs
    fact = {"id": 1, "url": "https://chicago.suntimes.com/x", "final_url": "https://chicago.suntimes.com/x",
            "title": "t", "source_name": "Chicago Sun-Times", "quote": "q" * 30,
            "text": "No Republican filed for Cook County Board President this year. She has said it will be her last term (Chicago Sun-Times, Mar 17, 2026).",
            "section": "Key Sources & Players", "after_line": "**Keith Pettigrew** — CEO"}
    final = rf.insert_facts(DRAFT, [fact])
    client = HashEmbed()
    index = cm.embed_source_stories([{"title": "t", "content": "The housing authority board met. " * 40}], client)
    entries = cm.markdown_to_beatbook_entries(final, index, client, draft_markdown=DRAFT)
    assert jobs.tag_web_facts(entries, {"facts_accepted": [fact]}) == {"quoted": 1, "unverified": 0}


# ── Relaxed rules: dates from the page, figure-and-name facts ──────────────

RESULTS_PAGE = ("Posted March 18, 2026. Cook County Board President, Democratic primary, certified results. "
                "Toni Preckwinkle 470,960 69.03% Brendan Reilly 211,278 30.97% Precincts reporting 100%.")


def test_table_row_quote_supports_a_figures_and_names_fact():
    quote = "Toni Preckwinkle 470,960 69.03% Brendan Reilly 211,278 30.97%"
    fact = "In the certified primary results, Preckwinkle received 470,960 votes (69.03%) to Reilly's 211,278 (30.97%)."
    assert rf.check_fact(fact, quote, RESULTS_PAGE) is None


def test_table_rule_still_needs_every_name_and_figure():
    quote = "Toni Preckwinkle 470,960 69.03% Brendan Reilly 211,278 30.97%"
    # A name the quote doesn't have: back to the strict bar.
    assert "says more" in rf.check_fact(
        "In the certified primary results, Preckwinkle beat Reilly and Kaegi with 470,960 votes (69.03%).", quote, RESULTS_PAGE)
    # A figure the quote doesn't have.
    assert "not in the quote: 480960" in rf.check_fact(
        "Preckwinkle received 480,960 votes (69.03%) to Reilly's 211,278 (30.97%).", quote, RESULTS_PAGE)
    # Narrative facts without figures keep the strict bar.
    assert "says more" in rf.check_fact(
        "Preckwinkle and Reilly traded accusations about property tax delays all spring.", quote, RESULTS_PAGE)




# ── Excerpted quotes, extraction spacing, subsections, URL dates ───────────

ARTICLE = ("Nicholson had won 62% of the vote to Steele's 38%, with 96% of precincts reporting. "
           "Steele did not reply to messages seeking comment. Nicholson was a longtime adviser to "
           "former Illinois Senate President John Cullerton who successfully capitalized on "
           "Steele's notoriety. The Bears ' board of directors met Thursday and decided to move "
           "forward. The ruling will affect 1.3 million people who rely on TPS to live and work in "
           "the United States legally, and advocates said they fear it.")


@pytest.mark.parametrize("quote", [
    # Two passages joined by an ellipsis, then by nothing at all.
    "Nicholson had won 62% of the vote to Steele's 38%, with 96% of precincts reporting. ... "
    "Nicholson was a longtime adviser to former Illinois Senate President John Cullerton.",
    "Nicholson had won 62% of the vote to Steele's 38%, with 96% of precincts reporting. "
    "Nicholson was a longtime adviser to former Illinois Senate President John Cullerton.",
    # A four-dot ellipsis and quote marks the page doesn't have.
    '"Nicholson had won 62% of the vote to Steele\'s 38%, with 96% of precincts reporting.... '
    'Nicholson was a longtime adviser to former Illinois Senate President John Cullerton."',
])
def test_excerpted_quotes_are_accepted(quote):
    parts, why = rf.locate_quote(quote, ARTICLE)
    assert parts is not None and len(parts) == 2, why
    fact = "Nicholson won 62% to Steele's 38% and was a longtime adviser to Senate President John Cullerton."
    assert rf.check_fact(fact, quote, ARTICLE) is None


def test_excerpts_still_need_every_word_on_the_page():
    quote = ("Nicholson had won 62% of the vote to Steele's 38%. ... "
             "Nicholson was a longtime adviser to Mayor Richard M. Daley.")
    parts, why = rf.locate_quote(quote, ARTICLE)
    assert parts is None and "Mayor Richard M" in why
    parts, why = rf.locate_quote("Nicholson had won 62%. ... Steele did not.", ARTICLE)
    assert parts is None and "at least" in why


def test_truncated_sentence_and_extraction_spacing_match():
    assert rf.locate_quote("The ruling will affect 1.3 million people who rely on TPS to live and "
                           "work in the United States legally.", ARTICLE)[0]
    assert rf.locate_quote("The Bears' board of directors met Thursday and decided to move forward.", ARTICLE)[0]


def test_facts_can_go_under_a_subsection():
    draft = ("# Book\n\n## Key Topics & Themes\n\n### Board of Review Elections\n\n"
             "Steele lost her primary.\n\n### Stadium Fight\n\nThe Bears want a new stadium.\n\n"
             "## Calendar\n\n- Monthly meetings of the county board.\n")
    assert rf.find_placement(draft, "Board of Review Elections", "") is None
    out = rf.insert_facts(draft, [{"text": "Nicholson won 62% (WBEZ, Mar 17, 2026).",
                                   "section": "Board of Review Elections", "after_line": ""}])
    lines = out.split("\n")
    assert lines.index("Nicholson won 62% (WBEZ, Mar 17, 2026).") < lines.index("### Stadium Fight")
    assert lines.index("Nicholson won 62% (WBEZ, Mar 17, 2026).") > lines.index("Steele lost her primary.")
    why = rf.find_placement(draft, "Budget", "")
    assert "Subsections: Board of Review Elections; Stadium Fight" in why



# ── Dates must come from the quote, or follow from it ──────────────────────

BEARS_PAGE = ("By Patrick Finley. Published June 5, 2026 at 1:30 PM CDT. What made Friday's "
              "announcement unique was Thursday's board of directors vote, which hadn't happened "
              "at any other point in the past three years.")
BEARS_QUOTE = "What made Friday's announcement unique was Thursday's board of directors vote"


def test_publication_date_is_not_the_event_date():
    """Regression: the evaluation accepted "voted on June 5" from a page
    published June 5 whose quote says the vote was Thursday (June 4)."""
    why = rf.check_fact("The Bears' board of directors vote was on June 5, 2026, before the announcement.",
                        BEARS_QUOTE, BEARS_PAGE, "https://www.nprillinois.org/illinois/2026-06-05/bears-board")
    assert why and "jun 5 is not in the quote" in why and "Jun 4" in why
    assert rf.check_fact("The Bears' board of directors vote was on June 4, before Friday's announcement.",
                         BEARS_QUOTE, BEARS_PAGE, "https://www.nprillinois.org/illinois/2026-06-05/bears-board") is None


def test_dateline_alone_supplies_the_publication_date():
    # No date in the URL: "Published June 5, 2026" in the text is used.
    assert rf.publication_date("https://example.org/bears", BEARS_PAGE) == __import__("datetime").date(2026, 6, 5)
    assert rf.check_fact("The Bears' board of directors vote was on June 4, before Friday's announcement.",
                         BEARS_QUOTE, BEARS_PAGE, "https://example.org/bears") is None


def test_weekday_counts_back_from_publication_and_today_is_the_day_itself():
    page = "Posted March 17, 2026. Voters went to the polls today in the Cook County primary, with turnout of 38 percent."
    quote = "Voters went to the polls today in the Cook County primary, with turnout of 38 percent."
    assert rf.check_fact("Voters went to the polls on March 17, 2026 in the Cook County primary, with 38 percent turnout.",
                         quote, page) is None
    assert "mar 16 is not in the quote" in rf.check_fact(
        "Voters went to the polls on March 16, 2026 in the Cook County primary, with 38 percent turnout.", quote, page)


def test_date_without_support_in_the_quote_is_rejected():
    page = "Posted March 18, 2026. Toni Preckwinkle 470,960 69.03% Brendan Reilly 211,278 30.97%"
    quote = "Toni Preckwinkle 470,960 69.03% Brendan Reilly 211,278 30.97%"
    assert "is not in the quote" in rf.check_fact(
        "On March 16, 2026, Preckwinkle had 470,960 votes (69.03%) to Reilly's 211,278 (30.97%).", quote, page)
    assert "year 2025 is not in the quote" in rf.check_fact(
        "In 2025, Preckwinkle had 470,960 votes (69.03%) to Reilly's 211,278 (30.97%).", quote, page)
    # A date the quote itself gives is fine.
    q2 = "On March 17, Toni Preckwinkle took 470,960 votes, or 69.03%, to Brendan Reilly's 211,278."
    assert rf.check_fact("On March 17, 2026, Preckwinkle took 470,960 votes (69.03%) to Reilly's 211,278.",
                         q2, "Posted March 18, 2026. " + q2) is None


def test_announcement_date_is_not_borrowed_for_the_vote():
    # Friday = the announcement; the vote is Thursday. "June 5 vote" must fail
    # even though "Friday" in the quote points to June 5.
    why = rf.check_fact("The Bears' board of directors vote was on June 5, before Friday's announcement.",
                        BEARS_QUOTE, BEARS_PAGE, "https://example.org/bears")
    assert why and "jun 5 is not in the quote" in why
    # A fact only about the announcement can be dated June 5 (Friday)...
    assert rf.check_fact("The announcement was made on June 5 and was unique, the story says.",
                         BEARS_QUOTE, BEARS_PAGE, "https://example.org/bears") is None
    # ...but one date for a fact about both events is ambiguous and is refused.
    assert rf.check_fact("The Bears made their announcement on June 5, the day after the board of directors vote.",
                         BEARS_QUOTE, BEARS_PAGE, "https://example.org/bears")


def test_publication_date_from_the_byline_not_the_site_header():
    import datetime
    page = ("Contact Us\n\n    Friday, September 25, 2026\n\n Illinois lawmakers fail to pass Bears bill\n"
            "by\nBrenden Moore\nand\nBen Szalinski\n \n\nJune 1, 2026\n\nin\nBudget\n"
            "After the House adjourned shortly before sunrise Monday, Welch said there is a lot of work ahead.")
    assert rf.publication_date("https://capitolnewsillinois.com/news/bears-bill/", page) == datetime.date(2026, 6, 1)
    quote = "After the House adjourned shortly before sunrise Monday, Welch said there is a lot of work ahead."
    assert rf.check_fact("The House adjourned before sunrise on June 1, and Welch said there is a lot of work ahead.",
                         quote, page, "https://capitolnewsillinois.com/news/bears-bill/") is None


def test_as_of_the_publication_date_is_allowed_and_nothing_else():
    page = "Published August 13, 2026. Warren said the team's sole focus is Hammond."
    quote = "Warren said the team's sole focus is Hammond."
    assert rf.check_fact("As of August 13, 2026, Warren said the team's sole focus is Hammond.", quote, page) is None
    assert rf.check_fact("As of August 2026, Warren said the team's sole focus is Hammond.", quote, page) is None
    assert "aug 10 is not in the quote" in rf.check_fact(
        "As of August 10, 2026, Warren said the team's sole focus is Hammond.", quote, page)
    assert "is not in the quote" in rf.check_fact(
        "On August 13, 2026, Warren said the team's sole focus is Hammond.", quote, page)


def test_month_and_year_of_publication_are_allowed():
    page = "Published August 13, 2026. Warren said there is nothing in writing from the state of Illinois."
    quote = "Warren said there is nothing in writing from the state of Illinois."
    assert rf.check_fact("In August 2026, Warren said there is nothing in writing from the state of Illinois.", quote, page) is None
    assert rf.check_fact("By August 2026, Warren said there is nothing in writing from the state of Illinois.", quote, page) is None
    # Another month, or another year, is still refused.
    assert "year 2026 is not in the quote" in rf.check_fact(
        "In July 2026, Warren said there is nothing in writing from the state of Illinois.", quote, page)
    assert "year 2025 is not in the quote" in rf.check_fact(
        "In August 2025, Warren said there is nothing in writing from the state of Illinois.", quote, page)
    # A specific day still needs the quote.
    assert "aug 12 is not in the quote" in rf.check_fact(
        "On August 12, 2026, Warren said there is nothing in writing from the state of Illinois.", quote, page)


def test_reworded_fact_from_the_same_page_is_a_duplicate():
    from research_agent import FactDesk
    url = "https://example.com/indiana"
    page = ("Indiana will issue a bond to pay for the construction, as it had for the Indianapolis "
            "Colts' Lucas Oil Stadium, which will be paid off by a 12% admission tax and a "
            "specialized tax district surrounding the stadium. There will likely be taxes needed "
            "in both Lake and Porter counties.")

    class Fetcher:
        read = {url: {"text": page, "final_url": url, "title": "Indiana passes bill"}}
    trace = {"facts_accepted": [], "facts_rejected": []}
    desk = FactDesk(DRAFT, Fetcher(), trace)
    first = {"fact": "Indiana will issue a bond for the stadium, repaid by a 12% admission tax and a "
                     "specialized tax district, as it did for Lucas Oil Stadium.",
             "quote": page.split(". There")[0], "url": url, "section": "Beat Overview"}
    again = {**first, "fact": "Indiana will issue a bond for the Hammond stadium, as it did for Lucas "
                              "Oil Stadium, repaid by a 12% admission tax and a specialized tax district.",
             "section": "Key Sources & Players"}
    assert desk.submit(first).startswith("Accepted")
    assert "repeats fact #1" in desk.submit(again)
    other = {**first, "fact": "Taxes will likely be needed in both Lake and Porter counties.",
             "quote": "There will likely be taxes needed in both Lake and Porter counties."}
    assert desk.submit(other).startswith("Accepted")
