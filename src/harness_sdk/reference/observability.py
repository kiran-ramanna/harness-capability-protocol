"""Reference observability provider: an in-memory, hash-chained recorder.

:class:`ChainedRecorder` implements ``ObservabilityProvider``,
``ObservabilityLifecycleProvider`` and ``ObservabilityReplayProvider``:

* every accepted observation is admitted as a :class:`RecordedObservation` chained to its
  predecessor with :func:`chain_record`, so a replayed page verifies with
  :func:`verify_record_chain` (``SPEC.md`` §5, [R-1] to [R-3]);
* a re-published observation id is reported as ``DUPLICATE`` with its original cursor and
  is not admitted twice (``SPEC.md`` [R-7]);
* with a ``retention_capacity`` the oldest records are dropped, and a replay that asks for
  records before the oldest one kept reports a :class:`ReplayGap` instead of silently
  starting later (``SPEC.md`` [R-6]);
* :attr:`ChainedRecorder.head_digest` is the latest digest, which a reader can keep apart
  from the records and pass as ``expected_head`` to detect a truncated page ([R-4]).

Observations are deep-copied on admission, so a caller mutating its own objects afterwards
cannot change the record. Recording has no shadow mode: in shadow mode the binding still
records, and marks the record as shadow (``SPEC.md`` [R-9]).
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import UTC, datetime

from harness_sdk.substitution.observability import (
    GENESIS_DIGEST,
    CloseRequest,
    CloseResult,
    FlushRequest,
    FlushResult,
    FlushStatus,
    ObservationBatch,
    ObservationCursor,
    ProviderClosedError,
    PublicationDisposition,
    PublicationReceipt,
    PublicationStatus,
    RecordedObservation,
    ReplayGap,
    ReplayPage,
    ReplayRequest,
    chain_record,
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class ChainedRecorder:
    """In-memory hash-chained observation recorder with optional bounded retention."""

    def __init__(
        self,
        *,
        retention_capacity: int | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if retention_capacity is not None and (
            type(retention_capacity) is not int or retention_capacity <= 0
        ):
            raise ValueError("retention_capacity must be a positive integer or None")
        self._retention_capacity = retention_capacity
        self._clock = clock
        self._records: list[RecordedObservation] = []
        self._cursor_by_id: dict[str, ObservationCursor] = {}
        self._next_sequence = 0
        self._pending = 0
        self._closed = False
        self._head_digest = GENESIS_DIGEST

    @property
    def head_digest(self) -> str:
        """The digest of the latest admitted record, or the genesis digest when empty."""
        return self._head_digest

    @property
    def closed(self) -> bool:
        """Whether :meth:`close` has been called."""
        return self._closed

    @property
    def records(self) -> tuple[RecordedObservation, ...]:
        """The records currently retained, oldest first."""
        return tuple(self._records)

    def publish(self, batch: ObservationBatch) -> PublicationReceipt:
        """Admit each new observation, chained to the previous record."""
        if self._closed:
            raise ProviderClosedError("observability provider is closed")
        dispositions: list[PublicationDisposition] = []
        for observation in batch.observations:
            existing = self._cursor_by_id.get(observation.observation_id)
            if existing is not None:
                dispositions.append(
                    PublicationDisposition(
                        observation_id=observation.observation_id,
                        status=PublicationStatus.DUPLICATE,
                        cursor=existing,
                    )
                )
                continue
            self._next_sequence += 1
            cursor = ObservationCursor(sequence=self._next_sequence)
            admitted = chain_record(
                cursor, copy.deepcopy(observation), self._clock(), self._head_digest
            )
            assert admitted.digest is not None
            self._head_digest = admitted.digest
            self._records.append(admitted)
            if self._retention_capacity is not None:
                del self._records[: max(0, len(self._records) - self._retention_capacity)]
            self._cursor_by_id[observation.observation_id] = cursor
            self._pending += 1
            dispositions.append(
                PublicationDisposition(
                    observation_id=observation.observation_id,
                    status=PublicationStatus.ACCEPTED,
                    cursor=cursor,
                )
            )
        return PublicationReceipt(
            batch_id=batch.batch_id,
            dispositions=tuple(dispositions),
            completed_at=self._clock(),
        )

    def replay(self, request: ReplayRequest) -> ReplayPage:
        """Return retained records after ``request.after``, reporting any retention gap."""
        after_sequence = request.after.sequence if request.after is not None else 0
        oldest = self._records[0].cursor if self._records else None
        gap = None
        if oldest is not None and after_sequence < oldest.sequence - 1:
            gap = ReplayGap(requested_after=request.after, oldest_available=oldest)
        candidates = [item for item in self._records if item.cursor.sequence > after_sequence]
        selected = tuple(candidates[: request.limit])
        return ReplayPage(
            records=selected,
            next_cursor=selected[-1].cursor if selected else request.after,
            oldest_available=oldest,
            gap=gap,
            end_of_stream=len(candidates) <= request.limit,
        )

    def _through(self) -> ObservationCursor | None:
        return ObservationCursor(sequence=self._next_sequence) if self._next_sequence else None

    def flush(self, request: FlushRequest) -> FlushResult:
        """Everything is held in memory, so a flush always drains."""
        exported = self._pending
        self._pending = 0
        return FlushResult(
            status=FlushStatus.DRAINED,
            completed_at=self._clock(),
            exported_count=exported,
            pending_count=0,
            dropped_count=0,
            through=self._through(),
        )

    def close(self, request: CloseRequest) -> CloseResult:
        """Close the recorder, draining first when asked; closing twice is reported."""
        already_closed = self._closed
        if request.drain and not already_closed:
            flush = self.flush(FlushRequest(deadline=request.deadline))
        else:
            flush = FlushResult(
                status=FlushStatus.PARTIAL if self._pending else FlushStatus.DRAINED,
                completed_at=self._clock(),
                exported_count=0,
                pending_count=self._pending,
                dropped_count=0,
                through=self._through(),
            )
        self._closed = True
        return CloseResult(completed_at=self._clock(), already_closed=already_closed, flush=flush)


__all__ = ["ChainedRecorder"]
