"""The spaCy first-use honesty tests (moving-parts F1, review R03/M1).

The model ``en_core_web_sm`` used to land in site-packages silently on
the first partition. The pinned row now probes at the partition entry,
downloads the pinned wheel ONCE on a visible line, and verifies the
digest. These tests pin: the visible download, the never-download-when-
present rule (Law 1 shape for this row's real path), the once-per-
process attempt, the digest gate, and the partition hook ordering.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from corpus_kb.registry.capabilities import row_provisions
from corpus_kb.registry.capabilities.probes import module_present


def _pin_digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


@pytest.fixture(autouse=True)
def _fresh_attempt() -> Any:
    row_provisions.reset_spacy_attempt()
    yield
    row_provisions.reset_spacy_attempt()


def _patch_probe(monkeypatch: pytest.MonkeyPatch, present: bool) -> None:
    monkeypatch.setattr(
        "corpus_kb.registry.capabilities.probes.probe_spacy_present_sync", lambda: present
    )


def test_missing_model_downloads_visibly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_probe(monkeypatch, False)
    installs: list[str] = []

    def fake_install(url: str, sha256: str, label: str) -> Any:
        installs.append(url)
        assert sha256 == row_provisions.SPACY_MODEL_SHA256
        return row_provisions.ProvisionResult(ok=True, note="installed")

    monkeypatch.setattr(row_provisions, "install_pinned_wheel", fake_install)
    result = row_provisions.ensure_spacy_model_sync()
    assert result.ok is True
    assert installs == [row_provisions.SPACY_MODEL_URL]
    out = capsys.readouterr().out
    assert "Downloading the spaCy model" in out
    assert row_provisions.SPACY_MODEL_VERSION in out


def test_present_model_never_downloads(monkeypatch: pytest.MonkeyPatch) -> None:
    if not module_present("en_core_web_sm"):
        pytest.skip("this machine lacks the spaCy model; the missing-path tests cover it")
    calls: list[str] = []

    def fake_install(url: str, sha256: str, label: str) -> Any:
        calls.append(url)
        return row_provisions.ProvisionResult(ok=True, note="installed")

    monkeypatch.setattr(row_provisions, "install_pinned_wheel", fake_install)
    result = row_provisions.ensure_spacy_model_sync()
    assert result.ok is True
    assert calls == []


def test_second_call_does_not_redownload(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_probe(monkeypatch, False)
    installs: list[str] = []

    def fake_install(url: str, sha256: str, label: str) -> Any:
        installs.append(url)
        return row_provisions.ProvisionResult(ok=True, note="installed")

    monkeypatch.setattr(row_provisions, "install_pinned_wheel", fake_install)
    first = row_provisions.ensure_spacy_model_sync()
    second = row_provisions.ensure_spacy_model_sync()
    assert first.ok is True
    assert second.ok is False  # still missing: one attempt per process
    assert len(installs) == 1


def test_digest_mismatch_blocks_the_install(monkeypatch: pytest.MonkeyPatch) -> None:
    """A wheel whose digest misses the pin never reaches pip."""
    payload = b"not-the-real-wheel"

    class FakeResponse:
        content = payload

        def raise_for_status(self) -> None:
            return None

    class FakeClient:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            self._client: Any = None

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def get(self, _url: str) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr("httpx.Client", FakeClient)
    pips: list[list[str]] = []

    def fake_pip(args: list[str], **_k: Any) -> Any:
        pips.append(list(args))
        return row_provisions.ProvisionResult(ok=True, note="ok")

    monkeypatch.setattr(row_provisions, "pip_install", fake_pip)
    result = row_provisions.install_pinned_wheel(
        "https://example/wheel.whl", _pin_digest(b"other"), "case"
    )
    assert result.ok is False
    assert "digest" in result.note
    assert pips == []


def test_digest_match_installs_with_no_deps(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = b"a-real-wheel"
    url = "https://example/wheel.whl"

    class FakeResponse:
        content = payload

        def raise_for_status(self) -> None:
            return None

    class FakeClient:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def get(self, _url: str) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr("httpx.Client", FakeClient)
    pips: list[list[str]] = []

    def fake_pip(args: list[str], **_k: Any) -> Any:
        pips.append(list(args))
        return row_provisions.ProvisionResult(ok=True, note="ok")

    monkeypatch.setattr(row_provisions, "pip_install", fake_pip)
    result = row_provisions.install_pinned_wheel(url, _pin_digest(payload), "case")
    assert result.ok is True
    assert len(pips) == 1
    assert "--no-deps" in pips[0]
    assert pips[0][-1].endswith(".whl")


def test_partition_hook_runs_before_unstructured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The hook sits at the partition entry; a failure never blocks."""
    from corpus_kb import partitioning

    order: list[str] = []

    def failing_hook() -> Any:
        order.append("hook")
        raise RuntimeError("probe trouble")

    monkeypatch.setattr(
        "corpus_kb.registry.capabilities.row_provisions.ensure_spacy_model_sync", failing_hook
    )
    docx = tmp_path / "doc.txt"
    docx.write_text("one small line of text.", encoding="utf-8")
    elements = partitioning.partition(docx)
    order.append("partitioned")
    assert order == ["hook", "partitioned"]
    assert elements  # the real unstructured partition still ran
    assert "spaCy model check skipped" in capsys.readouterr().out
