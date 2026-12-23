# AGENTS.md — Repository Directives for `agy-kit`

## Purpose & Boundaries
`agy-kit` is a clean, portable, secret-free bare-Linux bootstrapper and deterministic harness for AI coding agents (Antigravity CLI and OpenCode).

1. **Zero PII & Zero Secrets:** Never commit usernames, hardcoded `/home/<user>` paths, Tailscale/RFC 6598 CGNAT IP addresses, `.ts.net` tailnet domains, emails, hardware serial numbers, API keys, tokens, or private keys. Every path MUST be parameterized via `$HOME`, `$XDG_CONFIG_HOME`, `$XDG_DATA_HOME`, `$XDG_STATE_HOME`, `$XDG_BIN_HOME`, or `$XDG_RUNTIME_DIR`.
2. **Stdlib-Only Runtime:** Keep the installer (`agy_kit/`) and hook scripts (`modules/hooks/`) 100% Python 3.11+ standard library (`tomllib`, `sqlite3`, `hashlib`, `pathlib`, `urllib`) + POSIX/bash (`bootstrap.sh`). Do not add third-party PyPI dependencies.
3. **Strict CLI Contract:** Emit structured data to `stdout`, human diagnostics to `stderr`, enforce atomic file writes (`tempfile` + `fsync` + `os.replace`), and return non-zero exit codes on any failure.
4. **Manifest-Tracked Idempotency:** Every file or symlink created in a target environment MUST be recorded in `$XDG_STATE_HOME/agy-kit/manifest.json` so `--uninstall` restores backups and removes only `agy-kit` artifacts.

## Verification Gates (Require `Exit 0`)
Run all deterministic verification gates before completing any change:

```bash
python3 -B -m unittest discover -s tests -v
./bootstrap.sh --profile full --dry-run
```
