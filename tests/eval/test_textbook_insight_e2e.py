"""Unit tests for the insight end-to-end harness (plan task 13).

Fakes stand in for the database, Ollama, and the PDF: nothing opens a
store or a network connection.
"""

import asyncio
import json
import urllib.error

import pytest

import corpus_kb.eval.textbook_insight_e2e as e2e
from corpus_kb.eval.textbook_insight_e2e import (
    _prompt_tokens,
    arm_config,
    ensure_ollama,
    gate_verdict,
    probe_plan,
    run_arm,
)
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark
from corpus_kb.ingestion.strategies.textbook_plan import PlanNode, TextbookPlan
from corpus_kb.ingestion.strategies.textbook_toc import TocNode


def metrics(
    hits: float, linked: float, largest: float, violations: int, depends: int = 1
) -> dict[str, object]:
    return {
        "chunks": 1,
        "chunk_chars": 20,
        "deep_chunks": 1,
        "shallow_chunks": 0,
        "concepts": 1,
        "concept_mentions": 1,
        "depends_on_edges": depends,
        "sections": 1,
        "linked_section_share": linked,
        "largest_component_share": largest,
        "builds_on_order_violations": violations,
        "boilerplate_char_share": 0.0,
        "probe_count": 1,
        "probe_hit_at_5": hits,
        "probe_hit_at_10": hits,
        "related_sections_median": 0.0,
        "related_sections_p25": 0.0,
    }


def test_gate_verdict_passes_when_everything_holds() -> None:
    off = metrics(0.70, 0.0, 0.0, 0)
    on = metrics(0.69, 0.9, 0.85, 0)
    rows = gate_verdict(
        off, on, {"embed": {"prompt_tokens": 5000}}, {"embed": {"prompt_tokens": 4300}}
    )
    assert [row["gate"] for row in rows] == [
        "retrieval",
        "linked_sections",
        "largest_component",
        "depends_on",
        "order",
        "embed_tokens",
    ]
    assert all(row["pass"] for row in rows)


def test_gate_verdict_retrieval_holds_the_slack() -> None:
    off = metrics(0.70, 0.0, 0.0, 0)
    assert gate_verdict(off, metrics(0.69, 0.9, 0.9, 0), None, None)[0]["pass"] is True
    assert gate_verdict(off, metrics(0.67, 0.9, 0.9, 0), None, None)[0]["pass"] is False


def test_gate_verdict_fails_structural_gates_and_order() -> None:
    off = metrics(0.9, 0.0, 0.0, 0)
    rows = gate_verdict(off, metrics(0.95, 0.5, 0.6, 2, depends=0), None, None)
    by_gate = {row["gate"]: row for row in rows}
    assert by_gate["retrieval"]["pass"] is True
    assert by_gate["linked_sections"]["pass"] is False
    assert by_gate["largest_component"]["pass"] is False
    assert by_gate["depends_on"]["pass"] is False
    assert by_gate["order"]["pass"] is False


def test_gate_verdict_embed_tokens_only_binds_when_reported() -> None:
    even = metrics(0.9, 0.9, 0.9, 0)
    rows = gate_verdict(even, even, None, None)
    assert rows[5]["pass"] is True and rows[5]["detail"] == "not reported"
    grown = gate_verdict(
        even, even, {"embed": {"prompt_tokens": 100}}, {"embed": {"prompt_tokens": 200}}
    )
    assert grown[5]["pass"] is False
    held = gate_verdict(
        even, even, {"embed": {"prompt_tokens": 9}}, {"embed": {"prompt_tokens": 9}}
    )[5]
    assert held["pass"] is True


def test_arm_config_overrides_the_four_knobs(tmp_path) -> None:
    cfg = arm_config(True, tmp_path / "on.duckdb", "pypdf", ollama_host="http://127.0.0.1:9999")
    assert cfg["database"]["backend"] == "duckdb"
    assert cfg["database"]["connection_string"].endswith("on.duckdb")
    assert cfg["textbook"]["parser"] == "pypdf" and cfg["textbook"]["plan_enabled"] is True
    assert cfg["extraction"]["backend"] == "regex"
    assert cfg["embedding"]["base_url"] == "http://127.0.0.1:9999"
    off_cfg = arm_config(False, tmp_path / "off.duckdb", "pypdf")
    assert off_cfg["textbook"]["plan_enabled"] is False
    assert off_cfg["embedding"]["base_url"] != "http://127.0.0.1:9999"


def test_prompt_tokens_reads_the_embed_receipt() -> None:
    assert _prompt_tokens({"embed": {"prompt_tokens": 42}}) == 42
    assert _prompt_tokens({"embed": {}}) is None
    assert _prompt_tokens(None) is None


def test_ensure_ollama_returns_when_tags_answer(monkeypatch) -> None:
    monkeypatch.setattr(e2e.urllib.request, "urlopen", lambda url, timeout=0: _Reply())
    assert ensure_ollama({}) == "http://127.0.0.1:11434/api/tags"


def test_ensure_ollama_starts_a_server_and_times_out(monkeypatch) -> None:
    def refuse(url: str, timeout: int = 0) -> None:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(e2e.urllib.request, "urlopen", refuse)
    started: list[list[str]] = []
    monkeypatch.setattr(e2e.subprocess, "Popen", lambda cmd, **kw: started.append(cmd))
    clock = {"now": 0.0}
    monkeypatch.setattr(e2e.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(e2e.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))
    with pytest.raises(SystemExit):
        ensure_ollama({})
    assert started == [["ollama", "serve"]]


def test_ensure_ollama_missing_binary_exits(monkeypatch) -> None:
    def refuse(url: str, timeout: int = 0) -> None:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(e2e.urllib.request, "urlopen", refuse)

    def boom(cmd: list[str], **kw: object) -> None:
        raise OSError("no ollama")

    monkeypatch.setattr(e2e.subprocess, "Popen", boom)
    with pytest.raises(SystemExit):
        ensure_ollama({})


def test_probe_plan_returns_none_when_the_book_fails(monkeypatch, tmp_path) -> None:
    book = tmp_path / "b.pdf"
    book.write_bytes(b"x")
    monkeypatch.setattr("corpus_kb.eval.textbook_plan_golden_dump.book_page_texts", lambda _: None)
    assert probe_plan(book) is None


def test_probe_plan_builds_from_the_book(monkeypatch, tmp_path) -> None:
    book = tmp_path / "b.pdf"
    book.write_bytes(b"x")
    monkeypatch.setattr(
        "corpus_kb.eval.textbook_plan_golden_dump.book_page_texts",
        lambda _: ("s" * 64, [OutlineBookmark("Alpha Section", 1, 0)], ["t"]),
    )
    plan = probe_plan(book)
    assert plan is not None and plan.nodes[0].path == ["Alpha Section"]


class _Reply:
    def __enter__(self) -> "_Reply":
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class _FakeGateway:
    async def close(self) -> None:
        self.closed = True

    async def fetch(self, sql: str, *params: str) -> list[dict[str, object]]:
        if "FROM chunks" in sql:
            return [
                {
                    "chunk_id": "c1",
                    "text": "alpha body text here",
                    "metadata": {"page_start": 1, "page_end": 2, "toc_path": ["Alpha Section"]},
                }
            ]
        return [
            {
                "relation_type": "MENTIONS",
                "source_entity_id": "Alpha Section",
                "target_entity_id": "k1",
                "chunk_id": "c1",
            }
        ]


def test_run_arm_runs_the_pipeline_with_fakes(tmp_path, monkeypatch) -> None:
    node = TocNode("Alpha Section", 0, "bookmark", 1, 2, None, "x" * 3000)
    targets = TextbookPlan(
        "B",
        "sha",
        4,
        "conservative",
        None,
        [PlanNode(node, ["Alpha Section"], "concept", 0.99, False, "deep", 750)],
        (),
    )

    async def fake_migrations(dsn: str) -> None:
        assert dsn.startswith("duckdb:///")

    async def fake_open(dsn: str) -> _FakeGateway:
        return _FakeGateway()

    async def fake_ingest(path: str, store: object, cfg: dict) -> dict[str, object]:
        assert cfg["textbook"]["plan_enabled"] is True
        return {
            "status": "ok",
            "document_id": "d1",
            "tenant_id": "00000000-0000-0000-0000-000000000001",
            "embedding_mode": "pooled",
            "token_usage": {"embed": {"prompt_tokens": 10}},
        }

    async def fake_search(store: object, query: str, **kw: object) -> dict[str, object]:
        assert query == "Alpha Section"
        return {"result": [{"chunk_id": "c1"}, {"chunk_id": "ghost"}]}

    monkeypatch.setattr("corpus_kb._setup.migrate.run_migrations", fake_migrations)
    monkeypatch.setattr("corpus_kb.storage.connect.open_pool_typed_store", fake_open)
    monkeypatch.setattr("corpus_kb.tools.ingest_tools.ingest_file", fake_ingest)
    monkeypatch.setattr("corpus_kb.tools.search_tools.search", fake_search)
    arm = asyncio.run(run_arm(tmp_path / "b.pdf", tmp_path, "on", True, "pypdf", None, targets))
    assert arm["status"] == "ok" and arm["document_id"] == "d1"
    assert arm["embedding_mode"] == "pooled" and arm["metrics"]["concepts"] == 1
    assert arm["metrics"]["chunks"] == 1 and arm["metrics"]["probe_hit_at_5"] == 1.0


def _fake_run_arm(hits: float):
    async def fake_arm(pdf, work_dir, arm, plan_enabled, parser, host, targets):
        on = arm == "on"
        return {
            "arm": arm,
            "plan_enabled": plan_enabled,
            "status": "ok",
            "document_id": "d1",
            "embedding_mode": "pooled",
            "token_usage": None,
            "metrics": metrics(hits if on else 0.9, 0.9 if on else 0.0, 0.9 if on else 0.0, 0),
        }

    return fake_arm


def test_main_reports_pass_fail_and_plain(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setattr(e2e, "ensure_ollama", lambda cfg: "url")
    monkeypatch.setattr(e2e, "probe_plan", lambda pdf: object())
    monkeypatch.setattr(e2e, "run_arm", _fake_run_arm(0.9))
    assert e2e.main(["--pdf", "b.pdf", "--work-dir", str(tmp_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True and len(payload["gates"]) == 6
    assert e2e.main(["--pdf", "b.pdf", "--work-dir", str(tmp_path)]) == 0
    plain = capsys.readouterr().out
    assert "overall: PASS" in plain and "retrieval" in plain
    monkeypatch.setattr(e2e, "run_arm", _fake_run_arm(0.1))
    assert e2e.main(["--pdf", "b.pdf", "--work-dir", str(tmp_path), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["passed"] is False
