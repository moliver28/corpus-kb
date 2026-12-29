"""The key-term gazetteer: harvest, match, and find textbook terms.

``harvest_terms`` pulls terms from Key Terms blocks: a short line over a
longer line, or an inline definition. ``term_matcher`` builds one
longest-first pattern; ``find_terms`` lists the canonical terms a text
mentions, in first-match order.
"""

from __future__ import annotations

from corpus_kb.ingestion.strategies.textbook_gazetteer import (
    MAX_TERMS,
    cover_blocks,
    find_terms,
    harvest_terms,
    term_matcher,
)


def test_harvest_terms_line_then_definition_and_inline() -> None:
    text = (
        "osmosis\nthe transport of water through a membrane\n"
        "Active Transport\nthe movement of molecules\n"
        "Homeostasis is balance."
    )
    assert harvest_terms([text]) == ["active transport", "homeostasis", "osmosis"]


def test_harvest_terms_drops_stop_lines_and_punctuated_lines() -> None:
    text = "Key Terms\nchapter\nosmosis.\nthe movement of water\nfigure\nsummary\n"
    assert harvest_terms([text]) == []


def test_harvest_terms_needs_a_longer_following_line() -> None:
    tail = "osmosis"
    short_next = "water\nsea"
    assert harvest_terms([tail]) == []
    assert harvest_terms([short_next]) == []


def test_harvest_terms_caps_line_length_and_word_count() -> None:
    one_char = "a\nlonger line follows here"
    seven_words = "one two three four five six seven\na longer line follows here"
    sixty_one = "x" * 61 + "\n" + "y" * 62
    assert harvest_terms([one_char, seven_words, sixty_one]) == []


def test_harvest_terms_dedupes_and_sorts_across_texts() -> None:
    first = "Osmosis\nthe transport of water"
    second = "osmosis\nthe transport of water\nDiffusion\nthe spread of particles"
    assert harvest_terms([first, second]) == ["diffusion", "osmosis"]


def test_harvest_terms_caps_at_max_terms() -> None:
    text = "\n".join(f"term {number:05d}\na longer line follows here" for number in range(2100))
    assert len(harvest_terms([text])) == MAX_TERMS


def test_find_terms_longest_first_and_case_insensitive() -> None:
    pattern = term_matcher(["transport", "active transport"])
    assert find_terms(pattern, "Active transport differs from passive transport.") == [
        "active transport",
        "transport",
    ]


def test_find_terms_respects_word_boundaries_and_order() -> None:
    pattern = term_matcher(["transport", "active transport"])
    assert find_terms(pattern, "transitional transport") == ["transport"]
    repeated = term_matcher(["osmosis"])
    assert find_terms(repeated, "Osmosis, then osmosis again.") == ["osmosis"]


def test_matcher_with_no_terms_never_matches() -> None:
    pattern = term_matcher([])
    assert find_terms(pattern, "any text at all") == []


def test_cover_blocks_greedy_max_coverage_first() -> None:
    blocks = ["alpha beta gamma delta", "alpha beta", "gamma delta epsilon"]
    terms = ["alpha", "beta", "gamma", "delta", "epsilon"]
    assert cover_blocks(blocks, terms) == frozenset({0, 2})


def test_cover_blocks_breaks_a_tie_toward_the_lower_index() -> None:
    assert cover_blocks(["alpha beta", "alpha beta"], ["alpha", "beta"]) == frozenset({0})


def test_cover_blocks_empty_without_terms_or_matches() -> None:
    assert cover_blocks(["alpha", "beta"], []) == frozenset()
    assert cover_blocks(["alpha", "beta"], ["zeta"]) == frozenset()


def test_cover_blocks_respects_word_boundaries() -> None:
    assert cover_blocks(["alphabet gamma"], ["alpha", "gamma"]) == frozenset({0})
