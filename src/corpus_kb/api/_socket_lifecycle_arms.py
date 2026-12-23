"""Socket arms for the lifecycle/operator family (F3b, one runtime).

Five catalogue operations declared no socket surface before F3b: the
models family (W1-d), the demo loader (F8), and the multipart upload
(ruling 4a). One runtime needs every catalogue op socket-reachable, so
each op here gains ONE arm over the SAME handler its other surfaces
route through — no second pipeline:

  * ``models_pull`` / ``models_list`` / ``models_use`` — the models
    tools; they take the pool for signature symmetry and ignore it.
  * ``demo_load`` — ``demo_kb.load_demo_kb``, config None (the ambient
    config is the contract, the same call the CLI demo command makes).
  * ``ingest_upload`` — the upload handler itself; the arm wraps the
    named file in a file-backed ``UploadSource``, so the wire shape
    stays "a path travels, the content never does" (64 KiB line cap).

The server never pulls models during an embed request; ``models_pull``
over the socket stays the operator's provisioning command.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from corpus_kb.api._body import opt_int
from corpus_kb.api._socket_specs import Arm
from corpus_kb.tools.models_tools import DEFAULT_LIST_LIMIT


class _FileUploadSource:
    """The file-backed upload source: the named file, read in chunks."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._handle: Any = None

    @property
    def filename(self) -> str | None:
        return self._path.name

    @property
    def content_type(self) -> str | None:
        return None

    @property
    def size(self) -> int | None:
        try:
            return self._path.stat().st_size
        except OSError:
            return None

    async def read(self, size: int = -1) -> bytes:
        if self._handle is None:
            self._handle = self._path.open("rb")
        return self._handle.read(size)

    def close(self) -> None:
        """Close the open handle; the arm calls this on every path."""
        if self._handle is not None:
            self._handle.close()
            self._handle = None


async def _models_pull(params: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.tools.models_tools import models_pull

    raw = params.get("target")
    return await models_pull(await research_pool(), {}, target=str(raw) if raw is not None else "")


async def _models_list(params: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.tools.models_tools import models_list

    return await models_list(
        await research_pool(),
        {},
        limit=opt_int(params.get("limit"), DEFAULT_LIST_LIMIT, name="limit"),
    )


async def _models_use(params: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.tools.models_tools import models_use

    raw = params.get("target")
    return await models_use(await research_pool(), {}, target=str(raw) if raw is not None else "")


async def _demo_load(params: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.demo_kb import load_demo_kb

    return await load_demo_kb(None, await research_pool())


async def _ingest_upload(params: dict[str, Any], tenant_id: str) -> dict[str, Any]:
    from corpus_kb.api.research_http import research_pool
    from corpus_kb.errors import ValidationError
    from corpus_kb.tools.ingest_upload_tools import ingest_upload

    raw = params.get("file_path")
    path = Path(str(raw)) if raw else None
    if path is None or not path.is_file():
        raise ValidationError(f"The upload file does not exist: {path}")
    source = _FileUploadSource(path)
    try:
        return await ingest_upload(
            source,
            await research_pool(),
            tenant_id=tenant_id,
            source_type=params.get("source_type"),
        )
    finally:
        source.close()


LIFECYCLE_ARMS: dict[str, Arm] = {
    "models_pull": _models_pull,
    "models_list": _models_list,
    "models_use": _models_use,
    "demo_load": _demo_load,
    "ingest_upload": _ingest_upload,
}
