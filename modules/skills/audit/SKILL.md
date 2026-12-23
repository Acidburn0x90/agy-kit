---
name: audit
description: Run '/audit' (or '/audit quick' / '/audit <scope>') for a full-stack deterministic baseline + Depth-1 parallel specialist audit and wave-grouped Bug-to-Test handoff.
---

# Full-Stack System Audit (`/audit`)

Reusable 3-stage read-only audit workflow evaluating hooks, directives, memory pipelines, repositories, and Atlas vault integrity. **Read-only by default — never edit production files during `/audit`.**

## Stage 1 — Deterministic Baseline (0 LLM Tokens)
Run first:
```bash
{{XDG_BIN_HOME}}/agy-audit-baseline --json
```
If the user asked for **`/audit quick`** and all baseline checks pass, summarize the scorecard and stop here.

## Stage 2 — Depth-1 Parallel Specialist Fan-Out (Single Turn)
Launch **all 4 read-only subagents in parallel** in a single turn, requiring exact `file:line` citations:
1. **`security-auditor`** (`Role: "Security & Boundary Auditor"`): Audit `hooks.json`, `coord_guard.py`, `polkit_guard.py`, `vault_guard.py`, `token_guard.py`, `sandbox_agent.py`, symlink/path traversal handling, and `0700`/`0600` secret file boundaries.
2. **`code-reviewer`** (`Role: "Code, Concurrency & Simplicity Reviewer"`): Audit locking, error handling, atomic writes, and Ponytail deletions/stdlib simplifications.
3. **`test-engineer`** (`Role: "Proof-Ladder & Test Auditor"`): Identify Rung 1–4 coverage gaps, hollow/over-mocked tests, and missing boundary/race regression tests.
4. **`self`** (`Role: "Ops & Drift Auditor"`): Verify `GEMINI.md` / `AGENTS.md` / `hooks.json` / `systemd --user` alignment (`{{XDG_BIN_HOME}}/agy-drift-check --check`) and Atlas vault lint (`{{XDG_BIN_HOME}}/atlas-lint --strict {{ATLAS_DIR}}`).

## Stage 3 — Verified Wave-Grouped Handoff
1. Independently verify every `P0` and contested `P1` finding in source files.
2. Write a machine-executable Atlas L3 handoff note to `{{ATLAS_DIR}}/00-inbox/audit-remediation-handoff-<YYYY-MM-DD>.md` grouping items into disjoint waves (`Wave 1 P0` -> `Wave 2 P1` -> `Wave 3 P2`) with **Target (`file:line`)**, **Red Test First**, **Minimal Ponytail Fix**, and **Verify (`Exit 0`)**.
3. Confirm `{{XDG_BIN_HOME}}/atlas-lint --strict {{ATLAS_DIR}}` passes (`Exit 0`), and optionally trigger `{{XDG_BIN_HOME}}/agy-notify` if configured and `P0` defects were found.
