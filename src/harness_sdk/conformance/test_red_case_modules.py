"""Every red-case module is wired, runs, and fails for the right kind of reason.

The per-dimension fixtures already prove that *their* known-bad adapter is rejected —
``test_evaluation_reward._NonComplianceIsCaught`` and its siblings. This module proves the
property one level up: that the set of ``noncompliant_*.py`` modules contains no member
which has quietly stopped discriminating, and that a dimension added tomorrow cannot ship a
red case nobody asserts.

WHY A REGISTRY-LEVEL CHECK, WHEN EVERY DIMENSION ALREADY HAS ONE
----------------------------------------------------------------
Because the per-dimension checks are exactly as complete as the set of dimensions someone
remembered to write one for, and nothing measured that set. The failure this catches is not
a dimension whose red case is wrong; it is a red case that is *absent* or *orphaned*, and an
absence is invisible to every test that has to name the thing it checks.

TWO LEGITIMATE SHAPES, AND THE ONE RULE THAT COVERS BOTH
---------------------------------------------------------
There are two kinds of ``noncompliant_*`` module here, and the difference is deliberate:

* **Runnable** — the module defines a ``TestCase`` that drives the real fixture with a bad
  adapter, e.g. ``noncompliant_training_bridge``. Run it and it fails. CI runs exactly one
  of these directly.
* **Library** — the module exports bad adapters as plain classes or functions and asserts
  nothing itself, e.g. ``noncompliant_resolution``'s five one-violation resolvers. The
  assertions live in the discoverable ``test_*.py``.

Neither shape is wrong, but each has its own way of going quietly dead: a runnable module
can start erroring instead of failing, and a library module can export an adapter that
nothing imports any more. So the rules below are stated once and applied per shape.

THE DISTINCTION THIS EXISTS TO ENFORCE: A FAILURE IS NOT AN ERROR
-----------------------------------------------------------------
A red-case module is supposed to be **rejected by the fixture** — a ``failure``. It is not
supposed to **explode** — an ``error``. Both make ``python -m unittest`` exit non-zero, and
CI's red-case step in ``.github/workflows/ci.yml`` asks only for a non-zero exit, so the two
are indistinguishable there. Rename ``_NonCompliantTrainingBridgeAdapter`` and the module
stops importing, unittest reports ``FAILED (errors=1)``, exit status 1, and CI prints
"non-compliant adapter correctly failed" — while the fixture it was meant to validate goes
unexercised. A gate that cannot tell "I caught the bad adapter" from "I broke" is not a gate.

An empty module is the same hole through a different door: declaring no tests exits 5,
which is also non-zero, and also reads as success to a check that only inspects exit status.

So the assertions below are about the *shape* of the result, never its exit status: at least
one test ran, at least one **failure**, and **zero errors**.
"""

from __future__ import annotations

import ast
import importlib
import pkgutil
import unittest
from pathlib import Path

_PACKAGE = "harness_sdk.conformance"
_RED_PREFIX = "noncompliant_"
_HERE = Path(__file__).parent
_SELF = Path(__file__).name


def _red_case_module_names() -> tuple[str, ...]:
    """Every ``noncompliant_*`` module in this package, discovered rather than listed.

    Discovered on purpose. A hardcoded list is a second place to forget a dimension, and
    forgetting is the failure this module exists to catch.
    """
    package = importlib.import_module(_PACKAGE)
    return tuple(
        sorted(
            info.name
            for info in pkgutil.iter_modules(package.__path__)
            if info.name.startswith(_RED_PREFIX)
        )
    )


def _load_suite(module_name: str) -> unittest.TestSuite:
    module = importlib.import_module(f"{_PACKAGE}.{module_name}")
    return unittest.defaultTestLoader.loadTestsFromModule(module)


def _is_runnable(module_name: str) -> bool:
    """A module is runnable when it declares tests of its own."""
    return _load_suite(module_name).countTestCases() > 0


def _base_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _public_non_test_symbols(module_name: str) -> tuple[str, ...]:
    """Top-level public classes and functions that are not themselves test cases.

    Parsed rather than imported, so a module that fails to import produces the clean
    diagnostic from :meth:`RedCaseModulesActuallyRun.test_every_red_case_module_imports`
    rather than an obscure error here.
    """
    tree = ast.parse((_HERE / f"{module_name}.py").read_text(encoding="utf-8"))
    names: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if node.name.startswith("_"):
            continue
        if isinstance(node, ast.ClassDef) and any(
            _base_name(base).endswith("TestCase") for base in node.bases
        ):
            # The module's own runnable case. Nothing consumes it; it *is* the assertion.
            continue
        names.append(node.name)
    return tuple(names)


def _names_referenced_by_discoverable_tests() -> frozenset[str]:
    """Every identifier the discoverable fixtures actually mention.

    Collected by parsing rather than by substring search. A substring test passes when a
    symbol is renamed to a longer name that contains the old one — which is precisely the
    rename this check exists to catch, so the cheap version fails at its only job.
    """
    names: set[str] = set()
    for path in sorted(_HERE.glob("test_*.py")):
        if path.name == _SELF:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.alias):
                names.add(node.name.rsplit(".", 1)[-1])
                if node.asname:
                    names.add(node.asname)
    return frozenset(names)


def _modules_imported_by_discoverable_tests() -> frozenset[str]:
    """Red-case module names reached by an ``import`` in a discoverable fixture."""
    modules: set[str] = set()
    for path in sorted(_HERE.glob("test_*.py")):
        if path.name == _SELF:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module.rsplit(".", 1)[-1])
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name.rsplit(".", 1)[-1])
    return frozenset(modules)


def _was_entirely_skipped(result: unittest.TestResult) -> bool:
    """True when a binding guard let nothing through, which is not a red-case defect."""
    return result.testsRun > 0 and len(result.skipped) == result.testsRun


class RedCaseModulesAreDiscovered(unittest.TestCase):
    """There are red-case modules at all, and each belongs to a dimension fixture."""

    def test_red_case_modules_exist(self) -> None:
        self.assertTrue(
            _red_case_module_names(),
            f"no {_RED_PREFIX}* module was discovered in {_PACKAGE}; the red-case suite "
            "has disappeared, which no per-dimension test can observe because each one "
            "names its own module",
        )

    def test_every_red_case_module_has_a_matching_dimension_test_module(self) -> None:
        """``noncompliant_x`` implies ``test_x``, because that is where it is asserted."""
        for module_name in _red_case_module_names():
            stem = module_name[len(_RED_PREFIX) :]
            with self.subTest(module=module_name):
                self.assertTrue(
                    (_HERE / f"test_{stem}.py").is_file(),
                    f"{module_name}.py has no test_{stem}.py to assert it from; a red "
                    "case nothing asserts is documentation, not a check",
                )


class RedCaseModulesActuallyRun(unittest.TestCase):
    """Each red-case module imports, and declares either tests or consumed adapters."""

    def test_every_red_case_module_imports(self) -> None:
        """An import error would otherwise read as a successful rejection in CI."""
        for module_name in _red_case_module_names():
            with self.subTest(module=module_name):
                try:
                    importlib.import_module(f"{_PACKAGE}.{module_name}")
                except Exception as exc:  # noqa: BLE001 - the diagnostic is the point
                    self.fail(
                        f"{module_name} does not import ({exc!r}). Run directly it would "
                        "exit non-zero, and CI would report it as correctly failing while "
                        "the fixture it validates went unexercised"
                    )

    def test_every_red_case_module_is_runnable_or_consumed(self) -> None:
        """A module that neither runs nor is imported by a fixture is dead weight."""
        imported = _modules_imported_by_discoverable_tests()
        for module_name in _red_case_module_names():
            with self.subTest(module=module_name):
                if _is_runnable(module_name):
                    continue
                self.assertIn(
                    module_name,
                    imported,
                    f"{module_name} declares no tests of its own and is imported by no "
                    "discoverable test_*.py, so nothing exercises the bad adapters it "
                    "exports",
                )

    def test_every_exported_bad_adapter_is_referenced(self) -> None:
        """A bad adapter nobody names has stopped proving anything."""
        referenced = _names_referenced_by_discoverable_tests()
        for module_name in _red_case_module_names():
            for symbol in _public_non_test_symbols(module_name):
                with self.subTest(module=module_name, symbol=symbol):
                    self.assertIn(
                        symbol,
                        referenced,
                        f"{module_name}.{symbol} is exported but named by no "
                        "discoverable test; either a fixture stopped asserting it, or a "
                        "rename left it behind",
                    )


class RedCaseModulesFailByFailureNotByError(unittest.TestCase):
    """The load-bearing assertion. A rejected adapter fails; a broken one errors."""

    def test_every_runnable_red_case_module_is_rejected(self) -> None:
        checked = 0
        for module_name in _red_case_module_names():
            if not _is_runnable(module_name):
                continue
            with self.subTest(module=module_name):
                result = unittest.TestResult()
                _load_suite(module_name).run(result)

                if _was_entirely_skipped(result):
                    self.skipTest(
                        f"{module_name}: every test skipped by its binding guard"
                    )

                self.assertEqual(
                    [
                        f"{test.id()}: {trace.strip().splitlines()[-1]}"
                        for test, trace in result.errors
                    ],
                    [],
                    f"{module_name} raised instead of being rejected. An error means the "
                    "red case is broken, not that the fixture discriminates — and both "
                    "exit non-zero, so nothing downstream can tell them apart",
                )
                self.assertTrue(
                    result.failures,
                    f"{module_name} passed the fixture it is supposed to fail. Either the "
                    "deliberate violation was repaired, or the check meant to catch it no "
                    "longer does",
                )
                self.assertFalse(
                    result.wasSuccessful(),
                    f"{module_name} reported success; a red case that passes is not red",
                )
                checked += 1

        self.assertGreater(
            checked,
            0,
            "no runnable red-case module was exercised; the one CI invokes directly "
            "(noncompliant_training_bridge) is of this shape, so an empty result here "
            "means that CI step is asserting nothing",
        )


if __name__ == "__main__":
    unittest.main()
