#!/usr/bin/env python3
"""Pure-stdlib Atlas progressive-disclosure vault linter (fallback when atlas-rs is not built).

Validates:
- All 14 required frontmatter keys on L0-L3 markdown notes
- Progressive router token budgets (L0 <= 80L / 6144B; L1 & L2 <= 100L / 6144B)
- Broken or traversal wikilinks (`[[target]]`)
- Unresolved Syncthing conflict files (`*sync-conflict-*`)
- Secret patterns across vault markdown notes
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))
from agy_core import (  # type: ignore
    ATLAS_REQUIRED_FRONTMATTER,
    SECRET_PATTERNS,
    WIKILINK_RE,
    xdg_data_home,
)

SKIP_DIRS = frozenset({".obsidian", ".graphify", ".git", "90-raw-archive", "00-inbox", "_templates"})
SECRET_SKIP_DIRS = frozenset({".obsidian", ".graphify", ".git", "90-raw-archive"})


def parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, raw
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, raw
    meta: dict[str, str] = {}
    for ln in lines[1:end_idx]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            meta[k.strip()] = v.strip().strip('"').strip("'")
    body = "\n".join(lines[end_idx + 1 :])
    return meta, body


def _collect_md(root: Path, skip: frozenset[str]) -> list[Path]:
    out: list[Path] = []
    for cur_root, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in skip and not Path(cur_root, d).is_symlink())
        for fname in sorted(files):
            p = Path(cur_root) / fname
            if fname.endswith(".md") and not p.is_symlink():
                out.append(p)
    return out


def _resolve_wikilink(root: Path, target: str) -> bool:
    clean = target.strip().rstrip("/")
    if not clean:
        return True
    tp = Path(clean)
    if tp.is_absolute() or ".." in tp.parts:
        return False
    canon_root = root.resolve()
    for cand in (root / f"{clean}.md", root / clean, root / clean / "_index.md"):
        try:
            if cand.exists() and cand.resolve().is_relative_to(canon_root):
                return True
        except OSError:
            continue
    return False


def lint_vault(root: Path) -> dict[str, object]:
    if not root.is_dir():
        return {"checked": 0, "errors": [f"Vault root not found: {root}"], "warnings": []}

    errors: list[str] = []
    warnings: list[str] = []

    for p in _collect_md(root, SECRET_SKIP_DIRS):
        text = p.read_text(encoding="utf-8", errors="replace")
        rel = p.relative_to(root).as_posix()
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                errors.append(f"Secret pattern detected in {rel}")
                break

    for cur_root, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [d for d in dirs if d not in {".obsidian", ".graphify", ".git", ".stversions"}]
        for fname in files:
            if "sync-conflict-" in fname:
                rel = (Path(cur_root) / fname).relative_to(root).as_posix()
                errors.append(f"{rel}: unresolved Syncthing conflict file")

    md_files = _collect_md(root, SKIP_DIRS)
    for p in md_files:
        rel = p.relative_to(root).as_posix()
        raw = p.read_text(encoding="utf-8", errors="replace")
        meta, _ = parse_frontmatter(raw)
        missing = [k for k in ATLAS_REQUIRED_FRONTMATTER if k not in meta]
        if missing:
            errors.append(f"{rel}: missing frontmatter keys: {', '.join(missing)}")
        layer = meta.get("layer", "").upper()
        line_count = len(raw.splitlines())
        byte_count = len(raw.encode("utf-8"))
        if layer == "L0" and (line_count > 80 or byte_count > 6144):
            errors.append(f"{rel}: L0 exceeds budget ({line_count}L / {byte_count}B; max 80L / 6144B)")
        elif layer in ("L1", "L2") and (line_count > 100 or byte_count > 6144):
            errors.append(f"{rel}: {layer} exceeds budget ({line_count}L / {byte_count}B; max 100L / 6144B)")
        summary = meta.get("summary", "")
        if len(summary) > 180:
            warnings.append(f"{rel}: summary exceeds 180 chars ({len(summary)})")
        for target in WIKILINK_RE.findall(raw):
            if not _resolve_wikilink(root, target):
                errors.append(f"{rel}: broken wikilink [[{target}]]")

    return {"checked": len(md_files), "errors": errors, "warnings": warnings}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Atlas progressive vault linter.")
    parser.add_argument("vault", nargs="?", default=None)
    parser.add_argument("--strict", action="store_true", help="Fail on warnings as well as errors")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    vault_dir = Path(args.vault).expanduser() if args.vault else (xdg_data_home() / "atlas")
    report = lint_vault(vault_dir)
    errors = list(report["errors"])  # type: ignore[arg-type]
    warnings = list(report["warnings"])  # type: ignore[arg-type]
    ok = (len(errors) == 0) and (not args.strict or len(warnings) == 0)

    if args.json:
        print(json.dumps({"ok": ok, **report}, indent=2))
    else:
        status = "PASS" if ok else "FAIL"
        print(
            f"atlas-lint: {status} (checked={report['checked']}, "
            f"{len(errors)} errors, {len(warnings)} warnings)"
        )
        for e in errors:
            print(f"  ERROR: {e}", file=sys.stderr)
        for w in warnings:
            print(f"  WARN: {w}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
