"""Durable storage — non-conversational data that outlives every session.

This dimension answers "where does a harness put data that is not a conversation?"
Settings documents, job records, workspace metadata, arbitrary domain tables: none of
them belong to a session, all of them must survive one, and before this dimension there
was no seam to register a backend against.

WHY THIS IS NOT ``memory_management``
-------------------------------------

``memory_management`` owns conversation state, and every record it holds is scoped to a
session: ``SessionSnapshot``, ``CompactionArtifact``, lineage, recall. Its whole subject
is a history that grows within a run and must be compacted to stay affordable. A
settings document has no session id to attach to, is not compacted, and is read before
any conversation exists. Filing durable storage there would mean either inventing a
fake session for data that has none, or widening a dimension whose every operation
takes a session snapshot.

EVIDENCE
--------

This is the one item from the parked-capability sweep that survives the strict test:
**two or more independently-packaged implementations plus an implementer-facing
contract artefact.** The reference corpus holds a file-backed backend and a
SQL-backed backend held to identical semantics by a shared conformance suite that
"asserts every clause" of a normative contract document. That is this project's own
architecture, applied to a capability this project could not express.

Three neighbouring candidates were examined under the same test and **rejected**:
settings and job registries each have exactly one implementation, and web
search/fetch has four packages but no contract artefact. They are not modelled here,
and their absence is a verdict rather than an oversight.

SCOPE — KEY-VALUE ONLY, DELIBERATELY
------------------------------------

One data shape: named units holding named tables of opaque JSON records, plus an
optional singleton slot. No queries, no indices, no transactions across units, no
schema. Those are real capabilities and their absence is a limit, but a contract that
promised them would have to be satisfied by a JSON file, and it could not be.

RECOVERY JOURNALS
-----------------

A recovery journal -- the append-only record a host replays to resume a session after a
crash -- is a table whose keys come from ``journal_key`` and whose entries are read back
with ``journal_entries``. Nothing new is asked of a provider: O5 makes each entry durable
once its write resolves, O7 accepts the keys, and replacing an existing key makes a replay
that rewrites an entry idempotent. Order lives in the keys because O5 and O10 put it
nowhere else.

The sharpest term is O5 in ``protocol.py``: **each call is atomic and durable on
resolution, and calls are not ordered against one another.** Implementers read
"durable" and infer "serialized". They are independent properties, and a caller relying
on the inference gets a race that appears only under load.
"""

from __future__ import annotations

from harness_sdk.substitution.durable_storage.models import (
    CAPABILITY_DURABLE_STORAGE,
    JOURNAL_KEY_WIDTH,
    UNIT_NAME_PATTERN,
    JsonValue,
    StorageError,
    StorageFailure,
    StorageSnapshot,
    StorageUnitDescriptor,
    journal_entries,
    journal_key,
)
from harness_sdk.substitution.durable_storage.protocol import (
    DurableStorageProvider,
    GlobalSlotProvider,
)

__all__ = [
    "CAPABILITY_DURABLE_STORAGE",
    "JOURNAL_KEY_WIDTH",
    "UNIT_NAME_PATTERN",
    "DurableStorageProvider",
    "GlobalSlotProvider",
    "JsonValue",
    "StorageError",
    "StorageFailure",
    "StorageSnapshot",
    "StorageUnitDescriptor",
    "journal_entries",
    "journal_key",
]
