"""Build the marketplace tree from plugins/corpus-rag, engine included.

End users install ONE package: the plugin folder carries the engine
(``src/``, ``pyproject.toml``, ``uv.lock``), and the plugin syncs its venv
with ``uv sync --frozen`` on first run. No clone, no second repository.
``--plugin-only`` builds the lean tree (no engine) and is never the
default; ``apply_to_marketplace`` refuses to replace a bundled install
with a lean one unless ``allow_lean`` is set.

Usage::

    python scripts/build_plugin_marketplace.py --into <marketplace checkout>
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = ROOT / "plugins" / "corpus-rag"
# Tests, fixtures and caches stay in the source repository. End users never install them.
SKIP_NAMES = {"__pycache__", ".pytest_cache", ".venv", "tests", "conftest.py", "pytest.ini"}
ENGINE_ITEMS = ("src", "pyproject.toml", "uv.lock")


def _ignore(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n in SKIP_NAMES or n.endswith(".pyc")}


def build(out: Path, bundle_engine: bool = True) -> Path:
    if out.exists():
        shutil.rmtree(out)
    dst = out / "plugins" / "corpus-rag"
    shutil.copytree(PLUGIN_SRC, dst, ignore=_ignore)
    if bundle_engine:
        for name in ENGINE_ITEMS:
            src = ROOT / name
            if not src.exists():
                raise FileNotFoundError(f"engine item missing, cannot bundle: {src}")
            if src.is_dir():
                shutil.copytree(src, dst / name, ignore=_ignore)
            else:
                shutil.copy2(src, dst / name)
        assert_bundled(dst)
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


def assert_bundled(plugin: Path) -> None:
    missing = [n for n in ENGINE_ITEMS if not (plugin / n).exists()]
    if missing:
        raise ValueError(f"{plugin} lacks the bundled engine: {missing}")


def apply_to_marketplace(built: Path, checkout: Path, allow_lean: bool = False) -> Path:
    """Replace ``plugins/corpus-rag`` in ``checkout``. Other plugins stay."""
    market_path = checkout / ".claude-plugin" / "marketplace.json"
    if not market_path.is_file():
        raise ValueError(f"{checkout} is not a marketplace checkout")
    dst = checkout / "plugins" / "corpus-rag"
    lean = not (built / "plugins" / "corpus-rag" / "src").is_dir()
    if lean and not allow_lean and (dst / "src").is_dir():
        raise ValueError("refusing to replace a bundled corpus-rag with a lean build (use --plugin-only)")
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
    parser.add_argument("--plugin-only", action="store_true", help="lean tree without the engine")
    args = parser.parse_args(argv)
    out = build(Path(args.out), bundle_engine=not args.plugin_only)
    print(f"ok: plugin tree at {out}")
    if args.into:
        apply_to_marketplace(out, Path(args.into), allow_lean=args.plugin_only)
        print(f"ok: corpus-rag updated in {args.into}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
