# Local full-suite hang/crash reproduction note (W3-f execution, 2026-12-05)

The W3-f PR body claims two test files hang at base. This note records the
reproduction exactly; both reproduce on the BASE tree, so neither is a W3-f
regression.

Environment: Windows 11, py3.11.15 venv (`%TEMP%/w3f-venv`,
`pip install -e ".[dev,duckdb,postgres]"`), mingw64 + ollama stripped from
PATH (the W1-d environment note), live local Postgres 16.14 on localhost:5432
(reachable via `CORPUS_KB_DATABASE_URL`).

## Hang 1 — `tests/test_backend_operation_parity.py::test_all_parity_operations_run_on_duckdb`

- Branch head `eb1ee237` (before the fix round): solo run with a 240 s
  `timeout -s KILL` reached "collected 1 item" and produced NO test result —
  killed at the cap (exit 137).
- Base `426db327` (working tree stashed): SAME solo run, same 240 s kill,
  exit 137. Stash popped clean afterwards.
- In the chunked suite run the same file stalled the whole chunk at 41%
  with no progress for >10 minutes (process killed; the rest of the chunk
  passes without it: `1168 passed, 6 skipped` at 375.95 s).

## Hang 2 — `tests/test_f3a_cli_route.py`

- Branch head `eb1ee237`: solo run killed at 150 s (exit 137), no output.
- Base `426db327` (working tree stashed): SAME solo run killed at 150 s,
  exit 137.

## Related native crashes (same machine, same runs — not reproduced at base, documented machine defect class)

- `tests/test_f3b_parity_leg.py::test_demo_kb_routes_beside_server_and_never_locks`
  and the ingest/partitioning family
  (`test_ingest_degraded.py`, `test_ingest_upload_duck.py`, `test_ingest_duckdb.py`,
  `test_ingest_unification.py`, `test_ingestion_strategies.py`, `test_partitioning.py`,
  `test_pipeline_truth.py`): `Windows fatal exception: access violation` inside
  `magic/compat.py load` (python-magic-bin libmagic DLL) during unstructured
  imports — the W1-d documented machine defect class
  (results/w1-execution-report.md, W1-d sync section). Solo runs pass
  (`test_ingest.py` 13 passed, `test_inductive_types.py` 11 passed); the
  crash appears after other tests ran in the same process, i.e. cumulative
  native state — per-file process isolation avoids it.
- `test_graph_read_your_writes.py` / `test_graph_wiring.py`: not hung —
  measured 10-20x slower locally than the reference runner (the W3-c
  graph-batch family), which is why their chunk slices hit the probe-timeout
  caps; they were excluded from the local chunks, not from CI.

Neither hang file's test content nor the code it covers (backend operation
parity matrix, f3a CLI routes) intersects the W3-f diff (research fusion +
its tests).
