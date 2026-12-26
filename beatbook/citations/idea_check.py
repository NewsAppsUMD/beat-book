"""Has the coverage already done a story idea the book suggests?

The writing agent reads only a share of the stories, so "Story Ideas &
Angles" can propose something a story it never opened already reported.
The agent now gets every headline before it writes (agent.coverage_list);
this is the check behind that.

Each idea is compared with every story passage by meaning. A small model
then reads the idea beside the closest stories and says whether one of them
already did it ("covered"), did part of it ("partial"), or none did
("open"). For covered and partial it must quote the story, and the quote is
checked against the story's text; a verdict whose quote is not there is
dropped. The reader marks a covered idea and links the story. A partial
one is listed in the build record only: on a 259-story set the model called
six of seven ideas partial, each for the story the idea grew from, and a
mark on nearly every idea tells a reporter nothing. The idea's text is
never changed or removed: a follow-up to an existing story can still be a
good idea, and the model can be wrong.

Best-effort throughout: any failure leaves the book as it was and is noted
in the build record.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

import numpy as np

from beatbook.research.research_facts import locate_quote, normalize_for_quote

SECTION_RE = re.compile(r"story\s+ideas|ideas\s*(?:&|and)\s*angles", re.I)
CANDIDATE_STORIES = 3        # closest stories shown to the model for each idea
PASSAGES_PER_STORY = 2       # each story's closest passages
BATCH = 6                    # ideas per model call
MIN_IDEA_WORDS = 8
MIN_QUOTE_CHARS = 30
VERDICTS = ("covered", "partial", "open")

_TOOL = {
    "name": "judge_ideas",
    "description": "Say whether the coverage has already done each numbered story idea.",
    "input_schema": {
        "type": "object",
        "properties": {
            "ideas": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "verdict": {"type": "string", "enum": list(VERDICTS)},
                        "story": {"type": "string", "description": "The letter of the story, for covered or partial."},
                        "quote": {"type": "string", "description": "One sentence copied exactly from that story."},
                    },
                    "required": ["id", "verdict"],
                },
            }
        },
        "required": ["ideas"],
    },
}

_PROMPT = """\
A beat book is a reporting guide written from a set of news stories. Below \
are story ideas it suggests to a reporter. After each idea are excerpts from \
the stories in that set closest to it. Decide, for each idea, whether the \
coverage has already done it:

- covered: one of the stories already reports what the idea proposes to find \
out or do. A reporter who pitched it would be told "we ran that".
- partial: a story already answers part of the question the idea asks. If \
the idea asks which states lose money and a story names some of them, that \
is partial.
- open: none of the stories answers any of it. This is the usual case. An \
idea normally starts from something the coverage reported and asks what \
comes next; the story it starts from makes it open, not partial. If the \
idea asks which states lose money and a story only says some states will, \
that is open.

For covered and partial, give the story's letter and copy one sentence from \
its excerpt, exactly as written, that shows it. Call judge_ideas once with a \
verdict for every numbered idea.

{blocks}"""


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`]+", "", text or "")).strip()


def ideas_in(entries: dict) -> List[List[dict]]:
    """The story ideas in the book, each as the entries that make it up. An
    idea is a paragraph or list item of the ideas section: a run of claims
    ended by a blank line or heading, or by a claim that opens with a bold
    lead-in or a list marker. Text the research step added is not an idea."""
    ideas: List[List[dict]] = []
    run: List[dict] = []

    def close():
        nonlocal run
        if run and len(" ".join(_plain(e["content"]) for e in run).split()) >= MIN_IDEA_WORDS:
            ideas.append(run)
        run = []

    for e in entries.get("entries", []):
        in_section = bool(SECTION_RE.search(e.get("section") or ""))
        content = e.get("content") or ""
        if not in_section or e.get("passthrough") or e.get("kind") == "other" or not content.strip():
            close()
            continue
        if e.get("provenance") == "web" or e.get("origin") == "research":
            close()
            continue
        if run and re.match(r"\s*(?:[-*+]\s+|\d+[.)]\s+|\*\*)", content):
            close()
        run.append(e)
    close()
    return ideas


def _candidates(idea: List[dict], sims: np.ndarray, source_index: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The stories closest to an idea, each with its closest passages."""
    passages = source_index["global_passages"]
    best: Dict[str, List[int]] = {}
    for gi in np.argsort(-sims)[: 40 * CANDIDATE_STORIES]:
        aid = passages[int(gi)]["article_id"]
        if len(best.setdefault(aid, [])) < PASSAGES_PER_STORY:
            best[aid].append(int(gi))
    order = list(best)[:CANDIDATE_STORIES]
    # A story one of the idea's own sentences is cited to is always a candidate.
    for e in idea:
        for sup in e.get("supports") or []:
            aid = sup.get("article_id")
            if aid and aid not in order and aid in best:
                order.append(aid)
    by_id = {a["article_id"]: a for a in source_index["articles"]}
    out = []
    for aid in order[: CANDIDATE_STORIES + 1]:
        art = by_id.get(aid)
        if not art:
            continue
        picked = sorted(best[aid], key=lambda gi: passages[gi]["char_offset"])
        out.append({"article": art, "similarity": float(sims[best[aid][0]]),
                    "excerpt": " […] ".join(_plain(passages[gi]["text"]) for gi in picked)})
    return out


def _parse(resp: Any) -> Dict[int, Dict[str, str]]:
    data: Any = None
    for block in getattr(resp, "content", []) or []:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            data = block.get("input") or {}
            if isinstance(data, str):
                data = json.loads(data)
            break
    if data is None:
        m = re.search(r"[\[{].*[\]}]", getattr(resp, "text", "") or "", re.S)
        if not m:
            raise ValueError("no verdicts in the model's reply")
        data = json.loads(m.group(0))
    if isinstance(data, dict):
        data = next((data[k] for k in ("ideas", "verdicts", "results", "items") if k in data), [])
    out: Dict[int, Dict[str, str]] = {}
    for i, x in enumerate(data if isinstance(data, list) else []):
        if not isinstance(x, dict):
            continue
        key = x.get("id", i)
        verdict = str(x.get("verdict") or "").lower()
        if str(key).strip().lstrip("-").isdigit() and verdict in VERDICTS:
            out[int(key)] = {"verdict": verdict, "story": str(x.get("story") or "").strip().upper()[:1],
                             "quote": str(x.get("quote") or "").strip()}
    return out


def _quote_offset(quote: str, content: str) -> Optional[int]:
    """Where the quote starts in the story, for the reader's highlight; None
    when it can't be placed exactly (it is still verified to be there)."""
    i = content.find(quote)
    if i >= 0:
        return i
    head = normalize_for_quote(quote)[:40]
    for m in re.finditer(re.escape(quote.split()[0]), content):
        if normalize_for_quote(content[m.start(): m.start() + 200]).startswith(head):
            return m.start()
    return None


def check_story_ideas(entries: dict, source_index: Dict[str, Any], embed_client: Any,
                      provider: Any) -> Dict[str, Any]:
    """Mark each story idea the coverage has already done, in place: the
    idea's entries get ``idea_id``, and the first entry of a covered idea
    gets ``idea_check``. Returns a record for the build manifest, which also
    lists the partial verdicts. Never raises."""
    info: Dict[str, Any] = {"model": getattr(provider, "label_model", ""), "ideas": 0,
                            "covered": 0, "partial": 0, "open": 0, "unverified": 0,
                            "results": [], "errors": []}
    try:
        ideas = ideas_in(entries)
        info["ideas"] = len(ideas)
        if not ideas or provider is None or embed_client is None or not len(source_index.get("global_passages") or []):
            if ideas and (provider is None or embed_client is None):
                info["errors"].append("skipped: no model or embedding client")
            return info
        texts = [" ".join(_plain(e["content"]) for e in idea) for idea in ideas]
        vecs = np.asarray(embed_client.embed(texts), dtype=float)
        vecs /= np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12)
        sims = vecs @ np.asarray(source_index["embeddings"]).T
        cands = [_candidates(idea, sims[n], source_index) for n, idea in enumerate(ideas)]
    except Exception as ex:
        info["errors"].append(f"{type(ex).__name__}: {ex}"[:300])
        return info

    for n, idea in enumerate(ideas):
        for e in idea:
            e["idea_id"] = n

    for start in range(0, len(ideas), BATCH):
        ids = list(range(start, min(start + BATCH, len(ideas))))
        blocks = []
        for n in ids:
            stories = "\n".join(
                f"  Story {chr(65 + k)} ({c['article'].get('date') or 'undated'}): "
                f"{_plain(c['article'].get('title') or 'Untitled')}\n    {c['excerpt']}"
                for k, c in enumerate(cands[n]))
            blocks.append(f"IDEA {n}: {texts[n]}\n{stories}")
        try:
            resp = provider.create(
                model=provider.label_model, system="",
                messages=[{"role": "user", "content": _PROMPT.format(blocks="\n\n".join(blocks))}],
                tools=[_TOOL], tool_choice={"type": "tool", "name": "judge_ideas"},
                max_tokens=min(4096, 300 + 160 * len(ids)),
            )
            verdicts = _parse(resp)
        except Exception as ex:
            info["errors"].append(f"{type(ex).__name__}: {ex}"[:300])
            continue
        for n in ids:
            v = verdicts.get(n)
            if not v:
                info["errors"].append(f"idea {n} came back without a verdict")
                continue
            result: Dict[str, Any] = {"idea_id": n, "idea": texts[n][:240], "verdict": v["verdict"]}
            if v["verdict"] != "open":
                k = ord(v["story"]) - 65 if v["story"] else -1
                cand = cands[n][k] if 0 <= k < len(cands[n]) else None
                quote = v["quote"]
                found = (cand is not None and len(quote) >= MIN_QUOTE_CHARS
                         and locate_quote(quote, cand["article"].get("content") or "")[0] is not None)
                if not found:
                    # The model's word alone is not enough to tell a reporter "we ran that".
                    info["unverified"] += 1
                    result.update(verdict="open", dropped=v["verdict"],
                                  why="no story named" if cand is None else "its quote is not in that story")
                else:
                    art = cand["article"]
                    result.update(article_id=art["article_id"], article_title=art.get("title", ""),
                                  article_date=art.get("date", ""), quote=quote,
                                  similarity=round(cand["similarity"], 4))
                    offset = _quote_offset(quote, art.get("content") or "")
                    if offset is not None:
                        result["quote_offset"] = offset
            info[result["verdict"]] += 1
            info["results"].append(result)
            if result["verdict"] == "covered":
                ideas[n][0]["idea_check"] = {k: result[k] for k in
                                             ("verdict", "article_id", "article_title", "article_date",
                                              "quote", "quote_offset") if k in result}
    return info
