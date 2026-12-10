"""Protocol surface for the observability capability.

See the package docstring (``harness_sdk.substitution.observability``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.substitution.observability.models import (
    CloseRequest,
    CloseResult,
    FlushRequest,
    FlushResult,
    ObservationBatch,
    PublicationReceipt,
    ReplayPage,
    ReplayRequest,
)


@runtime_checkable
class ObservabilityProvider(Protocol):
    """Core observability contract: a host-selected destination for observations.

    Publishing observations *is* the dimension — a sink that cannot admit a record serves
    nothing. Provider lifecycle and retained replay are two independent capabilities a
    harness may provide in either combination, each declared as its own extension below.

    Replay is where the split earns its keep: it is a stronger guarantee than a
    destination, requiring a bounded retained window with explicit gap reporting, and most
    sinks will not offer it.
    """

    def publish(self, batch: ObservationBatch) -> PublicationReceipt:
        """Admit one ordered batch and return one disposition per observation.

        The provider preserves input order, does not mutate the batch, assigns
        monotonically increasing cursors to newly accepted records, and treats
        ``observation_id`` as idempotent for its lifetime. Backend failure is
        represented as an explicit drop or retained pending work rather than a
        backend exception changing the observed execution.

        Publication is the sole observation-admission boundary. Instrumentation
        may collect facts elsewhere, but adapters normalize them into typed
        records and route them through the selected provider.
        """
        ...


@runtime_checkable
class ObservabilityLifecycleProvider(ObservabilityProvider, Protocol):
    """Extension ``lifecycle``: drain and terminate one selected destination.

    Paired deliberately. Flush and close are two halves of provider lifecycle: a sink that
    can be drained but never terminated leaks the exporter it holds, and one that can be
    closed but never drained loses the records still queued at shutdown. A descriptor
    claiming only one of the two is therefore treated as not providing the extension at
    all.
    """

    def flush(self, request: FlushRequest) -> FlushResult:
        """Drain accepted records up to the requested deadline.

        The result distinguishes complete drain, partial drain, and timeout and
        reports exported, pending, and dropped counts without exposing an
        exporter or queue object.

        Flush operates on provider-owned pending work and honors the deadline
        without exposing backend-specific lifecycle objects.
        """
        ...

    def close(self, request: CloseRequest) -> CloseResult:
        """Stop admission, optionally drain, and release resources idempotently.

        The first close makes later publication raise ``ProviderClosedError``.
        Repeated close returns ``already_closed=True`` and never repeats an
        unsafe terminal transition.

        Close owns resource release for the selected destination. Global
        callbacks or exporters cannot substitute for provider lifecycle.
        """
        ...


@runtime_checkable
class ObservabilityReplayProvider(ObservabilityProvider, Protocol):
    """Extension ``replay``: a bounded retained window over admitted observations.

    Independent of lifecycle — a sink may drain and close without retaining anything, and
    an in-process ring buffer may replay without owning an exporter to drain. This is the
    stronger of the two guarantees: it obliges the provider to hold records after
    admitting them and to report retention loss explicitly, which most destinations will
    not offer.
    """

    def replay(self, request: ReplayRequest) -> ReplayPage:
        """Return retained observations strictly after the requested cursor.

        Records are strictly ascending and a retention loss is reported through
        ``ReplayGap``. A page is a snapshot; later publication cannot mutate or
        reorder it.

        Replay is production-safe operational history with cursor and gap
        semantics, not an unrestricted debug buffer or presentation stream.
        """
        ...
