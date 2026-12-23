#!/usr/bin/env python3
"""Pipes and caps terminal output to N lines (1/3 head + 2/3 tail) while stripping ANSI codes,
collapsing carriage-return spinners, deduplicating repeated lines, preserving errors, and
spilling full cleaned output to /tmp/agy-output/run-<pid>-<ts>.log when truncated.

Usage:
  command | stream_cap.py [-n lines] [--mode auto|git|test|log] [--raw] [--stats] [--no-spill]
  stream_cap.py [-n lines] [--mode auto|git|test|log] [--no-spill] --exec -- <cmd...>
"""
from __future__ import annotations

import argparse
from collections import deque
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
from typing import Iterable, TextIO

sys.dont_write_bytecode = True

DEFAULT_SPILL_DIR = Path(tempfile.gettempdir()) / "agy-output"
SPILL_MAX_AGE_S = 24 * 3600
SPILL_MAX_FILES = 50

ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\s*")
TEST_PASS_RE = re.compile(r"(?:\bPASSED\b|\bpassed\b.*\[|\.\.\.\s*ok\s*$|^\s*test\s+\S+\s+\.\.\.\s+ok)")
TEST_FAIL_RE = re.compile(r"(?:\bFAILED\b|\bERROR\b|AssertionError|FAILURES|ERRORS|panic:|panicked at|Traceback|^\s*E\s+|^>\s+|^===+)")
TEST_SUMMARY_RE = re.compile(r"(?:^=+\s*.*\s*=+$|^FAILED\s*\(|^test result:|^\d+\s+passed|^\d+\s+failed)")


def split_head_tail(max_lines: int) -> tuple[int, int]:
    """Split display budget into 1/3 head + 2/3 tail lines."""
    budget = max(1, int(max_lines))
    if budget == 1:
        return 1, 0
    head_n = max(1, budget // 3)
    tail_n = budget - head_n
    return head_n, tail_n


def _resolve_spill_dir(explicit: Path | None = None) -> Path:
    if explicit is not None:
        return explicit
    env = os.environ.get("AGY_STREAM_CAP_SPILL_DIR", "").strip()
    if env:
        return Path(env)
    return DEFAULT_SPILL_DIR


def prune_spill_dir(
    spill_dir: Path,
    *,
    keep: Path | None = None,
    max_age_s: float = SPILL_MAX_AGE_S,
    max_files: int = SPILL_MAX_FILES,
    now: float | None = None,
) -> int:
    """Prune spillover logs older than max_age_s and enforce newest max_files cap."""
    removed = 0
    ts_now = time.time() if now is None else float(now)
    keep_name = keep.name if keep is not None else None
    try:
        entries = list(spill_dir.iterdir())
    except OSError:
        return 0

    survivors: list[tuple[int, str, Path]] = []
    for entry in entries:
        name = entry.name
        if not (name.startswith("run-") and name.endswith(".log")):
            continue
        try:
            st = os.lstat(entry)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if name != keep_name and (ts_now - st.st_mtime) > max_age_s:
            try:
                entry.unlink()
                removed += 1
            except OSError:
                pass
            continue
        survivors.append((st.st_mtime_ns, name, entry))

    if len(survivors) > max_files:
        survivors.sort(key=lambda item: (item[0], item[1]), reverse=True)
        keep_set: set[str] = set()
        if keep_name and any(s[1] == keep_name for s in survivors):
            keep_set.add(keep_name)
        for _, name, _ in survivors:
            if len(keep_set) >= max_files:
                break
            keep_set.add(name)
        for _, name, path in survivors:
            if name not in keep_set:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
    return removed


class _SpillWriter:
    """Streams full cleaned output in O(max_lines) memory, only persisting on truncation."""

    def __init__(self, *, enabled: bool, spill_dir: Path, mem_threshold: int) -> None:
        self._enabled = enabled
        self._dir = spill_dir
        self._mem_threshold = max(16, mem_threshold)
        self._buf: list[str] = []
        self._fh: TextIO | None = None
        self._path: Path | None = None
        self._failed = False

    def _open_file(self) -> None:
        if self._fh is not None or self._failed:
            return
        try:
            self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            dir_st = os.lstat(self._dir)
            if not stat.S_ISDIR(dir_st.st_mode) or dir_st.st_uid != os.geteuid():
                self._failed = True
                return
            try:
                os.chmod(self._dir, 0o700)
            except OSError:
                pass
            pid = os.getpid()
            ts_ms = int(time.time() * 1000)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd: int | None = None
            target: Path | None = None
            for offset in range(100):
                candidate = self._dir / f"run-{pid}-{ts_ms + offset}.log"
                try:
                    fd = os.open(str(candidate), flags, 0o600)
                    target = candidate
                    break
                except FileExistsError:
                    continue
            if fd is None or target is None:
                self._failed = True
                return
            os.fchmod(fd, 0o600)
            self._fh = os.fdopen(fd, "w", encoding="utf-8", errors="replace")
            self._path = target
            if self._buf:
                for ln in self._buf:
                    self._fh.write(ln)
                    self._fh.write("\n")
                self._buf.clear()
        except OSError:
            self._failed = True
            self._buf.clear()

    def write_line(self, cleaned: str) -> None:
        if not self._enabled or self._failed:
            return
        if self._fh is not None:
            try:
                self._fh.write(cleaned)
                self._fh.write("\n")
            except OSError:
                self._failed = True
            return
        self._buf.append(cleaned)
        if len(self._buf) >= self._mem_threshold:
            self._open_file()

    def finalize(self, *, truncated: bool) -> Path | None:
        if not self._enabled or self._failed:
            self._close_and_unlink()
            self._buf.clear()
            return None
        if not truncated:
            self._close_and_unlink()
            self._buf.clear()
            return None
        if self._fh is None:
            self._open_file()
        if self._fh is None or self._path is None:
            self._buf.clear()
            return None
        try:
            self._fh.flush()
            self._fh.close()
        except OSError:
            pass
        finally:
            self._fh = None
        prune_spill_dir(self._dir, keep=self._path)
        return self._path

    def _close_and_unlink(self) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        if self._path is not None:
            try:
                self._path.unlink()
            except OSError:
                pass
            self._path = None


def clean_line(raw_line: str, *, raw_mode: bool = False) -> str:
    s = raw_line.rstrip("\n")
    if raw_mode:
        return s.rstrip("\r")
    if "\r" in s:
        parts = [p for p in s.split("\r") if p]
        s = parts[-1] if parts else ""
    return ANSI_RE.sub("", s)


def detect_mode(lines: list[str]) -> str:
    sample = "\n".join(lines[:40])
    if "test session starts" in sample or "running " in sample and "test" in sample.lower() or any(TEST_PASS_RE.search(ln) for ln in lines[:40]):
        return "test"
    if sample.startswith("commit ") or sample.startswith("diff --git "):
        return "git"
    return "log"


def compress_test_lines(cleaned: list[str]) -> list[str]:
    out: list[str] = []
    pass_count = 0
    in_fail_block = False

    def _flush_pass() -> None:
        nonlocal pass_count
        if pass_count > 0:
            out.append(f"[... {pass_count} passing test line(s) collapsed ...]")
            pass_count = 0

    for idx, ln in enumerate(cleaned):
        if idx < 5 or TEST_SUMMARY_RE.search(ln):
            _flush_pass()
            in_fail_block = "FAILURES" in ln or "ERRORS" in ln
            out.append(ln)
            continue
        if TEST_FAIL_RE.search(ln):
            _flush_pass()
            in_fail_block = True
            out.append(ln)
            continue
        if in_fail_block:
            if not ln.strip():
                in_fail_block = False
            out.append(ln)
            continue
        if TEST_PASS_RE.search(ln) or not ln.strip():
            pass_count += 1
            continue
        _flush_pass()
        out.append(ln)
    _flush_pass()
    return out


def compress_git_lines(cleaned: list[str], max_lines: int) -> list[str]:
    if len(cleaned) <= max_lines:
        return cleaned
    out: list[str] = []
    for ln in cleaned:
        if ln.startswith(("commit ", "Author:", "Date:", "diff --git ", "@@ ", "+", "-", "--- ", "+++ ")) or ln.strip().startswith(("feat", "fix", "chore", "refactor", "docs", "test")):
            out.append(ln)
        elif ln.strip() == "":
            continue
        elif len(out) < max_lines // 2:
            out.append(ln)
    return out or cleaned


def compress_lines(raw_lines: list[str], *, raw_mode: bool = False, mode: str = "auto", max_lines: int = 30) -> list[str]:
    cleaned = [clean_line(ln, raw_mode=raw_mode) for ln in raw_lines]
    if raw_mode:
        return cleaned

    resolved = detect_mode(cleaned) if mode == "auto" else mode
    if resolved == "test":
        return compress_test_lines(cleaned)
    if resolved == "git":
        return compress_git_lines(cleaned, max_lines)

    out: list[str] = []
    prev_norm: str | None = None
    prev_raw: str | None = None
    repeat_count = 0

    def _flush() -> None:
        nonlocal repeat_count
        if prev_raw is None:
            return
        if repeat_count > 1:
            out.append(f"{prev_raw}  [×{repeat_count} repeated]")
        else:
            out.append(prev_raw)
        repeat_count = 0

    for ln in cleaned:
        norm = TS_PREFIX_RE.sub("", ln).strip()
        if prev_norm is not None and norm == prev_norm and norm != "":
            repeat_count += 1
            continue
        _flush()
        prev_norm = norm
        prev_raw = ln
        repeat_count = 1
    _flush()
    return out


_ERROR_KEYWORDS = ("error:", "exception", "failed", "fatal:", "panic:", "traceback", "assertionerror")


def stream_lines(
    raw_iter: Iterable[str],
    *,
    raw_mode: bool = False,
    mode: str = "auto",
    max_lines: int = 30,
    spill: bool = True,
    spill_dir: Path | None = None,
) -> tuple[list[str], deque[str], deque[str], int, int, int, Path | None]:
    """Stream and cap lines in O(max_lines) memory using a 1/3 head + 2/3 tail window.

    Returns (head_shown, tail_shown, error_lines, raw_count, raw_bytes, compressed_count, spill_path).
    """
    budget = max(1, int(max_lines))
    head_n, tail_n = split_head_tail(budget)
    head: list[str] = []
    tail: deque[str] = deque(maxlen=tail_n)
    error_lines: deque[str] = deque(maxlen=10)
    raw_count = 0
    raw_bytes = 0
    compressed_count = 0

    spiller = _SpillWriter(
        enabled=spill,
        spill_dir=_resolve_spill_dir(spill_dir),
        mem_threshold=max(budget * 2, 128),
    )

    def _emit(line: str) -> None:
        nonlocal compressed_count
        compressed_count += 1
        if len(head) < head_n:
            head.append(line)
        elif tail_n > 0:
            tail.append(line)
        low = line.lower()
        if any(err_kw in low for err_kw in _ERROR_KEYWORDS):
            error_lines.append(line)

    resolved: str | None = "raw" if raw_mode else (None if mode == "auto" else mode)
    auto_buf: list[str] = []

    # Test-mode state
    test_idx = 0
    pass_count = 0
    in_fail_block = False

    def _flush_pass() -> None:
        nonlocal pass_count
        if pass_count > 0:
            _emit(f"[... {pass_count} passing test line(s) collapsed ...]")
            pass_count = 0

    def _feed_test(ln: str) -> None:
        nonlocal test_idx, pass_count, in_fail_block
        idx = test_idx
        test_idx += 1
        if idx < 5 or TEST_SUMMARY_RE.search(ln):
            _flush_pass()
            in_fail_block = "FAILURES" in ln or "ERRORS" in ln
            _emit(ln)
            return
        if TEST_FAIL_RE.search(ln):
            _flush_pass()
            in_fail_block = True
            _emit(ln)
            return
        if in_fail_block:
            if not ln.strip():
                in_fail_block = False
            _emit(ln)
            return
        if TEST_PASS_RE.search(ln) or not ln.strip():
            pass_count += 1
            return
        _flush_pass()
        _emit(ln)

    # Git-mode state: buffer up to budget; if exceeded, switch to filtered streaming.
    git_buf: list[str] = []
    git_overflow = False
    git_emitted = 0

    def _emit_git_filtered(ln: str) -> None:
        nonlocal git_emitted
        if ln.startswith(("commit ", "Author:", "Date:", "diff --git ", "@@ ", "+", "-", "--- ", "+++ ")) or ln.strip().startswith(("feat", "fix", "chore", "refactor", "docs", "test")):
            git_emitted += 1
            _emit(ln)
        elif ln.strip() == "":
            return
        elif git_emitted < budget // 2:
            git_emitted += 1
            _emit(ln)

    def _feed_git(ln: str) -> None:
        nonlocal git_overflow
        if not git_overflow:
            if len(git_buf) < budget:
                git_buf.append(ln)
                return
            git_overflow = True
            for buffered in git_buf:
                _emit_git_filtered(buffered)
            git_buf.clear()
        _emit_git_filtered(ln)

    # Log-mode dedup state
    prev_norm: str | None = None
    prev_raw: str | None = None
    repeat_count = 0

    def _flush_log() -> None:
        nonlocal repeat_count, prev_raw
        if prev_raw is None:
            return
        if repeat_count > 1:
            _emit(f"{prev_raw}  [×{repeat_count} repeated]")
        else:
            _emit(prev_raw)
        repeat_count = 0
        prev_raw = None

    def _feed_log(ln: str) -> None:
        nonlocal prev_norm, prev_raw, repeat_count
        norm = TS_PREFIX_RE.sub("", ln).strip()
        if prev_norm is not None and norm == prev_norm and norm != "":
            repeat_count += 1
            return
        _flush_log()
        prev_norm = norm
        prev_raw = ln
        repeat_count = 1

    def _dispatch(ln: str) -> None:
        if resolved == "raw":
            _emit(ln)
        elif resolved == "test":
            _feed_test(ln)
        elif resolved == "git":
            _feed_git(ln)
        else:
            _feed_log(ln)

    for raw_ln in raw_iter:
        raw_count += 1
        raw_bytes += len(raw_ln.encode("utf-8", errors="replace"))
        cleaned = clean_line(raw_ln, raw_mode=raw_mode)
        spiller.write_line(cleaned)
        if resolved is None:
            auto_buf.append(cleaned)
            if len(auto_buf) >= 40:
                resolved = detect_mode(auto_buf)
                for buffered in auto_buf:
                    _dispatch(buffered)
                auto_buf.clear()
        else:
            _dispatch(cleaned)

    if resolved is None:
        resolved = detect_mode(auto_buf)
        for buffered in auto_buf:
            _dispatch(buffered)
        auto_buf.clear()

    if resolved == "test":
        _flush_pass()
    elif resolved == "git" and not git_overflow:
        for buffered in git_buf:
            _emit(buffered)
        git_buf.clear()
    elif resolved == "log":
        _flush_log()

    truncated = compressed_count > budget
    spill_path = spiller.finalize(truncated=truncated)
    return head, tail, error_lines, raw_count, raw_bytes, compressed_count, spill_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Cap streamed output lines (1/3 head + 2/3 tail) while compressing noise and preserving errors.")
    parser.add_argument("-n", "--lines", type=int, default=30, help="Maximum lines to display (default: 30)")
    parser.add_argument("--mode", choices=("auto", "git", "test", "log"), default="auto", help="Compression mode (default: auto)")
    parser.add_argument("--raw", action="store_true", help="Disable ANSI stripping and repeated-line deduplication")
    parser.add_argument("--stats", action="store_true", help="Print compression stats to stderr")
    parser.add_argument("--no-spill", action="store_true", help="Disable spillover log file creation on truncation")

    argv = sys.argv[1:]
    exec_cmd: list[str] | None = None
    if "--exec" in argv:
        idx = argv.index("--exec")
        exec_cmd = argv[idx + 1 :]
        if exec_cmd and exec_cmd[0] == "--":
            exec_cmd = exec_cmd[1:]
        argv = argv[:idx]

    args = parser.parse_args(argv)
    budget = max(1, int(args.lines))

    child_rc = 0
    if exec_cmd is not None:
        if not exec_cmd:
            print("stream-cap: --exec requires a command", file=sys.stderr)
            return 2
        proc = subprocess.Popen(exec_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        if proc.stdout is None:
            print("stream-cap: subprocess stdout pipe unavailable", file=sys.stderr)
            return 2
        head, tail, error_lines, raw_count, raw_bytes, compressed_count, spill_path = stream_lines(
            proc.stdout, raw_mode=args.raw, mode=args.mode, max_lines=budget, spill=not args.no_spill
        )
        child_rc = proc.wait()
    else:
        head, tail, error_lines, raw_count, raw_bytes, compressed_count, spill_path = stream_lines(
            sys.stdin, raw_mode=args.raw, mode=args.mode, max_lines=budget, spill=not args.no_spill
        )

    tail_list = list(tail)
    truncated = compressed_count > budget

    for ln in head:
        print(ln)

    if truncated:
        omitted = max(0, compressed_count - len(head) - len(tail_list))
        print(
            f"\n[... Output truncated: omitted {omitted} of {compressed_count} compressed lines "
            f"({raw_count} raw; showing {len(head)} head + {len(tail_list)} tail) ...]"
        )
        if spill_path is not None:
            print(f"[... Full cleaned output saved to: {spill_path} ...]")
            print(f"[... Inspect with: rg -n PATTERN {spill_path} | sed -n 'START,ENDp' {spill_path} ...]\n")
        else:
            print("")

    for ln in tail_list:
        print(ln)

    if error_lines and truncated:
        visible = set(head) | set(tail_list)
        omitted_errors = [err for err in error_lines if err not in visible]
        if omitted_errors:
            print("\n--- Key Errors / Traceback Highlights ---")
            for err in omitted_errors:
                print(f"  ! {err}")

    if args.stats:
        shown_lines = head + tail_list
        out_bytes = sum(len(x.encode("utf-8", errors="replace")) for x in shown_lines)
        ratio = (1.0 - (out_bytes / raw_bytes)) * 100.0 if raw_bytes > 0 else 0.0
        print(
            f"[stream-cap] raw={raw_count}L/{raw_bytes}B -> compressed={compressed_count}L -> shown={len(shown_lines)}L/{out_bytes}B ({ratio:.1f}% saved)",
            file=sys.stderr,
        )
    return child_rc


if __name__ == "__main__":
    raise SystemExit(main())
