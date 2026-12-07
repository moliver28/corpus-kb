# Perf W3-c — graph batch pushdown: measured deltas

Wave 3 PR (hot path #6): `PostgresGraphStore.batch_add_entities`/
`batch_add_relations` and `DuckDbGraphStore.batch_add_*` become set-based
(one unnest INSERT per batch call); the ABC base defaults stay per-item
(MCP graph tools call the interface). AGE work is maintenance-only: a
per-acquisition `search_path` sentinel carries the loaded-extension
session state (steady state 3 → 1 round trips per call); the tenant GUC
still resets on release.

## Files

- `src/corpus_kb/storage/graph_batch_sql.py` (new): the shared renderer —
  engine INSERT statements plus the dedup keys, first-wins split and the
  per-input id mapping both stores share (invariant 10: the parity core
  cannot drift). Housed beside `graph_sql.py` rather than inside it:
  `graph_sql.py` and the two store files sit at their `max_file_lines`
  ceilings and this PR lowers no baseline row except the graph_batch one.
- `src/corpus_kb/storage/graph_store_batch.py` (new): Postgres bodies
  (`unnest` FROM-list + no-op `DO UPDATE` conflict arm, `ingest_batch`
  mirror; RETURNING answers every distinct key in one statement).
- `src/corpus_kb/storage/duckdb_store_batch.py` (new): DuckDB bodies
  (`INSERT ... SELECT unnest ... DO NOTHING`, one tx scope per batch,
  one batched fetch for the keys the INSERT skipped — stored rows are
  never rewritten, the 1.5 UPDATE wall) plus the DuckDB skip fetches.
- `graph_store.py` / `duckdb_store.py`: the two overrides bind as
  methods (the files sit at their ceilings; docstring room was made in
  the same edit).
- `age_graph_store.py`: a per-acquisition `search_path` sentinel. One
  probe statement reads `search_path` (ag_catalog persists per physical
  connection across releases) and sets the tenant GUC in the same round
  trip; a set-up session skips `LOAD 'age'` + search_path entirely
  (steady state 3 → 1 round trips per call). The tenant GUC still resets
  on release (pinned lifecycle test green unmodified).

## Loop semantics preserved (measured, both engines)

Old loops read first, then mirrored: dedupe keys, first-occurrence
wins, returned ids in input order, NULL handling, the final fallback to
the input id. One repeated-key and one NULL-key case walked old vs new
on live engines:

- entities, repeated key: across batches and inside one batch the
  stored id is answered and one row is kept (DuckDB batch tests + PG
  probe case A/B).
- relations, NULL chunk_id: equal triples stay DISTINCT rows on both
  paths (the unique index keeps NULLs apart cross-statement on both
  engines). DuckDB additionally dedups equal keys INSIDE one statement
  (probed on 1.5.6: two identical NULL-key rows in one INSERT land
  once), so the first row of each NULL key rides the batch statement
  and the duplicates ride the per-item `add_relation` path — each still
  lands as its own row (batch test `batched[0] != batched[1]` + PG probe
  case C: 2 rows, 2 distinct ids).
- chunk-keyed duplicate: collapses to one row, both answers are the
  stored id (batch test + PG probe case D).
- fresh rows answer their own input ids, in order (PG probe case E).
- empty batch answers `[]` (unchanged base contract).

The probes: a live-Postgres probe on a throwaway tenant (cleaned up)
and two DuckDB scratch-file probes (SQL shapes + same-transaction
conflict resolution) — both PASS; outputs summarized here, scratch
files deleted with their temp dirs.

## Local before/after (this machine, advisory only)

Three runs before (base `6faf8e20`) and three after; each run's p50
over its 5 samples; medians across runs. Files: `before-run{1,2,3}.json`,
`after-run{1,2,3}.json`, `summary.json`. The windows temp FS is the
known pathological surface for these probes (CI skips them on windows);
the ubuntu reference leg decides.

| row | before median | after median | delta |
|---|---|---|---|
| `bench_ops_graph_batch_p50_ms` | 20108.46 | 13503.13 | -32.8% |

## Observed ubuntu CI samples (reference runner, pre-change family)

- 5178.40 ms — run 47477371907 (W3-a final run, `47477371907`)
- 3606.51 ms — run 47479985448 (W3-b run 2)
- 3056.01 ms — run 47483711708 (W3-b final run, current base)

The probe swings widely between reference runs (about 70% between the
slowest and fastest of the three), so per the W0-b precedent the
ceiling keys off the SLOWER of the observed post-change samples.

## Ceiling derivation (row lowered in this PR)

Per the program doc: the row moves down in the PR that speeds the
measured path, pinned to the slowest POST-change ubuntu sample x 1.19,
rounded up, never below any observed post-change sample. The current
5400.0 ceiling stayed for the first two CI runs (an interim
pre-change-derived pin would be 6162.3 — a raise, which the ratchet
forbids); this PR carries two post-change ubuntu samples now:

- 819.0844 ms — run 47513045651 (artifact `bench-ops-report-ubuntu-latest`)
- 814.4517 ms — run 47516700826 (artifact `bench-ops-report-ubuntu-latest`)

The probe swings ~70% between PRE-change reference runs; the two
post-change samples sit 0.6% apart, so the slower one keys the pin:

- `bench_ops_graph_batch_p50_ms`: 5400.0 -> 974.8
  (slowest post-change sample 819.0844 x 1.19 = 974.710, rounded up to
  one decimal; both observed samples pass under it)

## CI rounds so far (defects found and fixed here)

- Round 1 (`d5e4a175`, run 47513045651): xenon D on
  `_insert_relations` (complexity gate lives in the CI lint job — now
  split into named helpers and gated locally); the AGE setup cache held
  `WeakValueDictionary` entries and asyncpg pooled proxies are not
  weak-referenceable (live roundtrip test); `graph_store.py` shrank
  581 -> 573 and the size-ratchet test requires ceilings to follow the
  code down (entry moved with it). graph_batch sample 819.08 under the
  5400.0 ceiling.
- Round 2 (`99a7bd8b`, run 47516700826): the AGE prune called
  `is_closed()` on released pool proxies — `InterfaceError` in the live
  roundtrip test (and the warning-ratchet suite through it). The cache
  became a session-state sentinel: the probe statement reads
  `search_path` (ag_catalog persists per physical connection across
  releases) and sets the tenant GUC in the same round trip, so a set-up
  session skips LOAD + search_path entirely — one round trip per call
  in steady state, no identity map, no proxy method calls. graph_batch
  sample 814.45 under the 5400.0 ceiling.
- Rows NOT owned by this PR also failed on both runs on the shared
  runner: `bench_ops_duckdb_entrel_write_p50_ms` (W3-b row; 886.22 and
  884.29 over 637.0), `bench_ingest_doc_p50_ms` (W3-a row; 148.52 and
  153.97 over 146.7), `bench_matrix_op_p50_s` (12.98 over 12.5, one
  run). Measured here only for the report; not touched in this PR.
