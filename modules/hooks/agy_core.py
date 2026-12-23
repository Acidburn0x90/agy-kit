"""Zero-dependency shared core helpers for portable Antigravity & OpenCode Python hooks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import urllib.parse
import urllib.request
from typing import Any

sys.dont_write_bytecode = True

ATLAS_SKIP_DIRS = frozenset({"90-raw-archive", ".obsidian", "_templates", ".git"})
ATLAS_REQUIRED_FRONTMATTER = (
    "id",
    "title",
    "layer",
    "domain",
    "summary",
    "status",
    "private",
    "updated",
    "parents",
    "cites",
    "supports",
    "contradicts",
    "applies_to",
    "confidence",
)
WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
SECRET_PATTERNS = (
    re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9\-_]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:api_key|secret_key|password|access_token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{16,}"),
)
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def xdg_home() -> Path:
    raw = os.environ.get("HOME", "").strip()
    return Path(raw) if raw else Path.home()


def xdg_config_home() -> Path:
    val = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(val) if val and os.path.isabs(val) else xdg_home() / ".config"


def xdg_data_home() -> Path:
    val = os.environ.get("XDG_DATA_HOME", "").strip()
    return Path(val) if val and os.path.isabs(val) else xdg_home() / ".local" / "share"


def xdg_state_home() -> Path:
    val = os.environ.get("XDG_STATE_HOME", "").strip()
    return Path(val) if val and os.path.isabs(val) else xdg_home() / ".local" / "state"


def xdg_bin_home() -> Path:
    val = os.environ.get("XDG_BIN_HOME", "").strip()
    return Path(val) if val and os.path.isabs(val) else xdg_home() / ".local" / "bin"


def xdg_runtime_dir() -> Path:
    val = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if val and os.path.isabs(val):
        return Path(val)
    return Path(tempfile.gettempdir()) / f"agy-runtime-{os.getuid()}"


def urlopen_direct(req: urllib.request.Request | str, timeout: float = 30.0) -> Any:
    """Open loopback HTTP requests while bypassing ambient HTTP(S)_PROXY."""
    return _DIRECT_OPENER.open(req, timeout=timeout)


def resolve_safe_atlas_md(
    atlas_root: Path | str,
    rel_path: str,
    *,
    skip_dirs: frozenset[str] | set[str] = ATLAS_SKIP_DIRS,
    require_md: bool = True,
    require_file: bool = True,
) -> tuple[Path, str] | None:
    """Resolve rel_path strictly inside atlas_root, blocking dotfiles, skip_dirs, and symlink escapes."""
    raw = str(rel_path or "").strip()
    if not raw or "\x00" in raw or os.path.isabs(raw) or raw.startswith(("/", "\\")):
        return None
    decoded = urllib.parse.unquote(raw)
    if not decoded or "\x00" in decoded or os.path.isabs(decoded) or "\\" in decoded or "\\" in raw:
        return None
    for part in Path(decoded).parts:
        if part in ("", ".", "..") or part.startswith(".") or part in skip_dirs:
            return None
    try:
        root_resolved = Path(atlas_root).resolve(strict=True)
        candidate = (root_resolved / decoded).resolve(strict=False)
        if not candidate.is_relative_to(root_resolved):
            return None
        rel_safe = candidate.relative_to(root_resolved).as_posix()
    except (OSError, ValueError):
        return None
    if not rel_safe or rel_safe == ".":
        return None
    for part in Path(rel_safe).parts:
        if part in ("", ".", "..") or part.startswith(".") or part in skip_dirs:
            return None
    if require_md and candidate.suffix.lower() != ".md":
        return None
    if require_file and not candidate.is_file():
        return None
    return candidate, rel_safe


def atomic_write_bytes(path: Path | str, data: bytes, *, mode: int | None = None) -> None:
    """Atomically write bytes via sibling temp file + fsync + os.replace."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        elif target.exists():
            os.chmod(tmp_path, target.stat().st_mode & 0o777)
        else:
            os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_text(path: Path | str, text: str, *, mode: int | None = None) -> None:
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def atomic_write_json(path: Path | str, payload: Any, *, mode: int | None = None) -> None:
    atomic_write_text(path, json.dumps(payload, indent=2, sort_keys=True) + "\n", mode=mode)
