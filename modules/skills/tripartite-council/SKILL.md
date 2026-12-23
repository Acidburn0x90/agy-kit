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

## Roles & Process
1. **Phase 1 — Pioneer (Thesis):** Propose the highest-leverage architecture within physical resource and token budgets.
2. **Phase 2 — Red-Teamer (Antithesis):** Evaluate in cold isolation across concurrency/TOCTOU races, memory bounds, least-privilege/path traversal, and crash/recovery modes. Concrete failure mechanics required.
3. **Phase 3 — Synthesizer (Pragmatist):** Reject artificial middle-ground bloat. Keep only the smallest stdlib-first design that eliminates real failure vectors, and gate approval on deterministic tests (`Exit 0`).
