-- ============================================================================
-- Migration 056 (DuckDB): parallel 2560-dim research vector columns (SYNC-09)
-- ============================================================================
-- Mirror of migrations/055_research_embeddings_2560.sql. Translation per house
-- convention: halfvec(2560) -> FLOAT[2560]; HNSW indexes dropped (DuckDB runs
-- exact cosine scan). Never drops or alters the 1024-dim plane.
-- ============================================================================

ALTER TABLE research_units
    ADD COLUMN IF NOT EXISTS embedding_2560 FLOAT[2560];

ALTER TABLE research_exchanges
    ADD COLUMN IF NOT EXISTS embedding_2560 FLOAT[2560];

ALTER TABLE embedding_cache
    ADD COLUMN IF NOT EXISTS embedding_2560 FLOAT[2560];
