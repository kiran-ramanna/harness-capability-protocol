"""Operational observations, provider lifecycle, and bounded replay.

This capability owns a host-selected destination for immutable, content-safe
operational observations. It consumes live trace, timing, usage, cost, and run
state inside the agent loop. Substitution occurs in process rather than
through a remote call that would export transient execution state.

A provider admits ordered batches, returns a disposition and cursor for every
record, retains a bounded replay window with explicit gaps, flushes pending
records, and closes idempotently. The baseline schema contains no prompt,
response, conversation message, tool input or output, header, endpoint,
credential, or customer identifier.

``ObservationScope`` embeds ``ExecutionIdentity``, whose ``tenant_id`` is
required. Tenant identity is a typed, validated, structural scope member and
remains forbidden as a free-form attribute or metric-dimension key.
``_FORBIDDEN_ATTRIBUTE_KEYS`` enforces that separation.

Model-call observations reuse ``ModelReference`` and ``AttemptOutcome`` from
``harness_sdk/substitution/model_selection.py``. ``ModelPricing`` remains
the pre-selection rate schedule; ``CostObservation`` is the actual,
estimated, included, or unknown charge associated with observed usage.
``OutcomeReceipt`` acknowledges model-availability mutation, while
``PublicationReceipt`` acknowledges telemetry admission. Publication never
selects a model or changes availability.

Operational observation is also distinct from training capture. This schema
permits bounded retention, sampling, and explicit drops and deliberately
excludes trajectory content. Durable, versioned, contentful episode capture is
owned by the sibling training-bridge dimension. A live interaction may be
emitted to both seams, distinguished by guarantee rather than by event:
operational records may be sampled, bounded, and content-free, while training
episodes require explicit content policy, completeness, versioning, and
learning retention.

This module defines ``CAPABILITY_OBSERVABILITY = "observability"`` and the
versioned observation schema.

Normative contract
------------------

The language-neutral model, invariants, and lifecycle are specified in this
docstring and in ``SPEC.md``. Operational observations remain
content-safe, ordered, explicitly admitted, and isolated from model-selection
mutation and training retention.

Retained records may be hash-chained. ``RecordedObservation`` carries optional
``digest`` and ``previous_digest`` fields; ``chain`` defines their canonical
form and ``verify_record_chain`` checks a replayed page for alteration,
removal or reordering. Unchained records remain valid and make no integrity
claim.

Python binding
--------------

This capability is a package: ``models`` carries the frozen dataclasses,
tuples, ``StrEnum`` classifications, and typed exceptions; ``protocol`` carries
the ``@runtime_checkable`` Protocol definitions. This module re-exports both in
full, so every existing import path (``harness_sdk.substitution.observability.X``)
continues to resolve exactly as it did when this capability was one file.
``Decimal``, timezone-aware ``datetime``, PEP 695 aliases, and structural
``Protocol`` typing remain binding choices, not normative cross-language
requirements.
"""

from __future__ import annotations

from harness_sdk.substitution.model_selection import AttemptOutcome, ModelReference
from harness_sdk.substitution.observability.chain import (
    GENESIS_DIGEST,
    ChainVerification,
    canonical_bytes,
    chain_record,
    record_digest,
    verify_record_chain,
)
from harness_sdk.substitution.observability.models import (
    CAPABILITY_OBSERVABILITY,
    OBSERVATION_SCHEMA_VERSION,
    AttributeValue,
    CloseRequest,
    CloseResult,
    CostObservation,
    CostSource,
    CostStatus,
    DropReason,
    EventObservation,
    FlushRequest,
    FlushResult,
    FlushStatus,
    LogObservation,
    LogSeverity,
    MetricDimension,
    MetricKind,
    MetricSample,
    ModelCallObservation,
    ModelUsage,
    ObservabilityError,
    Observation,
    ObservationAttribute,
    ObservationBatch,
    ObservationCursor,
    ObservationKind,
    ObservationPayload,
    ObservationScope,
    ProviderClosedError,
    PublicationDisposition,
    PublicationReceipt,
    PublicationStatus,
    RecordedObservation,
    ReplayGap,
    ReplayPage,
    ReplayRequest,
    SpanKind,
    SpanObservation,
    SpanStatus,
    TraceContext,
)
from harness_sdk.substitution.observability.protocol import (
    ObservabilityLifecycleProvider,
    ObservabilityProvider,
    ObservabilityReplayProvider,
)

__all__ = [
    "GENESIS_DIGEST",
    "ChainVerification",
    "CAPABILITY_OBSERVABILITY",
    "OBSERVATION_SCHEMA_VERSION",
    "AttemptOutcome",
    "AttributeValue",
    "CloseRequest",
    "CloseResult",
    "CostObservation",
    "CostSource",
    "CostStatus",
    "DropReason",
    "EventObservation",
    "FlushRequest",
    "FlushResult",
    "FlushStatus",
    "LogObservation",
    "LogSeverity",
    "MetricDimension",
    "MetricKind",
    "MetricSample",
    "ModelCallObservation",
    "ModelReference",
    "ModelUsage",
    "Observation",
    "ObservationAttribute",
    "ObservationBatch",
    "ObservationCursor",
    "ObservationKind",
    "ObservationPayload",
    "ObservationScope",
    "ObservabilityError",
    "ObservabilityLifecycleProvider",
    "ObservabilityProvider",
    "ObservabilityReplayProvider",
    "ProviderClosedError",
    "PublicationDisposition",
    "PublicationReceipt",
    "PublicationStatus",
    "RecordedObservation",
    "ReplayGap",
    "ReplayPage",
    "ReplayRequest",
    "SpanKind",
    "SpanObservation",
    "SpanStatus",
    "TraceContext",
    "canonical_bytes",
    "chain_record",
    "record_digest",
    "verify_record_chain",
]
