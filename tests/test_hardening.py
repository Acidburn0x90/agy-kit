"""Regression tests for shell, sandbox, temp-file, and state-permission hardening."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "modules" / "hooks"
INTEGRATIONS_DIR = REPO_ROOT / "modules" / "integrations"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Failed to load module spec from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestScriptAndSandboxHardening(unittest.TestCase):
    def test_all_tracked_shell_scripts_use_strict_mode_and_safe_mktemp(self) -> None:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "*.sh"],
            capture_output=True,
            text=True,
            check=True,
        )
        sh_files = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        self.assertGreaterEqual(len(sh_files), 2, "Expected bootstrap.sh and session_start.sh")

        for rel in sh_files:
            path = REPO_ROOT / rel
            text = path.read_text(encoding="utf-8")
            self.assertIn(
                "set -euo pipefail",
                text,
                f"{rel} must enforce strict mode (set -euo pipefail)",
            )
            if "mktemp" in text:
                self.assertIn("trap ", text, f"{rel} uses mktemp without trap cleanup")
                self.assertIn("EXIT", text, f"{rel} trap must clean up on EXIT")

        # Execute session_start.sh in an isolated workspace with empty outputs -> must succeed cleanly
        with tempfile.TemporaryDirectory() as td:
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": td,
                "TMPDIR": td,
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            before = set(os.listdir(td))
            res = subprocess.run(
                ["bash", str(HOOKS_DIR / "session_start.sh")],
                input=json.dumps({"workspacePaths": [td]}),
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"session_start.sh failed: {res.stderr}")
            self.assertEqual(set(os.listdir(td)), before, "session_start.sh leaked temp files in TMPDIR")

    def test_sandbox_agent_bwrap_hardening_and_symlink_escape_detection(self) -> None:
        sa = _load_module("sandbox_agent_hardening", HOOKS_DIR / "sandbox_agent.py")
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "untrusted"
            repo.mkdir()
            outside = Path(td) / "outside_secret.txt"
            outside.write_text("do-not-read", encoding="utf-8")
            (repo / "AGENTS.md").symlink_to(outside)

            findings = sa.scan_repo_context(repo)
            kinds = {f["kind"] for f in findings}
            self.assertIn(
                "symlink_escape",
                kinds,
                f"Expected symlink_escape finding for escaping AGENTS.md symlink, got {findings}",
            )

            with mock.patch.object(shutil, "which", return_value="/usr/bin/bwrap"):
                argv = sa.build_bwrap_cmd(repo, ["python3", "--version"], allow_net=False)
            for required_flag in (
                "--die-with-parent",
                "--new-session",
                "--unshare-ipc",
                "--unshare-pid",
                "--unshare-uts",
                "--unshare-net",
                "--clearenv",
            ):
                self.assertIn(required_flag, argv, f"bwrap command missing required flag {required_flag}")
            self.assertIn("PYTHONSAFEPATH", argv)
            self.assertIn("PYTHONDONTWRITEBYTECODE", argv)

    def test_sensitive_state_files_enforced_0700_dir_and_0600_mode(self) -> None:
        cg = _load_module("coord_guard_hardening", HOOKS_DIR / "coord_guard.py")
        ta = _load_module("time_awareness_hardening", HOOKS_DIR / "time_awareness.py")
        rm = _load_module("route_model_hardening", HOOKS_DIR / "route_model.py")
        ab = _load_module("audit_baseline_hardening", INTEGRATIONS_DIR / "audit_baseline.py")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1. coord_guard SQLite DB permissions
            coord_db = root / "coord" / "coord.db"
            conn = cg._open_db(coord_db)
            conn.close()
            self.assertEqual(stat.S_IMODE(os.lstat(coord_db.parent).st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(os.lstat(coord_db).st_mode) & 0o077, 0)

            # 2. time_awareness SQLite DB permissions
            sessions_db = root / "time" / "sessions.db"
            tconn = ta._open_db(sessions_db)
            tconn.close()
            self.assertEqual(stat.S_IMODE(os.lstat(sessions_db.parent).st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(os.lstat(sessions_db).st_mode) & 0o077, 0)

            # 3. route_model fallback atomic JSON writer (without agy_core) uses mkstemp + 0600
            burn_json = root / "burn" / "state.json"
            with mock.patch.object(rm, "agy_core", None):
                rm._atomic_write_json(burn_json, {"ok": True}, mode=0o600)
            self.assertEqual(stat.S_IMODE(os.lstat(burn_json.parent).st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(os.lstat(burn_json).st_mode), 0o600)
            rm_src = (HOOKS_DIR / "route_model.py").read_text(encoding="utf-8")
            self.assertNotIn('f".tmp.{os.getpid()}"', rm_src)

            # 4. audit_baseline writes audit_history.jsonl with O_CREAT 0600 directly (no chmod race)
            env_patch = {
                "XDG_STATE_HOME": str(root / "state"),
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_BIN_HOME": str(root / "bin"),
            }
            with mock.patch.dict(os.environ, env_patch, clear=False):
                ab.run_baseline(write_baseline=True)
            hist = root / "state" / "agy-audit" / "audit_history.jsonl"
            self.assertTrue(hist.is_file())
            self.assertEqual(stat.S_IMODE(os.lstat(hist.parent).st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(os.lstat(hist).st_mode), 0o600)
            ab_src = (INTEGRATIONS_DIR / "audit_baseline.py").read_text(encoding="utf-8")
            self.assertIn("os.open(", ab_src)

    def test_stream_cap_spill_dir_rejects_symlink_and_foreign_owner(self) -> None:
        sc = _load_module("stream_cap_hardening", HOOKS_DIR / "stream_cap.py")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real_dir = root / "real"
            real_dir.mkdir()
            link_dir = root / "link"
            link_dir.symlink_to(real_dir)

            # Symlink spill directory must fail closed
            sw_link = sc._SpillWriter(enabled=True, spill_dir=link_dir, mem_threshold=16)
            for idx in range(20):
                sw_link.write_line(f"line-{idx}")
            self.assertIsNone(sw_link.finalize(truncated=True))

            # Directory owned by a different UID must fail closed
            owned_dir = root / "foreign"
            owned_dir.mkdir()
            real_lstat = os.lstat

            def _fake_lstat(p, *a, **kw):
                st = real_lstat(p, *a, **kw)
                if Path(p) == owned_dir:
                    vals = list(st)
                    vals[4] = os.geteuid() + 1  # st_uid != current euid
                    return os.stat_result(vals)
                return st

            with mock.patch("os.lstat", side_effect=_fake_lstat):
                sw_foreign = sc._SpillWriter(enabled=True, spill_dir=owned_dir, mem_threshold=16)
                for idx in range(20):
                    sw_foreign.write_line(f"line-{idx}")
                self.assertIsNone(sw_foreign.finalize(truncated=True))

    def test_installer_atomic_symlink_and_bin_shim_hardening(self) -> None:
        from agy_kit.installer import atomic_symlink, render_bin_shim_bytes

        shim = render_bin_shim_bytes(Path("/opt/agy/tool.py")).decode("utf-8")
        self.assertIn("set -eu\n", shim)
        self.assertIn("PYTHONDONTWRITEBYTECODE=1", shim)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t1 = root / "target1"
            t2 = root / "target2"
            t1.write_text("1", encoding="utf-8")
            t2.write_text("2", encoding="utf-8")
            link = root / "mybin"
            # Pre-create predictable PID temp name to verify atomic_symlink does NOT clobber it
            decoy = root / f".{link.name}.{os.getpid()}.tmplnk"
            decoy.write_text("keep-me", encoding="utf-8")

            atomic_symlink(t1, link)
            self.assertEqual(os.readlink(link), str(t1))
            atomic_symlink(t2, link)
            self.assertEqual(os.readlink(link), str(t2))
            self.assertTrue(decoy.is_file(), "atomic_symlink clobbered predictable PID-named sibling file")
            self.assertEqual(decoy.read_text(encoding="utf-8"), "keep-me")

    def test_coord_guard_shared_live_findings_channel(self) -> None:
        cg = _load_module("coord_guard_findings", HOOKS_DIR / "coord_guard.py")
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "coord" / "coord.db"
            now = 50_000.0
            created = cg.post_finding(
                db,
                summary="actionlint requires 40-char SHA pins",
                conv_id="sess-alpha-1",
                topic="ci",
                ttl_s=120.0,
                now=now,
            )
            self.assertEqual(created["topic"], "ci")
            self.assertEqual(stat.S_IMODE(os.lstat(db).st_mode), 0o600)

            cg.post_finding(
                db,
                summary="ephemeral finding",
                conv_id="sess-beta-2",
                topic="tmp",
                ttl_s=20.0,
                now=now,
            )
            self.assertEqual(len(cg.query_findings(db, now=now + 5.0)), 2)
            self.assertEqual(len(cg.query_findings(db, topic="ci", now=now + 5.0)), 1)
            self.assertEqual(len(cg.query_findings(db, now=now + 25.0)), 1)

            # Own finding is not echoed back; sibling finding is injected once on PreInvocation
            cg.post_finding(
                db,
                summary="self finding must not echo",
                conv_id="sess-reader",
                topic="self",
                ttl_s=120.0,
                now=now + 1.0,
            )
            out1 = cg.handle_hook({"hookEventName": "PreInvocation", "conversationId": "sess-reader"}, db_path=db, now=now + 2.0)
            msg = out1["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Live findings from sibling sessions:", msg)
            self.assertIn("40-char SHA pins", msg)
            self.assertNotIn("self finding must not echo", msg)

            out2 = cg.handle_hook({"hookEventName": "PreInvocation", "conversationId": "sess-reader"}, db_path=db, now=now + 3.0)
            self.assertEqual(out2, {})

            import io

            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc_post = cg.main(["--db", str(db), "--post-finding", "cli finding", "--topic", "ops", "--session", "sess-cli", "--ttl", "60", "--json"])
            self.assertEqual(rc_post, 0)
            self.assertEqual(json.loads(buf.getvalue())["topic"], "ops")


if __name__ == "__main__":
    unittest.main()
