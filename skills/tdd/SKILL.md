---
name: tdd
description: Stage 4 of the software factory. Implement the stack plan one slice at a time. Turn each V-NN and DC-* row of the slice into an executable check, prove it fails (red), implement until it passes (green), refactor, then commit the slice as one small Sapling commit (`factory commit S-n`) that is green and reviewable on its own.
---

# Stage 4: Verification-driven TDD

Prerequisites: spec, verification and all four design docs approved, no open revision, formal spec model-checked if required, and `stack.md` valid. Run `.factory/factory stage tdd`.

Coding happens **slice by slice**, in `stack.md` order. Each slice becomes one Sapling commit, which is one reviewable change set (about 400 lines on average, never more than 800).

## Per slice
For slice S-n, work through its rows only. Don't start the next slice's behaviour.
1. **Write the check** exactly as its row describes it: test, property, architecture rule, type-level constraint, benchmark assertion. Name tests after the row, e.g. `test_v03_rejects_oversized_payload` / `@DisplayName("V-03 ...")`.
2. **Red:** `.factory/factory record-red V-03 "<command that runs just this check>"`. It must fail *for the right reason*: an assertion about missing behaviour, not an import error or typo. If it passes before you've implemented anything, the check is wrong or the behaviour already exists. Investigate before going on. The run is logged in `tdd-log.md`.
3. **Green:** write the minimum production code that makes it pass, **in the shape the design prescribes**: the modules, types and dependency direction from oo.md, the contract from api.md's artifact, the schema from data.md, the timeouts and retries from architecture.md. The post-edit hook formats and lints every file you touch. Fix what it reports right away.
4. **Refactor** while green. Run `.factory/factory gate` (format, lint, types, all tests) before moving on.
5. When every row of the slice is green: **`.factory/factory commit S-n`**. It refuses if the change exceeds the size limit or the gate is red. The commit message is `[S-n] <title>` with the feature and rows. Then move to the next slice.

## Working with the stack (Sapling)
- `sl` shows the stack (smartlog). `sl goto <commit>`, `sl prev` and `sl next` move through it.
- **A fix belongs in an earlier slice:**
  - `sl goto <that commit>`, edit, then `sl amend`. Descendants are restacked automatically; if not, run `sl restack`.
  - Or, from the top, `sl absorb` moves each pending hunk into the commit that last touched those lines.
  - Then `sl goto top`.
- **A slice grew too big:** use `sl split` (interactive hunk selection; use `-r <commit>` for an earlier one). Or commit it as two slices, then update `stack.md`: add the slice and move rows to it.
- **Two commits are really one slice:** `sl fold --from .^` folds the current commit into its parent.
- The Stop hook blocks when more than the maximum is left uncommitted. Commit the slice or split it.
- Never push or submit; that is the human's call (`! .factory/factory submit`).

## Rules
- Static checks are part of "green". mypy --strict / ErrorProne errors are failures, not warnings.
- Don't change a test to fit the implementation unless the test was wrong. If the test was wrong, say why in `tdd-log.md`.
- No `sleep`-based timing in tests. Use fake clocks, latches or awaitility-style polling with timeouts.
- Property tests: keep the failing seed or example Hypothesis/jqwik reports as an explicit regression example.
- Rows belong to the slice that claims them in `stack.md`. If a row lands elsewhere, move it in `stack.md` so the plan matches the commits.
- If a row turns out to be infeasible or wrong, loop back: `.factory/factory revise <verification|architecture|api|data|oo> --from tdd "<why>"`, then fix the document and ask for re-approval.
- If the code can't follow the approved design (a missing type, a wrong boundary, a contract that doesn't fit), stop and loop back with `revise <doc> --from tdd "<why>"`. Revise the design doc and its artifact, explain why, and get re-approval (then re-confirmation of the later docs). Never let the code silently diverge.
- A skipped test verifies nothing. The gate fails on any skipped test in fresh JUnit-XML reports (pytest, surefire, Gradle, ctest's `.factory/reports/ctest.xml`) unless the human lists it under `allow_skipped` in `.factory/config.json`.
- jqwik gotcha: a `@Property` carrying JUnit annotations (`@DisplayName`, `@Test`) is silently skipped. Use jqwik's `@Label`.
- C++:
  - Name tests after the row: `TEST(Dedup, V03_DuplicateDuringApplyWindowIsNotReapplied)`, `RC_GTEST_PROP(Dedup, V02_…, ())`.
  - A compile or link error is not a valid red. Declare the function or class first (returning a wrong value or throwing), then get a behavioural red.
  - ASan/UBSan reports are failures. Never silence one with `__attribute__((no_sanitize))` or suppression files unless the user agrees (ACCEPTED-RISK).
  - For concurrency rows, also run the `tsan` preset: `cmake --preset tsan && cmake --build --preset tsan && ctest --preset tsan`. Its emulator setting runs the tests under `setarch -R`, because GCC's TSan crashes with high-entropy ASLR.
  - Keep the RapidCheck failure line (`Falsifiable after N tests … seed`) as an explicit regression test.
- Red must fail *for the right reason*: if the first red is an ImportError or compile error, add the minimal API stub (keeping the old behaviour) and get a behavioural red.
- **Manual** rows: do not fake them. Leave them for the evidence stage, where the human performs or witnesses them.

## Exit
Every slice is committed. Every automated V- and DC-row has a red entry in `tdd-log.md` and is now green. **`.factory/factory stack-check`** passes: it checks out every commit in the stack on its own and requires its tag, its size and a green gate. Then hand off to the `test-auditor` and `design-auditor` subagents and the `evidence` skill.
