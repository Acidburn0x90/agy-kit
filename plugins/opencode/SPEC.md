# `SPEC.md` — `agy-kit` OpenCode v2 Native Plugin

## 1. Objective

`plugins/opencode/` is the single-source-of-truth, zero-PII, zero-dependency **OpenCode v2 native plugin** shipped inside `agy-kit`. It installs directly through `opencode.json` (`"plugins": ["/path/to/agy-kit/plugins/opencode"]`) with zero symlink surgery, zero npm installs, and zero third-party Python dependencies.

It wraps `agy-kit`'s deterministic Python 3.11+ stdlib hook engine (`../../modules/hooks/`) behind a canonical stdin/stdout JSON protocol so future **Antigravity** (`plugin.json`) and **Claude Code** (`.claude-plugin/plugin.json`) adapters can reuse the exact same guard engine without duplicating logic.

---

## 2. Layout & Boundaries

```text
plugins/opencode/
├── SPEC.md                          # This specification
├── package.json                     # Zero-dependency ESM package (type: module, exports, bin)
├── index.mjs                        # OpenCode v2 plugin entrypoint (4 lifecycle hooks, fail-closed)
├── bridge.mjs                       # OpenCode <-> canonical JSON bridge + fail-closed Python runner
├── config.mjs                       # Relative repo/XDG path resolution + read-only skill loader
├── cli.mjs                          # Helper CLI (skills, skill, prove-it, handoff-check, init-atlas, config, doctor)
├── engine/
│   ├── hook_runner.py               # Canonical stdin/stdout JSON hook dispatcher (adapter-neutral)
│   ├── monitor_integrity_guard.py   # Portable guard-surface write lock (reuses agy_core)
│   ├── handoff_lint.py              # Portable 6-section handoff contract validator
│   ├── smart_tdd.py                 # Smart-strict TDD gate wrapping modules/hooks/tdd_gate.py
│   └── init_atlas.py                # Safe L0-L3 Atlas starter scaffolder (reads ../../modules/atlas-starter)
└── test_opencode_plugin.mjs         # Node --test unit + isolated-$HOME integration suite
```

### Hard Boundaries
1. **Read-Only Repo Modules:** Never modify `../../modules/skills/**`, `../../modules/hooks/**`, or `../../modules/atlas-starter/**`. Reference them cleanly via paths resolved relative to `plugins/opencode/`.
2. **Zero PII & Zero Secrets:** No hardcoded usernames, `/home/<user>` paths, tailnet hostnames, CGNAT IPs, or tokens. All runtime paths resolve from `$HOME`, `$XDG_CONFIG_HOME`, `$XDG_DATA_HOME`, `$XDG_STATE_HOME`, `$XDG_CACHE_HOME`, `$XDG_BIN_HOME`, `$XDG_RUNTIME_DIR`, or the plugin root.
3. **Runtime Requirements:** Node.js ESM (`>= 20`, zero external packages) and Python `>= 3.11` stdlib invoked strictly as `python3 -B` with `PYTHONDONTWRITEBYTECODE=1`.

---

## 3. Canonical JSON Hook Boundary

All host adapters (OpenCode v2 now; Antigravity and Claude Code later) communicate with `engine/hook_runner.py` over stdin/stdout JSON:

- **Stdin request:**
  ```json
  {
    "hookEventName": "PreToolUse | PostToolUse | PreInvocation | Stop",
    "conversationId": "<adapter>:<session-id>",
    "cwd": "/abs/workspace/path",
    "workspacePaths": ["/abs/workspace/path"],
    "toolCall": { "name": "read_file | write_file | edit_file | run_command", "args": {} }
  }
  ```
- **Stdout response:**
  ```json
  {
    "decision": "allow | deny | continue",
    "reason": "Optional human diagnostic when deny or continue",
    "overwrite": {},
    "injectSteps": [{ "systemMessage": { "systemMessage": "..." } }]
  }
  ```
- **Non-zero exit code / invalid JSON / missing or unreadable guard / Python `< 3.11` / timeout:** Always treated as **fail-closed deny** by `bridge.mjs`.

### OpenCode v2 Lifecycle Hooks (Fail-Closed Everywhere)
| OpenCode v2 Hook | Canonical Event | Default Guards & Modules |
| :--- | :--- | :--- |
| `ctx.tool.hook("execute.before")` | `PreToolUse` | Read: `token_guard` · Write/Edit/Patch: `vault_guard`, `monitor_integrity_guard`, `tdd_gate`, `coord_guard` · Shell: `vault_guard`, `monitor_integrity_guard`, `polkit_guard` (Linux), `tdd_gate`, `cmd_token_guard`, `coord_guard` |
| `ctx.tool.hook("execute.after")` | `PostToolUse` | Write/Edit/Patch: `handoff_lint` (warn-only on-disk validation for `*-handoff*.md`), `tdd_gate`, `coord_guard` · Read: `coord_guard` · Shell: `tdd_gate`, `coord_guard` |
| `ctx.session.hook("experimental.step")` | `PreInvocation` | `time_awareness`, `coord_guard` (delta injection) |
| `ctx.session.hook("compaction")` | (in-memory) | `trimStaleReasoning` / `handleSessionCompaction` (strips stale `reasoning`/`thinking` traces; keeps `AGY_OC_KEEP_REASONING_TURNS`, default `1`) |
| `ctx.session.hook("experimental.idle")` | `Stop` | `tdd_gate` (blocks idle if `needs_retest` / `red_verified`), `memory_stop_sync` |

**Fail-Closed Invariant:** Neither `index.mjs` nor `bridge.mjs` ever swallows errors from Python execution, missing/unreadable scripts, Python `< 3.11`, timeouts, or malformed JSON on **any** of the four hooks (`execute.before`, `execute.after`, `experimental.step`, `experimental.idle`). Every failure throws an `Error` with a clear `agy-kit[opencode]: ... failed closed` diagnostic.

---

## 4. Configuration Schema (`agy-kit.toml` / `.agy-kit.toml`)

Python 3.11+ `tomllib` inside `engine/hook_runner.py` is the single TOML parser. Precedence (lowest to highest):
1. Built-in strict defaults (all guards **ON**).
2. Global user config: `$XDG_CONFIG_HOME/agy-kit/agy-kit.toml` (default `$HOME/.config/agy-kit/agy-kit.toml`).
3. Nearest project config: `.agy-kit.toml` walking upward from `cwd` / `workspacePaths`.
4. Explicit environment variables (e.g., `AGY_TDD_GATE=0|1`, `AGY_ALLOW_GUARD_EDIT=1`, `AGY_ALLOW_CHAR_TEST_EDIT=1`, `AGY_LOCKED_VAULT_DIRS`, `AGY_COORD_DB`, `AGY_TDD_STATE_DIR`).

```toml
[guards]
coord_guard = true
token_guard = true
cmd_token_guard = true
monitor_integrity_guard = true
polkit_guard = true       # Auto-skipped on non-Linux hosts
tdd_gate = true           # Smart-strict mode
handoff_lint = true
vault_guard = true

[guards.monitor_integrity]
extra_protected_paths = []

[guards.vault_guard]
locked_dirs = []

[hooks]
time_awareness = true
memory_stop_sync = true
timeout_ms = 10000
```

---

## 5. Guard Semantics

### Smart-Strict `tdd_gate` (`engine/smart_tdd.py`)
- **Code extensions requiring tests (when not a test file):** `.py`, `.rs`, `.js`, `.mjs`, `.ts`, `.tsx`, `.go`, `.java`, `.c`, `.h`, `.cpp`, `.cs`, `.sh` (plus existing `tdd_gate.PROD_EXTENSIONS`: `.jsx`, `.cc`, `.hpp`, `.rb`, `.kt`, `.swift`).
- **Docs/config allowlist (always pass Red-test check):** `.md`, `.toml`, `.json`, `.yml`, `.yaml`, `.txt`, `.gitignore`, `.env.example`, `LICENSE`.
- **Recognized test paths:** `tdd_gate._is_test_path()` plus `.test.mjs`, `.spec.mjs`, `.test.tsx`, `.spec.tsx`, `.test.jsx`, `.spec.jsx`, `*_test.go`, `*_test.rs`, `*_test.c`, `*_test.cpp`, `*_test.sh`.
- **Recognized test commands:** `tdd_gate._is_exec_test_segment()` plus `node --test`.
- **Opt-out:** `[guards] tdd_gate = false` in `.agy-kit.toml` / `agy-kit.toml`, or `AGY_TDD_GATE=0` (`false`/`off`/`no`). Characterization test protection (`tests/characterization/`) remains enforced unless `AGY_ALLOW_CHAR_TEST_EDIT=1`.

### Portable `monitor_integrity_guard` (`engine/monitor_integrity_guard.py`)
Protects (resolved via `realpath`):
- `<agy-kit>/modules/hooks/` guard and lifecycle scripts (`*_guard.py`, `tdd_gate.py`, `token_guard.py`, `memory_stop_sync.py`, `session_start.sh`, `time_awareness.py`, `directives_check.py`, `agy_core.py`).
- `<agy-kit>/plugins/opencode/{index.mjs,bridge.mjs,config.mjs}` and `<agy-kit>/plugins/opencode/engine/*.py`.
- `$HOME/.gemini/config/hooks.json` and protected scripts under `$HOME/.gemini/config/scripts/` (automatically follows symlinks via `realpath`, with zero hardcoded personal paths).
- `$XDG_CONFIG_HOME/agy/hooks.json` and protected scripts under `$XDG_CONFIG_HOME/agy/scripts/`.
- Any paths in `[guards.monitor_integrity].extra_protected_paths`.
Bypassed only when `AGY_ALLOW_GUARD_EDIT=1`.

### Portable `handoff_lint` (`engine/handoff_lint.py`)
- Enforces all 6 required structured fields strictly on `*-handoff*.md` files (explicit `"None"` allowed only on `unrequested_changes_or_skips`, matching contract):
  - `constraints_inherited`
  - `known_obstacles`
  - `commands_exit_codes` (must contain an exit code marker)
  - `files_touched`
  - `unverified_assumptions`
  - `unrequested_changes_or_skips`
- Runs **warn-only** on `PostToolUse` (`execute.after`) reading the resulting file on disk for write/edit/patch mutations (`injectSteps` -> `res.warnings`, `event.messages`, `event.output.output`, or `stderr`; never denies drafts/partial writes), while standalone `cli.mjs handoff-check <file> [--json]` remains a strict Exit `1` validator.

### `cmd_token_guard` Portable `stream-cap` Resolution
If `AGY_STREAM_CAP_BIN` is unset and `stream-cap` is not found on `PATH`, `hook_runner.py` sets `AGY_STREAM_CAP_BIN` to `python3 -B <quoted-repo>/modules/hooks/stream_cap.py` before calling `cmd_token_guard.handle_payload`.

---

## 6. CLI & Skill Surface Area (`cli.mjs`)

- `skills [--json]` — list all skills read-only from `../../modules/skills/*/SKILL.md`.
- `skill <name>` — emit the raw `SKILL.md` for `<name>` (read-only, rejects path traversal).
- `prove-it [args...]` — exec `../../modules/hooks/prove_it.py` via `python3 -B`.
- `handoff-check <file> [--json]` — exec `engine/handoff_lint.py` via `python3 -B`.
- `init-atlas [dest] [--force] [--json]` — scaffold `../../modules/atlas-starter` into `dest` (default `$XDG_DATA_HOME/atlas`), refusing overwrites without `--force` and skipping symlinks / traversal.
- `config [--cwd <dir>] [--json]` — print resolved effective config from `engine/hook_runner.py --dump-config`.
- `doctor [--cwd <dir>] [--json]` — verify Python `>= 3.11`, guard files readability, skills count, Atlas starter dir, and XDG directories.

---

## 7. Verification Gates

1. `node --test plugins/opencode/test_*.mjs` — all guard allow/deny paths, smart-strict `tdd_gate`, fail-closed across all 4 hooks (Python `< 3.11`, missing Python, missing/unreadable guard, crash, timeout), skill loader, `prove-it`, `handoff-check`, `init-atlas`, and isolated-`$HOME` XDG/Zero-PII tests.
2. `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests` (includes `test_no_pii_or_secrets.py`, `test_bootstrap_lifecycle.py`, `test_sync_docs.py`).
3. `PYTHONDONTWRITEBYTECODE=1 python3 -B scripts/sync_docs.py --write` and `--check`.
4. `git diff --name-only modules/skills` is empty and `git status -sb` has no untracked junk or `__pycache__`.
