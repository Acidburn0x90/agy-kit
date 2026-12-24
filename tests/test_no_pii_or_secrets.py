"""Hard Gate 1: Recursive zero-PII and zero-secret verification across the entire repository.

Scans every tracked/untracked file under the repository root (excluding `.git/` and
`__pycache__/`) using:
1. Structured secret, private-key, Tailscale/RFC-6598 CGNAT IP, `.ts.net` tailnet,
   and hardcoded `/home/<username>` path regex detectors.
2. One-way salted SHA-256 sliding-window digests (`_PII_SALT` + 64-bit 2-char Bloom
   pre-filter) so personal identifiers are deterministically rejected across 100% of
   repository files—including this test file itself—without storing plaintext or
   reversible PII in the repository.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import sys
import unittest

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent

_PII_SALT = b"agy-kit-pii-gate-v1:"
_PII_BLOOM_MASK = 0x3000008011028048
_PII_WINDOW_LENGTHS = (5, 7, 8, 9, 10, 11, 12, 15, 21)
_BANNED_PII_SHA256 = frozenset(
    {
        "099767fd12a291d82ba299528cf9cb8a2920eae4eba2c1f714f26a45f9a7e3c4",
        "110e349b5c33227c185a84e13fd26a09694738df3faf097546c4b6a0cf1cc6f5",
        "187130fb08d51d5bac8b0ea1770db2b6b7cb3703e12f06a583930fb033f09366",
        "445e58cfb4f3538fe66a59cfcf5a11cf3d94794010a41082f88c8803b9ebe0c2",
        "4d10c32c41c8793d172cd3be363909b5aeae2016f651671bee8d8289b42c3d8d",
        "505bd543f2b31878e08f1c20a73e8c6acca19a8ed21e24c5d967e03d0334f746",
        "6c3d62a1f04808c9b594ed727071185499e081ca85c470de9b4d82bd42d7e553",
        "8989470d194d0d25c723f1835d42f5cf16af90d18bd504569684a590d4c9107c",
        "da52636018f9169b94d6fc3c2084efe85ab3561d7dbf912af490c927ba9d3bf6",
        "dccf9d9d692b5cfb2ff121c153ee8710b41903ec2a729110f95ea8c06519e868",
        "e1617c37acf281e9bdb8f40f1f49c253250b2f920327ce7cdebf336638510279",
        "f0f54dac875296cd02e57812cee99661f143a7cbc8ebdb1bf9c74f9ca9f83a68",
    }
)

_ALLOWED_HOME_LITERALS = frozenset({"sandbox"})

PATTERN_DETECTORS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_header", re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b")),
    ("openai_or_anthropic_key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9\-_]{20,}\b")),
    ("github_pat", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("gitlab_pat", re.compile(r"\bglpat-[A-Za-z0-9\-_]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    ("ntfy_access_token", re.compile(r"\btk_[A-Za-z0-9]{24,}\b")),
    (
        "tailscale_cgnat_ip",
        re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.(?:\d{1,3}\.?)?"),
    ),
    (
        "tailnet_hostname",
        re.compile(r"\b[a-z0-9-]+\.tail[0-9a-z]{4,}(?:\.ts\.net)?\b", re.IGNORECASE),
    ),
)

_HARDCODED_HOME_RE = re.compile(r"(?<![A-Za-z0-9_])/home/([A-Za-z0-9._-]+)")


def scan_text_for_pii_and_secrets(text: str, rel_path: str = "<memory>") -> list[str]:
    findings: list[str] = []

    for label, pat in PATTERN_DETECTORS:
        for match in pat.finditer(text):
            line_no = text.count("\n", 0, match.start()) + 1
            findings.append(f"{rel_path}:{line_no}: matched banned pattern '{label}'")

    for match in _HARDCODED_HOME_RE.finditer(text):
        user_seg = match.group(1)
        if user_seg.lower() not in _ALLOWED_HOME_LITERALS:
            line_no = text.count("\n", 0, match.start()) + 1
            findings.append(f"{rel_path}:{line_no}: hardcoded /home/<username> path detected")

    lower = text.lower()
    n = len(lower)
    min_w = _PII_WINDOW_LENGTHS[0]
    for i in range(0, max(0, n - min_w + 1)):
        bit = ((ord(lower[i]) * 131) + ord(lower[i + 1])) & 63
        if not (_PII_BLOOM_MASK & (1 << bit)):
            continue
        for wlen in _PII_WINDOW_LENGTHS:
            end = i + wlen
            if end > n:
                break
            candidate = lower[i:end]
            digest = hashlib.sha256(_PII_SALT + candidate.encode("utf-8")).hexdigest()
            if digest in _BANNED_PII_SHA256:
                line_no = text.count("\n", 0, i) + 1
                findings.append(
                    f"{rel_path}:{line_no}: matched banned personal identifier digest {digest[:12]}"
                )
    return findings


def iter_repo_files(root: Path) -> list[Path]:
    files: list[Path] = []
    skip_dirs = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", "graphify-out"}
    for cur_root, dirs, filenames in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in skip_dirs)
        for fname in sorted(filenames):
            if fname.endswith((".pyc", ".pyo")):
                continue
            p = Path(cur_root) / fname
            if p.is_file() and not p.is_symlink():
                files.append(p)
    return files


class TestNoPiiOrSecrets(unittest.TestCase):
    def test_entire_repository_contains_zero_pii_or_secrets(self) -> None:
        repo_files = iter_repo_files(REPO_ROOT)
        self.assertGreaterEqual(len(repo_files), 35, "Expected full repository tree to be scanned")

        all_findings: list[str] = []
        for path in repo_files:
            rel = path.relative_to(REPO_ROOT).as_posix()
            raw = path.read_bytes()
            text = raw.decode("utf-8", errors="replace")
            all_findings.extend(scan_text_for_pii_and_secrets(text, rel_path=rel))

        self.assertEqual(
            all_findings,
            [],
            "PII or secret leakage detected in repository:\n" + "\n".join(all_findings),
        )

    def test_scanner_catches_synthetic_secrets_ips_paths_and_keys(self) -> None:
        # Build synthetic test tokens dynamically so no literal secret patterns sit in source
        fake_gh = "ghp_" + ("A1b2" * 9)
        fake_sk = "sk-" + ("Z9y8" * 8)
        fake_aws = "AKIA" + ("Q" * 16)
        fake_gkey = "AIza" + ("X7w6V5u4" * 4)
        fake_pem = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
        fake_ts_ip_a = "100." + "102.44.19"
        fake_ts_ip_b = "100." + "65.12.8"
        fake_tailnet = "box.tail" + "998877.ts.net"
        fake_home = "/home/" + "alice_dev/config"

        for label, sample in (
            ("gh", fake_gh),
            ("sk", fake_sk),
            ("aws", fake_aws),
            ("gkey", fake_gkey),
            ("pem", fake_pem),
            ("ts_a", fake_ts_ip_a),
            ("ts_b", fake_ts_ip_b),
            ("tailnet", fake_tailnet),
            ("home", fake_home),
        ):
            hits = scan_text_for_pii_and_secrets(f"config = '{sample}'\n", rel_path=f"synthetic_{label}")
            self.assertTrue(hits, f"Scanner failed to catch synthetic {label} sample")

    def test_oppi_trajectory_touched_files_zero_pii_and_contracts(self) -> None:
        touched = (
            "modules/hooks/stream_cap.py",
            "modules/hooks/time_awareness.py",
            "modules/hooks/cmd_token_guard.py",
            "modules/directives/GEMINI.md.tmpl",
            "modules/directives/AGENTS.opencode.md.tmpl",
        )
        for rel in touched:
            path = REPO_ROOT / rel
            self.assertTrue(path.is_file(), f"Missing expected agy-kit file: {rel}")
            text = path.read_text(encoding="utf-8")
            self.assertEqual(
                scan_text_for_pii_and_secrets(text, rel_path=rel),
                [],
                f"PII/secret hit in {rel}",
            )
            if rel.endswith(".tmpl"):
                self.assertIn(
                    "Prefer task/repo dates, versions, and fixtures over wall-clock time.",
                    text,
                    f"Missing fixture-precedence guard in {rel}",
                )
        sc_text = (REPO_ROOT / "modules/hooks/stream_cap.py").read_text(encoding="utf-8")
        self.assertIn("--no-spill", sc_text)
        self.assertIn("rg -n PATTERN", sc_text)
        self.assertIn("sed -n 'START,ENDp'", sc_text)
        ta_text = (REPO_ROOT / "modules/hooks/time_awareness.py").read_text(encoding="utf-8")
        self.assertIn("AGY_NO_TIME", ta_text)
        self.assertIn("CHECKPOINT", ta_text)
        ctg_text = (REPO_ROOT / "modules/hooks/cmd_token_guard.py").read_text(encoding="utf-8")
        self.assertIn("detect_cap_mode", ctg_text)
        self.assertIn("--mode test", ctg_text)
        self.assertIn("AGY_STREAM_CAP_BIN", ctg_text)
        self.assertNotIn("build_hud", ctg_text)
        self.assertNotIn("CAD HUD", ctg_text)

    def test_release_polish_files_license_security_and_workflow_yaml(self) -> None:
        lic_path = REPO_ROOT / "LICENSE"
        self.assertTrue(lic_path.is_file(), "Missing Apache-2.0 LICENSE file")
        lic_text = lic_path.read_text(encoding="utf-8")
        self.assertIn("Apache License", lic_text)
        self.assertIn("Version 2.0, January 2004", lic_text)
        self.assertIn("Copyright 2026 Acidburn0x90", lic_text)
        self.assertEqual(scan_text_for_pii_and_secrets(lic_text, rel_path="LICENSE"), [])

        sec_path = REPO_ROOT / "SECURITY.md"
        self.assertTrue(sec_path.is_file(), "Missing SECURITY.md")
        sec_text = sec_path.read_text(encoding="utf-8")
        self.assertIn("Acidburn0x90", sec_text)
        self.assertEqual(scan_text_for_pii_and_secrets(sec_text, rel_path="SECURITY.md"), [])

        wf_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
        self.assertTrue(wf_path.is_file(), "Missing .github/workflows/release.yml")
        wf_text = wf_path.read_text(encoding="utf-8")
        self.assertEqual(
            scan_text_for_pii_and_secrets(wf_text, rel_path=".github/workflows/release.yml"),
            [],
        )
        import yaml

        wf_doc = yaml.safe_load(wf_text)
        self.assertIsInstance(wf_doc, dict)
        # PyYAML parses unquoted 'on:' as boolean True under YAML 1.1
        triggers = wf_doc.get("on") if "on" in wf_doc else wf_doc.get(True)
        self.assertIsInstance(triggers, dict)
        self.assertIn("workflow_dispatch", triggers)
        self.assertIn("push", triggers)
        self.assertIn("x86_64-unknown-linux-gnu", wf_text)
        self.assertIn("aarch64-unknown-linux-gnu", wf_text)
        self.assertIn("SHA256SUMS", wf_text)
        self.assertIn("cosign", wf_text)
        self.assertIn("MINISIGN_SECRET_KEY", wf_text)

    def test_wave4d_hq_skill_docs_and_gitignore_contracts(self) -> None:
        # 1. Regression: .gitignore must NOT ignore modules/skills/build/SKILL.md or any CORE_SKILLS
        import subprocess
        from agy_kit.installer import CORE_SKILLS

        for skill in CORE_SKILLS:
            skill_rel = f"modules/skills/{skill}/SKILL.md"
            skill_path = REPO_ROOT / skill_rel
            self.assertTrue(skill_path.is_file(), f"Missing core skill: {skill_rel}")
            proc = subprocess.run(
                ["git", "-C", str(REPO_ROOT), "check-ignore", skill_rel],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(
                proc.returncode,
                0,
                f"Core skill {skill_rel} is accidentally matched by .gitignore!",
            )

        # 2. /hq skill template carries Wave 1-3 orchestration upgrades cleanly (zero PII)
        hq_text = (REPO_ROOT / "modules/skills/hq/SKILL.md").read_text(encoding="utf-8")
        self.assertEqual(scan_text_for_pii_and_secrets(hq_text, rel_path="modules/skills/hq/SKILL.md"), [])
        for marker in (
            "schedule",
            'TimerCondition: "any"',
            "archive",
            "Optional Further Savings",
            "unanswered questions",
        ):
            self.assertIn(marker, hq_text, f"Missing Wave 1-3 /hq marker: {marker}")

        # 3. README.md & docs/SYSTEM-QUICKREF.md document agy-eval, paper_radar, and federated research-rs
        for rel in ("README.md", "docs/SYSTEM-QUICKREF.md"):
            doc_text = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(scan_text_for_pii_and_secrets(doc_text, rel_path=rel), [])
            self.assertNotIn(
                ".config/antigravity/",
                doc_text,
                f"{rel} must use portable XDG paths (e.g. $XDG_BIN_HOME / $XDG_CONFIG_HOME/agy), not .config/antigravity/",
            )
            for marker in ("agy-eval", "inspect_ai", "paper_radar", "research-rs", "OpenAlex"):
                self.assertIn(marker, doc_text, f"Missing Wave 1-3 reference '{marker}' in {rel}")

        # 4. SPEC.md tracks all 5 systemd timers including agy-harness-scout
        spec_text = (REPO_ROOT / "SPEC.md").read_text(encoding="utf-8")
        self.assertEqual(scan_text_for_pii_and_secrets(spec_text, rel_path="SPEC.md"), [])
        self.assertIn("agy-harness-scout", spec_text)

    def _verify_git_history_noreply_and_zero_pii(
        self,
        repo_dir: Path,
        *,
        git_bin: str,
        min_full_commits: int = 1,
        allow_shallow: bool = False,
    ) -> int:
        import subprocess

        identity_re = re.compile(r"^([^<>]+?)\s+<([^<>@\s]+@[^<>@\s]+)>$")
        shallow_proc = subprocess.run(
            [git_bin, "-C", str(repo_dir), "rev-parse", "--is-shallow-repository"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(shallow_proc.returncode, 0, shallow_proc.stderr)
        is_shallow = shallow_proc.stdout.strip().lower() == "true"
        if os.environ.get("GITHUB_ACTIONS") == "true" and not allow_shallow:
            self.assertFalse(
                is_shallow,
                "CI checkout must not be shallow (set fetch-depth: 0 on actions/checkout in ci.yml)",
            )

        author_proc = subprocess.run(
            [git_bin, "-C", str(repo_dir), "log", "--all", "HEAD", "--format=%an <%ae>"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(author_proc.returncode, 0, author_proc.stderr)
        committer_proc = subprocess.run(
            [git_bin, "-C", str(repo_dir), "log", "--all", "HEAD", "--format=%cn <%ce>"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(committer_proc.returncode, 0, committer_proc.stderr)
        msg_proc = subprocess.run(
            [git_bin, "-C", str(repo_dir), "log", "--all", "HEAD", "--format=%B"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(msg_proc.returncode, 0, msg_proc.stderr)

        authors = [ln.strip() for ln in author_proc.stdout.splitlines() if ln.strip()]
        committers = [ln.strip() for ln in committer_proc.stdout.splitlines() if ln.strip()]
        self.assertGreaterEqual(len(authors), 1)
        self.assertEqual(len(authors), len(committers))
        if not is_shallow:
            self.assertGreaterEqual(len(authors), min_full_commits)

        pii_hits = (
            scan_text_for_pii_and_secrets(author_proc.stdout, rel_path="git-log-authors")
            + scan_text_for_pii_and_secrets(committer_proc.stdout, rel_path="git-log-committers")
            + scan_text_for_pii_and_secrets(msg_proc.stdout, rel_path="git-log-messages")
        )
        self.assertEqual(pii_hits, [], "PII/secret leaks in git history:\n" + "\n".join(pii_hits))

        for ln in authors:
            m = identity_re.fullmatch(ln)
            self.assertIsNotNone(m, f"Malformed author line: {ln!r}")
            assert m is not None
            name, email = m.group(1), m.group(2)
            self.assertIn(name, {"Acidburn0x90", "dependabot[bot]"}, f"Unexpected git author: {ln!r}")
            self.assertTrue(email.endswith("@users.noreply.github.com"), f"Non-noreply author: {ln!r}")
            if name == "Acidburn0x90":
                self.assertEqual(email, "82596442+Acidburn0x90@users.noreply.github.com")

        for ln in committers:
            m = identity_re.fullmatch(ln)
            self.assertIsNotNone(m, f"Malformed committer line: {ln!r}")
            assert m is not None
            name, email = m.group(1), m.group(2)
            self.assertIn(
                name,
                {"Acidburn0x90", "dependabot[bot]", "GitHub"},
                f"Unexpected git committer: {ln!r}",
            )
            self.assertTrue(
                email.endswith("@users.noreply.github.com")
                or (name == "GitHub" and email == "noreply@github.com"),
                f"Non-noreply committer: {ln!r}",
            )
            if name == "Acidburn0x90":
                self.assertEqual(email, "82596442+Acidburn0x90@users.noreply.github.com")

        return len(authors)

    def test_full_git_history_noreply_and_ci_fetch_depth_zero(self) -> None:
        import shutil
        import subprocess
        import tempfile
        from unittest import mock
        import yaml

        # 1. Verify ci.yml test job uses fetch-depth: 0
        ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
        ci_doc = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
        test_steps = ci_doc["jobs"]["test"]["steps"]
        checkout_steps = [
            s for s in test_steps if str(s.get("uses", "")).startswith("actions/checkout@")
        ]
        self.assertEqual(len(checkout_steps), 1)
        self.assertEqual(
            checkout_steps[0].get("with", {}).get("fetch-depth"),
            0,
            "ci.yml test job actions/checkout must set fetch-depth: 0",
        )

        # 2. Verify full repo history has zero PII and strictly noreply identities
        git_bin = shutil.which("git")
        if not git_bin or not (REPO_ROOT / ".git").exists():
            self.skipTest("git checkout unavailable")
        self._verify_git_history_noreply_and_zero_pii(REPO_ROOT, git_bin=git_bin, min_full_commits=13)

        # 3. Verify historical non-HEAD personal email fails & shallow CI clone fails under GITHUB_ACTIONS=true
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            base_env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(tmp)}
            pub_env = {
                "GIT_AUTHOR_NAME": "Acidburn0x90",
                "GIT_AUTHOR_EMAIL": "82596442+Acidburn0x90@users.noreply.github.com",
                "GIT_COMMITTER_NAME": "Acidburn0x90",
                "GIT_COMMITTER_EMAIL": "82596442+Acidburn0x90@users.noreply.github.com",
            }
            bad_env = {
                "GIT_AUTHOR_NAME": "Legacy Example",
                "GIT_AUTHOR_EMAIL": "legacy@personal.invalid",
                "GIT_COMMITTER_NAME": "Legacy Example",
                "GIT_COMMITTER_EMAIL": "legacy@personal.invalid",
            }

            dirty = tmp / "dirty"
            dirty.mkdir()
            subprocess.run([git_bin, "-C", str(dirty), "init", "-b", "main"], env=base_env, check=True, capture_output=True)
            (dirty / "a.txt").write_text("1\n", encoding="utf-8")
            subprocess.run([git_bin, "-C", str(dirty), "add", "a.txt"], env=base_env, check=True)
            subprocess.run([git_bin, "-C", str(dirty), "commit", "-m", "c1"], env={**base_env, **bad_env}, check=True, capture_output=True)
            (dirty / "a.txt").write_text("2\n", encoding="utf-8")
            subprocess.run([git_bin, "-C", str(dirty), "add", "a.txt"], env=base_env, check=True)
            subprocess.run([git_bin, "-C", str(dirty), "commit", "-m", "c2"], env={**base_env, **pub_env}, check=True, capture_output=True)
            with self.assertRaises(AssertionError):
                self._verify_git_history_noreply_and_zero_pii(dirty, git_bin=git_bin, min_full_commits=2)

            clean = tmp / "clean"
            clean.mkdir()
            subprocess.run([git_bin, "-C", str(clean), "init", "-b", "main"], env=base_env, check=True, capture_output=True)
            (clean / "a.txt").write_text("1\n", encoding="utf-8")
            subprocess.run([git_bin, "-C", str(clean), "add", "a.txt"], env=base_env, check=True)
            subprocess.run([git_bin, "-C", str(clean), "commit", "-m", "c1"], env={**base_env, **pub_env}, check=True, capture_output=True)
            shallow = tmp / "shallow"
            subprocess.run([git_bin, "clone", "--depth", "1", f"file://{clean}", str(shallow)], env=base_env, check=True, capture_output=True)
            with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=False):
                with self.assertRaises(AssertionError):
                    self._verify_git_history_noreply_and_zero_pii(shallow, git_bin=git_bin, min_full_commits=1)



if __name__ == "__main__":
    unittest.main()
