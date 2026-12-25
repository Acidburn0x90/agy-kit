#!/usr/bin/env python3
"""Smart-strict TDD gate wrapper reusing agy-kit's modules/hooks/tdd_gate.py.

Defaults ON for code edits (.py, .rs, .js, .mjs, .ts, .tsx, .go, .java, .c, .h,
.cpp, .cs, .sh) while allowing docs/configs (.md, .toml, .json, .yml, .yaml,
.txt, .gitignore, .env.example, LICENSE) and honoring clean opt-out via
.agy-kit.toml ([guards] tdd_gate = false) or AGY_TDD_GATE=0.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re
import sys
from typing import Any

sys.dont_write_bytecode = True

DEFAULT_HOOKS_DIR = Path(__file__).resolve().parent.parent.parent.parent / "modules" / "hooks"
SMART_EXTRA_PROD_EXTENSIONS = frozenset({".mjs", ".sh"})
DOC_CONFIG_EXTENSIONS = frozenset({".md", ".toml", ".json", ".yml", ".yaml", ".txt"})
DOC_CONFIG_NAMES = frozenset({".gitignore", ".env.example", "license"})
EXTRA_TEST_SUFFIXES = (
    ".test.mjs",
    ".spec.mjs",
    ".test.tsx",
    ".spec.tsx",
    ".test.jsx",
    ".spec.jsx",
    "_test.go",
    "_test.rs",
    "_test.c",
    "_test.cpp",
    "_test.sh",
)
NODE_NON_EXEC_FLAGS = frozenset({"--help", "-h", "--version", "-v", "--dry-run"})
EXTRA_NODE_FAIL_RE = re.compile(r"(?:\bfail\s+[1-9]\d*\b|^not ok\s+\d+\b|✖\s)", re.IGNORECASE | re.MULTILINE)


def _load_tdd_module(hooks_dir: Path):
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    alias = "agykit_base_tdd_gate"
    if alias in sys.modules:
        return sys.modules[alias]
    path = hooks_dir / "tdd_gate.py"
    spec = importlib.util.spec_from_file_location(alias, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"unable to load tdd_gate.py from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


def _is_doc_or_config(p: Path) -> bool:
    name_low = p.name.lower()
    if name_low in DOC_CONFIG_NAMES:
        return True
    return p.suffix.lower() in DOC_CONFIG_EXTENSIONS


def handle_smart_tdd(
    payload: dict[str, Any],
    *,
    enabled: bool = True,
    hooks_dir: Path = DEFAULT_HOOKS_DIR,
) -> dict[str, Any]:
    mod = _load_tdd_module(hooks_dir)
    orig_prod = mod.PROD_EXTENSIONS
    orig_is_test = mod._is_test_path
    orig_is_exec = mod._is_exec_test_segment
    orig_fail_re = mod.RUNNER_FAILURE_SUMMARY_RE
    orig_gate_active = mod._gate_active

    def _smart_is_test_path(p: Path) -> bool:
        if orig_is_test(p):
            return True
        name_low = p.name.lower()
        return name_low.endswith(EXTRA_TEST_SUFFIXES)

    def _smart_is_exec_test_segment(tokens: list[str]) -> bool:
        if orig_is_exec(tokens):
            return True
        argv = mod.strip_cmd_wrappers(tokens)
        if not argv:
            return False
        base = os.path.basename(argv[0])
        if base == "node" and "--test" in argv[1:]:
            return not any(tok in NODE_NON_EXEC_FLAGS for tok in argv[1:])
        return False

    combined_fail_re = re.compile(
        f"(?:{orig_fail_re.pattern})|(?:{EXTRA_NODE_FAIL_RE.pattern})",
        re.IGNORECASE | re.MULTILINE,
    )

    try:
        mod.PROD_EXTENSIONS = orig_prod | SMART_EXTRA_PROD_EXTENSIONS
        mod._is_test_path = _smart_is_test_path
        mod._is_exec_test_segment = _smart_is_exec_test_segment
        mod.RUNNER_FAILURE_SUMMARY_RE = combined_fail_re
        mod._gate_active = lambda *_a, **_k: bool(enabled)

        event = str(payload.get("hookEventName") or "").strip()
        tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        tool_name = str(tc.get("name") or "").strip().lower()
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        if event == "PreToolUse" and tool_name in mod.FILE_EDIT_TOOLS:
            raw_path = next(
                (args.get(k) for k in mod.PATH_KEYS if isinstance(args.get(k), str) and args.get(k).strip()),
                "",
            )
            if raw_path:
                tp = Path(raw_path)
                if _is_doc_or_config(tp) and not mod._is_char_test(tp) and tp.name != ".tdd-gate":
                    return {"decision": "allow"}

        return mod.handle_payload(payload)
    finally:
        mod.PROD_EXTENSIONS = orig_prod
        mod._is_test_path = orig_is_test
        mod._is_exec_test_segment = orig_is_exec
        mod.RUNNER_FAILURE_SUMMARY_RE = orig_fail_re
        mod._gate_active = orig_gate_active
