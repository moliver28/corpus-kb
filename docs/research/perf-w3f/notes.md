# Perf W3-f — RRF round-trip pushdown: measured deltas

Hot path #8: `research/retrieval.py:_rrf` fused the unit and exchange arms
by calling `corpus.rrf_fusion` as SQL on Postgres — both arms serialized to
JSONB, three round trips per query (units fusion, exchange fusion, then the
cross-grain fusion of the two fused lists, which serialized every text
twice), then a Python-side metadata re-attach. W3-f replaces the SQL call
with the in-process port (`handlers/query_fusion.rrf_fuse`, the exact
migration-024 mirror the handler path and the DuckDB twin already run), so
Postgres fuses the same way DuckDB always has.

## Approach choice (measured, not vibes)

Three implementations were timed on a live local Postgres 16.14
(`corpus.rrf_fusion` from migration 024, pgvector 0.8.3; the function is
IMMUTABLE and no table is touched), per-query full 3-fusion chain, 150+150
arm rows (retrieval defaults: `vector_candidates`/`lexical_candidates` =
150), ~350-char texts, 50% leg overlap, p50 over 200 timed iterations,
3 internal passes per file:

1. baseline — the SQL round trip + per-row re-attach loop (the W3-f base).
2. sql_onpass — SAME SQL round trip, re-attach via one C-level dict copy
   (the plan's "one pass, no per-row dict rebuilds" tail optimization).
3. pure — the in-process port + the same one-pass re-attach (shipped).

Median of pass medians, production fixture (ms per query chain):

| path | prod_50pct | tie_heavy | disjoint | empty_lex |
|---|---|---|---|---|
| baseline | 12.67 | 18.60 | 9.73 | 11.49 |
| sql_onpass | 12.83 | 16.74 | 9.43 | 11.67 |
| pure (shipped) | 5.45 | 6.60 | 3.63 | 4.69 |

The second pass (fusion-probe-base-run2.json) repeats the order:
baseline 16.85 / sql_onpass 16.04 / pure 6.60 on the production fixture.
Reading: the round trip IS the cost; the Python re-attach tail is noise.
Option A ("carry metadata through the SQL") keeps the round trip and
cannot win — it measured at-or-worse than baseline on the production
fixture in both passes. Option B removes 3 SQL round trips per query and
halves the stage. Shipped: pure, with the one-pass dict-copy re-attach.

## Byte identity (invariant 3, no tolerance)

- Probe-level: all three implementations produced repr-identical output
  (dict key insertion order + float `repr`) on four fixtures (production,
  tie-heavy, disjoint, one-leg-empty), including the chained third fusion,
  and bit-identical scores (`struct.pack("d")` equality) SQL vs pure.
  The probe SCRIPTS are committed in this directory
  (`fusion_probe.py` = the three-way comparison with the hard identity
  asserts; `fusion_probe_after.py` = the shipped-path timing + the
  shipped-vs-live-SQL identity assert); the run JSONs carry the p50
  numbers only. The asserts hard-failed the probe on any divergence
  (none occurred).
- Committed pins (offline, no server needed): the recorded-fixture test
  `tests/test_query_determinism.py::
   test_fusion_reproduces_the_recorded_sql_output_bit_identically` pins
  the shipped fusion to a fixture RECORDED from a live PG 16 server with
  migration 024's body installed — same order, same fields, scores
  bit-identical via IEEE-754 bytes.
- Suite-level: `tests/test_rrf_sql.py` pins SQL(006) == the verbatim
  pre-refactor handler loop under 1e-12 (the historical pair), and —
  added with the momus follow-up —
  `test_rrf_fusion_024_matches_the_shipped_port_bit_identically` runs
  the SHIPPED port against a live server with migration 024's body and
  requires EXACT equality (order, strings, score bytes). The
  determinism pins (`tests/test_query_determinism.py`) and the eval
  goldens are green with unchanged fixtures; the fusion-order pins were
  rewritten to the in-process semantics (the SQL-scripted pins died with
  the SQL path).

## Local before/after of the shipped path (this machine, advisory)

`fusion_probe_after.py` times the shipped `_rrf` over the same chain and
fixtures (same iteration counts):

| fixture | before (SQL path) | after (shipped) | delta |
|---|---|---|---|
| prod_50pct | 12.67 / 16.85 ms | 5.45 / 4.67 ms | -57% / -72% |
| tie_heavy | 18.60 / 23.32 ms | 6.60 / 6.87 ms | -65% / -71% |
| disjoint | 9.73 / 11.02 ms | 3.63 / 3.60 ms | -63% / -67% |
| empty_lex | 11.49 / 14.82 ms | 4.69 / 4.18 ms | -59% / -72% |

(each cell: pass1 median / pass2 median; Windows 11, py3.11.15, local PG
over loopback TCP — the round-trip elimination makes the win conservative:
any production latency adds to the REMOVED cost, not to the shipped one.)

## Gates

`poe lint`, `poe types` (0 errors, 1 pre-existing cloud_client warning),
lint-imports, dead-code (rrf_pure whitelisted: test-only twin name),
deptry, xenon, size-ratchet (search_settings.py ceiling row REMOVED — file
shrank under the soft limit; retrieval.py shrank back to 250), dup-check
1.28% < 1.59, audit-deps clean, `poe gen` in sync. bench-latency runs
advisory-red on this box by design (reference runner enforces; Ollama
stripped from PATH per the W1-d environment note) — its probes ride the
QueryHandler fusion, which was already pure before W3-f, so no gated row
applies (recorded cause per the plan: the retrieval round trip sits inside
P1 first-query; if `bench_first_query_p50_s` measurably drops on the
reference runner, IT lowers instead).

Plan-deviation note (measured, disclosed): the plan's option A wording
("carry metadata columns through the SQL") would need a `corpus.rrf_fusion`
signature change (a migration); the measurement above rejected the
SQL-keeping arm outright, so the shipped change is option B and the
cascade (helper removal, four rewritten pins, one whitelist row) is the
minimal honest consequence.
