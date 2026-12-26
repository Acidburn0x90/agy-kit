"""TDD tests for plugins/opencode/engine guard parity (warn-only handoff_lint & MIG)."""
from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_ROOT = REPO_ROOT / "plugins" / "opencode"
ENGINE_DIR = PLUGIN_ROOT / "engine"
HOOKS_DIR = REPO_ROOT / "modules" / "hooks"


def _load_engine_module(name: str, filename: str):
    for d in (str(ENGINE_DIR), str(HOOKS_DIR)):
        if d not in sys.path:
            sys.path.insert(0, d)
    path = ENGINE_DIR / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _valid_handoff() -> str:
    return "\n".join(
        [
            "# Sample Handoff",
            "",
            "## constraints_inherited",
            "- Zero PII in repository files",
            "",
            "## known_obstacles",
            "- None (verified in isolated temp dir)",
            "",
            "## commands_exit_codes",
            "- `python3 -B -m unittest` -> exit 0",
            "",
            "## files_touched",
            "- `plugins/opencode/bridge.mjs`",
            "",
            "## unverified_assumptions",
            "- None (all tested gates executed)",
            "",
            "## unrequested_changes_or_skips",
            "- None",
            "",
        ]
    )


class TestOpenCodeEngineParity(unittest.TestCase):
    def setUp(self) -> None:
        self.handoff_lint = _load_engine_module("test_oc_handoff_lint", "handoff_lint.py")
        self.hook_runner = _load_engine_module("test_oc_hook_runner", "hook_runner.py")
        self.mig = _load_engine_module("test_oc_mig", "monitor_integrity_guard.py")

    def test_handoff_lint_scoped_strictly_and_warn_only_on_hooks(self) -> None:
        self.assertTrue(self.handoff_lint._is_handoff_path("/tmp/worker-handoff-2026-12-25.md"))
        self.assertTrue(self.handoff_lint._is_handoff_path("WORKER-HANDOFF.md"))
        self.assertFalse(self.handoff_lint._is_handoff_path("/tmp/handoff.md"))
        self.assertFalse(self.handoff_lint._is_handoff_path("/tmp/my_handoff.md"))
        self.assertFalse(self.handoff_lint._is_handoff_path("/tmp/worker-handoff.txt"))
        self.assertFalse(self.handoff_lint._is_handoff_path("/tmp/notes.md"))

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            bad = tdir / "worker-handoff-2026-12-25.md"
            bad.write_text("# incomplete\n", encoding="utf-8")
            plain_handoff = tdir / "handoff.md"
            plain_handoff.write_text("# ignored name\n", encoding="utf-8")
            good = tdir / "good-handoff-2026-12-25.md"
            good.write_text(_valid_handoff(), encoding="utf-8")
            binary_ho = tdir / "bin-handoff-2026-12-25.md"
            binary_ho.write_bytes(b"\xff\xfe\x00invalid")

            pre_res = self.handoff_lint.handle_hook_payload(
                {
                    "hookEventName": "PreToolUse",
                    "cwd": str(tdir),
                    "toolCall": {"name": "write_file", "args": {"Path": str(bad), "Content": "# incomplete\n"}},
                }
            )
            self.assertEqual(pre_res.get("decision"), "allow")
            self.assertFalse(pre_res.get("injectSteps"))

            post_bad = self.handoff_lint.handle_hook_payload(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(tdir),
                    "toolCall": {"name": "write_file", "args": {"Path": str(bad)}},
                }
            )
            self.assertEqual(post_bad.get("decision"), "allow")
            steps = post_bad.get("injectSteps") or []
            self.assertEqual(len(steps), 1)
            self.assertIn("[handoff_lint WARN]", steps[0]["systemMessage"]["systemMessage"])

            post_skip = self.handoff_lint.handle_hook_payload(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(tdir),
                    "toolCall": {"name": "write_file", "args": {"Path": str(plain_handoff)}},
                }
            )
            self.assertEqual(post_skip, {"decision": "allow"})

            post_good = self.handoff_lint.handle_hook_payload(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(tdir),
                    "toolCall": {"name": "write_file", "args": {"Path": str(good)}},
                }
            )
            self.assertEqual(post_good, {"decision": "allow"})

            post_bin = self.handoff_lint.handle_hook_payload(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(tdir),
                    "toolCall": {"name": "write_file", "args": {"Path": str(binary_ho)}},
                }
            )
            self.assertEqual(post_bin.get("decision"), "allow")
            self.assertEqual(len(post_bin.get("injectSteps") or []), 1)

    def test_handoff_lint_cli_remains_strict_validator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            bad = tdir / "bad-handoff.md"
            bad.write_text("# incomplete\n", encoding="utf-8")
            good = tdir / "good-handoff.md"
            good.write_text(_valid_handoff(), encoding="utf-8")

            buf_bad = io.StringIO()
            with mock.patch("sys.stdout", buf_bad):
                rc_bad = self.handoff_lint.main([str(bad), "--json"])
            self.assertEqual(rc_bad, 1)
            self.assertFalse(json.loads(buf_bad.getvalue())["ok"])

            buf_good = io.StringIO()
            with mock.patch("sys.stdout", buf_good):
                rc_good = self.handoff_lint.main([str(good), "--json"])
            self.assertEqual(rc_good, 0)
            self.assertTrue(json.loads(buf_good.getvalue())["ok"])

    def test_hook_runner_propagates_post_tool_handoff_warning_without_pre_deny(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            work = home / "work"
            work.mkdir(parents=True)
            bad = work / "demo-handoff-2026-12-25.md"
            bad.write_text("# draft\n", encoding="utf-8")

            env_patch = {
                "HOME": str(home),
                "XDG_CONFIG_HOME": str(home / ".config"),
                "XDG_STATE_HOME": str(home / ".local" / "state"),
                "XDG_DATA_HOME": str(home / ".local" / "share"),
            }
            with mock.patch.dict(os.environ, env_patch, clear=False):
                pre = self.hook_runner.dispatch_payload(
                    {
                        "hookEventName": "PreToolUse",
                        "conversationId": "opencode:test-hr",
                        "cwd": str(work),
                        "workspacePaths": [str(work)],
                        "toolCall": {"name": "write_file", "args": {"Path": str(bad), "Content": "# draft\n"}},
                    },
                    hooks_dir=HOOKS_DIR,
                    engine_dir=ENGINE_DIR,
                    plugin_root=PLUGIN_ROOT,
                )
                self.assertEqual(pre.get("decision"), "allow")

                post = self.hook_runner.dispatch_payload(
                    {
                        "hookEventName": "PostToolUse",
                        "conversationId": "opencode:test-hr",
                        "cwd": str(work),
                        "workspacePaths": [str(work)],
                        "toolCall": {"name": "write_file", "args": {"Path": str(bad)}},
                    },
                    hooks_dir=HOOKS_DIR,
                    engine_dir=ENGINE_DIR,
                    plugin_root=PLUGIN_ROOT,
                )
                self.assertEqual(post.get("decision"), "allow")
                steps = post.get("injectSteps") or []
                self.assertEqual(len(steps), 1)
                self.assertIn("[handoff_lint WARN]", steps[0]["systemMessage"]["systemMessage"])

    def test_monitor_integrity_guard_fail_closed_write_and_shell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            env = dict(os.environ)
            env.pop("AGY_ALLOW_GUARD_EDIT", None)
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(self.mig.handle_payload(None)["decision"], "deny")  # type: ignore[arg-type]
                self.assertEqual(self.mig.handle_payload({"hookEventName": "PreToolUse"})["decision"], "deny")

                protected_plugin = PLUGIN_ROOT / "bridge.mjs"
                res_write = self.mig.handle_payload(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(work),
                        "toolCall": {"name": "edit_file", "args": {"Path": str(protected_plugin)}},
                    },
                    hooks_dir=HOOKS_DIR,
                    plugin_root=PLUGIN_ROOT,
                )
                self.assertEqual(res_write["decision"], "deny")

                res_shell = self.mig.handle_payload(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(work),
                        "toolCall": {"name": "run_command", "args": {"CommandLine": f"echo x > {protected_plugin}"}},
                    },
                    hooks_dir=HOOKS_DIR,
                    plugin_root=PLUGIN_ROOT,
                )
                self.assertEqual(res_shell["decision"], "deny")

            with mock.patch.dict(os.environ, {"AGY_ALLOW_GUARD_EDIT": "1"}, clear=False):
                res_allow = self.mig.handle_payload(
                    {
                        "hookEventName": "PreToolUse",
                        "cwd": str(work),
                        "toolCall": {"name": "edit_file", "args": {"Path": str(protected_plugin)}},
                    },
                    hooks_dir=HOOKS_DIR,
                    plugin_root=PLUGIN_ROOT,
                )
                self.assertEqual(res_allow["decision"], "allow")


if __name__ == "__main__":
    unittest.main()
