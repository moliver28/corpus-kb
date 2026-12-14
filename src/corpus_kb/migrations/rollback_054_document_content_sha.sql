-- Rollback of migration 054 (document_content_sha, SYNC-04 / D1).
-- Drops the content-identity side table and its index; documents.file_hash
-- and ingest dedupe stay untouched.

DROP TABLE IF EXISTS document_content_sha;
