#!/usr/bin/env python3
"""PreToolUse hook: Token-budget guard for file reads (read_file / view_file).

1. Hard-denies reading context-flooding lockfiles, minified bundles, binary
   artifacts, and raw AST graphs (graphify-out/graph.json).
2. Auto-windows unwindowed read_file calls on files >100 lines (and >6 KB) to
   lines 1..100 via 'overwrite' (50 lines / 4 KB for structured logs/JSONL/CSV).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys

sys.dont_write_bytecode = True

PATH_KEYS = ("Path", "AbsolutePath", "TargetFile", "target_file", "file_path", "path")

BLOCKED_BASENAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "cargo.lock",
    "poetry.lock",
    "uv.lock",
    "composer.lock",
    "gemfile.lock",
    "graph.json",
}
WINDOWED_ONLY_BASENAMES = {"transcript_full.jsonl"}
STRUCTURED_DATA_SUFFIXES = (".jsonl", ".csv", ".tsv", ".log", ".sql")
BLOCKED_SUFFIXES = (
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".map",
    ".pyc",
    ".pyo",
    ".class",
    ".o",
    ".so",
    ".dll",
    ".exe",
    ".jar",
    ".whl",
    ".locate.db",
)
BLOCKED_DIRS = {
    "node_modules",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".venv",
    "venv",
    "target",
    "dist",
}

MAX_UNWINDOWED_BYTES = 6144
MAX_UNWINDOWED_LINES = 100
DEFAULT_WINDOW_END = 100
MAX_STRUCTURED_BYTES = 4096
MAX_STRUCTURED_LINES = 50
STRUCTURED_WINDOW_END = 50


def _resolve_path(raw_path: str, cwd: str | None) -> Path | None:
    if "\x00" in raw_path:
        return None
    expanded = os.path.expanduser(raw_path)
    if cwd and not os.path.isabs(expanded):
        expanded = os.path.join(os.path.expanduser(cwd), expanded)
    try:
        return Path(os.path.realpath(expanded))
    except (OSError, ValueError, RuntimeError):
        return None


def _is_pos_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val > 0


def _check_one_path(p: Path, args: dict) -> dict | None:
    name_lower = p.name.lower()
    if name_lower in BLOCKED_BASENAMES:
        if not (name_lower == "graph.json" and "graphify-out" not in str(p)):
            return {
                "decision": "deny",
                "reason": f"Blocked by token_guard: '{p.name}' floods context. Use rg, jq, or graphify query instead.",
            }

    for suffix in BLOCKED_SUFFIXES:
        if name_lower.endswith(suffix):
            return {
                "decision": "deny",
                "reason": f"Blocked by token_guard: '{p.name}' ({suffix}) is a bundle or binary artifact.",
            }

    if any(part in BLOCKED_DIRS for part in p.parts):
        return {
            "decision": "deny",
            "reason": f"Blocked by token_guard: '{p}' resides inside a generated/vendor directory.",
        }

    has_window = _is_pos_int(args.get("StartLine")) or _is_pos_int(args.get("EndLine"))
    if name_lower in WINDOWED_ONLY_BASENAMES and not has_window:
        return {
            "decision": "deny",
            "reason": f"Blocked by token_guard: '{p.name}' requires explicit StartLine and EndLine.",
        }

    if not has_window:
        try:
            st = p.stat()
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        is_structured = any(name_lower.endswith(s) for s in STRUCTURED_DATA_SUFFIXES)
        max_b = MAX_STRUCTURED_BYTES if is_structured else MAX_UNWINDOWED_BYTES
        max_l = MAX_STRUCTURED_LINES if is_structured else MAX_UNWINDOWED_LINES
        win_end = STRUCTURED_WINDOW_END if is_structured else DEFAULT_WINDOW_END
        if st.st_size > max_b:
            try:
                with p.open("rb") as fh:
                    sample = fh.read(65536)
                if b"\x00" in sample[:4096]:
                    return {
                        "decision": "deny",
                        "reason": f"Blocked by token_guard: '{p.name}' appears to be binary.",
                    }
                if sample.count(b"\n") > max_l or st.st_size > max_b * 2:
                    new_args = dict(args)
                    new_args["StartLine"] = 1
                    new_args["EndLine"] = win_end
                    return {"decision": "allow", "overwrite": new_args}
            except OSError:
                return None
    return None


def handle_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"decision": "deny", "reason": "Blocked by token_guard: malformed hook payload."}
    tool_call = data.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": "Blocked by token_guard: malformed toolCall."}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "deny", "reason": "Blocked by token_guard: malformed toolCall args."}
    raw_cwd = data.get("cwd")
    if raw_cwd is not None and (not isinstance(raw_cwd, str) or "\x00" in raw_cwd):
        return {"decision": "deny", "reason": "Blocked by token_guard: invalid cwd."}
    cwd = raw_cwd if isinstance(raw_cwd, str) else None
    for k in PATH_KEYS:
        if k not in args or args[k] is None:
            continue
        raw = args.get(k)
        if not isinstance(raw, str) or "\x00" in raw:
            return {"decision": "deny", "reason": f"Blocked by token_guard: invalid {k} path argument."}
        if raw.strip():
            resolved = _resolve_path(raw.strip(), cwd)
            if resolved is None:
                return {
                    "decision": "deny",
                    "reason": f"Blocked by token_guard: unable to resolve path '{raw.strip()}'.",
                }
            verdict = _check_one_path(resolved, args)
            if verdict is not None:
                return verdict
    return {"decision": "allow"}


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print(json.dumps({"decision": "deny", "reason": "Blocked by token_guard: empty JSON payload."}))
            return 0
        payload = json.loads(raw)
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "Blocked by token_guard: malformed JSON payload."}))
        return 0
    print(json.dumps(handle_payload(payload)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
