"""The durable storage provider contract.

The normative obligations are stated here. Two of them are easy to read past and are
what this dimension mainly exists to pin down: **durability is per call, ordering is
not**, and **an opened unit must read as empty rather than as absent**.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.substitution.durable_storage.models import (
    JsonValue,
    StorageSnapshot,
    StorageUnitDescriptor,
)


@runtime_checkable
class DurableStorageProvider(Protocol):
    """Durable, non-conversational key-value storage.

    This is not session history. ``memory_management`` owns conversation state --
    snapshots, compaction, lineage, recall -- and every record it holds is scoped to a
    session. Settings documents, job records and arbitrary domain data have no session,
    outlive every session, and must survive a harness that never starts a conversation
    at all.

    NORMATIVE OBLIGATIONS
    ---------------------

    **O1 -- An opened unit reads as empty, never as absent.** ``open_unit`` creates the
    unit when the medium holds no trace of it. Materialization may be deferred to the
    first write, but :meth:`load_all` must immediately serve the empty shape. A caller
    must never have to distinguish "new" from "empty"; if it did, every reader would
    grow the same branch and they would not agree.

    **O2 -- A version mismatch is refused, never reconciled.** A medium already stamped
    with a version differing from the descriptor's fails with ``VERSION_MISMATCH``.
    Reinterpreting another version's bytes loses data without reporting it, which is
    the one failure a storage layer must never have.

    **O3 -- An unparseable medium is refused as such.** ``MALFORMED_MEDIUM``, distinct
    from a version mismatch: one is someone else's valid data, the other is nobody's.
    They want different operator responses.

    **O4 -- Opening the same unit twice without closing is refused.** ``ALREADY_OPEN``.
    Two live handles to one medium have no defined write ordering between them, so
    permitting it would silently make O5 unprovable.

    **O5 -- Each call is atomic and durable on resolution; calls are NOT ordered
    against each other.** This pair is the contract's sharpest edge. Once a write
    resolves, a crash and re-open observes it. But a provider does *not* serialize
    concurrent writes -- ordering is the caller's responsibility, and a caller that
    issues two overlapping writes to one key has not been promised which wins.
    Implementers read "durable" and infer "serialized"; they are independent, and a
    caller relying on the inference gets a race that only appears under load.

    **O6 -- Values are opaque.** No schema, no validation, no events, no domain
    meaning. A provider that inspects a value has made itself a second authority on a
    shape it does not own.

    **O7 -- Any string is a valid record key.** Keys never reach file paths. Unit and
    table names do, and are constrained accordingly. A provider that maps keys onto
    file names and so rejects ``"a/b"`` or a 300-character key is not conforming.

    **O8 -- Writes to undeclared tables are refused.** ``UNDECLARED_TABLE``. The
    descriptor's table list is the contract; a provider that accepts anything makes
    the declaration decorative and lets a typo become a silent data loss.

    **O9 -- Deletes are idempotent, closes are idempotent, and calls after close are
    refused with ``CLOSED``.** Deleting a missing key is a no-op, not an error: the
    caller's intent -- that the key not be present -- is satisfied.

    **O10 -- Snapshot iteration order is unspecified.** A caller that needs order, such as
    a recovery journal, encodes it in the keys (``journal_key``) and reads it back sorted
    (``journal_entries``). A provider is not required to preserve insertion order, and a
    caller that relies on one it happens to preserve gets a replay that reorders on the
    next backend.
    """

    async def open_unit(self, descriptor: StorageUnitDescriptor) -> str:
        """Open or create the unit, returning an opaque handle.

        Refuses with ``VERSION_MISMATCH`` (O2), ``MALFORMED_MEDIUM`` (O3) or
        ``ALREADY_OPEN`` (O4).
        """
        ...

    async def load_all(self, handle: str) -> StorageSnapshot:
        """Every record and the global slot, as one consistent read.

        Serves the empty shape for a unit that has never been written (O1).
        """
        ...

    async def put_record(
        self, handle: str, table: str, key: str, value: JsonValue
    ) -> None:
        """Upsert one record durably. An existing key is replaced.

        Durable on resolution, not ordered against other calls (O5).
        """
        ...

    async def delete_record(self, handle: str, table: str, key: str) -> None:
        """Delete one record durably. A missing key is a no-op (O9)."""
        ...

    async def close_unit(self, handle: str) -> None:
        """Drain in-flight writes and release the unit. Idempotent (O9)."""
        ...


@runtime_checkable
class GlobalSlotProvider(DurableStorageProvider, Protocol):
    """Extension ``global_slot``: one unnamed singleton value per unit.

    An extension rather than core because a backend serving only tabular records is
    complete and useful, and because the descriptor -- not the provider -- decides
    whether a given unit has a global at all.
    """

    async def set_global(self, handle: str, value: JsonValue) -> None:
        """Write the unit's singleton durably.

        Refuses with ``GLOBAL_NOT_DECLARED`` when the descriptor did not declare one.
        Silently accepting the write would produce a value that :meth:`load_all` is
        under no obligation to return.
        """
        ...
