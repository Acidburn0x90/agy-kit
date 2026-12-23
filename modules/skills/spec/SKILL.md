---
name: spec
description: Run '/spec' to clarify requirements and author a structured SPEC.md before planning or coding.
---

# Spec-Driven Development (`/spec`)

Author a concrete, verifiable engineering specification before implementation.

## Workflow
1. **Phase 0 — Grounded Literature Review:** For non-hotfix projects (`>20` lines), check `docs/01-literature-review.md` (or `{{ATLAS_DIR}}/30-projects/<repo>/`) and run `research-rs` (`ground` / `brief`) if installed to ground prior art and failure modes.
2. **Clarify Ambiguities First:** Ask 1 focused multiple-choice question at a time via `ask_question` (recommended option first) whenever target constraints or invariants are underspecified.
3. **Draft `SPEC.md`:** Capture objective, architecture boundaries, XDG/path invariants, security/trust boundaries, and deterministic `Exit 0` verification gates.
4. **Next Step:** Recommend `/plan` or `/build` once `SPEC.md` is confirmed.
