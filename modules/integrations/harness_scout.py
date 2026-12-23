#!/usr/bin/env python3
"""agy-harness-scout: Read-only 7d trajectory waste miner & external harness watchlist scout.

Strictly read-only / proposal-only — NEVER mutates live hooks, directives, or configs.
Mines local AGY transcripts, OpenCode SQLite DB, and agy-time sessions.db ($0 local),
checks external harness watchlist URLs with ETag + SHA-256 caching, writes a ranked
Atlas L3 proposal queue, and optionally sends a deduplicated ntfy digest via agy-notify.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any, Callable
import urllib.error
import urllib.request

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
for _cand in (_SCRIPTS_DIR, _SCRIPTS_DIR.parent / "hooks"):
    if _cand.is_dir() and str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from agy_core import (  # type: ignore
    SECRET_PATTERNS,
    atomic_write_text,
    xdg_bin_home,
    xdg_config_home,
    xdg_data_home,
    xdg_home,
    xdg_state_home,
)


def _default_brain_dir() -> Path:
    override = os.environ.get("AGY_BRAIN_DIR", "").strip()
    return Path(override).expanduser() if override else (xdg_home() / ".gemini" / "antigravity" / "brain")


def _default_opencode_db() -> Path:
    return xdg_data_home() / "opencode" / "opencode.db"


def _default_sessions_db() -> Path:
    return xdg_state_home() / "agy-time" / "sessions.db"


def _default_state_path() -> Path:
    return xdg_state_home() / "agy-scout" / "watchlist_state.json"


def _default_proposals_path() -> Path:
    atlas_root = Path(os.environ.get("AGY_ATLAS_DIR", str(xdg_data_home() / "atlas"))).expanduser()
    return atlas_root / "00-inbox" / "harness-scout-proposals.md"


def _default_notify_bin() -> Path:
    return xdg_bin_home() / "agy-notify"


DEFAULT_BRAIN_DIR = _default_brain_dir()
DEFAULT_OPENCODE_DB = _default_opencode_db()
DEFAULT_SESSIONS_DB = _default_sessions_db()
DEFAULT_STATE_PATH = _default_state_path()
DEFAULT_PROPOSALS_PATH = _default_proposals_path()
DEFAULT_AGY_NOTIFY_BIN = _default_notify_bin()

MEGA_SESSION_BYTES = 500 * 1024
MEGA_SESSION_STEPS = 150
SLOW_STEP_THRESHOLD_S = 30.0
HIGH_TURN_THRESHOLD = 25
HIGH_CTX_TOKENS = 100_000
WATCHLIST_SCHEMA_VERSION = 1

WATCHLIST_TARGETS: tuple[dict[str, str], ...] = (
    {
        "id": "huggingface/oppi",
        "label": "Hugging Face oppi (trajectory harness primitives)",
        "kind": "github_commit",
        "url": "https://api.github.com/repos/huggingface/oppi/commits?per_page=1",
        "web_url": "https://github.com/huggingface/oppi",
    },
    {
        "id": "harness-hub/harness-leaderboard",
        "label": "Harness Hub Leaderboard (Hugging Face Space)",
        "kind": "hf_space",
        "url": "https://huggingface.co/api/spaces/harness-hub/harness-leaderboard",
        "web_url": "https://huggingface.co/spaces/harness-hub/harness-leaderboard",
    },
    {
        "id": "anomalyco/opencode",
        "label": "OpenCode Releases (anomalyco/opencode)",
        "kind": "github_release",
        "url": "https://api.github.com/repos/anomalyco/opencode/releases/latest",
        "web_url": "https://github.com/anomalyco/opencode/releases",
    },
    {
        "id": "antigravity-docs-models",
        "label": "Antigravity Models Docs",
        "kind": "http_doc",
        "url": "https://antigravity.google/docs/models.md",
        "web_url": "https://antigravity.google/docs/models.md",
    },
    {
        "id": "antigravity-docs-plans",
        "label": "Antigravity Plans Docs",
        "kind": "http_doc",
        "url": "https://antigravity.google/docs/plans.md",
        "web_url": "https://antigravity.google/docs/plans.md",
    },
)

_CREATED_AT_RE = re.compile(r"^Created At:\s*(\S+)", re.MULTILINE)
_COMPLETED_AT_RE = re.compile(r"^Completed At:\s*(\S+)", re.MULTILINE)
_EXIT_CODE_RE = re.compile(r"^Command exited with code\s+(-?\d+)\.", re.MULTILINE)
_STEP_ERR_RE = re.compile(r"Encountered error in (?:step|tool) execution:\s*(.+)")
_HOOK_DENY_RE = re.compile(r"tool call denied by pre-tool hook:\s*([A-Z0-9_:-]+(?:\s+[^:\n]+)?)")
_UUID_RE = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE)
_HEX8_RE = re.compile(r"\b[0-9a-f]{8}\b")
_ABS_PATH_RE = re.compile(r"/(?:home|tmp|var|usr|etc)/[^\s'\"`,;)\]}]+")
_LINE_NUM_RE = re.compile(r"\b\d{2,}\b")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")

_CHECKPOINT_NEEDLE = b'"CHECKPOINT"'
_ASCII_WS = (32, 9, 10, 13)
_KEY_DELIMS = (123, 44, 32, 9, 10, 13)  # '{', ',', space, tab, LF, CR
_SHELL_OPS = frozenset({"&&", "||", ";", "|"})
_PY_VALUE_FLAGS = frozenset({"-X", "-W", "-Q"})
_VENV_DIRS = frozenset({"venv", ".venv", "virtualenv"})


def _is_checkpoint_key_before(mm: mmap.mmap, idx: int) -> bool:
    """Return True if bytes immediately preceding idx match [{,\\s]"type"\\s*:\\s*."""
    j = idx - 1
    while j >= 0 and mm[j] in _ASCII_WS:
        j -= 1
    if j < 0 or mm[j] != 58:  # ':'
        return False
    j -= 1
    while j >= 0 and mm[j] in _ASCII_WS:
        j -= 1
    if j < 6 or mm[j - 5 : j + 1] != b'"type"':
        return False
    return mm[j - 6] in _KEY_DELIMS


def _last_checkpoint_tail_offset(fh: Any, size_bytes: int) -> int:
    """Return byte offset immediately after the last real JSONL CHECKPOINT record, or 0."""
    if size_bytes <= 0:
        return 0
    try:
        with mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            search_end = size_bytes
            while search_end > 0:
                idx = mm.rfind(_CHECKPOINT_NEEDLE, 0, search_end)
                if idx < 0:
                    return 0
                if _is_checkpoint_key_before(mm, idx):
                    nl = mm.find(b"\n", idx + len(_CHECKPOINT_NEEDLE))
                    return size_bytes if nl < 0 else nl + 1
                search_end = idx
    except (OSError, ValueError):
        return 0
    return 0


def _redact_text(text: str, max_len: int = 120) -> str:
    clean = " ".join(str(text or "").split())
    for pat in SECRET_PATTERNS:
        clean = pat.sub("<REDACTED>", clean)
    if len(clean) > max_len:
        return clean[: max_len - 3] + "..."
    return clean


def _unquote_arg(val: Any) -> str:
    if val is None:
        return ""
    s = str(val).strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            parsed = json.loads(s)
            if isinstance(parsed, str):
                return parsed.strip()
        except json.JSONDecodeError:
            return s[1:-1].strip()
    return s


def _parse_iso_ts(raw: str | None) -> float | None:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _normalize_error_signature(raw: str) -> str:
    s = raw.strip()
    m_hook = _HOOK_DENY_RE.search(s)
    if m_hook:
        head = m_hook.group(1).split(":")[0].strip()
        return f"hook_denied:{head}"
    m_step = _STEP_ERR_RE.search(s)
    if m_step:
        s = m_step.group(1).strip()
    s = _UUID_RE.sub("<uuid>", s)
    s = _ABS_PATH_RE.sub("<path>", s)
    s = _HEX8_RE.sub("<id>", s)
    s = _LINE_NUM_RE.sub("<N>", s)
    s = re.sub(r"\s+", " ", s).strip()
    return _redact_text(s, max_len=96)


def _normalize_cmd(cmd: str) -> str:
    return _redact_text(" ".join(cmd.strip().split()), max_len=100)


def _strip_env_tokens(cmd: str | None) -> list[str]:
    """Tokenize command and strip leading KEY=VAL and `env [flags]` prefixes."""
    if not cmd or not cmd.strip():
        return []
    s = cmd.strip()
    # Transcript-truncated JSON CommandLine strings can retain an unmatched leading quote.
    if s.startswith('"') and not s.endswith('"'):
        next_q = s.find('"', 1)
        if next_q < 0 or " " in s[1:next_q]:
            s = s[1:].lstrip()
    try:
        toks = shlex.split(s)
    except ValueError:
        toks = s.split()
    if not toks:
        return []
    i = 0
    n = len(toks)
    while i < n:
        tok = toks[i]
        if _ENV_ASSIGN_RE.match(tok):
            i += 1
            continue
        if Path(tok).name == "env":
            i += 1
            while i < n:
                flag = toks[i]
                if flag == "--":
                    i += 1
                    break
                if flag in ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"):
                    i += 2
                    continue
                if flag.startswith("-") and flag != "-":
                    i += 1
                    continue
                break
            continue
        return toks[i:]
    return [toks[0]]


def _extract_cmd_head(cmd_norm: str | None, *, max_len: int | None = 32) -> str:
    """Return executable token from a normalized command, stripping leading KEY=VAL and env prefixes."""
    toks = _strip_env_tokens(cmd_norm)
    if not toks:
        return "cmd"
    head = toks[0]
    return head[:max_len] if max_len is not None else head


def _extract_error_cmd_label(cmd: str | None) -> str:
    """Return clean error signature command label; groups venv Python runs by script/module."""
    toks = _strip_env_tokens(cmd)
    if not toks:
        return "cmd"
    exe = toks[0]
    exe_path = Path(exe)
    if exe_path.name.startswith("python") and any(part in _VENV_DIRS for part in exe_path.parts):
        i = 1
        n = len(toks)
        while i < n:
            tok = toks[i]
            if tok in _SHELL_OPS:
                break
            if tok in _PY_VALUE_FLAGS:
                i += 2
                continue
            if tok == "-m" and i + 1 < n:
                mod = toks[i + 1]
                if mod == "unittest":
                    for arg in toks[i + 2 :]:
                        if arg in _SHELL_OPS:
                            break
                        if not arg.startswith("-") and arg.endswith(".py"):
                            return f"venv:python:{_redact_text(Path(arg).name, max_len=36)}"
                    return "venv:python:unittest"
                return f"venv:python:{_redact_text(mod, max_len=36)}"
            if tok == "-c":
                return "venv:python:-c"
            if tok == "-":
                return "venv:python:stdin"
            if tok.startswith("-"):
                i += 1
                continue
            return f"venv:python:{_redact_text(Path(tok).name, max_len=36)}"
        return "venv:python"
    return exe[:32]


def _is_rg_no_match(cmd_norm: str | None, exit_code: str | None) -> bool:
    if exit_code != "1" or not cmd_norm:
        return False
    return Path(_extract_cmd_head(cmd_norm, max_len=None)).name == "rg"


def _is_truncated_command_output(content: str) -> bool:
    if not content:
        return False
    is_cmd = ("Command exited with code" in content) or ("Command output:" in content)
    if not is_cmd:
        return False
    low = content.lower()
    return (
        "the tool's output was truncated" in low
        or "[... output truncated" in low
        or "line(s) omitted" in low
        or "<truncated " in low
    )


def _scan_agy_transcripts(
    brain_dir: Path,
    *,
    cutoff_ts: float,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "sessions_scanned": 0,
        "steps_scanned": 0,
        "post_edit_rereads": 0,
        "post_edit_sessions": set(),
        "post_edit_files": Counter(),
        "truncated_commands": 0,
        "truncated_sessions": set(),
        "truncated_cmds": Counter(),
        "repeated_cmd_sessions": set(),
        "repeated_cmd_duplicates": 0,
        "repeated_cmds": Counter(),
        "total_errors": 0,
        "rg_no_match_exits": 0,
        "error_signatures": Counter(),
        "slow_steps": 0,
        "mega_sessions": [],
    }
    if not brain_dir.is_dir():
        return stats

    try:
        conv_dirs = sorted(brain_dir.iterdir())
    except OSError:
        return stats

    for conv_dir in conv_dirs:
        if not conv_dir.is_dir() or conv_dir.is_symlink():
            continue
        tpath = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            st = tpath.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff_ts:
            continue

        conv_id = conv_dir.name
        stats["sessions_scanned"] += 1
        step_count = 0
        tail_steps = 0
        tail_bytes = st.st_size
        tail_max_ctx_tokens = 0
        planner_turn = 0
        recent_edits: dict[str, int] = {}
        session_cmds: Counter[str] = Counter()
        last_cmd_norm: str | None = None
        last_cmd_raw: str | None = None

        try:
            with tpath.open("rb") as fh:
                tail_start = _last_checkpoint_tail_offset(fh, st.st_size)
                tail_bytes = max(0, st.st_size - tail_start)
                fh.seek(0)
                pos = 0
                for raw_bytes in fh:
                    line_start = pos
                    pos += len(raw_bytes)
                    if not raw_bytes.strip():
                        continue
                    step_count += 1
                    in_tail = line_start >= tail_start
                    if in_tail:
                        tail_steps += 1
                    raw_line = raw_bytes.decode("utf-8", errors="replace")
                    try:
                        obj = json.loads(raw_line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue

                    stype = str(obj.get("type") or "")
                    if stype == "PLANNER_RESPONSE":
                        planner_turn += 1
                        ctx_tok = int(obj.get("input_tokens") or 0) + int(obj.get("cache_read_tokens") or 0)
                        if in_tail and ctx_tok > tail_max_ctx_tokens:
                            tail_max_ctx_tokens = ctx_tok
                        tool_calls = obj.get("tool_calls") or []
                        if isinstance(tool_calls, list):
                            for tc in tool_calls:
                                if not isinstance(tc, dict):
                                    continue
                                name = str(tc.get("name") or "")
                                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                                if name in ("edit_file", "write_file"):
                                    fpath = _unquote_arg(args.get("Path") or args.get("path"))
                                    if fpath:
                                        recent_edits[fpath] = planner_turn
                                elif name == "read_file":
                                    fpath = _unquote_arg(args.get("Path") or args.get("path"))
                                    if fpath and fpath in recent_edits:
                                        delta = planner_turn - recent_edits[fpath]
                                        if 0 < delta <= 2:
                                            stats["post_edit_rereads"] += 1
                                            stats["post_edit_sessions"].add(conv_id)
                                            stats["post_edit_files"][Path(fpath).name] += 1
                                            del recent_edits[fpath]
                                elif name == "run_command":
                                    cmd = _unquote_arg(args.get("CommandLine") or args.get("command"))
                                    if cmd:
                                        norm_cmd = _normalize_cmd(cmd)
                                        session_cmds[norm_cmd] += 1
                                        last_cmd_norm = norm_cmd
                                        last_cmd_raw = cmd
                    elif stype == "GENERIC":
                        content = str(obj.get("content") or "")
                        m_start = _CREATED_AT_RE.search(content)
                        m_end = _COMPLETED_AT_RE.search(content)
                        if m_start and m_end:
                            t0 = _parse_iso_ts(m_start.group(1))
                            t1 = _parse_iso_ts(m_end.group(1))
                            if t0 is not None and t1 is not None and (t1 - t0) > SLOW_STEP_THRESHOLD_S:
                                stats["slow_steps"] += 1

                        if _is_truncated_command_output(content):
                            stats["truncated_commands"] += 1
                            stats["truncated_sessions"].add(conv_id)
                            stats["truncated_cmds"][last_cmd_norm or "<unknown-cmd>"] += 1

                        err_found = False
                        exit_raw = obj.get("exit_code")
                        exit_str = str(exit_raw).strip() if exit_raw is not None else ""
                        exit_nonzero: str | None = None
                        if exit_str:
                            if exit_str != "0":
                                exit_nonzero = exit_str
                        else:
                            header = content.split("\nCommand output:", 1)[0]
                            m_rc = _EXIT_CODE_RE.search(header)
                            if m_rc and m_rc.group(1) != "0":
                                exit_nonzero = m_rc.group(1)

                        if (
                            str(obj.get("status") or "").upper() == "ERROR"
                            or "Encountered error in step execution:" in content
                            or "Encountered error in tool execution:" in content
                            or "tool call denied by pre-tool hook:" in content
                        ):
                            err_found = True
                            sig = _normalize_error_signature(content)
                            stats["error_signatures"][sig] += 1
                        elif exit_nonzero is not None:
                            if _is_rg_no_match(last_cmd_raw or last_cmd_norm, exit_nonzero):
                                stats["rg_no_match_exits"] += 1
                            else:
                                err_found = True
                                cmd_label = _extract_error_cmd_label(last_cmd_raw or last_cmd_norm)
                                stats["error_signatures"][f"nonzero_exit:{cmd_label}:rc={exit_nonzero}"] += 1

                        if err_found:
                            stats["total_errors"] += 1
        except OSError:
            continue

        stats["steps_scanned"] += step_count
        for norm_cmd, cnt in session_cmds.items():
            if cnt >= 2:
                stats["repeated_cmd_sessions"].add(conv_id)
                stats["repeated_cmd_duplicates"] += cnt - 1
                stats["repeated_cmds"][norm_cmd] += cnt - 1

        if tail_bytes > MEGA_SESSION_BYTES or tail_steps > MEGA_SESSION_STEPS or tail_max_ctx_tokens > HIGH_CTX_TOKENS:
            stats["mega_sessions"].append(
                {
                    "source": "agy",
                    "session_id": conv_id[:12],
                    "size_kb": max(1, round(tail_bytes / 1024)) if tail_bytes > 0 else 0,
                    "steps": tail_steps,
                    "max_ctx_tokens": tail_max_ctx_tokens,
                }
            )

    return stats


def _scan_opencode_db(
    opencode_db: Path,
    *,
    cutoff_ts: float,
) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "available": False,
        "sessions_scanned": 0,
        "tool_parts_scanned": 0,
        "post_edit_rereads": 0,
        "post_edit_sessions": set(),
        "post_edit_files": Counter(),
        "truncated_commands": 0,
        "truncated_sessions": set(),
        "truncated_cmds": Counter(),
        "repeated_cmd_sessions": set(),
        "repeated_cmd_duplicates": 0,
        "repeated_cmds": Counter(),
        "total_errors": 0,
        "rg_no_match_exits": 0,
        "error_signatures": Counter(),
        "mega_sessions": [],
    }
    if not opencode_db.is_file():
        return stats

    cutoff_ms = int(cutoff_ts * 1000)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{opencode_db}?mode=ro", uri=True, timeout=1.5)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()}
        stats["available"] = True

        if "session_v2" in tables:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(session_v2);").fetchall()}
            if {"id", "time_updated"}.issubset(cols):
                sel_in = "tokens_input" if "tokens_input" in cols else "0"
                sel_cache = "tokens_cache_read" if "tokens_cache_read" in cols else "0"
                sel_out = "tokens_output" if "tokens_output" in cols else "0"
                rows = conn.execute(
                    f"SELECT id, {sel_in}, {sel_cache}, {sel_out} FROM session_v2 WHERE time_updated >= ?;",  # noqa: S608 - static column allowlist literals
                    (cutoff_ms,),
                ).fetchall()
                stats["sessions_scanned"] = len(rows)
                for sid, tin, tcache, tout in rows:
                    total_ctx = int(tin or 0) + int(tcache or 0)
                    if total_ctx > HIGH_CTX_TOKENS * 2:
                        stats["mega_sessions"].append(
                            {
                                "source": "opencode",
                                "session_id": str(sid)[:12],
                                "size_kb": 0,
                                "steps": 0,
                                "max_ctx_tokens": total_ctx,
                                "tokens_output": int(tout or 0),
                            }
                        )

        if "session_part" in tables:
            rows = conn.execute(
                """
                SELECT session_id, data
                FROM session_part
                WHERE type = 'tool' AND time_created >= ?
                ORDER BY session_id ASC, time_created ASC, ordinal ASC;
                """,
                (cutoff_ms,),
            ).fetchall()
            per_sess_edits: dict[str, dict[str, int]] = {}
            per_sess_turn: Counter[str] = Counter()
            per_sess_cmds: dict[str, Counter[str]] = {}

            for sid_raw, raw_data in rows:
                sid = str(sid_raw or "unknown")
                stats["tool_parts_scanned"] += 1
                per_sess_turn[sid] += 1
                idx = per_sess_turn[sid]
                try:
                    obj = json.loads(raw_data)
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(obj, dict):
                    continue

                tool_name = str(obj.get("name") or obj.get("tool") or "").lower()
                state = obj.get("state") if isinstance(obj.get("state"), dict) else {}
                inp = state.get("input") if isinstance(state.get("input"), dict) else {}
                out_str = str(state.get("output") or "")
                err_str = str(state.get("error") or "")
                status = str(state.get("status") or "").lower()

                fpath = str(inp.get("filePath") or inp.get("path") or inp.get("file_path") or "").strip()
                edits = per_sess_edits.setdefault(sid, {})
                if tool_name in ("edit", "write", "edit_file", "write_file") and fpath:
                    edits[fpath] = idx
                elif tool_name in ("read", "read_file") and fpath and fpath in edits:
                    if 0 < (idx - edits[fpath]) <= 3:
                        stats["post_edit_rereads"] += 1
                        stats["post_edit_sessions"].add(sid)
                        stats["post_edit_files"][Path(fpath).name] += 1
                        del edits[fpath]

                cmd = str(inp.get("command") or inp.get("CommandLine") or "").strip()
                if tool_name in ("shell", "bash", "run_command") and cmd:
                    norm_cmd = _normalize_cmd(cmd)
                    cmap = per_sess_cmds.setdefault(sid, Counter())
                    cmap[norm_cmd] += 1
                    low_out = out_str.lower()
                    if "[... output truncated" in low_out or "output was truncated" in low_out or "line(s) omitted" in low_out:
                        stats["truncated_commands"] += 1
                        stats["truncated_sessions"].add(sid)
                        stats["truncated_cmds"][norm_cmd] += 1

                if status == "error" or err_str:
                    stats["total_errors"] += 1
                    sig = f"opencode:{tool_name}:{_normalize_error_signature(err_str or 'error')}"
                    stats["error_signatures"][sig] += 1

            for sid, cmap in per_sess_cmds.items():
                for norm_cmd, cnt in cmap.items():
                    if cnt >= 2:
                        stats["repeated_cmd_sessions"].add(sid)
                        stats["repeated_cmd_duplicates"] += cnt - 1
                        stats["repeated_cmds"][norm_cmd] += cnt - 1
    except sqlite3.Error:
        return stats
    finally:
        if conn is not None:
            conn.close()

    return stats


def _scan_sessions_db(sessions_db: Path, *, cutoff_ts: float) -> dict[str, Any]:
    res: dict[str, Any] = {
        "available": False,
        "sessions_7d": 0,
        "turns_7d": 0,
        "high_turn_sessions": [],
    }
    if not sessions_db.is_file():
        return res
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{sessions_db}?mode=ro", uri=True, timeout=1.5)
        rows = conn.execute(
            "SELECT conv_id, start_ts, last_ts, turn_count FROM sessions WHERE last_ts >= ? ORDER BY turn_count DESC;",
            (cutoff_ts,),
        ).fetchall()
        res["available"] = True
        res["sessions_7d"] = len(rows)
        for cid, start_ts, last_ts, turns in rows:
            t_int = int(turns or 0)
            res["turns_7d"] += t_int
            if t_int >= HIGH_TURN_THRESHOLD:
                dur_min = max(0, round((float(last_ts) - float(start_ts)) / 60.0))
                res["high_turn_sessions"].append(
                    {"conv_id": str(cid)[:12], "turns": t_int, "duration_min": dur_min}
                )
    except sqlite3.Error:
        return res
    finally:
        if conn is not None:
            conn.close()
    return res


def mine_trajectories(
    *,
    brain_dir: Path | None = None,
    opencode_db: Path | None = None,
    sessions_db: Path | None = None,
    window_days: int = 7,
    now: float | None = None,
) -> dict[str, Any]:
    """Read-only 7d trajectory miner across AGY transcripts, OpenCode DB, and sessions.db."""
    ts_now = time.time() if now is None else float(now)
    cutoff_ts = ts_now - (max(1, int(window_days)) * 86400.0)

    agy = _scan_agy_transcripts(brain_dir or _default_brain_dir(), cutoff_ts=cutoff_ts)
    oc = _scan_opencode_db(opencode_db or _default_opencode_db(), cutoff_ts=cutoff_ts)
    tdb = _scan_sessions_db(sessions_db or _default_sessions_db(), cutoff_ts=cutoff_ts)

    post_edit_files = agy["post_edit_files"] + oc["post_edit_files"]
    truncated_cmds = agy["truncated_cmds"] + oc["truncated_cmds"]
    repeated_cmds = agy["repeated_cmds"] + oc["repeated_cmds"]
    err_sigs = agy["error_signatures"] + oc["error_signatures"]
    repeated_err_sigs = [(sig, cnt) for sig, cnt in err_sigs.most_common(10) if cnt >= 2]

    mega_all = sorted(
        agy["mega_sessions"] + oc["mega_sessions"],
        key=lambda m: (m.get("steps", 0), m.get("size_kb", 0), m.get("max_ctx_tokens", 0)),
        reverse=True,
    )

    return {
        "window_days": window_days,
        "agy_sessions_scanned": agy["sessions_scanned"],
        "agy_steps_scanned": agy["steps_scanned"],
        "opencode_available": oc["available"],
        "opencode_sessions_scanned": oc["sessions_scanned"],
        "opencode_tool_parts_scanned": oc["tool_parts_scanned"],
        "time_db_available": tdb["available"],
        "time_db_sessions_7d": tdb["sessions_7d"],
        "time_db_turns_7d": tdb["turns_7d"],
        "post_edit_rereads": {
            "count": agy["post_edit_rereads"] + oc["post_edit_rereads"],
            "sessions_affected": len(agy["post_edit_sessions"]) + len(oc["post_edit_sessions"]),
            "top_files": post_edit_files.most_common(5),
        },
        "truncated_commands": {
            "count": agy["truncated_commands"] + oc["truncated_commands"],
            "sessions_affected": len(agy["truncated_sessions"]) + len(oc["truncated_sessions"]),
            "top_commands": truncated_cmds.most_common(5),
        },
        "repeated_commands": {
            "duplicate_runs": agy["repeated_cmd_duplicates"] + oc["repeated_cmd_duplicates"],
            "sessions_affected": len(agy["repeated_cmd_sessions"]) + len(oc["repeated_cmd_sessions"]),
            "top_commands": repeated_cmds.most_common(5),
        },
        "repeated_errors": {
            "total_errors": agy["total_errors"] + oc["total_errors"],
            "rg_no_match_exits": agy["rg_no_match_exits"],
            "repeated_signatures_count": len(repeated_err_sigs),
            "top_signatures": repeated_err_sigs[:8],
        },
        "slow_turns_and_mega_sessions": {
            "slow_steps_count": agy["slow_steps"],
            "slow_threshold_s": SLOW_STEP_THRESHOLD_S,
            "mega_sessions_count": len(mega_all),
            "mega_sessions": mega_all[:8],
            "high_turn_sessions": tdb["high_turn_sessions"][:8],
        },
    }


def _default_http_fetch(url: str, etag: str | None) -> tuple[int, str | None, bytes]:
    headers = {
        "User-Agent": "agy-harness-scout/1.0",
        "Accept": "application/vnd.github+json, text/markdown, text/plain, */*",
    }
    if etag:
        headers["If-None-Match"] = etag
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"Unsupported URL scheme: {url!r}")
    req = urllib.request.Request(url, headers=headers, method="GET")  # noqa: S310 - scheme validated above
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:  # noqa: S310 - scheme validated above
            status = int(getattr(resp, "status", 200))
            new_etag = resp.headers.get("ETag")
            body = resp.read(2 * 1024 * 1024)
            return status, new_etag, body
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return 304, etag, b""
        return int(exc.code), None, b""


def _detect_local_opencode_version() -> str | None:
    oc_bin = shutil.which("opencode")
    if not oc_bin:
        return None
    try:
        proc = subprocess.run([oc_bin, "--version"], capture_output=True, text=True, timeout=3.0, check=False)
        if proc.returncode != 0:
            return None
        m = re.search(r"v?\d+\.\d+\.\d+", (proc.stdout or proc.stderr).strip())
        if m:
            ver = m.group(0)
            return ver if ver.startswith("v") else f"v{ver}"
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _parse_semver(tag: str | None) -> tuple[int, int, int] | None:
    if not tag:
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", tag)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def load_watchlist_state(state_path: Path) -> dict[str, Any]:
    try:
        if state_path.is_file():
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"schema_version": WATCHLIST_SCHEMA_VERSION, "items": {}, "notified_fingerprints": []}


def save_watchlist_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(state_path.parent, 0o700)
    except OSError:
        pass
    payload = json.dumps(state, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    atomic_write_text(state_path, payload, mode=0o600)


def check_watchlist(
    *,
    state: dict[str, Any],
    http_fetch: Callable[[str, str | None], tuple[int, str | None, bytes]] | None = None,
    offline: bool = False,
    local_opencode_version: str | None = None,
    now: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Check external harness watchlist using ETag + SHA-256 caching and graceful offline fallback."""
    ts_now = time.time() if now is None else float(now)
    fetcher = http_fetch or _default_http_fetch
    prev_items = state.get("items") if isinstance(state.get("items"), dict) else {}
    new_items: dict[str, Any] = {k: dict(v) for k, v in prev_items.items() if isinstance(v, dict)}
    local_oc = (
        local_opencode_version
        if local_opencode_version is not None
        else (None if offline else _detect_local_opencode_version())
    )
    results: list[dict[str, Any]] = []

    for target in WATCHLIST_TARGETS:
        tid = target["id"]
        kind = target["kind"]
        url = target["url"]
        prev = new_items.get(tid, {})
        prev_etag = prev.get("etag")
        prev_sha = prev.get("sha256")
        prev_ref = prev.get("ref")

        entry: dict[str, Any] = {
            "id": tid,
            "label": target["label"],
            "url": url,
            "web_url": target["web_url"],
            "kind": kind,
            "status": "offline",
            "changed": False,
            "ref": prev_ref or "",
            "sha256": prev_sha or "",
            "etag": prev_etag,
            "summary": prev.get("summary") or "",
            "version_lag": False,
            "local_version": local_oc if tid == "anomalyco/opencode" else None,
        }

        if offline:
            results.append(entry)
            continue

        try:
            status_code, new_etag, body = fetcher(url, prev_etag)
        except Exception:
            entry["status"] = "offline"
            results.append(entry)
            continue

        if status_code == 304:
            entry["status"] = "not_modified"
            entry["changed"] = False
            new_items[tid] = {**prev, "checked_at": round(ts_now, 1), "status": "not_modified"}
            if tid == "anomalyco/opencode" and local_oc and prev_ref:
                v_loc = _parse_semver(local_oc)
                v_rem = _parse_semver(prev_ref)
                if v_loc and v_rem and v_rem > v_loc:
                    entry["version_lag"] = True
            results.append(entry)
            continue

        if status_code != 200:
            entry["status"] = f"http_{status_code}"
            entry["changed"] = False
            results.append(entry)
            continue

        ref = ""
        summary = ""
        digest_input = body
        if kind == "github_commit":
            try:
                parsed = json.loads(body.decode("utf-8", errors="replace"))
                first = parsed[0] if isinstance(parsed, list) and parsed else {}
                sha_full = str(first.get("sha") or "")
                ref = sha_full[:12]
                commit = first.get("commit") if isinstance(first.get("commit"), dict) else {}
                msg_line = str(commit.get("message") or "").splitlines()[0] if commit.get("message") else ""
                summary = _redact_text(msg_line, max_len=90)
                digest_input = f"{sha_full}:{msg_line}".encode("utf-8")
            except (ValueError, KeyError, IndexError):
                digest_input = body
        elif kind == "hf_space":
            try:
                parsed = json.loads(body.decode("utf-8", errors="replace"))
                if not isinstance(parsed, dict):
                    parsed = {}
                sha_full = str(parsed.get("sha") or "")
                ref = sha_full[:12]
                last_mod = str(parsed.get("lastModified") or "")
                runtime = parsed.get("runtime") if isinstance(parsed.get("runtime"), dict) else {}
                stage = str(runtime.get("stage") or "")
                parts = [p for p in (stage, last_mod[:10] if last_mod else "") if p]
                summary = _redact_text(" · ".join(parts) if parts else str(parsed.get("id") or "hf_space"), max_len=90)
                digest_input = f"{sha_full}:{last_mod}".encode("utf-8")
            except (ValueError, KeyError, TypeError):
                digest_input = body
        elif kind == "github_release":
            try:
                parsed = json.loads(body.decode("utf-8", errors="replace"))
                ref = str(parsed.get("tag_name") or "")
                pub = str(parsed.get("published_at") or "")
                summary = f"{ref} ({pub[:10]})" if pub else ref
                digest_input = f"{ref}:{pub}".encode("utf-8")
            except (ValueError, KeyError):
                digest_input = body
        else:
            text = body.decode("utf-8", errors="replace")
            first_heading = next((ln.strip("# ").strip() for ln in text.splitlines() if ln.strip()), "")
            ref = f"len:{len(text)}"
            summary = _redact_text(first_heading, max_len=90)
            digest_input = text.encode("utf-8")

        new_sha = hashlib.sha256(digest_input).hexdigest()
        changed = bool(prev_sha and new_sha != prev_sha)
        entry.update(
            {
                "status": "ok",
                "changed": changed,
                "ref": ref,
                "sha256": new_sha,
                "etag": new_etag or prev_etag,
                "summary": summary,
            }
        )
        if tid == "anomalyco/opencode" and local_oc and ref:
            v_loc = _parse_semver(local_oc)
            v_rem = _parse_semver(ref)
            if v_loc and v_rem and v_rem > v_loc:
                entry["version_lag"] = True

        new_items[tid] = {
            "etag": entry["etag"],
            "sha256": new_sha,
            "ref": ref,
            "summary": summary,
            "checked_at": round(ts_now, 1),
            "status": "ok",
        }
        results.append(entry)

    updated_state = {
        "schema_version": WATCHLIST_SCHEMA_VERSION,
        "updated_at": round(ts_now, 1),
        "items": new_items,
        "notified_fingerprints": list(state.get("notified_fingerprints") or []),
    }
    return results, updated_state


def synthesize_proposals(
    trajectory: dict[str, Any],
    watchlist: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build ranked, evidence-backed, proposal-only upgrade candidates."""
    proposals: list[dict[str, Any]] = []

    def _add(
        *,
        pid: str,
        title: str,
        priority: str,
        impact: int,
        category: str,
        evidence: str,
        proposed_action: str,
        verification_cmds: list[str],
        fp_basis: str,
    ) -> None:
        fp = hashlib.sha256(f"{pid}:{fp_basis}".encode("utf-8")).hexdigest()[:16]
        proposals.append(
            {
                "id": pid,
                "title": title,
                "priority": priority,
                "impact": impact,
                "category": category,
                "evidence": evidence,
                "proposed_action": proposed_action,
                "verification_cmds": verification_cmds,
                "fingerprint": fp,
            }
        )

    # 1. Truncated command outputs / repeated command re-runs
    trunc = trajectory["truncated_commands"]
    rep = trajectory["repeated_commands"]
    if trunc["count"] > 0 or rep["duplicate_runs"] > 0:
        top_t = ", ".join(f"`{c}` ({n}x)" for c, n in trunc["top_commands"][:3]) or "none"
        top_r = ", ".join(f"`{c}` (+{n} dup)" for c, n in rep["top_commands"][:3]) or "none"
        score = trunc["count"] * 3 + rep["duplicate_runs"] * 2
        prio = "P1" if score >= 10 else "P2"
        _add(
            pid="traj-cmd-truncation-reruns",
            title="Reduce Truncated Command Outputs & Duplicate Command Re-runs",
            priority=prio,
            impact=score,
            category="trajectory",
            evidence=(
                f"{trunc['count']} truncated command output(s) across {trunc['sessions_affected']} session(s) "
                f"(top: {top_t}); {rep['duplicate_runs']} duplicate command re-run(s) across "
                f"{rep['sessions_affected']} session(s) (top: {top_r})."
            ),
            proposed_action=(
                "Use `stream-cap` 1/3-head + 2/3-tail spillover paths (`rg -n` / `sed -n` on `/tmp/agy-output/run-*.log`) "
                "instead of re-running noisy commands; expand `cmd_token_guard.py` allowlist only after human review."
            ),
            verification_cmds=[
                "bwrap --unshare-net --ro-bind / / --tmpfs /tmp /usr/bin/python3 -B -m unittest discover -s tests -p 'test_*.py'",
                "hyperfine --style basic --warmup 3 --runs 20 \"seq 1 5000 | stream-cap -n 30 --no-spill >/dev/null\"",
                "prove-it --verify",
            ],
            fp_basis=f"trunc={trunc['count'] // 5}:rep={rep['duplicate_runs'] // 5}",
        )

    # 2. Repeated tool / hook errors
    errs = trajectory["repeated_errors"]
    if errs["repeated_signatures_count"] > 0:
        top_e = "; ".join(f"`{sig}` ({cnt}x)" for sig, cnt in errs["top_signatures"][:4])
        score = errs["total_errors"] * 2
        prio = "P1" if errs["total_errors"] >= 10 else "P2"
        _add(
            pid="traj-repeated-tool-hook-errors",
            title="Eliminate Recurring Tool & Pre-Tool Hook Failure Signatures",
            priority=prio,
            impact=score,
            category="trajectory",
            evidence=(
                f"{errs['total_errors']} total tool/hook errors with {errs['repeated_signatures_count']} "
                f"recurring signature(s): {top_e}."
            ),
            proposed_action=(
                "Audit the top recurring error signature (e.g., `coord_guard` unread-conflict re-reads or bad line ranges) "
                "and add targeted regression tests + clearer actionable error hints in the corresponding hook."
            ),
            verification_cmds=[
                "bwrap --unshare-net --ro-bind / / --tmpfs /tmp /usr/bin/python3 -B -m unittest discover -s tests -p 'test_bootstrap_lifecycle.py'",
                "agy-drift-check --check",
                "prove-it --verify",
            ],
            fp_basis=":".join(sig for sig, _ in errs["top_signatures"][:3]),
        )

    # 3. Immediate post-edit file re-reads
    rereads = trajectory["post_edit_rereads"]
    if rereads["count"] > 0:
        top_f = ", ".join(f"`{f}` ({n}x)" for f, n in rereads["top_files"][:4]) or "none"
        score = rereads["count"] * 2
        prio = "P2" if rereads["count"] >= 3 else "P3"
        _add(
            pid="traj-post-edit-rereads",
            title="Cut Redundant Immediate Post-Edit File Re-Reads",
            priority=prio,
            impact=score,
            category="trajectory",
            evidence=(
                f"{rereads['count']} immediate post-edit `read_file` call(s) across "
                f"{rereads['sessions_affected']} session(s) (top files: {top_f})."
            ),
            proposed_action=(
                "Trust `edit_file`/`write_file` success confirmation and verify via targeted unit tests (`prove-it`) "
                "rather than re-reading unchanged lines immediately after editing."
            ),
            verification_cmds=[
                "bwrap --unshare-net --ro-bind / / --tmpfs /tmp /usr/bin/python3 -B -m unittest discover -s tests -p 'test_harness_scout.py'",
                "prove-it --verify",
            ],
            fp_basis=f"rereads={rereads['count'] // 3}",
        )

    # 4. Slow turns / mega-session bloat targets
    mega = trajectory["slow_turns_and_mega_sessions"]
    if mega["mega_sessions_count"] > 0 or mega["slow_steps_count"] > 0 or mega["high_turn_sessions"]:
        top_m = ", ".join(
            f"`{m['session_id']}` ({m['source']}, {m['size_kb']}KB/{m['steps']} steps)"
            for m in mega["mega_sessions"][:3]
        ) or "none"
        score = mega["mega_sessions_count"] * 4 + mega["slow_steps_count"]
        prio = "P1" if mega["mega_sessions_count"] >= 3 else "P2"
        _add(
            pid="traj-mega-session-bloat",
            title="Curb Mega-Session Context Bloat & Slow Turns",
            priority=prio,
            impact=score,
            category="trajectory",
            evidence=(
                f"{mega['mega_sessions_count']} mega-session(s) (>500KB, >150 steps, or >100k ctx tokens: {top_m}), "
                f"{mega['slow_steps_count']} slow step(s) (>{int(mega['slow_threshold_s'])}s), and "
                f"{len(mega['high_turn_sessions'])} high-turn session(s) (>={HIGH_TURN_THRESHOLD} turns)."
            ),
            proposed_action=(
                "Trigger `/compact` earlier when `time_awareness.py` emits a mega-session nudge and delegate "
                "isolated multi-file slices via Depth-1 `invoke_subagent` to keep coordinator context lean."
            ),
            verification_cmds=[
                f"hyperfine --style basic --warmup 3 --runs 20 \"printf '{{\\\"hookEventName\\\":\\\"PreInvocation\\\",\\\"invocationNum\\\":0,\\\"conversationId\\\":\\\"bench\\\"}}' | AGY_NO_TIME=1 /usr/bin/python3 -B {xdg_config_home() / 'agy' / 'scripts' / 'time_awareness.py'} >/dev/null\"",
                "prove-it --verify",
            ],
            fp_basis=f"mega={mega['mega_sessions_count']}:slow={mega['slow_steps_count'] // 5}",
        )

    # 5. External watchlist updates & OpenCode version lag
    for item in watchlist:
        if item.get("changed"):
            _add(
                pid=f"watch-change-{item['id'].replace('/', '-')}",
                title=f"Review Upstream Change in {item['id']} ({item['ref']})",
                priority="P2",
                impact=8,
                category="watchlist",
                evidence=f"Upstream `{item['id']}` changed to `{item['ref']}` ({item.get('summary') or 'updated'}; sha256 `{item['sha256'][:12]}`).",
                proposed_action=(
                    f"Inspect {item['web_url']} in a read-only browser/review session and evaluate whether any "
                    "primitives merit a Proof-Ladder-verified port (never auto-apply)."
                ),
                verification_cmds=[
                    "bwrap --unshare-net --ro-bind / / --tmpfs /tmp /usr/bin/python3 -B -m unittest discover -s tests -p 'test_harness_scout.py'",
                    "agy-drift-check --check",
                    "prove-it --verify",
                ],
                fp_basis=f"{item['sha256'][:16]}",
            )
        elif item.get("version_lag"):
            _add(
                pid="watch-opencode-version-lag",
                title=f"Evaluate OpenCode Upgrade ({item.get('local_version')} -> {item['ref']})",
                priority="P2",
                impact=7,
                category="watchlist",
                evidence=(
                    f"Installed OpenCode `{item.get('local_version')}` lags latest upstream release "
                    f"`{item['ref']}` on `anomalyco/opencode` ({item.get('summary')})."
                ),
                proposed_action=(
                    f"Review release notes at {item['web_url']} and upgrade manually after verifying "
                    "`opencode models` and `agy-route-model` compatibility."
                ),
                verification_cmds=[
                    "bwrap --unshare-net --ro-bind / / --tmpfs /tmp /usr/bin/python3 -B -m unittest discover -s tests -p 'test_bootstrap_lifecycle.py'",
                    "hyperfine --style basic --warmup 2 --runs 5 \"opencode --version\"",
                    "prove-it --verify",
                ],
                fp_basis=f"{item.get('local_version')}->{item['ref']}",
            )

    prio_order = {"P1": 0, "P2": 1, "P3": 2}
    proposals.sort(key=lambda p: (prio_order.get(p["priority"], 9), -int(p["impact"]), p["id"]))
    return proposals


def render_proposals_markdown(
    *,
    trajectory: dict[str, Any],
    watchlist: list[dict[str, Any]],
    proposals: list[dict[str, Any]],
    now: float | None = None,
) -> str:
    ts_now = time.time() if now is None else float(now)
    dt = datetime.fromtimestamp(ts_now, tz=timezone.utc)
    today = datetime.fromtimestamp(ts_now).astimezone().strftime("%Y-%m-%d")
    stamp = dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    summary = (
        f"Automated read-only 7d trajectory waste report ({trajectory['agy_sessions_scanned']} AGY sessions, "
        f"{trajectory['opencode_sessions_scanned']} OpenCode sessions, {len(proposals)} ranked proposal(s)) "
        f"and external harness watchlist audit."
    )

    lines = [
        "---",
        "id: harness-scout-proposals",
        'title: "Harness Scout — 7d Trajectory Waste & Watchlist Proposals"',
        "layer: L3",
        "domain: inbox",
        f'summary: "{summary}"',
        "status: active",
        "private: false",
        f"updated: {today}",
        'parents: ["[[00-ATLAS|Atlas]]"]',
        "cites: []",
        "supports: []",
        "contradicts: []",
        "applies_to: []",
        "confidence: 0.9",
        "---",
        "",
        "# Harness Scout — 7d Trajectory Waste & Watchlist Proposals",
        "",
        f"Generated `{stamp}` by `agy-harness-scout` (**strictly read-only / proposal-only** — zero live hooks or configs mutated).",
        "",
        "## 1. Internal 7d Trajectory Waste Summary (`$0` Local)",
        "",
        "| Metric | 7d Count | Detail |",
        "| :--- | ---: | :--- |",
        f"| AGY Transcripts Scanned | {trajectory['agy_sessions_scanned']} | {trajectory['agy_steps_scanned']} total steps |",
        f"| OpenCode Sessions Scanned | {trajectory['opencode_sessions_scanned']} | {trajectory['opencode_tool_parts_scanned']} tool parts (`available={trajectory['opencode_available']}`) |",
        f"| `agy-time` Sessions / Turns | {trajectory['time_db_sessions_7d']} / {trajectory['time_db_turns_7d']} | {len(trajectory['slow_turns_and_mega_sessions']['high_turn_sessions'])} high-turn (>={HIGH_TURN_THRESHOLD} turns) |",
        f"| Immediate Post-Edit File Re-Reads | {trajectory['post_edit_rereads']['count']} | {trajectory['post_edit_rereads']['sessions_affected']} session(s) affected |",
        f"| Truncated Command Outputs | {trajectory['truncated_commands']['count']} | {trajectory['truncated_commands']['sessions_affected']} session(s) affected |",
        f"| Duplicate Command Re-Runs | {trajectory['repeated_commands']['duplicate_runs']} | {trajectory['repeated_commands']['sessions_affected']} session(s) affected |",
        f"| Total Tool / Hook Errors | {trajectory['repeated_errors']['total_errors']} | {trajectory['repeated_errors']['repeated_signatures_count']} recurring signature(s)"
        + (f" ({trajectory['repeated_errors']['rg_no_match_exits']} benign `rg:rc=1` excluded)" if trajectory['repeated_errors'].get('rg_no_match_exits') else "")
        + " |",
        f"| Slow Steps (>{int(trajectory['slow_turns_and_mega_sessions']['slow_threshold_s'])}s) / Mega-Sessions | {trajectory['slow_turns_and_mega_sessions']['slow_steps_count']} / {trajectory['slow_turns_and_mega_sessions']['mega_sessions_count']} | >500KB, >150 steps, or >100k ctx tokens |",
        "",
        "## 2. External Harness Watchlist (ETag + SHA-256 Cached)",
        "",
        "| Target | Status | Latest Ref | Changed | Summary |",
        "| :--- | :--- | :--- | :---: | :--- |",
    ]

    for w in watchlist:
        ref = w.get("ref") or "—"
        chg = "YES" if w.get("changed") else ("LAG" if w.get("version_lag") else "no")
        summ = str(w.get("summary") or "—").replace("|", "/")
        lines.append(f"| `{w['id']}` | `{w['status']}` | `{ref}` | {chg} | {summ} |")

    lines.extend(["", "## 3. Ranked Proposal Queue (Manual Review Required)", ""])
    if not proposals:
        lines.append("No actionable waste or upstream drift detected in this 7d window.")
    else:
        for rank, prop in enumerate(proposals, start=1):
            lines.extend(
                [
                    f"### {rank}. [{prop['priority']}] {prop['title']} (`{prop['id']}`)",
                    "",
                    f"- **Category:** `{prop['category']}` | **Impact Score:** `{prop['impact']}` | **Fingerprint:** `{prop['fingerprint']}`",
                    f"- **Evidence:** {prop['evidence']}",
                    f"- **Proposed Action (Read-Only Suggestion):** {prop['proposed_action']}",
                    "- **Verification Commands:**",
                    "```bash",
                    *prop["verification_cmds"],
                    "```",
                    "",
                ]
            )

    return "\n".join(lines).rstrip() + "\n"


def ntfy_notify(
    title: str,
    message: str,
    *,
    urgent: bool = False,
    helper_bin: Path | None = None,
) -> dict[str, Any]:
    """Send an ntfy notification via local agy-notify helper (fail-open)."""
    candidates: list[Path] = []
    if helper_bin is not None:
        candidates.append(helper_bin)
    else:
        env_helper = os.environ.get("AGY_NTFY_HELPER", "").strip()
        if env_helper:
            candidates.append(Path(env_helper).expanduser())
        default_notify = _default_notify_bin()
        if default_notify.is_file():
            candidates.append(default_notify)

    for bin_path in candidates:
        if not bin_path.is_file() or not os.access(bin_path, os.X_OK):
            continue
        argv = [str(bin_path), message, "--title", title]
        if urgent:
            argv.append("--urgent")
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=10.0, shell=False, check=False)
            if proc.returncode == 0:
                return {"sent": True, "helper": str(bin_path), "title": title}
            return {
                "sent": False,
                "helper": str(bin_path),
                "reason": f"exit {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:120]}",
            }
        except (OSError, subprocess.SubprocessError) as exc:
            return {"sent": False, "helper": str(bin_path), "reason": str(exc)}

    return {"sent": False, "reason": "no executable ntfy helper found"}


def run_scout(
    *,
    brain_dir: Path | None = None,
    opencode_db: Path | None = None,
    sessions_db: Path | None = None,
    state_path: Path | None = None,
    proposals_path: Path | None = None,
    window_days: int = 7,
    dry_run: bool = True,
    notify: bool = False,
    offline: bool = False,
    http_fetch: Callable[[str, str | None], tuple[int, str | None, bytes]] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    ts_now = time.time() if now is None else float(now)
    eff_state = state_path or _default_state_path()
    eff_proposals = proposals_path or _default_proposals_path()
    prev_state = load_watchlist_state(eff_state)
    trajectory = mine_trajectories(
        brain_dir=brain_dir,
        opencode_db=opencode_db,
        sessions_db=sessions_db,
        window_days=window_days,
        now=ts_now,
    )
    watchlist, next_state = check_watchlist(
        state=prev_state,
        http_fetch=http_fetch,
        offline=offline,
        now=ts_now,
    )
    proposals = synthesize_proposals(trajectory, watchlist)
    markdown = render_proposals_markdown(
        trajectory=trajectory,
        watchlist=watchlist,
        proposals=proposals,
        now=ts_now,
    )

    prev_notified = set(str(x) for x in (prev_state.get("notified_fingerprints") or []))
    new_proposals = [p for p in proposals if p["fingerprint"] not in prev_notified]
    notif_result: dict[str, Any] = {"sent": False, "new_count": len(new_proposals), "reason": "skipped"}

    if not dry_run:
        atomic_write_text(eff_proposals, markdown)
        if notify:
            if new_proposals:
                top_titles = "; ".join(f"[{p['priority']}] {p['title']}" for p in new_proposals[:3])
                msg = f"{len(new_proposals)} new harness proposal(s): {top_titles}. See 00-inbox/harness-scout-proposals.md"
                res = ntfy_notify("AGY Harness Scout", msg)
                notif_result = {**res, "new_count": len(new_proposals)}
                if res.get("sent"):
                    merged = sorted(prev_notified | {p["fingerprint"] for p in new_proposals})[-200:]
                    next_state["notified_fingerprints"] = merged
            else:
                notif_result = {"sent": False, "new_count": 0, "reason": "unchanged (zero spam)"}
        save_watchlist_state(eff_state, next_state)
    else:
        notif_result = {"sent": False, "new_count": len(new_proposals), "reason": "dry-run"}

    return {
        "dry_run": dry_run,
        "proposals_path": str(eff_proposals),
        "state_path": str(eff_state),
        "trajectory": trajectory,
        "watchlist": watchlist,
        "proposals": proposals,
        "new_proposals_count": len(new_proposals),
        "notification": notif_result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agy-harness-scout",
        description="Read-only 7d trajectory waste miner & external harness watchlist scout (proposal-only).",
    )
    mode_grp = parser.add_mutually_exclusive_group()
    mode_grp.add_argument("--run", action="store_true", help="Write watchlist state and Atlas L3 proposals queue")
    mode_grp.add_argument("--dry-run", action="store_true", help="Run read-only without writing state/Atlas or notifying (default)")
    parser.add_argument("--notify", action="store_true", help="Send ntfy digest via local helper only when new proposals appear")
    parser.add_argument("--offline", action="store_true", help="Skip external HTTP watchlist checks (local 7d mining only)")
    parser.add_argument("--window-days", type=int, default=7, help="Trajectory lookback window in days (default: 7)")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Emit full structured JSON report to stdout")
    args = parser.parse_args(argv)

    dry_run = not args.run
    report = run_scout(
        window_days=max(1, int(args.window_days)),
        dry_run=dry_run,
        notify=bool(args.notify),
        offline=bool(args.offline),
    )

    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0

    traj = report["trajectory"]
    mode_lbl = "DRY-RUN" if dry_run else "RUN"
    print(
        f"[agy-harness-scout:{mode_lbl}] 7d scanned: agy={traj['agy_sessions_scanned']} ({traj['agy_steps_scanned']} steps), "
        f"opencode={traj['opencode_sessions_scanned']}, time_db={traj['time_db_sessions_7d']}/{traj['time_db_turns_7d']}t"
    )
    print(
        f"  waste: rereads={traj['post_edit_rereads']['count']}, trunc_cmds={traj['truncated_commands']['count']}, "
        f"dup_cmds={traj['repeated_commands']['duplicate_runs']}, errors={traj['repeated_errors']['total_errors']}, "
        f"slow={traj['slow_turns_and_mega_sessions']['slow_steps_count']}, mega={traj['slow_turns_and_mega_sessions']['mega_sessions_count']}"
    )
    print(
        f"  proposals={len(report['proposals'])} (new={report['new_proposals_count']}), "
        f"notify={report['notification'].get('sent')} ({report['notification'].get('reason', 'ok')})"
    )
    if not dry_run:
        print(f"  wrote: {report['proposals_path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
