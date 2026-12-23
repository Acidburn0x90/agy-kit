---
name: playbook
description: Run '/playbook' for the AGY/OpenCode command router (/remember, /tasks, /spec, /plan, /build, /test, /review, /ship, /audit, /hq) and delegation guide.
---

# Antigravity & OpenCode Living Playbook (`/playbook`)

When invoked, present the command matrix below concisely and recommend the single highest-leverage next command for the user's current session state.

## 1. Zero-Input & Built-In Session Commands

| Command | Input | When to Use | Action |
| :--- | :---: | :--- | :--- |
| `/playbook` | Zero | Unsure which workflow fits best | Displays this router and suggests the optimal next step. |
| `/hq` | Zero | Persistent top-level Mission Control | Inspects rolling board (`{{ATLAS_DIR}}/00-inbox/mission-control.md`) and dispatches lean workers. |
| `/remember` | Zero / `<note>` | After user corrections or new conventions | Updates `{{AGY_CONFIG_DIR}}/GEMINI.md`, deduplicates bullets, verifies `<12 KB` target (`24 KB` cap). |
| `/tasks` | Zero | Resuming work or checking background jobs | Audits subagents, background tasks, and `tasks/todo.md` (`{{XDG_BIN_HOME}}/agy-tasks`). |
| `/grill-me` | Interactive | Requirements are fuzzy or underspecified | Interviews 1 question at a time to lock in scope before `/spec`. |
| `/compact` | Zero | Context window >60% or switching subtasks | Compacts conversation history cleanly. |

## 2. Engineering Lifecycle & Specialist Skills (15 Core Skills)

```text
/grill-me ──► /spec ──► /plan ──► /build (TDD + tasks/todo.md) ──► /test ──► /review ──► /ship (3x fan-out)
```

| Command / Skill | Input | Workflow |
| :--- | :---: | :--- |
| `/spec` | Prompt / Zero | Grounded literature review (`docs/01-literature-review.md`) + formal `SPEC.md` + rubric invariants. |
| `/build` | Zero / `auto` | Implements next task slice in `tasks/todo.md` via Red -> Green TDD + Ponytail simplicity. |
| `/test` | Zero / target | Runs Prove-It defect reproduction (`{{XDG_BIN_HOME}}/prove-it --verify` & `--rubric`) and boundary unit tests. |
| `/review` | Zero / files | Five-axis `code-reviewer` pass + Ponytail bloat cuts. |
| `/ship` | Zero | Parallel fan-out (`code-reviewer`, `security-auditor`, `test-engineer`) -> `GO | NO-GO` + rollback plan. |
| `/audit` | Zero / `quick` | Deterministic baseline (`{{XDG_BIN_HOME}}/agy-audit-baseline`) + 4x specialist audit -> Atlas L3 handoff + human-gated loop. |
| `/security-and-hardening` | Scope | STRIDE threat modeling, OWASP Top 10 / LLM Top 10, SSRF/path guards, supply-chain & privacy hardening. |
| `/proof-ladder` | Systems / R&D | Zero-hyperbole 4-Rung Proof Ladder (`Rung 0` roofline -> `Rung 4` permanent regression tests). |
| `/tripartite-council` | Design / Risk | Three-perspective dialectic (Pioneer, Red-Teamer, Synthesizer) gated on `Exit 0` evidence. |
| `/frontend-ux` | Web / UI | Material Design 3, Core Web Vitals, WCAG 2.2 AA, and Google PAIR AI UX standard. |
| `/socratic-tutor` | Topic | Maieutic 1-question-at-a-time diagnostic, spaced review, and mastery loop with ASCII skill map. |

## 3. Core Local CLI Helpers (`{{XDG_BIN_HOME}}`)
- `{{XDG_BIN_HOME}}/agy-tasks`, `{{XDG_BIN_HOME}}/prove-it`, `{{XDG_BIN_HOME}}/agy-decide`, `{{XDG_BIN_HOME}}/agy-coord`, `{{XDG_BIN_HOME}}/agy-drift-check`, `{{XDG_BIN_HOME}}/atlas-lint`, `{{XDG_BIN_HOME}}/sandbox-agent`.
