---
name: frontend-ux
description: Google-backed frontend and UI/UX engineering standard (Material Design 3, web.dev Core Web Vitals & WCAG 2.2 AA, Google PAIR AI UX).
---

# Frontend & UI/UX Standard (`frontend-ux`)

Before creating, modifying, or auditing any web frontend, dashboard, or interactive UI:

1. **Read the canonical standard:**
   - Read `{{AGY_KIT_DATA_DIR}}/ref/frontend-ux-standards.md`.
2. **Apply all four pillars by default:**
   - **Material Design 3:** Dark tonal surface-container hierarchy (`--md-surface` -> `--md-surface-container-high`), `8%`/`10%` state layers, visible `:focus-visible` rings, responsive M3 breakpoints (`<600px` single-column with `>=48px` tap targets), and `@media (prefers-reduced-motion: reduce)`.
   - **Core Web Vitals (`web.dev`):** `tabular-nums` on live counters, reserved `min-height` (zero CLS), non-blocking critical CSS (fast LCP), and state-preserving DOM updates (never wipe open `<details>` or scroll positions with unconditional `innerHTML` on poll ticks).
   - **WCAG 2.2 AA:** `>=4.5:1` text contrast, semantic landmarks + skip link, `<button>`/`<a>` discipline, never color-only status indicators, and strict HTML escaping.
   - **Google PAIR (AI/Agent UIs):** Calibrated trust (model/tier/fallback provenance), progressive `<details>` disclosures, `/` filter, copy actions, and smart auto-scroll (`"Jump to latest"`).
