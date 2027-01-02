"""Level-frontier BFS and traversal SQL shared by the SQL graph stores.

Both builders expand only the current frontier at each level and carry the
visited set, so cost is proportional to nodes plus edges, never to the
number of walks. Each level reads at most ``work_budget`` relation rows,
which bounds pathological dense graphs.
"""

from __future__ import annotations

from corpus_kb.errors import ValidationError

# The HTTP/MCP handler ceiling for ``bfs``.
MAX_BFS_DEPTH = 8
# Direct store calls keep the older wider guard so a store is never asked
# to recurse without any bound.
MAX_STORE_BFS_DEPTH = 25
# Rows read per expansion level (also caps the visited set for BFS).
DEFAULT_WORK_BUDGET = 10_000

_FRONTIER_CTE = """
WITH RECURSIVE walk (depth, frontier, visited) AS (
    SELECT 0 AS depth,
           ARRAY[s.entity_id::text] AS frontier,
           ARRAY[s.entity_id::text] AS visited
    FROM entities s
    WHERE s.tenant_id = $1 AND s.entity_id::text = $2
  UNION ALL
    SELECT w.depth + 1,
           COALESCE(level_next.next_nodes, ARRAY[]::text[]),
           w.visited || COALESCE(level_next.next_nodes, ARRAY[]::text[])
    FROM walk w
    CROSS JOIN LATERAL (
        SELECT ARRAY_AGG(DISTINCT capped.eid) AS next_nodes
        FROM (
            SELECT nb.entity_id::text AS eid
            FROM unnest(w.frontier) AS f(eid)
            JOIN relations r ON r.tenant_id = $1
              AND (r.source_entity_id::text = f.eid
                   OR r.target_entity_id::text = f.eid)
            {relation_filter}
            JOIN entities nb ON nb.tenant_id = $1
              AND nb.entity_id::text = CASE
                    WHEN r.source_entity_id::text = f.eid
                        THEN r.target_entity_id::text
                    ELSE r.source_entity_id::text
                  END
              {entity_filter}
            WHERE NOT nb.entity_id::text = ANY(w.visited)
            LIMIT $4
        ) capped
    ) level_next
    WHERE w.depth < $3
      {frontier_guards}
)
"""

_BFS_SELECT = """
SELECT w.depth AS depth, f.eid AS eid
FROM walk w
CROSS JOIN LATERAL unnest(w.frontier) AS f(eid)
ORDER BY w.depth ASC, f.eid ASC
"""

AGE_BFS_NEIGHBORS = """
MATCH (a:Entity)-[r:REL]-(b:Entity)
WHERE a.entity_id IN $frontier AND a.tenant_id = $tenant_id
  AND b.tenant_id = $tenant_id AND r.tenant_id = $tenant_id
  AND NOT b.entity_id IN $visited
RETURN DISTINCT b.entity_id AS eid
LIMIT {budget}
"""

_TRAVERSE_SELECT = """
SELECT w.depth AS depth,
       nb.entity_id::text AS entity_id,
       nb.name AS name,
       nb.entity_type AS entity_type,
       nb.metadata::text AS metadata
FROM walk w
CROSS JOIN LATERAL unnest(w.frontier) AS f(eid)
JOIN entities nb ON nb.tenant_id = $1 AND nb.entity_id::text = f.eid
WHERE w.depth >= 1
ORDER BY depth ASC, name ASC, entity_id ASC
LIMIT {limit}
"""


def parse_bfs_depth(max_depth: object, ceiling: int = MAX_BFS_DEPTH) -> int:
    """Validate a BFS depth and return it as an int."""
    if isinstance(max_depth, bool) or not isinstance(max_depth, (int, str)):
        raise ValidationError(f"max_depth must be an integer, got {max_depth!r}")
    try:
        depth = int(max_depth)
    except ValueError as exc:
        raise ValidationError(f"max_depth must be an integer, got {max_depth!r}") from exc
    if not 1 <= depth <= ceiling:
        raise ValidationError(f"max_depth must be between 1 and {ceiling}, got {depth}")
    return depth


def bfs_sql(
    max_depth: int,
    tenant_id: str,
    entity_id: str,
    work_budget: int = DEFAULT_WORK_BUDGET,
) -> tuple[str, list[object]]:
    """Render the level-frontier BFS query.

    Param order: $1 tenant_id, $2 start entity_id, $3 max_depth,
    $4 per-level work budget. Rows carry ``(depth, eid)`` at each node's
    minimal depth, ordered ``(depth, eid)``.
    """
    depth = parse_bfs_depth(max_depth, MAX_STORE_BFS_DEPTH)
    args: list[object] = [tenant_id, entity_id, depth, int(work_budget)]
    guards = "AND array_length(w.frontier, 1) > 0\n      AND array_length(w.visited, 1) < $4"
    cte = _FRONTIER_CTE.format(
        relation_filter="",
        entity_filter="",
        frontier_guards=guards,
    )
    return cte + _BFS_SELECT, args


def traverse_sql(
    max_depth: int,
    tenant_id: str,
    entity_id: str,
    relation_types: list[str] | None = None,
    entity_types: list[str] | None = None,
    limit: int = 100,
    work_budget: int = DEFAULT_WORK_BUDGET,
) -> tuple[str, list[object]]:
    """Render the bounded level-frontier traversal query.

    Param order: $1 tenant_id, $2 start entity_id, $3 max_depth, $4
    per-level work budget, then the optional relation-type and
    entity-type array params. Rows are ordered ``(depth, name,
    entity_id)``; the start node is never a row.
    """
    if int(max_depth) < 1:
        raise ValidationError(f"max_depth must be 1 or more, got {max_depth!r}")
    args: list[object] = [tenant_id, entity_id, int(max_depth), int(work_budget)]
    relation_param: str | None = None
    if relation_types:
        args.append(list(relation_types))
        relation_param = f"${len(args)}"
    entity_param: str | None = None
    if entity_types:
        args.append(list(entity_types))
        entity_param = f"${len(args)}"
    relation_filter = f"AND r.relation_type = ANY({relation_param})" if relation_param else ""
    entity_filter = f"AND nb.entity_type = ANY({entity_param})" if entity_param else ""
    cte = _FRONTIER_CTE.format(
        relation_filter=relation_filter,
        entity_filter=entity_filter,
        frontier_guards="AND array_length(w.frontier, 1) > 0",
    )
    return cte + _TRAVERSE_SELECT.format(limit=int(limit)), args
