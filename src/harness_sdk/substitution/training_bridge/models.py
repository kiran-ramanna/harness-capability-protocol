"""Data models for the training-bridge capability.

See the package docstring (``harness_sdk.substitution.training_bridge``)
for the normative contract. This module holds the capability constant, validators,
closed classifications, typed exceptions, and immutable records the protocol operates
on; it defines no ``Protocol``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from math import isfinite
from typing import TypeAlias

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.model.message import (
    ROLE_TOOL_RESULT,
    Message,
    ToolResultBlock,
)
from harness_sdk.substitution.context_assembly import (
    JsonValue,
    NormalizationDiagnostic,
    ToolDefinition,
)
from harness_sdk.substitution.memory_management import (
    CompactionDisposition,
    CompactionTrigger,
)
from harness_sdk.substitution.model_selection import (
    InvocationTarget,
    ModelReference,
)

CAPABILITY_TRAINING_BRIDGE = "training_bridge"


def _require_text(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty")


def _require_optional_text(value: str | None, name: str) -> None:
    if value is not None:
        _require_text(value, name)


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _require_non_negative(value: int | None, name: str) -> None:
    if value is not None and value < 0:
        raise ValueError(f"{name} must be non-negative")


def _require_positive(value: int, name: str) -> None:
    if value <= 0:
        raise ValueError(f"{name} must be positive")


def _require_unique_texts(values: tuple[str, ...], name: str) -> None:
    for value in values:
        _require_text(value, name)
    if len(values) != len(set(values)):
        raise ValueError(f"{name} values must be unique")


class ReasoningDisposition(StrEnum):
    """Treatment of reasoning content at the authorized capture boundary."""

    PRESENT = "present"
    REDACTED = "redacted"
    OMITTED = "omitted"
    NOT_APPLICABLE = "not_applicable"


class ModelOutcomeStatus(StrEnum):
    """Terminal state of one model invocation."""

    COMPLETED = "completed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


class ToolOutcomeStatus(StrEnum):
    """Terminal state of one tool invocation."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    DENIED = "denied"
    CANCELLED = "cancelled"


class EpisodeOutcomeStatus(StrEnum):
    """Terminal state of a complete learning episode."""

    COMPLETED = "completed"
    PARTIAL = "partial"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


class AnnotationKind(StrEnum):
    """Externally computed annotation carried without evaluating it."""

    SCORE = "score"
    REWARD = "reward"
    PREFERENCE = "preference"
    LABEL = "label"
    CRITIQUE = "critique"


class ExportView(StrEnum):
    """Dataset-facing projection of a sealed episode."""

    EPISODE = "episode"
    MODEL_SAMPLE = "model_sample"


class TrainingBridgeError(RuntimeError):
    """Base failure for episode capture, annotation, and export."""


class CaptureNotAuthorizedError(TrainingBridgeError):
    """The host governance decision does not authorize capture."""


class EpisodeNotFoundError(TrainingBridgeError):
    """The referenced episode does not exist."""


class EpisodeStateError(TrainingBridgeError):
    """The requested transition is invalid for the episode lifecycle."""


class EpisodeSealedError(EpisodeStateError):
    """An event append was attempted after the episode was sealed."""


class SequenceConflictError(EpisodeStateError):
    """Expected sequence or event idempotency conflicts with durable state."""


class SealConflictError(EpisodeStateError):
    """A sealed episode received a different terminal outcome."""


class AnnotationConflictError(EpisodeStateError):
    """Annotation revision or idempotency conflicts with durable state."""


class ExportNotAuthorizedError(TrainingBridgeError):
    """The requested export purpose is outside the capture authorization."""


class RetentionExpiredError(TrainingBridgeError):
    """The episode is past its authorized retention expiry."""


@dataclass(frozen=True, slots=True)
class TrainingSchema:
    """Named schema and positive version for capture or dataset records."""

    schema_id: str
    version: int

    def __post_init__(self) -> None:
        _require_text(self.schema_id, "schema_id")
        _require_positive(self.version, "version")


@dataclass(frozen=True, slots=True)
class HarnessReference:
    """Non-secret harness identity that produced one episode.

    NOTE: a shared ``HarnessReference`` now exists at
    ``harness_sdk/common/resolution.py``, promoted out of this module for descriptors
    and resolutions. The two are duplicated deliberately for now: the shared one requires
    ``version``, this one leaves it optional, so collapsing them is a contract change and
    not a mechanical de-duplication. It is left for a separate task.
    """

    name: str
    version: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.name, "name")
        _require_optional_text(self.version, "version")


@dataclass(frozen=True, slots=True)
class EpisodeScope:
    """Opaque host-resolved run identity without customer content.

    Identity is embedded rather than restated. ``session_id`` and ``agent_id`` remain
    readable as properties, so every existing reader keeps working and only construction
    sites moved. They are read-only by consequence: nothing can set a session id on a scope
    independently of the identity it belongs to, which is the invariant the change exists
    to establish.

    ``source_run_id`` and ``task_id`` are **retained, not folded into identity**. The
    identity inventory recorded their mapping to the reference harness's
    ``execution_plan_id`` and ``task_id`` as *unconfirmed*, and folding an unconfirmed
    mapping into the join key would make every correlation depend on a guess. They stay
    here until someone confirms the semantics.

    ``parent_episode_id`` also stays — it is this dimension's own concept, naming the
    episode a continuation or replay descends from, and no other dimension has it.
    """

    identity: ExecutionIdentity
    source_run_id: str
    task_id: str | None = None
    parent_episode_id: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.source_run_id, "source_run_id")
        _require_optional_text(self.task_id, "task_id")
        _require_optional_text(self.parent_episode_id, "parent_episode_id")

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    @property
    def agent_id(self) -> str | None:
        return self.identity.agent_id

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id


@dataclass(frozen=True, slots=True)
class CapturePolicy:
    """Host-resolved capture, purpose, redaction, and retention decision."""

    authorization_reference: str
    policy_version: str
    capture_authorized: bool
    consent_scope: frozenset[str]
    allowed_export_purposes: frozenset[str]
    redaction_profile: str
    retention_expires_at: datetime

    def __post_init__(self) -> None:
        _require_text(self.authorization_reference, "authorization_reference")
        _require_text(self.policy_version, "policy_version")
        _require_text(self.redaction_profile, "redaction_profile")
        _require_aware(self.retention_expires_at, "retention_expires_at")
        for scope in self.consent_scope:
            _require_text(scope, "consent_scope")
        for purpose in self.allowed_export_purposes:
            _require_text(purpose, "allowed_export_purposes")
        if self.capture_authorized and not self.consent_scope:
            raise ValueError("authorized capture requires a non-empty consent scope")
        if self.capture_authorized and not self.allowed_export_purposes:
            raise ValueError("authorized capture requires at least one export purpose")


@dataclass(frozen=True, slots=True)
class EpisodeDescriptor:
    """Versioned run identity, producer, governance, and start instant."""

    scope: EpisodeScope
    schema: TrainingSchema
    harness: HarnessReference
    governance: CapturePolicy
    started_at: datetime

    def __post_init__(self) -> None:
        _require_aware(self.started_at, "started_at")
        if (
            self.governance.capture_authorized
            and self.governance.retention_expires_at <= self.started_at
        ):
            raise ValueError("retention expiry must be later than episode start")


@dataclass(frozen=True, slots=True)
class EpisodeOpenRequest:
    """Descriptor plus a key making durable episode creation idempotent."""

    descriptor: EpisodeDescriptor
    idempotency_key: str

    def __post_init__(self) -> None:
        _require_text(self.idempotency_key, "idempotency_key")


@dataclass(frozen=True, slots=True)
class EpisodeReference:
    """Stable provider-assigned episode identity."""

    episode_id: str

    def __post_init__(self) -> None:
        _require_text(self.episode_id, "episode_id")


@dataclass(frozen=True, slots=True)
class EpisodeHandle:
    """Durable open receipt and sequence cursor for one episode."""

    reference: EpisodeReference
    schema: TrainingSchema
    opened_at: datetime
    next_sequence: int
    storage_revision: str

    def __post_init__(self) -> None:
        _require_aware(self.opened_at, "opened_at")
        _require_non_negative(self.next_sequence, "next_sequence")
        _require_text(self.storage_revision, "storage_revision")


@dataclass(frozen=True, slots=True)
class MessageSidecar:
    """Fields intentionally excluded from the ratified ``Message`` model."""

    observed_at: datetime
    invocation_id: str | None = None
    provider_response_id: str | None = None
    replay_of_message_id: str | None = None
    reasoning_disposition: ReasoningDisposition = (
        ReasoningDisposition.NOT_APPLICABLE
    )
    diagnostic_codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_aware(self.observed_at, "observed_at")
        _require_optional_text(self.invocation_id, "invocation_id")
        _require_optional_text(self.provider_response_id, "provider_response_id")
        _require_optional_text(self.replay_of_message_id, "replay_of_message_id")
        _require_unique_texts(self.diagnostic_codes, "diagnostic_codes")


@dataclass(frozen=True, slots=True)
class RecordedMessage:
    """Episode-local identity and sidecars around one ratified ``Message``."""

    message_id: str
    message: Message
    sidecar: MessageSidecar
    normalization_diagnostics: tuple[NormalizationDiagnostic, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.message_id, "message_id")
        if not isinstance(self.message, Message):
            raise TypeError("message must be a ratified Message")
        self.message.validate()
        for diagnostic in self.normalization_diagnostics:
            if diagnostic.source_id != self.message_id:
                raise ValueError(
                    "normalization diagnostic source_id must equal message_id"
                )


@dataclass(frozen=True, slots=True)
class ModelRequestParameters:
    """Normalized invocation controls plus typed provider-specific options."""

    max_output_tokens: int | None = None
    temperature: float | None = None
    reasoning_effort: str | None = None
    tool_choice: str | None = None
    parallel_tool_calls: bool | None = None
    timeout_ms: int | None = None
    stream: bool = True
    provider_options: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.max_output_tokens is not None:
            _require_positive(self.max_output_tokens, "max_output_tokens")
        if self.temperature is not None and not isfinite(self.temperature):
            raise ValueError("temperature must be finite")
        _require_optional_text(self.reasoning_effort, "reasoning_effort")
        _require_optional_text(self.tool_choice, "tool_choice")
        if self.timeout_ms is not None:
            _require_positive(self.timeout_ms, "timeout_ms")
        for key in self.provider_options:
            _require_text(key, "provider_options key")


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Linked token and operation counts for an invocation or whole episode."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    model_requests: int = 1
    tool_calls: int = 0

    def __post_init__(self) -> None:
        for name in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "reasoning_tokens",
            "model_requests",
            "tool_calls",
        ):
            _require_non_negative(getattr(self, name), name)


@dataclass(frozen=True, slots=True)
class FailureSummary:
    """Sanitized failure classification without exception or response bodies."""

    category: str
    code: str | None = None
    detail: str | None = None
    retryable: bool = False

    def __post_init__(self) -> None:
        _require_text(self.category, "category")
        _require_optional_text(self.code, "code")
        _require_optional_text(self.detail, "detail")


@dataclass(frozen=True, slots=True)
class ModelRequestEvent:
    """Exact normalized model-visible context for one invocation."""

    invocation_id: str
    model: ModelReference
    target: InvocationTarget
    system_prompt: str
    messages: tuple[RecordedMessage, ...]
    tools: tuple[ToolDefinition, ...]
    parameters: ModelRequestParameters
    submitted_at: datetime

    def __post_init__(self) -> None:
        _require_text(self.invocation_id, "invocation_id")
        _require_aware(self.submitted_at, "submitted_at")
        message_ids = tuple(item.message_id for item in self.messages)
        _require_unique_texts(message_ids, "message_id")
        tool_source_ids = tuple(item.source_id for item in self.tools)
        tool_names = tuple(item.name for item in self.tools)
        _require_unique_texts(tool_source_ids, "tool source_id")
        _require_unique_texts(tool_names, "tool name")


@dataclass(frozen=True, slots=True)
class ModelOutcomeEvent:
    """One model completion, interruption, or failure and linked usage."""

    invocation_id: str
    status: ModelOutcomeStatus
    completed_at: datetime
    usage: TokenUsage
    message: RecordedMessage | None = None
    stop_reason: str | None = None
    response_model: ModelReference | None = None
    failure: FailureSummary | None = None
    latency_ms: int | None = None

    def __post_init__(self) -> None:
        _require_text(self.invocation_id, "invocation_id")
        _require_aware(self.completed_at, "completed_at")
        _require_optional_text(self.stop_reason, "stop_reason")
        _require_non_negative(self.latency_ms, "latency_ms")
        if (
            self.message is not None
            and self.message.sidecar.invocation_id is not None
            and self.message.sidecar.invocation_id != self.invocation_id
        ):
            raise ValueError("model outcome message belongs to another invocation")
        if self.status is ModelOutcomeStatus.COMPLETED:
            if self.message is None or self.failure is not None:
                raise ValueError(
                    "completed model outcome requires a message and no failure"
                )
            if self.stop_reason is None:
                raise ValueError("completed model outcome requires a stop reason")
        elif self.status is ModelOutcomeStatus.FAILED and self.failure is None:
            raise ValueError("failed model outcome requires a failure summary")


@dataclass(frozen=True, slots=True)
class ToolInvocationEvent:
    """Parsed tool invocation correlated to the model call that emitted it."""

    tool_call_id: str
    origin_invocation_id: str
    tool_name: str
    arguments: Mapping[str, JsonValue]
    started_at: datetime

    def __post_init__(self) -> None:
        _require_text(self.tool_call_id, "tool_call_id")
        _require_text(self.origin_invocation_id, "origin_invocation_id")
        _require_text(self.tool_name, "tool_name")
        _require_aware(self.started_at, "started_at")
        for key in self.arguments:
            _require_text(key, "tool argument key")


@dataclass(frozen=True, slots=True)
class ToolOutcomeEvent:
    """Terminal tool state and optional normalized result message."""

    tool_call_id: str
    tool_name: str
    status: ToolOutcomeStatus
    completed_at: datetime
    result: RecordedMessage | None = None
    duration_ms: int | None = None
    failure: FailureSummary | None = None

    def __post_init__(self) -> None:
        _require_text(self.tool_call_id, "tool_call_id")
        _require_text(self.tool_name, "tool_name")
        _require_aware(self.completed_at, "completed_at")
        _require_non_negative(self.duration_ms, "duration_ms")
        if self.status is ToolOutcomeStatus.SUCCEEDED:
            if self.result is None or self.failure is not None:
                raise ValueError(
                    "successful tool outcome requires a result and no failure"
                )
        elif self.status is ToolOutcomeStatus.FAILED and self.failure is None:
            raise ValueError("failed tool outcome requires a failure summary")

        if self.result is not None:
            if self.result.message.role != ROLE_TOOL_RESULT:
                raise ValueError("tool outcome result must use the toolResult role")
            matching = tuple(
                block
                for block in self.result.message.content
                if isinstance(block, ToolResultBlock)
                and block.tool_call_id == self.tool_call_id
                and block.tool_name == self.tool_name
            )
            if not matching:
                raise ValueError(
                    "tool outcome result must contain the correlated call and name"
                )


@dataclass(frozen=True, slots=True)
class CompactionObservationEvent:
    """Read-only observation of a memory-owned compaction transition."""

    trigger: CompactionTrigger
    disposition: CompactionDisposition
    base_revision: str
    observed_at: datetime
    tokens_before: int
    tokens_after: int
    replacement_revision: str | None = None
    removed_entry_ids: tuple[str, ...] = ()
    summary_entry_id: str | None = None
    artifact_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.base_revision, "base_revision")
        _require_aware(self.observed_at, "observed_at")
        _require_non_negative(self.tokens_before, "tokens_before")
        _require_non_negative(self.tokens_after, "tokens_after")
        _require_optional_text(self.replacement_revision, "replacement_revision")
        _require_optional_text(self.summary_entry_id, "summary_entry_id")
        _require_unique_texts(self.removed_entry_ids, "removed_entry_ids")
        _require_unique_texts(self.artifact_ids, "artifact_ids")
        if self.disposition is CompactionDisposition.COMPACTED:
            if self.replacement_revision is None:
                raise ValueError(
                    "compacted observation requires the committed replacement revision"
                )
            if self.tokens_after >= self.tokens_before:
                raise ValueError(
                    "compacted observation requires a strict token reduction"
                )
        elif self.replacement_revision is not None:
            raise ValueError(
                "non-compacted observation cannot claim a replacement revision"
            )


EpisodeEvent: TypeAlias = (
    ModelRequestEvent
    | ModelOutcomeEvent
    | ToolInvocationEvent
    | ToolOutcomeEvent
    | CompactionObservationEvent
)


@dataclass(frozen=True, slots=True)
class EventWriteRequest:
    """One idempotent append at an exact expected sequence."""

    episode: EpisodeReference
    event_id: str
    idempotency_key: str
    expected_sequence: int
    event: EpisodeEvent

    def __post_init__(self) -> None:
        _require_text(self.event_id, "event_id")
        _require_text(self.idempotency_key, "idempotency_key")
        _require_non_negative(self.expected_sequence, "expected_sequence")


@dataclass(frozen=True, slots=True)
class RecordedEvent:
    """Durable event envelope with provider-assigned contiguous sequence."""

    event_id: str
    sequence: int
    event: EpisodeEvent

    def __post_init__(self) -> None:
        _require_text(self.event_id, "event_id")
        _require_non_negative(self.sequence, "sequence")


@dataclass(frozen=True, slots=True)
class EventReceipt:
    """Acknowledgement that one event occupies one durable sequence."""

    episode: EpisodeReference
    event_id: str
    sequence: int
    next_sequence: int
    storage_revision: str
    recorded_at: datetime

    def __post_init__(self) -> None:
        _require_text(self.event_id, "event_id")
        _require_non_negative(self.sequence, "sequence")
        _require_non_negative(self.next_sequence, "next_sequence")
        if self.next_sequence != self.sequence + 1:
            raise ValueError("next_sequence must immediately follow sequence")
        _require_text(self.storage_revision, "storage_revision")
        _require_aware(self.recorded_at, "recorded_at")


@dataclass(frozen=True, slots=True)
class EpisodeOutcome:
    """Terminal episode state and aggregate linked usage."""

    status: EpisodeOutcomeStatus
    stop_reason: str
    usage: TokenUsage
    ended_at: datetime
    final_message_id: str | None = None
    failure: FailureSummary | None = None

    def __post_init__(self) -> None:
        _require_text(self.stop_reason, "stop_reason")
        _require_aware(self.ended_at, "ended_at")
        _require_optional_text(self.final_message_id, "final_message_id")
        if self.status is EpisodeOutcomeStatus.COMPLETED and self.failure is not None:
            raise ValueError("completed episode cannot carry a failure")
        if self.status is EpisodeOutcomeStatus.FAILED and self.failure is None:
            raise ValueError("failed episode requires a failure summary")


@dataclass(frozen=True, slots=True)
class EpisodeSealRequest:
    """Idempotent terminal write bound to the last accepted event sequence."""

    episode: EpisodeReference
    expected_last_sequence: int
    outcome: EpisodeOutcome
    idempotency_key: str

    def __post_init__(self) -> None:
        if self.expected_last_sequence < -1:
            raise ValueError("expected_last_sequence must be at least -1")
        _require_text(self.idempotency_key, "idempotency_key")


@dataclass(frozen=True, slots=True)
class EpisodeSealReceipt:
    """Durable immutable seal and its terminal outcome."""

    episode: EpisodeReference
    last_sequence: int
    outcome: EpisodeOutcome
    storage_revision: str
    sealed_at: datetime

    def __post_init__(self) -> None:
        if self.last_sequence < -1:
            raise ValueError("last_sequence must be at least -1")
        _require_text(self.storage_revision, "storage_revision")
        _require_aware(self.sealed_at, "sealed_at")
        if self.sealed_at != self.outcome.ended_at:
            raise ValueError("sealed_at must equal the terminal outcome instant")


@dataclass(frozen=True, slots=True)
class AnnotationTarget:
    """Optional episode-local locator; all-empty means the whole episode."""

    event_sequence: int | None = None
    message_id: str | None = None
    tool_call_id: str | None = None

    def __post_init__(self) -> None:
        _require_non_negative(self.event_sequence, "event_sequence")
        _require_optional_text(self.message_id, "message_id")
        _require_optional_text(self.tool_call_id, "tool_call_id")
        supplied = sum(
            value is not None
            for value in (
                self.event_sequence,
                self.message_id,
                self.tool_call_id,
            )
        )
        if supplied > 1:
            raise ValueError("annotation target may use at most one locator")


@dataclass(frozen=True, slots=True)
class AnnotationProvenance:
    """External producer identity and run that computed an annotation."""

    producer: str
    producer_version: str | None
    source_run_id: str
    created_at: datetime

    def __post_init__(self) -> None:
        _require_text(self.producer, "producer")
        _require_optional_text(self.producer_version, "producer_version")
        _require_text(self.source_run_id, "source_run_id")
        _require_aware(self.created_at, "created_at")


@dataclass(frozen=True, slots=True)
class TrainingAnnotation:
    """Externally supplied score, reward, preference, label, or critique."""

    annotation_id: str
    kind: AnnotationKind
    schema: TrainingSchema
    value: JsonValue
    target: AnnotationTarget
    provenance: AnnotationProvenance

    def __post_init__(self) -> None:
        _require_text(self.annotation_id, "annotation_id")


@dataclass(frozen=True, slots=True)
class AnnotationWriteRequest:
    """Revision-checked idempotent overlay write for a sealed episode."""

    episode: EpisodeReference
    expected_revision: int
    annotations: tuple[TrainingAnnotation, ...]
    idempotency_key: str

    def __post_init__(self) -> None:
        _require_non_negative(self.expected_revision, "expected_revision")
        _require_text(self.idempotency_key, "idempotency_key")
        if not self.annotations:
            raise ValueError("annotation write requires at least one annotation")
        annotation_ids = tuple(item.annotation_id for item in self.annotations)
        _require_unique_texts(annotation_ids, "annotation_id")


@dataclass(frozen=True, slots=True)
class AnnotationReceipt:
    """New overlay revision and durable identities accepted in that write."""

    episode: EpisodeReference
    revision: int
    annotation_ids: tuple[str, ...]
    storage_revision: str
    recorded_at: datetime

    def __post_init__(self) -> None:
        _require_positive(self.revision, "revision")
        _require_unique_texts(self.annotation_ids, "annotation_id")
        if not self.annotation_ids:
            raise ValueError("annotation receipt requires accepted identifiers")
        _require_text(self.storage_revision, "storage_revision")
        _require_aware(self.recorded_at, "recorded_at")


@dataclass(frozen=True, slots=True)
class AnnotationSnapshot:
    """Annotations visible at one immutable overlay revision."""

    revision: int
    annotations: tuple[TrainingAnnotation, ...] = ()

    def __post_init__(self) -> None:
        _require_non_negative(self.revision, "revision")
        annotation_ids = tuple(item.annotation_id for item in self.annotations)
        _require_unique_texts(annotation_ids, "annotation_id")
        if self.revision == 0 and self.annotations:
            raise ValueError("revision zero cannot contain annotations")


@dataclass(frozen=True, slots=True)
class ExportSelection:
    """Explicit bounded ordered episode selection."""

    episodes: tuple[EpisodeReference, ...]
    maximum_records: int

    def __post_init__(self) -> None:
        if not self.episodes:
            raise ValueError("export selection requires at least one episode")
        episode_ids = tuple(item.episode_id for item in self.episodes)
        _require_unique_texts(episode_ids, "episode_id")
        _require_positive(self.maximum_records, "maximum_records")


@dataclass(frozen=True, slots=True)
class TrainingExportRequest:
    """Purpose-checked schema, view, bound, and annotation revision."""

    selection: ExportSelection
    schema: TrainingSchema
    view: ExportView
    purpose: str
    requested_at: datetime
    include_annotations: bool = True
    annotation_revision: int | None = None

    def __post_init__(self) -> None:
        _require_text(self.purpose, "purpose")
        _require_aware(self.requested_at, "requested_at")
        _require_non_negative(self.annotation_revision, "annotation_revision")


@dataclass(frozen=True, slots=True)
class ExportWarning:
    """Non-fatal bounded-export qualification."""

    code: str
    detail: str

    def __post_init__(self) -> None:
        _require_text(self.code, "code")
        _require_text(self.detail, "detail")


@dataclass(frozen=True, slots=True)
class EpisodeTrainingRecord:
    """Complete ordered sealed episode projection."""

    schema: TrainingSchema
    episode: EpisodeReference
    descriptor: EpisodeDescriptor
    events: tuple[RecordedEvent, ...]
    outcome: EpisodeOutcome
    annotations: AnnotationSnapshot
    exported_at: datetime
    warnings: tuple[ExportWarning, ...] = ()

    def __post_init__(self) -> None:
        _require_aware(self.exported_at, "exported_at")
        sequences = tuple(item.sequence for item in self.events)
        if sequences != tuple(range(len(self.events))):
            raise ValueError("exported event sequences must be contiguous from zero")
        event_ids = tuple(item.event_id for item in self.events)
        _require_unique_texts(event_ids, "event_id")
        if self.outcome.ended_at < self.descriptor.started_at:
            raise ValueError("episode outcome cannot precede episode start")


@dataclass(frozen=True, slots=True)
class ModelTrainingSample:
    """One paired model request/outcome projected from a sealed episode."""

    schema: TrainingSchema
    episode: EpisodeReference
    invocation_id: str
    request: ModelRequestEvent
    outcome: ModelOutcomeEvent
    episode_outcome: EpisodeOutcome
    annotations: AnnotationSnapshot
    exported_at: datetime
    warnings: tuple[ExportWarning, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.invocation_id, "invocation_id")
        _require_aware(self.exported_at, "exported_at")
        if (
            self.request.invocation_id != self.invocation_id
            or self.outcome.invocation_id != self.invocation_id
        ):
            raise ValueError(
                "model sample request and outcome must share invocation_id"
            )


TrainingRecord: TypeAlias = EpisodeTrainingRecord | ModelTrainingSample
