"""Explicit red case for the protocol-adaptation conformance fixture."""

from __future__ import annotations

import unittest

from harness_sdk.conformance.test_protocol_adaptation import (
    ProtocolAdaptationConformance,
    _WrongProvenanceProtocolAdaptationAdapter,
)


class NoncompliantProtocolAdaptationConformance(
    ProtocolAdaptationConformance,
    unittest.TestCase,
):
    """Deliberately loses source-event provenance and must fail."""

    def make_provider(self):
        return _WrongProvenanceProtocolAdaptationAdapter()


if __name__ == "__main__":
    unittest.main()
