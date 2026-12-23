# Frontend & UI/UX Engineering Standards

Authoritative baseline for web frontends, dashboards, and interactive agent UIs. Synthesizes **Material Design 3**, **`web.dev` Core Web Vitals & WCAG 2.2 AA**, and **Google PAIR (People + AI Guidebook)**.

---

## 1. Material Design 3 Tonal Hierarchy & Breakpoints

### Dark Tonal Surface Containers
Use tonal surface elevation rather than heavy drop shadows:
- `--md-surface`: `#0b0b0d` (base canvas)
- `--md-surface-container-lowest`: `#070709` (terminal/code/log wells)
- `--md-surface-container-low`: `#111115` (headers, secondary strips)
- `--md-surface-container`: `#16161b` (default cards & panes)
- `--md-surface-container-high`: `#1f1f27` (elevated/active elements)
- `--md-outline` / `--md-outline-variant`: `#34343f` / `#25252d`

### State Layers, Focus Rings & Motion
- **State layers:** `8%` hover, `10%` focus/pressed via `color-mix(in srgb, currentColor 8%, transparent)`.
- **Focus rings:** Visible `:focus-visible` indicator (`outline: 2px solid #93c5fd; outline-offset: 2px;`).
- **Breakpoints:** Compact `< 600px` (single column, `>= 48px` touch targets), Medium `600–839px`, Expanded `840–1199px`, Large `1200–1599px`, Extra-Large `>= 1600px` (`max-width: 1600px`).
- **Reduced Motion:** Always honor `@media (prefers-reduced-motion: reduce)`.

---

## 2. Core Web Vitals (`web.dev`)

- **LCP <= 2.5s:** Inline critical CSS for self-contained dashboards; avoid blocking first paint on external CDNs; use `font-display: swap`.
- **INP <= 200ms:** Keep handlers `< 50ms`; use event delegation. Never overwrite interactive DOM subtrees unconditionally with `innerHTML` on polling ticks—memoize data signatures and preserve open `<details>`, focus, and scroll offsets.
- **CLS <= 0.1:** Apply `font-variant-numeric: tabular-nums` on all live counters and reserve `min-height` / `aspect-ratio` on async containers.

---

## 3. Accessibility (WCAG 2.2 AA)

- **Contrast:** `>= 4.5:1` for body text and `>= 3:1` for large text, borders, and focus indicators.
- **Never color-only status:** Pair color with shape/glyph and text (`● ONLINE`, `▲ FALLBACK`, `■ OFFLINE`).
- **Landmarks & Semantics:** `<header>`, `<nav>`, `<main id="main-content">`, `<section>`, `<footer>`, skip-to-content link, `<button type="button">` (`aria-pressed` on toggles), `<a href>` for navigation, and HTML-escaped untrusted text.

---

## 4. Google PAIR (AI & Agent Interfaces)

- **Calibrated Trust:** Surface model ID, routing tier (`local` vs `cloud`), latency, fallback badges, and offline states clearly.
- **Progressive Disclosure:** Lead with concise summaries; place verbose reasoning, prompts, and raw citations inside persistent `<details>` blocks.
- **User Control:** Support Pause/Resume, `/` live filter (`Esc` clears), one-click Copy feedback, and smart auto-scroll (`"Jump to latest"` when scrolled up).

---

## 5. Pre-Ship Verification Checklist

- [ ] Text contrast `>= 4.5:1`; zero color-only indicators.
- [ ] Keyboard navigation (`Tab`, `Enter`/`Space`, `Esc`, `/`) with visible `:focus-visible` rings and skip link.
- [ ] Compact `< 600px` layout has `>= 44–48px` tap targets and zero horizontal overflow.
- [ ] Polling updates preserve open `<details>`, scroll position, and focus with zero CLS.
- [ ] `prefers-reduced-motion: reduce` disables non-essential motion.
