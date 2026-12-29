"""Pins for the frozen Key-Terms harvest behind the saturation frame.

The frame's ``key_terms`` universe source once ran on the pipeline
gazetteer harvest. PR #831 evolved that harvest and the benchmark
universe moved silently (977 to 800). These pins hold the frame to the
frozen snapshot so pipeline evolution can never move it again.
"""

from __future__ import annotations

from pathlib import Path

import corpus_kb.eval.textbook_keyterms_freeze as freeze
import corpus_kb.eval.textbook_saturation_frame as frame_module
from corpus_kb.eval.textbook_keyterms_freeze import harvest_definitions, harvest_terms

_GLOSSARY_BLOCK = (
    "Homeostasis\n"
    "Homeostasis is the maintenance of a stable internal environment.\n"
    "\n"
    "Enzyme\n"
    "Proteins that speed up chemical reactions.\n"
)


def test_short_line_pair_and_inline_def_harvest():
    terms = harvest_terms([_GLOSSARY_BLOCK])
    assert terms == ["enzyme", "homeostasis"]


def test_definitions_first_pair_wins():
    defs = harvest_definitions([_GLOSSARY_BLOCK])
    assert defs["homeostasis"] == "Homeostasis is the maintenance of a stable internal environment."
    assert defs["enzyme"] == "Proteins that speed up chemical reactions."


def test_rejects_stop_headings_and_shape_failures():
    blocks = [
        "Key Terms\nThe chapter list of terms.\n",  # stop heading
        "Glossary\nAll terms of the book.\n",  # candidate heading
        "A\nToo short.\n",  # under _SHORT_MIN
        "One very long term line with far more than six words in total\nLonger.\n",  # > 6 words
        "Denaturation.\nA protein loses its shape.\n",  # end punctuation
        "a caterpillar\nThe young form of a butterfly or moth.\n",  # article-initial
        "123\nDigits make poor glossary terms.\n",  # digit-initial
        "x. Mitochondrion\nThe powerhouse of the cell.\n",  # letter-dot review option
    ]
    assert harvest_terms(blocks) == []


def test_cap_constant_is_frozen():
    assert freeze.MAX_TERMS == 2000


def test_frame_does_not_import_pipeline_gazetteer():
    source = Path(frame_module.__file__).read_text(encoding="utf-8")
    assert "textbook_gazetteer" not in source


def test_freeze_module_has_no_pipeline_imports():
    source = Path(freeze.__file__).read_text(encoding="utf-8")
    assert "from corpus_kb.ingestion" not in source
    assert "import corpus_kb.ingestion" not in source
