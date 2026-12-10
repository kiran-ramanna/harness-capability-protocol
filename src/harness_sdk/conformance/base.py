"""Shared machinery for provider conformance fixtures."""

from __future__ import annotations

import unittest
from abc import abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:
    _ConformanceMixinBase = unittest.TestCase
else:
    _ConformanceMixinBase = object


class ProviderConformanceMixin(_ConformanceMixinBase):
    """Structural check shared by concrete provider conformance mixins.

    This is deliberately a plain class. A dimension-specific mixin inherits
    from it, and an executable case then inherits from that mixin and
    :class:`unittest.TestCase`.
    """

    provider_protocol: ClassVar[type[Any]]

    @abstractmethod
    def make_provider(self) -> Any:
        """Return a fresh provider adapter under test."""
        raise NotImplementedError

    def test_runtime_protocol_conformance(self) -> None:
        """The adapter exposes every attribute required by the Protocol."""
        provider = self.make_provider()
        protocol_name = self.provider_protocol.__name__
        self.assertIsInstance(
            provider,
            self.provider_protocol,
            f"provider does not structurally satisfy {protocol_name}; "
            "runtime-checkable Protocols require every declared attribute",
        )


def run_conformance_case(
    case: type[unittest.TestCase],
) -> unittest.TestResult:
    """Run one concrete conformance case without adding it to discovery."""
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(case)
    result = unittest.TestResult()
    suite.run(result)
    return result
