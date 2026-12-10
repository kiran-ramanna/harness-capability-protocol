"""W3C trace values, in one place, for the two dimensions that carry them.

``substitution.observability`` owned ``TraceContext`` -- ``trace_id`` / ``span_id`` /
``trace_flags``, each validated against the W3C trace-context formats: 32 and 16 hex
digits respectively, neither all-zero, flags a single hex byte.
``adaptation.protocol_adaptation`` owned ``TurnCorrelation.trace_id``, a bare
``str | None`` with no validation at all.

So a trace id could survive adaptation -- whose entire stated job is that "stable
inbound identities must survive every outbound frame" -- and then be **rejected** by
the dimension that exists to observe it. Verified: ``TurnCorrelation`` accepts both
``"not-a-trace-id"`` and the all-zero sentinel that W3C reserves as invalid.

WHAT THIS MODULE DOES NOT CHANGE
--------------------------------
Trace context is still **not** part of ``ExecutionIdentity``, and this module does not
make it so. That decision is recorded in ``common/identity.py`` ("what is deliberately
not here") and restated in ``observability``: a trace begins and ends inside one
request, a sampled-out trace has no values at all, and folding it into the join key
would make every dimension carry tracing. All of that still holds.

The decision this module *does* make is narrower and does not conflict with it: **of
the dimensions that already carry a trace, the format is agreed once.** A dimension
that does not trace is unaffected, exactly as it is unaffected by ``common.usage``.

WHY ADAPTATION IS NOT SIMPLY MADE STRICT
----------------------------------------
It would be wrong to validate ``TurnCorrelation.trace_id`` outright. That dimension
normalizes *foreign* protocol dialects, and a caller speaking a dialect that
correlates with a UUID or an opaque vendor string is not malformed -- it is the case
adaptation exists to handle. Rejecting it would break the adaptation of real
protocols in the name of tidiness.

Instead the two meanings are separated. The inbound value is preserved verbatim for
echo, and :meth:`TurnCorrelation.as_trace_context` answers the *different* question --
"is this something observability can use?" -- with ``None`` rather than an exception
when the answer is no. This follows ``CostObservation.as_quantity``: a value that
cannot be expressed in the shared vocabulary crosses as ``None``, not as a guess and
not as a crash.

Direction of dependency: dimensions import this. This imports no dimension.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = [
    "TRACE_FLAGS_PATTERN",
    "SPAN_ID_PATTERN",
    "TRACE_ID_PATTERN",
    "TraceContext",
    "is_span_id",
    "is_trace_id",
    "require_span_id",
    "require_trace_id",
]

TRACE_ID_PATTERN = re.compile(r"[0-9a-f]{32}")
SPAN_ID_PATTERN = re.compile(r"[0-9a-f]{16}")
TRACE_FLAGS_PATTERN = re.compile(r"[0-9a-f]{2}")


def is_trace_id(value: object) -> bool:
    """Whether ``value`` is a usable W3C trace id.

    All-zero is excluded because W3C reserves it as the explicitly-invalid value. A
    caller that propagates it is propagating "no trace", and silently accepting it
    produces spans that join nothing.
    """
    return (
        isinstance(value, str)
        and TRACE_ID_PATTERN.fullmatch(value) is not None
        and int(value, 16) != 0
    )


def is_span_id(value: object) -> bool:
    """Whether ``value`` is a usable W3C span id. All-zero excluded, as above."""
    return (
        isinstance(value, str)
        and SPAN_ID_PATTERN.fullmatch(value) is not None
        and int(value, 16) != 0
    )


def require_trace_id(value: object, name: str) -> None:
    if not is_trace_id(value):
        raise ValueError(f"{name} must be a non-zero W3C trace id")


def require_span_id(value: object, name: str) -> None:
    if not is_span_id(value):
        raise ValueError(f"{name} must be a non-zero W3C span id")


def _require_optional_span_id(value: str | None, name: str) -> None:
    if value is not None:
        require_span_id(value, name)


@dataclass(frozen=True, slots=True)
class TraceContext:
    """W3C trace propagation values for one span of work.

    Promoted from ``observability``, which is still where the *meaning* of an
    observation lives; this record is only the format both sides must agree on.
    """

    trace_id: str
    span_id: str | None = None
    trace_flags: str = "01"

    def __post_init__(self) -> None:
        require_trace_id(self.trace_id, "trace_id")
        _require_optional_span_id(self.span_id, "span_id")
        trace_flags: object = self.trace_flags
        if (
            not isinstance(trace_flags, str)
            or TRACE_FLAGS_PATTERN.fullmatch(trace_flags) is None
        ):
            raise ValueError("trace_flags must be a W3C trace-flags byte")
