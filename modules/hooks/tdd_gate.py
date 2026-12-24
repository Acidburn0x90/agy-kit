#!/usr/bin/env python3
"""Deterministic TDD & Characterization Test Lifecycle Hook.

- Always-on: protects `tests/characterization/` unless AGY_ALLOW_CHAR_TEST_EDIT=1.
- Opt-in (`.tdd-gate` in workspace or AGY_TDD_GATE=1): enforces failing test execution
  (`red_verified`) before production source modifications, and blocks `Stop` until
  post-edit tests pass (`green_verified`).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import (  # type: ignore
    _POSIX_SHELLS,
    UNPARSEABLE_INLINE_WRITE,
    atomic_write_json,
    extract_command_substitutions,
    find_shell_write_targets,
    split_shell_segments,
    strip_cmd_wrappers,
    unwrap_shell_c_wrapper_with_pipefail,
    xdg_runtime_dir,
)

PROD_EXTENSIONS = frozenset(
    {
        ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".c", ".cpp", ".cc",
        ".h", ".hpp", ".cs", ".rs", ".go", ".rb", ".kt", ".swift",
    }
)
FILE_EDIT_TOOLS = frozenset({"write_file", "edit_file", "write_to_file", "replace_file_content"})
PATH_KEYS = ("Path", "TargetFile", "AbsolutePath", "target_file", "file_path", "path")
NON_EXEC_TEST_FLAGS = frozenset(
    {
        "--version", "-V", "--help", "-h", "--collect-only", "--co",
        "--setup-only", "--setup-plan", "--no-run", "--list", "-list", "--dry-run",
    }
)
PYTHON_BIN_RE = re.compile(r"^(?:.*/)?python3?(?:\.\d+)?$")
PYTHON_NOARG_FLAGS = frozenset({"-B", "-u", "-O", "-OO", "-E", "-s", "-I", "-q", "-S", "-v"})
PYTHON_ARG_FLAGS = frozenset({"-X", "-W"})
CLI_USAGE_ERR_RE = re.compile(
    r"(?:^|\n)\s*(?:(?:error:\s*)?usage:|"
    r"error:\s*(?:unrecognized|unknown|invalid|unexpected|missing)\s|"
    r"(?:pytest|python3?|cargo|go|npm|pnpm|yarn|mvn|gradle):\s*error:|"
    r"flag provided but not defined|no such option|unknown (?:option|flag)|"
    r"invalid option|unrecognized arguments?:|"
    r"(?:ba)?sh:\s*.*command not found|"
    r"no module named\s+(?:pytest|unittest)\b)",
    re.IGNORECASE,
)
ZERO_TESTS_RE = re.compile(
    r"(?:\bcollected 0 items\b|\bno tests ran\b|\bRan 0 tests\b)",
    re.IGNORECASE,
)
EXIT_CODE_TEXT_RE = re.compile(r"\bexited with code\s+(-?\d+)\b", re.IGNORECASE)
RUNNER_FAILURE_SUMMARY_RE = re.compile(
    r"(?:\b[1-9]\d*\s+(?:failed|errors?)\b|"
    r"(?:^|\n)\s*FAILED\s*(?:\(|\[|\S+::)|"
    r"\btest result:\s*FAILED\b|"
    r"(?:^|\n)\s*---\s*FAIL:|"
    r"(?:^|\n)FAIL\t)",
    re.IGNORECASE,
)


def _state_dir() -> Path:
    raw = os.environ.get("AGY_TDD_STATE_DIR", "").strip()
    p = Path(raw) if raw else (xdg_runtime_dir() / f"agy-tdd-gate-{os.getuid()}")
    if p.exists():
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise RuntimeError(f"Unsafe TDD state dir: {p}")
    else:
        p.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def _state_path(conv_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", conv_id or "default")
    return _state_dir() / f"{safe}.json"


def _load_state(conv_id: str) -> dict:
    sp = _state_path(conv_id)
    if sp.is_file() and not sp.is_symlink():
        try:
            return json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"phase": "idle"}
    return {"phase": "idle"}


def _is_test_path(p: Path) -> bool:
    name = p.name.lower()
    if name.startswith("test_") or name.endswith(("_test.py", ".test.ts", ".test.js", ".spec.ts", ".spec.js")):
        return True
    return any(seg in {"tests", "test", "__tests__"} for seg in p.parts)


def _is_char_test(p: Path) -> bool:
    parts = p.parts
    for i in range(len(parts) - 1):
        if parts[i] in ("tests", "test") and parts[i + 1] == "characterization":
            return True
    return False


def _gate_active(cwd: str | None, workspace_paths: list[str] | None = None) -> bool:
    if os.environ.get("AGY_TDD_GATE", "").strip() == "1":
        return True
    roots: list[str] = []
    if cwd:
        roots.append(cwd)
    if workspace_paths:
        roots.extend(ws for ws in workspace_paths if isinstance(ws, str) and ws.strip())
    for raw_root in roots:
        try:
            cur = Path(os.path.abspath(os.path.expanduser(raw_root)))
        except OSError:
            continue
        for anc in (cur, *cur.parents):
            if (anc / ".tdd-gate").exists():
                return True
            try:
                resolved_anc = anc.resolve()
            except OSError:
                continue
            if resolved_anc != anc and (resolved_anc / ".tdd-gate").exists():
                return True
    return False


def _resolve_target_path(raw: str, cwd: str | None) -> Path:
    expanded = os.path.expanduser(raw.strip())
    if cwd and not os.path.isabs(expanded):
        expanded = os.path.join(os.path.expanduser(cwd), expanded)
    return Path(os.path.abspath(expanded))


def _resolve_target_candidates(raw: str, cwd: str | None) -> tuple[Path, ...]:
    abs_p = _resolve_target_path(raw, cwd)
    try:
        real_p = Path(os.path.realpath(abs_p))
    except OSError:
        return (abs_p,)
    return (abs_p, real_p) if real_p != abs_p else (abs_p,)


_QUOTED_LIT_RE = re.compile(r"""(['"])((?:\\.|(?!\1).)*)\1""")


def _extract_ln_candidate_paths(cmd: str, cwd: str, _depth: int = 0) -> list[Path]:
    """Inspect ALL source and destination paths referenced by `ln` across segments."""
    if _depth > 5:
        return []
    out: list[Path] = []
    subs, _mal = extract_command_substitutions(cmd)
    for sub in subs:
        out.extend(_extract_ln_candidate_paths(sub, cwd, _depth=_depth + 1))

    rel_cd = ""
    for tokens, sep, _redirs in split_shell_segments(cmd):
        if not tokens:
            continue
        words = strip_cmd_wrappers(tokens)
        if not words:
            continue
        eff_cwd = (
            (rel_cd if os.path.isabs(rel_cd) else os.path.normpath(os.path.join(cwd, rel_cd)))
            if rel_cd
            else cwd
        )
        bname = os.path.basename(words[0])
        if bname == "cd" and sep in ("&&", ";", "\n"):
            pos_cd = [a for a in words[1:] if not a.startswith("-")]
            if pos_cd:
                d = os.path.expanduser(pos_cd[0])
                rel_cd = d if os.path.isabs(d) else (os.path.normpath(os.path.join(rel_cd, d)) if rel_cd else d)
            continue
        if bname in ("sudo", "doas", "pkexec") and len(words) > 1:
            j = 1
            while j < len(words) and words[j].startswith("-"):
                j += 2 if words[j] in ("-u", "--user") else 1
            words = strip_cmd_wrappers(words[j:])
            if not words:
                continue
            bname = os.path.basename(words[0])
        if bname in _POSIX_SHELLS:
            rest = words[1:]
            for idx, tok in enumerate(rest):
                if tok == "--":
                    break
                if tok == "-c" and idx + 1 < len(rest):
                    out.extend(_extract_ln_candidate_paths(rest[idx + 1], eff_cwd, _depth=_depth + 1))
                    break
                if tok.startswith("-c") and len(tok) > 2:
                    out.extend(_extract_ln_candidate_paths(tok[2:], eff_cwd, _depth=_depth + 1))
                    break
                if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
                    c_pos = tok.find("c", 1)
                    script = tok[c_pos + 1 :] if c_pos + 1 < len(tok) else (rest[idx + 1] if idx + 1 < len(rest) else "")
                    if script:
                        out.extend(_extract_ln_candidate_paths(script, eff_cwd, _depth=_depth + 1))
                    break
            continue
        if bname == "ln":
            is_sym = False
            t_dir: str | None = None
            pos_ln: list[str] = []
            j = 1
            while j < len(words):
                a = words[j]
                if a == "--":
                    pos_ln.extend(words[j + 1 :])
                    break
                if a in ("-s", "--symbolic") or (a.startswith("-") and not a.startswith("--") and "s" in a[1:]):
                    is_sym = True
                if a in ("-t", "--target-directory") and j + 1 < len(words):
                    t_dir = words[j + 1]
                    j += 2
                    continue
                if a.startswith("--target-directory="):
                    t_dir = a.split("=", 1)[1]
                    j += 1
                    continue
                if a == "-S" and j + 1 < len(words):
                    j += 2
                    continue
                if a.startswith("-"):
                    j += 1
                    continue
                pos_ln.append(a)
                j += 1
            dest_dir_for_rel: str | None = None
            if t_dir:
                out.extend(_resolve_target_candidates(t_dir, eff_cwd))
                dest_dir_for_rel = str(_resolve_target_path(t_dir, eff_cwd))
                for s in pos_ln:
                    out.extend(_resolve_target_candidates(s, eff_cwd))
                    bn = os.path.basename(s.rstrip("/"))
                    if bn:
                        out.extend(_resolve_target_candidates(os.path.join(t_dir, bn), eff_cwd))
            else:
                for p_arg in pos_ln:
                    out.extend(_resolve_target_candidates(p_arg, eff_cwd))
                if len(pos_ln) >= 2:
                    dest_abs = _resolve_target_path(pos_ln[-1], eff_cwd)
                    dest_dir_for_rel = str(dest_abs if dest_abs.is_dir() else dest_abs.parent)
            if is_sym and dest_dir_for_rel:
                srcs = pos_ln if t_dir else pos_ln[:-1]
                for s in srcs:
                    if not os.path.isabs(s):
                        out.extend(_resolve_target_candidates(s, dest_dir_for_rel))
    return out


def _is_exec_test_segment(tokens: list[str]) -> bool:
    argv = strip_cmd_wrappers(tokens)
    if not argv:
        return False
    base = os.path.basename(argv[0])
    rest: list[str] = []
    if base in ("pytest", "unittest", "prove-it"):
        rest = argv[1:]
    elif PYTHON_BIN_RE.match(argv[0]):
        k = 1
        while k < len(argv):
            tok = argv[k]
            if tok in PYTHON_NOARG_FLAGS or (
                tok.startswith("-")
                and not tok.startswith("--")
                and len(tok) > 1
                and all(f"-{ch}" in PYTHON_NOARG_FLAGS for ch in tok[1:])
            ):
                k += 1
            elif tok in PYTHON_ARG_FLAGS and k + 1 < len(argv):
                k += 2
            else:
                break
        if k + 1 < len(argv) and argv[k] == "-m" and argv[k + 1] in ("pytest", "unittest"):
            rest = argv[k + 2 :]
        else:
            return False
    elif base in ("npm", "pnpm", "yarn", "cargo", "go", "mvn", "gradle") and len(argv) >= 2 and argv[1] == "test":
        rest = argv[2:]
    else:
        return False

    for tok in rest:
        if tok == "--":
            break
        if tok in NON_EXEC_TEST_FLAGS:
            return False
    return True


def _analyze_test_command(cmd: str) -> tuple[bool, bool, bool, bool]:
    """Return (has_exec_test, leading_non_cd, trailing_nontest, masked_exit)."""
    unwrapped, has_pipefail = unwrap_shell_c_wrapper_with_pipefail(cmd)
    segs = split_shell_segments(unwrapped)
    test_indices = [i for i, (toks, _sep, _red) in enumerate(segs) if _is_exec_test_segment(toks)]
    if not test_indices:
        return False, False, False, False
    first_idx = test_indices[0]
    leading_non_cd = False
    for idx in range(first_idx):
        words = strip_cmd_wrappers(segs[idx][0])
        if words and os.path.basename(words[0]) != "cd":
            leading_non_cd = True
            break
    trailing_nontest = any(
        bool(segs[idx][0]) and not _is_exec_test_segment(segs[idx][0])
        for idx in range(first_idx + 1, len(segs))
    )
    masked_exit = False
    for idx in range(first_idx, len(segs)):
        sep = segs[idx][1]
        if sep in ("||", "&", "\n"):
            masked_exit = True
            break
        if sep == ";" and idx < len(segs) - 1:
            masked_exit = True
            break
        if sep == "|" and not has_pipefail:
            masked_exit = True
            break
    return True, leading_non_cd, trailing_nontest, masked_exit


def _extract_payload_texts(data: dict) -> list[str]:
    texts: list[str] = []
    for k in ("output", "stdout", "stderr", "error", "result"):
        v = data.get(k)
        if isinstance(v, str) and v:
            texts.append(v)
    for rk in ("toolResponse", "toolResult", "response"):
        rv = data.get(rk)
        if isinstance(rv, str) and rv:
            texts.append(rv)
        elif isinstance(rv, dict):
            for sk in ("output", "stdout", "stderr", "error"):
                sv = rv.get(sk)
                if isinstance(sv, str) and sv:
                    texts.append(sv)
    return texts


def _extract_explicit_exit_code(data: dict, texts: list[str]) -> int | None:
    containers = [data]
    for rk in ("toolResponse", "toolResult", "response"):
        rv = data.get(rk)
        if isinstance(rv, dict):
            containers.append(rv)
    for obj in containers:
        for ek in ("exitCode", "exit_code", "returncode"):
            ev = obj.get(ek)
            if isinstance(ev, int) and not isinstance(ev, bool):
                return ev
    for txt in texts:
        m = EXIT_CODE_TEXT_RE.search(txt)
        if m:
            return int(m.group(1))
    return None


def handle_payload(data: dict) -> dict:
    if not isinstance(data, dict):
        return {"decision": "deny", "reason": "TDD Gate: malformed hook payload."}
    event = str(data.get("hookEventName") or data.get("event") or "").strip()
    conv_id = str(data.get("conversationId") or "default")
    raw_cwd = data.get("cwd")
    if raw_cwd is not None and (not isinstance(raw_cwd, str) or "\x00" in raw_cwd):
        return {"decision": "deny", "reason": "TDD Gate: invalid cwd."}
    cwd = raw_cwd if isinstance(raw_cwd, str) and raw_cwd.strip() else os.getcwd()
    raw_ws = data.get("workspacePaths")
    if raw_ws is not None and not isinstance(raw_ws, list):
        return {"decision": "deny", "reason": "TDD Gate: invalid workspacePaths."}
    ws_paths = [w for w in (raw_ws or []) if isinstance(w, str) and w.strip()]
    active = _gate_active(cwd, ws_paths)

    if event == "Stop" or ("terminationReason" in data and "toolCall" not in data):
        if not active or data.get("continuationActive"):
            return {}
        st = _load_state(conv_id)
        if st.get("phase") in ("needs_retest", "red_verified"):
            return {
                "decision": "continue",
                "reason": "TDD Gate active: run the test suite and verify Exit 0 before finishing.",
            }
        return {}

    is_post = (event == "PostToolUse") or (
        event != "PreToolUse" and ("toolResponse" in data or "result" in data)
    )
    raw_tc = data.get("toolCall")
    if raw_tc is not None and not isinstance(raw_tc, dict):
        return {"decision": "deny", "reason": "TDD Gate: malformed toolCall."} if not is_post else {}
    tool_call = raw_tc if isinstance(raw_tc, dict) else {}
    tool_name = str(tool_call.get("name") or data.get("toolName") or "")
    raw_args = tool_call.get("args")
    if raw_args is not None and not isinstance(raw_args, dict):
        return {"decision": "deny", "reason": "TDD Gate: malformed toolCall args."} if not is_post else {}
    args = raw_args if isinstance(raw_args, dict) else {}

    targets: list[Path] = []
    for k in PATH_KEYS:
        if k not in args or args[k] is None:
            continue
        raw = args.get(k)
        if not isinstance(raw, str) or "\x00" in raw:
            if not is_post:
                return {"decision": "deny", "reason": "TDD Gate: invalid path argument."}
            continue
        if raw.strip():
            targets.extend(_resolve_target_candidates(raw, cwd))

    shell_cmds: list[str] = []
    if tool_name == "run_command":
        for ck in ("CommandLine", "command", "cmd"):
            if ck not in args or args[ck] is None:
                continue
            cv = args.get(ck)
            if not isinstance(cv, str) or "\x00" in cv:
                if not is_post:
                    return {"decision": "deny", "reason": "TDD Gate: invalid CommandLine argument."}
                continue
            if cv.strip():
                shell_cmds.append(cv)

    if not is_post:
        allow_char = os.environ.get("AGY_ALLOW_CHAR_TEST_EDIT") == "1"
        st = _load_state(conv_id) if active else {"phase": "idle"}
        phase = st.get("phase", "idle")

        if tool_name in FILE_EDIT_TOOLS:
            for target in targets:
                if _is_char_test(target) and not allow_char:
                    return {
                        "decision": "deny",
                        "reason": "Blocked by tdd_gate: tests/characterization/ is locked against edits.",
                    }
                if target.name == ".tdd-gate":
                    return {"decision": "deny", "reason": "Blocked by tdd_gate: cannot modify .tdd-gate."}
                if (
                    active
                    and target.suffix.lower() in PROD_EXTENSIONS
                    and not _is_test_path(target)
                    and phase in ("idle", "red_required")
                ):
                    return {
                        "decision": "deny",
                        "reason": "TDD Gate active: write and run a failing reproduction test (Red) before editing production code.",
                    }
        elif tool_name == "run_command":
            for cmd in shell_cmds:
                for ln_cand in _extract_ln_candidate_paths(cmd, cwd):
                    if _is_char_test(ln_cand) and not allow_char:
                        return {
                            "decision": "deny",
                            "reason": "Blocked by tdd_gate: linking tests/characterization/ is forbidden.",
                        }
                    if ln_cand.name == ".tdd-gate":
                        return {
                            "decision": "deny",
                            "reason": "Blocked by tdd_gate: linking .tdd-gate is forbidden.",
                        }
                    if (
                        active
                        and ln_cand.suffix.lower() in PROD_EXTENSIONS
                        and not _is_test_path(ln_cand)
                        and phase in ("idle", "red_required")
                    ):
                        return {
                            "decision": "deny",
                            "reason": "TDD Gate active: linking production code blocked before Red test.",
                        }

                for raw_t in find_shell_write_targets(cmd, cwd=cwd):
                    if raw_t == UNPARSEABLE_INLINE_WRITE:
                        cmd_low = cmd.lower()
                        if (not allow_char and "characterization" in cmd_low) or ".tdd-gate" in cmd_low:
                            return {
                                "decision": "deny",
                                "reason": "Blocked by tdd_gate: unparseable shell write referencing protected characterization/.tdd-gate target.",
                            }
                        for lm in _QUOTED_LIT_RE.finditer(cmd):
                            lit = lm.group(2).replace('\\"', '"').replace("\\'", "'").strip()
                            if not lit:
                                continue
                            for lc in _resolve_target_candidates(lit, cwd):
                                if (_is_char_test(lc) and not allow_char) or lc.name == ".tdd-gate":
                                    return {
                                        "decision": "deny",
                                        "reason": "Blocked by tdd_gate: unparseable shell write targeting protected characterization/.tdd-gate symlink.",
                                    }
                        if active and phase in ("idle", "red_required"):
                            return {
                                "decision": "deny",
                                "reason": "Blocked by tdd_gate: unparseable inline shell write before Red test.",
                            }
                        continue
                    for t_path in _resolve_target_candidates(raw_t, cwd):
                        if _is_char_test(t_path) and not allow_char:
                            return {
                                "decision": "deny",
                                "reason": "Blocked by tdd_gate: shell write to tests/characterization/ is locked.",
                            }
                        if t_path.name == ".tdd-gate":
                            return {
                                "decision": "deny",
                                "reason": "Blocked by tdd_gate: shell mutation targeting .tdd-gate is forbidden.",
                            }
                        if (
                            active
                            and t_path.suffix.lower() in PROD_EXTENSIONS
                            and not _is_test_path(t_path)
                            and phase in ("idle", "red_required")
                        ):
                            return {
                                "decision": "deny",
                                "reason": "TDD Gate active: shell write targeting production code blocked before Red test.",
                            }
        return {"decision": "allow"}

    # PostToolUse state transitions
    if not active:
        return {}

    st = _load_state(conv_id)
    if tool_name in FILE_EDIT_TOOLS:
        if any(t.suffix.lower() in PROD_EXTENSIONS and not _is_test_path(t) for t in targets):
            st["phase"] = "needs_retest"
            atomic_write_json(_state_path(conv_id), st, mode=0o600)
    elif tool_name == "run_command" and shell_cmds:
        texts = _extract_payload_texts(data)
        has_usage_err = any(CLI_USAGE_ERR_RE.search(t) for t in texts)
        has_zero_tests = any(ZERO_TESTS_RE.search(t) for t in texts)

        analyses = [_analyze_test_command(c) for c in shell_cmds]
        exec_analyses = [a for a in analyses if a[0]]
        ran_tests = bool(exec_analyses) and not has_usage_err and not has_zero_tests
        leading_non_cd = any(a[1] for a in exec_analyses)
        trailing_nontest = any(a[2] for a in exec_analyses)
        masked_exit = any(a[3] for a in exec_analyses)

        wrote_prod = False
        for cmd in shell_cmds:
            for raw_t in find_shell_write_targets(cmd, cwd=cwd):
                if raw_t == UNPARSEABLE_INLINE_WRITE:
                    wrote_prod = True
                    break
                if any(
                    tp.suffix.lower() in PROD_EXTENSIONS and not _is_test_path(tp)
                    for tp in _resolve_target_candidates(raw_t, cwd)
                ):
                    wrote_prod = True
                    break

        changed = False
        if ran_tests:
            explicit_rc = _extract_explicit_exit_code(data, texts)
            if bool(data.get("error")) or (explicit_rc is not None and explicit_rc != 0):
                failed = True
            elif explicit_rc == 0:
                failed = False
            else:
                failed = any(RUNNER_FAILURE_SUMMARY_RE.search(t) for t in texts)

            if failed:
                if not leading_non_cd and not trailing_nontest and not masked_exit:
                    st["phase"] = "red_verified"
                    changed = True
            elif not masked_exit and not leading_non_cd and not trailing_nontest:
                st["phase"] = "green_verified"
                changed = True

        if wrote_prod and st.get("phase") == "green_verified":
            st["phase"] = "needs_retest"
            changed = True

        if changed:
            atomic_write_json(_state_path(conv_id), st, mode=0o600)
    return {}


def main() -> int:
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print(json.dumps({"decision": "deny", "reason": "TDD Gate: empty JSON payload."}))
            return 0
        payload = json.loads(raw)
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "TDD Gate: malformed JSON payload."}))
        return 0
    if not isinstance(payload, dict):
        print(json.dumps({"decision": "deny", "reason": "TDD Gate: malformed hook payload."}))
        return 0
    try:
        out = handle_payload(payload)
    except Exception as exc:
        event = str(payload.get("hookEventName") or payload.get("event") or "").strip()
        is_post = (event == "PostToolUse") or (
            event != "PreToolUse" and ("toolResponse" in payload or "result" in payload)
        )
        is_stop = event == "Stop" or ("terminationReason" in payload and "toolCall" not in payload)
        out = {"decision": "deny", "reason": f"TDD Gate error (fail-closed): {exc}"} if (not is_post and not is_stop) else {}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
