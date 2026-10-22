"""
update.py
---------
Adding new stories to an existing book's corpus.

``merge_new_stories`` drops stories the book already has and appends the rest,
never renumbering an existing story: citations name stories by position
(``story-N``), so the first N ids must keep meaning what they meant.

``assign_topics`` files each new story under the existing topic it is closest
to, by embedding similarity, or under ``NEW_MATERIAL_TOPIC`` when it is not
close to any. It makes no model call and relabels nothing, so the topic names
a reporter chose when building the book still mean what they did. It returns
two views of the corpus: the merged one to save, and a scoped one that shows
the writing agent only the new stories.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import numpy as np

from ingest import dedup_key_for
from pipeline import PipelineResult, _load_or_embed, _story_to_text

# Where a new story goes when no existing topic is close enough.
NEW_MATERIAL_TOPIC = "New material"
# Cosine similarity a new story needs to a topic's centroid to join it.
# Related news stories score roughly 0.3 to 0.6 with OpenAI embeddings and
# unrelated ones below 0.2. A wrong placement only changes which topic the
# writing agent reads the story under, so the cutoff is set low.
NEW_TOPIC_THRESHOLD = 0.35


# ── Merging ──────────────────────────────────────────────────────────────────

def link_key(link: str) -> str:
    """A link normalized for comparison: no fragment, tracking parameters or
    trailing slash, and the scheme and host in lower case."""
    link = (link or "").strip()
    if not link:
        return ""
    parts = urlsplit(link)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                       if not k.lower().startswith("utm_")])
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


@dataclass
class MergeResult:
    stories: List[dict]                     # existing stories, then the new ones kept
    new_indices: List[int]                  # where the kept stories sit in `stories`
    duplicates: List[dict] = field(default_factory=list)   # {"title", "reason"} for each one dropped


def merge_new_stories(existing: Sequence[dict], new: Sequence[dict]) -> MergeResult:
    """Append ``new`` to ``existing``, leaving out any story the book already
    has (same link, or same title and opening) or that repeats one earlier in
    ``new``. Existing indices never change."""
    stories = list(existing)
    links = {link_key(s.get("link", "")) for s in stories} - {""}
    keys = {dedup_key_for(s.get("title", ""), s.get("content", "")) for s in stories}
    new_indices: List[int] = []
    duplicates: List[dict] = []
    for story in new:
        link = link_key(story.get("link", ""))
        key = dedup_key_for(story.get("title", ""), story.get("content", ""))
        if link and link in links:
            reason = "the book already has a story with this link"
        elif key in keys:
            reason = "the book already has a story with this title and opening"
        else:
            reason = ""
        if reason:
            duplicates.append({"title": story.get("title", ""), "reason": reason})
            continue
        if link:
            links.add(link)
        keys.add(key)
        new_indices.append(len(stories))
        stories.append(story)
    return MergeResult(stories=stories, new_indices=new_indices, duplicates=duplicates)


# ── Topics ───────────────────────────────────────────────────────────────────

@dataclass
class Assignment:
    merged: PipelineResult                  # every story, new ones filed under their topics
    scoped: PipelineResult                  # what the writing agent sees: only the new stories
    assigned: Dict[int, str] = field(default_factory=dict)       # new story index -> broad topic
    similarity: Dict[int, float] = field(default_factory=dict)   # new story index -> best similarity


def _unit(rows: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(rows, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return rows / norms


def _centroids(topics: Dict[str, List[int]], vectors: np.ndarray, skip: set) -> Dict[str, np.ndarray]:
    """The unit-length mean vector of each topic's existing stories."""
    out: Dict[str, np.ndarray] = {}
    for label, indices in topics.items():
        members = [i for i in indices if i not in skip]
        if members:
            out[label] = _unit(vectors[members].mean(axis=0, keepdims=True))[0]
    return out


def _nearest(vector: np.ndarray, centroids: Dict[str, np.ndarray]) -> tuple:
    best, best_sim = None, -1.0
    for label, centroid in centroids.items():
        sim = float(vector @ centroid)
        if sim > best_sim:
            best, best_sim = label, sim
    return best, best_sim


def assign_topics(
    result: PipelineResult,
    new_indices: Sequence[int],
    embed_client,
    candidate_topics: Optional[Sequence[str]] = None,
    threshold: float = NEW_TOPIC_THRESHOLD,
    on_progress=None,
) -> Assignment:
    """File the stories at ``new_indices`` (already appended to ``result``)
    under existing topics.

    ``candidate_topics`` limits the broad topics a story may join, to the ones
    the book was built from: a reporter who left a topic out of the book does
    not want new stories added to it. Without it every topic is a candidate.
    A story that is close to none of them goes to ``NEW_MATERIAL_TOPIC``."""
    new_set = set(new_indices)
    vectors = _unit(_load_or_embed(embed_client, [_story_to_text(s) for s in result.stories], on_progress))

    broad = {k: list(v) for k, v in result.broad_topics.items()}
    specific = {k: list(v) for k, v in result.specific_topics.items()}
    wanted = set(candidate_topics) if candidate_topics else set(broad)
    broad_centroids = _centroids({k: v for k, v in broad.items() if k in wanted}, vectors, new_set)
    specific_centroids = _centroids(specific, vectors, new_set)

    assigned: Dict[int, str] = {}
    similarity: Dict[int, float] = {}
    story_topics = [list(t) for t in result.story_topics]
    story_topics += [[] for _ in range(len(result.stories) - len(story_topics))]
    for i in sorted(new_set):
        label, sim = _nearest(vectors[i], broad_centroids)
        if label is None or sim < threshold:
            label = NEW_MATERIAL_TOPIC
        assigned[i] = label
        similarity[i] = round(sim, 4) if sim > -1.0 else 0.0
        broad.setdefault(label, []).append(i)
        story_topics[i] = [label]
        slabel, ssim = _nearest(vectors[i], specific_centroids)
        specific.setdefault(slabel if slabel is not None and ssim >= threshold else NEW_MATERIAL_TOPIC, []).append(i)

    merged = replace(result, topics=broad, broad_topics=broad, specific_topics=specific,
                     story_topics=story_topics, allowed_indices=None)

    touched = {label for label in assigned.values()}
    scoped_topics = {label: [i for i in broad[label] if i in new_set] for label in broad if label in touched}
    scoped = replace(
        merged,
        topics=scoped_topics,
        broad_topics=dict(scoped_topics),
        specific_topics={k: [i for i in v if i in new_set] for k, v in specific.items()
                         if any(i in new_set for i in v)},
        allowed_indices=frozenset(new_set),
    )
    return Assignment(merged=merged, scoped=scoped, assigned=assigned, similarity=similarity)
