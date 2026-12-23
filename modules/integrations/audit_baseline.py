#!/usr/bin/env python3
"""Deterministic local system audit baseline (`agy-audit-baseline`, 0 LLM tokens).

Checks directive mirrors, hook executables, secret file permissions, and Atlas vault lint,
persisting structured history to `$XDG_STATE_HOME/agy-audit/audit_history.jsonl` (`0600`).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import xdg_bin_home, xdg_config_home, xdg_data_home, xdg_state_home  # type: ignore
from directives_check import run_checks as run_drift_checks  # type: ignore


def run_baseline(*, write_baseline: bool = False) -> dict[str, object]:
    t0 = time.monotonic()
    checks: list[dict[str, object]] = []

    drift_errors, drift_warnings = run_drift_checks()
    checks.append(
        {
            "name": "directives_and_hooks",
            "ok": len(drift_errors) == 0,
            "errors": drift_errors,
            "warnings": drift_warnings,
        }
    )

    keys_dir = xdg_config_home() / "keys"
    key_errors: list[str] = []
    if keys_dir.exists():
        kmode = stat.S_IMODE(os.lstat(keys_dir).st_mode)
        if kmode & 0o077:
            key_errors.append(f"{keys_dir} mode is {oct(kmode)} (expected 0700)")
        for kf in keys_dir.iterdir():
            if kf.is_file() and not kf.is_symlink():
                fmode = stat.S_IMODE(os.lstat(kf).st_mode)
                if fmode & 0o077:
                    key_errors.append(f"{kf} mode is {oct(fmode)} (expected 0600)")
    checks.append({"name": "keys_permissions", "ok": len(key_errors) == 0, "errors": key_errors})

    atlas_dir = Path(os.environ.get("AGY_ATLAS_DIR", str(xdg_data_home() / "atlas")))
    atlas_lint = xdg_bin_home() / "atlas-lint"
    if atlas_dir.is_dir() and atlas_lint.exists():
        proc = subprocess.run(
            [str(atlas_lint), "--strict", str(atlas_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        checks.append(
            {
                "name": "atlas_lint_strict",
                "ok": proc.returncode == 0,
                "detail": (proc.stdout or proc.stderr or "").strip(),
            }
        )

    all_ok = all(bool(c["ok"]) for c in checks)
    elapsed_ms = round((time.monotonic() - t0) * 1000, 2)
    report: dict[str, object] = {
        "ok": all_ok,
        "ts": time.time(),
        "elapsed_ms": elapsed_ms,
        "checks": checks,
    }

    if write_baseline:
        state_dir = xdg_state_home() / "agy-audit"
        state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(state_dir, 0o700)
        hist = state_dir / "audit_history.jsonl"
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(hist), flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fd = -1
                fh.write(json.dumps(report) + "\n")
        finally:
            if fd >= 0:
                os.close(fd)

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run deterministic 0-token audit baseline.")
    parser.add_argument("--write-baseline", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    rep = run_baseline(write_baseline=args.write_baseline)
    if args.json:
        print(json.dumps(rep, indent=2))
    else:
        status = "PASS" if rep["ok"] else "FAIL"
        print(f"agy-audit-baseline: {status} ({rep['elapsed_ms']} ms)")
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
