#!/usr/bin/env python3
"""Software Factory: gates and helpers for the Claude Code workflow kit.

The hooks and the user CLI both use this one module. It is stdlib-only so it runs anywhere python3 exists.

Workflow per feature (docs/specs/NNNN-slug/):
  spec.md -> verification.md (spec-only V-rows)
          -> design/architecture.md -> design/api.md -> design/data.md -> design/oo.md (each with DC-rows)
          -> [formal/] -> stack.md (slices) -> TDD (one Sapling commit per slice) -> evidence.md

Stacks: python (pyproject.toml), maven/gradle (pom.xml, build.gradle[.kts]) and cmake (CMakeLists.txt).

Approvals are recorded by the *human* (`.factory/factory approve <doc>`), in chain order, as a
sha256 of the document plus its declared `artifacts:`. Editing an approved document or artifact
invalidates its approval; changing an approved document needs an open revision (`revise`), and
later documents must then be re-confirmed (`approve <doc> --yes`).
Claude is blocked by hooks from writing approvals, and from submitting or pushing the stack.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = PLUGIN_ROOT / "templates"
FACTORY_DIR = ".factory"
SPECS_DIR = Path("docs") / "specs"
MAX_STOP_BLOCKS = 3

# Exit codes understood by Claude Code hooks: 0 = ok, 2 = block (stderr shown to Claude).
OK, BLOCK = 0, 2


# --------------------------------------------------------------------------- project / state


def find_root(start: Path) -> Path | None:
    """Nearest ancestor (inclusive) that contains a .factory directory."""
    start = start.resolve()
    for p in [start, *start.parents]:
        if (p / FACTORY_DIR).is_dir():
            return p
    return None


@dataclass
class State:
    root: Path
    active: str | None = None
    mode: str = "normal"  # normal | spike
    stop_blocks: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def path(self) -> Path:
        return self.root / FACTORY_DIR / "state.json"

    @classmethod
    def load(cls, root: Path) -> State:
        p = root / FACTORY_DIR / "state.json"
        data = json.loads(p.read_text()) if p.exists() else {}
        return cls(
            root=root,
            active=data.pop("active", None),
            mode=data.pop("mode", "normal"),
            stop_blocks=data.pop("stop_blocks", 0),
            extra=data,
        )

    def save(self) -> None:
        data = {"active": self.active, "mode": self.mode, "stop_blocks": self.stop_blocks, **self.extra}
        self.path.write_text(json.dumps(data, indent=2) + "\n")

    @property
    def spec_dir(self) -> Path | None:
        return self.root / self.active if self.active else None


def load_config(root: Path) -> dict[str, Any]:
    p = root / FACTORY_DIR / "config.json"
    return json.loads(p.read_text()) if p.exists() else {}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def approvals_path(root: Path) -> Path:
    return root / FACTORY_DIR / "approvals.json"


def load_approvals(root: Path) -> dict[str, Any]:
    p = approvals_path(root)
    return json.loads(p.read_text()) if p.exists() else {}


# Approval chain, in order. Each document can only be approved once every earlier one is approved.
# ideation.md is optional: when the feature has none, it counts as skipped and the chain starts at spec.md.
IDEATION = "ideation.md"
DOC_CHAIN = (
    IDEATION,
    "spec.md",
    "verification.md",
    "design/architecture.md",
    "design/api.md",
    "design/data.md",
    "design/oo.md",
)
DOC_NAMES = {Path(d).stem: d for d in DOC_CHAIN}
STAGES = [
    "ideate",
    "spec",
    "verify-design",
    "architecture",
    "api",
    "data",
    "oo",
    "formal",
    "stack",
    "tdd",
    "evidence",
    "done",
]
DESIGN_DOCS = tuple(d for d in DOC_CHAIN if d.startswith("design/"))
PRE_CODE_STAGES = frozenset(STAGES[: STAGES.index("tdd")])  # ideate .. stack: no production code yet
A_ROW = re.compile(r"^A-\d{2,}$")
ASSUMPTION_STATUS = ("validated", "invalidated", "accepted", "open")
IDEATION_DECISIONS = ("proceed", "drop")
ARTIFACT_REQUIRED = ("design/api.md", "design/data.md")


def chain_position(doc: Path) -> tuple[Path, int] | None:
    """(spec_dir, index in DOC_CHAIN) for a chain document, else None."""
    posix = doc.as_posix()
    for i, name in enumerate(DOC_CHAIN):
        if posix.endswith("/" + name):
            return Path(posix[: -len(name) - 1]), i
    return None


def artifact_paths(doc: Path) -> list[Path]:
    """Artifacts a design doc declares (`artifacts: a, b`), relative to the feature directory."""
    pos = chain_position(doc)
    raw = frontmatter(doc).get("artifacts", "")
    if not pos or not raw:
        return []
    return [pos[0] / a.strip() for a in raw.split(",") if a.strip()]


def approval_digest(doc: Path) -> str:
    """sha256 of the doc, or of the doc plus every artifact file it declares."""
    arts = artifact_paths(doc)
    if not arts:
        return sha256(doc)
    h = hashlib.sha256(b"doc\0" + sha256(doc).encode())
    for art in arts:
        if not art.exists():
            h.update(b"\0missing\0" + art.name.encode())
            continue
        files = sorted(f for f in art.rglob("*") if f.is_file()) if art.is_dir() else [art]
        for f in files:
            h.update(b"\0" + f.relative_to(art.parent).as_posix().encode() + b"\0" + sha256(f).encode())
    return h.hexdigest()


def upstream_digests(root: Path, doc: Path) -> dict[str, str]:
    """Current approval digest of every earlier chain document (empty for spec.md / non-chain docs)."""
    pos = chain_position(doc)
    if not pos:
        return {}
    spec_dir, idx = pos
    approvals = load_approvals(root)
    return {
        name: (approvals.get(str((spec_dir / name).relative_to(root))) or {}).get("sha256", "")
        for name in DOC_CHAIN[:idx]
    }


def changed_upstream(root: Path, doc: Path) -> list[str]:
    """Earlier chain documents re-approved since `doc` was approved (it must be re-confirmed)."""
    rec = load_approvals(root).get(str(doc.relative_to(root))) or {}
    recorded = rec.get("upstream")
    if not isinstance(recorded, dict):
        return []
    current = upstream_digests(root, doc)
    # approvals made before a chain document existed (e.g. an optional ideation.md) recorded no digest for it
    return [name for name, digest in current.items() if recorded.get(name, "") != digest]


def describe_upstream_change(root: Path, spec_dir: Path, names: list[str]) -> str:
    """'design/api.md (R-2: needs bulk get)' for each changed upstream doc, using the revisions it closed."""
    approvals = load_approvals(root)
    reasons = {r["id"]: r["reason"] for r in load_revisions(spec_dir)}
    out = []
    for name in names:
        revs = (approvals.get(str((spec_dir / name).relative_to(root))) or {}).get("revisions", [])
        why = "; ".join(f"{r}: {reasons.get(r, '?')}" for r in revs)
        out.append(f"{name} ({why})" if why else name)
    return ", ".join(out)


def is_approved(root: Path, doc: Path) -> tuple[bool, str]:
    if doc.name == IDEATION and not doc.exists():
        return True, "skipped (optional)"
    if not doc.exists():
        return False, f"{doc.relative_to(root)} does not exist"
    rel = str(doc.relative_to(root))
    rec = load_approvals(root).get(rel)
    if not rec:
        return False, f"{rel} has not been approved by a human"
    if rec["sha256"] != approval_digest(doc):
        what = "or one of its artifacts " if artifact_paths(doc) else ""
        return False, f"{rel} {what}changed after it was approved; it must be re-approved"
    changed = changed_upstream(root, doc)
    if changed:
        pos = chain_position(doc)
        spec_dir = pos[0] if pos else doc.parent
        return False, (
            f"{rel} was approved before {describe_upstream_change(root, spec_dir, changed)} changed; "
            "the human must re-confirm it"
        )
    return True, "approved"


# --------------------------------------------------------------------------- revisions (the approval loop)

R_ROW = re.compile(r"^R-\d+$")
REVISIONS = "revisions.md"
REVISION_KEYS = ("id", "opened", "doc", "from", "reason", "status", "closed")


def load_revisions(spec_dir: Path) -> list[dict[str, str]]:
    rows = table_rows(spec_dir / REVISIONS, R_ROW)
    return [dict(zip(REVISION_KEYS, [*row, *[""] * len(REVISION_KEYS)], strict=False)) for row in rows]


def open_revisions(spec_dir: Path, name: str | None = None) -> list[dict[str, str]]:
    return [r for r in load_revisions(spec_dir) if r["status"] == "open" and (name is None or r["doc"] == name)]


def close_revisions(spec_dir: Path, ids: list[str], digest: str) -> None:
    doc = spec_dir / REVISIONS
    lines = doc.read_text().splitlines()
    for i, line in enumerate(lines):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.lstrip().startswith("|") and cells and cells[0] in ids:
            cells[5:7] = ["closed", f"approval {digest[:12]}"]
            lines[i] = "| " + " | ".join(cells) + " |"
    doc.write_text("\n".join(lines) + "\n")


DC_ROW = re.compile(r"^DC-[A-Z]+-\d{2,}$")


def table_rows(doc: Path, id_pattern: re.Pattern[str]) -> list[list[str]]:
    """Markdown table rows (as stripped cells) whose first cell matches id_pattern."""
    if not doc.exists():
        return []
    rows = []
    for line in doc.read_text().splitlines():
        if line.lstrip().startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cells and id_pattern.fullmatch(cells[0]):
                rows.append(cells)
    return rows


def doc_problems(spec_dir: Path, name: str) -> list[str]:
    """Structural problems that make a chain document unapprovable (beyond its approval status)."""
    doc = spec_dir / name
    if name == IDEATION:
        return ideation_problems(doc) if doc.exists() else []
    if not doc.exists():
        return [f"{name} does not exist"]
    if name == "spec.md":
        decision = frontmatter(spec_dir / IDEATION).get("decision", "").lower()
        return ["ideation.md decided `drop`: this feature is not to be built"] if decision == "drop" else []
    if name not in DESIGN_DOCS:
        return []
    fm = frontmatter(doc)
    problems = []
    applies = fm.get("applies", "").lower()
    if name == "design/architecture.md" and fm.get("formal", "").lower() not in ("required", "not-needed"):
        problems.append(f"{name} frontmatter `formal:` must be `required` or `not-needed`")
    if applies == "no":
        if not fm.get("reason"):
            problems.append(f"{name} says `applies: no` but gives no `reason:`")
        return problems
    if applies != "yes":
        return [*problems, f"{name} frontmatter `applies:` must be `yes` or `no` (with a `reason:`)"]
    rows = table_rows(doc, DC_ROW)
    if not rows:
        problems.append(f"{name} has no DC-* design-conformance rows")
    if name in ARTIFACT_REQUIRED:
        arts = artifact_paths(doc)
        if not arts:
            problems.append(f"{name} applies but declares no `artifacts:` (e.g. design/api/openapi.yaml)")
        problems += [f"{name} artifact {a.relative_to(spec_dir)} does not exist" for a in arts if not a.exists()]
    if name == "design/oo.md" and not any(len(r) > 2 and r[2].lower() == "architecture" for r in rows):
        problems.append(f"{name} needs at least one DC-OO row with dimension `architecture` (ArchUnit / import-linter)")
    return problems


def ideation_problems(doc: Path) -> list[str]:
    """ideation.md is approvable once it has a decision and every assumption was challenged and resolved."""
    problems = []
    decision = frontmatter(doc).get("decision", "").lower()
    if decision not in IDEATION_DECISIONS:
        problems.append("ideation.md frontmatter `decision:` must be `proceed` or `drop`")
    rows = table_rows(doc, A_ROW)
    if not rows:
        problems.append("ideation.md has no A-NN assumption rows")
    for row in rows:
        aid, cells = row[0], [*row, "", "", "", "", "", "", ""]
        risk, challenge, status = cells[3].lower(), cells[4], cells[6].lower()
        if not challenge:
            problems.append(f"ideation.md {aid} has no challenge (how could this assumption be wrong?)")
        if status not in ASSUMPTION_STATUS:
            problems.append(f"ideation.md {aid} status must be one of {', '.join(ASSUMPTION_STATUS)}")
        elif status == "open" and risk == "high" and decision == "proceed":
            problems.append(
                f"ideation.md {aid} is a high-risk assumption still open: validate it, invalidate it, "
                "or have the human accept the risk (`accepted`)"
            )
    return problems


def frontmatter(doc: Path) -> dict[str, str]:
    """Parse a minimal `key: value` YAML-ish frontmatter block."""
    if not doc.exists():
        return {}
    text = doc.read_text()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.split("#", 1)[0].strip()
    return out


# --------------------------------------------------------------------------- stack detection


def detect_stacks(root: Path) -> list[str]:
    stacks = []
    if (root / "pyproject.toml").exists() or (root / "setup.cfg").exists():
        stacks.append("python")
    if (root / "pom.xml").exists():
        stacks.append("maven")
    if (root / "build.gradle").exists() or (root / "build.gradle.kts").exists():
        stacks.append("gradle")
    if (root / "CMakeLists.txt").exists():
        stacks.append("cmake")
    return stacks


def _py_tool(root: Path, tool: str) -> list[str] | None:
    if (root / "uv.lock").exists() and shutil.which("uv"):
        return ["uv", "run", tool]
    for venv in (".venv", "venv"):
        cand = root / venv / "bin" / tool
        if cand.exists():
            return [str(cand)]
    found = shutil.which(tool)
    return [found] if found else None


def _mvn(root: Path) -> list[str] | None:
    if (root / "mvnw").exists():
        return [str(root / "mvnw")]
    found = shutil.which("mvn") or _plugin_tool("apache-maven-*/bin/mvn")
    return [found] if found else None


def _gradle(root: Path) -> list[str] | None:
    if (root / "gradlew").exists():
        return [str(root / "gradlew")]
    found = shutil.which("gradle") or _plugin_tool("gradle-*/bin/gradle")
    return [found] if found else None


def _plugin_tool(pattern: str) -> str | None:
    """Fallback to a tool unpacked into the plugin's .tools/ directory."""
    matches = sorted((PLUGIN_ROOT / ".tools").glob(pattern))
    return str(matches[-1]) if matches else None


@dataclass
class Check:
    name: str
    argv: list[str] | None  # None => tool missing
    missing: str = ""


CPP_SUFFIXES = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".ipp", ".inl")
CPP_TU_SUFFIXES = (".c", ".cc", ".cpp", ".cxx")
CPP_TEST_DIRS = {"test", "tests", "testing"}
CPP_VENDOR_DIRS = {"third_party", "external", "extern", "vendor", "_deps"}
CPP_TEST_NAME = re.compile(r"(^test_|_tests?\.|_unittest\.|Test\.)")
CPP_INSTALL_HINT = ".factory/factory install-cpp-tools"


def _cpp_tool(root: Path, tool: str) -> str | None:
    found = shutil.which(tool)
    if found:
        return found
    cand = root / ".venv" / "bin" / tool
    return str(cand) if cand.exists() else None


def _is_cpp_build_dir(part: str) -> bool:
    return part.startswith(("build", "cmake-build-")) or part in CPP_VENDOR_DIRS


def is_cpp_test(rel: Path) -> bool:
    return bool(set(rel.parts) & CPP_TEST_DIRS) or bool(CPP_TEST_NAME.search(rel.name))


def cpp_files(root: Path, tu_only: bool = False, include_tests: bool = True) -> list[str]:
    """Project C/C++ sources (tracked + untracked, not ignored), excluding build output and vendored code."""
    proc = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard"], cwd=root, capture_output=True, text=True, timeout=60
    )
    names = (
        proc.stdout.splitlines()
        if proc.returncode == 0
        else [str(f.relative_to(root)) for f in root.rglob("*") if f.is_file()]
    )
    out = []
    for name in sorted(set(names)):
        rel = Path(name)
        if not name.endswith(CPP_TU_SUFFIXES if tu_only else CPP_SUFFIXES):
            continue
        if any(_is_cpp_build_dir(part) for part in rel.parts[:-1]) or set(rel.parts) & GENERATED_DIRS:
            continue
        if not include_tests and is_cpp_test(rel):
            continue
        if (root / rel).is_file():
            out.append(name)
    return out


def cmake_factory_preset(root: Path) -> dict[str, Any] | None:
    """The `factory` configure preset (with inherited fields merged), if CMakePresets.json defines one."""
    path = root / "CMakePresets.json"
    if not path.exists():
        return None
    try:
        presets = {p["name"]: p for p in json.loads(path.read_text()).get("configurePresets", [])}
    except (json.JSONDecodeError, KeyError, TypeError):
        return None
    if "factory" not in presets:
        return None

    def merged(name: str) -> dict[str, Any]:
        preset = presets.get(name, {})
        parents = preset.get("inherits", [])
        out: dict[str, Any] = {}
        for parent in [parents] if isinstance(parents, str) else parents:
            out.update(merged(parent))
        out.update(preset)
        return out

    return merged("factory")


def cmake_build_dir(root: Path) -> Path:
    preset = cmake_factory_preset(root)
    raw = (preset or {}).get("binaryDir")
    if not raw:
        return root / "build" / "factory"
    raw = raw.replace("${sourceDir}", str(root)).replace("${presetName}", "factory")
    raw = raw.replace("${sourceDirName}", root.name)
    path = Path(raw)
    return path if path.is_absolute() else root / path


def cmake_checks(root: Path) -> list[Check]:
    """clang-format, configure (ASan+UBSan, -Werror), build, clang-tidy, ctest (JUnit for the skip check)."""
    checks: list[Check] = []
    build = cmake_build_dir(root)
    cmake, ctest = shutil.which("cmake"), shutil.which("ctest")
    fmt, tidy = _cpp_tool(root, "clang-format"), _cpp_tool(root, "clang-tidy")
    sources = cpp_files(root)
    if sources:
        checks.append(
            Check(
                "clang-format",
                [fmt, "--dry-run", "--Werror", *sources] if fmt else None,
                f"clang-format not found ({CPP_INSTALL_HINT})",
            )
        )
    if cmake_factory_preset(root):
        configure = [cmake, "--preset", "factory"] if cmake else None
    else:
        flags = "-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer"
        configure = (
            [
                cmake,
                "-S",
                str(root),
                "-B",
                str(build),
                *(["-G", "Ninja"] if shutil.which("ninja") else []),
                "-DCMAKE_BUILD_TYPE=Debug",
                "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
                "-DCMAKE_COMPILE_WARNING_AS_ERROR=ON",
                f"-DCMAKE_CXX_FLAGS={flags}",
                f"-DCMAKE_C_FLAGS={flags}",
            ]
            if cmake
            else None
        )
    missing = "cmake not found (sudo apt install cmake ninja-build)"
    checks.append(Check("cmake configure", configure, missing))
    checks.append(Check("cmake build", [cmake, "--build", str(build)] if cmake else None, missing))
    units = cpp_files(root, tu_only=True, include_tests=False)
    if units:
        checks.append(
            Check(
                "clang-tidy",
                [tidy, "-p", str(build), "--quiet", "--warnings-as-errors=*", *units] if tidy else None,
                f"clang-tidy not found ({CPP_INSTALL_HINT})",
            )
        )
    junit = root / FACTORY_DIR / "reports" / "ctest.xml"
    checks.append(
        Check(
            "ctest",
            [ctest, "--test-dir", str(build), "--output-on-failure", "--output-junit", str(junit)] if ctest else None,
            missing,
        )
    )
    return checks


def gate_checks(root: Path) -> list[Check]:
    """Whole-project checks the Stop gate runs (static + tests)."""
    cfg = load_config(root).get("commands", {})
    if "gate" in cfg:  # explicit override: list of shell commands
        return [Check(f"gate[{i}]", ["bash", "-c", c]) for i, c in enumerate(cfg["gate"])]
    checks: list[Check] = []
    for stack in detect_stacks(root):
        if stack == "python":
            for name, tool, args in (
                ("ruff format --check", "ruff", ["format", "--check", "."]),
                ("ruff check", "ruff", ["check", "."]),
                ("mypy", "mypy", []),
                ("pytest", "pytest", ["-q", f"--junitxml={root / FACTORY_DIR / 'reports' / 'pytest.xml'}"]),
            ):
                base = _py_tool(root, tool)
                checks.append(Check(name, base + args if base else None, f"{tool} not found (uv, .venv or PATH)"))
            if uses_import_linter(root):  # architecture rules from the OO / architecture design
                base = _py_tool(root, "lint-imports")
                checks.append(Check("lint-imports", base, "lint-imports not found (pip install import-linter)"))
        elif stack == "maven":
            base = _mvn(root)
            checks.append(Check("mvn verify", [*base, "-q", "-B", "verify"] if base else None, "mvn/mvnw not found"))
        elif stack == "gradle":
            base = _gradle(root)
            checks.append(Check("gradle check", [*base, "-q", "check"] if base else None, "gradle/gradlew not found"))
        elif stack == "cmake":
            (root / FACTORY_DIR / "reports").mkdir(parents=True, exist_ok=True)
            checks += cmake_checks(root)
    return checks


def uses_import_linter(root: Path) -> bool:
    pyproject = root / "pyproject.toml"
    configured = pyproject.exists() and "[tool.importlinter]" in pyproject.read_text()
    return configured or (root / ".importlinter").exists()


def file_checks(root: Path, file: Path) -> list[Check]:
    """Fast per-file format + lint run after every edit."""
    cfg = load_config(root).get("commands", {})
    suffix = file.suffix
    if suffix == ".py":
        if "python_file" in cfg:
            return [Check("python_file", ["bash", "-c", cfg["python_file"].replace("{file}", shlex.quote(str(file)))])]
        ruff = _py_tool(root, "ruff")
        if not ruff:
            return [Check("ruff", None, "ruff not found (uv, .venv or PATH)")]
        return [
            Check("ruff format", [*ruff, "format", str(file)]),
            Check("ruff check", [*ruff, "check", "--fix", str(file)]),
        ]
    if suffix in CPP_SUFFIXES:
        if "cpp_file" in cfg:
            return [Check("cpp_file", ["bash", "-c", cfg["cpp_file"].replace("{file}", shlex.quote(str(file)))])]
        fmt = _cpp_tool(root, "clang-format")
        if not fmt:
            return [Check("clang-format", None, f"clang-format not found ({CPP_INSTALL_HINT})")]
        out = [Check("clang-format", [fmt, "-i", str(file)])]
        db = cmake_build_dir(root) / "compile_commands.json"
        tidy = _cpp_tool(root, "clang-tidy")
        if tidy and suffix in CPP_TU_SUFFIXES and db.exists() and str(file.resolve()) in db.read_text():
            out.append(
                Check("clang-tidy", [tidy, "-p", str(db.parent), "--quiet", "--warnings-as-errors=*", str(file)])
            )
        return out
    if suffix in (".java", ".kt"):
        if "java_file" in cfg:
            return [Check("java_file", ["bash", "-c", cfg["java_file"].replace("{file}", shlex.quote(str(file)))])]
        stacks = detect_stacks(root)
        if "maven" in stacks:
            base = _mvn(root)
            if not base:
                return [Check("spotless", None, "mvn/mvnw not found")]
            return [
                Check(
                    "spotless:apply", [*base, "-q", "-B", "spotless:apply", f"-DspotlessFiles={re.escape(str(file))}"]
                )
            ]
        if "gradle" in stacks:
            base = _gradle(root)
            if not base:
                return [Check("spotless", None, "gradle/gradlew not found")]
            return [Check("spotlessApply", [*base, "-q", "spotlessApply", f"-PspotlessIdeHook={file}"])]
    return []


def run_checks(root: Path, checks: list[Check], timeout: int = 1800) -> tuple[bool, str]:
    report, ok = [], True
    for c in checks:
        if c.argv is None:
            ok = False
            report.append(f"✗ {c.name}: {c.missing}")
            continue
        try:
            proc = subprocess.run(c.argv, cwd=root, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            ok = False
            report.append(f"✗ {c.name}: timed out after {timeout}s")
            continue
        if proc.returncode == 0:
            report.append(f"✓ {c.name}")
        else:
            ok = False
            out = (proc.stdout + proc.stderr).strip()
            report.append(f"✗ {c.name} (exit {proc.returncode})\n{_tail(out, 60)}")
    return ok, "\n".join(report)


REPORT_GLOBS = (
    "target/surefire-reports/TEST-*.xml",
    "target/failsafe-reports/TEST-*.xml",
    "build/test-results/*/TEST-*.xml",
    f"{FACTORY_DIR}/reports/*.xml",
)


def skipped_tests(root: Path, since: float) -> list[str]:
    """Skipped test cases in JUnit-XML reports written after `since` (epoch seconds).

    A skipped test verifies nothing. jqwik, for instance, silently skips a @Property that has a
    JUnit annotation, so skips fail the gate unless allowed in .factory/config.json ("allow_skipped").
    """
    allowed = set(load_config(root).get("allow_skipped", []))
    found: list[str] = []
    for pattern in REPORT_GLOBS:
        for report in sorted(root.glob(pattern)):
            if report.stat().st_mtime < since:
                continue
            try:
                tree = ET.parse(report)
            except ET.ParseError:
                continue
            for case in tree.iter("testcase"):
                skip = case.find("skipped")
                if skip is None:
                    continue
                name = f"{case.get('classname', '')}::{case.get('name', '')}".lstrip(":")
                if name in allowed or case.get("name") in allowed:
                    continue
                found.append(f"{name}: {skip.get('message', '')}".rstrip(": "))
    return found


def run_gate(root: Path) -> tuple[bool, str]:
    """Static checks + tests, then reject skipped tests in fresh reports."""
    start = time.time() - 1
    ok, report = run_checks(root, gate_checks(root))
    if ok:
        skipped = skipped_tests(root, since=start)
        if skipped:
            ok = False
            report += (
                "\n✗ skipped tests (a skipped test verifies nothing; fix it or allow it in .factory/config.json):\n  "
                + "\n  ".join(skipped)
            )
    return ok, report


def _tail(text: str, n: int) -> str:
    lines = text.splitlines()
    return "\n".join(lines[-n:]) if len(lines) > n else text


# --------------------------------------------------------------------------- path classification


def is_production_code(root: Path, file: Path) -> bool:
    """True for source files that the verification gate protects."""
    try:
        rel = file.resolve().relative_to(root.resolve())
    except ValueError:
        return False  # outside the project: not ours to guard
    parts = rel.parts
    if not parts or parts[0] in (FACTORY_DIR, "docs", ".venv", "venv", "build", "target", ".git"):
        return False
    if file.suffix == ".py":
        name = file.name
        if "tests" in parts or "test" in parts or name.startswith("test_") or name.endswith("_test.py"):
            return False
        return name != "conftest.py"
    if file.suffix in CPP_SUFFIXES:
        if any(_is_cpp_build_dir(part) for part in parts[:-1]):
            return False
        return not is_cpp_test(rel)
    if file.suffix in (".java", ".kt", ".scala"):
        return "main" in parts and "src" in parts
    return False


# --------------------------------------------------------------------------- hooks


def _hook_input() -> dict[str, Any]:
    raw = sys.stdin.read()
    try:
        return json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return {}


def _project_root_from_hook(data: dict[str, Any]) -> Path | None:
    base = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
    return find_root(Path(base))


def _target_file(data: dict[str, Any]) -> Path | None:
    ti = data.get("tool_input") or {}
    fp = ti.get("file_path") or ti.get("notebook_path")
    if not fp:
        return None
    p = Path(fp)
    if not p.is_absolute():
        p = Path(data.get("cwd") or os.getcwd()) / p
    return p


def code_lock_problems(root: Path, spec_dir: Path) -> list[str]:
    """Why production code of the feature in `spec_dir` may not be edited yet (empty when it may)."""
    problems = [
        f"revision {r['id']} on {r['doc']} is open (from {r['from']}: {r['reason']})" for r in open_revisions(spec_dir)
    ]
    for name in DOC_CHAIN:
        ok, why = is_approved(root, spec_dir / name)
        if not ok:
            problems.append(why)
    if not problems:
        for name in DOC_CHAIN:
            problems += doc_problems(spec_dir, name)
    if not problems and formal_required(spec_dir):
        ok, why = formal_passed(spec_dir)
        if not ok:
            problems.append(why)
    if not problems:
        problems += [f"stack.md: {p}" for p in stack_problems(root, spec_dir)]
    return problems


def guard_edit(root: Path, file: Path) -> tuple[int, str]:
    """PreToolUse(Edit|Write|MultiEdit|NotebookEdit) policy."""
    try:
        rel = file.resolve().relative_to(root.resolve())
    except ValueError:
        return OK, ""
    if rel.parts[:2] == (FACTORY_DIR, "approvals.json") or rel == Path(FACTORY_DIR) / "approvals.json":
        return BLOCK, "Approvals are recorded by the human only (`! .factory/factory approve <doc>`)."
    if not is_production_code(root, file):
        return OK, ""
    state = State.load(root)
    if state.mode == "spike":
        return OK, "[factory] SPIKE MODE: verification gate disabled; this code must not ship as-is."
    if not state.spec_dir:
        return BLOCK, (
            f"[factory] Blocked edit to production code {rel}: no active feature spec.\n"
            "Start one with the `factory` skill (spec -> verification design) or run "
            "`! .factory/factory spike` for throwaway exploration."
        )
    problems = code_lock_problems(root, state.spec_dir)
    if problems:
        return BLOCK, (
            f"[factory] Blocked edit to production code {rel}. The approval gate is not satisfied:\n  - "
            + "\n  - ".join(problems)
            + "\nFinish the ideation (if any), spec, verification design and every design phase (and the formal"
            " spec if required),"
            " then ask the human to approve them in order."
        )
    return OK, ""


def formal_required(spec_dir: Path) -> bool:
    return frontmatter(spec_dir / "design/architecture.md").get("formal", "").lower() == "required"


APPROVE_CMD = re.compile(r"(factory(\.py)?|\.factory/factory)['\"]?\s+(approve|spike|unspike)\b")


SUBMIT_CMD = re.compile(
    r"\bsl\s+(pr\s+(submit|s)\b|push\b|ghstack\b)|\bgit\s+push\b"
    r"|(factory(\.py)?|\.factory/factory)['\"]?\s+submit\b"
)


def guard_bash(command: str) -> tuple[int, str]:
    """PreToolUse(Bash): Claude may not approve its own work, toggle spike mode, or submit/push the stack."""
    if SUBMIT_CMD.search(command):
        return BLOCK, (
            "[factory] Submitting the stack for review (push / PRs) is the human's call. Run `.factory/factory "
            "stack-check`, then ask the user to run `! .factory/factory submit`."
        )
    if APPROVE_CMD.search(command):
        return BLOCK, (
            "[factory] Approvals and spike mode are human decisions. Ask the user to run it "
            "themselves, e.g. `! .factory/factory approve verification`."
        )
    if re.search(r"\.factory/approvals\.json", command) and re.search(r"(>|tee|sed\s+-i|mv|cp|rm)", command):
        return BLOCK, "[factory] .factory/approvals.json may only be written by `factory approve`."
    return OK, ""


def cmd_hook_pre(_: argparse.Namespace) -> int:
    data = _hook_input()
    root = _project_root_from_hook(data)
    if root is None:
        return OK  # project not factory-enabled: do nothing
    tool = data.get("tool_name", "")
    if tool == "Bash":
        code, msg = guard_bash((data.get("tool_input") or {}).get("command", ""))
    else:
        file = _target_file(data)
        code, msg = guard_edit(root, file) if file else (OK, "")
    if msg:
        print(msg, file=sys.stderr)
    return code


def cmd_hook_post(_: argparse.Namespace) -> int:
    data = _hook_input()
    root = _project_root_from_hook(data)
    file = _target_file(data)
    if root is None or file is None or not file.exists():
        return OK
    checks = file_checks(root, file)
    if not checks:
        return OK
    ok, report = run_checks(root, checks, timeout=300)
    if ok:
        return OK
    print(f"[factory] Static checks failed for {file.name}; fix before continuing:\n{report}", file=sys.stderr)
    return BLOCK


GENERATED_DIRS = {
    FACTORY_DIR,
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    ".hypothesis",
    "target",
    "build",
    ".gradle",
    ".tlc-states",
    "states",
    "mutants",
    "_deps",
    ".cache",
}


def worktree_fingerprint(root: Path) -> str | None:
    """Hash of the working tree's changes vs HEAD (None if not a git repo)."""
    try:
        diff = subprocess.run(
            ["git", "diff", "HEAD", "--", ".", f":!{FACTORY_DIR}"], cwd=root, capture_output=True, text=True, timeout=30
        )
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "-z"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if diff.returncode != 0 or untracked.returncode != 0:
        return None
    h = hashlib.sha256(diff.stdout.encode())
    for name in sorted(untracked.stdout.split("\0")):
        p = root / name
        if name and not set(Path(name).parts) & GENERATED_DIRS and p.is_file():
            h.update(name.encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def cmd_hook_stop(_: argparse.Namespace) -> int:
    data = _hook_input()
    root = _project_root_from_hook(data)
    if root is None:
        return OK
    state = State.load(root)
    if (
        state.mode != "spike"
        and state.spec_dir
        and state.extra.get("stage") in PRE_CODE_STAGES
        and code_lock_problems(root, state.spec_dir)
    ):
        # Design stages: production code is still locked by the edit guard, so there is nothing for the
        # gate to verify yet (and in a fresh project it cannot pass). The gate resumes once code unlocks.
        state.stop_blocks = 0
        state.save()
        return OK
    fp = worktree_fingerprint(root)
    if fp and fp == state.extra.get("last_green") and state.extra.get("stage") != "evidence":
        return OK  # nothing changed since the last green gate (e.g. a Q&A turn)
    ok, report = run_gate(root)
    problems = [] if ok else [report]
    if state.extra.get("stage") == "tdd":
        max_lines = stack_config(root)[1]
        pending = uncommitted_size(root)
        if pending > max_lines:
            problems.append(
                f"{pending} uncommitted changed lines (> {max_lines}). Commit the current slice with "
                "`.factory/factory commit S-n`, or split the work into smaller slices."
            )
    if state.spec_dir and state.extra.get("stage") == "evidence":
        e_ok, e_report = evidence_check(state.spec_dir)
        if not e_ok:
            problems.append(e_report)
    if not problems:
        state.stop_blocks = 0
        fp_after = worktree_fingerprint(root)  # the gate itself may have touched the tree
        if fp_after:
            state.extra["last_green"] = fp_after
        state.save()
        return OK
    state.stop_blocks += 1
    state.save()
    if state.stop_blocks > MAX_STOP_BLOCKS:
        # Avoid an infinite loop, but say clearly that the work is not done.
        print(
            f"[factory] Gate still failing after {MAX_STOP_BLOCKS} attempts; allowing stop. "
            "Tell the user the work is NOT verified:\n" + "\n".join(problems),
            file=sys.stderr,
        )
        state.stop_blocks = 0
        state.save()
        return OK
    print("[factory] Not done: the gate failed.\n" + "\n".join(problems), file=sys.stderr)
    return BLOCK


# --------------------------------------------------------------------------- evidence / formal


ROW_ID = re.compile(r"\b(V-\d{2,}|DC-[A-Z]+-\d{2,})\b")
V_ROW = re.compile(r"^V-\d{2,}$")
EVIDENCE_OK = ("PASS", "ACCEPTED-RISK", "MANUAL-PASS")


def _unique(ids: list[str]) -> list[str]:
    return list(dict.fromkeys(ids))


def verification_ids(spec_dir: Path) -> list[str]:
    return _unique([r[0] for r in table_rows(spec_dir / "verification.md", V_ROW)])


def design_conformance_ids(spec_dir: Path) -> list[str]:
    """DC-* rows of every design doc that applies (n/a docs contribute none)."""
    ids: list[str] = []
    for name in DESIGN_DOCS:
        doc = spec_dir / name
        if frontmatter(doc).get("applies", "").lower() == "yes":
            ids += [r[0] for r in table_rows(doc, DC_ROW)]
    return _unique(ids)


def evidence_check(spec_dir: Path) -> tuple[bool, str]:
    ids = verification_ids(spec_dir)
    ev = spec_dir / "evidence.md"
    if not ids:
        return False, f"{spec_dir.name}: verification.md has no V-NN rows"
    ids += design_conformance_ids(spec_dir)
    if not ev.exists():
        return False, f"{spec_dir.name}: evidence.md missing"
    status: dict[str, str] = {}
    for line in ev.read_text().splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells and ROW_ID.fullmatch(cells[0]):
            status[cells[0]] = next((s for s in EVIDENCE_OK if any(s == c.upper() for c in cells)), "")
            if not status[cells[0]]:
                status[cells[0]] = "|".join(cells[1:])[:40] or "?"
    missing = [i for i in ids if i not in status]
    bad = [f"{i} ({status[i]})" for i in ids if i in status and status[i] not in EVIDENCE_OK]
    if missing or bad:
        msg = f"{spec_dir.name}: evidence incomplete."
        if missing:
            msg += " No evidence for: " + ", ".join(missing) + "."
        if bad:
            msg += " Not passing: " + ", ".join(bad) + "."
        return False, msg
    return True, f"{spec_dir.name}: all {len(ids)} verification and design-conformance rows have evidence"


def formal_passed(spec_dir: Path) -> tuple[bool, str]:
    logs = sorted((spec_dir / "formal").glob("*.model-check.log"))
    if not logs:
        return False, "design/architecture.md says formal: required, but no model-check log exists in formal/"
    failed = []
    for log in logs:
        # <Spec>.model-check.log or <Spec>.<Cfg>.model-check.log
        tla = log.with_name(log.name.split(".", 1)[0] + ".tla")
        lines = log.read_text().splitlines()
        if not lines or lines[-1].strip() != "RESULT: PASS":
            failed.append(f"{log.name} is not passing")
        elif tla.exists() and f"sha256: {sha256(tla)}" not in lines:
            failed.append(f"{tla.name} changed since it was last model-checked")
    if failed:
        return False, "; ".join(failed)
    return True, "model-checked"


def parse_tlc(output: str) -> tuple[bool, str]:
    if "Model checking completed. No error has been found." in output:
        return True, "no error found"
    for pat in (
        r"Error: Invariant (\S+) is violated",
        r"Error: Temporal properties were violated",
        r"Error: Deadlock reached",
        r"Error: (.+)",
    ):
        m = re.search(pat, output)
        if m:
            return False, m.group(0)
    return False, "TLC did not report completion"


def tla_jar() -> Path | None:
    for cand in (
        os.environ.get("TLA2TOOLS_JAR"),
        PLUGIN_ROOT / ".tools" / "tla2tools.jar",
        Path.home() / ".factory" / "tla2tools.jar",
    ):
        if cand and Path(cand).exists():
            return Path(cand)
    return None


def cmd_model_check(args: argparse.Namespace) -> int:
    tla = Path(args.spec).resolve()
    cfg = Path(args.config).resolve() if args.config else tla.with_suffix(".cfg")
    jar = tla_jar()
    if not jar:
        print(
            "tla2tools.jar not found: set TLA2TOOLS_JAR or put it at ~/.factory/tla2tools.jar "
            "(https://github.com/tlaplus/tlaplus/releases)",
            file=sys.stderr,
        )
        return 1
    argv = [
        "java",
        "-XX:+UseParallelGC",
        "-cp",
        str(jar),
        "tlc2.TLC",
        "-workers",
        "auto",
        "-config",
        str(cfg),
        "-metadir",
        str(tla.parent / ".tlc-states"),
        str(tla),
    ]
    proc = subprocess.run(argv, cwd=tla.parent, capture_output=True, text=True)
    out = proc.stdout + proc.stderr
    no_error, summary = parse_tlc(out)
    if args.expect_violation:
        # Vacuity probes / seeded bugs: passing means TLC found the expected violation.
        found = (not no_error) and args.expect_violation in summary
        ok = found
        summary = f"expected violation of {args.expect_violation}: {'found' if found else 'NOT found'} ({summary})"
    else:
        ok = no_error
    name = tla.stem if cfg.stem == tla.stem else f"{tla.stem}.{cfg.stem}"
    log = tla.with_name(name + ".model-check.log")
    stamp = _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")
    log.write_text(
        f"# TLC run {stamp}\n# command: {shlex.join(argv)}\n{out}\n"
        f"sha256: {sha256(tla)}\nsummary: {summary}\nRESULT: {'PASS' if ok else 'FAIL'}\n"
    )
    print(f"{'PASS' if ok else 'FAIL'}: {summary}  (log: {log})")
    return 0 if ok else 1


# --------------------------------------------------------------------------- sapling (stacked commits)

SAPLING_HOME = Path.home() / ".local" / "share" / "sapling"
SAPLING_LATEST = "https://api.github.com/repos/facebook/sapling/releases/latest"
_SL_CACHE: dict[str, str | None] = {}


def sl_bin() -> str | None:
    """Path of Sapling's `sl` (PATH first, then the factory install dir); ignores other programs named sl."""
    if "sl" in _SL_CACHE:
        return _SL_CACHE["sl"]
    found = None
    for cand in (shutil.which("sl"), str(SAPLING_HOME / "sl")):
        if not cand or not Path(cand).exists():
            continue
        try:
            out = subprocess.run([cand, "--version"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if "sapling" in (out.stdout + out.stderr).lower():
            found = cand
            break
    _SL_CACHE["sl"] = found
    return found


def pick_sapling_asset(release: dict[str, Any], system: str, machine: str) -> dict[str, Any] | None:
    """The release asset for this platform (Linux tarballs only; macOS uses Homebrew)."""
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(machine.lower())
    if system != "Linux" or not arch:
        return None
    suffix = f"-linux-{arch}.tar.xz"
    assets: list[dict[str, Any]] = release.get("assets", [])
    return next((a for a in assets if a.get("name", "").endswith(suffix)), None)


def _sl_config_default(sl: str, key: str, value: str) -> None:
    current = subprocess.run([sl, "config", key], capture_output=True, text=True)
    if current.returncode != 0 or not current.stdout.strip():
        subprocess.run([sl, "config", "--user", key, value], check=False)
        print(f"sl config --user {key} {value!r}")


def configure_sapling(sl: str) -> None:
    name = subprocess.run(["git", "config", "user.name"], capture_output=True, text=True).stdout.strip()
    email = subprocess.run(["git", "config", "user.email"], capture_output=True, text=True).stdout.strip()
    if name and email:
        _sl_config_default(sl, "ui.username", f"{name} <{email}>")
    _sl_config_default(sl, "github.pull_request_domain", "reviewstack.dev")


def cmd_install_sapling(args: argparse.Namespace) -> int:
    """Install Sapling for the current user (no sudo) and set review-friendly defaults."""
    import platform
    import tarfile
    import tempfile
    import urllib.request

    existing = sl_bin()
    if existing and not args.force:
        print(f"sapling already installed: {existing}")
        configure_sapling(existing)
        return 0
    if platform.system() == "Darwin":
        print("On macOS install Sapling with Homebrew: `brew install sapling`, then re-run this command.")
        return 1
    headers = {"User-Agent": "software-factory", "Accept": "application/vnd.github+json"}
    with urllib.request.urlopen(urllib.request.Request(SAPLING_LATEST, headers=headers), timeout=60) as resp:
        release = json.load(resp)
    asset = pick_sapling_asset(release, platform.system(), platform.machine())
    if not asset:
        print(f"no Sapling release asset for {platform.system()} {platform.machine()}", file=sys.stderr)
        return 1
    print(f"downloading {asset['name']} ...")
    SAPLING_HOME.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=SAPLING_HOME.parent) as tmp:
        archive = Path(tmp) / asset["name"]
        req = urllib.request.Request(asset["browser_download_url"], headers={"User-Agent": "software-factory"})
        with urllib.request.urlopen(req, timeout=600) as resp, archive.open("wb") as out:
            shutil.copyfileobj(resp, out)
        unpacked = Path(tmp) / "sapling"
        with tarfile.open(archive, "r:xz") as tar:
            tar.extractall(unpacked, filter="data")
        binaries = [p for p in unpacked.rglob("sl") if p.is_file() and os.access(p, os.X_OK)]
        if not binaries:
            print("archive contains no `sl` executable", file=sys.stderr)
            return 1
        root = binaries[0].parent
        if SAPLING_HOME.exists():
            shutil.rmtree(SAPLING_HOME)
        shutil.move(str(root), SAPLING_HOME)
    link = Path.home() / ".local" / "bin" / "sl"
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(SAPLING_HOME / "sl")
    _SL_CACHE.clear()
    sl = sl_bin()
    if not sl:
        print(f"installed to {SAPLING_HOME}, but `sl --version` does not run", file=sys.stderr)
        return 1
    print(subprocess.run([sl, "--version"], capture_output=True, text=True).stdout.strip())
    print(f"installed: {SAPLING_HOME}/sl (linked from {link}; make sure ~/.local/bin is on PATH)")
    configure_sapling(sl)
    return 0


# --------------------------------------------------------------------------- stack plan & slices

S_ROW = re.compile(r"^S-\d+$")
SLICE_TAG = re.compile(r"^\[(S-\d+)\]")
DEFAULT_SIZE_EXCLUDES = (
    "docs/*",
    f"{FACTORY_DIR}/*",
    "*.lock",
    "uv.lock",
    "poetry.lock",
    "package-lock.json",
    "gradle.lockfile",
    "*/gradle.lockfile",
)


def stack_config(root: Path) -> tuple[int, int, list[str]]:
    """(target average lines, max lines per commit, size-excluded globs)."""
    cfg = load_config(root).get("stack", {})
    excludes = [*DEFAULT_SIZE_EXCLUDES, *cfg.get("exclude", [])]
    return int(cfg.get("target_lines", 400)), int(cfg.get("max_lines", 800)), excludes


def automated_row_ids(spec_dir: Path) -> list[str]:
    """V-rows plus DC-rows of applicable design docs whose `Automated?` column (6th) is yes."""
    rows = table_rows(spec_dir / "verification.md", V_ROW)
    for name in DESIGN_DOCS:
        doc = spec_dir / name
        if frontmatter(doc).get("applies", "").lower() == "yes":
            rows += table_rows(doc, DC_ROW)
    return _unique([r[0] for r in rows if len(r) > 5 and r[5].lower().startswith("y")])


def load_slices(spec_dir: Path) -> list[dict[str, Any]]:
    keys = ("id", "title", "rows", "design", "depends", "est")
    slices: list[dict[str, Any]] = []
    for row in table_rows(spec_dir / "stack.md", S_ROW):
        d = dict(zip(keys, [*row, *[""] * len(keys)], strict=False))
        slices.append(
            {
                **d,
                "rows": [x for x in re.split(r"[,\s]+", d["rows"]) if x],
                "depends": [x for x in re.split(r"[,\s]+", d["depends"]) if x and x not in ("-", "—")],
            }
        )
    return slices


def stack_problems(root: Path, spec_dir: Path) -> list[str]:
    """Mechanical validation of stack.md: every automated row in exactly one slice, sane order and sizes."""
    slices = load_slices(spec_dir)
    if not slices:
        return ["stack.md has no slices (S-n rows)"]
    target, max_lines, _ = stack_config(root)
    problems = []
    known = set(verification_ids(spec_dir) + design_conformance_ids(spec_dir))
    owner: dict[str, list[str]] = {}
    seen: list[str] = []
    estimates = []
    for sl in slices:
        if sl["id"] in seen:
            problems.append(f"stack.md lists {sl['id']} twice")
        if not sl["title"]:
            problems.append(f"{sl['id']} has no title")
        for dep in sl["depends"]:
            if dep not in seen:
                problems.append(f"{sl['id']} depends on {dep}, which is not an earlier slice")
        for row in sl["rows"]:
            if row not in known:
                problems.append(f"{sl['id']} claims unknown row {row}")
            owner.setdefault(row, []).append(sl["id"])
        digits = re.sub(r"[^\d]", "", sl["est"])
        if digits:
            est = int(digits)
            estimates.append(est)
            if est > max_lines:
                problems.append(f"{sl['id']} is estimated at {est} lines (max {max_lines} per commit); split it")
        else:
            problems.append(f"{sl['id']} has no line estimate")
        seen.append(sl["id"])
    for row in automated_row_ids(spec_dir):
        if row not in owner:
            problems.append(f"row {row} is not assigned to any slice")
    problems += [f"row {r} is assigned to several slices ({', '.join(o)})" for r, o in owner.items() if len(o) > 1]
    if estimates and sum(estimates) / len(estimates) > target:
        avg = sum(estimates) / len(estimates)
        problems.append(f"average slice estimate is {avg:.0f} lines (target {target}); split the larger slices")
    return problems


def diff_size(diff_text: str, excludes: list[str]) -> tuple[int, dict[str, int]]:
    """Changed lines (+/-) in a unified diff, skipping excluded paths. Returns (total, per file)."""
    import fnmatch

    per_file: dict[str, int] = {}
    current: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.*) b/(.*)$", line)
            path = m.group(2) if m else line.split()[-1]
            skip = any(fnmatch.fnmatch(path, pat) for pat in excludes) or bool(set(Path(path).parts) & GENERATED_DIRS)
            current = None if skip else path
            if current:
                per_file.setdefault(current, 0)
        elif current and not line.startswith(("+++", "---")) and line[:1] in ("+", "-"):
            per_file[current] += 1
    return sum(per_file.values()), per_file


def _sl(root: Path, *args: str, check: bool = True) -> str:
    sl = sl_bin()
    if not sl:
        sys.exit("Sapling (sl) not found; run `.factory/factory install-sapling`")
    proc = subprocess.run([sl, *args], cwd=root, capture_output=True, text=True)
    if check and proc.returncode != 0:
        sys.exit(f"sl {' '.join(args)} failed:\n{proc.stdout}{proc.stderr}")
    return proc.stdout


def uncommitted_size(root: Path) -> int:
    """Changed lines in the working copy, including untracked files (read-only; for the Stop hook)."""
    _, _, excludes = stack_config(root)
    if sl_bin():
        diff = _sl(root, "diff", check=False)
        untracked = _sl(root, "status", "--unknown", "--no-status", check=False).splitlines()
    else:
        diff = subprocess.run(["git", "diff", "HEAD"], cwd=root, capture_output=True, text=True).stdout
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"], cwd=root, capture_output=True, text=True
        ).stdout.splitlines()
    total, _ = diff_size(diff, excludes)
    for name in untracked:
        f = root / name
        fake = f"diff --git a/{name} b/{name}\n"
        if f.is_file():
            try:
                fake += "".join("+\n" for _ in f.read_text().splitlines())
            except UnicodeDecodeError:
                continue
        total += diff_size(fake, excludes)[0]
    return total


GENERATED_SUFFIXES = (".pyc", ".pyo", ".class", ".o", ".obj", ".a", ".so", ".gcda", ".gcno")


def is_generated(path: str) -> bool:
    """Build/tool output that never belongs in a slice, even if the project's .gitignore misses it."""
    parts = set(Path(path).parts)
    return bool(parts & (GENERATED_DIRS | {".venv", "venv", "node_modules"})) or path.endswith(GENERATED_SUFFIXES)


def _dirty(root: Path) -> list[str]:
    """Working-copy changes that belong in a slice (ignores factory state and generated files)."""
    status = _sl(root, "status").splitlines()
    return [ln for ln in status if not ln[2:].startswith(f"{FACTORY_DIR}/state") and not is_generated(ln[2:])]


def _add_new_files(root: Path) -> None:
    """`sl add` untracked source files (not generated output) and record deletions, like a filtered addremove."""
    unknown = _sl(root, "status", "--unknown", "--no-status").splitlines()
    new = [f for f in unknown if f and not is_generated(f)]
    if new:
        _sl(root, "add", *new)
    missing = [f for f in _sl(root, "status", "--deleted", "--no-status").splitlines() if f]
    if missing:
        _sl(root, "remove", "--mark", *missing)


def cmd_commit(args: argparse.Namespace) -> int:
    """Commit the working copy as one slice of the stack: size budget + green gate first."""
    root = _require_root()
    state = State.load(root)
    if not state.spec_dir:
        sys.exit("no active spec")
    slices = {s["id"]: s for s in load_slices(state.spec_dir)}
    slice_ = slices.get(args.slice)
    if not slice_:
        sys.exit(f"{args.slice} is not a slice in {state.active}/stack.md ({', '.join(slices) or 'none'})")
    _add_new_files(root)
    if not _dirty(root):
        sys.exit("nothing to commit")
    target, max_lines, excludes = stack_config(root)
    size, per_file = diff_size(_sl(root, "diff"), excludes)
    if size > max_lines:
        biggest = ", ".join(f"{f} ({n})" for f, n in sorted(per_file.items(), key=lambda x: -x[1])[:5])
        sys.exit(f"{args.slice}: {size} changed lines exceeds the {max_lines}-line limit; split it. Largest: {biggest}")
    ok, report = run_gate(root)
    if not ok:
        print(report)
        sys.exit(f"{args.slice}: the gate must pass before the slice is committed")
    msg = f"[{args.slice}] {slice_['title']}\n\nFeature: {state.active}\nRows: {', '.join(slice_['rows']) or '-'}\n"
    if args.message:
        msg += f"\n{args.message}\n"
    _sl(root, "commit", "-m", msg)
    note = "" if size <= target else f" (above the {target}-line average target)"
    print(f"committed {args.slice}: {size} changed lines{note}")
    return 0


def stack_commits(root: Path) -> list[tuple[str, str]]:
    """(node, first line) of the stack below and including `.`: draft commits from the first [S-n] commit up."""
    out = _sl(root, "log", "-r", "draft() & ::.", "-T", "{node}\t{desc|firstline}\n")
    commits = [(n, d) for n, _, d in (line.partition("\t") for line in out.splitlines()) if n]
    first = next((i for i, (_, d) in enumerate(commits) if SLICE_TAG.match(d)), None)
    return [] if first is None else commits[first:]


def run_stack_check(root: Path, require_all: bool) -> tuple[bool, str]:
    state = State.load(root)
    if not state.spec_dir:
        return False, "no active spec"
    if _dirty(root):
        return False, "working copy has uncommitted changes; commit them as a slice (`factory commit S-n`) first"
    target, max_lines, excludes = stack_config(root)
    known = [s["id"] for s in load_slices(state.spec_dir)]
    commits = stack_commits(root)
    if not commits:
        return False, "no [S-n] commits in the current stack"
    top = _sl(root, "log", "-r", ".", "-T", "{node}").strip()
    lines: list[str] = []
    problems: list[str] = []
    sizes: list[int] = []
    seen: list[str] = []
    try:
        for node, desc in commits:
            m = SLICE_TAG.match(desc)
            sid = m.group(1) if m else "?"
            issues = []
            if not m:
                issues.append("no [S-n] tag")
            elif sid not in known:
                issues.append(f"{sid} is not in stack.md")
            elif sid in seen:
                issues.append(f"{sid} appears in more than one commit (fold them)")
            seen.append(sid)
            size, _ = diff_size(_sl(root, "diff", "-c", node), excludes)
            sizes.append(size)
            if size > max_lines:
                issues.append(f"{size} lines > {max_lines}")
            _sl(root, "goto", "-q", node)
            ok, report = run_gate(root)
            if not ok:
                issues.append("gate fails:\n" + _tail(report, 30))
            lines.append(f"{'✓' if not issues else '✗'} {node[:12]} {sid:6} {size:5} lines  {desc}")
            problems += [f"{node[:12]} {desc}: {i}" for i in issues]
    finally:
        _sl(root, "goto", "-q", top, check=False)
    avg = sum(sizes) / len(sizes)
    if avg > target:
        problems.append(f"average commit size {avg:.0f} lines > target {target}; split the larger slices")
    if require_all:
        problems += [f"{s} from stack.md has no commit" for s in known if s not in seen]
    report = "\n".join(lines) + f"\naverage {avg:.0f} lines over {len(sizes)} commits"
    if problems:
        report += "\n" + "\n".join(f"✗ {p}" for p in problems)
    ok = not problems
    stamp = _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")
    (root / FACTORY_DIR / "stack-check.json").write_text(json.dumps({"top": top, "ok": ok, "at": stamp}) + "\n")
    return ok, report


def cmd_stack_check(_: argparse.Namespace) -> int:
    root = _require_root()
    state = State.load(root)
    ok, report = run_stack_check(root, require_all=state.extra.get("stage") in ("evidence", "done"))
    print(report)
    print("stack-check: PASS" if ok else "stack-check: FAIL")
    return 0 if ok else 1


def cmd_submit(_: argparse.Namespace) -> int:
    """(human) Submit the stack as one PR per commit, after a passing stack-check of this exact top."""
    root = _require_root()
    top = _sl(root, "log", "-r", ".", "-T", "{node}").strip()
    rec_path = root / FACTORY_DIR / "stack-check.json"
    rec = json.loads(rec_path.read_text()) if rec_path.exists() else {}
    if not (rec.get("ok") and rec.get("top") == top):
        ok, report = run_stack_check(root, require_all=True)
        print(report)
        if not ok:
            sys.exit("stack-check failed; not submitting")
    sl = sl_bin()
    assert sl
    proc = subprocess.run([sl, "pr", "submit", "--stack"], cwd=root)
    if proc.returncode == 0:
        subprocess.run([sl, "ssl"], cwd=root)
    return proc.returncode


# --------------------------------------------------------------------------- C++ tools (pip, no sudo)

CPP_TOOLS_HOME = Path.home() / ".local" / "share" / "software-factory" / "cpp-tools"
CPP_TOOL_PACKAGES = ("clang-format", "clang-tidy", "gcovr")
CPP_TOOL_BINARIES = ("clang-format", "clang-tidy", "run-clang-tidy", "gcovr")


def cmd_install_cpp_tools(args: argparse.Namespace) -> int:
    """pip-install clang-format, clang-tidy and gcovr into a private venv; link them into ~/.local/bin."""
    python = "/usr/bin/python3" if Path("/usr/bin/python3").exists() else sys.executable
    if args.force and CPP_TOOLS_HOME.exists():
        shutil.rmtree(CPP_TOOLS_HOME)
    if not (CPP_TOOLS_HOME / "bin" / "pip").exists():
        CPP_TOOLS_HOME.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([python, "-m", "venv", str(CPP_TOOLS_HOME)], check=True)
    pip = [str(CPP_TOOLS_HOME / "bin" / "pip"), "install", "--upgrade", "--disable-pip-version-check"]
    if subprocess.run([*pip, *CPP_TOOL_PACKAGES]).returncode != 0:
        print("pip install failed", file=sys.stderr)
        return 1
    bin_dir = Path.home() / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in CPP_TOOL_BINARIES:
        target = CPP_TOOLS_HOME / "bin" / name
        if not target.exists():
            continue
        link = bin_dir / name
        if link.is_symlink() or link.exists():
            if not link.is_symlink():
                print(f"skipping {link}: an unrelated file is in the way")
                continue
            link.unlink()
        link.symlink_to(target)
        version = subprocess.run([str(link), "--version"], capture_output=True, text=True).stdout.strip()
        print(f"{name}: {link} -> {target} ({version.splitlines()[0] if version else '?'})")
    print("make sure ~/.local/bin is on PATH")
    return 0


# --------------------------------------------------------------------------- user CLI


SHIM = """#!/usr/bin/env bash
# Generated by software-factory `init`. Forwards to the plugin's CLI.
exec python3 {script} "$@"
"""


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.dir).resolve()
    fdir = root / FACTORY_DIR
    fdir.mkdir(exist_ok=True)
    (root / SPECS_DIR).mkdir(parents=True, exist_ok=True)
    if not (fdir / "state.json").exists():
        State(root=root).save()
    shim = fdir / "factory"
    shim.write_text(SHIM.format(script=shlex.quote(str(Path(__file__).resolve()))))
    shim.chmod(0o755)
    claude_md = root / "CLAUDE.md"
    snippet = (TEMPLATES / "CLAUDE.md.snippet").read_text()
    marker = "<!-- software-factory -->"
    existing = claude_md.read_text() if claude_md.exists() else ""
    if marker not in existing:
        claude_md.write_text((existing + "\n\n" if existing else "") + snippet)
    ignore = fdir / ".gitignore"
    if not ignore.exists():
        ignore.write_text(
            "# local factory state; approvals.json is committed\nstate.json\nreports/\nstack-check.json\n"
        )
    print(f"factory initialised in {root} (stacks: {', '.join(detect_stacks(root)) or 'none detected'})")
    sl = sl_bin()
    print(f"sapling: {sl}" if sl else "sapling: not found; run `.factory/factory install-sapling` (needed for stacks)")
    return 0


def _require_root() -> Path:
    root = find_root(Path.cwd())
    if root is None:
        sys.exit("not a factory project (run `factory init` first)")
    return root


def cmd_new(args: argparse.Namespace) -> int:
    root = _require_root()
    specs = root / SPECS_DIR
    specs.mkdir(parents=True, exist_ok=True)
    nums = [int(m.group(1)) for d in specs.iterdir() if (m := re.match(r"(\d{4})-", d.name))]
    slug = re.sub(r"[^a-z0-9]+", "-", args.slug.lower()).strip("-")
    d = specs / f"{(max(nums) + 1) if nums else 1:04d}-{slug}"
    d.mkdir()
    (d / "design").mkdir()
    names = ["spec.md", "verification.md", "evidence.md", "stack.md", REVISIONS, *DESIGN_DOCS]
    for name in [IDEATION, *names] if args.ideate else names:
        (d / name).write_text((TEMPLATES / name).read_text().replace("{{feature}}", args.slug))
    state = State.load(root)
    state.active = str(d.relative_to(root))
    state.extra["stage"] = "ideate" if args.ideate else "spec"
    state.save()
    print(state.active)
    return 0


def cmd_ideate(_: argparse.Namespace) -> int:
    """Add the optional ideation step to the active feature (before or after the spec was written)."""
    root = _require_root()
    state = State.load(root)
    if not state.spec_dir:
        sys.exit("no active feature; start one with `.factory/factory new <slug> --ideate`")
    doc = state.spec_dir / IDEATION
    if doc.exists():
        sys.exit(f"{doc.relative_to(root)} already exists")
    doc.write_text((TEMPLATES / IDEATION).read_text().replace("{{feature}}", state.spec_dir.name))
    state.extra["stage"] = "ideate"
    state.save()
    print(doc.relative_to(root))
    if str((state.spec_dir / "spec.md").relative_to(root)) in load_approvals(root):
        print("the spec is already approved: once ideation.md is approved, the human re-confirms the spec")
    return 0


def cmd_stage(args: argparse.Namespace) -> int:
    root = _require_root()
    state = State.load(root)
    state.extra["stage"] = args.stage
    state.save()
    print(f"stage: {args.stage}")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    root = _require_root()
    state = State.load(root)
    if not state.spec_dir:
        sys.exit("no active spec")
    name = DOC_NAMES.get(args.doc.removesuffix(".md").removeprefix("design/"))
    if not name:
        sys.exit(f"unknown document {args.doc!r}; approve one of: {', '.join(DOC_NAMES)}")
    doc = state.spec_dir / name
    if not doc.exists():
        sys.exit(f"{doc} not found")
    checks = [is_approved(root, state.spec_dir / n) for n in DOC_CHAIN[: DOC_CHAIN.index(name)]]
    earlier = [why for ok, why in checks if not ok]
    earlier += [
        f"revision {r['id']} on {r['doc']} is still open"
        for n in DOC_CHAIN[: DOC_CHAIN.index(name)]
        for r in open_revisions(state.spec_dir, n)
    ]
    if earlier:
        sys.exit(f"cannot approve {name} yet; approve the earlier documents first:\n  - " + "\n  - ".join(earlier))
    problems = doc_problems(state.spec_dir, name)
    if problems:
        sys.exit(f"cannot approve {name}:\n  - " + "\n  - ".join(problems))
    rel = str(doc.relative_to(root))
    approvals = load_approvals(root)
    prev = approvals.get(rel)
    digest = approval_digest(doc)
    revs = [r["id"] for r in open_revisions(state.spec_dir, name)]
    if prev and prev["sha256"] != digest and not revs:
        sys.exit(
            f"{name} changed since it was approved, but no revision is open for it.\n"
            "Every change to an approved document needs a recorded reason: "
            f'`.factory/factory revise {Path(name).stem} --from <stage> "<why>"`, then approve again.'
        )
    changed = changed_upstream(root, doc) if prev and prev["sha256"] == digest else []
    if changed and not args.yes:
        paths = [state.spec_dir / n for n in changed]
        paths += [a for n in changed for a in artifact_paths(state.spec_dir / n)]
        diffs = "  git diff -- " + " ".join(str(x.relative_to(root)) for x in paths)
        sys.exit(
            f"{name} is unchanged, but it was approved before these earlier documents changed:\n  "
            f"{describe_upstream_change(root, state.spec_dir, changed)}\n"
            f"Review the upstream changes, e.g.\n{diffs}\n"
            f"then re-confirm that {name} still holds: `.factory/factory approve {Path(name).stem} --yes`"
        )
    approvals[rel] = {
        "sha256": digest,
        "upstream": upstream_digests(root, doc),
        "artifacts": [str(a.relative_to(state.spec_dir)) for a in artifact_paths(doc)],
        "revisions": revs,
        "by": os.environ.get("USER", "human"),
        "at": _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds"),
    }
    approvals_path(root).write_text(json.dumps(approvals, indent=2) + "\n")
    if revs:
        close_revisions(state.spec_dir, revs, digest)
    verb = "re-confirmed" if changed else "approved"
    print(f"{verb} {rel}" + (f" (closes {', '.join(revs)})" if revs else ""))
    later = [
        n for n in DOC_CHAIN[DOC_CHAIN.index(name) + 1 :] if str((state.spec_dir / n).relative_to(root)) in approvals
    ]
    stale = [n for n in later if not is_approved(root, state.spec_dir / n)[0]]
    if stale:
        print("later documents to re-confirm (`approve <doc> --yes` after review): " + ", ".join(stale))
    return 0


DOC_STAGE = {"ideation": "ideate", "spec": "spec", "verification": "verify-design"}


def cmd_revise(args: argparse.Namespace) -> int:
    """Reopen an approved document (the loop back): records why, and blocks code until it is re-approved."""
    root = _require_root()
    state = State.load(root)
    if not state.spec_dir:
        sys.exit("no active spec")
    short = args.doc.removesuffix(".md").removeprefix("design/")
    name = DOC_NAMES.get(short)
    if not name:
        sys.exit(f"unknown document {args.doc!r}; revise one of: {', '.join(DOC_NAMES)}")
    if str((state.spec_dir / name).relative_to(root)) not in load_approvals(root):
        sys.exit(f"{name} has not been approved yet; just edit it, no revision needed")
    log = state.spec_dir / REVISIONS
    if not log.exists():
        log.write_text((TEMPLATES / REVISIONS).read_text().replace("{{feature}}", state.spec_dir.name))
    rid = f"R-{len(load_revisions(state.spec_dir)) + 1}"
    stamp = _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")
    reason = " ".join(args.reason.split()).replace("|", "/")
    with log.open("a") as f:
        f.write(f"| {rid} | {stamp} | {name} | {args.source} | {reason} | open | |\n")
    state.extra["stage"] = DOC_STAGE.get(short, short)
    state.save()
    print(f"{rid} opened on {name} (from {args.source}); production code is blocked until it is re-approved.")
    print(f"stage: {state.extra['stage']}")
    return 0


def cmd_spike(args: argparse.Namespace) -> int:
    root = _require_root()
    state = State.load(root)
    state.mode = "normal" if args.off else "spike"
    state.save()
    print(f"mode: {state.mode}")
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    root = _require_root()
    state = State.load(root)
    print(f"root:   {root}\nstacks: {', '.join(detect_stacks(root)) or 'none'}\nmode:   {state.mode}")
    print(f"active: {state.active or '-'}  stage: {state.extra.get('stage', '-')}")
    if state.spec_dir:
        for name in DOC_CHAIN:
            doc = state.spec_dir / name
            applies = frontmatter(doc).get("applies", "") if name in DESIGN_DOCS else ""
            label = name + (" (n/a)" if applies.lower() == "no" else "")
            if name == IDEATION and not doc.exists():
                print(f"  {label:30} skipped (optional; add it with `.factory/factory ideate`)")
                continue
            print(f"  {label:30} {is_approved(root, doc)[1]}")
            for problem in doc_problems(state.spec_dir, name):
                print(f"  {'':30} ! {problem}")
        stack_issues = stack_problems(root, state.spec_dir)
        print(f"  {'stack.md':30} {'valid' if not stack_issues else 'not valid'}")
        for problem in stack_issues:
            print(f"  {'':30} ! {problem}")
        for r in open_revisions(state.spec_dir):
            print(f"  {'revision ' + r['id']:30} OPEN on {r['doc']} (from {r['from']}): {r['reason']}")
        if formal_required(state.spec_dir):
            print(f"  {'formal':30} {formal_passed(state.spec_dir)[1]}")
        print(f"  {'evidence':30} {evidence_check(state.spec_dir)[1]}")
    return 0


def cmd_gate(_: argparse.Namespace) -> int:
    root = _require_root()
    ok, report = run_gate(root)
    print(report)
    return 0 if ok else 1


def cmd_evidence(_: argparse.Namespace) -> int:
    root = _require_root()
    state = State.load(root)
    if not state.spec_dir:
        sys.exit("no active spec")
    ok, msg = evidence_check(state.spec_dir)
    print(msg)
    return 0 if ok else 1


def cmd_record_red(args: argparse.Namespace) -> int:
    """Run a check that MUST fail (TDD red step) and log it as proof."""
    root = _require_root()
    state = State.load(root)
    if not state.spec_dir:
        sys.exit("no active spec")
    proc = subprocess.run(args.command, cwd=root, shell=True, capture_output=True, text=True)
    log = state.spec_dir / "tdd-log.md"
    stamp = _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds")
    verdict = "RED (as expected)" if proc.returncode != 0 else "GREEN (unexpected: check did not fail)"
    with log.open("a") as f:
        f.write(
            f"\n## {args.row} red run, {stamp}: {verdict}\n\n`{args.command}` (exit {proc.returncode})\n\n"
            f"```\n{_tail(proc.stdout + proc.stderr, 25)}\n```\n"
        )
    print(f"{args.row}: {verdict}")
    return 0 if proc.returncode != 0 else 1


def cmd_detect(args: argparse.Namespace) -> int:
    print(" ".join(detect_stacks(Path(args.dir).resolve())))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hook-pre").set_defaults(fn=cmd_hook_pre)
    sub.add_parser("hook-post").set_defaults(fn=cmd_hook_post)
    sub.add_parser("hook-stop").set_defaults(fn=cmd_hook_stop)
    s = sub.add_parser("init", help="enable the factory in a project")
    s.add_argument("dir", nargs="?", default=".")
    s.set_defaults(fn=cmd_init)
    s = sub.add_parser("new", help="create docs/specs/NNNN-slug and make it active")
    s.add_argument("slug")
    s.add_argument("--ideate", action="store_true", help="start with the optional ideation step (ideation.md)")
    s.set_defaults(fn=cmd_new)
    s = sub.add_parser("ideate", help="add the optional ideation step (ideation.md) to the active feature")
    s.set_defaults(fn=cmd_ideate)
    s = sub.add_parser("stage", help="record the current stage")
    s.add_argument(
        "stage",
        choices=STAGES,
    )
    s.set_defaults(fn=cmd_stage)
    s = sub.add_parser("approve", help="(human) approve spec|verification|architecture|api|data|oo, in that order")
    s.add_argument("doc")
    s.add_argument("--yes", action="store_true", help="re-confirm an unchanged doc after upstream changes")
    s.set_defaults(fn=cmd_approve)
    s = sub.add_parser("revise", help="reopen an approved doc with a recorded reason (loops back)")
    s.add_argument("doc")
    s.add_argument("--from", dest="source", required=True, choices=STAGES, help="stage that found the problem")
    s.add_argument("reason")
    s.set_defaults(fn=cmd_revise)
    s = sub.add_parser("spike", help="(human) toggle spike mode")
    s.add_argument("--off", action="store_true")
    s.set_defaults(fn=cmd_spike)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("gate", help="run the full static + test gate").set_defaults(fn=cmd_gate)
    sub.add_parser("evidence", help="check evidence.md covers every V-NN row").set_defaults(fn=cmd_evidence)
    s = sub.add_parser("record-red", help="run a check that must fail and log it")
    s.add_argument("row")
    s.add_argument("command")
    s.set_defaults(fn=cmd_record_red)
    s = sub.add_parser("model-check", help="run TLC on a .tla spec and write a log")
    s.add_argument("spec")
    s.add_argument("--config")
    s.add_argument("--expect-violation", metavar="PROPERTY", help="pass only if TLC reports PROPERTY violated")
    s.set_defaults(fn=cmd_model_check)
    s = sub.add_parser("commit", help="commit the working copy as slice S-n (size budget + green gate)")
    s.add_argument("slice")
    s.add_argument("-m", "--message", help="extra commit-message body")
    s.set_defaults(fn=cmd_commit)
    sub.add_parser("stack-check", help="every commit in the stack: tagged, within size, green").set_defaults(
        fn=cmd_stack_check
    )
    sub.add_parser("submit", help="(human) stack-check, then `sl pr submit --stack`").set_defaults(fn=cmd_submit)
    s = sub.add_parser("install-cpp-tools", help="pip-install clang-format, clang-tidy, gcovr (no sudo)")
    s.add_argument("--force", action="store_true", help="recreate the tools venv")
    s.set_defaults(fn=cmd_install_cpp_tools)
    s = sub.add_parser("install-sapling", help="install Sapling (sl) for the current user")
    s.add_argument("--force", action="store_true", help="reinstall the latest release")
    s.set_defaults(fn=cmd_install_sapling)
    s = sub.add_parser("detect")
    s.add_argument("dir", nargs="?", default=".")
    s.set_defaults(fn=cmd_detect)
    args = p.parse_args(argv)
    rc: int = args.fn(args)
    return rc


if __name__ == "__main__":
    sys.exit(main())
