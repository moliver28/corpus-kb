"""The capability table tests (moving-parts design F1).

Law 1: for EVERY row, a fake-present environment and a spy that must
record zero provision calls. Law 1's gate is this file; Law 2's gate
is ``poe capability-gate`` (tests/test_capability_gate.py). The doctor
pin tests lock one row per list: reused, lazy, missing.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from corpus_kb._setup.doctor_report import print_doctor_report
from corpus_kb.registry.capabilities import (
    MISSING,
    PRESENT,
    CapabilityLists,
    ProbeContext,
    ProvisionResult,
    all_rows,
    classify,
    provision_if_missing,
    reset_probe_answers,
    reset_table_cache,
)
from corpus_kb.registry.capabilities import table as table_module

_DUCKDB_CONFIG: dict[str, Any] = {"database": {"backend": "duckdb", "connection_string": ""}}


def _ctx() -> ProbeContext:
    return ProbeContext(config=dict(_DUCKDB_CONFIG), conn_str="", ollama_ok=None)


def _seed_answers(answers: dict[str, str]) -> None:
    """Pre-fill every applying row's probe answer (no probe runs)."""
    reset_table_cache()
    reset_probe_answers()
    context = _ctx()
    for row in all_rows():
        if row.applies is not None and not row.applies(context.config):
            continue
        table_module._probe_cache[row.id] = answers.get(row.id, MISSING)


def _row(row_id: str) -> Any:
    matches = [row for row in all_rows() if row.id == row_id]
    assert matches, f"no row named {row_id}"
    return matches[0]


# ---------------------------------------------------------------------------
# Law 1: a present row never provisions (every row, one test each).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "row", sorted(all_rows(), key=lambda item: item.id), ids=lambda item: item.id
)
async def test_law1_present_row_records_zero_provision_calls(row: Any) -> None:
    """The Law 1 gate: probe present, spy provision, zero calls."""
    calls: list[str] = []

    async def fake_present(_ctx: ProbeContext) -> str:
        return PRESENT

    async def spy_provision(_ctx: ProbeContext) -> ProvisionResult:
        calls.append(row.id)
        return ProvisionResult(ok=True, note="must never run")

    replaced = dataclasses.replace(row, probe=fake_present, provision=spy_provision)
    result = await provision_if_missing(replaced, _ctx())
    assert calls == []
    assert result.ok is True
    assert row.id in result.note


async def test_law1_missing_row_provisions_once() -> None:
    """The missing branch reaches the provision exactly once."""
    calls: list[str] = []

    async def fake_missing(_ctx: ProbeContext) -> str:
        return MISSING

    async def spy_provision(_ctx: ProbeContext) -> ProvisionResult:
        calls.append("ran")
        return ProvisionResult(ok=True, note="provisioned")

    row = dataclasses.replace(_row("gpu"), probe=fake_missing, provision=spy_provision)
    result = await provision_if_missing(row, _ctx())
    assert calls == ["ran"]
    assert result.ok is True


def test_every_row_has_the_section5_fields() -> None:
    """Every row carries the section-5 field set, non-empty."""
    kinds = {"service", "model", "python-extra", "native-lib", "extension", "image", "file"}
    for row in all_rows():
        assert row.id
        assert row.kind in kinds, row.id
        assert row.probe is not None
        assert row.provision is not None
        assert row.reuse
        assert row.trigger.startswith(("first-use:", "explicit"))
        assert row.owner in ("W1-d", "F1")


def test_row_ids_are_unique() -> None:
    ids = [row.id for row in all_rows()]
    assert len(ids) == len(set(ids))


# ---------------------------------------------------------------------------
# The doctor's three lists: one pinned row each.
# ---------------------------------------------------------------------------


async def test_doctor_pin_reused_list_names_a_present_row() -> None:
    _seed_answers({"ollama-server": PRESENT})
    lists = await classify(_ctx())
    assert "ollama-server" in [row.id for row in lists.reused]


async def test_doctor_pin_lazy_list_names_a_first_use_row() -> None:
    _seed_answers({"setfit": MISSING})
    lists = await classify(_ctx())
    assert "setfit" in [row.id for row in lists.lazy]
    assert "embedding" not in [row.id for row in lists.lazy]


async def test_doctor_pin_missing_list_names_a_required_row() -> None:
    _seed_answers({"embedding": MISSING})
    lists = await classify(_ctx())
    embedding_row = next(row for row in lists.missing if row.id == "embedding")
    assert embedding_row.hint == "run: corpus-kb models pull embedding"


async def test_postgres_rows_do_not_apply_on_duckdb() -> None:
    lists = await classify(_ctx())
    ids = [row.id for row in lists.reused + lists.lazy + lists.missing]
    assert "postgres-server" not in ids
    assert "postgres-image" not in ids
    assert "extra:postgres" not in ids


def test_print_doctor_report_prints_three_lists(capsys: pytest.CaptureFixture[str]) -> None:
    reused = (_row("ollama-server"),)
    lazy = (_row("setfit"),)
    missing = (_row("embedding"),)
    lists = CapabilityLists(reused=reused, lazy=lazy, missing=missing)
    info: dict[str, Any] = {
        "backend": "duckdb",
        "os": "test",
        "python": "3.11",
        "cpu_cores": 4,
        "ram_gb": 16,
        "profile": "balanced",
        "ollama_ok": True,
        "ollama_msg": "ok",
    }
    print_doctor_report(info, capabilities=lists)
    out = capsys.readouterr().out
    assert "Capabilities:" in out
    assert "Reused: ollama-server" in out
    assert "Lazy (will download on first use): setfit" in out
    assert "Missing (blocks a feature):" in out
    assert "embedding" in out
    assert "run: corpus-kb models pull embedding" in out


def test_print_doctor_report_without_capabilities_loses_no_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The section is additive: without it the report shape is unchanged."""
    info: dict[str, Any] = {
        "backend": "duckdb",
        "os": "test",
        "python": "3.11",
        "cpu_cores": 4,
        "ram_gb": 16,
        "profile": "balanced",
        "ollama_ok": True,
        "ollama_msg": "ok",
    }
    print_doctor_report(info)
    out = capsys.readouterr().out
    assert "Capabilities:" not in out
    assert "Recommended commands" in out


# ---------------------------------------------------------------------------
# Probe memoization (computes-once, section F1).
# ---------------------------------------------------------------------------


async def test_probe_answers_compute_once_per_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_table_cache()
    reset_probe_answers()
    calls: list[str] = []

    async def counting_probe(_ctx: ProbeContext) -> str:
        calls.append("gpu")
        return MISSING

    async def spy_provision(_ctx: ProbeContext) -> ProvisionResult:
        return ProvisionResult(ok=True, note="n")

    row = dataclasses.replace(_row("gpu"), probe=counting_probe, provision=spy_provision)
    monkeypatch.setattr(table_module, "capability_rows", lambda: (row,))
    # Rebuild AFTER the patch: all_rows() caches the tuple it built first.
    reset_table_cache()
    reset_probe_answers()
    context = _ctx()
    await table_module.probe_all(context)
    await table_module.probe_all(context)
    assert calls == ["gpu"]


# ---------------------------------------------------------------------------
# The probe answers feed the doctor through ONE classify call.
# ---------------------------------------------------------------------------


async def test_present_required_row_leaves_the_missing_list_empty() -> None:
    _seed_answers(
        {
            "embedding": PRESENT,
            "llm": PRESENT,
            "duckdb-file": PRESENT,
            "duckdb-fts": PRESENT,
            "extra:duckdb": PRESENT,
        }
    )
    lists = await classify(_ctx())
    assert lists.missing == ()
    assert "embedding" in [row.id for row in lists.reused]


# ---------------------------------------------------------------------------
# Diff-coverage close-outs (fix round 2): the package's lazy-provision
# seam, the row-cache reset seam, and the wrapped provision contracts.
# ---------------------------------------------------------------------------


def test_lazy_provision_names_load_through_getattr() -> None:
    """PEP 562: the moved setup helpers load on first attribute use."""
    import corpus_kb.registry.capabilities as package

    assert callable(package.quickstart_pull_model)
    assert callable(package.ensure_duckdb_extra)
    assert callable(package.setup_compose_pull)


def test_unknown_lazy_name_raises() -> None:
    import corpus_kb.registry.capabilities as package

    with pytest.raises(AttributeError):
        getattr(package, "definitely_not_a_provision_name")  # noqa: B009


def test_reset_rows_cache_drops_the_built_tuple() -> None:
    from corpus_kb.registry.capabilities import reset_rows_cache
    from corpus_kb.registry.capabilities import rows as rows_module

    first = rows_module.capability_rows()
    assert first
    reset_rows_cache()
    assert rows_module._ROWS is None
    second = rows_module.capability_rows()
    assert [row.id for row in second] == [row.id for row in first]
    assert len(second) == len(first)


async def test_wrapped_provisions_answer() -> None:
    from corpus_kb.registry.capabilities.base import (
        note_provision,
        note_result,
        to_thread_provision,
    )

    result = await to_thread_provision(lambda: note_result("ran in a thread"))(_ctx())
    assert result.ok is False
    assert result.note == "ran in a thread"
    noted = await note_provision("run: corpus-kb setup")(_ctx())
    assert noted.ok is False
    assert noted.note == "run: corpus-kb setup"
