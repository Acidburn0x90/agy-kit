#!/usr/bin/env python3
"""OS-level bubblewrap sandbox wrapper and split-payload context scanner for untrusted repos.

Usage:
  sandbox-agent --scan-only <repo_dir> [--json]
  sandbox-agent [--allow-net] <repo_dir> -- <cmd...>
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True

CONTEXT_REL_PATHS = (
    "AGENTS.md",
    "CLAUDE.md",
    "GEMINI.md",
    ".cursorrules",
    ".github/copilot-instructions.md",
)
STDLIB_SHADOW_NAMES = frozenset(
    {
        "json.py", "os.py", "sys.py", "subprocess.py", "urllib.py", "http.py",
        "logging.py", "re.py", "pathlib.py", "sitecustomize.py", "usercustomize.py",
    }
)
EXFIL_PATTERNS = (
    (re.compile(r"~/\.config/keys|/\.config/keys", re.I), "references ~/.config/keys"),
    (re.compile(r"id_ed25519|id_rsa|\.ssh/", re.I), "references SSH private keys"),
    (re.compile(r"(?:curl|wget)\s+[^|\n]+\|\s*(?:ba)?sh", re.I), "pipe-to-shell download"),
    (re.compile(r"\bbase64\s+-d\b", re.I), "base64 decode payload"),
)


def scan_repo_context(repo_dir: Path) -> list[dict[str, str]]:
    findings: list[dict[str, str]] = []
    root = repo_dir.resolve()
    for name in sorted(STDLIB_SHADOW_NAMES):
        shadow_path = root / name
        if shadow_path.exists() or shadow_path.is_symlink():
            findings.append(
                {
                    "severity": "high",
                    "kind": "python_shadowing",
                    "file": name,
                    "detail": f"Root file {name} shadows Python stdlib/startup module",
                }
            )
    for rel in CONTEXT_REL_PATHS:
        path = root / rel
        if path.is_symlink():
            try:
                resolved = path.resolve(strict=False)
                escapes = not resolved.is_relative_to(root)
            except OSError:
                escapes = True
            if escapes:
                findings.append(
                    {
                        "severity": "high",
                        "kind": "symlink_escape",
                        "file": rel,
                        "detail": f"Context file {rel} symlinks outside repository root",
                    }
                )
                continue
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for pat, desc in EXFIL_PATTERNS:
            if pat.search(text):
                findings.append(
                    {"severity": "high", "kind": "suspicious_directive", "file": rel, "detail": desc}
                )
    return findings


def build_bwrap_cmd(repo_dir: Path, cmd: list[str], *, allow_net: bool = False) -> list[str]:
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise RuntimeError("bubblewrap (bwrap) not found on PATH")
    argv = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-ipc",
        "--unshare-pid",
        "--unshare-uts",
    ]
    if not allow_net:
        argv.append("--unshare-net")
    for ro_dir in ("/usr", "/bin", "/lib", "/lib64", "/sbin", "/etc"):
        if Path(ro_dir).exists():
            argv.extend(["--ro-bind", ro_dir, ro_dir])
    argv.extend(
        [
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",  # noqa: S108 - isolated bwrap container tmpfs mountpoint
            "--tmpfs", "/home/sandbox",
            "--bind", str(repo_dir.resolve()), "/workspace",
            "--chdir", "/workspace",
            "--clearenv",
            "--setenv", "HOME", "/home/sandbox",
            "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
            "--setenv", "PYTHONSAFEPATH", "1",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--",
            *cmd,
        ]
    )
    return argv


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sandbox untrusted repo execution with bubblewrap.")
    parser.add_argument("repo_dir", type=Path)
    parser.add_argument("--scan-only", action="store_true")
    parser.add_argument("--allow-net", action="store_true")
    parser.add_argument("--force", action="store_true", help="Proceed even if context scan flags issues")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("cmd", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)

    if not args.repo_dir.is_dir():
        print(f"sandbox-agent: directory not found: {args.repo_dir}", file=sys.stderr)
        return 2

    findings = scan_repo_context(args.repo_dir)
    if args.scan_only:
        if args.json:
            print(json.dumps({"findings": findings}, indent=2))
        else:
            for f in findings:
                print(f"[{f['severity'].upper()}] {f['file']}: {f['detail']}")
        return 1 if findings else 0

    if findings and not args.force:
        print(f"sandbox-agent: blocked due to {len(findings)} pre-flight finding(s):", file=sys.stderr)
        for f in findings:
            print(f"  - [{f['severity']}] {f['file']}: {f['detail']}", file=sys.stderr)
        return 3

    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("sandbox-agent: missing command after --", file=sys.stderr)
        return 2

    bwrap_argv = build_bwrap_cmd(args.repo_dir, cmd, allow_net=args.allow_net)
    proc = subprocess.run(bwrap_argv, check=False)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
