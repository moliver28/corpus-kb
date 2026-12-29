"""Tests for the three W2 capture levers on the textbook strategy.

- Bold-term shape filter: junk bold spans (article-initial, digit,
  letter-dot) never join the plan term list.
- Glossary-run harvest: a run of three or more consecutive short
  glossary lines counts as a term run; each line becomes a term even
  without a longer line under it.
- Dual-form emission: a term's morphological counterpart joins the
  term list only when it appears word-bounded in the book text.
"""

from __future__ import annotations

from corpus_kb.ingestion.strategies.textbook_gazetteer import dual_form_terms, harvest_terms
from corpus_kb.ingestion.strategies.textbook_planned import PageItem, plan_bold_terms


def _item(page: int, bold: tuple[str, ...]) -> PageItem:
    return PageItem(page=page, label="text", text="", bold_terms=bold)


def test_bold_shape_filter_drops_junk_spans():
    terms = plan_bold_terms(
        [
            _item(1, ("cell theory",)),
            _item(2, ("a caterpillar",)),
            _item(3, ("The Cell Cycle",)),
            _item(4, ("an electron orbital",)),
        ]
    )
    assert terms == ("cell theory",)


def test_bold_shape_filter_keeps_real_terms():
    terms = plan_bold_terms([_item(1, ("ATP synthase", "e. coli"))])
    assert terms == ("ATP synthase", "e. coli")


def test_glossary_run_harvest_captures_descending_lines():
    block = "alveolus\nalveoli\namylase\nThe breakdown of starch.\n"
    assert "alveolus" in harvest_terms([block])
    assert "alveoli" in harvest_terms([block])
    assert "amylase" in harvest_terms([block])


def test_glossary_run_requires_three_lines():
    block = "quantum leap\nCold fusion.\nmore prose here follows\n"
    assert "quantum leap" not in harvest_terms([block])


def test_glossary_run_lines_alone_still_harvest():
    block = "osmosis\ndiffusion\nfacilitated transport\n"
    terms = harvest_terms([block])
    assert {"osmosis", "diffusion", "facilitated transport"} <= set(terms)


def test_dual_form_plural_candidate_when_present():
    text = "Proteins are chains of amino acids linked by peptide bonds."
    assert dual_form_terms(["amino acid"], text) == ["amino acids"]


def test_dual_form_singular_candidate_when_present():
    text = "An amino acid has an amino group and a carboxyl group."
    assert dual_form_terms(["amino acids"], text) == ["amino acid"]


def test_dual_form_requires_word_bounded_presence():
    text = "Only the acids react here."
    assert dual_form_terms(["acids"], text) == []


def test_dual_form_no_counterpart_no_emission():
    text = "Photosynthesis converts light energy."
    assert dual_form_terms(["photosynthesis"], text) == []


def test_dual_form_deterministic_sorted():
    text = "The enzymes called lipases and the lipid layer."
    assert dual_form_terms(["lipase", "lipids"], text) == ["lipases", "lipid"]
