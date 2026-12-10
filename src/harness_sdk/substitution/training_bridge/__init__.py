"""Training bridge capability for durable learning episodes.

A training bridge joins exact model requests and outcomes, tool calls and
results, per-request usage, terminal state, and compaction observations into
one owned, versioned record. Continuation state and best-effort operational
snapshots do not provide the durable receipts, ordering, governance, or
terminal linkage required for training data.

This capability is substituted inside the agent loop because it must observe
live request and token state before those details are discarded or compacted.
It owns durable capture and dataset projection. External graders may attach
revisioned annotations only after an episode is sealed.

Normative contract
------------------

The language-neutral capability owns a durable, versioned learning episode.
The host opens an authorized episode before the first captured interaction,
records typed events with contiguous sequence receipts, seals the immutable
event stream with a terminal outcome, optionally writes revisioned annotations
computed elsewhere, and requests a bounded dataset projection. Open, append,
seal, and annotation writes are idempotent by their explicit keys. Reusing a
key with different content is a conflict. A sealed episode accepts no later
event; a failed seal is never represented as complete.

``RecordedMessage`` wraps the ratified
``harness_sdk/model/message.py:Message`` and does not create another role
or content model. A host-owned normalization boundary maps foreign ``tool`` to
canonical ``toolResult``, parses serialized tool arguments, preserves
call/result correlation, and rejects malformed arguments rather than replacing
them with an empty object. Invocation identity, timestamps, provider response
identity, reasoning disposition, replay lineage, and normalization diagnostics
live in typed sidecars outside ``Message.metadata``. The outbound
``harness_sdk/model/wire.py:to_wire`` projection is not a normalizer: it
drops images, thinking, tool calls/results, author, and metadata.

The event vocabulary distinguishes exact model requests, model outcomes, tool
invocations, tool outcomes, and read-only compaction observations. Model
requests reuse ``ModelReference`` and ``InvocationTarget`` from model selection
and ``ToolDefinition`` from context assembly. Compaction observations reuse
memory management's trigger and disposition; they never replace or commit
continuation state.

The ownership seams are strict:

* memory management owns canonical continuation snapshots, compaction, recall,
  and serving retention. Training capture may observe a committed compaction
  result but may not resume or rewrite it;
* observability owns live logs, metrics, traces, alerting, and diagnostics.
  A live interaction may be emitted to both seams, but the training copy is
  durable, ordered, versioned, governance-bound, and replay-oriented. The
  sibling observability design was in flight when this line was authored.
  Its subsequently landed
  observability design agrees that operational records
  may be content-free, sampled, and bounded while training episodes require
  explicit content policy, completeness, versioning, and learning retention;
* evaluation and reward remain deliberately outside the in-process provider,
  as documented by
  ``harness_sdk/substitution/evaluation_reward.py``. An external grader,
  preference builder, or reward function may supply ``TrainingAnnotation``;
  this provider stores it but never calculates a score, reward, preference, or
  training update.

Governance is resolved before capture. ``CapturePolicy`` carries an opaque
authorization reference, policy version, affirmative/negative capture
decision, consent or lawful-use scope labels, allowed export purposes,
redaction profile, and retention expiry. The provider rejects denied capture,
unapproved purposes, and expired export. The host privacy/records-management
owner remains responsible for collecting or revoking consent, resolving lawful
basis, performing redaction before provider invocation, and physically
deleting revoked/expired backing data. No concrete customer prompt, tenant
identifier, credential, or PII value is normative in this contract.

Python binding
--------------

This capability is a package: ``models`` carries the frozen dataclasses,
tuples, ``StrEnum`` classifications, and typed exceptions; ``protocol`` carries
the ``@runtime_checkable`` Protocol definitions. This module re-exports both in
full, so every existing import path (``harness_sdk.substitution.training_bridge.X``)
continues to resolve exactly as it did when this capability was one file.
``JsonValue``-shaped mappings carry provider options and externally defined
annotation payloads without ``Any``. The enclosed ``Message`` is mutable, so
providers must treat inputs as read-only and return fresh messages and content
blocks.

``TrainingBridgeProvider`` is a structural ``Protocol``. Implementations need
not inherit from it, and ``@runtime_checkable`` proves member presence only.
The conformance fixture additionally checks idempotent open/append/seal/write,
contiguous durable receipts, post-seal revisioned annotations, immutable event
order, model request/outcome pairing, governance enforcement, and export-loop
compatibility.

Coroutines, asynchronous iterators, dataclasses, tuples, exceptions, enum and
method spellings are Python choices. Another language may use promises,
records, tagged errors, and ordered collections while preserving the same
identity, lifecycle, ordering, governance, normalization, and failure rules.
"""

from __future__ import annotations

from harness_sdk.substitution.training_bridge.models import (
    CAPABILITY_TRAINING_BRIDGE,
    AnnotationConflictError,
    AnnotationKind,
    AnnotationProvenance,
    AnnotationReceipt,
    AnnotationSnapshot,
    AnnotationTarget,
    AnnotationWriteRequest,
    CaptureNotAuthorizedError,
    CapturePolicy,
    CompactionObservationEvent,
    EpisodeDescriptor,
    EpisodeEvent,
    EpisodeHandle,
    EpisodeNotFoundError,
    EpisodeOpenRequest,
    EpisodeOutcome,
    EpisodeOutcomeStatus,
    EpisodeReference,
    EpisodeScope,
    EpisodeSealedError,
    EpisodeSealReceipt,
    EpisodeSealRequest,
    EpisodeStateError,
    EpisodeTrainingRecord,
    EventReceipt,
    EventWriteRequest,
    ExportNotAuthorizedError,
    ExportSelection,
    ExportView,
    ExportWarning,
    FailureSummary,
    HarnessReference,
    MessageSidecar,
    ModelOutcomeEvent,
    ModelOutcomeStatus,
    ModelRequestEvent,
    ModelRequestParameters,
    ModelTrainingSample,
    ReasoningDisposition,
    RecordedEvent,
    RecordedMessage,
    RetentionExpiredError,
    SealConflictError,
    SequenceConflictError,
    TokenUsage,
    ToolInvocationEvent,
    ToolOutcomeEvent,
    ToolOutcomeStatus,
    TrainingAnnotation,
    TrainingBridgeError,
    TrainingExportRequest,
    TrainingRecord,
    TrainingSchema,
)
from harness_sdk.substitution.training_bridge.protocol import (
    TrainingAnnotationsProvider,
    TrainingBridgeProvider,
    TrainingExportProvider,
)

__all__ = [
    "CAPABILITY_TRAINING_BRIDGE",
    "AnnotationConflictError",
    "AnnotationKind",
    "AnnotationProvenance",
    "AnnotationReceipt",
    "AnnotationSnapshot",
    "AnnotationTarget",
    "AnnotationWriteRequest",
    "CaptureNotAuthorizedError",
    "CapturePolicy",
    "CompactionObservationEvent",
    "EpisodeDescriptor",
    "EpisodeEvent",
    "EpisodeHandle",
    "EpisodeNotFoundError",
    "EpisodeOpenRequest",
    "EpisodeOutcome",
    "EpisodeOutcomeStatus",
    "EpisodeReference",
    "EpisodeScope",
    "EpisodeSealReceipt",
    "EpisodeSealRequest",
    "EpisodeSealedError",
    "EpisodeStateError",
    "EpisodeTrainingRecord",
    "EventReceipt",
    "EventWriteRequest",
    "ExportNotAuthorizedError",
    "ExportSelection",
    "ExportView",
    "ExportWarning",
    "FailureSummary",
    "HarnessReference",
    "MessageSidecar",
    "ModelOutcomeEvent",
    "ModelOutcomeStatus",
    "ModelRequestEvent",
    "ModelRequestParameters",
    "ModelTrainingSample",
    "ReasoningDisposition",
    "RecordedEvent",
    "RecordedMessage",
    "RetentionExpiredError",
    "SealConflictError",
    "SequenceConflictError",
    "TokenUsage",
    "ToolInvocationEvent",
    "ToolOutcomeEvent",
    "ToolOutcomeStatus",
    "TrainingAnnotation",
    "TrainingAnnotationsProvider",
    "TrainingBridgeError",
    "TrainingBridgeProvider",
    "TrainingExportProvider",
    "TrainingExportRequest",
    "TrainingRecord",
    "TrainingSchema",
]
