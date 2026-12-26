"""
book_loader.py
--------------
Rebuild a finished book's corpus from the files on disk.

``app.sessions`` holds a ``PipelineResult`` only in memory, for the 16 most
recent uploads, and loses it on restart. An update to an existing book needs
the same object, so it is rebuilt from what a build leaves behind:

- ``<stem>_sources.json``: the full text and metadata of every story, in
  ``story-N`` order (written by ``citation_matcher.build_sources_file``).
- ``<stem>.manifest.json`` -> ``corpus``: which stories belong to which broad
  and specific topic, by index (written by ``build_record.corpus_record``).

Books made before the manifest recorded topics get a single topic holding every
story. A book with no sources file cannot be updated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from beatbook.corpus.pipeline import PipelineResult

OUTPUT_DIR = Path("output")

# The one topic a book gets when its manifest has no topic assignments.
LEGACY_TOPIC = "All stories"
# Where stories the manifest assigns to no topic are collected.
UNASSIGNED_TOPIC = "Other stories"

# The story keys the pipeline, agent and citation matcher read. Empty values
# are left out, as ingest.Story.to_pipeline_dict does.
_STORY_KEYS = ("title", "content", "date", "author", "organization",
               "language", "link", "content_type", "metadata")


class CorpusError(Exception):
    """The book's corpus can't be rebuilt from disk."""


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def story_from_source(entry: dict) -> dict:
    """A sources-file entry back into the story dict the pipeline uses."""
    story = {"title": entry.get("title", ""), "content": entry.get("content", "")}
    for key in _STORY_KEYS:
        if key in story:
            continue
        value = entry.get(key)
        if value:
            story[key] = value
    return story


def _clean_topics(raw, n: int) -> Dict[str, List[int]]:
    """Keep a manifest's topic map to valid, de-duplicated story indices."""
    out: Dict[str, List[int]] = {}
    if not isinstance(raw, dict):
        return out
    for label, indices in raw.items():
        if not isinstance(indices, list):
            continue
        keep = [i for i in dict.fromkeys(indices)
                if isinstance(i, int) and not isinstance(i, bool) and 0 <= i < n]
        if keep:
            out[str(label)] = keep
    return out


def _story_topics(broad: Dict[str, List[int]], n: int) -> List[List[str]]:
    story_topics: List[List[str]] = [[] for _ in range(n)]
    for label, indices in broad.items():
        for i in indices:
            story_topics[i].append(label)
    return story_topics


def load_corpus(book: dict, output_dir: Optional[Path] = None) -> Tuple[PipelineResult, Optional[str]]:
    """The book's stories and topics as a ``PipelineResult``, plus the name of
    the embedding model its citations were built with (None if unrecorded).

    Raises ``CorpusError`` when the sources file is missing or unusable."""
    out = Path(output_dir) if output_dir is not None else OUTPUT_DIR
    stem = book.get("stem") or ""
    sources = _read_json(out / f"{stem}_sources.json")
    if not isinstance(sources, list) or not sources:
        raise CorpusError(f"{stem}_sources.json is missing or empty; this book's stories can't be reloaded.")

    for i, entry in enumerate(sources):
        if not isinstance(entry, dict):
            raise CorpusError(f"{stem}_sources.json entry {i} is not a story.")
        # Citations name stories by position. A book whose ids don't match
        # position would cite the wrong story once stories are added.
        if entry.get("article_id", f"story-{i}") != f"story-{i}":
            raise CorpusError(f"{stem}_sources.json entry {i} has id {entry.get('article_id')!r}, not 'story-{i}'.")
    stories = [story_from_source(e) for e in sources]
    n = len(stories)

    manifest = _read_json(out / f"{stem}.manifest.json")
    manifest = manifest if isinstance(manifest, dict) else {}
    corpus = manifest.get("corpus") if isinstance(manifest.get("corpus"), dict) else {}
    broad = _clean_topics(corpus.get("broad_topics"), n)
    specific = _clean_topics(corpus.get("specific_topics"), n)

    if not broad:
        everything = list(range(n))
        broad = {LEGACY_TOPIC: everything}
        specific = {LEGACY_TOPIC: list(everything)}
    else:
        covered = {i for ix in broad.values() for i in ix}
        loose = [i for i in range(n) if i not in covered]
        if loose:
            broad[UNASSIGNED_TOPIC] = loose
        if not specific:
            specific = {label: list(ix) for label, ix in broad.items()}

    embed_model = ((manifest.get("providers") or {}).get("embeddings") or {}).get("model") or None
    result = PipelineResult(
        stories=stories,
        topics=broad,
        story_topics=_story_topics(broad, n),
        broad_topics=broad,
        specific_topics=specific,
    )
    return result, embed_model
