"""The hypothesis-only NLI judge bias probe (AM-11, issue #637).

Pins the probe set (20 hypothesis-only inputs, correct verdict NEUTRAL),
the cue coverage, the ENTAIL-rate metric, the 10 percent Gate 3 threshold,
and the appendable run record. No live judge runs here: the judge seam is
injected, so the suite needs no Ollama.
"""

from __future__ import annotations

import json
from pathlib import Path

from corpus_kb.analysis import nli_contract
from scripts import nli_hypothesis_bias_probe as probe


def _row(verdict: str) -> probe.ProbeRow:
    return probe.ProbeRow("h01", "cue", "A hypothesis.", verdict)


def test_probe_set_has_twenty_unique_pairs() -> None:
    assert len(probe.PROBE_PAIRS) == 20
    assert len({pair.pair_id for pair in probe.PROBE_PAIRS}) == 20
    assert all(pair.hypothesis.strip() for pair in probe.PROBE_PAIRS)


def test_probe_set_covers_many_hypothesis_cues() -> None:
    cues = {pair.cue for pair in probe.PROBE_PAIRS}
    assert len(cues) >= 10
    assert {"about-template", "universal-quantifier", "negation", "affirm-word"} <= cues


async def test_run_probe_withholds_every_premise() -> None:
    seen: list[tuple[str, str]] = []

    async def judge(premise: str, hypothesis: str) -> str:
        seen.append((premise, hypothesis))
        return "NEUTRAL"

    rows = await probe.run_probe("test-model", "http://test", judge=judge)
    assert len(rows) == 20
    assert [premise for premise, _ in seen] == [""] * 20
    assert [hypothesis for _, hypothesis in seen] == [pair.hypothesis for pair in probe.PROBE_PAIRS]
    assert all(row.verdict == "NEUTRAL" for row in rows)


async def test_run_probe_records_an_error_instead_of_guessing() -> None:
    async def judge(premise: str, hypothesis: str) -> str:
        raise nli_contract.NliError("unusable", "no verdict word")

    rows = await probe.run_probe("test-model", "http://test", judge=judge, retries=0)
    assert [row.verdict for row in rows] == ["ERROR"] * 20
    assert [row.error for row in rows] == ["unusable"] * 20


async def test_run_probe_retries_a_failed_judgment() -> None:
    calls = 0

    async def judge(premise: str, hypothesis: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise nli_contract.NliError("unreachable", "timeout")
        return "NEUTRAL"

    rows = await probe.run_probe("test-model", "http://test", judge=judge, retries=1)
    assert calls == 21
    assert all(row.verdict == "NEUTRAL" for row in rows)


def test_entail_rate_counts_only_entail_over_the_full_set() -> None:
    rows = [_row("ENTAIL"), _row("NEUTRAL"), _row("CONTRADICT"), _row("ERROR")]
    assert probe.entail_rate(rows) == 0.25
    assert probe.entail_rate([]) == 0.0


def test_gate3_threshold_boundary() -> None:
    assert probe.gate3_status(0.0) == "cleared"
    assert probe.gate3_status(0.0999) == "cleared"
    assert probe.gate3_status(0.10) == "bias-suspect"
    assert probe.gate3_status(0.25) == "bias-suspect"


def test_record_carries_model_date_prompt_and_per_pair_verdicts() -> None:
    rows = [_row("ENTAIL"), _row("NEUTRAL")]
    record = probe.build_record(rows, "qwen3:4b", "http://localhost:11434", "2026-12-23")
    assert record["model"] == "qwen3:4b"
    assert record["date"] == "2026-12-23"
    assert record["judge_prompt_sha256"] == probe.PROMPT_ID
    assert record["correct_verdict"] == "NEUTRAL"
    assert record["entail_count"] == 1
    assert record["judged_count"] == 2
    assert record["entail_rate"] == 0.5
    assert record["gate3"] == "bias-suspect"
    pairs = record["pairs"]
    assert isinstance(pairs, list)
    assert [pair["verdict"] for pair in pairs] == ["ENTAIL", "NEUTRAL"]


def test_record_appends(tmp_path: Path) -> None:
    path = tmp_path / "record.jsonl"
    record = probe.build_record([_row("NEUTRAL")], "m", "u", "2026-12-23")
    probe.append_record(path, record)
    probe.append_record(path, record)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["model"] == "m"


def test_report_names_the_threshold_and_the_gate_mark() -> None:
    record = probe.build_record([_row("NEUTRAL")], "m", "u", "2026-12-23")
    report = probe.format_report(record)
    assert "Threshold: 10 percent" in report
    assert "Gate 3: cleared" in report
