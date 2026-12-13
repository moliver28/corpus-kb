"""The generated research-commands section for .claude/CLAUDE.md.

Pure renderer split out of ``registry/surfaces.py`` (its line ceiling
could not absorb the two degraded-wave surface rows). Takes the
registry data as arguments, so this module imports nothing from
``surfaces`` (no cycle); ``surfaces.claudemd_section`` stays the one
call shape every consumer already uses.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from corpus_kb.registry.surfaces import Surface
    from corpus_kb.surface_wrappers import Wrapper

CLAUDEMD_START = "<!-- corpus-harness:research-commands:start -->"
CLAUDEMD_END = "<!-- corpus-harness:research-commands:end -->"


def claudemd_section(
    surfaces: tuple[Surface, ...],
    active_wrappers: tuple[Wrapper, ...],
    wrappers: tuple[Wrapper, ...],
) -> str:
    """Render the research-commands table from the given registry rows."""
    lines = [
        CLAUDEMD_START,
        "## Research command pack (generated — do not edit)",
        "",
        "Every research/coding surface, generated from `src/corpus_kb/registry/surfaces.py`",
        "by `scripts/gen_harness_pack.py`. Bodies live in `.claude/commands/` and",
        "`.opencode/command/`; editing a wrapper without a registry change fails",
        "`scripts/gen_harness_pack.py --check`.",
        "",
        "| Harness command | CLI path | MCP tool | Purpose |",
        "|-----------------|----------|----------|---------|",
    ]
    surface_by_name = {s.name: s for s in surfaces}
    for wrapper in active_wrappers:
        for surface_name in wrapper.covers:
            surface = surface_by_name[surface_name]
            tool = f"`{surface.mcp_tool}`" if surface.mcp_tool else "(none)"
            lines.append(
                f"| `{wrapper.name}` | `corpus-kb {surface.cli_path}` "
                f"| {tool} | {surface.description} |"
            )
    planned = [w for w in wrappers if w.planned]
    if planned:
        names = ", ".join(f"`{w.name}`" for w in planned)
        lines += ["", f"Planned wrappers (not emitted yet): {names}."]
    lines += [CLAUDEMD_END, ""]
    return "\n".join(lines)
