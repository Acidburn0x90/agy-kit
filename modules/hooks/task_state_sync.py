#!/usr/bin/env python3
"""Living project task tracker (`tasks/todo.md`) and SessionStart digest generator.

Usage:
  agy-tasks digest [workspace_dir]
  agy-tasks init-from-plan <plan_markdown_path> [workspace_dir]
  agy-tasks done <task_index_or_substring> [workspace_dir]
  agy-tasks add "<task_title>" [workspace_dir]
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import atomic_write_text  # type: ignore

CHECKBOX_RE = re.compile(r"^(\s*[-*]\s+\[)([ xX])(\]\s+)(.+)$")
HEADING_TASK_RE = re.compile(
    r"^#{2,4}\s+(?:\[?(?:NEW|MODIFY|DELETE)\]?\s+|Task\s+\d+[:.]\s*|\d+\.\s+)(.+)$"
)


def find_todo_file(workspace_dir: str) -> Path:
    ws = Path(os.path.abspath(os.path.expanduser(workspace_dir or os.getcwd())))
    for rel in (("tasks", "todo.md"), ("tasks", "plan.md"), ("TODO.md",)):
        cand = ws.joinpath(*rel)
        if cand.is_file():
            return cand
    return ws / "tasks" / "todo.md"


def parse_tasks(filepath: Path) -> list[dict]:
    if not filepath.is_file():
        return []
    out: list[dict] = []
    for line_no, raw in enumerate(filepath.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        m = CHECKBOX_RE.match(raw)
        if m:
            out.append(
                {
                    "index": len(out) + 1,
                    "line_no": line_no,
                    "done": m.group(2).lower() == "x",
                    "title": m.group(4).strip(),
                }
            )
    return out


def cmd_digest(workspace_dir: str) -> int:
    ws = Path(os.path.abspath(os.path.expanduser(workspace_dir or os.getcwd())))
    todo = find_todo_file(str(ws))
    tasks = parse_tasks(todo)
    if not tasks:
        return 0
    done_n = sum(1 for t in tasks if t["done"])
    pending = [t for t in tasks if not t["done"]]
    repo = ws.name or "workspace"
    rel = os.path.relpath(todo, ws)
    if pending:
        nxt = pending[0]
        print(f"TASKS | {repo} ({rel}): {done_n}/{len(tasks)} done | Next (#{nxt['index']}): {nxt['title'][:80]}")
    else:
        print(f"TASKS | {repo} ({rel}): {len(tasks)}/{len(tasks)} complete")
    return 0


def cmd_init_from_plan(plan_path: str, workspace_dir: str) -> int:
    pf = Path(os.path.abspath(os.path.expanduser(plan_path)))
    if not pf.is_file():
        print(f"agy-tasks: plan file not found: {pf}", file=sys.stderr)
        return 1
    todo = Path(os.path.abspath(os.path.expanduser(workspace_dir or os.getcwd()))) / "tasks" / "todo.md"
    if any(not t["done"] for t in parse_tasks(todo)):
        print(f"agy-tasks: {todo} already has pending tasks; preserving existing checklist.")
        return 0
    items: list[tuple[bool, str]] = []
    for raw in pf.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        m_cb = CHECKBOX_RE.match(line)
        if m_cb:
            items.append((m_cb.group(2).lower() == "x", m_cb.group(4).strip()))
            continue
        m_hd = HEADING_TASK_RE.match(line)
        if m_hd:
            items.append((False, m_hd.group(1).strip()))
    if not items:
        print("agy-tasks: no tasks found in plan file", file=sys.stderr)
        return 1
    body = "# Project Task Checklist\n\n" + "\n".join(
        f"- [{'x' if done else ' '}] {title}" for done, title in items
    ) + "\n"
    atomic_write_text(todo, body)
    print(f"Initialized {len(items)} task(s) in {todo}")
    return 0


def cmd_done(selector: str, workspace_dir: str) -> int:
    todo = find_todo_file(workspace_dir)
    if not todo.is_file():
        print(f"agy-tasks: checklist not found: {todo}", file=sys.stderr)
        return 1
    lines = todo.read_text(encoding="utf-8").splitlines()
    idx_target = int(selector) if selector.isdigit() else None
    task_idx = 0
    matched = False
    for i, raw in enumerate(lines):
        m = CHECKBOX_RE.match(raw)
        if not m:
            continue
        task_idx += 1
        title = m.group(4).strip()
        if (idx_target is not None and task_idx == idx_target) or (
            idx_target is None and selector.lower() in title.lower()
        ):
            lines[i] = f"{m.group(1)}x{m.group(3)}{m.group(4)}"
            matched = True
            break
    if not matched:
        print(f"agy-tasks: no task matched {selector!r}", file=sys.stderr)
        return 1
    atomic_write_text(todo, "\n".join(lines) + "\n")
    return 0


def cmd_add(title: str, workspace_dir: str) -> int:
    todo = find_todo_file(workspace_dir)
    existing = todo.read_text(encoding="utf-8") if todo.is_file() else "# Project Task Checklist\n\n"
    if not existing.endswith("\n"):
        existing += "\n"
    atomic_write_text(todo, existing + f"- [ ] {title.strip()}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args or args[0] == "digest":
        ws = args[1] if len(args) > 1 else os.getcwd()
        return cmd_digest(ws)
    sub = args[0]
    if sub == "init-from-plan" and len(args) >= 2:
        return cmd_init_from_plan(args[1], args[2] if len(args) > 2 else os.getcwd())
    if sub == "done" and len(args) >= 2:
        return cmd_done(args[1], args[2] if len(args) > 2 else os.getcwd())
    if sub == "add" and len(args) >= 2:
        return cmd_add(args[1], args[2] if len(args) > 2 else os.getcwd())
    print("Usage: agy-tasks <digest|init-from-plan|done|add> ...", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
