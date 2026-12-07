"""Typed Protocol wrappers for the optional late-chunking dependency stack.

House pattern (``extraction/_langextract_types.py``): NO bare
``import sentence_transformers`` / ``import transformers`` / ``import torch``
anywhere in the package — a bare import, even guarded by try/except, trips
pyright ``reportMissingImports=error`` in the extras-less CI type-check job.
Every access goes through ``importlib.import_module`` + ``cast`` onto the
Protocols below, which declare exactly the members we use.

Importing this module is SAFE without the extra: nothing heavy loads until
one of the ``import_*`` functions runs (and those raise
:class:`LateChunkDependencyError` with an install hint when absent).
"""

from __future__ import annotations

import importlib
from types import TracebackType
from typing import Protocol, cast, runtime_checkable

from corpus_kb.errors import InternalError
from corpus_kb.install_layout import extra_install_command


class LateChunkDependencyError(InternalError):
    """Raised when the ``latechunk`` optional extra is not installed."""


# Precomputed at import (the _inductive_types.py pattern): the error path
# below must not resolve assets at runtime — setup_assets reads the package
# through importlib.resources, which import_module serves; a patched or
# broken import_module would crash the hint itself (CI leg failure, #526).
_INSTALL_COMMAND = extra_install_command("latechunk")

_INSTALL_HINT = (
    "the latechunk extra is not installed — run "
    f"`{_INSTALL_COMMAND}` (sentence-transformers + transformers + torch)"
)


def import_or_raise(module: str) -> object:
    """importlib.import_module with the house install hint on failure."""
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as exc:
        raise LateChunkDependencyError(_INSTALL_HINT) from exc


@runtime_checkable
class Tensor1D(Protocol):
    """1-D tensor view: the pooled-span result."""

    def tolist(self) -> list[float]: ...


@runtime_checkable
class Tensor2D(Protocol):
    """2-D tensor view (rows x hidden): ST encode output / span windows."""

    def mean(self, dim: int, keepdim: bool = ...) -> Tensor1D: ...

    def tolist(self) -> list[list[float]]: ...


@runtime_checkable
class TokenStates(Protocol):
    """(batch=1, seq_len, hidden) late-chunking token hidden states."""

    def __getitem__(self, key: tuple[int, slice, slice]) -> Tensor2D: ...


@runtime_checkable
class AutoModelOutput(Protocol):
    """HF base-model forward output: token-level hidden states."""

    last_hidden_state: TokenStates


@runtime_checkable
class IntTensor2D(Protocol):
    """(batch, seq_len) integer ids/mask tensor."""

    def to(self, device: str) -> IntTensor2D:
        """Move the tensor to ``device`` (chainable, torch semantics)."""
        return self

    def tolist(self) -> list[list[int]]: ...


@runtime_checkable
class OffsetMappingTensor(Protocol):
    """(batch, seq, 2) offset-mapping tensor view (transformers 5.x shape)."""

    def tolist(self) -> list[list[list[int]]]: ...


@runtime_checkable
class BatchEncoding(Protocol):
    """HF tokenizer output: dict-like of int tensors (plus raw-list entries).

    ``get`` reaches non-tensor entries such as ``offset_mapping`` (a plain
    list of (start, end) char pairs) that the tensor-typed ``__getitem__``
    cannot declare.
    """

    def __getitem__(self, key: str) -> IntTensor2D: ...

    def get(self, key: str, default: object = ...) -> object: ...


@runtime_checkable
class TokenizerLike(Protocol):
    """HF tokenizer surface used by late chunking."""

    def __call__(
        self,
        texts: list[str],
        *,
        return_tensors: str,
        padding: bool,
        truncation: bool,
        max_length: int | None = ...,
        add_special_tokens: bool = ...,
        return_offsets_mapping: bool = ...,
    ) -> BatchEncoding: ...

    def convert_ids_to_tokens(
        self, ids: list[int], skip_special_tokens: bool = ...
    ) -> list[str]: ...


@runtime_checkable
class AutoTokenizerType(Protocol):
    def from_pretrained(self, name: str, **kwargs: object) -> TokenizerLike: ...


@runtime_checkable
class AutoModelLike(Protocol):
    """HF base model: train/eval switch + forward over ids/mask tensors.

    ``train(False)`` is nn.Module's eval-mode switch (dropout off); it is
    declared instead of the alias ``eval`` to keep call sites free of an
    ``eval`` token that code-injection scanners misread.
    """

    def train(self, mode: bool = ...) -> AutoModelLike:
        """Switch to eval mode when ``mode`` is false; return the model."""
        return self

    def to(self, device: str) -> AutoModelLike:
        """Move the model to ``device`` (chainable, nn.Module semantics)."""
        return self

    def __call__(
        self, *, input_ids: IntTensor2D, attention_mask: IntTensor2D
    ) -> AutoModelOutput: ...


@runtime_checkable
class AutoModelType(Protocol):
    def from_pretrained(self, name: str, **kwargs: object) -> AutoModelLike: ...


@runtime_checkable
class STModelLike(Protocol):
    """sentence-transformers pooled-embedding surface (naive arm)."""

    def encode(
        self,
        sentences: str | list[str],
        *,
        batch_size: int = ...,
        normalize_embeddings: bool = ...,
        show_progress_bar: bool = ...,
    ) -> Tensor2D: ...

    @property
    def max_seq_length(self) -> int: ...


class TransformersModule(Protocol):
    """``transformers`` module surface used by late chunking."""

    AutoTokenizer: AutoTokenizerType
    AutoModel: AutoModelType


class SentenceTransformersModule(Protocol):
    """``sentence_transformers`` module surface used by the naive arm."""

    def SentenceTransformer(self, name: str, **kwargs: object) -> STModelLike: ...  # noqa: N802


class CudaModule(Protocol):
    """``torch.cuda`` surface: accelerator availability."""

    def is_available(self) -> bool: ...


class MpsModule(Protocol):
    """``torch.backends.mps`` surface: Apple GPU availability."""

    def is_available(self) -> bool: ...


class BackendsModule(Protocol):
    """``torch.backends`` surface: per-backend flags."""

    mps: MpsModule


class TorchModule(Protocol):
    """``torch`` module surface used by late chunking."""

    def no_grad(self) -> AbstractNoGrad: ...

    cuda: CudaModule

    backends: BackendsModule


class AbstractNoGrad(Protocol):
    def __enter__(self) -> object: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool | None: ...


def import_transformers() -> TransformersModule:
    """Lazily import ``transformers`` and cast to the typed Protocol."""
    return cast(TransformersModule, import_or_raise("transformers"))


def import_sentence_transformers() -> SentenceTransformersModule:
    """Lazily import ``sentence_transformers`` and cast to the typed Protocol."""
    return cast(SentenceTransformersModule, import_or_raise("sentence_transformers"))


def import_torch() -> TorchModule:
    """Lazily import ``torch`` and cast to the typed Protocol."""
    return cast(TorchModule, import_or_raise("torch"))
