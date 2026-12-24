# Statements `tau_dup` gold-pair calibration (issue #636 / AM-10)

The statements claim ops previously reused `research.inductive.tau_dup`
(0.85), the inductive promote-time duplicate gate, as the claim-type
identity threshold for saturation clustering and merge Gate 1. Raw cosine
thresholds are encoder-specific and drift with model change (Tacheny,
arXiv:2601.16907). This study re-fits the threshold on the shipped
embedder and splits the knob.

## Artifacts

| Artifact | Path |
|----------|------|
| Labeled gold pairs (144) | `tests/fixtures/statements/tau_dup_gold_pairs.jsonl` |
| Measured cosines + metadata | `tests/fixtures/statements/tau_dup_gold_cosines.json` |
| Live re-run script | `scripts/statements_tau_dup_study.py` |
| Pure sweep helpers + pinned default | `src/corpus_kb/statements/tau_dup_study.py` |
| Pins | `tests/test_statements_tau_dup_study.py` |

The fixture has 144 pairs: 18 per template (9 `duplicate`, 9
`not_duplicate`) across the eight shipped claim templates (`preference`,
`opinion`, `sentiment_target`, `fact_triple`, `numeric_claim`,
`temporal_change`, `attribution`, `statement`). Labels come from claim
meaning, not from cosine. The labels were authored by the agent from
the claim semantics (each row carries a rationale); they are not
independent human annotations, so an independent human spot-check
remains a follow-up before treating the operating point as
human-calibrated. The `statement` template pairs draw on the journey
statements-table rows (`Security review is led by Dan Wu.`, the Atlas
statements, the Eiffel Tower statements); the other templates use the
shipped template shapes because the local statements tables held only a
few distinct sentences. Every text classifies to its declared template
under the shipped catalogue (pinned by the test).

Embedder: `qwen3-embedding:4b`, 2560 dims via `OllamaEmbedder` with the
config defaults, raw text (no query prefix), L2-normalized, cosine dot
product. This matches the op-time `ResearchEmbedder` text path. Fixture
SHA-256: `dc9f944680de256a8416dd351d9ddae94142a6a40542c13a35d0e9dfa76f3dd8`.

## Sweep

Duplicate when cosine >= tau. Labels: 72 duplicate, 72 not duplicate.

| tau | TP | FP | FN | TN | Precision | Recall | F1 |
|-----|----|----|----|----|-----------|--------|----|
| 0.70 | 72 | 67 | 0 | 5 | 0.5180 | 1.0000 | 0.6825 |
| 0.75 | 72 | 58 | 0 | 14 | 0.5538 | 1.0000 | 0.7129 |
| 0.80 | 72 | 44 | 0 | 28 | 0.6207 | 1.0000 | 0.7660 |
| 0.85 | 71 | 28 | 1 | 44 | 0.7172 | 0.9861 | 0.8304 |
| 0.90 | 70 | 8 | 2 | 64 | 0.8974 | 0.9722 | 0.9333 |
| 0.91 | 69 | 6 | 3 | 66 | 0.9200 | 0.9583 | 0.9388 |
| 0.95 | 60 | 3 | 12 | 69 | 0.9524 | 0.8333 | 0.8889 |

Fine sweep over 0.70-0.95 in 0.01 steps peaks at **0.91** (F1 0.9388;
0.90 is 0.9333, 0.92 is 0.9306). Seed 20261223 bootstrap (B=1000) gives
a 95% F1 interval of [0.897, 0.975] at 0.91. The interval is wide at
n=144, so 0.91 is the operating point on this fixture, not a precise
physical constant. Re-run the script when the embedder or `text_prefix`
changes.

## Chosen operating point and knob split

**`statements.tau_dup = 0.91`** ships for `statements_saturation` and
`statements_merge` Gate 1. **`research.inductive.tau_dup = 0.85`** stays
unchanged for the inductive promote-time duplicate gate.

Rationale:

- 0.85 is materially low for claim-type identity: it trades precision
  (0.717) for recall (0.986), with F1 0.830. On the same 144 pairs 0.91
  lifts precision to 0.920 and F1 to 0.939 (recall 0.958).
- The two uses measure different geometry. The inductive promote gate
  compares answer-view prototypes in the deductive unit space; statements
  compare raw statement-text vectors in the 2560 research space. Raw
  cosine is encoder-specific (Tacheny, arXiv:2601.16907), so one value
  serves neither use by construction. Splitting the knob is documented
  by the `statements.tau_dup` matrix row and config lockstep.
- Merge Gate 1 is a candidate filter with structured and NLI gates after
  it. At 0.91 its candidate pairs shrink from 131 to 87 in the dry run
  below, trading some paraphrase candidate recall for fewer false
  candidates. Merge write mode stays refused until the #635 (AM-08)
  live-set policy lands.

Known residual errors at 0.91 (6 FP, 3 FN):

- FP: near-templated entity, subject, source, quantity, unit, or date
  swaps (`20` vs `50 percent` cosine 0.9518; `March` vs `June 2027`
  0.9835; `euros` vs `dollars` 0.9500; `hours` vs `days` 0.9147; `I` vs
  `They` 0.9369; `manual` vs `guide` 0.9446).
- FN: paraphrase pairs with low surface overlap (`My favorite color is
  blue` vs `I prefer blue as my color` 0.9015; `got tired of` vs
  `stopped` 0.8302; `no longer works` vs `stopped working` 0.8822).

Raw cosine alone cannot separate near-templated numeric/entity swaps.
Merge Gate 2 catches numeric quantities and anchored-entity sets before
NLI; saturation clustering has no such gate. Saturation counts are
calibrated at the stated threshold with these confusions disclosed,
never exact. The Chiu 2022 (Methods in Ecology & Evolution 13) caveat
stands: Chao2 underestimates under catchability heterogeneity, and
threshold calibration does not remove that.

## Dry-run deltas

A fixed 288-row snapshot built from the 144 gold pairs (one row per pair
side, one document each, same embedder) was re-run at 0.85 and 0.91 with
`build_saturation` and `build_merge_plan`. The merge dry run uses the
`nli=None` judge-unavailable path so the delta isolates Gate 1 candidate
clustering and Gate 2 flags.

| Measure | tau 0.85 | tau 0.91 | Delta |
|---------|----------|----------|-------|
| Saturation clusters `k` | 126 | 150 | +24 |
| Saturation singleton types `q1` | 52 | 79 | +27 |
| Saturation doubletons `q2` | 11 | 11 | 0 |
| Incidence coverage | 0.81971 | 0.72596 | -0.09375 |
| Chao2 `s_hat` | 248.909 | 433.682 | +184.773 |
| Saturation verdict | still_yielding (stable) | still_yielding (stable) | same |
| Merge unresolved total | 131 | 87 | -44 |
| Merge `nli_unavailable` | 120 | 82 | -38 |
| Merge `structured_gate` | 11 | 5 | -6 |
| Merge identity groups / absorbed | 60 / 61 | 60 / 61 | 0 |

The higher threshold keeps false merges out: saturation reports more
singleton types and lower coverage, so it is less likely to overstate
maturity. Both snapshots stay `still_yielding`. Merge identity groups
(hash equality) do not depend on the threshold; only Gate 1 candidate
pairs shrink.

## Process notes

- The study script re-embeds the fixture live and compares against the
  committed cosines; the test never calls Ollama.
- `statements.tau_dup` is a new leaf in both config files and the code
  defaults, with a config-backend-parity row.
- Journal note: `docs/research/nlp-methodology-journal.md` (2026-12-23).
  Registry rows: `docs/research/nlp-methodology-sources.md` (P7).
