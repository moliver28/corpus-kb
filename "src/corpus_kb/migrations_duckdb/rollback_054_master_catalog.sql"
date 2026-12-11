-- ============================================================================
-- Rollback 054 (DuckDB twin): restore the develop master_project_index view
-- ============================================================================
-- The research_projects.description column stays. It is additive and harmless.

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
         WHERE a.tenant_id = p.tenant_id AND a.project_id = p.project_id) AS last_activity_ts
FROM research_projects p;
