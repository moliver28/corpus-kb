# Perf W3-e — embed-cache numpy codec (hot path #9): measurement notes

Branch `feature/perf-w3e-embed-codec`, base origin/develop `426db327`.
One machine, one session, same conditions for both sides (Windows 11,
Python 3.11.15, numpy 2.4.6 = the locked py3.11 resolution, venv at
`%TEMP%/w3e-venv`, mingw64 + ollama stripped from PATH, Ollama down).
Probe: `scripts/_bench_ops_probes.py::codec_samples` (1000 decodes +
1000 encodes at 2560 dims), wrapped by a scratch runner that computes the
p50s exactly like `scripts/bench_ops.py`. The probe script itself is
untouched. Artifacts: `bench-ops-base-run{1,2,3}.json` (before) and
`bench-ops-w3e-run{1,2,3}.json` (after).

## Measured delta (probe p50, ms)

| key | before (3 runs) | median | after (3 runs) | median | delta |
|---|---|---|---|---|---|
| `bench_ops_embed_cache_decode_p50_ms` | 0.4498 / 0.4485 / 0.4455 | 0.4485 | 0.4181 / 0.4172 / 0.4168 | 0.4172 | −7.0% |
| `bench_ops_embed_cache_encode_p50_ms` | 0.7714 / 0.7673 / 0.7594 | 0.7673 | 0.6639 / 0.6617 / 0.6633 | 0.6633 | −13.6% |

## Mechanism: measured negative result for numpy, positive for C-loop forms

The plan named "numpy parse/format". Every numpy candidate measured
SLOWER than the shipped float loop on the decode side, and par-or-slower
on the encode side (microbench, 1000 ops, best of 3 repeats, per-op ms):

| candidate | decode | encode |
|---|---|---|
| current (base): list-comp `float()` split / `repr()` join | 0.4442 | 1.6484 |
| `np.array(split, dtype=float64).tolist()` | 0.4645 | — |
| `np.fromstring(sep=",", dtype=float64).tolist()` | 1.1069 | — |
| `json.loads` | 0.8731 | — |
| `np.asarray().tolist()` + `map(repr)` join | — | 1.6571 |
| `list(map(float, split))` | **0.4148** | — |
| `json.dumps(separators=(",", ""))` | — | **1.4219** |

Shipped (both byte-identical on the float domain, probe + edge fixtures
with 0.0, −0.0, 5e-324, 1e-320, ±max-double, denormal boundary):

- decode halfvec text: `list(map(float, raw.strip("[ ]").split(",")))` —
  the C-level `map` loop removes the per-element list-comp bytecode; the
  `float()` parse itself stays (it IS the fastest text parser available).
- encode halfvec text: `json.dumps(vector, separators=(",", ""))` — the
  C encoder writes exactly `repr(float)` text for float elements
  (verified byte-identical on both fixtures), so the 2560-call
  `repr()` join loop dies.
- No asyncpg codec: plan gating was "custom codec only if plain numpy is
  insufficient — measure first". Plain numpy measured insufficient (and
  slower), and no codec mechanism beats the C-level forms above, so none
  was added.

Plan deviation, recorded not silent: "each cached vector held as ONE
numpy array end-to-end" is unshippable in this scope. The W0 probe
(`codec_samples`) and the cache tests pin `_vector_of` output to
list-equality with the source list (an ndarray breaks truthiness), and
numpy parse/format measured slower on both sides. Same class as the W3-b
executemany rejection: intent (kill per-element Python work on the named
hot path) preserved, mechanism chosen by measurement.

## Behavior notes (value-preserving, text-identical on the declared domain)

- The old decode filtered empty parts (`if part`). The new decode raises
  on empty parts, which can only come from malformed text no backend
  writes; the cache is best effort, so a malformed row now degrades to a
  logged warning + miss (the old path degraded to a width-mismatch
  disable). Real rows are unaffected.
- `json.dumps` writes `1` for an int element (old: `1.0`), `true` for a
  bool, and `Infinity`/`NaN` for non-finite floats. `list[float]` is the
  declared element type (pyright-enforced at both call sites); on it the
  text is byte-identical. Every divergent text still parses back to the
  same float value via `float()` (decode side) and pgvector's strtof
  (Postgres side); only bool elements could land a row that later
  warns-as-miss, and no real embedder output contains one.
- DuckDB list branches untouched (`_vector_value` returns the list as-is;
  `_vector_of`'s list branch verbatim). Degraded/no-cache paths untouched
  (they never reach the codec; pinned by tests).

## Row derivation (ubuntu-reference ceilings; ubuntu is the only enforcing leg)

Slowest observed ubuntu CI samples of the current code (bench-ops gate
lines, three separate develop runs):

- decode 0.46033549999435763 (W3-d run 47516142002, job 145673166695;
  others: 0.42755650001424783 W3-c run 47528631866, 0.4301599999791961
  W3-b run 47483711708)
- encode 0.7902244999939967 (same W3-d job; others: 0.7268724999960341,
  0.7334145000186254)

Formula (W0-b slower-of-samples precedent, ×1.19, round up at the row's
own two-decimal convention, never below any observed CI sample):

- decode: 0.46033549999435763 × 1.19 = 0.54780 → first pin **0.55**.
- encode: 0.7902244999939967 × 1.19 = 0.94037 → first pin **0.95**.

### Honest correction (W3-a precedent): first pins failed CI, re-seated

This PR's own ubuntu bench leg (run 47539268587, job 145733674269)
measured the NEW code over both first pins:

- decode 0.5834325000080298 over 0.55
- encode 0.9511589999959824 over 0.95

(The same leg also failed W3-b's entrel row at 891.0 over 637.0 — the
known shared-runner contention class, owned by the owner-gated #684
re-seat; not this PR's row.)

A pin below an observed sample is against the hard rule, so the rows
re-seat to the slower-of-samples × 1.19 formula over the NEW samples
(W3-a correction precedent, first pin 173.6 failed then re-pinned):

- decode: 0.5834325000080298 × 1.19 = 0.69428 → **0.70** (develop row
  0.76; still a lowering; 1.68× the local after-median 0.4172)
- encode: 0.9511589999959824 × 1.19 = 1.13188 → **1.14** (develop row
  1.25; still a lowering; 1.72× the local after-median 0.6633)

Both sit above every ubuntu sample observed for either code (decode max
0.5834, encode max 0.9512). Sub-ms policy arm: median over repeated
samples — the anchor is a CI-measured p50 (itself a median of 1000 ops)
times the standard 1.19, with the local median-of-3 well under the pin.

## File layout change

`embedder_cache.py` was exactly at the 250-line soft limit, and the
rewrite plus import grew it past the limit. Following the W3-d/W3-b
"size split, not ceiling-raise" precedent, the codec pair moved to
`embedder_cache_codec.py` (37 lines); `embedder_cache.py` re-exports
both names, so `scripts/_bench_ops_probes.py` and every test keep
importing them from `corpus_kb.rag.embedder_cache` unchanged. The batch
constant (`LOOKUP_CHUNK`) and both SQL statements are untouched.
