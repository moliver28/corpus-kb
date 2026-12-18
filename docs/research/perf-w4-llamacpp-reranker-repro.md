# Wave 4 repro: the llama.cpp reranker setup defect

First record of the owner-reported symptoms (2026-12-17, dev box). The owner
saw a "buggy llama.cpp reranker setup" (issue #787; placeholder #739). No
symptom note existed before this one. This note reproduces the setup on the
current build, records exact commands, exact response bodies, and timings,
and states the root cause and the verdict that drives the Wave 4 A/B.

## Test box and builds

| Fact | Value |
|---|---|
| Box | Windows 11 x64, RTX 3080 12 GB, driver 621.47 (CUDA UMD 13.5) |
| Server | `llama-server` 1.2.0-dev build b13435 (commit `0c93da0d7`), CUDA 13.5 x64 zip |
| Reranker GGUF | `bge-reranker-v2-m3-Q8_0.gguf`, 635,676,416 bytes |
| GGUF sha256 | `a43c7c9b11a4c1517e5bf95151960e1621d1b72f7a493364b01e386cf1aaa1d3` |
| GGUF source | `gpustack/bge-reranker-v2-m3-GGUF` on Hugging Face; sha equals the LFS oid |
| Repo path | `rag/rerank_llamacpp.py` (HTTP client), `rag/reranker.py` (backend registry) |
| Repo commit | develop tip `981bad5b` |

The llama.cpp server README names `--embedding --pooling rank` or
`--reranking` as the rerank options. Build b13435 accepts `--rerank` and
`--reranking` as aliases.

## The setup that works

One daemon, one flag, one port:

```
llama-server -m bge-reranker-v2-m3-Q8_0.gguf --rerank -ngl 99 \
  --host 127.0.0.1 --port 8080 --ctx-size 4096
```

The repo path then returns true graded scores. `reranking.backend: "llamacpp"`
builds `LlamaCppReranker`. It posts ONE batch per `score()` call and maps
results back by `index`. Measured through the repo path, 30 realistic
~300-token candidates, warm, x50: p50 366.6 ms (min 357.9). One pair warm:
p50 26.7 ms. A full cache-hit call: 0.07 ms. Wrong `model` names are
accepted; the server echoes the name back.

## Defect 1: every setup mistake fails open and silent

The rerank endpoint only exists when the server runs with the rerank flag.
Without it, the same GGUF loads fine and answers `/v1/rerank` with:

```
HTTP 501
{"error":{"code":501,"message":"This server does not support reranking.
Start it with `--reranking`","type":"not_supported_error"}}
```

The repo client treats this as "backend unavailable". It logs ONE warning
and returns `None`. Search then falls open to the un-reranked RRF order.
The query still answers, so the setup looks healthy. The reranker just
never does anything.

Pointing `reranking.llamacpp_url` at Ollama fails the same way. Ollama has
no rerank endpoint:

```
HTTP 404
404 page not found
```

Ollama also refuses reranker GGUFs on its generate route (recorded in the
`rag/rerank_llamacpp.py` module docstring). So a reranker GGUF cannot run
through Ollama at all. Every one of these mistakes looks identical to the
caller: `None`, one log line, un-reranked results.

## Defect 2: the daemon-down degrade path pays a 2-second wait

With the daemon port closed, the fail-open path took 2050 ms before it
returned `None` (measured through the repo client, x1). This is the same
OS loopback-refuse wait the Wave 0b decomposition proved for embeds
(~2.03 s). The rerank client at `rag/rerank_llamacpp.py` sets one total
timeout (120 s default) and no connect timeout, so a down daemon taxes
every rerank-enabled query with the full refuse wait. A 404 from a
listening wrong server returns fast (14 ms); a closed port does not.

## Defect 3: the default backend scores one pair at a time and goes blind

The shipped default `reranking.backend` is null. Null builds
`OllamaReranker` (the qwen3 judgment scorer). Its `score()` loop at
`rag/reranker.py:210` makes one generate call PER candidate. With the
default `candidates: 100`, one rerank stage is 100 sequential HTTP
generates.

The default model tag `qwen3-reranker:4b` does not exist on the Ollama
registry. First call: 404, `None`, 73 ms. Later calls: memoized miss,
`None`, 0 ms (the fail-fast gate). So the default install never reranks.

Point the scorer at a pulled chat model (`qwen3:4b`) and both defects
appear at once. Three pairs took 14,178 ms total - 4.7 s per pair,
~472 s extrapolated at 100 candidates. And all three pairs scored
neutral: `think: false` does not stop the model from spending its 96-token
budget on chain-of-thought. The raw response starts
`"First, the user asks me to judge..."` and holds no bare verdict, so
`_parse_verdict` returns None (its conservative contract). Score-blind and
unusable at bench batch sizes.

## Root cause

Three layered causes, one user experience:

1. The rerank endpoint is flag-gated on a SEPARATE daemon the engine does
   not own, start, or probe. Any flag, port, or host mistake yields 501/404
   or a refuse wait, and the client's fail-open contract hides all three.
2. The client bounds the total request but not the connect phase, so the
   closed-port case pays the OS ~2 s refuse wait per call.
3. The default scorer path cannot work: its model tag is not pullable, and
   a pulled thinking chat model produces no parseable verdict at
   GENERATIVE_JUDGMENT_TOKENS = 96 while paying ~4.7 s per pair
   sequentially.

The protocol itself is NOT the defect. Against build b13435 the field
shape (`results[].index` / `results[].relevance_score`) matches
`rag/rerank_llamacpp.py` parsing, and batching is already one POST per
call.

## Verdict this note drives

- The llamacpp daemon path is correct but operationally fragile: it needs
  a hand-run daemon, and every setup failure degrades silently.
- The default generative path must stay a fallback only. It is slow and
  score-blind on thinking models.
- Wave 4 must measure daemon vs in-process on this box (the Stage B A/B),
  because the daemon's CUDA speed (366.6 ms per 30 candidates) is the
  number an in-process runtime must beat by 2x to justify the swap.
- Independently of the A/B verdict, the rerank client should bound its
  connect phase so a down daemon does not tax queries with the ~2 s
  refuse wait (the same fix class the owner approved for embeds,
  connect = 0.25 s at `rag/embedder.py:142`).

## Stage B A/B record (2026-12-17, same box)

The probe route: `llama-cpp-python` ships no Windows wheel for Python
3.11 (PyPI carries an sdist whose build fails; the abetlen wheel index
lists no cp311 win64 asset), so the cheap wheel probe is closed on
Windows. The compiled shared-lib binding is the route that remains, and
it is the shippable shape: ctypes against the SAME llama.cpp build
family as the daemon (b13435), hash-pinnable by the install probe (D10).
It rides the public C API only: pooling LAST for embeddings, the encode
path for the encoder reranker, pooling RANK for its scores.

Two binding findings cost a wrong answer first; both are recorded so
the next probe skips them:

1. Backend registration. The ggml backend loader resolves
   `ggml-cuda.dll` dependencies with the plain search path, which
   misses the DLL's own directory. CUDA never registered (one device,
   CPU speed: 17.3 s per 30-candidate rerank call). The fix is to
   preload the CUDA runtime DLLs before backend registration.
2. EOS pooling. qwen3-embedding pools the EOS token position, and the
   GGUF carries `tokenizer.ggml.add_eos_token = true`. Without the EOS
   append the vector cosine against the daemon was 0.38. With it, the
   binding matches the daemon at 0.9993 - exactly the daemon-to-daemon
   agreement between Ollama and llama-server on identical input.

### Measured cells (x50 warm p50; cold loads recorded apart)

| Lane (30 real ~300-token candidates / 1 query) | Daemon | In-process | Ratio | Verdict |
|---|---|---|---|---|
| Rerank, 30-doc batch | 387.2 ms | 341.9 ms | 1.13x | NO-GO (gate 2x) |
| Rerank, 1 pair | 30.0 ms | 11.4 ms | 2.63x | batch shape governs |
| Embed, query | 128.7 ms (Ollama) | 13.4 ms | 9.6x | GO |
| Embed, cold load | 5,826-11,249 ms (plan 0b) | 1,026.7 ms | ~6-11x | GO |

Correctness gates: rerank scores match the daemon within 0.89% relative
(order identical); embed cosine 0.999256 at 2560 dims with the prefix
byte-exact. A CPU fallback rerank call costs 17.3 s, so the in-process
lane REQUIRES the CUDA verdict from the install probe.

### Stage verdicts

- Rerank lane: NO-GO on this box. Both arms pay the same GPU compute;
  the daemon adds little at batch sizes, so the 2x gate cannot close.
  Issue #787 stays deferred; the qwen3 judgment scorer stays a fallback
  backend.
- Embed lane: GO. Shipped as the `embedding.provider: "llamacpp"`
  seam (opt-in), with the runtime verdict recorded in `machine.json`
  (presence-based, fixed order: metal / cuda / vulkan / cpu) and doctor
  reporting the file presence. The default provider stays "ollama":
  the eval gate owns the default flip (perf-program owner ruling).
- Defect 2 fix: both rerank clients now bound the connect phase at
  0.25 s (`RERANK_CONNECT_SECONDS` in `rag/rerank_settings.py`),
  mirroring the owner-approved query-embed bound. A down daemon now
  degrades in about a quarter second, not two seconds.

## Sources

- llama.cpp server README (rerank endpoint + flags):
  <https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md>
- llama.cpp release b13435 (Windows CUDA 13.5 x64 zip):
  <https://github.com/ggml-org/llama.cpp/releases/tag/b13435>
- Reranker GGUF: <https://huggingface.co/gpustack/bge-reranker-v2-m3-GGUF>
