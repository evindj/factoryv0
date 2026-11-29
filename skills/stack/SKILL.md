---
name: stack
description: Stage 3f of the software factory. Before any production code, plan how the implementation is split into a Sapling stack of small commits (slices), each green on its own and reviewable independently. The plan covers every automated V- and DC-row and targets an average of about 400 changed lines per commit. Writes stack.md, which is validated mechanically, not approved.
---

# Stage 3f: Stack plan

Prerequisites: all six documents approved, no open revision, design review converged, formal spec model-checked if required. Run `.factory/factory stage stack`.

Sapling must be installed: `.factory/factory install-sapling` (user-local, no sudo). It works inside the existing git checkout, and `git` keeps working.

## Goal
The implementation lands as a **stack of small commits**, one per slice. Each commit becomes its own PR (`sl pr submit --stack`), reviewed on ReviewStack where a PR shows only its own commit. A reviewer must be able to understand and approve each slice alone.

## Procedure
1. **List the work.** Collect every automated V-row (verification.md) and every DC-row of the design docs that apply. Note the design elements each row needs: modules and types (oo.md), operations (api.md), tables and migrations (data.md), resiliency mechanisms (architecture.md).
2. **Cut slices.**
   - **Start with a walking skeleton:** the thinnest end-to-end path, with architecture rules and contract or migration scaffolding in place early so later slices are checked against them.
   - **Vertical, not horizontal:** a slice delivers whole rows, with tests and the code they need together. Don't put "all tests" or "all models" in one commit.
   - **One purpose per slice.** Keep refactors, renames and pure moves in their own slice, before the behaviour change that needs them. Keep mechanical changes (generated code, migrations scaffolding) apart from logic.
   - **Each slice is green on its own:** the full gate passes at that commit. Later behaviour can be stubbed, but no test is left failing or skipped.
   - **Order by dependency.** `Depends on` names only earlier slices.
   - **Size:** estimate the changed lines, excluding docs, specs and lockfiles. Aim for an average of about 400 and never more than 800 per slice. If you can't size a slice, it isn't understood yet.
3. **Write `stack.md`.** Give each slice its rows, design elements, dependencies and estimate. Explain the order in *Notes*.
4. **Confidence check.** No human approval is needed, so be honest:
   - Can each slice's purpose be stated in one line?
   - Could a reviewer approve slice k without reading slice k+1?
   - Does every slice leave the system working?
   - Are the risky rows (concurrency, resiliency, data migrations) in small, focused slices rather than buried in a big one?
   - Would any slice pass review while hiding a problem that only shows up in a later one?
   If any answer is no, re-cut.
5. **Validate:** `.factory/factory status` must show `stack.md valid`. The edit guard keeps production code blocked until it is.

The plan can change during TDD. If a slice turns out wrong or too big, update `stack.md` (it isn't approval-hashed) and keep the commits in step with it.
