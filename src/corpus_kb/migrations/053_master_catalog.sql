-- ============================================================================
-- Migration 053: master catalog (study descriptions and real doc counts)
-- ============================================================================
-- Pg twin of duckdb 054. Adds research_projects.description and replaces
-- master_project_index. New columns go last so CREATE OR REPLACE VIEW accepts
-- the change. Additive only: no rollback mirror needed.

ALTER TABLE research_projects ADD COLUMN IF NOT EXISTS description TEXT;

CREATE OR REPLACE VIEW master_project_index AS
SELECT p.tenant_id,
       p.project_id,
       p.name,
       p.slug,
       (SELECT COUNT(*) FROM documents d
         WHERE d.tenant_id = p.tenant_id AND d.project_id = p.project_id) AS origin_doc_count,
       (SELECT COUNT(*) FROM project_claims c
         WHERE c.tenant_id = p.tenant_id AND c.project_id = p.project_id
           AND c.source_project_id <> p.project_id) AS claim_doc_count,
       (SELECT MAX(a.last_ts) FROM project_activity a
         WHERE a.tenant_id = p.tenant_id AND a.project_id = p.project_id) AS last_activity_ts,
       (SELECT COUNT(DISTINCT c.doc_id) FROM project_claims c
         WHERE c.tenant_id = p.tenant_id AND c.project_id = p.project_id) AS doc_count,
       (SELECT COUNT(*) FROM chunks k
         WHERE k.tenant_id = p.tenant_id
           AND k.doc_id IN (SELECT c.doc_id FROM project_claims c
                             WHERE c.tenant_id = p.tenant_id AND c.project_id = p.project_id)) AS chunk_count,
       (SELECT CAST(MIN(d.document_date) AS DATE) FROM documents d
         WHERE d.tenant_id = p.tenant_id
           AND d.doc_id IN (SELECT c.doc_id FROM project_claims c
                             WHERE c.tenant_id = p.tenant_id AND c.project_id = p.project_id)) AS date_min,
       (SELECT CAST(MAX(d.document_date) AS DATE) FROM documents d
         WHERE d.tenant_id = p.tenant_id
           AND d.doc_id IN (SELECT c.doc_id FROM project_claims c
                             WHERE c.tenant_id = p.tenant_id AND c.project_id = p.project_id)) AS date_max,
       p.description
FROM research_projects p;
