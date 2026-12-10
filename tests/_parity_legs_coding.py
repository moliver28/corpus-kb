"""The chunk-coding family's parity legs (issue #350 + the prompt-test op).

One shared function per coding operation, plus the LEGS entries, plus the
prompt-test offline seams the parity fixture installs (the canned unit read
and the canned coder reply): every surface answers the same envelope through
the same tool functions.
"""

from __future__ import annotations

from typing import Any

from _parity_leg_support import CV, DOC_ID, _get, _Leg, _mcp, _post, _sock

import corpus_kb.handlers.prompt_test_handler as prompt_test_handler_module
import corpus_kb.tools.coding_tools as coding_tools_module
import corpus_kb.tools.prompt_test_tools as prompt_test_tools_module

#: The candidate-code rows the canned prompt-test leg codes against.
_PROMPT_TEST_CODES = [
    {
        "code_id": "code-1",
        "brief_definition": "Control procedure.",
        "inclusion_criteria": "Mentions control steps.",
        "exclusion_criteria": "No control mention.",
    }
]


async def canned_coder_call(
    window: str, model: str, base_url: str = "http://localhost:11434", temperature: float = 0
) -> dict[str, Any]:
    """The canned coder reply: one valid assign for the one candidate code."""
    return {
        "decisions": [
            {
                "code_id": "code-1",
                "decision": "assign",
                "confidence": 0.9,
                "evidence_quote": "parity text",
                "rationale": "canned reply",
            }
        ]
    }


async def canned_units(
    pool: Any, tenant_id: Any, unit_ids: Any, sample_n: int
) -> list[dict[str, Any]]:
    """One canned corpus unit, so the sample read never touches a store."""
    return [{"chunk_id": "00000000-0000-0000-0000-00000000000d", "text": "parity text"}]


def install_prompt_test_stubs(monkeypatch: Any) -> None:
    """Wire the canned seams into the prompt-test handler for all legs."""
    monkeypatch.setattr(prompt_test_handler_module, "call_ollama", canned_coder_call)
    monkeypatch.setattr(prompt_test_handler_module, "read_units", canned_units)


async def _shared_coding_embed_codebook(ctx: dict[str, Any]) -> dict[str, Any]:
    return await coding_tools_module.coding_embed_codebook(
        ctx["pool"], {"categories": []}, config=ctx["config"]
    )


async def _shared_coding_pool(ctx: dict[str, Any]) -> dict[str, Any]:
    return await coding_tools_module.coding_pool(ctx["pool"], CV, config=ctx["config"])


async def _shared_coding_code_batch(ctx: dict[str, Any]) -> dict[str, Any]:
    return await coding_tools_module.coding_code_batch(
        ctx["pool"], [{"chunk_id": DOC_ID, "code_ids": ["code-1"]}], config=ctx["config"]
    )


async def _shared_coding_reliability(ctx: dict[str, Any]) -> dict[str, Any]:
    return await coding_tools_module.coding_reliability(
        ctx["pool"], config=ctx["config"], per_code_min=5, seed=17
    )


async def _shared_coding_calibrate_floors(ctx: dict[str, Any]) -> dict[str, Any]:
    return await coding_tools_module.coding_calibrate_floors(
        ctx["pool"], "code-1", CV, config=ctx["config"]
    )


async def _shared_coding_saturation(ctx: dict[str, Any]) -> dict[str, Any]:
    return await coding_tools_module.coding_saturation(ctx["pool"], config=ctx["config"])


async def _shared_coding_status(ctx: dict[str, Any]) -> dict[str, Any]:
    return await coding_tools_module.coding_status(ctx["pool"], config=ctx["config"])


async def _shared_coding_export(ctx: dict[str, Any]) -> dict[str, Any]:
    return await coding_tools_module.coding_export(
        ctx["pool"], config=ctx["config"], limit=10, offset=0
    )


async def _shared_coding_prompt_test(ctx: dict[str, Any]) -> dict[str, Any]:
    return await prompt_test_tools_module.coding_prompt_test(
        ctx["pool"], list(_PROMPT_TEST_CODES), config=ctx["config"], sample_n=1
    )


CODING_LEGS: dict[str, _Leg] = {
    "coding_embed_codebook": _Leg(
        _shared_coding_embed_codebook,
        _post("/api/coding/embed-codebook", {"codebook": {"categories": []}}),
        _sock("coding_embed_codebook", {"codebook": {"categories": []}}),
        _mcp({"codebook": {"categories": []}}),
    ),
    "coding_pool": _Leg(
        _shared_coding_pool,
        _post("/api/coding/pool", {"codebook_version_id": CV}),
        _sock("coding_pool", {"codebook_version_id": CV}),
        _mcp({"codebook_version_id": CV}),
    ),
    "coding_code_batch": _Leg(
        _shared_coding_code_batch,
        _post("/api/coding/code-batch", {"cells": [{"chunk_id": DOC_ID, "code_ids": ["code-1"]}]}),
        _sock("coding_code_batch", {"cells": [{"chunk_id": DOC_ID, "code_ids": ["code-1"]}]}),
        _mcp({"cells": [{"chunk_id": DOC_ID, "code_ids": ["code-1"]}]}),
    ),
    "coding_reliability": _Leg(
        _shared_coding_reliability,
        _post("/api/coding/reliability", {"per_code_min": 5, "seed": 17}),
        _sock("coding_reliability", {"per_code_min": 5, "seed": 17}),
        _mcp({"per_code_min": 5, "seed": 17}),
    ),
    "coding_calibrate_floors": _Leg(
        _shared_coding_calibrate_floors,
        _post("/api/coding/calibrate-floors", {"code_id": "code-1", "codebook_version_id": CV}),
        _sock("coding_calibrate_floors", {"code_id": "code-1", "codebook_version_id": CV}),
        _mcp({"code_id": "code-1", "codebook_version_id": CV}),
    ),
    "coding_saturation": _Leg(
        _shared_coding_saturation,
        _post("/api/coding/saturation", {}),
        _sock("coding_saturation", {}),
        _mcp({}),
    ),
    "coding_status": _Leg(
        _shared_coding_status,
        _get("/api/coding/status", {}),
        _sock("coding_status", {}),
        _mcp({}),
    ),
    "coding_export": _Leg(
        _shared_coding_export,
        _post("/api/coding/export", {"limit": 10, "offset": 0}),
        _sock("coding_export", {"limit": 10, "offset": 0}),
        _mcp({"limit": 10, "offset": 0}),
    ),
    "coding_prompt_test": _Leg(
        _shared_coding_prompt_test,
        _post("/api/coding/prompt-test", {"codes": _PROMPT_TEST_CODES, "sample_n": 1}),
        _sock("coding_prompt_test", {"codes": _PROMPT_TEST_CODES, "sample_n": 1}),
        _mcp({"codes": _PROMPT_TEST_CODES, "sample_n": 1}),
    ),
}
