# Wave 5 trial: compiled kernels on the dev box

The design's step-5 gate (2026-12-11 ruling): a compiled kernel row
ships only when the install trial shows at least 2x on the machine
being installed, and nothing unmeasured ships as a default. This note
is that trial for the dev box. The harness ran under
`.zcode/scratch/kernel-w5/` (source ships there; nothing compiled
entered the repo tree). The probe now carries the same trial rows, so
the next machine runs its own trial at install time.

## Test box and trial shape

| Fact | Value |
|---|---|
| Box | Windows 11 x64, i5-12600K (10 cores, AVX2 yes, AVX-512 no), 31.7 GB DDR5-4800 |
| GPU | NVIDIA GeForce RTX 3080 12 GB (nvidia-smi), driver 621.47 (CUDA UMD 13.5) |
| Arena scale | 106,000 x 2560 float32 (1,085 MB); int8 copy 271 MB |
| Matrix | distinct normals, seed 106000 (the arena_gate recipe); rows unit-normalized |
| Warm cells | p50 over 128 warm calls, one fixed query; cold costs recorded apart |
| Large pages | `SeLockMemoryPrivilege` state: **absent** (`whoami /priv`) — trial skipped, row stays for machines that hold the privilege |
| macOS Accelerate | recorded, not measured (macOS-only row; honest skip here) |

The kernel rows are model-independent (owner parity ruling), so one
number story covers model-up and degraded: the arena op does not run in
degraded mode, and the embedder is not on the op path.

## Row 1 — AVX2 int8 kernel, CPU (GO)

Toolchain pick: numba 0.68 (LLVM AVX2) cleared the gate in the first
cheap trial, so Cython and Rust were not needed (design line 325
order). The kernel is the weights-only int8 GEMV: per-row symmetric
int8 weights (scale = max/127), float query, float accumulate, then
the row scale. Two int8 variants were measured; the weights-only one
wins on both speed and accuracy.

| Cell | p50 | Notes |
|---|---|---|
| Arena end-to-end read (current binding) | 18.5–18.8 ms | matches the recorded 18.1 ms physics |
| BLAS float32 scan + argpartition (the op) | 17.8–18.5 ms | the gate's baseline |
| int8 x int8 kernel (both sides quantized) | 6.53–6.58 ms | 2.7–2.8x |
| int8 weights x float query kernel | 5.08 ms | **3.65x** |

Pass stability (D4): the int8xint8 ratio moved 2.73 to 2.82 between
passes; both clear 2x. The int8xf32 shape cleared the gate on every
pass of the final harness: 3.65x, then 3.65x and 3.67x (passes 3 and
4), and the probe's own trial recorded 3.58x for both passes (p50
5.03-5.06 ms at full scale, 16 threads). The recorded binding on this
box is `numba_int8_avx2` with margin 3.58 in `kernel_bindings.json`.

Thread sweep (numba, same op): 1 thread 32.5 ms, 4 threads 10.1 ms,
8 threads 8.1 ms, 16 threads 5.9–6.5 ms. The kernel runs at numba's
default width (the OS CPU count).

Accuracy cost (256-query pool: 32 stored rows, 224 seeded normals;
ground truth = float32 BLAS top-10):

| Variant | recall@10 min | recall@10 mean | max score delta |
|---|---|---|---|
| int8 x int8 | 0.8 (stored 0.9) | 0.972 | 8.2e-04 |
| int8 weights x float query | 0.9 (stored 0.9) | 0.978 | 6.1e-04 |

Read that cost plainly: about 2% of queries swap one row inside the
top-10 on random-normal queries, and scores move up to 6e-04 versus
the float32 scan. The arena arm keeps its honest envelope keys, but on
a machine where this binding activates, its scores are the quantized
kernel's. The SQL arm stays the exact reference. The probe records the
win only at full trial scale; the binding activates only through
`kernel_bindings.json` on machines whose trial proved it.

Cold costs: numba JIT compile 469–570 ms (first call, cached after),
first arena read 77–85 ms (page-in).

## Row 2 — VRAM-resident fused scan+top-k, GPU (GO with threshold)

The matrix lived in VRAM as int8 (271 MB) plus per-row scales; one
fused scan kernel (warp per row, shuffle reduction) plus a device
top-k answered with no PCIe on the query path. CuPy 13.4 RawKernel
(NVRTC) compiled the kernel; no CUDA toolkit is on the box.

| Cell | p50 | Notes |
|---|---|---|
| Scan kernel, per-call sync | 0.332–0.335 ms | 271 MB at ~810 GB/s — the card's VRAM bandwidth |
| Scan, 64-launch burst / 64 | 0.32 ms | launch overhead hides in steady state |
| Full op: scan + device top-k + 10-row D2H | 0.93–0.94 ms | 20x per read vs the BLAS op |
| NVRTC compile (cold) | 113–117 ms | |
| Pinned upload, 271 MB (cold) | 19–23 ms | per epoch |
| CPU quantize, 106k x 2560 (per epoch) | 1263–1594 ms | the residency fixed cost that matters |

End-to-end cycle (the design's gate): CPU side = derive + reads at
18.8 ms; GPU side = derive + quantize + upload + reads at 0.93 ms.
Both sides pay the same derive (recorded 5.3–6.6 s; 6.0 s midpoint as
the constant input). The ratio crosses 2x at about **800 reads per
epoch** (measured 2.52–2.62x at 800; 3.97–4.11x at 1600; 0.91x at 50;
1.02x at 100). Below that interval the CPU-side quantize dominates and
the row loses.

Verdict: the row clears the amortized-residency gate on this box, and
the probe records it as evidence. The residency runtime itself (upload
lifecycle, invalidation against catch-up/compaction, VRAM budget
across tenants) is a later wave; until it lands, the recorded
`vram_int8_fused` variant keeps the BLAS default running with a log
line (the reader's drift contract). Accuracy matches Row 1's int8
arithmetic (same math on the GPU: recall@10 min 0.9, delta 6.1e-04).

## Row 3 — large pages (NO GO on this box)

`SeLockMemoryPrivilege` is absent, so Windows will not grant large-page
mappings to this process. The probe's `pages.large_pages` row records
the state honestly and the trial was skipped, as the task order allows.
The row stays in the catalogue for machines that hold the privilege.

## What ships (this PR)

- `kernels/arena_scan_int8.py` — the winning kernel (source only; numba
  compiles on the machine, per the design's "source + build recipe").
- The `kernels` optional extra (`numba>=0.68`, BSD-2-Clause; base lock
  untouched; `uv.lock` regenerated with the pinned uv 0.12.21; the
  standalone extra does not enter the license lock).
- Probe trial rows (`trials.vector_scan`) with the two-pass, full-scale
  rule; the resolver (`_setup/probe/scan_rule.py`) names the winner only
  on full-scale evidence; smoke scale cannot move a binding.
- Reader: `numba_int8_avx2` dispatches to the kernel when its derived
  copy exists; `vram_int8_fused` is recognized and waits for its
  runtime; anything else re-derives to the BLAS default.
- Derive writes the int8 kernel copy only where the binding won.
- `kernel-bindings` gate fixtures extended (known variants reach the
  runtime; junk still re-derives). No new CI gate: the trial is
  machine-relative evidence, like the arena gate's advisory timing.

## Re-run recipe

```bash
py -V:Astral/CPython3.11.15 -m venv .zcode/scratch/kernel-w5/venv
.zcode/scratch/kernel-w5/venv/Scripts/python -m pip install numpy==2.4.6 numba cupy-cuda12x==13.4.0 nvidia-cuda-nvrtc-cu12
.zcode/scratch/kernel-w5/venv/Scripts/python -I .zcode/scratch/kernel-w5/gen_data.py
.zcode/scratch/kernel-w5/venv/Scripts/python -I .zcode/scratch/kernel-w5/bench_cpu.py 1
.zcode/scratch/kernel-w5/venv/Scripts/python -I .zcode/scratch/kernel-w5/bench_gpu.py 1
python -m corpus_kb._setup.probe   # full-scale trial + machine facts
```

The GPU trial needs the nvrtc DLL on the loader path; the probe row
skips honestly when cupy or the driver is absent.

## UNKNOWN

- Whether real corpus queries (text embeddings) hold recall at or above
  the 0.9 floor measured on random-normal queries; stored-vector
  queries scored the same 0.9 floor here.
- The true reads-per-epoch distribution on the owner box, which decides
  when the VRAM row's runtime should ship.
