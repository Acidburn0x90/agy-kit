# System Quick-Reference: Deterministic Agent Engineering

> **One-Line Thesis:** *Treat the LLM as an untrusted, nondeterministic proposer — wrap it in deterministic, auditable systems engineering.*

This guide explains how this setup goes far beyond a chatbot while staying fully inspectable, testable, and safe to run on real machines. Every claim below is backed by runnable commands and deterministic exit codes (`Exit 0`).

---

## 1. The 4-Layer Control Architecture

Instead of asking a chatbot to *"please be careful"*, enforcement lives outside the model in plain Python and Rust scripts you can read line by line.

```mermaid
flowchart TB
    L1["L1 · Untrusted Proposer (LLM / Isolated Workers)<br/>Plans & proposes diffs inside disjoint file scopes"]
    L2["L2 · Deterministic Code Gates (Outside LLM Control)<br/>token_guard · polkit_guard · vault_guard · coord_guard (WAL CAS) · tdd_gate"]
    L3["L3 · Independent Execution Verifiers<br/>agy-eval (UK AISI inspect_ai) · agy-audit-baseline · atlas-lint --strict-l3 · prove-it"]
    L4["L4 · Immutable Audit Trail & Human Gate<br/>append-only transcript.jsonl · dated handoffs · git log · pkexec-only · no auto-push"]

    L1 --> L2 --> L3 --> L4
    L4 -.->|"Human approves commit / push / privilege"| L1
```

| Layer | Role | Failure Mode Prevented |
| :--- | :--- | :--- |
| **L1 — Proposer** | Plans and edits inside isolated worker conversations with strictly disjoint file scopes | Context rot, mega-threads, scope creep |
| **L2 — Code Gates** | Lifecycle hooks running deterministically before/after tool calls (not prompt suggestions) | File clobbering, context bloat, unsafe privilege escalation, locked-file writes |
| **L3 — Verifiers** | Independent execution checks, Rust schema validators, and `inspect_ai` eval suites | "It looked right" hallucinations, reward hacking, silent regressions |
| **L4 — Audit Trail** | Append-only JSONL transcripts, timestamped Markdown handoffs, clean local Git history | Unexplained state changes, unreviewed remote pushes |

---

## 2. What It Does Beyond a Chatbot (Measured Results)

Every optimization is benchmarked and gated before sticking:

- **Mission Control (`/hq`) + Parallel Workers:** One thin coordinator session stays responsive while disjoint worker sessions execute builds, audits, and research in parallel — arming ETA wakeup timers (`schedule` with `TimerCondition: "any"`), surfacing **Optional Further Savings**, re-asking unanswered questions, and proactively archiving finished workers once verified and logged.
- **Deterministic Guardrail Ablation (`agy-eval` on UK AISI `inspect_ai`):**
  - Isolated `uv` evaluation harness (`$XDG_BIN_HOME/agy-eval` supporting `list`, `run`, `sweep`, `calibrate`, `view`).
  - **24/24** real hook & config invariants pass deterministically (`pass^k = 1.00`, `$0` LLM cost).
  - Ablating just *one* guard (`--ablate token-budget-guard`) drops the score from **`100% → 62.5%`**, proving rules earn their tokens empirically rather than by guesswork.
  - Per-rule ROI sweeps measure exact `Δpass^k` vs. prompt tokens saved (e.g., `depth-law-rule` verified `KEEP`; weaker rules flagged for higher-`K` verification before pruning).
- **Confidence-Gated Local Blind Judging (JEV Pattern):**
  - A local `$0` probabilistic logprobs judge (`http://127.0.0.1:11437/v1`, `τ = 0.70`, authorship stripped) resolves **`66.7%`** of borderline evaluations locally with **`0.0%` selective error** (**`100%` calibrated accuracy** at threshold `0.7704`), escalating only ambiguous cases to a frontier model.
- **Automatic R&D Pipeline (Not Closed-World Brainstorming):**
  - **`paper_radar` (Live Frontier Discovery):** A 100% Python-stdlib radar polls Hugging Face Daily Papers + dual-track arXiv Atom (`cs.AI/MA/SE` + `cs.CR/OS/DC`) with `<=10s` timeouts, deduplicates across 4 local XDG sources (`$XDG_DATA_HOME/atlas/` literature & drafts + `$XDG_STATE_HOME/atlas/` user & tangential queues by canonical arXiv ID and normalized title), applies anti-mashup guardrails, and degrades gracefully offline.
  - **`research-rs` (Federated Academic Retrieval & Synthesis):** Native Rust CLI (`$XDG_BIN_HOME/research-rs`) federates academic queries across **OpenAlex**, **arXiv Atom**, **Crossref**, and **HN Algolia** (plus optional SearXNG/Brave endpoints), deduplicates/ranks candidates, runs bounded Critic→Repair passes, and enforces strict L3 frontmatter parity (`atlas-lint --strict-l3`: **`0` violations** across all active + inbox L3 notes).
- **Open-Source & Reproducible (`Apache-2.0`):**
  - Python 3.11+ stdlib + Rust CLIs, tested with air-gapped `bubblewrap` (`install → doctor → uninstall`), zero telemetry, and automated zero-PII/secret tests (`tests/test_no_pii_or_secrets.py`).

---

## 3. The 5-Minute Live Demo (No Hand-Waving)

Run these XDG-portable commands directly in a terminal to verify every claim live:

```bash
# 1. Deterministic health & security baseline (milliseconds, $0, zero LLM calls)
"${XDG_BIN_HOME:-$HOME/.local/bin}/agy-audit-baseline"

# 2. Prove guardrails earn their tokens via real ablation (UK AISI inspect_ai)
"${XDG_BIN_HOME:-$HOME/.local/bin}/agy-eval" run --suite regression --trials 3 --ablate token-budget-guard

# 3. Inspect exact cross-session edit locks & conflict protection (SQLite WAL)
"${XDG_BIN_HOME:-$HOME/.local/bin}/agy-coord" --recent

# 4. Verify hash/contract parity across every registered tool & Atlas L3 schema
"${XDG_BIN_HOME:-$HOME/.local/bin}/vault-ctl" verify
"${XDG_BIN_HOME:-$HOME/.local/bin}/atlas-lint" --strict "${XDG_DATA_HOME:-$HOME/.local/share}/atlas"

# 5. Preview a clean, secret-free bare-Linux install (zero disk writes)
./bootstrap.sh --profile core --dry-run --json
```

*(Optionally also open one dated handoff in `${XDG_DATA_HOME:-$HOME/.local/share}/atlas/00-inbox/` and one session's append-only `transcript.jsonl` to inspect exact tool inputs, outputs, and exit codes.)*

---

## 4. Skeptical CS-Major FAQ

- **"How do you stop the AI from lying that tests passed?"**
  Independent deterministic gates (`agy-eval`, `prove-it`, `cargo test`, `pytest -W error::ResourceWarning`) execute outside the model's prose and require `Exit 0`. Builders don't grade their own homework.
- **"What happens if two agents edit the same file?"**
  `coord_guard.py` enforces SQLite WAL compare-and-swap (CAS) leases with stale-read detection (`COORD_LOCK_CONFLICT` / `STALE_READ_CONFLICT`). Concurrent clobbering is rejected deterministically.
- **"Can an agent silently run `sudo` or push broken code to GitHub?"**
  No. `polkit_guard.py` blocks silent/piped privilege escalation (`pkexec` interactive prompt only), `vault_guard.py` locks read-only directories, and remote `git push` is strictly human-gated.
- **"Can I still audit every single tool call and chat?"**
  Yes. Every session writes an append-only `transcript.jsonl` log, every worker leaves a concise before/after handoff report, and `git log` / `git diff` tracks every code change in plain text.
- **"Why not keep everything in one giant prompt?"**
  Long prompts degrade attention and hide bugs. Progressive disclosure (`L0 → L1 → L2 → L3`), hard rule-file byte caps, and isolated worker chats keep reasoning fast, cheap, and testable.

---

## 5. Core Repository Layout (`agy-kit`)

| Path | Purpose |
| :--- | :--- |
| `bootstrap.sh` / `agy_kit/` | Dry-run, install, doctor, hot-plan switch, and clean uninstall |
| `modules/hooks/` | Shareable deterministic `PreToolUse` / `PostToolUse` / `Stop` hook modules (live count below) |
| `modules/skills/` | Portable workflow skills incl. `/hq`, `/audit`, `/build`, `/test`, `/review`, `/ship`, `/security-and-hardening` (live list below) |
| `modules/integrations/` | Optional `systemd --user` timers, templates, and `decision_engine` (live count below) |
| `modules/atlas-starter/` | Progressive `L0 -> L3` Atlas vault skeleton + stdlib `atlas-lint` |
| `scripts/sync_docs.py` | Stdlib-only repo-truth doc sync & CI drift gate |
| `docs/SYSTEM-QUICKREF.md` | This zero-PII architecture overview & demo guide |
| `tests/test_no_pii_or_secrets.py` | Automated secret, PII, and contract boundary check |
| `tests/test_bootstrap_lifecycle.py` | Isolated `$HOME` lifecycle & `bwrap` air-gapped verification |
| `LICENSE` / `SECURITY.md` | `Apache-2.0` license and threat-model / reporting rules |

### Live Repository Truth

<!-- BEGIN:AUTOGEN:METRICS -->
| Metric | Count | Details |
| :--- | ---: | :--- |
| **Workflow Skills** | **`15`** | `modules/skills/*/SKILL.md` |
| **Hook Modules** | **`17`** `.py` | `18` total files in `modules/hooks/` + `1` POSIX shell (`session_start.sh`) |
| **Integrations** | **`6`** `.py` | `2` `.toml.tmpl` templates + `5` `systemd --user` timer/service pairs (`18` files) |
| **Profiles** | **`4`** | `minimal`, `core`, `research`, `full` |
| **Unit Tests** | **`59`** | Discovered across `7` `tests/test_*.py` files via `unittest` |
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

### Profile Matrix

<!-- BEGIN:AUTOGEN:PROFILES -->
Live profile definitions (`4` profiles verified against `agy-kit.example.toml` and `agy_kit/config.py`):

| Profile | Extends | Added Modules | Live Module Counts |
| :--- | :--- | :--- | :--- |
| `minimal` | — | `directives`, `minimal_hooks` | — |
| `core` | `minimal` | `full_hooks`, `skills`, `ref_standards` | 17 `.py` + 1 `.sh`, 15 skills |
| `research` | `core` | `atlas_starter`, `decision_engine` | — |
| `full` | `research` | `systemd_units`, `ntfy_hook` | 5 timer/service pairs |
<!-- END:AUTOGEN:PROFILES -->

### Skills, Hooks & Integrations Inventory

<!-- BEGIN:AUTOGEN:SKILLS -->
**Skills (`15`):** [`audit`](../modules/skills/audit/SKILL.md), [`build`](../modules/skills/build/SKILL.md), [`frontend-ux`](../modules/skills/frontend-ux/SKILL.md), [`hq`](../modules/skills/hq/SKILL.md), [`playbook`](../modules/skills/playbook/SKILL.md), [`proof-ladder`](../modules/skills/proof-ladder/SKILL.md), [`remember`](../modules/skills/remember/SKILL.md), [`review`](../modules/skills/review/SKILL.md), [`security-and-hardening`](../modules/skills/security-and-hardening/SKILL.md), [`ship`](../modules/skills/ship/SKILL.md), [`socratic-tutor`](../modules/skills/socratic-tutor/SKILL.md), [`spec`](../modules/skills/spec/SKILL.md), [`tasks`](../modules/skills/tasks/SKILL.md), [`test`](../modules/skills/test/SKILL.md), [`tripartite-council`](../modules/skills/tripartite-council/SKILL.md)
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

*Built to be read, benchmarked, forked, and audited — not taken on faith.*
