"""Deliberately failing tool-ecosystem conformance case.

The filename stays outside unittest's default ``test*.py`` discovery pattern.
Run it explicitly to observe the post-terminal update violation.
"""

from __future__ import annotations

import unittest

from harness_sdk.conformance.test_tool_ecosystem import (
    ToolEcosystemConformance,
    _CompliantToolEcosystem,
)
from harness_sdk.federation import tool_ecosystem as contract


class NonCompliantToolEcosystemAdapter(_CompliantToolEcosystem):
    """Otherwise conforming adapter that emits progress after terminal."""

    def execute_tool(self, request):
        base_events = super().execute_tool(request)

        async def events():
            last_sequence = -1
            async for event in base_events:
                last_sequence = event.sequence
                yield event
            invocation_id = request.authorization.invocation_id
            if invocation_id != "stream":
                return
            yield contract.ToolProgressUpdate(
                invocation_id=invocation_id,
                sequence=last_sequence + 1,
                text="too late",
            )

        return events()


class NonCompliantToolEcosystemConformance(
    ToolEcosystemConformance,
    unittest.TestCase,
):
    """Runs the real fixture against the known-bad lifecycle adapter."""

    def make_provider(self):
        return NonCompliantToolEcosystemAdapter()


if __name__ == "__main__":
    unittest.main()
