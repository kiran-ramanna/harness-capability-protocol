#!/usr/bin/env python3
"""Print adapter line counts per harness, separate from the shared adapter SDK.

A harness adapter is everything under ``src/harness_sdk/adapters/<harness>/``: the
installer module plus the plugin or hook sources it ships. The shared SDK is the
modules directly under ``src/harness_sdk/adapters/``. ``lines`` counts every line;
``code`` leaves out blank lines and whole-line comments (``#`` or ``//``). Docstrings
count as code.

Usage: ``python3 tools/adapter_loc.py [--json]``
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ADAPTERS = Path(__file__).resolve().parent.parent / "src" / "harness_sdk" / "adapters"
SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".ts", ".json", ".yaml"}
#: Shared modules that only test or demonstrate the adapters, not needed at runtime.
TEST_SUPPORT = {"e2e.py", "scripted.py"}


def count(path: Path) -> tuple[int, int]:
    """``(lines, code)`` for one file."""
    lines = path.read_text(encoding="utf-8").splitlines()
    code = [line for line in lines if line.strip() and not line.lstrip().startswith(("#", "//"))]
    return len(lines), len(code)


def sources(directory: Path) -> list[Path]:
    return sorted(
        p
        for p in directory.rglob("*")
        if p.is_file() and p.suffix in SOURCE_SUFFIXES and "__pycache__" not in p.parts
    )


def _row(kind: str, files: dict[str, tuple[int, int]]) -> dict[str, object]:
    return {
        "kind": kind,
        "lines": sum(v[0] for v in files.values()),
        "code": sum(v[1] for v in files.values()),
        "files": {name: {"lines": v[0], "code": v[1]} for name, v in files.items()},
    }


def table() -> dict[str, dict[str, object]]:
    rows: dict[str, dict[str, object]] = {}
    for harness in sorted(p for p in ADAPTERS.iterdir() if p.is_dir() and p.name != "__pycache__"):
        files = {str(f.relative_to(ADAPTERS)): count(f) for f in sources(harness)}
        rows[harness.name] = _row("harness adapter", files)
    shared = sorted(ADAPTERS.glob("*.py"))
    rows["shared SDK"] = _row(
        "shared", {f.name: count(f) for f in shared if f.name not in TEST_SUPPORT}
    )
    rows["test support"] = _row(
        "shared", {f.name: count(f) for f in shared if f.name in TEST_SUPPORT}
    )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description="Adapter line counts per harness.")
    parser.add_argument("--json", action="store_true", help="print the full table as JSON")
    rows = table()
    if parser.parse_args().json:
        print(json.dumps(rows, indent=1))
        return
    print(f"{'component':<16} {'lines':>6} {'code':>6}")
    for name, row in rows.items():
        print(f"{name:<16} {row['lines']:>6} {row['code']:>6}")
        files = row["files"]
        assert isinstance(files, dict)
        for fname, v in files.items():
            print(f"  {fname:<44} {v['lines']:>6} {v['code']:>6}")


if __name__ == "__main__":
    main()
