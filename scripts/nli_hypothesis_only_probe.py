"""Hypothesis-only bias sanity probe for the locked NLI judge (issue #637).

The judge behind merge Gate 3 and the statements_logic entailment
edges reads a premise and a hypothesis. A judge that ignores the
premise and scores the hypothesis alone is biased (Poliak et al.
2018, arXiv:1805.01042). This probe feeds 20 pairs whose premise
carries no evidence for the hypothesis. Every correct verdict is
NEUTRAL, so any ENTAIL verdict is a hypothesis-only bias hit.

The ENTAIL rate is the bias metric. A rate above 10 percent marks
Gate 3 bias-suspect. The default model is the shipped judge default
(``qwen3:4b``, the ``coding.uncertainty.model`` fallback that Gate 3
reads). Re-run and append on every judge model change.

Usage from the repo root:

    uv run --no-sync python scripts/nli_hypothesis_only_probe.py
    uv run --no-sync python scripts/nli_hypothesis_only_probe.py --record

The first form prints the table. ``--record`` also appends the tagged
run to the results file, so history survives a model change.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import TypedDict, cast

from corpus_kb.analysis import nli_contract as contract

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PAIRS = ROOT / "docs" / "research" / "nli-hypothesis-only-pairs.json"
DEFAULT_RESULTS = ROOT / "docs" / "research" / "nli-hypothesis-only-probe-results.json"
DEFAULT_MODEL = "qwen3:4b"
DEFAULT_BASE_URL = "http://localhost:11434"
UNAVAILABLE = "UNAVAILABLE"


class Pair(TypedDict):
    id: str
    cue: str
    premise: str
    hypothesis: str
    why_neutral: str


class ProbeSet(TypedDict):
    version: int
    threshold_entail_rate: float
    pairs: list[Pair]


class Verdict(TypedDict):
    id: str
    cue: str
    hypothesis: str
    verdict: str


class Run(TypedDict):
    model: str
    base_url: str
    recorded_at: str
    pairs_file: str
    prompts_sha256: str
    verdicts: list[Verdict]
    entail_count: int
    pair_count: int
    entail_rate: float
    bias_suspect: bool | None
    errors: list[str]


class Results(TypedDict):
    probe: str
    version: int
    threshold_entail_rate: float
    runs: list[Run]


def load_probe(path: Path) -> ProbeSet:
    """Read and shape-check the frozen pair set."""
    data = cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
    pairs = cast(list[Pair], data["pairs"])
    if len(pairs) != 20:
        raise ValueError(f"the probe set must hold exactly 20 pairs, found {len(pairs)}.")
    ids = [pair["id"] for pair in pairs]
    if len(set(ids)) != len(ids):
        raise ValueError("the probe set repeats a pair id.")
    return {
        "version": int(cast(int, data["version"])),
        "threshold_entail_rate": float(cast(float, data["threshold_entail_rate"])),
        "pairs": pairs,
    }


def entail_rate(verdicts: list[str]) -> float:
    """ENTAIL count over every pair (an unavailable pair is not ENTAIL)."""
    if not verdicts:
        return 0.0
    return sum(1 for verdict in verdicts if verdict == "ENTAIL") / len(verdicts)


def is_bias_suspect(rate: float, threshold: float) -> bool:
    """The issue's rule is strictly greater than: exactly 10 percent passes."""
    return rate > threshold


def _prompts_sha256(pairs: list[Pair]) -> str:
    """One digest over the exact prompts judged, in pair order."""
    digest = hashlib.sha256()
    for pair in pairs:
        prompt = contract.build_pairwise_prompt(pair["premise"], pair["hypothesis"])
        digest.update(prompt.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


async def run_probe(probe: ProbeSet, model: str, base_url: str, pairs_file: Path) -> Run:
    """Judge every pair once; a transport failure is recorded, never hidden."""
    verdicts: list[Verdict] = []
    errors: list[str] = []
    for pair in probe["pairs"]:
        prompt = contract.build_pairwise_prompt(pair["premise"], pair["hypothesis"])
        try:
            verdict = await contract.judge_verdict(prompt, model, base_url)
        except contract.NliError as exc:
            verdict = UNAVAILABLE
            errors.append(f"{pair['id']}: {exc.kind}: {exc.detail}")
        verdicts.append(
            {
                "id": pair["id"],
                "cue": pair["cue"],
                "hypothesis": pair["hypothesis"],
                "verdict": verdict,
            }
        )
        print(f"{pair['id']} {verdict:10s} {pair['cue']:18s} {pair['hypothesis']}", file=sys.stderr)
    labels = [row["verdict"] for row in verdicts]
    rate = entail_rate(labels)
    return {
        "model": model,
        "base_url": base_url,
        "recorded_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "pairs_file": str(pairs_file.relative_to(ROOT)),
        "prompts_sha256": _prompts_sha256(probe["pairs"]),
        "verdicts": verdicts,
        "entail_count": sum(1 for label in labels if label == "ENTAIL"),
        "pair_count": len(labels),
        "entail_rate": rate,
        "bias_suspect": (None if errors else is_bias_suspect(rate, probe["threshold_entail_rate"])),
        "errors": errors,
    }


def render_table(run: Run) -> str:
    """The markdown table the journal entry carries."""
    lines = [
        f"Model `{run['model']}` at {run['recorded_at']} "
        f"({run['entail_count']}/{run['pair_count']} ENTAIL = "
        f"{run['entail_rate']:.0%}).",
        "",
        "| Pair | Cue | Hypothesis | Verdict |",
        "|------|-----|------------|---------|",
    ]
    for row in run["verdicts"]:
        lines.append(f"| {row['id']} | {row['cue']} | {row['hypothesis']} | {row['verdict']} |")
    return "\n".join(lines)


def append_run(results_path: Path, run: Run, threshold: float) -> Results:
    """Append one tagged run; older runs are never rewritten."""
    if results_path.exists():
        results = cast(Results, json.loads(results_path.read_text(encoding="utf-8")))
    else:
        results = {
            "probe": "nli-hypothesis-only",
            "version": 1,
            "threshold_entail_rate": threshold,
            "runs": [],
        }
    results["runs"].append(run)
    results_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS)
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--record", action="store_true", help="append the run to the results file")
    args = parser.parse_args(argv)

    probe = load_probe(args.pairs)
    run = asyncio.run(run_probe(probe, args.model, args.base_url, args.pairs))
    if args.record:
        append_run(args.results, run, probe["threshold_entail_rate"])
    print(render_table(run))
    if run["errors"]:
        print("\nIncomplete run: " + "; ".join(run["errors"]), file=sys.stderr)
        return 2
    if run["bias_suspect"]:
        print("\nGate 3 is bias-suspect: the ENTAIL rate is above 10 percent.", file=sys.stderr)
    else:
        print("\nGate 3 is cleared by this sanity set: the ENTAIL rate is at or below 10 percent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
