"""The runtime capability block and the per-op annotations (degraded W4).

The block shape is pinned; the builder rides the capability table's own
probes (faked here), so a machine report cannot disagree with
``corpus-kb doctor``. The op annotations derive from the registered
rows (register methods + catalogue), so the table always answers for
the whole catalogue.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from corpus_kb.contracts import OPERATIONS
from corpus_kb.registry.capabilities.base import MISSING, OLLAMA_CLASSES, PRESENT
from corpus_kb.registry.capabilities.capability_block import capability_block
from corpus_kb.registry.capabilities.op_classes import OpClass, op_annotations

_CONFIG: dict[str, Any] = {
    "database": {"backend": "duckdb", "connection_string": ""},
    "embedding": {"model": "faked-embed:1b", "base_url": "http://localhost:11434"},
    "llm": {"model": "faked-llm:1b"},
}


def _seed_probe_answers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    server: str = PRESENT,
    embed: str = PRESENT,
    generate: str = PRESENT,
    rerank: str = PRESENT,
) -> None:
    """Fake the table's own probes at their module seams."""
    from corpus_kb.registry.capabilities import probes, probes_system

    async def server_probe(_ctx: object) -> str:
        return server

    async def model_probe(_ctx: object, target: str) -> str:
        if target == "faked-embed:1b":
            return embed
        if target == "faked-llm:1b":
            return generate
        return MISSING

    async def binary_probe(_ctx: object, name: str) -> str:
        return rerank if name == "llama-server" else MISSING

    monkeypatch.setattr(probes, "probe_ollama_server", server_probe)
    monkeypatch.setattr(probes, "probe_ollama_model", model_probe)
    monkeypatch.setattr(probes_system, "probe_binary", binary_probe)


# ---------------------------------------------------------------------------
# The pinned block shape.
# ---------------------------------------------------------------------------


async def test_block_shape_is_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """All classes alive: reachable true, three class keys, iso8601 stamp."""
    _seed_probe_answers(monkeypatch)
    block = await capability_block(dict(_CONFIG))
    assert set(block) == {"ollama", "generated_at"}
    ollama = block["ollama"]
    assert isinstance(ollama, dict)
    assert set(ollama) == {"reachable", "classes"}
    assert ollama["reachable"] is True
    assert ollama["classes"] == {"embed": True, "generate": True, "rerank": True}
    stamp = block["generated_at"]
    assert isinstance(stamp, str)
    datetime.fromisoformat(stamp)  # parses as iso8601


async def test_block_dead_ollama_answers_all_false(monkeypatch: pytest.MonkeyPatch) -> None:
    """No server: reachable false, every class false, never raises."""
    _seed_probe_answers(
        monkeypatch, server=MISSING, embed=MISSING, generate=MISSING, rerank=MISSING
    )
    block = await capability_block(dict(_CONFIG))
    ollama = block["ollama"]
    assert isinstance(ollama, dict)
    assert ollama["reachable"] is False
    assert ollama["classes"] == {"embed": False, "generate": False, "rerank": False}


async def test_block_embed_only_when_the_llm_model_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server answers but the chat model is absent: generate is false."""
    _seed_probe_answers(monkeypatch, generate=MISSING)
    block = await capability_block(dict(_CONFIG))
    ollama = block["ollama"]
    assert isinstance(ollama, dict)
    assert ollama["classes"] == {"embed": True, "generate": False, "rerank": True}


# ---------------------------------------------------------------------------
# The op annotations.
# ---------------------------------------------------------------------------


def test_op_annotations_cover_the_whole_catalogue() -> None:
    """Set equality both ways: no undeclared op row, no stray key."""
    table = op_annotations()
    catalogue = {op.name for op in OPERATIONS}
    assert set(table) == catalogue


def test_op_annotations_derive_from_the_register_rows() -> None:
    """Vectors-and-llm inputs pick the class the register rows claim."""
    table = op_annotations()
    assert table["search"].ollama_class == "embed"
    assert table["search"].needs_vectors is True
    assert table["query"].ollama_class == "embed"
    assert table["query"].needs_vectors is True
    assert table["ask"].ollama_class == "generate"
    assert table["lexical_classify"].ollama_class is None
    assert table["lexical_classify"].needs_vectors is False
    assert table["keyphrases_extract"].ollama_class == "embed"
    assert table["keyphrases_extract"].needs_vectors is True
    unnamed = table["list_documents"]
    assert unnamed == OpClass(ollama_class=None, needs_vectors=None)


def test_op_annotations_values_stay_in_the_contract() -> None:
    """Every row's class is a contract class or None; vectors bool or None."""
    for name, row in op_annotations().items():
        assert row.ollama_class in (None, *OLLAMA_CLASSES), name
        assert row.needs_vectors in (None, True, False), name


# ---------------------------------------------------------------------------
# The surfaces: doctor --json, /api/doctor + the MCP doctor tool.
# ---------------------------------------------------------------------------


def test_doctor_json_carries_the_block() -> None:
    """The machine CLI report rides the same block under ``capability``."""
    from corpus_kb._setup.doctor_json import doctor_json_report

    block = {
        "ollama": {
            "reachable": False,
            "classes": {"embed": False, "generate": False, "rerank": False},
        },
        "generated_at": "2026-12-08T00:00:00+00:00",
    }
    report = doctor_json_report(
        {"postgres_ok": False, "ollama_ok": False, "ollama_msg": "down"},
        env_check=None,
        research=None,
        storage=None,
        config=dict(_CONFIG),
        conn_str="",
        capability=block,
    )
    assert report["capability"] == block


def test_doctor_json_without_the_block_has_no_key() -> None:
    """The old arity stays valid: no caller, no key."""
    from corpus_kb._setup.doctor_json import doctor_json_report

    report = doctor_json_report(
        {"postgres_ok": False, "ollama_ok": False, "ollama_msg": "down"},
        env_check=None,
        research=None,
        storage=None,
        config=dict(_CONFIG),
        conn_str="",
    )
    assert "capability" not in report


async def test_doctor_snapshot_envelope_carries_block_and_ops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ONE snapshot envelope serves /api/doctor and the MCP doctor tool."""
    from typing import cast

    from corpus_kb._setup import install, setup_steps
    from corpus_kb._setup.doctor_research import ResearchCheck
    from corpus_kb.tools import doctor_tools

    def fake_profile() -> dict[str, Any]:
        return {"os": "t", "python": "3", "cpu_cores": 1, "ram_gb": 1, "profile": "cpu"}

    async def fake_postgres(conn_str: str) -> tuple[bool, str]:
        return True, "ok"

    async def fake_ollama(url: str) -> tuple[bool, str]:
        return False, "down"

    async def fake_research(*_args: object, **_kw: object) -> list[ResearchCheck]:
        return []

    async def fake_storage(*_args: object, **_kw: object) -> list[ResearchCheck]:
        return []

    monkeypatch.setattr(doctor_tools, "load_config_or_pass", lambda _c: dict(_CONFIG))
    monkeypatch.setattr(install, "detect_profile", fake_profile)
    monkeypatch.setattr(install, "load_installer_profiles", lambda _c: {"cpu": {"model": "m"}})
    monkeypatch.setattr(setup_steps, "check_postgres", fake_postgres)
    monkeypatch.setattr(setup_steps, "check_ollama", fake_ollama)
    monkeypatch.setattr(doctor_tools, "research_checks", fake_research)
    monkeypatch.setattr(doctor_tools, "storage_checks", fake_storage)
    _seed_probe_answers(
        monkeypatch, server=MISSING, embed=MISSING, generate=MISSING, rerank=MISSING
    )

    envelope = await doctor_tools.doctor_snapshot(None)
    result = cast("dict[str, Any]", envelope["result"])
    assert set(result["capability"]) == {"ollama", "generated_at"}
    assert result["capability"]["ollama"]["reachable"] is False
    assert set(result["ops"]) == {op.name for op in OPERATIONS}
    assert result["ops"]["query"] == {"ollama_class": "embed", "needs_vectors": True}
