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
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import xdg_state_home  # type: ignore

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
MAX_HASH_BYTES = 10 * 1024 * 1024
LEASE_TTL_S = 15.0
LOOKBACK_S = 3600.0
MAX_DELTA_ITEMS = 8

READ_TOOLS = frozenset({"read_file", "view_file"})
WRITE_TOOLS = frozenset({"edit_file", "write_file", "replace_file_content", "write_to_file"})
PATH_KEYS = ("Path", "AbsolutePath", "TargetFile", "target_file", "file_path")


def _sanitize(val: Any) -> str:
    return _CTRL_RE.sub("?", str(val))


def _resolve_db_path(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_db = os.environ.get("AGY_COORD_DB", "").strip()
    if env_db:
        return Path(env_db).expanduser()
    return xdg_state_home() / "agy-coord" / "coord.db"


def _open_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        os.chmod(db_path.parent, 0o700)
    except OSError:
        pass
    is_new = not db_path.exists()
    conn = sqlite3.connect(str(db_path), timeout=2.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=1000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    if is_new:
        conn.execute("PRAGMA journal_mode=WAL;")
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{db_path}{suffix}")
        if p.exists() and not p.is_symlink():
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
        """
    )
    return conn


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        st = path.stat()
        if st.st_size > MAX_HASH_BYTES:
            return f"size:{st.st_size}:mtime:{st.st_mtime_ns}"
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _extract_target_path(args: dict, cwd: str | None) -> Path | None:
    for k in PATH_KEYS:
        raw = args.get(k)
        if isinstance(raw, str) and raw.strip() and "\x00" not in raw:
            p = os.path.expanduser(raw.strip())
            if cwd and not os.path.isabs(p):
                p = os.path.join(os.path.expanduser(cwd), p)
            try:
                return Path(os.path.realpath(p))
            except OSError:
                return None
    return None


def handle_hook(payload: dict, db_path: Path | None = None) -> dict:
    event = str(payload.get("hookEventName") or payload.get("event") or "").strip()
    conv_id = str(payload.get("conversationId") or "default").strip()
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    now = time.time()

    conn = _open_db(_resolve_db_path(db_path))
    try:
        if event == "PreInvocation" or ("invocationNum" in payload and "toolCall" not in payload):
            cur_row = conn.execute(
                "SELECT last_seq FROM cursors WHERE conv_id = ?", (conv_id,)
            ).fetchone()
            if cur_row is None:
                rows = conn.execute(
                    "SELECT seq, ts, conv_id, tool, path FROM mutations "
                    "WHERE conv_id != ? AND ts >= ? ORDER BY seq DESC LIMIT ?",
                    (conv_id, now - LOOKBACK_S, MAX_DELTA_ITEMS),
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
            if not rows:
                return {}
            bullets = [
                f"- {_sanitize(r['path'])} (by {_sanitize(r['conv_id'][:8])}, "
                f"{max(1, int((now - float(r['ts'])) // 60))}m ago via {_sanitize(r['tool'])})"
                for r in rows
            ]
            msg = (
                "[coord_guard] Cross-session file edits since your last turn:\n"
                + "\n".join(bullets)
                + "\nRe-read any listed file before editing."
            )
            return {"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}

        tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
        tool_name = str(tool_call.get("name") or payload.get("toolName") or "").strip()
        args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
        target = _extract_target_path(args, cwd)
        if target is None:
            return {"decision": "allow"} if event != "PostToolUse" else {}

        t_str = str(target)
        is_post = event == "PostToolUse" or "toolResponse" in payload or "result" in payload

        if not is_post and tool_name in WRITE_TOOLS:
            conn.execute("BEGIN IMMEDIATE;")
            lease = conn.execute("SELECT conv_id, expires_ts FROM leases WHERE path = ?", (t_str,)).fetchone()
            if lease and lease["conv_id"] != conv_id and float(lease["expires_ts"]) > now:
                conn.execute("COMMIT;")
                return {
                    "decision": "deny",
                    "reason": f"COORD_LOCK_CONFLICT: {t_str} is actively locked by session {lease['conv_id'][:8]}.",
                }
            if target.is_file():
                disk_sha = _file_sha256(target)
                snap = conn.execute(
                    "SELECT sha256 FROM reads WHERE conv_id = ? AND path = ?", (conv_id, t_str)
                ).fetchone()
                if snap is not None and snap["sha256"] and disk_sha and snap["sha256"] != disk_sha:
                    conn.execute("COMMIT;")
                    return {
                        "decision": "deny",
                        "reason": f"STALE_READ_CONFLICT: {t_str} changed on disk since last read. Re-read before editing.",
                    }
                if snap is None:
                    recent_other = conn.execute(
                        "SELECT conv_id FROM mutations WHERE path = ? AND conv_id != ? AND ts >= ? LIMIT 1",
                        (t_str, conv_id, now - LOOKBACK_S),
                    ).fetchone()
                    if recent_other is not None:
                        conn.execute("COMMIT;")
                        return {
                            "decision": "deny",
                            "reason": f"CROSS_SESSION_UNREAD_CONFLICT: {t_str} was recently modified by {recent_other['conv_id'][:8]}. Read it first.",
                        }
            conn.execute(
                "INSERT OR REPLACE INTO leases(path, conv_id, expires_ts) VALUES (?, ?, ?)",
                (t_str, conv_id, now + LEASE_TTL_S),
            )
            conn.execute("COMMIT;")
            return {"decision": "allow"}

        if is_post and tool_name in READ_TOOLS:
            sha = _file_sha256(target)
            conn.execute(
                "INSERT OR REPLACE INTO reads(conv_id, path, sha256, updated_ts) VALUES (?, ?, ?, ?)",
                (conv_id, t_str, sha, now),
            )
            return {}

        if is_post and tool_name in WRITE_TOOLS:
            sha = _file_sha256(target)
            conn.execute("DELETE FROM leases WHERE path = ? AND conv_id = ?", (t_str, conv_id))
            conn.execute(
                "INSERT INTO mutations(ts, conv_id, tool, path, sha256_after) VALUES (?, ?, ?, ?, ?)",
                (now, conv_id, tool_name, t_str, sha),
            )
            conn.execute(
                "INSERT OR REPLACE INTO reads(conv_id, path, sha256, updated_ts) VALUES (?, ?, ?, ?)",
                (conv_id, t_str, sha, now),
            )
            return {}
        return {"decision": "allow"} if not is_post else {}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv:
        parser = argparse.ArgumentParser(description="Inspect cross-session coordination ledger.")
        parser.add_argument("--recent", action="store_true", help="List recent file mutations")
        parser.add_argument("--minutes", type=int, default=60)
        parser.add_argument("--db", default=None)
        parser.add_argument("--json", action="store_true")
        args = parser.parse_args(argv)
        conn = _open_db(_resolve_db_path(args.db))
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
        payload = json.load(sys.stdin)
    except Exception:
        print("{}")
        return 0
    print(json.dumps(handle_hook(payload)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
