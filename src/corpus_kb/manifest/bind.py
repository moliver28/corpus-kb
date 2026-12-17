"""Shared manifest engine: parameter binding + envelope wraps (Wave 3).

One code path builds the domain command (or the tool call) and finishes
the envelope for BOTH HTTP routes (``http_routes``) and socket arms
(``socket_arms``), so the two wire surfaces stay key-set identical by
construction. The imports of handlers, domain models, coercion helpers,
and tracing all sit INSIDE the call path — the house lazy pattern — so
this package's cold import stays lean (the ``manifest-import`` gate).

Semantics are byte-identical to the hand-written adapters these rows
replace: same coercion calls (``opt_int(..., name=...)``), same tenant
UUID default, same span enclosures, same model_dump flags.
"""

from __future__ import annotations

from typing import Any

from corpus_kb.contracts.model import DEFAULT_TENANT_ID
from corpus_kb.manifest.model import OpRow

# The tracing span constants the trace wraps enter, by row name.
_SPAN_CONSTS: dict[str, tuple[str, str]] = {
    "SPAN_ROUTE": ("corpus_kb.utils.tracing", "SPAN_ROUTE"),
    "SPAN_VERIFY_ANSWER": ("corpus_kb.utils.tracing", "SPAN_VERIFY_ANSWER"),
}


def _copy_default(default: object) -> object:
    """A fresh mutable default per call (the literals the old code wrote)."""
    if isinstance(default, list):
        return list(default)
    return default


def _int_default(param_default: object) -> int | None:
    """The strict int coercion's default (int rows carry int | None)."""
    return param_default if isinstance(param_default, int) else None


def bound_kwargs(row: OpRow, source: dict[str, Any], tenant_raw: str) -> dict[str, Any]:
    """The domain command's keyword arguments from a body/params mapping.

    ``tenant_raw`` is the raw tenant value the surface supplies (HTTP:
    ``body.get("tenant_id", DEFAULT_TENANT_ID)``; socket: the dispatch
    tenant). Required keys index (KeyError propagates, as before);
    optional keys ``get`` with the row's coercion.
    """
    from uuid import UUID

    kwargs: dict[str, Any] = {}
    for param in row.params:
        name = param.name
        if param.binding == "tenant":
            kwargs[name] = UUID(tenant_raw)
        elif param.binding == "req":
            kwargs[name] = source[name]
        elif param.coerce == "int":
            from corpus_kb.api._body import opt_int

            kwargs[name] = opt_int(
                source.get(name), _int_default(_copy_default(param.default)), name=name
            )
        elif param.binding == "getdef":
            kwargs[name] = source.get(name, _copy_default(param.default))
        else:
            kwargs[name] = source.get(name)
    return kwargs


async def run_domain(row: OpRow, source: dict[str, Any], tenant_raw: str) -> dict[str, Any]:
    """Build the row's domain command, call its handler, wrap the result."""
    import importlib

    if row.model is None or row.handler_get is None or row.handler_method is None:
        raise ValueError(f"Op row {row.op!r} has no domain-command face")
    model_cls = getattr(importlib.import_module("corpus_kb.domain.models"), row.model)
    module_name, _, getter_name = row.handler_get.partition(":")
    getter = getattr(importlib.import_module(module_name), getter_name)
    command = model_cls(**bound_kwargs(row, source, tenant_raw))
    method = getattr(getter(), row.handler_method)
    if row.span is None:
        return _wrap(row, await method(command))
    span_module, const_name = _SPAN_CONSTS[row.span]
    span_ctx = importlib.import_module(span_module).span
    span_const = getattr(importlib.import_module(span_module), const_name)
    with span_ctx(span_const):
        return _wrap(row, await method(command))


def _wrap(row: OpRow, result: Any) -> dict[str, Any]:
    """The row's envelope finisher (lazy imports, one per kind)."""
    import importlib

    if row.wrap == "raw":
        return result
    if row.wrap == "payload":
        module = importlib.import_module("corpus_kb.handlers.query_integrity")
        return module.envelope_to_payload(result)
    if row.wrap == "context":
        module = importlib.import_module("corpus_kb.tools.search_tools")
        return module.context_payload(result)
    module = importlib.import_module("corpus_kb.handlers.query_integrity")
    exclude_none = row.wrap == "trace_nn"
    payload: dict[str, Any] = {
        "status": "success",
        "result": result.model_dump(mode="json", exclude_none=exclude_none),
    }
    return module.attach_trace_id(payload)


async def run_tool_route(row: OpRow, body: dict[str, Any]) -> dict[str, Any]:
    """One HTTP tool-shaped route: pool, positional args, strict options."""
    import importlib

    from corpus_kb.api._body import opt_int
    from corpus_kb.api.research_http import research_pool

    if row.module is None or row.fn is None:
        raise ValueError(f"Op row {row.op!r} has no tool face")
    fn = getattr(importlib.import_module(row.module), row.fn)
    args: list[object] = [body[param.name] for param in row.params if param.cli_style == "arg"]
    kwargs: dict[str, object] = {"tenant_id": body.get("tenant_id", DEFAULT_TENANT_ID)}
    for param in row.params:
        if param.cli_style in (None, "arg") or param.binding == "tenant":
            continue
        if param.coerce == "int":
            kwargs[param.name] = opt_int(
                body.get(param.name), _int_default(_copy_default(param.default)), name=param.name
            )
        else:
            kwargs[param.name] = body.get(param.name)
    return await fn(await research_pool(), *args, **kwargs)
