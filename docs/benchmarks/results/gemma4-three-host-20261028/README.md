# Gemma 4 E2B/E4B on AMD 395+, Mac mini M4, and MacBook M3 Max

Date: 2026-10-28. Benchmark: Bunker v3, 20 cases; scores re-evaluated with the
versioned v3.1 semantic rubric. These are local inference measurements, not a
public leaderboard or a hardware-only benchmark.

| Model / GGUF | Host | Runs | v3.1 capability mean (range) | Critical failures per run | Mean full-run latency | Effective completion rate |
|---|---|---:|---:|---:|---:|---:|
| Gemma 4 E2B Q4_K_M | AMD Ryzen AI Max+ 395 / Vulkan | 1 | 74.10% | 18 | 36.34 s | 100.39 tok/s |
| Gemma 4 E2B Q4_K_M | MacBook Pro M3 Max / 128 GB / Metal | 3 | 75.09% (74.43–76.27%) | 15–16 | 57.18 s | 71.10 tok/s |
| Gemma 4 E2B Q4_K_M | Mac mini M4 / 16 GB / Metal | 3 | 75.04% (74.43–76.27%) | 15–16 | 90.70 s | 44.70 tok/s |
| Gemma 4 E4B Q6_K | AMD Ryzen AI Max+ 395 / Vulkan | 5 | 89.57% (89.09–90.01%) | 4–5 | 80.49 s | 43.26 tok/s |
| Gemma 4 E4B Q6_K | MacBook Pro M3 Max / 128 GB / Metal | 3 | 89.49% (89.40–89.68%) | 5 | 101.66 s | 35.10 tok/s |
| Gemma 4 E4B Q6_K | Mac mini M4 / 16 GB / Metal | 3 | 89.49% (89.40–89.68%) | 5 | 176.89 s | 20.02 tok/s |

The AMD rows come from the published [v3.1 rescore](../../BUNKER_BENCHMARK_V3_1_RESCORE_20261027.md),
using its representative full-GPU E2B run and verified E4B Q6 cohort. The Mac
rows were run for this comparison. Exact GGUF SHA-256 hashes were checked on
all three hosts:

- E2B Q4_K_M: `ac0069ebccd39925d836f24a88c0f0c858d20578c29b21ab7cedce66ee576845`
- E4B Q6_K: `fd83f3ef44d22e00ff0f638753dde9a66a83e8ccf79c11024f47d383c489531b`

## Method and interpretation

- All Mac runs used `llama.cpp` b8990 (`660b1b4bd`), Metal full offload,
  `ctx_size=32768`, one parallel slot, flash attention, Jinja chat template,
  visible reasoning off, and Q8_0 K/V cache. Runner settings: temperature
  0.05, 8192 maximum output tokens, 600-second case timeout. No Mac run
  truncated. AMD used a Vulkan full-GPU runtime from its earlier benchmark
  wave; runtime/back-end versions and cache details are not fully matched.
- Capability is the macro mean of five tracks. Effective completion rate is
  output tokens divided by total non-streaming request time, including prompt
  processing and multi-step tool turns; it is **not** raw decoder speed.
- E2B accuracy is similar across all three machines, but AMD has only one
  representative full-GPU run. Do not interpret sub-1-point differences as a
  ranking. E4B accuracy is also effectively unchanged across hosts.
- The AMD runs were faster: about 1.57×/2.50× versus M3 Max/Mac mini for E2B,
  and 1.26×/2.20× for E4B. On the two Macs with the same runtime, M3 Max was
  1.59× faster than Mac mini for E2B and 1.74× for E4B.
- Moving from E2B Q4 to E4B Q6 added about 14.4 capability points on each Mac,
  particularly in agent execution and result validation, at about 1.78×
  (M3 Max) or 1.95× (Mac mini) the full-run time. This is a model **and**
  quantization change, not an isolated architecture-scaling experiment.
- Every configuration still had critical failures, so none passes the strict
  production-eligibility rule of this benchmark.

The four Mac raw-result files and their v3.1 audit JSON files are in this
directory. The original v3 outputs were not overwritten by the rescore.
