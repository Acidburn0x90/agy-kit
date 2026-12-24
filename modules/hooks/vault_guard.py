#!/usr/bin/env python3
"""PreToolUse hook: draft-first academic/published vault write guard.

Hard-denies direct mutations to `$ATLAS_DIR/40-academics/*/published/` (and any
colon-separated directory paths listed in `$AGY_LOCKED_VAULT_DIRS`), instructing
agents to stage edits in `drafts/` first and promote via `install -m 444`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import xdg_data_home, xdg_home  # type: ignore

PATH_KEYS = ("Path", "AbsolutePath", "TargetFile", "target_file", "file_path")
HOME_VAR_RE = re.compile(r"\$\{HOME\}|\$HOME\b")
MUTATING_BINS = frozenset(
    {
        "tee", "mv", "rm", "rmdir", "touch", "truncate", "dd", "ln",
        "chmod", "chown", "mkdir", "patch", "sed", "cp",
    }
)


def _atlas_academics_dir() -> Path:
    raw = os.environ.get("AGY_ATLAS_DIR", "").strip()
    atlas = Path(raw).expanduser() if raw else (xdg_data_home() / "atlas")
    return atlas / "40-academics"


def _extra_locked_dirs() -> list[Path]:
    raw = os.environ.get("AGY_LOCKED_VAULT_DIRS", "").strip()
    if not raw:
        return []
    return [Path(p).expanduser() for p in raw.split(os.pathsep) if p.strip()]


def is_locked_path(raw_candidate: str, cwd: str) -> bool:
    if not raw_candidate:
        return False
    if "\x00" in raw_candidate:
        return True
    norm = HOME_VAR_RE.sub(str(xdg_home()), raw_candidate.strip())
    joined = os.path.join(cwd, os.path.expanduser(norm))
    candidates = (Path(os.path.abspath(joined)), Path(os.path.realpath(joined)))

    academics = _atlas_academics_dir()
    acad_targets = (Path(os.path.abspath(academics)), Path(os.path.realpath(academics)))
    extra_targets = [
        (Path(os.path.abspath(p)), Path(os.path.realpath(p))) for p in _extra_locked_dirs()
    ]

    for cand in candidates:
        for pair in extra_targets:
            for locked in pair:
                if cand == locked or cand.is_relative_to(locked):
                    return True
        for acad in acad_targets:
            if cand.is_relative_to(acad) and cand != acad:
                rel_parts = cand.relative_to(acad).parts
                for seg in rel_parts:
                    if seg == "drafts":
                        break
                    if seg == "published":
                        return True
    return False


def handle_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"decision": "deny", "reason": "Blocked by vault_guard: malformed hook payload."}
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else os.getcwd()
    tool_call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or data.get("toolName") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}

    for k in PATH_KEYS:
        val = args.get(k)
        if isinstance(val, str) and is_locked_path(val, cwd):
            return {
                "decision": "deny",
                "reason": (
                    f"Blocked by vault_guard: '{val}' is a locked published vault path. "
                    "Stage edits in 'drafts/' first, then promote via 'install -m 444 <src> <dest>'."
                ),
            }

    if tool_name == "run_command":
        cmd = args.get("CommandLine")
        if isinstance(cmd, str) and cmd.strip():
            try:
                toks = shlex.split(cmd)
            except ValueError:
                toks = cmd.split()
            has_redirect = any(op in cmd for op in (">", ">>", "tee "))
            has_mutator = any(Path(t).name in MUTATING_BINS for t in toks)
            if has_redirect or has_mutator:
                for tok in toks:
                    cleaned = tok.lstrip(">").strip("'\"")
                    if cleaned and is_locked_path(cleaned, cwd):
                        return {
                            "decision": "deny",
                            "reason": f"Blocked by vault_guard: shell mutation targeting locked published path '{cleaned}'.",
                        }

    return {"decision": "allow"}


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print(json.dumps({"decision": "deny", "reason": "Blocked by vault_guard: empty JSON payload."}))
            return 0
        payload = json.loads(raw)
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "Blocked by vault_guard: malformed JSON payload."}))
        return 0
    print(json.dumps(handle_payload(payload)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
