"""TDD tests for scripts/sync_docs.py repo-truth doc generation and drift gate."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "sync_docs.py"
TARGET_DOCS = ("README.md", "docs/SYSTEM-QUICKREF.md")


def _run_sync_docs(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT_PATH), "--repo-root", str(repo_root), *args],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _copy_repo_subset(dest: Path) -> None:
    shutil.copytree(
        REPO_ROOT,
        dest,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"),
    )


def _count_tests_via_loader(repo_root: Path) -> int:
    loader = unittest.TestLoader()
    suite = loader.discover(start_dir=str((repo_root / "tests").resolve()))
    assert not loader.errors, f"Unexpected discovery errors: {loader.errors}"

    def _walk(node: unittest.TestSuite | unittest.TestCase) -> int:
        if isinstance(node, unittest.TestSuite):
            return sum(_walk(child) for child in node)
        return 1

    return _walk(suite)


class TestSyncDocs(unittest.TestCase):
    def test_json_output_schema_and_real_counts(self) -> None:
        proc = _run_sync_docs(REPO_ROOT, "--json")
        self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
        payload = json.loads(proc.stdout)

        for key in ("skills", "hooks", "integrations", "profiles", "tests", "ci"):
            self.assertIn(key, payload, f"Missing top-level JSON key: {key}")

        expected_skills = sorted(p.parent.name for p in (REPO_ROOT / "modules" / "skills").glob("*/SKILL.md"))
        self.assertEqual(payload["skills"]["count"], len(expected_skills))
        self.assertEqual(payload["skills"]["items"], expected_skills)

        expected_hook_py = sorted(p.name for p in (REPO_ROOT / "modules" / "hooks").glob("*.py"))
        expected_hook_sh = sorted(p.name for p in (REPO_ROOT / "modules" / "hooks").glob("*.sh"))
        self.assertEqual(payload["hooks"]["count"], len(expected_hook_py))
        self.assertEqual(payload["hooks"]["files"], expected_hook_py)
        self.assertEqual(payload["hooks"]["shell_files"], expected_hook_sh)
        self.assertEqual(payload["hooks"]["total_files"], len(expected_hook_py) + len(expected_hook_sh))

        integ_dir = REPO_ROOT / "modules" / "integrations"
        expected_integ_py = sorted(p.name for p in integ_dir.glob("*.py"))
        expected_integ_tmpl = sorted(p.name for p in integ_dir.glob("*.toml.tmpl"))
        expected_timers = sorted(p.name for p in (integ_dir / "systemd").glob("*.timer"))
        expected_services = sorted(p.name for p in (integ_dir / "systemd").glob("*.service.tmpl"))
        self.assertEqual(payload["integrations"]["count"], len(expected_integ_py))
        self.assertEqual(payload["integrations"]["python_modules"], expected_integ_py)
        self.assertEqual(payload["integrations"]["templates"], expected_integ_tmpl)
        self.assertEqual(payload["integrations"]["systemd_timers"], expected_timers)
        self.assertEqual(payload["integrations"]["systemd_services"], expected_services)

        self.assertEqual(payload["profiles"]["count"], 4)
        self.assertEqual(payload["profiles"]["names"], ["minimal", "core", "research", "full"])

        expected_tests = _count_tests_via_loader(REPO_ROOT)
        self.assertEqual(payload["tests"]["count"], expected_tests)
        expected_test_files = sorted(p.name for p in (REPO_ROOT / "tests").glob("test_*.py"))
        self.assertEqual(payload["tests"]["files"], expected_test_files)

        ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertEqual(payload["ci"]["python_versions"], ["3.12", "3.13"])
        self.assertIn(f"ruff=={payload['ci']['ruff']}", ci_text)
        self.assertIn(f"pyyaml=={payload['ci']['pyyaml']}", ci_text)
        self.assertIn(f'ACTIONLINT_VERSION="{payload["ci"]["actionlint"]}"', ci_text)
        self.assertIn("ubuntu-24.04", payload["ci"]["runners"])
        self.assertTrue(payload["ci"]["actions"])

    def test_write_idempotency_and_preserves_outside_content(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp) / "repo"
            _copy_repo_subset(tmp_repo)

            readme = tmp_repo / "README.md"
            sentinel = "<!-- SENTINEL-OUTSIDE-AUTOGEN -->"
            readme.write_text(readme.read_text(encoding="utf-8") + f"\n{sentinel}\n", encoding="utf-8")

            # Corrupt one autogen block and confirm --write repairs it cleanly.
            readme_txt = readme.read_text(encoding="utf-8")
            corrupted, count = re.subn(
                r"(<!-- BEGIN:AUTOGEN:METRICS -->\n).*?(\n<!-- END:AUTOGEN:METRICS -->)",
                r"\1STALE CONTENT\2",
                readme_txt,
                count=1,
                flags=re.DOTALL,
            )
            self.assertEqual(count, 1, "Expected BEGIN/END:AUTOGEN:METRICS block in README.md")
            readme.write_text(corrupted, encoding="utf-8")

            first = _run_sync_docs(tmp_repo, "--write")
            self.assertEqual(first.returncode, 0, f"stderr: {first.stderr}")
            self.assertIn(sentinel, readme.read_text(encoding="utf-8"))
            self.assertNotIn("STALE CONTENT", readme.read_text(encoding="utf-8"))

            snap_after_first = {rel: (tmp_repo / rel).read_bytes() for rel in TARGET_DOCS}
            mtimes_after_first = {rel: (tmp_repo / rel).stat().st_mtime_ns for rel in TARGET_DOCS}

            second = _run_sync_docs(tmp_repo, "--write")
            self.assertEqual(second.returncode, 0, f"stderr: {second.stderr}")
            for rel in TARGET_DOCS:
                self.assertEqual((tmp_repo / rel).read_bytes(), snap_after_first[rel])
                self.assertEqual((tmp_repo / rel).stat().st_mtime_ns, mtimes_after_first[rel])

            check = _run_sync_docs(tmp_repo, "--check")
            self.assertEqual(check.returncode, 0, f"stderr: {check.stderr}")

            # Verify no __pycache__ directories were left behind.
            self.assertEqual(list(tmp_repo.rglob("__pycache__")), [])

    def test_check_passes_on_live_repo(self) -> None:
        proc = _run_sync_docs(REPO_ROOT, "--check")
        self.assertEqual(proc.returncode, 0, f"stdout: {proc.stdout}\nstderr: {proc.stderr}")

    def test_check_fails_with_clear_diff_on_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp) / "repo"
            _copy_repo_subset(tmp_repo)

            quickref = tmp_repo / "docs" / "SYSTEM-QUICKREF.md"
            original = quickref.read_text(encoding="utf-8")
            drifted, count = re.subn(
                r"(<!-- BEGIN:AUTOGEN:CI_TOOLCHAIN -->\n).*?(\n<!-- END:AUTOGEN:CI_TOOLCHAIN -->)",
                r"\1drifted-value-999\2",
                original,
                count=1,
                flags=re.DOTALL,
            )
            self.assertEqual(count, 1, "Expected BEGIN/END:AUTOGEN:CI_TOOLCHAIN block in docs/SYSTEM-QUICKREF.md")
            quickref.write_text(drifted, encoding="utf-8")

            proc = _run_sync_docs(tmp_repo, "--check")
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("docs/SYSTEM-QUICKREF.md", proc.stderr)
            self.assertIn("drifted-value-999", proc.stderr)
            self.assertIn("--- ", proc.stderr)
            self.assertIn("+++ ", proc.stderr)

    def test_check_rejects_malformed_and_unknown_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp) / "repo"
            _copy_repo_subset(tmp_repo)
            readme = tmp_repo / "README.md"
            base = readme.read_text(encoding="utf-8")

            cases = (
                ("unclosed", base + "\n<!-- BEGIN:AUTOGEN:METRICS -->\n", "unclosed"),
                (
                    "unknown",
                    base + "\n<!-- BEGIN:AUTOGEN:NO_SUCH_BLOCK -->\nfoo\n<!-- END:AUTOGEN:NO_SUCH_BLOCK -->\n",
                    "NO_SUCH_BLOCK",
                ),
                (
                    "mismatch",
                    base + "\n<!-- BEGIN:AUTOGEN:METRICS -->\n<!-- END:AUTOGEN:CI_TOOLCHAIN -->\n",
                    "mismatch",
                ),
            )
            for label, content, token in cases:
                with self.subTest(case=label):
                    readme.write_text(content, encoding="utf-8")
                    proc = _run_sync_docs(tmp_repo, "--check")
                    self.assertNotEqual(proc.returncode, 0)
                    self.assertIn(token.lower(), proc.stderr.lower())

    def test_generated_output_and_docs_are_zero_pii(self) -> None:
        from tests.test_no_pii_or_secrets import scan_text_for_pii_and_secrets

        json_proc = _run_sync_docs(REPO_ROOT, "--json")
        self.assertEqual(json_proc.returncode, 0, f"stderr: {json_proc.stderr}")
        self.assertEqual(
            scan_text_for_pii_and_secrets(json_proc.stdout, rel_path="sync_docs:--json"),
            [],
        )
        for rel in TARGET_DOCS:
            text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(scan_text_for_pii_and_secrets(text, rel_path=rel), [])


if __name__ == "__main__":
    unittest.main()
