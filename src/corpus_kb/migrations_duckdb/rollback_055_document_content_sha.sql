-- Rollback of DuckDB migration 055 (document_content_sha, SYNC-04 / D1).
-- Pair of migrations/rollback_054_document_content_sha.sql.

DROP TABLE IF EXISTS document_content_sha;
