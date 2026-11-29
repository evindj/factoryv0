#!/usr/bin/env python3
"""Architecture rule for C/C++: enforce allowed include directions between layers.

The C++ counterpart of ArchUnit / import-linter. Runs as a CTest (`layers`), so the factory gate
fails when a file includes a header from a layer it may not depend on.

layers.json:
  {"include_dirs": ["include"],
   "layers": [{"name": "domain", "paths": ["include/domain", "src/domain"], "may_include": []},
              {"name": "app", "paths": ["src/app"], "may_include": ["domain"]}]}

Only quoted includes (`#include "x.h"`) that resolve to a file inside the project are checked;
system and third-party headers are ignored. A layer may always include itself.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

INCLUDE = re.compile(r'^\s*#\s*include\s*"([^"]+)"', re.M)
SOURCES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".ipp", ".inl"}


@dataclass(frozen=True)
class Layer:
    name: str
    paths: tuple[str, ...]
    may_include: frozenset[str]


def load(config_path: Path) -> tuple[Path, list[Layer], list[str]]:
    config = json.loads(config_path.read_text())
    layers = [
        Layer(
            name=str(entry["name"]),
            paths=tuple(str(p).rstrip("/") for p in entry["paths"]),
            may_include=frozenset(str(n) for n in entry.get("may_include", [])),
        )
        for entry in config["layers"]
    ]
    return config_path.parent.resolve(), layers, [str(d) for d in config.get("include_dirs", [])]


def owner(path: Path, root: Path, layers: list[Layer]) -> str | None:
    """The layer whose path prefix matches `path` most specifically."""
    rel = path.resolve().relative_to(root).as_posix()
    best: tuple[int, str] | None = None
    for layer in layers:
        for prefix in layer.paths:
            if (rel == prefix or rel.startswith(prefix + "/")) and (best is None or len(prefix) > best[0]):
                best = (len(prefix), layer.name)
    return best[1] if best else None


def resolve(include: str, src: Path, root: Path, include_dirs: list[str]) -> Path | None:
    for base in (src.parent, *(root / d for d in include_dirs)):
        cand = (base / include).resolve()
        if cand.is_file() and cand.is_relative_to(root):
            return cand
    return None


def check(config_path: Path) -> list[str]:
    root, layers, include_dirs = load(config_path)
    violations = []
    for layer in layers:
        for prefix in layer.paths:
            base = root / prefix
            files = [base] if base.is_file() else sorted(base.rglob("*")) if base.is_dir() else []
            for src in files:
                if src.suffix not in SOURCES or owner(src, root, layers) != layer.name:
                    continue
                for include in INCLUDE.findall(src.read_text(errors="replace")):
                    target = resolve(include, src, root, include_dirs)
                    dep = owner(target, root, layers) if target else None
                    if dep and dep != layer.name and dep not in layer.may_include:
                        rel = src.relative_to(root)
                        violations.append(f'{rel}: layer "{layer.name}" may not include "{include}" (layer "{dep}")')
    return violations


def main() -> int:
    violations = check(Path(sys.argv[1] if len(sys.argv) > 1 else "layers.json"))
    for v in violations:
        print(v)
    print(f"layers: {'FAIL' if violations else 'OK'} ({len(violations)} violation(s))")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
