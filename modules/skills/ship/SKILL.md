---
name: ship
description: Run '/ship' for parallel pre-launch fan-out (code-reviewer, security-auditor, test-engineer) and GO/NO-GO decision.
---

# Pre-Launch Parallel Fan-Out Orchestrator (`/ship`)

## Phase A — Parallel Subagent Fan-Out (Single Turn)
Inspect `git status` and `git diff --stat`. Invoke all three specialist subagents **in parallel in a single turn**:
1. **`code-reviewer`** (`Role: "Five-Axis Code Reviewer"`): Evaluate Correctness, Readability, Architecture, Security, Performance, and Ponytail bloat cuts.
2. **`security-auditor`** (`Role: "Security & Threat Auditor"`): Audit trust boundaries, input validation, path traversal, permissions, and secret handling.
3. **`test-engineer`** (`Role: "QA & Coverage Auditor"`): Run the test suite, verify edge-case and error-path coverage, and flag any hollow tests.

## Phase B — Synthesize GO | NO-GO Verdict
Synthesize findings into:
- **Ship Decision:** `GO` or `NO-GO` (any `Critical` finding or failing test defaults to `NO-GO`).
- **Blockers & Required Changes:** Ranked with exact `file:line` references.
- **Rollback Plan:** Exact trigger signal and revert steps.
