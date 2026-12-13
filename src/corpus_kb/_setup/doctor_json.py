"""The machine-readable ``doctor --json`` report (zero-drift split of
``doctor_report``).

Every check carries its name, level (OK, INFO, WARN, FAIL) and fix
text; the config block carries the resolved values a client needs. On
a DuckDB backend the Postgres check is INFO ("not used"), never a
FAIL. The capability block rides the ``capability`` key (degraded
program W4-2; the K2/F-4 hold lifts now that F1 landed).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote, urlsplit

from corpus_kb._setup.doctor_engine import resolved_backend
from corpus_kb._setup.migrate import DUCKDB_DSN_PREFIX

# ResearchCheck statuses (lowercase) to the doctor --json levels (issue #348).
_LEVEL_BY_STATUS = {"ok": "OK", "warn": "WARN", "fail": "FAIL", "info": "INFO", "skipped": "INFO"}


def _check_entry(check: Any) -> dict[str, str]:
    """One JSON check entry: name, level, detail, plus fix and doc when set."""
    status = str(getattr(check, "status", ""))
    entry = {
        "name": str(getattr(check, "name", "")),
        "level": _LEVEL_BY_STATUS.get(status.lower(), status.upper()),
        "detail": str(getattr(check, "detail", "")),
    }
    fix = getattr(check, "fix", "")
    if fix:
        entry["fix"] = str(fix)
    doc = getattr(check, "doc", "")
    if doc:
        entry["doc"] = str(doc)
    return entry


def _database_display_name(backend: str, conn_str: str) -> str:
    """The database name (Postgres) or file path (DuckDB) for the JSON report."""
    if backend == "duckdb":
        if conn_str.startswith(DUCKDB_DSN_PREFIX):
            return conn_str[len(DUCKDB_DSN_PREFIX) :]
        return conn_str
    try:
        path = urlsplit(conn_str).path
    except ValueError:
        return ""
    return unquote(path.lstrip("/"))


def _resolved_config_summary(config: dict[str, Any], conn_str: str) -> dict[str, Any]:
    """The resolved config values a client needs (issue #348): backend,
    database name, embedding model, chat model, overlay paths."""
    from corpus_kb.config import config_overlay_paths

    backend = resolved_backend(config)
    emb_cfg = config.get("embedding") or {}
    llm_cfg = config.get("llm") or {}
    return {
        "backend": backend,
        "database": _database_display_name(backend, conn_str),
        "embedding_model": str(emb_cfg.get("model", "")) if isinstance(emb_cfg, dict) else "",
        "chat_model": str(llm_cfg.get("model", "")) if isinstance(llm_cfg, dict) else "",
        "config_overlays": [str(overlay) for overlay in config_overlay_paths()],
    }


def doctor_json_report(
    info: dict[str, Any],
    env_check: Any | None,
    research: list[Any] | None,
    storage: list[Any] | None,
    config: dict[str, Any],
    conn_str: str,
    journey: list[Any] | None = None,
    master: list[Any] | None = None,
    capability: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The machine-readable doctor report (issue #348).

    Every check carries its name, level (OK, INFO, WARN, FAIL) and fix
    text; the config block carries the resolved values a client needs, so
    clients stop parsing config.yaml or the text output. On a DuckDB
    backend the Postgres check is INFO ("not used"), never a FAIL. The
    ``capability`` key carries the W4 runtime block when the caller
    built it; the caller passes it so the builder runs once.
    """
    backend = resolved_backend(config)
    if backend == "duckdb":
        checks: list[dict[str, str]] = [
            {
                "name": "Postgres",
                "level": "INFO",
                "detail": "not used: database.backend is duckdb",
            }
        ]
    else:
        checks = [
            {
                "name": "Postgres",
                "level": "OK" if info["postgres_ok"] else "FAIL",
                "detail": str(info["postgres_msg"]),
            }
        ]
        if not info["postgres_ok"]:
            checks[0]["fix"] = "run: corpus-kb setup"
    checks.append(
        {
            "name": "Ollama",
            "level": "OK" if info["ollama_ok"] else "WARN",
            "detail": str(info["ollama_msg"]),
        }
    )
    if not info["ollama_ok"]:
        checks[-1]["fix"] = "install Ollama, then run: ollama serve"
    if env_check is not None:
        # One check or a list (the env row + the PR-9 config-keys row).
        env_area = env_check if isinstance(env_check, list) else [env_check]
        checks.extend(_check_entry(check) for check in env_area if check is not None)
    for group in (research, storage, journey, master):
        for check in group or []:
            checks.append(_check_entry(check))
    report: dict[str, Any] = {
        "checks": checks,
        "config": _resolved_config_summary(config, conn_str),
    }
    if capability is not None:
        report["capability"] = capability
    return report
