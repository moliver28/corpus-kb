"""The URL family pass-through (degraded program W9b).

One pattern: every generate/embed client takes the configured
``llm.base_url`` where the caller already loads config; each module
constant stays the last-resort function default.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from corpus_kb.coding.uncertainty.nli_client import nli_mutual_entailment
from corpus_kb.utils.config_sections import section_base_url


@pytest.fixture(autouse=True)
def _clean_pool() -> None:
    from corpus_kb import ollama_pool

    ollama_pool.reset_clients()


def test_section_base_url_reads_llm_leaf() -> None:
    cfg: dict[str, Any] = {"llm": {"base_url": "http://10.0.0.9:11434"}}
    assert section_base_url(cfg, "llm", "http://localhost:11434") == "http://10.0.0.9:11434"


def test_section_base_url_falls_back_when_unset() -> None:
    assert section_base_url({}, "llm", "http://localhost:11434") == "http://localhost:11434"
    assert section_base_url(None, "llm", "http://localhost:11434") == "http://localhost:11434"
    assert (
        section_base_url({"llm": "not-a-mapping"}, "llm", "http://localhost:11434")
        == "http://localhost:11434"
    )


async def test_nli_client_default_url_is_the_last_resort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W9b-1: the function default rides the constant; the caller passes
    the configured URL. The dead-URL degrade contract stays: None, no raise."""
    seen: dict[str, Any] = {}

    def fake_client(url: str, timeout: float = 120.0) -> Any:
        seen["url"] = url

        class _Refused:
            def generate(self, **kwargs: Any) -> Any:
                raise ConnectionError("refused")

        return _Refused()

    monkeypatch.setattr("corpus_kb.ollama_pool.client_for", fake_client)
    verdict = await nli_mutual_entailment("a", "b")
    assert verdict is None
    assert seen["url"] == "http://localhost:11434"


async def test_tier3_wiring_reads_the_configured_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W9b-1: the tier-3 call site passes the configured URL: the settings
    reader takes ``llm.base_url`` (no ``uncertainty`` URL key, K1)."""
    import corpus_kb.research.deductive_tier3 as tier3_module

    settings = tier3_module._uncertainty_settings(
        {"llm": {"base_url": "http://10.3.3.3:11434"}, "coding": {"uncertainty": {}}}
    )
    assert settings["base_url"] == "http://10.3.3.3:11434"

    default_settings = tier3_module._uncertainty_settings({})
    assert default_settings["base_url"] == "http://localhost:11434"


async def test_judgment_sampling_reads_the_configured_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W9b-3: the live judgment draws pass llm.base_url to call_ollama."""
    import corpus_kb.coding.judgment_sampling as js

    seen: dict[str, Any] = {}

    async def fake_call(
        window: str, model: str, base_url: str = "http://localhost:11434", **kwargs: Any
    ) -> dict[str, Any]:
        seen["base_url"] = base_url
        return {"error": "refused"}

    monkeypatch.setattr(js, "call_ollama", fake_call)
    monkeypatch.setattr(
        js, "load_config", lambda path=None: {"llm": {"base_url": "http://10.1.1.1:11434"}}
    )

    result = await js.sample_judgments("the window", ["c1"], {"confidence": 0.5}, None, "m")

    assert seen["base_url"] == "http://10.1.1.1:11434"
    assert "c1" in result  # the degrade stays in-band (error rows are skipped)


async def test_dispatch_live_path_pins_the_configured_url() -> None:
    """W9b-3: the dispatch live call site pins the URL read (source pin;
    the call itself needs a live store, covered by the coding suites)."""
    import corpus_kb.coding.coder_dispatch as dispatch_module

    source = inspect.getsource(dispatch_module)
    assert 'section_base_url(load_config(), "llm", DEFAULT_OLLAMA_URL)' in source


async def test_keyphrase_llm_default_and_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W9b-2: llm_variant's default URL is the constant; the caller passes
    the configured URL; a transport failure stays the honest unavailable."""
    from corpus_kb.tools import keyphrase_llm

    seen: dict[str, Any] = {}

    def fake_generate(prompt: str, model: str, base_url: str) -> str:
        seen["base_url"] = base_url
        raise ConnectionError("refused")

    monkeypatch.setattr(keyphrase_llm, "_generate", fake_generate)

    result = await keyphrase_llm.llm_variant(["one text"], 5, 3)
    assert result["status"] == "unavailable"
    assert seen["base_url"] == "http://localhost:11434"

    result = await keyphrase_llm.llm_variant(["one text"], 5, 3, base_url="http://10.2.2.2:11434")
    assert result["status"] == "unavailable"
    assert seen["base_url"] == "http://10.2.2.2:11434"
