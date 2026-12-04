"""Tokenizer + encoder plumbing for the late-chunking document path (W2-c).

One place for the forward-pass mechanics: the full-document tokenization
(char offsets for span mapping), token counting for the macro-split, and
the per-window forward whose hidden states stay a torch 2-D view (the
``pooling.py`` hot path — no full-matrix ``.tolist()``). Inputs move to
the selected device; the document window never truncates silently beyond
``MAX_MACRO_TOKENS``.
"""

from __future__ import annotations

from typing import cast

from corpus_kb.rag.embedders._latechunk_types import (
    AutoModelLike,
    OffsetMappingTensor,
    TokenizerLike,
    TokenStates,
    TorchModule,
)
from corpus_kb.rag.embedders.late_chunk_core import CHARS_PER_TOKEN, MAX_MACRO_TOKENS
from corpus_kb.rag.embedders.pooling import WindowStates, as_window_states


class DocumentEncoder:
    """The tokenizer/encoder pair behind ``LateChunkEmbedder``."""

    def __init__(
        self,
        tokenizer: TokenizerLike,
        encoder: AutoModelLike,
        torch: TorchModule,
        device: str,
    ) -> None:
        self._tokenizer = tokenizer
        self._encoder = encoder
        self._torch = torch
        self._device = device
        self.forward_calls = 0

    def count_tokens(self, text: str) -> int:
        """Token count of one turn (macro-split planning; specials excluded)."""
        encoded = self._tokenizer(
            [text],
            return_tensors="pt",
            padding=False,
            truncation=True,
            max_length=MAX_MACRO_TOKENS,
            add_special_tokens=False,
        )
        return len(encoded["input_ids"].tolist()[0])

    def tokenize_document(self, document_text: str) -> tuple[list[tuple[int, int]] | None, int]:
        """The ONE full-document tokenization: (char offsets | None, token count).

        add_special_tokens=False keeps offset mappings clean (no (0,0)
        special markers); the per-window forwards re-add specials. Offsets
        come back None when the tokenizer cannot serve them (slow
        tokenizers raise ValueError; non-HF doubles raise TypeError) and
        callers apply the chars/4 heuristic consistently for both mapping
        and windows.
        """
        if not document_text:
            return None, 0
        try:
            encoded = self._tokenizer(
                [document_text],
                return_tensors="pt",
                padding=False,
                truncation=False,
                add_special_tokens=False,
                return_offsets_mapping=True,
            )
        except (TypeError, ValueError):
            return None, max(1, len(document_text) // CHARS_PER_TOKEN)
        raw_offsets = encoded.get("offset_mapping")
        if raw_offsets is None:
            # No offsets: mapping falls back to chars/4 below — so window
            # PLANNING must use the same chars/4 estimate. Returning the real
            # token count here would slice windows past the end of the
            # document for token-dense text (CJK) while still labeling the
            # vectors late-chunked.
            return None, max(1, len(document_text) // CHARS_PER_TOKEN)
        # transformers serves offset mappings as a tensor (5.x) or nested
        # lists (4.x); both flatten to plain int pairs here.
        mapped = (
            cast(OffsetMappingTensor, raw_offsets).tolist()
            if hasattr(raw_offsets, "tolist")
            else cast("list[list[tuple[int, int]]]", raw_offsets)
        )
        mappings = [(int(start), int(end)) for start, end in mapped[0]]
        n_tokens = len(encoded["input_ids"].tolist()[0])
        return mappings, n_tokens

    def forward_window(self, text: str) -> WindowStates:
        """Forward one window; states stay a torch 2-D view (no tolist).

        The pre-W2-c path returned the full hidden matrix as Python rows —
        that seq_len x hidden ``.tolist()`` was the pooling stage's
        dominant cost (W0 probe 7). The view cut to seq_len keeps pooling
        on-device.
        """
        hidden, seq_len = self.forward_hidden(text)
        return as_window_states(hidden, seq_len)

    def forward_hidden(self, text: str) -> tuple[TokenStates, int]:
        """One forward pass; inputs and model live on the selected device."""
        self.forward_calls += 1
        encoded = self._tokenizer(
            [text],
            return_tensors="pt",
            padding=False,
            truncation=True,
            max_length=MAX_MACRO_TOKENS,
        )
        seq_len = len(encoded["input_ids"].tolist()[0])
        with self._torch.no_grad():
            output = self._encoder(
                input_ids=encoded["input_ids"].to(self._device),
                attention_mask=encoded["attention_mask"].to(self._device),
            )
        return output.last_hidden_state, seq_len


__all__ = ["DocumentEncoder"]
