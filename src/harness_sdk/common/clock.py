"""The injected clock. Originates here — there is no counterpart in the origin harness.

The origin reads the wall clock inline wherever it needs it (``time.time()`` straight into
its runtime context's session start time, for instance), so there is no clock abstraction to
migrate and this module carries **no** ``MIGRATED_FROM`` record. It is marked *originates here*
because inventing a citation would send the next reader to a symbol that
does not do what the citation claims.

Why a clock is a shared primitive rather than a per-dimension detail
--------------------------------------------------------------------
The contracts express instants **two different ways**, and both appear across several dimensions:

* timezone-aware ``datetime`` — ``PublicationReceipt.completed_at``, ``SpanObservation.started_at``,
  ``RetentionWindow.retention_expires_at``, ``ModelAttempt.submitted_at`` …
* epoch milliseconds as ``int`` — ``SessionSnapshot.saved_at_ms``, ``PressureSignal.now_ms`` …

A provider that needs both and reads the wall clock twice gets **two different instants**, and the
resulting record can claim it was saved before it started. That is not hypothetical bookkeeping
pedantry: a receipt whose ``completed_at`` precedes its own ``saved_at_ms`` is unfalsifiable from
the outside, so nothing downstream can detect it. Hence :func:`to_ms` — a caller that already
holds a ``datetime`` **derives** the millisecond form from it rather than re-reading the clock.

**Aware, always, and UTC.** The contracts reject naive datetimes — ``_require_aware`` raises
"must be timezone-aware" — so a clock that could return a naive value would push a validation
failure into every provider that used it. :class:`SystemClock` cannot: it reads
``datetime.now(UTC)``.

Injected rather than imported, for the same reason as everything else here: a provider that reads
the wall clock directly cannot be tested without sleeping or monkeypatching global state, and
0.3's fakes are explicitly still the right tool for the *host* side of a seam. A clock is the
purest example of one.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

__all__ = ["Clock", "FixedClock", "SystemClock", "system_clock", "to_ms"]


def to_ms(moment: datetime) -> int:
    """Epoch milliseconds for ``moment``. Truncates toward the past.

    **Use this instead of a second clock read** whenever a record needs both forms of the same
    instant — that is the whole reason it is public.

    Truncation rather than rounding is deliberate: rounding can produce a millisecond value that
    is *later* than the ``datetime`` it was derived from, so a pair of fields describing one
    instant would disagree about their order. Truncating keeps ``to_ms`` monotonic with respect to
    its input, which is the property callers actually depend on.

    Raises ``ValueError`` on a naive datetime rather than assuming a zone. Guessing UTC here would
    silently shift every timestamp by the local offset, and the contracts reject naive values
    anyway — failing at the conversion gives a better error than failing three frames later inside
    a dataclass validator.
    """
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(
            f"{moment!r} is naive; to_ms will not guess a timezone. The contracts require "
            "aware datetimes, so the value is wrong before it reaches here."
        )
    return int(moment.timestamp() * 1000)


@runtime_checkable
class Clock(Protocol):
    """A source of the current instant, in both forms the contracts ask for."""

    def now(self) -> datetime:
        """The current instant as a timezone-aware UTC ``datetime``."""
        ...

    def now_ms(self) -> int:
        """The current instant as epoch milliseconds."""
        ...


class SystemClock:
    """The real clock. One instance is stateless and safe to share."""

    __slots__ = ()

    def now(self) -> datetime:
        return datetime.now(UTC)

    def now_ms(self) -> int:
        return to_ms(self.now())


def system_clock() -> Clock:
    """The clock a composition root passes in production.

    A function rather than a module-level singleton so that a test which needs to prove a provider
    *uses* its injected clock cannot accidentally compare against a shared instance and pass.
    """
    return SystemClock()


class FixedClock:
    """A clock that does not move unless told to. For tests, and only for tests.

    Both projections come from the same stored instant, so :meth:`now` and :meth:`now_ms` cannot
    disagree — which makes this usable to *prove* a provider derived one from the other rather
    than reading twice.

    Not a ``Mock``: a mock returns whatever it was told and would satisfy a provider that read the
    clock five times, which is one of the behaviours worth catching.
    """

    __slots__ = ("_moment",)

    def __init__(self, moment: datetime | None = None) -> None:
        """``moment`` must be aware; the default is a fixed, obviously-artificial instant."""
        chosen = moment if moment is not None else datetime(2026, 1, 1, tzinfo=UTC)
        if chosen.tzinfo is None or chosen.utcoffset() is None:
            raise ValueError("FixedClock requires a timezone-aware datetime")
        self._moment = chosen

    def now(self) -> datetime:
        return self._moment

    def now_ms(self) -> int:
        return to_ms(self._moment)

    def advance(self, delta: timedelta) -> None:
        """Move the clock forward. Refuses to go backwards.

        A test that needs time to move usually needs it to move *forward*; a negative delta is
        far more likely to be an argument-order mistake than an intent to simulate a clock
        stepping back. A test that genuinely wants that can construct a new ``FixedClock``, which
        makes the intent visible at the call site.
        """
        if delta < timedelta(0):
            raise ValueError(
                "FixedClock.advance does not move backwards; construct a new FixedClock if "
                "that is genuinely what the test needs."
            )
        self._moment = self._moment + delta
