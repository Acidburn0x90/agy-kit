---
name: review
description: Run '/review' for a 5-axis code review plus Ponytail simplicity check via code-reviewer.
---

# Five-Axis + Ponytail Code Review (`/review`)

1. **Identify Scope:** Inspect `git status` and `git diff --stat` (or target files specified by the user).
2. **Delegate to `code-reviewer`:**
   - Invoke `code-reviewer` (`Role: "Staff Code Reviewer"`) to inspect the diff, run relevant linters/tests and `{{XDG_BIN_HOME}}/prove-it --rubric`, and evaluate changes across **Correctness, Readability, Architecture, Security, and Performance**, plus a **Ponytail Simplicity** pass (what can be deleted or replaced with standard library primitives).
3. **Synthesize Verdict:** Report prioritized findings (`Critical`, `Required`, `Optional`, `Ponytail Cuts`) with clickable `[file:line](file:///...)` links.
