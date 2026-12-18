"""ctypes FFI to a llama.cpp shared library (the in-process GGUF runtime).

Loads one embedding GGUF (last-token pooling) into this process. The
install probe records the build verdict in ``machine.json``; the config
names the runtime DLL directory and the model file. Nothing here imports
``duckdb`` or ``corpus_kb.storage`` (the kernels layering rule).

The CUDA runtime DLLs preload first. The backend loader resolves
dependencies with the plain search path, which misses the configured
directory, so without the preload only the CPU backend registers and
the lane loses its hardware.

Struct layouts transcribe ``include/llama.h`` from the release the
probe pins. Verified against llama.cpp b13435 on the dev box (Wave 4
A/B; see docs/research/perf-w4-llamacpp-reranker-repro.md).

LLAMA_CPP_FFI notes for readers:

- pooling LAST: the pooled vector is the last token's hidden state.
- process DECODE: qwen3-embedding is a decoder arch; encoder rerankers
  use the encode path instead (not wired on this embedder).
- the caller must allow the tokenizer to add EOS: qwen3-embedding pools
  the EOS position (the GGUF carries ``tokenizer.ggml.add_eos_token``).
"""

from __future__ import annotations

import ctypes
import os
from contextlib import suppress
from ctypes import POINTER, c_bool, c_char_p, c_float, c_int, c_int32, c_void_p
from pathlib import Path

from .embedder_llamacpp_params import ContextParams, ModelParams

# enum llama_pooling_type (llama.h)
_POOLING_LAST = 3
# enum llama_process_type (llama.h)
_PROCESS_DECODE = 1

# Ordered CUDA runtime names per major version. The preload is a no-op
# for names the directory does not carry (CPU or non-Windows installs).
_CUDA_PRELOAD = (
    "cudart64_13.dll",
    "cudart64_12.dll",
    "cublas64_13.dll",
    "cublas64_12.dll",
    "cublasLt64_13.dll",
    "cublasLt64_12.dll",
)

_LIBRARY_NAMES = {
    "win32": "llama.dll",
    "darwin": "libllama.dylib",
}
_DEFAULT_LIBRARY = "libllama.so"


def _library_name() -> str:
    import sys

    return _LIBRARY_NAMES.get(sys.platform, _DEFAULT_LIBRARY)


def _bind(lib: ctypes.CDLL) -> None:
    """Declare argtypes/restypes for every call the runtime makes."""
    lib.llama_backend_init.argtypes = []
    lib.llama_backend_init.restype = None
    lib.llama_model_default_params.argtypes = []
    lib.llama_model_default_params.restype = ModelParams
    lib.llama_context_default_params.argtypes = []
    lib.llama_context_default_params.restype = ContextParams
    lib.llama_model_load_from_file.argtypes = [c_char_p, ModelParams]
    lib.llama_model_load_from_file.restype = c_void_p
    lib.llama_model_free.argtypes = [c_void_p]
    lib.llama_model_free.restype = None
    lib.llama_init_from_model.argtypes = [c_void_p, ContextParams]
    lib.llama_init_from_model.restype = c_void_p
    lib.llama_free.argtypes = [c_void_p]
    lib.llama_free.restype = None
    lib.llama_model_get_vocab.argtypes = [c_void_p]
    lib.llama_model_get_vocab.restype = c_void_p
    lib.llama_model_n_embd.argtypes = [c_void_p]
    lib.llama_model_n_embd.restype = c_int32
    lib.llama_tokenize.argtypes = [
        c_void_p,
        c_char_p,
        c_int32,
        POINTER(c_int32),
        c_int32,
        c_bool,
        c_bool,
    ]
    lib.llama_tokenize.restype = c_int32
    lib.llama_batch_ext_init.argtypes = [c_void_p]
    lib.llama_batch_ext_init.restype = c_void_p
    lib.llama_batch_ext_free.argtypes = [c_void_p]
    lib.llama_batch_ext_free.restype = None
    lib.llama_batch_ext_add_token.argtypes = [c_void_p, c_int32, c_int32]
    lib.llama_batch_ext_add_token.restype = c_int32
    lib.llama_batch_ext_set_pos.argtypes = [c_void_p, c_int32, c_void_p]
    lib.llama_batch_ext_set_pos.restype = c_bool
    lib.llama_batch_ext_set_output_logits.argtypes = [c_void_p, c_int32, c_bool]
    lib.llama_batch_ext_set_output_logits.restype = c_bool
    lib.llama_process.argtypes = [c_void_p, c_int, c_void_p]
    lib.llama_process.restype = c_int32
    lib.llama_get_memory.argtypes = [c_void_p]
    lib.llama_get_memory.restype = c_void_p
    lib.llama_memory_seq_rm.argtypes = [c_void_p, c_int32, c_int32, c_int32]
    lib.llama_memory_seq_rm.restype = c_bool
    lib.llama_get_embeddings_seq.argtypes = [c_void_p, c_int32]
    lib.llama_get_embeddings_seq.restype = POINTER(c_float)


def load_runtime(dll_dir: str) -> ctypes.CDLL:
    """Load llama.dll (or the platform name) and register the backends."""
    directory = Path(dll_dir)
    if not directory.is_dir():
        raise FileNotFoundError(dll_dir)
    with suppress(AttributeError, OSError):
        os.add_dll_directory(dll_dir)
    for name in _CUDA_PRELOAD:
        path = directory / name
        if path.is_file():
            ctypes.CDLL(str(path), winmode=0x8)
    lib = ctypes.CDLL(str(directory / _library_name()), winmode=0x8)
    _bind(lib)
    ggml = ctypes.CDLL(str(directory / "ggml.dll"), winmode=0x8)
    # NULL scans the executable's directory, which carries no backends;
    # the explicit directory registers CUDA and the best CPU variant.
    ggml.ggml_backend_load_all_from_path.argtypes = [c_char_p]
    ggml.ggml_backend_load_all_from_path.restype = None
    ggml.ggml_backend_load_all_from_path(os.fsencode(dll_dir))
    return lib


class LlamaGgufRuntime:
    """One loaded GGUF; ``embed`` returns the last-token pooled vector."""

    def __init__(self, dll_dir: str, model_path: str, ctx_tokens: int = 2048) -> None:
        self._lib = load_runtime(dll_dir)
        lib = self._lib
        lib.llama_backend_init()
        model_params = lib.llama_model_default_params()
        model_params.n_gpu_layers = 999
        self._model = lib.llama_model_load_from_file(os.fsencode(model_path), model_params)
        if not self._model:
            raise RuntimeError(f"llama.cpp failed to load {model_path}")
        self.n_embd = int(lib.llama_model_n_embd(self._model))
        ctx = lib.llama_context_default_params()
        ctx.n_ctx = ctx_tokens
        ctx.n_batch = ctx_tokens
        ctx.n_ubatch = ctx_tokens
        ctx.n_seq_max = 1
        ctx.pooling_type = _POOLING_LAST
        ctx.embeddings = True
        self._ctx = lib.llama_init_from_model(self._model, ctx)
        if not self._ctx:
            lib.llama_model_free(self._model)
            raise RuntimeError("llama.cpp context init failed")
        self._vocab = lib.llama_model_get_vocab(self._model)

    def embed(self, text: str, add_eos: bool) -> list[float]:
        """Return the pooled vector for one text (caller supplies the prefix)."""
        data = text.encode("utf-8")
        cap = len(data) + 16
        buf = (c_int32 * cap)()
        count = self._lib.llama_tokenize(self._vocab, data, len(data), buf, cap, add_eos, False)
        if count <= 0:
            raise RuntimeError(f"llama.cpp tokenize returned {count}")
        mem = self._lib.llama_get_memory(self._ctx)
        if mem:
            self._lib.llama_memory_seq_rm(mem, 0, -1, -1)
        batch = self._lib.llama_batch_ext_init(self._ctx)
        if not batch:
            raise RuntimeError("llama.cpp batch init failed")
        try:
            pos = (c_int32 * count)(*range(count))
            for i in range(count):
                added = self._lib.llama_batch_ext_add_token(batch, 0, buf[i])
                if added < 0:
                    raise RuntimeError(f"llama.cpp batch add failed at {i}")
                self._lib.llama_batch_ext_set_pos(batch, i, ctypes.byref(pos, 4 * i))
                if i == count - 1:
                    self._lib.llama_batch_ext_set_output_logits(batch, i, True)
            rc = self._lib.llama_process(self._ctx, _PROCESS_DECODE, batch)
            if rc != 0:
                raise RuntimeError(f"llama.cpp process returned {rc}")
        finally:
            self._lib.llama_batch_ext_free(batch)
        pooled = self._lib.llama_get_embeddings_seq(self._ctx, 0)
        if not pooled:
            raise RuntimeError("llama.cpp produced no pooled embedding")
        return [pooled[i] for i in range(self.n_embd)]

    def close(self) -> None:
        if getattr(self, "_ctx", None):
            self._lib.llama_free(self._ctx)
            self._ctx = None
        if getattr(self, "_model", None):
            self._lib.llama_model_free(self._model)
            self._model = None
