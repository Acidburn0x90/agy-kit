#!/usr/bin/env python3
"""Deterministic cross-conversation file-mutation coordinator (SQLite WAL CAS).

Lifecycle events:
- PostToolUse (read_file | view_file): records canonical path + SHA-256 read snapshot.
- PreToolUse (edit_file | write_file | replace_file_content | write_to_file):
  acquires a short write lease (15s TTL) and denies stale or concurrent cross-session writes.
- PostToolUse (edit_file | write_file | replace_file_content | write_to_file):
  releases lease, records mutation row, and updates caller read snapshot.
- PreInvocation: injects compact cross-session delta notice when other sessions modified files.

CLI:
  agy-coord --recent [--minutes 60] [--json] [--db PATH]
  agy-coord --post-finding TEXT [--topic TOPIC] [--session ID] [--ttl SECS] [--json] [--db PATH]
  agy-coord --findings [--topic TOPIC] [--session ID] [--json] [--db PATH]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile
import time
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import (  # type: ignore
    UNPARSEABLE_INLINE_WRITE,
    find_shell_write_targets,
    split_shell_segments,
    strip_cmd_wrappers,
    xdg_state_home,
)

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
MAX_HASH_BYTES = 10 * 1024 * 1024
LEASE_TTL_S = 15.0
LOOKBACK_S = 3600.0
MAX_DELTA_ITEMS = 8
DEFAULT_FINDING_TTL_S = 3600.0
MIN_FINDING_TTL_S = 10.0
MAX_FINDING_TTL_S = 86400.0
MAX_FINDINGS_ROWS = 500
MAX_FINDING_CHARS = 240
MAX_TOPIC_CHARS = 48
MAX_PREINVOCATION_FINDINGS = 4
MAX_PREINVOCATION_FINDING_CHARS = 140

READ_TOOLS = frozenset({"read_file", "view_file"})
WRITE_TOOLS = frozenset({"edit_file", "write_file", "replace_file_content", "write_to_file"})
PATH_KEYS = ("Path", "AbsolutePath", "TargetFile", "target_file", "file_path", "path")
_ABS_PATH_CAND_RE = re.compile(r"""(?:^|[\s'"=(,:])(/(?:[^\s'"`\\);,]+))""")
_QUOTED_STR_RE = re.compile(r"""(['"])((?:\\.|(?!\1).)*)\1""")
_SUSPICIOUS_PATH_EXPR_RE = re.compile(
    r"(?:~|\$HOME\b|\$\{HOME\}|\$PWD\b|\$\{PWD\}|\$OLDPWD\b|\$\{OLDPWD\}|\.\.|"
    r"\bchr\s*\(|\bfromhex\b|\bb64decode\b|\\x2f|\\057)",
    re.IGNORECASE,
)


def _sanitize(val: Any) -> str:
    s = _CTRL_RE.sub("?", str(val))
    return s.replace("<", "&lt;").replace(">", "&gt;")


def _short_path(raw_path: str) -> str:
    p = str(raw_path)
    try:
        home = str(Path.home())
    except (OSError, RuntimeError):
        return p
    if home and home != os.sep:
        if p == home:
            return "~"
        if p.startswith(home + os.sep):
            return "~" + p[len(home):]
    return p


def _resolve_db_path(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_db = os.environ.get("AGY_COORD_DB", "").strip()
    if env_db:
        return Path(env_db).expanduser()
    return xdg_state_home() / "agy-coord" / "coord.db"


def _reject_symlink_db_paths(db_path: Path) -> None:
    if os.path.islink(db_path.parent):
        raise PermissionError(f"Refusing symlink coordination DB parent: {db_path.parent}")
    for candidate in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")):
        if os.path.islink(candidate):
            raise PermissionError(f"Refusing symlink coordination DB path: {candidate}")


def _open_db(db_path: Path) -> sqlite3.Connection:
    _reject_symlink_db_paths(db_path)
    db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    _reject_symlink_db_paths(db_path)
    try:
        os.chmod(db_path.parent, 0o700)
    except OSError:
        pass
    is_new = not db_path.exists()
    conn = sqlite3.connect(str(db_path), timeout=2.0, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=1000;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        if is_new:
            conn.execute("PRAGMA journal_mode=WAL;")
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{db_path}{suffix}")
            if os.path.islink(p):
                raise PermissionError(f"Refusing symlink coordination DB path: {p}")
            if p.exists():
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS reads (
                conv_id TEXT NOT NULL,
                path TEXT NOT NULL,
                sha256 TEXT,
                updated_ts REAL NOT NULL,
                PRIMARY KEY (conv_id, path)
            );
            CREATE TABLE IF NOT EXISTS leases (
                path TEXT PRIMARY KEY,
                conv_id TEXT NOT NULL,
                expires_ts REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mutations (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                conv_id TEXT NOT NULL,
                tool TEXT NOT NULL,
                path TEXT NOT NULL,
                sha256_after TEXT
            );
            CREATE TABLE IF NOT EXISTS cursors (
                conv_id TEXT PRIMARY KEY,
                last_seq INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS findings (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                expires_ts REAL NOT NULL,
                conv_id TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT 'general',
                summary TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_findings_expires_seq ON findings(expires_ts, seq DESC);
            CREATE TABLE IF NOT EXISTS finding_cursors (
                conv_id TEXT PRIMARY KEY,
                last_seq INTEGER NOT NULL,
                updated_ts REAL NOT NULL
            );
            """
        )
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{db_path}{suffix}")
            if os.path.islink(p):
                raise PermissionError(f"Refusing symlink coordination DB path: {p}")
            if p.exists():
                try:
                    os.chmod(p, 0o600)
                except OSError:
                    pass
        return conn
    except BaseException:
        conn.close()
        raise


def _file_sha256(path: Path) -> str | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        if st.st_size > MAX_HASH_BYTES:
            return f"size:{st.st_size}:mtime:{st.st_mtime_ns}"
        h = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_HASH_BYTES:
                return f"size:{max(st.st_size, total)}:mtime:{st.st_mtime_ns}"
            h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _resolve_session_id(payload: dict[str, Any], *, ephemeral_if_missing: bool = True) -> str:
    for key in ("conversationId", "sessionId", "session_id"):
        raw = payload.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    for env_key in ("AGY_CONVERSATION_ID", "CONVERSATION_ID"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            return env_val
    if ephemeral_if_missing:
        tc_id = payload.get("toolCallId")
        if not (isinstance(tc_id, str) and tc_id.strip()):
            tc = payload.get("toolCall")
            if isinstance(tc, dict):
                tc_id = tc.get("toolCallId") or tc.get("id")
        if isinstance(tc_id, str) and tc_id.strip():
            return f"ephemeral-tc-{tc_id.strip()[:64]}"
        return f"ephemeral-ppid-{os.getppid()}"
    return "unknown"


def _expand_unrealpath(raw: str, cwd: str | None) -> str:
    p = os.path.expanduser(raw.strip())
    if cwd and not os.path.isabs(p):
        p = os.path.join(os.path.expanduser(cwd), p)
    return os.path.abspath(p)


def _extract_raw_paths(args: dict[str, Any]) -> tuple[list[str], bool]:
    out: list[str] = []
    invalid = False
    for k in PATH_KEYS:
        if k not in args or args[k] is None:
            continue
        raw = args[k]
        if not isinstance(raw, str) or "\x00" in raw:
            invalid = True
            continue
        s = raw.strip()
        if s and s not in out:
            out.append(s)
    return out, invalid


def _extract_shell_targets(args: dict[str, Any], cwd: str | None) -> tuple[list[str], set[str], bool]:
    cmds: list[str] = []
    for k in ("CommandLine", "command", "cmd"):
        if k not in args or args[k] is None:
            continue
        val = args[k]
        if not isinstance(val, str) or "\x00" in val:
            return [], set(), True
        if val.strip():
            cmds.append(val)
    eff_cwd = os.path.expanduser(cwd) if cwd else ""
    targets: list[str] = []
    rm_ln_only: set[str] = set()
    other_paths: set[str] = set()
    for cmd in cmds:
        for t in find_shell_write_targets(cmd, cwd=eff_cwd):
            if t and "\x00" not in t and t not in targets:
                targets.append(t)
        for tokens, _sep, redirects in split_shell_segments(cmd):
            for r_t in redirects:
                other_paths.add(_expand_unrealpath(r_t, cwd))
            words = strip_cmd_wrappers(tokens)
            if not words:
                continue
            bname = os.path.basename(words[0])
            pos = [a for a in words[1:] if not a.startswith("-")]
            if bname in ("rm", "unlink", "ln"):
                for p_arg in pos:
                    rm_ln_only.add(_expand_unrealpath(p_arg, cwd))
            else:
                for p_arg in pos:
                    other_paths.add(_expand_unrealpath(p_arg, cwd))
    return targets, (rm_ln_only - other_paths), False


def post_finding(
    db_path: Path,
    *,
    summary: str,
    conv_id: str = "cli",
    topic: str = "general",
    ttl_s: float = DEFAULT_FINDING_TTL_S,
    now: float | None = None,
) -> dict[str, Any]:
    clean_summary = _sanitize((summary or "").strip())[:MAX_FINDING_CHARS]
    if not clean_summary:
        raise ValueError("finding summary must be non-empty")
    clean_topic = (_sanitize((topic or "general").strip())[:MAX_TOPIC_CHARS]) or "general"
    clean_conv = (_sanitize((conv_id or "cli").strip())[:64]) or "cli"
    clamped_ttl = min(MAX_FINDING_TTL_S, max(MIN_FINDING_TTL_S, float(ttl_s)))
    ts = time.time() if now is None else float(now)
    expires_ts = ts + clamped_ttl

    conn = _open_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("DELETE FROM findings WHERE expires_ts <= ?;", (ts,))
        cur = conn.execute(
            "INSERT INTO findings(ts, expires_ts, conv_id, topic, summary) VALUES (?, ?, ?, ?, ?);",
            (ts, expires_ts, clean_conv, clean_topic, clean_summary),
        )
        seq = int(cur.lastrowid or 0)
        conn.execute(
            "DELETE FROM findings WHERE seq NOT IN "
            "(SELECT seq FROM findings ORDER BY seq DESC LIMIT ?);",
            (MAX_FINDINGS_ROWS,),
        )
        conn.execute("COMMIT;")
        return {
            "seq": seq,
            "ts": ts,
            "expires_ts": expires_ts,
            "ttl_s": clamped_ttl,
            "conv_id": clean_conv,
            "topic": clean_topic,
            "summary": clean_summary,
        }
    finally:
        conn.close()


def query_findings(
    db_path: Path,
    *,
    topic: str | None = None,
    session: str | None = None,
    limit: int = 50,
    now: float | None = None,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    ts = time.time() if now is None else float(now)
    cap = max(1, min(int(limit), MAX_FINDINGS_ROWS + 100))
    clean_topic = topic.strip() if topic and topic.strip() else None
    clean_sess = session.strip() if session and session.strip() else None
    like_sess = f"{clean_sess}%" if clean_sess else None

    conn = _open_db(db_path)
    try:
        rows = conn.execute(
            "SELECT seq, ts, expires_ts, conv_id, topic, summary "
            "FROM findings "
            "WHERE expires_ts > ? "
            "AND (? IS NULL OR topic = ?) "
            "AND (? IS NULL OR conv_id = ? OR conv_id LIKE ?) "
            "ORDER BY seq DESC LIMIT ?;",
            (ts, clean_topic, clean_topic, clean_sess, clean_sess, like_sess, cap),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def handle_hook(payload: dict, db_path: Path | None = None, now: float | None = None) -> dict:
    if not isinstance(payload, dict):
        return {"decision": "deny", "reason": "COORD_INVALID_PAYLOAD: payload must be a JSON object."}
    event = str(payload.get("hookEventName") or payload.get("event") or "").strip()
    is_pre_inv = event == "PreInvocation" or ("invocationNum" in payload and "toolCall" not in payload)
    is_post = (event == "PostToolUse") or (
        event != "PreToolUse" and ("toolResponse" in payload or "result" in payload)
    )
    conv_id = _resolve_session_id(payload, ephemeral_if_missing=not is_pre_inv)
    raw_cwd = payload.get("cwd")
    if raw_cwd is not None and (not isinstance(raw_cwd, str) or "\x00" in raw_cwd):
        return {"decision": "deny", "reason": "COORD_INVALID_PAYLOAD: invalid cwd."} if not is_post else {}
    cwd = raw_cwd.strip() if isinstance(raw_cwd, str) and raw_cwd.strip() else os.getcwd()
    now_ts = time.time() if now is None else float(now)

    conn = _open_db(_resolve_db_path(db_path))
    try:
        if is_pre_inv:
            cur_row = conn.execute(
                "SELECT last_seq FROM cursors WHERE conv_id = ?", (conv_id,)
            ).fetchone()
            if cur_row is None:
                rows = conn.execute(
                    "SELECT seq, ts, conv_id, tool, path FROM mutations "
                    "WHERE conv_id != ? AND ts >= ? ORDER BY seq DESC LIMIT ?",
                    (conv_id, now_ts - LOOKBACK_S, MAX_DELTA_ITEMS),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT seq, ts, conv_id, tool, path FROM mutations "
                    "WHERE conv_id != ? AND seq > ? ORDER BY seq DESC LIMIT ?",
                    (conv_id, int(cur_row["last_seq"]), MAX_DELTA_ITEMS),
                ).fetchall()
            max_seq_row = conn.execute("SELECT COALESCE(MAX(seq), 0) AS m FROM mutations").fetchone()
            conn.execute(
                "INSERT OR REPLACE INTO cursors(conv_id, last_seq) VALUES (?, ?)",
                (conv_id, int(max_seq_row["m"])),
            )

            fcur_row = conn.execute("SELECT last_seq FROM finding_cursors WHERE conv_id = ?", (conv_id,)).fetchone()
            last_fseq = int(fcur_row["last_seq"]) if fcur_row is not None else 0
            max_fseq = int(
                conn.execute("SELECT COALESCE(MAX(seq), 0) FROM findings WHERE expires_ts > ?", (now_ts,)).fetchone()[0]
            )
            finding_rows = conn.execute(
                "SELECT seq, ts, conv_id, topic, summary FROM findings "
                "WHERE seq > ? AND expires_ts > ? AND conv_id != ? ORDER BY seq DESC LIMIT ?",
                (last_fseq, now_ts, conv_id, MAX_PREINVOCATION_FINDINGS),
            ).fetchall()
            conn.execute(
                "INSERT OR REPLACE INTO finding_cursors(conv_id, last_seq, updated_ts) VALUES (?, ?, ?)",
                (conv_id, max(last_fseq, max_fseq), now_ts),
            )

            if not rows and not finding_rows:
                return {}
            sections: list[str] = []
            if rows:
                bullets = [
                    f"- {_sanitize(_short_path(r['path']))} ({_sanitize(r['conv_id'][:8])} "
                    f"{max(1, int((now_ts - float(r['ts'])) // 60))}m {_sanitize(r['tool'])})"
                    for r in rows
                ]
                sections.append("[coord] peer edits (re-read first):\n" + "\n".join(bullets))
            if finding_rows:
                fbullets = [
                    f"- [{_sanitize(r['topic'])[:MAX_TOPIC_CHARS]}] "
                    f"{_sanitize(r['summary'])[:MAX_PREINVOCATION_FINDING_CHARS]} "
                    f"(by {_sanitize(r['conv_id'][:8])})"
                    for r in finding_rows
                ]
                sections.append("[coord_guard] Live findings from sibling sessions:\n" + "\n".join(fbullets))
            return {"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(sections)}}]}

        raw_tc = payload.get("toolCall")
        if raw_tc is not None and not isinstance(raw_tc, dict):
            return {"decision": "deny", "reason": "COORD_INVALID_PAYLOAD: toolCall must be an object."} if not is_post else {}
        tool_call = raw_tc if isinstance(raw_tc, dict) else {}
        tool_name = str(tool_call.get("name") or payload.get("toolName") or "").strip()
        raw_args = tool_call.get("args")
        if raw_args is not None and not isinstance(raw_args, dict):
            return {"decision": "deny", "reason": "COORD_INVALID_PAYLOAD: toolCall.args must be an object."} if not is_post else {}
        args = raw_args if isinstance(raw_args, dict) else {}

        rm_ln_only: set[str] = set()
        if tool_name == "run_command":
            raw_paths, rm_ln_only, invalid = _extract_shell_targets(args, cwd)
            if invalid:
                return {"decision": "deny", "reason": "COORD_INVALID_PAYLOAD: invalid command argument."} if not is_post else {}
        else:
            raw_paths, invalid = _extract_raw_paths(args)
            if invalid:
                return {"decision": "deny", "reason": "COORD_INVALID_PAYLOAD: invalid path argument."} if not is_post else {}

        if not raw_paths:
            return {"decision": "allow"} if not is_post else {}

        tmp_root = os.path.realpath(tempfile.gettempdir())
        art_raw = str(payload.get("artifactDirectoryPath") or "").strip()
        art_root = os.path.realpath(os.path.expanduser(art_raw)) if art_raw else ""

        def _is_exempt_dir(p_real: str) -> bool:
            if p_real == tmp_root or p_real.startswith(tmp_root + os.sep):
                return True
            if art_root and (p_real == art_root or p_real.startswith(art_root + os.sep)):
                return True
            return False

        def _cmd_strictly_confined_to_exempt_tmp(
            cmd_list: list[str], extra_paths: list[str], cur_cwd: str
        ) -> bool:
            if not _is_exempt_dir(os.path.realpath(cur_cwd)):
                return False
            for ep in extra_paths:
                if ep == UNPARSEABLE_INLINE_WRITE:
                    continue
                if not _is_exempt_dir(os.path.realpath(_expand_unrealpath(ep, cur_cwd))):
                    return False
            allowed_exec_prefixes = ("/usr/bin/", "/bin/", "/usr/local/bin/")
            for raw_cmd in cmd_list:
                if _SUSPICIOUS_PATH_EXPR_RE.search(raw_cmd):
                    return False
                cands = [m.group(1) for m in _ABS_PATH_CAND_RE.findall(raw_cmd)] if False else [
                    m.group(1) for m in _ABS_PATH_CAND_RE.finditer(raw_cmd)
                ]
                for qm in _QUOTED_STR_RE.finditer(raw_cmd):
                    lit = qm.group(2).replace('\\"', '"').replace("\\'", "'").strip()
                    if lit.startswith("/"):
                        cands.append(lit)
                for cand in cands:
                    if cand.startswith("/dev/"):
                        continue
                    if cand.startswith(allowed_exec_prefixes) and os.path.isfile(cand) and os.access(cand, os.X_OK):
                        continue
                    try:
                        cand_real = os.path.realpath(cand)
                    except OSError:
                        return False
                    if not _is_exempt_dir(cand_real):
                        return False
            return True

        if tool_name == "run_command" and UNPARSEABLE_INLINE_WRITE in raw_paths:
            cmd_blobs = [
                str(args[k])
                for k in ("CommandLine", "command", "cmd")
                if isinstance(args.get(k), str) and str(args[k]).strip()
            ]
            if not is_post and not _cmd_strictly_confined_to_exempt_tmp(cmd_blobs, raw_paths, cwd):
                return {
                    "decision": "deny",
                    "reason": "COORD_UNPARSEABLE_SHELL_WRITE: refusing unparseable shell write.",
                }
            raw_paths = [p for p in raw_paths if p != UNPARSEABLE_INLINE_WRITE]
            if not raw_paths:
                return {"decision": "allow"} if not is_post else {}

        resolved_targets: list[tuple[str, Path, Path]] = []
        dir_targets: list[str] = []
        seen_canon: set[str] = set()
        seen_dirs: set[str] = set()
        for rp in raw_paths:
            unrealpath = _expand_unrealpath(rp, cwd)
            if os.path.islink(unrealpath):
                if tool_name == "run_command" and unrealpath in rm_ln_only:
                    continue
                if not is_post and (tool_name in WRITE_TOOLS or tool_name == "run_command"):
                    return {
                        "decision": "deny",
                        "reason": f"COORD_SYMLINK_DENIED: refusing write through symlink '{rp}'.",
                    }
                continue
            try:
                canon = Path(os.path.realpath(unrealpath))
            except OSError:
                if not is_post:
                    return {"decision": "deny", "reason": f"COORD_INVALID_PATH: unable to resolve '{rp}'."}
                continue
            if tool_name == "run_command":
                try:
                    st_chk = os.lstat(canon)
                    if stat.S_ISDIR(st_chk.st_mode):
                        d_str = str(canon)
                        if d_str not in seen_dirs:
                            seen_dirs.add(d_str)
                            dir_targets.append(d_str)
                        continue
                    if not stat.S_ISREG(st_chk.st_mode):
                        continue
                except OSError:
                    pass
            t_str = str(canon)
            if t_str not in seen_canon:
                seen_canon.add(t_str)
                resolved_targets.append((t_str, Path(unrealpath), canon))

        if not resolved_targets and not dir_targets:
            return {"decision": "allow"} if not is_post else {}

        if not is_post and (tool_name in WRITE_TOOLS or tool_name == "run_command"):
            conn.execute("BEGIN IMMEDIATE;")
            for d_str in dir_targets:
                d_norm = d_str.rstrip(os.sep)
                prefix = (d_norm + os.sep) if d_norm else os.sep
                sub_lease = conn.execute(
                    "SELECT path, conv_id, expires_ts FROM leases "
                    "WHERE conv_id != ? AND expires_ts > ? "
                    "AND (path = ? OR substr(path, 1, ?) = ?) LIMIT 1",
                    (conv_id, now_ts, d_str, len(prefix), prefix),
                ).fetchone()
                if sub_lease is not None:
                    conn.execute("ROLLBACK;")
                    return {
                        "decision": "deny",
                        "reason": (
                            f"COORD_LOCK_CONFLICT: directory '{d_str}' contains '{sub_lease['path']}' "
                            f"actively locked by session {sub_lease['conv_id'][:8]}."
                        ),
                    }
            for t_str, unreal_p, _target in resolved_targets:
                lease = conn.execute("SELECT conv_id, expires_ts FROM leases WHERE path = ?", (t_str,)).fetchone()
                if lease and lease["conv_id"] != conv_id and float(lease["expires_ts"]) > now_ts:
                    conn.execute("ROLLBACK;")
                    return {
                        "decision": "deny",
                        "reason": f"COORD_LOCK_CONFLICT: {t_str} is actively locked by session {lease['conv_id'][:8]}.",
                    }
                disk_sha = _file_sha256(unreal_p)
                if disk_sha is not None:
                    snap = conn.execute(
                        "SELECT sha256 FROM reads WHERE conv_id = ? AND path = ?", (conv_id, t_str)
                    ).fetchone()
                    if snap is not None and snap["sha256"] and snap["sha256"] != disk_sha:
                        conn.execute("ROLLBACK;")
                        return {
                            "decision": "deny",
                            "reason": f"STALE_READ_CONFLICT: {t_str} changed on disk since last read. Re-read before editing.",
                        }
                    if snap is None:
                        recent_other = conn.execute(
                            "SELECT conv_id FROM mutations WHERE path = ? AND conv_id != ? AND ts >= ? LIMIT 1",
                            (t_str, conv_id, now_ts - LOOKBACK_S),
                        ).fetchone()
                        if recent_other is not None:
                            conn.execute("ROLLBACK;")
                            return {
                                "decision": "deny",
                                "reason": f"CROSS_SESSION_UNREAD_CONFLICT: {t_str} was recently modified by {recent_other['conv_id'][:8]}. Read it first.",
                            }
            for t_str, _unreal_p, _target in resolved_targets:
                conn.execute(
                    "INSERT OR REPLACE INTO leases(path, conv_id, expires_ts) VALUES (?, ?, ?)",
                    (t_str, conv_id, now_ts + LEASE_TTL_S),
                )
            conn.execute("COMMIT;")
            return {"decision": "allow"}

        if is_post and tool_name in READ_TOOLS:
            for t_str, unreal_p, _target in resolved_targets:
                sha = _file_sha256(unreal_p)
                if sha is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO reads(conv_id, path, sha256, updated_ts) VALUES (?, ?, ?, ?)",
                        (conv_id, t_str, sha, now_ts),
                    )
                else:
                    conn.execute("DELETE FROM reads WHERE conv_id = ? AND path = ?", (conv_id, t_str))
            return {}

        if is_post and (tool_name in WRITE_TOOLS or tool_name == "run_command"):
            for t_str, unreal_p, _target in resolved_targets:
                sha = _file_sha256(unreal_p)
                conn.execute("DELETE FROM leases WHERE path = ? AND conv_id = ?", (t_str, conv_id))
                conn.execute(
                    "INSERT INTO mutations(ts, conv_id, tool, path, sha256_after) VALUES (?, ?, ?, ?, ?)",
                    (now_ts, conv_id, tool_name, t_str, sha),
                )
                if sha is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO reads(conv_id, path, sha256, updated_ts) VALUES (?, ?, ?, ?)",
                        (conv_id, t_str, sha, now_ts),
                    )
                else:
                    conn.execute("DELETE FROM reads WHERE conv_id = ? AND path = ?", (conv_id, t_str))
            return {}
        return {"decision": "allow"} if not is_post else {}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv:
        parser = argparse.ArgumentParser(description="Inspect cross-session coordination & live findings ledger.")
        parser.add_argument("--recent", action="store_true", help="List recent file mutations")
        parser.add_argument("--minutes", type=int, default=60)
        parser.add_argument("--post-finding", default=None, metavar="SUMMARY", help="Publish a bounded live finding")
        parser.add_argument("--findings", action="store_true", help="List active non-expired live findings")
        parser.add_argument("--topic", default=None)
        parser.add_argument("--session", default=None)
        parser.add_argument("--ttl", type=float, default=DEFAULT_FINDING_TTL_S)
        parser.add_argument("--db", default=None)
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(argv)
        resolved_db = _resolve_db_path(args.db)
        if args.post_finding is not None:
            default_sess = (
                args.session
                or os.environ.get("AGY_CONVERSATION_ID", "").strip()
                or os.environ.get("CONVERSATION_ID", "").strip()
                or "cli"
            )
            try:
                created = post_finding(
                    resolved_db,
                    summary=args.post_finding,
                    conv_id=default_sess,
                    topic=args.topic or "general",
                    ttl_s=args.ttl,
                )
            except ValueError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 2
            if args.json:
                print(json.dumps(created, indent=2))
            else:
                print(f"FINDING_POSTED\t{created['seq']}\t{created['topic']}\t{int(created['ttl_s'])}s")
            return 0
        if args.findings:
            f_rows = query_findings(resolved_db, topic=args.topic, session=args.session)
            if args.json:
                print(json.dumps(f_rows, indent=2))
            else:
                for r in f_rows:
                    print(f"{r['seq']}\t{r['conv_id'][:8]}\t[{r['topic']}]\t{r['summary']}")
            return 0
        conn = _open_db(resolved_db)
        cutoff = time.time() - (args.minutes * 60)
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT seq, ts, conv_id, tool, path FROM mutations WHERE ts >= ? ORDER BY seq DESC LIMIT 50",
                (cutoff,),
            ).fetchall()
        ]
        conn.close()
        if args.json:
            print(json.dumps(rows, indent=2))
        else:
            for r in rows:
                print(f"{r['seq']}\t{r['conv_id'][:8]}\t{r['tool']}\t{r['path']}")
        return 0

    try:
        raw = sys.stdin.read()
        if not raw.strip():
            print(json.dumps({"decision": "deny", "reason": "COORD_INVALID_JSON: empty stdin payload."}))
            return 0
        payload = json.loads(raw)
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "COORD_INVALID_JSON: malformed stdin JSON."}))
        return 0

    if not isinstance(payload, dict):
        print(json.dumps({"decision": "deny", "reason": "COORD_INVALID_JSON: payload must be a JSON object."}))
        return 0

    try:
        out = handle_hook(payload)
    except Exception as exc:
        event = str(payload.get("hookEventName") or payload.get("event") or "").strip()
        is_post = (event == "PostToolUse") or (
            event != "PreToolUse" and ("toolResponse" in payload or "result" in payload)
        )
        is_pre_inv = event == "PreInvocation" or ("invocationNum" in payload and "toolCall" not in payload)
        if not is_post and not is_pre_inv:
            out = {"decision": "deny", "reason": f"COORD_HOOK_ERROR: {exc}"}
        else:
            out = {}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
