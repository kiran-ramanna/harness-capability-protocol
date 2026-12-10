"""Counting what a turn consumed, in one vocabulary rather than two.

``substitution.control_safety`` and ``substitution.observability`` both already answer
"how much did this cost", and they answered it differently. Admission held
``ResourceQuantity(metric, amount, unit)`` -- a named integer in a portable unit, with
``TOKEN`` and ``MICRO_CURRENCY_UNIT`` among the units. Observability held
``ModelUsage``, five typed token fields, and ``CostObservation``, a ``Decimal`` amount
with a currency.

Neither is wrong. What was wrong is that **nothing converted between them**, so a grant
that budgeted 100,000 tokens could not be settled against an observation reporting
``input_tokens`` and ``output_tokens``, and a budget denominated in micro-currency units
could not be compared to a cost carrying a ``Decimal``. Two dimensions had each built a
complete answer to the same question and a host wiring them together had to invent the
bridge -- which is the point at which the meaning of "a token" stops being this project's
and starts being each host's.

This module is the bridge, and it is deliberately thin: the units, the record, the metric
names both sides agree to use, and the currency scale. It defines no policy. Deciding
what a budget *is* remains ``control_safety``'s, and deciding what was observed remains
``observability``'s.

Direction of dependency: dimensions import this. This imports no dimension. That is what
keeps it a shared vocabulary rather than a third opinion.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum

__all__ = [
    "METRIC_CACHE_READ_TOKENS",
    "METRIC_CACHE_WRITE_TOKENS",
    "METRIC_COST",
    "METRIC_INPUT_TOKENS",
    "METRIC_OUTPUT_TOKENS",
    "METRIC_REASONING_TOKENS",
    "METRIC_REQUESTS",
    "MICRO_CURRENCY_SCALE",
    "BILLABLE_TOKEN_METRICS",
    "UsageQuantity",
    "UsageUnit",
    "from_micro_currency_units",
    "to_micro_currency_units",
]


class UsageUnit(StrEnum):
    """Portable unit for a usage or limit quantity.

    ``MICRO_CURRENCY_UNIT`` exists so money can be an ``int``. A budget compared with
    floating point, or with a currency-dependent number of decimal places, gets the
    comparison wrong somewhere; a fixed scale gets it wrong nowhere and pushes the
    rounding decision to one documented place -- :func:`to_micro_currency_units`.
    """

    COUNT = "count"
    TOKEN = "token"
    MILLISECOND = "millisecond"
    BYTE = "byte"
    MICRO_CURRENCY_UNIT = "micro_currency_unit"


#: Canonical metric names. Both dimensions use these, which is the entire point: a
#: shared record whose ``metric`` field is free text is not a shared vocabulary, it is
#: a shared container for two private ones.
METRIC_INPUT_TOKENS = "input_tokens"
METRIC_OUTPUT_TOKENS = "output_tokens"
METRIC_CACHE_READ_TOKENS = "cache_read_tokens"
METRIC_CACHE_WRITE_TOKENS = "cache_write_tokens"
METRIC_REASONING_TOKENS = "reasoning_tokens"
METRIC_REQUESTS = "requests"
METRIC_COST = "cost"

#: The token metrics that may be summed. **Reasoning tokens are excluded, and that is
#: the load-bearing part of this module.** Reasoning tokens are a *subset* of output
#: tokens, not a sixth bucket beside them, so a consumer that sums every ``TOKEN``
#: quantity it is handed over-counts every reasoning-model turn. The failure is silent
#: and it is in the direction of refusing work that was within budget.
BILLABLE_TOKEN_METRICS = frozenset(
    {
        METRIC_INPUT_TOKENS,
        METRIC_OUTPUT_TOKENS,
        METRIC_CACHE_READ_TOKENS,
        METRIC_CACHE_WRITE_TOKENS,
    }
)

#: Micro-currency units per whole currency unit.
MICRO_CURRENCY_SCALE = 1_000_000


@dataclass(frozen=True)
class UsageQuantity:
    """Named non-negative amount in one portable unit."""

    metric: str
    amount: int
    unit: UsageUnit

    def __post_init__(self) -> None:
        # Widened to `object` first, following `CostObservation.__post_init__`: these
        # are runtime guards against callers that are not type-checked, and mypy would
        # otherwise call the check redundant on the strength of the annotation.
        metric: object = self.metric
        if not isinstance(metric, str) or not metric.strip():
            raise ValueError("metric must be a non-empty string")
        # `type(...) is not int` rather than `isinstance`: `bool` is an `int` subclass,
        # and `UsageQuantity(metric="cost", amount=True, ...)` is a bug, not one unit.
        if type(self.amount) is not int:
            raise ValueError("amount must be an integer")
        if self.amount < 0:
            raise ValueError("amount must be non-negative")
        if not isinstance(self.unit, UsageUnit):
            raise ValueError("unit must be a UsageUnit")


def to_micro_currency_units(amount: Decimal) -> int:
    """Convert a currency amount to whole micro-currency units.

    **Rounds up.** Not a neutral choice, and not reversible: it is made once, here,
    rather than independently by every host wiring a budget to an observation.

    An admission decision compares spend against a ceiling. Rounding a fractional
    micro-unit *down* under-reports spend, and under-reported spend admits work that
    should have been refused -- the error compounds across a run and it always
    compounds in the unsafe direction. Rounding up over-reports by less than one
    millionth of a currency unit per conversion, and errs toward refusing work that was
    marginally affordable. Between an error that lets a budget be exceeded and one that
    stops slightly short of it, only the second is safe to make silently.
    """
    value: object = amount
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("amount must be a finite Decimal")
    if amount < 0:
        raise ValueError("amount must be non-negative")
    scaled = (amount * MICRO_CURRENCY_SCALE).to_integral_value(rounding=ROUND_CEILING)
    return int(scaled)


def from_micro_currency_units(units: int) -> Decimal:
    """Convert whole micro-currency units back to a currency amount.

    Exact. The lossy direction is :func:`to_micro_currency_units`, and it is lossy on
    purpose; this one must not add a second place where money changes value.
    """
    if type(units) is not int:
        raise ValueError("units must be an integer")
    if units < 0:
        raise ValueError("units must be non-negative")
    return Decimal(units) / Decimal(MICRO_CURRENCY_SCALE)
