"""Personalized PageRank over a textbook section graph (pure stdlib).

One walk covers the book's own links: a seed section reaches the
concepts it mentions, every other section that mentions those concepts,
and the earlier sections its ``DEPENDS_ON`` edges point at. Seeds are
the sections of the top fused candidates, weighted by fused rank
(position one weighs most). The walk is a directed personalized
PageRank with damping 0.85 that stops at 20 iterations or at an L1
residual below 1e-6, whichever comes first. Node order is sorted, so
the same graph and seeds always produce the same scores.

Section scores are normalized by the largest section score, so they
sit in zero to one. A row's boosted score is its fused score times
(1 + 0.5 * walk score): the fused ranking stays the base, and the
walk moves candidates that sit in the book's link structure. Pure
functions only: no I/O, no clock, no randomness.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

DAMPING = 0.85
MAX_ITERATIONS = 20
RESIDUAL = 1e-6
BOOST_WEIGHT = 0.5


@dataclass(frozen=True)
class SectionGraph:
    """One book's link structure over section and concept nodes.

    ``mentions`` holds ``(section, concept)`` pairs; ``depends`` holds
    ``(later section, earlier section)`` pairs. Ids are the stored
    entity ids, so sorting them gives one fixed node order.
    """

    sections: tuple[str, ...]
    mentions: tuple[tuple[str, str], ...]
    depends: tuple[tuple[str, str], ...]


def _edges(graph: SectionGraph) -> dict[str, list[tuple[str, float]]]:
    """The sorted out-edge table: each node's targets split evenly."""
    edges: dict[str, dict[str, float]] = {}
    for source, target in sorted(set(graph.mentions)):
        edges.setdefault(source, {})[target] = 1.0
        edges.setdefault(target, {})[source] = 1.0
    for source, target in sorted(set(graph.depends)):
        edges.setdefault(source, {})[target] = 1.0
    return {
        node: [(target, 1.0 / len(targets)) for target in sorted(targets)]
        for node, targets in edges.items()
    }


def _iterate(
    nodes: list[str],
    transition: dict[str, list[tuple[str, float]]],
    seed_mass: dict[str, float],
) -> dict[str, float]:
    """Run the damping loop until the residual or the iteration cap."""
    rank = {node: seed_mass.get(node, 0.0) for node in nodes}
    for _ in range(MAX_ITERATIONS):
        nxt = {node: (1.0 - DAMPING) * seed_mass.get(node, 0.0) for node in nodes}
        for node in nodes:
            flow = rank[node]
            if flow == 0.0:
                continue
            share = DAMPING * flow
            for target, weight in transition.get(node, ()):
                nxt[target] += share * weight
        residual = sum(abs(nxt[node] - rank[node]) for node in nodes)
        rank = nxt
        if residual < RESIDUAL:
            break
    return rank


def walk(graph: SectionGraph, seeds: dict[str, float]) -> dict[str, float]:
    """Run the walk and return each section's normalized score.

    Seeds map section ids to positive weights; they are normalized to
    sum to one. A seed that names no section in the graph is dropped.
    An empty graph or no valid seed returns an empty dict, which the
    caller treats as "no boost". Every node passes its rank along its
    out-edges, split evenly when several leave one node; a node with
    no out-edges keeps its rank and passes nothing on.
    """
    known = set(graph.sections)
    live = {node: weight for node, weight in seeds.items() if weight > 0 and node in known}
    total = sum(live.values())
    if total <= 0 or not graph.sections:
        return {}
    seed_mass = {node: weight / total for node, weight in live.items()}
    transition = _edges(graph)
    nodes = sorted(set(graph.sections) | set(transition))
    rank = _iterate(nodes, transition, seed_mass)
    scores = {node: rank[node] for node in graph.sections}
    largest = max(scores.values(), default=0.0)
    if largest <= 0.0:
        return {}
    return {node: score / largest for node, score in scores.items()}


def boost(
    fused: Sequence[tuple[str | None, float]],
    graph: SectionGraph,
    id_by_path: dict[str, str],
) -> list[float]:
    """Rescore fused ``(section path or None, score)`` rows by the walk.

    ``fused`` arrives in fused order; position one weighs most in the
    seeds. Each row's section walk score lifts its fused score by
    ``(1 + 0.5 * walk)``. Returns one boosted score per input row, in
    input order; the caller sorts its rows. A row with no section path
    keeps its fused score unchanged.
    """
    seeds: dict[str, float] = {}
    for position, (path, _score) in enumerate(fused):
        section = id_by_path.get(path) if path is not None else None
        if section is not None:
            seeds[section] = seeds.get(section, 0.0) + 1.0 / (position + 1)
    scores = walk(graph, seeds)
    rescored: list[float] = []
    for path, score in fused:
        section = id_by_path.get(path) if path is not None else None
        walk_score = scores.get(section, 0.0) if section is not None else 0.0
        rescored.append(score * (1.0 + BOOST_WEIGHT * walk_score))
    return rescored
