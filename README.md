# software-factory

A Claude Code plugin for writing Python, Java and C++ software with high confidence.
Each feature goes through gated stages, and hooks enforce the gates, so they don't depend on the model remembering to follow them.

```
[ideation] ─▶ spec ─▶ verification ─▶ architecture ─▶ API  ─▶ data   ─▶ OO     ─▶ [formal] ─▶ stack   ─▶ TDD   ─▶ evidence
why; worth    what    how we'll       components,     API     data      types,    TLA+        slices     red →    proof per
it? (opt.)            KNOW            failures        file    schema    layers                ~400 ln    green    V/DC row
every arrow up to OO is a human approval; any later stage can loop back to any earlier document
```

**Optional ideation comes first.** Before anything is specified, an `assumption-challenger` subagent and Claude challenge the idea itself: is the problem real and for whom, what must be true for it to be worth building (each assumption challenged, then validated, invalidated or explicitly accepted), what are the alternatives (including doing nothing and a smaller version), and what is out of scope. It ends in `ideation.md` with a `proceed` or `drop` decision that you approve. Skip it for small, clear changes.

**Verification design comes before design and TDD.** For each acceptance criterion you brainstorm every way to prove it: functional, property-based, edge cases, contracts, static/architecture, concurrency, non-functional, mutation strength and manual checks. Then you do an adversarial pass: *"how could this be wrong and still pass?"*. Only then are tests written. When the design involves distributed protocols, concurrency or non-trivial state machines, a **formal specification** (TLA+/Alloy) is written and model-checked before any code. Each of its properties is then linked to a code-level check.

**Then four gated design phases**, each a document in `design/` approved by the human:

| Phase | Document | Artifact (hashed into the approval) | Design-conformance checks (`DC-*` rows) |
|---|---|---|---|
| High-level architecture & resiliency | `architecture.md` | – | fault injection per failure mode, timeout/retry config tests, module boundaries; also holds the formal-spec decision |
| API | `api.md` | `openapi.yaml` / AsyncAPI / `.proto` / `.pyi` stub / Java interface / C++ header | contract tests generated from the artifact, breaking-change diff |
| Persistence | `data.md` | `schema.sql` / migrations | migrations on the real DB (Testcontainers, or a CTest fixture for C++), schema diff vs `schema.sql`, constraint tests |
| Object-oriented | `oo.md` | – | at least one ArchUnit / import-linter / check_layers rule, which runs in the gate |

There are **two layers of checks**:
- **V-rows** prove the spec. They are derived from the spec alone, so they don't share the design's blind spots and they survive a redesign.
- **DC-rows** prove the code follows the design.

**The gates form a loop, not a one-way chain.** When a later stage shows that an approved document is wrong, Claude runs `.factory/factory revise <doc> --from <stage> "<why>"`. This records the reason in `revisions.md` and blocks code. Claude then fixes the document, and you re-approve it. Every later document must then be re-confirmed: `approve <doc>` shows what changed upstream and why, and you confirm with `--yes`. Re-approving a changed document without an open revision is refused. After oo, a `design-reviewer` subagent checks that all six documents agree before code starts.

**Coding happens as a stack of small commits.** Before any production code, `stack.md` splits the work into *slices*. Each slice owns some V-/DC-rows and is green on its own, and slices average about 400 changed lines (800 max per commit). The plan is validated mechanically, not approved. During TDD each slice becomes one [Sapling](https://sapling-scm.com) commit (`factory commit S-n`). `factory stack-check` checks out every commit on its own and requires its slice tag, its size budget and a green gate. You submit the stack with `! .factory/factory submit` (`sl pr submit --stack`), which creates one PR per slice to review on ReviewStack. Sapling runs inside the existing git checkout, so `git` keeps working.

Evidence must cover both. A phase that doesn't apply says `applies: no` with a `reason:`, and the human still approves it. A `design-auditor` subagent checks the implementation against the approved design before the evidence stage.

## Install

```bash
# try it in one session
claude --plugin-dir /path/to/software-factory

# or add this repo as a local marketplace and install it
claude plugin marketplace add /path/to/software-factory
claude plugin install software-factory@software-factory
```

Then, inside a Python, Java or C++ (CMake) project:

```
> /software-factory:factory enable the factory here
```
or directly: `python3 /path/to/software-factory/scripts/factory.py init`.

This creates `.factory/` (state, a `.factory/factory` CLI shim and a `.gitignore` for local state and reports), `docs/specs/`, and a section in `CLAUDE.md`. It detects the stacks (`pyproject.toml` → python, `pom.xml` → maven, `build.gradle[.kts]` → gradle, `CMakeLists.txt` → cmake) and reports whether Sapling is installed.
**Commit `.factory/approvals.json` and `docs/specs/`.** They're the audit trail.

One-time tools, no sudo: `.factory/factory install-sapling` (for stacked commits) and, for C++, `.factory/factory install-cpp-tools`.

## Daily use

```
> /software-factory:factory add rate limiting to the ingest endpoint
```

Claude writes the spec and asks you to approve it. You review it and run:

```
! .factory/factory approve spec
```

The same goes for `verification`, `architecture`, `api`, `data` and `oo`, in that order. With the optional ideation step (`/software-factory:factory ideate: <idea>`), `ideation` comes first. The `!` prefix matters: approvals are human-only, and hooks block Claude from approving its own work. Editing a document (or a design artifact) after approval invalidates the approval. Re-approving an earlier document invalidates every later one.

| Command (`.factory/factory …`) | Who | What |
|---|---|---|
| `status` | anyone | active feature, approvals, formal and evidence status |
| `new <slug>` | Claude | create `docs/specs/NNNN-slug/` (spec, verification, `design/*`, `stack.md`, `revisions.md`, evidence) from templates; `--ideate` also creates `ideation.md` and starts at the `ideate` stage |
| `ideate` | Claude | add the optional `ideation.md` to the active feature |
| `stage <name>` | Claude | record the current stage (`ideate`, `spec`, `verify-design`, `architecture`, `api`, `data`, `oo`, `formal`, `stack`, `tdd`, `evidence`, `done`) |
| `approve ideation\|spec\|verification\|architecture\|api\|data\|oo [--yes]` | **human** | in order (ideation only when the feature has one; `decision: drop` blocks the spec; a high-risk assumption can't stay `open`); validates the doc, then records the sha256 of the doc plus its artifacts. A changed doc needs an open revision. `--yes` re-confirms an unchanged doc after upstream changes |
| `revise <doc> --from <stage> "<why>"` | Claude | reopen an approved doc (the loop back); logged in `revisions.md`; blocks code until re-approved |
| `spike` / `spike --off` | **human** | escape hatch for exploration (loudly disables the edit guard) |
| `gate` | anyone | the full gate of the detected stacks: format check, lint, types, build, architecture rules, tests (see the Stop hook below) |
| `record-red V-NN "<cmd>"` | Claude | run a check that must fail and log it to `tdd-log.md` |
| `model-check <Spec.tla> [--config X.cfg] [--expect-violation P]` | Claude | run TLC, write `<Spec>[.<Cfg>].model-check.log`; `--expect-violation` is for vacuity probes and seeded bugs |
| `install-cpp-tools [--force]` | anyone | pip-install clang-format, clang-tidy and gcovr into `~/.local/share/software-factory/cpp-tools` and link them into `~/.local/bin` (no sudo) |
| `install-sapling [--force]` | anyone | install Sapling (`sl`) under `~/.local` (no sudo); set `ui.username` from git and ReviewStack as the PR domain |
| `commit S-n [-m …]` | Claude | commit the working copy as slice S-n: new non-generated files added, size ≤ max, gate green, message `[S-n] <title>` |
| `stack-check` | anyone | each commit in the stack: known `[S-n]` tag, ≤ max lines, gate green when checked out alone; average ≤ target; in evidence, every slice committed |
| `submit` | **human** | stack-check for this exact top, then `sl pr submit --stack` (one PR per slice) |
| `evidence` | anyone | check `evidence.md` covers every `V-NN` row and every `DC-*` row of the design docs that apply |

## What the hooks enforce
All hooks do nothing in projects without `.factory/`.

| Hook | Enforces |
|---|---|
| PreToolUse Edit/Write | production code is blocked until all six documents (spec, verification, architecture, api, data, oo) are approved and unchanged, including design artifacts, no revision is open, `formal:` is decided in architecture.md, required formal specs pass model checking on their current content, and `stack.md` is valid. Production code means: `.py` files outside tests (`test`/`tests` dirs, `test_*.py`, `*_test.py`, `conftest.py`); Java/Kotlin/Scala under `src/main/`; C/C++ sources and headers outside `test`/`tests`/`testing`, vendored dirs (`third_party`, `external`, `extern`, `vendor`, `_deps`) and build dirs (`build*`, `cmake-build-*`), and not named like a test (`*_test.*`, `*_tests.*`, `test_*`, `*_unittest.*`, `*Test.*`) |
| PreToolUse Bash/Write | Claude cannot run `approve`/`spike`/`submit`, `sl pr submit`, `sl push` or `git push`, or write `.factory/approvals.json` |
| PostToolUse Edit/Write | format + lint the touched file (ruff; Spotless via mvnw/gradlew; clang-format, then clang-tidy for C/C++ translation units listed in `compile_commands.json`); lint failures go back to Claude |
| Stop | full gate (also fails on any **skipped** test in fresh JUnit-XML reports, unless allowed) : ruff format/check, mypy, pytest, `lint-imports` (when import-linter is configured), `mvn verify` / `gradle check` (ArchUnit runs here), or for CMake: clang-format, configure with ASan+UBSan and warnings as errors, build, clang-tidy, ctest (the `layers` rule runs here); must pass before Claude can say it's done; in the tdd stage it also blocks when more than the per-commit maximum is left uncommitted; during the evidence stage `evidence.md` must also be complete. Skipped when nothing changed since the last green run, and in the design stages (ideate … stack) while production code is still locked; gives up loudly after 3 attempts |

Override commands and stack sizes per project in `.factory/config.json`:
```json
{ "commands": { "gate": ["uv run pytest -q", "uv run mypy"], "python_file": "uv run ruff check {file}" },
  "stack": { "target_lines": 400, "max_lines": 800, "exclude": ["src/generated/*"] },
  "allow_skipped": ["Suite.test_name"] }
```
`commands.gate` replaces the whole gate. `python_file`, `java_file` and `cpp_file` replace the per-file post-edit check (`{file}` is the edited path). For CMake, a `factory` configure preset in `CMakePresets.json` is used when present; its `binaryDir` is the build dir the gate, clang-tidy and ctest use (default `build/factory`).

## Toolchain baselines
- `templates/python/pyproject.toml`: uv, pytest, Hypothesis, ruff (bug-oriented rules), mypy --strict, coverage, mutmut, import-linter
- `templates/java/maven/` and `templates/java/gradle/`: JUnit 5, AssertJ, jqwik, ArchUnit, Spotless (google-java-format), ErrorProne + NullAway, JaCoCo, PIT
- `templates/cpp/cmake/`: CMake ≥ 3.25 + CTest, C++20, GoogleTest and RapidCheck (pinned and fetched), presets `factory` (ASan+UBSan, -Werror), `tsan` and `coverage` (gcovr), `.clang-format`, `.clang-tidy`, and `layers.json` + `tools/check_layers.py` for architecture rules. Tools: CMake, Ninja and a C++20 compiler from the system (`sudo apt install cmake ninja-build g++`). clang-format, clang-tidy and gcovr come from pip without sudo: `.factory/factory install-cpp-tools` puts them in a private venv and links them into `~/.local/bin`. libFuzzer and Mull need `clang`.
- `templates/formal/`: TLA+ module and .cfg skeleton, Alloy skeleton
- Tool lookup: project wrapper (`mvnw`/`gradlew`, `uv`, `.venv`), then `PATH` (cmake and ctest from `PATH`; clang-format and clang-tidy from `PATH`, which includes the `~/.local/bin` links made by `install-cpp-tools`, or the project `.venv`), then the plugin's git-ignored `.tools/` (`apache-maven-*`, `gradle-*`, `tla2tools.jar`). TLC can also use `TLA2TOOLS_JAR` or `~/.factory/tla2tools.jar`.

## Layout
```
.claude-plugin/plugin.json   hooks/hooks.json   scripts/factory.py (stdlib only)
skills/   factory · ideate · spec · verify-design · design-architecture · design-api · design-data · design-oo · formal-spec · stack · tdd · evidence
agents/   assumption-challenger · verification-designer · architecture-designer · api-designer · data-designer · oo-designer · design-reviewer · spec-modeler · test-auditor · design-auditor
templates/  ideation · spec · verification · stack · revisions · evidence · CLAUDE.md.snippet
            design/ (four design templates + openapi.yaml / schema.sql starters)
            python/ · java/{maven,gradle} · cpp/cmake · formal/
fixtures/   python-sample · java-maven-sample · java-gradle-sample · cpp-cmake-sample · formal-sample
tests/
```

## Developing the factory
```bash
python3 -m venv .venv && .venv/bin/pip install pytest hypothesis mypy ruff
python3 scripts/factory.py install-cpp-tools   # clang-format, clang-tidy, gcovr (pip, no sudo)
.venv/bin/ruff format --check . && .venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/pytest -rs
```
The C++ tests need CMake ≥ 3.25, Ninja and a C++20 compiler, plus network access the first time (GoogleTest and RapidCheck are fetched). Tests that need a missing tool are skipped, and `-rs` says which.
The fixtures are the factory's own verification targets:
- `fixtures/python-sample`: real ruff/mypy/pytest runs, including a regression test derived from a TLC counterexample
- `fixtures/java-*-sample`: build tools are stubbed in unit tests. `.factory/factory gate` there runs real `mvn verify` / `gradle check` (ErrorProne, Spotless, JUnit + jqwik, JaCoCo). `mvn org.pitest:pitest-maven:mutationCoverage` gives 12/12 mutants killed.
- `fixtures/cpp-cmake-sample`: the same DedupProcessor in C++20, with GoogleTest V-01..V-06 (incl. the TLC counterexample replays), a RapidCheck property, a multi-threaded test (run it under `ctest --preset tsan`), and a `layers` rule. The factory's tests build it for real (ASan+UBSan). They check that the seeded check-then-act bug fails V-03, that a `GTEST_SKIP` fails the gate, and that a forbidden include fails `layers`.
- `fixtures/formal-sample`: `Dedup.tla` passes, including liveness. `DedupRace.cfg` (seeded check-then-act race) and `DedupProbe.cfg` (vacuity probe) must report violations. The Python, Java and C++ regression tests V-03/V-04 replay the two counterexamples TLC found.
