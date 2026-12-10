"""Deliberately failing context-assembly conformance case.

The filename stays outside unittest's default ``test*.py`` discovery pattern.
Run it explicitly to observe the nested-mutation violation.
"""

from __future__ import annotations

import unittest

from harness_sdk.conformance.test_context_assembly import (
    ContextAssemblyConformance,
    _MutatingContextAssemblyAdapter,
)


class NonCompliantContextAssemblyConformance(
    ContextAssemblyConformance,
    unittest.TestCase,
):
    """Runs the real fixture against the known-bad mutating adapter."""

    def make_provider(self):
        return _MutatingContextAssemblyAdapter()


if __name__ == "__main__":
    unittest.main()
