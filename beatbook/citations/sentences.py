"""Which periods end a sentence.

Every place that cuts text into sentences uses `mask_dots` first, so a
title, an abbreviation or an initial in a name is read the same way
everywhere: "Gov. J.B. Pritzker", "Nathan J. Anderson", "Bill No. 7",
"$3.5 million", "Loper Bright v. Raimondo".
"""

from __future__ import annotations

import re

# Stands in for a period that does not end a sentence. One character, so
# offsets into the masked text are offsets into the original.
MASK = "\x00"

_TITLES = ("Mr Mrs Ms Dr Prof Sr Jr vs v etc Inc Ltd Co Corp St Ave Blvd Rd Vol Gen Sgt Lt Capt Col Rev "
           "Sens Reps Sen Rep Atty Dept Gov Ald Supt").split()
_ABBREV_RE = re.compile(
    r"\b(?:" + "|".join(_TITLES) + r")\.|\b(?:Ph\.D|M\.D|B\.A|B\.S|M\.A|M\.S|U\.S|U\.K|D\.C|a\.m|p\.m)\.",
    re.IGNORECASE)
# "No. 7" is an abbreviation; "The answer was no. The council…" is not. Matched
# with its case, and only before a number. The same goes for a month: "Dec. 12".
_BEFORE_NUMBER_RE = re.compile(r"\b(?:No|Jan|Feb|Mar|Apr|Aug|Sept|Sep|Oct|Nov|Dec)\.(?=\s*\d)")
# Initials run together: "J.B. Pritzker", "F.B.I.".
_INITIALS_RUN_RE = re.compile(r"\b(?:[A-Z]\.){2,}")
# One initial before a capitalized word: "Nathan J. Anderson", "J. Edgar Hoover".
# A sentence can also end in a single letter ("Plan B. The council objected"),
# so the word after it must not be one that usually opens a sentence.
# An abbreviation is not an opener: "Pub. L. No. 96-368".
_INITIAL_RE = re.compile(r"(?<![\w." + MASK + r"])([A-Z])\.(?=\s+([A-Z][\w'’-]*)(" + MASK + r"?))")
# A capital letter's period with no space after it: "388 F.3d", "U.S flags".
_GLUED_INITIAL_RE = re.compile(r"\b([A-Z])\.(?=\w)")
_SENTENCE_OPENERS = frozenset("""
    The A An He She It They We You I This That These Those There Here But And Or So Yet
    In On At By For From With Without When While After Before If As Since Under Over During
    Until Although Because Meanwhile However Still Also Then Now His Her Its Their Our My
    No Not Both Neither Either Each Some Many Most All Several Few What Who Why How Where
    Which Whether Once Instead Later Earlier Today Yesterday Tomorrow Last Next
""".split())
_DECIMAL_RE = re.compile(r"(?<=\d)\.(?=\d)")


def _mask(match: "re.Match") -> str:
    return match.group(0).replace(".", MASK)


def _mask_initial(match: "re.Match") -> str:
    opener = match.group(2) in _SENTENCE_OPENERS and not match.group(3)
    return match.group(0) if opener else match.group(1) + MASK


def mask_dots(text: str) -> str:
    """`text` with each period that doesn't end a sentence replaced by MASK.
    The result has the same length as `text`."""
    t = _ABBREV_RE.sub(_mask, text or "")
    t = _BEFORE_NUMBER_RE.sub(_mask, t)
    t = _INITIALS_RUN_RE.sub(_mask, t)
    t = _INITIAL_RE.sub(_mask_initial, t)
    t = _GLUED_INITIAL_RE.sub(_mask, t)
    return _DECIMAL_RE.sub(MASK, t)


def unmask(text: str) -> str:
    return text.replace(MASK, ".")
