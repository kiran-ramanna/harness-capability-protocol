"""Deliberately failing case proving the evaluation fixture discriminates.

This module intentionally does not match unittest's default ``test*.py`` discovery
pattern. Run it explicitly when validating the fixture::

    python -m unittest \
        harness_sdk.conformance.noncompliant_evaluation_reward -v

Exactly one obligation is violated — ``derive_reward`` returns a ``RewardSignal`` whose
``basis`` cites a judgement id that was never supplied in the ``RewardRequest`` — so a run
that reports more than one failure means the fixture is failing for a second, unintended
reason.
"""

from __future__ import annotations

import unittest

from harness_sdk.conformance.test_evaluation_reward import (
    _BINDING_READY,
    EvaluationConformance,
    _NonCompliantRewardAdapter,
)


@unittest.skipUnless(_BINDING_READY, "typed evaluation binding not implemented")
class NonCompliantEvaluationConformance(EvaluationConformance, unittest.TestCase):
    """Runs the real fixture against the known-bad adapter."""

    def make_provider(self):
        return _NonCompliantRewardAdapter()


if __name__ == "__main__":
    unittest.main()
