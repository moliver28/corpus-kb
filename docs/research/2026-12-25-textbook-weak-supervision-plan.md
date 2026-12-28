# Textbook Weak Supervision Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a textbook ingest plan itself from its own outline and headings, spend model tokens only where insight is dense, and prove density and connectivity with numbers.

**Architecture:** A token-free planner turns bookmarks and structural heading lines into a block tree. Seven labeling functions and the existing weak-supervision aggregator label each block's role. The role picks a policy (deep, shallow, skip). With `textbook.plan_enabled` the strategy builds chunks from kept blocks only, the pipeline skips model work on shallow chunks, and a structural stage writes concept and section edges. An eval harness scores roles against hand labels and measures a real book with the plan off and on.

**Tech Stack:** Python 3.11, pypdf (existing `[scan]` extra), numpy (existing base dependency), pytest, Typer CLI, DuckDB throwaway database for the end-to-end run.

**Spec:** `docs/research/2026-12-25-textbook-weak-supervision-spec.md`

## Execution shape

Three agents in three lanes. Lane A runs alone first. Lanes B and C then start from Lane A's tip in separate worktrees. The orchestrator merges B then C and runs the end-to-end evidence with Lane C.

| Lane | Agent | Tasks | Worktree | Branch |
|------|-------|-------|----------|--------|
| A | Agent 1 | 1 to 5 | `F:/Documents/ZCode/Corpus-kb-tb` | `feature/textbook-weak-supervision` |
| B | Agent 2 | 6 to 9 | `F:/Documents/ZCode/Corpus-kb-tb-b` | `feature/textbook-weak-supervision-b` |
| C | Agent 3 | 10 to 12, then 13 | `F:/Documents/ZCode/Corpus-kb-tb-c` | `feature/textbook-weak-supervision-c` |

File ownership is disjoint. Lane A owns `textbook_toc.py`, `textbook_roles.py`, `textbook_plan.py`, `cli/cli_textbook.py`, the config key, and `tests/fixtures/textbook_plan/`. Lane B owns `textbook*.py` strategy modules it did not create in Lane A, `tools/pipeline/*`, `ingestion/base.py`, and `docs/INGESTION.md`. Lane C owns `eval/textbook_*` modules, `tests/eval/`, and the eval report.

Verified facts (book stats, exact seams, storage shapes, gate commands) live in `.zcode/agent-tasks/textbook-plan-facts.md` in the main checkout. Every lane reads it first and needs no research.

## Global Constraints

- All new code lives under `src/corpus_kb/`. Tests mirror it under `tests/`.
- Absolute imports: `from corpus_kb.x import y`. Every file starts with `from __future__ import annotations`.
- Internal models are `@dataclass`. No `type: ignore`. No `Any` where a real type works.
- Source files stay at or below 250 lines. `textbook.py` is at its ceiling and must not grow by one line.
- Zero new dependencies. No lockfile edit. pypdf stays behind `[scan]` and loads lazily.
- Flag off is byte-identical. `textbook.plan_enabled` defaults to `false` in every config surface.
- The new key lands in every place that names `textbook.citations`: root `config.yaml`, packaged `src/corpus_kb/config.yaml`, `config_defaults_core.py`, `config_backend_matrix_records.py`, `validate_configs.py` (`RUNTIME_CONFIG_KEYS` and `_textbook_block_errors`), `tests/test_search_honesty.py`, `tests/test_validate_configs.py`, and the key table in `docs/INGESTION.md`.
- User-facing strings, docstrings, and docs use plain English. Sentences stay at 20 words or fewer.
- Errors go through `corpus_kb.errors`. No new catalogue operation. The plan command is a lifecycle command like `textbook scan`.
- Output is deterministic. Sort with explicit tiebreakers.
- The size ratchet freezes every file already over 250 lines at its current count. Lanes must not add a line to `tests/test_search_honesty.py`, `tests/test_validate_configs.py`, `tests/test_textbook_assembly.py`, `tests/test_textbook_strategy.py`, `tests/test_queue_tools.py`, or `config_defaults_core.py`. New assertions go in new test files.
- Tests add zero pytest warnings. Changed lines need 90 percent coverage or more. `vulture` counts only references in `src/`.
- Run gates through poe: `poe lint`, `poe types`, `poe verify`, `poe gen`. Zero new warnings. Diff cover is 90 percent or more on new lines.
- Never touch the owner's master database. End-to-end runs use throwaway DuckDB files in a work directory.
- Commit subjects match `(feat|fix|docs|chore|test|refactor|perf)(scope)?: <text>`. Every non-blank line is under 500 characters.

## Worktree setup (each lane)

Run from the lane worktree:

```bash
uv sync --locked --python 3.11 --extra dev --extra scan --extra duckdb
uv run pytest tests/test_textbook_assembly.py -q
```

If `import magic` hangs, run `uv pip install --force-reinstall --no-deps python-magic-bin` in that worktree's `.venv`. The main checkout's virtualenv serves the main checkout's source, so never use it for lane tests.

A Bash command that names a `src/corpus_kb/...` path can be denied as a source write. Inspect source with the Read tool or `smart_read` in 4000-byte chunks. Split commands that the gate denies. Subagent `git commit` calls pass. Never push.

## Review Focus

1. A PDF with no bookmarks must still ingest. The plan is one root block with the `concept` role, and the chunks equal the flag-off chunks. Test: Task 6, `test_flag_on_no_outline_matches_flag_off_chunks`.
2. Outline depths can skip a level or repeat a page. The tree normalizes depth to parent plus one and keeps page order stable. Test: Task 1, `test_build_toc_tree_normalizes_skipped_depth`.
3. A body line can equal a heading word by accident. A heading block under 200 characters merges into its parent. Test: Task 1, `test_short_heading_block_merges_into_parent`.
4. A book in another language or layout makes every function abstain. Every block keeps the `concept` role and the `deep` policy, and the plan reports the review count. Test: Task 2, `test_label_roles_abstain_becomes_concept_review`.
5. A saved plan can be stale or corrupt. A different file digest gives a different plan path. A corrupt file loads as `None` with no error. Test: Task 3, `test_load_plan_returns_none_for_missing_or_corrupt_file`.

---

## Lane A

### Task 1: Block tree (`textbook_toc.py`)

**Files:**
- Create: `src/corpus_kb/ingestion/strategies/textbook_toc.py`
- Test: `tests/test_textbook_toc.py`

**Interfaces:**
- Consumes: `OutlineBookmark(title, page, level)` from `textbook_pages.py`.
- Produces: `TocNode`, `TextPiece`, `ROLES`, `ROLE_INDEX`, `MIN_BLOCK_CHARS = 200`, `normalize_title(text) -> str`, `strip_numbering(title) -> str`, `build_toc_tree(bookmarks, page_texts, candidate_headings, root_title="(whole book)") -> list[TocNode]`, `attribute_pages(nodes, page_texts) -> list[TextPiece]`, `node_path(nodes, index) -> list[str]`, `path_key(nodes, index) -> str`.

`TocNode` fields, in order: `title: str`, `level: int`, `kind: str` (`"bookmark"`, `"heading"`, or `"root"`), `start_page: int`, `end_page: int`, `parent: int | None`, `text: str`. `end_page` includes descendants. `text` is the block's own content, without its heading children. `TextPiece` fields: `node: int`, `page: int`, `text: str`.

`build_toc_tree` rules:
- Bookmark depth is `min(given level, previous bookmark level + 1)`. The parent is the nearest earlier bookmark with a smaller level.
- A line whose normalized form is in `candidate_headings` opens a heading block under the open bookmark. Its level is the bookmark level plus one.
- `attribute_pages` starts a piece at each page start for the deepest bookmark that starts on that page. A heading line ends the current piece. The heading line itself is dropped from every piece.
- A heading block with under `MIN_BLOCK_CHARS` of own text is removed. Its pieces return to its parent. Then run `attribute_pages` again on the final nodes.
- No bookmarks yields one `root` node from page 1 to the last page.
- `normalize_title` collapses whitespace, strips ends, and removes a trailing `*`. `strip_numbering` applies `normalize_title` and then removes a leading `12.3.` or `Chapter 12.` or `Appendix B:`.

- [ ] **Step 1: Write the failing tests**

```python
def test_build_toc_tree_keeps_depth_and_parent():
    bookmarks = [OutlineBookmark("Preface", 3, 0), OutlineBookmark("Chapter 1. Intro", 10, 0),
                 OutlineBookmark("1.1 Themes*", 12, 1), OutlineBookmark("Chapter 2. Next", 30, 0)]
    pages = [""] * 40
    nodes = build_toc_tree(bookmarks, pages, frozenset())
    assert [n.title for n in nodes] == ["Preface", "Chapter 1. Intro", "1.1 Themes", "Chapter 2. Next"]
    assert (nodes[2].parent, nodes[2].level, nodes[2].end_page) == (1, 1, 29)
    assert nodes[0].end_page == 9

def test_build_toc_tree_normalizes_skipped_depth():
    nodes = build_toc_tree([OutlineBookmark("A", 1, 0), OutlineBookmark("B", 5, 2)], ["x" * 50] * 9, frozenset())
    assert (nodes[1].level, nodes[1].parent) == (1, 0)

def test_build_toc_tree_no_bookmarks_yields_one_root():
    nodes = build_toc_tree([], ["x"] * 4, frozenset({"Key Terms"}))
    assert [(n.kind, n.start_page, n.end_page, n.level) for n in nodes] == [("root", 1, 4, 0)]

def test_short_heading_block_merges_into_parent():
    pages = ["body text " * 40 + "\nKey Terms\nsmall"] + ["tail " * 10] * 3
    nodes = build_toc_tree([OutlineBookmark("1.1 Cell", 1, 0)], pages, frozenset({"key terms"}))
    assert [n.title for n in nodes] == ["1.1 Cell"]

def test_attribute_pages_splits_at_heading_and_drops_the_line():
    pages = ["before " * 60 + "\nSummary\n" + "after " * 60, "more " * 60]
    nodes = build_toc_tree([OutlineBookmark("1.1 Cell", 1, 0)], pages, frozenset({"summary"}))
    pieces = attribute_pages(nodes, pages)
    assert [(p.node, p.page) for p in pieces] == [(0, 1), (1, 1), (1, 2)]
    assert all("Summary" not in p.text for p in pieces)

def test_path_key_joins_ancestor_titles():
    nodes = build_toc_tree([OutlineBookmark("Chapter 1. A", 1, 0), OutlineBookmark("1.1 B", 1, 1)], ["x"] * 2, frozenset())
    assert path_key(nodes, 1) == "Chapter 1. A / 1.1 B"
    assert strip_numbering("3.2. Phases of Matter*") == "Phases of Matter"
```

- [ ] **Step 2: Run `uv run pytest tests/test_textbook_toc.py -q` and confirm ImportError**
- [ ] **Step 3: Implement `textbook_toc.py`** with the rules above.
- [ ] **Step 4: Run the tests and confirm PASS**
- [ ] **Step 5: Commit** `feat(textbook): add the block tree for textbook plans`

### Task 2: Role labeling functions (`textbook_roles.py`)

**Files:**
- Create: `src/corpus_kb/ingestion/strategies/textbook_roles.py`
- Create: `tests/fixtures/textbook_plan/openstax_toc.json`
- Test: `tests/test_textbook_roles.py`

**Interfaces:**
- Consumes: `TocNode`, `ROLES`, `ROLE_INDEX`, `normalize_title` (Task 1). `aggregate_signals` and `MISSING` from `corpus_kb.coding.aggregation`.
- Produces: `ROLE_MIN_SIGNALS = 3`, `CANDIDATE_HEADINGS: frozenset[str]`, `N_SIGNALS = 7`, `RoleLabel(role: str, probability: float, review: bool, abstained: bool)`, `role_signals(nodes) -> np.ndarray`, `label_roles(nodes) -> list[RoleLabel]`.

Signal columns, in order: 0 `title_exact`, 1 `title_starts`, 2 `title_keywords`, 3 `title_numbering`, 4 `book_position`, 5 `text_shape`, 6 `parent_exact`. A cell holds a `ROLE_INDEX` value or `MISSING`.

Seed lexicons, all matched on `normalize_title(title).casefold()`:

| Role | Exact | Starts | Keywords |
|------|-------|--------|----------|
| `summary` | summary, chapter summary, section summary, key concepts and summary | summary, key takeaways, recap, chapter review | summary, recap |
| `key_terms` | key terms, glossary, vocabulary, terminology | key terms, glossary | glossary, key terms, vocabulary, terminology |
| `exercises` | review questions, critical thinking questions, visual connection questions, review, practice, exercises, problems, solutions, answers, answer key | review questions, critical thinking, visual connection, practice, exercises, problems, solutions, answers, answer key, homework, bringing it together, end of chapter exercises, self check | question, questions, exercise, exercises, problem, problems, quiz, test, tests, practice, homework, solution, solutions, answer, answers |
| `references` | references, footnotes, bibliography, works cited, further reading, literature cited | references, footnotes, bibliography, works cited, further reading, literature cited | reference, references, bibliography, citation, citations, footnote, footnotes |
| `index` | index, subject index, name index | index | index |
| `front_matter` | preface, foreword, acknowledgments, acknowledgements, dedication, contents | about openstax, about our team, about the authors, preface, foreword, acknowledg, dedication | preface, foreword, acknowledgments |
| `appendix` | none | appendix | appendix, appendices |

- Keywords match as whole words on the casefolded title. `title_starts` matches a casefolded prefix.
- `title_numbering` votes `concept` when the title matches `^(\d+(\.\d+)*[.)]?|chapter\s+[\divxlc]+[.:]?|unit\s+\w+|part\s+\w+)\s+\S`.
- `book_position` votes `front_matter` when `start_page` is before the first node where `title_numbering` fired or the title starts with "chapter". It votes `appendix` or `index` for those exact prefixes. When no such chapter node exists, the `front_matter` vote is `MISSING`. Otherwise `MISSING`.
- `text_shape` reads the first 4000 characters of `node.text` and checks in this order: index lines (40 percent or more of non-empty lines match `^[A-Za-z][^,]{0,40}, \d+(, \d+)*$`) give `index`. Reference markers (`doi.org`, `http`, `Retrieved`, `ISBN`, `pp\. \d`, `Journal`, `Press`) at one per 500 characters or more give `references`. Question marks at one per 250 characters or more, with three or more in total, give `exercises`. Definition patterns (`\b(is|are|refers to|refer to|means|is defined as)\b` within 40 characters after a line start) at one per 900 characters or more give `key_terms`. Otherwise `MISSING`.
- `parent_exact` votes the parent's exact or prefix role from the table above. Otherwise `MISSING`.
- `CANDIDATE_HEADINGS` is the union of the exact titles for `summary`, `key_terms`, `exercises`, and `references`, casefolded.
- `label_roles` calls `aggregate_signals(role_signals(nodes), n_classes=len(ROLES), min_signals=ROLE_MIN_SIGNALS)`. A node whose signals are all `MISSING` is abstained before the aggregator runs. When no node has a vote, every node is abstained. An abstained node gets `role="concept"`, `review=True`, `abstained=True`.

Fixture: write `tests/fixtures/textbook_plan/openstax_toc.json` from the three golden books in `~/.corpus-kb/textbook-golden`. Shape: `{"license": "CC-BY-4.0", "source": "OpenStax", "books": {"<filename>": {"sha256": "...", "pages": 638, "bookmarks": [[page, level, "title"], ...]}}}`. Use the outline reader from Task 1's module. The three files are `ConceptsOfBiology-LR.pdf`, `IntroductoryStatistics-OP.pdf`, and `Chemistry2e-OP.pdf`.

- [ ] **Step 1: Write the failing tests**

```python
EX, KT, RF, IX, FM, AP, CO = (ROLE_INDEX[r] for r in
    ("exercises", "key_terms", "references", "index", "front_matter", "appendix", "concept"))

def node(title, level=0, page=10, parent=None, text="plain text " * 50):
    return TocNode(title, level, "bookmark", page, page, parent, text)

def test_each_signal_votes_or_abstains():
    s = role_signals([node("The Big Picture")])
    assert (s == MISSING).all()
    s = role_signals([node("Review Questions")]); assert s[0, 0] == EX
    s = role_signals([node("Questions and References")]); assert s[0, 2] == MISSING
    s = role_signals([node("3.2. Cell Structure")]); assert s[0, 3] == CO
    s = role_signals([node("Preface", page=3)] + [node("Chapter 1. Start", page=10)])
    assert (s[0, 4], s[1, 3]) == (FM, CO)
    s = role_signals([node("Index")]); assert s[0, 4] == IX

def test_text_shape_votes_from_block_text():
    q = node("Block", text="What is life? Why? How? " * 20)
    r = node("Block", text="Smith, J. Journal of X. https://doi.org/10.1/x. Retrieved 2020. " * 10)
    i = node("Block", text="\n".join(f"term{k}, {100 + k}, {200 + k}" for k in range(30)))
    d = node("Block", text="Osmosis is the movement of water. Homeostasis refers to balance. " * 8)
    assert [role_signals([n])[0, 5] for n in (q, r, i, d)] == [EX, RF, IX, KT]

def test_parent_exact_votes_for_child():
    s = role_signals([node("Answer Key"), node("Chapter 10", 1, 500, 0)])
    assert s[1, 6] == EX

def test_label_roles_uses_the_shared_aggregator(monkeypatch):
    seen = {}
    def fake(signals, n_classes, *, min_signals):
        seen.update(n_classes=n_classes, min_signals=min_signals)
        raise SystemExit
    monkeypatch.setattr(textbook_roles, "aggregate_signals", fake)
    with pytest.raises(SystemExit):
        label_roles([node("Preface", page=3)])
    assert seen == {"n_classes": len(ROLES), "min_signals": 3}

def test_label_roles_abstain_becomes_concept_review():
    labels = label_roles([node("The Big Picture"), node("Another One")])
    assert all(l.role == "concept" and l.review and l.abstained for l in labels)

@pytest.mark.parametrize("title, expected", [
    ("Preface", "front_matter"), ("Chapter 1. Essential Ideas", "concept"),
    ("Index", "index"), ("Appendix A. Appendix A: Review Exercises (Ch 3-13)", "appendix"),
    ("Glossary", "key_terms"), ("1.2. Phases and Classification of Matter", "concept"),
])
def test_golden_titles_label_correctly(title, expected):
    assert label_roles([node(title)])[0].role == expected
```

- [ ] **Step 2: Run the tests and confirm failure**
- [ ] **Step 3: Implement `textbook_roles.py` and write the fixture**
- [ ] **Step 4: Run the tests and confirm PASS. If a golden title misses, change a lexicon, never a test title.**
- [ ] **Step 5: Commit** `feat(textbook): label textbook block roles with weak supervision`

### Task 3: Plan (`textbook_plan.py`)

**Files:**
- Create: `src/corpus_kb/ingestion/strategies/textbook_plan.py`
- Test: `tests/test_textbook_plan.py`

**Interfaces:**
- Consumes: `TocNode`, `attribute_pages` (Task 1). `RoleLabel` (Task 2). `estimate_tokens` from `corpus_kb.chunking.hierarchy`.
- Produces: `PLAN_SCHEMA = "textbook-plan/1"`, `POLICIES = ("deep", "shallow", "skip")`, `DEFAULT_POLICY`, `AGGRESSIVE_POLICY`, `ROLE_PRIORITY = ("front_matter", "appendix", "references", "exercises", "key_terms", "summary", "concept")`, `SKIP_MIN_PROBABILITY = 0.9`, `LLM_CALLS_PER_DEEP_CHUNK = 2`, `PlanNode`, `TextbookPlan`, `node_policy(role, probability, review, table) -> str`, `make_plan(...)`, `apply_budget(nodes, budget_tokens) -> list[PlanNode]`, `plan_path(cache_dir, file_sha256) -> Path`, `save_plan(plan, cache_dir) -> Path`, `load_plan(cache_dir, file_sha256) -> TextbookPlan | None`, `overrides_from(plan) -> dict[str, str]`, `summary_dict(plan) -> dict[str, object]`.

`PlanNode` fields, in order: `node: TocNode`, `path: list[str]`, `role: str`, `probability: float`, `review: bool`, `policy: str`, `est_tokens: int`, `override: str | None = None`. Add a `path_key` property that joins `path` with `" / "`.

`TextbookPlan` fields, in order: `title: str`, `file_sha256: str`, `page_count: int`, `policy_name: str`, `budget_tokens: int | None`, `nodes: list[PlanNode]`, `warnings: tuple[str, ...]`. `by_path()` returns a dict from `path_key` to `PlanNode`.

```python
def make_plan(title: str, file_sha256: str, page_texts: list[str], nodes: list[TocNode],
              labels: list[RoleLabel], *, policy_name: str = "conservative",
              table: dict[str, str] | None = None, budget_tokens: int | None = None,
              overrides: dict[str, str] | None = None) -> TextbookPlan
```

Rules:
- `node_policy` maps the role through the table. A `skip` result needs `probability >= SKIP_MIN_PROBABILITY` and `review is False`. Otherwise it returns `shallow`.
- An override value that is a role replaces the role, then the policy comes from the table. An override value that is a policy replaces the policy. Record the value in `override`.
- An override key with no matching node adds a warning that starts with `"override matched no block:"`.
- A page counts toward the policy of the node that owns its last piece (`attribute_pages`). Page counts sum to `page_count`.
- `est_tokens` is `estimate_tokens(node.text)`. `est_llm_tokens` is `est_tokens * LLM_CALLS_PER_DEEP_CHUNK` for `deep` nodes and 0 otherwise.
- `apply_budget` demotes one step (`deep` to `shallow`, `shallow` to `skip`) in `ROLE_PRIORITY` order, then by larger `est_tokens` first, then by node order. It stops when the total estimated tokens are at or under the budget. `concept` and `summary` never go below `shallow`. It returns new `PlanNode` values.
- `save_plan` writes JSON with `schema`, `file_sha256`, `title`, `page_count`, `policy_name`, `budget_tokens`, and `nodes`. Each node row has `path`, `role`, `probability`, `review`, `policy`, `override`, `start_page`, `end_page`, and `est_tokens`. It writes to a temporary file in the same directory and then replaces the target.
- `load_plan` returns `None` for a missing file, bad JSON, or another `schema`.
- `summary_dict` returns `{"nodes", "roles", "pages", "est_tokens", "est_llm_tokens", "review_count", "override_count", "policy_name"}`. The `roles`, `pages`, `est_tokens`, and `est_llm_tokens` values are dicts from name to count.

- [ ] **Step 1: Write the failing tests**

```python
def test_node_policy_skip_needs_confidence():
    assert node_policy("index", 0.97, False, DEFAULT_POLICY) == "skip"
    assert node_policy("index", 0.70, False, DEFAULT_POLICY) == "shallow"
    assert node_policy("index", 0.97, True, DEFAULT_POLICY) == "shallow"
    assert node_policy("concept", 0.97, False, DEFAULT_POLICY) == "deep"

def test_make_plan_counts_pages_and_tokens(tmp_path):
    pages = ["a" * 400, "b" * 400, "c" * 400]
    nodes = [TocNode("Preface", 0, "bookmark", 1, 1, None, "a" * 400),
             TocNode("Index", 0, "bookmark", 2, 3, None, "b" * 400 + "c" * 400)]
    labels = [RoleLabel("front_matter", 0.99, False, False), RoleLabel("index", 0.99, False, False)]
    plan = make_plan("Book", "abc", pages, nodes, labels)
    assert [p.policy for p in plan.nodes] == ["shallow", "skip"]
    assert plan.totals()["pages"] == {"deep": 0, "shallow": 1, "skip": 2}
    assert plan.totals()["est_tokens"]["skip"] == 200

def test_budget_demotes_low_priority_first(tmp_path):
    nodes = [PlanNode(TocNode("A", 0, "bookmark", 1, 1, None, ""), ["A"], "front_matter", 0.99, False, "shallow", 100),
             PlanNode(TocNode("B", 0, "bookmark", 2, 2, None, ""), ["B"], "concept", 0.99, False, "deep", 100)]
    out = apply_budget(nodes, 150)
    assert [p.policy for p in out] == ["skip", "shallow"]

def test_save_load_round_trip_and_corrupt_file(tmp_path):
    plan = make_plan("Book", "abc", ["x" * 400], [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
                     [RoleLabel("concept", 0.99, False, False)])
    path = save_plan(plan, tmp_path)
    assert path == plan_path(tmp_path, "abc") and load_plan(tmp_path, "abc").nodes == plan.nodes
    path.write_text("{not json", encoding="utf-8")
    assert load_plan(tmp_path, "abc") is None and load_plan(tmp_path, "zzz") is None

def test_overrides_apply_by_path_and_report_unknown():
    plan = make_plan("Book", "abc", ["x" * 400], [TocNode("Ch 1", 0, "bookmark", 1, 1, None, "x" * 400)],
                     [RoleLabel("concept", 0.99, False, False)], overrides={"Ch 1": "shallow", "Nope": "skip"})
    assert (plan.nodes[0].policy, plan.nodes[0].override) == ("shallow", "shallow")
    assert plan.warnings[0].startswith("override matched no block:")
```

- [ ] **Step 2: Run the tests and confirm failure**
- [ ] **Step 3: Implement `textbook_plan.py`**
- [ ] **Step 4: Run the tests and confirm PASS**
- [ ] **Step 5: Commit** `feat(textbook): build textbook plans with roles and policies`

### Task 4: The `textbook.plan_enabled` key

**Files:**
- Modify: every location in Global Constraints that names `textbook.citations`
- Modify: `src/corpus_kb/ingestion/strategies/textbook_settings.py`
- Test: new `tests/test_textbook_plan_settings.py`. In the capped files, `tests/test_search_honesty.py` gains the key on the `textbook.citations` line only. `tests/test_validate_configs.py` and `tests/test_textbook_assembly.py` stay at their current line counts.

**Interfaces:**
- Produces: `DEFAULT_PLAN_ENABLED = False`. `TextbookSettings.plan_enabled: bool`. `settings_from` reads `plan_enabled`.

- [ ] **Step 1: Add the failing assertions**

In the new `tests/test_textbook_plan_settings.py`:

```python
def test_plan_enabled_defaults_false_and_reads_a_flag():
    assert settings_from({}).plan_enabled is False
    assert settings_from({"textbook": {"plan_enabled": True}}).plan_enabled is True
    assert settings_from({"textbook": {"plan_enabled": "yes"}}).plan_enabled is False
```

In the same file, mirror the `textbook.citations` assertions from `tests/test_validate_configs.py`: `RUNTIME_CONFIG_KEYS["textbook.plan_enabled"] is bool`, the default is `False` in both config files, and `_textbook_block_errors` accepts `True` and rejects `"yes"`. In `tests/test_search_honesty.py`, add `"textbook.plan_enabled": bool` on the `textbook.citations` line.

- [ ] **Step 2: Run the three test files and confirm failure**
- [ ] **Step 3: Add the key to every location and to `TextbookSettings`**
- [ ] **Step 4: Run `poe validate-configs`, `poe config-backend-parity`, and the three test files. Confirm PASS.**
- [ ] **Step 5: Commit** `feat(textbook): add the textbook.plan_enabled key`

### Task 5: `corpus-kb textbook plan` command

**Files:**
- Modify: `src/corpus_kb/cli/cli_textbook.py`
- Modify: `docs/INGESTION.md` (key table row and a "Plan a book" subsection after "Outline enrichment")
- Test: `tests/test_textbook_plan_cli.py`

**Interfaces:**
- Consumes: `read_outline` from `textbook_pages.py`. Task 1 to 3 functions. `plan_path`, `save_plan`, `load_plan`, `overrides_from`.
- Produces: `corpus-kb textbook plan <PDF> [--json] [--write] [--budget-tokens N] [--policy conservative|aggressive]`. Exit `EXIT_OK` on success and the `CorpusError` exit code otherwise.

Behavior:
- Read pages with pypdf, lazily, under `_quiet_pdf_chatter()`. Page text is `page.extract_text() or ""`. A page that fails to extract yields an empty string.
- Build the tree with `CANDIDATE_HEADINGS`, label roles, then call `make_plan` with overrides from a saved plan when one exists.
- `--budget-tokens` applies `apply_budget`. `--policy aggressive` uses `AGGRESSIVE_POLICY` and the name `"aggressive"`.
- `--write` saves the plan and prints its path.
- Plain output: a header line `textbook plan: <title>, <pages> pages, <nodes> blocks, <review> to review`. Then totals by policy. Then one row per block: pages, role, policy, estimated tokens, and path. A `*` follows the role of a block to review. Then one sentence that says to edit the plan file and set `textbook.plan_enabled: true`.

- [ ] **Step 1: Write the failing tests.** Fixtures in the test module: `runner` is a Typer `CliRunner`. `fake_book` patches the page reader where `cli_textbook` reads pages, so it returns four pages: a Preface page, two body pages under a `Chapter 1. Start` bookmark with 3000 characters each, and a `Key Terms` heading block of 2000 characters. It also sets `textbook.cache_dir` to `tmp_path`.

```python
def test_plan_command_prints_totals_and_tree(runner, fake_book):
    result = runner.invoke(app, ["textbook", "plan", "book.pdf"])
    assert result.exit_code == 0
    assert "textbook plan:" in result.output and "Preface" in result.output

def test_plan_command_json_and_write(runner, fake_book):
    result = runner.invoke(app, ["textbook", "plan", "book.pdf", "--json", "--write", "--budget-tokens", "10"])
    body = json.loads(result.output)
    assert body["schema"] == "textbook-plan/1" and body["totals"]["est_tokens"]["deep"] == 0
    assert (fake_book.cache_dir / "plans" / f"{fake_book.sha256}.json").exists()

def test_plan_command_rejects_a_missing_file(runner):
    assert runner.invoke(app, ["textbook", "plan", "nope.pdf"]).exit_code != 0
```

- [ ] **Step 2: Run and confirm failure**
- [ ] **Step 3: Implement the command and the docs**
- [ ] **Step 4: Run `uv run pytest tests/test_textbook_plan_cli.py tests/test_textbook_scan_cli.py -q` and `vale --minAlertLevel=error README.md docs/*.md`. Confirm PASS.**
- [ ] **Step 5: Commit** `feat(textbook): add the textbook plan command`

---

## Lane B

Start from Lane A's tip.

### Task 6: Planned chunks in the strategy

**Files:**
- Create: `src/corpus_kb/ingestion/strategies/textbook_planned.py`
- Modify: `src/corpus_kb/ingestion/strategies/textbook.py` (net zero lines), `textbook_assemble.py`, `textbook_pack.py`, `src/corpus_kb/ingestion/base.py`, `src/corpus_kb/tools/pipeline/document.py`, `src/corpus_kb/tools/pipeline/plan.py`
- Test: `tests/test_textbook_planned.py`

**Interfaces:**
- Consumes: Task 1 to 4. `SectionBlock`, `plan_chunks`, `make_chunk`, `flatten_windows`, `summarize`.
- Produces: `ChunkPlan.textbook_plan: TextbookPlan | None = None`. `IngestDocument.textbook_plan: TextbookPlan | None = None`, copied from the plan in `plan.py`. `SectionBlock` gains `path: tuple[str, ...] = ()`, `role: str | None = None`, and `policy: str | None = None`. Blocks merge only when title and path are equal. `make_chunk` gains keyword arguments `path: list[str] | None = None` and `extra: dict[str, object] | None = None`. `heading_path` is `path` when given. `extra` updates the metadata.
- Produces: `page_item_texts(items) -> list[str]` (page 1 is index 0), and `build_planned_chunks(items, bookmarks, title, digest, settings, warnings) -> tuple[str, list[PlannedChunk], TextbookPlan]` in `textbook_planned.py`.

Rules:
- In `textbook.py`, when `settings.plan_enabled` is true, `build_chunks` calls `build_planned_chunks`. Otherwise it runs the current code unchanged. `textbook.py` must end at or below its current line count.
- `build_planned_chunks` builds the tree, labels roles, loads overrides, and calls `make_plan`. It runs `attribute_pages` on the plan's nodes and drops pieces whose node policy is `skip`.
- Each kept piece becomes a `SectionBlock` with its node title, path, role, and policy. Consecutive pieces of one node merge.
- Chunk metadata gains `toc_path`, `section_role`, and `insight_policy` only with the flag on. `metadata["section"]` stays the short title.
- The returned `ChunkPlan.textbook_summary` gains a `"plan"` key from `summary_dict`. Flag off, the key is absent.
- `validate_plan(plan) == []` for every planned plan.

- [ ] **Step 1: Write the failing tests** in `tests/test_textbook_planned.py`. The `build` helper runs `TextbookStrategy().build_chunks` on a fake reader. Reuse the fake-reader seams from `tests/test_textbook_strategy.py`. Fixture `textbook_pdf` has a Preface bookmark, `Chapter 1. Intro`, `1.1 Themes`, and an `Index` bookmark over two pages that hold the text `index only text`, plus a `Summary` heading line inside `1.1 Themes` with 3000 characters after it. Fixture `textbook_pdf_without_bookmarks` is the same book with no outline. Both accept `plan_enabled` and `cache_dir`.

```python
def test_flag_off_plan_is_none_and_metadata_is_unchanged(textbook_pdf):
    plan = build(textbook_pdf, plan_enabled=False)
    assert plan.textbook_plan is None and "plan" not in plan.textbook_summary
    assert {k for c in plan.chunks for k in c.metadata} == {"strategy", "section", "page_start", "page_end"}

def test_flag_on_chunks_carry_path_role_and_policy(textbook_pdf):
    plan = build(textbook_pdf, plan_enabled=True)
    chunk = next(c for c in plan.chunks if c.metadata["section_role"] == "summary")
    assert chunk.heading_path == chunk.metadata["toc_path"] == ["Chapter 1. Intro", "1.1 Themes", "Summary"]
    assert chunk.metadata["insight_policy"] == "deep" and validate_plan(plan) == []

def test_flag_on_skipped_block_leaves_no_text(textbook_pdf):
    plan = build(textbook_pdf, plan_enabled=True)
    assert "index only text" not in plan.document_text
    assert all("index only text" not in c.text for c in plan.chunks)
    assert plan.textbook_summary["plan"]["pages"]["skip"] == 2

def test_flag_on_no_outline_matches_flag_off_chunks(textbook_pdf_without_bookmarks):
    book = textbook_pdf_without_bookmarks
    off, on = build(book, plan_enabled=False), build(book, plan_enabled=True)
    assert [c.text for c in off.chunks] == [c.text for c in on.chunks]

def test_flag_on_applies_saved_overrides(textbook_pdf, tmp_path):
    first = build(textbook_pdf, plan_enabled=True, cache_dir=tmp_path).textbook_plan
    nodes = [replace(n, policy="skip", override="skip") if n.path_key == "Chapter 1. Intro" else n
             for n in first.nodes]
    save_plan(replace(first, nodes=nodes), tmp_path)
    again = build(textbook_pdf, plan_enabled=True, cache_dir=tmp_path)
    assert all(c.metadata["toc_path"] != ["Chapter 1. Intro"] for c in again.chunks)
    assert again.textbook_plan.nodes[0].override == "skip"
```

- [ ] **Step 2: Run and confirm failure**
- [ ] **Step 3: Implement.** Keep the flag-off path byte-identical. Run `tests/test_textbook_strategy.py` and `tests/test_textbook_assembly.py` unchanged.
- [ ] **Step 4: Run the textbook test files and `poe size-ratchet`. Confirm PASS.**
- [ ] **Step 5: Commit** `feat(textbook): build chunks from the textbook plan`

### Task 7: Pipeline policy for shallow chunks

**Files:**
- Modify: `src/corpus_kb/tools/pipeline/prepare.py`, `src/corpus_kb/tools/pipeline/extract.py`
- Test: `tests/test_pipeline_textbook_policy.py`

**Interfaces:**
- Produces: the module constant `SHALLOW_POLICY = "shallow"` in `tools/pipeline/prepare.py`, and `is_deep(chunk) -> bool` there (true unless `chunk.metadata.get("insight_policy") == SHALLOW_POLICY`). `extract.py` imports both.

Rules:
- `prepare.py` passes only deep chunk texts to `generate_blurbs` and sets `context_blurb` on those chunks. With no shallow chunk, the call is identical to today.
- `extract.py` runs the cache lookup and the model extraction on deep chunks only. When it skipped one or more, it adds the note `"insight_policy: <n> shallow chunks skipped model extraction"`. With no shallow chunk, the call and the notes are identical to today.

- [ ] **Step 1: Write the failing tests.** Helpers in the test module: `chunk(text, metadata)` builds a `Chunk`. `doc(chunks)` builds an `IngestDocument`. `FakeIC` stands in for `_ic()` and routes `generate_blurbs` through its `gen` function. `run_extract(chunks)` runs `_stage_extract_entities` with a patched `extract_with_fallback` that records `extractor_saw` and returns fixed entities.

```python
def test_shallow_chunks_get_no_blurb(monkeypatch):
    deep, shallow = chunk("d", {"insight_policy": "deep"}), chunk("s", {"insight_policy": "shallow"})
    seen = []
    monkeypatch.setattr(prepare, "_ic", lambda: FakeIC(enabled=True, gen=lambda doc, texts: seen.append(texts) or ["blurb"] * len(texts)))
    _prepare_chunks_for_store(doc([deep, shallow]), {}, "d1", [])
    assert seen == [["d"]] and (deep.context_blurb, shallow.context_blurb) == ("blurb", None)

def test_shallow_chunks_skip_model_extraction():
    stats = run_extract([deep, shallow, shallow2])
    assert "insight_policy: 2 shallow chunks skipped model extraction" in stats.notes
    assert extractor_saw == [deep]

def test_all_deep_matches_today():
    assert run_extract([a, b]).notes == baseline_notes
```

- [ ] **Step 2: Run and confirm failure**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run `tests/test_pipeline_textbook_policy.py`, `tests/test_pipeline_truth.py`, and `tests/test_contextual*.py`. Confirm PASS.**
- [ ] **Step 5: Commit** `feat(textbook): skip model work on shallow textbook chunks`

### Task 8: Structural graph (glossary, mentions, section links)

**Files:**
- Create: `src/corpus_kb/ingestion/strategies/textbook_gazetteer.py`, `src/corpus_kb/ingestion/strategies/textbook_graph.py`, `src/corpus_kb/tools/pipeline/textbook_structure.py`
- Modify: `src/corpus_kb/tools/pipeline/produce.py`
- Test: `tests/test_textbook_gazetteer.py`, `tests/test_textbook_graph.py`, `tests/test_pipeline_textbook_structure.py`

**Interfaces:**
- Consumes: `Entity`, `Relation` from `corpus_kb.utils.models`. `TextbookPlan` (Task 3). `graph_policy_mode`, `graph_eligible_relations` as used in `extract.py`.
- Produces, in `textbook_gazetteer.py`: `MAX_TERMS = 2000`, `harvest_terms(texts: list[str]) -> list[str]`, `term_matcher(terms: list[str]) -> re.Pattern[str]`, `find_terms(pattern, text) -> list[str]`.
- Produces, in `textbook_graph.py`: `EXTRACTOR_ID = "textbook_plan"`, `MIN_SHARED_CONCEPTS = 2`, `MAX_DEPENDS_ON_PER_SECTION = 5`, `ChunkRef(chunk_id: str, node: int, text: str)`, `StructuralGraph(entities: list[Entity], relations: list[Relation], concepts: int, depends_on: int, linked_sections: int)`, `section_name(title, path) -> str`, `build_structural_graph(title, document_id, plan, chunks: list[ChunkRef], terms) -> StructuralGraph`.
- Produces, in `tools/pipeline/textbook_structure.py`: `async def _stage_textbook_structure(ingest_sink, doc, document_id, config, errors) -> str | None`.

Rules:
- `harvest_terms` takes a term from a short line (2 to 60 characters, at most 6 words, no end punctuation) that is followed by a longer line. It also takes a term from the inline pattern `^([A-Z][\w' -]{1,40}?) (is|are|refers to|refer to|means|is defined as)\b`. It drops a line that is a role heading or a stop word (`key terms`, `summary`, `chapter`, `section`, `figure`, `table`, `unit`, `part`, `example`, `note`, `review`). Terms are unique by casefold, sorted by casefold, and capped at `MAX_TERMS`.
- `term_matcher` builds one pattern with `(?<!\w)(?:…)(?!\w)`, longest term first, with `re.IGNORECASE`. `find_terms` returns each canonical term present, in first-match order.
- A `Section` entity exists for each non-skip node with at least one chunk. Its name is `section_name(title, path)`: `"<document title> / <path joined with ' / '>"`. Its metadata holds `toc_path`, `role`, `start_page`, and `end_page`.
- A `Concept` entity exists for each term found in at least one chunk. `entity_type` values match the ontology spelling: `Section` and `Concept`.
- One `MENTIONS` relation per section and term, anchored at the first chunk in that section with the term. `weight=1.0`, `confidence=1.0`, `extractor_id=EXTRACTOR_ID`. Metadata holds `source="textbook_plan"` and `chunks_with_term`.
- `DEPENDS_ON` runs from a later `deep` section to an earlier one when two or more of its terms first appear in that earlier section. The first appearance is the lowest node index among `deep` nodes with the term. Rank by shared count descending, then by node index ascending. Keep at most `MAX_DEPENDS_ON_PER_SECTION` per section. `weight` is shared count over the section's term count. Metadata holds `shared_concepts` (the count), `concept_names` (at most 10, sorted), and `signal="first_mention_order"`.
- The stage harvests terms from the text of `key_terms` nodes, joins chunk texts by `toc_path` path key. With no plan, no `key_terms` node, or no terms, it returns `None`. Otherwise it calls `ingest_sink.store_entities`, re-points relation ids through the returned map, applies the graph policy as `extract.py` does, calls `ingest_sink.store_relations`, and returns the note `"textbook_plan: <c> concepts, <m> mentions, <d> builds-on links"`. Any exception appends `"TextbookPlanError: <exc>"` to `errors` and returns `None`.
- `produce.py` calls the stage after extraction when `doc.textbook_plan` is not None. A note goes through `_stat_with_note`.

- [ ] **Step 1: Write the failing tests.** Helper `count_depends_on` builds a graph with one later `deep` section that shares the given number of terms with the given number of earlier sections. Helper `boom_sink()` is an `IngestSink` whose `store_entities` raises.

```python
def test_harvest_terms_line_then_definition_and_inline():
    text = "osmosis\nthe transport of water through a membrane\nActive Transport\nthe movement of molecules\nHomeostasis is the balance of conditions."
    assert harvest_terms([text]) == ["active transport", "homeostasis", "osmosis"]

def test_find_terms_longest_first_and_case_insensitive():
    pattern = term_matcher(["transport", "active transport"])
    assert find_terms(pattern, "Active transport differs from passive transport.") == ["active transport", "transport"]

def test_graph_links_sections_through_shared_terms():
    graph = build_structural_graph("Book", "d1", plan, [ChunkRef("c1", 1, "Osmosis is diffusion of water. Homeostasis is balance."),
                                                       ChunkRef("c2", 2, "Osmosis and homeostasis keep cells stable.")], ["homeostasis", "osmosis"])
    assert (graph.concepts, graph.linked_sections) == (2, 2)
    mentions = [r for r in graph.relations if r.relation_type == "MENTIONS"]
    assert len(mentions) == 4 and {r.chunk_id for r in mentions} == {"c1", "c2"}
    assert [(r.relation_type, r.metadata["shared_concepts"]) for r in graph.relations if r.relation_type == "DEPENDS_ON"] == [("DEPENDS_ON", 2)]

def test_depends_on_needs_two_shared_terms_and_stays_capped():
    assert count_depends_on(shared=1) == 0 and count_depends_on(earlier_sections=9) == 5

def test_stage_failure_is_isolated():
    errors = []
    assert _stage_textbook_structure(boom_sink(), doc_with_plan, "d1", {}, errors) is None
    assert errors[0].startswith("TextbookPlanError:")
```

- [ ] **Step 2: Run and confirm failure**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run the three test files, `poe lint-imports`, and `poe size-ratchet`. Confirm PASS.**
- [ ] **Step 5: Commit** `feat(textbook): link textbook sections through key terms`

### Task 9: Ingest-time documentation

**Files:**
- Modify: `docs/INGESTION.md` (textbook strategy section, after the "Plan a book" subsection from Task 5)

- [ ] **Step 1: Write the subsections.** "Roles and policies" (the two tables from the spec), "What the flag changes" (chunk metadata table), "Connected insights" (mentions and builds-on links, with `extractor_id` `textbook_plan`), and "Limits" (the four risks from the spec).
- [ ] **Step 2: Run `vale --minAlertLevel=error README.md docs/*.md` and `uv run pytest -m ste -q`. Confirm PASS.**
- [ ] **Step 3: Commit** `docs(textbook): explain textbook plans and connected insights`

---

## Lane C

Start from Lane A's tip. Do not open `textbook_roles.py` or `textbook_plan.py` while labeling. The label set must come from the codebook alone.

### Task 10: Hand labels for the golden books

**Files:**
- Create: `src/corpus_kb/eval/textbook_plan_golden_dump.py`, `src/corpus_kb/eval/textbook_plan_golden.json`
- Test: `tests/eval/test_textbook_plan_golden.py`

**Interfaces:**
- Consumes: `build_toc_tree`, `CANDIDATE_HEADINGS`, `path_key` (Lane A). `DEFAULT_DIR` and `ENV_DIR_VAR` from `eval/golden_fetch.py`.
- Produces: `dump_rows(golden_dir) -> list[tuple[str, str]]` and `load_gold() -> dict` in `textbook_plan_golden_dump.py`. `python -m corpus_kb.eval.textbook_plan_golden_dump` calls `dump_rows` on the default directory and prints one `<sha256>\t<path>` row per block, for every book in `textbook_golden.json`. It prints no role.

Procedure:
1. Run the dump. It prints paths such as `Chapter 3. Cell Structure and Function / 3.2 Cell Structure / Key Terms`.
2. Label every path with the codebook below. A child with an uninformative title (`Chapter 10`, `1.5 Data Collection Experiment`) takes its parent's role when the parent is `front_matter`, `exercises`, `index`, `key_terms`, or `appendix`.
3. Write `textbook_plan_golden.json`: `{"schema": "textbook-plan-gold/1", "labeler": "lane-c-blind", "codebook": "<codebook text>", "books": {"<filename>": {"sha256": "...", "labels": {"<path>": "<role>"}}}}`.

Codebook:
- `concept`: teaching content. Numbered chapters and sections, introductions, learning objectives.
- `summary`: a recap of a chapter or section ("Chapter Review" is a summary).
- `key_terms`: terms with definitions (Key Terms, Glossary).
- `exercises`: questions, problems, practice, homework, solutions, answers, answer keys, review questions. A lone "Review" is exercises.
- `references`: bibliographies, citations, footnotes, further reading.
- `index`: the back-of-book index.
- `front_matter`: preface, about the publisher or authors, acknowledgments, dedication.
- `appendix`: lettered appendices, data sets, formula sheets, tables.

- [ ] **Step 1: Write the failing test**

```python
def test_golden_labels_cover_every_dumped_path(golden_dir):
    dumped = dump_rows(golden_dir)
    gold = load_gold()
    assert set(gold["books"]) == {book for book, _ in dumped}
    for book, path in dumped:
        assert path in gold["books"][book]["labels"], (book, path)
        assert gold["books"][book]["labels"][path] in ROLES
    assert sum(len(b["labels"]) for b in gold["books"].values()) >= 300
```

The test skips when the golden directory is absent.
- [ ] **Step 2: Label and write the gold file**
- [ ] **Step 3: Run the test and confirm PASS**
- [ ] **Step 4: Commit** `test(textbook): add hand labels for textbook block roles`

### Task 11: Role evaluation

**Files:**
- Create: `src/corpus_kb/eval/textbook_plan_eval.py`
- Test: `tests/eval/test_textbook_plan_eval.py`

**Interfaces:**
- Consumes: Task 1 to 3 public functions. `ROLES`, `ROLE_INDEX`.
- Produces: `ROLE_GATE_MACRO_F1 = 0.90`, `evaluate_roles(plan: TextbookPlan, labels: dict[str, str]) -> dict[str, object]`, `policy_savings(plans: dict[str, TextbookPlan], tables: dict[str, dict[str, str]]) -> dict[str, object]`, and a `main(argv) -> int` under `python -m corpus_kb.eval.textbook_plan_eval --golden-dir <dir>`.

`evaluate_roles` returns `{"per_role": {role: {"tp", "fp", "fn", "precision", "recall", "f1"}}, "macro_f1", "labeled", "review", "concept_to_skip", "gate_pass"}`. `concept_to_skip` counts gold `concept` blocks whose plan policy is `skip`. `gate_pass` is `macro_f1 >= ROLE_GATE_MACRO_F1 and concept_to_skip == 0`. This is a census of every block, so no confidence interval applies. `policy_savings` returns pages and estimated tokens by policy for each table.

- [ ] **Step 1: Write the failing tests** with a synthetic plan of six nodes. Helpers `six_node_plan()` predicts three `exercises` nodes and three `concept` nodes. `six_node_gold()` marks one predicted `exercises` node as `concept`. Every predicted policy is `deep`, so `concept_to_skip` is zero.

```python
def test_evaluate_roles_counts_and_gate():
    out = evaluate_roles(six_node_plan(), six_node_gold())
    assert out["per_role"]["exercises"] == {"tp": 2, "fp": 1, "fn": 0, "precision": 2 / 3, "recall": 1.0, "f1": 0.8}
    assert out["gate_pass"] is (out["macro_f1"] >= 0.9 and out["concept_to_skip"] == 0)
```

- [ ] **Step 2: Run and confirm failure**
- [ ] **Step 3: Implement and run on the three golden books.** Print one table per book and one pooled table. Write the numbers into `docs/research/2026-12-25-textbook-weak-supervision-eval.md` under "Role labels".
- [ ] **Step 4: Run the test and confirm PASS. If the gate fails, record the misses by title in the report and stop. Do not edit labels or lexicons.**
- [ ] **Step 5: Commit** `feat(eval): score textbook plan roles against hand labels`

### Task 12: Insight metrics

**Files:**
- Create: `src/corpus_kb/eval/textbook_insight_eval.py`
- Test: `tests/eval/test_textbook_insight_eval.py`

**Interfaces:**
- Produces: `PROBE_MIN_CHARS = 1500`, `PROBE_KS = (5, 10)`, `BOILERPLATE_MIN_CHUNKS = 5`, `BOILERPLATE_MIN_SHARE = 0.03`, `ChunkRow(chunk_id, text, page_start, page_end, path_key)`, `RelationRow(source_id, target_id, relation_type, chunk_id)`, `InsightRows(chunks, relations)`, `ProbeHit(chunk_id, page_start, page_end, path_key)`, `strip_numbering` reuse from Task 1, `probe_query(node: PlanNode) -> str | None`, `evaluate_insight(rows: InsightRows, plan: TextbookPlan | None, probe: Callable[[str, int], Awaitable[list[ProbeHit]]]) -> dict[str, float | int]`, `async load_insight_rows(gateway, tenant_id, document_id) -> InsightRows`.

Metric keys, in this order: `chunks`, `chunk_chars`, `deep_chunks`, `shallow_chunks`, `concepts`, `concept_mentions`, `depends_on_edges`, `sections`, `linked_section_share`, `largest_component_share`, `builds_on_order_violations`, `boilerplate_char_share`, `probe_count`, `probe_hit_at_5`, `probe_hit_at_10`, `related_sections_median`, `related_sections_p25`.

Rules:
- `probe_query` strips numbering from the node title and returns `None` for fewer than two words.
- A probe hits when a returned chunk's page range meets the node's `[start_page, end_page]`.
- Two sections connect when they share a concept or hold a `DEPENDS_ON` edge in either direction. `largest_component_share` is the share of all sections in the largest connected set (bounded to [0, 1] by construction).
- A violation is a `DEPENDS_ON` edge whose target start page is not before its source start page.
- A boilerplate line appears in `BOILERPLATE_MIN_CHUNKS` or more chunks and in `BOILERPLATE_MIN_SHARE` or more of the chunks. Lines are normalized and at least 12 characters.
- `related_sections_*` are the median and the 25th percentile of other `deep` sections connected to the first hit's section.
- `load_insight_rows` runs two SELECT statements through the gateway and must work on DuckDB and Postgres.
- With `plan is None`, the structural metrics are zero and `probe_count` equals zero.

- [ ] **Step 1: Write the failing tests** with synthetic rows and a fake probe. Helpers: `plan_node(title, start, end, chars)` builds one `PlanNode`. `rows_one_node(node)` gives one chunk on page 21. `node_plan(node)` wraps one node in a `TextbookPlan`. `rows_with_sections(sections, shared, depends)` gives one chunk and one `Section` entity per section, `MENTIONS` rows for each shared pair, and the given `DEPENDS_ON` rows. `three_node_plan()` and `no_probe` match.

```python
def test_probe_hits_by_page_overlap():
    node = plan_node("3.2 Phases of Matter", start=20, end=24, chars=3000)
    assert probe_query(node) == "Phases of Matter"
    hits = [ProbeHit("x", 40, 41, None), ProbeHit("y", 24, 25, None)]
    out = asyncio.run(evaluate_insight(rows_one_node(node), node_plan(node), lambda q, k: asyncio.sleep(0, result=hits)))
    assert (out["probe_count"], out["probe_hit_at_5"]) == (1, 1.0)

def test_components_and_order_violations():
    rows = rows_with_sections([("A", 1), ("B", 2), ("C", 3)], shared={("A", "B")}, depends=[("C", "A", source_page=3, target_page=5)])
    out = asyncio.run(evaluate_insight(rows, three_node_plan(), no_probe))
    assert (out["largest_component_share"], out["builds_on_order_violations"]) == (2 / 3, 1)
```

- [ ] **Step 2: Run and confirm failure**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run the test and confirm PASS**
- [ ] **Step 5: Commit** `feat(eval): measure textbook insight density and connectivity`

### Task 13: End-to-end evidence (after Lanes B and C merge)

**Files:**
- Create: `src/corpus_kb/eval/textbook_insight_e2e.py`
- Modify: `docs/research/2026-12-25-textbook-weak-supervision-eval.md`

**Interfaces:**
- Produces: `python -m corpus_kb.eval.textbook_insight_e2e --pdf <path> --work-dir <dir>` with options `--parser pypdf`, `--ollama-host`, and `--json`. Exit 0 when every gate passes, else 1.

Procedure, for each arm (`off`, `on`):
1. Create a throwaway DuckDB file `<work-dir>/<arm>.duckdb` and apply migrations with `corpus_kb._setup.migrate.run_migrations`.
2. Ingest the PDF through the same entry the file ingest CLI uses, with `database.backend: duckdb`, `textbook.parser: pypdf`, `extraction.backend: regex`, and `textbook.plan_enabled` set for the arm.
3. Record the envelope `token_usage` and the ingest status.
4. Load rows with `load_insight_rows` and run `evaluate_insight`. The probe calls the product's own search (`corpus_kb.tools.search_tools.search`).

Use Concepts of Biology (`ConceptsOfBiology-LR.pdf`, 638 pages). If the Ollama tags endpoint is down, start `ollama serve` in the background. Do not stop a server that was already running. Record the embedding mode in the report.

Gates, all on the `on` arm against `off`:

| Gate | Pass condition |
|------|----------------|
| Retrieval | `probe_hit_at_5(on) >= probe_hit_at_5(off) - 0.02` |
| Linked sections | `linked_section_share(on) >= 0.80` |
| Largest component | `largest_component_share(on) >= 0.80` |
| Order | `builds_on_order_violations(on) == 0` |
| Embed tokens | `prompt_tokens(on) <= prompt_tokens(off)` when the provider reports them |

- [ ] **Step 1: Implement the script with a unit test for the gate function** (`tests/eval/test_textbook_insight_e2e.py`: `gate_verdict(off_metrics, on_metrics, off_tokens, on_tokens)` returns one row per gate with pass or fail).
- [ ] **Step 2: Run the script on Concepts of Biology.**
- [ ] **Step 3: Write the report.** One table for role labels (Task 11), one for the two arms, the gate verdicts, the embedding mode, and the limits. A failed gate stays in the report with its number.
- [ ] **Step 4: Commit** `docs(eval): record textbook weak-supervision evidence`

---

## Orchestrator close-out

1. Merge Lane B, then Lane C, into `feature/textbook-weak-supervision`.
2. Run `poe verify`, `poe gen`, `poe validate-configs`, `poe config-backend-parity`, and `vale --minAlertLevel=error README.md docs/*.md`.
3. Run Task 13 on the merged branch.
4. Open one pull request into `develop`. Poll CI every 20 minutes. Fix and push until green. Squash-merge. Delete the lane branches.
