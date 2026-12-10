"""Count the conformance kit's tests and outcomes per suite (run in a child process).

``python -m harness_sdk.repro.kit <out.json>`` discovers every ``test_*.py`` module of
:mod:`harness_sdk.conformance`, runs them, and writes ``{suite: {"tests", "passed",
"failed", "errors", "skipped", "fixture_errors"}}`` to ``out.json``. A test counts once,
under its worst outcome (error, then failure, then skip). A test that never ran because
its class or module setup raised takes that setup's outcome (skipped for a ``SkipTest``,
else an error), and every class- or module-level fixture error is also counted in
``fixture_errors``.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path
from types import TracebackType
from typing import Any

import harness_sdk.conformance as kit

OUTCOMES = ("passed", "failed", "errors", "skipped")
COLUMNS = ("tests", *OUTCOMES, "fixture_errors")
_RANK = {"passed": 0, "skipped": 1, "failed": 2, "errors": 3}
_SUITE = re.compile(r"harness_sdk\.conformance\.(\w+)")
OTHER = "(not attributable)"
_HOLDER = re.compile(r"(setUpClass|tearDownClass|setUpModule|tearDownModule) \((\S+)\)")
_ExcInfo = tuple[type[BaseException], BaseException, TracebackType] | tuple[None, None, None]


def suite_of(test_id: str) -> str:
    match = _SUITE.search(test_id)
    return match.group(1) if match else OTHER


def _cases(suite: unittest.TestSuite | unittest.TestCase) -> Iterator[unittest.TestCase]:
    if isinstance(suite, unittest.TestSuite):
        for item in suite:
            yield from _cases(item)
    else:
        yield suite


class _Tally(unittest.TestResult):
    def __init__(self) -> None:
        super().__init__()
        self.outcome: dict[str, str] = {}

    def _mark(self, test: unittest.TestCase, outcome: str) -> None:
        test_id = test.id()
        current = self.outcome.get(test_id, "passed")
        if _RANK[outcome] >= _RANK[current]:
            self.outcome[test_id] = outcome

    def startTest(self, test: unittest.TestCase) -> None:  # noqa: N802 -- unittest name
        super().startTest(test)
        self.outcome.setdefault(test.id(), "passed")

    def addError(self, test: unittest.TestCase, err: _ExcInfo) -> None:  # noqa: N802
        super().addError(test, err)
        self._mark(test, "errors")

    def addFailure(self, test: unittest.TestCase, err: _ExcInfo) -> None:  # noqa: N802
        super().addFailure(test, err)
        self._mark(test, "failed")

    def addSkip(self, test: unittest.TestCase, reason: str) -> None:  # noqa: N802
        super().addSkip(test, reason)
        self._mark(test, "skipped")

    def addSubTest(  # noqa: N802 -- unittest name
        self, test: unittest.TestCase, subtest: unittest.TestCase, err: _ExcInfo | None
    ) -> None:
        super().addSubTest(test, subtest, err)
        if err is not None and err[0] is not None:
            failed = issubclass(err[0], test.failureException)
            self._mark(test, "failed" if failed else "errors")

    def addUnexpectedSuccess(self, test: unittest.TestCase) -> None:  # noqa: N802
        super().addUnexpectedSuccess(test)
        self._mark(test, "failed")


def _holder(test_id: str) -> tuple[str, str] | None:
    """``(fixture, scope)`` for a class- or module-level fixture failure, else None."""
    match = _HOLDER.fullmatch(test_id)
    return (match.group(1), match.group(2)) if match else None


def counts() -> dict[str, dict[str, int]]:
    """Run the kit; per-suite test and outcome counts, suites in name order."""
    package = Path(next(iter(kit.__path__)))
    suite = unittest.TestLoader().discover(
        str(package), pattern="test_*.py", top_level_dir=str(package.parent.parent)
    )
    discovered = [case.id() for case in _cases(suite)]
    result = _Tally()
    suite.run(result)
    holders: dict[str, str] = {}
    for test_id, outcome in result.outcome.items():
        found = _holder(test_id)
        if found is not None and found[0].startswith("setUp"):
            holders[found[1]] = outcome
    table: dict[str, dict[str, int]] = {}

    def row(name: str) -> dict[str, int]:
        return table.setdefault(name, dict.fromkeys(COLUMNS, 0))

    for test_id in discovered:
        if test_id in result.outcome:
            outcome = result.outcome[test_id]
        else:
            scopes = [s for s in holders if test_id.startswith(s + ".")]
            outcome = holders[max(scopes, key=len)] if scopes else "errors"
        entry = row(suite_of(test_id))
        entry["tests"] += 1
        entry[outcome] += 1
    for test_id, outcome in result.outcome.items():
        if _holder(test_id) is not None and outcome == "errors":
            row(suite_of(test_id))["fixture_errors"] += 1
    return dict(sorted(table.items()))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python -m harness_sdk.repro.kit <out.json>", file=sys.stderr)
        return 2
    data: dict[str, Any] = {"suites": counts()}
    Path(args[0]).write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
