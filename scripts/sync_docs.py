#!/usr/bin/env python3
"""Generate and verify repo-truth documentation blocks (stdlib-only, zero-PII).

Computes live counts and pinned CI toolchain metadata directly from disk and
synchronizes `<!-- BEGIN:AUTOGEN:<NAME> -->` / `<!-- END:AUTOGEN:<NAME> -->`
blocks inside `README.md` and `docs/SYSTEM-QUICKREF.md`.

Stream contract:
- `--json` emits structured JSON on stdout.
- Human diagnostics and unified diffs go to stderr.
- `--write` updates changed files atomically (temp file + fsync + os.replace).
- `--check` exits 0 when every target doc matches repo truth, 1 otherwise.
"""
from __future__ import annotations

import argparse
import ast
from collections.abc import Callable
import difflib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import tomllib
from typing import Any
import unittest

sys.dont_write_bytecode = True

TARGET_DOCS: tuple[str, ...] = ("README.md", "docs/SYSTEM-QUICKREF.md")

_BEGIN_MARKER_RE = re.compile(r"^<!-- BEGIN:AUTOGEN:([A-Z0-9_]+) -->$")
_END_MARKER_RE = re.compile(r"^<!-- END:AUTOGEN:([A-Z0-9_]+) -->$")
_MATRIX_PY_RE = re.compile(r"^\s*python-version:\s*\[([^\]]+)\]", re.MULTILINE)
_ACTIONLINT_VER_RE = re.compile(r'ACTIONLINT_VERSION="(\d+\.\d+\.\d+)"')
_RUFF_VER_RE = re.compile(r"\bruff==(\d+\.\d+\.\d+)\b")
_PYYAML_VER_RE = re.compile(r"\bpyyaml==(\d+\.\d+\.\d+)\b")
_RUNS_ON_RE = re.compile(r"^\s*runs-on:\s*([^\s#]+)", re.MULTILINE)
_USES_PIN_RE = re.compile(
    r"^\s*-?\s*uses:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)@([0-9a-f]{40})\s+#\s+(v\d+\.\d+\.\d+)\s*$",
    re.MULTILINE,
)


def _extract_single_version(pattern: re.Pattern[str], text: str, label: str) -> str:
    found = sorted(set(pattern.findall(text)))
    if not found:
        raise ValueError(f"Could not find pinned {label} version in .github/workflows/ci.yml")
    if len(found) > 1:
        raise ValueError(f"Conflicting {label} versions in .github/workflows/ci.yml: {found}")
    return found[0]


def _parse_valid_profiles(config_path: Path) -> tuple[str, ...]:
    tree = ast.parse(config_path.read_text(encoding="utf-8"), filename=str(config_path))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "VALID_PROFILES":
                    value = ast.literal_eval(node.value)
                    if isinstance(value, tuple) and all(isinstance(item, str) for item in value):
                        return value
    raise ValueError(f"Could not locate VALID_PROFILES tuple in {config_path}")


def _discover_tests(repo_root: Path) -> dict[str, Any]:
    tests_dir = repo_root / "tests"
    if not tests_dir.is_dir():
        raise FileNotFoundError(f"Missing tests directory: {tests_dir}")

    test_files = sorted(p.name for p in tests_dir.glob("test_*.py") if p.is_file())
    root_str = str(repo_root.resolve())
    saved_path = list(sys.path)
    saved_dont_write = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        if root_str not in sys.path:
            sys.path.insert(0, root_str)
        loader = unittest.TestLoader()
        suite = loader.discover(start_dir=str(tests_dir.resolve()))
        if loader.errors:
            joined = "\n".join(loader.errors)
            raise RuntimeError(f"unittest discovery reported errors:\n{joined}")
    finally:
        sys.path[:] = saved_path
        sys.dont_write_bytecode = saved_dont_write

    def _count_suite(node: unittest.TestSuite | unittest.TestCase) -> int:
        if isinstance(node, unittest.TestSuite):
            return sum(_count_suite(child) for child in node)
        return 1

    return {
        "count": _count_suite(suite),
        "file_count": len(test_files),
        "files": test_files,
    }


def _parse_ci_toolchain(ci_path: Path) -> dict[str, Any]:
    text = ci_path.read_text(encoding="utf-8")
    matrix_match = _MATRIX_PY_RE.search(text)
    if not matrix_match:
        raise ValueError("Could not find matrix python-version list in .github/workflows/ci.yml")
    python_versions = [
        item.strip().strip('"').strip("'")
        for item in matrix_match.group(1).split(",")
        if item.strip()
    ]
    if not python_versions:
        raise ValueError("Empty matrix python-version list in .github/workflows/ci.yml")

    runners = sorted(set(_RUNS_ON_RE.findall(text)))
    if not runners:
        raise ValueError("Could not find runs-on values in .github/workflows/ci.yml")

    actions_map: dict[tuple[str, str, str], dict[str, str]] = {}
    for action, sha, ref in _USES_PIN_RE.findall(text):
        actions_map[(action, ref, sha)] = {"action": action, "ref": ref, "sha": sha}
    actions = [actions_map[key] for key in sorted(actions_map)]

    return {
        "runners": runners,
        "python_versions": python_versions,
        "actionlint": _extract_single_version(_ACTIONLINT_VER_RE, text, "actionlint"),
        "ruff": _extract_single_version(_RUFF_VER_RE, text, "ruff"),
        "pyyaml": _extract_single_version(_PYYAML_VER_RE, text, "pyyaml"),
        "actions": actions,
    }


def collect_metrics(repo_root: Path) -> dict[str, Any]:
    """Compute live repository metrics directly from disk."""
    root = repo_root.resolve()

    skills_dir = root / "modules" / "skills"
    skill_items = sorted(p.parent.name for p in skills_dir.glob("*/SKILL.md") if p.is_file())

    hooks_dir = root / "modules" / "hooks"
    hook_py = sorted(p.name for p in hooks_dir.glob("*.py") if p.is_file())
    hook_sh = sorted(p.name for p in hooks_dir.glob("*.sh") if p.is_file())

    integ_dir = root / "modules" / "integrations"
    integ_py = sorted(p.name for p in integ_dir.glob("*.py") if p.is_file())
    integ_tmpl = sorted(p.name for p in integ_dir.glob("*.toml.tmpl") if p.is_file())
    systemd_dir = integ_dir / "systemd"
    timers = sorted(p.name for p in systemd_dir.glob("*.timer") if p.is_file())
    services = sorted(p.name for p in systemd_dir.glob("*.service.tmpl") if p.is_file())

    example_toml = tomllib.loads((root / "agy-kit.example.toml").read_text(encoding="utf-8"))
    raw_profiles = example_toml.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ValueError("Missing [profiles.*] tables in agy-kit.example.toml")
    profile_names = list(raw_profiles.keys())
    valid_profiles = _parse_valid_profiles(root / "agy_kit" / "config.py")
    if tuple(profile_names) != valid_profiles:
        raise ValueError(
            f"Profile mismatch: agy-kit.example.toml={profile_names} vs config.py={list(valid_profiles)}"
        )

    profile_details: list[dict[str, Any]] = []
    for name in profile_names:
        entry = raw_profiles[name]
        profile_details.append(
            {
                "name": name,
                "extends": entry.get("extends"),
                "modules": list(entry.get("modules", [])),
            }
        )

    return {
        "skills": {
            "count": len(skill_items),
            "items": skill_items,
        },
        "hooks": {
            "count": len(hook_py),
            "files": hook_py,
            "shell_files": hook_sh,
            "total_files": len(hook_py) + len(hook_sh),
        },
        "integrations": {
            "count": len(integ_py),
            "python_modules": integ_py,
            "templates": integ_tmpl,
            "systemd_timers": timers,
            "systemd_services": services,
            "top_level_files": len(integ_py) + len(integ_tmpl),
            "total_files": len(integ_py) + len(integ_tmpl) + len(timers) + len(services),
        },
        "profiles": {
            "count": len(profile_names),
            "names": profile_names,
            "details": profile_details,
        },
        "tests": _discover_tests(root),
        "ci": _parse_ci_toolchain(root / ".github" / "workflows" / "ci.yml"),
    }


def _render_metrics(metrics: dict[str, Any], _rel_prefix: str) -> str:
    skills = metrics["skills"]
    hooks = metrics["hooks"]
    integ = metrics["integrations"]
    profiles = metrics["profiles"]
    tests = metrics["tests"]
    profile_list = ", ".join(f"`{name}`" for name in profiles["names"])
    sh_note = (
        f" + `{len(hooks['shell_files'])}` POSIX shell (`{'`, `'.join(hooks['shell_files'])}`)"
        if hooks["shell_files"]
        else ""
    )
    return "\n".join(
        [
            "| Metric | Count | Details |",
            "| :--- | ---: | :--- |",
            f"| **Workflow Skills** | **`{skills['count']}`** | `modules/skills/*/SKILL.md` |",
            f"| **Hook Modules** | **`{hooks['count']}`** `.py` | `{hooks['total_files']}` total files in `modules/hooks/`{sh_note} |",
            f"| **Integrations** | **`{integ['count']}`** `.py` | `{len(integ['templates'])}` `.toml.tmpl` templates + `{len(integ['systemd_timers'])}` `systemd --user` timer/service pairs (`{integ['total_files']}` files) |",
            f"| **Profiles** | **`{profiles['count']}`** | {profile_list} |",
            f"| **Unit Tests** | **`{tests['count']}`** | Discovered across `{tests['file_count']}` `tests/test_*.py` files via `unittest` |",
        ]
    )


def _render_ci_toolchain(metrics: dict[str, Any], _rel_prefix: str) -> str:
    ci = metrics["ci"]
    runners = ", ".join(f"`{r}`" for r in ci["runners"])
    py_matrix = ", ".join(f"`{v}`" for v in ci["python_versions"])
    actions_str = ", ".join(f"`{a['action']}` (`{a['ref']}`)" for a in ci["actions"])
    return "\n".join(
        [
            "| Component | Pinned Value | Source |",
            "| :--- | :--- | :--- |",
            f"| **Runner** | {runners} | `.github/workflows/ci.yml` |",
            f"| **Python Matrix** | {py_matrix} | `.github/workflows/ci.yml` |",
            f"| **`actionlint`** | `{ci['actionlint']}` | SHA-256 verified release binary |",
            f"| **`ruff`** | `{ci['ruff']}` | `uvx ruff=={ci['ruff']} check --config ruff.toml .` |",
            f"| **`pyyaml`** | `{ci['pyyaml']}` | Exact-pinned via `uv pip install` |",
            f"| **SHA-Pinned Actions** | {actions_str} | 40-char commit SHA pins |",
        ]
    )


def _render_profiles(metrics: dict[str, Any], _rel_prefix: str) -> str:
    skills_n = metrics["skills"]["count"]
    hooks_py = metrics["hooks"]["count"]
    hooks_sh = len(metrics["hooks"]["shell_files"])
    timers_n = len(metrics["integrations"]["systemd_timers"])
    module_notes = {
        "full_hooks": f"{hooks_py} `.py` + {hooks_sh} `.sh`",
        "skills": f"{skills_n} skills",
        "systemd_units": f"{timers_n} timer/service pairs",
    }
    lines = [
        f"Live profile definitions (`{metrics['profiles']['count']}` profiles verified against `agy-kit.example.toml` and `agy_kit/config.py`):",
        "",
        "| Profile | Extends | Added Modules | Live Module Counts |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for entry in metrics["profiles"]["details"]:
        extends = f"`{entry['extends']}`" if entry["extends"] else "—"
        modules = ", ".join(f"`{m}`" for m in entry["modules"])
        notes = [module_notes[m] for m in entry["modules"] if m in module_notes]
        note_str = ", ".join(notes) if notes else "—"
        lines.append(f"| `{entry['name']}` | {extends} | {modules} | {note_str} |")
    return "\n".join(lines)


def _render_skills(metrics: dict[str, Any], rel_prefix: str) -> str:
    skills = metrics["skills"]
    links = ", ".join(
        f"[`{name}`]({rel_prefix}modules/skills/{name}/SKILL.md)" for name in skills["items"]
    )
    return f"**Skills (`{skills['count']}`):** {links}"


def _render_hooks(metrics: dict[str, Any], _rel_prefix: str) -> str:
    hooks = metrics["hooks"]
    py_list = ", ".join(f"`{name}`" for name in hooks["files"])
    sh_list = ", ".join(f"`{name}`" for name in hooks["shell_files"])
    if sh_list:
        return f"**Hooks (`{hooks['count']}` `.py` + `{len(hooks['shell_files'])}` `.sh` = `{hooks['total_files']}` files):** {py_list}; shell: {sh_list}"
    return f"**Hooks (`{hooks['count']}` `.py`):** {py_list}"


def _render_integrations(metrics: dict[str, Any], _rel_prefix: str) -> str:
    integ = metrics["integrations"]
    py_list = ", ".join(f"`{name}`" for name in integ["python_modules"])
    tmpl_list = ", ".join(f"`{name}`" for name in integ["templates"])
    timer_list = ", ".join(f"`{name}`" for name in integ["systemd_timers"])
    return "\n".join(
        [
            f"**Integrations (`{integ['count']}` `.py` modules, `{len(integ['templates'])}` templates, `{len(integ['systemd_timers'])}` `systemd --user` timers):**",
            f"- Python modules: {py_list}",
            f"- Config templates: {tmpl_list}",
            f"- Systemd timers: {timer_list}",
        ]
    )


RENDERERS: dict[str, Callable[[dict[str, Any], str], str]] = {
    "METRICS": _render_metrics,
    "CI_TOOLCHAIN": _render_ci_toolchain,
    "PROFILES": _render_profiles,
    "SKILLS": _render_skills,
    "HOOKS": _render_hooks,
    "INTEGRATIONS": _render_integrations,
}


def render_document(
    text: str,
    rel_path: str,
    metrics: dict[str, Any],
) -> tuple[str, list[str]]:
    """Validate AUTOGEN markers and return (rendered_text, errors)."""
    rel_prefix = "../" if "/" in rel_path else ""
    errors: list[str] = []
    lines = text.splitlines()
    out_lines: list[str] = []
    open_name: str | None = None
    open_line = 0
    seen_names: set[str] = set()
    block_count = 0

    for lineno, line in enumerate(lines, start=1):
        begin_match = _BEGIN_MARKER_RE.match(line)
        end_match = _END_MARKER_RE.match(line)

        if begin_match:
            name = begin_match.group(1)
            if open_name is not None:
                errors.append(
                    f"{rel_path}:{lineno}: nested BEGIN:AUTOGEN:{name} inside unclosed {open_name} (opened at line {open_line})"
                )
                continue
            if name in seen_names:
                errors.append(f"{rel_path}:{lineno}: duplicate AUTOGEN block '{name}'")
                open_name = name
                open_line = lineno
                continue
            seen_names.add(name)
            open_name = name
            open_line = lineno
            block_count += 1
            out_lines.append(line)
            renderer = RENDERERS.get(name)
            if renderer is None:
                errors.append(f"{rel_path}:{lineno}: unknown AUTOGEN block '{name}'")
            else:
                out_lines.extend(renderer(metrics, rel_prefix).splitlines())
            continue

        if end_match:
            name = end_match.group(1)
            if open_name is None:
                errors.append(f"{rel_path}:{lineno}: orphan END:AUTOGEN:{name} without matching BEGIN")
                continue
            if name != open_name:
                errors.append(
                    f"{rel_path}:{lineno}: mismatched END:AUTOGEN:{name} (expected END:AUTOGEN:{open_name} from line {open_line})"
                )
                open_name = None
                continue
            open_name = None
            out_lines.append(line)
            continue

        if open_name is None:
            out_lines.append(line)

    if open_name is not None:
        errors.append(f"{rel_path}:{open_line}: unclosed BEGIN:AUTOGEN:{open_name}")
    if block_count == 0:
        errors.append(f"{rel_path}: no BEGIN/END:AUTOGEN markers found")

    rendered = "\n".join(out_lines)
    if text.endswith("\n"):
        rendered += "\n"
    return rendered, errors


def _atomic_write(path: Path, content: str) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()
        raise


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate and verify AUTOGEN documentation blocks from live repository state."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="Atomically update target docs.")
    mode.add_argument("--check", action="store_true", help="Verify target docs match repo truth.")
    parser.add_argument("--json", action="store_true", help="Emit computed metrics JSON to stdout.")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root directory (defaults to parent of scripts/).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    repo_root = args.repo_root.resolve()
    metrics = collect_metrics(repo_root)

    if args.json and not args.write and not args.check:
        print(json.dumps(metrics, indent=2))
        return 0

    do_write = bool(args.write)
    all_errors: list[str] = []
    drifted_files: list[str] = []
    updated_files: list[str] = []

    for rel in TARGET_DOCS:
        doc_path = repo_root / rel
        if not doc_path.is_file():
            all_errors.append(f"{rel}: target document does not exist")
            continue
        original = doc_path.read_text(encoding="utf-8")
        rendered, errors = render_document(original, rel, metrics)
        if errors:
            all_errors.extend(errors)
            continue
        if rendered != original:
            if do_write:
                _atomic_write(doc_path, rendered)
                updated_files.append(rel)
            else:
                drifted_files.append(rel)
                diff = difflib.unified_diff(
                    original.splitlines(keepends=True),
                    rendered.splitlines(keepends=True),
                    fromfile=f"a/{rel}",
                    tofile=f"b/{rel}",
                )
                sys.stderr.writelines(diff)

    if all_errors:
        for err in all_errors:
            print(f"[sync-docs] ERROR: {err}", file=sys.stderr)
        if args.json:
            print(json.dumps(metrics, indent=2))
        return 1

    if drifted_files:
        print(
            f"[sync-docs] DRIFT: {', '.join(drifted_files)} out of sync; run `PYTHONDONTWRITEBYTECODE=1 python3 -B scripts/sync_docs.py --write`.",
            file=sys.stderr,
        )
        if args.json:
            print(json.dumps(metrics, indent=2))
        return 1

    if args.json:
        print(json.dumps(metrics, indent=2))
    elif do_write:
        summary = ", ".join(updated_files) if updated_files else "none (already in sync)"
        print(f"[sync-docs] OK: updated {summary}", file=sys.stderr)
    else:
        print(f"[sync-docs] OK: {', '.join(TARGET_DOCS)} in sync with repo truth.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
