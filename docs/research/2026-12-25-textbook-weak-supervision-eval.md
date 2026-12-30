# Textbook weak supervision: eval evidence (2026-12-25)

Lane C evidence for plan tasks 10 to 12. Task 13 adds the end-to-end
run on a real book after the lanes merge.

## Role labels (task 11)

The gold file holds 735 hand labels over the three golden books. The
labels were made blind, from the dumped block paths and the codebook in
the plan, before any automatic label was read. Doubted paths, kept in
the gold file's `doubt` lists: Introductory Statistics 21, Concepts of
Biology 0, Chemistry 2e 3.

Role gate: FAIL. The pooled macro-F1 is 0.769, under
the 0.90 floor. The second gate holds: zero gold `concept` blocks carry
the `skip` policy. Per the plan, the failure is recorded; no label and
no lexicon was edited to move the number.

| Book | Blocks | Macro-F1 | Review | Concept to skip | Gate | Doubted | Misses |
|---|---|---|---|---|---|---|---|
| Chemistry 2e | 270 | 0.789 | 153 | 0 | FAIL | 3 | 35 |
| Concepts of Biology | 243 | 0.822 | 104 | 0 | FAIL | 0 | 27 |
| Introductory Statistics | 222 | 0.593 | 123 | 0 | FAIL | 21 | 73 |
| Pooled | 735 | 0.769 | 380 | 0 | FAIL | — | 135 |

Pooled per-role scores:

| Role | TP | FP | FN | Precision | Recall | F1 |
|---|---|---|---|---|---|---|
| concept | 301 | 93 | 11 | 0.764 | 0.965 | 0.853 |
| summary | 42 | 1 | 2 | 0.977 | 0.955 | 0.966 |
| key_terms | 111 | 25 | 0 | 0.816 | 1.000 | 0.899 |
| exercises | 103 | 10 | 68 | 0.912 | 0.602 | 0.725 |
| references | 15 | 1 | 2 | 0.938 | 0.882 | 0.909 |
| index | 3 | 0 | 0 | 1.000 | 1.000 | 1.000 |
| front_matter | 3 | 0 | 15 | 1.000 | 0.167 | 0.286 |
| appendix | 22 | 5 | 37 | 0.815 | 0.373 | 0.512 |

Miss patterns, pooled: 47 gold `exercises` predicted `concept` (the
answer-key chapter children, the upper-case end-of-chapter blocks), 36
gold `appendix` predicted `concept` (appendix children with bare
chapter titles), 21 gold `exercises` predicted `key_terms` (children of
`Glossary` parents), 9 gold `concept` predicted `exercises` (sections
whose titles carry words like test, solutions, or examples), 15
`front_matter` misses (thin two-vote blocks abstain to `concept` or
pick up a stray text-shape vote), and 7 further scattered misses.

Every miss, as `book | path | gold | predicted`:

| Book | Path | Gold | Predicted |
|---|---|---|---|
| Chemistry2e-OP.pdf | Appendix B. Essential Mathematics / B.1. Exponential Arithmetic | appendix | concept |
| Chemistry2e-OP.pdf | Appendix B. Essential Mathematics / B.2. Significant Figures | appendix | concept |
| Chemistry2e-OP.pdf | Appendix B. Essential Mathematics / B.3. The Use of Logarithms and Exponential Numbers | appendix | concept |
| Chemistry2e-OP.pdf | Appendix B. Essential Mathematics / B.4. The Solution of Quadratic Equations | appendix | concept |
| Chemistry2e-OP.pdf | Appendix B. Essential Mathematics / B.5. Two-Dimensional (x-y) Graphing | appendix | concept |
| Chemistry2e-OP.pdf | Blank Page | front_matter | summary |
| Chemistry2e-OP.pdf | Chapter 11. Solutions and Colloids | concept | exercises |
| Chemistry2e-OP.pdf | Chapter 3. Composition of Substances and Solutions | concept | exercises |
| Chemistry2e-OP.pdf | Chapter 3. Composition of Substances and Solutions / 3.4. Other Units for Solution Concentrations | concept | exercises |
| Chemistry2e-OP.pdf | Preface / 1. About OpenStax | front_matter | appendix |
| Chemistry2e-OP.pdf | Preface / 2. About OpenStax resources | front_matter | appendix |
| Chemistry2e-OP.pdf | Preface / 3. About Chemistry 2e | front_matter | appendix |
| Chemistry2e-OP.pdf | Preface / 4. Additional resources | front_matter | appendix |
| Chemistry2e-OP.pdf | Preface / 5. About the authors | front_matter | appendix |
| Chemistry2e-OP.pdf | Solutions / Chapter 1 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 10 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 11 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 12 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 13 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 14 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 15 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 16 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 17 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 18 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 19 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 2 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 20 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 21 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 3 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 4 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 5 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 6 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 7 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 8 | exercises | concept |
| Chemistry2e-OP.pdf | Solutions / Chapter 9 | exercises | concept |
| ConceptsOfBiology-LR.pdf | Appendix A. Appendix / A.3. Geological Time Chart | appendix | concept |
| ConceptsOfBiology-LR.pdf | Preface / 1. About OpenStax College | front_matter | concept |
| ConceptsOfBiology-LR.pdf | Preface / 2. About OpenStax College's Resources | front_matter | concept |
| ConceptsOfBiology-LR.pdf | Preface / 3. About Concepts of Biology | front_matter | concept |
| ConceptsOfBiology-LR.pdf | Preface / 4. About Our Team | front_matter | concept |
| ConceptsOfBiology-LR.pdf | Preface / 5. Learning Resources | front_matter | concept |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 1 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 10 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 11 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 12 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 13 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 14 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 15 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 16 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 17 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 18 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 19 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 2 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 20 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 21 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 3 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 4 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 5 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 6 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 7 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 8 | exercises | key_terms |
| ConceptsOfBiology-LR.pdf | Solutions / Chapter 9 | exercises | key_terms |
| IntroductoryStatistics-OP.pdf | About Connexions | front_matter | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.1. Chapter 3 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.10. Chapter 12 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.11. Chapter 13 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.12. Solutions | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.13. References | references | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.2. Chapter 4 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.3. Chapter 5 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.4. Chapter 6 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.5. Chapter 7 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.6. Chapter 8 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.7. Chapter 9 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.8. Chapter 10 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix A. Appendix A: Review Exercises (Ch 3-13) / A.9. Chapter 11 | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.1. Practice Test 1 | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.10. Practice Final Exam 1 Solutions | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.11. Practice Final Exam 2 | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.12. Practice Final Exam 2 Solutions | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.2. Practice Test 1 Solutions | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.5. Practice Test 3 | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.6. Practice Test 3 Solutions | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.7. Practice Test 4 | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.8. Practice Test 4 Solutions | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix B. Appendix B: Practice Tests (1-4) and Final Exams / B.9. Practice Final Exam 1 | exercises | concept |
| IntroductoryStatistics-OP.pdf | Appendix C. Appendix C: Data Sets / C.1. Lap Times | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix C. Appendix C: Data Sets / C.2. Stock Prices | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix C. Appendix C: Data Sets / C.3. References | references | concept |
| IntroductoryStatistics-OP.pdf | Appendix D. Appendix D: Group and Partner Projects / D.1. Univariate Data | appendix | exercises |
| IntroductoryStatistics-OP.pdf | Appendix D. Appendix D: Group and Partner Projects / D.2. Continuous Distributions and Central Limit Theorem | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix D. Appendix D: Group and Partner Projects / D.3. Hypothesis Testing-Article | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix D. Appendix D: Group and Partner Projects / D.4. Bivariate Data, Linear Regression, and Univariate Data | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix E. Appendix E: Solution Sheets | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix E. Appendix E: Solution Sheets / E.1. Hypothesis Testing with One Sample | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix E. Appendix E: Solution Sheets / E.2. Hypothesis Testing with Two Samples | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix E. Appendix E: Solution Sheets / E.3. The Chi-Square Distribution | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix E. Appendix E: Solution Sheets / E.4. F Distribution and One-Way ANOVA | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix F. Appendix F: Mathematical Phrases, Symbols, and Formulas / F.1. English Phrases Written Mathematically | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix F. Appendix F: Mathematical Phrases, Symbols, and Formulas / F.2. Formulas | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix F. Appendix F: Mathematical Phrases, Symbols, and Formulas / F.3. Symbols and Their Meanings | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix G. Appendix G: Notes for the TI-83, 83+, 84, 84+ Calculators / G.1. Quick Tips | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix G. Appendix G: Notes for the TI-83, 83+, 84, 84+ Calculators / G.2. Manipulating One-Variable Statistics | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix G. Appendix G: Notes for the TI-83, 83+, 84, 84+ Calculators / G.3. Drawing Histograms | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix G. Appendix G: Notes for the TI-83, 83+, 84, 84+ Calculators / G.4. Linear Regression | appendix | concept |
| IntroductoryStatistics-OP.pdf | Appendix G. Appendix G: Notes for the TI-83, 83+, 84, 84+ Calculators / G.5. TI-83, 83+, 84, 84+ instructions for distributions and tests | appendix | concept |
| IntroductoryStatistics-OP.pdf | Chapter 1. Sampling and Data / 1.1. Definitions of Statistics, Probability, and Key Terms | concept | key_terms |
| IntroductoryStatistics-OP.pdf | Chapter 1. Sampling and Data / 1.5. Data Collection Experiment | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 1. Sampling and Data / 1.6. Sampling Experiment | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 11. The Chi-Square Distribution / 11.2. Goodness-of-Fit Test | concept | exercises |
| IntroductoryStatistics-OP.pdf | Chapter 11. The Chi-Square Distribution / 11.3. Test of Independence | concept | exercises |
| IntroductoryStatistics-OP.pdf | Chapter 11. The Chi-Square Distribution / 11.4. Test for Homogeneity | concept | exercises |
| IntroductoryStatistics-OP.pdf | Chapter 11. The Chi-Square Distribution / 11.6. Test of a Single Variance | concept | exercises |
| IntroductoryStatistics-OP.pdf | Chapter 11. The Chi-Square Distribution / 11.7. Lab 1: Chi-Square Goodness-of-Fit | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 12. Linear Regression and Correlation / 12.7. Regression (Distance from School) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 13. F Distribution and One-Way ANOVA / 13.4. Test of Two Variances | concept | exercises |
| IntroductoryStatistics-OP.pdf | Chapter 13. F Distribution and One-Way ANOVA / 13.5. Lab: One-Way ANOVA | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 2. Descriptive Statistics / 2.8. Descriptive Statistics | summary | concept |
| IntroductoryStatistics-OP.pdf | Chapter 3. Probability Topics / 3.1. Terminology | concept | key_terms |
| IntroductoryStatistics-OP.pdf | Chapter 3. Probability Topics / 3.6. Probability Topics | summary | concept |
| IntroductoryStatistics-OP.pdf | Chapter 4. Discrete Random Variables / 4.7. Discrete Distribution (Playing Card Experiment) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 4. Discrete Random Variables / 4.8. Discrete Distribution (Lucky Dice Experiment) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 6. The Normal Distribution / 6.3. Normal Distribution (Lap Times) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 6. The Normal Distribution / 6.4. Normal Distribution (Pinkie Length) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 7. The Central Limit Theorem / 7.4. Central Limit Theorem (Pocket Change) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 7. The Central Limit Theorem / 7.5. Central Limit Theorem (Cookie Recipes) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 8. Confidence Intervals / 8.4. Confidence Interval (Home Costs) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 8. Confidence Intervals / 8.5. Confidence Interval (Place of Birth) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 8. Confidence Intervals / 8.6. Confidence Interval (Women's Heights) | exercises | concept |
| IntroductoryStatistics-OP.pdf | Chapter 9. Hypothesis Testing with One Sample / 9.5. Additional Information and Full Hypothesis Test Examples | concept | exercises |
| IntroductoryStatistics-OP.pdf | Introductory Statistics | front_matter | references |
| IntroductoryStatistics-OP.pdf | Preface / 1. About Introductory Statistics | front_matter | key_terms |
| IntroductoryStatistics-OP.pdf | Preface / 2. About Our Team | front_matter | key_terms |

## Candidate recall proxy (lexicon-free)

A page with four or more question marks is exercise dense. The proxy
asks how many of those pages end inside a block the roles called
`exercises`. No gate binds to it in this round. The dense-page counts
match the plan facts sheet exactly, which cross-checks the dump.

| Book | Dense pages | Dense pages in `exercises` blocks | Recall |
|---|---|---|---|
| Concepts of Biology | 34 | 30 | 0.882 |
| Introductory Statistics | 226 | 121 | 0.535 |
| Chemistry 2e | 132 | 125 | 0.947 |

## Policy savings (task 11)

Estimated tokens use the planner's four characters per token. Model
spend (deep only, two passes) is the same under both tables because the
deep roles are the same; the tables move the shallow and skip shares.

Conservative table (the shipped default):

| Book | Deep pages | Shallow pages | Skip pages | Deep tokens | Shallow tokens | Skip tokens |
|---|---|---|---|---|---|---|
| Concepts of Biology | 569 | 54 | 15 | 393,823 | 13,575 | 6,741 |
| Introductory Statistics | 476 | 383 | 4 | 243,009 | 177,663 | 1,870 |
| Chemistry 2e | 1028 | 293 | 10 | 537,391 | 124,181 | 6,681 |

Aggressive table (eval scenario):

| Book | Deep pages | Shallow pages | Skip pages | Deep tokens | Shallow tokens | Skip tokens |
|---|---|---|---|---|---|---|
| Concepts of Biology | 569 | 3 | 66 | 393,823 | 307 | 20,009 |
| Introductory Statistics | 476 | 44 | 343 | 243,009 | 18,600 | 160,933 |
| Chemistry 2e | 1028 | 72 | 231 | 537,391 | 19,061 | 111,801 |

## Insight metrics (task 12)

`evaluate_insight`, `probe_query`, and `load_insight_rows` are
implemented and covered by hermetic tests (100 percent module
coverage). The real-book arms, plan off and on, run under task 13
after the lanes merge; no real-book insight numbers exist yet.

## Gate commands (last lines, this worktree)

- `poe lint`: All checks passed!
- `poe types`: 3 errors, 8 warnings, 0 informations (the three
  pre-existing missing-import errors; zero findings in lane files)
- `poe dead-code`: exits 0, no findings
- `poe complexity`: exits 0, no findings
- `poe size-ratchet`: Size ratchet: PASS (report-only ratchet;
  baselines in scripts/quality-baselines.json)
- `poe ste`: 462 passed in 3.43s

Coverage of the three new modules under this lane's test files, with
`-W error`: 100 percent (insight), 98 percent (plan eval), 97 percent
(dump); 27 tests, zero warnings.


## End-to-end evidence (task 13)

Book: Concepts of Biology (`ConceptsOfBiology-LR.pdf`, 638 pages).
Both arms ran on the merged branch with a throwaway DuckDB file each
(`off.duckdb`, `on.duckdb` under the work dir; both left in place),
`textbook.parser: pypdf`, `extraction.backend: regex`, and
`textbook.plan_enabled` set only for the on arm. The run took about
ten minutes; embedding dominated. Embedding mode: `pooled` on both
arms (late chunking off).

Two-arm table (first run, conservative table with `index skip`):

| Metric | Plan off | Plan on |
|---|---|---|
| Ingest status | success | success |
| Chunks stored | 371 | 353 (deep 334, shallow 19) |
| Chunk chars | 1,674,849 | 1,629,845 |
| Embedding mode | pooled | pooled |
| Embed prompt tokens | 392,939 | 369,941 |
| Concepts / mentions | 0 / 0 | 977 / 6,097 |
| DEPENDS_ON edges | 0 | 0 |
| Sections | 0 | 137 |
| Linked section share | 0.0 | 1.000 |
| Largest component share | 0.0 | 1.151 (see limits) |
| Order violations | 0 | 0 |
| Boilerplate char share | 0.017 | 0.017 |
| Probe queries | 120 | 120 |
| probe_hit_at_5 | 0.700 | 0.675 |
| probe_hit_at_10 | 0.808 | 0.700 |

Gate verdicts (plan floors):

| Gate | Verdict | Numbers |
|---|---|---|
| Retrieval | **FAIL** | probe_hit_at_5 off 0.700, on 0.675; the floor is off minus 0.02 = 0.680, so the miss is 0.005 |
| Linked sections | PASS | 1.000 (floor 0.80) |
| Largest component | PASS | 1.151 reported (floor 0.80); deep-only reading is 1.000 |
| Order | PASS | 0 violations |
| Embed tokens | PASS | 392,939 off, 369,941 on (minus 5.9 percent) |

Overall: 4 of 5 gates pass; the retrieval gate misses by 0.005. The
numbers stand as measured; nothing was tuned.

Second run, after moving `index` from `skip` to `shallow` in the
conservative table (the index text is now embedded, still with no model
work; the hypothesis under test was that the dropped index caused the
retrieval loss):

| Metric | Plan off | Plan on |
|---|---|---|
| Ingest status | success | success |
| Chunks stored | 371 | 358 (deep 334, shallow 24) |
| Chunk chars | 1,674,849 | 1,656,816 |
| Embedding mode | pooled | pooled |
| Embed prompt tokens | 392,939 | 384,801 |
| Concepts / mentions | 0 / 0 | 977 / 6,587 |
| DEPENDS_ON edges | 0 | 0 |
| Sections | 0 | 138 |
| Linked section share | 0.0 | 1.000 |
| Largest component share | 0.0 | 1.160 |
| Order violations | 0 | 0 |
| Probe queries | 120 | 120 |
| probe_hit_at_5 | 0.700 | 0.667 |
| probe_hit_at_10 | 0.808 | 0.700 |

Gate verdicts, second run:

| Gate | Verdict | Numbers |
|---|---|---|
| Retrieval | **FAIL** | probe_hit_at_5 off 0.700, on 0.667; floor 0.680, miss 0.013 |
| Linked sections | PASS | 1.000 (floor 0.80) |
| Largest component | PASS | 1.160 reported (floor 0.80) |
| Order | PASS | 0 violations |
| Embed tokens | PASS | 392,939 off, 384,801 on (minus 2.1 percent) |

Limits and honest notes:

- The retrieval miss hypothesis was falsified: keeping the index
  embedded did not recover probe_hit_at_5 (0.675 to 0.667, miss 0.013
  against the 0.680 floor) and left probe_hit_at_10 unchanged at 0.700.
  The index chunk now competes for top-of-list slots on term queries
  instead of restoring them. The loss must come from the plan's other
  effect: the exercise and answer-key blocks that the plan drops or
  demotes carry dense term-to-section wording that the flag-off index
  used to match. Locating that loss needs a probe-level diff of the two
  rankings, which this round did not run.
- The plan still holds its other benefits on this run: connected
  sections (1.000), zero order violations, and a 2.1 percent embed
  token saving.
- The largest-component metric as implemented divides the size of the
  largest connected set (all sections) by the deep-section count, so
  it can exceed 1 when shallow sections join the component. On this
  run: 137 sections in one component over 119 deep sections gives
  1.151; counting deep sections only gives 1.000. Either reading
  passes the 0.80 floor. The metric definition needs one round of
  cleanup; the section ownership of task 13 kept the file untouched.
- DEPENDS_ON edges: 0. The strict first-appearance rule (two or more
  of a later deep section's terms first appearing in one earlier deep
  section) found no qualifying pairs on this book; the section graph
  connects through shared concepts alone. Order violations are zero
  against an empty edge set, which is a weak check this round.
- Linked-section density is near complete: a probed section connects
  to about 118 of the other 136 sections, so the 0.80 floors do not
  discriminate strongly on this book.
- The probe set (120 deep blocks of at least 1,500 characters) is
  identical across arms; hits map through stored chunk page ranges.

## Third E2E run (2026-12-25, byte-identical chunks)

The second run's retrieval miss came from the planner re-boundariying
chunks: `_kept_blocks` merged the pieces of one plan node into one big
block, so 67 of 358 on-arm chunks carried text no off-arm chunk had.
The fix makes the flag-on assemble step run the same
`assign_sections` and `section_blocks` pass as the flag-off path and
then annotate each block with its owning plan node's path, role, and
policy. Only a `skip` block loses text now, and the shipped
conservative table holds no skip cell, so the on arm keeps every
chunk.

Fresh work dir `e2e-r3`, Concepts of Biology, parser pypdf:

| Metric | Plan off | Plan on |
|---|---|---|
| Ingest status | success | success |
| Chunks stored | 371 | 371 (deep 353, shallow 18) |
| Chunk chars | 1,674,849 | 1,674,849 |
| Exact chunk-text overlap | — | 371/371 = 1.000 |
| Embedding mode | pooled | pooled |
| Embed prompt tokens | 392,939 | 392,939 |
| Concepts / mentions | 0 / 0 | 976 / 6,161 |
| DEPENDS_ON edges | 0 | 0 |
| Sections | 0 | 132 |
| Linked section share | 0.0 | 1.000 |
| Largest component share | 0.0 | 1.109 |
| Order violations | 0 | 0 |
| Probe queries | 120 | 120 |
| probe_hit_at_5 | 0.700 | 0.700 |
| probe_hit_at_10 | 0.808 | 0.808 |

Gate verdicts, third run:

| Gate | Verdict | Numbers |
|---|---|---|
| Retrieval | PASS | probe_hit_at_5 off 0.700, on 0.700; floor 0.680; hit_at_10 equal at 0.808 |
| Linked sections | PASS | 1.000 (floor 0.80) |
| Largest component | PASS | 1.109 reported (floor 0.80) |
| Order | PASS | 0 violations |
| Embed tokens | PASS | 392,939 off, 392,939 on (equal, as byte identity predicts) |

Notes:

- Chunk texts are byte-identical across arms by measurement, so the
  embeddings and the lexical index match the off arm exactly and
  retrieval parity holds by construction, not by chance.
- The second run's misses (hit_at_5 0.667, hit_at_10 0.700) came from
  re-boundaried chunks; the graph signal held through the fix (976
  concepts, 6,161 mentions, 132 sections, linked share 1.000).
- The index blocks stay embedded under the conservative table as
  shallow chunks (18 this run) and still feed the section graph.

## Precision round (2026-12-26)

Three upgrades landed on the branch: the ToC path header on planned
chunk text, Key Terms definitions on concept entities, and in-text
cross references as a second `DEPENDS_ON` lane. This section records
their gate reruns. The work dir was `e2e-pr2`, Concepts of Biology,
parser pypdf, regex extraction, one throwaway DuckDB per arm.

### Role eval rerun

Pooled macro-F1 is 0.977 against the 0.90 gate, and no gold `concept`
block carries the `skip` policy. Per book: Chemistry 2e 0.998,
Concepts of Biology 1.000, Introductory Statistics 0.822. The pooled
gate holds, so the round changed no role outcome.

### Definition coverage per book

| Book | Concepts | Defined | Coverage |
|---|---|---|---|
| Chemistry2e-OP.pdf | 648 | 648 | 1.000 |
| ConceptsOfBiology-LR.pdf | 977 | 977 | 1.000 |
| IntroductoryStatistics-OP.pdf | 343 | 342 | 0.997 |

Coverage sits near complete because the concept vocabulary is the
glossary's own term list. Every harvested term carries its line's
definition. The inline shape with an empty tail is the only gap.

### E2E, fourth run (headered chunks)

The header line adds the full ToC path to every kept chunk's text.
The graph stage strips that line before matching, so mentions and
concepts match the third run (977 concepts, 6,162 mentions).

| Metric | Plan off | Plan on |
|---|---|---|
| Ingest status | success | success |
| Chunks stored | 371 | 374 (deep 356, shallow 18) |
| Chunk chars | 1,674,849 | 1,697,694 |
| Embedding mode | pooled | pooled |
| Embed prompt tokens | 392,939 | 399,969 |
| Concepts / mentions | 0 / 0 | 977 / 6,162 |
| DEPENDS_ON edges | 0 | 472 (84 crossref, 388 first mention) |
| Sections | 0 | 132 |
| Linked section share | 0.0 | 1.000 |
| Largest component share | 0.0 | 1.109 |
| Order violations | 0 | 0 |
| Probe queries | 120 | 120 |
| probe_hit_at_5 | 0.700 | 0.742 |
| probe_hit_at_10 | 0.808 | 0.808 |

Gate verdicts, precision round:

| Gate | Verdict | Numbers |
|---|---|---|
| Retrieval (on at least off) | PASS | 0.700 off, 0.742 on (+0.042) |
| Linked sections | PASS | 1.000 (floor 0.80) |
| Largest component | PASS | 1.109 (floor 0.80) |
| Depends-on edges | PASS | 472 (must be > 0) |
| Order | PASS | 0 violations |
| Definition coverage | PASS | 0.997 to 1.000 (floor 0.50) |
| Embed tokens (x1.10) | PASS | 392,939 off, 399,969 on (+1.8 percent) |

Header token overhead, measured: 399,969 minus 392,939 is 7,030
prompt tokens, or 1.8 percent of the off-arm pass. The spec budget is
10 percent. The chunk count moved from 371 to 374 because the packing
math reserves the header's tokens, so three blocks repacked.

Cross-reference counts on the whole book: 135 backward pairs, 0
forward references, and 7 unmapped numberings. The backward pairs map
to 84 stored edges after the deep-only gate and the per-section cap.

### Loader correction and honest notes

- The third run's `DEPENDS_ON edges 0` was a measurement artifact.
  Its database held 433 first-mention edges; the eval loader joined
  relations to chunks on `chunk_id`, and those edges carried none, so
  the loader dropped them. DEPENDS_ON relations now anchor at their
  source section's first chunk, which makes them visible and gives
  graph reads an anchor. The eval loader also no longer lets a
  depends-on anchor mislabel the target section's path.
- The retrieval gate improved this round: the header puts the full
  section title at the top of every chunk, and the probe queries are
  section titles, so on-arm hits rose to 0.742. This is one book and
  one probe set; the gain is recorded, not generalized.
- Order violations stay zero, now against a non-empty edge set, which
  makes the check meaningful for the first time.

### Graph-walk arm (precision round, task 4)

A personalized PageRank over the section graph now boosts fused
candidates at query time when `textbook.plan_enabled` is on and the
document's section graph is non-empty. Seeds are the fused rows'
sections, weighted by fused rank. One walk covers seed, `MENTIONS`
concept, mentioning sections, and `DEPENDS_ON` prerequisites. A row's
score becomes fused score times (1 + 0.5 * walk score), and rows sort
by score descending, then section id, then fused position. Flag off
or an empty graph returns the rows untouched, byte for byte.

Fresh work dir `e2e-walk2`, same book and settings as the run above.
The third arm is the plan-on arm with the walk active.

| Metric | Plan off | Plan on, walk |
|---|---|---|
| Ingest status | success | success |
| Chunks stored | 371 | 374 (deep 356, shallow 18) |
| Embed prompt tokens | 392,939 | 399,969 (unchanged by the walk) |
| Concepts / mentions | 0 / 0 | 977 / 6,162 |
| DEPENDS_ON edges | 0 | 472 |
| Sections | 0 | 132 |
| Linked section share | 0.0 | 1.000 |
| Largest component share | 0.0 | 1.109 |
| Order violations | 0 | 0 |
| probe_hit_at_5 | 0.700 | 0.742 |
| probe_hit_at_10 | 0.808 | 0.808 |

Walk gate verdicts (pre-registered in the precision round):

| Gate | Verdict | Numbers |
|---|---|---|
| probe_hit_at_5, walk at least the plan-on arm | PASS | 0.742 = 0.742 |
| probe_hit_at_10, walk at least the plan-on arm | PASS | 0.808 = 0.808 |
| Order violations | PASS | 0 |
| Linked and largest component share | PASS | 1.000 / 1.109, unchanged |
| Embed tokens equal (the walk adds none) | PASS | 399,969 = 399,969 |

Boost stats, measured by replaying 219 section-title queries through
the product search with the walk off and on against the stored index:
1,405 of 2,190 top-10 rows moved rank (64.2 percent); the largest move
was 9 positions; 67 of 219 queries (30.6 percent) changed their top
hit. Hit counts held at parity while most rows moved, so on this book
the walk reorders candidates the fused score had ranked nearly
arbitrarily without moving the hits.

Honest notes:

- The first walk-arm run (work dir `e2e-walk`) never walked: the
  wiring grouped rows by a field the handler's rows do not carry, the
  degrade path returned the rows untouched, and its hit numbers were
  plain plan-on numbers. The bug is fixed, and a regression test pins
  the handler row shape.
- The walk's graph load adds two gateway reads per query on the plan
  on arm. No gate binds to query latency; nothing else changed.


## Saturation round (2026-12-26)

The ingest result now carries a `coverage` block on every completed
run, on every ingest surface and both storage backends. It holds the
run's compression, drop ledger, duplicate share, and section-graph
cohesion rows. One module owns the share math
(`ingestion.strategies.textbook_shares`), so this eval and the
envelope read the same implementation. The block is record-only: no
gate binds to it at ingest. The linked-section floor stays an eval
gate, unchanged.

One run produced the stored index: Concepts of Biology, plan on,
parser pypdf, one throwaway DuckDB under `e2e-sat`. The runner is
`python -m corpus_kb.eval.textbook_saturation_run`. The ingest result
matched the precision-round arm exactly: 374 chunks, 977 concepts,
132 sections, 399,969 embed prompt tokens, embedding mode pooled.
The three bit-level probes then ran offline over the stored vectors.

| Group | Metric | Value |
|---|---|---|
| Compression | raw words | 260,966 |
| Compression | embed prompt tokens | 399,969 |
| Compression | compression ratio | 1.5326 prompt tokens per raw word |
| Compression | drop ledger (243 plan rows) | 148 kept, 95 kept for review, 0 skipped |
| Compression | near-duplicate share (cosine >= 0.98) | 0.0 (all-pairs, not sampled) |
| Compression | boilerplate char share | 0.0173 |
| Cohesion | linked section share | 1.000 |
| Cohesion | component count | 1 |
| Cohesion | largest component share | 1.109 |
| Bit level | int8 fidelity min / mean / p5 | 0.99990 / 0.99996 / 0.99994 |
| Bit level | residual P10 / P50 / P90 | 0.640 / 0.786 / 1.000 |
| Bit level | chunks at cosine >= 0.30 / 0.40 / 0.50 | 1.000 / 1.000 / 0.987 |
| Bit level | discovery slope | 7.25 concepts per section |
| Bit level | plateau verdict | no (132 sections) |

PROPOSED thresholds for the next round's gates. All stay proposed
until distributions land on more books:

- Near-duplicate share ceiling at the 0.98 cosine. This book
  measured 0.0.
- Residual floor: the share of chunks within cosine 0.50 of a concept
  centroid. This book measured 0.987; a 0.95 floor is the candidate.
- int8 fidelity floor at p5 >= 0.995. This book measured 0.999936.
  The floor guards what issue #811's two-stage fix protects.
- The plateau verdict stays a record. A gate needs one curve
  convention across books first.

Honest notes:

- The largest component share exceeds 1.0 because the neighbor graph
  holds shallow sections too. That is bug #824. The round records the
  number and fixes nothing.
- `drop_ledger` reads the plan rows only; nothing re-classifies. The
  conservative policy table holds no skip cell, so every row lands in
  kept or kept for review.
- The runner pins the existing `embedding.late_chunking` key off. The
  recorded arm is the pooled embedder. With the latechunk extra
  present, the default true would run a full-document CPU forward
  pass instead.
- int8 fidelity reuses the arena kernel's own quantizer. The stored
  float32 index stays the exact reference.
- The residual is each chunk's best cosine against one centroid per
  concept. The near-1.0 P90 is expected here: the concept vocabulary
  is the glossary's own term list.
- Gate evidence for the three new modules, with `-W error`:
  `textbook_shares` 100 percent, pipeline `coverage` 99 percent,
  `textbook_saturation` 98 percent line coverage; 43 tests across the
  four touched test files, zero warnings.

## Scoreboard round (2026-12-27)

The scoreboard answers the owner question: does the traversal identify
all concepts, and does it encode them into the fewest units? One
runner, `python -m corpus_kb.eval.textbook_saturation_run`, now carries
one row per measure. The athena gate findings AM-1101..AM-1106 and
Rulings 1-8 bind every row. All new rows are PROPOSED and record-only.
The only gate this round stays the existing `linked >= 0.80` floor
(`GATE_FLOOR_LINKED`). No row promotes to a gate without a calibration
round on at least two golden books, and CI never gates on a row that
needs a golden book.

### Manifest (AM-1102, Ruling 1)

The report pins the plan state, so no row is readable without it:

- `policy_table`: the policy table in force. The runner rebuilds the
  plan with the pipeline's own defaults, so the name is
  `conservative`. That table holds no skip cell; skip is reachable
  only through budget demotions.
- `budget_tokens`: the budget state. None means no budget cap ran.
- `plan_version`: the plan schema, `textbook-plan/1`.
- `book_digest`: the sha256 of the ingested book.
- `blocks_by_role` and `block_policy_counts`: block counts, so a
  "policy != skip" row always has its traversal context.
- `reference_book_digest` and `reference_digest_matches`: the digest
  the index reference was parsed from, and whether it matches the book.

A run without a plan sets every field to None with reason code
`no_plan`.

### Concept universe (Ruling 2, AM-1104)

The universe is the union of three sources: index headwords from the
parsed reference, Key Terms from the plan's key_terms blocks (all of
them, skipped or not), and graph Concept entity names. The normal form
is exact: Unicode NFKC, then casefold, then runs of whitespace
collapse to one space, then strip. One normalized key is one concept.
Sub-entries are own concepts with the parent key recorded. Cross
references (`see`, `see also`) are not concepts: they are excluded and
counted as a separate class. Multi-page entries are one concept with
the page span kept: the recall row carries the summary
(`multi_page_entries`, `max`, `mean`) and each concept row carries its
own `page_span` (None when the concept is not index-sourced). Every
concept row records its sources and its raw
index spellings, so a merge is never silent. The universe is a sample
frame, not ground truth: concepts absent from all three sources are
invisible to every row, so recall carries the frame label below.

### Rows

| Row | Definition | Label | PROPOSED threshold and rationale | Cost class |
|---|---|---|---|---|
| `concept_recall` | Matchable index entries found in Key Terms or graph concepts, over matchable entries | index+KeyTerms frame recall | >= 0.85 on a golden book; the frame misses concepts outside index + Key Terms, so the floor stays below 1.0 | frame only: O(concepts) |
| `encoding_recall` | Concepts whose gloss block is traversed (policy != skip), over concepts with a gloss block | encoding recall: the gloss block is traversed | >= 0.95; the conservative table skips nothing, so demotions and overrides are the only losses | plan only: O(concepts + blocks) |
| `minimum_cover` | Greedy cover of gloss blocks; counting bound ceil(C / r_max); `optimal` only on equality, else the Chvatal band | minimum encoding cover | cover_size <= 1.5 x counting_bound on a golden book; measures how far the book is from one block per concept | plan only: O(concepts + blocks) |
| `traversal_efficiency` | Non-skip blocks over cover size | traversal efficiency | >= 0.5 on a golden book; the book spends at least half its traversal on gloss-bearing blocks | plan only: O(blocks) |
| `completeness_curve` | Blocks to reach 95 / 99 / 100 percent of the matchable universe, reading order and greedy best-first | completeness per traversed block | reading_order blocks_to_95 <= 0.4 x non-skip blocks; checks whether a few blocks carry most concepts | plan only: O(concepts + blocks) |
| `richness` | Per-concept mean cosine of mentioning chunk vectors to the concept's own centroid; bands over concepts | PROPOSED_UNCALIBRATED, record-only | none this round; a threshold needs the calibration round first | vectors loaded: O(mention vectors x dim) |
| `saturation_curve` | Plateau verdict on the per-step first-mention rate (re-based, see below) | record-only | none; a gate needs one curve convention across books first | no vectors: O(steps) |

### Matchability audit (Ruling 8(i))

The recall row carries the unmatched-by-construction counts:

- `crossrefs`: excluded `see`/`see also` lines, counted separately.
- `symbol_headwords`: entries whose key starts without a letter. No
  harvest rule can produce them, so they cannot match by construction.
- `normalization_collisions`: index lines that merged into another
  entry's normalized key. Each extra raw spelling counts once.

The matchable denominator is entries minus symbols minus collision
extras. The unmatched list is bounded at 100 and sorted. Recall is
null with reason code `no_matchable_entries` when nothing matchable
remains.

### The encoding test (Ruling 3, AM-1105)

A concept is encoded exactly when its gloss-bearing block has policy
!= skip. The gloss-bearing block is the first key_terms block whose
text yields the term in `harvest_definitions`, over all key_terms
blocks, skipped ones included. Two record-only columns ride with the
row: `mentioned_outside_gloss` (concepts mentioned in a block other
than their gloss block) and `skip_elsewhere_failures` (gloss block
skipped, concept mentioned in a traversed block elsewhere). The second
case is the informative failure: the pipeline uses the concept but
never encodes its gloss.

### Minimum cover (AM-1101, Ruling 6)

The cover is greedy over the gloss-block partition, ties broken by
block id. The lower bound is the counting bound ceil(C / r_max), never
called an LP relaxation. When greedy equals the bound, the report
claims optimality. When greedy exceeds it, the row reports the Chvatal
band on the true optimum: lower = max(counting bound,
ceil(greedy / H(r_max))), upper = greedy, where H(r_max) = 1 + 1/2 +
... + 1/r_max (Chvatal 1979). On this partition greedy always equals
the number of distinct gloss blocks, so the band is the honest report
when block sizes differ.

### Completeness-per-unit curve (Ruling 5)

The curve runs over the matchable universe: concepts with a gloss
block. Two deterministic orders: reading order (block id ascending)
and greedy best-first (most uncovered concepts first, ties by block
id). Each order reports the blocks needed to reach 95, 99, and 100
percent, with integer math. Universe entries without a gloss block are
reported alongside as `unmatchable_no_gloss_block`, never dropped
silently.

### Re-based saturation_curve (Ruling 5, AM-1103)

The old row OLS-sloped the cumulative first-mention series, which is
positive by construction on any real book, so `plateau` could never
honestly fire. That cumulative path is deleted. The row now reads the
per-step rate series directly (the counts are already per section):

- Trailing window `w = max(10, ceil(0.05 * steps))`.
- A plateau needs the window full, the series to hold at least `2 * w`
  steps (the minimum-steps guard, so the window is a trailing slice
  and not the whole story), the window slope at or under
  `epsilon_slope`, and the window mean rate at or under `epsilon_rate`.
- Both thresholds are 0.05 concepts per step, separately named and
  reported in every row, PROPOSED, never a gate (gate-owner ruling:
  the AND-rule is the binding plateau definition).

One note on the ruling's letter: Ruling 5 says "window slope <=
epsilon". A flat positive rate (one new concept every section, to the
end) has zero slope but is still discovery, so the window-mean guard
was added to keep it out of the plateau. The row reports both
`window_slope` and `window_mean_rate`, so either reading can be
recomputed from the same numbers. The round's test contract pins the
same rule: the verdict fires on a stopped rate series and stays off on
a positive-rate series.

### Richness (Ruling 4, all six labels in force)

- Status label `PROPOSED_UNCALIBRATED`; never a gate.
- The embedder and model are named: `embedder_model` holds the config
  model string, `model_sha256_16` holds its 16-hex sha256 digest, and
  `dimensions` rides along.
- The conflation caveat ships in the row: residuals mix noise, chunk
  length, and polysemy.
- Bands (P10/P50/P90), concept count, and vector count are on every
  row, plus the bootstrap CI below.
- `not_recall` is true and stated: richness never merges with, or
  reads as, recall.

The per-concept value is the mean cosine of the concept's mentioning
chunk vectors against that concept's own centroid prototype
(`exhaustiveness.unit_rows` and `max_cos_by_id`). Zero-vector fallback
concepts have no prototype and are skipped with the counts honest.

### Bootstrap CI (Ruling 8(ii))

Every CI is a percentile bootstrap of the median: seed 20261227,
1000 resamples, one `numpy.random.default_rng(seed)` stream, band at
2.5 and 97.5 percent. The same values give the same interval, byte for
byte. The seed and resample count ride in the row
(`bootstrap_seed`, `bootstrap_resamples`).

### Frozen reference (AM-1106)

The reference parse freezes with `format_version`
`textbook-index-reference/1` and the book digest inside. The PDF never
enters the repository. Regenerate and freeze the reference for one
golden book with:

```bash
python -m corpus_kb.eval.golden_fetch
PYTHONUTF8=1 python -c "from pathlib import Path; from corpus_kb.eval.textbook_index_reference import index_reference_from_pdf; print(index_reference_from_pdf(Path('concepts-of-biology.pdf')).to_json())" > cob-index-reference.json
```

The runner re-derives the same parse from the same bytes when the PDF
is present; pass the frozen file with `--index-reference` when it is
not. A `from_json` round-trip reproduces every field, and a foreign
format version is an error, never a silent reuse.

### Degradation and determinism (Ruling 7, Ruling 8(v))

No golden book means the reference rows emit explicit nulls with
reason code `no_golden_book`, never zeros. No plan means the plan rows
emit nulls with `no_plan`. An unparsable frozen file stops the run
with exit 2 and a plain message. Every list in the report sorts with
explicit tiebreakers: universe by key, unmatched list sorted, greedy
ties by block id, bootstrap seeded. The same run twice gives the same
bytes.

### Gate evidence

New modules: `eval/textbook_index_reference.py`,
`eval/textbook_saturation_frame.py`,
`eval/textbook_saturation_cover.py`,
`eval/textbook_saturation_scoreboard.py`; the re-based
`research/textbook_saturation.saturation_curve`; the wired
`eval/textbook_saturation_run.py`. Tests live beside them in
`tests/eval/` plus the updated runner and probe tests.

## Scoreboard v2 (2026-12-29, AM-25/AM-28)

Artifact `scoreboard_version` bumps 1 to 2 (AM-25c). Changes:

- The traversal-efficiency ratio row is retired (AM-25). Under the
  shipped conservative table it is a policy constant over the cover
  size, so it measures nothing the construct needs. The completeness
  curve, redundancy rows, and the new precision row carry the
  efficiency story instead.
- New precision row (AM-25a, `status: PROPOSED`, record only): junk
  share of the pipeline-emitted term list, with per-class counts. One
  shared classifier (`eval/textbook_saturation_recall.miss_cause`)
  serves both the miss causes (AM-28) fully auditable per entry, so
  the same defect never scores two ways.
- The unmatched list is uncapped (AM-28): every miss carries a cause
  class plus per-class counts.
- The merged term-list cap moves 1500 to 3000 (AM-28). The old value
  bound the W2 evidence arms exactly (richness n_concepts hit 1500 in
  both). Junk admitted past the cap is what the precision row makes
  visible.
- `near_dup_share` renders null when fewer than two vectors carry
  embeddings (AM-25b). Not measured never looks like measured zero.

AM-26/AM-27 (reference v2 hygiene, storage ladder) stay pending the
owner blessing and the ladder implementation round.

## Reference v2 and mention-incidence v2 (2026-12-29, AM-24/AM-26)

Owner-blessed re-baseline (one blessing, athena AM-24/AM-26 protocol).
The scoreboard runs at `scoreboard_version` 3.

Reference artifact: `FORMAT_VERSION` bumps
`textbook-index-reference/1` to `/2` (MAJOR; importers refuse a newer
major). The parse gains the hygiene pre-pass
(`eval/textbook_index_hygiene.py`), one pattern per rule with per-rule
drop counts on the artifact (`hygiene` dict):

- REF-H1 continuation merge: a short page-less, crossref-free line
  joins its page-bearing flush-left next line; an indented next line
  is a parent's sub-entry, so parent headings never join. A
  term-bearing follow joins only when the frozen matcher finds the
  merged headword word-bounded in the book's body text (athena
  dispatch 13, Q2: the pipeline is never consulted, so this is
  answer-key quality control, not circularity); a pages-only follow is
  structurally unambiguous and joins without validation. A rejected
  join keeps both lines as entries and counts `h1_join_rejected`.
- REF-H2 trailing page-ref/comma residue strip.
- REF-H3 one-letter divider lines drop.
- REF-H4 footer/URL lines drop.
- REF-H5 running-header lines in both print shapes (`628 INDEX`,
  `INDEX 629`) drop. The entry-page-list separator must consume a
  comma or space, so `F1, 181, 200` parses term `F1` instead of
  splitting the headword's last digit into the page list.

Regeneration command (from the repo root, golden book outside the
repo):

```
PYTHONUTF8=1 .venv/Scripts/python.exe -m corpus_kb.eval.textbook_saturation_run --pdf "$HOME/.corpus-kb/textbook-golden/ConceptsOfBiology-LR.pdf" --work-dir <dir> --parser pypdf --json
```

The runner re-parses the index each run; the hygiene counts ride the
recall row (`reference_hygiene`) and the dropped-line total is
`artifacts_removed` (H3+H4+H5). The AM-26 four-number decomposition
(matched_retained / matches_unlocked / artifacts_removed / recall_post)
stays null with reason code `no_retained_v1_reference` (athena AM-29):
the retained/unlocked pair compares the retained v1 artifact against
this parse, and the version-2 importer refuses the v1 artifact, so
relabeled matched/matchable numbers would be dishonest. The paired
decomposition, computed offline from the retained v1-era artifacts
(key-wise against the v1 universe's index-source keys), reconciles
exactly with the v1 scoreboard: matched_retained 1038 + 4 v1
fragment keys absorbed by validated joins (`characteristics`,
`compounds`, `principle`, `response` — mis-split wrap tails whose
standalone spellings matched only via fragment words) = the v1
matched 1042; matches_unlocked 1172, of which 134 are hygiene-gained;
artifacts_removed 40; recall_post 0.987363. The ml arm agrees
exactly (1172/1187); its precision row carries 43 junk keys
(34 digit-initial + 9 residue) from the GLiNER path — recorded as a
residue for the ml-arm extractor, not the deterministic benchmark.
AM-26b's 1,091 matchable prediction is retired, not violated
(AM-34): the number was formula-coupled to the old denominator; the
re-anchored prediction is entries − symbols ≈ 1,187 − 0. Comparability
break declared: the reference v2 row set is the benchmark; old
artifacts stay retained; raw cross-version comparisons are forbidden.
The recall denominator changed with the format bump: `matchable =
len(entries) − symbols` (dispatch 13, Q1). The v3 run exposed the old
formula as unsound — the collision-extras subtraction could put
matched above matchable, and v3 measured recall 1144/1088 = 1.051471,
an impossibility that forced the re-anchor. Slots count once; extra
spellings stay in the audit count (`normalization_collisions`).

Mention-incidence v2 (AM-24): `minimum_cover` and
`completeness_curve` re-derive their incidence from
`eval/textbook_saturation_incidence.coverage_by_mention` — a block
covers a concept when the shared frozen matcher
(`textbook_keyterms_freeze.term_matcher`/`find_terms`, AM-24b matcher
law) finds the concept key word-bounded in the block text. Concept
set = the encodable gloss frame (unchanged); eligible roles exclude
index, front matter, and appendix (AM-24a); key_terms stays eligible
(AM-24c feasibility: 34 concepts live only in their gloss block). The
`minimum_cover` row carries the one-off `degeneracy_check`
(cover size with the index eligible) as the exclusion evidence. The
recall matcher and formula are untouched; encoding recall stays
gloss-based (frozen).

## v3-chain fix batch (2026-12-29, dispatch 13: Q1-Q4 approved, AM-29..AM-34)

The first v3 evidence chain exposed three flaws; the fix batch (same
re-baseline, nothing shipped before it) corrects them. The first chain
measured recall 1144/1088 = 1.051471 — recall above 1 is impossible by
set semantics, and that impossibility forced the batch.

1. Sound denominator (Q1, above): matchable = len(entries) − symbols.
2. Validated REF-H1 joins (Q2): 79 shape-joins in the first v3 parse
   classified per pair by corpus check: 62 good / 17 bad. The 17 bad:
   4 running-header joins + 13 complete-headword misjoins. No
   structural discriminator exists (counterexamples kill indentation,
   capitalization, and alphabetical-order tests — good wraps
   `density-dependent + regulation` and `competitive exclusion +
   principle` ascend alphabetically exactly like the bad joins do), so
   the frozen matcher over the book's body text is the only exact
   discriminator. The fixed parse: 62 joins, 13 rejections, 9 headers
   dropped, 109 residue repairs; entries 1187; recall
   1172/1187 = 0.987363 against the v3 universe (the v4 chain
   re-derives the graph side).
3. REF-H5 + glue: 9 running headers dropped in both shapes; the
   separator fix kills the `F1` → term `F` glue parse (phantom `f`/`p`
   slots and `f1`/`f2` misclassification were the same root cause).
4. Classifier: `page_ref_residue` now requires a comma/space before
   the trailing digits, so co2, f1, f2, charge of +1 are real terms,
   not residue; a surviving one-letter key after the hygiene pass is a
   real single-letter headword (`P`, phosphorus), class
   `single_letter`, not divider junk.
5. Extraction backend: the regex backend's CapitalizedPhrase pattern
   was emitting section headings like "The Calvin Cycle" as concepts
   (33 article-initial junk concepts in the v3 run — all 33 carried
   metadata pattern=CapitalizedPhrase). The pattern now rejects
   article-initial names, the same rule the glossary paths apply.
6. Gazetteer: the license footer ("This content is available... at
   http://...") matched the inline-definition shape and leaked a term
   into key_terms; footer-marker line skip in both harvesters; the
   definitions-inline branch gains the article guard it lacked.
7. AM-30: the validated-join accept/reject paths carry body-page
   fixtures; AM-31: `index_reference_from_pdf` reads all pages so the
   validator sees the body (both flagged by athena dispatch 13).
8. AM-32 (P3, open): a line glued as `term161` with no separator now
   fails the entry shape and lands as a parent headword. Unmeasured
   frequency; misses stay visible per key. Optional probe counter
   recorded as a residue.

Per-item proof for the residual misses (v3 universe, the v4 chain
re-derives): 15 misses, all pipeline-side, zero parse artifacts.
Single-letter `p` (phosphorus, real entry "P, 181, 200"); 13 real
headwords no zero-hallucination harvester emits (bones, lateral, line,
litmus, paper, phase, pneumatic, spindle, mitotic, hormone receptors,
intracellular — all real entries with page lists the dump verified —
plus the MHC parent/sub fragments major histocompatibility, class
(MHC) I molecules, class (MHC) II molecule, whose pages the extraction
lost; index-seeding stays rejected). The pipeline does not emit these
terms from the book's own glossary/key_terms text, and the answer key
must not seed the pipeline.

## AM-27 storage ladder and AM-28 second-order items (cap/counter
reconciliation) stay queued.


