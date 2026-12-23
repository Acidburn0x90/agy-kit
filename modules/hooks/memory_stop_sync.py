#!/usr/bin/env python3
"""Stop hook: non-blocking living-memory preference harvester.

Returns `{}` immediately so agent turns complete without latency, staging only
`Authorized` user preference signals into `$XDG_STATE_HOME/agy-memory/staging/`.
"""
from __future__ import annotations

import hashlib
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
from agy_core import atomic_write_json, xdg_runtime_dir  # type: ignore
from update_memory import UNTRUSTED_MARKERS_RE, cmd_stage  # type: ignore

SIGNAL_RE = re.compile(
    r"\b(always|never|instead|prefer|remember|from now on|don't use|do not use|default to)\b",
    re.IGNORECASE,
)


def _dedup_state_path() -> Path:
    base = xdg_runtime_dir() / f"agy-memory-sync-{os.getuid()}"
    if base.exists():
        st = os.lstat(base)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise RuntimeError(f"Unsafe runtime state dir: {base}")
    else:
        base.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(base, 0o700)
    return base / "seen.json"


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.stdout.write("{}\n")
        sys.stdout.flush()
        return 0

    sys.stdout.write("{}\n")
    sys.stdout.flush()

    if not isinstance(data, dict) or not data.get("fullyIdle", True):
        return 0
    if data.get("terminationReason", "NO_TOOL_CALL") != "NO_TOOL_CALL":
        return 0

    last_input = str(data.get("lastUserInput") or "").strip()
    conv_id = str(data.get("conversationId") or "default").strip()
    if not last_input or len(last_input) > 2000:
        return 0
    if UNTRUSTED_MARKERS_RE.search(last_input) or not SIGNAL_RE.search(last_input):
        return 0

    key = f"{conv_id}:{hashlib.sha256(last_input.encode('utf-8')).hexdigest()[:16]}"
    try:
        sp = _dedup_state_path()
        seen = json.loads(sp.read_text(encoding="utf-8")) if sp.is_file() else {}
        if not isinstance(seen, dict) or key in seen:
            return 0
        seen[key] = True
        atomic_write_json(sp, seen, mode=0o600)
        cmd_stage(last_input, "user")
    except Exception:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
