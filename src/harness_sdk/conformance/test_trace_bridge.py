# mypy: disable-error-code="arg-type,attr-defined,misc,no-any-return,no-redef"

"""Conformance: one W3C trace format, and the seam between echo and observation.

Before ``common.trace``, ``observability.TraceContext`` validated trace ids strictly
against W3C and ``protocol_adaptation.TurnCorrelation.trace_id`` validated nothing. A
trace id could therefore survive adaptation -- whose stated job is that inbound
identities survive every outbound frame -- and then be rejected by the dimension that
exists to observe it.

The fix is deliberately *not* "make adaptation strict". Adaptation normalizes foreign
dialects, so an opaque vendor correlation value is the case it exists to handle, not a
defect. These tests pin both halves: the format is shared, and the two questions --
"what did the caller send?" and "can observability use it?" -- are answered separately.
"""

from __future__ import annotations

import unittest

from harness_sdk.adaptation.protocol_adaptation.models import TurnCorrelation
from harness_sdk.common.trace import (
    TraceContext,
    is_span_id,
    is_trace_id,
    require_span_id,
    require_trace_id,
)
from harness_sdk.substitution.observability import TraceContext as ObservabilityTrace

GOOD_TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
GOOD_SPAN = "00f067aa0ba902b7"
ZERO_TRACE = "0" * 32
ZERO_SPAN = "0" * 16


class SharedFormatTests(unittest.TestCase):
    def test_observability_uses_the_promoted_record(self) -> None:
        # Identity, not merely equality: two structurally identical dataclasses would
        # still let the formats drift apart.
        self.assertIs(ObservabilityTrace, TraceContext)

    def test_a_well_formed_trace_id_is_accepted(self) -> None:
        self.assertTrue(is_trace_id(GOOD_TRACE))
        self.assertTrue(is_span_id(GOOD_SPAN))

    def test_the_all_zero_sentinel_is_not_a_trace(self) -> None:
        # W3C reserves all-zero as explicitly invalid. Accepting it produces spans
        # that join nothing, which is worse than refusing it.
        self.assertFalse(is_trace_id(ZERO_TRACE))
        self.assertFalse(is_span_id(ZERO_SPAN))

    def test_wrong_length_and_non_hex_are_rejected(self) -> None:
        for value in ("", "abc", GOOD_TRACE[:-1], GOOD_TRACE + "a", "z" * 32):
            with self.subTest(value=value):
                self.assertFalse(is_trace_id(value))

    def test_uppercase_hex_is_rejected(self) -> None:
        # W3C mandates lowercase; accepting both would make two ids for one trace.
        self.assertFalse(is_trace_id(GOOD_TRACE.upper()))
        self.assertFalse(is_span_id(GOOD_SPAN.upper()))

    def test_a_span_id_is_not_a_trace_id(self) -> None:
        self.assertFalse(is_trace_id(GOOD_SPAN))
        self.assertFalse(is_span_id(GOOD_TRACE))

    def test_non_strings_are_rejected_rather_than_coerced(self) -> None:
        for value in (None, 42, b"a" * 32, object()):
            with self.subTest(value=type(value).__name__):
                self.assertFalse(is_trace_id(value))
                self.assertFalse(is_span_id(value))

    def test_the_require_helpers_name_the_offending_field(self) -> None:
        with self.assertRaises(ValueError) as trace_error:
            require_trace_id("nope", "inbound.trace_id")
        self.assertIn("inbound.trace_id", str(trace_error.exception))
        with self.assertRaises(ValueError) as span_error:
            require_span_id("nope", "inbound.span_id")
        self.assertIn("inbound.span_id", str(span_error.exception))


class TraceContextTests(unittest.TestCase):
    def test_it_validates_its_members(self) -> None:
        self.assertEqual(TraceContext(trace_id=GOOD_TRACE).trace_id, GOOD_TRACE)
        with self.assertRaises(ValueError):
            TraceContext(trace_id=ZERO_TRACE)
        with self.assertRaises(ValueError):
            TraceContext(trace_id=GOOD_TRACE, span_id=ZERO_SPAN)

    def test_a_span_id_is_optional_but_must_be_valid_when_present(self) -> None:
        self.assertIsNone(TraceContext(trace_id=GOOD_TRACE).span_id)
        self.assertEqual(
            TraceContext(trace_id=GOOD_TRACE, span_id=GOOD_SPAN).span_id, GOOD_SPAN
        )
        with self.assertRaises(ValueError):
            TraceContext(trace_id=GOOD_TRACE, span_id="short")

    def test_trace_flags_must_be_one_hex_byte(self) -> None:
        self.assertEqual(TraceContext(trace_id=GOOD_TRACE).trace_flags, "01")
        for bad in ("", "1", "0x1", "zz", "001"):
            with self.subTest(flags=bad):
                with self.assertRaises(ValueError):
                    TraceContext(trace_id=GOOD_TRACE, trace_flags=bad)

    def test_sampled_out_flags_are_a_valid_value(self) -> None:
        # "00" means not sampled. It is a legitimate trace, not a malformed one.
        self.assertEqual(
            TraceContext(trace_id=GOOD_TRACE, trace_flags="00").trace_flags, "00"
        )


class AdaptationBridgeTests(unittest.TestCase):
    def _cross(self, correlation: TurnCorrelation) -> object:
        """Call the bridge, turning a raised exception into an assertable value.

        Without this the "must not raise" tests would report a violation as a
        unittest *error* rather than a failure -- and that
        matters: an error is not a rejection, it is an absence of result, and it can
        equally be caused by unrelated breakage. A check worth making is worth making
        as an assertion.
        """
        try:
            return correlation.as_trace_context()
        except Exception as exc:  # noqa: BLE001 - the point is to assert on it
            return f"raised {type(exc).__name__}: {exc}"

    def test_a_foreign_correlation_value_is_still_accepted(self) -> None:
        # The load-bearing non-change. Adaptation normalizes foreign dialects, so a
        # vendor correlation string is the case it exists to handle. Making this
        # strict would break adaptation of real protocols.
        correlation = TurnCorrelation(trace_id="urn:vendor:req-8842")
        self.assertEqual(correlation.trace_id, "urn:vendor:req-8842")

    def test_a_foreign_correlation_value_is_not_offered_as_a_trace(self) -> None:
        self.assertIsNone(self._cross(TurnCorrelation(trace_id="urn:vendor:req-8842")))

    def test_the_all_zero_sentinel_does_not_cross(self) -> None:
        self.assertIsNone(self._cross(TurnCorrelation(trace_id=ZERO_TRACE)))

    def test_an_absent_trace_id_crosses_as_none(self) -> None:
        self.assertIsNone(self._cross(TurnCorrelation()))

    def test_a_w3c_trace_id_crosses_into_observability(self) -> None:
        crossed = TurnCorrelation(trace_id=GOOD_TRACE).as_trace_context()
        self.assertEqual(crossed, TraceContext(trace_id=GOOD_TRACE))

    def test_what_crosses_is_accepted_by_observability_unchanged(self) -> None:
        # The whole point: whatever the bridge yields must be constructible by the
        # observing dimension without further negotiation.
        crossed = TurnCorrelation(trace_id=GOOD_TRACE).as_trace_context()
        assert crossed is not None
        self.assertIsInstance(crossed, ObservabilityTrace)
        self.assertEqual(
            ObservabilityTrace(
                trace_id=crossed.trace_id,
                span_id=crossed.span_id,
                trace_flags=crossed.trace_flags,
            ),
            crossed,
        )

    def test_the_bridge_never_raises_on_any_inbound_string(self) -> None:
        # An adapter must not be able to crash by faithfully reporting what arrived.
        for value in ("", "  ", "not-a-trace", ZERO_TRACE, GOOD_TRACE.upper(), "\x00"):
            with self.subTest(value=repr(value)):
                self.assertIsNone(self._cross(TurnCorrelation(trace_id=value)))

    def test_the_inbound_value_is_preserved_even_when_it_cannot_cross(self) -> None:
        # Echo and observation are separate questions; failing the second must not
        # destroy the answer to the first.
        correlation = TurnCorrelation(trace_id="urn:vendor:req-8842")
        self.assertIsNone(self._cross(correlation))
        self.assertEqual(correlation.trace_id, "urn:vendor:req-8842")


if __name__ == "__main__":
    unittest.main()
