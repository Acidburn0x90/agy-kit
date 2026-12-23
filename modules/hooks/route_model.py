#!/usr/bin/env python3
"""Local Model Router & Self-Aware Burn-Rate Tracker (agy-route-model).

Computes rolling 5-hour and 7-day burn velocity strictly from local sanctioned
telemetry (Antigravity transcripts, agy-time sessions.db, OpenCode local DB,
token_audit static overhead, and optional user-entered /usage calibration
checkpoints). Classifies task depth (D0|D1|D2) via decision_engine.py on local
:11437 ($0) with a calibrated confidence threshold and deterministic heuristic
fallback, then maps (plan_dial, burn_pressure, depth) -> (model_id, effort,
target, rationale) while strictly enforcing the D2 quality-floor invariant.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from typing import Any

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import agy_core
except ImportError:  # pragma: no cover
    agy_core = None  # type: ignore

DEFAULT_PLAN = "ai-ultra"
DEFAULT_CONFIDENCE_THRESHOLD = 0.55
LOCAL_LOOPBACK_DECISION_URL = "http://127.0.0.1:11437/v1/chat/completions"

def _config_home() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser()
    return Path.home() / ".config"


def _data_home() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser()
    return Path.home() / ".local" / "share"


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


DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"
DEFAULT_SESSIONS_DB = _state_home() / "agy-time" / "sessions.db"
DEFAULT_OPENCODE_DB = _data_home() / "opencode" / "opencode.db"
DEFAULT_STATE_DIR = _state_home() / "agy-router"
DEFAULT_CALIBRATION_PATH = DEFAULT_STATE_DIR / "calibration.json"
DEFAULT_BURN_CACHE_PATH = DEFAULT_STATE_DIR / "burn_cache.json"

WINDOW_SECONDS: dict[str, float] = {
    "5h": 5.0 * 3600.0,
    "7d": 7.0 * 86400.0,
}

AMBER_THRESHOLD_PCT = 60.0
RED_THRESHOLD_PCT = 85.0

DEPTH_LABELS = ("D0", "D1", "D2")

DEPTH_CHOICE_INSTRUCTIONS = (
    "Classify the engineering complexity and risk depth of this user task into D0, D1, or D2. "
    "Choose D0 for trivial lookups, explanations, formatting, status checks, or simple single-file tweaks. "
    "Choose D1 for standard multi-file features, CLI/API additions, refactors, unit tests, or localized bugfixes. "
    "Choose D2 for security/privilege/crypto audits, concurrency/deadlock/lock-free debugging, kernel/driver/SIMD/CUDA "
    "systems work, Proof Ladder verification, or high-blast-radius architecture migrations."
)

DEPTH_CHOICE_CRITERIA: dict[str, str] = {
    "D0": (
        "Trivial lookup, quick explanation, command syntax, status check, typo/formatting fix, "
        "or simple single-file edit with minimal blast radius."
    ),
    "D1": (
        "Multi-file feature, CLI subcommand, API endpoint, code refactor, unit/regression test suite, "
        "or moderate bugfix spanning multiple functions or files."
    ),
    "D2": (
        "Security or privilege-boundary audit, cryptography, concurrency/deadlock/race/lock-free bug, "
        "kernel/driver/SIMD/CUDA/assembly optimization, Proof Ladder verification, or high-blast-radius system architecture."
    ),
}


@dataclass(frozen=True)
class PlanSpec:
    dial: str
    label: str
    allows_neon_carbon_orchestrator: bool
    allows_argon: bool
    is_local_only: bool
    budget_5h_equiv_tokens: float
    budget_7d_equiv_tokens: float
    d2_floor_model: str
    d2_floor_effort: str
    d2_floor_target: str
    access_note: str


PLAN_SPECS: dict[str, PlanSpec] = {
    "free": PlanSpec(
        dial="free",
        label="Free",
        allows_neon_carbon_orchestrator=False,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=3_000_000.0,
        budget_7d_equiv_tokens=15_000_000.0,
        d2_floor_model="gemini-helium",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Neon/Carbon/Orchestrator/Argon unavailable on free; ceiling is Gemini Helium.",
    ),
    "ai-plus": PlanSpec(
        dial="ai-plus",
        label="Google AI Plus",
        allows_neon_carbon_orchestrator=False,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=6_000_000.0,
        budget_7d_equiv_tokens=35_000_000.0,
        d2_floor_model="gemini-helium",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Neon/Carbon/Orchestrator/Argon unavailable on ai-plus; ceiling is Gemini Helium.",
    ),
    "ai-pro-trial": PlanSpec(
        dial="ai-pro-trial",
        label="Google AI Pro Trial",
        allows_neon_carbon_orchestrator=False,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=8_000_000.0,
        budget_7d_equiv_tokens=45_000_000.0,
        d2_floor_model="gemini-helium",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Neon/Carbon/Orchestrator/Argon unavailable on ai-pro-trial; ceiling is Gemini Helium.",
    ),
    "workspace-starter": PlanSpec(
        dial="workspace-starter",
        label="Google Workspace Starter",
        allows_neon_carbon_orchestrator=False,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=8_000_000.0,
        budget_7d_equiv_tokens=45_000_000.0,
        d2_floor_model="gemini-helium",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Neon/Carbon/Orchestrator/Argon unavailable on workspace-starter; ceiling is Gemini Helium.",
    ),
    "ai-pro": PlanSpec(
        dial="ai-pro",
        label="Google AI Pro",
        allows_neon_carbon_orchestrator=True,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=15_000_000.0,
        budget_7d_equiv_tokens=90_000_000.0,
        d2_floor_model="orchestrator-carbon",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Neon/Carbon/Orchestrator available; Argon exclusive to gcp-payg/gemini-enterprise.",
    ),
    "ai-ultra": PlanSpec(
        dial="ai-ultra",
        label="Google AI Ultra",
        allows_neon_carbon_orchestrator=True,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=75_000_000.0,
        budget_7d_equiv_tokens=450_000_000.0,
        d2_floor_model="orchestrator-carbon",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Full Neon/Carbon/Orchestrator access with high Ultra quota; Argon exclusive to gcp-payg/gemini-enterprise.",
    ),
    "team-standard": PlanSpec(
        dial="team-standard",
        label="Gemini Team Standard",
        allows_neon_carbon_orchestrator=True,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=18_000_000.0,
        budget_7d_equiv_tokens=110_000_000.0,
        d2_floor_model="orchestrator-carbon",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Neon/Carbon/Orchestrator available (Pro-equivalent seat quota); Argon exclusive to gcp-payg/gemini-enterprise.",
    ),
    "team-premium": PlanSpec(
        dial="team-premium",
        label="Gemini Team Premium",
        allows_neon_carbon_orchestrator=True,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=90_000_000.0,
        budget_7d_equiv_tokens=550_000_000.0,
        d2_floor_model="orchestrator-carbon",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Neon/Carbon/Orchestrator available (~5x Team Standard quota); Argon exclusive to gcp-payg/gemini-enterprise.",
    ),
    "workspace-payg": PlanSpec(
        dial="workspace-payg",
        label="Google Workspace PAYG",
        allows_neon_carbon_orchestrator=True,
        allows_argon=False,
        is_local_only=False,
        budget_5h_equiv_tokens=120_000_000.0,
        budget_7d_equiv_tokens=750_000_000.0,
        d2_floor_model="orchestrator-carbon",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Usage-based Workspace credits with Neon/Carbon/Orchestrator; Argon exclusive to gcp-payg/gemini-enterprise.",
    ),
    "gcp-payg": PlanSpec(
        dial="gcp-payg",
        label="GCP Pay-As-You-Go",
        allows_neon_carbon_orchestrator=True,
        allows_argon=True,
        is_local_only=False,
        budget_5h_equiv_tokens=150_000_000.0,
        budget_7d_equiv_tokens=1_000_000_000.0,
        d2_floor_model="gemini-4-argon",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Enterprise GCP PAYG: full catalog including exclusive Gemini Argon.",
    ),
    "gemini-enterprise": PlanSpec(
        dial="gemini-enterprise",
        label="Gemini Enterprise",
        allows_neon_carbon_orchestrator=True,
        allows_argon=True,
        is_local_only=False,
        budget_5h_equiv_tokens=200_000_000.0,
        budget_7d_equiv_tokens=1_250_000_000.0,
        d2_floor_model="gemini-4-argon",
        d2_floor_effort="high",
        d2_floor_target="agy",
        access_note="Gemini Enterprise: full catalog including exclusive Gemini Argon.",
    ),
    "local-only": PlanSpec(
        dial="local-only",
        label="Local Only ($0)",
        allows_neon_carbon_orchestrator=False,
        allows_argon=False,
        is_local_only=True,
        budget_5h_equiv_tokens=0.0,
        budget_7d_equiv_tokens=0.0,
        d2_floor_model="local-qwen4/qwen4-35b-a3b",
        d2_floor_effort="high",
        d2_floor_target="local",
        access_note="Zero cloud API/quota spend; routes strictly to local inference models.",
    ),
}

VALID_PLANS = tuple(PLAN_SPECS.keys())


def resolve_default_plan() -> str:
    """Resolve active plan: AGY_PLAN env -> $XDG_CONFIG_HOME/agy-kit/plan.json -> DEFAULT_PLAN."""
    env_plan = os.environ.get("AGY_PLAN", "").strip()
    if env_plan in PLAN_SPECS:
        return env_plan
    pfile = _resolve_plan_file()
    try:
        if pfile.is_file():
            doc = json.loads(pfile.read_text(encoding="utf-8"))
            if isinstance(doc, dict):
                saved = str(doc.get("plan") or "").strip()
                if saved in PLAN_SPECS:
                    return saved
    except (OSError, ValueError):
        return DEFAULT_PLAN
    return DEFAULT_PLAN

LOCAL_FAST_MODEL = "local-mistral5/mistral-5-nano"
LOCAL_DEEP_MODEL = "local-qwen4/qwen4-35b-a3b"


def _atomic_write_json(path: Path, data: dict[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    raw = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if agy_core is not None and hasattr(agy_core, "atomic_write_bytes"):
        agy_core.atomic_write_bytes(path, raw, mode=mode)
        return
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _model_burn_multiplier(model_name: str) -> float:
    low = (model_name or "").lower()
    if not low:
        return 1.0
    if low.startswith("local") or low.startswith("ollama") or "drafter" in low:
        return 0.0
    if "argon" in low or "carbon" in low or "opus" in low:
        return 2.0
    if "neon" in low or "sonnet" in low:
        return 1.25
    if "helium" in low:
        return 0.7
    if "flash-lite" in low or "flash_lite" in low:
        return 0.2
    if "flash" in low or "hydrogen" in low or "haiku" in low:
        return 0.35
    return 1.0


def _weighted_equiv_tokens(input_tokens: int, output_tokens: int, cache_read_tokens: int, model: str) -> float:
    mult = _model_burn_multiplier(model)
    if mult <= 0.0:
        return 0.0
    base = (max(0, input_tokens) * 1.0) + (max(0, output_tokens) * 4.0) + (max(0, cache_read_tokens) * 0.1)
    return base * mult


def _parse_iso_ts(val: Any) -> float | None:
    if not isinstance(val, str) or not val:
        return None
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def scan_transcript_burn(
    *,
    brain_dir: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Scan local Antigravity transcripts for rolling 5h and 7d token velocity."""
    root = brain_dir if brain_dir is not None else Path(
        os.environ.get("AGY_BRAIN_DIR", str(Path.home() / ".gemini" / "antigravity" / "brain"))
    ).expanduser()
    ts_now = time.time() if now is None else float(now)
    cutoff_5h = ts_now - WINDOW_SECONDS["5h"]
    cutoff_7d = ts_now - WINDOW_SECONDS["7d"]

    out: dict[str, Any] = {
        "5h": {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "equiv_tokens": 0.0, "steps": 0, "conversations": 0},
        "7d": {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "equiv_tokens": 0.0, "steps": 0, "conversations": 0},
        "models_5h": {},
        "files_scanned": 0,
    }
    if not root.is_dir():
        return out

    try:
        entries = list(root.iterdir())
    except OSError:
        return out

    for conv_dir in entries:
        tpath = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
        try:
            st = tpath.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff_7d - 3600.0:
            continue
        out["files_scanned"] += 1
        seen_5h = False
        seen_7d = False
        try:
            with tpath.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"input_tokens"' not in line and '"output_tokens"' not in line and '"cache_read_tokens"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    step_ts = _parse_iso_ts(obj.get("created_at"))
                    if step_ts is None:
                        step_ts = st.st_mtime
                    if step_ts < cutoff_7d or step_ts > ts_now + 300.0:
                        continue
                    it = int(obj.get("input_tokens") or 0)
                    ot = int(obj.get("output_tokens") or 0)
                    ct = int(obj.get("cache_read_tokens") or 0)
                    if it <= 0 and ot <= 0 and ct <= 0:
                        continue
                    model = str(obj.get("model") or "")
                    eq = _weighted_equiv_tokens(it, ot, ct, model)

                    w7 = out["7d"]
                    w7["input_tokens"] += it
                    w7["output_tokens"] += ot
                    w7["cache_read_tokens"] += ct
                    w7["equiv_tokens"] += eq
                    w7["steps"] += 1
                    seen_7d = True

                    if step_ts >= cutoff_5h:
                        w5 = out["5h"]
                        w5["input_tokens"] += it
                        w5["output_tokens"] += ot
                        w5["cache_read_tokens"] += ct
                        w5["equiv_tokens"] += eq
                        w5["steps"] += 1
                        seen_5h = True
                        if model:
                            out["models_5h"][model] = out["models_5h"].get(model, 0) + 1
        except OSError:
            continue
        if seen_5h:
            out["5h"]["conversations"] += 1
        if seen_7d:
            out["7d"]["conversations"] += 1

    out["5h"]["equiv_tokens"] = round(out["5h"]["equiv_tokens"], 1)
    out["7d"]["equiv_tokens"] = round(out["7d"]["equiv_tokens"], 1)
    return out


def scan_sessions_db(
    *,
    sessions_db: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Read local agy-time sessions.db turn counts in read-only mode (fail-open)."""
    db = sessions_db if sessions_db is not None else Path(
        os.environ.get("AGY_TIME_DB", str(_state_home() / "agy-time" / "sessions.db"))
    ).expanduser()
    ts_now = time.time() if now is None else float(now)
    res = {"sessions_5h": 0, "turns_5h": 0, "sessions_7d": 0, "turns_7d": 0, "available": False}
    if not db.is_file():
        return res
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.0)
        r5 = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(turn_count), 0) FROM sessions WHERE last_ts >= ?;",
            (ts_now - WINDOW_SECONDS["5h"],),
        ).fetchone()
        r7 = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(turn_count), 0) FROM sessions WHERE last_ts >= ?;",
            (ts_now - WINDOW_SECONDS["7d"],),
        ).fetchone()
        if r5:
            res["sessions_5h"] = int(r5[0] or 0)
            res["turns_5h"] = int(r5[1] or 0)
        if r7:
            res["sessions_7d"] = int(r7[0] or 0)
            res["turns_7d"] = int(r7[1] or 0)
        res["available"] = True
    except sqlite3.Error:
        return res
    finally:
        if conn is not None:
            conn.close()
    return res


def scan_opencode_burn(
    *,
    opencode_db: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Read local OpenCode SQLite assistant message tokens (read-only, fail-open)."""
    db = opencode_db if opencode_db is not None else Path(
        os.environ.get("AGY_OPENCODE_DB", str(_data_home() / "opencode" / "opencode.db"))
    ).expanduser()
    ts_now = time.time() if now is None else float(now)
    cutoff_5h_ms = int((ts_now - WINDOW_SECONDS["5h"]) * 1000)
    cutoff_7d_ms = int((ts_now - WINDOW_SECONDS["7d"]) * 1000)
    res: dict[str, Any] = {
        "available": False,
        "5h": {"cloud_equiv_tokens": 0.0, "local_tokens": 0, "messages": 0},
        "7d": {"cloud_equiv_tokens": 0.0, "local_tokens": 0, "messages": 0},
    }
    if not db.is_file():
        return res
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.0)
        rows = conn.execute(
            "SELECT time_created, data FROM session_message WHERE type = 'assistant' AND time_created >= ?;",
            (cutoff_7d_ms,),
        ).fetchall()
        res["available"] = True
        for t_ms, raw in rows:
            try:
                obj = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(obj, dict):
                continue
            toks = obj.get("tokens")
            if not isinstance(toks, dict):
                continue
            model_info = obj.get("model") if isinstance(obj.get("model"), dict) else {}
            provider = str(model_info.get("providerID") or "").lower()
            model_id = str(model_info.get("id") or "").lower()
            full_model = f"{provider}/{model_id}" if provider else model_id
            it = int(toks.get("input") or 0)
            ot = int(toks.get("output") or 0) + int(toks.get("reasoning") or 0)
            cache = toks.get("cache") if isinstance(toks.get("cache"), dict) else {}
            ct = int(cache.get("read") or 0)
            is_local = provider.startswith("local") or provider == "ollama"
            eq = 0.0 if is_local else _weighted_equiv_tokens(it, ot, ct, full_model)
            loc_total = (it + ot + ct) if is_local else 0

            res["7d"]["messages"] += 1
            res["7d"]["cloud_equiv_tokens"] += eq
            res["7d"]["local_tokens"] += loc_total
            if int(t_ms or 0) >= cutoff_5h_ms:
                res["5h"]["messages"] += 1
                res["5h"]["cloud_equiv_tokens"] += eq
                res["5h"]["local_tokens"] += loc_total
    except sqlite3.Error:
        return res
    finally:
        if conn is not None:
            conn.close()
    res["5h"]["cloud_equiv_tokens"] = round(res["5h"]["cloud_equiv_tokens"], 1)
    res["7d"]["cloud_equiv_tokens"] = round(res["7d"]["cloud_equiv_tokens"], 1)
    return res


def get_static_overhead_tokens() -> int | None:
    """Optionally read static AGY user tokens/turn from token_audit.py (fail-open)."""
    try:
        import token_audit  # type: ignore

        data = token_audit.collect(with_bench=False)
        return int(data.get("agy_user_static_tokens_per_turn", 0))
    except Exception:
        return None


def _resolve_calibration_path(calibration_path: Path | None = None) -> Path:
    if calibration_path is not None:
        return Path(calibration_path).expanduser()
    env = os.environ.get("AGY_ROUTER_CALIBRATION", "").strip()
    if env:
        return Path(env).expanduser()
    return _state_home() / "agy-router" / "calibration.json"


def load_calibrations(calibration_path: Path | None = None) -> dict[str, Any]:
    path = _resolve_calibration_path(calibration_path)
    if not path.is_file():
        return {"checkpoints": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("checkpoints"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"checkpoints": {}}


def save_calibration_checkpoint(
    pct: float,
    window: str,
    *,
    plan: str = DEFAULT_PLAN,
    calibration_path: Path | None = None,
    brain_dir: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    if window not in WINDOW_SECONDS:
        raise ValueError(f"Unsupported window {window!r}; expected one of {tuple(WINDOW_SECONDS)}")
    if not (0.0 <= float(pct) <= 100.0):
        raise ValueError(f"Usage percentage must be between 0 and 100, got {pct!r}")
    if plan not in PLAN_SPECS:
        raise ValueError(f"Unsupported plan {plan!r}")

    ts_now = time.time() if now is None else float(now)
    transcripts = scan_transcript_burn(brain_dir=brain_dir, now=ts_now)
    local_eq = float(transcripts[window]["equiv_tokens"])

    path = _resolve_calibration_path(calibration_path)
    data = load_calibrations(path)
    checkpoint = {
        "window": window,
        "reported_pct": round(float(pct), 2),
        "recorded_at": round(ts_now, 3),
        "recorded_iso": datetime.fromtimestamp(ts_now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "local_equiv_tokens": round(local_eq, 1),
        "plan": plan,
    }
    data["checkpoints"][window] = checkpoint
    _atomic_write_json(path, data, mode=0o600)
    return checkpoint


def _compute_window_pct(
    window: str,
    local_equiv_tokens: float,
    budget_equiv_tokens: float,
    checkpoint: dict[str, Any] | None,
    *,
    plan: str,
    ts_now: float,
) -> tuple[float, str]:
    """Combine local weighted burn with an optional fresh /usage checkpoint."""
    if budget_equiv_tokens <= 0.0:
        return 0.0, "local_only"

    raw_pct = (local_equiv_tokens / budget_equiv_tokens) * 100.0
    if isinstance(checkpoint, dict) and checkpoint.get("plan") == plan:
        rec_at = float(checkpoint.get("recorded_at") or 0.0)
        age = ts_now - rec_at
        if 0.0 <= age < WINDOW_SECONDS[window]:
            rep_pct = float(checkpoint.get("reported_pct") or 0.0)
            cp_eq = float(checkpoint.get("local_equiv_tokens") or 0.0)
            delta_eq = max(0.0, local_equiv_tokens - cp_eq)
            if rep_pct >= 5.0 and cp_eq >= budget_equiv_tokens * 0.02:
                # Calibrated implied budget bounded to [0.2x, 5.0x] of nominal budget
                implied_budget = cp_eq / (rep_pct / 100.0)
                bounded_budget = max(budget_equiv_tokens * 0.2, min(budget_equiv_tokens * 5.0, implied_budget))
                delta_pct = (delta_eq / bounded_budget) * 100.0
            else:
                delta_pct = (delta_eq / budget_equiv_tokens) * 100.0
            est = min(100.0, max(0.0, rep_pct + delta_pct))
            return round(est, 1), "calibrated"

    return round(min(100.0, max(0.0, raw_pct)), 1), "estimated"


def pressure_from_pct(max_pct: float) -> str:
    if max_pct >= RED_THRESHOLD_PCT:
        return "red"
    if max_pct >= AMBER_THRESHOLD_PCT:
        return "amber"
    return "green"


def compute_burn_status(
    *,
    plan: str = DEFAULT_PLAN,
    brain_dir: Path | None = None,
    sessions_db: Path | None = None,
    opencode_db: Path | None = None,
    calibration_path: Path | None = None,
    include_static_overhead: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    if plan not in PLAN_SPECS:
        raise ValueError(f"Unknown plan dial {plan!r}. Valid: {', '.join(VALID_PLANS)}")
    spec = PLAN_SPECS[plan]
    ts_now = time.time() if now is None else float(now)

    transcripts = scan_transcript_burn(brain_dir=brain_dir, now=ts_now)
    sessions = scan_sessions_db(sessions_db=sessions_db, now=ts_now)
    opencode = scan_opencode_burn(opencode_db=opencode_db, now=ts_now)
    cals = load_calibrations(calibration_path).get("checkpoints", {})

    if spec.is_local_only:
        pct_5h, src_5h = 0.0, "local_only"
        pct_7d, src_7d = 0.0, "local_only"
        pressure = "green"
    else:
        pct_5h, src_5h = _compute_window_pct(
            "5h",
            float(transcripts["5h"]["equiv_tokens"]),
            spec.budget_5h_equiv_tokens,
            cals.get("5h"),
            plan=plan,
            ts_now=ts_now,
        )
        pct_7d, src_7d = _compute_window_pct(
            "7d",
            float(transcripts["7d"]["equiv_tokens"]),
            spec.budget_7d_equiv_tokens,
            cals.get("7d"),
            plan=plan,
            ts_now=ts_now,
        )
        pressure = pressure_from_pct(max(pct_5h, pct_7d))

    result: dict[str, Any] = {
        "plan": plan,
        "plan_label": spec.label,
        "pressure": pressure,
        "computed_at": round(ts_now, 3),
        "window_5h": {
            "pct": pct_5h,
            "source": src_5h,
            "equiv_tokens": transcripts["5h"]["equiv_tokens"],
            "budget_equiv_tokens": spec.budget_5h_equiv_tokens,
            "input_tokens": transcripts["5h"]["input_tokens"],
            "output_tokens": transcripts["5h"]["output_tokens"],
            "cache_read_tokens": transcripts["5h"]["cache_read_tokens"],
            "steps": transcripts["5h"]["steps"],
            "conversations": transcripts["5h"]["conversations"],
            "sessions_db_turns": sessions["turns_5h"],
            "opencode_cloud_equiv_tokens": opencode["5h"]["cloud_equiv_tokens"],
            "opencode_local_tokens": opencode["5h"]["local_tokens"],
        },
        "window_7d": {
            "pct": pct_7d,
            "source": src_7d,
            "equiv_tokens": transcripts["7d"]["equiv_tokens"],
            "budget_equiv_tokens": spec.budget_7d_equiv_tokens,
            "input_tokens": transcripts["7d"]["input_tokens"],
            "output_tokens": transcripts["7d"]["output_tokens"],
            "cache_read_tokens": transcripts["7d"]["cache_read_tokens"],
            "steps": transcripts["7d"]["steps"],
            "conversations": transcripts["7d"]["conversations"],
            "sessions_db_turns": sessions["turns_7d"],
            "opencode_cloud_equiv_tokens": opencode["7d"]["cloud_equiv_tokens"],
            "opencode_local_tokens": opencode["7d"]["local_tokens"],
        },
        "models_5h": transcripts["models_5h"],
        "calibrations": cals,
        "telemetry_sources": {
            "transcripts_scanned": transcripts["files_scanned"],
            "sessions_db": sessions["available"],
            "opencode_db": opencode["available"],
        },
    }
    if include_static_overhead:
        result["static_overhead_tokens_per_turn"] = get_static_overhead_tokens()
    return result


# --- Deterministic Heuristic Depth Classifier ---

_D2_STRONG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("security_audit", re.compile(r"\b(security\s+audit|threat\s+model|red[- ]?team|pen[- ]?test|vulnerabilit(?:y|ies)|cve|exploit|privilege\s+escalation|sandbox\s+escape|attack\s+surface|hardening|harden|cross[- ]?tenant|data\s+leak|exfiltrat(?:e|ion)|container\s+breakout)\b", re.I)),
    ("auth_crypto", re.compile(r"\b(polkit|sudoers|nopasswd|nftables|iptables|seccomp|apparmor|selinux|bwrap|cryptograph(?:y|ic)|hmac|ed25519|aes[- ]?gcm|tls\s+handshake|jwt\s+verification|rbac|oauth2?\s+flow|sql\s+injection|ssrf|xss|rce|csrf|zero[- ]?trust|signing\s+keys?)\b", re.I)),
    ("memory_safety", re.compile(r"\b(heap\s+corruption|buffer\s+overflow|use[- ]?after[- ]?free|out[- ]?of[- ]?bounds|memory\s+corruption|libfuzzer|afl\+\+|fuzz(?:ing|\s+harness)|asan|tsan|ubsan|msan)\b", re.I)),
    ("concurrency", re.compile(r"\b(deadlock|race\s+condition|data\s+race|lock[- ]?free|wait[- ]?free|memory\s+order(?:ing)?|compare[- ]and[- ]swap|cas\s+loop|ring\s+buffer|futex|spinlock|livelock|reentrancy|toctou|atomic\s+cas|aba\s+problem|corrupt\s+shared\s+state|non[- ]?blocking)\b", re.I)),
    ("systems_lowlevel", re.compile(r"\b(kernel\s+(?:module|driver|panic|patch)|ebpf|bpftrace|avx[- ]?512|avx2|simd|cuda\s+kernel|ptx|warp\s+divergence|roofline|assembly|x86_64|arm64|dma|mmio|bootloader|firmware|syscall|ioctl|page\s+table|allocator|ghidra|frida|reverse[- ]?engineer|bare[- ]?metal|pio\s+assembly)\b", re.I)),
    ("proof_architecture", re.compile(r"\b(proof\s+ladder|formal\s+verification|property[- ]based|differential\s+test(?:ing)?|consensus|raft|paxos|distributed\s+transaction|wal\s+recovery|crash[- ]?(?:consistency|safe)|zero[- ]?downtime\s+migration|high[- ]blast[- ]radius|architect(?:ure|ural)\s+(?:overhaul|redesign|migration|review)|idempotent\s+ledger|double[- ]?charges?|per[- ]?region\s+shards?|read[- ]?after[- ]?write)\b", re.I)),
)

_D1_STRONG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("multi_file_work", re.compile(r"\b(multi[- ]?file|across\s+(?:two|three|four|\d+|multiple)?\s*(?:files|modules|services|packages)|end[- ]?to[- ]?end|cross[- ]?module)\b", re.I)),
    ("feature_impl", re.compile(r"\b(implement|build\s+(?:a|an|the)|add\s+(?:a|an|the)?\s*(?:subcommand|endpoint|flag|command|feature|middleware|handler|parser|exporter|cache|retry|pagination|webhook|export\s+options|show/hide|dry[- ]?run)|create\s+(?:a|an)\s+(?:cli|service|module|wrapper|script|test\s+suite|github\s+actions)|write\s+(?:a\s+)?(?:small\s+)?(?:python|rust|bash|go|ts)\s+script|wire\s+up)\b", re.I)),
    ("refactor_bugfix", re.compile(r"\b(refactor|extract\s+(?:into|shared)|migrate\s+(?:the\s+\w+\s+)?(?:loader\s+)?from|regression\s+test|unit\s+tests?|integration\s+tests?|fix\s+(?:the\s+)?(?:bug|failing|crash|flaky|parsing|edge\s+case|memory\s+leak)|debug\s+(?:why|the\s+failing)|reproduce\s+and\s+fix)\b", re.I)),
    ("pipeline_ui", re.compile(r"\b(rest\s+api|graphql|sqlite\s+schema|database\s+migration|dashboard|state\s+machine|rate\s+limiter|backoff|circuit\s+breaker|batch\s+processor|systemd\s+(?:user\s+)?timer|healthcheck\s+endpoint)\b", re.I)),
)

_D0_STRONG_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("trivial_edit", re.compile(r"\b(typo|spelling\s+mistakes?|rename\s+(?:variable|function|file)|format\s+(?:this|the)|sort\s+(?:the\s+)?(?:python\s+)?imports|add\s+(?:a\s+)?(?:brief\s+)?(?:docstring|comment)|update\s+(?:the\s+)?comment|bump\s+(?:the\s+)?(?:package\s+)?version|change\s+(?:the\s+)?(?:default\s+)?(?:dev\s+server\s+)?(?:port|color|label|default)|remove\s+unused|delete\s+unused)\b", re.I)),
    ("lookup_explain", re.compile(r"^\s*(what\s+(?:is|does|are|\w+\s+kernel)|how\s+do\s+i|explain\b|define\b|show\s+me|list\s+(?:all|the)|check\s+(?:the\s+)?(?:status|version|disk|logs|git\s+status)|summarize\b|convert\b|give\s+me\s+a\s+(?:command|one[- ]?liner|bash\s+one[- ]?liner))\b", re.I)),
    ("single_file_hint", re.compile(r"\b(one[- ]?liner|quick\s+(?:check|lookup|question|tweak|fix)|single[- ]?file|read[- ]?only|just\s+(?:print|show|rename|bump|format))\b", re.I)),
)

_ACTION_BUILD_RE = re.compile(
    r"\b(audit|harden|fix|debug|design|architect|implement|build|write|optimize|benchmark|verify|migrate|patch|rewrite|refactor|prove|eliminate|secure|fuzz|decompile)\b",
    re.I,
)


def classify_depth_heuristic(task: str) -> dict[str, Any]:
    """Deterministic, zero-latency keyword + structural depth classifier."""
    text = (task or "").strip()
    if not text:
        return {"depth": "D0", "confidence": 0.90, "signals": ["empty_task"]}

    d2_hits = [name for name, pat in _D2_STRONG_PATTERNS if pat.search(text)]
    d1_hits = [name for name, pat in _D1_STRONG_PATTERNS if pat.search(text)]
    d0_hits = [name for name, pat in _D0_STRONG_PATTERNS if pat.search(text)]

    is_pure_lookup = bool(re.match(r"^\s*(what\s+(?:is|does|are|\w+\s+\w+)|how\s+do\s+i|explain\b|define\b|summarize\b|show\s+me\b|list\s+(?:all|the)\b)", text, re.I))
    has_action = bool(_ACTION_BUILD_RE.search(text))
    is_comment_or_typo_only = bool(re.search(r"\b(comment|docstring|typo|spelling\s+mistakes?)\b", text, re.I)) and not d1_hits

    # Pure conceptual explanation / read-only lookup or comment/typo-only edit stays D0
    if (is_pure_lookup and not has_action and len(text) < 180) or (is_comment_or_typo_only and len(text) < 160):
        return {
            "depth": "D0",
            "confidence": 0.86,
            "signals": ["pure_lookup_or_comment_only"] + d0_hits,
        }

    # Explicit D2 signals win unless strictly pure lookup
    if d2_hits:
        conf = min(0.95, 0.78 + 0.08 * len(d2_hits))
        return {"depth": "D2", "confidence": round(conf, 4), "signals": d2_hits}

    # D1 engineering scope
    if d1_hits and not ("trivial_edit" in d0_hits and len(d1_hits) == 1 and "single_file_hint" in d0_hits):
        conf = min(0.92, 0.72 + 0.08 * len(d1_hits))
        return {"depth": "D1", "confidence": round(conf, 4), "signals": d1_hits}

    if d0_hits:
        conf = min(0.92, 0.75 + 0.07 * len(d0_hits))
        return {"depth": "D0", "confidence": round(conf, 4), "signals": d0_hits}

    # Fallback by length / multi-clause complexity
    words = len(text.split())
    if words <= 14:
        return {"depth": "D0", "confidence": 0.62, "signals": ["short_prompt"]}
    return {"depth": "D1", "confidence": 0.60, "signals": ["default_engineering_scope"]}


def classify_depth_llm(
    task: str,
    *,
    timeout_s: int = 15,
    local_url: str | None = None,
) -> dict[str, Any]:
    """Classify task depth via decision_engine.py on local :11437 ($0), fail-open."""
    try:
        import decision_engine  # type: ignore
    except Exception as exc:
        return {"status": "unavailable", "error": str(exc), "latency_ms": 0.0}

    if not (
        hasattr(decision_engine, "evaluate_decisions")
        and hasattr(decision_engine, "LOCAL_DECISION_URLS")
    ):
        return {
            "status": "unavailable",
            "error": "decision_engine lacks evaluate_decisions; using heuristic fallback",
            "latency_ms": 0.0,
        }

    questions = {
        "depth": {
            "type": "choice",
            "instructions": DEPTH_CHOICE_INSTRUCTIONS,
            "criteria": DEPTH_CHOICE_CRITERIA,
        }
    }
    prev_backend = os.environ.get("DECISION_BACKEND")
    prev_url = os.environ.get("AGY_LOCAL_DECISION_URL")
    prev_urls_tuple = decision_engine.LOCAL_DECISION_URLS
    target_url = local_url or prev_url or LOCAL_LOOPBACK_DECISION_URL

    t0 = time.perf_counter()
    try:
        os.environ["DECISION_BACKEND"] = "local-only"
        decision_engine.LOCAL_DECISION_URLS = (target_url,)
        res = decision_engine.evaluate_decisions(task, questions, timeout_s=timeout_s)
    finally:
        decision_engine.LOCAL_DECISION_URLS = prev_urls_tuple
        if prev_backend is None:
            os.environ.pop("DECISION_BACKEND", None)
        else:
            os.environ["DECISION_BACKEND"] = prev_backend
        if prev_url is None:
            os.environ.pop("AGY_LOCAL_DECISION_URL", None)
        else:
            os.environ["AGY_LOCAL_DECISION_URL"] = prev_url
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if res.get("status") != "ok":
        return {
            "status": res.get("status", "unavailable"),
            "error": res.get("error", "local decision engine unavailable"),
            "latency_ms": elapsed_ms,
        }
    ans = (res.get("results") or {}).get("depth") or {}
    choice = str(ans.get("choice") or "").upper()
    if choice not in DEPTH_LABELS:
        return {
            "status": "invalid_choice",
            "error": f"Unexpected choice {choice!r}",
            "latency_ms": elapsed_ms,
        }
    return {
        "status": "ok",
        "depth": choice,
        "confidence": float(ans.get("confidence", ans.get("probability", 0.0)) or 0.0),
        "probabilities": ans.get("probabilities") or {},
        "model": res.get("model", "local"),
        "latency_ms": elapsed_ms,
    }


def classify_depth(
    task: str,
    *,
    use_llm: bool = True,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    timeout_s: int = 15,
    local_url: str | None = None,
) -> dict[str, Any]:
    """Classify task depth with local :11437 LLM + calibrated heuristic fallback."""
    heur = classify_depth_heuristic(task)
    if not use_llm:
        return {
            "depth": heur["depth"],
            "confidence": heur["confidence"],
            "source": "heuristic",
            "fallback_reason": "llm_disabled",
            "heuristic": heur,
            "llm": None,
            "latency_ms": 0.0,
        }

    llm = classify_depth_llm(task, timeout_s=timeout_s, local_url=local_url)
    if llm.get("status") == "ok" and float(llm.get("confidence", 0.0)) >= confidence_threshold:
        return {
            "depth": llm["depth"],
            "confidence": llm["confidence"],
            "probabilities": llm.get("probabilities", {}),
            "source": "local_llm",
            "fallback_reason": None,
            "model": llm.get("model"),
            "heuristic": heur,
            "llm": llm,
            "latency_ms": llm["latency_ms"],
        }

    reason = "below_threshold" if llm.get("status") == "ok" else str(llm.get("status") or "unavailable")
    return {
        "depth": heur["depth"],
        "confidence": heur["confidence"],
        "source": "heuristic_fallback",
        "fallback_reason": reason,
        "heuristic": heur,
        "llm": llm,
        "latency_ms": llm.get("latency_ms", 0.0),
    }


def select_route(plan: str, burn_pressure: str, depth: str) -> dict[str, Any]:
    """Pure policy matrix: (plan_dial, burn_pressure, depth) -> routing decision.

    Enforces:
      1. Google Antigravity plan access constraints (Neon/Carbon/Orchestrator
         unavailable on free/ai-plus/ai-pro-trial/workspace-starter; Argon
         exclusive to gcp-payg/gemini-enterprise).
      2. D2 Quality-Floor Invariant: NEVER silently downgrade D2 below the
         plan's D2 quality floor; on red burn pressure, retain the D2 floor
         model and emit an explicit warning.
      3. Never recommends Hydrogen models.
    """
    if plan not in PLAN_SPECS:
        raise ValueError(f"Unknown plan dial {plan!r}. Valid: {', '.join(VALID_PLANS)}")
    if burn_pressure not in ("green", "amber", "red"):
        raise ValueError(f"Unknown burn_pressure {burn_pressure!r}")
    if depth not in DEPTH_LABELS:
        raise ValueError(f"Unknown depth {depth!r}")

    spec = PLAN_SPECS[plan]
    warnings: list[str] = []

    # Local-only plan: zero cloud burn, strictly local target
    if spec.is_local_only:
        if depth == "D0":
            return {
                "model_id": LOCAL_FAST_MODEL,
                "effort": "low",
                "target": "local",
                "quality_floor_preserved": True,
                "warnings": warnings,
                "rationale": f"local-only plan + D0: route to fast $0 local model ({LOCAL_FAST_MODEL}).",
            }
        if depth == "D1":
            return {
                "model_id": LOCAL_DEEP_MODEL,
                "effort": "medium",
                "target": "local",
                "quality_floor_preserved": True,
                "warnings": warnings,
                "rationale": f"local-only plan + D1: route to $0 local coding model ({LOCAL_DEEP_MODEL}).",
            }
        return {
            "model_id": spec.d2_floor_model,
            "effort": spec.d2_floor_effort,
            "target": spec.d2_floor_target,
            "quality_floor_preserved": True,
            "warnings": warnings,
            "rationale": f"local-only plan + D2: maintain local D2 quality floor ({spec.d2_floor_model}, high).",
        }

    # D2: Quality-floor invariant (NEVER silently downgrade on red!)
    if depth == "D2":
        if not spec.allows_neon_carbon_orchestrator:
            warnings.append(
                f"Plan '{plan}' does not include Neon/Carbon/Orchestrator; holding highest eligible floor ({spec.d2_floor_model})."
            )
        if burn_pressure == "red":
            warnings.append(
                f"BURN PRESSURE RED on plan '{plan}': D2 quality-floor invariant enforced — keeping {spec.d2_floor_model} ({spec.d2_floor_effort}) without silent downgrade; consider /compact or deferring non-urgent D2 work."
            )
        elif burn_pressure == "amber":
            warnings.append(
                f"Burn pressure AMBER on plan '{plan}': D2 floor preserved ({spec.d2_floor_model}); keep scope tight."
            )
        rationale = (
            f"{spec.label} + {burn_pressure} burn + D2: enforcing D2 quality floor "
            f"{spec.d2_floor_model} (effort={spec.d2_floor_effort}, target={spec.d2_floor_target}). {spec.access_note}"
        )
        return {
            "model_id": spec.d2_floor_model,
            "effort": spec.d2_floor_effort,
            "target": spec.d2_floor_target,
            "quality_floor_preserved": True,
            "warnings": warnings,
            "rationale": rationale,
        }

    # D0: Trivial / lookup / single-file edit
    if depth == "D0":
        if burn_pressure == "red":
            warnings.append(f"Burn pressure RED on plan '{plan}': offloading D0 task to $0 local model to preserve cloud quota.")
            return {
                "model_id": LOCAL_FAST_MODEL,
                "effort": "low",
                "target": "local",
                "quality_floor_preserved": True,
                "warnings": warnings,
                "rationale": f"{spec.label} + red burn + D0: offload trivial task to $0 local {LOCAL_FAST_MODEL}.",
            }
        if burn_pressure == "amber":
            if not spec.allows_neon_carbon_orchestrator:
                return {
                    "model_id": LOCAL_FAST_MODEL,
                    "effort": "low",
                    "target": "local",
                    "quality_floor_preserved": True,
                    "warnings": warnings,
                    "rationale": f"{spec.label} + amber burn + D0: conserve tighter tier quota via $0 local {LOCAL_FAST_MODEL}.",
                }
            return {
                "model_id": "gemini-3.5-flash-lite",
                "effort": "low",
                "target": "agy",
                "quality_floor_preserved": True,
                "warnings": warnings,
                "rationale": f"{spec.label} + amber burn + D0: use minimal-cost gemini-3.5-flash-lite (low).",
            }
        # green D0
        if spec.allows_neon_carbon_orchestrator:
            return {
                "model_id": "gemini-3.5-flash-lite",
                "effort": "low",
                "target": "agy",
                "quality_floor_preserved": True,
                "warnings": warnings,
                "rationale": f"{spec.label} + green burn + D0: fast low-overhead gemini-3.5-flash-lite (low).",
            }
        return {
            "model_id": "gemini-3.5-flash-lite",
            "effort": "low",
            "target": "agy",
            "quality_floor_preserved": True,
            "warnings": warnings,
            "rationale": f"{spec.label} + green burn + D0: fast baseline gemini-3.5-flash-lite (low). {spec.access_note}",
        }

    # D1: Multi-file feature / refactor / bugfix
    if spec.allows_neon_carbon_orchestrator:
        if burn_pressure == "green":
            return {
                "model_id": "orchestrator-neon",
                "effort": "high",
                "target": "agy",
                "quality_floor_preserved": True,
                "warnings": warnings,
                "rationale": f"{spec.label} + green burn + D1: Orchestrator (Neon planner + Helium executor) for balanced multi-file velocity.",
            }
        if burn_pressure == "amber":
            return {
                "model_id": "gemini-helium",
                "effort": "medium",
                "target": "agy",
                "quality_floor_preserved": True,
                "warnings": warnings,
                "rationale": f"{spec.label} + amber burn + D1: step down from Orchestrator (Neon) to gemini-helium (medium) to stretch quota.",
            }
        # red D1 on paid frontier plans
        warnings.append(f"Burn pressure RED on plan '{plan}': conserving frontier quota on D1 via gemini-helium (low).")
        return {
            "model_id": "gemini-helium",
            "effort": "low",
            "target": "agy",
            "quality_floor_preserved": True,
            "warnings": warnings,
            "rationale": f"{spec.label} + red burn + D1: conserve cloud quota with gemini-helium (low); escalate to D2 only if safety/architecture demands.",
        }

    # Restricted plans (free, ai-plus, ai-pro-trial, workspace-starter) for D1
    if burn_pressure == "green":
        return {
            "model_id": "gemini-helium",
            "effort": "high",
            "target": "agy",
            "quality_floor_preserved": True,
            "warnings": warnings,
            "rationale": f"{spec.label} + green burn + D1: gemini-helium (high). {spec.access_note}",
        }
    if burn_pressure == "amber":
        return {
            "model_id": "gemini-helium",
            "effort": "medium",
            "target": "agy",
            "quality_floor_preserved": True,
            "warnings": warnings,
            "rationale": f"{spec.label} + amber burn + D1: gemini-helium (medium) to preserve limited plan quota.",
        }
    warnings.append(f"Burn pressure RED on restricted plan '{plan}': offloading D1 to OpenCode local {LOCAL_DEEP_MODEL}.")
    return {
        "model_id": LOCAL_DEEP_MODEL,
        "effort": "medium",
        "target": "opencode",
        "quality_floor_preserved": True,
        "warnings": warnings,
        "rationale": f"{spec.label} + red burn + D1: offload routine multi-file work to OpenCode local ({LOCAL_DEEP_MODEL}).",
    }


def route_task(
    task: str,
    *,
    plan: str = DEFAULT_PLAN,
    use_llm: bool = True,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    burn_override: str | None = None,
    brain_dir: Path | None = None,
    sessions_db: Path | None = None,
    opencode_db: Path | None = None,
    calibration_path: Path | None = None,
    local_url: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    burn = compute_burn_status(
        plan=plan,
        brain_dir=brain_dir,
        sessions_db=sessions_db,
        opencode_db=opencode_db,
        calibration_path=calibration_path,
        now=now,
    )
    pressure = burn_override if burn_override in ("green", "amber", "red") else burn["pressure"]
    if burn_override in ("green", "amber", "red"):
        burn["pressure_override"] = burn_override

    classification = classify_depth(
        task,
        use_llm=use_llm,
        confidence_threshold=confidence_threshold,
        local_url=local_url,
    )
    decision = select_route(plan, pressure, classification["depth"])

    return {
        "plan": plan,
        "burn_pressure": pressure,
        "depth": classification["depth"],
        "model_id": decision["model_id"],
        "effort": decision["effort"],
        "target": decision["target"],
        "rationale": decision["rationale"],
        "warnings": decision["warnings"],
        "quality_floor_preserved": decision["quality_floor_preserved"],
        "classification": classification,
        "burn": {
            "pressure": pressure,
            "pct_5h": burn["window_5h"]["pct"],
            "pct_7d": burn["window_7d"]["pct"],
            "source_5h": burn["window_5h"]["source"],
            "source_7d": burn["window_7d"]["source"],
            "equiv_tokens_5h": burn["window_5h"]["equiv_tokens"],
            "equiv_tokens_7d": burn["window_7d"]["equiv_tokens"],
        },
    }


def _format_burn_text(burn: dict[str, Any]) -> str:
    w5 = burn["window_5h"]
    w7 = burn["window_7d"]
    lines = [
        f"Plan:     {burn['plan']} ({burn['plan_label']})",
        f"Pressure: {burn['pressure'].upper()}",
        f"5h burn:  {w5['pct']:5.1f}% ({w5['source']}) | {w5['equiv_tokens']:,.0f} / {w5['budget_equiv_tokens']:,.0f} equiv tok | "
        f"{w5['steps']} steps across {w5['conversations']} convs (in={w5['input_tokens']:,}, out={w5['output_tokens']:,}, cache={w5['cache_read_tokens']:,})",
        f"7d burn:  {w7['pct']:5.1f}% ({w7['source']}) | {w7['equiv_tokens']:,.0f} / {w7['budget_equiv_tokens']:,.0f} equiv tok | "
        f"{w7['steps']} steps across {w7['conversations']} convs (in={w7['input_tokens']:,}, out={w7['output_tokens']:,}, cache={w7['cache_read_tokens']:,})",
        f"OpenCode: 5h cloud={w5['opencode_cloud_equiv_tokens']:,.0f} equiv tok, local={w5['opencode_local_tokens']:,} tok | "
        f"7d cloud={w7['opencode_cloud_equiv_tokens']:,.0f} equiv tok, local={w7['opencode_local_tokens']:,} tok",
    ]
    if "static_overhead_tokens_per_turn" in burn and burn["static_overhead_tokens_per_turn"] is not None:
        lines.append(f"Static:   ~{burn['static_overhead_tokens_per_turn']:,} tok/turn (agy-token-audit)")
    return "\n".join(lines)


def _format_route_text(res: dict[str, Any]) -> str:
    cls = res["classification"]
    b = res["burn"]
    lines = [
        f"Route:     {res['target']} -> {res['model_id']} (effort={res['effort']})",
        f"Depth:     {res['depth']} (conf={cls['confidence']:.2f}, source={cls['source']}, latency={cls['latency_ms']:.1f}ms)",
        f"Burn:      {res['burn_pressure'].upper()} (plan={res['plan']}, 5h={b['pct_5h']:.1f}% [{b['source_5h']}], 7d={b['pct_7d']:.1f}% [{b['source_7d']}])",
        f"Rationale: {res['rationale']}",
    ]
    for w in res.get("warnings") or []:
        lines.append(f"WARNING:   {w}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agy-route-model",
        description="Local Model Router & Self-Aware Burn-Rate Tracker (zero API scraping).",
    )
    p.add_argument("task", nargs="*", help="Task prompt text (or pass via stdin)")
    default_plan = resolve_default_plan()
    p.add_argument(
        "--plan",
        choices=VALID_PLANS,
        default=default_plan,
        help=f"Google Antigravity plan dial (default: {default_plan})",
    )
    p.add_argument("--json", action="store_true", help="Emit JSON output to stdout")
    p.add_argument("--burn-status", action="store_true", help="Report local rolling 5h/7d burn velocity and exit")
    p.add_argument(
        "--calibrate-usage",
        type=float,
        default=None,
        metavar="PCT",
        help="Record a manual /usage calibration checkpoint percentage (0-100)",
    )
    p.add_argument(
        "--window",
        choices=("5h", "7d"),
        default="5h",
        help="Rolling window for --calibrate-usage (default: 5h)",
    )
    p.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_CONFIDENCE_THRESHOLD,
        help=f"Minimum local LLM confidence before heuristic fallback (default: {DEFAULT_CONFIDENCE_THRESHOLD})",
    )
    p.add_argument("--no-llm", action="store_true", help="Skip local :11437 LLM and use deterministic heuristic")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.calibrate_usage is not None:
        try:
            cp = save_calibration_checkpoint(args.calibrate_usage, args.window, plan=args.plan)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps({"status": "ok", "checkpoint": cp}, indent=2))
        else:
            print(
                f"Saved calibration checkpoint: window={cp['window']} reported={cp['reported_pct']}% "
                f"plan={cp['plan']} local_equiv={cp['local_equiv_tokens']:,.0f}"
            )
        return 0

    if args.burn_status:
        burn = compute_burn_status(plan=args.plan, include_static_overhead=True)
        if args.json:
            print(json.dumps(burn, indent=2))
        else:
            print(_format_burn_text(burn))
        return 0

    task_text = " ".join(args.task).strip()
    if not task_text and not sys.stdin.isatty():
        task_text = sys.stdin.read().strip()
    if not task_text:
        parser.error("Provide task text as positional arguments, via stdin, or pass --burn-status / --calibrate-usage.")

    res = route_task(
        task_text,
        plan=args.plan,
        use_llm=not args.no_llm,
        confidence_threshold=args.threshold,
    )
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(_format_route_text(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
