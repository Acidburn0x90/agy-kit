---
name: tripartite-council
description: Three-perspective dialectic (Pioneer, Red-Teamer, Synthesizer) for non-trivial architecture, refactor, and security decisions.
---

# Tripartite Council (Dialectical Adjudication)

Subject non-trivial architectural, concurrency, or security decisions to an adversarial three-role dialectic:

```text
               [ PROPOSED ARCHITECTURE ]
                           │
         ┌─────────────────┴─────────────────┐
         ▼                                   ▼
   [ PIONEER ]                         [ RED-TEAMER ]
  Thesis & Velocity                 Hazard Matrix & Failure
 "What is possible?"                 "How will it break?"
         │                                   │
         └─────────────────┬─────────────────┘
                           ▼
                    [ SYNTHESIZER ]
             Radical Simplicity (Ponytail)
             "What minimal diff survives?"
                           │
                           ▼
                [ EVIDENCE GATE (Exit 0) ]
```

## When to Use (and When NOT to Use)
- **Use for:** New module boundaries/interfaces, concurrency/daemons/system hooks, high-blast-radius refactors, or new external dependencies.
- **Skip for:** Mechanical operations (renaming, formatting), single-line fixes with obvious proofs, or routine read-only status checks.

## Roles & Process
1. **Phase 1 — Pioneer (Thesis):** Propose the highest-leverage minimal architecture within physical resource and token budgets.
2. **Phase 2 — Red-Teamer (Antithesis):** Evaluate in cold isolation across memory/resource bounds, concurrency/TOCTOU races, least-privilege/path traversal, and crash/SIGKILL recovery modes. Concrete failure mechanics required.
3. **Phase 3 — Synthesizer (Pragmatist):** Classify each Red-Team finding as **Critical Defect** (fix surgically), **Theoretical Over-Engineering** (prune per YAGNI), or **Accepted Trade-off** (document with `ponytail:`). Reject artificial middle-ground bloat, keep only the smallest stdlib-first design that eliminates real failure vectors, and gate approval on deterministic tests (`Exit 0`).

## Verification Checklist (Evidence Gate)
- [ ] Pioneer established clear capability goals without speculative bloat.
- [ ] Red-Teamer audited permissions, failure states, and resource bounds.
- [ ] Synthesizer pruned unneeded abstractions and enforced Ponytail simplicity.
- [ ] Verification command executed with `Exit 0`.
