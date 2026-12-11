# Seeded errors: precision estimation for unreviewed coding runs

Status: methodology APPROVE for the estimator in this doc, with the pinned
guards (athena, 2026-12-09). The taxonomy and instruction pack live in
`src/corpus_kb/config/seeded_errors.yaml`. That file is the source of truth
for types, instructions, and gates. This doc owns the design, the estimator
math, and the failure modes.

## Contents

1. Purpose
2. Position against PPI
3. Design
4. Detection accounting
5. Estimator
6. Worked example
7. Contamination-rate guidance
8. Failure modes
9. Artifacts and provenance
10. References

## 1. Purpose

The pipeline codes corpus units with an LLM and auto-accepts confident
decisions. A human review of every decision defeats the cost goal. Seeded
errors answer one question without a human in the loop:

> If a realistic error entered a unit, would the pipeline stop it from
> shipping an accepted wrong answer?

The method plants machine-created, machine-verified errors into a sample of
units. The pipeline runs on the seeded build with no human supervision. The
share of planted errors that still reach an accepted status is the escape
rate. The escape rates convert into a precision estimate for runs over
unreviewed data.

Lineage. This is error seeding (Mills, 1972) joined with the mutation score
of mutation testing: detected seeded faults over seeded faults. The known
critique of seeding — seeded defects are easier to find than real ones —
becomes assumption A1 below, and the estimator reports its sensitivity to it.

## 2. Position against PPI

`src/corpus_kb/labeling/ppi_check.py` validates labels against a small gold
dev set. PPI needs human labels and a uniform inclusion probability. Seeded
errors need no human labels: the truth is known by construction.

The two methods measure different terms:

| Term | Seeded errors | PPI |
|---|---|---|
| Baseline correctness of clean decisions | not measured | measured |
| Sensitivity of the gates to a wrong input | measured | not measured |
| Prevalence of real coding errors | estimated by the mixture, under A1 | estimated from the gold sample |

They compose. The seeded route alone conditions on assumption A0 (the clean
run is the reference). Full precision against human truth needs the PPI
baseline term. Run both when a review budget exists; run seeded alone when it
does not. This is the honest split, and the failure modes section repeats it.

## 3. Design

### 3.1 Two runs

- **Run A (clean audit).** The pipeline processes the m panel units in their
  original state. It records each unit's decision per candidate code.
- **Run B (seeded run).** The pipeline processes all N units. The m panel
  units carry planted errors. The N - m unseeded remainder is clean.

Run A is cheap: m windows only. Run B is a normal full run. Total cost is
about (1 + r) times one run, with r the contamination rate.

### 3.2 Panel and seeding

The engine draws the panel without replacement. Seeded share r must not
exceed `estimator_defaults.contamination_ceiling` (0.20). Each planted unit
gets one error of one type. The creation call runs on the coder client
(`call_ollama`). The harness verifies every creation against the named gates
in the YAML. A failed creation retries at most
`estimator_defaults.creation_retries` times, then the unit leaves the panel
and the drop is logged.

Three family-specific procedures:

- **turn_text and classification_decision types.** The error mutates the
  chunk text. Run B codes the mutated text; Run A coded the original.
- **speaker_label types.** The error mutates `chunk_status.speaker_role`.
  The qa chain presence must flip; the engine records the flip.
- **codebook_definition types.** A registry row is shared by every unit
  coded against that code. These types run in a dedicated codebook-fork
  build: the engine forks the codebook, corrupts one row, and runs the same
  panel units against the clean fork and the corrupted fork. Fork outputs
  never merge into a shipped build.

### 3.3 Machinery audits

The QTE types plant quotes that fail the verbatim-quote gate. Creation
asserts the failure, so their measured sensitivity is 1 by construction.
They audit the gate wiring and the re-verification pass over stored rows.
They carry mix weight 0 and never enter the pooled beta.

### 3.4 Quarantine

Run B outputs are a measurement artifact. The accepted decisions of seeded
units and of fork builds are never shipped. The manifest (section 9) makes
every seeded unit machine-removable.

## 4. Detection accounting

For each planted unit, compare the Run A decision with the Run B decision on
the target code. With `final_codes.status` in {accepted, rejected,
manual_review}, auto-accepted means status in {accepted, rejected}. Each
planted unit falls in exactly one class:

- **escaped (harmful).** Auto-accepted in Run B with a decision that differs
  from the Run A decision. The corruption changed the shipped output, and it
  shipped.
- **accepted-unchanged (harmless).** Auto-accepted in Run B with the same
  decision as Run A. The corruption did not move the output. By A0 the
  shipped answer is still correct. This class is measured because it enters
  the accept-rate mixture; it never counts as contamination.
- **caught.** Routed to manual_review, or a loud failure (parse error,
  unresolved code id): the cell never ships.

Signals that feed the caught class: the route change, the quote-gate
`quote_failed` marker, tier 1 entropy and tier 2 hedging flags, tier 3
instability, cross-run disagreement, and the `qa_chain` presence flip for
speaker types.

## 5. Estimator

### 5.1 Definitions

For error type t, over the m_t panel units of that type:

- `alpha_t` = share of units auto-accepted in Run A (clean state).
- `s_t` = share of units auto-accepted in Run B, any decision (the corrupted
  acceptance rate).
- `beta_t` = share of units auto-accepted in Run B with a changed decision
  (the harmful escape rate of type t).
- `h_t = s_t - beta_t` = the accepted-unchanged (harmless) share.
- `A` = accept rate on the unseeded remainder of Run B: the share of the
  N - m clean units the pipeline auto-accepted.

The pooled quantities use the mix weights w_t from the YAML, renormalized
over the types eligible for the corpus data_type (machinery-audit types
never pool):

```
alpha = sum_t w_t * alpha_t    s = sum_t w_t * s_t    beta = sum_t w_t * beta_t
```

### 5.2 The mixture identity

Under the assumptions in 5.4, a real corpus unit carries a coding error with
prevalence rho (an error that a realistic corruption of the same type would
also produce). A clean unit is auto-accepted with probability alpha. An
error-bearing unit behaves like its seeded counterpart: accepted with
probability s, of which beta is harmful (changed output) and h is harmless
(unchanged output). Then the observed accept rate on the remainder is

```
A = alpha * (1 - rho) + s * rho,      s = beta + h
```

One observed equation, one unknown. Solve:

```
rho_hat = (A - alpha) / (s - alpha)
```

Identifiability needs s < alpha: corrupted units must be less likely to be
accepted than clean units. If the gates are blind to a type and the corruption
does not move decisions, s rises toward alpha, the denominator approaches
zero, and the estimate fails its guard. That failure is the honest signal,
not a bug.

### 5.3 Precision of the accepted set

Contamination of the accepted set comes only from harmful escapes: accepted
units whose output changed. Accepted-unchanged units ship correct answers
and count as correct:

```
P(wrong | accepted) = rho * beta / A
pi_hat = 1 - rho_hat * beta / A
```

Through the mixture identity this equals
`pi_hat = [alpha * (1 - rho_hat) + h * rho_hat] / A`. Report the first form.

### 5.4 Assumptions (numbered, load-bearing)

- **A0, clean-reference.** Run A decisions on the panel units are the
  reference truth. Seeded errors measure sensitivity to injected changes.
  Baseline errors (the pipeline wrong on a clean unit in both runs) are
  invisible to this design. Pair with PPI to measure that term.
- **A1, behavior equivalence.** A real error behaves like the seeded type it
  matches. This is Mills' known weak point: seeded defects are easier to
  find than real ones. Mitigation: the taxonomy keeps the types realistic,
  and the doc reports per-type rates so a reviewer can challenge each.
- **A2, mix match.** The real error mix equals the YAML mix weights over
  eligible types. Owned convention. Report rho_hat under two alternative
  weightings as a sensitivity check.
- **A3, independence and one error.** One error per planted unit; panel
  draws are independent of the remainder; the alpha and s binomials are
  treated as independent. Run A and Run B share units, so alpha_hat and
  s_hat correlate through unit difficulty. Positive correlation reduces
  Var(s - alpha), so ignoring it is conservative for rho_hat.

### 5.5 Intervals

Per-type rates use the Wilson score interval (Wilson 1927), two-sided at
`confidence_level`:

```
center = (p_hat + z^2/(2n)) / (1 + z^2/n)
half   = z * sqrt(p_hat*(1-p_hat)/n + z^2/(4n^2)) / (1 + z^2/n)
```

rho_hat uses the delta method on the ratio, with binomial variance for A
(n = N - m), alpha (n = m), and s (n = m):

```
d rho/d A    = 1 / (s - alpha)
d rho/d alpha = (A - s) / (s - alpha)^2
d rho/d s    = -(A - alpha) / (s - alpha)^2
Var = (dA)^2 Var(A) + (dalpha)^2 Var(alpha) + (ds)^2 Var(s)
```

Wald on rho_hat, truncated to [0, 1]. For pi_hat = 1 - beta * rho / A,
report the conservative substitution interval: evaluate pi at the worst
corner of the component intervals (beta at its upper Wilson bound, rho at
its upper bound, A at its upper bound), then at the opposite corner capped
at 1. This interval is wide but needs no further assumptions.

### 5.6 Statuses and guards

The estimator reports one of three statuses, mirroring the PPI statuses:

- **corrected.** All guards pass. Report rho_hat, pi_hat, and the intervals.
- **uncorrected.** A guard fails after sufficient data. Report alpha, beta,
  A, and the per-type Wilson table without a rho_hat claim.
- **insufficient_data.** A panel guard fails. Report nothing but the panel
  audit.

Guards, pinned in the YAML:

- Separation: `s - alpha <= -separation_floor` (gap at least 0.10).
  Below it, rho_hat variance explodes; refuse the point estimate.
- Range: A must lie in [s, alpha]. Outside, assumption A1 or A2 broke;
  say which side and stop.
- Panel: at least `per_type_floor` (30) planted units per estimator-eligible
  type; creation drop rate at most 10 percent.

### 5.7 The bound family (assumption-free core)

Even with no mixture claim, the seeded run pins a conditional guarantee.
For any stated prevalence bound rho_max:

```
pi(rho) = [alpha * (1 - rho) + h * rho] / [alpha * (1 - rho) + s * rho]
```

Report pi at rho_max with the Wilson lower bound on alpha and upper bound on
s. Example phrasing: "if at most 10 percent of units carry a real error, at
least 96.0 percent of auto-accepted decisions are correct (alpha 0.90,
s 0.77, h 0.42, point values)". This form needs A0 and A1 on the panel only,
not the mixture.

### 5.8 PPI companion route

When a gold dev set exists, take rho_hat_ppi = 1 - corrected accuracy from
`ppi_validate`. Then

```
pi_hat_ppi = 1 - rho_hat_ppi * beta_hat / A
```

with beta_hat from the seeded run and A from the run being audited. This
route drops assumption A2 (no mix weights enter) and keeps A1 and A0. Report
it beside the mixture route when available.

## 6. Worked example

Interview corpus. N = 2,000 units. The pack plants the full transcript
family panel: 12 types x 30 units = 360 planted units, r = 0.18, inside the
0.20 ceiling. Estimator-eligible units: m = 270 (9 types x 30; the 90
machinery-audit units stay out of pooling). Unseeded remainder 1,640.

Measured (illustrative numbers):

- alpha_hat = 243/270 = 0.900; Wilson 95 percent (0.858, 0.930).
- s_hat = 208/270 = 0.770 (corrupted acceptance rate); Wilson (0.717, 0.816).
- beta_hat = 95/270 = 0.352 (harmful escapes); Wilson (0.297, 0.410).
- h = s - beta = 113/270 = 0.419 (accepted-unchanged, harmless).
- A = 0.880 on 1,640 units (se 0.008).

Guards: separation alpha - s = 0.130, above the 0.10 floor. A = 0.880 lies
in [0.770, 0.900]. Status: corrected.

Mixture:

```
rho_hat = (0.880 - 0.900) / (0.770 - 0.900) = (-0.020)/(-0.130) = 0.154
```

Delta-method standard error of rho_hat: 0.138. Wald 95 percent interval
(-0.116, 0.424), truncated to (0, 0.424). The interval is wide: with h
large, most of the mixture signal lives in the harmless class, and rho is
weakly identified. This is the honest cost; it is why section 5.7 and 5.8
exist.

Precision:

```
pi_hat = 1 - beta_hat * rho_hat / A = 1 - 0.352 * 0.154 / 0.880 = 0.938
```

Conservative substitution interval for pi: (0.806, 1.000). Report the wide
interval with the point; never report the point alone.

Per-type demo. QTE-01 machinery audit: 29 of 30 planted paraphrase quotes
tripped `quote_failed` in the re-verification pass. Rate 0.967, Wilson
95 percent (0.833, 0.994). A drop below 1.0 here is a wiring regression,
not a sensitivity finding, because creation already asserts not_found.

Bound family with alpha 0.900, s 0.770, h 0.419: rho_max 0.05 gives pi
0.980; 0.10 gives 0.960; 0.20 gives 0.920.

## 7. Contamination-rate guidance

The panel size rule: m = T x m_min, with T the estimator-eligible types for
the data_type and m_min = `per_type_floor` (30). If r = m/N exceeds the
contamination ceiling, drop the lowest-weight eligible types first and
report the reduced panel.

Wilson 95 percent half-width at p_hat = 0.5, by per-type count:

| m_t | half-width |
|---|---|
| 30 | +/- 0.17 |
| 60 | +/- 0.12 |
| 100 | +/- 0.10 |
| 150 | +/- 0.08 |

Per-type counts below 30 are allowed for machinery-audit types only; their
rates never enter beta.

Keep the seeded build production-like: r at or below 0.20 keeps the global
signals (pooling prototypes, tier 0 k-medoids) inside their production
family. Exclude seeded units from pooling anchors; a seeded text must not
become a cluster prototype.

## 8. Failure modes

1. **Invisible errors bias the precision estimate upward.** Errors the
   gates cannot see push beta toward alpha, the separation guard fires, and
   the honest statuses are uncorrected or insufficient_data. The guard is
   the defense; never widen it to force a corrected status. The YAML
   invisible_register lists error shapes outside the panel on purpose.
2. **Seeded errors easier than real errors (Mills' critique).** Real
   corruptions are messier than template-driven ones. s_hat is then too low
   (seeded units look more catchable), rho_hat is too low, and pi_hat is too
   high. State the direction: the seeded precision estimate is an upper
   bound under A1.
3. **Mix mismatch.** If real errors concentrate in a low-sensitivity type
   (false_assign_induce is the worst), the pooled s and beta underweight it
   and pi_hat overstates. Mitigation: always print the per-type s_t and
   beta_t tables beside the pooled numbers; run the two alternative
   weightings.
4. **Baseline errors are invisible.** A0: systematic errors the pipeline
   makes on clean units produce no flip. The seeded estimate covers only the
   injected-error term. Pair with PPI for the baseline term.
5. **Panel correlation across runs.** Run A and Run B share units, so alpha
   and beta estimates correlate. Ignoring the covariance is conservative
   for rho_hat (section 5.4, A3); do not sharpen the interval by modeling it
   without evidence.
6. **Contamination leaks.** A shipped build that contains seeded units
   invalidates every downstream claim. The manifest exists for removal;
   quarantine is an engine duty, not a convention.
7. **Logprob and NLI availability.** Tier 1 needs logprobs; tier 3 needs
   the NLI judge. When an endpoint cannot return a signal, the engine marks
   it not measured and the type falls back to route-level detection. A
   missing signal is never a default pass.

## 9. Artifacts and provenance

- `src/corpus_kb/config/seeded_errors.yaml` — taxonomy, creation contract,
  verification gates, mix weights, estimator defaults. UTF-8 text; PyYAML;
  `format_version` 1.0.0.
- Seed manifest, written by the engine per run: JSON Lines, one record per
  planted unit — unit_id, type_id, field, op, before and after SHA-256
  digests, spans, RFC 3339 UTC timestamp, model digest of the creation call.
- The run report: per-type alpha_t, beta_t with Wilson intervals, pooled
  alpha, beta, A, rho_hat, pi_hat, statuses, guards, drop counts.

## 10. References

Graded per the registry conventions (A = peer reviewed or benchmark; B =
official report or code; C = reputable secondary).

- Mills, H. D. (1972). On the statistical validation of computer programs.
  IBM Federal Systems Division, FSC-72-6015. Grade B. Error seeding origin;
  capture-recapture for defects.
- Jia, Y., & Harman, M. (2011). An analysis and survey of the development of
  mutation testing. IEEE TSE 37(5):649-678. Grade A. Mutation score =
  detected seeded faults over seeded faults; equivalent mutants excluded.
- Briand et al. (2000). Capture-recapture for software defect content.
  IEEE TSE 26:518-540. Grade A. Registry S8; fewer than four observers is
  not accurate enough.
- Wilson, E. B. (1927). Probable inference, the law of succession, and
  statistical inference. JASA 22(158):209-212. Grade A. The score interval.
- Angelopoulos, Bates, Fannjiang, Jordan, Zrnic (2023). Prediction-powered
  inference. Science 382(6671):669-674. doi 10.1126/science.adi6000.
  Grade A. The PPI baseline route.
- Farquhar, Kossen, Kuhn, Gal (2024). Detecting hallucinations in large
  language models using semantic entropy. Nature 630:625-630. Grade A.
  Uncertainty signals detect a subset of wrong outputs; grounds the tier 3
  expectation and its partial sensitivity.
- Kadavath et al. (2022). Language models (mostly) know what they know.
  arXiv 2207.05221. Grade B (preprint). Logprob and P(True) calibration;
  grounds tier 1 with the small-model caveat.
- Stahlberg, Kumar, Byron (2021). Synthetic data generation for GEC with
  tagged corruption models. BEA@NAACL 2021. Grade A. Machine-created,
  type-tagged, span-verifiable corruptions: the creation-contract precedent.
- NASA (1986). An experimental evaluation of error seeding. N86-30362.
  Grade B. Early empirical check of seeding; supports the difficulty caveat.
- Pew Research Center (2016). Evaluating a new proposal for detecting data
  falsification in surveys. Grade C. Practice pointer only; not load-bearing.
