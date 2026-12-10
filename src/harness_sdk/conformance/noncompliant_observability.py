"""Deliberately failing observability conformance case.

The filename stays outside default ``test*.py`` discovery. Run it explicitly
to observe the replay-order violation.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from harness_sdk.conformance.test_observability import (
    ObservabilityConformance,
    _CompliantObservabilityAdapter,
)


class NonCompliantObservabilityAdapter(_CompliantObservabilityAdapter):
    """Otherwise conforming provider that reverses replayed observations."""

    def replay(self, request):
        page = super().replay(request)
        return SimpleNamespace(
            records=tuple(reversed(page.records)),
            next_cursor=page.next_cursor,
            oldest_available=page.oldest_available,
            gap=page.gap,
            end_of_stream=page.end_of_stream,
        )


class NonCompliantObservabilityConformance(
    ObservabilityConformance,
    unittest.TestCase,
):
    """Run the real fixture against the known-bad replay adapter."""

    def make_provider(self):
        return NonCompliantObservabilityAdapter()


if __name__ == "__main__":
    unittest.main()
