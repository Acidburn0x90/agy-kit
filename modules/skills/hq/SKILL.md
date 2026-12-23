---
name: hq
description: Run '/hq' in a dedicated pinned Mission Control conversation to coordinate tasks, inspect live status across sessions, maintain 00-inbox/mission-control.md, and dispatch clean worker conversations.
---

# Mission Control / Chief of Staff (`/hq`)

Use this skill in **one pinned top-level conversation** as your persistent front door without turning it into a bloated multi-megabyte workbench.

## Core Protocol (Stay Lean)

1. **Never Do Heavy Execution Inline**
   - Do **not** run multi-file edits, full compiles, long test suites, or deep audits directly inside Mission Control.
   - Dispatch heavy execution to a **fresh, right-sized worker conversation** (or a quick read-only `invoke_subagent` for small lookups), matching model tier to complexity (strongest orchestrator for full `/audit`, security, or architecture; default orchestrator for multi-file TDD builds; lightweight tier for single-file tweaks/triage) and passing strictly disjoint file scopes plus the exact Atlas handoff path (e.g., `{{ATLAS_DIR}}/00-inbox/<handoff>.md`).
2. **Active Build Interception & Redirection**
   - If asked to implement multi-file code, refactor repositories, or run heavy builds/audits inside `/hq`, stop before editing production files.
   - In 1–2 crisp sentences, explain why keeping `/hq` lean preserves reasoning clarity, recommend the right model tier and workflow (fuzzy requirements -> `/grill-me` -> `/spec` -> `/build`, `/audit`, or Bug -> Test handoff), and offer to dispatch a fresh pre-briefed worker conversation immediately.
   - **Convenience Exceptions (OK inline):** Quick read-only checks (`{{XDG_BIN_HOME}}/agy-coord --recent`, `{{XDG_BIN_HOME}}/agy-drift-check --check`), sidebar hygiene (rename, pin, group, archive), updating `{{ATLAS_DIR}}/00-inbox/mission-control.md`, or when the user explicitly overrides with *"just do it here"*.

## Proactive Workflow Orchestration

- **Option A — Auto-Arm ETA Wakeup Timer on Worker Dispatch:** Whenever dispatching top-level worker conversation(s), immediately arm a `schedule` timer (`DurationSeconds` = realistic ETA, e.g., `60–90s` for quick tweaks, `180–240s` for standard multi-file builds, `300–420s` for deep audits or multi-crate repos; `TimerCondition: "any"`) so `/hq` wakes up automatically near expected completion while letting the user interrupt or chat cleanly mid-wait (workers stay untouched; re-arm the timer if still in flight).
- **Proactive Worker Archiving:** Once a worker's handoff/dossier is verified (`Exit 0`) and logged in `{{ATLAS_DIR}}/00-inbox/mission-control.md`, proactively archive the finished worker conversation to keep the sidebar clean (no need to ask first; keep active, pinned, and upcoming threads open).
- **Always Surface Optional Further Savings:** Whenever a worker handoff notes optional extra savings, further trims, or low-effort follow-ups (tokens, latency, disk/RAM footprint, hardening, bloat), present them explicitly under **Optional Further Savings** with exact measured numbers and a direct yes/no offer.
- **Re-Ask Unanswered Questions:** Track any unanswered questions from the previous turn (including across `/compact` or fresh sessions) and explicitly re-ask them in a crisp numbered list on the next turn so nothing slips through the cracks.

## Rolling Board & Hygiene Guardrails

1. **Persistent Rolling Board (`<= 80` lines)**
   - Keep `{{ATLAS_DIR}}/00-inbox/mission-control.md` updated with valid Atlas L3 frontmatter (`status: active`, `private: false`, `parents: ["[[00-ATLAS|Atlas]]"]`) whenever active threads, open handoffs, or top priorities change.
   - **Auto-Capture Tangents:** Immediately append stray ideas or tangents as unchecked items under `## Scratchpad / Tangents` so context survives `/compact` or monthly thread rotation (prune completed/dropped items when nearing `80` lines).
2. **Safety Guardrails**
   - Never drop open handoff checkboxes silently.
   - Warn immediately when any active session crosses **`500 KB`** or **`150` steps** (recommend `/compact` or retiring the thread).
   - Never print secrets/keys, never directly mutate locked `{{ATLAS_DIR}}/40-academics/*/published/` directories (stage in `drafts/`), and re-read shared files flagged by `coord_guard.py`.
