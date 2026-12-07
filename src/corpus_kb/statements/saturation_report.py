"""Saturation report builders (athena spec op 1) — clustering + scopes.

Claim types are greedy-leader clusters at ``tau_dup``: the exact
``build_themes`` algorithm of ``research/release/consensus.py``,
reused, never re-implemented. Candidates ride in the caller's
deterministic row order, so members keep that order and member 0
carries the leader text. Everything here is pure over pre-fetched rows
plus their op-time vectors.
"""

from __future__ import annotations

import hashlib
from typing import Any

from corpus_kb.research.release.consensus import Candidate, build_themes

from . import saturation_math as sm

Row = dict[str, Any]

_TOP_CLUSTERS = 10


def cluster_rows(rows: list[Row], vectors: dict[int, list[float]], tau: float) -> list[list[int]]:
    """Greedy-leader clusters as row-index lists at one threshold."""
    candidates = [
        Candidate(
            run_id="saturation",
            label=str(rows[i].get("text", ""))[:80],
            definition=str(rows[i].get("text", "")),
            embedding=vectors[i],
            quote=str(rows[i].get("text", "")),
            unit_id=i,
            unit_text=str(rows[i].get("text", "")),
            candidate_id=str(rows[i].get("statement_id", "")),
        )
        for i in sorted(vectors)
    ]
    themes = build_themes(candidates, tau)
    return [[member.unit_id for member in theme.members] for theme in themes]


def doc_order(rows: list[Row]) -> tuple[list[str], dict[str, int]]:
    """First-appearance document order plus the id-to-index map."""
    docs: list[str] = []
    doc_index: dict[str, int] = {}
    for row in rows:
        doc = str(row.get("document_id", ""))
        if doc not in doc_index:
            doc_index[doc] = len(docs)
            docs.append(doc)
    return docs, doc_index


def doc_sets(
    rows: list[Row], clusters: list[list[int]], doc_index: dict[str, int]
) -> list[frozenset[int]]:
    """Document-index sets per cluster (the incidence data)."""
    return [
        frozenset(doc_index[str(rows[i].get("document_id", ""))] for i in members)
        for members in clusters
    ]


def scope_report(
    name: str, kind: str, rows: list[Row], vectors: dict[int, list[float]], tau: float
) -> dict[str, object]:
    """One scope's counts, coverage, verdict, CI, and sensitivity rows."""
    docs, doc_index = doc_order(rows)
    t = len(docs)
    report: dict[str, object] = {
        "scope_id": name,
        "kind": kind,
        "n_atoms": len(rows),
        "n_vectors_excluded": len(rows) - len(vectors),
        "documents": t,
        "verdict": "insufficient_data",
        "tentative": False,
        "verdict_stable": False,
        "note": "",
    }
    if t == 0:
        report["note"] = "No live statements in this scope."
        return report
    if not vectors:
        report["note"] = "No statement vectors. The embedder abstained."
        return report
    clusters = cluster_rows(rows, vectors, tau)
    sets = doc_sets(rows, clusters, doc_index)
    per_cluster = [len(s) for s in sets]
    k = len(clusters)
    q1, q2 = sm.q_counts(per_cluster)
    u = sum(per_cluster)
    coverage = sm.incidence_coverage(q1, q2, u, t)
    s_hat = sm.chao2_estimate(k, q1, q2, t)
    verdict, tentative = sm.scope_verdict(t, coverage)
    ci = sm.bootstrap_coverage_ci(sets, t) if verdict != "insufficient_data" else (0.0, 0.0)
    words = {verdict}
    sensitivity: list[dict[str, object]] = []
    for delta in sm.SENSITIVITY_DELTAS:
        shifted = cluster_rows(rows, vectors, round(tau + delta, 4))
        shifted_counts = [len(s) for s in doc_sets(rows, shifted, doc_index)]
        sq1, sq2 = sm.q_counts(shifted_counts)
        shifted_coverage = sm.incidence_coverage(sq1, sq2, sum(shifted_counts), t)
        shifted_verdict, _flag = sm.scope_verdict(t, shifted_coverage)
        words.add(shifted_verdict)
        sensitivity.append(
            {
                "tau": round(tau + delta, 4),
                "k": len(shifted),
                "q1": sq1,
                "q2": sq2,
                "verdict": shifted_verdict,
            }
        )
    if q1:
        note = "Singleton claim types remain. New material still adds kinds."
    else:
        note = "No singleton claim types remain. New kinds have stopped appearing."
    if tentative:
        note += " The interval is wide. Treat the verdict as tentative."
    report.update(
        {
            "k": k,
            "q1": q1,
            "q2": q2,
            "incidences": u,
            "coverage": round(coverage, 6),
            "ci_low": round(ci[0], 6),
            "ci_high": round(ci[1], 6),
            "s_hat_chao2": round(s_hat, 6),
            "unseen_share": round(sm.unseen_share(k, s_hat), 6),
            "singleton_share": round(q1 / k, 6) if k else 0.0,
            "sensitivity": sensitivity,
            "verdict": verdict,
            "tentative": tentative,
            "verdict_stable": len(words) == 1,
            "note": note,
        }
    )
    return report


def clusters_top(
    rows: list[Row], vectors: dict[int, list[float]], tau: float
) -> list[dict[str, object]]:
    """Top clusters by incidence desc; ties break by leader-text hash."""
    entries: list[tuple[int, str, list[int]]] = []
    for members in cluster_rows(rows, vectors, tau):
        leader = str(rows[members[0]].get("text", ""))
        docs = {str(rows[i].get("document_id", "")) for i in members}
        digest = hashlib.sha256(leader.encode("utf-8")).hexdigest()
        entries.append((-len(docs), digest, members))
    entries.sort(key=lambda entry: (entry[0], entry[1]))
    top: list[dict[str, object]] = []
    for _neg, _digest, members in entries[:_TOP_CLUSTERS]:
        leader_row = rows[members[0]]
        docs = {str(rows[i].get("document_id", "")) for i in members}
        top.append(
            {
                "leader_text": str(leader_row.get("text", "")),
                "first_seen_document": str(leader_row.get("document_id", "")),
                "incidence": len(docs),
                "is_singleton": len(docs) == 1,
            }
        )
    return top


def discovery_counts(
    rows: list[Row], vectors: dict[int, list[float]], tau: float, cap: int = 100
) -> list[dict[str, object]]:
    """Clusters first-seen per document, chronological, deterministic."""
    counts: dict[str, int] = {}
    order: list[str] = []
    for members in cluster_rows(rows, vectors, tau):
        doc = str(rows[members[0]].get("document_id", ""))
        counts[doc] = counts.get(doc, 0) + 1
        if doc not in order:
            order.append(doc)
    return [{"document_id": doc, "new_clusters": counts[doc]} for doc in order[:cap]]
