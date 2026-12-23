"""Hard Gate 2: Isolated temporary $HOME / XDG_* end-to-end bootstrap lifecycle tests.

Covers:
1. `--profile core` install + `--doctor` pass + idempotent second install (`changed_count == 0`).
2. `--profile full --dry-run` succeeds cleanly with zero side effects in an empty `$HOME`.
3. `--profile research` and `--profile full` local installs (zero live systemd/sudo interaction)
   + `--doctor` verification (`atlas-lint --strict`, hook executability, systemd unit targets).
4. `--uninstall` cleanly removes all installed artifacts, restores pre-existing user backups,
   and leaves an initially empty isolated `$HOME` completely spotless.
5. Multi-distro package manager adapters (Arch `pacman`/`yay`, Debian/Ubuntu `apt-get`, Fedora `dnf`,
   and unavailable-manager graceful fallback) and functional hook execution checks.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agy_kit.config import load_config
from agy_kit.packages import detect_package_manager, resolve_and_apply_packages

BOOTSTRAP_SH = REPO_ROOT / "bootstrap.sh"


def make_isolated_env(temp_home: Path) -> dict[str, str]:
    runtime_dir = temp_home / ".run"
    env = {
        "HOME": str(temp_home),
        "XDG_CONFIG_HOME": str(temp_home / ".config"),
        "XDG_DATA_HOME": str(temp_home / ".local" / "share"),
        "XDG_STATE_HOME": str(temp_home / ".local" / "state"),
        "XDG_CACHE_HOME": str(temp_home / ".cache"),
        "XDG_BIN_HOME": str(temp_home / ".local" / "bin"),
        "XDG_RUNTIME_DIR": str(runtime_dir),
        "PATH": f"{temp_home / '.local' / 'bin'}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    return env


def run_bootstrap(args: list[str], env: dict[str, str]) -> tuple[int, dict, str]:
    proc = subprocess.run(
        [str(BOOTSTRAP_SH), *args],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return proc.returncode, payload, proc.stderr


class TestBootstrapLifecycle(unittest.TestCase):
    def test_01_full_dry_run_has_zero_filesystem_side_effects(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-dry-") as td:
            home = Path(td) / "home"
            home.mkdir()
            env = make_isolated_env(home)

            rc, payload, stderr = run_bootstrap(["--profile", "full", "--dry-run"], env)
            self.assertEqual(rc, 0, f"dry-run failed: {stderr}")
            self.assertEqual(payload.get("status"), "dry-run")
            self.assertEqual(payload.get("profile"), "full")
            self.assertGreater(payload.get("planned_count", 0), 50)
            self.assertEqual(
                list(home.iterdir()),
                [],
                "dry-run must not create any files or directories inside isolated $HOME",
            )

    def test_02_core_install_doctor_idempotency_and_spotless_uninstall(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-core-") as td:
            home = Path(td) / "home"
            home.mkdir()
            env = make_isolated_env(home)

            # 1. First install (--profile core)
            rc1, p1, err1 = run_bootstrap(["--profile", "core"], env)
            self.assertEqual(rc1, 0, f"core install failed: {err1}")
            self.assertEqual(p1["status"], "installed")
            self.assertEqual(p1["profile"], "core")
            self.assertGreater(p1["changed_count"], 30)

            manifest_path = home / ".local" / "state" / "agy-kit" / "manifest.json"
            self.assertTrue(manifest_path.is_file())
            manifest_first = json.loads(manifest_path.read_text(encoding="utf-8"))

            # 2. Doctor pass
            rc_doc, p_doc, err_doc = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc, 0, f"doctor failed on core: {p_doc} / {err_doc}")
            self.assertEqual(p_doc["status"], "pass")
            self.assertEqual(p_doc["errors"], [])

            # 3. Idempotent second install (zero drift, zero changes, zero duplicate backups)
            rc2, p2, err2 = run_bootstrap(["--profile", "core"], env)
            self.assertEqual(rc2, 0, f"second core install failed: {err2}")
            self.assertEqual(p2["changed_count"], 0, "Idempotent re-install must mutate 0 entries")
            self.assertEqual(p2["unchanged_count"], p1["total_entries"])
            manifest_second = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest_first["entries"], manifest_second["entries"])
            self.assertEqual(manifest_first["created_dirs"], manifest_second["created_dirs"])

            # 4. Uninstall leaves isolated $HOME completely spotless
            rc_un, p_un, err_un = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rc_un, 0, f"uninstall failed: {err_un}")
            self.assertEqual(p_un["status"], "uninstalled")
            self.assertEqual(p_un["removed_count"], p1["total_entries"])
            self.assertEqual(
                list(home.iterdir()),
                [],
                f"Expected empty $HOME after uninstall, found: {list(home.rglob('*'))}",
            )

    def test_03_research_and_full_local_install_doctor_and_spotless_uninstall(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-full-") as td:
            home = Path(td) / "home"
            home.mkdir()
            env = make_isolated_env(home)

            # 1. Install research profile + verify doctor (runs strict atlas-lint)
            rc_res, p_res, err_res = run_bootstrap(["--profile", "research"], env)
            self.assertEqual(rc_res, 0, f"research install failed: {err_res}")
            self.assertEqual(p_res["profile"], "research")

            rc_doc_res, p_doc_res, err_doc_res = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc_res, 0, f"research doctor failed: {p_doc_res} / {err_doc_res}")
            self.assertIn("atlas_lint_strict", p_doc_res["checks"])

            # 2. Upgrade in-place to full profile (without touching live systemd daemon) + doctor
            rc_full, p_full, err_full = run_bootstrap(["--profile", "full"], env)
            self.assertEqual(rc_full, 0, f"full install failed: {err_full}")
            self.assertEqual(p_full["profile"], "full")
            self.assertFalse(p_full["timers_enabled"], "Local install must not reload live systemd")

            systemd_dir = home / ".config" / "systemd" / "user"
            for unit in (
                "agy-drift-check",
                "agy-audit-baseline",
                "agy-dream",
                "atlas-drive-sync",
                "agy-harness-scout",
            ):
                self.assertTrue((systemd_dir / f"{unit}.service").is_file(), f"missing {unit}.service")
                self.assertTrue((systemd_dir / f"{unit}.timer").is_file(), f"missing {unit}.timer")

            scout_svc = (systemd_dir / "agy-harness-scout.service").read_text(encoding="utf-8")
            scout_tmr = (systemd_dir / "agy-harness-scout.timer").read_text(encoding="utf-8")
            self.assertIn(f"ExecStart={home / '.local' / 'bin' / 'agy-harness-scout'} --run", scout_svc)
            self.assertNotIn("{{", scout_svc)
            self.assertNotIn("--notify", scout_svc)
            self.assertIn("OnCalendar=Sun *-*-* 04:30:00", scout_tmr)
            self.assertIn("Persistent=true", scout_tmr)
            self.assertIn("WantedBy=timers.target", scout_tmr)

            rc_doc_full, p_doc_full, err_doc_full = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc_full, 0, f"full doctor failed: {p_doc_full} / {err_doc_full}")
            self.assertIn("systemd_units", p_doc_full["checks"])
            self.assertIn("atlas_lint_strict", p_doc_full["checks"])

            # Verify installed agy-audit-baseline CLI passes in isolated environment
            audit_proc = subprocess.run(
                [str(home / ".local" / "bin" / "agy-audit-baseline"), "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(audit_proc.returncode, 0, audit_proc.stderr or audit_proc.stdout)
            self.assertTrue(json.loads(audit_proc.stdout)["ok"])

            # Verify installed agy-harness-scout CLI passes offline dry-run in isolated environment
            scout_proc = subprocess.run(
                [str(home / ".local" / "bin" / "agy-harness-scout"), "--dry-run", "--offline", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(scout_proc.returncode, 0, scout_proc.stderr or scout_proc.stdout)
            scout_payload = json.loads(scout_proc.stdout)
            self.assertTrue(scout_payload["dry_run"])
            self.assertEqual(scout_payload["trajectory"]["agy_sessions_scanned"], 0)

            # 3. Spotless uninstall
            rc_un, _, err_un = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rc_un, 0, f"full uninstall failed: {err_un}")
            self.assertEqual(list(home.iterdir()), [])

    def test_04_preexisting_user_files_backed_up_and_restored_on_uninstall(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-backup-") as td:
            home = Path(td) / "home"
            gem_dir = home / ".gemini" / "config"
            gem_dir.mkdir(parents=True)
            preexisting = gem_dir / "GEMINI.md"
            original_content = "# Pre-existing User Directives\nKeep me safe.\n"
            preexisting.write_text(original_content, encoding="utf-8")
            unrelated = home / ".config" / "custom-app" / "settings.ini"
            unrelated.parent.mkdir(parents=True)
            unrelated.write_text("theme=dark\n", encoding="utf-8")

            env = make_isolated_env(home)
            rc_in, p_in, err_in = run_bootstrap(["--profile", "minimal"], env)
            self.assertEqual(rc_in, 0, err_in)
            self.assertEqual(p_in["backed_up_count"], 1)
            self.assertNotEqual(preexisting.read_text(encoding="utf-8"), original_content)

            rc_un, p_un, err_un = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rc_un, 0, err_un)
            self.assertEqual(p_un["restored_backups"], 1)
            self.assertEqual(preexisting.read_text(encoding="utf-8"), original_content)
            self.assertEqual(unrelated.read_text(encoding="utf-8"), "theme=dark\n")

    def test_05_distro_package_adapters_and_installed_hook_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-hooks-") as td:
            tmp = Path(td)
            home = tmp / "home"
            home.mkdir()
            env = make_isolated_env(home)

            # Verify Arch, Ubuntu/Debian, Fedora, and bare-container package adapters
            os_arch = tmp / "os-arch"
            os_arch.write_text('ID=arch\n', encoding="utf-8")
            mgr_arch, _ = detect_package_manager(
                os_release_path=os_arch, which_fn=lambda b: "/usr/bin/pacman" if b == "pacman" else None
            )
            self.assertEqual(mgr_arch, "pacman")

            os_deb = tmp / "os-ubuntu"
            os_deb.write_text('ID=ubuntu\nID_LIKE=debian\n', encoding="utf-8")
            mgr_deb, _ = detect_package_manager(
                os_release_path=os_deb, which_fn=lambda b: "/usr/bin/apt-get" if b == "apt-get" else None
            )
            self.assertEqual(mgr_deb, "apt-get")

            os_fed = tmp / "os-fedora"
            os_fed.write_text('ID=fedora\n', encoding="utf-8")
            mgr_fed, _ = detect_package_manager(
                os_release_path=os_fed, which_fn=lambda b: "/usr/bin/dnf" if b == "dnf" else None
            )
            self.assertEqual(mgr_fed, "dnf")

            cfg = load_config(REPO_ROOT, profile_override="core", env=env)
            plan_none = resolve_and_apply_packages(
                cfg, dry_run=False, os_release_path=tmp / "missing", which_fn=lambda _: None
            )
            self.assertEqual(plan_none.action, "unavailable")

            # Install research profile and exercise installed hooks functionally
            rc, _, err = run_bootstrap(["--profile", "research", "--copy"], env)
            self.assertEqual(rc, 0, err)
            scripts_dir = home / ".config" / "agy" / "scripts"

            # polkit_guard: rewrites sudo -> pkexec and denies NOPASSWD
            pk_allow = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "polkit_guard.py")],
                input=json.dumps({"toolCall": {"args": {"CommandLine": "sudo pacman -Syu"}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(
                json.loads(pk_allow.stdout)["overwrite"]["CommandLine"], "pkexec pacman -Syu"
            )

            pk_deny = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "polkit_guard.py")],
                input=json.dumps(
                    {"toolCall": {"args": {"CommandLine": "echo 'ALL NOPASSWD: ALL' >> /etc/sudoers"}}}
                ),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(pk_deny.stdout)["decision"], "deny")

            # vault_guard: blocks writes to 40-academics/*/published/ but allows drafts/
            pub_target = str(home / ".local" / "share" / "atlas" / "40-academics" / "course1" / "published" / "lec1.md")
            draft_target = str(home / ".local" / "share" / "atlas" / "40-academics" / "course1" / "drafts" / "lec1.md")
            vg_deny = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "vault_guard.py")],
                input=json.dumps({"toolCall": {"name": "write_file", "args": {"Path": pub_target}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(vg_deny.stdout)["decision"], "deny")

            vg_allow = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "vault_guard.py")],
                input=json.dumps({"toolCall": {"name": "write_file", "args": {"Path": draft_target}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(vg_allow.stdout)["decision"], "allow")

            # coord_guard: detects cross-session unread edit conflicts via SQLite WAL
            shared_file = tmp / "shared.txt"
            shared_file.write_text("v1\n", encoding="utf-8")
            subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "coord_guard.py")],
                input=json.dumps(
                    {
                        "hookEventName": "PostToolUse",
                        "conversationId": "session-a",
                        "toolCall": {"name": "write_file", "args": {"Path": str(shared_file)}},
                    }
                ),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            cg_conflict = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "coord_guard.py")],
                input=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "conversationId": "session-b",
                        "toolCall": {"name": "edit_file", "args": {"Path": str(shared_file)}},
                    }
                ),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(cg_conflict.stdout)["decision"], "deny")

            # token_guard: blocks lockfiles and auto-windows >100-line files
            lock_path = tmp / "package-lock.json"
            lock_path.write_text("{}\n", encoding="utf-8")
            tg_lock = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "token_guard.py")],
                input=json.dumps({"toolCall": {"args": {"Path": str(lock_path)}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(tg_lock.stdout)["decision"], "deny")

            large_file = tmp / "large_module.py"
            large_file.write_text("\n".join(f"x_{i} = {i}" for i in range(600)) + "\n", encoding="utf-8")
            tg_win = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "token_guard.py")],
                input=json.dumps({"toolCall": {"args": {"Path": str(large_file)}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            tg_out = json.loads(tg_win.stdout)
            self.assertEqual(tg_out["decision"], "allow")
            self.assertEqual(tg_out["overwrite"]["StartLine"], 1)
            self.assertEqual(tg_out["overwrite"]["EndLine"], 100)

            # cmd_token_guard: rewrites uncapped noisy commands to stream-cap
            ctg = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "cmd_token_guard.py")],
                input=json.dumps({"toolCall": {"args": {"CommandLine": "git log"}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("stream-cap -n 80", json.loads(ctg.stdout)["overwrite"]["CommandLine"])

            # cmd_token_guard upgraded routing: cd && + VAR=VAL + cargo/unittest -> --mode test; unsafe -> noop
            ctg_test = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "cmd_token_guard.py")],
                input=json.dumps({"toolCall": {"args": {"CommandLine": "cd /tmp/proj && RUST_MIN_STACK=16777216 cargo test --lib"}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("stream-cap -n 80 --mode test", json.loads(ctg_test.stdout)["overwrite"]["CommandLine"])

            ctg_ut = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "cmd_token_guard.py")],
                input=json.dumps({"toolCall": {"args": {"CommandLine": "python3 -B -m unittest test_foo.py"}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("stream-cap -n 80 --mode test", json.loads(ctg_ut.stdout)["overwrite"]["CommandLine"])

            ctg_unsafe = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "cmd_token_guard.py")],
                input=json.dumps({"toolCall": {"args": {"CommandLine": "cd /tmp/proj && cargo test | head -n 20"}}}),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(ctg_unsafe.stdout), {"decision": "allow"})

            # tdd_gate: blocks edits inside tests/characterization/ and enforces .tdd-gate Red-first
            tdd_ws = tmp / "tdd_ws"
            tdd_ws.mkdir()
            (tdd_ws / ".tdd-gate").write_text("active\n", encoding="utf-8")
            tdd_prod = subprocess.run(
                [sys.executable, "-B", str(scripts_dir / "tdd_gate.py")],
                input=json.dumps(
                    {
                        "hookEventName": "PreToolUse",
                        "conversationId": "tdd-conv",
                        "cwd": str(tdd_ws),
                        "toolCall": {"name": "edit_file", "args": {"Path": str(tdd_ws / "app.py")}},
                    }
                ),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(json.loads(tdd_prod.stdout)["decision"], "deny")

            # prove-it --verify: returns PROVEN (rc=0) and preserves 0755 executable mode
            calc_mod = tmp / "calc_demo.py"
            calc_mod.write_text("#!/usr/bin/env python3\ndef add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
            os.chmod(calc_mod, 0o755)
            calc_test = tmp / "test_calc_demo.py"
            calc_test.write_text(
                "import unittest\nimport calc_demo\n"
                "class T(unittest.TestCase):\n"
                "    def test_add(self):\n"
                "        self.assertEqual(calc_demo.add(2, 3), 5)\n"
                "if __name__ == '__main__':\n    unittest.main()\n",
                encoding="utf-8",
            )
            prove_proc = subprocess.run(
                [
                    str(home / ".local" / "bin" / "prove-it"),
                    "--verify",
                    "--target",
                    str(calc_mod),
                    "--pattern",
                    "return a + b",
                    "--mutant",
                    "return a - b",
                    "--json",
                    "--",
                    sys.executable,
                    "-B",
                    str(calc_test),
                ],
                cwd=str(tmp),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(prove_proc.returncode, 0, prove_proc.stderr or prove_proc.stdout)
            self.assertEqual(json.loads(prove_proc.stdout)["verdict"], "PROVEN")
            self.assertEqual(stat.S_IMODE(calc_mod.stat().st_mode), 0o755)

    def test_06_bwrap_airgapped_bare_linux_smoke_test(self) -> None:
        import shutil

        bwrap = shutil.which("bwrap")
        if not bwrap:
            self.skipTest("bwrap not installed on host")

        probe = subprocess.run(
            [bwrap, "--ro-bind", "/", "/", "--unshare-net", "--", "/usr/bin/true"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode != 0:
            self.skipTest(f"bwrap user namespaces restricted in current environment: {probe.stderr.strip()}")

        bwrap_cmd = [
            bwrap,
            "--die-with-parent",
            "--unshare-net",
            "--unshare-ipc",
            "--unshare-pid",
            "--unshare-uts",
        ]
        for sys_dir in ("/usr", "/bin", "/lib", "/lib64", "/sbin", "/etc"):
            if Path(sys_dir).exists():
                bwrap_cmd.extend(["--ro-bind", sys_dir, sys_dir])
        bwrap_cmd.extend(
            [
                "--proc", "/proc",
                "--dev", "/dev",
                "--tmpfs", "/tmp",
                "--tmpfs", "/home/sandbox",
                "--ro-bind", str(REPO_ROOT), "/repo",
                "--chdir", "/repo",
                "--clearenv",
                "--setenv", "HOME", "/home/sandbox",
                "--setenv", "PATH", "/home/sandbox/.local/bin:/usr/bin:/bin",
                "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
                "--",
                "/bin/sh",
                "-eu",
                "-c",
                (
                    "./bootstrap.sh --profile full --target both --plan ai-pro --dry-run >/dev/null && "
                    "./bootstrap.sh --profile full --target both --plan ai-pro >/dev/null && "
                    "./bootstrap.sh --doctor >/dev/null && "
                    "./bootstrap.sh --uninstall >/dev/null && "
                    '[ -z "$(ls -A /home/sandbox)" ]'
                ),
            ]
        )
        res = subprocess.run(bwrap_cmd, capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, f"bwrap bare-Linux smoke test failed: {res.stderr}")

    def test_07_bootstrap_help_works_from_outside_repo_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-cwd-") as td:
            res = subprocess.run(
                [str(BOOTSTRAP_SH), "--help"],
                cwd=td,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"bootstrap.sh --help failed outside repo root: {res.stderr}")
            self.assertIn("--rust-src", res.stdout)

    def test_08_rust_src_idempotency_and_atlas_lint_backup_restore(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-rust-") as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            env = make_isolated_env(home)

            # Pre-existing unmanaged user atlas-lint must be backed up and restored on uninstall
            bin_home = home / ".local" / "bin"
            bin_home.mkdir(parents=True)
            user_lint = bin_home / "atlas-lint"
            user_lint.write_text("#!/bin/sh\necho user-original-lint\n", encoding="utf-8")
            user_lint.chmod(0o755)

            # Minimal read-only fake Rust workspace + mock cargo on PATH
            rust_src = root / "fake-rust"
            rust_src.mkdir()
            (rust_src / "Cargo.toml").write_text("[workspace]\nmembers = []\n", encoding="utf-8")

            mock_bin = root / "mock-bin"
            mock_bin.mkdir()
            mock_cargo = mock_bin / "cargo"
            mock_cargo.write_text(
                "#!/usr/bin/env python3\n"
                "import os, pathlib, sys\n"
                "target = pathlib.Path(os.environ['CARGO_TARGET_DIR']) / 'release'\n"
                "target.mkdir(parents=True, exist_ok=True)\n"
                "for name in ('atlas-rs', 'vault-ctl', 'research-rs'):\n"
                "    p = target / name\n"
                "    if name == 'atlas-rs':\n"
                "        p.write_text('#!/bin/sh\\necho \"Atlas lint: 8 files checked, 0 errors, 0 warnings.\"\\n')\n"
                "    else:\n"
                "        p.write_text('#!/bin/sh\\necho ' + name + '\\n')\n"
                "    p.chmod(0o755)\n",
                encoding="utf-8",
            )
            mock_cargo.chmod(0o755)
            env["PATH"] = f"{mock_bin}:{env['PATH']}"

            # 1. First install with --rust-src
            rc1, p1, err1 = run_bootstrap(
                ["--profile", "full", "--rust-src", str(rust_src), "--skip-packages"],
                env,
            )
            self.assertEqual(rc1, 0, f"rust-src install1 failed: {err1}")
            self.assertEqual(p1["rust_crates"], ["atlas-rs", "vault-ctl", "research-rs"])
            self.assertEqual(
                p1["changed_count"] + p1["unchanged_count"],
                p1["total_entries"],
                f"install1 counts mismatch: {p1}",
            )
            self.assertTrue((bin_home / "atlas-rs").is_file())
            self.assertTrue((bin_home / "vault-ctl").is_file())
            self.assertTrue((bin_home / "research-rs").is_file())
            self.assertTrue(user_lint.is_symlink())
            self.assertEqual(os.readlink(user_lint), str(bin_home / "atlas-rs"))

            # 2. Idempotent second install with --rust-src
            rc2, p2, err2 = run_bootstrap(
                ["--profile", "full", "--rust-src", str(rust_src), "--skip-packages"],
                env,
            )
            self.assertEqual(rc2, 0, f"rust-src install2 failed: {err2}")
            self.assertEqual(p2["changed_count"], 0, f"expected 0 changed on rerun, got: {p2}")
            self.assertEqual(p2["unchanged_count"], p2["total_entries"], f"rerun counts mismatch: {p2}")

            # 3. Uninstall restores original unmanaged atlas-lint and removes Rust binaries
            rcu, pu, erru = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rcu, 0, f"uninstall failed: {erru}")
            self.assertFalse((bin_home / "atlas-rs").exists())
            self.assertFalse((bin_home / "vault-ctl").exists())
            self.assertFalse((bin_home / "research-rs").exists())
            self.assertTrue(user_lint.is_file() and not user_lint.is_symlink())
            self.assertIn("user-original-lint", user_lint.read_text(encoding="utf-8"))
            self.assertGreaterEqual(pu["restored_backups"], 1)

    def test_09_keep_cargo_cache_persists_and_cleans_on_uninstall(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-kcc-") as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            env = make_isolated_env(home)

            rust_src = root / "fake-rust"
            rust_src.mkdir()
            (rust_src / "Cargo.toml").write_text("[workspace]\nmembers = []\n", encoding="utf-8")

            mock_bin = root / "mock-bin"
            mock_bin.mkdir()
            mock_cargo = mock_bin / "cargo"
            mock_cargo.write_text(
                "#!/usr/bin/env python3\n"
                "import os, pathlib\n"
                "target = pathlib.Path(os.environ['CARGO_TARGET_DIR'])\n"
                "rel = target / 'release'\n"
                "rel.mkdir(parents=True, exist_ok=True)\n"
                "counter = target / 'build_count.txt'\n"
                "n = int(counter.read_text()) + 1 if counter.is_file() else 1\n"
                "counter.write_text(str(n))\n"
                "for name in ('atlas-rs', 'vault-ctl', 'research-rs'):\n"
                "    p = rel / name\n"
                "    if name == 'atlas-rs':\n"
                "        p.write_text('#!/bin/sh\\necho \"8 files checked, 0 errors, 0 warnings.\"\\n')\n"
                "    else:\n"
                "        p.write_text('#!/bin/sh\\necho ' + name + '\\n')\n"
                "    p.chmod(0o755)\n",
                encoding="utf-8",
            )
            mock_cargo.chmod(0o755)
            env["PATH"] = f"{mock_bin}:{env['PATH']}"

            rc1, p1, err1 = run_bootstrap(
                ["--profile", "research", "--rust-src", str(rust_src), "--keep-cargo-cache", "--skip-packages"],
                env,
            )
            self.assertEqual(rc1, 0, err1)
            self.assertTrue(p1["keep_cargo_cache"])
            cache_dir = home / ".cache" / "agy-kit" / "cargo-target"
            self.assertTrue((cache_dir / "build_count.txt").is_file())
            self.assertEqual((cache_dir / "build_count.txt").read_text(encoding="utf-8"), "1")

            rc2, p2, err2 = run_bootstrap(
                ["--profile", "research", "--rust-src", str(rust_src), "--keep-cargo-cache", "--skip-packages"],
                env,
            )
            self.assertEqual(rc2, 0, err2)
            self.assertEqual(p2["changed_count"], 0)
            self.assertEqual((cache_dir / "build_count.txt").read_text(encoding="utf-8"), "2")

            rcu, _, erru = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rcu, 0, erru)
            self.assertFalse(cache_dir.exists())
            self.assertEqual(list(home.iterdir()), [])

    def test_10_rust_tarball_packager_install_doctor_backup_and_security_rejections(self) -> None:
        import io
        import shutil
        import tarfile

        if not shutil.which("zstd"):
            self.skipTest("zstd CLI not installed on host")

        packager = REPO_ROOT / "scripts" / "package_rust_release.py"
        with tempfile.TemporaryDirectory(prefix="agy-kit-tarball-") as td:
            root = Path(td)
            src_bins = root / "release"
            src_bins.mkdir()
            (src_bins / "atlas-rs").write_text(
                '#!/bin/sh\necho "Atlas lint: 8 files checked, 0 errors, 0 warnings."\n',
                encoding="utf-8",
            )
            (src_bins / "vault-ctl").write_text("#!/bin/sh\necho vault-ctl\n", encoding="utf-8")
            (src_bins / "research-rs").write_text("#!/bin/sh\necho research-rs\n", encoding="utf-8")
            for b in ("atlas-rs", "vault-ctl", "research-rs"):
                (src_bins / b).chmod(0o755)

            tarball = root / "agy-kit-rust-linux-x86_64.tar.zst"
            pkg_proc = subprocess.run(
                [sys.executable, "-B", str(packager), "--bin-dir", str(src_bins), "--output", str(tarball), "--level", "3"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pkg_proc.returncode, 0, pkg_proc.stderr)
            pkg_meta = json.loads(pkg_proc.stdout)
            self.assertEqual(pkg_meta["status"], "packaged")
            self.assertTrue(tarball.is_file())

            # 1. Dry-run verifies tarball with zero mutations
            dry_home = root / "dry-home"
            dry_home.mkdir()
            rc_d, p_d, err_d = run_bootstrap(
                ["--profile", "full", "--rust-tarball", str(tarball), "--dry-run"],
                make_isolated_env(dry_home),
            )
            self.assertEqual(rc_d, 0, err_d)
            self.assertEqual(p_d["rust_crates"], ["atlas-rs", "vault-ctl", "research-rs"])
            self.assertEqual(list(dry_home.iterdir()), [])

            # 2. Full install with pre-existing unmanaged atlas-lint -> doctor -> rerun -> uninstall restore
            home = root / "home"
            bin_home = home / ".local" / "bin"
            bin_home.mkdir(parents=True)
            user_lint = bin_home / "atlas-lint"
            user_lint.write_text("#!/bin/sh\necho original-unmanaged-lint\n", encoding="utf-8")
            user_lint.chmod(0o755)
            env = make_isolated_env(home)

            rc1, p1, err1 = run_bootstrap(["--profile", "full", "--rust-tarball", str(tarball)], env)
            self.assertEqual(rc1, 0, err1)
            self.assertEqual(p1["rust_crates"], ["atlas-rs", "vault-ctl", "research-rs"])
            self.assertTrue(user_lint.is_symlink())
            self.assertEqual(os.readlink(user_lint), str(bin_home / "atlas-rs"))

            rc_doc, p_doc, err_doc = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc, 0, f"{p_doc} / {err_doc}")
            self.assertEqual(p_doc["status"], "pass")

            rc2, p2, err2 = run_bootstrap(["--profile", "full", "--rust-tarball", str(tarball)], env)
            self.assertEqual(rc2, 0, err2)
            self.assertEqual(p2["changed_count"], 0)

            rcu, pu, erru = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rcu, 0, erru)
            self.assertFalse((bin_home / "atlas-rs").exists())
            self.assertTrue(user_lint.is_file() and not user_lint.is_symlink())
            self.assertIn("original-unmanaged-lint", user_lint.read_text(encoding="utf-8"))
            self.assertGreaterEqual(pu["restored_backups"], 1)

            # 3. Security rejections: checksum mismatch, path traversal, symlink member
            def _make_tar_zst(dest_path: Path, members: list[tuple[tarfile.TarInfo, bytes | None]]) -> None:
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as tf:
                    for info, payload in members:
                        if payload is None:
                            tf.addfile(info)
                        else:
                            info.size = len(payload)
                            tf.addfile(info, io.BytesIO(payload))
                subprocess.run(
                    ["zstd", "-q", "-f", "-1", "-o", str(dest_path), "-"],
                    input=buf.getvalue(),
                    check=True,
                )

            bad_sha_tb = root / "bad-sha.tar.zst"
            _make_tar_zst(
                bad_sha_tb,
                [
                    (tarfile.TarInfo("atlas-rs"), b"tampered"),
                    (tarfile.TarInfo("vault-ctl"), b"v"),
                    (tarfile.TarInfo("research-rs"), b"r"),
                    (
                        tarfile.TarInfo("SHA256SUMS"),
                        (
                            f"{'0' * 64}  atlas-rs\n"
                            f"{'0' * 64}  vault-ctl\n"
                            f"{'0' * 64}  research-rs\n"
                        ).encode("utf-8"),
                    ),
                ],
            )
            trav_tb = root / "traversal.tar.zst"
            _make_tar_zst(trav_tb, [(tarfile.TarInfo("../evil"), b"boom")])

            sym_info = tarfile.TarInfo("atlas-rs")
            sym_info.type = tarfile.SYMTYPE
            sym_info.linkname = "/etc/passwd"
            sym_tb = root / "symlink.tar.zst"
            _make_tar_zst(sym_tb, [(sym_info, None)])

            for label, bad_tb in (("checksum", bad_sha_tb), ("traversal", trav_tb), ("symlink", sym_tb)):
                sec_home = root / f"sec-{label}"
                sec_home.mkdir()
                rc_bad, _, err_bad = run_bootstrap(
                    ["--profile", "research", "--rust-tarball", str(bad_tb)],
                    make_isolated_env(sec_home),
                )
                self.assertNotEqual(rc_bad, 0, f"Expected {label} tarball to be rejected")
                self.assertEqual(
                    list(sec_home.iterdir()),
                    [],
                    f"Rejected {label} tarball must not mutate destination $HOME ({err_bad})",
                )

    def test_11_plan_dials_validation_persistence_and_router_integration(self) -> None:
        from agy_kit.config import VALID_PLANS

        expected_12 = {
            "free",
            "ai-plus",
            "ai-pro-trial",
            "ai-pro",
            "ai-ultra",
            "workspace-starter",
            "team-standard",
            "team-premium",
            "workspace-payg",
            "gcp-payg",
            "gemini-enterprise",
            "local-only",
        }
        self.assertEqual(set(VALID_PLANS), expected_12)

        with tempfile.TemporaryDirectory(prefix="agy-kit-plan-") as td:
            home = Path(td) / "home"
            home.mkdir()
            env = make_isolated_env(home)

            # Invalid plan rejected with exit code 2
            proc_bad = subprocess.run(
                [str(BOOTSTRAP_SH), "--profile", "core", "--plan", "invalid-dial-xyz"],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_bad.returncode, 2)

            # Every one of the 12 dials validates cleanly via load_config
            for dial in VALID_PLANS:
                c = load_config(REPO_ROOT, profile_override="core", plan_override=dial, env=env)
                self.assertEqual(c.plan, dial)

            # Install core with --plan gcp-payg -> persisted plan.json + wired CLIs & time_awareness
            rc, payload, err = run_bootstrap(["--profile", "core", "--plan", "gcp-payg"], env)
            self.assertEqual(rc, 0, err)
            self.assertEqual(payload["plan"], "gcp-payg")
            plan_json = home / ".config" / "agy-kit" / "plan.json"
            self.assertTrue(plan_json.is_file())
            self.assertEqual(plan_json.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(plan_json.read_text(encoding="utf-8"))["plan"], "gcp-payg")

            rc_doc, p_doc, err_doc = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc, 0, f"{p_doc} / {err_doc}")
            self.assertIn("plan_config", p_doc["checks"])

            # Mutating plan.json causes --doctor to fail (rc == 1), and re-install heals it
            orig_plan_bytes = plan_json.read_bytes()
            plan_json.write_text('{"plan": "tampered"}\n', encoding="utf-8")
            rc_doc_bad, p_doc_bad, _ = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc_bad, 1, f"Expected --doctor to fail on tampered plan.json: {p_doc_bad}")
            self.assertEqual(p_doc_bad["status"], "fail")
            self.assertTrue(p_doc_bad["errors"])
            plan_json.write_bytes(orig_plan_bytes)

            # agy-route-model picks up persisted gcp-payg plan automatically
            rm_proc = subprocess.run(
                [
                    str(home / ".local" / "bin" / "agy-route-model"),
                    "--no-llm",
                    "--json",
                    "Design AVX-512 SIMD kernel with Proof Ladder and red-team security audit",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(rm_proc.returncode, 0, rm_proc.stderr)
            rm_out = json.loads(rm_proc.stdout)
            self.assertEqual(rm_out["plan"], "gcp-payg")
            self.assertEqual(rm_out["depth"], "D2")
            self.assertEqual(rm_out["model_id"], "gemini-4-argon")

            # agy-smart picks up persisted gcp-payg plan in dry-run mode
            sm_proc = subprocess.run(
                [str(home / ".local" / "bin" / "agy-smart"), "--no-llm", "--json", "Fix typo in README.md"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(sm_proc.returncode, 0, sm_proc.stderr)
            sm_out = json.loads(sm_proc.stdout)
            self.assertEqual(sm_out["routing"]["plan"], "gcp-payg")
            self.assertFalse(sm_out["executed"])

            # time_awareness.py hook executes cleanly and writes 60s burn_cache.json with gcp-payg
            ta_proc = subprocess.run(
                [str(home / ".config" / "agy" / "scripts" / "time_awareness.py")],
                input=json.dumps(
                    {"hookEventName": "PreInvocation", "invocationNum": 0, "conversationId": "conv-plan-test"}
                ),
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ta_proc.returncode, 0, ta_proc.stderr)
            ta_out = json.loads(ta_proc.stdout)
            self.assertIn("session start (turn 1)", ta_out["injectSteps"][0]["systemMessage"]["systemMessage"])
            burn_cache = home / ".local" / "state" / "agy-router" / "burn_cache.json"
            self.assertTrue(burn_cache.is_file())
            self.assertEqual(burn_cache.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(burn_cache.read_text(encoding="utf-8"))["plan"], "gcp-payg")

    def test_12_opencode_target_both_and_standalone_lifecycle_with_backup_restore(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-oc-") as td:
            root = Path(td)
            home = root / "home-both"
            oc_dir = home / ".config" / "opencode"
            oc_dir.mkdir(parents=True)
            pre_agents = oc_dir / "AGENTS.md"
            orig_text = "# User Existing OpenCode Rules\nDo not lose this.\n"
            pre_agents.write_text(orig_text, encoding="utf-8")
            env = make_isolated_env(home)

            rc1, p1, err1 = run_bootstrap(
                ["--profile", "full", "--target", "both", "--plan", "ai-pro"],
                env,
            )
            self.assertEqual(rc1, 0, err1)
            self.assertEqual(p1["target"], "both")
            self.assertEqual(p1["plan"], "ai-pro")
            self.assertEqual(p1["backed_up_count"], 1)

            oc_agents_text = pre_agents.read_text(encoding="utf-8")
            self.assertIn("Plan: `ai-pro`", oc_agents_text)
            self.assertIn("orchestrator-carbon", oc_agents_text)
            oc_router = oc_dir / "agy-router.json"
            self.assertTrue(oc_router.is_file())
            router_doc = json.loads(oc_router.read_text(encoding="utf-8"))
            self.assertEqual(router_doc["plan"], "ai-pro")
            self.assertEqual(router_doc["adapter"], "opencode")

            rc_doc, p_doc, err_doc = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc, 0, f"{p_doc} / {err_doc}")
            self.assertIn("opencode_adapter", p_doc["checks"])

            # Installed agy-audit-baseline also passes cleanly under --target both
            audit_proc = subprocess.run(
                [str(home / ".local" / "bin" / "agy-audit-baseline"), "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(audit_proc.returncode, 0, audit_proc.stderr or audit_proc.stdout)
            self.assertTrue(json.loads(audit_proc.stdout)["ok"])

            # Verify installed agy-harness-scout CLI passes offline dry-run in isolated environment
            scout_proc = subprocess.run(
                [str(home / ".local" / "bin" / "agy-harness-scout"), "--dry-run", "--offline", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(scout_proc.returncode, 0, scout_proc.stderr or scout_proc.stdout)
            scout_payload = json.loads(scout_proc.stdout)
            self.assertTrue(scout_payload["dry_run"])
            self.assertEqual(scout_payload["trajectory"]["agy_sessions_scanned"], 0)

            # Idempotent rerun
            rc2, p2, err2 = run_bootstrap(
                ["--profile", "full", "--target", "both", "--plan", "ai-pro"],
                env,
            )
            self.assertEqual(rc2, 0, err2)
            self.assertEqual(p2["changed_count"], 0)

            # Uninstall restores pre-existing AGENTS.md and removes agy-router.json
            rcu, pu, erru = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rcu, 0, erru)
            self.assertEqual(pu["restored_backups"], 1)
            self.assertEqual(pre_agents.read_text(encoding="utf-8"), orig_text)
            self.assertFalse(oc_router.exists())

            # Standalone --target opencode in an empty $HOME skips ~/.gemini/config and uninstalls spotlessly
            home_oc = root / "home-oc-only"
            home_oc.mkdir()
            env_oc = make_isolated_env(home_oc)
            rc_oc, p_oc, err_oc = run_bootstrap(
                ["--profile", "core", "--target", "opencode", "--plan", "local-only"],
                env_oc,
            )
            self.assertEqual(rc_oc, 0, err_oc)
            self.assertEqual(p_oc["target"], "opencode")
            self.assertFalse((home_oc / ".gemini").exists())
            self.assertTrue((home_oc / ".config" / "opencode" / "AGENTS.md").is_file())
            self.assertTrue((home_oc / ".config" / "opencode" / "agy-router.json").is_file())

            rc_oc_doc, p_oc_doc, err_oc_doc = run_bootstrap(["--doctor"], env_oc)
            self.assertEqual(rc_oc_doc, 0, f"{p_oc_doc} / {err_oc_doc}")
            self.assertIn("opencode_adapter", p_oc_doc["checks"])

            rc_oc_un, _, err_oc_un = run_bootstrap(["--uninstall"], env_oc)
            self.assertEqual(rc_oc_un, 0, err_oc_un)
            self.assertEqual(list(home_oc.iterdir()), [])

    def test_13_set_plan_fast_path_switches_dials_preserves_manifest_and_backups(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-setplan-") as td:
            root = Path(td)
            home = root / "home"
            oc_dir = home / ".config" / "opencode"
            oc_dir.mkdir(parents=True)
            pre_agents = oc_dir / "AGENTS.md"
            orig_agents = "# Pre-existing User OpenCode Instructions\nKeep intact.\n"
            pre_agents.write_text(orig_agents, encoding="utf-8")
            env = make_isolated_env(home)

            # Missing manifest fails cleanly
            rc_no_man, _, _ = run_bootstrap(["--set-plan", "ai-pro"], env)
            self.assertNotEqual(rc_no_man, 0)

            # Install full + both + ai-ultra
            rc1, p1, err1 = run_bootstrap(
                ["--profile", "full", "--target", "both", "--plan", "ai-ultra"],
                env,
            )
            self.assertEqual(rc1, 0, err1)
            self.assertEqual(p1["plan"], "ai-ultra")
            self.assertEqual(p1["backed_up_count"], 1)

            # Seed burn_cache.json and record untouched file stats
            burn_cache = home / ".local" / "state" / "agy-router" / "burn_cache.json"
            burn_cache.parent.mkdir(parents=True, exist_ok=True)
            burn_cache.write_text('{"plan":"ai-ultra","ts":1}\n', encoding="utf-8")
            skill_file = home / ".config" / "agy" / "skills" / "hq" / "SKILL.md"
            vault_file = home / ".local" / "share" / "atlas" / "00-ATLAS.md"
            skill_stat_before = (skill_file.stat().st_ino, skill_file.stat().st_mtime_ns)
            vault_stat_before = (vault_file.stat().st_ino, vault_file.stat().st_mtime_ns)

            # Invalid dial rejected with Exit 2
            rc_bad, _, _ = run_bootstrap(["--set-plan", "not-a-real-dial"], env)
            self.assertEqual(rc_bad, 2)
            self.assertTrue(burn_cache.is_file(), "Invalid --set-plan must not mutate state")

            # Fast-path switch: ai-ultra -> ai-pro
            rc_pro, p_pro, err_pro = run_bootstrap(["--set-plan", "ai-pro"], env)
            self.assertEqual(rc_pro, 0, err_pro)
            self.assertEqual(p_pro["status"], "updated")
            self.assertEqual(p_pro["previous_plan"], "ai-ultra")
            self.assertEqual(p_pro["plan"], "ai-pro")
            self.assertEqual(p_pro["profile"], "full")
            self.assertEqual(p_pro["target"], "both")
            self.assertTrue(p_pro["burn_cache_invalidated"])
            self.assertFalse(burn_cache.exists())

            plan_path = home / ".config" / "agy-kit" / "plan.json"
            self.assertEqual(plan_path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(plan_path.read_text(encoding="utf-8"))["plan"], "ai-pro")
            self.assertIn("Profile: `full` | Plan: `ai-pro`", (home / ".config" / "agy" / "GEMINI.md").read_text(encoding="utf-8"))
            self.assertIn("Profile: `full` | Plan: `ai-pro`", pre_agents.read_text(encoding="utf-8"))
            self.assertEqual(json.loads((oc_dir / "agy-router.json").read_text(encoding="utf-8"))["plan"], "ai-pro")

            # Unchanged skill/vault files were not rewritten
            self.assertEqual((skill_file.stat().st_ino, skill_file.stat().st_mtime_ns), skill_stat_before)
            self.assertEqual((vault_file.stat().st_ino, vault_file.stat().st_mtime_ns), vault_stat_before)

            # --doctor stays PASS after --set-plan
            rc_doc1, p_doc1, err_doc1 = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc1, 0, f"{p_doc1} / {err_doc1}")
            self.assertEqual(p_doc1["plan"], "ai-pro")

            # Fast-path switch: ai-pro -> local-only
            rc_loc, p_loc, err_loc = run_bootstrap(["--set-plan", "local-only"], env)
            self.assertEqual(rc_loc, 0, err_loc)
            self.assertEqual(p_loc["previous_plan"], "ai-pro")
            self.assertEqual(p_loc["plan"], "local-only")
            self.assertFalse(p_loc["burn_cache_invalidated"])
            self.assertIn("local-qwen4/qwen4-35b-a3b", (home / ".config" / "agy" / "GEMINI.md").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((oc_dir / "agy-router.json").read_text(encoding="utf-8"))["plan"], "local-only")

            rc_doc2, p_doc2, err_doc2 = run_bootstrap(["--doctor"], env)
            self.assertEqual(rc_doc2, 0, f"{p_doc2} / {err_doc2}")
            self.assertEqual(p_doc2["plan"], "local-only")

            # Uninstall still restores pre-existing AGENTS.md backup intact
            rc_un, p_un, err_un = run_bootstrap(["--uninstall"], env)
            self.assertEqual(rc_un, 0, err_un)
            self.assertEqual(p_un["restored_backups"], 1)
            self.assertEqual(pre_agents.read_text(encoding="utf-8"), orig_agents)

            # Also verify --copy strategy updates copied GEMINI.md / AGENTS.md mirrors cleanly
            home_copy = root / "home-copy"
            home_copy.mkdir()
            env_copy = make_isolated_env(home_copy)
            rc_c1, _, err_c1 = run_bootstrap(["--profile", "core", "--copy", "--plan", "ai-ultra"], env_copy)
            self.assertEqual(rc_c1, 0, err_c1)
            rc_c2, _, err_c2 = run_bootstrap(["--set-plan", "free"], env_copy)
            self.assertEqual(rc_c2, 0, err_c2)
            rc_cdoc, p_cdoc, err_cdoc = run_bootstrap(["--doctor"], env_copy)
            self.assertEqual(rc_cdoc, 0, f"{p_cdoc} / {err_cdoc}")
            self.assertEqual(p_cdoc["plan"], "free")
            rc_cun, _, err_cun = run_bootstrap(["--uninstall"], env_copy)
            self.assertEqual(rc_cun, 0, err_cun)
            self.assertEqual(list(home_copy.iterdir()), [])

    def test_14_verify_sig_fail_closed_and_mock_verifiers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agy-kit-sig-") as td:
            root = Path(td)
            bins_src = root / "bins"
            bins_src.mkdir()
            for name in ("atlas-rs", "vault-ctl", "research-rs"):
                bp = bins_src / name
                if name == "atlas-rs":
                    bp.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
                else:
                    bp.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
                bp.chmod(0o755)

            tarball = root / "agy-kit-rust-linux-x86_64.tar.zst"
            packager = REPO_ROOT / "scripts" / "package_rust_release.py"
            pkg_proc = subprocess.run(
                [sys.executable, "-B", str(packager), "--bin-dir", str(bins_src), "--output", str(tarball)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(pkg_proc.returncode, 0, pkg_proc.stderr)

            minisig = root / "agy-kit-rust-linux-x86_64.tar.zst.minisig"
            minisig.write_text("untrusted comment: mock sig\nMOCKSIG\n", encoding="utf-8")
            mini_pub = root / "release.pub"
            mini_pub.write_text("untrusted comment: minisign public key\nRWTESTPUBLICKEY000000000000000000000000000000000\n", encoding="utf-8")

            cosig = root / "agy-kit-rust-linux-x86_64.tar.zst.sig"
            cosig.write_text("MOCKCOSIGNSIG\n", encoding="utf-8")
            co_pub = root / "cosign.pub"
            co_pub.write_text("-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE\n-----END PUBLIC KEY-----\n", encoding="utf-8")

            # CLI validation: --verify-sig without --rust-tarball or without --pubkey -> Exit 2
            home_val = root / "home-val"
            home_val.mkdir()
            env_val = make_isolated_env(home_val)
            rc_notb, _, _ = run_bootstrap(
                ["--profile", "research", "--verify-sig", str(minisig), "--pubkey", str(mini_pub)],
                env_val,
            )
            self.assertEqual(rc_notb, 2)
            rc_nopub, _, _ = run_bootstrap(
                ["--profile", "research", "--rust-tarball", str(tarball), "--verify-sig", str(minisig)],
                env_val,
            )
            self.assertEqual(rc_nopub, 2)
            self.assertEqual(list(home_val.iterdir()), [])

            # Fail closed when verifier binary is missing from PATH
            home_miss = root / "home-miss"
            home_miss.mkdir()
            env_miss = make_isolated_env(home_miss)
            # Build clean bin dir containing bash, dirname, python3, zstd (NO minisign/cosign)
            clean_bin = root / "clean-bin"
            clean_bin.mkdir()
            for tool in ("bash", "dirname", "python3", "zstd"):
                tpath = shutil.which(tool)
                if tpath:
                    (clean_bin / tool).symlink_to(tpath)
            env_miss["PATH"] = str(clean_bin)

            rc_miss, _, err_miss = run_bootstrap(
                [
                    "--profile",
                    "research",
                    "--rust-tarball",
                    str(tarball),
                    "--verify-sig",
                    str(minisig),
                    "--pubkey",
                    str(mini_pub),
                ],
                env_miss,
            )
            self.assertNotEqual(rc_miss, 0)
            self.assertIn("minisign", err_miss.lower())
            self.assertEqual(list(home_miss.iterdir()), [], "Missing verifier must write zero files")

            # Fail closed on invalid signature (mock minisign exits 1)
            mock_fail_bin = root / "mock-fail-bin"
            mock_fail_bin.mkdir()
            (mock_fail_bin / "minisign").write_text("#!/usr/bin/env bash\necho 'Signature verification failed' >&2\nexit 1\n", encoding="utf-8")
            (mock_fail_bin / "minisign").chmod(0o755)
            home_bad = root / "home-bad"
            home_bad.mkdir()
            env_bad = make_isolated_env(home_bad)
            env_bad["PATH"] = f"{mock_fail_bin}:{clean_bin}"

            rc_bad, _, err_bad = run_bootstrap(
                [
                    "--profile",
                    "research",
                    "--rust-tarball",
                    str(tarball),
                    "--verify-sig",
                    str(minisig),
                    "--pubkey",
                    str(mini_pub),
                ],
                env_bad,
            )
            self.assertNotEqual(rc_bad, 0)
            self.assertIn("verification failed", err_bad.lower())
            self.assertEqual(list(home_bad.iterdir()), [], "Invalid signature must write zero files")

            # Succeed when mock minisign and mock cosign validate exact arguments
            mock_ok_bin = root / "mock-ok-bin"
            mock_ok_bin.mkdir()
            (mock_ok_bin / "minisign").write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                '[[ "$1" == "-Vm" && -f "$2" && "$3" == "-x" && -f "$4" && "$5" == "-p" && -f "$6" ]]\n',
                encoding="utf-8",
            )
            (mock_ok_bin / "minisign").chmod(0o755)
            (mock_ok_bin / "cosign").write_text(
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                '[[ "$1" == "verify-blob" && "$2" == "--key" && -f "$3" && "$4" == "--signature" && -f "$5" && -f "$6" ]]\n',
                encoding="utf-8",
            )
            (mock_ok_bin / "cosign").chmod(0o755)

            home_ok1 = root / "home-ok-mini"
            home_ok1.mkdir()
            env_ok1 = make_isolated_env(home_ok1)
            env_ok1["PATH"] = f"{mock_ok_bin}:{clean_bin}"
            rc_ok1, p_ok1, err_ok1 = run_bootstrap(
                [
                    "--profile",
                    "research",
                    "--rust-tarball",
                    str(tarball),
                    "--verify-sig",
                    str(minisig),
                    "--pubkey",
                    str(mini_pub),
                ],
                env_ok1,
            )
            self.assertEqual(rc_ok1, 0, err_ok1)
            self.assertEqual(p_ok1["rust_crates"], ["atlas-rs", "vault-ctl", "research-rs"])
            rc_d1, _, err_d1 = run_bootstrap(["--doctor"], env_ok1)
            self.assertEqual(rc_d1, 0, err_d1)

            home_ok2 = root / "home-ok-cosign"
            home_ok2.mkdir()
            env_ok2 = make_isolated_env(home_ok2)
            env_ok2["PATH"] = f"{mock_ok_bin}:{clean_bin}"
            rc_ok2, p_ok2, err_ok2 = run_bootstrap(
                [
                    "--profile",
                    "research",
                    "--rust-tarball",
                    str(tarball),
                    "--verify-sig",
                    str(cosig),
                    "--pubkey",
                    str(co_pub),
                ],
                env_ok2,
            )
            self.assertEqual(rc_ok2, 0, err_ok2)
            self.assertEqual(p_ok2["rust_crates"], ["atlas-rs", "vault-ctl", "research-rs"])
            rc_d2, _, err_d2 = run_bootstrap(["--doctor"], env_ok2)
            self.assertEqual(rc_d2, 0, err_d2)


if __name__ == "__main__":
    unittest.main()
