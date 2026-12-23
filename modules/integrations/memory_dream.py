#!/usr/bin/env python3
"""Read-only Auto Dream memory consolidation scanner (`agy-dream`).

Audits GEMINI.md for near-duplicate bullets (Jaccard >= 0.75) and stale relative
time phrases (`yesterday`, `today`, `tomorrow`), writing a review report to
`$XDG_STATE_HOME/agy-memory/dream-staging/latest.json` without mutating GEMINI.md.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import atomic_write_json, xdg_config_home, xdg_state_home  # type: ignore

RELATIVE_DATE_RE = re.compile(
    r"\b(yesterday|today|tomorrow|last week|next week|this morning)\b",
    re.IGNORECASE,
)
TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _jaccard(a: str, b: str) -> float:
    ta = set(TOKEN_RE.findall(a.lower()))
    tb = set(TOKEN_RE.findall(b.lower()))
    return (len(ta & tb) / len(ta | tb)) if (ta and tb) else 0.0


def analyze_memory(memory_file: Path) -> dict[str, object]:
    if not memory_file.is_file():
        return {"ok": False, "error": f"Missing {memory_file}"}
    raw = memory_file.read_text(encoding="utf-8")
    bullets = [ln.strip() for ln in raw.splitlines() if ln.strip().startswith(("* ", "- "))]
    near_dups: list[dict[str, object]] = []
    for i in range(len(bullets)):
        for j in range(i + 1, len(bullets)):
            sim = _jaccard(bullets[i], bullets[j])
            if sim >= 0.75:
                near_dups.append({"a": bullets[i][:90], "b": bullets[j][:90], "similarity": round(sim, 3)})
    rel_dates = sorted({m.group(0).lower() for m in RELATIVE_DATE_RE.finditer(raw)})
    return {
        "ok": True,
        "ts": time.time(),
        "bytes": len(raw.encode("utf-8")),
        "bullet_count": len(bullets),
        "near_duplicates": near_dups,
        "relative_date_terms": rel_dates,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only living-memory consolidation audit.")
    parser.add_argument("--memory-file", type=Path, default=None)
    parser.add_argument("--write-report", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    mem = args.memory_file or (xdg_config_home() / "agy" / "GEMINI.md")
    report = analyze_memory(mem)

    if args.write_report and report.get("ok"):
        out_dir = xdg_state_home() / "agy-memory" / "dream-staging"
        out_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(out_dir, 0o700)
        atomic_write_json(out_dir / "latest.json", report, mode=0o600)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        if not report.get("ok"):
            print(f"agy-dream: {report.get('error')}", file=sys.stderr)
            return 1
        print(
            f"agy-dream: {report['bytes']}B, {report['bullet_count']} bullets, "
            f"{len(report['near_duplicates'])} near-duplicate pair(s)"  # type: ignore[arg-type]
        )
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
