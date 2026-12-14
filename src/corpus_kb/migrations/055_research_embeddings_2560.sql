-- ============================================================================
-- Migration 055: parallel 2560-dim research vector columns (SYNC-09, D5)
-- ============================================================================
-- Adds nullable halfvec(2560) columns beside the existing vector(1024) plane
-- on research_units, research_exchanges, and embedding_cache. Never drops or
-- alters the 1024 columns, constraints, or indexes; pre-upgrade rows remain
-- readable on the 1024 plane while new writes populate 2560 and 1024.
--
-- halfvec(2560) is required on Postgres because pgvector HNSW caps plain
-- vector at 2000 dims and supports halfvec up to 4000 dims (migration 025
-- precedent). DuckDB mirror: migrations_duckdb/056_research_embeddings_2560.sql.
-- ============================================================================

ALTER TABLE research_units
    ADD COLUMN IF NOT EXISTS embedding_2560 halfvec(2560);

ALTER TABLE research_exchanges
    ADD COLUMN IF NOT EXISTS embedding_2560 halfvec(2560);

ALTER TABLE embedding_cache
    ADD COLUMN IF NOT EXISTS embedding_2560 halfvec(2560);

DO $$
BEGIN
    EXECUTE 'CREATE INDEX IF NOT EXISTS idx_research_units_hnsw_halfvec2560 '
            'ON research_units USING hnsw (embedding_2560 halfvec_cosine_ops) '
            'WITH (m = 16, ef_construction = 200)';
EXCEPTION WHEN OTHERS THEN
    RAISE WARNING 'Skipping idx_research_units_hnsw_halfvec2560: %', SQLERRM;
END $$;

DO $$
BEGIN
    EXECUTE 'CREATE INDEX IF NOT EXISTS idx_research_exchanges_hnsw_halfvec2560 '
            'ON research_exchanges USING hnsw (embedding_2560 halfvec_cosine_ops) '
            'WITH (m = 16, ef_construction = 200)';
EXCEPTION WHEN OTHERS THEN
    RAISE WARNING 'Skipping idx_research_exchanges_hnsw_halfvec2560: %', SQLERRM;
END $$;
