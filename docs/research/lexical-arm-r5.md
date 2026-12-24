# R5 lexical arm evaluation (issue #196)

Desk-research item R5 asked whether the lexical arm's default Postgres FTS
config should change. Candidates: `websearch_to_tsquery`,
`plainto_tsquery`, GIN index parameters, and pg_textsearch-style
extensions. The verdict gate: adopt only on a significant, reproducible
win at alpha 0.05 over at least 30 labeled queries.

**Decision: no adoption.** The shipped arm stays
`plainto_tsquery('english', ...)` with its current text-search config.
No migration, config default, or tool envelope key changed.

## Method

- Harness: `scripts/lexical_arm_study.py` over the shared rank seam
  `research/retrieval.py:ranked_children`. The study passes an abstaining
  embedder (`LexicalOnlyEmbedder`), so the dense arm skips and the
  comparison isolates the lexical arm with no Ollama call.
- Corpus: the committed 26-exchange transcript fixture
  (`tests/fixtures/research/retrieval_fixture.md`) plus its 52 authored
  query labels (`retrieval_fixture.labels.json`). Labels map each query to
  every fused child of its expected exchange. Fixture SHA-256
  `1a21c040...ce6d57b`; labels SHA-256 `98d05f8e...e4159ae`.
- Candidates: `plainto` (baseline, shipped) and `websearch`
  (`websearch_to_tsquery`), both over `'english'`, `k=10`.
- Statistics: each candidate scores with the U45 metric functions
  (recall@k, MRR, nDCG@10); `eval.stats.compare_all` runs the paired
  Fisher randomization test (ranx) with Holm step-down at alpha 0.05.
  The study runs the family twice and requires identical reports before
  adopting.
- Raw artifact: `findings/lexical-arm-r5.json`.

## Result (local Postgres 17.11)

| arm | queries | recall@10 | MRR | nDCG@10 |
|-----|---------|-----------|-----|---------|
| plainto (baseline) | 52 | 0.294872 | 0.5 | 0.348517 |
| websearch | 52 | 0.294872 | 0.5 | 0.348517 |

Paired effect on nDCG@10 (and identically on recall and MRR): delta `0.0`,
wins `0`, losses `0`, ties `52`, raw Fisher p-value `1.0`, Holm-corrected
not significant. Two runs produced identical reports (`reproduced: true`).
Both parsers returned the same ranked child lists on all 52 queries.

Why identical: the fixture's natural-language queries contain no phrase,
OR, or negation syntax. `plainto_tsquery` and `websearch_to_tsquery` build
the same lexeme sets on those queries (including `full-text`, where the
hyphen changes only operator positions, not ts_rank order). A syntax-rich
query set would be needed to exercise websearch-specific grammar, and
that remains unmeasured rather than guessed.

## GIN index parameters

- `fastupdate`, `gin_pending_list_limit` (4096 kB on the probe server), and
  `gin_fuzzy_search_limit` (0) change GIN write/scan cost, not tsquery
  matching or `ts_rank` output. They cannot produce a ranking win.
- The probe found zero GIN indexes on the research read models
  (`research_units`, `research_exchanges`); the chunk lexical arm uses the
  existing `idx_chunks_fts` defaults. Adding or re-tuning a GIN index is a
  storage/latency decision that needs a large-corpus latency measurement.
  At this 52-query fixture scale it is not measurable, so no index change
  is proposed.

## pg_textsearch-style extensions

`pg_textsearch` is not installed on the probe server (`not_installed`),
so the extension arm reports `insufficient_data` with no fabricated
numbers. The existing U23 gate (`scripts/bench_pg_textsearch.py`) already
keeps BM25 extensions benchmark-only and native Postgres FTS as the
default. ParadeDB `pg_search` is AGPL and remains banned.

## Reproduce

```bash
export POSTGRES_SUPERUSER=moliver POSTGRES_USER=moliver
export CORPUS_KB_DATABASE_URL="postgresql://moliver@localhost:5432/corpus_kb_test"
uv run --no-sync python scripts/lexical_arm_study.py \
  --json-out findings/lexical-arm-r5.json
```

The runner creates and drops its own `corpus_kb_r5_study_<pid>` database.
Offline unit tests pin the candidate registry, the ranked-children seam
SQL, the 30-query floor, the sign-test refusal, and the
significance-only adoption rule (`tests/test_lexical_arm_study.py`).
