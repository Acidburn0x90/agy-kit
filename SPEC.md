# `SPEC.md` — `agy-kit` System Architecture & Specification

## 1. Objective

`agy-kit` is a portable, zero-secret, stdlib-only Linux bootstrapper and deterministic guardrail harness for AI coding agents (Antigravity CLI and OpenCode). It cleanly separates the **shareable Core Engine** (hooks, guardrails, orchestration skills, progressive vault schema, and background timers) from any **Personal Profile** (usernames, hostnames, private networks, credentials, and personal notes).

---

## 2. Core-Engine vs. Personal-Profile Split

| Boundary | Core Engine (Inside `agy-kit`) | Personal Profile (Outside `agy-kit`) |
| :--- | :--- | :--- |
| **Paths** | Parameterized strictly via `$HOME` and `$XDG_*` variables | Resolved at install/runtime in the user's local environment |
| **Configuration** | Tracked `agy-kit.example.toml` + `*.tmpl` templates | Untracked local `agy-kit.toml` (gitignored) |
| **Secrets & Keys** | Zero tokens, API keys, passwords, or private keys | Stored exclusively in env vars or `0700` `$XDG_CONFIG_HOME/keys/*` (`0600` files) |
| **Network / Hosts** | Loopback defaults (`127.0.0.1`) or `.example.invalid` placeholders | User-defined endpoints in local env / `agy-kit.toml` |
| **Knowledge Vault** | Sanitized `L0 -> L1 -> L2 -> L3` starter skeleton | User's live notes under `$XDG_DATA_HOME/atlas` (or custom `atlas_dir`) |

---

## 3. XDG Base Directory Layout

All target paths derive from the freedesktop.org XDG Base Directory Specification:

- **`$XDG_CONFIG_HOME`** (default `$HOME/.config`):
  - `$XDG_CONFIG_HOME/agy/GEMINI.md` — Primary living-memory directives file (`<12 KB` target, `24 KB` hard cap).
  - `$XDG_CONFIG_HOME/agy/hooks.json` — Lifecycle hook table (`SessionStart`, `PreInvocation`, `PreToolUse`, `PostToolUse`, `Stop`).
  - `$XDG_CONFIG_HOME/agy/scripts/*` — Executable Python/POSIX hook & guardrail scripts.
  - `$XDG_CONFIG_HOME/agy/skills/<name>/SKILL.md` — Portable workflow skills.
  - `$XDG_CONFIG_HOME/agy-kit/{plan.json,decision-engine.toml,ntfy.toml}` — Persisted plan dial (`0600`) and optional integration configs (`research` / `full`).
  - `$XDG_CONFIG_HOME/opencode/{AGENTS.md,agy-router.json}` — OpenCode directives (symlinked when `--target agy` + `link_opencode_agents`, or dedicated plan-aware `AGENTS.md` + `agy-router.json` adapter when `--target opencode|both`).
  - `$XDG_CONFIG_HOME/systemd/user/*.{service,timer}` — Parameterized user timers (`full`).
  - `$HOME/.gemini/config/{GEMINI.md,hooks.json,scripts,skills}` — Antigravity CLI compatibility links/mirrors pointing to `$XDG_CONFIG_HOME/agy/*`.
- **`$XDG_DATA_HOME`** (default `$HOME/.local/share`):
  - `$XDG_DATA_HOME/agy-kit/ref/*` — Portable engineering reference standards (`proof-ladder`, `frontend-ux`).
  - `$XDG_DATA_HOME/atlas/*` — Progressive `L0 -> L3` Atlas Vault starter (`research` / `full`).
- **`$XDG_STATE_HOME`** (default `$HOME/.local/state`):
  - `$XDG_STATE_HOME/agy-kit/manifest.json` (`0600` in `0700` dir) — Canonical installation manifest.
  - `$XDG_STATE_HOME/agy-kit/backups/*` (`0700` dir) — Pre-existing unmanaged files backed up prior to replacement.
  - `$XDG_STATE_HOME/agy-coord/coord.db` — Cross-session SQLite WAL edit coordination DB (created at runtime by `coord_guard.py`).
- **`$XDG_BIN_HOME`** (default `$HOME/.local/bin`):
  - User-level CLI symlinks (`stream-cap`, `prove-it`, `sandbox-agent`, `agy-drift-check`, `agy-tasks`, `agy-coord`, `agy-memory`, `agy-route-model`, `agy-smart`, `atlas-lint`, `agy-decide`, `agy-audit-baseline`, `agy-dream`, `atlas-drive-sync`, `agy-harness-scout`, `agy-notify`, plus optional Rust binaries `atlas-rs`, `vault-ctl`, `research-rs` and companion `$XDG_BIN_HOME/agy-eval`).

---

## 4. Profile Matrix

Each tier strictly extends the preceding tier (`minimal ⊂ core ⊂ research ⊂ full`):

| Capability / Module | `minimal` | `core` | `research` | `full` |
| :--- | :---: | :---: | :---: | :---: |
| Sanitized `GEMINI.md` + optional OpenCode `AGENTS.md` link | Yes | Yes | Yes | Yes |
| Token & output guards (`token_guard`, `cmd_token_guard`, `stream-cap`) | Yes | Yes | Yes | Yes |
| Full hook harness (`coord_guard`, `time_awareness` 60s burn cache, `agy-route-model`, `agy-smart`, `tdd_gate`, `prove-it`, `polkit_guard`, `sandbox-agent`, `directives_check`, `vault_guard`, `update_memory`, `task_state_sync`, `session_start`) | — | Yes | Yes | Yes |
| Core Skills Pack (15 skills + `proof-ladder` & `frontend-ux` standards) | — | Yes | Yes | Yes |
| Progressive Atlas Vault Starter (`L0 -> L3`) + `atlas-lint` | — | — | Yes | Yes |
| Optional `--rust-src` Cargo build (with `--keep-cargo-cache`) or prebuilt `--rust-tarball` (`atlas-rs`, `vault-ctl`, federated `research-rs`) | — | — | Yes | Yes |
| Local-first `decision_engine` (`agy-decide` + `decision-engine.toml`) | — | — | Yes | Yes |
| Parameterized `systemd --user` timers (`agy-drift-check`, `agy-audit-baseline`, `agy-dream`, `atlas-drive-sync`, `agy-harness-scout`) | — | — | — | Yes |
| Optional secret-file-gated `ntfy` alert hook (`agy-notify` + `ntfy.toml`) | — | — | — | Yes |

---

## 5. Installer CLI, Manifest & Uninstall Invariants

### CLI Contract (`bootstrap.sh` / `python3 -B -m agy_kit`)
- **Flags:**
  - `--profile <minimal|core|research|full>` (default from `agy-kit.toml` or `core`)
  - `--plan <dial>` (12 verified dials: `free`, `ai-plus`, `ai-pro-trial`, `ai-pro`, `ai-ultra`, `workspace-starter`, `team-standard`, `team-premium`, `workspace-payg`, `gcp-payg`, `gemini-enterprise`, `local-only`; default `ai-ultra`, persisted at `$XDG_CONFIG_HOME/agy-kit/plan.json`)
  - `--set-plan <dial>` (fast-path `<50 ms` hot-switch: validates dial, updates `plan.json` (`0600`) and plan-dependent directives/`agy-router.json` in `manifest.json`, invalidates `$XDG_STATE_HOME/agy-router/burn_cache.json` without re-hashing unchanged skills/vault files or touching Rust binaries)
  - `--target <agy|opencode|both>` (default `agy`; `opencode` or `both` renders OpenCode `AGENTS.md` + `agy-router.json`)
  - `--config <path>` (optional TOML override)
  - `--dry-run` (computes full plan and package commands; mutates zero filesystem paths)
  - `--doctor` (read-only verification of manifest hashes, symlink targets, `plan.json`, directive caps/mirrors, OpenCode adapter, hook executability, `atlas-lint --strict`, and systemd unit targets)
  - `--uninstall` (removes all manifest-tracked artifacts, restores backups, cleans cached Cargo target dir, prunes empty `agy-kit`-created directories)
  - `--copy` (forces file copies instead of symlinks)
  - `--install-packages` / `--skip-packages` (controls distro package installation via `pacman`/`yay`, `apt`, or `dnf`)
  - `--rust-src <dir>` (optional read-only Cargo workspace build using isolated `CARGO_TARGET_DIR`) + `--keep-cargo-cache` (persists `$XDG_CACHE_HOME/agy-kit/cargo-target` across reruns)
  - `--rust-tarball <path>` (prebuilt `.tar.zst` archive packaged by `scripts/package_rust_release.py`; verifies `SHA256SUMS` and refuses symlinks/path traversal before installing)
  - `--verify-sig <sig_path> --pubkey <pubkey>` (optional fail-closed detached signature verification via `cosign` or `minisign` before extracting `--rust-tarball`)
  - `--enable-timers` (explicitly reloads/enables `systemd --user` timers on a live desktop host; off by default so container/CI installs never touch D-Bus/systemd)
- **Streams & Exit Codes:**
  - `stdout`: Machine-parseable JSON summary (`--json`) or concise key-value status output.
  - `stderr`: Structured human progress/diagnostic logs (`[agy-kit] ...`).
  - Exit codes: `0` success/healthy, `1` runtime/doctor check failure, `2` CLI/config validation error.

### Idempotency & Rollback Invariants
1. **Atomic Writes:** Every rendered or copied file is written to a sibling temporary file, `fsync`ed, `chmod`ded, and atomically committed with `os.replace`.
2. **Pre-Install Backup Preservation:** If a target path exists prior to installation and is not already tracked in `manifest.json`, it is backed up into `$XDG_STATE_HOME/agy-kit/backups/` before replacement. Re-running installation preserves the original backup reference and produces zero duplicate backups or drift.
3. **Spotless Uninstall:** `--uninstall` deletes only manifest-tracked artifacts, restores any backed-up user files, deletes `$XDG_STATE_HOME/agy-kit/`, and `rmdir`s only empty directories recorded in `created_dirs` (deepest-first).

---

## 6. Hard Verification Gates

1. **`tests/test_no_pii_or_secrets.py`:** Recursively scans every repository file outside `.git/` for API keys, bearer tokens, private key PEM blocks, hardcoded `/home/<user>` paths, RFC 6598 CGNAT/Tailscale IPs, `.ts.net` domains, and salted SHA-256 digests of banned personal identifiers.
2. **`tests/test_bootstrap_lifecycle.py`:** End-to-end isolated `$HOME` + `XDG_*` lifecycle suite testing `core` install + `--doctor` + idempotent re-install, `full --dry-run` zero-side-effect invariant, `research` & `full` local installs + `--doctor` (`atlas-lint --strict` + systemd unit checks), pre-existing file backup restoration, and spotless `--uninstall`.
3. **Air-Gapped Sandbox Smoke Test:** Verified inside `bwrap --unshare-net` without network or `sudo`.
