# `agy-kit` Build & Verification Checklist

- [x] Phase 1: Grounded literature review (`research-rs` Tier 0/1) -> `docs/01-literature-review.md` & `SPEC.md`
- [x] Phase 2: Modular profile matrix & XDG config schema (`agy-kit.example.toml`, `agy_kit/config.py`)
- [x] Phase 3: Idempotent bare-Linux installer, state manifest, distro package adapters, `--dry-run`, `--doctor`, `--uninstall` (`bootstrap.sh`, `agy_kit/`)
- [x] Phase 4: Sanitized portable templates & modules (directives, 15 hook/guard scripts, 14 core skills, Atlas `L0-L3` vault starter + `--rust-src` builder, systemd user units, local `decision_engine` & `ntfy` templates)
- [x] Phase 5: Hard verification gates (`tests/test_no_pii_or_secrets.py`, `tests/test_bootstrap_lifecycle.py`, and `bwrap --unshare-net` bare-Linux smoke test)
- [x] Phase 6: Engineer-grade showcase `README.md` with Mermaid architecture diagram, guarantees, profile table, and 60s quickstart
- [x] Phase 7: Atlas L3 handoff note and `atlas-lint --strict` verification (`Exit 0`)
- [x] v2.1 Release Polish: Apache-2.0 `LICENSE` (`Acidburn0x90`) + `SECURITY.md`, `--set-plan <dial>` `<50 ms` fast-path, read-only `homelab-rs` A/B size/speed benchmark (`panic="abort"` + `opt-level="s"`), `.github/workflows/release.yml` (x86_64 + ARM64 + Cosign/Minisign), and fail-closed `--verify-sig`/`--pubkey`
- [x] Wave 4D Sync & Public Push: Anchor `.gitignore` (`/build/`, `/dist/`, `/target/` so `modules/skills/build/SKILL.md` is tracked), sync Wave 1–3 `/hq` skill upgrades, add XDG-portable `agy-eval`/`paper_radar`/federated `research-rs` docs for GitDiagram & CS readers, verify 100% Zero-PII & lifecycle tests, commit on `main`, and publish `Acidburn0x90/agy-kit`
