"""The prompt-test op: ONE shared function every surface routes through.

The MCP tool is generated from the catalogue row naming this module, the
socket spec arm imports it, the CLI command calls it, and the HTTP route
serves it — the same envelope on all four surfaces (the parity gate pins
this). The pipeline itself is ``handlers.prompt_test_handler``.
"""

from __future__ import annotations

from typing import Any

from corpus_kb.errors import ValidationError
from corpus_kb.handlers.prompt_test_handler import PromptTestHandler
from corpus_kb.tools._uuid_input import uuid_arg
from corpus_kb.tools.ingest_common import DEFAULT_TENANT_ID, load_config_or_pass

__all__ = ["coding_prompt_test"]


async def coding_prompt_test(
    pg_pool: Any,
    codes: list[dict[str, Any]],
    template: str | None = None,
    unit_ids: list[str] | None = None,
    sample_n: int = 5,
    reliability: bool = False,
    ledger: str | None = None,
    remainder_accepted: int = 0,
    remainder_total: int = 0,
    config: dict[str, Any] | None = None,
    tenant_id: str = DEFAULT_TENANT_ID,
) -> dict[str, Any]:
    """Run one prompt template over sample units; summarize the decisions."""
    if not isinstance(codes, list):
        raise ValidationError("codes must be a JSON array.")
    if unit_ids is not None and not isinstance(unit_ids, list):
        raise ValidationError("unit_ids must be a JSON array of chunk ids.")
    load_config_or_pass(config)
    return await PromptTestHandler(pg_pool).handle_prompt_test(
        uuid_arg(tenant_id, "tenant_id"),
        codes,
        template=template,
        unit_ids=[str(u) for u in (unit_ids or [])] or None,
        sample_n=sample_n,
        reliability=bool(reliability),
        ledger=ledger,
        remainder_accepted=remainder_accepted,
        remainder_total=remainder_total,
    )
