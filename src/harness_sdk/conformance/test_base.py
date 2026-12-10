"""Tests for the shared provider conformance-fixture machinery."""

from __future__ import annotations

import importlib
import unittest
from types import ModuleType
from typing import Protocol, runtime_checkable

from harness_sdk.conformance import base as conformance_base


@runtime_checkable
class _PingProvider(Protocol):
    def ping(self) -> str: ...


class _PingAdapter:
    def ping(self) -> str:
        return "pong"


class _MissingPingAdapter:
    pass


class FixtureBaseTests(unittest.TestCase):
    def _base_module(self) -> ModuleType:
        try:
            return importlib.import_module("harness_sdk.conformance.base")
        except ModuleNotFoundError:
            self.fail(
                "harness_sdk.conformance.base is missing; the shared "
                "fixture machinery has not been implemented"
            )

    def test_mixin_does_not_inherit_unittest_test_case(self) -> None:
        base = self._base_module()
        self.assertFalse(
            issubclass(base.ProviderConformanceMixin, unittest.TestCase),
            "the shared mixin must remain a plain class so discovery does not "
            "instantiate it directly",
        )

    def test_helper_runs_a_compliant_concrete_case(self) -> None:
        self._base_module()

        class _PingConformance(conformance_base.ProviderConformanceMixin):
            provider_protocol = _PingProvider

        class _Case(_PingConformance, unittest.TestCase):
            def make_provider(self) -> _PingProvider:
                return _PingAdapter()

        result = conformance_base.run_conformance_case(_Case)
        self.assertEqual(result.testsRun, 1)
        self.assertTrue(result.wasSuccessful())

    def test_helper_reports_a_noncompliant_concrete_case(self) -> None:
        self._base_module()

        class _PingConformance(conformance_base.ProviderConformanceMixin):
            provider_protocol = _PingProvider

        class _Case(_PingConformance, unittest.TestCase):
            def make_provider(self) -> object:
                return _MissingPingAdapter()

        result = conformance_base.run_conformance_case(_Case)
        self.assertEqual(result.testsRun, 1)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)


if __name__ == "__main__":
    unittest.main()
