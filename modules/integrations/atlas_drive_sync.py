#!/usr/bin/env python3
"""Secret-gated, privacy-aware Atlas <-> rclone remote sync (`atlas-drive-sync`).

Scans the local Atlas vault for secret patterns and `private: true` notes before
syncing public notes via `rclone`. Gracefully exits 0 when `rclone.conf` is not
configured on the machine.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import SECRET_PATTERNS, xdg_config_home, xdg_data_home  # type: ignore


def scan_vault_for_secrets_and_private(atlas_dir: Path) -> tuple[list[str], list[str]]:
    secrets: list[str] = []
    private_rels: list[str] = []
    if not atlas_dir.is_dir():
        return secrets, private_rels

    for cur_root, dirs, files in os.walk(atlas_dir, followlinks=False):
        dirs[:] = [d for d in dirs if d not in {".git", ".obsidian", ".graphify", ".stversions"}]
        for fname in sorted(files):
            p = Path(cur_root) / fname
            if p.is_symlink() or not p.is_file():
                continue
            rel = p.relative_to(atlas_dir).as_posix()
            if p.suffix.lower() in {".md", ".toml", ".json", ".yaml", ".yml", ".txt", ".env"}:
                text = p.read_text(encoding="utf-8", errors="replace")
                for pat in SECRET_PATTERNS:
                    if pat.search(text):
                        secrets.append(rel)
                        break
                if p.suffix.lower() == ".md" and "\nprivate: true" in text.lower():
                    private_rels.append(rel)
    return secrets, private_rels


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Secret-gated Atlas rclone sync.")
    parser.add_argument("--atlas-dir", type=Path, default=None)
    parser.add_argument("--remote", default=os.environ.get("AGY_ATLAS_RCLONE_REMOTE", ""))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    atlas_dir = args.atlas_dir or Path(os.environ.get("AGY_ATLAS_DIR", str(xdg_data_home() / "atlas")))
    rclone_conf = Path(
        os.environ.get("AGY_RCLONE_CONFIG", str(xdg_config_home() / "keys" / "rclone.conf"))
    )

    secrets, private_rels = scan_vault_for_secrets_and_private(atlas_dir)
    if secrets:
        msg = {"status": "blocked_secrets", "files": secrets}
        print(json.dumps(msg) if args.json else f"atlas-drive-sync: BLOCKED due to secrets in {secrets}", file=sys.stderr)
        return 1

    if not args.remote or not rclone_conf.is_file() or not shutil.which("rclone"):
        res = {
            "status": "skipped_unconfigured",
            "private_excluded_count": len(private_rels),
            "detail": "rclone remote or keys/rclone.conf not configured; pre-flight secret scan passed.",
        }
        print(json.dumps(res, indent=2) if args.json else f"atlas-drive-sync: {res['detail']}")
        return 0

    cmd = ["rclone", "sync", "--config", str(rclone_conf), str(atlas_dir), args.remote]
    for priv in private_rels:
        cmd.extend(["--exclude", f"/{priv}"])
    if args.dry_run:
        cmd.append("--dry-run")
    proc = subprocess.run(cmd, check=False)
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
