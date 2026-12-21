"""The observability wiring contract at the server-wiring layer.

The unit file (tests/test_tracing.py) pins ``setup_tracing`` itself;
nothing pinned the wiring promise "tracing setup failure never blocks
server startup" (``server_wiring._setup_tracing``). With the real [otel]
SDK installed locally these tests run the wiring step directly:

- disabled (the shipped default): a no-op, no provider initialized;
- enabled with a healthy endpoint: setup succeeds and the trace provider
  is real (SDK tier — CI skips when the extra is absent);
- a broken setup (a poisoned config seam): ONE warning line, and the
  function returns normally — the startup path never raises.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from corpus_kb.server_wiring import _setup_tracing
from corpus_kb.utils import tracing

pytest.importorskip("opentelemetry.sdk")


def test_disabled_setup_is_a_noop() -> None:
    _setup_tracing({"observability": {"enabled": False}})
    assert tracing.current_trace_id() is None


def test_enabled_setup_initializes_the_real_provider() -> None:
    config = {
        "observability": {
            "enabled": True,
            "otlp_endpoint": "http://127.0.0.1:4318",
            "service_name": "wiring-contract-test",
        }
    }
    try:
        _setup_tracing(config)
        # A recording tracer provider is initialized (the SDK tier).
        provider = tracing.trace.get_tracer_provider()
        assert provider is not None
    finally:
        tracing.shutdown_tracing()


def test_setup_failure_logs_one_line_and_never_raises(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(cfg: dict[str, Any]) -> bool:
        raise RuntimeError("poisoned exporter endpoint")

    monkeypatch.setattr(tracing, "setup_tracing", broken)
    with caplog.at_level(logging.WARNING, logger="corpus_kb.server_wiring"):
        _setup_tracing({"observability": {"enabled": True}})  # must not raise
    warnings = [r for r in caplog.records if "Tracing not enabled" in r.message]
    assert warnings, caplog.text
    assert "poisoned exporter endpoint" in warnings[0].message
    assert tracing.current_trace_id() is None
