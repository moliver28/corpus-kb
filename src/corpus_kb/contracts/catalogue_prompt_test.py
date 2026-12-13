"""The operation catalogue: the prompt-test operation (prompt-templating lane).

One row: render a prompt template (or the default coder window) over a
sample of units, run the coder model without writes, and summarize the
decisions. Two optional blocks ride the same envelope: the reliability
alpha (``coding/reliability.py``) and the seeded-error precision report
(``coding/seeded_precision.py`` over a seeded ledger).

The shared function is the tool layer in ``tools.prompt_test_tools``;
the pipeline is ``handlers.prompt_test_handler.PromptTestHandler``.
Registry-first rule: change the row first, then the surfaces, then the
gates. All strings are plain English (ASD-STE100).
"""

from __future__ import annotations

from corpus_kb.contracts.model import (
    CLI,
    DEFAULT_TENANT_ID,
    HTTP,
    MCP,
    SOCKET,
    Operation,
    ParamSpec,
    SurfaceSpec,
)

_TENANT = ParamSpec("tenant_id", default=DEFAULT_TENANT_ID)

PROMPT_TEST_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="coding_prompt_test",
        family="coding",
        description="Run one prompt template over sample units; summarize the coder decisions.",
        handler="corpus_kb.tools.prompt_test_tools:coding_prompt_test",
        params=(
            ParamSpec("codes", required=True),
            ParamSpec("template"),
            ParamSpec("unit_ids"),
            ParamSpec("sample_n", default=5),
            ParamSpec("reliability", default=False),
            ParamSpec("ledger"),
            ParamSpec("remainder_accepted", default=0),
            ParamSpec("remainder_total", default=0),
            _TENANT,
        ),
        envelope_keys=(
            "status",
            "units_tested",
            "decisions",
            "summary",
            "reliability_alpha",
            "seeded_errors",
        ),
        surfaces=(
            SurfaceSpec(MCP, "coding_prompt_test"),
            SurfaceSpec(CLI, "coding prompt-test"),
            SurfaceSpec(HTTP, "/api/coding/prompt-test", "POST"),
            SurfaceSpec(SOCKET, "coding_prompt_test"),
        ),
        exit_codes=(0, 1, 3),
    ),
)
