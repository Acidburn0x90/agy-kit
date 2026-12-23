---
name: test
description: Run '/test' for TDD (Red-Green-Refactor) or Prove-It bug reproduction via test-engineer.
---

# TDD & Prove-It Test Orchestrator (`/test`)

Execute strict test-driven verification and mutation-backed defect reproduction (`{{XDG_BIN_HOME}}/prove-it`).

## Workflow
1. **Bug Fixes (Prove-It Protocol):**
   - Delegate or author a minimal automated test reproducing the reported defect.
   - Run the test runner and confirm the test **fails** for the expected reason before modifying production code.
   - Apply the minimal root-cause fix and confirm the reproduction test, full suite, and `{{XDG_BIN_HOME}}/prove-it --verify` exit `0`.
2. **New Features (Red -> Green -> Refactor):**
   - Write failing unit/integration tests covering happy path, boundary conditions, and error paths.
   - Implement the minimal Ponytail diff required to turn the suite green (`Exit 0`).
3. **Coverage Audit & Semantic Rubric Gate:**
   - Run `{{XDG_BIN_HOME}}/prove-it --rubric` alongside deterministic unit tests (auto-skips `<=20`-line hotfixes; fails if any critical invariant in `rubric-questions.json` scores below threshold).
   - When evaluating existing tests, identify high-value edge/error gaps and add regression tests.
