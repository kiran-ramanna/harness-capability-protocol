"""Memory management — session history, compaction, and durable recall.

This capability owns replacement history, summaries, reloadable offload
references, lineage, and cross-turn compaction state: values that survive the
request and become what a later turn reloads. A cache capability is transport
and does not serve this dimension.

This module defines ``CAPABILITY_MEMORY = "memory"`` and its data model and
binding. It reuses
``harness_sdk/model/message.py:Message``. A host-owned adapter normalizes
foreign rows, dictionaries, and harness-native messages to fresh
``HistoryEntry`` records before provider invocation; provider serialization is
the reverse side of that boundary. Durable entry identity, revision, lineage,
and save time stay in memory records rather than being placed in
``Message.metadata``.

Compaction ownership follows the continuation-artifact test. Memory owns
replacement history, summaries, reloadable offload references, lineage, and
cross-turn compaction state because those values can survive the request and
become what a later turn reloads. Context assembly receives the resulting
normalized history and may return only a request-local projection
(``harness_sdk/substitution/context_assembly.py:
ContextAssemblyProvider``). Assembly token estimates, provider-observed input
tokens, and context-length rejection may cross into ``TokenPressure``; an
``AssemblyResult`` never crosses back into persistence as canonical history.

Normative contract
------------------

A logical session may span storage segments. One atomic ``SessionSnapshot``
contains the active lineage, ordered normalized history, schema-versioned
continuation payload, compaction state, opaque revision, durability, and save
time. Loading returns one fresh snapshot or no snapshot. Saving commits the
whole state, checks an optional expected revision, and reports the achieved
durability and new revision. Missing, corrupt, conflicting, and insufficiently
durable state remain distinguishable.

Pressure assessment is revision-bound and prefers observed input tokens over
an estimate. Compaction returns an explicit not-needed, compacted, or
no-reduction result. A compacted replacement preserves the logical session,
valid message order, complete tool-call/result structure, active work, a recent
tail, and every reloadable offload reference. The replacement becomes durable
only through ``save_session``. Request-local rendering, truncation, omission,
and tool-schema budgeting remain outside this capability.

Stable user-profile bootstrap and query-ranked recall are separate operations.
Search preserves available identifiers, scores, categories, confidence,
durability, corpus, location, source, and provenance. An optional logical
session is a visibility constraint; user-global memory may still be returned,
but session-scoped material invisible to that session may not be returned.
Empty profile and search results are successful outcomes.

Retention applies declared age, count, or storage-budget bounds. Active and
explicitly protected sessions survive. Removing an ancestor repairs or
detaches surviving lineage and reports the change; shared artifacts survive
until their final reference is removed.

All provider inputs and nested containers are read-only. Results contain fresh
``Message`` and content-block objects. Tuple order is semantic. Identifiers are
non-empty and unique in their stated scope. Failures never silently turn
malformed state into a fresh session, transient persistence into durable
success, or backend recall failure into an empty result.

Python binding
--------------

This capability is a package: ``models`` carries the frozen dataclasses,
tuples, ``StrEnum`` classifications, typed exceptions, and the ``JsonValue``
type alias; ``protocol`` carries the ``@runtime_checkable`` Protocol
definitions. This module re-exports both in full, so every existing import
path (``harness_sdk.substitution.memory_management.X``)
continues to resolve exactly as it did when this capability was one file.
``@dataclass(frozen=True)`` records and tuples express immutable record
boundaries; ``StrEnum`` values express normative classifications; and
``JsonValue`` gives continuation payloads a JSON-compatible shape without
``Any``. The enclosed ratified ``Message`` remains mutable, so deep
non-mutation is a behavioral provider obligation.

``MemoryManagementProvider`` is a structural ``Protocol``. Implementations
need not inherit from it. ``@runtime_checkable`` checks member presence only;
the conformance fixture checks atomic fresh load/save, revision conflicts,
observed-token precedence, reloadable compaction, structured recall, protected
retention, and rejection of request-only compaction and protection-blind
retention adapters.

``async def``, tuple, dataclass, exception, enum, module, and method names are
Python binding choices. Another language may use equivalent records, ordered
collections, futures, and tagged errors. The record fields, normalization
boundary, ownership split, atomicity, durability, revision, compaction,
visibility, retention, and failure semantics are normative.
"""

from __future__ import annotations

from harness_sdk.substitution.memory_management.http_binding import (
    CAPABILITIES_ROUTE,
    ERROR_CODES,
    ROUTES,
    VERSION_FIELD,
    WIRE_VERSION,
    MemoryServiceCapabilities,
    MemoryWireError,
    decode_capabilities,
    decode_error,
    encode_capabilities,
    encode_error,
    route_for,
)
from harness_sdk.substitution.memory_management.models import (
    CAPABILITY_MEMORY,
    CompactionArtifact,
    CompactionAssessment,
    CompactionAssessmentRequest,
    CompactionDisposition,
    CompactionError,
    CompactionPolicy,
    CompactionRequest,
    CompactionResult,
    CompactionState,
    CompactionTrigger,
    ContinuationState,
    HistoryEntry,
    JsonValue,
    LearningRecallRequest,
    LearningRecallResult,
    LearningWriteRequest,
    LearningWriteResult,
    LineageRepair,
    MemoryManagementError,
    MemorySearchHit,
    MemorySearchRequest,
    MemorySearchResult,
    PrunedSession,
    RecallError,
    RetentionCause,
    RetentionError,
    RetentionSweepRequest,
    RetentionSweepResult,
    SessionConflictError,
    SessionLineage,
    SessionLoadRequest,
    SessionLoadResult,
    SessionPersistenceError,
    SessionReference,
    SessionRetentionPolicy,
    SessionSaveRequest,
    SessionSaveResult,
    SessionSnapshot,
    SessionState,
    SessionStateError,
    SnapshotDurability,
    TokenCountSource,
    TokenPressure,
    UserMemoryScope,
    UserProfile,
    UserProfileRequest,
    UserProfileResult,
)
from harness_sdk.substitution.memory_management.protocol import (
    CONTRACT_VERSION,
    MemoryCompactionProvider,
    MemoryLearningsProvider,
    MemoryManagementProvider,
    MemoryRecallProvider,
    MemoryRetentionProvider,
)

# The optional API binding. Re-exported for reach, but note what is *not* happening
# here: no name below is required by any obligation in this package, nothing above
# imports them, and a provider that never speaks a wire never touches this code. See
# `wire.py`'s docstring for why an additive binding is not a contract change.
from harness_sdk.substitution.memory_management.remote import (
    MemoryServiceEndpoint,
    MemoryTransport,
    RemoteMemoryProvider,
    dispatch,
    supported_operations,
)

__all__ = [
    "CAPABILITIES_ROUTE",
    "CAPABILITY_MEMORY",
    "ERROR_CODES",
    "ROUTES",
    "VERSION_FIELD",
    "WIRE_VERSION",
    "CONTRACT_VERSION",
    "CompactionArtifact",
    "CompactionAssessment",
    "CompactionAssessmentRequest",
    "CompactionDisposition",
    "CompactionError",
    "CompactionPolicy",
    "CompactionRequest",
    "CompactionResult",
    "CompactionState",
    "CompactionTrigger",
    "ContinuationState",
    "HistoryEntry",
    "JsonValue",
    "LearningRecallRequest",
    "LearningRecallResult",
    "LearningWriteRequest",
    "LearningWriteResult",
    "LineageRepair",
    "MemoryCompactionProvider",
    "MemoryLearningsProvider",
    "MemoryManagementError",
    "MemoryManagementProvider",
    "MemoryRecallProvider",
    "MemoryRetentionProvider",
    "MemorySearchHit",
    "MemorySearchRequest",
    "MemorySearchResult",
    "MemoryServiceEndpoint",
    "MemoryTransport",
    "MemoryServiceCapabilities",
    "MemoryWireError",
    "PrunedSession",
    "RecallError",
    "RemoteMemoryProvider",
    "RetentionCause",
    "RetentionError",
    "RetentionSweepRequest",
    "RetentionSweepResult",
    "SessionConflictError",
    "SessionLineage",
    "SessionLoadRequest",
    "SessionLoadResult",
    "SessionPersistenceError",
    "SessionReference",
    "SessionRetentionPolicy",
    "SessionSaveRequest",
    "SessionSaveResult",
    "SessionSnapshot",
    "SessionState",
    "SessionStateError",
    "SnapshotDurability",
    "TokenCountSource",
    "TokenPressure",
    "UserMemoryScope",
    "UserProfile",
    "UserProfileRequest",
    "UserProfileResult",
    "dispatch",
    "decode_capabilities",
    "decode_error",
    "encode_capabilities",
    "encode_error",
    "route_for",
    "supported_operations",
]
