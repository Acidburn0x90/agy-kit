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
import unittest

import yaml

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"

# Contexts forbidden by GitHub Actions inside job-level or step-level `if:` expressions.
_FORBIDDEN_IF_SECRETS_RE = re.compile(r"\bsecrets(?:\.[A-Za-z0-9_]+|\[)", re.IGNORECASE)
_EXPR_OPEN_RE = re.compile(r"\$\{\{")
_EXPR_CLOSE_RE = re.compile(r"\}\}")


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
        doc = yaml.safe_load(wf_path.read_text(encoding="utf-8"))

        concurrency = doc.get("concurrency")
        self.assertIsInstance(concurrency, dict, "ci.yml must define concurrency mapping")
        self.assertEqual(
            concurrency.get("group"),
            "${{ github.workflow }}-${{ github.ref }}",
        )
        self.assertIs(concurrency.get("cancel-in-progress"), True)

        steps = doc["jobs"]["test"]["steps"]
        actionlint_steps = [
            step for step in steps if "actionlint" in str(step.get("name", "")).lower()
        ]
        self.assertEqual(len(actionlint_steps), 1, "ci.yml must define an actionlint step")
        al_step = actionlint_steps[0]
        self.assertNotIn("uses", al_step, "actionlint step must not depend on mutable third-party action")
        al_run = str(al_step.get("run", ""))
        self.assertIn("https://github.com/rhysd/actionlint/releases/download/v", al_run)
        self.assertIn("sha256sum -c", al_run)
        self.assertIn("actionlint", al_run)

    def test_readme_has_ci_status_badge(self) -> None:
        from tests.test_no_pii_or_secrets import scan_text_for_pii_and_secrets

        readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(scan_text_for_pii_and_secrets(readme_text, rel_path="README.md"), [])
        self.assertIn(
            "[![CI](https://github.com/Acidburn0x90/agy-kit/actions/workflows/ci.yml/badge.svg)]"
            "(https://github.com/Acidburn0x90/agy-kit/actions/workflows/ci.yml)",
            readme_text,
        )


if __name__ == "__main__":
    unittest.main()
