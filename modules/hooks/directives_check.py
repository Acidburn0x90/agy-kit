#!/usr/bin/env python3
"""Deterministic directives, hook, mirror, and systemd unit drift checker (100% stdlib)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import xdg_config_home, xdg_home  # type: ignore

SOFT_CAP_BYTES = 12000
HARD_CAP_BYTES = 24000


def run_checks(
    *,
    agy_dir: Path | None = None,
    gemini_dir: Path | None = None,
    opencode_dir: Path | None = None,
    systemd_dir: Path | None = None,
) -> tuple[list[str], list[str]]:
    home = xdg_home()
    cfg = xdg_config_home()
    eff_agy = agy_dir or (cfg / "agy")
    eff_gem = gemini_dir or (home / ".gemini" / "config")
    eff_oc = opencode_dir or (cfg / "opencode")
    eff_sys = systemd_dir or (cfg / "systemd" / "user")

    errors: list[str] = []
    warnings: list[str] = []

    primary_gemini = eff_agy / "GEMINI.md"
    oc_agents = eff_oc / "AGENTS.md"
    oc_router = eff_oc / "agy-router.json"
    opencode_adapter_active = oc_router.is_file()

    if not primary_gemini.is_file():
        if not (opencode_adapter_active and oc_agents.is_file()):
            errors.append(f"Missing primary directives file: {primary_gemini}")
    else:
        raw = primary_gemini.read_bytes()
        size = len(raw)
        if size >= HARD_CAP_BYTES:
            errors.append(f"GEMINI.md exceeds hard cap ({size}B >= {HARD_CAP_BYTES}B)")
        elif size >= SOFT_CAP_BYTES:
            warnings.append(f"GEMINI.md exceeds soft cap ({size}B >= {SOFT_CAP_BYTES}B)")

        gem_mirror = eff_gem / "GEMINI.md"
        if gem_mirror.is_file() and gem_mirror.read_bytes() != raw:
            errors.append(f"Mirror drift detected in ~/.gemini/config/GEMINI.md ({gem_mirror})")

        if not opencode_adapter_active and oc_agents.is_file() and oc_agents.read_bytes() != raw:
            errors.append(f"Mirror drift detected in opencode/AGENTS.md ({oc_agents})")

    if opencode_adapter_active:
        if not oc_agents.is_file():
            errors.append(f"Missing OpenCode AGENTS.md: {oc_agents}")
        else:
            oc_size = len(oc_agents.read_bytes())
            if oc_size >= HARD_CAP_BYTES:
                errors.append(f"OpenCode AGENTS.md exceeds hard cap ({oc_size}B >= {HARD_CAP_BYTES}B)")
            elif oc_size >= SOFT_CAP_BYTES:
                warnings.append(f"OpenCode AGENTS.md exceeds soft cap ({oc_size}B >= {SOFT_CAP_BYTES}B)")
        try:
            json.loads(oc_router.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"Invalid OpenCode router config {oc_router}: {exc}")

    hooks_path = eff_agy / "hooks.json"
    if not hooks_path.is_file():
        if primary_gemini.is_file() or not opencode_adapter_active:
            errors.append(f"Missing hooks.json: {hooks_path}")
    else:
        try:
            doc = json.loads(hooks_path.read_text(encoding="utf-8"))
            for name, spec in doc.items():
                if not isinstance(spec, dict) or not spec.get("enabled", True):
                    continue
                for phase in ("SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop"):
                    entries = spec.get(phase, [])
                    if not isinstance(entries, list):
                        continue
                    for entry in entries:
                        sub = entry.get("hooks", [entry]) if isinstance(entry, dict) else []
                        for h in sub:
                            if not isinstance(h, dict):
                                continue
                            cmd = str(h.get("command", "")).strip()
                            if not cmd:
                                continue
                            target = Path(
                                cmd.replace("$HOME", str(home)).replace("${HOME}", str(home))
                            )
                            if not target.is_file() or not os.access(target, os.X_OK):
                                errors.append(f"Hook {name}.{phase} missing/non-executable: {target}")
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid hooks.json: {exc}")

    if eff_sys.is_dir():
        for svc in sorted(eff_sys.glob("agy-*.service")):
            for line in svc.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("ExecStart="):
                    exe = line.split("=", 1)[1].strip().split()[0].replace("%h", str(home))
                    ep = Path(exe)
                    if not ep.is_file() or not os.access(ep, os.X_OK):
                        errors.append(f"Unit {svc.name} ExecStart target missing/non-executable: {ep}")

    return errors, warnings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit directive mirrors, hooks, and systemd units.")
    parser.add_argument("--check", action="store_true", help="Run full check and exit non-zero on errors")
    parser.add_argument("--quiet-check", action="store_true", help="Emit single-line warning only on drift")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    errors, warnings = run_checks()
    if args.quiet_check:
        if errors:
            print(f"DRIFT | {len(errors)} error(s): {errors[0]}")
        return 0 if not errors else 1

    if args.json:
        print(json.dumps({"ok": not errors, "errors": errors, "warnings": warnings}, indent=2))
    else:
        status = "PASS" if not errors else "FAIL"
        print(f"agy-drift-check: {status} ({len(errors)} errors, {len(warnings)} warnings)")
        for e in errors:
            print(f"  ERROR: {e}", file=sys.stderr)
        for w in warnings:
            print(f"  WARN: {w}", file=sys.stderr)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
