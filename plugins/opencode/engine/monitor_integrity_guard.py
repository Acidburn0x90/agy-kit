#!/usr/bin/env python3
"""Portable zero-PII PreToolUse guard protecting active guard surfaces."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

sys.dont_write_bytecode = True

DEFAULT_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOOKS_DIR = DEFAULT_PLUGIN_ROOT.parent.parent / "modules" / "hooks"
if str(DEFAULT_HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(DEFAULT_HOOKS_DIR))

from agy_core import UNPARSEABLE_INLINE_WRITE, find_shell_write_targets, xdg_config_home, xdg_home  # type: ignore

PATH_KEYS = ("Path", "AbsolutePath", "TargetFile", "target_file", "file_path", "path")
COMMAND_KEYS = ("CommandLine", "command", "cmd")
FILE_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "write_to_file",
        "replace_file_content",
        "apply_patch",
        "create_file",
        "delete_file",
        "move_file",
        "copy_file",
    }
)
PROTECTED_HOOK_NAMES = frozenset(
    {
        "tdd_gate.py",
        "guard_integrity_manifest.json",
        "token_guard.py",
        "cmd_token_guard.py",
        "memory_stop_sync.py",
        "session_start.sh",
        "time_awareness.py",
        "handoff_lint.py",
        "directives_check.py",
        "agy_core.py",
    }
)
PROTECTED_PLUGIN_FILES = frozenset({"index.mjs", "bridge.mjs", "config.mjs"})


def _resolve_real(raw: str, cwd: str) -> Path | None:
    if not raw or "\x00" in raw:
        return None
    expanded = os.path.expandvars(os.path.expanduser(raw.strip()))
    joined = expanded if os.path.isabs(expanded) else os.path.join(cwd, expanded)
    try:
        return Path(os.path.realpath(joined))
    except (OSError, ValueError):
        return None


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _protected_roots(
    *,
    hooks_dir: Path,
    plugin_root: Path,
    extra_protected_paths: list[str] | None,
    cwd: str,
) -> tuple[set[Path], list[Path]]:
    exact_files: set[Path] = set()
    script_dirs: list[Path] = []

    home = xdg_home()
    cfg_home = xdg_config_home()

    for cand_dir in (hooks_dir, home / ".gemini" / "config" / "scripts", cfg_home / "agy" / "scripts"):
        try:
            script_dirs.append(Path(os.path.realpath(cand_dir)))
        except OSError:
            continue

    for cand_file in (home / ".gemini" / "config" / "hooks.json", cfg_home / "agy" / "hooks.json"):
        try:
            exact_files.add(Path(os.path.realpath(cand_file)))
        except OSError:
            continue

    for fname in PROTECTED_PLUGIN_FILES:
        exact_files.add(Path(os.path.realpath(plugin_root / fname)))

    engine_dir = Path(os.path.realpath(plugin_root / "engine"))
    script_dirs.append(engine_dir)

    extra_exact: set[Path] = set()
    for raw in extra_protected_paths or []:
        resolved = _resolve_real(raw, cwd)
        if resolved is not None:
            extra_exact.add(resolved)

    return exact_files | extra_exact, script_dirs


def _is_protected(
    raw: str,
    cwd: str,
    *,
    exact_files: set[Path],
    script_dirs: list[Path],
    engine_dir: Path,
) -> bool:
    resolved = _resolve_real(raw, cwd)
    if resolved is None:
        return bool(str(raw).strip())
    if resolved in exact_files:
        return True
    for ef in exact_files:
        if ef.is_dir() and _is_under(resolved, ef):
            return True
    if _is_under(resolved, engine_dir) and resolved.suffix == ".py":
        return True
    for sdir in script_dirs:
        if _is_under(resolved, sdir):
            name = resolved.name
            if name.endswith("_guard.py") or name in PROTECTED_HOOK_NAMES:
                return True
    return False


def _iter_path_args(args: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key in PATH_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            out.append(val)
        elif isinstance(val, list):
            out.extend(v for v in val if isinstance(v, str) and v.strip())
    return out


def handle_payload(
    payload: dict[str, Any],
    *,
    hooks_dir: Path = DEFAULT_HOOKS_DIR,
    plugin_root: Path = DEFAULT_PLUGIN_ROOT,
    extra_protected_paths: list[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"decision": "deny", "reason": "monitor_integrity_guard (fail-closed): payload must be an object."}
    event = str(payload.get("hookEventName") or "").strip()
    if event and event != "PreToolUse":
        return {"decision": "allow"}
    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "deny", "reason": "monitor_integrity_guard (fail-closed): missing toolCall."}
    tool_name = str(tool_call.get("name") or "").strip().lower()
    args = tool_call.get("args")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return {"decision": "deny", "reason": "monitor_integrity_guard (fail-closed): toolCall.args must be an object."}

    if os.environ.get("AGY_ALLOW_GUARD_EDIT") == "1":
        return {"decision": "allow"}

    raw_cwd = payload.get("cwd")
    cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd.strip() else os.getcwd()
    exact_files, script_dirs = _protected_roots(
        hooks_dir=hooks_dir,
        plugin_root=plugin_root,
        extra_protected_paths=extra_protected_paths,
        cwd=cwd,
    )
    engine_dir = Path(os.path.realpath(plugin_root / "engine"))

    if tool_name in FILE_WRITE_TOOLS:
        for raw_path in _iter_path_args(args):
            if _is_protected(raw_path, cwd, exact_files=exact_files, script_dirs=script_dirs, engine_dir=engine_dir):
                return {
                    "decision": "deny",
                    "reason": (
                        f"monitor_integrity_guard: unauthorized edit to immutable guard surface '{raw_path}'. "
                        "Set AGY_ALLOW_GUARD_EDIT=1 for authorized maintenance."
                    ),
                }
        return {"decision": "allow"}

    if tool_name == "run_command":
        cmds: list[str] = []
        for ck in COMMAND_KEYS:
            if ck not in args or args[ck] is None:
                continue
            cv = args[ck]
            if not isinstance(cv, str):
                return {"decision": "deny", "reason": "monitor_integrity_guard (fail-closed): invalid command arg."}
            if cv.strip():
                cmds.append(cv)
        if len(set(cmds)) > 1:
            return {"decision": "deny", "reason": "monitor_integrity_guard (fail-closed): conflicting command args."}
        for command in cmds:
            for target in find_shell_write_targets(command, cwd=cwd):
                if target == UNPARSEABLE_INLINE_WRITE:
                    return {
                        "decision": "deny",
                        "reason": (
                            "monitor_integrity_guard: unparseable inline shell write denied (fail-closed). "
                            "Set AGY_ALLOW_GUARD_EDIT=1 for authorized maintenance."
                        ),
                    }
                if _is_protected(target, cwd, exact_files=exact_files, script_dirs=script_dirs, engine_dir=engine_dir):
                    return {
                        "decision": "deny",
                        "reason": (
                            f"monitor_integrity_guard: unauthorized shell write to immutable guard surface '{target}'. "
                            "Set AGY_ALLOW_GUARD_EDIT=1 for authorized maintenance."
                        ),
                    }
        return {"decision": "allow"}

    return {"decision": "allow"}


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else None
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "monitor_integrity_guard (fail-closed): malformed JSON."}))
        return 0
    print(json.dumps(handle_payload(payload)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
