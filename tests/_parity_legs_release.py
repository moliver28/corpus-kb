"""The release-family parity legs (pure move out of _parity_legs.py).

``_parity_legs`` sits at its line ceiling and the degraded-wave rows
pushed it over, so the release factory and its two read-only shared
legs moved here. It imports its base names from ``_parity_legs`` (the
partial-module import stays one-way), and ``_parity_legs`` imports this
module at the factory's old position — before the LEGS table needs it.
"""

from __future__ import annotations

from collections.abc import (
    Awaitable,  # noqa: F401 - re-exported base names
    Callable,
)
from typing import Any

from _parity_legs import CV, RELEASE_ID
from _parity_legs_specs import _mcp, _sock

import corpus_kb.tools.release_tools as release_tools_module

# Canned release payloads: the key sets each to_payload() return.
_ASSESS = {
    "status": "assessed",
    "codebook_version_id": CV,
    "profile": None,
    "enforcement": "enforce",
    "gate_results": [],
    "required_gate_ids": [],
    "required_failing": [],
    "required_not_evaluable": [],
    "all_required_pass_without_waivers": True,
    "data_sufficiency": {},
}
_REQUEST = {
    "status": "draft_candidate",
    "release_id": RELEASE_ID,
    "manifest_sha256": "abc",
    "profile": None,
}
_REVIEW = {
    "status": "review_packet",
    "release_id": RELEASE_ID,
    "release_state": "draft_candidate",
    "profile": None,
    "enforcement": "enforce",
    "evidence": [],
    "failing_gates": [],
    "not_evaluable_gates": [],
    "waived_gates": [],
    "unmet_required_gates": [],
    "next_actions": [],
}
_EXECUTE = {
    "status": "released",
    "release_id": RELEASE_ID,
    "approver": "parity",
    "enforcement": "enforce",
    "unmet_required_gates": [],
    "warnings": [],
    "reason": None,
}
_STATUS = {
    "status": "ok",
    "codebook_version_id": CV,
    "current_stage": "assess",
    "release_state": "idle",
    "blocking_criteria": [],
    "recommended_next_action": "release assess",
    "active_release": None,
    "draft": None,
    "pending_change_proposals": [],
    "data_sufficiency": {},
}


def _release_leg(
    fn_name: str, http: str, body: dict[str, Any], mcp_args: dict[str, Any], **tool_kwargs: Any
) -> Any:
    """Shared + HTTP + socket + MCP legs for one release op."""
    fn: Callable[..., Any] = getattr(release_tools_module, fn_name)

    async def shared(ctx: dict[str, Any]) -> dict[str, Any]:
        return await fn(ctx["pool"], **tool_kwargs)

    def http_spec(ctx: dict[str, Any]) -> dict[str, Any]:
        return {"method": "post", "path": http, "json": dict(body)}

    return {
        "shared": shared,
        "http": http_spec,
        "socket": _sock(fn_name, dict(body)),
        "mcp": _mcp(mcp_args),
    }


async def _shared_release_compare(ctx: dict[str, Any]) -> dict[str, Any]:
    return await release_tools_module.release_compare(CV, RELEASE_ID, RELEASE_ID)


async def _shared_release_status(ctx: dict[str, Any]) -> dict[str, Any]:
    return await release_tools_module.release_status(ctx["pool"], CV)
