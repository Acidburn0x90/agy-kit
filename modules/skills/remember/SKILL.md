---
name: remember
description: Run '/remember' (or '/remember <rule>') to harvest session lessons into GEMINI.md, AGENTS.md, and /playbook.
---

# Zero-Input Living Memory & Playbook Updater (`/remember`)

Runs with zero arguments (`/remember`) or an explicit rule (`/remember <note>`).

## Execution Steps
1. **Zero-Input Mode:** Inspect the current conversation for user corrections, durable architectural conventions, or CLI workflows. Apply global updates to `{{AGY_CONFIG_DIR}}/GEMINI.md` (or repo-local rules to `<workspace>/AGENTS.md`).
2. **Explicit-Note Mode (`/remember <note>`):** Route `<note>` into the matching section of `{{AGY_CONFIG_DIR}}/GEMINI.md` (or `<workspace>/AGENTS.md` if project-specific).
3. **Deduplicate & Verify Budget (`Exit 0`):**
   ```bash
   {{XDG_BIN_HOME}}/agy-memory --dedup
   {{XDG_BIN_HOME}}/agy-memory --status
   ```
   Report a concise 1–3 bullet summary and current byte budget (`<size>/24000B`).
