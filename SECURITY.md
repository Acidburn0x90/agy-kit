# Security Policy

## Reporting a Vulnerability

Please report security vulnerabilities privately via GitHub Security Advisories for this repository (maintained by `Acidburn0x90`). Do **not** open public issues with exploit details, credentials, or private host data.

## Built-In Security Guarantees

- **Zero-Secret / Zero-PII Repository:** Every file is checked by `tests/test_no_pii_or_secrets.py` against secret patterns, private keys, CGNAT/tailnet endpoints, hardcoded `/home/<user>` paths, and salted identifier digests.
- **Strict Permission Hygiene:** Runtime secrets stay outside the repo in `$XDG_CONFIG_HOME/keys/` (`0700` dir, `0600` files); state manifests and `plan.json` are written atomically with `0600` permissions.
- **Fail-Closed Release Verification:** Prebuilt Rust tarballs (`--rust-tarball`) verify `SHA256SUMS` and reject path traversal, symlinks, hardlinks, and special devices in memory before writing to disk. When `--verify-sig <sig> --pubkey <key>` is supplied, signature verification runs via `cosign` or `minisign` before extraction and fails closed if the verifier binary is absent or the signature is invalid.
- **Privilege & Untrusted-Repo Containment:** `polkit_guard.py` blocks `NOPASSWD`/`sudo -S` and rewrites interactive escalation to `pkexec`; `sandbox-agent` isolates untrusted repos via `bwrap --unshare-net` and `PYTHONSAFEPATH=1`.
