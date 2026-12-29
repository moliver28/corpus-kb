"""The saturation runner's orchestration: fakes only, no database, no book.

The heavy seams (Ollama check, migrations, pool open, ingest) are
patched at their source modules; the store is a double with a canned
``chunks_vectors`` read. The round's shipped numbers are untouched —
these tests only prove the wiring: the pin, the report assembly, and
the three output shapes.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from corpus_kb.eval import textbook_saturation_run as runner
from corpus_kb.eval.textbook_index_reference import FORMAT_VERSION, IndexEntry, IndexReference
from corpus_kb.eval.textbook_insight_eval import InsightRows
from corpus_kb.ingestion.strategies.textbook_pages import OutlineBookmark
from corpus_kb.ingestion.strategies.textbook_shares import RelationRow

COVERAGE = {"raw_word_count": 4}

VECTOR_ROWS = [
    {"chunk_id": "c1", "embedding": [1.0, 0.0]},
    {"chunk_id": "c2", "embedding": [0.6, 0.8]},
]

ENTITY_ROWS = [
    {"entity_id": "k1", "name": "k1"},
    {"entity_id": "k3", "name": "k3"},
    {"entity_id": "k2", "name": "k2"},
    {"entity_id": "k9", "name": "k9"},
]


class FakeStore:
    """The gateway double: canned vector and entity rows, recorded calls."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = VECTOR_ROWS
        self.fetch_log: list[tuple[str, tuple[Any, ...]]] = []
        self.closed = False

    async def fetch(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        self.fetch_log.append((sql, params))
        return ENTITY_ROWS if "FROM entities" in sql else self.rows

    async def close(self) -> None:
        self.closed = True


def insight_rows() -> InsightRows:
    """Rows that exercise every mention branch, anchored or not.

    k1 is first seen in s1 (it counts once, there); k3 first appears in
    s2. k2's only anchor has no stored vector; k9 has no anchor at all.
    """
    return InsightRows(
        [],
        [
            RelationRow("s1", "k1", "MENTIONS", "c1"),
            RelationRow("s2", "k1", "MENTIONS", "c2"),
            RelationRow("s2", "k3", "MENTIONS", "c2"),
            RelationRow("s3", "k2", "MENTIONS", "cX"),
            RelationRow("s3", "k9", "MENTIONS", None),
            RelationRow("s1", "s2", "DEPENDS_ON", "c1"),
        ],
    )


def test_saturation_report_assembles_the_three_probes(monkeypatch: Any) -> None:
    store = FakeStore()

    async def fake_loader(store: Any, tenant_id: str, document_id: str) -> InsightRows:
        assert (tenant_id, document_id) == ("t1", "d1")
        return insight_rows()

    monkeypatch.setattr(runner, "load_insight_rows", fake_loader)
    out = asyncio.run(runner._saturation_report(store, "t1", "d1", COVERAGE))
    assert out["chunks_with_vectors"] == 2
    assert out["concepts_prototyped"] == 2
    assert out["sections_measured"] == 2
    assert out["first_mention_counts"] == [1, 1]
    assert out["int8_fidelity"]["n"] == 2
    assert out["residual_bands"]["n"] == 2
    assert out["saturation_curve"]["steps"] == 2
    assert out["coverage"] == COVERAGE
    # The vector read and the concept read both key on tenant and doc.
    assert store.fetch_log[0][0] is not None
    assert any("chunks_vectors" in sql for sql, _ in store.fetch_log)
    assert any("FROM entities" in sql for sql, _ in store.fetch_log)
    assert all(params == ("t1", "d1") for _, params in store.fetch_log)


def install_runner_fakes(monkeypatch: Any, seen: dict[str, Any]) -> None:
    """Patch the heavy seams; record the config the ingest received."""
    store = FakeStore()

    async def fake_migrations(dsn: str) -> None:
        seen["dsn"] = dsn

    async def fake_open_pool(dsn: str) -> FakeStore:
        seen["open_dsn"] = dsn
        return store

    async def fake_ingest(pdf: str, store: Any, cfg: dict[str, Any]) -> dict[str, Any]:
        seen["cfg"] = cfg
        seen["pdf"] = pdf
        return seen["ingest_result"]

    async def fake_loader(store: Any, tenant_id: str, document_id: str) -> InsightRows:
        return insight_rows()

    def fake_arm_config(plan: bool, db_path: Any, parser: str, host: str | None) -> dict[str, Any]:
        seen["arm"] = (plan, db_path.name, parser, host)
        return {"database": {"connection_string": "unused.duckdb"}, "embedding": {}}

    monkeypatch.setattr("corpus_kb._setup.migrate.run_migrations", fake_migrations)
    monkeypatch.setattr("corpus_kb.storage.connect.config_conn_str", lambda cfg: "unused.duckdb")
    monkeypatch.setattr("corpus_kb.storage.connect.open_pool_typed_store", fake_open_pool)
    monkeypatch.setattr("corpus_kb.tools.ingest_tools.ingest_file", fake_ingest)
    monkeypatch.setattr(runner, "arm_config", fake_arm_config)
    monkeypatch.setattr(runner, "ensure_ollama", lambda cfg: seen.setdefault("ollama", True))
    monkeypatch.setattr(runner, "load_insight_rows", fake_loader)
    seen["store"] = store
    seen["ingest_result"] = {
        "status": "success",
        "tenant_id": "t1",
        "document_id": "d1",
        "embedding_mode": "pooled",
        "coverage": COVERAGE,
    }


def test_saturation_report_scores_the_scoreboard_rows(monkeypatch: Any) -> None:
    store = FakeStore()

    async def fake_loader(store: Any, tenant_id: str, document_id: str) -> InsightRows:
        return insight_rows()

    monkeypatch.setattr(runner, "load_insight_rows", fake_loader)
    out = asyncio.run(runner._saturation_report(store, "t1", "d1", COVERAGE))
    scoreboard = out["scoreboard"]
    assert scoreboard["manifest"]["reason_code"] == "no_plan"
    assert scoreboard["concept_recall"]["value"] is None
    assert scoreboard["concept_recall"]["reason_code"] == "no_golden_book"
    assert scoreboard["minimum_cover"]["reason_code"] == "no_plan"
    # The graph concept names ride the entity read and key the prototypes.
    assert out["concepts_prototyped"] == 2
    assert scoreboard["richness"]["n_concepts"] == 2


def test_saturation_report_uses_a_frozen_reference(monkeypatch: Any) -> None:
    store = FakeStore()

    async def fake_loader(store: Any, tenant_id: str, document_id: str) -> InsightRows:
        return insight_rows()

    monkeypatch.setattr(runner, "load_insight_rows", fake_loader)
    reference = IndexReference(
        format_version=FORMAT_VERSION,
        book_digest="sha",
        entries=(
            IndexEntry(key="k1", raws=("k1",), pages=(1,), parent=None),
            IndexEntry(key="zzz", raws=("zzz",), pages=(2,), parent=None),
        ),
        crossref_count=1,
        crossrefs=("q, see r",),
    )
    out = asyncio.run(runner._saturation_report(store, "t1", "d1", COVERAGE, reference=reference))
    recall = out["scoreboard"]["concept_recall"]
    assert recall["label"] == "index+KeyTerms frame recall"
    assert recall["value"] == 0.5
    assert recall["unmatched_list"] == ["zzz"]
    assert recall["unmatched_causes"]["crossrefs"] == 1


def test_main_happy_path_writes_json(monkeypatch: Any, tmp_path: Any, capsys: Any) -> None:
    pdf = tmp_path / "book.pdf"
    pdf.write_text("book bytes", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    stale_db = work / "saturation.duckdb"
    stale_wal = work / "saturation.duckdb.wal"
    stale_db.write_text("stale", encoding="utf-8")
    stale_wal.write_text("stale", encoding="utf-8")
    seen: dict[str, Any] = {}
    install_runner_fakes(monkeypatch, seen)

    code = runner.main(["--pdf", str(pdf), "--work-dir", str(work), "--json"])

    assert code == 0
    assert not stale_db.exists() and not stale_wal.exists()
    plan, db_name, parser, host = seen["arm"]
    assert (plan, db_name, parser, host) == (True, "saturation.duckdb", "pypdf", None)
    # The pooled pin lands on the existing embedding key, default off.
    assert seen["cfg"]["embedding"]["late_chunking"] is False
    assert seen["pdf"] == str(pdf)
    assert seen["dsn"] == "unused.duckdb"
    assert seen["ollama"] is True
    assert seen["store"].closed is True
    out = json.loads(capsys.readouterr().out)
    assert out["ran"] is True
    assert out["status"] == "success"
    assert out["embedding_mode"] == "pooled"
    assert out["report"]["chunks_with_vectors"] == 2


def test_main_prints_plain_lines(monkeypatch: Any, tmp_path: Any, capsys: Any) -> None:
    pdf = tmp_path / "book.pdf"
    pdf.write_text("book bytes", encoding="utf-8")
    seen: dict[str, Any] = {}
    install_runner_fakes(monkeypatch, seen)

    code = runner.main(["--pdf", str(pdf), "--work-dir", str(tmp_path)])

    assert code == 0
    out = capsys.readouterr().out
    assert "chunks with vectors: 2" in out
    assert "concepts prototyped: 2" in out
    assert "int8 fidelity:" in out
    assert "residual bands:" in out
    assert "saturation curve:" in out
    assert "policy table: None budget: None" in out
    assert "concept recall: None reason: no_golden_book" in out
    assert "minimum cover:" in out
    assert "richness p50:" in out


def test_main_scores_recall_from_a_frozen_reference(
    monkeypatch: Any, tmp_path: Any, capsys: Any
) -> None:
    pdf = tmp_path / "book.pdf"
    pdf.write_text("book bytes", encoding="utf-8")
    reference = IndexReference(
        format_version=FORMAT_VERSION,
        book_digest="sha",
        entries=(
            IndexEntry(key="k1", raws=("k1",), pages=(1,), parent=None),
            IndexEntry(key="zzz", raws=("zzz",), pages=(2,), parent=None),
        ),
        crossref_count=0,
        crossrefs=(),
    )
    frozen = tmp_path / "index.json"
    frozen.write_text(reference.to_json(), encoding="utf-8")
    seen: dict[str, Any] = {}
    install_runner_fakes(monkeypatch, seen)

    code = runner.main(
        [
            "--pdf",
            str(pdf),
            "--work-dir",
            str(tmp_path),
            "--index-reference",
            str(frozen),
            "--json",
        ]
    )

    assert code == 0
    out = json.loads(capsys.readouterr().out)
    recall = out["report"]["scoreboard"]["concept_recall"]
    assert recall["value"] == 0.5
    assert recall["matched"] == 1
    manifest = out["report"]["scoreboard"]["manifest"]
    assert manifest["reference_book_digest"] == "sha"
    assert manifest["reason_code"] == "no_plan"


def test_main_stops_on_a_bad_frozen_reference(monkeypatch: Any, tmp_path: Any, capsys: Any) -> None:
    pdf = tmp_path / "book.pdf"
    pdf.write_text("book bytes", encoding="utf-8")
    seen: dict[str, Any] = {}
    install_runner_fakes(monkeypatch, seen)
    frozen = tmp_path / "bad.json"
    frozen.write_text('{"format_version": "alien/9"}', encoding="utf-8")

    with pytest.raises(SystemExit) as exc:
        runner.main(
            ["--pdf", str(pdf), "--work-dir", str(tmp_path), "--index-reference", str(frozen)]
        )

    assert exc.value.code == 2
    assert "did not load" in capsys.readouterr().err


def test_main_reports_an_incomplete_ingest(monkeypatch: Any, tmp_path: Any, capsys: Any) -> None:
    pdf = tmp_path / "book.pdf"
    pdf.write_text("book bytes", encoding="utf-8")
    seen: dict[str, Any] = {}
    install_runner_fakes(monkeypatch, seen)
    seen["ingest_result"] = {"status": "partial", "errors": ["EmbeddingError: down"]}

    code = runner.main(["--pdf", str(pdf), "--work-dir", str(tmp_path)])

    assert code == 1
    assert "did not complete" in capsys.readouterr().err


def test_main_reports_a_result_without_coverage(
    monkeypatch: Any, tmp_path: Any, capsys: Any
) -> None:
    pdf = tmp_path / "book.pdf"
    pdf.write_text("book bytes", encoding="utf-8")
    seen: dict[str, Any] = {}
    install_runner_fakes(monkeypatch, seen)
    seen["ingest_result"] = {"status": "success"}

    code = runner.main(["--pdf", str(pdf), "--work-dir", str(tmp_path), "--json"])

    assert code == 1
    assert "did not complete" in capsys.readouterr().err


def test_main_passes_the_ollama_host_through(monkeypatch: Any, tmp_path: Any, capsys: Any) -> None:
    pdf = tmp_path / "book.pdf"
    pdf.write_text("book bytes", encoding="utf-8")
    seen: dict[str, Any] = {}
    install_runner_fakes(monkeypatch, seen)

    code = runner.main(
        ["--pdf", str(pdf), "--work-dir", str(tmp_path), "--ollama-host", "http://h:1"]
    )

    assert code == 0
    assert seen["arm"][3] == "http://h:1"


def _fake_book() -> tuple[str, list[Any], list[str]]:
    """Two pages: a glossary page and one chapter page mentioning a term."""
    bookmarks = [
        OutlineBookmark("Key Terms", 1, 0),
        OutlineBookmark("Chapter One Cells", 2, 0),
    ]
    texts = [
        "Key Terms\nosmosis\nthe transport of water through a membrane\n",
        "Chapter One Cells\nOsmosis moves water across the membrane.\n",
    ]
    return "digest", bookmarks, texts


def _budget_plan() -> Any:
    from corpus_kb.ingestion.strategies.textbook_plan import make_plan
    from corpus_kb.ingestion.strategies.textbook_roles import RoleLabel
    from corpus_kb.ingestion.strategies.textbook_toc import TocNode

    pages = ["p" * 400, "c" * 400, "q" * 400]
    nodes = [
        TocNode("Key Terms", 0, "bookmark", 1, 1, None, "osmosis\nwater through a wall"),
        TocNode("Cells", 0, "bookmark", 2, 2, None, "Osmosis is water transport."),
        TocNode("Drills", 0, "bookmark", 3, 3, None, "Osmosis review questions."),
    ]
    labels = [
        RoleLabel("key_terms", 0.99, False, False),
        RoleLabel("concept", 0.99, False, False),
        RoleLabel("exercises", 0.99, False, False),
    ]
    return make_plan("Book", "abc", pages, nodes, labels)


def test_pinned_budget_is_the_cover_deep_spend() -> None:
    from corpus_kb.ingestion.strategies.textbook_cover import (
        cover_spend,
        gloss_cover,
        pinned_budget,
    )

    plan = _budget_plan()
    assert gloss_cover(plan.nodes) == frozenset({0})
    assert pinned_budget(plan.nodes) == cover_spend(plan.nodes)
    assert pinned_budget(plan.nodes) == plan.nodes[0].est_tokens * 2


def test_pinned_budget_is_none_without_a_gloss_cover() -> None:
    from corpus_kb.ingestion.strategies.textbook_cover import pinned_budget
    from corpus_kb.ingestion.strategies.textbook_plan import make_plan
    from corpus_kb.ingestion.strategies.textbook_roles import RoleLabel
    from corpus_kb.ingestion.strategies.textbook_toc import TocNode

    plan = make_plan(
        "Book",
        "abc",
        ["x" * 400],
        [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
        [RoleLabel("concept", 0.99, False, False)],
    )
    assert pinned_budget(plan.nodes) is None
    assert pinned_budget([]) is None


def test_book_plan_and_reference_pins_the_budget(monkeypatch: Any) -> None:
    from corpus_kb.eval.textbook_plan_build import build_plan, demoted_plan_and_reference
    from corpus_kb.ingestion.strategies.textbook_cover import cover_spend

    sha, bookmarks, texts = _fake_book()
    monkeypatch.setattr(
        "corpus_kb.eval.textbook_plan_golden_dump.book_page_texts",
        lambda pdf: (sha, bookmarks, texts),
    )
    plan, reference = demoted_plan_and_reference(Path("book.pdf"), None)
    assert reference is None
    assert plan is not None and plan.budget_tokens is not None
    assert plan.budget_tokens == cover_spend(plan.nodes)
    base = build_plan("book", sha, texts, bookmarks)
    # Gloss rows keep their policy; some deep block demoted.
    assert [row.policy for row in plan.nodes if row.role == "key_terms"] == [
        row.policy for row in base.nodes if row.role == "key_terms"
    ]
    assert sum(row.policy == "deep" for row in plan.nodes) < sum(
        row.policy == "deep" for row in base.nodes
    )
