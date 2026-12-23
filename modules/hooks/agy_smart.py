#!/usr/bin/env python3
"""Smart wrapper around agy-route-model that previews or invokes agy/opencode.

Default-safe: prints routing decision and exact command preview (--dry-run)
unless --exec is explicitly passed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import route_model  # type: ignore


def build_invocation(
    routing: dict[str, Any],
    prompt: str,
    *,
    print_mode: bool = False,
) -> list[str]:
    """Translate a route_model decision into a concrete agy or opencode argv."""
    target = str(routing.get("target") or "agy")
    model_id = str(routing.get("model_id") or "")
    effort = str(routing.get("effort") or "medium")

    if target == "agy":
        mode_flag = "-p" if print_mode else "-i"
        return ["agy", "--model", model_id, "--effort", effort, mode_flag, prompt]
    if target in ("opencode", "local"):
        return ["opencode", "run", "-m", model_id, prompt]
    raise ValueError(f"Unsupported routing target: {target!r}")


def plan_smart_run(
    prompt: str,
    *,
    plan: str = route_model.DEFAULT_PLAN,
    use_llm: bool = True,
    confidence_threshold: float = route_model.DEFAULT_CONFIDENCE_THRESHOLD,
    print_mode: bool = False,
    burn_override: str | None = None,
    brain_dir: Path | None = None,
    sessions_db: Path | None = None,
    opencode_db: Path | None = None,
    calibration_path: Path | None = None,
    local_url: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    routing = route_model.route_task(
        prompt,
        plan=plan,
        use_llm=use_llm,
        confidence_threshold=confidence_threshold,
        burn_override=burn_override,
        brain_dir=brain_dir,
        sessions_db=sessions_db,
        opencode_db=opencode_db,
        calibration_path=calibration_path,
        local_url=local_url,
        now=now,
    )
    cmd = build_invocation(routing, prompt, print_mode=print_mode)
    return {
        "routing": routing,
        "command": cmd,
        "command_str": shlex.join(cmd),
        "executed": False,
        "returncode": None,
    }


def execute_smart_run(
    plan_result: dict[str, Any],
    *,
    runner: Any = subprocess.run,
) -> int:
    cmd = plan_result["command"]
    try:
        proc = runner(cmd, check=False)
        rc = int(getattr(proc, "returncode", 0))
    except FileNotFoundError:
        print(f"agy-smart: executable not found: {cmd[0]}", file=sys.stderr)
        rc = 127
    plan_result["executed"] = True
    plan_result["returncode"] = rc
    return rc


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agy-smart",
        description="Route a prompt via agy-route-model and preview (--dry-run, default) or invoke (--exec) agy/opencode.",
    )
    p.add_argument("prompt", nargs="*", help="Task prompt text (or pass via stdin)")
    default_plan = route_model.resolve_default_plan()
    p.add_argument(
        "--plan",
        choices=route_model.VALID_PLANS,
        default=default_plan,
        help=f"Google Antigravity plan dial (default: {default_plan})",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Preview routed command without executing (default)")
    mode.add_argument("--exec", dest="do_exec", action="store_true", help="Invoke the recommended agy/opencode command")
    p.add_argument("-p", "--print", dest="print_mode", action="store_true", help="Use non-interactive `agy -p` for agy targets")
    p.add_argument("--no-llm", action="store_true", help="Skip local :11437 LLM and use deterministic heuristic")
    p.add_argument(
        "--threshold",
        type=float,
        default=route_model.DEFAULT_CONFIDENCE_THRESHOLD,
        help=f"Local LLM confidence threshold (default: {route_model.DEFAULT_CONFIDENCE_THRESHOLD})",
    )
    p.add_argument("--json", action="store_true", help="Emit JSON payload")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    prompt = " ".join(args.prompt).strip()
    if not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()
    if not prompt:
        parser.error("Provide a prompt as positional arguments or via stdin.")

    result = plan_smart_run(
        prompt,
        plan=args.plan,
        use_llm=not args.no_llm,
        confidence_threshold=args.threshold,
        print_mode=args.print_mode,
    )

    if args.do_exec:
        rc = execute_smart_run(result)
        if args.json:
            print(json.dumps(result, indent=2))
        return rc

    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    r = result["routing"]
    cls = r["classification"]
    b = r["burn"]
    print(f"[agy-smart] dry-run | plan={r['plan']} | burn={r['burn_pressure'].upper()} (5h={b['pct_5h']:.1f}%, 7d={b['pct_7d']:.1f}%)")
    print(f"[agy-smart] depth={r['depth']} (conf={cls['confidence']:.2f}, source={cls['source']}) -> {r['target']} {r['model_id']} (effort={r['effort']})")
    print(f"[agy-smart] rationale: {r['rationale']}")
    for w in r.get("warnings") or []:
        print(f"[agy-smart] WARNING: {w}")
    print(f"[agy-smart] command: {result['command_str']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
