#!/usr/bin/env python3
"""Portable zero-PII 6-section handoff contract validator."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

REQUIRED_FIELDS: tuple[str, ...] = (
    "constraints_inherited",
    "known_obstacles",
    "commands_exit_codes",
    "files_touched",
    "unverified_assumptions",
    "unrequested_changes_or_skips",
)
FIELD_ALIASES: dict[str, str] = {
    "constraints_inherited": "constraints_inherited",
    "inherited_constraints": "constraints_inherited",
    "non_negotiable_constraints_inherited": "constraints_inherited",
    "known_obstacles": "known_obstacles",
    "obstacles": "known_obstacles",
    "commands_exit_codes": "commands_exit_codes",
    "commands_and_exit_codes": "commands_exit_codes",
    "command_exit_codes": "commands_exit_codes",
    "files_touched": "files_touched",
    "touched_files": "files_touched",
    "files_changed": "files_touched",
    "unverified_assumptions": "unverified_assumptions",
    "unrequested_changes_or_skips": "unrequested_changes_or_skips",
    "unrequested_changes_and_skips": "unrequested_changes_or_skips",
    "unrequested_changes": "unrequested_changes_or_skips",
    "changes_or_skips": "unrequested_changes_or_skips",
}
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_FRONTMATTER_RE = re.compile(r"\A---\s*\n.*?\n---\s*(?:\n|\Z)", re.DOTALL)
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)")
_PLACEHOLDERS = frozenset(
    {"", "-", "--", "...", "tbd", "todo", "n/a", "na", "nil", "null", "none", "pending", "placeholder", "fill in"}
)
_ANGLE_PLACEHOLDER_RE = re.compile(r"^<[^>\n]{1,60}>$")
_EXIT_CODE_RE = re.compile(
    r"(?:\b(?:exit(?:\s+code)?|exit_code|rc|returncode|status)[`\"']?\s*(?:[:=]|->|\s)\s*`?-?\d+`?(?!\w)"
    r"|\|\s*`?-?\d+`?\s*\|"
    r"|`[^`\n]+`\s*->\s*`-?\d+`)",
    re.IGNORECASE,
)
_NONE_WITH_REASON_RE = re.compile(r"^none\s*[\(:—\-]\s*(.+)", re.IGNORECASE)
_PATH_KEYS = ("Path", "AbsolutePath", "TargetFile", "target_file", "file_path", "path")
_HANDOFF_MD_RE = re.compile(r"-handoff[^/\\]*\.md$", re.IGNORECASE)


def _normalize_heading(raw: str) -> str:
    cleaned = re.sub(r"[`*]", "", raw.strip().lower())
    cleaned = cleaned.replace("&", "and")
    cleaned = re.sub(r"[^a-z0-9]+", "_", cleaned).strip("_")
    return FIELD_ALIASES.get(cleaned, "")


def _is_handoff_path(raw: str) -> bool:
    return bool(_HANDOFF_MD_RE.search(Path(raw.strip()).name))


def _is_placeholder(item: str, field: str) -> bool:
    cleaned = _LIST_PREFIX_RE.sub("", item.strip()).strip().strip("`*_\"'")
    low = cleaned.lower().rstrip(".")
    if field == "unrequested_changes_or_skips" and low == "none":
        return False
    if low.startswith("none") and field in ("known_obstacles", "unverified_assumptions", "unrequested_changes_or_skips"):
        m = _NONE_WITH_REASON_RE.match(cleaned)
        if m:
            reason = m.group(1).strip().rstrip(")").strip().strip("`*_\"'")
            if reason and reason.lower().rstrip(".") not in _PLACEHOLDERS and not _ANGLE_PLACEHOLDER_RE.match(reason):
                return False
    return (low in _PLACEHOLDERS) or bool(_ANGLE_PLACEHOLDER_RE.match(cleaned))


def validate_text(text: str, source: str = "<memory>") -> dict[str, Any]:
    body = _FRONTMATTER_RE.sub("", text)
    sections: dict[str, list[str]] = {}
    current_field = ""

    for line in body.splitlines():
        hm = _HEADING_RE.match(line)
        if hm:
            current_field = _normalize_heading(hm.group(2))
            if current_field:
                sections.setdefault(current_field, [])
            continue
        if current_field:
            stripped = line.strip()
            if stripped and not stripped.startswith("| ---"):
                sections[current_field].append(stripped)

    errors: list[str] = []
    present: list[str] = []
    for field in REQUIRED_FIELDS:
        if field not in sections:
            errors.append(f"{source}: missing required section '{field}'")
            continue
        items = [ln for ln in sections[field] if not _is_placeholder(ln, field)]
        if not items:
            errors.append(f"{source}: section '{field}' is empty or placeholder-only")
            continue
        if field == "commands_exit_codes" and not any(_EXIT_CODE_RE.search(ln) for ln in items):
            errors.append(f"{source}: section 'commands_exit_codes' must include an explicit exit code")
            continue
        present.append(field)

    return {
        "ok": len(errors) == 0,
        "source": source,
        "passed": len(present),
        "total": len(REQUIRED_FIELDS),
        "present": present,
        "errors": errors,
    }


def validate_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"ok": False, "source": str(path), "passed": 0, "total": len(REQUIRED_FIELDS), "errors": [f"file not found: {path}"]}
    return validate_text(path.read_text(encoding="utf-8"), source=str(path))


def handle_hook_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"decision": "deny", "reason": "handoff_lint (fail-closed): malformed payload."}
    event = str(payload.get("hookEventName") or "").strip()
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    tool_name = str(tc.get("name") or "").strip().lower()
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    cwd = str(payload.get("cwd") or os.getcwd())

    if tool_name not in ("write_file", "edit_file", "write_to_file", "replace_file_content"):
        return {"decision": "allow"}

    target = ""
    for key in _PATH_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            target = val.strip()
            break
    if not target or not _is_handoff_path(target):
        return {"decision": "allow"}

    if event == "PreToolUse":
        return {"decision": "allow"}

    if event == "PostToolUse":
        full_path = Path(target) if os.path.isabs(target) else (Path(cwd) / target)
        if not full_path.is_file():
            return {"decision": "allow"}
        try:
            res = validate_file(full_path)
        except (OSError, UnicodeDecodeError) as exc:
            msg = f"[handoff_lint WARN] {full_path.name}: {exc}"
            return {"decision": "allow", "injectSteps": [{"systemMessage": {"systemMessage": msg}}]}
        if not res["ok"]:
            errs = res["errors"]
            shown = "; ".join(errs[:4])
            extra = f" (+{len(errs) - 4} more)" if len(errs) > 4 else ""
            msg = f"[handoff_lint WARN] {full_path.name}: {shown}{extra}"
            return {"decision": "allow", "injectSteps": [{"systemMessage": {"systemMessage": msg}}]}
        return {"decision": "allow"}

    return {"decision": "allow"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate structured 6-section handoff markdown.")
    parser.add_argument("file", help="Path to handoff markdown file")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    result = validate_file(Path(args.file))
    if args.json:
        print(json.dumps(result, indent=2))
    elif result["ok"]:
        print(f"handoff-check: PASS ({result['passed']}/{result['total']}) {result['source']}")
    else:
        for err in result["errors"]:
            print(f"ERROR: {err}", file=sys.stderr)
        print(f"handoff-check: FAIL ({result['passed']}/{result['total']}) {result['source']}", file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
