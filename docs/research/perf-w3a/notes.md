# Perf W3-a — DuckDB chunk-write batch rewrite: measured deltas

Wave 3 PR (hot path #4): `store_chunks_duckdb` probes chunk state with ONE
SELECT per document (`chunk_index IN (...)`), inserts new chunks with one
`executemany`, rewrites changed chunks with one set-based
`UPDATE ... FROM (VALUES ...)`. The two-scope FK wall (dependent-delete
pre-pass commits before any chunks rewrite) is preserved verbatim.

## Local before/after (this machine, degraded embed path — advisory only)

Three runs before (base `82597bbe`) and three runs after; each run's p50
over its samples; medians across runs. Files: `before-run{1,2,3}.json`,
`after-run{1,2,3}.json`, `summary.json`. Local numbers are advisory: the
bench rows are enforced only on the ubuntu reference leg.

| row | before median | after median | delta |
|---|---|---|---|
| `bench_ops_duckdb_chunk_write_p50_ms` | 1015.31 | 613.54 | -39.6% |
| `bench_ingest_doc_p50_ms` | 6146.35 | 5734.76 | -6.7% |

## Observed ubuntu CI samples (reference runner, 2 vCPU, Ollama down)

Pre-change samples on the same code family (W2-c branch, ci.yml runs
47445961653 at `df325a44` and 47438178973 at `a8c916e6`):

- `bench_ops_duckdb_chunk_write_p50_ms`: 234.59 (47445961653), 321.35 (47438178973)
- `bench_ingest_doc_p50_ms`: 97.11 (47445961653), 141.54 (47438178973)

## Ceiling derivation (rows lowered in this PR)

Per the program doc (harness-zero-drift-program.md, sub-ms amendment and
the W0-b 15-percent rule): seconds-scale row, ceiling = slowest observed
ubuntu CI sample x 1.19, never below any observed sample.

- `bench_ops_duckdb_chunk_write_p50_ms`: 396.0 -> 382.4
  (slowest observed sample 321.35 x 1.19 = 382.40)
- `bench_ingest_doc_p50_ms`: 244.1 -> 168.4
  (slowest observed sample 141.54 x 1.19 = 168.43)

After this PR's own ubuntu bench legs run, the rows are re-pinned to the
slowest POST-change observed sample x 1.19 (tighter, same rule).
