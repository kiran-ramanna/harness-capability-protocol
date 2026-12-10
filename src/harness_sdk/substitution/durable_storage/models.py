"""Records for durable, non-conversational key-value storage.

AUTHORED DESIGN. Reconciled from an observed backend contract that already holds two
independently-packaged implementations to identical semantics via a shared conformance
suite. This module defines the neutral records and depends on no implementation.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeAlias

JsonValue: TypeAlias = (
    "None | bool | int | float | str"
    " | Mapping[str, JsonValue]"
    " | tuple[JsonValue, ...]"
)

#: Unit and table names become file-name and SQL-identifier segments on real media, so
#: they are constrained to what is safe in both **without escaping**. Record keys are
#: deliberately *not* constrained by this: see :class:`StorageUnitDescriptor`.
UNIT_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]*")

#: The capability value a host declares to serve this dimension. Its own value rather
#: than an extension of ``memory``: a harness may serve conversation state completely
#: and still have nowhere to put a settings document.
CAPABILITY_DURABLE_STORAGE = "durable_storage"


class StorageFailure(StrEnum):
    """Why a storage operation was refused.

    A closed set, because a caller must be able to tell "this medium holds another
    version's data" from "this medium is corrupt" from "you have a bug". Those want
    three different responses -- migrate, restore, fix the caller -- and one opaque
    error collapses them into a retry loop.
    """

    VERSION_MISMATCH = "version_mismatch"
    MALFORMED_MEDIUM = "malformed_medium"
    ALREADY_OPEN = "already_open"
    CLOSED = "closed"
    UNDECLARED_TABLE = "undeclared_table"
    GLOBAL_NOT_DECLARED = "global_not_declared"


class StorageError(Exception):
    """A refused storage operation, carrying which refusal it was."""

    def __init__(self, reason: StorageFailure, detail: str = "") -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason.value}: {detail}" if detail else reason.value)


def _require_unit_name(value: object, label: str) -> None:
    name: object = value
    if not isinstance(name, str) or UNIT_NAME_PATTERN.fullmatch(name) is None:
        raise ValueError(
            f"{label} must match {UNIT_NAME_PATTERN.pattern!r}; "
            "unit and table names become file and SQL identifier segments"
        )


@dataclass(frozen=True)
class StorageUnitDescriptor:
    """Static identity and shape of one unit, declared before it is opened.

    ``version`` is stamped on the medium at first materialization. Opening a medium
    already stamped with a *different* version fails with
    :attr:`StorageFailure.VERSION_MISMATCH` rather than migrating or overwriting -- a
    store that silently reinterprets another version's bytes is a store that loses data
    without reporting it.

    ``tables`` is declared up front so a write to an undeclared table is a caller bug
    caught at the seam, rather than a table quietly created by one backend and rejected
    by the next.

    Note the asymmetry between names and keys. It is a real distinction, not fussiness:
    unit and table names reach file paths and SQL identifiers, so they are constrained;
    record **keys never do**, so any string is a valid key. A backend that cannot store
    an arbitrary key -- because it maps keys onto file names -- is not conforming.
    """

    name: str
    version: int
    tables: tuple[str, ...] = ()
    has_global: bool = False

    def __post_init__(self) -> None:
        _require_unit_name(self.name, "StorageUnitDescriptor.name")
        version: object = self.version
        if type(version) is not int or version < 0:
            raise ValueError(
                "StorageUnitDescriptor.version must be a non-negative integer"
            )
        tables: object = self.tables
        if not isinstance(tables, tuple):
            raise ValueError("StorageUnitDescriptor.tables must be a tuple")
        for table in self.tables:
            _require_unit_name(table, "StorageUnitDescriptor.tables entry")
        if len(set(self.tables)) != len(self.tables):
            raise ValueError("StorageUnitDescriptor.tables must not repeat a name")
        has_global: object = self.has_global
        if not isinstance(has_global, bool):
            raise ValueError("StorageUnitDescriptor.has_global must be a bool")

    def declares_table(self, table: str) -> bool:
        """Whether ``table`` was declared. Writes to anything else are caller bugs."""
        return table in self.tables


@dataclass(frozen=True)
class StorageSnapshot:
    """Every record in a unit, plus the global slot, as one consistent read.

    ``global_value`` is ``None`` both when the slot was never written and when the
    descriptor declared none. The ambiguity is deliberate and bounded: the descriptor
    is the authority on whether a global exists, so a reader that needs to tell the two
    apart already holds the answer. A sentinel here would put a second, disagreeable
    authority on the same question.
    """

    tables: Mapping[str, Mapping[str, JsonValue]] = field(default_factory=dict)
    global_value: JsonValue = None

    def records(self, table: str) -> Mapping[str, JsonValue]:
        """The records of ``table``, or an empty mapping when it holds none.

        An unwritten table and an empty table are the same thing to a reader, which is
        why opening a unit must serve the empty shape immediately rather than reporting
        that nothing has been materialized yet.
        """
        return self.tables.get(table, {})


#: Digits in a journal key. Twenty holds any unsigned 64-bit sequence number.
JOURNAL_KEY_WIDTH = 20
_JOURNAL_KEY_PATTERN = re.compile(rf"[0-9]{{{JOURNAL_KEY_WIDTH}}}")


def journal_key(sequence: int) -> str:
    """The record key for entry ``sequence`` of an append-only journal table.

    Calls are not ordered against each other (O5) and a snapshot's iteration order is
    unspecified, so a journal cannot rely on either for order. It carries its order in its
    keys instead: fixed-width decimal, so key order and sequence order agree. Writing the
    same sequence twice replaces the entry, which is what makes replaying a journal after a
    crash idempotent.
    """
    value: object = sequence
    if type(value) is not int or sequence < 0 or sequence >= 10**JOURNAL_KEY_WIDTH:
        raise ValueError(
            f"journal sequence must be an integer in [0, 10**{JOURNAL_KEY_WIDTH})"
        )
    return f"{sequence:0{JOURNAL_KEY_WIDTH}d}"


def journal_entries(
    snapshot: StorageSnapshot, table: str
) -> tuple[tuple[int, JsonValue], ...]:
    """The entries of journal ``table`` in ascending sequence order.

    A key that is not a journal key is refused rather than skipped: a journal table that
    holds something else has been written by something that does not know it is a journal,
    and skipping its records would replay a history with holes in it.
    """
    entries: list[tuple[int, JsonValue]] = []
    for key, value in snapshot.records(table).items():
        if _JOURNAL_KEY_PATTERN.fullmatch(key) is None:
            raise ValueError(f"{table!r} holds a key that is not a journal key: {key!r}")
        entries.append((int(key), value))
    entries.sort(key=lambda entry: entry[0])
    return tuple(entries)
