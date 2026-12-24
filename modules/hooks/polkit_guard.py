#!/usr/bin/env python3
"""PreToolUse hook: Polkit privilege-escalation guard.

Rewrites simple `sudo <cmd>` / `doas <cmd>` invocations to `pkexec <cmd>` so OS polkit
handles interactive auth without passwords entering transcripts. Denies `sudo -S`,
`sudo -n`, `NOPASSWD` sudoers tampering, `sudoedit`, `visudo`, and alternate root shells.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shlex
import sys

sys.dont_write_bytecode = True

BLOCKED_PRIV_TOOLS = frozenset({"sudoedit", "visudo", "su", "run0", "sg", "newgrp", "machinectl"})
BLOCKED_SUDO_FLAGS = frozenset({"-S", "--stdin", "-n", "--non-interactive", "-i", "--login", "-s", "--shell"})
NOPASSWD_RE = re.compile(r"\bNOPASSWD\b", re.IGNORECASE)
SUDOERS_RE = re.compile(r"/etc/sudoers|sudoers\.d|\bvisudo\b", re.IGNORECASE)
VAR_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def inspect_command(cmd: str) -> dict:
    raw = (cmd or "").strip()
    if not raw:
        return {"decision": "allow"}

    if NOPASSWD_RE.search(raw) or SUDOERS_RE.search(raw):
        return {
            "decision": "deny",
            "reason": "Blocked by polkit_guard: NOPASSWD and /etc/sudoers modifications are forbidden.",
        }

    try:
        tokens = shlex.split(raw)
    except ValueError:
        if re.search(r"\b(?:sudo|doas|su|run0|visudo|sudoedit)\b", raw):
            return {
                "decision": "deny",
                "reason": "Blocked by polkit_guard: unparseable shell syntax containing privilege tool.",
            }
        return {"decision": "allow"}

    if not tokens:
        return {"decision": "allow"}

    idx = 0
    while idx < len(tokens) and VAR_ASSIGN_RE.match(tokens[idx]):
        idx += 1
    if idx >= len(tokens):
        return {"decision": "allow"}

    exe = Path(tokens[idx]).name
    if exe in BLOCKED_PRIV_TOOLS:
        return {
            "decision": "deny",
            "reason": f"Blocked by polkit_guard: '{exe}' is forbidden; use pkexec for authorized administrative commands.",
        }

    if exe == "systemd-run" and "--user" not in tokens[idx + 1 :]:
        return {
            "decision": "deny",
            "reason": "Blocked by polkit_guard: systemd-run requires --user.",
        }

    if exe in ("sudo", "doas"):
        rest = tokens[idx + 1 :]
        if not rest:
            return {"decision": "deny", "reason": f"Blocked by polkit_guard: bare '{exe}' without command."}
        pkexec_args: list[str] = ["pkexec"]
        j = 0
        while j < len(rest):
            tok = rest[j]
            if tok == "--":
                pkexec_args.extend(rest[j + 1 :])
                break
            if tok in BLOCKED_SUDO_FLAGS or (tok.startswith("-") and any(f in tok for f in ("S", "n", "i", "s"))):
                return {
                    "decision": "deny",
                    "reason": f"Blocked by polkit_guard: '{exe} {tok}' is forbidden (no stdin/non-interactive/shell sudo).",
                }
            if tok in ("-u", "--user") and j + 1 < len(rest):
                pkexec_args.extend(["--user", rest[j + 1]])
                j += 2
                continue
            if tok.startswith("-"):
                return {
                    "decision": "deny",
                    "reason": f"Blocked by polkit_guard: unsupported '{exe}' option '{tok}' for pkexec translation.",
                }
            pkexec_args.extend(rest[j:])
            break
        prefix = tokens[:idx]
        rewritten = " ".join(shlex.quote(t) for t in (*prefix, *pkexec_args))
        return {"decision": "allow", "overwrite": {"CommandLine": rewritten}}

    return {"decision": "allow"}


def handle_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"decision": "deny", "reason": "Blocked by polkit_guard: malformed hook payload."}
    tool_call = data.get("toolCall") if isinstance(data.get("toolCall"), dict) else {}
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    cmd = args.get("CommandLine")
    if not isinstance(cmd, str):
        return {"decision": "allow"}
    return inspect_command(cmd)


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print(json.dumps({"decision": "deny", "reason": "Blocked by polkit_guard: empty JSON payload."}))
            return 0
        payload = json.loads(raw)
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "Blocked by polkit_guard: malformed JSON payload."}))
        return 0
    print(json.dumps(handle_payload(payload)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
