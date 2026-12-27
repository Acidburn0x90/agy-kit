#!/usr/bin/env python3
"""Minimal PreInvocation hook injecting local wall-clock time and session deltas."""
from __future__ import annotations

from datetime import datetime
import json
import mmap
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

sys.dont_write_bytecode = True

DEFAULT_DB_PATH = Path.home() / ".local" / "state" / "agy-time" / "sessions.db"
DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"
DEFAULT_PLAN = "ai-ultra"
PRUNE_TTL_S = 30 * 86400.0
MEGA_SESSION_BYTES = 250 * 1024
MEGA_SESSION_STEPS = 120
MEGA_SESSION_HARD_BYTES = 450 * 1024
MEGA_SESSION_HARD_STEPS = 200
BURN_CACHE_TTL_S = 60.0
BURN_CACHE_SCHEMA_VERSION = 1


def _time_disabled() -> bool:
    return os.environ.get("AGY_NO_TIME", "").strip().lower() in ("1", "true", "yes")


def _config_home() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser()
    return Path.home() / ".config"


def _state_home() -> Path:
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser()
    return Path.home() / ".local" / "state"


def _resolve_plan_file() -> Path:
    env_file = os.environ.get("AGY_PLAN_FILE", "").strip()
    if env_file:
        return Path(env_file).expanduser()
    return _config_home() / "agy-kit" / "plan.json"


def _resolve_active_plan(explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    env_plan = os.environ.get("AGY_PLAN", "").strip()
    if env_plan:
        return env_plan
    pfile = _resolve_plan_file()
    try:
        if pfile.is_file():
            doc = json.loads(pfile.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                saved = str(doc.get("plan") or "").strip()
                if saved:
                    return saved
    except (OSError, ValueError):
        return DEFAULT_PLAN
    return DEFAULT_PLAN


def _resolve_db_path(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_db = os.environ.get("AGY_TIME_DB", "").strip()
    if env_db:
        return Path(env_db).expanduser()
    return _state_home() / "agy-time" / "sessions.db"


def _resolve_brain_dir(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_dir = os.environ.get("AGY_BRAIN_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return Path.home() / ".gemini" / "antigravity" / "brain"


_CHECKPOINT_NEEDLE = b'"CHECKPOINT"'
_ASCII_WS = (32, 9, 10, 13)
_KEY_DELIMS = (123, 44, 32, 9, 10, 13)  # '{', ',', space, tab, LF, CR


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


def _last_checkpoint_tail_offset(fh, size_bytes: int) -> int:
    """Return byte offset immediately after the last real JSONL CHECKPOINT record, or 0."""
    if size_bytes <= 0:
        return 0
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
    return 0


def _check_mega_session(conv_id: str, brain_dir: Path) -> str | None:
    """Return compact mega-session nudge (soft >250KB/120st, hard >450KB/200st; fail-open)."""
    if not conv_id or "\x00" in conv_id or "/" in conv_id or "\\" in conv_id or conv_id in (".", ".."):
        return None
    logs_dir = brain_dir / conv_id / ".system_generated" / "logs"
    tpath = None
    size_bytes = 0
    for candidate in (logs_dir / "transcript_full.jsonl", logs_dir / "transcript.jsonl"):
        try:
            st = candidate.stat()
        except OSError:
            continue
        if st.st_size > 0:
            tpath = candidate
            size_bytes = st.st_size
            break
    if tpath is None or size_bytes <= 0:
        return None
    step_count = 0
    try:
        with tpath.open("rb") as fh:
            tail_start = _last_checkpoint_tail_offset(fh, size_bytes)
            tail_bytes = max(0, size_bytes - tail_start)
            if tail_bytes == 0:
                return None
            fh.seek(tail_start)
            for chunk in iter(lambda: fh.read(65536), b""):
                step_count += chunk.count(b"\n")
        if tail_bytes > 0 and step_count == 0:
            step_count = 1
    except (OSError, ValueError):
        return None
    if tail_bytes > MEGA_SESSION_HARD_BYTES or step_count > MEGA_SESSION_HARD_STEPS:
        size_kb = max(1, round(tail_bytes / 1024))
        return f"mega-session! {size_kb}KB/{step_count}st /compact"
    if tail_bytes > MEGA_SESSION_BYTES or step_count > MEGA_SESSION_STEPS:
        size_kb = max(1, round(tail_bytes / 1024))
        return f"mega-session {size_kb}KB/{step_count}st /compact"
    return None


def _resolve_calibration_path(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_cal = os.environ.get("AGY_ROUTER_CALIBRATION", "").strip()
    if env_cal:
        return Path(env_cal).expanduser()
    return _state_home() / "agy-router" / "calibration.json"


def _resolve_burn_cache_path(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_cache = os.environ.get("AGY_BURN_CACHE", "").strip()
    if env_cache:
        return Path(env_cache).expanduser()
    return _state_home() / "agy-router" / "burn_cache.json"


def _calibration_stat_sig(cal_path: Path) -> tuple[int | None, int | None, int | None]:
    try:
        st = cal_path.stat()
        return (int(st.st_mtime_ns), int(st.st_ino), int(st.st_size))
    except OSError:
        return (None, None, None)


def _read_burn_cache(
    cache_path: Path,
    *,
    plan: str,
    cal_path: Path,
    cal_sig: tuple[int | None, int | None, int | None],
    brain_dir: Path,
    now: float,
) -> tuple[str, float, float] | None:
    try:
        raw = cache_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        if data.get("schema_version") != BURN_CACHE_SCHEMA_VERSION:
            return None
        if data.get("plan") != plan:
            return None
        if data.get("calibration_path") != str(cal_path):
            return None
        if data.get("brain_dir") != str(brain_dir):
            return None
        if (
            data.get("calibration_mtime_ns") != cal_sig[0]
            or data.get("calibration_ino") != cal_sig[1]
            or data.get("calibration_size") != cal_sig[2]
        ):
            return None
        cached_at = float(data["cached_at"])
        age = now - cached_at
        if age < 0.0 or age > BURN_CACHE_TTL_S:
            return None
        pressure = str(data.get("pressure") or "green").lower()
        p5 = float(data["pct_5h"])
        p7 = float(data["pct_7d"])
        return (pressure, p5, p7)
    except Exception:
        return None


def _write_burn_cache(
    cache_path: Path,
    *,
    plan: str,
    cal_path: Path,
    cal_sig: tuple[int | None, int | None, int | None],
    brain_dir: Path,
    now: float,
    pressure: str,
    p5: float,
    p7: float,
) -> None:
    payload = {
        "schema_version": BURN_CACHE_SCHEMA_VERSION,
        "plan": plan,
        "calibration_path": str(cal_path),
        "calibration_mtime_ns": cal_sig[0],
        "calibration_ino": cal_sig[1],
        "calibration_size": cal_sig[2],
        "brain_dir": str(brain_dir),
        "cached_at": round(float(now), 3),
        "pressure": pressure,
        "pct_5h": round(float(p5), 2),
        "pct_7d": round(float(p7), 2),
    }
    tmp_path: str | None = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(cache_path.parent, 0o700)
        except OSError:
            pass
        fd, tmp_path = tempfile.mkstemp(prefix=f".{cache_path.name}.", suffix=".tmp", dir=str(cache_path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, cache_path)
        tmp_path = None
    except OSError:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _format_burn_nudge(pressure: str, p5: float, p7: float, plan: str) -> str | None:
    if pressure not in ("amber", "red"):
        return None
    return f"burn {pressure.upper()} 5h:{p5:.0f}% 7d:{p7:.0f}% {plan} agy-route"


def _check_burn_pressure(
    *,
    brain_dir: Path,
    db_path: Path,
    opencode_db: str | Path | None = None,
    calibration_path: str | Path | None = None,
    burn_cache_path: str | Path | None = None,
    plan: str | None = None,
    now: float,
) -> str | None:
    """Return compact burn-pressure nudge only on amber/red (60s cached, fail-open)."""
    try:
        requested_plan = _resolve_active_plan(plan)
        cal_path = _resolve_calibration_path(calibration_path)
        cache_path = _resolve_burn_cache_path(burn_cache_path)
        cal_sig = _calibration_stat_sig(cal_path)

        cached = _read_burn_cache(
            cache_path,
            plan=requested_plan,
            cal_path=cal_path,
            cal_sig=cal_sig,
            brain_dir=brain_dir,
            now=now,
        )
        if cached is not None:
            pressure, p5, p7 = cached
            return _format_burn_nudge(pressure, p5, p7, requested_plan)

        scripts_dir = str(Path(__file__).resolve().parent)
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import route_model  # type: ignore

        resolved_plan = requested_plan
        if resolved_plan not in route_model.PLAN_SPECS:
            resolved_plan = route_model.DEFAULT_PLAN
        burn = route_model.compute_burn_status(
            plan=resolved_plan,
            brain_dir=brain_dir,
            sessions_db=db_path,
            opencode_db=Path(opencode_db).expanduser() if opencode_db else None,
            calibration_path=cal_path,
            now=now,
        )
        pressure = str(burn.get("pressure") or "green").lower()
        p5 = float(burn["window_5h"]["pct"])
        p7 = float(burn["window_7d"]["pct"])
        _write_burn_cache(
            cache_path,
            plan=resolved_plan,
            cal_path=cal_path,
            cal_sig=cal_sig,
            brain_dir=brain_dir,
            now=now,
            pressure=pressure,
            p5=p5,
            p7=p7,
        )
        return _format_burn_nudge(pressure, p5, p7, resolved_plan)
    except Exception:
        return None


def _fmt_age(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 86400:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def _fmt_local(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().strftime("%a %Y-%m-%d %H:%M %Z")


def _harden_db_perms(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{db_path}{suffix}")
        if p.exists() and not p.is_symlink():
            try:
                os.chmod(p, 0o600)
            except OSError:
                pass


def _open_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(db_path.parent, 0o700)
    except OSError:
        pass
    is_new = not db_path.exists()
    conn = sqlite3.connect(str(db_path), timeout=2.0, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=2000;")
    if is_new:
        for attempt in range(5):
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                break
            except sqlite3.OperationalError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    _harden_db_perms(db_path)
    return conn


def process_hook_payload(
    payload: dict,
    *,
    db_path: str | Path | None = None,
    now: float | None = None,
    brain_dir: str | Path | None = None,
    opencode_db: str | Path | None = None,
    calibration_path: str | Path | None = None,
    burn_cache_path: str | Path | None = None,
    plan: str | None = None,
) -> dict:
    if not isinstance(payload, dict):
        return {}
    if _time_disabled():
        return {}
    if str(payload.get("hookEventName") or "").strip() != "PreInvocation":
        return {}
    try:
        if int(payload.get("invocationNum", 0)) != 0:
            return {}
    except (TypeError, ValueError):
        return {}
    conv_id = str(payload.get("conversationId") or "").replace("\x00", "").strip()
    if not conv_id:
        return {}

    ts = time.time() if now is None else float(now)
    resolved_db = _resolve_db_path(db_path)
    resolved_brain = _resolve_brain_dir(brain_dir)
    conn: sqlite3.Connection | None = None
    in_tx = False
    try:
        conn = _open_db(resolved_db)
        conn.execute("BEGIN IMMEDIATE;")
        in_tx = True
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                conv_id TEXT PRIMARY KEY,
                start_ts REAL NOT NULL,
                last_ts REAL NOT NULL,
                turn_count INTEGER NOT NULL
            );
            """
        )
        conn.execute("DELETE FROM sessions WHERE last_ts < ?;", (ts - PRUNE_TTL_S,))
        row = conn.execute(
            "SELECT start_ts, last_ts, turn_count FROM sessions WHERE conv_id = ?;",
            (conv_id,),
        ).fetchone()
        local = _fmt_local(ts)
        if row is None:
            conn.execute(
                "INSERT INTO sessions (conv_id, start_ts, last_ts, turn_count) VALUES (?, ?, ?, 1);",
                (conv_id, ts, ts),
            )
            line = f"[t] {local} | t1"
        else:
            start_ts, last_ts, turn_count = float(row[0]), float(row[1]), int(row[2])
            turn = turn_count + 1
            conn.execute(
                "UPDATE sessions SET last_ts = ?, turn_count = ? WHERE conv_id = ?;",
                (ts, turn, conv_id),
            )
            line = f"[t] {local} | Δ{_fmt_age(ts - last_ts)} s{_fmt_age(ts - start_ts)} t{turn}"
        conn.execute("COMMIT;")
        in_tx = False
        _harden_db_perms(resolved_db)

        nudges: list[str] = []
        mega = _check_mega_session(conv_id, resolved_brain)
        if mega:
            nudges.append(mega)
        burn_nudge = _check_burn_pressure(
            brain_dir=resolved_brain,
            db_path=resolved_db,
            opencode_db=opencode_db,
            calibration_path=calibration_path,
            burn_cache_path=burn_cache_path,
            plan=plan,
            now=ts,
        )
        if burn_nudge:
            nudges.append(burn_nudge)
        if nudges:
            line = f"{line}\n[n] " + " | ".join(nudges)

        return {"injectSteps": [{"systemMessage": {"systemMessage": line}}]}
    except Exception as exc:
        if conn is not None and in_tx:
            try:
                conn.execute("ROLLBACK;")
            except sqlite3.Error:
                pass
        print(f"time_awareness: {exc}", file=sys.stderr)
        return {}
    finally:
        if conn is not None:
            conn.close()


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        out = process_hook_payload(payload)
    except Exception as exc:
        print(f"time_awareness: {exc}", file=sys.stderr)
        out = {}
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
