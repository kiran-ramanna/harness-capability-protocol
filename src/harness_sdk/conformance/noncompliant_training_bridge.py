"""Deliberately failing case proving the training-bridge fixture discriminates.

This module intentionally does not match unittest's default ``test*.py``
discovery pattern. Run it explicitly when validating the fixture.
"""

from __future__ import annotations

import unittest

from harness_sdk.conformance.test_training_bridge import (
    _BINDING_READY,
    TrainingBridgeConformance,
    _NonCompliantTrainingBridgeAdapter,
)


@unittest.skipUnless(_BINDING_READY, "typed training-bridge binding not implemented")
class NonCompliantTrainingBridgeConformance(
    TrainingBridgeConformance,
    unittest.TestCase,
):
    """Runs the real fixture against the known-bad adapter."""

    def make_provider(self):
        return _NonCompliantTrainingBridgeAdapter()


if __name__ == "__main__":
    unittest.main()
