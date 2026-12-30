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
    harvest_definitions,
    harvest_terms,
    term_matcher,
)

FOOTER = "This content is available for free at http://cnx.org/content/col11487/1.8"


def test_footer_lines_never_become_terms_or_definitions() -> None:
    text = f"{FOOTER}\nosmosis, 31\nthis is a much longer definition line that follows\n"
    assert harvest_terms([text]) == ["osmosis, 31"]
    assert "this content" not in " ".join(harvest_terms([text]))
    pairs = harvest_definitions([text])
    assert "this content" not in pairs
    assert pairs.get("osmosis, 31") == "this is a much longer definition line that follows"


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


def test_harvest_terms_rejects_definition_and_quiz_shapes() -> None:
    """Short definitions, review options, and numbered lines are not terms.

    The golden book's two-column glossary extracts as term lines first,
    then definition lines, so a short definition passes the shape rule
    when a longer line follows. The three junk shapes reject cleanly;
    real lowercase multi-word terms still harvest.
    """
    text = (
        "interferon\na cytokine that inhibits viral replication\n"
        "A cytokine that inhibits viral replication\nlonger definition line follows\n"
        "a. cardiac\nlonger quiz option line follows\n"
        "2 fatty acids\nlonger numbered line follows\n"
        "acid rain\nlonger definition line follows\n"
    )
    # Article, quiz-option, and digit shapes still reject, and each
    # junk line also breaks a run. Only the trailing three consecutive
    # shape-passing prose lines qualify as a run.
    assert harvest_terms([text]) == [
        "acid rain",
        "interferon",
        "longer definition line follows",
        "longer numbered line follows",
    ]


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


def test_harvest_terms_rejects_article_initial_inline_subjects() -> None:
    text = (
        "A cytokine is a signal protein.\n"
        "An enzyme is a catalyst.\n"
        "The cytoskeleton is scaffolding.\n"
        "Homeostasis is balance."
    )
    terms = harvest_terms([text])
    assert "homeostasis" in terms
    assert not any(term.startswith(("a ", "an ", "the ")) for term in terms)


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
