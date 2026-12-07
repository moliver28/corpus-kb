# DuckDB FTS index survival and rebuild cost (design F5(g), measured)

Moving-parts program (end-user-laziness design, section 6 F5(g)). The
question: does `PRAGMA create_fts_index` survive a close and a reopen on
DuckDB 1.5.6, and how long does a rebuild take at 10 thousand and at
100 thousand rows? The answer decides whether
`DuckDbRagBackend.initialize` must rebuild on the start path.

## Answer

The index SURVIVES a close and a reopen on DuckDB 1.5.6. The
`fts_main_<table>` schema and its `match_bm25` macro live in the
database file; a reopened connection answers bm25 queries without
recreating anything. The rebuild therefore moves behind a stamp:
`initialize` skips it while the stored row count matches the live count
(`storage/rag_fts_stamp.py`, `ensure_fts_index`), and rebuilds plus
restamps whenever the count changed (a start after a `delete_source`).
`ingest` skips the stamp check: it rebuilds and restamps on every call,
so a same-count replacement cannot keep stale index terms.

## Numbers

Measured 2026-12-05, DuckDB 1.5.6, Windows reference laptop, one fresh
scratch file per size, synthetic keyword rows:

| Rows | Rebuild seconds | First bm25 query after reopen |
|---|---|---|
| 10,000 | 0.14 | 41.4 ms |
| 100,000 | 1.13 | 110.2 ms |

## Protocol

1. Fresh `.duckdb` file; `LOAD fts`; create the `rag_nodes`-shaped
   table; insert N rows.
2. Time `PRAGMA create_fts_index('rag_nodes', 'node_id', 'text',
   overwrite=1)`.
3. Close the connection. Reopen. `LOAD fts` (per-connection). Probe
   `fts_main_rag_nodes.match_bm25(node_id, 'search')` without any
   recreate. The probe returned 3 scored rows at both sizes.

## Caveats

- The macro needs `LOAD fts` per connection. `ensure_fts_index` runs it
  on both the skip and the rebuild path; a no-op when loaded.
- The stamp is one runtime table (`rag_fts_stamp`), created lazily, one
  row per rag table (row count + rebuilt_at). The rag table is
  backend-private and the store is single-writer, so a count match means
  unchanged at start. A delete changes the row count, so the next start
  rebuilds. `ingest` skips the stamp check: it rebuilds and restamps on
  every call, so a same-count replacement rewrites the index terms.
- Start-path savings at the shipped default (0.14 s at 10k) are real
  but small; the win grows with corpus size (1.13 s at 100k) and with
  every unnecessary overwrite rebuild removed from the user's start.

Test pins: `tests/test_duckdb_rag.py` (skip-when-unchanged,
rebuild-when-changed, same-count-reingest-rebuilds,
reopen-skips-and-lexical-works).
