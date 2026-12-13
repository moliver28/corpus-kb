"""Build the plugin-only marketplace tree from plugins/corpus-rag.

The output holds the plugin and nothing of the engine: no ``src/``, no
``pyproject.toml``, no ``uv.lock``. The plugin installs the
engine from moliver28/corpus-kb at tag ``corpus-rag-v<version>``.

Usage::

    python scripts/build_plugin_marketplace.py [--out dist/plugin]
    python scripts/build_plugin_marketplace.py --into <marketplace checkout>

``--into`` replaces ``plugins/corpus-rag`` in a marketplace checkout and updates
only the ``corpus-rag`` entry of its ``.claude-plugin/marketplace.json``.
This script never pushes. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = ROOT / "plugins" / "corpus-rag"
SKIP_NAMES = {"src", "pyproject.toml", "uv.lock", "__pycache__", ".pytest_cache", ".venv"}


def _ignore(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n in SKIP_NAMES or n.endswith(".pyc")}


def build(out: Path) -> Path:
    if out.exists():
        shutil.rmtree(out)
    dst = out / "plugins" / "corpus-rag"
    shutil.copytree(PLUGIN_SRC, dst, ignore=_ignore)
    manifest = json.loads((dst / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    entry = {
        "name": "corpus-rag",
        "source": "./plugins/corpus-rag",
        "version": manifest["version"],
        "description": manifest["description"],
        "keywords": manifest.get("keywords", []),
    }
    market = out / ".claude-plugin" / "marketplace.json"
    market.parent.mkdir(parents=True, exist_ok=True)
    market.write_text(json.dumps({"plugins": [entry]}, indent=2) + "\n", encoding="utf-8")
    return out


def apply_to_marketplace(built: Path, checkout: Path) -> Path:
    """Replace ``plugins/corpus-rag`` in ``checkout``. Other plugins stay."""
    market_path = checkout / ".claude-plugin" / "marketplace.json"
    if not market_path.is_file():
        raise ValueError(f"{checkout} is not a marketplace checkout")
    dst = checkout / "plugins" / "corpus-rag"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(built / "plugins" / "corpus-rag", dst)
    entry = json.loads((built / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))["plugins"][0]
    market = json.loads(market_path.read_text(encoding="utf-8"))
    market["plugins"] = [entry if p.get("name") == "corpus-rag" else p for p in market["plugins"]]
    market_path.write_text(json.dumps(market, indent=2) + "\n", encoding="utf-8")
    return checkout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", default=str(ROOT / "dist" / "plugin"))
    parser.add_argument("--into", help="marketplace checkout: replaces plugins/corpus-rag only")
    args = parser.parse_args(argv)
    out = build(Path(args.out))
    print(f"ok: plugin tree at {out}")
    if args.into:
        apply_to_marketplace(out, Path(args.into))
        print(f"ok: corpus-rag updated in {args.into}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
