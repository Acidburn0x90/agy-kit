"""Wave 6D Gate: 15-skill parity, Zero-PII skill drift gate, decision_engine 7-discipline + JEV logprobs, and $0 CI."""
from __future__ import annotations

import importlib.util
import io
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agy_kit.installer import CORE_SKILLS
from tests.test_bootstrap_lifecycle import make_isolated_env, run_bootstrap
from tests.test_no_pii_or_secrets import scan_text_for_pii_and_secrets

EXPECTED_15_CORE_SKILLS: frozenset[str] = frozenset(
    {
        "hq",
        "audit",
        "build",
        "ship",
        "test",
        "review",
        "spec",
        "playbook",
        "remember",
        "tasks",
        "proof-ladder",
        "tripartite-council",
        "socratic-tutor",
        "frontend-ux",
        "security-and-hardening",
    }
)

EXPECTED_7_DISCIPLINES: tuple[str, ...] = (
    "ai-and-ml",
    "systems-and-hardware",
    "security-and-re",
    "networking-and-protocols",
    "cad-and-robotics",
    "math-and-simulations",
    "agentic-engineering",
)

_FRONTMATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_UNRESOLVED_PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")
_ALLOWED_SKILL_IPS = frozenset({"127.0.0.1", "169.254.169.254"})


def _load_decision_engine():
    hooks_dir = REPO_ROOT / "modules" / "hooks"
    if str(hooks_dir) not in sys.path:
        sys.path.insert(0, str(hooks_dir))
    mod_path = REPO_ROOT / "modules" / "integrations" / "decision_engine.py"
    spec = importlib.util.spec_from_file_location("agy_kit_decision_engine", mod_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestCoreSkillsParityAndZeroPii(unittest.TestCase):
    def test_core_skills_tuple_contains_all_15_required_skills(self) -> None:
        self.assertEqual(len(CORE_SKILLS), 15)
        self.assertEqual(len(set(CORE_SKILLS)), 15, "Duplicate skill in CORE_SKILLS")
        self.assertEqual(set(CORE_SKILLS), EXPECTED_15_CORE_SKILLS)

    def test_every_core_skill_exists_not_gitignored_valid_frontmatter_and_zero_pii(self) -> None:
        import yaml

        for skill in CORE_SKILLS:
            rel = f"modules/skills/{skill}/SKILL.md"
            path = REPO_ROOT / rel
            self.assertTrue(path.is_file(), f"Missing core skill file: {rel}")

            # Must not be gitignored
            ignore_proc = subprocess.run(
                ["git", "-C", str(REPO_ROOT), "check-ignore", rel],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                ignore_proc.returncode,
                0,
                f"Skill {rel} is matched by .gitignore!",
            )

            text = path.read_text(encoding="utf-8")

            # Valid YAML frontmatter with name + description
            fm_match = _FRONTMATTER_RE.match(text)
            self.assertIsNotNone(fm_match, f"{rel} missing YAML frontmatter block")
            assert fm_match is not None
            fm = yaml.safe_load(fm_match.group(1))
            self.assertIsInstance(fm, dict, f"{rel} frontmatter must parse as mapping")
            self.assertEqual(
                str(fm.get("name", "")).strip(),
                skill,
                f"{rel} frontmatter name must match directory '{skill}'",
            )
            self.assertTrue(
                isinstance(fm.get("description"), str) and len(fm["description"].strip()) >= 15,
                f"{rel} frontmatter description must be non-empty",
            )

            # Zero PII / secrets / hardcoded /home/ / non-loopback IPs / emails
            pii_hits = scan_text_for_pii_and_secrets(text, rel_path=rel)
            self.assertEqual(pii_hits, [], f"PII/secret hit in {rel}: {pii_hits}")
            self.assertNotIn("/home/", text, f"Hardcoded /home/ path in {rel}")
            self.assertEqual(
                _EMAIL_RE.findall(text),
                [],
                f"Email address leaked in {rel}: {_EMAIL_RE.findall(text)}",
            )
            bad_ips = [ip for ip in _IPV4_RE.findall(text) if ip not in _ALLOWED_SKILL_IPS]
            self.assertEqual(bad_ips, [], f"Unexpected IP(s) in {rel}: {bad_ips}")

    def test_synced_protocol_improvements_present_in_skills(self) -> None:
        sec_text = (REPO_ROOT / "modules/skills/security-and-hardening/SKILL.md").read_text(encoding="utf-8")
        for marker in ("STRIDE", "OWASP", "LLM01", "SSRF", "Supply-Chain Hygiene"):
            self.assertIn(marker, sec_text)
        self.assertNotIn("../../references/", sec_text)

        audit_text = (REPO_ROOT / "modules/skills/audit/SKILL.md").read_text(encoding="utf-8")
        for marker in ("--diff-since", "Human Promotion Gate", "NEVER", "ldr-action-queue.md"):
            self.assertIn(marker, audit_text)

        playbook_text = (REPO_ROOT / "modules/skills/playbook/SKILL.md").read_text(encoding="utf-8")
        for cmd in ("/security-and-hardening", "/proof-ladder", "/tripartite-council", "/frontend-ux"):
            self.assertIn(cmd, playbook_text)

        tutor_text = (REPO_ROOT / "modules/skills/socratic-tutor/SKILL.md").read_text(encoding="utf-8")
        for marker in ("save state", "resume from:", "spaced review"):
            self.assertIn(marker.lower(), tutor_text.lower())

        proof_text = (REPO_ROOT / "modules/skills/proof-ladder/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("No Cosmetic Illusions", proof_text)

        fe_text = (REPO_ROOT / "modules/skills/frontend-ux/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Pre-Ship Verification Checklist", fe_text)

    def test_all_15_skills_install_doctor_and_uninstall_cleanly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-skills15-") as td:
            home = Path(td) / "home"
            home.mkdir()
            env = make_isolated_env(home)

            rc_in, p_in, err_in = run_bootstrap(["--profile", "core"], env)
            self.assertEqual(rc_in, 0, f"core install failed: {err_in}")
            self.assertEqual(p_in["status"], "installed")

            for skill in CORE_SKILLS:
                primary = home / ".config" / "agy" / "skills" / skill / "SKILL.md"
                linked = home / ".gemini" / "config" / "skills" / skill / "SKILL.md"
                self.assertTrue(primary.is_file(), f"Installed primary skill missing: {skill}")
                self.assertTrue(linked.is_file(), f"Installed gemini skill missing: {skill}")
                rendered = primary.read_text(encoding="utf-8")
                self.assertEqual(
                    _UNRESOLVED_PLACEHOLDER_RE.findall(rendered),
                    [],
                    f"Unresolved placeholder in rendered {skill}/SKILL.md",
                )

            rc_doc, p_doc, err_doc = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc, 0, f"doctor failed: {err_doc}")
            self.assertEqual(p_doc["status"], "pass")

            rc_un, p_un, err_un = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rc_un, 0, f"uninstall failed: {err_un}")
            self.assertEqual(p_un["status"], "uninstalled")
            for skill in CORE_SKILLS:
                self.assertFalse((home / ".config" / "agy" / "skills" / skill / "SKILL.md").exists())
                self.assertFalse((home / ".gemini" / "config" / "skills" / skill / "SKILL.md").exists())


class TestDecisionEngineTaxonomyAndJev(unittest.TestCase):
    def test_7_discipline_taxonomy_and_zero_tailscale_ip(self) -> None:
        de = _load_decision_engine()
        self.assertEqual(tuple(de.DISCIPLINES), EXPECTED_7_DISCIPLINES)
        self.assertEqual(len(de.DISCIPLINE_CRITERIA), 7)
        self.assertIn("agentic-engineering", de.DISCIPLINE_CRITERIA)
        self.assertIn("inspect_ai", de.DISCIPLINE_CRITERIA["agentic-engineering"])
        self.assertEqual(len(de.RIGOR_CRITERIA), 4)
        for url in de.LOCAL_DECISION_URLS:
            if url:
                self.assertNotIn("100.", url, f"Tailscale IP leaked in LOCAL_DECISION_URLS: {url}")

    def test_jev_abstention_boundaries_and_non_finite_fail_closed(self) -> None:
        de = _load_decision_engine()
        self.assertAlmostEqual(de.DEFAULT_JEV_TAU, 0.70)

        # Interior of (1-tau, tau) abstains
        self.assertTrue(de.is_jev_abstained(0.50, 0.70))
        self.assertTrue(de.is_jev_abstained(0.6999, 0.70))
        self.assertTrue(de.is_jev_abstained(0.3001, 0.70))

        # Exact boundaries tau and 1-tau do NOT abstain (including IEEE-754 0.80 / 0.20)
        for tau in (0.60, 0.70, 0.80, 0.90):
            self.assertFalse(de.is_jev_abstained(tau, tau), f"Exact p==tau={tau} must not abstain")
            self.assertFalse(
                de.is_jev_abstained(round(1.0 - tau, 6), tau),
                f"Exact p==1-tau for tau={tau} must not abstain",
            )

        # tau <= 0.5 disables abstention for finite probabilities
        self.assertFalse(de.is_jev_abstained(0.55, 0.50))

        # Non-finite values must fail closed (abstain)
        self.assertTrue(de.is_jev_abstained(float("nan"), 0.70))
        self.assertTrue(de.is_jev_abstained(float("inf"), 0.70))
        self.assertTrue(de.is_jev_abstained(float("-inf"), 0.70))
        self.assertTrue(de.is_jev_abstained(0.95, float("nan")))

    def test_local_logprobs_scoring_for_noul_choice_and_score_with_jev(self) -> None:
        de = _load_decision_engine()

        def _fake_lp(_url: str, prompt: str, *, timeout_s: int = 30):
            if "Reply with ONLY one letter: Y or N." in prompt:
                if "AMBIGUOUS" in prompt:
                    return "Y", [
                        {"token": "Y", "logprob": math.log(0.55)},
                        {"token": "N", "logprob": math.log(0.45)},
                    ]
                return "Y", [
                    {"token": "Y", "logprob": math.log(0.93)},
                    {"token": "N", "logprob": math.log(0.07)},
                ]
            if "Options:" in prompt:
                # 7th discipline 'G' = agentic-engineering
                return "G", [
                    {"token": "G", "logprob": math.log(0.91)},
                    {"token": "A", "logprob": math.log(0.09)},
                ]
            if "Scale:" in prompt:
                return "3", [
                    {"token": "3", "logprob": math.log(0.88)},
                    {"token": "2", "logprob": math.log(0.12)},
                ]
            return None

        with (
            mock.patch.object(de, "_find_local_decision_url", return_value="http://127.0.0.1:11437/v1/chat/completions"),
            mock.patch.object(de, "_local_single_token_logprobs", side_effect=_fake_lp),
            mock.patch.dict("os.environ", {"DECISION_BACKEND": "local-only"}, clear=False),
        ):
            routed = de.route_document("Evaluating agent harnesses with inspect_ai pass^k")
            self.assertEqual(routed["status"], "ok")
            self.assertEqual(routed["backend"], "local")
            disc = routed["results"]["discipline"]
            self.assertEqual(disc["choice"], "agentic-engineering")
            self.assertTrue(disc["pass"])
            self.assertFalse(disc["abstained"])
            self.assertEqual(disc["jev_decision"], "pass")

            rigor = routed["results"]["academic_rigor"]
            self.assertEqual(rigor["choice"], 3)
            self.assertGreater(rigor["score"], 2.8)
            self.assertFalse(rigor["abstained"])

            # Ambiguous noul inside JEV band (0.30 < 0.55 < 0.70) must abstain & fail closed!
            ambig = de.evaluate_decisions(
                "AMBIGUOUS doc",
                {"q1": {"type": "noul", "instructions": "Check"}},
            )
            self.assertEqual(ambig["status"], "ok")
            q1 = ambig["results"]["q1"]
            self.assertTrue(q1["abstained"])
            self.assertEqual(q1["jev_decision"], "escalate")
            self.assertFalse(q1["pass"])

    def test_malformed_and_nan_logprobs_fail_closed(self) -> None:
        de = _load_decision_engine()

        # Non-finite logprob in top_logprobs must fail closed (not return pass=True)
        with (
            mock.patch.object(de, "_find_local_decision_url", return_value="http://127.0.0.1:11437/v1/chat/completions"),
            mock.patch.object(
                de,
                "_local_single_token_logprobs",
                return_value=("Y", [{"token": "Y", "logprob": float("nan")}, {"token": "N", "logprob": -1.0}]),
            ),
            mock.patch.dict("os.environ", {"DECISION_BACKEND": "local-only"}, clear=False),
        ):
            res = de.evaluate_decisions("doc", {"q1": {"type": "noul", "instructions": "Check"}})
            self.assertEqual(res["status"], "unavailable")

    def test_cli_show_config_backward_compatibility(self) -> None:
        de = _load_decision_engine()
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = de.main(["--show-config"])
        self.assertEqual(rc, 0)
        cfg = json.loads(buf.getvalue())
        self.assertIn("local_url", cfg)
        self.assertIn("jev_tau", cfg)
        self.assertEqual(cfg["disciplines"], list(EXPECTED_7_DISCIPLINES))


class TestZeroDollarCiWorkflow(unittest.TestCase):
    def test_ci_workflow_valid_yaml_zero_pii_and_runs_unittest(self) -> None:
        import yaml

        wf_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        self.assertTrue(wf_path.is_file(), "Missing .github/workflows/ci.yml")
        wf_text = wf_path.read_text(encoding="utf-8")
        self.assertEqual(
            scan_text_for_pii_and_secrets(wf_text, rel_path=".github/workflows/ci.yml"),
            [],
        )
        doc = yaml.safe_load(wf_text)
        self.assertIsInstance(doc, dict)
        triggers = doc.get("on") if "on" in doc else doc.get(True)
        self.assertIsInstance(triggers, dict)
        self.assertIn("push", triggers)
        self.assertIn("pull_request", triggers)
        self.assertIn("main", triggers["push"].get("branches", []))
        self.assertIn("main", triggers["pull_request"].get("branches", []))
        self.assertIn("ubuntu-24.04", wf_text)
        self.assertIn("python3 -B -W error -m unittest discover -s tests -v", wf_text)


if __name__ == "__main__":
    unittest.main()
