"""The reporter's own instructions for a book, and how each step is told
about them.

A reporter can say what the uploaded material is ("these are audit
reports, not stories") or what the book should be ("an evaluation of gaps
in this reporter's coverage"). The text is kept on the book's record, so an
update months later follows it too.

It goes into prompts as quoted material with a fixed frame around it. The
frame says what the instructions may change (focus, emphasis, structure,
the kind of document) and what they may not (facts come from the stories,
web facts are quoted and checked, an update keeps the existing text). The
app's own checks enforce those limits whatever the text says.
"""

from __future__ import annotations

import re

# Long enough for a few paragraphs of direction; short enough that it can't
# crowd the stories out of a prompt.
MAX_CHARS = 2000

_TAG = "reporter_instructions"


class InstructionsTooLong(ValueError):
    """Raised by `clean` when the text is over MAX_CHARS."""


def clean(text: object) -> str:
    """The instructions as they will be stored and sent: trimmed, with
    control characters removed and runs of blank lines collapsed. Raises
    InstructionsTooLong rather than cutting a reporter's text short."""
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[^\S\n]+", " ", "".join(c for c in s if c == "\n" or c == "\t" or ord(c) >= 32))
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    # The text is quoted inside this tag; it must not be able to close it.
    s = re.sub(rf"</?\s*{_TAG}\s*>", "", s, flags=re.I)
    if len(s) > MAX_CHARS:
        raise InstructionsTooLong(
            f"Custom instructions can be at most {MAX_CHARS:,} characters; these are {len(s):,}.")
    return s


def _quoted(text: str) -> str:
    return f"<{_TAG}>\n{text}\n</{_TAG}>"


def _outside_material(web_research: bool) -> str:
    """What the writing agent is told about requests it cannot carry out
    itself. It has no web access, and left alone it writes a note saying so,
    which is wrong once the research step has added web facts."""
    if web_research:
        return ("You read only the source material and cannot search the web. A separate "
                "step runs after you: it searches the web and adds checked, attributed facts "
                "to your draft. If the instructions ask for outside or recent coverage, or "
                "anything else not in the source material, that part is for the later step. "
                "Do not attempt it, and do not say in the document that you could not search "
                "or that outside material is missing.")
    return ("You read only the source material and cannot search the web, and no later step "
            "will. If the instructions ask for outside or recent coverage, leave that part "
            "undone. Do not write about what you could or could not do; at most, say once in "
            "a plain sentence that the document draws only on the material supplied.")


def for_writing(text: str, revising: bool = False, web_research: bool = True) -> str:
    """A section for the writing agent's system prompt; "" with no instructions.
    ``web_research`` says whether the research step will run on this draft."""
    if not text:
        return ""
    if revising:
        scope = ("They were given when this book was first written and still apply. Let them "
                 "guide what you add from the new stories and how you word it. They do not "
                 "license changing or removing anything already in the book.")
    else:
        scope = ("Follow them while you explore and while you write. Where they conflict with "
                 "the structure, length or style described above, they take precedence: they "
                 "may change what the document is, which sections it has, and what it "
                 "emphasizes. They may also tell you what the source material is, if it is "
                 "not news stories.")
    return ("## Reporter's instructions\n\n"
            "The reporter gave these instructions for this beat book. " + scope + " "
            "They do not change where facts come from: every fact still comes from the "
            "source material, and the output is still one Markdown document. "
            + _outside_material(web_research) + "\n\n" + _quoted(text))


def for_trimming(text: str) -> str:
    """A paragraph for the trimming prompt; "" with no instructions."""
    if not text:
        return ""
    return ("The reporter gave these instructions when the book was written. Units that serve "
            "them are the last to remove, and the section budget is a guide only where it "
            "conflicts with them.\n\n" + _quoted(text) + "\n\n")


def for_research(text: str) -> str:
    """A section for the research agent's system prompt; "" with no instructions."""
    if not text:
        return ""
    return ("\n\n# Reporter's instructions for this book\n\n"
            "The reporter gave these instructions when the book was written. Let them guide "
            "which gaps are worth researching and which sources fit. The book's writer could "
            "not search the web, so any request in them for outside or recent coverage is "
            "addressed to you. They do not change how "
            "facts are submitted or checked, and a fact must still belong in a section the "
            "book has.\n\n" + _quoted(text))
