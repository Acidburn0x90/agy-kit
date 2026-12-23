---
name: build
description: Run '/build' or '/build auto' to implement tasks incrementally via TDD, Ponytail simplicity, and tasks/todo.md sync.
---

# Incremental Build Orchestrator (`/build` & `/build auto`)

Implement tasks incrementally via Red -> Green -> Refactor TDD and minimal Ponytail diffs, delegating to parallel workers only when isolating disjoint multi-file slices. Gate every slice on deterministic verification (`Exit 0`) and keep `tasks/todo.md` synchronized via `{{XDG_BIN_HOME}}/agy-tasks`.

## Modes
- **`/build`** (default): Implement the next pending task slice in `tasks/todo.md`, mark it complete once tests pass (`Exit 0`), and stop.
- **`/build auto`**: Verify an approved `SPEC.md` or plan exists, then execute each task in dependency order with one atomic Conventional Commit per completed slice.

## Execution Steps
1. **Checklist Sync:** Run `{{XDG_BIN_HOME}}/agy-tasks digest` (or `init-from-plan <plan.md>` if `tasks/todo.md` does not exist yet) to select the next pending task.
2. **Red -> Green Implementation:** Write failing unit/integration tests first, confirm failure for the expected reason, then write the smallest stdlib-first implementation that passes.
3. **Verification & Checkoff:** Inspect `git status` and `git diff`, confirm deterministic tests and `{{XDG_BIN_HOME}}/prove-it --rubric` (auto-skips `<=20`-line hotfixes) exit `0`, log empirical benchmarks/ablations in `{{ATLAS_DIR}}/30-projects/<repo>/03-lab-notebook.md` for non-trivial milestones, and mark the task done via `{{XDG_BIN_HOME}}/agy-tasks done <N>`.
4. **Stop Conditions:** Stop immediately and consult the user if a test cannot be made to pass, if requirements are ambiguous, or if an operation is destructive/irreversible.
