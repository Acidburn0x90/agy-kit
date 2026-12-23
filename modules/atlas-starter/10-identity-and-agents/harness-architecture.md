---
id: harness-architecture
title: "Deterministic Agent Harness Architecture"
layer: L2
domain: identity-and-agents
summary: "L2 architectural playbook for XDG-isolated living memory, PreToolUse/PostToolUse/Stop guardrails, and L0-L3 progressive disclosure."
status: verified
private: false
updated: 2026-12-23
parents: ["[[10-identity-and-agents/_index|Identity & Agent Harness]]"]
cites: []
supports: []
contradicts: []
applies_to: []
confidence: 0.95
---
# Deterministic Agent Harness Architecture (L2)

1. **Token Budget Protection:** `token_guard.py` blocks lockfiles/binaries and caps unwindowed reads to `100` lines; `cmd_token_guard.py` routes noisy CLI output through `stream-cap`.
2. **Cross-Session Safety:** `coord_guard.py` enforces SQLite WAL compare-and-swap leases (`15s` TTL) and injects cross-session file-edit deltas on `PreInvocation`.
3. **Verification Loop:** `tdd_gate.py` and `prove-it --verify` require failing reproduction tests before production fixes and catch hollow tests via mutation injection.
4. **Privilege & Sandbox Boundaries:** `polkit_guard.py` forbids `NOPASSWD` and `sudo -S`; `sandbox-agent` isolates untrusted repositories inside `bwrap --unshare-net`.
