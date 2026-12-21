"""The ``[eval]`` extra refusal: the typed dependency error path.

CI never installs deepeval, so the refusal branch is the branch CI can
actually exercise: ``build_answer_metrics`` must raise the typed
``EvalDependencyError`` (never an ImportError), and the eval runner's
answer section must degrade to the honest skipped block naming the
``[eval]`` extra. Both tests skip where deepeval IS installed — the
absent-extra world cannot reach the refusal, and the installed world has
its own file (tests/test_eval_deepeval_adapter.py).
"""

from __future__ import annotations

import importlib.util

import pytest

from corpus_kb.errors import DependencyMissingError

_HAS_DEEPEVAL = importlib.util.find_spec("deepeval") is not None

pytestmark = pytest.mark.skipif(
    _HAS_DEEPEVAL, reason="deepeval is installed; the absent-extra refusal is unreachable"
)


def test_build_answer_metrics_refuses_with_the_typed_error() -> None:
    from corpus_kb.eval.deepeval_adapter import EvalDependencyError, build_answer_metrics

    with pytest.raises(EvalDependencyError) as excinfo:
        build_answer_metrics({"llm": {"model": "qwen3:4b"}})
    assert isinstance(excinfo.value, DependencyMissingError)
    assert "[eval]" in str(excinfo.value)


def test_answer_section_skips_honestly_without_the_extra() -> None:
    """The runner's answer block records the remedy, never an ImportError."""
    import asyncio

    from corpus_kb.eval import answers
    from corpus_kb.eval.golden import GoldenRecord

    golden = [GoldenRecord(query="q", relevant_chunk_ids=("c1",), answer="a")]
    outcome = asyncio.run(
        answers.run_answer_section(
            golden=golden,
            cfg={"llm": {"model": "qwen3:4b"}},
            pool=None,  # type: ignore[arg-type]
            skip_answer_metrics=False,
            judge=None,
        )
    )
    assert "eval" in str(outcome.block.get("skipped", ""))
    assert outcome.degraded_excluded == {"count": 0, "reasons": []}
