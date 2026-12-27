# Textbook weak supervision: spec (2026-12-25)

## Problem

The textbook strategy treats every page of a book the same way. It embeds, extracts, and
atomizes exercises, answer keys, references, and the index next to teaching content. Three
code facts cause this:

- `assign_sections` (`src/corpus_kb/ingestion/strategies/textbook_assemble.py:80`) keeps one
  flat title per page. The outline reader already records nesting depth
  (`OutlineBookmark.level`, `textbook_pages.py:66`), and the assembly drops it.
- Summary, Key Terms, and Review Questions blocks are not bookmarks in the golden books. They
  exist only as standalone heading lines inside sections.
- The default extractor covers six mention types and none is a concept type for textbook
  terms. A stored book is a large set of facts with few edges.

## Evidence

- Three golden OpenStax books carry 158 to 204 bookmarks each, all at depth 0 or 1. pypdf
  reads a whole book in 7 to 15 seconds on this machine, so a full read for planning is cheap.
- Structural headings appear as exact standalone lines (21 "Key Terms" lines in Concepts of
  Biology, one per chapter). Pages with four or more question marks run from 5.3 percent
  (Biology) to 26.2 percent (Statistics).
- Book order is an established distant-supervision signal for concept prerequisites. It is
  weak alone (precision 0.36 to 0.71) and stronger across chapter boundaries (F1 0.74). See
  Alatrash et al., arXiv:2509.05393. Pal, Arora, and Goyal use textbook order the same way
  (arXiv:2011.10337). Liang et al. formalized the recovery task (AAAI 2017, P@50 0.54).
- Chunk filtering cut a vector index by about 25 to 36 percent and kept retrieval quality near
  the baseline (Berdyugina, Cohen, Rioual, arXiv:2604.24334).
- Weak supervision works best when a model handles only the items the rules cannot label
  (FreeAL, EMNLP 2023, aclanthology 2023.emnlp-main.896). Escalation on uncertain items
  gained up to nine points at matched cost (arXiv:2610.07354).

## Goal

A textbook ingest plans itself from its own structure, spends tokens where insight is dense,
and proves the result with numbers.

1. **Plan.** `corpus-kb textbook plan <pdf>` reads the outline tree and the heading lines.
   Labeling functions vote on the role of each block. The plan prints roles, pages, and
   estimated tokens per block before any expensive work runs.
2. **Spend.** Each role maps to a policy. `deep` runs the full pipeline. `shallow` stores and
   embeds only. `skip` drops the block. A token budget demotes low-priority blocks first.
3. **Connect.** Key Terms blocks seed a term list. The list finds concept mentions in every
   kept block. Sections link to the concepts they mention and to the earlier sections that
   introduced those concepts (`DEPENDS_ON`).
4. **Prove.** A token-free harness scores role labels against hand labels and measures
   density, connectivity, redundancy, and retrieval on a real book with the plan off and on.

## Non-goals

- No new dependency and no lockfile change.
- No new catalogue operation. The plan command is a lifecycle command like `textbook scan`.
- No UI change. Related insights come from graph operations and from the full heading path on
  each search hit.
- No LLM role classifier for uncertain blocks in this round. The plan lists them for review,
  and they keep the `deep` policy.

## Design

### Blocks

A block is one bookmark or one structural heading line. `build_toc_tree` orders blocks by
page and keeps parent links. `attribute_pages` gives each block its own text. A heading block
shorter than 200 characters merges into its parent. A book with no outline yields one root
block with the `concept` role, so behavior equals the flag-off path.

### Roles

Eight roles form a closed set: `concept`, `summary`, `key_terms`, `exercises`, `references`,
`index`, `front_matter`, `appendix`.

Seven labeling functions vote. Each returns one role or `MISSING`:

| # | Signal | Votes from |
|---|--------|------------|
| 0 | `title_exact` | An exact heading lexicon |
| 1 | `title_starts` | A leading phrase lexicon |
| 2 | `title_keywords` | One role's keywords only; two roles means `MISSING` |
| 3 | `title_numbering` | Numbered chapters, sections, units, and parts mean `concept` |
| 4 | `book_position` | Before the first chapter means `front_matter`; "Appendix" and "Index" prefixes |
| 5 | `text_shape` | Question, reference, index, and definition density in the block text |
| 6 | `parent_exact` | The parent's exact role |

`aggregate_signals` (`src/corpus_kb/coding/aggregation.py:156`) combines the votes. This is the
approved weak-supervision aggregator, so the feature adds no new analysis math. An abstained
block takes the `concept` role and a review flag.

### Policies

| Role | Conservative table (default) | Aggressive table (eval scenario) |
|------|------------------------------|----------------------------------|
| `concept`, `summary`, `key_terms` | deep | deep |
| `exercises`, `appendix`, `front_matter`, `references` | shallow | skip (appendix stays shallow) |
| `index` | skip | skip |

`skip` needs a posterior of 0.90 or more and no review flag. Otherwise the block demotes to
`shallow`. A budget demotes blocks in this order: `front_matter`, `appendix`, `references`,
`exercises`, `key_terms`, `summary`, `concept`. `concept` and `summary` never go below
`shallow`.

### Plan file

`--write` saves `<cache_dir>/plans/<file_sha256>.json` with schema `textbook-plan/1`. Each
node row carries `path`, `role`, `probability`, `review`, `policy`, `override`, `start_page`,
`end_page`, and `est_tokens`. A user edits `override` to a role or a policy. The ingest reads
overrides by `path`. A changed file has a new digest, so stale overrides never apply.

### Flag

One new key, `textbook.plan_enabled`, default `false`. Flag off keeps every envelope and every
chunk byte-identical.

### Chunk metadata with the flag on

| Key | Value |
|-----|-------|
| `toc_path` | Titles from the root block to this block |
| `section_role` | The block role |
| `insight_policy` | `deep` or `shallow` |

`heading_path` becomes the full `toc_path`. `SearchResult.heading_path` already carries it.

### Pipeline policy

- Contextual blurbs are generated for `deep` chunks only.
- Model extraction runs on `deep` chunks only. `ExtractStats.notes` reports the skipped count.
- The structural graph stage runs after extraction. It harvests terms from `key_terms`
  blocks, finds mentions in every kept chunk, and writes entities and relations with
  `extractor_id="textbook_plan"`. A failure there logs one error line and never aborts ingest.

### Structural edges

- `Section MENTIONS Concept`, one per section and term, anchored at the first chunk that
  mentions the term.
- `Section DEPENDS_ON Section`, from a later section to an earlier one, when at least two of
  the later section's concepts first appear in the earlier section. A backward in-text cross
  reference (`see Section 4.2`) also names a candidate on its own. Each section keeps at most
  five such edges, ranked cross reference first, then shared count, then page order. A forward
  reference to a later section is a count in the stats, never an edge.

### Verification gates (pre-registered)

Role labels, against hand labels on the three golden books:

- Macro-F1 of at least 0.90.
- Zero `concept` blocks that end with the `skip` policy.

Real book, plan off against plan on:

- `probe_hit_at_5` with the plan on is at least the plan-off value minus 0.02.
- `linked_section_share` with the plan on is at least 0.80.
- `largest_component_share` with the plan on is at least 0.80.
- `depends_on_edges` is greater than zero with the plan on.
- `builds_on_order_violations` equals zero.
- Definition coverage, the share of concept entities that carry a definition, is at least
  0.50 per book.
- Embedding prompt tokens with the plan on stay within 1.10 times the plan-off value, when
  the provider reports them. The planned header line adds 8 to 15 prompt tokens per chunk.
  The budget absorbs that small cost.

## Decisions and rejected options

| Option | Verdict | Reason |
|--------|---------|--------|
| Snorkel as a dependency | Reject | Maintenance mode, and `aggregate_signals` already does the job |
| PyMuPDF for outlines | Reject | AGPL license, and pypdf already reads depth |
| RAPTOR or GraphRAG summaries | Reject | They spend LLM tokens to rebuild a hierarchy the book already has |
| New `PREREQUISITE` relation type | Reject | `DEPENDS_ON` is in the ontology |
| New catalogue operation | Reject | Lifecycle CLI command matches the `textbook scan` precedent |
| LLM labels for all blocks | Reject | Cost grows with book size, and rules already label most titles |
| LLM-written chunk context (contextual retrieval) | Reject | Deterministic ToC headers cost zero LLM tokens and reuse structure the book already has |
| Personalized graph walk at query time | Adopt | Seeds from fused candidates, one walk over mentions and prerequisites, zero new config |
| Ingest-end saturation report | Adopt | Record-only; gates proposed after distributions land |

## Risks

- Non-English books and unusual layouts abstain more. Abstained blocks stay `deep`, so the
  cost equals the flag-off path and the plan shows the review count.
- A Docling parse can split a heading line, so a heading block may differ from the preview.
  Overrides for those blocks then report as unmatched.
- An already-ingested book is skipped as unchanged when the flag changes. Delete it and
  ingest it again.
- `DEPENDS_ON` edges are candidates from order and repeated co-mention. This round proves
  coverage and order consistency, not semantic correctness. A gold check is the next round.

## Sources

- Alatrash, Chatti, Wibowo, Ain. Inferring Prerequisite Knowledge Concepts in Educational
  Knowledge Graphs: A Multi-criteria Approach. arXiv:2509.05393.
- Pal, Arora, Goyal. Finding Prerequisite Relations between Concepts using Related Textbooks.
  arXiv:2011.10337.
- Liang, Ye, Wu, Pursel, Giles. Recovering Concept Prerequisite Relations from University
  Course Dependencies. AAAI 2017.
- Liang, Wu, Huang, Giles. Measuring Prerequisite Relations Among Concepts. EMNLP 2015.
- Berdyugina, Cohen, Rioual. Reducing Redundancy in Retrieval-Augmented Generation through
  Chunk Filtering. arXiv:2604.24334.
- Xiao et al. FreeAL: Towards Human-Free Active Learning in the Era of Large Language Models.
  EMNLP 2023.
- Pishehvar, Morandi, Viswanathan. Evaluating Escalation Signals for LLM Routing.
  arXiv:2610.07354.
- Ratner et al. Data Programming: Creating Large Training Sets, Quickly. NSDI 2016.
