"""One set of rules for which periods end a sentence, used by every splitter."""

from beatbook.citations import citation_matcher as cm
from beatbook.citations import claim_evidence as ce
from beatbook.citations.sentences import MASK, mask_dots, unmask
from beatbook.research import research_facts as rf


def test_masking_keeps_length_and_round_trips():
    text = "Gov. J.B. Pritzker met Nathan J. Anderson at 9 a.m. on Dec. 12 about Bill No. 7 and $3.5 million."
    masked = mask_dots(text)
    assert len(masked) == len(text) and unmask(masked) == text
    assert masked.count(".") == 1 and masked.endswith(".")       # only the last period ends a sentence
    assert MASK not in mask_dots("The agency chose Plan B. The council said no. The vote was in Dec. It failed.")


def test_legal_citations_and_glued_initials_stay_whole():
    assert mask_dots("Public L. No. 96-368 and 388 F.3d 701.").count(".") == 1


def _story_sentences(text):
    return [m.group(0).strip() for m in ce._sentences(text)]


def test_story_sentences_keep_decimals_and_names_with_initials():
    # A decimal used to end a sentence: "$63." and "1 billion plan passed."
    assert _story_sentences("The $63.1 billion plan passed. Nathan J. Anderson wrote it. He chose Plan B. The council objected.") == [
        "The $63.1 billion plan passed.", "Nathan J. Anderson wrote it.", "He chose Plan B.", "The council objected."]


def test_story_sentence_offsets_point_into_the_original_text():
    text = "Sen. William C. Smith Jr. chairs the panel. It met at 10 a.m. Monday."
    spans = ce._sentences(text)
    assert [text[m.start():m.end()].strip() for m in spans] == [
        "Sen. William C. Smith Jr. chairs the panel.", "It met at 10 a.m. Monday."]


def test_a_name_after_an_initial_is_still_a_name():
    assert "fader" in ce.names_in("Chief Justice Matthew J. Fader backs ending contested elections.")
    assert "braun" in ce.names_in("SB 27 passed the Senate Feb. 26 and was signed by Gov. Braun.")


def test_a_quote_is_not_cut_after_a_title():
    page = ("The vote was 50-49 in favor of Blanche. Some other sentence sits in between here. All Democrats, as well "
            "as Republican Sens. Susan Collins and Lisa Murkowski, voted against him.")
    parts, why = rf.locate_quote("The vote was 50-49 in favor of Blanche. All Democrats, as well as Republican Sens. "
                                 "Susan Collins and Lisa Murkowski, voted against him.", page)
    assert why == "" and parts == [
        "The vote was 50-49 in favor of Blanche",
        "All Democrats, as well as Republican Sens. Susan Collins and Lisa Murkowski, voted against him"]


def test_the_claim_splitter_uses_the_same_rules():
    assert cm.split_into_sentences("The $63.1 billion plan passed on Dec. 12. Nathan J. Anderson wrote it.") == [
        "The $63.1 billion plan passed on Dec. 12.", "Nathan J. Anderson wrote it."]
