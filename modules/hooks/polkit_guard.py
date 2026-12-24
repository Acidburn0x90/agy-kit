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

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import (  # type: ignore
    _POSIX_SHELLS,
    extract_command_substitutions,
    split_shell_segments,
    strip_cmd_wrappers,
)

BLOCKED_PRIV_TOOLS = frozenset({"sudoedit", "visudo", "su", "run0", "sg", "newgrp", "machinectl"})
BLOCKED_SUDO_FLAGS = frozenset({"-S", "--stdin", "-n", "--non-interactive", "-i", "--login", "-s", "--shell"})
NOPASSWD_RE = re.compile(r"\bNOPASSWD\b", re.IGNORECASE)
SUDOERS_RE = re.compile(r"/etc/sudoers|sudoers\.d|\bvisudo\b", re.IGNORECASE)
PRIV_TOKEN_RE = re.compile(
    r"\b(?:sudo|doas|su|run0|visudo|sudoedit|pkexec|systemd-run|sg|newgrp|machinectl)\b"
)
CMD_KEYS = ("CommandLine", "command", "cmd")


def _extract_shell_c_arg(rest: list[str]) -> str | None:
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--":
            break
        if tok == "-c" and i + 1 < len(rest):
            return rest[i + 1]
        if tok.startswith("-c") and len(tok) > 2:
            return tok[2:]
        if tok in ("-o", "+o") and i + 1 < len(rest):
            i += 2
            continue
        if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
            c_pos = tok.find("c", 1)
            if c_pos + 1 < len(tok):
                return tok[c_pos + 1 :]
            if i + 1 < len(rest):
                return rest[i + 1]
        i += 1
    return None


def _collect_unwrapped_segments(
    cmd: str,
    *,
    _depth: int = 0,
    _parent_wrapped: bool = False,
) -> tuple[list[tuple[list[str], bool]], bool, bool]:
    """Return ([(stripped_tokens, is_wrapped), ...], is_compound, parse_err)."""
    if _depth > 6:
        return [], True, True
    try:
        shlex.split(cmd, posix=True)
    except ValueError:
        if PRIV_TOKEN_RE.search(cmd):
            return [], True, True
    subs, sub_malformed = extract_command_substitutions(cmd)
    if sub_malformed and PRIV_TOKEN_RE.search(cmd):
        return [], True, True

    segs = split_shell_segments(cmd)
    is_compound = len(segs) > 1 or bool(subs)
    out: list[tuple[list[str], bool]] = []

    for sub in subs:
        sub_out, _sub_comp, sub_err = _collect_unwrapped_segments(
            sub, _depth=_depth + 1, _parent_wrapped=True
        )
        if sub_err:
            return [], True, True
        out.extend(sub_out)

    for tokens, sep, redirects in segs:
        if sep or redirects:
            is_compound = True
        if not tokens:
            continue
        raw_joined = " ".join(tokens).strip()
        if len(tokens) >= 1 and tokens[0].startswith("(") and tokens[-1].endswith(")"):
            inner_sub = cmd.strip()
            if inner_sub.startswith("(") and inner_sub.endswith(")"):
                sub_out, sub_comp, sub_err = _collect_unwrapped_segments(
                    inner_sub[1:-1], _depth=_depth + 1, _parent_wrapped=True
                )
                if sub_err:
                    return [], True, True
                out.extend(sub_out)
                is_compound = is_compound or sub_comp
                continue
        stripped = strip_cmd_wrappers(tokens)
        had_wrapper = len(stripped) != len(tokens)
        seg_wrapped = _parent_wrapped or had_wrapper
        if not stripped:
            if PRIV_TOKEN_RE.search(raw_joined):
                return [], True, True
            continue
        exe = Path(stripped[0]).name
        if exe in ("setsid", "time", "exec", "builtin") and len(stripped) > 1:
            stripped = strip_cmd_wrappers(stripped[1:])
            seg_wrapped = True
            if not stripped:
                continue
            exe = Path(stripped[0]).name
        if exe in _POSIX_SHELLS:
            c_script = _extract_shell_c_arg(stripped[1:])
            if c_script is not None:
                sub_out, sub_comp, sub_err = _collect_unwrapped_segments(
                    c_script, _depth=_depth + 1, _parent_wrapped=True
                )
                if sub_err:
                    return [], True, True
                out.extend(sub_out)
                is_compound = is_compound or sub_comp
                continue
        out.append((stripped, seg_wrapped))
    return out, is_compound, False


def inspect_command(cmd: str, *, arg_key: str = "CommandLine") -> dict:
    raw = (cmd or "").strip()
    if not raw:
        return {"decision": "allow"}

    unquoted = raw.replace('"', "").replace("'", "").replace("\\", "")
    if (
        NOPASSWD_RE.search(raw)
        or SUDOERS_RE.search(raw)
        or NOPASSWD_RE.search(unquoted)
        or SUDOERS_RE.search(unquoted)
    ):
        return {
            "decision": "deny",
            "reason": "Blocked by polkit_guard: NOPASSWD and /etc/sudoers modifications are forbidden.",
        }

    unwrapped, is_compound, parse_err = _collect_unwrapped_segments(raw)
    if parse_err:
        return {
            "decision": "deny",
            "reason": "Blocked by polkit_guard: unparseable shell syntax containing privilege tool.",
        }

    pending_rewrite: tuple[str, str, bool] | None = None
    for tokens, seg_wrapped in unwrapped:
        if not tokens:
            continue
        exe = Path(tokens[0]).name
        if exe in BLOCKED_PRIV_TOOLS:
            return {
                "decision": "deny",
                "reason": f"Blocked by polkit_guard: '{exe}' is forbidden; use pkexec for authorized administrative commands.",
            }

        if exe == "systemd-run" and "--user" not in tokens[1:]:
            return {
                "decision": "deny",
                "reason": "Blocked by polkit_guard: systemd-run requires --user.",
            }

        if exe == "pkexec" and (is_compound or seg_wrapped):
            return {
                "decision": "deny",
                "reason": "Blocked by polkit_guard: piped, chained, multiline, or wrapped 'pkexec' is forbidden.",
            }

        if exe in ("sudo", "doas"):
            rest = tokens[1:]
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
            if is_compound or seg_wrapped or len(unwrapped) > 1:
                return {
                    "decision": "deny",
                    "reason": f"Blocked by polkit_guard: piped, chained, multiline, or wrapped '{exe}' is forbidden.",
                }
            rewritten = " ".join(shlex.quote(t) for t in pkexec_args)
            pending_rewrite = (exe, rewritten, seg_wrapped)

    if pending_rewrite is not None:
        _exe, rewritten, _wrapped = pending_rewrite
        return {"decision": "allow", "overwrite": {arg_key: rewritten}}

    return {"decision": "allow"}


def handle_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"decision": "deny", "reason": "Blocked by polkit_guard: malformed hook payload."}
    tool_call = data.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": "Blocked by polkit_guard: malformed toolCall."}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "deny", "reason": "Blocked by polkit_guard: malformed toolCall args."}
    overwrites: dict[str, str] = {}
    for ck in CMD_KEYS:
        if ck not in args or args[ck] is None:
            continue
        cmd = args.get(ck)
        if not isinstance(cmd, str) or "\x00" in cmd:
            return {"decision": "deny", "reason": f"Blocked by polkit_guard: invalid {ck} argument."}
        verdict = inspect_command(cmd, arg_key=ck)
        if verdict.get("decision") == "deny":
            return verdict
        if isinstance(verdict.get("overwrite"), dict):
            overwrites.update(verdict["overwrite"])
    if overwrites:
        return {"decision": "allow", "overwrite": overwrites}
    return {"decision": "allow"}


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
