---
name: frontend-ux
description: Google-backed frontend and UI/UX engineering standard (Material Design 3, web.dev Core Web Vitals & WCAG 2.2 AA, Google PAIR AI UX).
---

# Frontend & UI/UX Standard (`frontend-ux`)

Before creating, modifying, or auditing any web frontend, dashboard, portal, or interactive UI:

1. **Read the canonical standard:**
   - Read `{{AGY_KIT_DATA_DIR}}/ref/frontend-ux-standards.md` for exact tokens, breakpoints, Core Web Vitals targets, WCAG 2.2 AA rules, and Google PAIR AI UX patterns.
2. **Apply all four pillars by default:**
   - **Material Design 3:** Dark tonal surface-container hierarchy (`--md-surface` -> `--md-surface-container-high`), `8%`/`10%` state layers, visible `:focus-visible` 2px+ rings, responsive M3 breakpoints (`Compact <600px` with `>=44–48px` tap targets), and `@media (prefers-reduced-motion: reduce)`.
   - **Core Web Vitals (`web.dev`):** `tabular-nums` on live counters, reserved `min-height` (zero CLS), non-blocking critical CSS/fonts (fast LCP), and **state-preserving DOM updates** (memoized signatures, preserved `<details>` open state & scroll position — never wipe interactive DOM with unconditional `innerHTML` on poll ticks).
   - **WCAG 2.2 AA:** `>=4.5:1` text contrast, semantic landmarks + skip link, `<button>`/`<a>` discipline (`aria-pressed` on toggles), never color-only status indicators, `aria-live="polite"` on state transitions only, and strict HTML escaping.
   - **Google PAIR (AI/Agent UIs):** Calibrated trust (model/tier/fallback/offline provenance), progressive `<details>` disclosures, `/` filter, copy actions, keyboard shortcuts, and smart auto-scroll (`"Jump to latest"`).
3. **Run the Pre-Ship Verification Checklist** at the end of `frontend-ux-standards.md` before finishing.
