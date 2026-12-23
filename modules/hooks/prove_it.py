#!/usr/bin/env python3
"""Safe deterministic test & Prove-It mutation verification runner.

Executes commands strictly as argv arrays (shell=False), blocks destructive or
package-install invocations, redacts secrets, caps logs/timeouts, and supports
`--verify` targeted bug injection to catch HOLLOW tests.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import atomic_write_text  # type: ignore

BANNED_PREFIXES = (
    ("npm", "install"),
    ("npm", "ci"),
    ("pnpm", "install"),
    ("pip", "install"),
    ("pip3", "install"),
    ("git", "push"),
    ("git", "commit"),
    ("git", "reset"),
    ("sudo",),
    ("pkexec",),
    ("rm",),
)
BANNED_SUBSTRINGS = ("deploy", "db:reset")
ZERO_TEST_RE = re.compile(
    r"(?:collected\s+0\s+items|ran\s+0\s+tests|\b0\s+tests?\s+ran\b|no\s+tests\s+ran)",
    re.IGNORECASE,
)
SECRET_REDACT_PATTERNS = (
    (
        re.compile(r"(?i)\b([A-Z0-9_]*(?:API_KEY|TOKEN|SECRET|PASSWORD|PRIVATE_KEY))\s*=\s*([^\s\"']+)"),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,})\b"), "[REDACTED_TOKEN]"),
)


def redact_secrets(text: str) -> str:
    out = text
    for pat, repl in SECRET_REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def validate_command(cmd: list[str]) -> str | None:
    if not cmd:
        return "empty command"
    exe = Path(cmd[0]).name.lower()
    args_lower = [c.lower() for c in cmd[1:]]
    for prefix in BANNED_PREFIXES:
        if exe == prefix[0]:
            if len(prefix) == 1:
                return f"banned executable: {exe}"
            if args_lower and args_lower[0] == prefix[1]:
                return f"banned subcommand: {' '.join(prefix)}"
    if exe == "npx" and "--no-install" not in args_lower:
        return "npx requires --no-install"
    joined = " ".join(args_lower)
    for bad in BANNED_SUBSTRINGS:
        if bad in joined:
            return f"banned operation: {bad}"
    return None


def _cap_log(text: str, max_bytes: int) -> str:
    redacted = redact_secrets(text)
    raw = redacted.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return redacted
    half = max_bytes // 2
    head = raw[:half].decode("utf-8", errors="replace")
    tail = raw[-half:].decode("utf-8", errors="replace")
    return f"{head}\n[... truncated {len(raw) - max_bytes} bytes ...]\n{tail}"


def run_test_cmd(cmd: list[str], *, timeout: int, max_log_bytes: int) -> tuple[int, str, bool]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, _cap_log(proc.stdout or "", max_log_bytes), False
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        return 124, _cap_log(out, max_log_bytes), True


def run_verify(
    cmd: list[str],
    *,
    target: Path,
    pattern: str,
    mutant: str,
    timeout: int,
    max_log_bytes: int,
) -> dict:
    if not target.is_file():
        return {"verdict": "FAIL", "exit_code": 2, "detail": f"Target file not found: {target}"}
    orig_mode = stat.S_IMODE(target.stat().st_mode)
    orig_text = target.read_text(encoding="utf-8")
    if pattern not in orig_text:
        return {"verdict": "FAIL", "exit_code": 2, "detail": f"Pattern not found in {target}"}
    if pattern == mutant:
        return {"verdict": "FAIL", "exit_code": 2, "detail": "Mutant identical to pattern"}

    rc, log, timed_out = run_test_cmd(cmd, timeout=timeout, max_log_bytes=max_log_bytes)
    if timed_out:
        return {"verdict": "TIMEOUT", "exit_code": 5, "log": log}
    if rc != 0:
        return {"verdict": "BASELINE_FAILED", "exit_code": 1, "log": log}
    if ZERO_TEST_RE.search(log):
        return {"verdict": "RAN_NOTHING", "exit_code": 3, "log": log}

    mutated_text = orig_text.replace(pattern, mutant, 1)
    prev_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
    prev_term = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        atomic_write_text(target, mutated_text, mode=orig_mode)
        mrc, mlog, m_timed_out = run_test_cmd(cmd, timeout=timeout, max_log_bytes=max_log_bytes)
    finally:
        atomic_write_text(target, orig_text, mode=orig_mode)
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)

    if m_timed_out:
        return {"verdict": "TIMEOUT", "exit_code": 5, "log": mlog}
    if mrc == 0:
        return {
            "verdict": "HOLLOW",
            "exit_code": 2,
            "detail": f"Tests still passed after mutating {target.name}",
            "log": mlog,
        }
    return {
        "verdict": "PROVEN",
        "exit_code": 0,
        "mutant_rc": mrc,
        "detail": f"Mutation caught by test suite (rc={mrc})",
        "log": mlog,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe deterministic test & Prove-It mutation runner.")
    parser.add_argument("--verify", action="store_true", help="Run baseline + bug-injection check")
    parser.add_argument("--target", help="Target file for --verify")
    parser.add_argument("--pattern", help="Exact substring to mutate")
    parser.add_argument("--mutant", help="Replacement mutant substring")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--max-log-bytes", type=int, default=131072)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]

    err = validate_command(cmd)
    if err:
        res = {"verdict": "BANNED_COMMAND", "exit_code": 4, "detail": err}
        print(json.dumps(res) if args.json else f"prove-it: {err}", file=sys.stdout if args.json else sys.stderr)
        return 4

    if args.verify:
        if not (args.target and args.pattern is not None and args.mutant is not None):
            print("prove-it: --verify requires --target, --pattern, and --mutant", file=sys.stderr)
            return 2
        res = run_verify(
            cmd,
            target=Path(args.target),
            pattern=args.pattern,
            mutant=args.mutant,
            timeout=args.timeout,
            max_log_bytes=args.max_log_bytes,
        )
    else:
        rc, log, timed_out = run_test_cmd(cmd, timeout=args.timeout, max_log_bytes=args.max_log_bytes)
        if timed_out:
            res = {"verdict": "TIMEOUT", "exit_code": 5, "log": log}
        elif rc == 0 and ZERO_TEST_RE.search(log):
            res = {"verdict": "RAN_NOTHING", "exit_code": 3, "log": log}
        else:
            res = {"verdict": "PASS" if rc == 0 else "FAIL", "exit_code": 0 if rc == 0 else 1, "log": log}

    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"VERDICT: {res['verdict']}")
        if res.get("detail"):
            print(res["detail"])
        if res.get("log"):
            print(res["log"])
    return int(res["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
