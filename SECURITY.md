# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| `main` / latest `v*` release | Yes |
| Older releases | No |

## Reporting a Vulnerability

Please report security vulnerabilities privately via GitHub Security Advisories for this repository (maintained by `Acidburn0x90`). Do **not** open public issues with exploit details, credentials, or private host data.

## Built-In Security Guarantees

- **Zero-Secret / Zero-PII Repository:** Every file is checked by `tests/test_no_pii_or_secrets.py` against secret patterns, private keys, CGNAT/tailnet endpoints, hardcoded `/home/<user>` paths, and salted identifier digests.
- **Strict Permission Hygiene:** Runtime secrets stay outside the repo in `$XDG_CONFIG_HOME/keys/` (`0700` dir, `0600` files); state manifests, SQLite state stores, audit logs, and `plan.json` are written with `0700` parent directories and `0600` file permissions.
- **Fail-Closed Release Verification:** Prebuilt Rust tarballs (`--rust-tarball`) verify `SHA256SUMS` and reject path traversal, symlinks, hardlinks, and special devices in memory before writing to disk. When `--verify-sig <sig> --pubkey <key>` is supplied, signature verification runs via `cosign` or `minisign` before extraction and fails closed if the verifier binary is absent or the signature is invalid.
- **Privilege & Untrusted-Repo Containment:** `polkit_guard.py` blocks `NOPASSWD`/`sudo -S` and rewrites interactive escalation to `pkexec`; `sandbox-agent` isolates untrusted repos via `bwrap --new-session --unshare-net` and `PYTHONSAFEPATH=1` while flagging stdlib shadowing and escaping context symlinks.
- **Supply-Chain & CI Hardening:** All GitHub Actions are pinned to 40-character commit SHAs (`node24`), updated weekly via `.github/dependabot.yml`, and gated with SHA-256-pinned `actionlint`, `shellcheck -S warning`, exact-pinned `ruff`, and deterministic mutation self-tests.
