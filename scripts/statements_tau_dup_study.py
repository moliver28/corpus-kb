"""Statements tau_dup gold-pair study runner (issue #636 / AM-10).

Embeds every gold pair with the shipped embedder, records the cosine
per pair, and prints the threshold sweep. ``--write`` refreshes the
committed cosine artifact; the default mode reports drift and exits 1.

Run from the repo root with Ollama serving the shipped embedder:

    uv run --no-sync python scripts/statements_tau_dup_study.py --write
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from corpus_kb.config import load_config
from corpus_kb.rag.embedder import OllamaEmbedder
from corpus_kb.rag.embedder_math import l2_normalize
from corpus_kb.statements.tau_dup_study import (
    STATEMENTS_TAU_DUP_DEFAULT,
    LabeledPair,
    score_at,
    sweep,
    sweep_taus,
)
from corpus_kb.statements.templates import load_templates

ROOT = Path(__file__).resolve().parents[1]

PAIRS_PATH = ROOT / "tests" / "fixtures" / "statements" / "tau_dup_gold_pairs.jsonl"
RESULTS_PATH = ROOT / "tests" / "fixtures" / "statements" / "tau_dup_gold_cosines.json"
TEMPLATES_DIR = ROOT / "config" / "claim_templates"


def load_pairs() -> list[dict[str, object]]:
    """Read and check the labeled gold-pair fixture."""
    rows = [
        json.loads(line)
        for line in PAIRS_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    catalogue = load_templates(TEMPLATES_DIR)
    for row in rows:
        expected = str(row["template_id"])
        if catalogue.classify(str(row["text_a"])) != expected:
            raise SystemExit(f"{row['pair_id']}: text_a does not classify as {expected}")
        if catalogue.classify(str(row["text_b"])) != expected:
            raise SystemExit(f"{row['pair_id']}: text_b does not classify as {expected}")
    return rows


def embed_cosines(
    rows: list[dict[str, object]],
) -> tuple[dict[str, float], dict[str, object]]:
    """Cosine of every pair under the shipped embedder, plus metadata."""
    config = load_config()
    embedder = OllamaEmbedder(config)
    embedding = config.get("embedding", {})
    model = str(embedding.get("model", embedder.model))
    dimensions = int(embedding.get("dimensions", embedder.dimensions))
    texts = sorted({str(row[key]) for row in rows for key in ("text_a", "text_b")})
    raw_vectors = embedder.embed_batch(texts)
    vectors: dict[str, list[float]] = {}
    for text, raw in zip(texts, raw_vectors, strict=True):
        vector = l2_normalize(list(raw)[:dimensions])
        if not any(vector):
            raise SystemExit(
                "embedder returned a zero vector; start Ollama and pull the shipped model"
            )
        vectors[text] = vector
    cosines: dict[str, float] = {}
    for row in rows:
        left = vectors[str(row["text_a"])]
        right = vectors[str(row["text_b"])]
        cosine = sum(a * b for a, b in zip(left, right, strict=True))
        cosines[str(row["pair_id"])] = round(cosine, 6)
    metadata = {
        "model": model,
        "dimensions": dimensions,
        "provider": str(embedding.get("provider", "ollama")),
        "base_url": str(embedding.get("base_url", embedder.base_url)),
        "text_prefix": "none",
    }
    return cosines, metadata


def build_results(rows: list[dict[str, object]]) -> dict[str, object]:
    """The committed study artifact: cosines, sweep rows, chosen point."""
    cosines, metadata = embed_cosines(rows)
    labeled = [
        LabeledPair(str(row["pair_id"]), str(row["label"]), cosines[str(row["pair_id"])])
        for row in rows
    ]
    return {
        "fixture_sha256": hashlib.sha256(PAIRS_PATH.read_bytes()).hexdigest(),
        "embedder": metadata,
        "chosen_tau": STATEMENTS_TAU_DUP_DEFAULT,
        "sweep": [row.as_row() for row in sweep(labeled, sweep_taus())],
        "cosines": cosines,
    }


def render_table(rows: list[dict[str, object]]) -> str:
    """Markdown sweep table from the study artifact."""
    lines = [
        "| tau | TP | FP | FN | TN | Precision | Recall | F1 |",
        "|-----|----|----|----|----|-----------|--------|----|",
    ]
    for row in rows:
        lines.append(
            f"| {float(row['tau']):.2f} | {row['tp']} | {row['fp']} | {row['fn']} | "
            f"{row['tn']} | {float(row['precision']):.4f} | "
            f"{float(row['recall']):.4f} | {float(row['f1']):.4f} |"
        )
    return "\n".join(lines)


def main() -> int:
    """Run the study; ``--write`` updates the artifact, else check drift."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="rewrite the cosine artifact")
    args = parser.parse_args()
    rows = load_pairs()
    results = build_results(rows)
    serialized = json.dumps(results, indent=2, sort_keys=True) + "\n"
    if args.write:
        RESULTS_PATH.write_text(serialized, encoding="utf-8")
    else:
        committed = RESULTS_PATH.read_text(encoding="utf-8") if RESULTS_PATH.exists() else ""
        if committed != serialized:
            print(f"{RESULTS_PATH.relative_to(ROOT)} drifted from the live embedder run.")
            return 1
    sweep_rows = results["sweep"]
    cosines = results["cosines"]
    assert isinstance(sweep_rows, list) and isinstance(cosines, dict)
    print(render_table(sweep_rows))
    labeled = [
        LabeledPair(str(row["pair_id"]), str(row["label"]), float(cosines[str(row["pair_id"])]))
        for row in rows
    ]
    metrics = score_at(labeled, STATEMENTS_TAU_DUP_DEFAULT)
    print(
        f"chosen tau={metrics.tau:.2f} precision={metrics.precision:.4f} "
        f"recall={metrics.recall:.4f} f1={metrics.f1:.4f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
