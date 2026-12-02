"""Tests for scripts/factory.py: the hooks are exercised through their real stdin/exit-code interface."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "factory.py"
FIXTURES = REPO / "fixtures"
VENV_BIN = REPO / ".venv" / "bin"

sys.path.insert(0, str(REPO / "scripts"))
import factory  # noqa: E402

# ----------------------------------------------------------------------------- helpers


def env() -> dict[str, str]:
    e = dict(os.environ)
    e["PATH"] = f"{VENV_BIN}:{e['PATH']}"  # ruff/mypy/pytest for the python fixture
    e.pop("CLAUDE_PROJECT_DIR", None)
    return e


def run_cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=root, env=env(), capture_output=True, text=True)


def hook(kind: str, root: Path, payload: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    payload = {"cwd": str(root), **payload}
    return subprocess.run(
        [sys.executable, str(SCRIPT), f"hook-{kind}"],
        input=json.dumps(payload),
        env=env(),
        capture_output=True,
        text=True,
        cwd=root,
    )


def edit(root: Path, rel: str) -> dict[str, Any]:
    return {"tool_name": "Edit", "tool_input": {"file_path": str(root / rel)}}


@pytest.fixture
def py_project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    shutil.copytree(FIXTURES / "python-sample", root)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], cwd=root, check=True)
    assert run_cli(root, "init").returncode == 0
    return root


def set_frontmatter(doc: Path, **values: str) -> None:
    """Replace `key: ...` lines inside the frontmatter of doc."""
    head, sep, body = doc.read_text().partition("\n---\n")
    lines = head.splitlines()
    for key, value in values.items():
        lines = [f"{key}: {value}" if ln.startswith(f"{key}:") else ln for ln in lines]
        if not any(ln.startswith(f"{key}:") for ln in lines):
            lines.append(f"{key}: {value}")
    doc.write_text("\n".join(lines) + sep + body)


def new_feature(root: Path) -> Path:
    assert run_cli(root, "new", "dedup").returncode == 0
    return root / factory.State.load(root).active  # type: ignore[operator]


def fill_design(spec_dir: Path, formal: str = "not-needed") -> None:
    """Architecture + OO apply (template DC rows), API + data are n/a."""
    d = spec_dir / "design"
    set_frontmatter(d / "architecture.md", applies="yes", formal=formal)
    set_frontmatter(d / "api.md", applies="no", reason="pure library, no new interface")
    set_frontmatter(d / "data.md", applies="no", reason="no persistence")
    set_frontmatter(d / "oo.md", applies="yes")


def fill_stack(root: Path, slices: list[tuple[str, list[str], int]] | None = None) -> Path:
    """Write stack.md; by default one slice owning every automated row (stack.md is not approval-hashed)."""
    spec_dir = root / factory.State.load(root).active  # type: ignore[operator]
    if slices is None:
        slices = [("Whole feature", factory.automated_row_ids(spec_dir), 100)]
    rows = "".join(
        f"| S-{i} | {title} | {', '.join(ids)} | - | {'S-' + str(i - 1) if i > 1 else '-'} | {est} |\n"
        for i, (title, ids, est) in enumerate(slices, 1)
    )
    stack = spec_dir / "stack.md"
    head = stack.read_text().split("| S-1 ")[0]
    stack.write_text(head + rows)
    return stack


def approve(root: Path, *docs: str) -> None:
    for doc in docs:
        r = run_cli(root, "approve", *doc.split())
        assert r.returncode == 0, r.stderr
    fill_stack(root)


CHAIN = ("spec", "verification", "architecture", "api", "data", "oo")


def approve_all(root: Path, formal: str = "not-needed") -> Path:
    spec_dir = new_feature(root)
    fill_design(spec_dir, formal)
    approve(root, *CHAIN)
    return spec_dir


# ----------------------------------------------------------------------------- detection / init


def test_detect_stacks_on_fixtures() -> None:
    assert factory.detect_stacks(FIXTURES / "python-sample") == ["python"]
    assert factory.detect_stacks(FIXTURES / "java-maven-sample") == ["maven"]
    assert factory.detect_stacks(FIXTURES / "java-gradle-sample") == ["gradle"]
    assert factory.detect_stacks(FIXTURES / "formal-sample") == []


def test_init_is_idempotent_and_writes_claude_md(py_project: Path) -> None:
    assert run_cli(py_project, "init").returncode == 0
    text = (py_project / "CLAUDE.md").read_text()
    assert text.count("<!-- software-factory -->") == 1
    assert os.access(py_project / ".factory" / "factory", os.X_OK)


def test_hooks_are_noops_outside_factory_projects(tmp_path: Path) -> None:
    (tmp_path / "x.py").write_text("import os\n")  # unused import would fail lint
    assert hook("pre", tmp_path, edit(tmp_path, "x.py")).returncode == 0
    assert hook("post", tmp_path, edit(tmp_path, "x.py")).returncode == 0
    assert hook("stop", tmp_path, {}).returncode == 0


# ----------------------------------------------------------------------------- edit guard


@pytest.mark.parametrize(
    ("rel", "prod"),
    [
        ("src/sample/dedup.py", True),
        ("tests/test_dedup.py", False),
        ("conftest.py", False),
        ("docs/specs/0001-x/spec.md", False),
        ("src/main/java/a/B.java", True),
        ("src/test/java/a/BTest.java", False),
        ("README.md", False),
    ],
)
def test_production_code_classification(tmp_path: Path, rel: str, prod: bool) -> None:
    assert factory.is_production_code(tmp_path, tmp_path / rel) is prod


def test_guard_blocks_prod_edit_without_spec(py_project: Path) -> None:
    r = hook("pre", py_project, edit(py_project, "src/sample/dedup.py"))
    assert r.returncode == 2
    assert "no active feature spec" in r.stderr


def test_guard_allows_tests_and_docs_anytime(py_project: Path) -> None:
    assert hook("pre", py_project, edit(py_project, "tests/test_new.py")).returncode == 0
    assert hook("pre", py_project, edit(py_project, "docs/notes.md")).returncode == 0


def test_guard_requires_every_approval_in_the_chain(py_project: Path) -> None:
    spec_dir = new_feature(py_project)
    fill_design(spec_dir)
    target = edit(py_project, "src/sample/dedup.py")
    for i, doc in enumerate(CHAIN):
        r = hook("pre", py_project, target)
        assert r.returncode == 2
        assert f"{factory.DOC_NAMES[doc]} has not been approved" in r.stderr
        approve(py_project, doc)
        assert i < len(CHAIN) - 1 or hook("pre", py_project, target).returncode == 0


def test_approval_order_is_enforced(py_project: Path) -> None:
    spec_dir = new_feature(py_project)
    fill_design(spec_dir)
    approve(py_project, "spec", "verification")
    r = run_cli(py_project, "approve", "api")
    assert r.returncode != 0
    assert "approve the earlier documents first" in r.stderr
    assert "architecture.md has not been approved" in r.stderr
    assert not factory.is_approved(py_project, spec_dir / "design/api.md")[0]


def test_unknown_doc_is_refused(py_project: Path) -> None:
    new_feature(py_project)
    assert run_cli(py_project, "approve", "evidence").returncode != 0


@pytest.mark.parametrize(
    ("doc", "frontmatter", "message"),
    [
        ("architecture", {"applies": "undecided"}, "`applies:` must be `yes` or `no`"),
        ("architecture", {"formal": "undecided"}, "`formal:` must be `required` or `not-needed`"),
        ("api", {"applies": "no", "reason": ""}, "gives no `reason:`"),
        ("api", {"applies": "yes"}, "artifact design/api/openapi.yaml does not exist"),
        ("api", {"applies": "yes", "artifacts": ""}, "declares no `artifacts:`"),
        ("data", {"applies": "yes"}, "artifact design/data/schema.sql does not exist"),
    ],
)
def test_design_doc_must_be_complete_before_approval(
    py_project: Path, doc: str, frontmatter: dict[str, str], message: str
) -> None:
    spec_dir = new_feature(py_project)
    fill_design(spec_dir)
    set_frontmatter(spec_dir / factory.DOC_NAMES[doc], **frontmatter)
    for earlier in CHAIN[: CHAIN.index(doc)]:
        approve(py_project, earlier)
    r = run_cli(py_project, "approve", doc)
    assert r.returncode != 0
    assert message in r.stderr


def test_oo_needs_an_architecture_rule_row(py_project: Path) -> None:
    spec_dir = new_feature(py_project)
    fill_design(spec_dir)
    oo = spec_dir / "design/oo.md"
    oo.write_text(
        oo.read_text().replace("| DC-OO-01 | D-OO-1   | architecture |", "| DC-OO-01 | D-OO-1   | functional |")
    )
    approve(py_project, *CHAIN[:-1])
    r = run_cli(py_project, "approve", "oo")
    assert r.returncode != 0
    assert "dimension `architecture`" in r.stderr


def test_applicable_design_doc_needs_dc_rows(py_project: Path) -> None:
    spec_dir = new_feature(py_project)
    fill_design(spec_dir)
    arch = spec_dir / "design/architecture.md"
    arch.write_text(arch.read_text().replace("| DC-ARCH-01 |", "| todo |"))
    approve(py_project, "spec", "verification")
    r = run_cli(py_project, "approve", "architecture")
    assert r.returncode != 0
    assert "no DC-* design-conformance rows" in r.stderr


@pytest.mark.parametrize("as_dir", [False, True])
def test_editing_api_artifact_invalidates_approval(py_project: Path, as_dir: bool) -> None:
    spec_dir = new_feature(py_project)
    fill_design(spec_dir)
    art_dir = spec_dir / "design/api"
    art_dir.mkdir()
    (art_dir / "openapi.yaml").write_text("openapi: 3.1.0\n")
    set_frontmatter(
        spec_dir / "design/api.md", applies="yes", artifacts="design/api" if as_dir else "design/api/openapi.yaml"
    )
    approve(py_project, *CHAIN)
    target = edit(py_project, "src/sample/dedup.py")
    assert hook("pre", py_project, target).returncode == 0
    (art_dir / "openapi.yaml").write_text("openapi: 3.1.0\npaths: {}\n")
    r = hook("pre", py_project, target)
    assert r.returncode == 2
    assert "design/api.md or one of its artifacts changed" in r.stderr
    assert run_cli(py_project, "revise", "api", "--from", "oo", "contract tweak").returncode == 0
    approve(py_project, "api")
    r = hook("pre", py_project, target)  # later docs were approved against the old API contract
    assert r.returncode == 2
    assert "design/oo.md was approved before design/api.md (R-1: contract tweak) changed" in r.stderr
    r = run_cli(py_project, "approve", "data")  # data comes first: oo waits until data is re-confirmed
    assert r.returncode != 0
    assert "git diff -- " in r.stderr
    assert ("design/api" if as_dir else "design/api/openapi.yaml") in r.stderr  # the hint names the artifacts too
    approve(py_project, "data --yes", "oo --yes")
    assert hook("pre", py_project, target).returncode == 0


def test_approval_loop_back_from_later_phase(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    target = edit(py_project, "src/sample/dedup.py")
    assert hook("pre", py_project, target).returncode == 0

    # OO design discovers the architecture needs a change: reopen it, with a reason.
    r = run_cli(py_project, "revise", "architecture", "--from", "oo", "need a cache | per tenant")
    assert r.returncode == 0
    assert "R-1 opened" in r.stdout
    assert factory.State.load(py_project).extra["stage"] == "architecture"
    rev = factory.open_revisions(spec_dir)
    assert [(x["id"], x["doc"], x["from"], x["reason"]) for x in rev] == [
        ("R-1", "design/architecture.md", "oo", "need a cache / per tenant")
    ]
    r = hook("pre", py_project, target)  # blocked as soon as the revision is open, before any edit
    assert r.returncode == 2
    assert "revision R-1 on design/architecture.md is open" in r.stderr
    assert "R-1" in run_cli(py_project, "status").stdout

    arch = spec_dir / "design/architecture.md"
    arch.write_text(arch.read_text() + "\nper-tenant cache\n")
    r = run_cli(py_project, "approve", "architecture")
    assert r.returncode == 0, r.stderr
    assert "closes R-1" in r.stdout
    assert "design/api.md" in r.stdout  # later docs need re-confirmation
    assert not factory.open_revisions(spec_dir)
    assert "closed" in (spec_dir / "revisions.md").read_text()

    # Re-confirming an unchanged later doc shows what changed upstream and needs an explicit --yes.
    r = run_cli(py_project, "approve", "api")
    assert r.returncode != 0
    assert "design/architecture.md (R-1: need a cache / per tenant)" in r.stderr
    assert "git diff -- " in r.stderr
    r = run_cli(py_project, "approve", "api", "--yes")
    assert r.returncode == 0
    assert "re-confirmed" in r.stdout
    assert hook("pre", py_project, target).returncode == 2  # data and oo still stale
    approve(py_project, "data --yes", "oo --yes")
    assert hook("pre", py_project, target).returncode == 0


def test_changed_approved_doc_needs_a_revision(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    oo = spec_dir / "design/oo.md"
    oo.write_text(oo.read_text() + "\nsilent change\n")
    r = run_cli(py_project, "approve", "oo")
    assert r.returncode != 0
    assert "no revision is open" in r.stderr
    assert run_cli(py_project, "revise", "oo", "--from", "tdd", "split the processor").returncode == 0
    approve(py_project, "oo")


def test_spec_change_loops_through_everything(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    assert run_cli(py_project, "revise", "spec", "--from", "data", "AC-1 is infeasible").returncode == 0
    assert factory.State.load(py_project).extra["stage"] == "spec"
    spec = spec_dir / "spec.md"
    spec.write_text(spec.read_text() + "\nclarified AC-1\n")
    r = run_cli(py_project, "approve", "spec")
    assert r.returncode == 0
    assert "later documents to re-confirm" in r.stdout
    assert "verification.md" in r.stdout
    r = hook("pre", py_project, edit(py_project, "src/sample/dedup.py"))
    assert r.returncode == 2
    assert "verification.md was approved before spec.md (R-1: AC-1 is infeasible) changed" in r.stderr
    approve(py_project, *[f"{d} --yes" for d in CHAIN[1:]])
    assert hook("pre", py_project, edit(py_project, "src/sample/dedup.py")).returncode == 0


def test_later_docs_wait_for_open_upstream_revision(py_project: Path) -> None:
    approve_all(py_project)
    assert run_cli(py_project, "revise", "api", "--from", "oo", "rename op").returncode == 0
    r = run_cli(py_project, "approve", "oo", "--yes")
    assert r.returncode != 0
    assert "revision R-1 on design/api.md is still open" in r.stderr


def test_revise_needs_an_approved_doc(py_project: Path) -> None:
    new_feature(py_project)
    r = run_cli(py_project, "revise", "api", "--from", "oo", "x")
    assert r.returncode != 0
    assert "just edit it" in r.stderr


def test_new_creates_design_docs(py_project: Path) -> None:
    spec_dir = new_feature(py_project)
    for name in factory.DESIGN_DOCS:
        assert factory.frontmatter(spec_dir / name)["applies"] == "undecided"
    r = run_cli(py_project, "status")
    assert "design/oo.md" in r.stdout
    assert "`applies:` must be `yes` or `no`" in r.stdout


def test_guard_allows_prod_edit_once_approved(py_project: Path) -> None:
    approve_all(py_project)
    assert hook("pre", py_project, edit(py_project, "src/sample/dedup.py")).returncode == 0


def test_editing_approved_doc_invalidates_approval(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    (spec_dir / "spec.md").write_text((spec_dir / "spec.md").read_text() + "\nsneaky change\n")
    r = hook("pre", py_project, edit(py_project, "src/sample/dedup.py"))
    assert r.returncode == 2
    assert "changed after it was approved" in r.stderr


def test_formal_required_blocks_until_model_check_passes(py_project: Path) -> None:
    spec_dir = approve_all(py_project, formal="required")
    target = edit(py_project, "src/sample/dedup.py")
    r = hook("pre", py_project, target)
    assert r.returncode == 2
    assert "no model-check log" in r.stderr

    formal = spec_dir / "formal"
    formal.mkdir()
    tla = formal / "Dedup.tla"
    tla.write_text("---- MODULE Dedup ----\n====\n")
    log = formal / "Dedup.model-check.log"
    log.write_text(f"sha256: {factory.sha256(tla)}\nRESULT: FAIL\n")
    assert hook("pre", py_project, target).returncode == 2
    log.write_text(f"sha256: {factory.sha256(tla)}\nRESULT: PASS\n")
    assert hook("pre", py_project, target).returncode == 0
    tla.write_text(tla.read_text() + "\\* edited\n")
    r = hook("pre", py_project, target)
    assert r.returncode == 2
    assert "changed since it was last model-checked" in r.stderr


def test_spike_mode_disables_guard_loudly(py_project: Path) -> None:
    run_cli(py_project, "spike")
    r = hook("pre", py_project, edit(py_project, "src/sample/dedup.py"))
    assert r.returncode == 0
    assert "SPIKE MODE" in r.stderr
    run_cli(py_project, "spike", "--off")
    assert hook("pre", py_project, edit(py_project, "src/sample/dedup.py")).returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        ".factory/factory approve verification",
        ".factory/factory approve oo",
        ".factory/factory approve oo --yes",
        "cd x && .factory/factory status; .factory/factory approve spec",
        "python3 /x/scripts/factory.py approve spec",
        ".factory/factory spike",
        ".factory/factory approve ideation",
        "echo '{}' > .factory/approvals.json",
    ],
)
def test_claude_cannot_self_approve(py_project: Path, command: str) -> None:
    r = hook("pre", py_project, {"tool_name": "Bash", "tool_input": {"command": command}})
    assert r.returncode == 2


@pytest.mark.parametrize(
    "command",
    [
        ".factory/factory status",
        "pytest -q",
        "cat .factory/approvals.json",
        '.factory/factory revise api --from oo "approve flow needs a bulk operation"',
    ],
)
def test_harmless_bash_allowed(py_project: Path, command: str) -> None:
    assert hook("pre", py_project, {"tool_name": "Bash", "tool_input": {"command": command}}).returncode == 0


def test_claude_cannot_write_approvals_file(py_project: Path) -> None:
    r = hook(
        "pre",
        py_project,
        {"tool_name": "Write", "tool_input": {"file_path": str(py_project / ".factory/approvals.json")}},
    )
    assert r.returncode == 2


# ----------------------------------------------------------------------------- post-edit static checks


def test_post_edit_formats_clean_file(py_project: Path) -> None:
    f = py_project / "src/sample/dedup.py"
    f.write_text(f.read_text().replace("    def process(", "    def   process("))
    assert hook("post", py_project, edit(py_project, "src/sample/dedup.py")).returncode == 0
    assert "def   process(" not in f.read_text()  # ruff format fixed it


def test_post_edit_blocks_on_lint_error(py_project: Path) -> None:
    f = py_project / "src/sample/bad.py"
    f.write_text("def f(x):\n    try:\n        return x\n    except:\n        pass\n")
    r = hook("post", py_project, edit(py_project, "src/sample/bad.py"))
    assert r.returncode == 2
    assert "ruff check" in r.stderr


# ----------------------------------------------------------------------------- stop gate


def test_stop_gate_green_on_clean_fixture(py_project: Path) -> None:
    r = hook("stop", py_project, {})
    assert r.returncode == 0, r.stderr


def test_stop_gate_blocks_on_failing_test(py_project: Path) -> None:
    (py_project / "tests/test_broken.py").write_text("def test_broken() -> None:\n    assert 1 == 2\n")
    r = hook("stop", py_project, {})
    assert r.returncode == 2
    assert "pytest" in r.stderr


def test_stop_gate_blocks_on_type_error(py_project: Path) -> None:
    (py_project / "src/sample/typed.py").write_text("def f(x: int) -> str:\n    return x\n")
    r = hook("stop", py_project, {})
    assert r.returncode == 2
    assert "mypy" in r.stderr


def test_stop_gate_detects_seeded_dedup_bug(py_project: Path) -> None:
    """Reintroduce the DedupRace check-then-act bug; the TLC-derived regression test must catch it."""
    f = py_project / "src/sample/dedup.py"
    claim = "            self._claimed.add(request_id)\n"
    original = f.read_text()
    assert original.count(claim) == 1
    buggy = original.replace(claim, "").replace(
        "            effect()\n", "            effect()\n            self._claimed.add(request_id)\n"
    )
    f.write_text(buggy)
    r = hook("stop", py_project, {})
    assert r.returncode == 2
    assert "test_v03_regression" in r.stderr


def test_stop_gate_detects_premature_ack_bug(py_project: Path) -> None:
    """Reintroduce the bug TLC found in the first 'fixed' design (AckedImpliesApplied)."""
    f = py_project / "src/sample/dedup.py"
    original = f.read_text()
    buggy = original.replace("return Outcome.IN_PROGRESS", "return Outcome.ALREADY_DONE")
    assert buggy != original
    f.write_text(buggy)
    r = hook("stop", py_project, {})
    assert r.returncode == 2
    assert "test_v04_regression" in r.stderr


def test_stop_gate_skips_when_tree_unchanged_since_green(py_project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert hook("stop", py_project, {}).returncode == 0
    state = factory.State.load(py_project)
    assert state.extra.get("last_green")
    # Make the gate command fail if it ran: an unchanged tree must not re-run it.
    (py_project / ".factory/config.json").write_text(json.dumps({"commands": {"gate": ["false"]}}))
    assert hook("stop", py_project, {}).returncode == 0
    (py_project / "src/sample/new.py").write_text("X = 1\n")  # tree changed -> gate runs -> fails
    assert hook("stop", py_project, {}).returncode == 2


@pytest.mark.parametrize("stage", ["spec", "architecture", "oo", "formal"])
def test_stop_gate_skipped_while_code_is_locked_in_design_stages(py_project: Path, stage: str) -> None:
    """Design stages: no production code can exist yet, so a failing gate must not loop the turn."""
    new_feature(py_project)
    run_cli(py_project, "stage", stage)
    (py_project / ".factory/config.json").write_text(json.dumps({"commands": {"gate": ["false"]}}))
    (py_project / "pyproject.toml").write_text("[project]\nname = 'x'\n")  # e.g. import-linter contracts in oo
    codes = [hook("stop", py_project, {}).returncode for _ in range(factory.MAX_STOP_BLOCKS + 1)]
    assert codes == [0] * (factory.MAX_STOP_BLOCKS + 1)


def test_stop_gate_runs_in_design_stage_once_code_is_unlocked(py_project: Path) -> None:
    """Claiming a design stage must not dodge the gate when production code can already be edited."""
    approve_all(py_project)
    assert not factory.code_lock_problems(py_project, factory.State.load(py_project).spec_dir)  # type: ignore[arg-type]
    run_cli(py_project, "stage", "oo")
    (py_project / ".factory/config.json").write_text(json.dumps({"commands": {"gate": ["false"]}}))
    assert hook("stop", py_project, {}).returncode == 2


def test_stop_gate_runs_in_tdd_stage(py_project: Path) -> None:
    new_feature(py_project)
    run_cli(py_project, "stage", "tdd")
    (py_project / ".factory/config.json").write_text(json.dumps({"commands": {"gate": ["false"]}}))
    assert hook("stop", py_project, {}).returncode == 2


def test_stop_gate_gives_up_after_max_blocks(py_project: Path) -> None:
    (py_project / ".factory/config.json").write_text(json.dumps({"commands": {"gate": ["false"]}}))
    codes = [hook("stop", py_project, {}).returncode for _ in range(factory.MAX_STOP_BLOCKS + 1)]
    assert codes == [2] * factory.MAX_STOP_BLOCKS + [0]


def test_missing_tool_fails_closed(py_project: Path) -> None:
    checks = [factory.Check("ruff", None, "ruff not found")]
    ok, report = factory.run_checks(py_project, checks)
    assert not ok
    assert "ruff not found" in report


# ----------------------------------------------------------------------------- java stacks (stubbed build tool)


@pytest.mark.parametrize(
    ("kind", "wrapper", "expected_args"), [("maven", "mvnw", "-q -B verify"), ("gradle", "gradlew", "-q check")]
)
def test_java_gate_invokes_wrapper(tmp_path: Path, kind: str, wrapper: str, expected_args: str) -> None:
    root = tmp_path / "j"
    shutil.copytree(FIXTURES / f"java-{kind}-sample", root)
    log = root / "calls.log"
    stub = root / wrapper
    stub.write_text(f'#!/usr/bin/env bash\necho "$@" >> {log}\nexit "${{STUB_EXIT:-0}}"\n')
    stub.chmod(0o755)
    run_cli(root, "init")
    assert hook("stop", root, {}).returncode == 0
    assert expected_args in log.read_text()

    env_fail = env() | {"STUB_EXIT": "1"}
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "hook-stop"],
        input=json.dumps({"cwd": str(root)}),
        env=env_fail,
        capture_output=True,
        text=True,
    )
    assert r.returncode == 2


def test_java_post_edit_runs_spotless_on_file(tmp_path: Path) -> None:
    root = tmp_path / "j"
    shutil.copytree(FIXTURES / "java-maven-sample", root)
    log = root / "calls.log"
    (root / "mvnw").write_text(f'#!/usr/bin/env bash\necho "$@" >> {log}\n')
    (root / "mvnw").chmod(0o755)
    run_cli(root, "init")
    rel = "src/main/java/com/example/dedup/DedupProcessor.java"
    assert hook("post", root, edit(root, rel)).returncode == 0
    assert "spotless:apply" in log.read_text()
    assert "DedupProcessor" in log.read_text()


@pytest.mark.skipif(shutil.which("javac") is None, reason="javac not installed")
def test_java_fixture_main_sources_compile(tmp_path: Path) -> None:
    for kind in ("maven", "gradle"):
        src = FIXTURES / f"java-{kind}-sample/src/main/java/com/example/dedup/DedupProcessor.java"
        r = subprocess.run(
            ["javac", "-Xlint:all", "-Werror", "-d", str(tmp_path / kind), str(src)], capture_output=True, text=True
        )
        assert r.returncode == 0, r.stderr


# ----------------------------------------------------------------------------- evidence / tdd / formal


def test_evidence_check(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    ver = spec_dir / "verification.md"
    ver.write_text(
        ver.read_text().replace(
            "| V-01 | AC-1 | functional |",
            "| V-02 | AC-1 | property | p | hypothesis | yes | t |\n| V-01 | AC-1 | functional |",
        )
    )
    ok, msg = factory.evidence_check(spec_dir)
    assert not ok
    assert "V-01" in msg
    ev = spec_dir / "evidence.md"
    ev.write_text(ev.read_text().replace("| V-01 |        |", "| V-01 | PASS |") + "\n| V-02 | FAIL | x | y |\n")
    ok, msg = factory.evidence_check(spec_dir)
    assert not ok
    assert "V-02" in msg
    assert "V-01" not in msg
    ev.write_text(ev.read_text().replace("| V-02 | FAIL |", "| V-02 | ACCEPTED-RISK |"))
    ok, msg = factory.evidence_check(spec_dir)
    assert not ok  # design-conformance rows of the applicable docs (architecture, oo) still missing
    assert "DC-ARCH-01" in msg
    assert "DC-OO-01" in msg
    ev.write_text(ev.read_text() + "| DC-ARCH-01 | PASS | t | yes |\n| DC-OO-01 | PASS | t | yes |\n")
    assert factory.evidence_check(spec_dir)[0]


def test_na_design_docs_contribute_no_dc_rows(py_project: Path) -> None:
    spec_dir = approve_all(py_project)  # api and data are applies: no, but keep their template DC rows
    ids = factory.design_conformance_ids(spec_dir)
    assert ids == ["DC-ARCH-01", "DC-OO-01"]


def test_gate_runs_import_linter_when_configured(py_project: Path) -> None:
    assert "lint-imports" not in [c.name for c in factory.gate_checks(py_project)]
    pyproject = py_project / "pyproject.toml"
    pyproject.write_text(pyproject.read_text() + '\n[tool.importlinter]\nroot_package = "sample"\n')
    checks = {c.name: c for c in factory.gate_checks(py_project)}
    assert "lint-imports" in checks
    if checks["lint-imports"].argv is None:  # fails closed when the tool is missing
        ok, report = factory.run_checks(py_project, [checks["lint-imports"]])
        assert not ok
        assert "lint-imports not found" in report


def test_stop_gate_enforces_evidence_in_evidence_stage(py_project: Path) -> None:
    approve_all(py_project)
    run_cli(py_project, "stage", "evidence")
    r = hook("stop", py_project, {})
    assert r.returncode == 2
    assert "evidence incomplete" in r.stderr


def test_record_red_logs_expected_failure(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    assert run_cli(py_project, "record-red", "V-01", "exit 1").returncode == 0
    assert run_cli(py_project, "record-red", "V-02", "exit 0").returncode == 1
    log = (spec_dir / "tdd-log.md").read_text()
    assert "V-01 red run" in log
    assert "RED (as expected)" in log
    assert "V-02 red run" in log
    assert "unexpected" in log


@pytest.mark.parametrize(
    ("output", "ok", "fragment"),
    [
        ("...\nModel checking completed. No error has been found.\n", True, "no error"),
        ("Error: Invariant AppliedAtMostOnce is violated.\n", False, "AppliedAtMostOnce"),
        ("Error: Temporal properties were violated.\n", False, "Temporal"),
        ("Error: Deadlock reached.\n", False, "Deadlock"),
        ("killed\n", False, "did not report"),
    ],
)
def test_parse_tlc(output: str, ok: bool, fragment: str) -> None:
    got_ok, summary = factory.parse_tlc(output)
    assert got_ok is ok
    assert fragment in summary


needs_tlc = pytest.mark.skipif(
    factory.tla_jar() is None or shutil.which("java") is None, reason="tla2tools.jar / java not available"
)


@needs_tlc
def test_tlc_proves_fixed_dedup(tmp_path: Path) -> None:
    d = tmp_path / "f"
    shutil.copytree(FIXTURES / "formal-sample", d)
    r = run_cli(d, "model-check", str(d / "Dedup.tla"))
    assert r.returncode == 0, r.stdout + r.stderr
    assert (d / "Dedup.model-check.log").read_text().rstrip().endswith("RESULT: PASS")


@needs_tlc
@pytest.mark.parametrize(("cfg", "violated"), [("DedupRace", "AppliedAtMostOnce"), ("DedupProbe", "ProbeNeverAcked")])
def test_tlc_finds_seeded_bug_and_probe(tmp_path: Path, cfg: str, violated: str) -> None:
    d = tmp_path / "f"
    shutil.copytree(FIXTURES / "formal-sample", d)
    args = ["model-check", str(d / "Dedup.tla"), "--config", str(d / f"{cfg}.cfg")]
    r = run_cli(d, *args)
    assert r.returncode == 1
    assert violated in r.stdout
    r = run_cli(d, *args, "--expect-violation", violated)
    assert r.returncode == 0, r.stdout
    assert (d / f"Dedup.{cfg}.model-check.log").read_text().rstrip().endswith("RESULT: PASS")


@needs_tlc
def test_expect_violation_fails_when_spec_holds(tmp_path: Path) -> None:
    d = tmp_path / "f"
    shutil.copytree(FIXTURES / "formal-sample", d)
    r = run_cli(d, "model-check", str(d / "Dedup.tla"), "--expect-violation", "AppliedAtMostOnce")
    assert r.returncode == 1
    assert "NOT found" in r.stdout


def test_formal_logs_per_config_all_count(tmp_path: Path) -> None:
    formal = tmp_path / "formal"
    formal.mkdir()
    tla = formal / "Dedup.tla"
    tla.write_text("x")
    (formal / "Dedup.model-check.log").write_text(f"sha256: {factory.sha256(tla)}\nRESULT: PASS\n")
    (formal / "Dedup.DedupProbe.model-check.log").write_text(f"sha256: {factory.sha256(tla)}\nRESULT: PASS\n")
    assert factory.formal_passed(tmp_path)[0]
    tla.write_text("y")  # probe log is stale too
    ok, msg = factory.formal_passed(tmp_path)
    assert not ok
    assert "changed since" in msg


# ----------------------------------------------------------------------------- skipped tests


def test_gate_rejects_skipped_python_test(py_project: Path) -> None:
    (py_project / "tests/test_skip.py").write_text(
        'import pytest\n\n\n@pytest.mark.skip(reason="later")\ndef test_later() -> None:\n    pass\n'
    )
    r = hook("stop", py_project, {})
    assert r.returncode == 2
    assert "skipped tests" in r.stderr
    assert "test_later" in r.stderr
    (py_project / ".factory/config.json").write_text(json.dumps({"allow_skipped": ["test_later"]}))
    assert hook("stop", py_project, {}).returncode == 0


def test_gate_rejects_skips_in_fresh_surefire_report(tmp_path: Path) -> None:
    root = tmp_path / "j"
    shutil.copytree(FIXTURES / "java-maven-sample", root)
    reports = root / "target/surefire-reports"
    xml = (
        '<testsuite name="T" tests="1" skipped="1"><testcase classname="com.x.T" name="prop">'
        '<skipped message="A @Property method must not have JUnit annotations"/></testcase></testsuite>'
    )
    (root / "mvnw").write_text(f"#!/usr/bin/env bash\nmkdir -p {reports}\necho '{xml}' > {reports}/TEST-T.xml\n")
    (root / "mvnw").chmod(0o755)
    run_cli(root, "init")
    r = hook("stop", root, {})
    assert r.returncode == 2
    assert "com.x.T::prop" in r.stderr


def test_stale_reports_are_ignored(tmp_path: Path) -> None:
    reports = tmp_path / "target/surefire-reports"
    reports.mkdir(parents=True)
    report = reports / "TEST-old.xml"
    report.write_text('<testsuite><testcase classname="A" name="b"><skipped/></testcase></testsuite>')
    os.utime(report, (1, 1))
    assert factory.skipped_tests(tmp_path, since=100) == []
    assert factory.skipped_tests(tmp_path, since=0) == ["A::b"]


# ----------------------------------------------------------------------------- stack plan / sapling slices


def test_stack_plan_must_assign_every_automated_row(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    assert factory.automated_row_ids(spec_dir) == ["V-01", "DC-ARCH-01", "DC-OO-01"]
    assert factory.stack_problems(py_project, spec_dir) == []
    fill_stack(py_project, [("skeleton", ["V-01"], 100), ("rules", ["DC-OO-01", "V-01", "V-99"], 100)])
    problems = "\n".join(factory.stack_problems(py_project, spec_dir))
    assert "row DC-ARCH-01 is not assigned" in problems
    assert "row V-01 is assigned to several slices (S-1, S-2)" in problems
    assert "S-2 claims unknown row V-99" in problems
    r = hook("pre", py_project, edit(py_project, "src/sample/dedup.py"))
    assert r.returncode == 2
    assert "stack.md: row DC-ARCH-01 is not assigned" in r.stderr


def test_stack_plan_excludes_manual_rows_and_checks_order_and_size(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    ver = spec_dir / "verification.md"
    ver.write_text(
        ver.read_text().replace(
            "| V-01 | AC-1 | functional |", "| V-02 | AC-1 | manual | x | y | no | z |\n| V-01 | AC-1 | functional |"
        )
    )
    assert "V-02" not in factory.automated_row_ids(spec_dir)
    stack = fill_stack(py_project, [("a", ["V-01", "DC-ARCH-01"], 900), ("b", ["DC-OO-01"], 100)])
    stack.write_text(stack.read_text().replace("| - | 900 |", "| S-2 | 900 |"))
    problems = "\n".join(factory.stack_problems(py_project, spec_dir))
    assert "S-1 depends on S-2, which is not an earlier slice" in problems
    assert "S-1 is estimated at 900 lines (max 800" in problems
    assert "average slice estimate is 500 lines (target 400)" in problems
    assert "V-02" not in problems


def test_diff_size_counts_changed_lines_and_skips_excluded_paths() -> None:
    diff = (
        "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1,2 +1,2 @@\n-x = 1\n+x = 2\n y = 3\n"
        "diff --git a/docs/specs/0001-x/spec.md b/docs/specs/0001-x/spec.md\n+++ b/docs/specs/0001-x/spec.md\n+doc\n"
        "diff --git a/uv.lock b/uv.lock\n+lock\n+lock\n"
        "diff --git a/target/gen.py b/target/gen.py\n+gen\n"
        "diff --git a/tests/test_a.py b/tests/test_a.py\nnew file mode 100644\n"
        "--- /dev/null\n+++ b/tests/test_a.py\n+a\n+b\n"
    )
    total, per_file = factory.diff_size(diff, list(factory.DEFAULT_SIZE_EXCLUDES))
    assert per_file == {"src/a.py": 2, "tests/test_a.py": 2}
    assert total == 4


@pytest.mark.parametrize(
    "command",
    [
        "sl pr submit --stack",
        "sl pr s",
        "sl push --to remote/x",
        "git push origin main",
        ".factory/factory submit",
        "sl ghstack",
    ],
)
def test_claude_cannot_submit_the_stack(py_project: Path, command: str) -> None:
    r = hook("pre", py_project, {"tool_name": "Bash", "tool_input": {"command": command}})
    assert r.returncode == 2
    assert "human's call" in r.stderr


@pytest.mark.parametrize(
    "command",
    [
        "sl commit -m x",
        "sl amend",
        "sl absorb -a",
        "sl restack",
        "sl goto top",
        ".factory/factory commit S-1",
        ".factory/factory stack-check",
    ],
)
def test_stack_editing_commands_allowed(py_project: Path, command: str) -> None:
    assert hook("pre", py_project, {"tool_name": "Bash", "tool_input": {"command": command}}).returncode == 0


def test_pick_sapling_asset() -> None:
    release = {"assets": [{"name": f"sapling-1-linux-{a}.tar.xz"} for a in ("x64", "arm64")] + [{"name": "w.zip"}]}
    assert factory.pick_sapling_asset(release, "Linux", "x86_64") == {"name": "sapling-1-linux-x64.tar.xz"}
    assert factory.pick_sapling_asset(release, "Linux", "aarch64") == {"name": "sapling-1-linux-arm64.tar.xz"}
    assert factory.pick_sapling_asset(release, "Darwin", "arm64") is None
    assert factory.pick_sapling_asset(release, "Linux", "riscv64") is None


def test_init_ignores_local_factory_state(py_project: Path) -> None:
    ignored = (py_project / ".factory/.gitignore").read_text()
    for entry in ("state.json", "reports/", "stack-check.json"):
        assert entry in ignored


needs_sl = pytest.mark.skipif(factory.sl_bin() is None, reason="Sapling (sl) not installed")


def sl(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([factory.sl_bin() or "sl", *args], cwd=root, capture_output=True, text=True, env=env())


def add_module(root: Path, name: str, lines: int = 3, broken: bool = False) -> None:
    body = "".join(f"V{i} = {i}\n" for i in range(lines))
    (root / f"src/sample/{name}.py").write_text(f'"""{name}."""\n\n{body}')
    expected = -1 if broken else 0
    (root / f"tests/test_{name}.py").write_text(
        f"from sample import {name}\n\n\ndef test_{name}() -> None:\n    assert {name}.V0 == {expected}\n"
    )


def stack_project(py_project: Path) -> Path:
    spec_dir = approve_all(py_project)
    fill_stack(py_project, [("skeleton", ["V-01", "DC-ARCH-01"], 100), ("rules", ["DC-OO-01"], 100)])
    run_cli(py_project, "stage", "tdd")
    return spec_dir


@needs_sl
def test_commit_slices_and_stack_check(py_project: Path) -> None:
    stack_project(py_project)
    add_module(py_project, "alpha")
    r = run_cli(py_project, "commit", "S-1")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "committed S-1" in r.stdout
    add_module(py_project, "beta")
    assert run_cli(py_project, "commit", "S-2").returncode == 0
    log = sl(py_project, "log", "-r", "draft() & ::.", "-T", "{desc|firstline}\n").stdout
    assert "[S-1] skeleton" in log
    assert "[S-2] rules" in log
    top = sl(py_project, "log", "-r", ".", "-T", "{node}").stdout
    r = run_cli(py_project, "stack-check")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "stack-check: PASS" in r.stdout
    assert sl(py_project, "log", "-r", ".", "-T", "{node}").stdout == top  # back at the top
    committed = sl(py_project, "log", "-r", "draft()", "-T", "{files}\n").stdout
    assert ".pyc" not in committed  # generated files from earlier gate runs never land in a slice
    assert run_cli(py_project, "commit", "S-9").returncode != 0  # unknown slice


@needs_sl
def test_stack_check_tests_every_commit_on_its_own(py_project: Path) -> None:
    stack_project(py_project)
    add_module(py_project, "alpha", broken=True)
    assert run_cli(py_project, "commit", "S-1").returncode != 0  # factory commit refuses a red slice
    sl(py_project, "add", "src/sample/alpha.py", "tests/test_alpha.py")
    assert sl(py_project, "commit", "-m", "[S-1] skeleton").returncode == 0  # raw commit bypasses it
    (py_project / "tests/test_alpha.py").write_text(
        (py_project / "tests/test_alpha.py").read_text().replace("== -1", "== 0")
    )
    add_module(py_project, "beta")
    assert run_cli(py_project, "commit", "S-2").returncode == 0  # top of the stack is green
    r = run_cli(py_project, "stack-check")
    assert r.returncode == 1
    assert "[S-1] skeleton: gate fails" in r.stdout
    assert "[S-2] rules: gate fails" not in r.stdout


@needs_sl
def test_oversized_slice_is_refused(py_project: Path) -> None:
    stack_project(py_project)
    add_module(py_project, "huge", lines=900)
    r = run_cli(py_project, "commit", "S-1")
    assert r.returncode != 0
    assert "exceeds the 800-line limit" in r.stderr
    sl(py_project, "add", "src/sample/huge.py", "tests/test_huge.py")
    sl(py_project, "commit", "-m", "[S-1] skeleton")
    r = run_cli(py_project, "stack-check")
    assert r.returncode == 1
    assert "lines > 800" in r.stdout
    assert "average commit size" in r.stdout


@needs_sl
def test_stop_hook_asks_to_commit_a_big_slice(py_project: Path) -> None:
    stack_project(py_project)
    add_module(py_project, "huge", lines=900)
    r = hook("stop", py_project, {})
    assert r.returncode == 2
    assert "uncommitted changed lines" in r.stderr


# ----------------------------------------------------------------------------- C++ (CMake + CTest)

CPP_FIXTURE = FIXTURES / "cpp-cmake-sample"
CLANG_CHECKS = ("clang-format", "clang-tidy")


def test_detect_cmake_stack() -> None:
    assert factory.detect_stacks(CPP_FIXTURE) == ["cmake"]


@pytest.mark.parametrize(
    ("rel", "prod"),
    [
        ("src/dedup.cpp", True),
        ("include/dedup/dedup.hpp", True),
        ("apps/main.cc", True),
        ("lib/x.c", True),
        ("tests/dedup_test.cpp", False),
        ("src/parser_test.cc", False),
        ("src/ParserTest.cpp", False),
        ("src/net/test_socket.cpp", False),
        ("third_party/lib/x.cc", False),
        ("build/factory/gen.cpp", False),
        ("cmake-build-debug/gen.cpp", False),
    ],
)
def test_cpp_production_code_classification(tmp_path: Path, rel: str, prod: bool) -> None:
    assert factory.is_production_code(tmp_path, tmp_path / rel) is prod


def cpp_project(tmp_path: Path) -> Path:
    root = tmp_path / "cpp"
    shutil.copytree(CPP_FIXTURE, root, ignore=shutil.ignore_patterns("build"))
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], cwd=root, check=True)
    assert run_cli(root, "init").returncode == 0
    return root


def test_cmake_gate_uses_factory_preset_and_reports_junit(tmp_path: Path) -> None:
    root = cpp_project(tmp_path)
    checks = {c.name: c for c in factory.gate_checks(root)}
    assert list(checks) == ["clang-format", "cmake configure", "cmake build", "clang-tidy", "ctest"]
    configure = checks["cmake configure"].argv
    assert configure is not None
    assert configure[1:] == ["--preset", "factory"]
    assert factory.cmake_build_dir(root) == root / "build" / "factory"
    ctest = checks["ctest"].argv
    assert ctest is not None
    assert str(root / ".factory/reports/ctest.xml") in ctest
    tidy = checks["clang-tidy"]
    assert tidy.argv is None or tidy.argv[-1:] == ["src/dedup.cpp"]  # production translation units only


def test_cmake_gate_without_preset_configures_sanitizers(tmp_path: Path) -> None:
    root = cpp_project(tmp_path)
    (root / "CMakePresets.json").unlink()
    configure = {c.name: c for c in factory.gate_checks(root)}["cmake configure"].argv
    assert configure is not None
    assert "-DCMAKE_COMPILE_WARNING_AS_ERROR=ON" in configure
    assert any("-fsanitize=address,undefined" in a for a in configure)


def test_cmake_gate_fails_closed_without_clang_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = cpp_project(tmp_path)
    monkeypatch.setattr(factory, "_cpp_tool", lambda _root, _tool: None)
    checks = [c for c in factory.gate_checks(root) if c.name in CLANG_CHECKS]
    ok, report = factory.run_checks(root, checks)
    assert not ok
    assert "clang-format not found (.factory/factory install-cpp-tools)" in report


def test_post_edit_runs_clang_format_on_cpp_file(tmp_path: Path) -> None:
    root = cpp_project(tmp_path)
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    log = tmp_path / "calls.log"
    stub = stub_dir / "clang-format"
    stub.write_text(f'#!/usr/bin/env bash\necho "$@" >> {log}\n')
    stub.chmod(0o755)
    payload = {"cwd": str(root), **edit(root, "src/dedup.cpp")}
    e = env() | {"PATH": f"{stub_dir}:{env()['PATH']}"}
    r = subprocess.run(
        [sys.executable, str(SCRIPT), "hook-post"], input=json.dumps(payload), env=e, capture_output=True, text=True
    )
    assert r.returncode == 0, r.stderr
    assert f"-i {root / 'src/dedup.cpp'}" in log.read_text()


def test_check_layers_flags_forbidden_include(tmp_path: Path) -> None:
    root = cpp_project(tmp_path)
    tool = [sys.executable, str(root / "tools/check_layers.py"), str(root / "layers.json")]
    assert subprocess.run(tool, capture_output=True, text=True).returncode == 0
    (root / "tests/helpers.hpp").write_text("#pragma once\n")
    (root / "src/bad.cpp").write_text('#include "dedup/dedup.hpp"\n#include "../tests/helpers.hpp"\n')
    r = subprocess.run(tool, capture_output=True, text=True)
    assert r.returncode == 1
    assert 'src/bad.cpp: layer "dedup" may not include "../tests/helpers.hpp" (layer "tests")' in r.stdout


needs_cmake = pytest.mark.skipif(
    not (shutil.which("cmake") and shutil.which("ninja") and shutil.which("c++")), reason="cmake/ninja/c++ missing"
)
needs_clang_tools = pytest.mark.skipif(
    not (shutil.which("clang-format") and shutil.which("clang-tidy")),
    reason="clang-format/clang-tidy missing (.factory/factory install-cpp-tools)",
)


@pytest.fixture(scope="module")
def built_cpp(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One real ASan/UBSan build of the C++ fixture, shared by the toolchain tests (each restores what it edits)."""
    root = cpp_project(tmp_path_factory.mktemp("cppbuild"))
    ok, report = factory.run_checks(root, build_checks(root))
    assert ok, report
    return root


def build_checks(root: Path) -> list[factory.Check]:
    return [c for c in factory.gate_checks(root) if c.name not in CLANG_CHECKS]


def with_edit(path: Path, old: str, new: str) -> str:
    original = path.read_text()
    assert old in original
    path.write_text(original.replace(old, new))
    return original


@needs_cmake
def test_cpp_build_and_tests_green(built_cpp: Path) -> None:
    ok, report = factory.run_checks(built_cpp, build_checks(built_cpp))
    assert ok, report
    assert factory.skipped_tests(built_cpp, since=0) == []


@needs_cmake
def test_cpp_gate_detects_seeded_dedup_bug(built_cpp: Path) -> None:
    src = built_cpp / "src/dedup.cpp"
    original = with_edit(
        src, "    if (!claimed_.insert(request_id).second) {", "    if (false && !claimed_.insert(request_id).second) {"
    )
    try:
        ok, report = factory.run_checks(built_cpp, build_checks(built_cpp))
    finally:
        src.write_text(original)
    assert not ok
    assert "V03_DuplicateDuringApplyWindowIsNotReapplied" in report


@needs_cmake
def test_cpp_gate_rejects_skipped_gtest(built_cpp: Path) -> None:
    test = built_cpp / "tests/dedup_test.cpp"
    original = with_edit(
        test,
        "}  // namespace\n}  // namespace dedup",
        'TEST(Dedup, NotYet) { GTEST_SKIP() << "todo"; }\n\n}  // namespace\n}  // namespace dedup',
    )
    since = time.time() - 1
    try:
        ok, report = factory.run_checks(built_cpp, build_checks(built_cpp))
        skipped = factory.skipped_tests(built_cpp, since=since)
    finally:
        test.write_text(original)
    assert ok, report  # ctest itself passes a skip...
    assert any("Dedup.NotYet" in s for s in skipped)  # ...which the factory gate rejects


@needs_cmake
def test_cpp_gate_enforces_layers(built_cpp: Path) -> None:
    helper = built_cpp / "tests/helpers.hpp"
    helper.write_text("#pragma once\n")
    src = built_cpp / "src/dedup.cpp"
    original = with_edit(
        src, '#include "dedup/dedup.hpp"\n', '#include "dedup/dedup.hpp"\n#include "../tests/helpers.hpp"\n'
    )
    try:
        ok, report = factory.run_checks(built_cpp, build_checks(built_cpp))
    finally:
        src.write_text(original)
        helper.unlink()
    assert not ok
    assert "layers" in report


@needs_cmake
@needs_clang_tools
def test_cpp_full_gate_green_with_clang_tools(built_cpp: Path) -> None:
    ok, report = factory.run_gate(built_cpp)
    assert ok, report
    assert "✓ clang-format" in report
    assert "✓ clang-tidy" in report


# ----------------------------------------------------------------------------- optional ideation

IDEATION_HEADER = (
    "| ID   | Assumption | Kind | Risk | Challenge | Evidence / test | Status |\n|---|---|---|---|---|---|---|\n"
)


def fill_ideation(spec_dir: Path, decision: str = "proceed", rows: list[str] | None = None) -> Path:
    doc = spec_dir / "ideation.md"
    set_frontmatter(doc, decision=decision)
    if rows is None:
        rows = [
            "| A-01 | ops want dedup | value | high | maybe retries are rare | 3 incidents last quarter | validated |",
            "| A-02 | memory set is enough | feasibility | low | restarts lose state | n/a | accepted |",
        ]
    text = doc.read_text()
    start = text.index("| ID   | Assumption")
    end = text.index("\n\n", start)
    doc.write_text(text[:start] + IDEATION_HEADER + "\n".join(rows) + text[end:])
    return doc


def new_ideation_feature(root: Path) -> Path:
    r = run_cli(root, "new", "dedup", "--ideate")
    assert r.returncode == 0, r.stderr
    spec_dir = root / factory.State.load(root).active  # type: ignore[operator]
    fill_design(spec_dir)
    return spec_dir


def test_ideation_is_optional_and_skipped_by_default(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    assert not (spec_dir / "ideation.md").exists()
    assert hook("pre", py_project, edit(py_project, "src/sample/dedup.py")).returncode == 0
    assert "ideation.md                    skipped (optional" in run_cli(py_project, "status").stdout


def test_new_with_ideate_starts_at_ideation_and_gates_the_spec(py_project: Path) -> None:
    spec_dir = new_ideation_feature(py_project)
    assert (spec_dir / "ideation.md").exists()
    assert factory.State.load(py_project).extra["stage"] == "ideate"
    r = run_cli(py_project, "approve", "spec")
    assert r.returncode != 0
    assert "ideation.md has not been approved" in r.stderr
    fill_ideation(spec_dir)
    approve(py_project, "ideation", *CHAIN)
    assert hook("pre", py_project, edit(py_project, "src/sample/dedup.py")).returncode == 0


@pytest.mark.parametrize(
    ("decision", "rows", "problem"),
    [
        ("undecided", None, "`decision:` must be `proceed` or `drop`"),
        ("proceed", [], "has no A-NN assumption rows"),
        ("proceed", ["| A-01 | users want it | value | high |  | survey | validated |"], "A-01 has no challenge"),
        ("proceed", ["| A-01 | users want it | value | high | maybe not | ? | maybe |"], "A-01 status must be one of"),
        (
            "proceed",
            ["| A-01 | users want it | value | high | maybe not | ask 5 users | open |"],
            "high-risk assumption",
        ),
    ],
)
def test_ideation_needs_challenged_and_resolved_assumptions(
    py_project: Path, decision: str, rows: list[str] | None, problem: str
) -> None:
    spec_dir = new_ideation_feature(py_project)
    fill_ideation(spec_dir, decision, rows)
    r = run_cli(py_project, "approve", "ideation")
    assert r.returncode != 0
    assert problem in r.stderr


def test_ideation_low_risk_open_and_accepted_high_risk_are_fine(py_project: Path) -> None:
    spec_dir = new_ideation_feature(py_project)
    fill_ideation(
        spec_dir,
        rows=[
            "| A-01 | users want it | value | high | maybe not | human takes the risk | accepted |",
            "| A-02 | p99 is fine | feasibility | low | big ids | benchmark later | open |",
        ],
    )
    approve(py_project, "ideation")


def test_drop_decision_blocks_the_spec(py_project: Path) -> None:
    spec_dir = new_ideation_feature(py_project)
    fill_ideation(spec_dir, "drop", ["| A-01 | users want it | value | high | they use the CLI | logs | invalidated |"])
    approve(py_project, "ideation")
    r = run_cli(py_project, "approve", "spec")
    assert r.returncode != 0
    assert "decided `drop`" in r.stderr


def test_ideation_added_after_spec_requires_reconfirming_it(py_project: Path) -> None:
    spec_dir = approve_all(py_project)
    r = run_cli(py_project, "ideate")
    assert r.returncode == 0, r.stderr
    assert "re-confirms the spec" in r.stdout
    target = edit(py_project, "src/sample/dedup.py")
    assert "ideation.md has not been approved" in hook("pre", py_project, target).stderr
    fill_ideation(spec_dir)
    approve(py_project, "ideation")
    r = run_cli(py_project, "approve", "spec")
    assert r.returncode != 0
    assert "approved before these earlier documents changed" in r.stderr
    assert "ideation.md" in r.stderr
    approve(py_project, *(f"{d} --yes" for d in CHAIN))
    assert hook("pre", py_project, target).returncode == 0


def test_approvals_recorded_before_ideation_existed_stay_valid(py_project: Path) -> None:
    approve_all(py_project)
    path = factory.approvals_path(py_project)
    approvals = json.loads(path.read_text())
    for rec in approvals.values():
        rec["upstream"].pop("ideation.md", None)
    path.write_text(json.dumps(approvals))
    assert hook("pre", py_project, edit(py_project, "src/sample/dedup.py")).returncode == 0


def test_revise_ideation_loops_back_to_ideate(py_project: Path) -> None:
    spec_dir = new_ideation_feature(py_project)
    fill_ideation(spec_dir)
    approve(py_project, "ideation", *CHAIN)
    r = run_cli(py_project, "revise", "ideation", "--from", "api", "nobody needs the bulk endpoint")
    assert r.returncode == 0, r.stderr
    assert factory.State.load(py_project).extra["stage"] == "ideate"
    assert hook("pre", py_project, edit(py_project, "src/sample/dedup.py")).returncode == 2
