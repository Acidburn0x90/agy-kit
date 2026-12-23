---
id: mission-control
title: "Mission Control — Rolling Priorities & Active Threads"
layer: L3
domain: inbox
summary: "Rolling Chief-of-Staff board tracking active agent threads, open handoffs, and next milestones."
status: active
private: false
updated: 2026-12-23
parents: ["[[00-ATLAS|Atlas]]"]
cites: []
supports: []
contradicts: []
applies_to: []
confidence: 0.95
---
# Mission Control

Keep this board `<= 80` lines. Dispatch heavy multi-file builds and audits to fresh worker conversations via `/hq`.

## Active Loops
1. **Bootstrap Verification:** Run `./bootstrap.sh --doctor` and `atlas-lint --strict {{ATLAS_DIR}}` to confirm environment health.

## Scratchpad / Tangents
- [ ] Customize `agy-kit.toml` from `agy-kit.example.toml` for local workstation preferences.

## Next Queue
1. Create your first project dossier under `30-projects/<repo-slug>/` and start with `/spec`.
