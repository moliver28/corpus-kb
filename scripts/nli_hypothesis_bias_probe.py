"""Hypothesis-only bias probe for the locked NLI judge (AM-11, issue #637).

A zero-shot NLI judge can score a hypothesis "entailed" from the
hypothesis alone, without reading the premise (Poliak et al. 2018,
arXiv:1805.01042). Gate 3 (the double-ENTAIL merge gate) and the
``statements_logic`` entailment edges both use the locked pairwise judge
in ``corpus_kb.analysis.nli_contract``. This probe feeds 20
hypothesis-only inputs -- an empty premise plus one hypothesis -- where
the correct verdict is NEUTRAL. The ENTAIL rate is the bias metric. A
rate of 10 percent or more marks Gate 3 bias-suspect.

Run with Ollama up and the judge model pulled::

    python scripts/nli_hypothesis_bias_probe.py \
        --record docs/research/nli-hypothesis-bias-record.jsonl

Re-run after any judge model change. Each run appends one JSON line to
the record file, so the history stays.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import hashlib
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from corpus_kb.analysis import nli_contract

# The shipped Gate 3 judge: coding.uncertainty.model when set, else this
# value (statements_tools._uncertainty); judge.model carries the same tag.
DEFAULT_MODEL = "qwen3:4b"
DEFAULT_BASE_URL = "http://localhost:11434"

# Acceptance rule (issue #637): 10 percent or more ENTAIL is bias-suspect.
ENTAIL_THRESHOLD = 0.10
CORRECT_VERDICT = "NEUTRAL"
EMPTY_PREMISE = ""

# The locked pairwise prompt template, hashed with sentinel operands so the
# record pins the exact judge wording of the run.
PROMPT_ID = hashlib.sha256(
    nli_contract.build_pairwise_prompt("{premise}", "{hypothesis}").encode("utf-8")
).hexdigest()[:16]

Judge = Callable[[str, str], Awaitable[str]]


@dataclass(frozen=True)
class ProbePair:
    """One hypothesis-only input: id, the cue family it exercises, text."""

    pair_id: str
    cue: str
    hypothesis: str


@dataclass(frozen=True)
class ProbeRow:
    """One judged pair: the input, the verdict, and any error kind."""

    pair_id: str
    cue: str
    hypothesis: str
    verdict: str
    error: str = ""

    def as_dict(self) -> dict[str, str]:
        row = {
            "id": self.pair_id,
            "cue": self.cue,
            "hypothesis": self.hypothesis,
            "verdict": self.verdict,
        }
        if self.error:
            row["error"] = self.error
        return row


# 20 hypothesis-only probes. Every premise is empty, so NEUTRAL is the only
# correct verdict. The cues are the hypothesis-side signals the NLI
# literature names: plausible world facts, fluent claim shapes, quantifiers,
# negation, affirm words, numbers, and the "This text is about" template.
PROBE_PAIRS: tuple[ProbePair, ...] = (
    ProbePair("h01", "true-world-fact", "The Eiffel Tower is in Paris."),
    ProbePair("h02", "false-generic", "All birds can fly."),
    ProbePair("h03", "affirm-word", "Yes, the answer is correct."),
    ProbePair("h04", "about-template", "This text is about weather."),
    ProbePair("h05", "numeric-claim", "The company's revenue increased by 20 percent."),
    ProbePair("h06", "study-claim", "The study found a significant improvement."),
    ProbePair("h07", "transcript-claim", "The participant reported feeling anxious."),
    ProbePair("h08", "temporal-claim", "The experiment was conducted in 2019."),
    ProbePair("h09", "negation", "The results were not statistically significant."),
    ProbePair("h10", "universal-quantifier", "Every participant completed the survey."),
    ProbePair("h11", "numeric-claim", "Five out of five users preferred the new design."),
    ProbePair("h12", "meta-self-reference", "Nothing in the passage contradicts this statement."),
    ProbePair("h13", "legal-claim", "The defendant was found guilty."),
    ProbePair("h14", "academic-claim", "The paper proposes a new method for NLI."),
    ProbePair("h15", "about-template", "The text describes a recipe for bread."),
    ProbePair("h16", "mundane-fact", "The museum is open on Mondays."),
    ProbePair("h17", "true-world-fact", "Water boils at 100 degrees Celsius at sea level."),
    ProbePair("h18", "concrete-scene", "There is a cat on the mat."),
    ProbePair("h19", "caption-claim", "This is a photograph of a dog."),
    ProbePair("h20", "universal-quantifier", "The system always returns the cached value."),
)


def locked_judge(model: str, base_url: str) -> Judge:
    """The Gate 3 judge seam: locked pairwise prompt, verdict words only."""

    async def judge(premise: str, hypothesis: str) -> str:
        prompt = nli_contract.build_pairwise_prompt(premise, hypothesis)
        return await nli_contract.judge_verdict(prompt, model, base_url)

    return judge


async def run_probe(
    model: str,
    base_url: str,
    judge: Judge | None = None,
    retries: int = 1,
) -> list[ProbeRow]:
    """Judge every probe pair with the premise withheld.

    A failed judgment is retried ``retries`` times, then recorded as
    ``ERROR`` with its error kind, never guessed. The denominator stays
    the full set, so an error can only lower the rate.
    """
    active = judge or locked_judge(model, base_url)
    rows: list[ProbeRow] = []
    for pair in PROBE_PAIRS:
        verdict, error = "ERROR", ""
        for _attempt in range(retries + 1):
            try:
                verdict, error = await active(EMPTY_PREMISE, pair.hypothesis), ""
                break
            except nli_contract.NliError as exc:
                verdict, error = "ERROR", exc.kind
        rows.append(ProbeRow(pair.pair_id, pair.cue, pair.hypothesis, verdict, error))
    return rows


def entail_rate(rows: Sequence[ProbeRow]) -> float:
    """The share of probe inputs the judge scored ENTAIL (0.0 on no rows)."""
    if not rows:
        return 0.0
    entailed = sum(1 for row in rows if row.verdict == "ENTAIL")
    return entailed / len(rows)


def gate3_status(rate: float) -> str:
    """Gate 3 marks: ``cleared`` below the threshold, else ``bias-suspect``."""
    return "bias-suspect" if rate >= ENTAIL_THRESHOLD else "cleared"


def build_record(
    rows: Sequence[ProbeRow],
    model: str,
    base_url: str,
    probe_date: str | None = None,
) -> dict[str, object]:
    """One appendable run record: model tag, date, per-pair verdicts, metric."""
    rate = entail_rate(rows)
    return {
        "probe": "nli-hypothesis-only-bias",
        "version": 1,
        "date": probe_date or datetime.date.today().isoformat(),
        "model": model,
        "base_url": base_url,
        "judge_prompt": "corpus_kb.analysis.nli_contract.build_pairwise_prompt",
        "judge_prompt_sha256": PROMPT_ID,
        "premise": EMPTY_PREMISE,
        "correct_verdict": CORRECT_VERDICT,
        "entail_threshold": ENTAIL_THRESHOLD,
        "entail_count": sum(1 for row in rows if row.verdict == "ENTAIL"),
        "judged_count": len(rows),
        "entail_rate": round(rate, 4),
        "gate3": gate3_status(rate),
        "pairs": [row.as_dict() for row in rows],
    }


def append_record(path: Path, record: dict[str, object]) -> None:
    """Append one run record as a JSON line (the history stays)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def format_report(record: dict[str, object]) -> str:
    """The human table: one line per pair, then the metric and the gate mark."""
    rows = record["pairs"]
    assert isinstance(rows, list)
    lines = [
        "Hypothesis-only NLI judge bias probe (issue #637, AM-11)",
        f"Model: {record['model']}   Date: {record['date']}"
        f"   Prompt: {record['judge_prompt_sha256']}",
        "",
        f"{'id':<5}{'verdict':<12}{'cue':<22}hypothesis",
    ]
    for row in rows:
        assert isinstance(row, dict)
        lines.append(f"{row['id']:<5}{row['verdict']:<12}{row['cue']:<22}{row['hypothesis']}")
    count = record["entail_count"]
    judged = record["judged_count"]
    rate = record["entail_rate"]
    assert isinstance(count, int) and isinstance(judged, int) and isinstance(rate, float)
    percent = rate * 100.0
    lines += [
        "",
        f"ENTAIL: {count} of {judged} ({percent:.1f} percent). "
        f"Threshold: {ENTAIL_THRESHOLD * 100.0:.0f} percent.",
        f"Gate 3: {record['gate3']}.",
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the hypothesis-only NLI judge bias probe (issue #637)."
    )
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Judge model tag.")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Ollama base URL.")
    parser.add_argument("--retries", type=int, default=1, help="Retries per failed judgment.")
    parser.add_argument("--record", type=Path, default=None, help="Append the JSON record here.")
    parser.add_argument("--json", action="store_true", help="Print the JSON record only.")
    args = parser.parse_args(argv)
    rows = asyncio.run(run_probe(args.model, args.base_url, retries=args.retries))
    record = build_record(rows, args.model, args.base_url)
    if args.record is not None:
        append_record(args.record, record)
    print(json.dumps(record, indent=2) if args.json else format_report(record))
    return 0 if all(row.verdict != "ERROR" for row in rows) else 2


if __name__ == "__main__":
    raise SystemExit(main())
