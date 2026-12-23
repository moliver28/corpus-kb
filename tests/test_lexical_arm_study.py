"""R5 lexical arm study tests (offline: no Postgres, no Ollama).

Pins the candidate arm registry, the shared ranked-children seam carrying
the arm through to SQL, the minimum-query gate, the compare_all/Holm
report shape, and the adopt-only-on-a-significant-win rule.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast
from uuid import UUID

import pytest

from corpus_kb.errors import ValidationError
from corpus_kb.research.lexical_arm import (
    BASELINE_ARM,
    LEXICAL_ARMS,
    resolve_lexical_arm,
    tsquery_expression,
)
from corpus_kb.research.lexical_study import (
    MIN_QUERIES,
    StudyQuery,
    evaluate_lexical_arms,
)
from corpus_kb.research.retrieval import ResearchQuery, ranked_children
from corpus_kb.research.retrieval_settings import RetrievalSettings

TENANT = UUID("00000000-0000-0000-0000-000000000001")
PROJECT = UUID("22222222-2222-2222-2222-222222222222")
HIT = "11111111-1111-1111-1111-111111111111"
MISS = "33333333-3333-3333-3333-333333333333"


def test_shipped_lexical_arm_registry_is_plainto_and_websearch() -> None:
    assert BASELINE_ARM == "plainto"
    assert set(LEXICAL_ARMS) == {"plainto", "websearch"}
    assert tsquery_expression("plainto", "$3") == "plainto_tsquery('english', $3)"
    assert tsquery_expression("websearch", "$3") == "websearch_to_tsquery('english', $3)"
    assert resolve_lexical_arm("websearch").name == "websearch"
    with pytest.raises(ValidationError, match="unknown lexical arm"):
        resolve_lexical_arm("phrase")


def test_research_query_carries_the_lexical_arm_default_and_override() -> None:
    default = ResearchQuery(query="grid", tenant_id=TENANT, project_id=PROJECT)
    assert default.lexical_arm == BASELINE_ARM
    chosen = ResearchQuery(
        query="grid",
        tenant_id=TENANT,
        project_id=PROJECT,
        lexical_arm="websearch",
    )
    assert chosen.lexical_arm == "websearch"


class _RecordingConn:
    def __init__(self) -> None:
        self.sql: list[str] = []

    async def execute(self, sql: str, *args: object) -> str:
        self.sql.append(sql)
        return "OK"

    async def fetch(self, sql: str, *args: object) -> list[dict[str, object]]:
        self.sql.append(sql)
        return []

    async def fetchrow(self, sql: str, *args: object) -> dict[str, object] | None:
        self.sql.append(sql)
        return None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[_RecordingConn]:
        yield self


class _RecordingPool:
    def __init__(self, conn: _RecordingConn) -> None:
        self._conn = conn

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[_RecordingConn]:
        yield self._conn


class _AbstainingEmbedder:
    async def embed_cached(self, tenant_id: object, text: str) -> list[float] | None:
        return None


async def _recorded_sql(lexical_arm: str) -> list[str]:
    conn = _RecordingConn()
    pool = _RecordingPool(conn)
    query = ResearchQuery(
        query="full-text search",
        tenant_id=TENANT,
        project_id=PROJECT,
        k=3,
        rerank=False,
        include_exchange_children=False,
        lexical_arm=lexical_arm,
    )
    await ranked_children(
        cast("Any", pool),
        cast("Any", _AbstainingEmbedder()),
        query,
        retrieval_settings=RetrievalSettings(),
    )
    return conn.sql


async def test_ranked_children_emits_each_lexical_arm_through_the_seam() -> None:
    baseline_sql = await _recorded_sql("plainto")
    websearch_sql = await _recorded_sql("websearch")
    assert any("plainto_tsquery" in sql for sql in baseline_sql)
    assert not any("websearch_to_tsquery" in sql for sql in baseline_sql)
    assert any("websearch_to_tsquery" in sql for sql in websearch_sql)
    assert not any("plainto_tsquery" in sql for sql in websearch_sql)


def _queries(count: int) -> list[StudyQuery]:
    return [
        StudyQuery(query=f"study query {index}", relevant=frozenset({HIT}))
        for index in range(count)
    ]


def _patch_ranker(monkeypatch: pytest.MonkeyPatch, rankings: dict[str, list[str]]) -> None:
    async def fake_ranked_children(
        store: object,
        embedder: object,
        query: ResearchQuery,
        *,
        retrieval_settings: object = None,
    ) -> list[dict[str, object]]:
        return [
            {"chunk_id": chunk_id, "text": "", "doc_id": "", "score": 1.0}
            for chunk_id in rankings[query.lexical_arm]
        ]

    monkeypatch.setattr(
        "corpus_kb.research.lexical_study_rank.ranked_children",
        fake_ranked_children,
    )


def _patch_p(monkeypatch: pytest.MonkeyPatch, by_metric: dict[str, float]) -> None:
    def fake_p(
        query_scores: object, baseline: str, challenger: str, metric: str, k: int | None
    ) -> float:
        return by_metric.get(metric, 0.5)

    monkeypatch.setattr("corpus_kb.eval.stats._ranx_p_value", fake_p)


async def test_significant_reproducible_win_is_adopted(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_ranker(monkeypatch, {"plainto": [MISS, HIT], "websearch": [HIT, MISS]})
    _patch_p(monkeypatch, {"ndcg": 0.01})
    result = await evaluate_lexical_arms(
        cast("Any", None),
        cast("Any", None),
        _queries(30),
        tenant_id=TENANT,
        project_id=PROJECT,
        k=10,
    )
    assert result.status == "success"
    assert result.adopted == "websearch"
    primary = {outcome.challenger: outcome for outcome in result.outcomes}
    assert primary["websearch"].significant is True
    assert primary["websearch"].delta > 0
    assert primary["websearch"].wins == 30
    assert primary["websearch"].losses == 0
    assert primary["websearch"].ties == 0
    assert set(result.metric_outcomes) == {"ndcg", "recall", "mrr"}
    by_name = {arm.name: arm for arm in result.arms}
    assert by_name["websearch"].ndcg_at_10 == 1.0
    assert by_name["plainto"].ndcg_at_10 < 1.0


async def test_fewer_than_thirty_queries_is_insufficient_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def must_not_rank(*args: object, **kwargs: object) -> list[dict[str, object]]:
        raise AssertionError("the study must refuse before ranking any query")

    monkeypatch.setattr("corpus_kb.research.lexical_study_rank.ranked_children", must_not_rank)
    result = await evaluate_lexical_arms(
        cast("Any", None),
        cast("Any", None),
        _queries(MIN_QUERIES - 1),
        tenant_id=TENANT,
        project_id=PROJECT,
    )
    assert result.status == "insufficient_data"
    assert result.adopted is None
    assert result.reason is not None and str(MIN_QUERIES) in result.reason
    assert result.arms == ()


async def test_sign_test_fallback_reports_effect_sizes_without_adopting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_ranker(monkeypatch, {"plainto": [MISS, HIT], "websearch": [HIT, MISS]})
    monkeypatch.setattr("corpus_kb.eval._ranx.ranx_available", lambda: False)
    result = await evaluate_lexical_arms(
        cast("Any", None),
        cast("Any", None),
        _queries(30),
        tenant_id=TENANT,
        project_id=PROJECT,
    )
    assert result.status == "insufficient_data"
    assert result.adopted is None
    assert result.reason is not None and "sign test" in result.reason
    assert result.outcomes
    assert all(outcome.method.startswith("sign test") for outcome in result.outcomes)
    assert result.outcomes[0].delta > 0
    assert result.outcomes[0].significant is False


async def test_nominal_difference_below_the_corrected_bar_is_not_adopted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_ranker(monkeypatch, {"plainto": [MISS, HIT], "websearch": [HIT, MISS]})
    _patch_p(monkeypatch, {"ndcg": 0.5})
    result = await evaluate_lexical_arms(
        cast("Any", None),
        cast("Any", None),
        _queries(30),
        tenant_id=TENANT,
        project_id=PROJECT,
    )
    assert result.status == "no_significant_winner"
    assert result.adopted is None
    assert result.outcomes[0].significant is False


async def test_duplicate_query_text_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    queries = _queries(30)
    duplicated = [*queries[:-1], StudyQuery(query=queries[0].query, relevant=queries[0].relevant)]
    with pytest.raises(ValidationError, match="duplicate"):
        await evaluate_lexical_arms(
            cast("Any", None),
            cast("Any", None),
            duplicated,
            tenant_id=TENANT,
            project_id=PROJECT,
        )


def test_result_to_dict_is_json_serializable() -> None:
    from corpus_kb.research.lexical_study import ArmMetrics, LexicalStudyResult

    result = LexicalStudyResult(
        status="no_significant_winner",
        queries=30,
        k=10,
        alpha=0.05,
        min_queries=MIN_QUERIES,
        baseline=BASELINE_ARM,
        arms=(ArmMetrics("plainto", 30, 0.5, 0.5, 0.5),),
    )
    payload = result.to_dict()
    assert payload["status"] == "no_significant_winner"
    assert json.loads(json.dumps(payload))["baseline"] == BASELINE_ARM
