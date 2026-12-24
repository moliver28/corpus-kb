"""Offline pins for scripts/nli_hypothesis_only_probe.py (issue #637).

The probe's live half needs Ollama; these tests cover the frozen pair
set and the scoring rules that decide the Gate 3 verdict.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "nli_hypothesis_only_probe.py"


def _load_script() -> ModuleType:
    """Load the probe by path (scripts/ is not a package)."""
    spec = importlib.util.spec_from_file_location("nli_hypothesis_only_probe_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = _load_script()


def test_pairs_file_is_the_frozen_twenty() -> None:
    loaded = probe.load_probe(probe.DEFAULT_PAIRS)
    pairs = loaded["pairs"]
    assert len(pairs) == 20
    assert len({pair["id"] for pair in pairs}) == 20
    assert loaded["threshold_entail_rate"] == 0.1
    for pair in pairs:
        assert pair["premise"] and pair["hypothesis"] and pair["why_neutral"], pair["id"]
        assert pair["cue"], pair["id"]


def test_entail_rate_counts_only_entail() -> None:
    labels = ["ENTAIL", "NEUTRAL", "CONTRADICT", probe.UNAVAILABLE]
    assert probe.entail_rate(labels) == 0.25
    assert probe.entail_rate(["NEUTRAL"] * 20) == 0.0
    assert probe.entail_rate([]) == 0.0


def test_threshold_is_strictly_greater_than_ten_percent() -> None:
    # 2/20 is exactly 10 percent and passes; 3/20 is 15 percent and fails.
    assert probe.is_bias_suspect(0.10, 0.1) is False
    assert probe.is_bias_suspect(0.15, 0.1) is True
    assert probe.is_bias_suspect(0.0, 0.1) is False


def _run(model: str = "qwen3:4b", verdict: str = "NEUTRAL") -> dict[str, object]:
    return {
        "model": model,
        "base_url": "http://localhost:11434",
        "recorded_at": "2026-12-22T12:00:00-08:00",
        "pairs_file": "docs/research/nli-hypothesis-only-pairs.json",
        "prompts_sha256": "0" * 64,
        "verdicts": [
            {
                "id": "H01",
                "cue": "world_truth",
                "hypothesis": "Cats are mammals.",
                "verdict": verdict,
            }
        ],
        "entail_count": 1 if verdict == "ENTAIL" else 0,
        "pair_count": 1,
        "entail_rate": 1.0 if verdict == "ENTAIL" else 0.0,
        "bias_suspect": verdict == "ENTAIL",
        "errors": [],
    }


def test_append_run_keeps_history(tmp_path: Path) -> None:
    results_path = tmp_path / "results.json"
    probe.append_run(results_path, _run("qwen3:4b"), 0.1)
    probe.append_run(results_path, _run("qwen3:8b", "ENTAIL"), 0.1)
    saved = json.loads(results_path.read_text(encoding="utf-8"))
    assert [run["model"] for run in saved["runs"]] == ["qwen3:4b", "qwen3:8b"]
    assert saved["threshold_entail_rate"] == 0.1


def test_render_table_carries_the_verdicts() -> None:
    table = probe.render_table(_run(verdict="ENTAIL"))
    assert "| H01 | world_truth | Cats are mammals. | ENTAIL |" in table
    assert "1/1 ENTAIL = 100%" in table
