"""Which books were built from the same stories.

A reporter often builds several books from one set of stories: a different
model, a different length, with and without web research. The library shows
those as one stack. This module decides what "the same stories" means.

Each story gets a short key from its title and text. A book's key set is
compared with the set each existing group was founded on; the book joins the
closest group if they share at least MIN_OVERLAP of their stories, and
starts a new group otherwise. The group id is then stored on the book and
not recomputed, so "Add stories" does not move a book out of its group.

Limit: PDFs and web pages pass through a model when they are ingested, so
two uploads of the same file can differ in text and miss each other.
"""

from __future__ import annotations

import hashlib
import re
from typing import Dict, Iterable, List, Optional

# Jaccard overlap of two key sets at which two books count as built from the
# same stories. Below 1.0 so a rebuild with a story added or dropped still
# stacks; high enough that two beats sharing a few stories do not.
MIN_OVERLAP = 0.8


def story_key(story: dict) -> str:
    """A key for one story: the same for the same title and text, whatever
    the whitespace or letter case."""
    text = f"{story.get('title') or ''}\n{story.get('content') or story.get('text') or ''}"
    text = re.sub(r"\s+", " ", text).strip().lower()
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def fingerprint(stories: Iterable[dict]) -> List[str]:
    """The sorted, de-duplicated keys of a book's stories."""
    return sorted({story_key(s) for s in stories if isinstance(s, dict)})


def overlap(a: Iterable[str], b: Iterable[str]) -> float:
    a, b = set(a), set(b)
    return len(a & b) / len(a | b) if a and b else 0.0


def closest_group(keys: Iterable[str], groups: Dict[str, List[str]]) -> Optional[str]:
    """The id of the group whose founding stories best match ``keys``, if
    any reaches MIN_OVERLAP. Ties go to the id that sorts first, so the
    answer does not depend on dictionary order."""
    best, best_score = None, 0.0
    for gid in sorted(groups):
        score = overlap(keys, groups[gid])
        if score >= MIN_OVERLAP and score > best_score:
            best, best_score = gid, score
    return best
