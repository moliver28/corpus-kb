# W3-d: config/ontology mtime caches — bench artifacts (hot path #10)

PR branch `feature/perf-w3d-config-cache`, base `6faf8e20` (post-W3-b
develop tip). Local machine: Windows 11, Python 3.11.15, Ollama down
(the designed degraded path). All runs on this one machine, so the
before/after delta is single-variable.

## What changed

- `src/corpus_kb/config_cache.py` (new): the mtime-keyed cache behind
  `load_config`. Key: (explicit `path` argument, working directory, main
  file (resolved path, `mtime_ns`), packaged config (resolved path,
  `mtime_ns`), overlay paths + mtimes, sorted tuple of
  `KNOWN_CORPUS_KB_ENV_VARS` values). Hits return a detached copy, so
  every caller still owns its tree. Seam: `invalidate_config_cache()`.
- `src/corpus_kb/config.py`: `load_config` consults the cache before
  parsing and stores the parse after the gates. Size split: the
  extraction-backend alias function moved to `config_aliases.py`
  (re-exported; `corpus_kb.config.apply_extraction_backend_alias` keeps
  working for every importer).
- `src/corpus_kb/ontology.py`: `load_ontology` cache keyed
  `(resolved path, mtime_ns, size)`; the same file state returns the same
  validated instance. Seam: `invalidate_ontology_cache()`.
- `src/corpus_kb/_setup/config_writeback.py`: every successful write
  clears the config cache (one `_commit` write seam).
- Callers named by the plan (`research/retrieval.py:112`,
  `tools/pipeline/extract.py:48`) are UNCHANGED: they hit the caches
  through `load_config()` / `load_ontology()` transparently.

## Measurement

Probe procedure identical to `scripts/bench_ops.py` probe 6
(`config_load_samples`: 10 `load_config()` + `load_ontology(packaged)`
pairs, p50 by linear interpolation). Probe-only runs use one short-lived
process per sample; full-run JSONs are the unchanged `bench_ops.py`
outputs for cross-checking (their config_load row runs right after the
heavy graph probes, so it carries more machine noise).

| metric | base 6faf8e20 | W3-d | delta |
| --- | --- | --- | --- |
| `bench_ops_config_load_p50_ms` — probe-only, median of 3 | 20.832 | 0.523 | −97.5% |
| `bench_ops_config_load_p50_ms` — full `bench_ops.py` run 1 | 46.206 | 1.366 | −97.0% |
| `bench_cold_start_ready_p50_s` (P1) | 3.2525 | 3.1799 | not worsened |
| `bench_first_query_p50_s` (P1) | 2.1242 | 2.1219 | not worsened |
| `bench_ingest_doc_p50_ms` | 4848.8 | 4807.1 | improved |
| `bench_matrix_op_p50_s` | 29.325 | 26.680 | improved |
| `bench_route_p50_ms` | 2.553 | 2.343 | improved |

Probe samples: base 20.832 / 20.809 / 21.210, after 0.523 / 0.508 /
0.547. Both `bench_latency` runs violate the ubuntu-reference ceilings on
this machine BY DESIGN (the gate is reference-runner-only; CI enforces);
the base-vs-after comparison is the local evidence that P1 cold-start is
not worsened — every key improved or held.

## Ratchet row

`bench_ops_config_load_p50_ms`: 38.0 → 2.5.

Derivation per the sub-ms ceiling policy (program doc, W2 closeout
amendment): a sub-ms row needs wider headroom or a median over repeated
samples — never single-sample ×1.15. After-median 0.523 ms over three
probe runs; ×4.8 headroom covers the observed full-run noise (1.366 ms
when the probe runs right after the heavy store probes) and the ~92%
same-code swing precedent. 2.5 ms sits 15× under the old ceiling. The CI
bench-ops legs validate the pin live (the quality-baselines.json touch
opens the path gate); a ceiling below any observed CI sample would fail
there honestly.

## Artifacts

- `bench-ops-base-run1.json` — full `bench_ops.py` at base.
- `bench-ops-w3d-run1.json` — full `bench_ops.py` on this branch.
- `config-load-probe-base-run{1,2,3}.json` / `config-load-probe-w3d-run{1,2,3}.json`
  — probe-only medians source.
- `bench-latency-base.json` / `bench-latency-w3d.json` — P1–P4 advisory
  comparison (both sides violate the reference ceilings on this machine;
  the delta is the evidence).
