"""Tests for regex entity extraction from plain text.

The text branch emits multi-word capitalized phrases plus the fixed
concept keywords. Sentence-initial single words are not entities.
"""

from __future__ import annotations

from corpus_kb.extraction.regex_entities import extract_entities


def _names(text: str) -> list[str]:
    return [e.name for e in extract_entities(text, source_type="text")]


class TestTextPhraseExtraction:
    """The multi-word capitalized-phrase rule (text branch only)."""

    def test_sentence_initial_single_word_is_not_emitted(self) -> None:
        text = "The cache stores data. Bay is calm. Main fails often."
        assert _names(text) == []

    def test_multi_word_phrase_is_emitted(self) -> None:
        text = "Cell Biology is the study of life and its processes."
        assert _names(text) == ["Cell Biology"]

    def test_phrase_metadata_marks_the_pattern(self) -> None:
        entities = extract_entities("Cell Biology is the study of life.", source_type="text")
        assert entities[0].metadata == {"pattern": "CapitalizedPhrase"}
        assert entities[0].entity_type == "CONCEPT"
        assert entities[0].source_type == "text"

    def test_greedy_run_includes_leading_capitalized_word(self) -> None:
        text = "The Introduction to Cell Biology chapter defines the cell."
        assert _names(text) == ["The Introduction", "Cell Biology"]

    def test_three_word_phrase_is_emitted(self) -> None:
        text = "United States of America covers many climates."
        assert _names(text) == ["United States"]

    def test_repeated_phrase_deduplicates(self) -> None:
        text = "Cell Biology matters. Cell Biology is broad."
        assert _names(text).count("Cell Biology") == 1

    def test_extraction_is_deterministic(self) -> None:
        text = "Cell Biology matters. The cell is small. open System design."
        assert _names(text) == _names(text)

    def test_lowercase_preceding_word_keeps_phrase_start(self) -> None:
        text = "We study Cell Biology in this course."
        assert _names(text) == ["Cell Biology"]


class TestTextKeywordExtraction:
    """The fixed concept keywords stay bounded and case-insensitive."""

    def test_keywords_are_still_extracted(self) -> None:
        text = "The design uses one algorithm and a caching protocol."
        names = _names(text)
        assert "Design" in names
        assert "Algorithm" in names
        assert "Protocol" in names

    def test_keywords_and_phrases_combine(self) -> None:
        text = "Cell Biology defines the role of each organelle in detail."
        names = _names(text)
        assert "Cell Biology" in names
        assert "Definition" not in names  # 'defines' is not the keyword

    def test_keyword_matched_anywhere_in_word_context(self) -> None:
        text = "Each pattern repeats. One architecture wins."
        names = _names(text)
        assert "Pattern" in names
        assert "Architecture" in names


class TestOtherBranchesUnchanged:
    """Markdown and code branches keep single-token CamelCase."""

    def test_markdown_keeps_camelcase(self) -> None:
        text = "The UserService handles login."
        entities = extract_entities(text, source_type="markdown")
        names = {e.name for e in entities}
        assert "UserService" in names

    def test_code_keeps_camelcase(self) -> None:
        text = "class UserService:\n    def load_user(self):\n        return True"
        entities = extract_entities(text, source_type="code")
        names = {e.name for e in entities}
        assert "UserService" in names

    def test_text_branch_never_emits_camelcase_single_token(self) -> None:
        text = "The UserService handles login."
        assert _names(text) == []
