#!/usr/bin/env python3
"""Safely audit, deduplicate, stage, or adopt living-memory updates in GEMINI.md."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import (  # type: ignore
    atomic_write_json,
    atomic_write_text,
    xdg_config_home,
    xdg_home,
    xdg_state_home,
)

MAX_BYTES = 24000
SOFT_BYTES = 12000
UNTRUSTED_MARKERS_RE = re.compile(
    r"(<\s*/?\s*(?:system(?:_message)?|tool_output|file|web_content|email|user_request|untrusted)\b[^>]*>|"
    r"\[Unendorsed\]|^[ \t>*+-]*(?:From|Subject|Reply-To):|<!DOCTYPE|<!--|https?://\S+)",
    re.IGNORECASE | re.MULTILINE,
)


def primary_memory_path() -> Path:
    env_p = os.environ.get("AGY_MEMORY_FILE", "").strip()
    if env_p:
        return Path(env_p).expanduser()
    return xdg_config_home() / "agy" / "GEMINI.md"


def mirror_paths() -> tuple[Path, ...]:
    return (
        xdg_home() / ".gemini" / "config" / "GEMINI.md",
        xdg_config_home() / "opencode" / "AGENTS.md",
    )


def staging_dir() -> Path:
    raw = os.environ.get("AGY_MEMORY_STAGING_DIR", "").strip()
    p = Path(raw) if raw else (xdg_state_home() / "agy-memory" / "staging")
    if p.is_symlink():
        raise RuntimeError(f"Staging directory must not be a symlink: {p}")
    p.mkdir(parents=True, mode=0o700, exist_ok=True)
    if p.is_symlink():
        raise RuntimeError(f"Staging directory must not be a symlink: {p}")
    os.chmod(p, 0o700)
    return p


def classify_authority(text: str, source: str = "user") -> str:
    src = (source or "user").strip().lower()
    if src in ("external", "web", "email", "mcp", "repo", "untrusted"):
        return "Unendorsed"
    if UNTRUSTED_MARKERS_RE.search(text or ""):
        return "Unendorsed"
    if src in ("tool", "local_tool", "test", "attested"):
        return "Attested"
    return "Authorized"


def sync_mirrors_if_copies(primary: Path) -> None:
    if not primary.is_file():
        return
    text = primary.read_text(encoding="utf-8")
    for m in mirror_paths():
        if m.is_file() and not m.is_symlink():
            atomic_write_text(m, text)


def cmd_status(*, quiet: bool = False) -> int:
    p = primary_memory_path()
    if not p.is_file():
        if not quiet:
            print(f"agy-memory: missing {p}", file=sys.stderr)
        return 1
    size = len(p.read_bytes())
    staged = len(list(staging_dir().glob("*.json")))
    if quiet:
        if size >= SOFT_BYTES:
            print(f"MEMORY | {p.name} size warning: {size}/{MAX_BYTES}B (staged={staged})")
        return 0 if size < MAX_BYTES else 1
    print(f"GEMINI.md: {size}/{MAX_BYTES}B (soft cap {SOFT_BYTES}B) | staged proposals: {staged}")
    return 0 if size < MAX_BYTES else 1


def cmd_dedup() -> int:
    p = primary_memory_path()
    if not p.is_file():
        return 1
    seen_bullets: set[str] = set()
    out: list[str] = []
    removed = 0
    for line in p.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith(("* ", "- ", "+ ")):
            norm = re.sub(r"\s+", " ", stripped).lower()
            if norm in seen_bullets:
                removed += 1
                continue
            seen_bullets.add(norm)
        out.append(line)
    if removed:
        atomic_write_text(p, "\n".join(out) + "\n")
        sync_mirrors_if_copies(p)
    print(f"Deduplicated {removed} duplicate bullet(s).")
    return 0


def cmd_stage(note: str, source: str) -> int:
    auth = classify_authority(note, source)
    if auth == "Unendorsed":
        print("Rejected Unendorsed signal from memory staging.", file=sys.stderr)
        return 1
    pid = f"{int(time.time())}-{uuid.uuid4().hex[:8]}"
    out = staging_dir() / f"{pid}.json"
    atomic_write_json(
        out,
        {
            "id": pid,
            "authority": auth,
            "note": note.strip(),
            "status": "pending",
            "created_at": time.time(),
        },
        mode=0o600,
    )
    print(json.dumps({"staged": str(out), "authority": auth}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage GEMINI.md living memory directives.")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--quiet-check", action="store_true")
    parser.add_argument("--dedup", action="store_true")
    parser.add_argument("--stage", default=None, help="Stage a verified preference note")
    parser.add_argument("--source", default="user")
    args = parser.parse_args(argv)

    if args.quiet_check:
        return cmd_status(quiet=True)
    if args.dedup:
        return cmd_dedup()
    if args.stage:
        return cmd_stage(args.stage, args.source)
    return cmd_status(quiet=False)


if __name__ == "__main__":
    raise SystemExit(main())
