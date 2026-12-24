"""Zero-dependency shared core helpers for portable Antigravity & OpenCode Python hooks."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import shlex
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


UNPARSEABLE_INLINE_WRITE = "<unparseable_inline_write>"
_POSIX_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_STREAM_CAP_TAIL_RE = re.compile(
    r"(?:\s+2>&1)?\s*\|\s*(?:['\"]?(?:\S+/)?stream-cap['\"]?)(?:\s+[^|;&]*)?\s*$"
)
_INTERP_BIN_RE = re.compile(r"^(?:python3?(?:\.\d+)?|perl|ruby|node|bun|deno|lua|php)$")
_INTERP_WRITE_RE = re.compile(
    r"(?:\bopen\s*\(|\bwrite_text\b|\bwrite_bytes\b|\bunlink\b|\bos\.remove\b|"
    r"\bos\.rename\b|\bos\.replace\b|\bos\.rmdir\b|\bshutil\.|\brmtree\b|"
    r"\bwriteFile(?:Sync)?\b|\bunlinkSync\b|\brmSync\b|\bappendFile(?:Sync)?\b|"
    r"\bFile\.(?:write|open|delete|unlink|rename|truncate)\b|\bIO\.write\b)",
    re.IGNORECASE,
)
_NON_PY_LITERAL_WRITE_RE = re.compile(
    r"\b(?:writeFileSync|writeFile|appendFileSync|appendFile|unlinkSync|rmSync|File\.write|IO\.write|open)"
    r"\s*\(\s*(['\"])([^'\"\x00]+)\1"
)
_SED_SHORT_INPLACE_RE = re.compile(r"^-[A-Za-z]*i")


def strip_cmd_wrappers(words: list[str]) -> list[str]:
    idx = 0
    n = len(words)
    while idx < n:
        w = words[idx]
        if "=" in w and not w.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):
            idx += 1
            continue
        base = os.path.basename(w)
        if base == "env":
            idx += 1
            while idx < n:
                tok = words[idx]
                if tok in ("-u", "--unset", "-C", "--chdir") and idx + 1 < n:
                    idx += 2
                elif tok.startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
                    idx += 1
                else:
                    break
            continue
        if base in ("command", "nohup", "nice", "stdbuf"):
            idx += 1
            while idx < n and words[idx].startswith("-"):
                idx += 1
            continue
        if base == "timeout" and idx + 2 <= n:
            idx += 1
            while idx < n and words[idx].startswith("-"):
                idx += 2 if words[idx] in ("-k", "-s") else 1
            if idx < n:
                idx += 1
            continue
        break
    return words[idx:]


def unwrap_shell_c_wrapper(cmd: str) -> str:
    cur = _STREAM_CAP_TAIL_RE.sub("", cmd.strip())
    for _ in range(4):
        try:
            toks = shlex.split(cur, posix=True)
        except ValueError:
            break
        words = strip_cmd_wrappers(toks)
        if len(words) < 3 or os.path.basename(words[0]) not in _POSIX_SHELLS:
            break
        c_val: str | None = None
        i = 1
        while i < len(words):
            tok = words[i]
            if tok == "-c" and i + 1 < len(words):
                c_val = words[i + 1]
                break
            if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:] and i + 1 < len(words):
                c_val = words[i + 1]
                break
            if tok in ("-o", "+o") and i + 1 < len(words):
                i += 2
                continue
            i += 1
        if not c_val:
            break
        cur = _STREAM_CAP_TAIL_RE.sub("", c_val.strip())
    return cur


def split_shell_segments(cmd: str) -> list[tuple[list[str], str, list[str]]]:
    """Split shell command into (tokens, trailing_separator, redirect_targets) segments."""
    segments: list[tuple[list[str], str, list[str]]] = []
    buf: list[str] = []
    in_sq = False
    in_dq = False
    esc = False
    i = 0
    n = len(cmd)

    def _emit(raw_seg: str, sep: str) -> None:
        seg_text = raw_seg.strip()
        if not seg_text and not sep:
            return
        redirects: list[str] = []
        cleaned_chars: list[str] = []
        sq = False
        dq = False
        escaped = False
        j = 0
        m = len(seg_text)
        while j < m:
            ch = seg_text[j]
            if escaped:
                cleaned_chars.append(ch)
                escaped = False
                j += 1
                continue
            if ch == "\\" and not sq:
                cleaned_chars.append(ch)
                escaped = True
                j += 1
                continue
            if ch == "'" and not dq:
                sq = not sq
                cleaned_chars.append(ch)
                j += 1
                continue
            if ch == '"' and not sq:
                dq = not dq
                cleaned_chars.append(ch)
                j += 1
                continue
            if not sq and not dq:
                redir_m = re.match(r"^(?:[0-9]*>>?|[&]>>?|>\||<>)\s*", seg_text[j:])
                if redir_m and (j == 0 or seg_text[j - 1].isspace() or not seg_text[j:].startswith(("1", "2")) or (j == 0 or seg_text[j - 1].isspace())):
                    op_txt = redir_m.group(0)
                    if op_txt.lstrip().startswith("<"):
                        cleaned_chars.append(ch)
                        j += 1
                        continue
                    # Do not treat digits inside words (e.g. sha256>foo without space is still redirect, but foo2 is not)
                    if op_txt[0].isdigit() and j > 0 and not seg_text[j - 1].isspace():
                        cleaned_chars.append(ch)
                        j += 1
                        continue
                    k = j + len(op_txt)
                    if k < m and seg_text[k] == "&":
                        # fd duplication like 2>&1
                        k += 1
                        while k < m and not seg_text[k].isspace():
                            k += 1
                        j = k
                        continue
                    target_chars: list[str] = []
                    tsq = False
                    tdq = False
                    tesc = False
                    while k < m:
                        tc = seg_text[k]
                        if tesc:
                            target_chars.append(tc)
                            tesc = False
                            k += 1
                            continue
                        if tc == "\\" and not tsq:
                            tesc = True
                            k += 1
                            continue
                        if tc == "'" and not tdq:
                            tsq = not tsq
                            k += 1
                            continue
                        if tc == '"' and not tsq:
                            tdq = not tdq
                            k += 1
                            continue
                        if not tsq and not tdq and tc.isspace():
                            break
                        target_chars.append(tc)
                        k += 1
                    r_target = "".join(target_chars).strip()
                    if r_target and not r_target.startswith("/dev/"):
                        redirects.append(r_target)
                    j = k
                    continue
            cleaned_chars.append(ch)
            j += 1
        cleaned = "".join(cleaned_chars).strip()
        try:
            tokens = shlex.split(cleaned, posix=True) if cleaned else []
        except ValueError:
            tokens = cleaned.split() if cleaned else []
        if tokens or redirects:
            segments.append((tokens, sep, redirects))

    while i < n:
        ch = cmd[i]
        if esc:
            buf.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            buf.append(ch)
            esc = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            buf.append(ch)
            i += 1
            continue
        if not in_sq and not in_dq:
            two = cmd[i : i + 2]
            if two in ("&&", "||"):
                _emit("".join(buf), two)
                buf.clear()
                i += 2
                continue
            if ch in ("|", ";", "\n"):
                _emit("".join(buf), ch)
                buf.clear()
                i += 1
                continue
            if ch == "&" and (i == 0 or cmd[i - 1] != ">") and (i + 1 >= n or cmd[i + 1] != ">"):
                _emit("".join(buf), "&")
                buf.clear()
                i += 1
                continue
        buf.append(ch)
        i += 1
    if buf:
        _emit("".join(buf), "")
    return segments


def _extract_python_code_writes(code: str) -> list[str]:
    targets: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return [UNPARSEABLE_INLINE_WRITE] if _INTERP_WRITE_RE.search(code) else []

    mutated = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if isinstance(fn, ast.Name) and fn.id == "open":
            mode_str = "r"
            if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                mode_str = node.args[1].value
            for kw in node.keywords:
                if kw.arg == "mode" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    mode_str = kw.value.value
            if any(m in mode_str for m in ("w", "a", "x", "+")):
                mutated = True
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    targets.append(node.args[0].value)
                else:
                    targets.append(UNPARSEABLE_INLINE_WRITE)
        elif isinstance(fn, ast.Attribute):
            attr = fn.attr
            if attr in ("write_text", "write_bytes", "unlink", "touch", "chmod", "rmdir"):
                mutated = True
                if (
                    isinstance(fn.value, ast.Call)
                    and isinstance(fn.value.func, ast.Name)
                    and fn.value.func.id == "Path"
                    and fn.value.args
                    and isinstance(fn.value.args[0], ast.Constant)
                    and isinstance(fn.value.args[0].value, str)
                ):
                    targets.append(fn.value.args[0].value)
                else:
                    targets.append(UNPARSEABLE_INLINE_WRITE)
            elif attr in ("remove", "unlink", "rmdir", "rmtree"):
                mutated = True
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    targets.append(node.args[0].value)
                else:
                    targets.append(UNPARSEABLE_INLINE_WRITE)
            elif attr in ("rename", "replace", "copy", "copy2", "copyfile", "move"):
                mutated = True
                if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                    targets.append(node.args[1].value)
                else:
                    targets.append(UNPARSEABLE_INLINE_WRITE)

    if not targets and (mutated or _INTERP_WRITE_RE.search(code)):
        return [UNPARSEABLE_INLINE_WRITE]
    return targets


def _extract_argv_write_targets(words: list[str], _depth: int = 0) -> list[str]:
    stripped = strip_cmd_wrappers(words)
    if not stripped:
        return []
    base = os.path.basename(stripped[0])
    rest = stripped[1:]

    if base in ("sudo", "doas", "pkexec") and rest:
        j = 0
        while j < len(rest) and rest[j].startswith("-"):
            j += 2 if rest[j] in ("-u", "--user") else 1
        return _extract_argv_write_targets(rest[j:], _depth=_depth + 1)

    if base in _POSIX_SHELLS:
        for idx, tok in enumerate(rest):
            if (tok == "-c" or (tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:])) and idx + 1 < len(rest):
                return find_shell_write_targets(rest[idx + 1], _depth=_depth + 1)
        return []

    if base == "tee":
        return [a for a in rest if not a.startswith("-") and a != "-" and not a.startswith("/dev/")]

    if base in ("rm", "unlink", "rmdir", "touch", "chmod", "chown"):
        pos = [a for a in rest if not a.startswith("-")]
        if base in ("chmod", "chown") and len(pos) >= 2:
            return pos[1:]
        return pos

    if base == "truncate":
        out: list[str] = []
        j = 0
        while j < len(rest):
            if rest[j] in ("-s", "--size", "-r", "--reference") and j + 1 < len(rest):
                j += 2
            elif rest[j].startswith("-"):
                j += 1
            else:
                out.append(rest[j])
                j += 1
        return out

    if base in ("sed", "perl", "ruby"):
        inplace = any(
            a == "--in-place" or a.startswith("--in-place=") or _SED_SHORT_INPLACE_RE.match(a)
            for a in rest
        )
        if inplace:
            has_explicit_expr = False
            pos_args: list[str] = []
            j = 0
            while j < len(rest):
                a = rest[j]
                if a in ("-e", "-f") and j + 1 < len(rest):
                    has_explicit_expr = True
                    j += 2
                elif a.startswith(("-e", "-f")) and len(a) > 2:
                    has_explicit_expr = True
                    j += 1
                elif a.startswith("-"):
                    j += 1
                else:
                    pos_args.append(a)
                    j += 1
            if base == "sed" and not has_explicit_expr and pos_args:
                return pos_args[1:]
            return pos_args

    if base in ("cp", "mv", "install", "ln"):
        target_dir: str | None = None
        pos_items: list[str] = []
        j = 0
        while j < len(rest):
            a = rest[j]
            if a in ("-t", "--target-directory") and j + 1 < len(rest):
                target_dir = rest[j + 1]
                j += 2
            elif a.startswith("--target-directory="):
                target_dir = a.split("=", 1)[1]
                j += 1
            elif a in ("-m", "-o", "-g", "-S") and j + 1 < len(rest):
                j += 2
            elif a == "--":
                pos_items.extend(rest[j + 1 :])
                break
            elif a.startswith("-"):
                j += 1
            else:
                pos_items.append(a)
                j += 1
        if target_dir:
            return [os.path.join(target_dir, os.path.basename(src)) for src in pos_items] or [target_dir]
        if len(pos_items) >= 2:
            return [pos_items[-1]]
        return []

    if base == "dd":
        return [a.split("=", 1)[1] for a in rest if a.startswith("of=") and not a.startswith("of=/dev/")]

    if base == "patch":
        for j, a in enumerate(rest):
            if a in ("-o", "--output") and j + 1 < len(rest):
                return [rest[j + 1]]
        pos_p = [a for a in rest if not a.startswith("-")]
        return [pos_p[0]] if pos_p else [UNPARSEABLE_INLINE_WRITE]

    if base == "git" and rest:
        j = 0
        while j < len(rest) and rest[j].startswith("-"):
            j += 2 if rest[j] in ("-C", "-c", "--git-dir", "--work-tree") else 1
        if j < len(rest):
            sub = rest[j]
            sargs = rest[j + 1 :]
            if sub in ("checkout", "restore") and "--" in sargs:
                return sargs[sargs.index("--") + 1 :]
            if sub == "restore":
                return [a for a in sargs if not a.startswith("-")] or [UNPARSEABLE_INLINE_WRITE]
            if sub in ("apply", "merge", "rebase", "cherry-pick", "revert", "pull", "stash"):
                return [UNPARSEABLE_INLINE_WRITE]
            if sub == "reset" and "--hard" in sargs:
                return [UNPARSEABLE_INLINE_WRITE]
            if sub == "clean" and any("f" in a and a.startswith("-") for a in sargs):
                return [UNPARSEABLE_INLINE_WRITE]

    if _INTERP_BIN_RE.match(base):
        flag = "-c" if base.startswith("python") else "-e"
        for idx, tok in enumerate(rest):
            if tok == flag and idx + 1 < len(rest):
                code = rest[idx + 1]
                if base.startswith("python"):
                    return _extract_python_code_writes(code)
                lits = [m.group(2) for m in _NON_PY_LITERAL_WRITE_RE.finditer(code)]
                if lits:
                    return lits
                return [UNPARSEABLE_INLINE_WRITE] if _INTERP_WRITE_RE.search(code) else []

    return []


def find_shell_write_targets(cmd: str, cwd: str = "", _depth: int = 0) -> list[str]:
    """Deterministically extract file paths mutated by a shell command string."""
    if _depth > 5:
        return [UNPARSEABLE_INLINE_WRITE]
    targets: list[str] = []
    rel_cd = ""
    for tokens, sep, redirects in split_shell_segments(cmd):
        for r_target in redirects:
            joined = os.path.normpath(os.path.join(rel_cd, r_target)) if (rel_cd and not os.path.isabs(r_target)) else r_target
            targets.append(joined)
        if not tokens:
            continue
        words = strip_cmd_wrappers(tokens)
        if words and os.path.basename(words[0]) == "cd" and sep in ("&&", ";", "\n"):
            pos = [a for a in words[1:] if not a.startswith("-")]
            if pos:
                dest = os.path.expanduser(pos[0])
                rel_cd = dest if os.path.isabs(dest) else (os.path.normpath(os.path.join(rel_cd, dest)) if rel_cd else dest)
            continue
        for raw_t in _extract_argv_write_targets(words, _depth=_depth):
            if raw_t == UNPARSEABLE_INLINE_WRITE:
                targets.append(raw_t)
            elif not raw_t.startswith("/dev/"):
                joined = os.path.normpath(os.path.join(rel_cd, raw_t)) if (rel_cd and not os.path.isabs(raw_t)) else raw_t
                targets.append(joined)
    return targets
