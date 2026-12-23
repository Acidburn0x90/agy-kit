"""GitHub Actions workflow syntax, expression-context, and README badge gates.

Prevents 0-second GitHub Actions workflow parse failures such as referencing
disallowed contexts (e.g. `secrets.*`) inside job-level or step-level `if:`
conditionals, verifies `release.yml` only triggers on `v*` tags / manual
dispatch (never failing normal `main` branch pushes), and asserts the README
CI status badge contract.
"""
from __future__ import annotations

from pathlib import Path
import re
import sys
import tomllib
import unittest

import yaml

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"

# Contexts forbidden by GitHub Actions inside job-level or step-level `if:` expressions.
_FORBIDDEN_IF_SECRETS_RE = re.compile(r"\bsecrets(?:\.[A-Za-z0-9_]+|\[)", re.IGNORECASE)
_EXPR_OPEN_RE = re.compile(r"\$\{\{")
_EXPR_CLOSE_RE = re.compile(r"\}\}")
_SHA_PINNED_USES_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
_SHA_USES_COMMENT_RE = re.compile(
    r"^\s*-?\s*uses:\s*[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}\s+#\s+v\d+\.\d+\.\d+\s*$"
)


def _iter_strings(obj: object, path: str = "$"):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            yield from _iter_strings(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            yield from _iter_strings(item, f"{path}[{idx}]")


class TestGitHubWorkflows(unittest.TestCase):
    def test_all_workflows_valid_yaml_schema_and_expression_contexts(self) -> None:
        from tests.test_no_pii_or_secrets import scan_text_for_pii_and_secrets

        wf_files = sorted(WORKFLOWS_DIR.glob("*.yml"))
        self.assertGreaterEqual(len(wf_files), 2, "Expected ci.yml and release.yml")

        for wf_path in wf_files:
            rel = wf_path.relative_to(REPO_ROOT).as_posix()
            text = wf_path.read_text(encoding="utf-8")

            # Zero-PII & Zero-secrets invariant
            self.assertEqual(scan_text_for_pii_and_secrets(text, rel_path=rel), [])

            doc = yaml.safe_load(text)
            self.assertIsInstance(doc, dict, f"{rel} must parse to a YAML mapping")
            self.assertIsInstance(doc.get("name"), str, f"{rel} must define a string name")

            # PyYAML parses unquoted `on:` as boolean True under YAML 1.1
            triggers = doc.get("on") if "on" in doc else doc.get(True)
            self.assertIsInstance(triggers, dict, f"{rel} must define `on:` trigger mapping")

            jobs = doc.get("jobs")
            self.assertIsInstance(jobs, dict, f"{rel} must define `jobs:` mapping")
            self.assertTrue(jobs, f"{rel} must define at least one job")

            for field_path, val in _iter_strings(doc):
                opens = len(_EXPR_OPEN_RE.findall(val))
                closes = len(_EXPR_CLOSE_RE.findall(val))
                self.assertEqual(
                    opens,
                    closes,
                    f"{rel} ({field_path}): unbalanced GitHub Actions expression braces",
                )

            for job_id, job in jobs.items():
                self.assertIsInstance(job, dict, f"{rel}: job {job_id} must be a mapping")
                self.assertIn("runs-on", job, f"{rel}: job {job_id} missing runs-on")

                job_if = job.get("if")
                if isinstance(job_if, str):
                    self.assertIsNone(
                        _FORBIDDEN_IF_SECRETS_RE.search(job_if),
                        f"{rel}: job '{job_id}' references forbidden `secrets` context in `if:`",
                    )

                steps = job.get("steps")
                self.assertIsInstance(steps, list, f"{rel}: job {job_id} must define steps list")
                self.assertTrue(steps, f"{rel}: job {job_id} must have at least one step")
                for idx, step in enumerate(steps):
                    self.assertIsInstance(step, dict, f"{rel}: job {job_id} step[{idx}] must be a mapping")
                    step_if = step.get("if")
                    if isinstance(step_if, str):
                        self.assertIsNone(
                            _FORBIDDEN_IF_SECRETS_RE.search(step_if),
                            f"{rel}: job '{job_id}' step[{idx}] ({step.get('name', '?')}) "
                            "references forbidden `secrets` context in `if:`",
                        )

    def test_release_workflow_triggers_and_least_privilege_minisign_guard(self) -> None:
        wf_path = WORKFLOWS_DIR / "release.yml"
        doc = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        triggers = doc.get("on") if "on" in doc else doc.get(True)

        # Must trigger on v* tags and manual dispatch only — never normal main branch pushes
        self.assertIn("push", triggers)
        push_cfg = triggers["push"]
        self.assertIsInstance(push_cfg, dict)
        self.assertIn("v*", push_cfg.get("tags", []))
        self.assertNotIn("branches", push_cfg, "release.yml must not trigger on normal branch pushes")
        self.assertIn("workflow_dispatch", triggers)

        # Verify least-privilege secret scoping on sign-and-release job
        sign_job = doc["jobs"]["sign-and-release"]
        self.assertNotIn(
            "env",
            sign_job,
            "MINISIGN_SECRET_KEY must stay scoped to the Minisign step env, not job-level env",
        )
        minisign_steps = [
            step for step in sign_job["steps"] if "Minisign" in str(step.get("name", ""))
        ]
        self.assertEqual(len(minisign_steps), 1)
        minisign_step = minisign_steps[0]
        self.assertNotIn("if", minisign_step)
        self.assertIn("MINISIGN_SECRET_KEY", minisign_step.get("env", {}))
        self.assertIn('if [ -z "${MINISIGN_SECRET_KEY:-}" ]', minisign_step.get("run", ""))

        # Verify release publication stays tag-gated
        publish_steps = [
            step for step in sign_job["steps"] if "Publish GitHub Release" in str(step.get("name", ""))
        ]
        self.assertEqual(len(publish_steps), 1)
        self.assertIn("refs/tags/v", str(publish_steps[0].get("if", "")))

    def test_ci_workflow_concurrency_and_pinned_actionlint(self) -> None:
        wf_path = WORKFLOWS_DIR / "ci.yml"
        wf_text = wf_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(wf_text)

        concurrency = doc.get("concurrency")
        self.assertIsInstance(concurrency, dict, "ci.yml must define concurrency mapping")
        self.assertEqual(
            concurrency.get("group"),
            "${{ github.workflow }}-${{ github.ref }}",
        )
        self.assertIs(concurrency.get("cancel-in-progress"), True)

        all_steps = [
            step
            for job in doc["jobs"].values()
            if isinstance(job, dict)
            for step in job.get("steps", [])
            if isinstance(step, dict)
        ]
        actionlint_steps = [
            step for step in all_steps if "actionlint" in str(step.get("name", "")).lower()
        ]
        self.assertEqual(len(actionlint_steps), 1, "ci.yml must define an actionlint step")
        al_step = actionlint_steps[0]
        self.assertNotIn("uses", al_step, "actionlint step must not depend on mutable third-party action")
        al_run = str(al_step.get("run", ""))
        self.assertIn('ACTIONLINT_VERSION="1.7.12"', al_run)
        self.assertIn("https://github.com/rhysd/actionlint/releases/download/v", al_run)
        self.assertIn("sha256sum -c", al_run)
        self.assertIn("actionlint", al_run)

    def test_all_workflows_actions_pinned_to_40_char_sha(self) -> None:
        wf_files = sorted(WORKFLOWS_DIR.glob("*.yml"))
        self.assertGreaterEqual(len(wf_files), 2, "Expected ci.yml and release.yml")

        total_uses = 0
        for wf_path in wf_files:
            rel = wf_path.relative_to(REPO_ROOT).as_posix()
            raw_text = wf_path.read_text(encoding="utf-8")
            doc = yaml.safe_load(raw_text)

            for job_id, job in doc["jobs"].items():
                for idx, step in enumerate(job.get("steps", [])):
                    uses = step.get("uses")
                    if not isinstance(uses, str):
                        continue
                    total_uses += 1
                    self.assertRegex(
                        uses,
                        _SHA_PINNED_USES_RE,
                        f"{rel}: job '{job_id}' step[{idx}] uses '{uses}' must be pinned to a 40-char commit SHA",
                    )

            uses_lines = [
                (lineno, line)
                for lineno, line in enumerate(raw_text.splitlines(), start=1)
                if re.match(r"^\s*-?\s*uses:\s*", line)
            ]
            self.assertGreater(len(uses_lines), 0, f"{rel} should contain pinned uses: lines")
            for lineno, line in uses_lines:
                self.assertRegex(
                    line,
                    _SHA_USES_COMMENT_RE,
                    f"{rel}:{lineno}: action pin must use 40-char SHA with '# vX.Y.Z' comment: {line!r}",
                )

        self.assertGreaterEqual(total_uses, 8, "Expected pinned actions across ci.yml and release.yml")

    def test_ci_workflow_matrix_warnings_lint_smoke_and_mutation_gates(self) -> None:
        wf_path = WORKFLOWS_DIR / "ci.yml"
        wf_text = wf_path.read_text(encoding="utf-8")
        doc = yaml.safe_load(wf_text)

        # Python 3.12 & 3.13 matrix with fail-fast: false
        test_job = doc["jobs"]["test"]
        strategy = test_job.get("strategy")
        self.assertIsInstance(strategy, dict, "ci.yml test job must define strategy")
        self.assertIs(strategy.get("fail-fast"), False, "ci.yml test matrix must set fail-fast: false")
        py_versions = strategy.get("matrix", {}).get("python-version")
        self.assertEqual(py_versions, ["3.12", "3.13"], "ci.yml must test Python 3.12 and 3.13")

        # Fast PyYAML install (uv or system python3-yaml, never legacy pip install)
        self.assertNotIn("pip install --quiet pyyaml", wf_text)
        self.assertTrue(
            ("uv pip install" in wf_text) or ("python3-yaml" in wf_text),
            "ci.yml must provision PyYAML via uv or system python3-yaml",
        )

        # Strict -W error unittest enforcement
        self.assertIn("python3 -B -W error -m unittest discover -s tests -v", wf_text)

        # shellcheck across repo *.sh scripts
        self.assertIn("shellcheck", wf_text)
        self.assertIn("*.sh", wf_text)

        # ruff check exact-pinned with E,F,W,B,S + repository ruff.toml
        self.assertIn("uvx ruff==0.17.8 check", wf_text)
        self.assertIn("--config ruff.toml", wf_text)
        ruff_cfg = REPO_ROOT / "ruff.toml"
        self.assertTrue(ruff_cfg.is_file(), "Expected ruff.toml at repo root")
        ruff_doc = tomllib.loads(ruff_cfg.read_text(encoding="utf-8"))
        self.assertEqual(
            ruff_doc.get("lint", {}).get("select"),
            ["E", "F", "W", "B", "S"],
            "ruff.toml must enforce E, F, W, B, S lint rules",
        )

        # Clean-room fresh-$HOME install smoke test
        self.assertIn("bootstrap.sh", wf_text)
        self.assertIn("--doctor", wf_text)
        self.assertIn("--uninstall", wf_text)

        # Lightweight deterministic mutation self-test
        self.assertIn("mutation", wf_text.lower())
        self.assertIn("test_no_pii_or_secrets", wf_text)
        self.assertIn("test_workflows", wf_text)

    def test_readme_has_ci_status_badge(self) -> None:
        from tests.test_no_pii_or_secrets import scan_text_for_pii_and_secrets

        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(scan_text_for_pii_and_secrets(readme_text, rel_path="README.md"), [])
        self.assertIn(
            "[![CI](https://github.com/Acidburn0x90/agy-kit/actions/workflows/ci.yml/badge.svg)]"
            "(https://github.com/Acidburn0x90/agy-kit/actions/workflows/ci.yml)",
            readme_text,
        )

    def test_dependabot_config_and_security_policy(self) -> None:
        from tests.test_no_pii_or_secrets import scan_text_for_pii_and_secrets

        dep_path = REPO_ROOT / ".github" / "dependabot.yml"
        self.assertTrue(dep_path.is_file(), "Missing .github/dependabot.yml")
        dep_text = dep_path.read_text(encoding="utf-8")
        self.assertEqual(scan_text_for_pii_and_secrets(dep_text, rel_path=".github/dependabot.yml"), [])
        dep_doc = yaml.safe_load(dep_text)
        self.assertIsInstance(dep_doc, dict)
        self.assertEqual(dep_doc.get("version"), 2)
        updates = dep_doc.get("updates")
        self.assertIsInstance(updates, list)
        gh_updates = [u for u in updates if isinstance(u, dict) and u.get("package-ecosystem") == "github-actions"]
        self.assertEqual(len(gh_updates), 1, "Expected weekly github-actions update rule in dependabot.yml")
        self.assertEqual(gh_updates[0].get("directory"), "/")
        self.assertEqual(gh_updates[0].get("schedule", {}).get("interval"), "weekly")
        self.assertEqual(
            gh_updates[0].get("groups"),
            {"github-actions": {"patterns": ["*"]}},
            "dependabot.yml must group github-actions updates under patterns: ['*']",
        )

        sec_path = REPO_ROOT / "SECURITY.md"
        self.assertTrue(sec_path.is_file(), "Missing SECURITY.md")
        sec_text = sec_path.read_text(encoding="utf-8")
        self.assertEqual(scan_text_for_pii_and_secrets(sec_text, rel_path="SECURITY.md"), [])
        self.assertIn("Supported Versions", sec_text)
        self.assertIn("GitHub Security Advisories", sec_text)
        self.assertIn("Acidburn0x90", sec_text)

    def test_release_workflow_shell_strict_mode(self) -> None:
        wf_path = WORKFLOWS_DIR / "release.yml"
        doc = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        for job_id, job in doc["jobs"].items():
            for idx, step in enumerate(job.get("steps", [])):
                run_cmd = step.get("run")
                if not isinstance(run_cmd, str) or "\n" not in run_cmd.strip():
                    continue
                self.assertEqual(
                    step.get("shell"),
                    "bash",
                    f"release.yml: job '{job_id}' step[{idx}] ({step.get('name', '?')}) must set shell: bash",
                )
                self.assertIn(
                    "set -euo pipefail",
                    run_cmd,
                    f"release.yml: job '{job_id}' step[{idx}] ({step.get('name', '?')}) must enable set -euo pipefail",
                )

    def test_exact_pinned_pyyaml_and_conditional_release_build_rust(self) -> None:
        pin_re = re.compile(r"uv pip install [^\n]*\bpyyaml==\d+\.\d+\.\d+\b")
        unpinned_re = re.compile(r"uv pip install [^\n]*\bpyyaml(?!==\d+\.\d+\.\d+)\b")

        for wf_name in ("ci.yml", "release.yml"):
            wf_text = (WORKFLOWS_DIR / wf_name).read_text(encoding="utf-8")
            self.assertRegex(
                wf_text,
                pin_re,
                f"{wf_name} must exact-pin pyyaml==<ver> in uv pip install",
            )
            self.assertNotRegex(
                wf_text,
                unpinned_re,
                f"{wf_name} must not have unpinned pyyaml in uv pip install",
            )

        rel_doc = yaml.safe_load((WORKFLOWS_DIR / "release.yml").read_text(encoding="utf-8"))
        verify_job = rel_doc["jobs"]["verify"]
        verify_outputs = verify_job.get("outputs", {})
        self.assertIn(
            "rust_cfg",
            verify_outputs,
            "release.yml verify job must expose rust_cfg output",
        )

        build_job = rel_doc["jobs"]["build-rust"]
        self.assertEqual(
            build_job.get("if"),
            "needs.verify.outputs.rust_cfg == 'true'",
            "release.yml build-rust job must be gated on needs.verify.outputs.rust_cfg == 'true'",
        )

        sign_job = rel_doc["jobs"]["sign-and-release"]
        self.assertEqual(
            sign_job.get("needs"),
            ["verify", "build-rust"],
            "release.yml sign-and-release must depend on both verify and build-rust",
        )
        sign_if = str(sign_job.get("if", ""))
        self.assertIn("needs.verify.result == 'success'", sign_if)
        self.assertIn("needs.build-rust.result == 'skipped'", sign_if)
        self.assertIn("needs.build-rust.result == 'success'", sign_if)


if __name__ == "__main__":
    unittest.main()
