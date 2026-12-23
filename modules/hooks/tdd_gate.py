#!/usr/bin/env python3
"""Deterministic TDD & Characterization Test Lifecycle Hook.

- Always-on: protects `tests/characterization/` unless AGY_ALLOW_CHAR_TEST_EDIT=1.
- Opt-in (`.tdd-gate` in workspace or AGY_TDD_GATE=1): enforces failing test execution
  (`red_verified`) before production source modifications, and blocks `Stop` until
  post-edit tests pass (`green_verified`).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import atomic_write_json, xdg_runtime_dir  # type: ignore

PROD_EXTENSIONS = frozenset(
    {
        ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".c", ".cpp", ".cc",
        ".h", ".hpp", ".cs", ".rs", ".go", ".rb", ".kt", ".swift",
    }
)
FILE_EDIT_TOOLS = frozenset({"write_file", "edit_file", "write_to_file", "replace_file_content"})
PATH_KEYS = ("Path", "TargetFile", "AbsolutePath", "target_file", "file_path", "path")
TEST_CMD_RE = re.compile(r"\b(?:pytest|unittest|cargo\s+test|go\s+test|npm\s+test|pnpm\s+test)\b")


def _state_dir() -> Path:
    raw = os.environ.get("AGY_TDD_STATE_DIR", "").strip()
    p = Path(raw) if raw else (xdg_runtime_dir() / f"agy-tdd-gate-{os.getuid()}")
    if p.exists():
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise RuntimeError(f"Unsafe TDD state dir: {p}")
    else:
        p.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def _state_path(conv_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", conv_id or "default")
    return _state_dir() / f"{safe}.json"


def _load_state(conv_id: str) -> dict:
    sp = _state_path(conv_id)
    if sp.is_file() and not sp.is_symlink():
        try:
            return json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"phase": "idle"}
    return {"phase": "idle"}


def _is_test_path(p: Path) -> bool:
    name = p.name.lower()
    if name.startswith("test_") or name.endswith(("_test.py", ".test.ts", ".test.js", ".spec.ts", ".spec.js")):
        return True
    return any(seg in {"tests", "test", "__tests__"} for seg in p.parts)


def _is_char_test(p: Path) -> bool:
    parts = p.parts
    for i in range(len(parts) - 1):
        if parts[i] in ("tests", "test") and parts[i + 1] == "characterization":
            return True
    return False


def _gate_active(cwd: str | None) -> bool:
    if os.environ.get("AGY_TDD_GATE", "").strip() == "1":
        return True
    if cwd:
        cur = Path(os.path.expanduser(cwd)).resolve()
        for anc in (cur, *cur.parents):
            if (anc / ".tdd-gate").exists():
                return True
    return False


def handle_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"decision": "allow"}
    event = str(data.get("hookEventName") or data.get("event") or "").strip()
    conv_id = str(data.get("conversationId") or "default")
    cwd = data.get("cwd") if isinstance(data.get("cwd"), str) else os.getcwd()

    if event == "Stop" or ("terminationReason" in data and "toolCall" not in data):
        if not _gate_active(cwd) or data.get("continuationActive"):
            return {}
        st = _load_state(conv_id)
        if st.get("phase") in ("needs_retest", "red_verified"):
            return {
                "decision": "continue",
                "reason": "TDD Gate active: run the test suite and verify Exit 0 before finishing.",
            }
        return {}

    tool_call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or data.get("toolName") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    is_post = event == "PostToolUse" or "toolResponse" in data or "result" in data

    target: Path | None = None
    for k in PATH_KEYS:
        raw = args.get(k)
        if isinstance(raw, str) and raw.strip():
            expanded = os.path.expanduser(raw.strip())
            if cwd and not os.path.isabs(expanded):
                expanded = os.path.join(cwd, expanded)
            target = Path(os.path.abspath(expanded))
            break

    if not is_post:
        if tool_name in FILE_EDIT_TOOLS and target is not None:
            if _is_char_test(target) and os.environ.get("AGY_ALLOW_CHAR_TEST_EDIT") != "1":
                return {
                    "decision": "deny",
                    "reason": "Blocked by tdd_gate: tests/characterization/ is locked against edits.",
                }
            if target.name == ".tdd-gate":
                return {"decision": "deny", "reason": "Blocked by tdd_gate: cannot modify .tdd-gate."}
            if (
                _gate_active(cwd)
                and target.suffix.lower() in PROD_EXTENSIONS
                and not _is_test_path(target)
            ):
                st = _load_state(conv_id)
                if st.get("phase") in ("idle", "red_required"):
                    return {
                        "decision": "deny",
                        "reason": "TDD Gate active: write and run a failing reproduction test (Red) before editing production code.",
                    }
        return {"decision": "allow"}

    # PostToolUse state transitions
    if not _gate_active(cwd):
        return {}

    st = _load_state(conv_id)
    if tool_name in FILE_EDIT_TOOLS and target is not None:
        if target.suffix.lower() in PROD_EXTENSIONS and not _is_test_path(target):
            st["phase"] = "needs_retest"
            atomic_write_json(_state_path(conv_id), st, mode=0o600)
    elif tool_name == "run_command":
        cmd = str(args.get("CommandLine") or "")
        if TEST_CMD_RE.search(cmd) and "--help" not in cmd and "--collect-only" not in cmd:
            resp = str(data.get("toolResponse") or data.get("result") or "")
            failed = ("exited with code 0" not in resp.lower()) and (
                "failed" in resp.lower() or "exited with code" in resp.lower()
            )
            st["phase"] = "red_verified" if failed else "green_verified"
            atomic_write_json(_state_path(conv_id), st, mode=0o600)
    return {}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return 0
    print(json.dumps(handle_payload(payload)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
