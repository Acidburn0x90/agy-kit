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
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import (  # type: ignore
    UNPARSEABLE_INLINE_WRITE,
    find_shell_write_targets,
    xdg_data_home,
    xdg_home,
)

PATH_KEYS = ("Path", "AbsolutePath", "TargetFile", "target_file", "file_path", "path")
CMD_KEYS = ("CommandLine", "command", "cmd")
HOME_VAR_RE = re.compile(r"\$\{HOME\}|\$HOME\b")
QUOTED_LITERAL_RE = re.compile(r"""(['"])((?:\\.|(?!\1).)*)\1""")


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


def _unparseable_touches_locked_context(cmd: str, cwd: str) -> bool:
    cwd_cands = (Path(os.path.abspath(cwd)), Path(os.path.realpath(cwd)))
    academics = _atlas_academics_dir()
    acad_cands = (Path(os.path.abspath(academics)), Path(os.path.realpath(academics)))
    extra_dirs = _extra_locked_dirs()

    cmd_low = cmd.lower()
    if "published" in cmd_low or "40-academics" in cmd_low:
        return True
    for ac in acad_cands:
        if str(ac) in cmd:
            return True
        for cc in cwd_cands:
            if cc == ac or cc.is_relative_to(ac):
                return True

    for raw_dir in extra_dirs:
        for locked_p in (Path(os.path.abspath(raw_dir)), Path(os.path.realpath(raw_dir))):
            if str(locked_p) in cmd or (locked_p.name and locked_p.name in cmd):
                return True
            parent_p = locked_p.parent
            for cc in cwd_cands:
                if cc == locked_p or cc.is_relative_to(locked_p):
                    return True
                if parent_p != Path(parent_p.anchor) and (cc == parent_p or cc.is_relative_to(parent_p)):
                    return True

    for cc in cwd_cands:
        if any("draft" in part.lower() for part in cc.parts):
            return True

    for m in QUOTED_LITERAL_RE.finditer(cmd):
        lit = m.group(2).replace('\\"', '"').replace("\\'", "'").strip()
        if lit and is_locked_path(lit, cwd):
            return True
    return False


def handle_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"decision": "deny", "reason": "Blocked by vault_guard: malformed hook payload."}
    raw_cwd = data.get("cwd")
    if raw_cwd is not None and (not isinstance(raw_cwd, str) or "\x00" in raw_cwd):
        return {"decision": "deny", "reason": "Blocked by vault_guard: invalid cwd."}
    cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd.strip() else os.getcwd()
    tool_call = data.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": "Blocked by vault_guard: malformed toolCall."}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "deny", "reason": "Blocked by vault_guard: malformed toolCall args."}

    for k in PATH_KEYS:
        if k not in args or args[k] is None:
            continue
        val = args.get(k)
        if not isinstance(val, str) or "\x00" in val:
            return {"decision": "deny", "reason": f"Blocked by vault_guard: invalid {k} path argument."}
        if val.strip() and is_locked_path(val, cwd):
            return {
                "decision": "deny",
                "reason": (
                    f"Blocked by vault_guard: '{val}' is a locked published vault path. "
                    "Stage edits in 'drafts/' first, then promote via 'install -m 444 <src> <dest>'."
                ),
            }

    for ck in CMD_KEYS:
        if ck not in args or args[ck] is None:
            continue
        cmd = args.get(ck)
        if not isinstance(cmd, str) or "\x00" in cmd:
            return {"decision": "deny", "reason": f"Blocked by vault_guard: invalid {ck} command argument."}
        if not cmd.strip():
            continue
        for raw_t in find_shell_write_targets(cmd, cwd=cwd):
            if raw_t == UNPARSEABLE_INLINE_WRITE:
                if _unparseable_touches_locked_context(cmd, cwd):
                    return {
                        "decision": "deny",
                        "reason": "Blocked by vault_guard: unparseable shell/inline write in locked or drafts vault context.",
                    }
                continue
            if is_locked_path(raw_t, cwd):
                return {
                    "decision": "deny",
                    "reason": f"Blocked by vault_guard: shell mutation targeting locked published path '{raw_t}'.",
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
