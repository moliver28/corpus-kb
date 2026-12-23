# Retrieval benchmarks (P3: U22/U23/U30/U31/U45/U46)

Statuses follow the house honesty vocabulary. **Every number in this file is
a LOCAL-MACHINE measurement** captured on 2026-10-10. The host: Windows x64,
local Postgres 17 + pgvector 0.8.3, local Ollama 0.31.1. They are harness
prove-outs and smoke signals, NOT CI truths and NOT corpus decisions. The
decision-grade run happens on the owner's real corpus with the
`research/retrieval_eval.py` harness over human-reviewed codings.

## U45 — hybrid RRF evaluation (default unchanged)

Harness: `src/corpus_kb/research/retrieval_eval.py` — recall@k, MRR,
nDCG@10, p95 latency for vector-only / FTS-only / RRF / RRF+reranker.
Relevance labels derive ONLY from human-reviewed assignments
(`research_assignments.status IN ('confirmed','overridden')`). The query is
code name + brief definition.

**Status: `insufficient_data`.** No frozen labeled set exists yet, so no
metric has ever been produced and **no retrieval default was flipped**.
RRF stays the wired behavior it already was (SQL-side
`corpus.rrf_fusion`, Σ1/(k+rank), `retrieval.rrf_k` = 60 now read from
config via `research/retrieval_settings.py`). The default-flip gate
(`recommend_default`) demands a measured report where RRF ≥ vector-only on
recall@k inside the latency budget before anything changes.

Config keys (live in `config.py` + both YAMLs; `RetrievalSettings` is the
typed reader). Return truncation is owned by each query's `k` field — there
is deliberately no `return_top_k` knob.

| key | shipped default | reader |
|---|---|---|
| `retrieval.rrf_k` | 60 | `RetrievalSettings.rrf_k` |
| `retrieval.vector_candidates` / `retrieval.lexical_candidates` | 150 each (live arm LIMITs: max(candidates, k * 2)) | `RetrievalSettings.vector_candidates` / `lexical_candidates` |
| `retrieval.exact_filter_selectivity_threshold` | 0.05 | `RetrievalSettings.exact_filter_selectivity_threshold` |

## U21 — exact-scan fallback (wired)

A filtered vector query runs a paired-count probe (`matched/total`, same
join shape as the arm). When the probe falls below
`retrieval.exact_filter_selectivity_threshold`, the handler runs a filtered
EXACT distance scan instead of the ANN probe. The threshold default is
0.05 — a documented starting point, not a tuned optimum. The scan is a
candidate CTE with no distance ORDER BY. The planner therefore cannot use
the ordered HNSW scan. The result schema is identical.
Unfiltered queries and failed probes fail OPEN to the ANN path. Wired in
`handlers/query_handler.py` (pgml + ollama arms; the config-off matryoshka
arm is benchmark-gated and excluded) and `research/retrieval.py`
(`_unit_arms` / `_exchange_arms`).

## U22/U46 — vector vs halfvec vs 256-d probe (ran; synthetic corpus)

Script: `scripts/bench_vector_types.py` (scratch schema, seeded corpus,
drops after run). Local run, 20000 rows × 1024 dims, k=10, 20 probes,
`hnsw.iterative_scan = strict_order`, seed 42. Both ANN arms were planner-
confirmed `Index Scan using` their HNSW indexes.

| arm | build | index size | recall@10 | p50 | p95 |
|---|---|---|---|---|---|
| `vector(1024)` HNSW | 25.7 s | 163.8 MB | 0.460 | 11.1 ms | 17.4 ms |
| `halfvec(1024)` cast HNSW | 9.9 s | 54.6 MB | 0.475 | 4.2 ms | 15.2 ms |
| 256-d probe HNSW | 3.5 s | 27.3 MB | 0.120 | 2.0 ms | 6.9 ms |

Honest caveats:

- **The corpus is random Gaussian** — worst-case for graph indexes and
  meaningless for MRL. Absolute recall (0.46) is a harness property, not a
  retrieval-quality statement; real embeddings cluster and score far
  higher. The 256-d probe's 0.12 likewise reflects that random vectors have
  no matryoshka structure. On real embeddings, the analytics fixture
  measured a 256-vs-1024 recall delta of 0.0 (see
  `research/analytics_sql.py` module docstring).
- At 2000 rows the planner bypassed the halfvec cast index (seq+sort, so
  its "recall 1.0" was exact-scan trivial). Index-vs-index comparisons need
  corpora big enough that the planner prefers the index — use ≥10k rows.
- **U46 adoption gate** (`adoption_decision`, encoded in the script +
  tested). Adopt halfvec on the main path only if recall loss ≤ 1.0 point
  (admin tolerance). Gains must also be material (≥25% size or build
  reduction). The adoption is a NEW index generation with the original
  `vector` column kept for rollback; never mixed. The measured deltas (recall +0.015, size
  −67%, build −61%, p50 −62%) satisfy the gate on this corpus. But the
  cutover decision requires rerunning this script on the REAL corpus. The
  synthetic run proves the harness; it does not decide the schema.

Binary quantization: **REJECTED** (spec v8 U46: needs heavy oversampling +
re-rank, reported low recall) — no code path shipped.

## U31 — embedder comparison (ran; authored fixture labels)

Script: `scripts/bench_embedders.py` (8-doc fixture corpus, 6 authored
queries, k=2, instruct prefix on the Qwen3 profiles). Local Ollama runs:

| profile | dims | recall@2 | MRR | p50 embed | p95 embed |
|---|---|---|---|---|---|
| nomic-embed-text (current default) | 768 | 0.750 | 0.833 | 1327 ms* | 11217 ms* |
| qwen3-embedding:4b | 2560 | 0.917 | 1.000 | 172 ms | 7294 ms* |
| qwen3-embedding:8b-q8_0 | 4096 | 1.000 | 1.000 | 190 ms | 20581 ms* |

\* p95 embeds are dominated by cold model LOAD (first call per model on a
laptop CPU/GPU boundary). Steady-state encode is not the driver: treat p50
as the warm signal. Six queries on eight docs is a smoke signal: directionally useful,
nowhere near a cutover basis.

Profile contract: every candidate is a versioned `EmbeddingProfile`
(model + dimensions + instruction + version). Changing embedder or
dimension = NEW versioned profile + NEW index generation + rebuild — never
in-place. `doctor_mismatch_note()` produces the doctor's mismatch text
when the installed config diverges from a profile.

## Issue #199 — question-context unit prefix (ran; NOT adopted)

Harness: `tests/test_question_context_prefix_benchmark.py` (live Postgres +
Ollama; CI without services skips). It ingests the labeled retrieval fixture,
embeds every unit twice with `qwen3-embedding:4b` (2560-d), and ranks the 52
query -> expected-exchange pairs by the small-to-big parent rule (best unit per
exchange). The only difference between the arms is the proposed field:

- baseline: the shipped deterministic prefix (`build_context_prefix`);
- treatment: the same prefix plus `| Question: <governing question>`.

Per-query nDCG@10 rows go through `eval.stats.compare_all` (ranx fisher
randomization, Holm step-down) and the gate adopts only a corrected
significant positive delta.

**Status: `keep`.** Local run on 2026-12-23:

| arm | recall@10 | MRR | nDCG@10 |
|---|---|---|---|
| turn prefix (shipped) | 1.000 | 0.939 | 0.955 |
| + question context | 1.000 | 0.952 | 0.965 |

Paired nDCG@10 delta +0.0096 (2 wins, 0 losses, 50 ties), fisher p ~ 0.50
(ranx randomization is unseeded; three runs gave 0.493 / 0.500 / 0.515), not
significant after the Holm correction. Recall is saturated at 1.000 because
the fixture has only 26 exchanges, so nDCG is the deciding metric.

Decision: prefixes stay hard-coded. No recipe-scoped knob and no new
constant: the question is already a retrievable child of its exchange in the
parent-child stack, so the added field moved almost no rank. Adopting would
also cost a second unit embedding pass, because units embed at turn-parse
time while the governing question is only known when exchanges link.
Without the `calibrate` extra (ranx) the shared stats reports the sign test
and no p-value, and the gate outcome is `insufficient_data`, never `adopt`.

## U30 — qwen3 reranker scoring (wired, config-off)

`rag/reranker.py:OllamaReranker` now implements the qwen3-reranker
contract. That model family has no rerank endpoint and emits a yes/no
judgment. The score is `P(yes)/(P(yes)+P(no))` from token logprobs, via
`/api/generate` with `logprobs=true` + `top_logprobs=<k>`. This was verified
live on Ollama 0.31.1: `logprobs` is bool-typed server-side, and a number is
rejected.
Config: `reranking.*` via `rag/rerank_settings.py` (`RERANK_CONFIG_DEFAULTS`),
**default OFF** per spec v6 U30 until the U45 harness shows an nDCG/recall
gain inside the p95 budget. Every Ollama client
(`coder_client`, `rag/embedder.py`, `rag/reranker.py`) is now timeout-bound
(120 s) and degrades instead of hanging.

**`qwen3-reranker` was NOT on the Ollama registry at implementation time**
(`pull model manifest: file does not exist`). So the production default
model `qwen3-reranker:4b` degrades to `not_evaluable` → un-reranked RRF
order with a logged warning. The scoring path itself was live-verified with
`qwen3:4b` as a stand-in (relevant docs 0.92–0.94, irrelevant 0.15–0.45 on
probe pairs). But the general instruct model is NOT a reranker: pull a
real qwen3-reranker build before judging quality.

## U23 — `pg_textsearch` (NOT adopted)

- License: PostgreSQL License (per execution spec v6 §8). Re-verify against
  the upstream repo before any run — `scripts/bench_pg_textsearch.py`
  carries the check as a documented prerequisite.
- Native Postgres FTS **stays the default**. `pg_textsearch` is
  benchmark-only (`scripts/bench_pg_textsearch.py`), gated behind the
  explicit `--enable-pg-textsearch` flag, and is NOT in the shipping image.
  Without the flag it reports `not_enforced` and exits 0. With the
  extension absent it reports `insufficient_data`.
- Documented limitation recorded in every report: Boolean filtering
  combined with BM25 scoring is not yet a single index scan.
- ParadeDB `pg_search` is AGPL — **banned**, never benchmarked.

## R5 — lexical arm parser evaluation (NO adoption)

Issue #196 evaluated `websearch_to_tsquery` against the shipped
`plainto_tsquery('english')` lexical arm through the shared
`ranked_children` seam on the 52-query retrieval fixture, with the
`compare_all`/Holm statistics at alpha 0.05 and a 30-query floor.
Both parsers produced identical rankings on all 52 queries: delta 0.0,
52 ties, Fisher p-value 1.0, not significant, two identical runs.
GIN index parameters change scan cost, not ranking, and
`pg_textsearch` is not installed (extension arm `insufficient_data`).
**No change adopted.** Full report:
[lexical-arm-r5.md](lexical-arm-r5.md); raw artifact:
`findings/lexical-arm-r5.json`.

## Related settings modules (orchestrator checklist)

- `research/retrieval_settings.py` → `RETRIEVAL_CONFIG_DEFAULTS` (4 keys above)
- `rag/rerank_settings.py` → `RERANK_CONFIG_DEFAULTS` (`enabled` False,
  model `qwen3-reranker:4b`, `base_url`, `candidates` 100,
  `max_pair_tokens` 768, `score_floor` 0.15, `calibration` minmax,
  `timeout_seconds` 120)
- `research/exact_cache.py` → `CACHE_CONFIG_DEFAULTS` (`cache.enabled` True
  for deductive, `cache.inductive_enabled` False unless seeded)
