"""Issue #199 A/B: a question-context unit prefix vs the shipped turn prefix.

The shipped write path embeds each unit as ``turn_prefix + text``
(``research/chunking.py:build_context_prefix`` via
``projections/research/_embed_writes.py:turn_prefixes``). The issue proposes
also embedding the GOVERNING QUESTION with the turn, but only on a measured,
significant win.

This benchmark runs both arms over the labeled retrieval fixture (52 query
-> expected-exchange pairs): the same units, the same queries, and the same
embedder, so the question field is the only difference. Ranking is the
small-to-big shape: score every unit, keep each exchange's best unit, then
score the ranked exchange seqs with the U45 metric functions. The per-query
nDCG@10 rows go through ``eval.stats.compare_all`` -- the shared paired
stats with the Holm step-down correction -- and ``adoption_decision`` turns
its outcome into ``adopt`` / ``keep`` / ``insufficient_data``. Only a
corrected significant positive delta can adopt, so a tie or a missing
p-value (ranx extra absent) keeps the hard-coded prefix.

Live services required (Postgres + Ollama + the qwen3-embedding:4b model);
marked accordingly so CI without them skips with a named reason.
"""

from __future__ import annotations

import json
import math
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from research_db import TEST_TENANT

from corpus_kb.eval.scoring import QueryScore
from corpus_kb.eval.stats import PairOutcome, compare_all
from corpus_kb.projections.checkpoint import CheckpointManager
from corpus_kb.projections.dlq import DLQHandler
from corpus_kb.projections.event_reader import EventReader
from corpus_kb.projections.research._embed import ResearchEmbedder
from corpus_kb.projections.research_projection import ResearchProjection
from corpus_kb.rag.embedder import FakeEmbedder, OllamaEmbedder
from corpus_kb.research.chunking import build_context_prefix, speaker_label
from corpus_kb.research.conn import tenant_scope
from corpus_kb.research.eval_metrics import _mrr, _ndcg, _recall_k

pytestmark = [
    pytest.mark.requires_postgres,
    pytest.mark.requires_ollama,
    pytest.mark.ollama,
]

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "research"
TENANT = UUID(TEST_TENANT)
OLLAMA_URL = "http://localhost:11434"
EMBED_MODEL = "qwen3-embedding:4b"
EMBED_CONFIG = {
    "embedding": {
        "model": EMBED_MODEL,
        "base_url": OLLAMA_URL,
        "dimensions": 2560,
        "batch_size": 8,
    }
}
BASELINE = "turn_prefix"
TREATMENT = "question_prefix"
K = 10
DOC_TITLE = "retrieval_fixture"
SOURCE_TYPE = "interview"
PROJECT_LABEL = "question-prefix-benchmark"


@dataclass(frozen=True)
class _Unit:
    """One research unit plus the exchange context a prefix can carry."""

    text: str
    exchange_seq: int | None
    question: str | None
    prefix: str


def _ollama_up() -> bool:
    import socket

    try:
        with socket.create_connection(("localhost", 11434), timeout=2):
            return True
    except OSError:
        return False


def _model_present(model: str) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=5) as resp:
            tags = json.loads(resp.read().decode("utf-8"))
    except OSError:
        return False
    names = {str(tag.get("name", "")) for tag in tags.get("models", [])}
    return model in names or f"{model}:latest" in names


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


async def _ingest_fixture(pool) -> UUID:
    """Project the fixture with a fake embedder: structure only, no live calls."""
    from corpus_kb.domain.application import get_app
    from corpus_kb.handlers.research_handler import get_research_handler, reset_research_handler

    reset_research_handler()
    app = get_app()
    reader = EventReader(pool, app.mapper, app.recorder.events_table_name)
    embedder = ResearchEmbedder(pool, FakeEmbedder({"embedding": {"dimensions": 2560}}))
    projection = ResearchProjection(pool, CheckpointManager(pool), DLQHandler(pool), embedder)
    handler = get_research_handler(pool)

    workdir = Path(tempfile.mkdtemp(prefix="issue199-prefix-"))
    target = workdir / "retrieval_fixture.md"
    shutil.copyfile(FIXTURES / "retrieval_fixture.md", target)
    project = uuid4()
    result = await handler.ingest_transcript(TENANT, str(target), project_id=project)
    assert result["status"] == "success"
    assert result["n_exchanges"] == 26
    await projection.catch_up(reader)
    return project


async def _load_units(pool, project: UUID) -> list[_Unit]:
    """Every unit of the fixture with its exchange seq and governing question."""
    async with tenant_scope(pool, str(TENANT)) as conn:
        rows = await conn.fetch(
            """
            SELECT u.unit_id, u.seq, u.text, u.t_start,
                   e.seq AS exchange_seq, e.question_text,
                   s.raw_label, s.role, s.pseudonym
            FROM research_units u
            JOIN documents d ON d.doc_id = u.doc_id
            LEFT JOIN research_exchanges e ON e.exchange_id = u.exchange_id
            LEFT JOIN research_speakers s ON s.speaker_id = u.speaker_id
            WHERE u.tenant_id = $1 AND d.project_id = $2
            ORDER BY u.seq
            """,
            str(TENANT),
            str(project),
        )
    units: list[_Unit] = []
    for row in rows:
        label = str(row["raw_label"] or "unknown")
        role = str(row["role"]) if row["role"] is not None else None
        pseudonym = str(row["pseudonym"]) if row["pseudonym"] is not None else None
        timestamp = f"{float(row['t_start']):g}s" if row["t_start"] is not None else None
        prefix = build_context_prefix(
            project=PROJECT_LABEL,
            doc_title=DOC_TITLE,
            source_type=SOURCE_TYPE,
            speaker=speaker_label(label, role, pseudonym),
            timestamp=timestamp,
        )
        units.append(
            _Unit(
                text=str(row["text"]),
                exchange_seq=int(row["exchange_seq"]) if row["exchange_seq"] is not None else None,
                question=str(row["question_text"]) if row["question_text"] else None,
                prefix=prefix,
            )
        )
    return units


def _embed_text(unit: _Unit, *, with_question: bool) -> str:
    """The arm's embedder input: prefix (+ question field) + unit text."""
    prefix = unit.prefix
    if with_question and unit.question:
        prefix = f"{prefix} | Question: {unit.question}"
    return f"{prefix}\n{unit.text}" if prefix else unit.text


def _exchange_ranking(
    query_vector: list[float], units: list[_Unit], unit_vectors: list[list[float]]
) -> list[str]:
    """Rank exchanges by their best unit, seq as the deterministic tiebreaker."""
    best: dict[str, float] = {}
    for unit, vector in zip(units, unit_vectors, strict=True):
        if unit.exchange_seq is None:
            continue
        key = str(unit.exchange_seq)
        score = _cosine(query_vector, vector)
        if key not in best or score > best[key]:
            best[key] = score
    return sorted(best, key=lambda key: (-best[key], int(key)))


def _query_score(candidate: str, query: str, ranked: list[str], expected: int) -> QueryScore:
    relevant = frozenset({str(expected)})
    return QueryScore(
        candidate=candidate,
        query=query,
        recall_at_k=_recall_k(ranked, relevant, K),
        mrr=_mrr(ranked, relevant),
        ndcg_at_10=_ndcg(ranked, relevant),
        relevant=relevant,
        ranked=tuple(ranked),
    )


def adoption_decision(outcome: PairOutcome) -> str:
    """The issue's gate: adopt only on a corrected significant positive delta.

    A missing p-value (the ranx extra is absent, so only the sign test ran)
    can never adopt: the effect size is real but the significance claim is
    not available, so the honest answer is ``insufficient_data``.
    """
    if outcome.p_value is None:
        return "insufficient_data"
    return "adopt" if outcome.significant and outcome.delta > 0 else "keep"


@pytest.mark.filterwarnings("ignore:invalid escape sequence")
@pytest.mark.filterwarnings("ignore:unsafe cast from uint64 to int64")
async def test_question_context_prefix_gate(research_pool):
    if not _ollama_up():
        pytest.skip("Ollama not reachable")
    if not _model_present(EMBED_MODEL):
        pytest.skip(f"{EMBED_MODEL} is not pulled; the A/B needs real vectors")
    labels = json.loads((FIXTURES / "retrieval_fixture.labels.json").read_text(encoding="utf-8"))
    pairs = labels["pairs"]
    assert len(pairs) >= 50, "acceptance requires 50+ labeled pairs"

    project = await _ingest_fixture(research_pool)
    units = await _load_units(research_pool, project)
    assert units, "the fixture projected no units"

    embedder = OllamaEmbedder(EMBED_CONFIG)
    baseline_vectors = embedder.embed_batch([_embed_text(u, with_question=False) for u in units])
    treatment_vectors = embedder.embed_batch([_embed_text(u, with_question=True) for u in units])
    query_vectors = embedder.embed_batch([embedder.instruct(str(p["query"])) for p in pairs])
    for name, vectors in (("baseline", baseline_vectors), ("treatment", treatment_vectors)):
        assert all(any(v != 0.0 for v in vec) for vec in vectors), (
            f"the {name} arm got zero vectors; Ollama is degraded, not measured"
        )

    scores: dict[str, list[QueryScore]] = {BASELINE: [], TREATMENT: []}
    for pair, query_vector in zip(pairs, query_vectors, strict=True):
        expected = int(pair["expected_exchange_seq"])
        for arm, vectors in ((BASELINE, baseline_vectors), (TREATMENT, treatment_vectors)):
            ranked = _exchange_ranking(query_vector, units, vectors)
            scores[arm].append(_query_score(arm, str(pair["query"]), ranked, expected))

    outcomes = compare_all(scores, BASELINE, metric="ndcg")
    assert len(outcomes) == 1, "one challenger means one paired outcome"
    outcome = outcomes[0]
    decision = adoption_decision(outcome)

    def _mean(arm: str, metric: Callable[[QueryScore], float]) -> float:
        rows = scores[arm]
        return sum(metric(row) for row in rows) / len(rows)

    report = {
        "issue": 199,
        "fixture": "tests/fixtures/research/retrieval_fixture.md",
        "n_pairs": len(pairs),
        "n_units": len(units),
        "embedder": EMBED_MODEL,
        "arms": {
            arm: {
                "recall_at_10": _mean(arm, lambda row: row.recall_at_k),
                "mrr": _mean(arm, lambda row: row.mrr),
                "ndcg_at_10": _mean(arm, lambda row: row.ndcg_at_10),
            }
            for arm in (BASELINE, TREATMENT)
        },
        "paired": {
            "metric": outcome.metric,
            "delta": outcome.delta,
            "wins": outcome.wins,
            "losses": outcome.losses,
            "ties": outcome.ties,
            "method": outcome.method,
            "p_value": outcome.p_value,
            "significant": outcome.significant,
        },
        "decision": decision,
    }
    out = Path(tempfile.gettempdir()) / "issue199_question_prefix_benchmark.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(f"report: {out}")

    # Structural guards: a broken harness must not masquerade as a decision.
    assert [row.query for row in scores[BASELINE]] == [row.query for row in scores[TREATMENT]]
    assert scores[BASELINE][0].ranked, "the baseline ranked no exchange"
    assert _mean(BASELINE, lambda row: row.recall_at_k) > 0.0, "the baseline arm retrieved nothing"
