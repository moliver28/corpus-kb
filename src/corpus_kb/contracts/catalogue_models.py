"""The operation catalogue: the models family (perf program W1-d).

``models_pull``/``models_list``/``models_use`` are the model swap UX the
owner amendment requires: every install or flip goes through ONE family.
First-use auto-provision runs only where the owner opted in
(``installer.ml_pull: true``); the default names the commands instead.
``models_pull`` with no target is the honest idle
outcome — a real download always names its target — so the parity
harness driving default parameters never starts a multi-gigabyte
download. ``models_use`` refuses a width-mismatched model with the
exact migration command (the dimension guard). Surfaces: MCP, CLI,
HTTP, and socket (F3b, one runtime: every catalogue op is
socket-reachable, so a CLI or MCP call beside the running server routes
the same envelope through it; the server never pulls during an embed
request, and ``models_pull`` stays the operator's provisioning command).
Registry-first rule: the rows landed before the handlers. All strings
are plain English.
"""

from __future__ import annotations

from corpus_kb.contracts.model import CLI, HTTP, MCP, SOCKET, Operation, ParamSpec, SurfaceSpec

MODELS_PULL_ENVELOPE = ("status", "target", "provider", "notes")
MODELS_LIST_ENVELOPE = ("status", "models", "installed_count", "count")
MODELS_USE_ENVELOPE = ("status", "model", "refused_reason", "fix", "notes")

MODELS_OPERATIONS: tuple[Operation, ...] = (
    Operation(
        name="models_pull",
        family="models",
        description=(
            "Provision one model or extra (Ollama tag, HuggingFace weights,"
            " or a pip extra). Downloads resume from the provider cache;"
            " integrity is the provider digest. Offline is an honest"
            " note, never a crash."
        ),
        handler="corpus_kb.tools.models_tools:models_pull",
        params=(ParamSpec("target", default=""),),
        envelope_keys=MODELS_PULL_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "models_pull"),
            SurfaceSpec(CLI, "models pull"),
            SurfaceSpec(HTTP, "/api/models/pull", "POST"),
            SurfaceSpec(SOCKET, "models_pull"),
        ),
        exit_codes=(0, 1, 3),
    ),
    Operation(
        name="models_list",
        family="models",
        description=(
            "List the known models with installed state, native width,"
            " RAM cost, and disk size (the 8-16 GB budget check)."
        ),
        handler="corpus_kb.tools.models_tools:models_list",
        params=(ParamSpec("limit", default=100),),
        envelope_keys=MODELS_LIST_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "models_list"),
            SurfaceSpec(CLI, "models list"),
            SurfaceSpec(HTTP, "/api/models", "GET"),
            SurfaceSpec(SOCKET, "models_list"),
        ),
        exit_codes=(0,),
    ),
    Operation(
        name="models_use",
        family="models",
        description=(
            "Flip the configured model through the config write-back seam."
            " Refuses a width-mismatched model and names the width"
            " migration command."
        ),
        handler="corpus_kb.tools.models_tools:models_use",
        params=(ParamSpec("target", default=""),),
        envelope_keys=MODELS_USE_ENVELOPE,
        surfaces=(
            SurfaceSpec(MCP, "models_use"),
            SurfaceSpec(CLI, "models use"),
            SurfaceSpec(HTTP, "/api/models/use", "POST"),
            SurfaceSpec(SOCKET, "models_use"),
        ),
        exit_codes=(0, 1, 3),
    ),
)
