-- ============================================================================
-- Migration 054: content-identity side table document_content_sha (SYNC-04, D1)
-- ============================================================================
-- Stores the SHA-256 of extracted document text, one row per document, outside
-- the documents table so documents.file_hash hash-first dedupe stays untouched
-- and DuckDB can update content hashes without rewriting referenced documents
-- rows. Rollback twin: rollback_054_document_content_sha.sql.

CREATE TABLE IF NOT EXISTS document_content_sha (
    doc_id UUID NOT NULL PRIMARY KEY,
    tenant_id UUID NOT NULL,
    content_sha VARCHAR(64) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (doc_id) REFERENCES documents(doc_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_document_content_sha_tenant_sha
    ON document_content_sha (tenant_id, content_sha);

-- ----------------------------------------------------------------------------
-- RLS: tenant isolation (migration 048 policy pattern, ENABLE + FORCE,
-- DROP POLICY IF EXISTS for idempotent re-apply).
-- ----------------------------------------------------------------------------

DO $$
BEGIN
    ALTER TABLE document_content_sha ENABLE ROW LEVEL SECURITY;
    DROP POLICY IF EXISTS document_content_sha_tenant_isolation ON document_content_sha;
    CREATE POLICY document_content_sha_tenant_isolation ON document_content_sha
        USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID)
        WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::UUID);
    ALTER TABLE document_content_sha FORCE ROW LEVEL SECURITY;
END
$$;
