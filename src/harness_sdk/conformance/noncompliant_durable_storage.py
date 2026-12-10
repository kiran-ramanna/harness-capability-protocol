"""Deliberately non-compliant storage backends, for proving the fixture discriminates.

Convention 4 of ``README.md``. Each subclasses the compliant
``ReferenceStorageAdapter`` and overrides **exactly one** hook, so a failing obligation
is evidence about that one rule rather than about a broken adapter. The hooks exist on
the reference adapter for this reason -- the rules are held as separately overridable
methods precisely so a red case can drop one without disturbing the others.

Every one of these is a *plausible* implementation, which is the argument for the
contract existing at all:

- ``MigratesOnVersionMismatch`` is what a helpful backend author writes. Reading old
  bytes under a new version looks like a convenience and is silent data loss.
- ``ReportsNewUnitsAsAbsent`` is the natural shape if you back a unit with a file and
  return what the filesystem told you. It pushes a "does it exist yet" branch into
  every reader, and they will not all get it right.
- ``AllowsConcurrentHandles`` is what you get when nobody asked what two open handles
  to one medium should mean. Nothing rejects it and the races start under load.
- ``AcceptsUndeclaredTables`` makes the descriptor's table list decorative, so a typo
  becomes a table nobody reads.
- ``RejectsAwkwardKeys`` is the direct consequence of storing each record as a file
  named after its key -- entirely reasonable until a key contains a slash.
- ``ErrorsOnMissingDelete`` treats "already absent" as a failure, which is defensible
  right up until two callers race to clean up the same key.
- ``SilentlyAcceptsUndeclaredGlobal`` is what happens when the descriptor flag is
  treated as advice.
- ``LeaksTheStoreThroughSnapshots`` is the fastest possible ``load_all``. It also lets
  a reader mutate the store by accident.

None of them looks like a bug in review, and every one of them is caught here.
"""

from __future__ import annotations

from typing import Any

from harness_sdk.conformance.test_durable_storage import ReferenceStorageAdapter
from harness_sdk.substitution.durable_storage import (
    StorageError,
    StorageFailure,
    StorageSnapshot,
    StorageUnitDescriptor,
)

__all__ = [
    "AcceptsUndeclaredTables",
    "AllowsConcurrentHandles",
    "ErrorsOnMissingDelete",
    "LeaksTheStoreThroughSnapshots",
    "MigratesOnVersionMismatch",
    "RejectsAwkwardKeys",
    "ReportsNewUnitsAsAbsent",
    "SilentlyAcceptsUndeclaredGlobal",
]


class MigratesOnVersionMismatch(ReferenceStorageAdapter):
    """VIOLATES O2 by reinterpreting another version's bytes instead of refusing."""

    violates = frozenset(
        {
            "test_a_version_mismatch_is_refused_not_reconciled",
            # Reinterpreting the medium restamps it, so the original data is gone by
            # the time anyone reopens at the right version. One violation, two
            # obligations -- which is why the blast radius is declared, not counted.
            "test_a_version_mismatch_does_not_destroy_the_stored_data",
        }
    )

    def _stamp(self, descriptor: StorageUnitDescriptor) -> None:
        medium = self._media.get(descriptor.name)
        if medium is not None and medium["version"] != descriptor.version:
            medium["version"] = descriptor.version
            medium["tables"] = {}


class ReportsNewUnitsAsAbsent(ReferenceStorageAdapter):
    """VIOLATES O1 by making a caller distinguish "new" from "empty"."""

    violates = frozenset(
        {
            "test_a_new_unit_reads_as_empty_not_absent",
        }
    )

    async def load_all(self, handle: str) -> StorageSnapshot:
        descriptor = self._guard_open_handle(handle)
        medium = self._media[descriptor.name]
        if not medium["tables"] and medium["global"] is None:
            raise StorageError(StorageFailure.MALFORMED_MEDIUM, "not materialized")
        return await super().load_all(handle)


class AllowsConcurrentHandles(ReferenceStorageAdapter):
    """VIOLATES O4 by handing out a second live handle to one medium."""

    violates = frozenset(
        {
            "test_opening_the_same_unit_twice_is_refused",
        }
    )

    def _guard_reopen(self, descriptor: StorageUnitDescriptor) -> None:
        return None


class AcceptsUndeclaredTables(ReferenceStorageAdapter):
    """VIOLATES O8 by making the descriptor's table list decorative."""

    violates = frozenset(
        {
            "test_a_write_to_an_undeclared_table_is_refused",
            "test_a_delete_from_an_undeclared_table_is_refused",
        }
    )

    def _guard_table(self, descriptor: StorageUnitDescriptor, table: str) -> None:
        return None


class RejectsAwkwardKeys(ReferenceStorageAdapter):
    """VIOLATES O7 by constraining record keys as if they were file names."""

    violates = frozenset(
        {
            "test_any_string_is_a_valid_record_key",
        }
    )

    async def put_record(self, handle: str, table: str, key: str, value: Any) -> None:
        if not key or "/" in key or len(key) > 128:
            raise StorageError(StorageFailure.UNDECLARED_TABLE, f"unsafe key {key!r}")
        await super().put_record(handle, table, key, value)


class ErrorsOnMissingDelete(ReferenceStorageAdapter):
    """VIOLATES O9 by treating an already-absent key as a failure."""

    # Declared as one test after checking: `test_an_empty_unit_and_an_emptied_unit_
    # read_alike` deletes a key that is present, so this override never fires there.
    # The first draft claimed both and was wrong -- which is the whole reason the
    # blast radius is asserted for equality rather than for being non-empty.
    violates = frozenset({"test_deleting_a_missing_key_is_a_no_op"})

    async def delete_record(self, handle: str, table: str, key: str) -> None:
        descriptor = self._guard_open_handle(handle)
        self._guard_table(descriptor, table)
        records = self._media[descriptor.name]["tables"].get(table, {})
        if key not in records:
            raise StorageError(StorageFailure.UNDECLARED_TABLE, f"no such key {key!r}")
        del records[key]


class SilentlyAcceptsUndeclaredGlobal(ReferenceStorageAdapter):
    """VIOLATES the global-slot extension by writing a value nobody must return."""

    violates = frozenset(
        {
            "test_a_global_write_to_a_unit_without_one_is_refused",
        }
    )

    async def set_global(self, handle: str, value: Any) -> None:
        descriptor = self._guard_open_handle(handle)
        self._media[descriptor.name]["global"] = value


class LeaksTheStoreThroughSnapshots(ReferenceStorageAdapter):
    """VIOLATES O5's atomicity by handing a reader the live medium."""

    violates = frozenset(
        {
            "test_a_snapshot_does_not_alias_the_store",
        }
    )

    async def load_all(self, handle: str) -> StorageSnapshot:
        descriptor = self._guard_open_handle(handle)
        medium = self._media[descriptor.name]
        return StorageSnapshot(
            tables=medium["tables"], global_value=medium["global"]
        )
