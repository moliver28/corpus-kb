"""The fused VRAM scan kernel definition (design §14, issue #809).

The CUDA source and the launch geometry in one place: the probe trial
(``_setup/probe/kernel_trial_gpu``) measures EXACTLY this kernel and the
runtime (``kernels/arena_vram``) ships it, so evidence and runtime
cannot drift apart (zero-drift rule 2). One warp per row, coalesced
column reads, a shuffle reduction, then the row scale. Weights stay
int8; the query and the accumulate stay float (the trial's winning
shape). Data only — nothing here imports cupy.
"""

from __future__ import annotations

#: The CUDA source; the entry point name is pinned by both callers.
SCAN_KERNEL_SOURCE = r"""
extern "C" __global__
void scan_i8_f32q(const signed char* m, const float* scales, const float* q,
                  int rows, int dims, float* scores)
{
    int warps_per_block = blockDim.x / 32;
    int row = blockIdx.x * warps_per_block + (threadIdx.x / 32);
    int lane = threadIdx.x % 32;
    if (row >= rows) return;
    const signed char* prow = m + (size_t)row * dims;
    float acc = 0.0f;
    for (int j = lane; j < dims; j += 32) {
        acc = fmaf((float)prow[j], q[j], acc);
    }
    for (int off = 16; off > 0; off >>= 1) {
        acc += __shfl_down_sync(0xffffffff, acc, off);
    }
    if (lane == 0) {
        scores[row] = acc * scales[row];
    }
}
"""

#: The kernel's CUDA entry point name.
KERNEL_NAME = "scan_i8_f32q"

#: The threads per block the trial validated (8 warps).
BLOCK_THREADS = 256
