"""Reference durable-storage provider: whole-unit JSON documents on a pluggable medium.

:class:`JsonStorage` implements ``DurableStorageProvider`` and ``GlobalSlotProvider``. Each
unit is one JSON document holding its version stamp, its tables and its global slot, kept
on a :class:`Medium`:

* :class:`MemoryMedium` keeps documents in a dictionary, for tests and single-process use;
* :class:`DirectoryMedium` keeps one file per unit in a directory and replaces it
  atomically (write a sibling file, flush it to disk, then rename over the original), so a
  crash leaves either the old document or the new one, never a torn one.

Every call reads and decodes the document afresh, so a snapshot never aliases the store,
and every write is a complete read-modify-write of one unit. Values are encoded with type
tags, so lists, tuples and objects round-trip exactly (``SPEC.md`` §6 relies on this for
the recovery journal: replay sees exactly what was written).

Opening a unit checks, in order: that the medium decodes (else ``MALFORMED_MEDIUM``), that
its version stamp matches (else ``VERSION_MISMATCH``, without touching the data), and that
no live handle already holds it (else ``ALREADY_OPEN``). The binding's recovery journal
(:mod:`harness_sdk.binding.journal`) stores its entries through this Protocol, so any
conforming provider can back it; this one is the reference.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Protocol, cast

from harness_sdk.substitution.durable_storage import (
    StorageError,
    StorageFailure,
    StorageSnapshot,
    StorageUnitDescriptor,
)
from harness_sdk.substitution.durable_storage.models import JsonValue


class Medium(Protocol):
    """Where unit documents live: opaque bytes by unit name."""

    def read(self, name: str) -> bytes | None:
        """The stored document for ``name``, or ``None`` if none was ever written."""
        ...

    def write(self, name: str, data: bytes) -> None:
        """Replace the document for ``name`` with ``data`` in one step."""
        ...


class MemoryMedium:
    """Documents held in process memory."""

    def __init__(self) -> None:
        self._documents: dict[str, bytes] = {}

    def read(self, name: str) -> bytes | None:
        return self._documents.get(name)

    def write(self, name: str, data: bytes) -> None:
        self._documents[name] = bytes(data)


class DirectoryMedium:
    """One ``<unit>.json`` file per unit in ``root``, replaced atomically on write.

    Unit names are constrained by the descriptor to characters safe in a file name, and
    record keys never reach the file system: they live inside the document.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, name: str) -> Path:
        return self._root / f"{name}.json"

    def read(self, name: str) -> bytes | None:
        try:
            return self._path(name).read_bytes()
        except FileNotFoundError:
            return None

    def write(self, name: str, data: bytes) -> None:
        target = self._path(name)
        staging = target.with_name(f".{target.name}.{os.getpid()}.partial")
        with open(staging, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, target)


_LIST, _TUPLE, _OBJECT = "l", "t", "o"


def _encode(value: object) -> object:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list):
        return {_LIST: [_encode(item) for item in value]}
    if isinstance(value, tuple):
        return {_TUPLE: [_encode(item) for item in value]}
    if isinstance(value, Mapping):
        encoded: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("stored objects must have string keys")
            encoded[key] = _encode(item)
        return {_OBJECT: encoded}
    raise TypeError(f"value of type {type(value).__name__} is not JSON-shaped")


def _decode(value: object) -> object:
    if not isinstance(value, dict):
        return value
    if len(value) != 1:
        raise ValueError("untagged object in stored document")
    ((tag, body),) = value.items()
    if tag == _LIST and isinstance(body, list):
        return [_decode(item) for item in body]
    if tag == _TUPLE and isinstance(body, list):
        return tuple(_decode(item) for item in body)
    if tag == _OBJECT and isinstance(body, dict):
        return {key: _decode(item) for key, item in body.items()}
    raise ValueError("unknown tag in stored document")


class _Document:
    __slots__ = ("global_value", "tables", "version")

    def __init__(
        self, version: int, tables: dict[str, dict[str, object]], global_value: object
    ) -> None:
        self.version = version
        self.tables = tables
        self.global_value = global_value

    def dump(self) -> bytes:
        body = {
            "version": self.version,
            "tables": {
                table: {key: _encode(value) for key, value in records.items()}
                for table, records in self.tables.items()
            },
            "global": _encode(self.global_value),
        }
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @classmethod
    def load(cls, data: bytes) -> _Document:
        body = json.loads(data.decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("document is not an object")
        version = body.get("version")
        tables = body.get("tables")
        if type(version) is not int or not isinstance(tables, dict):
            raise ValueError("document lacks a version stamp or tables")
        decoded: dict[str, dict[str, object]] = {}
        for table, records in tables.items():
            if not isinstance(records, dict):
                raise ValueError("table is not an object")
            decoded[table] = {key: _decode(value) for key, value in records.items()}
        return cls(version, decoded, _decode(body.get("global")))


class _CorruptionHook:
    """Overwrites a unit's document with bytes that do not decode (test support)."""

    def __init__(self, medium: Medium) -> None:
        self._medium = medium

    def add(self, name: str) -> None:
        self._medium.write(name, b"\x00 not a unit document")


class JsonStorage:
    """Reference ``DurableStorageProvider`` with the global-slot extension."""

    def __init__(self, medium: Medium | None = None) -> None:
        self._medium: Medium = medium if medium is not None else MemoryMedium()
        self._open: dict[str, StorageUnitDescriptor] = {}
        self._handles = 0
        self._corrupt = _CorruptionHook(self._medium)

    def corrupt(self, name: str) -> None:
        """Make unit ``name`` undecodable, to exercise ``MALFORMED_MEDIUM`` handling."""
        self._corrupt.add(name)

    def _read(self, name: str) -> _Document | None:
        data = self._medium.read(name)
        if data is None:
            return None
        try:
            return _Document.load(data)
        except (ValueError, UnicodeDecodeError) as exc:
            raise StorageError(StorageFailure.MALFORMED_MEDIUM, name) from exc

    def _descriptor(self, handle: str) -> StorageUnitDescriptor:
        descriptor = self._open.get(handle)
        if descriptor is None:
            raise StorageError(StorageFailure.CLOSED, handle)
        return descriptor

    def _document(self, descriptor: StorageUnitDescriptor) -> _Document:
        document = self._read(descriptor.name)
        if document is None:
            return _Document(descriptor.version, {}, None)
        return document

    @staticmethod
    def _require_table(descriptor: StorageUnitDescriptor, table: str) -> None:
        if not descriptor.declares_table(table):
            raise StorageError(StorageFailure.UNDECLARED_TABLE, table)

    async def open_unit(self, descriptor: StorageUnitDescriptor) -> str:
        """Open ``descriptor``'s unit, materialising it empty on first use."""
        document = self._read(descriptor.name)
        if document is not None and document.version != descriptor.version:
            raise StorageError(
                StorageFailure.VERSION_MISMATCH,
                f"medium holds v{document.version}, descriptor is v{descriptor.version}",
            )
        if any(open_unit.name == descriptor.name for open_unit in self._open.values()):
            raise StorageError(StorageFailure.ALREADY_OPEN, descriptor.name)
        if document is None:
            self._medium.write(descriptor.name, _Document(descriptor.version, {}, None).dump())
        self._handles += 1
        handle = f"{descriptor.name}#{self._handles}"
        self._open[handle] = descriptor
        return handle

    async def load_all(self, handle: str) -> StorageSnapshot:
        """A fresh, read-only copy of every record and the global slot."""
        document = self._document(self._descriptor(handle))
        tables = {
            table: MappingProxyType(cast(dict[str, JsonValue], records))
            for table, records in document.tables.items()
        }
        return StorageSnapshot(
            tables=MappingProxyType(tables),
            global_value=cast(JsonValue, document.global_value),
        )

    async def put_record(self, handle: str, table: str, key: str, value: JsonValue) -> None:
        """Write one record; the value must be JSON-shaped."""
        descriptor = self._descriptor(handle)
        self._require_table(descriptor, table)
        document = self._document(descriptor)
        document.tables.setdefault(table, {})[key] = value
        self._medium.write(descriptor.name, document.dump())

    async def delete_record(self, handle: str, table: str, key: str) -> None:
        """Remove one record; removing a missing key is a no-op."""
        descriptor = self._descriptor(handle)
        self._require_table(descriptor, table)
        document = self._document(descriptor)
        document.tables.get(table, {}).pop(key, None)
        self._medium.write(descriptor.name, document.dump())

    async def close_unit(self, handle: str) -> None:
        """Release a handle; closing twice is a no-op."""
        self._open.pop(handle, None)

    async def set_global(self, handle: str, value: JsonValue) -> None:
        """Write the unit's global slot, if its descriptor declares one."""
        descriptor = self._descriptor(handle)
        if not descriptor.has_global:
            raise StorageError(StorageFailure.GLOBAL_NOT_DECLARED, descriptor.name)
        document = self._document(descriptor)
        document.global_value = value
        self._medium.write(descriptor.name, document.dump())


__all__ = ["DirectoryMedium", "JsonStorage", "Medium", "MemoryMedium"]
