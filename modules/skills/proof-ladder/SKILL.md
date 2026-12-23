---
name: proof-ladder
description: Zero-hyperbole 4-Rung Proof Ladder standard for deep systems, OS/kernel drivers, assembly/SIMD, custom engines, low-level optimizations, hardware protocols, and academic research.
---

# Methodical 4-Rung Proof Ladder (`proof-ladder`)

Before designing, implementing, or optimizing any **driver, kernel, assembly/SIMD routine, custom engine, real-time network path, hardware protocol, or research system**:

1. **Read the canonical standard:**
   - Read `{{AGY_KIT_DATA_DIR}}/ref/proof-ladder-systems-standard.md`.
2. **Climb the 4-Rung Proof Ladder strictly in order (zero skipped rungs, zero hyperbole):**
   - **Rung 0 — Roofline & Baseline:** Define exact spec, compute hardware/algorithmic ceiling, and measure baseline first.
   - **Rung 1 — Atomic Invariants ("Prove 1+1"):** Write pure deterministic unit tests for bit-level framing, memory layouts, ABI/register contracts, and boundary inputs (`0`, `1`, `MAX`, `NaN`, empty, unaligned) before touching I/O or hardware.
   - **Rung 2 — Differential & Property Tests:** Compare fast/custom routines against a minimal scalar reference across seeded random + adversarial inputs; pass `ASan`/`UBSan`/`TSan` and backpressure tests.
   - **Rung 3 — Real Hardware / Protocol / Benchmark Integration:** Verify over real sockets, `/dev` nodes, `perf stat`, or `hyperfine`; report median + p99 and honest null results.
   - **Rung 4 — Permanent Regression Tests:** Red -> Verify Fail -> Minimal Green -> Refactor, gated via `tdd_gate.py` and `{{XDG_BIN_HOME}}/prove-it --verify` (`Exit 0`), with pinned seeds, flags, and raw artifacts for reproducibility.
3. **No Cosmetic Illusions:** Fix the actual network, memory, or algorithmic bottleneck rather than faking smooth behavior in the UI.
