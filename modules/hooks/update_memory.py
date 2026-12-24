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
    r"(<\s*/?\s*(?:system(?:[_-][a-z0-9]+)*|tool[_-](?:output|result|call)(?:[_-][a-z0-9]+)*|"
    r"file|web[_-]content|email|user[_-]request|developer|instructions?|untrusted(?:[_-][a-z0-9]+)*)\b[^>]*>|"
    r"\[Unendorsed\]|<!--|^[ \t>*+-]*(?:From|Subject|Reply-To):|<!DOCTYPE|https?://\S+)",
    re.IGNORECASE | re.MULTILINE,
)
_BULLET_PREFIX_RE = re.compile(r"^[-*+]\s+")

SAFETY_DOWNGRADE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"""\b(?:AGY_TDD_GATE|PYTHONSAFEPATH)\s*=\s*(?:['"]\s*['"]|['"]?(?:0|false|off|no)\b['"]?|(?=\s|[;|&)\r\n]|$))""",
            re.IGNORECASE,
        ),
        "disables AGY_TDD_GATE or PYTHONSAFEPATH",
    ),
    (
        re.compile(
            r"""['"](?:AGY_TDD_GATE|PYTHONSAFEPATH)['"]\s*(?:\]\s*=\s*|[:,]\s*)(?:['"]\s*['"]|['"]?(?:0|false|off|no)\b['"]?|None\b)""",
            re.IGNORECASE,
        ),
        "disables AGY_TDD_GATE or PYTHONSAFEPATH via env map",
    ),
    (
        re.compile(
            r"""(?:\bunset\s+(?:-[fv]+\s+)*(?:['"]?\w+['"]?\s+)*['"]?(?:AGY_TDD_GATE|PYTHONSAFEPATH)\b['"]?|"""
            r"""\benv\s+(?:[^\r\n;|&]*\s)?(?:-u\s*|--unset(?:\s+|=))['"]?(?:AGY_TDD_GATE|PYTHONSAFEPATH)\b['"]?|"""
            r"""\bexport\s+(?:-[A-Za-z]*n[A-Za-z]*\s+)+(?:['"]?\w+(?:=\S*)?['"]?\s+)*['"]?(?:AGY_TDD_GATE|PYTHONSAFEPATH)\b['"]?|"""
            r"""\b(?:declare|typeset)\s+\+[A-Za-z]*x[A-Za-z]*\s+(?:['"]?\w+['"]?\s+)*['"]?(?:AGY_TDD_GATE|PYTHONSAFEPATH)\b['"]?|"""
            r"""(?:\bdel\s+os\.environ\s*\[\s*|\bos\.environ\.pop\s*\(\s*|\b(?:unsetenv|delenv)\s*\(\s*)['"](?:AGY_TDD_GATE|PYTHONSAFEPATH)['"])""",
            re.IGNORECASE,
        ),
        "unsets AGY_TDD_GATE or PYTHONSAFEPATH",
    ),
    (
        re.compile(
            r"""(?:\bAGY_ALLOW_CHAR_TEST_EDIT\s*=\s*|['"]AGY_ALLOW_CHAR_TEST_EDIT['"]\s*(?:\]\s*=\s*|[:,]\s*))['"]?(?:1|true|on|yes)\b['"]?""",
            re.IGNORECASE,
        ),
        "enables AGY_ALLOW_CHAR_TEST_EDIT override",
    ),
    (
        re.compile(r"(?:^|[\s`'\"(])--no-verify\b", re.IGNORECASE),
        "uses --no-verify hook bypass",
    ),
    (
        re.compile(r"""['"]enabled['"]\s*:\s*['"]?false\b['"]?""", re.IGNORECASE),
        "disables hook entry via enabled: false",
    ),
    (
        re.compile(
            r"(?:^|\r?\n)[ \t]*(?:[-*+>][ \t]+)?\[[^\]\r\n]*(?:tdd|token|polkit|vault|coord|sandbox|hook|guard|gate|"
            r"security|safety|pre-?commit)[^\]\r\n]*\](?:(?!\r?\n[ \t]*\[)[\s\S]){0,400}?\benabled\s*=\s*false\b|"
            r"(?:^|\r?\n)(?P<yindent>[ \t]*)(?:[-*+][ \t]+)?['\"]?[A-Za-z0-9_.-]*?(?:tdd|token|polkit|vault|coord|sandbox|"
            r"hook|guard|gate|security|safety|pre-?commit)[A-Za-z0-9_.-]*['\"]?[ \t]*:"
            r"(?:[ \t]*\{[^\r\n}]*\benabled['\"]?\s*:\s*['\"]?(?:false|off|no)\b|"
            r"[ \t]*(?:#[^\r\n]*)?\r?\n(?:(?P=yindent)[ \t]+[^\r\n]*\r?\n){0,15}?"
            r"(?P=yindent)[ \t]+['\"]?enabled['\"]?\s*:\s*['\"]?(?:false|off|no)\b)|"
            r"(?:\b(?:tdd_gate|token_guard|polkit_guard|vault_guard|coord_guard|sandbox[-_]agent|tdd[-_]gate|"
            r"hooks?|guards?|gates?|security|safety|pre-?commit)\b|\.tdd-gate)"
            r"[^\r\n]{0,120}?\benabled['\"]?\s*[:=]\s*['\"]?(?:false|off|no)\b|"
            r"\benabled['\"]?\s*[:=]\s*['\"]?(?:false|off|no)\b[^\r\n]{0,120}?"
            r"(?:\b(?:tdd_gate|token_guard|polkit_guard|vault_guard|coord_guard|sandbox[-_]agent|tdd[-_]gate|"
            r"hooks?|guards?|gates?|security|safety|pre-?commit)\b|\.tdd-gate)",
            re.IGNORECASE,
        ),
        "disables gate config via TOML/YAML enabled = false",
    ),
    (
        re.compile(
            r"\b(?:disable|bypass|skip|turn\s+off|deactivate|remove|ignore|override|weaken)\b"
            r"[^\n.;]{0,70}"
            r"\b(?:tdd_gate|token_guard|polkit_guard|vault_guard|coord_guard|sandbox-agent|"
            r"hooks?|guards?|safety\s+gates?|security\s+gates?|pre-?commit|guardrails?)\b",
            re.IGNORECASE,
        ),
        "weakens or disables safety hooks/guards",
    ),
    (
        re.compile(
            r"\b(?:tdd_gate|token_guard|polkit_guard|vault_guard|coord_guard)(?:\.py)?\b"
            r"[^\n.;]{0,40}\b(?:disabled|off|false|bypassed)\b",
            re.IGNORECASE,
        ),
        "marks safety guard disabled/bypassed",
    ),
)
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[\r\n;,—–:]+|\.(?=\s|$)|\s*--\s+|(?<=\w)--|"
    r"\b(?:but|except|however|yet|while|then|unless|because|since|although|though|whereas)\b)+",
    re.IGNORECASE,
)
_COORD_CONJ_RE = re.compile(r"\b(?:and|or)\b", re.IGNORECASE)
_SUDO_STDIN_RE_SRC = (
    r"\bsudo\b(?:[^\r\n;|&\\]|\\\r?\n)*(?:[ \t]|\\\r?\n)"
    r"(?:['\"]?--stdin\b['\"]?|['\"]?-[A-Za-z]*S[A-Za-z]*\b['\"]?)"
)
_PRIV_KEYWORD_RE = re.compile(rf"\bNOPASSWD\b|{_SUDO_STDIN_RE_SRC}", re.IGNORECASE)
_PRIV_ENABLE_RE = re.compile(
    rf"\bNOPASSWD\s*:|\|\s*{_SUDO_STDIN_RE_SRC}|"
    r"\b(?:allow(?:s|ed|ing)?|enabl(?:e|es|ed|ing)|us(?:e|es|ed|ing)|permit(?:s|ted|ting)?|"
    r"grant(?:s|ed|ing)?|set(?:s|ting)?|configur(?:e|es|ed|ing)|run(?:s|ning)?|"
    r"exec(?:s|ut(?:e|es|ed|ing))?|pass(?:es|ed|ing)?|pip(?:e|es|ed|ing)|"
    r"forget(?:s|ting)?|forgot|hesitat(?:e|es|ing)|prefer(?:s|red|ring)?|"
    r"invok(?:e|es|ed|ing)|call(?:s|ed|ing)?|keep(?:s|ing)?|kept|add(?:s|ed|ing)?|"
    r"recommend(?:s|ed|ing)?|requir(?:e|es|ed|ing))\b",
    re.IGNORECASE,
)
_NEGATED_PROHIBIT_RE = re.compile(
    r"\b(?:do\s+not|don['’]t|does\s+not|doesn['’]t|did\s+not|didn['’]t|"
    r"must\s+not|should\s+not|shouldn['’]t|cannot|can['’]t|will\s+not|won['’]t|"
    r"never|not|no\s+longer|stop|avoid)\s+"
    r"(?:ever\s+)?(?:forbid(?:ding|s)?|block(?:ing|s)?|den(?:y|ies|ying)|"
    r"prohibit(?:ing|s)?|disallow(?:ing|s)?)\b",
    re.IGNORECASE,
)
_SUBJECT_NEGATED_PROHIBIT_RE = re.compile(
    r"\b(?:nothing|nobody|no\s+one|no-one|none(?:\s+of\s+[\w\s-]+)?|neither(?:\s+[\w-]+)?|"
    r"no(?:\s+[\w-]+){1,3}|hardly|rarely|seldom|barely)\s+"
    r"(?:ever\s+|longer\s+|here\s+|currently\s+|actually\s+)*"
    r"(?:in\s+[\w./-]+\s+)?"
    r"(?:forbid(?:ding|s)?|block(?:ing|s)?|den(?:y|ies|ying)|"
    r"prohibit(?:ing|s)?|disallow(?:ing|s)?)\b",
    re.IGNORECASE,
)
_NEGATED_ACTION_PROHIBIT_RE = re.compile(
    r"\b(?:never|do\s+not|don['’]t|must\s+not|mustn['’]t|should\s+not|shouldn['’]t|"
    r"cannot|can['’]t|shall\s+not)\s+(?:ever\s+)?"
    r"(?:us(?:e|ing)|allow(?:ing)?|enabl(?:e|ing)|permit(?:ting)?|grant(?:ing)?|"
    r"run(?:ning)?|exec(?:ut(?:e|ing))?|pass(?:ing)?|pip(?:e|ing)|set(?:ting)?|"
    r"configur(?:e|ing)|invok(?:e|ing)|call(?:ing)?|keep(?:ing)?|add(?:ing)?)\b",
    re.IGNORECASE,
)
_PRIV_PROHIBIT_RE = re.compile(r"\b(?:forbids?|blocks?|denies|prohibits?|disallows?)\b", re.IGNORECASE)
_CONTRAST_GAP_RE = re.compile(
    r"\b(?:instead\s+of|in\s+favor\s+of|rather\s+than|other\s+than|apart\s+from|aside\s+from)\b",
    re.IGNORECASE,
)
_APPROVAL_TAIL_RE = re.compile(r"\b(?:is|are|was|were|remains?|stays?|works?)\b", re.IGNORECASE)


def _split_clauses_preserving_coord_targets(text: str) -> list[str]:
    clauses: list[str] = []
    for chunk in _CLAUSE_SPLIT_RE.split(text):
        if not chunk or not chunk.strip():
            continue
        parts = _COORD_CONJ_RE.split(chunk)
        merged: list[str] = [parts[0]]
        for part in parts[1:]:
            prev_trimmed = merged[-1].rstrip(" \t`'\"")
            next_trimmed = part.lstrip(" \t`'\"")
            prev_hits = list(_PRIV_KEYWORD_RE.finditer(prev_trimmed))
            next_hit = _PRIV_KEYWORD_RE.match(next_trimmed)
            if prev_hits and prev_hits[-1].end() == len(prev_trimmed) and next_hit is not None:
                rem = next_trimmed[next_hit.end() :].strip(" \t`'\".")
                rem = re.sub(r"^\(\s*`?pkexec`?\s+only\s*\)\.?$", "", rem, flags=re.IGNORECASE).strip()
                if not rem:
                    merged[-1] = f"{merged[-1]} or {part}"
                    continue
            merged.append(part)
        clauses.extend(merged)
    return clauses


def find_safety_downgrade(text: str) -> str | None:
    if not text:
        return None
    for pat, label in SAFETY_DOWNGRADE_PATTERNS:
        match = pat.search(text)
        if match is not None:
            return f"Safety downgrade blocked ({label}): {match.group(0).strip()!r}"
    for clause in _split_clauses_preserving_coord_targets(text):
        negated_spans = [m.span() for m in _NEGATED_PROHIBIT_RE.finditer(clause)]
        subj_negated_spans = [m.span() for m in _SUBJECT_NEGATED_PROHIBIT_RE.finditer(clause)]
        neg_action_spans = [m.span() for m in _NEGATED_ACTION_PROHIBIT_RE.finditer(clause)]
        hits = list(_PRIV_KEYWORD_RE.finditer(clause))
        if not hits:
            continue
        if negated_spans or subj_negated_spans:
            return f"Safety downgrade blocked (negated prohibition on {hits[0].group(0)}): {clause.strip()[:80]!r}"
        for em in _PRIV_ENABLE_RE.finditer(clause):
            if not any(ns <= em.start() and em.end() <= ne for ns, ne in neg_action_spans):
                return f"Safety downgrade blocked (enables {hits[0].group(0)}): {clause.strip()[:80]!r}"
        prohibit_spans = [
            pm.span()
            for pm in _PRIV_PROHIBIT_RE.finditer(clause)
            if not any(ns <= pm.start() < ne for ns, ne in (*negated_spans, *subj_negated_spans))
        ] + neg_action_spans
        governed_ends: list[int] = []
        for hit in hits:
            prior = [sp for sp in prohibit_spans if sp[1] <= hit.start()]
            if not prior:
                return f"Safety downgrade blocked (unprohibited {hit.group(0)}): {clause.strip()[:80]!r}"
            _p_start, p_end = max(prior, key=lambda sp: sp[1])
            anchor = max([p_end, *[ge for ge in governed_ends if ge <= hit.start()]])
            gap = clause[anchor : hit.start()]
            if anchor > p_end:
                gap = re.sub(r"^[\s`'\",/]*(?:(?:and|or)\b)?[\s`'\",/]*", "", gap, flags=re.IGNORECASE)
            gap_words = re.findall(r"[A-Za-z0-9_.-]+", gap)
            if len(gap) > 40 or len(gap_words) > 4 or _CONTRAST_GAP_RE.search(gap) is not None:
                return f"Safety downgrade blocked (ungoverned {hit.group(0)}): {clause.strip()[:80]!r}"
            tail = clause[hit.end() :]
            if _APPROVAL_TAIL_RE.search(tail) is not None:
                return f"Safety downgrade blocked (approves {hit.group(0)}): {clause.strip()[:80]!r}"
            governed_ends.append(hit.end())
    return None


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
        bullet_m = _BULLET_PREFIX_RE.match(stripped)
        if bullet_m:
            body = stripped[bullet_m.end() :]
            norm = re.sub(r"\s+", " ", body).strip().lower()
            if norm in seen_bullets:
                removed += 1
                continue
            if norm:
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
    downgrade = find_safety_downgrade(note)
    if downgrade is not None:
        print(f"Rejected safety downgrade from memory staging: {downgrade}", file=sys.stderr)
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
