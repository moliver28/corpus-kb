-- ============================================================================
-- Migration 055: content-identity side table document_content_sha (SYNC-04, D1)
-- ============================================================================
-- DuckDB mirror of pg 054. Translation rules (duckdb 000 header):
-- UUID -> VARCHAR; TIMESTAMPTZ stays; RLS omitted (gateway carries tenant
-- predicates). The doc_id FK is PLAIN (DuckDB cannot declare ON DELETE
-- actions; declared drift row fk/document_content_sha/doc_id —
-- storage.duckdb_cascade owns the delete action).
-- Rollback twin: rollback_055_document_content_sha.sql.

CREATE TABLE IF NOT EXISTS document_content_sha (
    doc_id VARCHAR NOT NULL PRIMARY KEY,
    tenant_id VARCHAR NOT NULL,
    content_sha VARCHAR(64) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (doc_id) REFERENCES documents(doc_id)
);

CREATE INDEX IF NOT EXISTS idx_document_content_sha_tenant_sha
    ON document_content_sha (tenant_id, content_sha);
