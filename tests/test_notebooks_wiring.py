"""UX Wave 6 wiring tests: the marimo seam, the mount gate, the startup flag.

The gate tests ALWAYS run (extras-less CI included): they exercise
``mount_notebooks``/``load_marimo`` with the import seam patched or a
fake marimo module, never the real package. The one mount test that
touches real marimo sits behind ``pytest.importorskip`` so it simply
skips without the ``[notebook]`` extra.
"""

from __future__ import annotations

from types import ModuleType, SimpleNamespace

import pytest

from corpus_kb.errors import DependencyMissingError
from corpus_kb.notebooks import console
from corpus_kb.notebooks.console import (
    NOTEBOOKS_MOUNT_PATH,
    MarimoDependencyError,
    load_marimo,
    mount_notebooks,
)
from corpus_kb.server_wiring import wire_notebooks


def _missing_import(name: str) -> ModuleType:
    raise ModuleNotFoundError(f"No module named '{name}'")


# ---------------------------------------------------------------------------
# The lazy import seam (always run — never imports marimo for real)
# ---------------------------------------------------------------------------


def test_load_marimo_missing_extra_is_typed_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(console, "_import_module", _missing_import)
    with pytest.raises(DependencyMissingError) as excinfo:
        load_marimo()
    assert isinstance(excinfo.value, MarimoDependencyError)
    assert excinfo.value.remediation == "pip install 'corpus-kb[notebook]'"


# ---------------------------------------------------------------------------
# The mount gate: False with an honest reason, never a raise
# ---------------------------------------------------------------------------


def test_mount_reports_false_without_the_extra(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(console, "_find_spec", lambda name: None)
    with caplog.at_level("INFO"):
        assert mount_notebooks(SimpleNamespace(), "notebooks") is False
    assert "corpus-kb[notebook]" in caplog.text


def test_mount_reports_false_when_directory_missing() -> None:
    assert mount_notebooks(SimpleNamespace(), "no/such/directory") is False


async def test_a_broken_marimo_answers_503_on_first_use_and_never_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """F5(c): a broken extra defers to first use; the server never dies."""
    monkeypatch.setattr(console, "_find_spec", lambda name: object())

    def broken_builder() -> object:
        raise RuntimeError("marimo exploded")

    monkeypatch.setattr(
        console, "_import_module", lambda name: SimpleNamespace(create_asgi_app=broken_builder)
    )
    mounted: list[object] = []
    app = SimpleNamespace(mount=lambda path, asgi: mounted.append(asgi))
    with caplog.at_level("WARNING"):
        assert mount_notebooks(app, "notebooks") is True
    assert len(mounted) == 1
    sent: list[dict[str, object]] = []

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    async def receive() -> dict[str, str]:
        return {"type": "http.request"}

    await mounted[0]({"type": "http", "path": "/notebooks/"}, receive, send)
    assert sent[0]["status"] == 503

    sent2: list[dict[str, object]] = []

    async def send2(message: dict[str, object]) -> None:
        sent2.append(message)

    await mounted[0]({"type": "http", "path": "/notebooks/"}, receive, send2)
    assert sent2[0]["status"] == 503, "the second request retries the build, stays honest"
    assert "marimo exploded" in caplog.text


def test_mount_never_kills_the_server_when_app_rejects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(console, "_find_spec", lambda name: object())
    app = SimpleNamespace(mount=lambda _p, _a: (_ for _ in ()).throw(RuntimeError("no mount")))
    assert mount_notebooks(app, "notebooks") is False


async def test_mount_builds_the_marimo_app_once_on_first_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F5(c) call-count pin: N requests, exactly ONE marimo build."""
    monkeypatch.setattr(console, "_find_spec", lambda name: object())
    builds: list[int] = []
    served: list[str] = []

    async def fake_asgi(scope: object, receive: object, send: object) -> None:
        served.append(str(scope))

    def build() -> object:
        builds.append(1)
        return fake_asgi

    def fake_with_dynamic_directory(*, path: str, directory: str) -> SimpleNamespace:
        assert path == NOTEBOOKS_MOUNT_PATH
        assert directory == "notebooks"
        return SimpleNamespace(build=build)

    builder = SimpleNamespace(with_dynamic_directory=fake_with_dynamic_directory)
    monkeypatch.setattr(
        console, "_import_module", lambda name: SimpleNamespace(create_asgi_app=lambda: builder)
    )
    mounted: list[object] = []
    app = SimpleNamespace(mount=lambda path, asgi: mounted.append(asgi))
    assert mount_notebooks(app, "notebooks") is True
    assert builds == []  # F5(c): nothing imported or built at start

    async def receive() -> dict[str, str]:
        return {"type": "http.request"}

    async def send(message: dict[str, object]) -> None:
        return None

    for _ in range(3):
        await mounted[0]({"type": "http", "path": "/notebooks/x"}, receive, send)
    assert builds == [1], f"three requests rebuilt the app: {len(builds)}"
    assert len(served) == 3


# ---------------------------------------------------------------------------
# The startup gate: the config flag decides, absence never raises
# ---------------------------------------------------------------------------


def test_wire_notebooks_gate_off_never_mounts(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def spy(app: object, directory: object) -> bool:
        calls.append("mount")
        return True

    monkeypatch.setattr(console, "mount_notebooks", spy)
    assert wire_notebooks(SimpleNamespace(), {"notebooks": {"enabled": False}}) is False
    assert calls == []


def test_wire_notebooks_gate_on_mounts_the_configured_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def spy(app: object, directory: object) -> bool:
        seen["directory"] = directory
        return True

    monkeypatch.setattr(console, "mount_notebooks", spy)
    assert wire_notebooks(SimpleNamespace(), {"notebooks": {"enabled": True}}) is True
    assert seen["directory"] == "notebooks"


def test_wire_notebooks_invalid_values_raise_at_load() -> None:
    with pytest.raises(ValueError, match=r"notebooks\.enabled"):
        wire_notebooks(SimpleNamespace(), {"notebooks": {"enabled": "yes"}})


# ---------------------------------------------------------------------------
# The real mount (skips cleanly without the [notebook] extra — CI lacks it)
# ---------------------------------------------------------------------------


def test_mount_notebooks_serves_the_dynamic_directory() -> None:
    pytest.importorskip("marimo")
    from fastapi import FastAPI

    application = FastAPI()
    assert mount_notebooks(application, "notebooks") is True
    paths = {getattr(route, "path", "") for route in application.routes}
    assert any(path.startswith(NOTEBOOKS_MOUNT_PATH) for path in paths), sorted(paths)
