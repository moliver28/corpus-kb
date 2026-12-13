"""The prompt-test op's offline world (parity fixture helper).

The canned envelope rides the coding ops' stub pattern: the fixture
replaces ``PromptTestHandler.handle_prompt_test`` at class level, so every
surface leg answers the same declared keys with no store read and no model
call. The handler's internals are covered by
``tests/coding/test_prompt_test_handler.py``; the parity gate pins the
envelope SHAPE across the four surfaces only.
"""

from __future__ import annotations

from typing import Any

#: The declared success envelope (the catalogue row's six keys), canned.
PROMPT_TEST_ENVELOPE: dict[str, Any] = {
    "status": "success",
    "units_tested": 1,
    "decisions": [
        {
            "unit_id": "00000000-0000-0000-0000-00000000000d",
            "error_kind": None,
            "error": None,
            "decisions": [
                {
                    "code_id": "code-1",
                    "decision": "assign",
                    "confidence": 0.9,
                    "evidence_quote": "parity text",
                    "rationale": "canned reply",
                }
            ],
        }
    ],
    "summary": {
        "codes": {"code-1": {"assign": 1, "reject": 0, "mean_confidence": 0.9}},
        "model_errors": 0,
        "parse_failures": 0,
    },
    "reliability_alpha": None,
    "seeded_errors": None,
}


def install_prompt_test_stubs(monkeypatch: Any) -> None:
    """Canned ``handle_prompt_test`` for every surface leg (no I/O)."""
    import corpus_kb.handlers.prompt_test_handler as prompt_test_handler_module

    async def canned_prompt_test(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return dict(PROMPT_TEST_ENVELOPE)

    monkeypatch.setattr(
        prompt_test_handler_module.PromptTestHandler, "handle_prompt_test", canned_prompt_test
    )
