---
name: tasks
description: Run '/tasks' to inspect, revive, or clean up background tasks, subagents, and tasks/todo.md via agy-tasks.
---

# Zero-Input Task & Subagent Lifecycle Manager (`/tasks`)

## Step 1: Parallel Status Inspection
Issue all three checks in the **same turn**:
1. **Active Subagents:** Call `manage_subagents{Action: "list"}`.
2. **Active Background Commands / Timers:** Call `manage_task{Action: "list"}`.
3. **Project Checklist (`tasks/todo.md`):** Run `{{XDG_BIN_HOME}}/agy-tasks digest`.

## Step 2: Recovery & Sync
- **Stopped Subagents:** If a subagent is stopped with unfinished work, resume it via `send_message` (or ask the user if multiple subagents are stopped).
- **Running / Stuck Background Tasks:** Inspect recent logs via `manage_task{Action: "status", TaskId: "<id>"}` without polling loops.
- **Checklist Init:** If an approved `implementation_plan.md` artifact exists and the workspace lacks `tasks/todo.md`, run `{{XDG_BIN_HOME}}/agy-tasks init-from-plan <plan.md>`.

## Step 3: Compact Report
Output a concise table covering Live Subagents, Background Tasks, and Project Checklist progress (`X/Y done` + Next Pending Task, recommending `/build` to dispatch it).
