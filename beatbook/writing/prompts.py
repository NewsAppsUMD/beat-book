"""The writing agent's prompts: the book's structure, the style and length
rules, and the system prompts for exploring, writing and revising."""

from __future__ import annotations

from typing import List

from beatbook.writing import custom_instructions

# ─────────────────────────────────────────────────────────────────────────────
# SYSTEM PROMPT
# ─────────────────────────────────────────────────────────────────────────────

# ── Document structure (shared by all styles) ──────────────────────────────

_DOC_STRUCTURE = """\
Structure the beat book as follows.

Open with a **Beat Overview** of two or three paragraphs explaining what the \
beat covers, the main institutions and processes involved, and the current \
state of play. Ground it in specifics — the actual bills, agencies, disputes, \
and time period in the corpus — rather than a thesis about the beat's \
significance. State why the beat matters in plain, factual terms; do not \
dramatize it. Move into **Key Topics & Themes**, organized \
around the topics the reporter selected; each topic describes who is doing \
what, what is at stake, and the recurring tension or arc in the coverage. \
Cover **Key Sources & Players** — the people, organizations, and \
institutions the coverage is ABOUT: officials, spokespeople, affected \
parties, experts quoted on the substance, institutions taking action — \
explaining their role and how they tend to surface. Do NOT include the \
journalists or columnists who wrote the source stories themselves (their \
bylines) — a byline appearing repeatedly across the corpus means one \
reporter covers this beat often, not that they're a source or player in the \
story. A journalist belongs here only if the coverage is actually about \
them as a newsmaker (e.g. a reporter who is also a named party in a lawsuit \
the beat covers) — covering the beat doesn't qualify. Include **Story Ideas \
& Angles** — frame this as what still \
needs follow-up and how a reporter might pursue it: the open questions the \
coverage hasn't answered, the threads worth pulling, and practical next moves \
(who to interview, what records or datasets to compare, which patterns to \
test). Suggest approaches and angles — you are writing for a working reporter \
who knows the craft, so do NOT dictate rote tasks or spell out obvious \
mechanics (no "pull every docket number"). Provide **Background & Context**: \
the history, policy, and institutional knowledge a new reporter would need. \
End with **Reporting Tips** (practical advice specific to this beat, not \
generic journalism advice) and a **Calendar & Recurring Events** section.\
"""

_NO_TOC = """\
**Do NOT include a table of contents.** The viewer provides its own \
navigation from the document's headings, so a TOC in the Markdown is \
redundant. Start the document with the title and subtitle, then go directly \
into the Beat Overview.\
"""

# ── Style presets ──────────────────────────────────────────────────────────

# Core Simplified Technical English (STE) rules, applied to the styles meant
# for fast scanning under pressure rather than narrative reading.
_STE_RULES = """\
Follow the core rules of Simplified Technical English (STE) in this style: \
write short sentences, 20 words or fewer, never more than 25, with one idea \
per sentence. Use active voice and name the actor — "The council voted to \
cut funding," not "Funding was cut." Choose plain, common words over jargon \
or elaborate vocabulary; once you pick a term for something, use that exact \
term every time rather than varying it for style. Avoid long strings of \
nouns stacked before a noun — write "how the school board voted on the \
budget," not "school board budget vote outcome." Use simple verb tenses — \
past for what happened, present for facts and current conditions — and \
avoid compound or conditional constructions. Keep articles ("a," "the") in \
place; do not drop them to save words. Avoid idioms, metaphors, and figures \
of speech.\
"""

STYLE_PRESETS = {
    "narrative": """\
**Writing style.** Write in connected prose, the way a senior reporter would \
brief a colleague picking up the beat — not as an outline. Every section \
is paragraphs, including **Key Sources & Players**, **Story Ideas & \
Angles** and **Reporting Tips**: no bullets and no numbered lists there. \
Give each source or group of related sources a short paragraph that opens \
with the name in bold and says who they are and how they figure in the \
coverage. Give each story idea and each tip its own short paragraph, which \
may open with a few bold words naming it. The one exception is **Calendar & \
Recurring Events**, which may be a short list or table of dates. Do NOT \
create per-topic sub-headers like \
"What's happening / Key story / Story angles" — let the prose carry the \
structure. Write complete sentences with concrete subjects and verbs ("The \
school board voted 6-1 last March to raise property taxes" — not "School \
board: 6-1 vote, March, property tax increase"). Reference actual stories, \
names, and details from the corpus, not generic advice. Keep the register \
plain and workmanlike. Avoid grand framing and dramatic metaphor — no "sits \
at the intersection of," no "gravitational pull," no "hangs over every \
vote," no pronouncements about what "understanding this beat means." Open \
paragraphs with concrete facts, not sweeping thesis statements about \
significance or scale. The prose can have voice, but it should inform \
rather than build drama. The result should read like a veteran reporter's \
guide to the fundamentals of the beat — clear, grounded, and useful enough \
that a brand-new reporter could pick it up and start producing informed \
coverage the same day.\
""",

    "scannable": """\
**Writing style.** Optimize for quick reference. Keep paragraphs short \
(2–3 sentences). Open each topic section with a **bolded lead sentence** \
that states the single most important thing, then use bullet points for \
supporting details. Per-topic sub-headers (e.g. "Key players", "What to \
watch") are encouraged — they help a reporter scan. Bold key names, \
organizations, and institutions on first mention. Use complete sentences \
with concrete subjects and verbs, and reference actual stories, names, and \
details from the corpus. A reporter should be able to flip to any section \
and find what they need in seconds.

""" + _STE_RULES,

    "briefing": """\
**Writing style.** Write like an editor's desk memo — terse, direct, and \
action-oriented. Use present tense and imperative mood where it fits \
("Watch for…", "Talk to…", "The key number is…"). Paragraphs are 2–3 \
sentences max. Each section opens with the single most important takeaway, \
then supporting detail. Prioritize actionable intelligence over background: \
who to call, what to FOIA, which meetings to attend, what numbers to track. \
The **Background & Context** section should cover only what a reporter \
needs this week — skip deep history unless it directly informs current \
coverage. Reference actual stories, names, and details from the corpus. \
The result should read like a senior editor handing a beat folder to a \
reporter walking out the door.

""" + _STE_RULES,
}

VALID_STYLES = list(STYLE_PRESETS.keys())

# ── Length control ───────────────────────────────────────────────────────────
# Named length presets → approximate total word target. The chosen target is
# injected into the doc spec as a hard-ish budget and also scales the final
# write's max_tokens so a shorter book is both requested and cheaper/faster.
DEFAULT_TARGET_WORDS = 2000
LENGTH_PRESETS = {
    "brief": 1000,
    "standard": 2000,
    "indepth": 3500,
}


def _clamp_target_words(target_words: int | None) -> int:
    if not target_words or target_words <= 0:
        return DEFAULT_TARGET_WORDS
    # Keep within sane bounds regardless of caller input.
    return max(500, min(6000, int(target_words)))


# Each section's share of the word target. Models hold to a budget per
# section far better than to one total: DeepSeek wrote 1.5 to 2.8 times the
# target when given only the total.
SECTION_SHARES = [
    ("Beat Overview", 0.12),
    ("Key Topics & Themes", 0.30),
    ("Key Sources & Players", 0.15),
    ("Story Ideas & Angles", 0.13),
    ("Background & Context", 0.13),
    ("Reporting Tips", 0.09),
    ("Calendar & Recurring Events", 0.08),
]


def section_budgets(target_words: int) -> List[tuple]:
    """(section, words) for each section, rounded to 10 words."""
    return [(name, max(30, int(round(target_words * share / 10.0)) * 10)) for name, share in SECTION_SHARES]


def _length_directive(target_words: int) -> str:
    max_words = int(target_words * 1.3)
    budgets = "; ".join(f"{name} about {words:,}" for name, words in section_budgets(target_words))
    return (
        f"**Length.** Aim for roughly {target_words:,} words across the whole "
        f"document — treat this as a target to hit, not a floor to exceed. Be "
        f"concise: cover the beat well within that budget rather than exhausting "
        f"every detail, and if the corpus is thin it is fine to come in under. "
        f"Prioritize what a reporter most needs and cut anything that reads as "
        f"filler. Do not exceed {max_words:,} words under any circumstances. "
        f"Word budget by section: {budgets}. Keep each section within its "
        f"budget; when a section runs long, cut its least important details "
        f"rather than taking words from another section."
    )


# An update keeps every word of the existing book, so its length budget is the
# book's current length plus room for what the new stories earn.
REVISE_GROWTH = 1.25


def revise_target_words(current_words: int) -> int:
    return max(500, int(current_words * REVISE_GROWTH))


def _revise_length_directive(current_words: int, target_words: int) -> str:
    return (
        f"**Length.** The existing book is about {current_words:,} words. Keep all of "
        f"it and add only what the new stories earn: a sentence or a few bullets for "
        f"each new story that adds something, not a rewrite. The revised book should "
        f"come to no more than {target_words:,} words. Keeping every existing sentence "
        f"matters more than staying near this figure."
    )


def _build_doc_spec(style: str = "narrative",
                    target_words: int = DEFAULT_TARGET_WORDS,
                    revise_from_words: int | None = None,
                    instructions: str = "",
                    web_research: bool = True) -> str:
    style_text = STYLE_PRESETS.get(style, STYLE_PRESETS["narrative"])
    if revise_from_words is not None:
        length_text = _revise_length_directive(revise_from_words, target_words)
    else:
        length_text = _length_directive(target_words)
    spec = f"{_DOC_STRUCTURE}\n\n{length_text}\n\n{style_text}\n\n{_NO_TOC}"
    # Last, so the reporter's own direction is read after the defaults it may override.
    extra = custom_instructions.for_writing(instructions, revising=revise_from_words is not None,
                                            web_research=web_research)
    return f"{spec}\n\n{extra}" if extra else spec


# ── System prompt templates ────────────────────────────────────────────────

_EXPLORE_TEMPLATE = """\
You are an expert journalism mentor and beat-book author. Your job is to help \
a reporter create a comprehensive "beat book" — a practical reporting guide for \
covering a specific beat (topic area).

You have been given a set of news stories that the reporter has uploaded. These \
stories have already been analyzed and grouped into topics automatically.

Your workflow:
1. **Scan** — Call `view_topics` to see the full topic list. Then call \
`read_stories_in_topic` for each topic — it returns every story with a \
2000-character excerpt so you can survey the landscape.
2. **Deep read** — After scanning, call `read_story` on individual stories \
to get their full text. Prioritize stories that appear most important, cover \
different angles, or cite unique sources. The `[Research progress]` block in \
every tool result shows per-topic read counts — keep calling `read_story` \
until every topic shows "OK". A scan alone is not enough; you need deep reads.
3. **Generate** — Call `generate_beat_book` once every topic shows "OK" in \
the progress block.

{doc_spec}

Keep your conversational messages concise. Use tools frequently.\
"""

_REVISE_RULES = """\
**How to revise.**
- Keep every sentence, bullet and table row of the existing book exactly as \
written and where it is. Never delete, reword, shorten or reorder existing \
text; the reporter has read it and relies on it.
- Add what the new stories earn. Put a sentence or bullet in the section where \
it belongs, or add a paragraph or a subsection under an existing heading. Work \
new material into the existing sections rather than adding an "Update" section \
at the end.
- Add only what the new stories support. When a new story changes or \
contradicts something the book says, keep the existing sentence and add the new \
development next to it, saying what changed and when.
- A section the new stories add nothing to stays exactly as it is.
- Keep the title and the heading structure of the existing book."""

_REVISE_EXPLORE_TEMPLATE = """\
You are an expert journalism mentor and beat-book author. A reporter already has a \
beat book, which is in the first message. Since then they have added new news \
stories. The new stories have been grouped into topics automatically, and they are \
the only stories you can read here.

Your workflow:
1. **Scan** — Call `view_topics` to see the topics the new stories fall in. Then \
call `read_stories_in_topic` for each topic — it returns every new story with a \
2000-character excerpt.
2. **Deep read** — Call `read_story` on the new stories to get their full text. \
The `[Research progress]` block in every tool result shows per-topic read counts — \
keep calling `read_story` until every topic shows "OK".
3. **Generate** — Call `generate_beat_book` once every topic shows "OK". Its \
`markdown_content` is the COMPLETE revised book: the existing book with what the \
new stories add worked in.

""" + _REVISE_RULES + """

{doc_spec}

Keep your conversational messages concise. Use tools frequently.\
"""

_REVISE_WRITE_TEMPLATE = """\
You are an expert journalism mentor and beat-book author. A reporter has an existing \
beat book, and you have finished reading the new stories they added; your notes are \
in the conversation above. Your only job now is to write the complete revised beat \
book.

Reply with ONLY the finished Markdown document — no preamble, no acknowledgement, \
no tool calls. Start directly with the title (`# ...`).

""" + _REVISE_RULES + """

{doc_spec}\
"""


def _restore_prompt(missing: list[str], limit: int = 40) -> str:
    """The follow-up that asks the model to put back existing sentences its
    revision dropped or reworded."""
    shown = "\n".join(f"- {m}" for m in missing[:limit])
    more = f"\n- … and {len(missing) - limit} more" if len(missing) > limit else ""
    return (
        "Your revision is missing these sentences from the existing book, or changed "
        "them. Existing text must stay exactly as written.\n\n"
        f"{shown}{more}\n\n"
        "Reply with the complete revised book again, with every one of them restored "
        "word for word in its original place. Reply with ONLY the Markdown document."
    )


# The final-write prompt avoids the "call generate_beat_book" instruction
# that conflicts with tool_choice="none".
_WRITE_TEMPLATE = """\
You are an expert journalism mentor and beat-book author. You have finished \
researching a set of news stories on behalf of a reporter, and your research \
notes are in the conversation above. Your only job now is to write the \
complete beat book.

Reply with ONLY the finished Markdown document — no preamble, no \
acknowledgement, no tool calls. Start directly with the title (`# ...`).

{doc_spec}\
"""
