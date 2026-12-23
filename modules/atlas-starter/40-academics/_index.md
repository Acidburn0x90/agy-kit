---
id: domain-academics
title: "Academics & Study Vault"
layer: L1
domain: academics
summary: "Coursework and study folders enforcing draft-first editing and read-only published notes."
status: verified
private: false
updated: 2026-12-23
parents: ["[[00-ATLAS|Atlas]]"]
cites: []
supports: []
contradicts: []
applies_to: []
confidence: 0.95
---
# Academics & Study Vault (L1)

Stage edits inside `<course>/drafts/` first. Direct writes to `<course>/published/` are blocked deterministically by `vault_guard.py`; promote finalized notes via `install -m 444`.
