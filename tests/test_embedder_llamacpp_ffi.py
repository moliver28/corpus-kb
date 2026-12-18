"""FFI tests for the llama.cpp GGUF runtime (fake ctypes; no DLL in CI).

The runtime module wraps the llama.cpp C API through ``ctypes``. These
tests monkeypatch ``ctypes.CDLL`` so every code path — backend loading,
parameter packing, batch building, decode, embeddings readback, and each
error branch — executes against a fake library handle. The struct
layouts themselves are exercised for real (real ``ctypes.Structure``
instances flow through the fake calls). The live CUDA numbers live in
the Wave 4 A/B note (docs/research/perf-w4-llamacpp-reranker-repro.md).
"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from corpus_kb.rag import embedder_llamacpp_ffi as ffi

_CTX = 9
_MODEL = 7
_VOCAB = 11
_BATCH = 13
_MEM = 15
_N_EMBD = 4


class FakeGgml:
    """Stand-in for ggml.dll: only the backend loader is touched."""

    def __init__(self) -> None:
        self.ggml_backend_load_all_from_path = MagicMock(return_value=None)


class FakeLlamaLib:
    """Stand-in for llama.dll with per-test overridable returns."""

    def __init__(self, **overrides: Any) -> None:
        self.model_params = ffi.ModelParams()
        self.ctx_params = ffi.ContextParams()
        self.llama_backend_init = MagicMock()
        self.llama_model_default_params = MagicMock(return_value=self.model_params)
        self.llama_context_default_params = MagicMock(return_value=self.ctx_params)
        self.llama_model_load_from_file = MagicMock(return_value=_MODEL)
        self.llama_model_free = MagicMock()
        self.llama_init_from_model = MagicMock(return_value=_CTX)
        self.llama_free = MagicMock()
        self.llama_model_get_vocab = MagicMock(return_value=_VOCAB)
        self.llama_model_n_embd = MagicMock(return_value=_N_EMBD)
        self.llama_tokenize = MagicMock(return_value=3)
        self.llama_batch_ext_init = MagicMock(return_value=_BATCH)
        self.llama_batch_ext_free = MagicMock()
        self.llama_batch_ext_add_token = MagicMock(return_value=0)
        self.llama_batch_ext_set_pos = MagicMock(return_value=True)
        self.llama_batch_ext_set_output_logits = MagicMock(return_value=True)
        self.llama_process = MagicMock(return_value=0)
        self.llama_get_memory = MagicMock(return_value=None)
        self.llama_memory_seq_rm = MagicMock(return_value=True)
        self.llama_get_embeddings_seq = MagicMock(return_value=None)
        for name, value in overrides.items():
            setattr(self, name, value)


class FakeEmbeddings:
    """A pooled vector the FFI can index like a ctypes float array."""

    def __init__(self, values: list[float]) -> None:
        self._values = values

    def __getitem__(self, index: int) -> float:
        return self._values[index]

    def __bool__(self) -> bool:
        return True


@pytest.fixture
def ffi_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Patch ctypes.CDLL with fakes; return the handles tests inspect."""
    lib = FakeLlamaLib()
    ggml = FakeGgml()
    cdll_paths: list[str] = []

    def fake_cdll(path: str, winmode: int | None = None) -> object:
        cdll_paths.append(str(path))
        if Path(path).name == "ggml.dll":
            return ggml
        return lib

    monkeypatch.setattr(ctypes, "CDLL", fake_cdll)
    Path(env_dll_dir := str(tmp_path / "llamacpp-runtime")).mkdir(parents=True, exist_ok=True)
    Path(env_model_path := str(tmp_path / "model.gguf")).write_bytes(b"gguf")
    return {
        "lib": lib,
        "ggml": ggml,
        "dll_dir": env_dll_dir,
        "model_path": env_model_path,
        "cdll_paths": cdll_paths,
        "ggml_calls": ggml.ggml_backend_load_all_from_path,
    }


def _runtime(env: dict[str, Any], **overrides: Any) -> ffi.LlamaGgufRuntime:
    return ffi.LlamaGgufRuntime(env["dll_dir"], env["model_path"], **overrides)


def test_library_name_maps_the_platform() -> None:
    assert ffi._library_name() in {"llama.dll", "libllama.dylib", "libllama.so"}


def test_library_name_follows_sys_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert ffi._library_name() == "llama.dll"
    monkeypatch.setattr(sys, "platform", "darwin")
    assert ffi._library_name() == "libllama.dylib"


def test_load_runtime_missing_dir_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        ffi.load_runtime(str(tmp_path / "absent"))


def test_load_runtime_binds_and_registers_backends(ffi_env: dict[str, Any]) -> None:
    lib = ffi.load_runtime(ffi_env["dll_dir"])
    assert lib is ffi_env["lib"]
    # _bind declared the signatures the runtime calls.
    assert lib.llama_tokenize.argtypes is not None
    assert lib.llama_get_embeddings_seq.restype is not None
    # The backend loader got the explicit directory (bytes).
    ffi_env["ggml_calls"].assert_called_once_with(ffi_env["dll_dir"].encode())


def test_load_runtime_preloads_present_cuda_runtime_dlls(
    ffi_env: dict[str, Any],
) -> None:
    dll_dir = Path(ffi_env["dll_dir"])
    dll_dir.mkdir(parents=True, exist_ok=True)
    (dll_dir / "cudart64_13.dll").write_bytes(b"mz")
    (dll_dir / "cublas64_13.dll").write_bytes(b"mz")
    ffi.load_runtime(ffi_env["dll_dir"])
    preloaded = [p for p in ffi_env["cdll_paths"] if "cudart64_13" in p or "cublas64_13" in p]
    assert len(preloaded) == 2


def test_runtime_init_happy_path_packs_the_context_params(
    ffi_env: dict[str, Any],
) -> None:
    runtime = _runtime(ffi_env)
    lib = ffi_env["lib"]
    assert runtime.n_embd == _N_EMBD
    ctx = lib.ctx_params
    assert ctx.pooling_type == ffi._POOLING_LAST
    assert ctx.embeddings is True
    assert ctx.n_seq_max == 1
    model = lib.model_params
    assert model.n_gpu_layers == 999
    lib.llama_init_from_model.assert_called_once_with(_MODEL, ctx)


def test_runtime_init_fails_when_model_load_returns_null(
    ffi_env: dict[str, Any],
) -> None:
    ffi_env["lib"].llama_model_load_from_file = MagicMock(return_value=None)
    with pytest.raises(RuntimeError, match="failed to load"):
        _runtime(ffi_env)


def test_runtime_init_fails_when_context_init_returns_null(
    ffi_env: dict[str, Any],
) -> None:
    lib = ffi_env["lib"]
    lib.llama_init_from_model = MagicMock(return_value=None)
    with pytest.raises(RuntimeError, match="context init failed"):
        _runtime(ffi_env)
    lib.llama_model_free.assert_called_once_with(_MODEL)


def test_embed_returns_n_embd_floats(ffi_env: dict[str, Any]) -> None:
    lib = ffi_env["lib"]
    lib.llama_get_memory = MagicMock(return_value=_MEM)
    pooled = FakeEmbeddings([0.5, 0.25, 0.125, 0.0625])
    lib.llama_get_embeddings_seq = MagicMock(return_value=pooled)
    runtime = _runtime(ffi_env)
    vector = runtime.embed("hello world", add_eos=True)
    assert vector == [0.5, 0.25, 0.125, 0.0625]
    # EOS reachability rides add_special; parse_special stays plain.
    args = lib.llama_tokenize.call_args
    assert args.args[5] is True and args.args[6] is False
    lib.llama_memory_seq_rm.assert_called_once_with(_MEM, 0, -1, -1)
    lib.llama_batch_ext_free.assert_called_once_with(_BATCH)
    lib.llama_process.assert_called_once_with(_CTX, ffi._PROCESS_DECODE, _BATCH)


def test_embed_skips_memory_reset_when_memory_is_null(
    ffi_env: dict[str, Any],
) -> None:
    lib = ffi_env["lib"]
    lib.llama_get_memory = MagicMock(return_value=None)
    lib.llama_get_embeddings_seq = MagicMock(return_value=FakeEmbeddings([0.0, 0.0, 0.0, 0.0]))
    runtime = _runtime(ffi_env)
    runtime.embed("text", add_eos=True)
    lib.llama_memory_seq_rm.assert_not_called()


def test_embed_raises_on_tokenize_failure(ffi_env: dict[str, Any]) -> None:
    lib = ffi_env["lib"]
    lib.llama_tokenize = MagicMock(return_value=-25)
    runtime = _runtime(ffi_env)
    with pytest.raises(RuntimeError, match="tokenize returned -25"):
        runtime.embed("text", add_eos=True)


def test_embed_raises_when_batch_init_fails(ffi_env: dict[str, Any]) -> None:
    lib = ffi_env["lib"]
    lib.llama_batch_ext_init = MagicMock(return_value=None)
    runtime = _runtime(ffi_env)
    with pytest.raises(RuntimeError, match="batch init failed"):
        runtime.embed("text", add_eos=True)


def test_embed_raises_when_add_token_rejects(ffi_env: dict[str, Any]) -> None:
    lib = ffi_env["lib"]
    lib.llama_batch_ext_add_token = MagicMock(return_value=-2)
    runtime = _runtime(ffi_env)
    with pytest.raises(RuntimeError, match="batch add failed"):
        runtime.embed("text", add_eos=True)


def test_embed_raises_when_process_fails(ffi_env: dict[str, Any]) -> None:
    lib = ffi_env["lib"]
    lib.llama_process = MagicMock(return_value=2)
    runtime = _runtime(ffi_env)
    with pytest.raises(RuntimeError, match="process returned 2"):
        runtime.embed("text", add_eos=True)


def test_embed_raises_when_embeddings_are_missing(
    ffi_env: dict[str, Any],
) -> None:
    runtime = _runtime(ffi_env)
    with pytest.raises(RuntimeError, match="no pooled embedding"):
        runtime.embed("text", add_eos=True)


def test_close_releases_ctx_and_model_then_tolerates_recalls(
    ffi_env: dict[str, Any],
) -> None:
    lib = ffi_env["lib"]
    runtime = _runtime(ffi_env)
    runtime.close()
    lib.llama_free.assert_called_once_with(_CTX)
    lib.llama_model_free.assert_called_once_with(_MODEL)
    runtime.close()
    lib.llama_free.assert_called_once_with(_CTX)
