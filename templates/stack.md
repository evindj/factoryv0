---
feature: {{feature}}
---

# Stack plan: {{feature}}

How the implementation is split into a **stack of small commits**, each reviewable on its own (Sapling, one PR per commit).
This is validated mechanically (`.factory/factory status`), not approved. Get the split right before coding:

- Every **automated** V-row and every DC-row of a design doc that applies goes into **exactly one** slice.
- Each slice is **green on its own**: its tests and the code they need, in one commit, passing the full gate.
- Slices are ordered by dependency (`Depends on` names only earlier slices). Start with a walking skeleton.
- Keep refactors and pure moves in their own slice, separate from behaviour changes.
- Size: an average of about 400 changed lines per commit, and at most 800 for any one commit. Docs, specs and lockfiles don't count. Both limits can be changed in `.factory/config.json` → `stack`.
- A reviewer should be able to say what each slice does in one line, and approve slice k without reading k+1.

| Slice | Title | Rows | Design elements | Depends on | Est. lines |
|-------|-------|------|-----------------|------------|------------|
| S-1   |       |      |                 | -          |            |

## Notes
<!-- Why this order; what each slice leaves stubbed; anything a reviewer should know about the boundaries. -->
