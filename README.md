# `agy-kit` — Bare-Linux Deterministic Agent Harness & Bootstrapper

[![CI](https://github.com/Acidburn0x90/agy-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/Acidburn0x90/agy-kit/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![GitDiagram](https://img.shields.io/badge/Architecture-GitDiagram-6366f1.svg)](https://gitdiagram.com/Acidburn0x90/agy-kit)

Portable, secret-free, 100% Python-stdlib + POSIX/bash bootstrapper and guardrail harness for **Antigravity CLI** and **OpenCode** on Linux.

`agy-kit` separates a shareable **Core Engine** (lifecycle hooks, SQLite WAL cross-session edit locks, token/stream caps, Polkit privilege rewrites, `bubblewrap` sandboxing, modular workflow skills, and a progressive `L0 -> L3` knowledge vault) from a user's **Personal Profile** (local XDG directories, private network endpoints, and `0600` runtime credential files) — and pairs cleanly with the companion **Automatic R&D & Evaluation Stack** (`agy-eval` on UK AISI `inspect_ai`, stdlib `paper_radar`, and federated academic retrieval in `research-rs`).

> **New here or evaluating the engineering?** Start with **[docs/SYSTEM-QUICKREF.md](docs/SYSTEM-QUICKREF.md)** — a 1-page architecture brief, real benchmark summary, 5-minute live demo, and skeptical CS-major FAQ.

> **Why deterministic guardrails beat prompt wishes:** Prompts are probabilistic suggestions — under long context or concurrent load, models forget them. `agy-kit` puts hard code gates (`agy_shell_lex.py` POSIX shell parsing, `bwrap --new-session` sandboxing, `0600` SQLite WAL CAS edit leases, `polkit_guard.py`, and mutation-tested `prove-it --verify` / `agy-eval`) *between* the agent and the OS. Every tool call, diff, and test run is plain, inspectable, and reproducible.

---

## Architecture

```mermaid
flowchart TB
    subgraph Core["Core Engine (agy-kit Repository — Zero PII / Zero Secrets)"]
        CLI["bootstrap.sh + agy_kit (Python 3.11+ stdlib)"]
        Hooks["Deterministic Hook Harness (PreToolUse / PostToolUse / Stop)"]
        Skills["Workflow Skills (/hq, /audit, /build, /test, /review, /ship, /spec, /security-and-hardening)"]
        AtlasTmpl["Progressive Atlas Starter (L0 -> L1 -> L2 -> L3 + atlas-lint)"]
        Units["Optional Integrations (systemd --user timers, decision_engine, harness_scout, ntfy)"]
    end

    subgraph Personal["Personal Profile (Local XDG Environment — Untracked)"]
        Toml["agy-kit.toml (Local XDG & Profile Overrides)"]
        Keys["$XDG_CONFIG_HOME/keys/* (0700 dir / 0600 runtime secrets)"]
        Manifest["$XDG_STATE_HOME/agy-kit/manifest.json (Hashes, Symlinks, Backups)"]
        CoordDB["$XDG_STATE_HOME/agy-coord/coord.db (SQLite WAL CAS Leases)"]
        LiveVault["$XDG_DATA_HOME/atlas (User Knowledge Graph)"]
    end

    subgraph AutoRD["Companion Automatic R&D & Eval Stack (XDG-Portable)"]
        Radar["paper_radar (Stdlib HF Daily Papers + arXiv Atom cs.AI/cs.MA/cs.SE)"]
        ResearchRS["research-rs (Rust Federated Retrieval: OpenAlex, arXiv, Crossref, HN Algolia)"]
        AgyEval["agy-eval (UK AISI inspect_ai: Ablation, ROI Sweep, JEV Blind Judge)"]
    end

    subgraph Loop["Deterministic Verification Loop (Exit 0 Gates)"]
        PII["test_no_pii_or_secrets.py (Regex + Salted SHA-256 Digests)"]
        Life["test_bootstrap_lifecycle.py (Isolated $HOME Install -> Doctor -> Uninstall)"]
        Prove["prove-it --verify + tdd_gate.py (Mutation-Tested TDD)"]
    end

    Toml --> CLI
    CLI -->|"Atomic render / symlink"| Hooks
    CLI -->|"Atomic render / symlink"| Skills
    CLI -->|"Mutable starter seed"| LiveVault
    CLI -->|"Track state & backups"| Manifest
    AtlasTmpl --> LiveVault
    Units -.->|"Read credentials at runtime only"| Keys
    Hooks -->|"15s leases & PreInvocation deltas"| CoordDB
    Hooks --> Prove
    Units -->|"Weekly friction mining"| Radar
    Radar -->|"4-source dedup queue"| ResearchRS
    ResearchRS -->|"atlas-lint --strict-l3"| LiveVault
    Hooks -->|"Empirical --ablate gates"| AgyEval
    Core --> PII
    CLI --> Life
```

---

## 60-Second Bare-Linux Quickstart

Requires only `bash` and `python3` (`>= 3.11`, zero PyPI packages).

```bash
# 1. Preview planned files, symlinks, and distro package commands (zero disk writes)
./bootstrap.sh --profile core --dry-run --json

# 2. Install the recommended daily-driver profile into $HOME / $XDG_*
./bootstrap.sh --profile core

# 3. Verify manifest hashes, symlink targets, directive byte caps, and hook executables
./bootstrap.sh --doctor --json

# 4. Cleanly remove all agy-kit artifacts and restore any pre-existing user backups
./bootstrap.sh --uninstall
```

Optional customization, fast-path plan switching, and signed Rust release tarballs:

```bash
cp agy-kit.example.toml agy-kit.toml

# Hot-switch active plan dial in <50 ms (updates plan.json, directives, manifest, clears burn cache):
./bootstrap.sh --set-plan ai-pro

# Install verified prebuilt Rust tools (fail-closed signature + SHA256SUMS verification):
./bootstrap.sh --profile research --rust-tarball agy-kit-rust-linux-x86_64.tar.zst \
  --verify-sig agy-kit-rust-linux-x86_64.tar.zst.minisig --pubkey release.pub

# Or compile atlas-rs, vault-ctl, and research-rs from a read-only Cargo workspace:
./bootstrap.sh --profile research --rust-src /path/to/rust-workspace --keep-cargo-cache
```

---

## Profile Comparison (`minimal ⊂ core ⊂ research ⊂ full`)

| Layer / Module | `minimal` | `core` | `research` | `full` |
| :--- | :---: | :---: | :---: | :---: |
| **Living Directives** (`GEMINI.md` + OpenCode `AGENTS.md` link, `<24 KB` cap) | Yes | Yes | Yes | Yes |
| **Token & Output Guards** (`token_guard`, `cmd_token_guard`, `stream-cap`) | Yes | Yes | Yes | Yes |
| **SQLite WAL Cross-Session Coordinator** (`coord_guard`, `15s` CAS leases) | — | Yes | Yes | Yes |
| **TDD & Mutation Verification** (`tdd_gate`, `prove-it --verify`) | — | Yes | Yes | Yes |
| **Privilege & Repo Sandboxing** (`polkit_guard`, `sandbox-agent` via `bwrap --unshare-net`, `vault_guard`) | — | Yes | Yes | Yes |
| **Core Skills Pack** (all `modules/skills/` workflows + `proof-ladder` & `frontend-ux` standards) | — | Yes | Yes | Yes |
| **Progressive Atlas Vault Starter** (`L0 -> L3` + strict `atlas-lint` + optional `--rust-src`) | — | — | Yes | Yes |
| **Local-First Semantic Triage** (`decision_engine` / `agy-decide` + `decision-engine.toml`) | — | — | Yes | Yes |
| **Background `systemd --user` Timers** (`agy-drift-check`, `agy-audit-baseline`, `agy-dream`, `atlas-drive-sync`, `agy-harness-scout`) | — | — | — | Yes |
| **Secret-File-Gated Mobile Alerts** (`agy-notify` + `ntfy.toml`) | — | — | — | Yes |

<!-- BEGIN:AUTOGEN:PROFILES -->
Live profile definitions (`4` profiles verified against `agy-kit.example.toml` and `agy_kit/config.py`):

| Profile | Extends | Added Modules | Live Module Counts |
| :--- | :--- | :--- | :--- |
| `minimal` | — | `directives`, `minimal_hooks` | — |
| `core` | `minimal` | `full_hooks`, `skills`, `ref_standards` | 17 `.py` + 1 `.sh`, 15 skills |
| `research` | `core` | `atlas_starter`, `decision_engine` | — |
| `full` | `research` | `systemd_units`, `ntfy_hook` | 5 timer/service pairs |
<!-- END:AUTOGEN:PROFILES -->

---

## Concrete Engineering Guarantees (Backed by Automated Tests)

1. **By-Construction Zero-PII & Zero-Secret Isolation ([tests/test_no_pii_or_secrets.py](tests/test_no_pii_or_secrets.py)):**
   - Every path in code, configs, hooks, skills, and `systemd --user` templates is parameterized through `$HOME`, `$XDG_CONFIG_HOME`, `$XDG_DATA_HOME`, `$XDG_STATE_HOME`, `$XDG_BIN_HOME`, and `$XDG_RUNTIME_DIR`.
   - Every file in the repository (including the test suite itself) passes recursive scanning against API token patterns, PEM private key blocks, RFC 6598 CGNAT/Tailscale IP prefixes, `.ts.net` domains, hardcoded `/home/<user>` paths, and salted one-way SHA-256 sliding-window digests.
2. **Idempotent Manifest & Spotless Rollback ([tests/test_bootstrap_lifecycle.py](tests/test_bootstrap_lifecycle.py)):**
   - Writes use sibling temp files + `fsync` + `os.replace`. Re-running `./bootstrap.sh` on an already-installed profile performs `0` redundant writes and creates `0` duplicate backups.
   - Pre-existing unmanaged files are backed up into `$XDG_STATE_HOME/agy-kit/backups/` (`0700`) and restored byte-for-byte on `--uninstall`; newly created empty directories are pruned deepest-first.
3. **Deterministic Pre/Post/Stop Agent Guardrails ([modules/hooks/](modules/hooks/)):**
   - **Context Flood Prevention:** `token_guard.py` denies lockfiles, minified bundles, binaries, and raw AST dumps while auto-windowing unwindowed `read_file` calls (`100L/6KB`; `50L/4KB` for `.jsonl`/`.csv`/`.log`). `cmd_token_guard.py` pipes noisy read/test commands through `stream-cap`.
   - **Concurrent Session Safety:** `coord_guard.py` tracks per-conversation read SHA-256 snapshots in SQLite WAL mode, denying stale edits (`STALE_READ_CONFLICT`) or concurrent writes (`COORD_LOCK_CONFLICT`) across parallel agent sessions.
   - **Hollow-Test Detection:** `prove_it.py` executes test runners strictly with `shell=False`, redacts secrets from logs, and supports `--verify` mutation injection to reject test suites that stay green when target logic is broken.
   - **Privilege & Untrusted-Repo Containment:** `polkit_guard.py` blocks `NOPASSWD`, `/etc/sudoers` edits, and `sudo -S`, rewriting interactive privilege commands to `pkexec`. `sandbox_agent.py` scans untrusted repos for stdlib-shadowing files (`sitecustomize.py`, `json.py`) and runs commands inside `bwrap --unshare-net` with `PYTHONSAFEPATH=1`.
4. **Multi-Distro Package Adapter Parity ([agy_kit/packages.py](agy_kit/packages.py)):**
   - Detects Arch (`pacman`/`yay`), Debian/Ubuntu (`apt-get`/`apt`), and Fedora/RHEL (`dnf`) via `/etc/os-release` + binary probes, previews exact commands on `--dry-run`, and skips gracefully in non-root/air-gapped environments.

---

## Companion Automatic R&D & Evaluation Stack

`agy-kit` installs the XDG-portable deterministic harness core and integrates cleanly with three companion open-source components that close the **Observe -> Research -> Benchmark/Prove -> Human-Gated Ship** loop:

| Companion Component | Purpose & XDG Integration | Key Engineering Properties |
| :--- | :--- | :--- |
| **`agy-eval` (UK AISI `inspect_ai`)** | Isolated `uv` evaluation harness invoked via `$XDG_BIN_HOME/agy-eval` | Deterministic outcome-graded hook invariants (`pass@k` / `pass^k`), empirical guardrail ablation (`--ablate <guard>`), per-rule prompt-token ROI `sweep`, and confidence-gated `$0` local blind judge calibration (`calibrate`, JEV `τ` gating). |
| **`paper_radar`** | Pure-stdlib frontier paper discovery daemon feeding `$XDG_STATE_HOME/atlas/` queues | Polls Hugging Face Daily Papers + dual-track arXiv Atom (`cs.AI/MA/SE` + `cs.CR/OS/DC`) with bounded reads and `<=10s` timeouts, deduplicates across 4 local sources (arXiv ID + normalized title), applies anti-mashup filters, and degrades gracefully offline. |
| **`research-rs` (Federated Retrieval)** | Native Rust binary installed to `$XDG_BIN_HOME/research-rs` via `--rust-src` or signed `--rust-tarball` | Multi-provider academic federation (**OpenAlex**, **arXiv Atom**, **Crossref**, **HN Algolia**, plus optional SearXNG/Brave), explicit `--domain` routing, bounded Critic->Repair chapter synthesis (with negated-caveat filtering), and strict `$XDG_BIN_HOME/atlas-lint --strict-l3` frontmatter parity. |

See **[docs/SYSTEM-QUICKREF.md](docs/SYSTEM-QUICKREF.md)** for exact benchmark numbers, ablation deltas, and live verification commands.

---

## Verified v2.2 Portfolio & Benchmarks (`$0` SHA-Pinned CI)

All three public repositories ship under Apache-2.0 with `SECURITY.md`, weekly grouped Dependabot, `Zero-PII` scanning, and 40-char SHA-pinned Node-24 GitHub Actions workflows (`0` warnings, `0` annotations, `0` CVEs).

| Repository | Role & Stack | Tests & Coverage | Remote CI |
| :--- | :--- | :--- | :--- |
| **[`Acidburn0x90/agy-kit`](https://github.com/Acidburn0x90/agy-kit)** | Bare-Linux harness, hooks, `bwrap` sandbox, modular skills, atomic installer | **`53/53`** v2.2 tag (live count below), `prove-it PROVEN` | CI **`22s`** · Release **`46s`** |
| **[`Acidburn0x90/agy-eval`](https://github.com/Acidburn0x90/agy-eval)** | Agent evaluation & blind-judge suite on UK AISI `inspect_ai 0.3.298` | **`95/95`** pytest (`80.06%` CI cov vs `75%` floor) + `24/24` hook reg | CI **`38s`** (`0` warn) |
| **[`Acidburn0x90/homelab-rs`](https://github.com/Acidburn0x90/homelab-rs)** | 5-crate Rust workspace (`atlas-rs`, `homelab-core`, `ldr-router-rs`, `research-rs`, `vault-ctl`) | **`163/163`** workspace tests (`0` clippy warnings, `0` `cargo-deny` warn) | CI **`23s`** warm / **`30s`** cold |

Measured local & pipeline speedups (Before → After):

| Subsystem / Benchmark | Before | After | Delta |
| :--- | ---: | ---: | ---: |
| Full local verification baseline (`agy-audit-baseline`) | `27.99 s` | **`2.27–2.60 s`** | **`10.8×–12.3×` faster** |
| Federated retrieval (`research-rs`, 5 providers) | `7.00 s` | **`1.38 s`** (`776 ms` ops) | **`5.08×` faster (`-80.3%`)** |
| `paper_radar` warm CLI (30m atomic JSON cache) | `856 ms` | **`37.7 ms`** | **`22.7×` faster (`-95.6%`)** |
| `test_polkit_guard.py` (in-process `main()` + 3 CLI smokes) | `3.88 s` | **`0.064 s`** | **`60×` faster** |
| Shared POSIX shell lexer (`agy_shell_lex.py`) | `2,516` LOC | **`2,011` LOC** | **`-505` net (`-944` in hooks)** |

---

## Live Repository Truth & Pinned CI Toolchain

Auto-generated from disk and enforced in CI via `PYTHONDONTWRITEBYTECODE=1 python3 -B scripts/sync_docs.py --check`.

<!-- BEGIN:AUTOGEN:METRICS -->
| Metric | Count | Details |
| :--- | ---: | :--- |
| **Workflow Skills** | **`15`** | `modules/skills/*/SKILL.md` |
| **Hook Modules** | **`17`** `.py` | `18` total files in `modules/hooks/` + `1` POSIX shell (`session_start.sh`) |
| **Integrations** | **`6`** `.py` | `2` `.toml.tmpl` templates + `5` `systemd --user` timer/service pairs (`18` files) |
| **Profiles** | **`4`** | `minimal`, `core`, `research`, `full` |
| **Unit Tests** | **`76`** | Discovered across `8` `tests/test_*.py` files via `unittest` |
<!-- END:AUTOGEN:METRICS -->

### Pinned CI Toolchain (`.github/workflows/ci.yml`)

<!-- BEGIN:AUTOGEN:CI_TOOLCHAIN -->
| Component | Pinned Value | Source |
| :--- | :--- | :--- |
| **Runner** | `ubuntu-24.04` | `.github/workflows/ci.yml` |
| **Python Matrix** | `3.12`, `3.13` | `.github/workflows/ci.yml` |
| **`actionlint`** | `1.7.12` | SHA-256 verified release binary |
| **`ruff`** | `0.17.8` | `uvx ruff==0.17.8 check --config ruff.toml .` |
| **`pyyaml`** | `6.0.5` | Exact-pinned via `uv pip install` |
| **SHA-Pinned Actions** | `actions/checkout` (`v7.0.1`), `actions/setup-python` (`v7.1.0`), `astral-sh/setup-uv` (`v10.4.2`) | 40-char commit SHA pins |
<!-- END:AUTOGEN:CI_TOOLCHAIN -->

---

## Repository Layout

- [bootstrap.sh](bootstrap.sh) & [agy_kit/](agy_kit/) — POSIX entrypoint, XDG TOML loader, package adapters, atomic manifest installer, `--doctor`, `--set-plan`, and `--uninstall`.
- [agy-kit.example.toml](agy-kit.example.toml) — Parameterized profile configuration template.
- [SPEC.md](SPEC.md), [docs/SYSTEM-QUICKREF.md](docs/SYSTEM-QUICKREF.md), & [docs/01-literature-review.md](docs/01-literature-review.md) — Formal architecture specification, 1-page skeptic's quickref, and primary-source literature review.
- [modules/directives/](modules/directives/) & [modules/hooks/](modules/hooks/) — Living-memory templates (`GEMINI.md`, `AGENTS.md`, `hooks.json`) and stdlib hook/guardrail modules.
- [modules/skills/](modules/skills/) & [docs/ref/](docs/ref/) — Portable workflow skills (incl. `/hq` Mission Control with ETA timers, proactive archiving, Optional Further Savings, unanswered-question tracking, and `/security-and-hardening`) plus `proof-ladder` and `frontend-ux` engineering standards.
- [modules/atlas-starter/](modules/atlas-starter/) — Progressive `L0 -> L3` Atlas vault starter and pure-stdlib `atlas-lint` verifier.
- [modules/integrations/](modules/integrations/) — Parameterized `systemd --user` timers, local-first `decision_engine`, `harness_scout`, `audit_baseline`, `memory_dream`, `atlas_drive_sync`, and `ntfy_notify`.
- [plugins/opencode/](plugins/opencode/) — Zero-dependency OpenCode v2 native plugin (fail-closed lifecycle hooks, smart-strict `tdd_gate`, portable `monitor_integrity_guard` / `handoff_lint`, read-only skill loader, `prove-it`, `init-atlas`, and `SPEC.md`).
- [scripts/sync_docs.py](scripts/sync_docs.py) — Stdlib-only repo-truth documentation generator and CI drift check.
- [tests/](tests/) — Zero-PII/secret scanner, workflow/doc-sync gates, `harness_scout` unit tests, and isolated `$HOME` end-to-end bootstrap lifecycle suite.

<!-- BEGIN:AUTOGEN:SKILLS -->
**Skills (`15`):** [`audit`](modules/skills/audit/SKILL.md), [`build`](modules/skills/build/SKILL.md), [`frontend-ux`](modules/skills/frontend-ux/SKILL.md), [`hq`](modules/skills/hq/SKILL.md), [`playbook`](modules/skills/playbook/SKILL.md), [`proof-ladder`](modules/skills/proof-ladder/SKILL.md), [`remember`](modules/skills/remember/SKILL.md), [`review`](modules/skills/review/SKILL.md), [`security-and-hardening`](modules/skills/security-and-hardening/SKILL.md), [`ship`](modules/skills/ship/SKILL.md), [`socratic-tutor`](modules/skills/socratic-tutor/SKILL.md), [`spec`](modules/skills/spec/SKILL.md), [`tasks`](modules/skills/tasks/SKILL.md), [`test`](modules/skills/test/SKILL.md), [`tripartite-council`](modules/skills/tripartite-council/SKILL.md)
<!-- END:AUTOGEN:SKILLS -->

<!-- BEGIN:AUTOGEN:HOOKS -->
**Hooks (`17` `.py` + `1` `.sh` = `18` files):** `agy_core.py`, `agy_smart.py`, `cmd_token_guard.py`, `coord_guard.py`, `directives_check.py`, `memory_stop_sync.py`, `polkit_guard.py`, `prove_it.py`, `route_model.py`, `sandbox_agent.py`, `stream_cap.py`, `task_state_sync.py`, `tdd_gate.py`, `time_awareness.py`, `token_guard.py`, `update_memory.py`, `vault_guard.py`; shell: `session_start.sh`
<!-- END:AUTOGEN:HOOKS -->

<!-- BEGIN:AUTOGEN:INTEGRATIONS -->
**Integrations (`6` `.py` modules, `2` templates, `5` `systemd --user` timers):**
- Python modules: `atlas_drive_sync.py`, `audit_baseline.py`, `decision_engine.py`, `harness_scout.py`, `memory_dream.py`, `ntfy_notify.py`
- Config templates: `decision-engine.toml.tmpl`, `ntfy.toml.tmpl`
- Systemd timers: `agy-audit-baseline.timer`, `agy-dream.timer`, `agy-drift-check.timer`, `agy-harness-scout.timer`, `atlas-drive-sync.timer`
<!-- END:AUTOGEN:INTEGRATIONS -->

---

## Running Verification Gates

```bash
python3 -B -m unittest discover -s tests -v
```

---

## License & Security

- **License:** Licensed under the [Apache License, Version 2.0](LICENSE) (`Copyright 2026 Acidburn0x90`).
- **Security & Contributions:** See [SECURITY.md](SECURITY.md) for private vulnerability reporting and security invariants. Contributions must keep `tests/test_no_pii_or_secrets.py` and `tests/test_bootstrap_lifecycle.py` passing (`Exit 0`).
