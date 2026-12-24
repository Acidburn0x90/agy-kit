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
    r"(?:\s+2>&1)?\s*\|\s*(?:['\"]?(?:\S+/)?stream-cap['\"]?)(?:\s+[^|;&'\"]*)?\s*$"
)
_INTERP_BIN_RE = re.compile(r"^(?:python3?(?:\.\d+)?|perl|ruby|node|bun|deno|lua|php)$")
_INTERP_WRITE_RE = re.compile(
    r"(?:\bopen\s*\(|\bio\.open\s*\(|\bos\.open\s*\(|\.\s*open\s*\(|\bwrite_text\b|\bwrite_bytes\b|"
    r"\bunlink\b|\bos\.remove\b|\bos\.rename\b|\bos\.replace\b|\bos\.rmdir\b|\bos\.symlink\b|\bos\.link\b|"
    r"\bshutil\.|\brmtree\b|\bwriteFile(?:Sync)?\b|\bunlinkSync\b|\brmSync\b|\bappendFile(?:Sync)?\b|"
    r"\bFile\.(?:write|open|delete|unlink|rename|truncate)\b|\bIO\.write\b|"
    r"\bexec\s*\(|\beval\s*\(|\b__import__\s*\()",
    re.IGNORECASE,
)
_NON_PY_LITERAL_WRITE_RE = re.compile(
    r"\b(?:(?:fs(?:\.promises)?\.)?(?:writeFileSync|writeFile|appendFileSync|appendFile|unlinkSync|rmSync)|"
    r"File\.write|IO\.write|open)"
    r"\s*\(\s*(['\"])([^'\"\x00]+)\1"
)
_SED_SHORT_INPLACE_RE = re.compile(r"^-[A-Za-z]*i")
_PY_SINGLE_NOARG_CHARS = frozenset("BuOEsIqSv")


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


def unwrap_shell_c_wrapper_with_pipefail(cmd: str) -> tuple[str, bool]:
    """Unwrap POSIX `sh`/`bash -c` wrappers and report token-verified `-o pipefail`."""
    cur = _STREAM_CAP_TAIL_RE.sub("", cmd.strip())
    has_pipefail = False
    for _ in range(4):
        try:
            toks = shlex.split(cur, posix=True)
        except ValueError:
            break
        words = strip_cmd_wrappers(toks)
        if len(words) < 2 or os.path.basename(words[0]) not in _POSIX_SHELLS:
            break
        c_val: str | None = None
        layer_pipefail = False
        i = 1
        while i < len(words):
            tok = words[i]
            if tok == "--":
                break
            if tok == "-o" and i + 1 < len(words):
                if words[i + 1] == "pipefail":
                    layer_pipefail = True
                i += 2
                continue
            if tok == "+o" and i + 1 < len(words):
                if words[i + 1] == "pipefail":
                    layer_pipefail = False
                i += 2
                continue
            if tok == "-c" and i + 1 < len(words):
                c_val = words[i + 1]
                break
            if tok.startswith("-c") and len(tok) > 2:
                c_val = tok[2:]
                break
            if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
                c_idx = tok.find("c", 1)
                if c_idx + 1 < len(tok):
                    c_val = tok[c_idx + 1 :]
                    break
                if i + 1 < len(words):
                    c_val = words[i + 1]
                    break
            i += 1
        if c_val is None:
            break
        has_pipefail = layer_pipefail
        cur = _STREAM_CAP_TAIL_RE.sub("", c_val.strip())
    return cur, has_pipefail


def unwrap_shell_c_wrapper(cmd: str) -> str:
    return unwrap_shell_c_wrapper_with_pipefail(cmd)[0]


def extract_command_substitutions(cmd: str) -> tuple[list[str], bool]:
    """Extract `$(...)` and backtick command substitutions outside single quotes."""
    subs: list[str] = []
    malformed = False
    in_sq = False
    in_dq = False
    esc = False
    i = 0
    n = len(cmd)
    while i < n:
        ch = cmd[i]
        if esc:
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            esc = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if not in_sq:
            if ch == "$" and i + 1 < n and cmd[i + 1] == "(":
                if i + 2 < n and cmd[i + 2] == "(":
                    i += 3
                    continue
                depth = 1
                j = i + 2
                sub_sq = False
                sub_dq = False
                sub_esc = False
                while j < n and depth > 0:
                    sc = cmd[j]
                    if sub_esc:
                        sub_esc = False
                        j += 1
                        continue
                    if sc == "\\" and not sub_sq:
                        sub_esc = True
                        j += 1
                        continue
                    if sc == "'" and not sub_dq:
                        sub_sq = not sub_sq
                        j += 1
                        continue
                    if sc == '"' and not sub_sq:
                        sub_dq = not sub_dq
                        j += 1
                        continue
                    if not sub_sq and not sub_dq:
                        if sc == "(":
                            depth += 1
                        elif sc == ")":
                            depth -= 1
                            if depth == 0:
                                break
                    j += 1
                if depth != 0:
                    malformed = True
                    break
                inner = cmd[i + 2 : j].strip()
                if inner:
                    subs.append(inner)
                i = j + 1
                continue
            if ch == "`":
                j = i + 1
                bt_esc = False
                buf_bt: list[str] = []
                closed = False
                while j < n:
                    sc = cmd[j]
                    if bt_esc:
                        if sc not in ("`", "\\", "$"):
                            buf_bt.append("\\")
                        buf_bt.append(sc)
                        bt_esc = False
                        j += 1
                        continue
                    if sc == "\\":
                        bt_esc = True
                        j += 1
                        continue
                    if sc == "`":
                        closed = True
                        break
                    buf_bt.append(sc)
                    j += 1
                if not closed:
                    malformed = True
                    break
                inner_bt = "".join(buf_bt).strip()
                if inner_bt:
                    subs.append(inner_bt)
                i = j + 1
                continue
        i += 1
    return subs, malformed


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
        has_star = any(isinstance(a, ast.Starred) for a in node.args) or any(
            kw.arg is None for kw in node.keywords
        )
        if isinstance(fn, ast.Name) and fn.id in ("exec", "eval", "__import__"):
            mutated = True
            targets.append(UNPARSEABLE_INLINE_WRITE)
            continue
        if isinstance(fn, ast.Name) and fn.id == "open":
            if has_star:
                mutated = True
                targets.append(UNPARSEABLE_INLINE_WRITE)
                continue
            mode_node: ast.AST | None = node.args[1] if len(node.args) >= 2 else None
            path_node: ast.AST | None = node.args[0] if node.args else None
            for kw in node.keywords:
                if kw.arg == "mode":
                    mode_node = kw.value
                elif kw.arg == "file":
                    path_node = kw.value
            if mode_node is None:
                mode_str = "r"
            elif isinstance(mode_node, ast.Constant) and isinstance(mode_node.value, str):
                mode_str = mode_node.value
            else:
                mutated = True
                targets.append(UNPARSEABLE_INLINE_WRITE)
                continue
            if any(m in mode_str for m in ("w", "a", "x", "+")):
                mutated = True
                if isinstance(path_node, ast.Constant) and isinstance(path_node.value, str):
                    targets.append(path_node.value)
                else:
                    targets.append(UNPARSEABLE_INLINE_WRITE)
        elif isinstance(fn, ast.Attribute):
            attr = fn.attr
            if attr == "open":
                # io.open / os.open / Path(...).open / codecs.open / dynamic receiver .open()
                mutated = True
                targets.append(UNPARSEABLE_INLINE_WRITE)
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    # Also record literal path if present (e.g. io.open("locked.md","w") or os.open("x", ...))
                    if isinstance(fn.value, ast.Name) and fn.value.id in ("io", "_io", "os", "posix", "codecs", "builtins"):
                        targets.append(node.args[0].value)
                elif (
                    isinstance(fn.value, ast.Call)
                    and isinstance(fn.value.func, ast.Name)
                    and fn.value.func.id == "Path"
                    and fn.value.args
                    and isinstance(fn.value.args[0], ast.Constant)
                    and isinstance(fn.value.args[0].value, str)
                ):
                    targets.append(fn.value.args[0].value)
            elif attr in ("write_text", "write_bytes", "unlink", "touch", "chmod", "rmdir", "symlink_to", "hardlink_to"):
                mutated = True
                if (
                    not has_star
                    and isinstance(fn.value, ast.Call)
                    and isinstance(fn.value.func, ast.Name)
                    and fn.value.func.id == "Path"
                    and fn.value.args
                    and isinstance(fn.value.args[0], ast.Constant)
                    and isinstance(fn.value.args[0].value, str)
                ):
                    targets.append(fn.value.args[0].value)
                else:
                    targets.append(UNPARSEABLE_INLINE_WRITE)
            elif attr in ("remove", "rmtree", "makedirs", "mkdir", "truncate"):
                mutated = True
                if not has_star and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    targets.append(node.args[0].value)
                else:
                    targets.append(UNPARSEABLE_INLINE_WRITE)
            elif attr in ("rename", "replace", "copy", "copy2", "copyfile", "move", "symlink", "link"):
                mutated = True
                if not has_star and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
                    targets.append(node.args[1].value)
                else:
                    targets.append(UNPARSEABLE_INLINE_WRITE)

    if not targets and (mutated or _INTERP_WRITE_RE.search(code)):
        return [UNPARSEABLE_INLINE_WRITE]
    return targets


def _extract_non_py_code_writes(code: str) -> list[str]:
    lits = [m.group(2) for m in _NON_PY_LITERAL_WRITE_RE.finditer(code)]
    write_hits = list(_INTERP_WRITE_RE.finditer(code))
    out = list(lits)
    if write_hits and len(write_hits) > len(lits):
        out.append(UNPARSEABLE_INLINE_WRITE)
    elif not out and write_hits:
        out.append(UNPARSEABLE_INLINE_WRITE)
    return out


def _expand_copy_dest(srcs: list[str], dest: str, eff_cwd: str, *, check_dir_srcs: bool = False) -> list[str]:
    if not srcs:
        return [dest]
    resolved_dest = dest if os.path.isabs(dest) else (os.path.join(eff_cwd, dest) if eff_cwd else dest)
    dest_is_dir = (
        len(srcs) > 1
        or dest.endswith(("/", os.sep))
        or dest in (".", "..")
        or dest.endswith(("/.", "/.."))
        or os.path.isdir(resolved_dest)
    )
    out: list[str] = []
    if check_dir_srcs:
        for src in srcs:
            res_src = src if os.path.isabs(src) else (os.path.join(eff_cwd, src) if eff_cwd else src)
            if src.endswith(("/", os.sep)) or os.path.isdir(res_src):
                out.append(dest)
                out.append(UNPARSEABLE_INLINE_WRITE)
    if dest_is_dir:
        for src in srcs:
            bname = os.path.basename(src.rstrip("/" + os.sep))
            if bname and bname not in (".", ".."):
                out.append(os.path.join(dest, bname))
        return out or [dest]
    out.append(dest)
    return out


def _extract_python_inline_code(rest: list[str]) -> str | None:
    idx = 0
    while idx < len(rest):
        tok = rest[idx]
        if tok == "--":
            break
        if tok == "-c" and idx + 1 < len(rest):
            return rest[idx + 1]
        if tok.startswith("-c") and len(tok) > 2:
            return tok[2:]
        if tok in ("-W", "-X") and idx + 1 < len(rest):
            idx += 2
            continue
        if tok == "-m":
            break
        if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
            pos = 1
            valid_prefix = True
            while pos < len(tok):
                ch = tok[pos]
                if ch in _PY_SINGLE_NOARG_CHARS:
                    pos += 1
                    continue
                if ch == "c":
                    if pos + 1 < len(tok):
                        return tok[pos + 1 :]
                    if idx + 1 < len(rest):
                        return rest[idx + 1]
                    return ""
                valid_prefix = False
                break
            if not valid_prefix:
                break
            idx += 1
            continue
        if tok.startswith("--"):
            idx += 1
            continue
        break
    return None


def _extract_other_interp_inline_code(base: str, rest: list[str]) -> str | None:
    eval_short = "r" if base == "php" else "e"
    idx = 0
    while idx < len(rest):
        tok = rest[idx]
        if tok == "--":
            break
        if base == "deno" and tok == "eval" and idx + 1 < len(rest):
            return rest[idx + 1]
        if tok in (f"-{eval_short}", "-E", "-p", "--eval", "--print") and idx + 1 < len(rest):
            return rest[idx + 1]
        if tok.startswith(("--eval=", "--print=")):
            return tok.split("=", 1)[1]
        if tok.startswith(f"-{eval_short}") and len(tok) > 2:
            return tok[2:]
        if tok.startswith("-") and not tok.startswith("--") and eval_short in tok[1:]:
            e_pos = tok.find(eval_short, 1)
            if e_pos + 1 < len(tok):
                return tok[e_pos + 1 :]
            if idx + 1 < len(rest):
                return rest[idx + 1]
        idx += 1
    return None


def _extract_argv_write_targets(words: list[str], eff_cwd: str = "", _depth: int = 0) -> list[str]:
    stripped = strip_cmd_wrappers(words)
    if not stripped:
        return []
    base = os.path.basename(stripped[0])
    rest = stripped[1:]

    if base in ("sudo", "doas", "pkexec") and rest:
        j = 0
        while j < len(rest) and rest[j].startswith("-"):
            j += 2 if rest[j] in ("-u", "--user") else 1
        return _extract_argv_write_targets(rest[j:], eff_cwd=eff_cwd, _depth=_depth + 1)

    if base in _POSIX_SHELLS:
        for idx, tok in enumerate(rest):
            if tok == "--":
                break
            if tok == "-c" and idx + 1 < len(rest):
                return find_shell_write_targets(rest[idx + 1], cwd=eff_cwd, _depth=_depth + 1)
            if tok.startswith("-c") and len(tok) > 2:
                return find_shell_write_targets(tok[2:], cwd=eff_cwd, _depth=_depth + 1)
            if tok.startswith("-") and not tok.startswith("--") and "c" in tok[1:]:
                c_pos = tok.find("c", 1)
                if c_pos + 1 < len(tok):
                    return find_shell_write_targets(tok[c_pos + 1 :], cwd=eff_cwd, _depth=_depth + 1)
                if idx + 1 < len(rest):
                    return find_shell_write_targets(rest[idx + 1], cwd=eff_cwd, _depth=_depth + 1)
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

    if base in ("awk", "gawk"):
        has_awk_inplace = False
        has_prog_file = False
        has_explicit_prog = False
        pos_awk: list[str] = []
        j = 0
        while j < len(rest):
            a = rest[j]
            if a == "--":
                pos_awk.extend(rest[j + 1 :])
                break
            if a in ("-i", "--include") and j + 1 < len(rest):
                if "inplace" in rest[j + 1]:
                    has_awk_inplace = True
                j += 2
                continue
            if (a.startswith("-i") and len(a) > 2) or a.startswith("--include="):
                has_awk_inplace = True
                j += 1
                continue
            if a in ("-f", "--file") and j + 1 < len(rest):
                has_prog_file = True
                j += 2
                continue
            if a.startswith("-f") and len(a) > 2 or a.startswith("--file="):
                has_prog_file = True
                j += 1
                continue
            if a in ("-e", "--source", "-E") and j + 1 < len(rest):
                has_explicit_prog = True
                j += 2
                continue
            if a.startswith(("-e", "-E")) and len(a) > 2 or a.startswith("--source="):
                has_explicit_prog = True
                j += 1
                continue
            if a in ("-v", "--assign", "-F", "--field-separator", "-l", "--load") and j + 1 < len(rest):
                j += 2
                continue
            if a.startswith("-"):
                j += 1
                continue
            pos_awk.append(a)
            j += 1
        if has_awk_inplace:
            if not has_prog_file and not has_explicit_prog:
                return pos_awk[1:] or [UNPARSEABLE_INLINE_WRITE]
            return pos_awk or [UNPARSEABLE_INLINE_WRITE]
        return []

    if base in ("cp", "mv", "install", "ln"):
        target_dir: str | None = None
        no_target_dir = False
        pos_items: list[str] = []
        j = 0
        while j < len(rest):
            a = rest[j]
            if a in ("-t", "--target-directory") and j + 1 < len(rest):
                target_dir = rest[j + 1]
                j += 2
            elif a.startswith("-t") and len(a) > 2 and not a.startswith("--"):
                target_dir = a[2:]
                j += 1
            elif a.startswith("--target-directory="):
                target_dir = a.split("=", 1)[1]
                j += 1
            elif a in ("-T", "--no-target-directory"):
                no_target_dir = True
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
            return [os.path.join(target_dir, os.path.basename(src.rstrip("/" + os.sep))) for src in pos_items if os.path.basename(src.rstrip("/" + os.sep))] or [target_dir]
        if len(pos_items) >= 2:
            if no_target_dir:
                return [pos_items[-1]]
            return _expand_copy_dest(pos_items[:-1], pos_items[-1], eff_cwd)
        if base == "ln" and len(pos_items) == 1:
            bname = os.path.basename(pos_items[0].rstrip("/" + os.sep))
            return [bname] if bname else []
        return []

    if base == "rsync":
        pos_rs: list[str] = []
        extra_rs: list[str] = []
        j = 0
        while j < len(rest):
            a = rest[j]
            if a == "--":
                pos_rs.extend(rest[j + 1 :])
                break
            if a == "--log-file" and j + 1 < len(rest):
                extra_rs.append(rest[j + 1])
                j += 2
                continue
            if a.startswith("--log-file="):
                extra_rs.append(a.split("=", 1)[1])
                j += 1
                continue
            if a in (
                "-e", "--rsh", "--exclude", "--include", "--filter", "-f",
                "--exclude-from", "--include-from", "--files-from",
                "--temp-dir", "-T", "--backup-dir", "--suffix",
                "--chmod", "--chown", "--port", "--address",
                "--bwlimit", "--max-size", "--min-size",
                "--compare-dest", "--copy-dest", "--link-dest",
            ) and j + 1 < len(rest):
                j += 2
                continue
            if a.startswith("-"):
                j += 1
                continue
            pos_rs.append(a)
            j += 1
        if len(pos_rs) >= 2:
            return extra_rs + _expand_copy_dest(pos_rs[:-1], pos_rs[-1], eff_cwd, check_dir_srcs=True)
        return extra_rs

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
        git_cwd = eff_cwd
        while j < len(rest) and rest[j].startswith("-"):
            if rest[j] == "-C" and j + 1 < len(rest):
                c_arg = os.path.expanduser(rest[j + 1])
                git_cwd = c_arg if os.path.isabs(c_arg) else (os.path.join(git_cwd, c_arg) if git_cwd else c_arg)
                j += 2
            elif rest[j] in ("-c", "--git-dir", "--work-tree") and j + 1 < len(rest):
                j += 2
            else:
                j += 1
        if j < len(rest):
            sub = rest[j]
            sargs = rest[j + 1 :]
            if sub in ("checkout", "restore") and "--" in sargs:
                after = sargs[sargs.index("--") + 1 :]
                out_g = list(after)
                if any(p in (".", "..") or p.endswith("/") for p in after):
                    out_g.append(UNPARSEABLE_INLINE_WRITE)
                return out_g or [UNPARSEABLE_INLINE_WRITE]
            if sub == "checkout":
                if any(a == "--pathspec-from-file" or a.startswith("--pathspec-from-file=") for a in sargs):
                    return [UNPARSEABLE_INLINE_WRITE]
                has_branch_create = False
                has_force = False
                pos_co: list[str] = []
                k = 0
                while k < len(sargs):
                    sa = sargs[k]
                    if sa in ("-b", "-B", "--orphan") and k + 1 < len(sargs):
                        has_branch_create = True
                        k += 2
                        continue
                    if sa in ("-f", "--force"):
                        has_force = True
                        k += 1
                        continue
                    if sa in ("-U", "--unified", "--conflict") and k + 1 < len(sargs):
                        k += 2
                        continue
                    if sa.startswith("-"):
                        k += 1
                        continue
                    pos_co.append(sa)
                    k += 1
                if not has_branch_create and len(pos_co) >= 2:
                    co_paths = list(pos_co[1:])
                    p0 = pos_co[0]
                    res_p0 = p0 if os.path.isabs(p0) else (os.path.join(git_cwd, p0) if git_cwd else p0)
                    if os.path.lexists(res_p0):
                        co_paths.insert(0, p0)
                    if any(p in (".", "..") or p.endswith("/") for p in co_paths):
                        co_paths.append(UNPARSEABLE_INLINE_WRITE)
                    return co_paths
                if not has_branch_create and len(pos_co) == 1:
                    p0 = pos_co[0]
                    res_p0 = p0 if os.path.isabs(p0) else (os.path.join(git_cwd, p0) if git_cwd else p0)
                    if p0 in (".", "..") or p0.endswith("/"):
                        return [p0, UNPARSEABLE_INLINE_WRITE]
                    if os.path.lexists(res_p0):
                        return [p0, UNPARSEABLE_INLINE_WRITE] if os.path.isdir(res_p0) else [p0]
                if has_force:
                    return [UNPARSEABLE_INLINE_WRITE]
            if sub == "restore":
                r_paths = [a for a in sargs if not a.startswith("-")]
                if any(p in (".", "..") or p.endswith("/") for p in r_paths):
                    r_paths.append(UNPARSEABLE_INLINE_WRITE)
                return r_paths or [UNPARSEABLE_INLINE_WRITE]
            if sub in ("apply", "merge", "rebase", "cherry-pick", "revert", "pull", "stash"):
                return [UNPARSEABLE_INLINE_WRITE]
            if sub == "reset" and "--hard" in sargs:
                return [UNPARSEABLE_INLINE_WRITE]
            if sub == "clean" and any("f" in a and a.startswith("-") for a in sargs):
                return [UNPARSEABLE_INLINE_WRITE]

    if _INTERP_BIN_RE.match(base):
        if base.startswith("python"):
            py_code = _extract_python_inline_code(rest)
            if py_code is not None:
                return _extract_python_code_writes(py_code)
        else:
            other_code = _extract_other_interp_inline_code(base, rest)
            if other_code is not None:
                return _extract_non_py_code_writes(other_code)

    return []


_HEREDOC_OP_RE = re.compile(r"<<(-?)\s*(?:(['\"])([^\r\n]*?)\2|([A-Za-z0-9_./-]+))")


def _find_unquoted_heredoc(line: str) -> tuple[bool, str, bool] | None:
    """Detect unquoted `<<` or `<<<` outside quotes and `$((...))` on a single line."""
    in_sq = False
    in_dq = False
    esc = False
    arith_depth = 0
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if esc:
            esc = False
            i += 1
            continue
        if ch == "\\" and not in_sq:
            esc = True
            i += 1
            continue
        if ch == "'" and not in_dq:
            in_sq = not in_sq
            i += 1
            continue
        if ch == '"' and not in_sq:
            in_dq = not in_dq
            i += 1
            continue
        if not in_sq and not in_dq:
            if line[i : i + 3] == "$((":
                arith_depth += 1
                i += 3
                continue
            if arith_depth > 0 and line[i : i + 2] == "))":
                arith_depth -= 1
                i += 2
                continue
            if arith_depth == 0 and line[i : i + 2] == "<<":
                if line[i : i + 3] == "<<<":
                    return (True, line[i + 3 :].strip(), False)
                m = _HEREDOC_OP_RE.match(line[i:])
                if m:
                    strip_tabs = m.group(1) == "-"
                    delim = m.group(3) if m.group(2) else (m.group(4) or "")
                    return (False, delim, strip_tabs)
                return (False, "", False)
        i += 1
    return None


def _strip_and_parse_heredocs(cmd: str, cwd: str, _depth: int) -> tuple[str, list[str]]:
    """Strip heredoc bodies from `cmd` and extract write targets from interpreter/shell heredocs."""
    if "<<" not in cmd:
        return cmd, []
    lines = cmd.splitlines()
    kept_lines: list[str] = []
    hd_targets: list[str] = []
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        hd = _find_unquoted_heredoc(line)
        kept_lines.append(line)
        if hd is None:
            idx += 1
            continue
        is_herestring, payload_or_delim, strip_tabs = hd
        header_bins: list[str] = []
        for toks, _s, _r in split_shell_segments(line):
            w = strip_cmd_wrappers(toks)
            if w:
                header_bins.append(os.path.basename(w[0]))
        if is_herestring:
            try:
                hs_toks = shlex.split(payload_or_delim, posix=True)
                hs_body = hs_toks[0] if hs_toks else payload_or_delim
            except ValueError:
                hs_body = payload_or_delim
            for b in header_bins:
                if b.startswith("python"):
                    hd_targets.extend(_extract_python_code_writes(hs_body))
                elif b in _POSIX_SHELLS:
                    hd_targets.extend(find_shell_write_targets(hs_body, cwd=cwd, _depth=_depth + 1))
                elif _INTERP_BIN_RE.match(b):
                    hd_targets.extend(_extract_non_py_code_writes(hs_body))
            idx += 1
            continue

        if not payload_or_delim:
            hd_targets.append(UNPARSEABLE_INLINE_WRITE)
            idx += 1
            continue

        body_lines: list[str] = []
        idx += 1
        closed = False
        while idx < total:
            cand_line = lines[idx].lstrip("\t") if strip_tabs else lines[idx]
            if cand_line.strip() == payload_or_delim:
                closed = True
                idx += 1
                break
            body_lines.append(cand_line)
            idx += 1
        body = "\n".join(body_lines)
        if not closed:
            hd_targets.append(UNPARSEABLE_INLINE_WRITE)
            continue
        handled = False
        for b in header_bins:
            if b.startswith("python"):
                handled = True
                extracted = _extract_python_code_writes(body)
                hd_targets.extend(extracted or ([UNPARSEABLE_INLINE_WRITE] if _INTERP_WRITE_RE.search(body) else []))
            elif b in _POSIX_SHELLS:
                handled = True
                extracted = find_shell_write_targets(body, cwd=cwd, _depth=_depth + 1)
                hd_targets.extend(extracted)
            elif _INTERP_BIN_RE.match(b):
                handled = True
                hd_targets.extend(_extract_non_py_code_writes(body))
        if not handled and _INTERP_WRITE_RE.search(body):
            hd_targets.append(UNPARSEABLE_INLINE_WRITE)
    return "\n".join(kept_lines), hd_targets


def find_shell_write_targets(cmd: str, cwd: str = "", _depth: int = 0) -> list[str]:
    """Deterministically extract file paths mutated by a shell command string."""
    if _depth > 5:
        return [UNPARSEABLE_INLINE_WRITE]
    targets: list[str] = []
    cleaned_cmd, hd_targets = _strip_and_parse_heredocs(cmd, cwd, _depth)
    targets.extend(hd_targets)

    cmd_subs, sub_malformed = extract_command_substitutions(cleaned_cmd)
    if sub_malformed:
        targets.append(UNPARSEABLE_INLINE_WRITE)
    for sub in cmd_subs:
        targets.extend(find_shell_write_targets(sub, cwd=cwd, _depth=_depth + 1))

    rel_cd = ""
    for tokens, sep, redirects in split_shell_segments(cleaned_cmd):
        eff_cwd = (
            (rel_cd if os.path.isabs(rel_cd) else os.path.normpath(os.path.join(cwd, rel_cd)))
            if rel_cd
            else cwd
        )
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
        for raw_t in _extract_argv_write_targets(words, eff_cwd=eff_cwd, _depth=_depth):
            if raw_t == UNPARSEABLE_INLINE_WRITE:
                targets.append(raw_t)
            elif not raw_t.startswith("/dev/"):
                joined = os.path.normpath(os.path.join(rel_cd, raw_t)) if (rel_cd and not os.path.isabs(raw_t)) else raw_t
                targets.append(joined)
    return targets
