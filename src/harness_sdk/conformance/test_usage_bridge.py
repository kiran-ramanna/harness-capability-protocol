"""Conformance for the shared usage vocabulary and the bridge between the two dimensions.

``control_safety`` decides what a budget is. ``observability`` records what was spent.
Both had a complete answer and there was no conversion, so settling a grant against an
observation was left to whichever host wired them together -- and at that point what a
token means stops being this project's answer and becomes each host's.

These tests are about the seam, not about either dimension. The most valuable one is
:meth:`UsageBridgeTests.test_every_usage_field_reaches_the_shared_vocabulary`: it derives
its expectation from ``ModelUsage``'s fields rather than listing them, so adding a token
bucket and forgetting the bridge fails here instead of silently under-reporting spend
forever.
"""

# mypy: disable-error-code="arg-type,attr-defined,misc,no-any-return,no-redef"

from __future__ import annotations

import dataclasses
import unittest
from decimal import Decimal

from harness_sdk.common import usage
from harness_sdk.substitution import control_safety as cs
from harness_sdk.substitution import observability as ob


class SharedVocabularyTests(unittest.TestCase):
    """The promotion is only real if both dimensions use the same objects."""

    def test_control_safety_uses_the_promoted_records(self) -> None:
        """Identity, not equality.

        Two structurally identical dataclasses would let this test pass while a host
        still needed a converter between them, which is the exact problem the promotion
        exists to remove.
        """
        self.assertIs(cs.ResourceUnit, usage.UsageUnit)
        self.assertIs(cs.ResourceQuantity, usage.UsageQuantity)

    def test_an_observed_quantity_is_a_limit_quantity(self) -> None:
        """What observability emits is directly what admission consumes."""
        observed = ob.ModelUsage(input_tokens=10).quantities()[0]
        self.assertIsInstance(observed, cs.ResourceQuantity)
        limit = cs.ResourceLimit(
            limit_id="tokens",
            scope=list(cs.ResourceScope)[0],
            maximum=cs.ResourceQuantity(
                metric=observed.metric, amount=100, unit=observed.unit
            ),
        )
        self.assertEqual(limit.maximum.unit, observed.unit)

    def test_the_metric_names_are_distinct(self) -> None:
        names = [
            usage.METRIC_INPUT_TOKENS,
            usage.METRIC_OUTPUT_TOKENS,
            usage.METRIC_CACHE_READ_TOKENS,
            usage.METRIC_CACHE_WRITE_TOKENS,
            usage.METRIC_REASONING_TOKENS,
            usage.METRIC_REQUESTS,
            usage.METRIC_COST,
        ]
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertTrue(name.strip())


class UsageBridgeTests(unittest.TestCase):
    """``ModelUsage`` → shared quantities."""

    def _by_metric(self, model_usage: ob.ModelUsage) -> dict[str, usage.UsageQuantity]:
        return {q.metric: q for q in model_usage.quantities()}

    def test_every_usage_field_reaches_the_shared_vocabulary(self) -> None:
        """The drift guard, and the reason this module exists as a test rather than a doc.

        Derived from ``dataclasses.fields`` rather than a hand-written list. A new token
        bucket added to ``ModelUsage`` without a matching quantity would otherwise be
        invisible: the bridge would keep working, admission would keep settling, and the
        new bucket would simply never be counted against anyone's budget.
        """
        model_usage = ob.ModelUsage(
            input_tokens=1,
            output_tokens=2,
            cache_read_tokens=3,
            cache_write_tokens=4,
            reasoning_tokens=1,
            request_count=5,
        )
        field_names = {f.name for f in dataclasses.fields(ob.ModelUsage)}
        emitted = {q.metric for q in model_usage.quantities()}

        # `request_count` is the one deliberate rename: the metric is `requests`,
        # because a metric name says what is measured and not that it is a count.
        expected = (field_names - {"request_count"}) | {usage.METRIC_REQUESTS}
        self.assertEqual(
            emitted,
            expected,
            "a ModelUsage field has no quantity; it would never be billed",
        )

    def test_the_values_survive_the_crossing(self) -> None:
        model_usage = ob.ModelUsage(
            input_tokens=11,
            output_tokens=22,
            cache_read_tokens=33,
            cache_write_tokens=44,
            reasoning_tokens=7,
            request_count=3,
        )
        by_metric = self._by_metric(model_usage)
        self.assertEqual(by_metric[usage.METRIC_INPUT_TOKENS].amount, 11)
        self.assertEqual(by_metric[usage.METRIC_OUTPUT_TOKENS].amount, 22)
        self.assertEqual(by_metric[usage.METRIC_CACHE_READ_TOKENS].amount, 33)
        self.assertEqual(by_metric[usage.METRIC_CACHE_WRITE_TOKENS].amount, 44)
        self.assertEqual(by_metric[usage.METRIC_REASONING_TOKENS].amount, 7)
        self.assertEqual(by_metric[usage.METRIC_REQUESTS].amount, 3)

    def test_token_metrics_carry_the_token_unit_and_requests_do_not(self) -> None:
        """A request is not a token. Sharing a unit would make them summable."""
        by_metric = self._by_metric(ob.ModelUsage(input_tokens=1))
        for metric in usage.BILLABLE_TOKEN_METRICS | {usage.METRIC_REASONING_TOKENS}:
            with self.subTest(metric=metric):
                self.assertEqual(by_metric[metric].unit, usage.UsageUnit.TOKEN)
        self.assertEqual(by_metric[usage.METRIC_REQUESTS].unit, usage.UsageUnit.COUNT)

    def test_billable_tokens_sum_to_total_tokens(self) -> None:
        """The double-count trap, asserted rather than documented.

        ``reasoning_tokens`` is a subset of ``output_tokens``. A caller summing every
        ``TOKEN`` quantity over-counts every reasoning-model turn, and over-counted spend
        refuses work that was within budget. ``BILLABLE_TOKEN_METRICS`` is the filter
        that makes the sum right, and this pins it to ``total_tokens`` so the two cannot
        drift apart.
        """
        model_usage = ob.ModelUsage(
            input_tokens=100,
            output_tokens=50,
            cache_read_tokens=25,
            cache_write_tokens=5,
            reasoning_tokens=40,
        )
        billable = sum(
            q.amount
            for q in model_usage.quantities()
            if q.metric in usage.BILLABLE_TOKEN_METRICS
        )
        self.assertEqual(billable, model_usage.total_tokens)

        every_token = sum(
            q.amount
            for q in model_usage.quantities()
            if q.unit is usage.UsageUnit.TOKEN
        )
        self.assertGreater(
            every_token,
            billable,
            "if these were equal the double-count trap would not exist and "
            "BILLABLE_TOKEN_METRICS would be pointless -- the test would be vacuous",
        )

    def test_reasoning_tokens_are_reported_even_though_they_are_not_billable(self) -> None:
        """Excluded from the sum, not from the record.

        Dropping them would lose the one number a reasoning-aware budget needs.
        """
        self.assertNotIn(usage.METRIC_REASONING_TOKENS, usage.BILLABLE_TOKEN_METRICS)
        self.assertIn(
            usage.METRIC_REASONING_TOKENS,
            {q.metric for q in ob.ModelUsage(reasoning_tokens=0).quantities()},
        )


class CostBridgeTests(unittest.TestCase):
    """``CostObservation`` → shared quantity, and the money conversion under it."""

    def _actual(self, amount: str) -> ob.CostObservation:
        return ob.CostObservation(
            status=ob.CostStatus.ACTUAL,
            source=ob.CostSource.PROVIDER_API,
            amount=Decimal(amount),
            currency="USD",
        )

    def test_a_known_cost_crosses_as_micro_currency_units(self) -> None:
        quantity = self._actual("1.25").as_quantity()
        assert quantity is not None
        self.assertEqual(quantity.metric, usage.METRIC_COST)
        self.assertEqual(quantity.unit, usage.UsageUnit.MICRO_CURRENCY_UNIT)
        self.assertEqual(quantity.amount, 1_250_000)

    def test_an_unknown_cost_is_none_and_not_zero(self) -> None:
        """A cost nobody established is not a cost of nothing.

        Returning zero would let an unknown amount be spent for free, which is the whole
        reason ``CostStatus`` separates UNKNOWN from a known zero.
        """
        unknown = ob.CostObservation(
            status=ob.CostStatus.UNKNOWN, source=ob.CostSource.NONE
        )
        self.assertIsNone(unknown.as_quantity())

    def test_an_included_cost_is_a_known_zero(self) -> None:
        """And is therefore *not* None -- the distinction above cuts both ways."""
        included = ob.CostObservation(
            status=ob.CostStatus.INCLUDED,
            source=ob.CostSource.CONFIGURED,
            amount=Decimal("0"),
            currency="USD",
        )
        quantity = included.as_quantity()
        assert quantity is not None
        self.assertEqual(quantity.amount, 0)

    def test_conversion_never_under_reports(self) -> None:
        """The safety property the rounding direction exists for.

        Under-reported spend admits work that should have been refused, and the error
        compounds across a run. Over-reporting costs less than a millionth of a currency
        unit per conversion.
        """
        for raw in ("0.0000001", "0.9999999", "1.2345675", "3.14159265"):
            with self.subTest(amount=raw):
                amount = Decimal(raw)
                units = usage.to_micro_currency_units(amount)
                self.assertGreaterEqual(usage.from_micro_currency_units(units), amount)

    def test_conversion_is_exact_within_micro_precision(self) -> None:
        for raw in ("0", "0.000001", "1.5", "12.345678"):
            with self.subTest(amount=raw):
                amount = Decimal(raw)
                units = usage.to_micro_currency_units(amount)
                self.assertEqual(usage.from_micro_currency_units(units), amount)

    def test_a_sub_micro_amount_does_not_vanish(self) -> None:
        """Rounding *down* would make repeated tiny charges free."""
        self.assertEqual(usage.to_micro_currency_units(Decimal("0.0000004")), 1)

    def test_negative_and_non_finite_amounts_are_refused(self) -> None:
        for bad in (Decimal("-1"), Decimal("NaN"), Decimal("Infinity")):
            with self.subTest(amount=str(bad)):
                with self.assertRaises(ValueError):
                    usage.to_micro_currency_units(bad)
        with self.assertRaises(ValueError):
            usage.from_micro_currency_units(-1)

    def test_a_float_is_not_a_decimal(self) -> None:
        """Accepting a float here would reintroduce the imprecision the int scale
        exists to remove."""
        with self.assertRaises(ValueError):
            usage.to_micro_currency_units(1.25)

    def test_a_bool_is_not_an_integer(self) -> None:
        """``bool`` is a subclass of ``int`` in Python; ``True`` micro-units is a bug,
        not a quantity."""
        with self.assertRaises(ValueError):
            usage.from_micro_currency_units(True)
        with self.assertRaises(ValueError):
            usage.UsageQuantity(metric="m", amount=True, unit=usage.UsageUnit.TOKEN)


class UsageQuantityTests(unittest.TestCase):
    def test_a_quantity_must_be_named_non_negative_and_typed(self) -> None:
        for kwargs in (
            {"metric": "", "amount": 1, "unit": usage.UsageUnit.TOKEN},
            {"metric": "   ", "amount": 1, "unit": usage.UsageUnit.TOKEN},
            {"metric": "m", "amount": -1, "unit": usage.UsageUnit.TOKEN},
            {"metric": "m", "amount": 1, "unit": "token"},
        ):
            with self.subTest(**kwargs):
                with self.assertRaises(ValueError):
                    usage.UsageQuantity(**kwargs)

    def test_a_valid_quantity_is_frozen(self) -> None:
        quantity = usage.UsageQuantity("m", 1, usage.UsageUnit.TOKEN)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            quantity.amount = 2


if __name__ == "__main__":
    unittest.main()
