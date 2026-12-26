#!/usr/bin/env python3
"""Canonical stdin/stdout JSON hook dispatcher for agy-kit host adapters.

Designed as the single deterministic guard boundary shared by OpenCode v2 now
and Antigravity / Claude Code adapters later. Requires Python 3.11+ stdlib.
"""
from __future__ import annotations

import json
import sys

sys.dont_write_bytecode = True

if sys.version_info < (3, 11):
    ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    print(json.dumps({"decision": "deny", "reason": f"agy-kit[opencode]: Python >= 3.11 required, found {ver}"}))
    raise SystemExit(1)

import argparse
import copy
import importlib.util
import io
import os
from pathlib import Path
import shlex
import shutil
import tomllib
from typing import Any

DEFAULT_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOOKS_DIR = DEFAULT_PLUGIN_ROOT.parent.parent / "modules" / "hooks"
DEFAULT_CONFIG: dict[str, Any] = {
    "guards": {
        "coord_guard": True,
        "token_guard": True,
        "cmd_token_guard": True,
        "monitor_integrity_guard": True,
        "polkit_guard": True,
        "tdd_gate": True,
        "handoff_lint": True,
        "vault_guard": True,
        "monitor_integrity": {"extra_protected_paths": []},
        "vault_guard_config": {"locked_dirs": []},
    },
    "hooks": {
        "time_awareness": True,
        "memory_stop_sync": True,
        "timeout_ms": 10000,
    },
}
_FALSE_WORDS = frozenset({"0", "false", "off", "no"})
_TRUE_WORDS = frozenset({"1", "true", "on", "yes"})


def _xdg_home() -> Path:
    raw = os.environ.get("HOME", "").strip()
    return Path(raw) if raw and os.path.isabs(raw) else Path.home()


def _xdg_config_home() -> Path:
    raw = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(raw) if raw and os.path.isabs(raw) else (_xdg_home() / ".config")


def _load_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RuntimeError(f"failed to parse config {path}: {exc}") from exc


def _merge_config(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    ov_guards = overlay.get("guards")
    if isinstance(ov_guards, dict):
        for key in (
            "coord_guard",
            "token_guard",
            "cmd_token_guard",
            "monitor_integrity_guard",
            "polkit_guard",
            "tdd_gate",
            "handoff_lint",
            "vault_guard",
        ):
            if isinstance(ov_guards.get(key), bool):
                out["guards"][key] = ov_guards[key]
        mi_tbl = ov_guards.get("monitor_integrity")
        if isinstance(mi_tbl, dict) and isinstance(mi_tbl.get("extra_protected_paths"), list):
            out["guards"]["monitor_integrity"]["extra_protected_paths"] = [
                str(p) for p in mi_tbl["extra_protected_paths"] if isinstance(p, str) and p.strip()
            ]
        vg_tbl = ov_guards.get("vault_guard")
        if isinstance(vg_tbl, dict) and isinstance(vg_tbl.get("locked_dirs"), list):
            out["guards"]["vault_guard_config"]["locked_dirs"] = [
                str(p) for p in vg_tbl["locked_dirs"] if isinstance(p, str) and p.strip()
            ]
    ov_hooks = overlay.get("hooks")
    if isinstance(ov_hooks, dict):
        for key in ("time_awareness", "memory_stop_sync"):
            if isinstance(ov_hooks.get(key), bool):
                out["hooks"][key] = ov_hooks[key]
        if isinstance(ov_hooks.get("timeout_ms"), int) and ov_hooks["timeout_ms"] > 0:
            out["hooks"]["timeout_ms"] = ov_hooks["timeout_ms"]
    return out


def _find_project_config(cwd: str, workspace_paths: list[str] | None = None) -> Path | None:
    roots: list[str] = []
    if cwd:
        roots.append(cwd)
    if workspace_paths:
        roots.extend(w for w in workspace_paths if isinstance(w, str) and w.strip())
    for raw_root in roots:
        try:
            cur = Path(os.path.abspath(os.path.expanduser(raw_root)))
        except OSError:
            continue
        for anc in (cur, *cur.parents):
            cand = anc / ".agy-kit.toml"
            if cand.is_file():
                return cand
    return None


def load_effective_config(cwd: str = "", workspace_paths: list[str] | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    global_cfg = _xdg_config_home() / "agy-kit" / "agy-kit.toml"
    cfg = _merge_config(cfg, _load_toml(global_cfg))
    proj_cfg = _find_project_config(cwd, workspace_paths)
    if proj_cfg is not None:
        cfg = _merge_config(cfg, _load_toml(proj_cfg))
    tdd_env = os.environ.get("AGY_TDD_GATE", "").strip().lower()
    if tdd_env in _FALSE_WORDS:
        cfg["guards"]["tdd_gate"] = False
    elif tdd_env in _TRUE_WORDS:
        cfg["guards"]["tdd_gate"] = True
    cfg["sources"] = {
        "global": str(global_cfg) if global_cfg.is_file() else None,
        "project": str(proj_cfg) if proj_cfg is not None else None,
    }
    return cfg


def _require_readable(path: Path, label: str) -> None:
    if not path.is_file() or not os.access(path, os.R_OK):
        raise FileNotFoundError(f"guard '{label}' missing or unreadable: {path}")


def _load_module(alias: str, path: Path, *, hooks_dir: Path, engine_dir: Path):
    _require_readable(path, alias)
    for d in (str(engine_dir), str(hooks_dir)):
        if d not in sys.path:
            sys.path.insert(0, d)
    spec = importlib.util.spec_from_file_location(alias, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"unable to load Python module spec: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


def _invoke_main_with_json(mod: Any, script_path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    in_buf = io.StringIO(json.dumps(payload))
    out_buf = io.StringIO()
    old_in, old_out, old_argv = sys.stdin, sys.stdout, sys.argv
    sys.stdin = in_buf
    sys.stdout = out_buf
    sys.argv = [str(script_path)]
    try:
        try:
            rc = mod.main([])
        except TypeError:
            rc = mod.main()
    finally:
        sys.stdin = old_in
        sys.stdout = old_out
        sys.argv = old_argv
    if rc not in (0, None):
        raise RuntimeError(f"{script_path.name} exited with code {rc}")
    raw_out = out_buf.getvalue().strip()
    if not raw_out:
        return {}
    parsed = json.loads(raw_out)
    if not isinstance(parsed, dict):
        raise RuntimeError(f"{script_path.name} returned non-object JSON")
    return parsed


def _extract_inject_steps(res: dict[str, Any]) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    if isinstance(res.get("injectSteps"), list):
        steps.extend(s for s in res["injectSteps"] if isinstance(s, dict))
    msg = res.get("systemMessage")
    if isinstance(msg, str) and msg.strip():
        steps.append({"systemMessage": {"systemMessage": msg.strip()}})
    elif isinstance(msg, dict) and isinstance(msg.get("systemMessage"), str) and msg["systemMessage"].strip():
        steps.append({"systemMessage": {"systemMessage": msg["systemMessage"].strip()}})
    if isinstance(res.get("additionalContext"), str) and res["additionalContext"].strip():
        steps.append({"systemMessage": {"systemMessage": res["additionalContext"].strip()}})
    return steps


def _run_one_guard(
    name: str,
    payload: dict[str, Any],
    *,
    cfg: dict[str, Any],
    hooks_dir: Path,
    engine_dir: Path,
    plugin_root: Path,
) -> dict[str, Any]:
    if name == "monitor_integrity_guard":
        sp = engine_dir / "monitor_integrity_guard.py"
        mod = _load_module("agykit_mig", sp, hooks_dir=hooks_dir, engine_dir=engine_dir)
        return mod.handle_payload(
            payload,
            hooks_dir=hooks_dir,
            plugin_root=plugin_root,
            extra_protected_paths=cfg["guards"]["monitor_integrity"]["extra_protected_paths"],
        )

    if name == "handoff_lint":
        sp = engine_dir / "handoff_lint.py"
        mod = _load_module("agykit_handoff_lint", sp, hooks_dir=hooks_dir, engine_dir=engine_dir)
        return mod.handle_hook_payload(payload)

    if name == "tdd_gate":
        sp = engine_dir / "smart_tdd.py"
        _require_readable(hooks_dir / "tdd_gate.py", "tdd_gate")
        mod = _load_module("agykit_smart_tdd", sp, hooks_dir=hooks_dir, engine_dir=engine_dir)
        return mod.handle_smart_tdd(payload, enabled=cfg["guards"]["tdd_gate"], hooks_dir=hooks_dir)

    if name == "cmd_token_guard":
        sp = hooks_dir / "cmd_token_guard.py"
        mod = _load_module("agykit_cmd_token_guard", sp, hooks_dir=hooks_dir, engine_dir=engine_dir)
        old_bin = os.environ.get("AGY_STREAM_CAP_BIN")
        injected = False
        if not old_bin and shutil.which("stream-cap") is None:
            sc_path = hooks_dir / "stream_cap.py"
            _require_readable(sc_path, "stream_cap")
            os.environ["AGY_STREAM_CAP_BIN"] = f"{shlex.quote(sys.executable)} -B {shlex.quote(str(sc_path))}"
            injected = True
        try:
            return mod.handle_payload(payload)
        finally:
            if injected:
                os.environ.pop("AGY_STREAM_CAP_BIN", None)

    if name == "vault_guard":
        sp = hooks_dir / "vault_guard.py"
        mod = _load_module("agykit_vault_guard", sp, hooks_dir=hooks_dir, engine_dir=engine_dir)
        extra_dirs = cfg["guards"]["vault_guard_config"]["locked_dirs"]
        old_locked = os.environ.get("AGY_LOCKED_VAULT_DIRS")
        if extra_dirs:
            parts = [p for p in (old_locked or "").split(os.pathsep) if p.strip()]
            parts.extend(extra_dirs)
            os.environ["AGY_LOCKED_VAULT_DIRS"] = os.pathsep.join(parts)
        try:
            return mod.handle_payload(payload)
        finally:
            if extra_dirs:
                if old_locked is None:
                    os.environ.pop("AGY_LOCKED_VAULT_DIRS", None)
                else:
                    os.environ["AGY_LOCKED_VAULT_DIRS"] = old_locked

    script_map = {
        "token_guard": "token_guard.py",
        "polkit_guard": "polkit_guard.py",
        "coord_guard": "coord_guard.py",
        "time_awareness": "time_awareness.py",
        "memory_stop_sync": "memory_stop_sync.py",
    }
    if name not in script_map:
        raise ValueError(f"unknown guard: {name}")
    sp = hooks_dir / script_map[name]
    mod = _load_module(f"agykit_{name}", sp, hooks_dir=hooks_dir, engine_dir=engine_dir)
    if name in ("token_guard", "polkit_guard") and hasattr(mod, "handle_payload"):
        return mod.handle_payload(payload)
    if name == "coord_guard" and hasattr(mod, "handle_hook"):
        return mod.handle_hook(payload)
    return _invoke_main_with_json(mod, sp, payload)


def dispatch_payload(
    payload: dict[str, Any],
    *,
    hooks_dir: Path,
    engine_dir: Path,
    plugin_root: Path,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"decision": "deny", "reason": "agy-kit[opencode]: payload must be a JSON object"}

    event = str(payload.get("hookEventName") or payload.get("event") or "").strip()
    cwd = str(payload.get("cwd") or os.getcwd())
    ws_paths = payload.get("workspacePaths") if isinstance(payload.get("workspacePaths"), list) else None
    cfg = load_effective_config(cwd, ws_paths)
    guards = cfg["guards"]
    hooks = cfg["hooks"]

    if event == "PreToolUse":
        tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        tool_name = str(tc.get("name") or "").strip().lower()
        work_payload = copy.deepcopy(payload)
        work_args = work_payload.setdefault("toolCall", {}).setdefault("args", {})
        if not isinstance(work_args, dict):
            return {"decision": "deny", "reason": "agy-kit[opencode]: toolCall.args must be an object"}

        if tool_name in ("read_file", "view_file"):
            plan = ["token_guard"] if guards["token_guard"] else []
        elif tool_name in ("write_file", "edit_file", "write_to_file", "replace_file_content"):
            plan = [
                g
                for g in ("vault_guard", "monitor_integrity_guard", "tdd_gate", "coord_guard")
                if guards[g] or (g == "tdd_gate" and (engine_dir / "smart_tdd.py").is_file())
            ]
        elif tool_name == "run_command":
            plan = []
            for g in ("vault_guard", "monitor_integrity_guard", "polkit_guard", "tdd_gate", "cmd_token_guard", "coord_guard"):
                if g == "polkit_guard" and sys.platform != "linux":
                    continue
                if guards[g] or g == "tdd_gate":
                    plan.append(g)
        else:
            return {"decision": "allow"}

        overwrites: dict[str, Any] = {}
        for g in plan:
            res = _run_one_guard(g, work_payload, cfg=cfg, hooks_dir=hooks_dir, engine_dir=engine_dir, plugin_root=plugin_root)
            if not isinstance(res, dict):
                raise RuntimeError(f"guard '{g}' returned non-dict response")
            if res.get("decision") == "deny":
                return {"decision": "deny", "reason": res.get("reason") or f"Blocked by {g}"}
            ow = res.get("overwrite")
            if isinstance(ow, dict):
                overwrites.update(ow)
                if tool_name == "run_command" and isinstance(ow.get("CommandLine"), str):
                    work_args["CommandLine"] = ow["CommandLine"]
                elif tool_name in ("read_file", "view_file"):
                    for rk in ("StartLine", "EndLine"):
                        if rk in ow:
                            work_args[rk] = ow[rk]
        out: dict[str, Any] = {"decision": "allow"}
        if overwrites:
            out["overwrite"] = overwrites
        return out

    if event == "PostToolUse":
        tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        tool_name = str(tc.get("name") or "").strip().lower()
        plan = []
        if tool_name in ("write_file", "edit_file", "write_to_file", "replace_file_content"):
            if guards["handoff_lint"]:
                plan.append("handoff_lint")
            plan.append("tdd_gate")
        elif tool_name == "run_command":
            plan.append("tdd_gate")
        if guards["coord_guard"]:
            plan.append("coord_guard")

        steps: list[dict[str, Any]] = []
        for g in plan:
            res = _run_one_guard(g, payload, cfg=cfg, hooks_dir=hooks_dir, engine_dir=engine_dir, plugin_root=plugin_root)
            if isinstance(res, dict) and res.get("decision") == "deny":
                return {"decision": "deny", "reason": res.get("reason") or f"PostToolUse blocked by {g}"}
            if isinstance(res, dict):
                steps.extend(_extract_inject_steps(res))
        out = {"decision": "allow"}
        if steps:
            out["injectSteps"] = steps
        return out

    if event == "PreInvocation":
        steps: list[dict[str, Any]] = []
        for g in ("time_awareness", "coord_guard"):
            if g == "time_awareness" and not hooks["time_awareness"]:
                continue
            if g == "coord_guard" and not guards["coord_guard"]:
                continue
            res = _run_one_guard(g, payload, cfg=cfg, hooks_dir=hooks_dir, engine_dir=engine_dir, plugin_root=plugin_root)
            if isinstance(res, dict) and res.get("decision") == "deny":
                return {"decision": "deny", "reason": res.get("reason") or f"PreInvocation blocked by {g}"}
            steps.extend(_extract_inject_steps(res))
        return {"decision": "allow", "injectSteps": steps}

    if event == "Stop":
        res = _run_one_guard("tdd_gate", payload, cfg=cfg, hooks_dir=hooks_dir, engine_dir=engine_dir, plugin_root=plugin_root)
        if isinstance(res, dict) and res.get("decision") == "deny":
            return res
        if hooks["memory_stop_sync"]:
            ms_res = _run_one_guard("memory_stop_sync", payload, cfg=cfg, hooks_dir=hooks_dir, engine_dir=engine_dir, plugin_root=plugin_root)
            if isinstance(ms_res, dict) and ms_res.get("decision") == "deny":
                return ms_res
        if isinstance(res, dict) and res.get("decision") == "continue":
            return res
        return {"decision": "allow"}

    return {"decision": "deny", "reason": f"agy-kit[opencode]: unknown hookEventName '{event}'"}


def run_doctor(*, hooks_dir: Path, engine_dir: Path, plugin_root: Path, cwd: str = "") -> dict[str, Any]:
    errors: list[str] = []
    required_files = [
        hooks_dir / "agy_core.py",
        hooks_dir / "coord_guard.py",
        hooks_dir / "token_guard.py",
        hooks_dir / "cmd_token_guard.py",
        hooks_dir / "polkit_guard.py",
        hooks_dir / "vault_guard.py",
        hooks_dir / "tdd_gate.py",
        hooks_dir / "stream_cap.py",
        hooks_dir / "time_awareness.py",
        hooks_dir / "memory_stop_sync.py",
        hooks_dir / "prove_it.py",
        engine_dir / "hook_runner.py",
        engine_dir / "monitor_integrity_guard.py",
        engine_dir / "handoff_lint.py",
        engine_dir / "smart_tdd.py",
        engine_dir / "init_atlas.py",
    ]
    for path in required_files:
        if not path.is_file() or not os.access(path, os.R_OK):
            errors.append(f"missing or unreadable: {path}")

    repo_root = plugin_root.parent.parent
    skills_dir = repo_root / "modules" / "skills"
    skill_count = len(list(skills_dir.glob("*/SKILL.md"))) if skills_dir.is_dir() else 0
    if skill_count == 0:
        errors.append(f"no skills found under {skills_dir}")

    atlas_starter = repo_root / "modules" / "atlas-starter" / "00-ATLAS.md"
    if not atlas_starter.is_file():
        errors.append(f"missing Atlas starter router: {atlas_starter}")

    cfg = load_effective_config(cwd or os.getcwd())
    return {
        "ok": len(errors) == 0,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "pluginRoot": str(plugin_root),
        "hooksDir": str(hooks_dir),
        "skillsCount": skill_count,
        "atlasStarterReady": atlas_starter.is_file(),
        "configSources": cfg.get("sources"),
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Canonical agy-kit hook runner.")
    parser.add_argument("--hooks-dir", type=Path, default=DEFAULT_HOOKS_DIR)
    parser.add_argument("--plugin-root", type=Path, default=DEFAULT_PLUGIN_ROOT)
    parser.add_argument("--dump-config", action="store_true")
    parser.add_argument("--doctor", action="store_true")
    parser.add_argument("--cwd", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    engine_dir = args.plugin_root / "engine"

    if args.dump_config:
        try:
            print(json.dumps(load_effective_config(args.cwd or os.getcwd()), indent=2))
            return 0
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stdout)
            return 1

    if args.doctor:
        report = run_doctor(hooks_dir=args.hooks_dir, engine_dir=engine_dir, plugin_root=args.plugin_root, cwd=args.cwd)
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1

    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print(json.dumps({"decision": "deny", "reason": "agy-kit[opencode]: empty JSON payload"}))
            return 1
        payload = json.loads(raw)
        out = dispatch_payload(payload, hooks_dir=args.hooks_dir, engine_dir=engine_dir, plugin_root=args.plugin_root)
    except Exception as exc:
        print(json.dumps({"decision": "deny", "reason": f"agy-kit[opencode]: hook_runner error: {exc}"}))
        return 1

    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
