"""Config-keys doctor check (PR-9 residue scope): unknown config.yaml keys.

The env check (``doctor_env.env_var_check``) warns about set-but-unread
``CORPUS_KB_*`` variables; this check applies the same config-rot
notion to the user's config files: a leaf key no runtime reader declares
is WARN material, never a failure. The known-key set is the declaration
matrix (``config_backend_matrix.declared_leaf_keys``); the unknown-key
logic is the validator's ``unknown_key_warnings`` — one implementation,
two surfaces (program rule 1). The user config file and every overlay
are scanned; a missing user file means the packaged default applies and
there is nothing to warn about.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from corpus_kb._setup.doctor_checks import STATUS_FAIL, STATUS_OK, STATUS_WARN, ResearchCheck
from corpus_kb._setup.validate_configs_runtime import unknown_key_warnings
from corpus_kb.config import config_file_path, config_overlay_paths

DOC_ADMIN = "docs/ADMIN.md"


def _file_warnings(path: Path, label: str) -> list[str]:
    """Unknown-key warnings for one YAML file, prefixed with its label."""
    loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        return []
    return [f"{label}: {warning}" for warning in unknown_key_warnings(loaded)]


def config_key_check() -> ResearchCheck:
    """Warn about config keys this version does not read (config-rot tripwire)."""
    warnings: list[str] = []
    user_config = config_file_path()
    if user_config is not None and user_config.is_file():
        warnings.extend(_file_warnings(user_config, str(user_config)))
    for overlay in config_overlay_paths():
        if overlay.is_file():
            warnings.extend(_file_warnings(overlay, f"overlay {overlay}"))
    if not warnings:
        return ResearchCheck(
            name="Config keys",
            status=STATUS_OK,
            detail="no unknown config keys (the declaration matrix pins every key)",
            doc=DOC_ADMIN,
        )
    preview = "; ".join(warnings[:3])
    more = f" (+{len(warnings) - 3} more)" if len(warnings) > 3 else ""
    return ResearchCheck(
        name="Config keys",
        status=STATUS_WARN,
        detail=f"{len(warnings)} key(s) set but not read: {preview}{more}",
        fix="Remove the key, or check the spelling in docs/ADMIN.md.",
        doc=DOC_ADMIN,
    )


def config_gate_check(
    config: dict[str, Any],
    file_config: dict[str, Any] | None,
    backend: str,
) -> ResearchCheck:
    """Name a config file whose values this backend refuses (GAP-01 row 6).

    The runtime refuses backend-mismatched keys at startup with the
    ``backend_gates`` refusals; the doctor runs the same refusal list (one
    implementation, two surfaces — program rule 1) and names the file it
    read, so a user sees the offending file without parsing YAML. The
    check never flips the doctor exit code.
    """
    from corpus_kb.backend_gates import backend_key_errors

    errors = backend_key_errors(config, file_config, backend)
    if not errors:
        return ResearchCheck(
            name="Config gate",
            status=STATUS_OK,
            detail=f"no backend-refused config values (backend: {backend})",
            doc=DOC_ADMIN,
        )
    preview = "; ".join(errors[:3])
    more = f" (+{len(errors) - 3} more)" if len(errors) > 3 else ""
    return ResearchCheck(
        name="Config gate",
        status=STATUS_FAIL,
        detail=f"{backend} refuses {len(errors)} config value(s): {preview}{more}",
        fix="Remove the key, or change the value, then run corpus-kb doctor again.",
        doc=DOC_ADMIN,
    )


def postgres_extra_check(config: dict[str, Any]) -> ResearchCheck:
    """Warn when the backend needs asyncpg and this install lacks it.

    The Postgres stack lives in the ``[postgres]`` extra since the
    perf-program W1-b move (base installs boot without it). A backend of
    ``postgres`` with the package missing is WARN material — the exit
    code stays 0 or 3 on database reachability alone — with the exact
    install command as the fix line.
    """
    import importlib.util

    from corpus_kb._setup.doctor_engine import resolved_backend
    from corpus_kb.install_layout import extra_install_command

    backend = resolved_backend(config)
    present = importlib.util.find_spec("asyncpg") is not None
    if present:
        return ResearchCheck(
            name="Postgres extra",
            status=STATUS_OK,
            detail=f"asyncpg installed (backend: {backend})",
            doc=DOC_ADMIN,
        )
    if backend == "duckdb":
        return ResearchCheck(
            name="Postgres extra",
            status=STATUS_OK,
            detail="asyncpg not installed and not needed (backend: duckdb)",
            doc=DOC_ADMIN,
        )
    return ResearchCheck(
        name="Postgres extra",
        status=STATUS_WARN,
        detail=f"backend is {backend} but asyncpg is missing",
        fix=f"Run: {extra_install_command('postgres')}",
        doc=DOC_ADMIN,
    )
