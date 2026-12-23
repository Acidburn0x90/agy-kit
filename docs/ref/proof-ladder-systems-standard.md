# Methodical 4-Rung Proof Ladder Standard

Authoritative engineering standard for **custom engines, OS/kernel drivers, assembly/SIMD kernels, hardware/embedded protocols, high-performance networking, and academic research collaboration**.

**Core Principle:** *Zero hyperbole, zero skipped rungs, zero cosmetic illusions.* Never fake a capability in UI or benchmarks. Start by proving `1 + 1` with deterministic unit tests and climb upward only on verified measurements.

---

## Rung 0 — Problem Statement, Physical Roofline & Baseline Measurement
Before writing optimized code:
1. **Exact Specification:** Define inputs, outputs, invariants, failure modes, and acceptance gates (p50/p99 latency, throughput, memory ceiling, numerical tolerance).
2. **Physical / Mathematical Roofline:** Compute the real hardware or algorithmic ceiling (DRAM/VRAM bandwidth, PCIe lane rate, CPU IPC, syscall/IRQ overhead, MTU/RTT, or Big-O lower bound).
3. **Measured Baseline:** Capture reproducible baseline telemetry first (`hyperfine`, `perf stat`, `nvidia-smi`, oscilloscope/multimeter). Never optimize blind.

---

## Rung 1 — Atomic Invariants ("Prove 1+1")
Pure, deterministic, zero-I/O unit tests proving foundational correctness before touching hardware, sockets, or threads:
- **Bit-level & wire framing:** Exact byte sequences, endianness, alignment, struct padding, bitmasks, and checksums.
- **ABI & register contracts:** Calling conventions, callee-saved registers, stack alignment, and SIMD lane masks.
- **Boundary & degenerate inputs:** `0`, `1`, `MAX`, `MIN`, `NaN`, `±Inf`, `-0.0`, empty buffers, 1-byte buffers, unaligned slices, and UTF-8 multi-byte boundaries.
- **State-machine transitions:** Every valid transition and every error transition explicitly asserted.

---

## Rung 2 — Differential, Property & Fuzz Verification
Prove the fast or custom implementation matches an obviously-correct scalar reference:
- **Differential testing:** Run custom assembly/SIMD/GPU/lock-free code side-by-side against a minimal reference across seeded random + adversarial boundary inputs.
- **Sanitizers & concurrency proofs:** Pass `-fsanitize=address,undefined` (`ASan`/`UBSan`), `-fsanitize=thread` (`TSan`), and bounded fuzzing in `/tmp` (`<= 60s` timeout).
- **Backpressure & resource bounds:** Prove bounded queues, zero memory leaks, and clean degradation under slow consumers or fault injection.

---

## Rung 3 — Real Hardware, Protocol & Benchmark Integration
Never claim a speedup or protocol fix from mocks alone:
- **Real transport / device verification:** Test over real TCP/UDP sockets, `/dev` nodes, serial/GPIO buses, or GPU kernels.
- **Real instrumentation:** Measure with `perf stat`, `hyperfine` (warmup + multi-run median/stddev), GPU profilers, or bench test equipment.
- **Honest reporting:** Report exact hardware, compiler flags, commit SHA, median + p99 latency, and null/negative results without cherry-picking.

---

## Rung 4 — Every Bug Becomes a Permanent Regression Test
- **Mandatory Red -> Verify Fail -> Minimal Ponytail Green -> Refactor:** No defect is closed until an automated test fails without the fix and passes with it.
- **Automated Gates:** Enforce `tdd_gate.py` (`.tdd-gate` / `AGY_TDD_GATE=1`) and `prove-it --verify` (`Exit 0`).
- **Reproducibility:** Pin RNG seeds, compiler flags, dataset SHA-256 digests, and persist raw CSV/JSON benchmark outputs alongside analysis scripts.
