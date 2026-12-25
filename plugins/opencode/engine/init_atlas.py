#!/usr/bin/env python3
"""Safe L0-L3 Atlas starter vault scaffolder (reads modules/atlas-starter)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

sys.dont_write_bytecode = True

DEFAULT_STARTER_DIR = Path(__file__).resolve().parent.parent.parent.parent / "modules" / "atlas-starter"
SKIP_FILES = frozenset({"atlas_lint_fallback.py"})
SKIP_DIRS = frozenset({"__pycache__", ".git"})


def _xdg_data_home() -> Path:
    raw = os.environ.get("XDG_DATA_HOME", "").strip()
    if raw and os.path.isabs(raw):
        return Path(raw)
    home_raw = os.environ.get("HOME", "").strip()
    home = Path(home_raw) if home_raw and os.path.isabs(home_raw) else Path.home()
    return home / ".local" / "share"


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=".atlas-init-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def scaffold_atlas(starter_dir: Path, dest_dir: Path, *, force: bool = False) -> dict[str, object]:
    if not starter_dir.is_dir():
        return {"ok": False, "error": f"Atlas starter directory not found: {starter_dir}"}
    if dest_dir.exists() and not dest_dir.is_dir():
        return {"ok": False, "error": f"Destination exists and is not a directory: {dest_dir}"}
    if dest_dir.exists() and any(dest_dir.iterdir()) and not force:
        return {
            "ok": False,
            "error": f"Destination is non-empty: {dest_dir}. Pass --force to overwrite starter files.",
        }

    starter_real = starter_dir.resolve()
    copied: list[str] = []
    dest_dir.mkdir(parents=True, exist_ok=True)

    for cur_root, dirs, files in os.walk(starter_real, followlinks=False):
        dirs[:] = sorted(
            d for d in dirs if d not in SKIP_DIRS and not Path(cur_root, d).is_symlink()
        )
        cur_path = Path(cur_root)
        rel_dir = cur_path.relative_to(starter_real)
        (dest_dir / rel_dir).mkdir(parents=True, exist_ok=True)
        for fname in sorted(files):
            if fname in SKIP_FILES:
                continue
            src = cur_path / fname
            if src.is_symlink() or not src.is_file():
                continue
            rel = src.relative_to(starter_real)
            target = dest_dir / rel
            if not target.resolve(strict=False).is_relative_to(dest_dir.resolve()):
                continue
            _atomic_write_bytes(target, src.read_bytes())
            copied.append(rel.as_posix())

    return {"ok": True, "destination": str(dest_dir), "filesCopied": len(copied), "files": copied}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scaffold L0-L3 Atlas starter vault.")
    parser.add_argument("dest", nargs="?", default=None, help="Destination directory (default: $XDG_DATA_HOME/atlas)")
    parser.add_argument("--starter-dir", type=Path, default=DEFAULT_STARTER_DIR)
    parser.add_argument("--force", action="store_true", help="Allow overwriting files in non-empty destination")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    dest = Path(args.dest).expanduser() if args.dest else (_xdg_data_home() / "atlas")
    report = scaffold_atlas(args.starter_dir, dest, force=args.force)
    if args.json:
        print(json.dumps(report, indent=2))
    elif report["ok"]:
        print(f"init-atlas: scaffolded {report['filesCopied']} files into {report['destination']}")
    else:
        print(f"init-atlas: ERROR: {report['error']}", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
