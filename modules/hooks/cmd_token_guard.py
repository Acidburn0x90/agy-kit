#!/usr/bin/env python3
"""PreToolUse hook: conservatively cap uncapped high-noise read/test/build commands via stream-cap."""
from __future__ import annotations

import json
import os
import re
import shlex
import sys

sys.dont_write_bytecode = True

SHELL_META_RE = re.compile(r"[|><;&`\r\n]|\$\(")
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
PYTHON_BIN_RE = re.compile(r"^(?:.*/bin/)?python3?(?:\.\d+)?$")
PYTHON_SAFE_MOD_RE = re.compile(r"^(?:pytest|unittest|(?:[\w.]+\.)?test_\w+)$")
PYTHON_TEST_MOD_RE = PYTHON_SAFE_MOD_RE
PYTHON_SAFE_SCRIPT_RE = re.compile(r"^test_.*\.py$")
PYTHON_SKIP_FLAGS = frozenset({"-B", "-u", "-O", "-OO"})

ALLOW_PREFIXES = (
    "git log",
    "git diff",
    "git show",
    "git status",
    "pytest",
    "cargo test",
    "cargo build",
    "cargo check",
    "cargo clippy",
    "npm test",
    "go test",
    "docker logs",
    "journalctl",
    "pacman -Qs",
    "pacman -Qi",
    "pacman -Ql",
    "apt list",
    "dnf list",
    "find ",
    "rg ",
    "grep ",
)

TEST_PREFIXES = (
    "pytest",
    "cargo test",
    "npm test",
    "go test",
)

ALREADY_CAPPED_RE = re.compile(
    r"(?:^|\s)(?:-n\s*\d+|--max-count(?:=|\s)\d+|-m\s*\d+|--tail(?:=|\s)\d+|--stat\b|--name-only\b|--maxfail(?:=|\s)\d+|-\d+)(?:\s|$)"
)

FIND_EXEC_FLAGS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
FIND_EXEC_PLUS_RE = re.compile(r"(?:^|\s)-(?:exec|execdir|ok|okdir)\b.*\s\+(?:\s|$)")


def _is_find_exec_plus(cmd: str) -> bool:
    if not (cmd.startswith("find ") or cmd == "find"):
        return False
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return bool(FIND_EXEC_PLUS_RE.search(cmd))
    for i, tok in enumerate(toks):
        if tok in FIND_EXEC_FLAGS and "+" in toks[i + 1 :]:
            return True
    return False


def _matches_prefix(cmd: str, prefixes: tuple[str, ...]) -> bool:
    return any(cmd == p or cmd.startswith(p + " ") or (p.endswith(" ") and cmd.startswith(p)) for p in prefixes)


def _extract_target_command(cmd: str) -> str | None:
    """Return the single target command after an optional safe `cd <dir> &&`, or None if unsafe."""
    s = (cmd or "").strip()
    if not s:
        return None
    if "&&" in s:
        parts = s.split("&&")
        if len(parts) != 2:
            return None
        left, right = parts[0].strip(), parts[1].strip()
        if not left or not right or SHELL_META_RE.search(left) or SHELL_META_RE.search(right):
            return None
        try:
            ltoks = shlex.split(left)
        except ValueError:
            return None
        if len(ltoks) != 2 or ltoks[0] != "cd" or ltoks[1] == "-":
            return None
        return right
    if SHELL_META_RE.search(s):
        return None
    return s


def _classify_python_mode(toks: list[str]) -> str | None:
    """Return 'test' for safe python/venv test invocations, else None."""
    if not toks or not PYTHON_BIN_RE.match(toks[0]):
        return None
    idx = 1
    while idx < len(toks) and toks[idx] in PYTHON_SKIP_FLAGS:
        idx += 1
    if idx >= len(toks):
        return None
    if toks[idx] == "-m":
        if idx + 1 >= len(toks):
            return None
        mod = toks[idx + 1]
        if not PYTHON_SAFE_MOD_RE.match(mod):
            return None
        return "test" if PYTHON_TEST_MOD_RE.match(mod) else "auto"
    if toks[idx].startswith("-"):
        return None
    script_name = toks[idx].rsplit("/", 1)[-1]
    if not PYTHON_SAFE_SCRIPT_RE.match(script_name):
        return None
    return "test" if script_name.startswith("test_") else "auto"


def detect_cap_mode(cmd: str) -> str | None:
    """Return 'test' or 'auto' when cmd should be capped via stream-cap, else None."""
    target = _extract_target_command(cmd)
    if not target or ALREADY_CAPPED_RE.search(target):
        return None
    try:
        toks = shlex.split(target)
    except ValueError:
        return None
    idx = 0
    while idx < len(toks) and ENV_ASSIGN_RE.match(toks[idx]):
        idx += 1
    core_toks = toks[idx:]
    if not core_toks:
        return None
    core_cmd = " ".join(core_toks)
    if _is_find_exec_plus(core_cmd):
        return None
    if _matches_prefix(core_cmd, ALLOW_PREFIXES):
        return "test" if _matches_prefix(core_cmd, TEST_PREFIXES) else "auto"
    return _classify_python_mode(core_toks)


def should_cap(cmd: str) -> bool:
    return detect_cap_mode(cmd) is not None


def rewrite_command(cmd: str, mode: str | None = None) -> str:
    stream_cap_bin = os.environ.get("AGY_STREAM_CAP_BIN", "stream-cap")
    resolved_mode = mode if mode is not None else (detect_cap_mode(cmd) or "auto")
    cap_args = f"{stream_cap_bin} -n 80 --mode test" if resolved_mode == "test" else f"{stream_cap_bin} -n 60"
    inner = f"{cmd.strip()} 2>&1 | {cap_args}"
    return f"bash -o pipefail -c {shlex.quote(inner)}"


def handle_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"decision": "deny", "reason": "Blocked by cmd_token_guard: malformed hook payload."}
    tool_call = data.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": "Blocked by cmd_token_guard: malformed toolCall."}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "deny", "reason": "Blocked by cmd_token_guard: malformed toolCall args."}
    cmd = args.get("CommandLine")
    if cmd is not None and (not isinstance(cmd, str) or "\x00" in cmd):
        return {"decision": "deny", "reason": "Blocked by cmd_token_guard: invalid CommandLine."}
    if not isinstance(cmd, str):
        return {"decision": "allow"}
    mode = detect_cap_mode(cmd)
    if mode is None:
        return {"decision": "allow"}
    return {
        "decision": "allow",
        "overwrite": {"CommandLine": rewrite_command(cmd, mode=mode)},
    }


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print(json.dumps({"decision": "deny", "reason": "Blocked by cmd_token_guard: empty JSON payload."}))
            return 0
        data = json.loads(raw)
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "Blocked by cmd_token_guard: malformed JSON payload."}))
        return 0
    print(json.dumps(handle_payload(data)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
