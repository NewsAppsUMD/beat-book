"""Ingest: a long single document keeps its whole text, and one unreadable
file doesn't end the upload for the rest."""

from beatbook.corpus import ingest
from beatbook.providers.chat_provider import ChatProviderError, ChatResponse


def _tool(name, inp):
    return ChatResponse(content=[{"type": "tool_use", "id": "t", "name": name, "input": inp}], stop_reason="tool_use")


class Model:
    """Stands in for the chat model: answers the sorting call with `kind`,
    and registers whatever `stories` says for each window it is shown."""
    normalize_model = "stand-in"

    def __init__(self, kind="single", stories=None, fail_sorting=False):
        self.kind, self.stories, self.fail_sorting = kind, stories, fail_sorting
        self.calls = []

    def create(self, *, tools, messages, **kw):
        name = tools[0]["name"]
        text = messages[0]["content"]
        self.calls.append((name, text))
        if name == "classify_document":
            if self.fail_sorting:
                raise ChatProviderError("model unavailable")
            return _tool(name, {"kind": self.kind})
        return _tool(name, {"is_news_content": True, "stories": self.stories(text)})


def _report(n_chars):
    """A report longer than one window, with a distinct last sentence."""
    para = "The department has not carried out the recommendation, officials told us in interviews. "
    body = "GAO-26-1 Nuclear Waste Cleanup. What GAO Found. " + para * (n_chars // len(para))
    return body + "Appendix IV lists the staff who made key contributions to this report."


def _one_entry(text):
    # The model sees only a window, so its end marker is inside that window.
    return [{"title": "Nuclear Waste Cleanup", "content_type": "report", "date": "2026-07-29",
             "body_starts_with": "GAO-26-1 Nuclear Waste Cleanup.", "body_ends_with": "officials told us in interviews."}]


def test_a_long_single_document_keeps_its_whole_text():
    text = _report(260_000)
    model = Model("single", _one_entry)
    stories, ok, _ = ingest.normalize(text, "gao.pdf", model)
    assert ok and len(stories) == 1
    assert stories[0].title == "Nuclear Waste Cleanup" and stories[0].date == "2026-07-29"
    assert stories[0].content == text.strip()                      # used to stop near 100,000 characters
    assert stories[0].content.endswith("key contributions to this report.")
    # One short sorting call, then one call on the opening: not one per window.
    assert [name for name, _ in model.calls] == ["classify_document", "register_stories"]
    assert len(model.calls[0][1]) < 25_000
    assert "one long document of" in model.calls[1][1]


def test_the_opening_registered_in_pieces_is_still_one_document():
    text = _report(150_000)

    def pieces(_text):
        return [{"title": "Highlights", "body_starts_with": "GAO-26-1 Nuclear", "body_ends_with": "What GAO Found."},
                {"title": "Nuclear Waste Cleanup", "body_starts_with": "The department has not",
                 "body_ends_with": "officials told us in interviews."}]
    stories, _, _ = ingest.normalize(text, "gao.pdf", Model("single", pieces))
    assert [s.title for s in stories] == ["Nuclear Waste Cleanup"] and stories[0].content == text.strip()


def test_a_long_collection_is_still_read_in_windows():
    text = _report(150_000)
    model = Model("collection", _one_entry)
    stories, _, _ = ingest.normalize(text, "clips.txt", model)
    assert [name for name, _ in model.calls].count("register_stories") == len(ingest._make_chunks(text)) == 2
    assert len(stories[0].content) < len(text)


def test_a_failed_sorting_call_falls_back_to_windows():
    text = _report(150_000)
    model = Model(stories=_one_entry, fail_sorting=True)
    stories, ok, _ = ingest.normalize(text, "gao.pdf", model)
    assert ok and stories and [name for name, _ in model.calls].count("register_stories") == 2


def test_a_short_document_is_not_sorted_first():
    model = Model("single", _one_entry)
    ingest.normalize(_report(20_000), "gao.pdf", model)
    assert [name for name, _ in model.calls] == ["register_stories"]


def test_an_unreadable_file_is_excluded_not_raised(monkeypatch):
    def broken(_filename, _raw):
        raise RuntimeError("cannot open broken document")
    monkeypatch.setattr(ingest, "extract_text", broken)
    source = ingest.ingest_file("damaged.pdf", b"%PDF-", "", provider=Model())
    assert source.excluded and not source.stories
    assert "could not be read" in source.skip_reason and "RuntimeError" in source.extract_error
