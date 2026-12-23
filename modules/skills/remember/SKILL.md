---
name: remember
description: Run '/remember' (or '/remember <rule>') to harvest session lessons into GEMINI.md, AGENTS.md, and /playbook.
---

# Zero-Input Living Memory & Playbook Updater (`/remember`)

Runs with zero arguments (`/remember`) or an explicit rule (`/remember <note>`).

## Execution Steps
1. **Zero-Input Mode:** Inspect the current conversation for user corrections, durable architectural conventions, or CLI workflows. Apply global updates to `{{AGY_CONFIG_DIR}}/GEMINI.md` (repo-local rules to `<workspace>/AGENTS.md`, and CLI/workflow patterns to `/playbook`).
2. **Explicit-Note Mode (`/remember <note>`):** Route `<note>` into the matching section of `{{AGY_CONFIG_DIR}}/GEMINI.md` (or `<workspace>/AGENTS.md` if project-specific) and update `/playbook` when delegation or commands change.
3. **Deduplicate & Verify Budget (`Exit 0`):**
   ```bash
   {{XDG_BIN_HOME}}/agy-memory --dedup
   {{XDG_BIN_HOME}}/agy-memory --status
   ```
   Keep rule files under the `<12 KB` target (`24 KB` hard cap) and report a concise 1–3 bullet summary with the current byte budget (`<size>/24000B`).
