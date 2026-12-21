"""Belief SQL statements (split out of ``store.py`` at the size ceiling).

The rebuild scan, the two write arms, and the read pages. Kept together
so the DuckDB-safe write shape (update in place, never upsert an existing
row) is documented beside the SQL it explains.
"""

from __future__ import annotations

SCAN_SQL = """
-- Live-set policy (#635): FILTERED — superseded rows are kept in the
-- scan (the history stays provanceable in belief_revisions) but the
-- rebuild discounts their weight to a quarter (rebuild.py), so a
-- superseded claim can never drive a posterior on its own.
SELECT s.statement_id::text, s.text, s.template_id, s.confidence,
       s.exchange_id, s.superseded_by::text, s.observed_at, s.entities,
       EXISTS (
           SELECT 1 FROM statement_conflicts c
           WHERE c.tenant_id = s.tenant_id
             AND c.verdict = 'conflict'
             AND (c.statement_a_id = s.statement_id OR c.statement_b_id = s.statement_id)
       ) AS conflicted
FROM statements s
WHERE s.tenant_id = $1
ORDER BY s.observed_at ASC, s.statement_id
LIMIT 2000
"""

UPSERT_BELIEF_SQL = """
INSERT INTO beliefs (
    tenant_id, subject, relation, object, alpha, beta,
    evidence_count, era_count, prior_strength, updated_at
) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, NOW())
ON CONFLICT (tenant_id, subject, relation, object) DO UPDATE SET
    alpha = EXCLUDED.alpha, beta = EXCLUDED.beta,
    evidence_count = EXCLUDED.evidence_count, era_count = EXCLUDED.era_count,
    prior_strength = EXCLUDED.prior_strength, updated_at = NOW()
RETURNING belief_id::text
"""

# The rebuild's in-place arm. DuckDB runs ON CONFLICT DO UPDATE as a
# delete+insert, and its FK check refuses that delete while
# belief_revisions rows reference the belief, so an existing row is
# updated (never deleted) and the insert runs only for a new key.
# RETURNING on this UPDATE is a second DuckDB trap: any RETURNING turns
# the update into the same refused delete+insert, so the id is re-read.
UPDATE_BELIEF_SQL = """
UPDATE beliefs
SET alpha = $2, beta = $3, evidence_count = $4, era_count = $5,
    prior_strength = $6, updated_at = NOW()
WHERE tenant_id = $1 AND subject = $7 AND relation = $8 AND object = $9
"""

SELECT_BELIEF_ID_SQL = """
SELECT belief_id::text FROM beliefs
WHERE tenant_id = $1 AND subject = $2 AND relation = $3 AND object = $4
"""

CURRENT_SQL = """
SELECT belief_id::text AS belief_id, subject, relation, object, alpha, beta,
       evidence_count, era_count, updated_at
FROM beliefs
WHERE tenant_id = $1
  AND ($2::text IS NULL OR subject = $2)
ORDER BY updated_at DESC, belief_id
LIMIT $3
"""

TIMELINE_SQL = """
SELECT stance, weight, observed_at
FROM belief_revisions
WHERE tenant_id = $1 AND belief_id = $2::uuid
ORDER BY observed_at ASC, revision_id
"""
