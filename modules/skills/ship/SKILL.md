---
name: ship
description: Run '/ship' for parallel pre-launch fan-out (code-reviewer, security-auditor, test-engineer) and GO/NO-GO decision.
---

# Pre-Launch Parallel Fan-Out Orchestrator (`/ship`)

## Phase A — Parallel Subagent Fan-Out (Single Turn)
Inspect `git status` and `git diff --stat`. Unless the diff is trivial (`<= 2` files, `< 50` lines, no auth/security/config impact), invoke all three specialist subagents **in parallel in a single turn**:
1. **`code-reviewer`** (`Role: "Five-Axis Code Reviewer"`): Evaluate Correctness, Readability, Architecture, Security, Performance, and Ponytail bloat cuts.
2. **`security-auditor`** (`Role: "Security & Threat Auditor"`): Audit trust boundaries, input validation, auth/authz, path traversal, permissions, and secret handling.
3. **`test-engineer`** (`Role: "QA & Coverage Auditor"`): Run the test suite, verify edge-case and error-path coverage, and flag any hollow tests.

## Phase B — Synthesize GO | NO-GO Verdict
Synthesize findings into:
- **Ship Decision:** `GO` or `NO-GO` (any `Critical` finding, failing test, or failing `{{XDG_BIN_HOME}}/prove-it --rubric` critical invariant defaults to `NO-GO`).
- **Blockers & Required Changes:** Ranked with exact `file:line` references.
- **Simplification & Coverage Notes:** Optional Ponytail cuts or follow-up test additions.
- **Rollback Plan:** Exact trigger signal and revert steps.
- On **GO** for a major milestone, optionally record defense questions in `{{ATLAS_DIR}}/30-projects/<repo>/04-study-and-defense.md`.
