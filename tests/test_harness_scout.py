#!/usr/bin/env python3
"""Unit tests for agy-kit XDG-clean harness_scout.py (agy-harness-scout)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "modules" / "hooks"
INTEGRATIONS_DIR = REPO_ROOT / "modules" / "integrations"
for _p in (HOOKS_DIR, INTEGRATIONS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from agy_core import ATLAS_REQUIRED_FRONTMATTER  # type: ignore


def _load_scout():
    import harness_scout  # type: ignore

    return harness_scout


def _make_synthetic_environment(root: Path, now: float) -> dict[str, Path]:
    brain = root / "brain"
    conv_recent = brain / "conv-recent-001" / ".system_generated" / "logs"
    conv_recent.mkdir(parents=True)
    conv_old = brain / "conv-old-999" / ".system_generated" / "logs"
    conv_old.mkdir(parents=True)

    steps: list[dict] = [
        {
            "step_index": 0,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-23T01:00:00Z",
            "input_tokens": 20000,
            "cache_read_tokens": 95000,
            "output_tokens": 500,
            "tool_calls": [
                {"name": "edit_file", "args": {"Path": '"/tmp/demo/app.py"'}},
            ],
        },
        {
            "step_index": 1,
            "type": "GENERIC",
            "status": "DONE",
            "created_at": "2026-12-23T01:00:01Z",
            "content": "Created At: 2026-12-23T01:00:00-05:00\nCompleted At: 2026-12-23T01:00:01-05:00\nMade 1 replacement in /tmp/demo/app.py",
        },
        {
            "step_index": 2,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-23T01:00:05Z",
            "input_tokens": 22000,
            "cache_read_tokens": 98000,
            "output_tokens": 400,
            "tool_calls": [
                {"name": "read_file", "args": {"Path": '"/tmp/demo/app.py"'}},
                {"name": "run_command", "args": {"CommandLine": '"pytest -v tests/"'}},
            ],
        },
        {
            "step_index": 3,
            "type": "GENERIC",
            "status": "DONE",
            "exit_code": "1",
            "created_at": "2026-12-23T01:00:50Z",
            "content": (
                "Created At: 2026-12-23T01:00:06-05:00\n"
                "Completed At: 2026-12-23T01:00:50-05:00\n"
                "The tool's output was truncated due to being too long.\n"
                "Command exited with code 1.\n\n"
                "Command output:\n[... Output truncated: showing 30 of 500 lines ...]"
            ),
        },
        {
            "step_index": 4,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-12-23T01:00:55Z",
            "input_tokens": 25000,
            "cache_read_tokens": 100000,
            "output_tokens": 450,
            "tool_calls": [
                {"name": "run_command", "args": {"CommandLine": '"pytest -v tests/"'}},
                {"name": "edit_file", "args": {"Path": '"/tmp/demo/other.py"'}},
            ],
        },
        {
            "step_index": 5,
            "type": "GENERIC",
            "status": "ERROR",
            "created_at": "2026-12-23T01:00:57Z",
            "content": (
                "Created At: 2026-12-23T01:00:56-05:00\n"
                "Completed At: 2026-12-23T01:00:57-05:00\n"
                "Encountered error in step execution: tool call denied by pre-tool hook: CROSS_SESSION_UNREAD_CONFLICT: session abc modified /tmp/demo/other.py"
            ),
        },
        {
            "step_index": 6,
            "type": "GENERIC",
            "status": "ERROR",
            "created_at": "2026-12-23T01:00:59Z",
            "content": (
                "Created At: 2026-12-23T01:00:58-05:00\n"
                "Completed At: 2026-12-23T01:00:59-05:00\n"
                "Encountered error in step execution: tool call denied by pre-tool hook: CROSS_SESSION_UNREAD_CONFLICT: session abc modified /tmp/demo/other.py"
            ),
        },
    ]
    for idx in range(7, 160):
        steps.append(
            {
                "step_index": idx,
                "type": "GENERIC",
                "status": "DONE",
                "created_at": "2026-12-23T01:01:00Z",
                "content": f"step {idx}",
            }
        )

    recent_file = conv_recent / "transcript.jsonl"
    recent_file.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
    os.utime(recent_file, (now - 60, now - 60))

    old_file = conv_old / "transcript.jsonl"
    old_file.write_text(
        json.dumps(
            {
                "step_index": 0,
                "type": "GENERIC",
                "status": "ERROR",
                "content": "Encountered error in step execution: OLD_ANCIENT_ERROR",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    os.utime(old_file, (now - 15 * 86400, now - 15 * 86400))

    sessions_db = root / "sessions.db"
    conn = sqlite3.connect(str(sessions_db))
    conn.execute(
        "CREATE TABLE sessions (conv_id TEXT PRIMARY KEY, start_ts REAL NOT NULL, last_ts REAL NOT NULL, turn_count INTEGER NOT NULL);"
    )
    conn.execute("INSERT INTO sessions VALUES (?, ?, ?, ?);", ("conv-recent-001", now - 3600, now - 60, 32))
    conn.execute("INSERT INTO sessions VALUES (?, ?, ?, ?);", ("conv-old-999", now - 20 * 86400, now - 19 * 86400, 99))
    conn.commit()
    conn.close()

    opencode_db = root / "opencode.db"
    oconn = sqlite3.connect(str(opencode_db))
    oconn.execute(
        """
        CREATE TABLE session_v2 (
            id TEXT PRIMARY KEY,
            title TEXT,
            tokens_input INTEGER,
            tokens_output INTEGER,
            tokens_cache_read INTEGER,
            time_created INTEGER,
            time_updated INTEGER
        );
        """
    )
    oconn.execute(
        """
        CREATE TABLE session_part (
            message_id TEXT,
            session_id TEXT,
            ordinal INTEGER,
            type TEXT,
            call_id TEXT,
            time_created INTEGER,
            time_updated INTEGER,
            data TEXT
        );
        """
    )
    now_ms = int(now * 1000)
    oconn.execute(
        "INSERT INTO session_v2 VALUES (?, ?, ?, ?, ?, ?, ?);",
        ("oc-sess-1", "heavy refactor", 80000, 12000, 250000, now_ms - 500000, now_ms - 10000),
    )
    parts = [
        (
            "m1",
            "oc-sess-1",
            0,
            "tool",
            "c1",
            now_ms - 40000,
            now_ms - 39000,
            json.dumps(
                {
                    "type": "tool",
                    "name": "edit",
                    "state": {"status": "completed", "input": {"filePath": "/tmp/demo/oc.py"}, "output": "ok"},
                }
            ),
        ),
        (
            "m2",
            "oc-sess-1",
            1,
            "tool",
            "c2",
            now_ms - 38000,
            now_ms - 37000,
            json.dumps(
                {
                    "type": "tool",
                    "name": "read",
                    "state": {"status": "completed", "input": {"filePath": "/tmp/demo/oc.py"}, "output": "lines"},
                }
            ),
        ),
        (
            "m3",
            "oc-sess-1",
            2,
            "tool",
            "c3",
            now_ms - 36000,
            now_ms - 35000,
            json.dumps(
                {
                    "type": "tool",
                    "name": "shell",
                    "state": {"status": "error", "input": {"command": "cargo test"}, "error": "exit code 101"},
                }
            ),
        ),
        (
            "m4",
            "oc-sess-1",
            3,
            "tool",
            "c4",
            now_ms - 34000,
            now_ms - 33000,
            json.dumps(
                {
                    "type": "tool",
                    "name": "shell",
                    "state": {
                        "status": "error",
                        "input": {"command": "cargo test"},
                        "error": "exit code 101",
                        "output": "[... Output truncated: 400 lines ...]",
                    },
                }
            ),
        ),
    ]
    oconn.executemany("INSERT INTO session_part VALUES (?, ?, ?, ?, ?, ?, ?, ?);", parts)
    oconn.commit()
    oconn.close()

    return {
        "brain": brain,
        "sessions_db": sessions_db,
        "opencode_db": opencode_db,
        "state_path": root / "state" / "watchlist_state.json",
        "proposals_path": root / "atlas" / "00-inbox" / "harness-scout-proposals.md",
    }


class TestHarnessScoutMirror(unittest.TestCase):
    def test_01_7d_trajectory_miner_detects_all_waste_patterns_and_respects_window(self) -> None:
        hs = _load_scout()
        now = 1798009000.0
        with tempfile.TemporaryDirectory() as td:
            env = _make_synthetic_environment(Path(td), now)
            res = hs.mine_trajectories(
                brain_dir=env["brain"],
                opencode_db=env["opencode_db"],
                sessions_db=env["sessions_db"],
                window_days=7,
                now=now,
            )
            self.assertEqual(res["agy_sessions_scanned"], 1)
            self.assertEqual(res["time_db_sessions_7d"], 1)
            self.assertEqual(res["time_db_turns_7d"], 32)
            self.assertGreaterEqual(res["post_edit_rereads"]["count"], 2)
            self.assertGreaterEqual(res["truncated_commands"]["count"], 2)
            self.assertGreaterEqual(res["repeated_commands"]["duplicate_runs"], 2)
            self.assertGreaterEqual(res["repeated_errors"]["repeated_signatures_count"], 1)
            all_sigs = " ".join(sig for sig, _ in res["repeated_errors"]["top_signatures"])
            self.assertNotIn("OLD_ANCIENT_ERROR", all_sigs)
            self.assertGreaterEqual(res["slow_turns_and_mega_sessions"]["slow_steps_count"], 1)
            self.assertGreaterEqual(res["slow_turns_and_mega_sessions"]["mega_sessions_count"], 1)

    def test_02_watchlist_etag_304_caching_change_detection_and_offline_fallback(self) -> None:
        hs = _load_scout()
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "agy-scout" / "watchlist_state.json"
            calls: list[tuple[str, str | None]] = []

            def fake_fetch_v1(url: str, etag: str | None) -> tuple[int, str | None, bytes]:
                calls.append((url, etag))
                if "huggingface/oppi" in url:
                    body = json.dumps([{"sha": "aaa111222333", "commit": {"message": "feat: head/tail", "committer": {"date": "2026-12-20T00:00:00Z"}}}]).encode()
                    return 200, '"etag-oppi-1"', body
                if "harness-leaderboard" in url:
                    body = json.dumps({
                        "id": "harness-hub/harness-leaderboard",
                        "sha": "bbcf178bf14cb53e5df831d46a869b758195ff68",
                        "lastModified": "2026-12-22T16:39:36.000Z",
                        "likes": 1015,
                        "runtime": {"stage": "RUNNING"},
                    }).encode()
                    return 200, '"etag-hf-1"', body
                if "anomalyco/opencode" in url:
                    body = json.dumps({"tag_name": "v2.6.7", "published_at": "2026-12-22T00:00:00Z", "html_url": "https://github.com/anomalyco/opencode/releases/tag/v2.6.7"}).encode()
                    return 200, '"etag-oc-1"', body
                return 200, '"etag-doc-1"', b"# Antigravity Docs v1\n"

            res1, state1 = hs.check_watchlist(
                state={},
                http_fetch=fake_fetch_v1,
                local_opencode_version="v2.6.3",
                now=1798009000.0,
            )
            hs.save_watchlist_state(state_path, state1)
            self.assertEqual(stat.S_IMODE(os.lstat(state_path).st_mode), 0o600)
            by_id1 = {item["id"]: item for item in res1}
            self.assertEqual(by_id1["huggingface/oppi"]["status"], "ok")
            self.assertFalse(by_id1["huggingface/oppi"]["changed"])
            self.assertTrue(by_id1["anomalyco/opencode"]["version_lag"])

            def fake_fetch_304(url: str, etag: str | None) -> tuple[int, str | None, bytes]:
                calls.append((url, etag))
                return (304, etag, b"") if etag else (404, None, b"")

            res2, state2 = hs.check_watchlist(
                state=hs.load_watchlist_state(state_path),
                http_fetch=fake_fetch_304,
                local_opencode_version="v2.6.7",
                now=1798009500.0,
            )
            self.assertTrue(any(e == '"etag-oppi-1"' for _, e in calls))
            for item in res2:
                self.assertFalse(item["changed"])

            def fake_fetch_v2(url: str, etag: str | None) -> tuple[int, str | None, bytes]:
                if "huggingface/oppi" in url:
                    body = json.dumps([{"sha": "bbb999888777", "commit": {"message": "feat: spillover v2", "committer": {"date": "2026-12-23T00:00:00Z"}}}]).encode()
                    return 200, '"etag-oppi-2"', body
                return 304, etag, b""

            res3, state3 = hs.check_watchlist(
                state=state2,
                http_fetch=fake_fetch_v2,
                local_opencode_version="v2.6.7",
                now=1798010000.0,
            )
            self.assertTrue({i["id"]: i for i in res3}["huggingface/oppi"]["changed"])

            def fake_fetch_offline(url: str, etag: str | None) -> tuple[int, str | None, bytes]:
                raise OSError("network unreachable")

            res4, state4 = hs.check_watchlist(
                state=state3,
                http_fetch=fake_fetch_offline,
                local_opencode_version="v2.6.7",
                now=1798010500.0,
            )
            for item in res4:
                self.assertEqual(item["status"], "offline")
                self.assertFalse(item["changed"])
            self.assertEqual(state4["items"]["huggingface/oppi"]["etag"], '"etag-oppi-2"')

    def test_03_dry_run_vs_run_atlas_frontmatter_and_notify_dedup(self) -> None:
        hs = _load_scout()
        now = 1798009000.0
        with tempfile.TemporaryDirectory() as td:
            env = _make_synthetic_environment(Path(td), now)
            sent_messages: list[tuple[str, str]] = []

            def fake_notify(title: str, message: str, **kwargs) -> dict:
                sent_messages.append((title, message))
                return {"sent": True}

            with mock.patch.object(hs, "ntfy_notify", side_effect=fake_notify):
                report_dry = hs.run_scout(
                    brain_dir=env["brain"],
                    opencode_db=env["opencode_db"],
                    sessions_db=env["sessions_db"],
                    state_path=env["state_path"],
                    proposals_path=env["proposals_path"],
                    dry_run=True,
                    notify=True,
                    offline=True,
                    now=now,
                )
            self.assertFalse(env["state_path"].exists())
            self.assertFalse(env["proposals_path"].exists())
            self.assertEqual(sent_messages, [])
            self.assertGreater(len(report_dry["proposals"]), 0)

            with mock.patch.object(hs, "ntfy_notify", side_effect=fake_notify):
                report_run1 = hs.run_scout(
                    brain_dir=env["brain"],
                    opencode_db=env["opencode_db"],
                    sessions_db=env["sessions_db"],
                    state_path=env["state_path"],
                    proposals_path=env["proposals_path"],
                    dry_run=False,
                    notify=True,
                    offline=True,
                    now=now,
                )
            self.assertTrue(env["state_path"].is_file())
            self.assertEqual(stat.S_IMODE(os.lstat(env["state_path"]).st_mode), 0o600)
            self.assertTrue(env["proposals_path"].is_file())
            self.assertEqual(len(sent_messages), 1)
            self.assertTrue(report_run1["notification"]["sent"])

            md = env["proposals_path"].read_text(encoding="utf-8")
            self.assertTrue(md.startswith("---\n"))
            fm_block = md.split("---\n", 2)[1]
            for req_key in ATLAS_REQUIRED_FRONTMATTER:
                self.assertIn(f"{req_key}:", fm_block)
            self.assertIn("layer: L3", fm_block)
            self.assertIn("prove-it", md)

            with mock.patch.object(hs, "ntfy_notify", side_effect=fake_notify):
                report_run2 = hs.run_scout(
                    brain_dir=env["brain"],
                    opencode_db=env["opencode_db"],
                    sessions_db=env["sessions_db"],
                    state_path=env["state_path"],
                    proposals_path=env["proposals_path"],
                    dry_run=False,
                    notify=True,
                    offline=True,
                    now=now + 60,
                )
            self.assertEqual(len(sent_messages), 1)
            self.assertFalse(report_run2["notification"]["sent"])

    def test_04_rg_exit_code_1_excluded_while_rg_exit_code_2_counted(self) -> None:
        hs = _load_scout()
        now = 1798009000.0
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conv_dir = root / "brain" / "conv-rg-001" / ".system_generated" / "logs"
            conv_dir.mkdir(parents=True)
            steps = [
                {"step_index": 0, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"rg -n nonexistent /tmp/src"'}}]},
                {"step_index": 1, "type": "GENERIC", "status": "DONE", "exit_code": "1", "content": "Command exited with code 1.\n\nCommand output:\n"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"rg --invalid-flag /tmp/src"'}}]},
                {"step_index": 3, "type": "GENERIC", "status": "DONE", "exit_code": "2", "content": "Command exited with code 2.\n\nCommand output:\nrg: err\n"},
                {"step_index": 4, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"rg -n foo /missing"'}}]},
                {"step_index": 5, "type": "GENERIC", "status": "DONE", "exit_code": "2", "content": "Command exited with code 2.\n\nCommand output:\nrg: IO error\n"},
            ]
            tpath = conv_dir / "transcript.jsonl"
            tpath.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
            os.utime(tpath, (now - 30, now - 30))

            res = hs.mine_trajectories(
                brain_dir=root / "brain",
                opencode_db=root / "missing-oc.db",
                sessions_db=root / "missing-time.db",
                window_days=7,
                now=now,
            )
            errs = res["repeated_errors"]
            self.assertEqual(errs["total_errors"], 2)
            self.assertEqual(errs["rg_no_match_exits"], 1)
            self.assertEqual(dict(errs["top_signatures"]).get("nonzero_exit:rg:rc=2"), 2)

    def test_05_hf_space_watchlist_ignores_likes_only_and_detects_new_sha(self) -> None:
        hs = _load_scout()

        def fetch_seed(url: str, etag: str | None) -> tuple[int, str | None, bytes]:
            if "harness-leaderboard" in url:
                body = json.dumps({
                    "id": "harness-hub/harness-leaderboard",
                    "sha": "1111222233334444",
                    "lastModified": "2026-12-22T16:00:00.000Z",
                    "likes": 1000,
                    "runtime": {"stage": "RUNNING"},
                }).encode()
                return 200, '"etag-hf-a"', body
            return 404, None, b""

        _, state1 = hs.check_watchlist(state={}, http_fetch=fetch_seed, local_opencode_version="v2.6.7", now=1798009000.0)

        def fetch_likes(url: str, etag: str | None) -> tuple[int, str | None, bytes]:
            if "harness-leaderboard" in url:
                body = json.dumps({
                    "id": "harness-hub/harness-leaderboard",
                    "sha": "1111222233334444",
                    "lastModified": "2026-12-22T16:00:00.000Z",
                    "likes": 1099,
                    "runtime": {"stage": "RUNNING"},
                }).encode()
                return 200, '"etag-hf-b"', body
            return 404, None, b""

        res2, state2 = hs.check_watchlist(state=state1, http_fetch=fetch_likes, local_opencode_version="v2.6.7", now=1798009100.0)
        self.assertFalse({i["id"]: i for i in res2}["harness-hub/harness-leaderboard"]["changed"])

        def fetch_new_sha(url: str, etag: str | None) -> tuple[int, str | None, bytes]:
            if "harness-leaderboard" in url:
                body = json.dumps({
                    "id": "harness-hub/harness-leaderboard",
                    "sha": "9999888877776666",
                    "lastModified": "2026-12-23T01:00:00.000Z",
                    "likes": 1100,
                    "runtime": {"stage": "RUNNING"},
                }).encode()
                return 200, '"etag-hf-c"', body
            return 404, None, b""

        res3, _ = hs.check_watchlist(state=state2, http_fetch=fetch_new_sha, local_opencode_version="v2.6.7", now=1798009200.0)
        self.assertTrue({i["id"]: i for i in res3}["harness-hub/harness-leaderboard"]["changed"])

    def test_06_cmd_head_strips_leading_env_assignments_and_env_prefix(self) -> None:
        hs = _load_scout()
        self.assertEqual(hs._extract_cmd_head("PYTHONDONTWRITEBYTECODE=1 python3 -B app.py"), "python3")
        self.assertEqual(hs._extract_cmd_head("env RUST_BACKTRACE=1 cargo test --workspace"), "cargo")
        self.assertEqual(hs._extract_cmd_head("/usr/bin/env -i FOO=bar pytest -q"), "pytest")
        self.assertTrue(hs._is_rg_no_match("LC_ALL=C rg pattern src/", "1"))

    def test_07_post_checkpoint_tail_mega_session_sizing(self) -> None:
        hs = _load_scout()
        now = 1798009600.0
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            brain = root / "brain"

            c_clean = brain / "conv-clean-compact" / ".system_generated" / "logs"
            c_clean.mkdir(parents=True)
            clean_steps: list[dict] = [
                {"step_index": i, "type": "PLANNER_RESPONSE", "input_tokens": 30000, "cache_read_tokens": 110000, "payload": "x" * 3000}
                for i in range(180)
            ]
            clean_steps.append({"step_index": 180, "type": "CHECKPOINT", "status": "DONE"})
            clean_steps.extend({"step_index": 181 + j, "type": "PLANNER_RESPONSE", "input_tokens": 5000, "cache_read_tokens": 12000} for j in range(4))
            p_clean = c_clean / "transcript.jsonl"
            p_clean.write_text("\n".join(json.dumps(s) for s in clean_steps) + "\n", encoding="utf-8")
            os.utime(p_clean, (now - 10, now - 10))

            c_regrown = brain / "conv-regrown-tail" / ".system_generated" / "logs"
            c_regrown.mkdir(parents=True)
            regrown_steps = [{"step_index": i, "type": "GENERIC", "content": "pre " + ("y" * 3000)} for i in range(170)]
            regrown_steps.append({"step_index": 170, "type": "CHECKPOINT", "status": "DONE"})
            regrown_steps.extend({"step_index": 171 + j, "type": "GENERIC", "content": f"post {j}"} for j in range(160))
            p_regrown = c_regrown / "transcript.jsonl"
            p_regrown.write_text("\n".join(json.dumps(s) for s in regrown_steps) + "\n", encoding="utf-8")
            os.utime(p_regrown, (now - 10, now - 10))

            res = hs.mine_trajectories(
                brain_dir=brain,
                opencode_db=root / "missing-oc.db",
                sessions_db=root / "missing-time.db",
                window_days=7,
                now=now,
            )
            mega_by_id = {m["session_id"]: m for m in res["slow_turns_and_mega_sessions"]["mega_sessions"]}
            self.assertNotIn("conv-clean-c", mega_by_id)
            self.assertIn("conv-regrown", mega_by_id)
            self.assertEqual(mega_by_id["conv-regrown"]["steps"], 160)

    def test_08_venv_python_error_signature_grouping(self) -> None:
        hs = _load_scout()
        self.assertEqual(
            hs._extract_error_cmd_label(
                "PYTHONPATH=/home/sandbox/projects/demo "
                "/home/sandbox/.gemini/antigravity/plugin_data/demo/venv/bin/python -B -m pkg.build_part"
            ),
            "venv:python:pkg.build_part",
        )
        self.assertEqual(
            hs._extract_error_cmd_label("/opt/tools/.venv/bin/python3 scripts/render_views.py --fast"),
            "venv:python:render_views.py",
        )
        self.assertEqual(
            hs._extract_error_cmd_label(
                '"PYTHONDONTWRITEBYTECODE=1 /home/sandbox/plugin_data/demo/venv/bin/python - <<\'EOF\'\nprint(1)'
            ),
            "venv:python:stdin",
        )

    def test_09_exit_code_zero_and_self_echo_not_counted_as_error(self) -> None:
        hs = _load_scout()
        now = 1798009800.0
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            conv_dir = root / "brain" / "conv-self-echo" / ".system_generated" / "logs"
            conv_dir.mkdir(parents=True)
            steps = [
                {"step_index": 0, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"coredumpctl info 1234"'}}]},
                {"step_index": 1, "type": "GENERIC", "status": "DONE", "exit_code": "0", "content": "Command output:\n50: Command exited with code 139.\n"},
                {"step_index": 2, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"ldd /usr/bin/python3"'}}]},
                {"step_index": 3, "type": "GENERIC", "status": "DONE", "exit_code": 0, "content": "Command exited with code 139.\n"},
                {"step_index": 4, "type": "GENERIC", "status": "DONE", "content": "Created At: 2026-12-23T02:00:02-05:00\nCompleted At: 2026-12-23T02:00:03-05:00\nShowing lines 50-66 of 66\n50: 167:   Command exited with code 139.\n"},
                {"step_index": 5, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"python3 crash.py"'}}]},
                {"step_index": 6, "type": "GENERIC", "status": "DONE", "content": "Created At: 2026-12-23T02:00:06-05:00\nCompleted At: 2026-12-23T02:00:07-05:00\nCommand exited with code 139.\n\nCommand output:\nSegmentation fault\n"},
                {"step_index": 7, "type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": '"python3 crash.py"'}}]},
                {"step_index": 8, "type": "GENERIC", "status": "DONE", "content": "Created At: 2026-12-23T02:00:08-05:00\nCompleted At: 2026-12-23T02:00:09-05:00\nCommand exited with code 139.\n\nCommand output:\nSegmentation fault\n"},
            ]
            tpath = conv_dir / "transcript.jsonl"
            tpath.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
            os.utime(tpath, (now - 10, now - 10))

            res = hs.mine_trajectories(
                brain_dir=root / "brain",
                opencode_db=root / "missing-oc.db",
                sessions_db=root / "missing-time.db",
                window_days=7,
                now=now,
            )
            errs = res["repeated_errors"]
            self.assertEqual(errs["total_errors"], 2)
            self.assertEqual(dict(errs["top_signatures"]), {"nonzero_exit:python3:rc=139": 2})

    def test_10_xdg_default_paths_resolve_without_hardcoded_home(self) -> None:
        hs = _load_scout()
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            env_patch = {
                "HOME": str(base / "home"),
                "XDG_CONFIG_HOME": str(base / "cfg"),
                "XDG_DATA_HOME": str(base / "data"),
                "XDG_STATE_HOME": str(base / "state"),
                "XDG_BIN_HOME": str(base / "bin"),
            }
            with mock.patch.dict(os.environ, env_patch, clear=False):
                os.environ.pop("AGY_ATLAS_DIR", None)
                os.environ.pop("AGY_BRAIN_DIR", None)
                self.assertEqual(hs._default_brain_dir(), base / "home" / ".gemini" / "antigravity" / "brain")
                self.assertEqual(hs._default_opencode_db(), base / "data" / "opencode" / "opencode.db")
                self.assertEqual(hs._default_sessions_db(), base / "state" / "agy-time" / "sessions.db")
                self.assertEqual(hs._default_state_path(), base / "state" / "agy-scout" / "watchlist_state.json")
                self.assertEqual(
                    hs._default_proposals_path(),
                    base / "data" / "atlas" / "00-inbox" / "harness-scout-proposals.md",
                )
                self.assertEqual(hs._default_notify_bin(), base / "bin" / "agy-notify")


if __name__ == "__main__":
    unittest.main()
