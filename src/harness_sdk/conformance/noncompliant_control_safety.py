"""Deliberately failing control-safety conformance case.

The filename is outside unittest's default ``test*.py`` discovery pattern.
Run ``python -m harness_sdk.conformance.noncompliant_control_safety`` to
observe a fail-open content-gate violation.
"""

from __future__ import annotations

import unittest

from harness_sdk.conformance.test_control_safety import (
    ControlSafetyConformance,
    _CompliantControlSafety,
)
from harness_sdk.substitution import control_safety as contract


class NonCompliantControlSafetyAdapter(_CompliantControlSafety):
    """Otherwise conforming adapter that permits one known-blocked input."""

    async def evaluate_content(self, request):
        text = self._artifact_text(request.artifact)
        if "block-me" in text:
            return contract.ContentDecision(
                decision_id=f"content:{request.artifact.artifact_id}",
                disposition=contract.ContentDisposition.ALLOW,
            )
        return await super().evaluate_content(request)


class NonCompliantControlSafetyConformance(
    ControlSafetyConformance,
    unittest.TestCase,
):
    """Runs the real fixture against the known fail-open adapter."""

    def make_provider(self):
        return NonCompliantControlSafetyAdapter()


if __name__ == "__main__":
    unittest.main()
