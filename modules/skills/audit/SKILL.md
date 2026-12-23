---
name: audit
description: Run '/audit' (or '/audit quick' / '/audit <scope>') for a full-stack deterministic baseline + Depth-1 parallel specialist audit and wave-grouped Bug-to-Test handoff.
---

# Full-Stack System Audit (`/audit` — Bounded Self-Improving Audit Loop)

Reusable 4-stage read-only audit workflow evaluating hooks, directives, memory pipelines, repositories, and Atlas vault integrity with deterministic `<5s` checks, persistent freshness/trend ledgers, optional notifications, and a human-gated research-to-test loop. **Read-only by default — never edit production files or auto-commit tests during `/audit`.**

## Stage 1 — Deterministic Baseline (0 LLM Guesses)
Run first in a single call:
```bash
{{XDG_BIN_HOME}}/agy-audit-baseline --write-baseline --json
```
- **Fast Incremental Runs (`--diff-since`):** Use `--diff-since last`, `--diff-since 2h`, or `--diff-since HEAD~1` for targeted checks covering changed domains plus always-on security invariants (`hooks-matchers`, `unit-secret-perms`, `privacy-boundary`).
- **State Ledgers (`$XDG_STATE_HOME/agy-audit/`, `0700` dir / `0600` files):** Track `audit_history.jsonl` (regressions/recoveries) and `audit_freshness.json` (`pass|warn|fail|stale|unreachable|staged`, Proof Rung `R0`–`R4`).
- If the user asked for **`/audit quick`** and all baseline checks pass, summarize the scorecard and stop here.

## Stage 2 — Depth-1 Parallel Specialist Fan-Out (Single Turn)
Launch **all 4 read-only subagents in parallel** in a single turn (never Depth 2 prose chains), requiring exact `file:line` citations:
1. **`security-auditor`** (`Role: "Security & Boundary Auditor"`): Audit `hooks.json`, `coord_guard.py`, `polkit_guard.py`, `vault_guard.py`, `token_guard.py`, `cmd_token_guard.py`, `sandbox_agent.py`, symlink/path traversal handling, and `0700`/`0600` secret file boundaries.
2. **`code-reviewer`** (`Role: "Code, Concurrency & Simplicity Reviewer"`): Audit locking, error handling, atomic writes, and Ponytail deletions/stdlib simplifications.
3. **`test-engineer`** (`Role: "Proof-Ladder & Test Auditor"`): Identify Rung 1–4 coverage gaps (`<R2` targets), hollow/over-mocked tests, and missing boundary/race regression tests.
4. **`self`** (`Role: "Ops & Drift Auditor"`): Verify `GEMINI.md` / `AGENTS.md` / `hooks.json` / `systemd --user` alignment (`{{XDG_BIN_HOME}}/agy-drift-check --check`) and Atlas vault lint (`{{XDG_BIN_HOME}}/atlas-lint --strict {{ATLAS_DIR}}`).

## Stage 3 — Lead Cross-Check & Verified Wave-Grouped Handoff
1. Independently verify every `P0` and contested `P1` finding directly in source files (never copy unverified subagent claims).
2. Output a concise **Scorecard** + **Freshness Summary** + **Ranked `P0 / P1 / P2` Remediation Table** + **Delete/Simplify list**.
3. Write a machine-executable Atlas L3 handoff note to `{{ATLAS_DIR}}/00-inbox/audit-remediation-handoff-<YYYY-MM-DD>.md`:
   - Valid Atlas L3 frontmatter (`status: active`, `private: false`, `parents: ["[[00-ATLAS|Atlas]]"]`, `summary <= 180 chars`).
   - Group items into disjoint waves (`Wave 1 P0` -> `Wave 2 P1` -> `Wave 3 P2`) using `- [ ]` / `### [ ]` / `### [x]` with **Target (`file:line`)**, **Verified Defect**, **Red Test First**, **Minimal Ponytail Fix**, **Promote to `agy-audit-baseline`: Yes/No**, and **Verify (`Exit 0`)**.
   - End with `## Dismissed / Already Mitigated` and `## Global Hard Guardrails`.
4. Confirm `{{XDG_BIN_HOME}}/atlas-lint --strict {{ATLAS_DIR}}` passes (`Exit 0`), and optionally trigger `{{XDG_BIN_HOME}}/agy-notify` if configured and `P0` defects or regressions were found.

## Stage 4 — Bounded Research → Test → Audit Loop (Mandatory Human Promotion Gate)
1. **Rate-Limited Research Queueing (`--queue-research`):** When freshness checks flag stale/degraded targets or `<R2` Proof-Ladder coverage, enqueue at most `1` targeted `research-rs` query per 24h (`human_gate_required: true`).
2. **Verified L3 Dossier → `{{ATLAS_DIR}}/00-inbox/ldr-action-queue.md`:** Background research compiles source-verified hardening/test proposals into Markdown.
3. **Human Promotion Gate (NEVER Auto-Commit Tests):**
   - Proposed checks remain inert Markdown proposals in `{{ATLAS_DIR}}/00-inbox/ldr-action-queue.md` until a human reviews and explicitly approves promotion in `/hq`.
   - **NEVER** auto-generate, auto-promote, or auto-commit runnable tests directly from automated research or daemon output.
   - Only after human approval does a fresh remediation worker convert an approved proposal into a deterministic **Red → Verify Fail → Green** check.
