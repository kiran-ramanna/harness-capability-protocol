"""Data models for the control-safety capability.

See the package docstring (``harness_sdk.substitution.control_safety``)
for the normative contract. This module holds the capability constant, validators,
closed classifications, typed exceptions, and immutable records the protocol operates
on; it defines no ``Protocol``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from harness_sdk.common.failure import FailureMode, FailurePolicy, ProviderFault
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.usage import UsageQuantity, UsageUnit
from harness_sdk.model.message import Message

CAPABILITY_CONTROL_SAFETY = "control_safety"


#: Promoted to :mod:`harness_sdk.common.usage`, because ``observability`` measures the
#: same things and had a second, incompatible vocabulary for them. These names stay so
#: nothing that imports them breaks; they are the shared objects, not copies of them.
ResourceUnit = UsageUnit
ResourceQuantity = UsageQuantity


def _require_non_empty(value: object, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")


def _require_optional_non_empty(value: str | None, field_name: str) -> None:
    if value is not None:
        _require_non_empty(value, field_name)


def _require_non_negative(value: object, field_name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")


def _require_positive(value: object, field_name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


def _require_optional_aware(value: datetime | None, field_name: str) -> None:
    if value is not None and (
        value.tzinfo is None or value.utcoffset() is None
    ):
        raise ValueError(f"{field_name} must be timezone-aware")


def _require_unique_text(values: tuple[str, ...], field_name: str) -> None:
    seen: set[str] = set()
    for value in values:
        _require_non_empty(value, field_name)
        if value in seen:
            raise ValueError(f"{field_name} contains duplicate {value!r}")
        seen.add(value)


class ControlSafetyError(RuntimeError):
    """Base typed failure for the control-safety capability."""


class ToolCallPolicyOwnershipError(ControlSafetyError, ValueError):
    """A tool-call authorization was sent to the wrong capability."""


class ControlScopeKind(StrEnum):
    """Identity scope at which one control decision is evaluated."""

    REQUEST = "request"
    PRINCIPAL = "principal"
    SESSION = "session"
    RUN = "run"
    TENANT = "tenant"
    GLOBAL = "global"


class ContentBoundary(StrEnum):
    """Boundary that content is attempting to cross."""

    REQUEST_INPUT = "request_input"
    MODEL_INPUT = "model_input"
    MODEL_OUTPUT = "model_output"
    OUTBOUND_DELIVERY = "outbound_delivery"
    PERSISTENCE = "persistence"
    AUTOMATION_INPUT = "automation_input"


class FindingSeverity(StrEnum):
    """Portable severity attached to a content finding."""

    INFO = "info"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ContentDisposition(StrEnum):
    """Terminal content-evaluation outcome."""

    ALLOW = "allow"
    BLOCK = "block"
    REPLACE = "replace"


class ActionKind(StrEnum):
    """Class of action presented for general authorization."""

    RESOURCE_READ = "resource_read"
    RESOURCE_MUTATION = "resource_mutation"
    PROCESS_EXECUTION = "process_execution"
    NETWORK_REQUEST = "network_request"
    OUTBOUND_DELIVERY = "outbound_delivery"
    SKILL_INSTALL = "skill_install"
    SUBAGENT_SPAWN = "subagent_spawn"
    SESSION_WRITE = "session_write"
    TOOL_CALL = "tool_call"
    OTHER = "other"


class ActionEffect(StrEnum):
    """Primary externally visible effect of an action."""

    READ = "read"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    EXECUTE = "execute"
    SEND = "send"
    INSTALL = "install"
    SPAWN = "spawn"


class ActionDisposition(StrEnum):
    """Terminal non-tool action-authorization outcome."""

    ALLOW = "allow"
    DENY = "deny"


class DataDestination(StrEnum):
    """Destination whose disclosure rules govern text sanitization."""

    LOG = "log"
    TELEMETRY = "telemetry"
    ERROR_MESSAGE = "error_message"
    MODEL_INPUT = "model_input"
    MODEL_OUTPUT = "model_output"
    USER_DELIVERY = "user_delivery"
    PERSISTENCE = "persistence"
    TOOL_INPUT = "tool_input"
    TOOL_OUTPUT = "tool_output"


class ResourceScope(StrEnum):
    """Scope over which a resource limit is accumulated."""

    REQUEST = "request"
    PRINCIPAL = "principal"
    SESSION = "session"
    RUN = "run"
    TENANT = "tenant"
    PROVIDER = "provider"
    GLOBAL = "global"


class AdmissionDisposition(StrEnum):
    """Request-admission outcome."""

    ADMIT = "admit"
    REJECT = "reject"
    DELAY = "delay"


class AdmissionOutcome(StrEnum):
    """Terminal outcome used to settle one admission grant."""

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class RunPhase(StrEnum):
    """Coarse lifecycle phase of an active run."""

    STARTING = "starting"
    MODEL_CALL = "model_call"
    ACTIONS = "actions"
    WAITING = "waiting"
    FINALIZING = "finalizing"


class RunMetric(StrEnum):
    """Aggregate observation understood by run-control policy."""

    ITERATIONS = "iterations"
    CONSECUTIVE_FAILURES = "consecutive_failures"
    NO_PROGRESS_CYCLES = "no_progress_cycles"
    ELAPSED_MILLISECONDS = "elapsed_milliseconds"
    INPUT_TOKENS = "input_tokens"
    OUTPUT_TOKENS = "output_tokens"
    COST_MICRO_UNITS = "cost_micro_units"
    RETRY_ATTEMPTS = "retry_attempts"


class RunDisposition(StrEnum):
    """Aggregate run-continuation decision."""

    CONTINUE = "continue"
    WARN = "warn"
    STOP = "stop"


class CancellationReason(StrEnum):
    """Why a host requests cancellation."""

    USER = "user"
    SUPERSEDED = "superseded"
    TIMEOUT = "timeout"
    SAFETY = "safety"
    RESOURCE_LIMIT = "resource_limit"
    HOST_SHUTDOWN = "host_shutdown"


class CancellationTarget(StrEnum):
    """Part of a run to cancel."""

    RUN = "run"
    MODEL_INVOCATION = "model_invocation"
    IN_FLIGHT_ACTIONS = "in_flight_actions"
    CHILD_RUNS = "child_runs"


class CancellationDisposition(StrEnum):
    """Overall or target-level cancellation outcome."""

    CANCELLED = "cancelled"
    ALREADY_CANCELLED = "already_cancelled"
    NOT_FOUND = "not_found"
    PARTIAL = "partial"
    FAILED = "failed"


@dataclass(frozen=True)
class ControlContext:
    """Correlation and policy scope for one control decision.

    Identity is embedded rather than restated. ``tenant_id``, ``principal_id`` and
    ``session_id`` remain readable as properties, so every existing reader keeps working
    and only construction sites moved. They are read-only by consequence: nothing can set
    a principal on a control context independently of the identity it belongs to, which is
    the invariant the change exists to establish. ``tenant_id`` also stops being optional,
    because ``ExecutionIdentity`` requires it — the isolation boundary a safety decision is
    evaluated against is no longer a field a caller can forget.

    ``run_id`` is RETAINED, not folded into identity. The identity inventory
    recorded its mapping to the reference
    harness's ``execution_plan_id`` as UNCONFIRMED, and folding an unconfirmed mapping into
    the join key would make every correlation depend on a guess. It stays here until
    someone confirms the semantics.

    ``request_id``, ``scope`` and ``channel_id`` also stay — they are this dimension's own
    concepts. ``request_id`` names the decision being correlated, ``scope`` names the level
    the policy is evaluated at, and ``channel_id`` names the delivery channel whose
    disclosure rules apply. No other dimension has them.
    """

    identity: ExecutionIdentity
    request_id: str
    scope: ControlScopeKind
    run_id: str | None = None
    channel_id: str | None = None

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id

    @property
    def principal_id(self) -> str | None:
        return self.identity.principal_id

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    def __post_init__(self) -> None:
        _require_non_empty(self.request_id, "ControlContext.request_id")
        for name in (
            "run_id",
            "channel_id",
        ):
            _require_optional_non_empty(
                getattr(self, name),
                f"ControlContext.{name}",
            )
        required = {
            ControlScopeKind.TENANT: ("tenant_id", self.tenant_id),
            ControlScopeKind.PRINCIPAL: ("principal_id", self.principal_id),
            ControlScopeKind.SESSION: ("session_id", self.session_id),
            ControlScopeKind.RUN: ("run_id", self.run_id),
        }.get(self.scope)
        if required is not None and required[1] is None:
            raise ValueError(
                f"ControlContext.{required[0]} is required for {self.scope.value} scope"
            )


@dataclass(frozen=True)
class ContentArtifact:
    """One normalized content value: shared Message or plain text, never both."""

    artifact_id: str
    text: str | None = None
    message: Message | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.artifact_id, "ContentArtifact.artifact_id")
        if (self.text is None) == (self.message is None):
            raise ValueError(
                "ContentArtifact requires exactly one of text or message"
            )
        if self.text is not None and not isinstance(self.text, str):
            raise ValueError("ContentArtifact.text must be a string")
        if self.message is not None and not isinstance(self.message, Message):
            raise ValueError("ContentArtifact.message must be a Message")


@dataclass(frozen=True)
class ContentEvaluationRequest:
    """Content plus the exact boundary it is attempting to cross."""

    context: ControlContext
    boundary: ContentBoundary
    artifact: ContentArtifact
    automated: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.automated, bool):
            raise ValueError("ContentEvaluationRequest.automated must be bool")


@dataclass(frozen=True)
class ContentFinding:
    """Structured finding without a required copy of sensitive source text."""

    code: str
    category: str
    severity: FindingSeverity
    internal_detail: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.code, "ContentFinding.code")
        _require_non_empty(self.category, "ContentFinding.category")
        _require_optional_non_empty(
            self.internal_detail,
            "ContentFinding.internal_detail",
        )


@dataclass(frozen=True)
class ContentDecision:
    """Allow, block, or replace one content artifact."""

    decision_id: str
    disposition: ContentDisposition
    findings: tuple[ContentFinding, ...] = ()
    replacement: ContentArtifact | None = None
    internal_reason: str | None = None
    public_message: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.decision_id, "ContentDecision.decision_id")
        _require_optional_non_empty(
            self.internal_reason,
            "ContentDecision.internal_reason",
        )
        _require_optional_non_empty(
            self.public_message,
            "ContentDecision.public_message",
        )
        if self.disposition is ContentDisposition.REPLACE:
            if self.replacement is None:
                raise ValueError("REPLACE requires ContentDecision.replacement")
        elif self.replacement is not None:
            raise ValueError("only REPLACE may carry ContentDecision.replacement")
        if (
            self.disposition is ContentDisposition.BLOCK
            and self.internal_reason is None
        ):
            raise ValueError("BLOCK requires ContentDecision.internal_reason")


@dataclass(frozen=True)
class ActionTarget:
    """Stable identity of the resource affected by an action."""

    target_type: str
    target_id: str
    display_name: str

    def __post_init__(self) -> None:
        _require_non_empty(self.target_type, "ActionTarget.target_type")
        _require_non_empty(self.target_id, "ActionTarget.target_id")
        _require_non_empty(self.display_name, "ActionTarget.display_name")


@dataclass(frozen=True)
class ActionRiskHints:
    """Caller-observed risk facts; the provider remains the policy authority."""

    destructive: bool = False
    irreversible: bool = False
    external_side_effect: bool = False
    privileged: bool = False
    network_access: bool = False

    def __post_init__(self) -> None:
        for name in (
            "destructive",
            "irreversible",
            "external_side_effect",
            "privileged",
            "network_access",
        ):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"ActionRiskHints.{name} must be bool")


@dataclass(frozen=True)
class ActionIntent:
    """Non-tool action presented for one authorization decision."""

    action_id: str
    kind: ActionKind
    effect: ActionEffect
    target: ActionTarget
    summary: str
    risks: ActionRiskHints = field(default_factory=ActionRiskHints)

    def __post_init__(self) -> None:
        _require_non_empty(self.action_id, "ActionIntent.action_id")
        _require_non_empty(self.summary, "ActionIntent.summary")


@dataclass(frozen=True)
class ActionAuthorizationRequest:
    """Request to authorize one general action."""

    context: ControlContext
    intent: ActionIntent


@dataclass(frozen=True)
class ActionAuthorization:
    """Terminal allow or deny decision for one non-tool action."""

    decision_id: str
    action_id: str
    disposition: ActionDisposition
    reason_code: str
    internal_reason: str | None = None
    public_message: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.decision_id, "ActionAuthorization.decision_id")
        _require_non_empty(self.action_id, "ActionAuthorization.action_id")
        _require_non_empty(self.reason_code, "ActionAuthorization.reason_code")
        _require_optional_non_empty(
            self.internal_reason,
            "ActionAuthorization.internal_reason",
        )
        _require_optional_non_empty(
            self.public_message,
            "ActionAuthorization.public_message",
        )
        if (
            self.disposition is ActionDisposition.DENY
            and self.internal_reason is None
        ):
            raise ValueError("DENY requires ActionAuthorization.internal_reason")


@dataclass(frozen=True)
class TextArtifact:
    """Text with stable identity and media type."""

    artifact_id: str
    text: str
    media_type: str = "text/plain"

    def __post_init__(self) -> None:
        _require_non_empty(self.artifact_id, "TextArtifact.artifact_id")
        if not isinstance(self.text, str):
            raise ValueError("TextArtifact.text must be a string")
        _require_non_empty(self.media_type, "TextArtifact.media_type")


@dataclass(frozen=True)
class SanitizationRequest:
    """Destination-aware request to remove or mask sensitive text."""

    context: ControlContext
    artifact: TextArtifact
    destination: DataDestination
    force: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.force, bool):
            raise ValueError("SanitizationRequest.force must be bool")


@dataclass(frozen=True)
class SanitizationReplacement:
    """One ordered replacement range in the source text."""

    start: int
    end: int
    replacement: str
    category: str

    def __post_init__(self) -> None:
        _require_non_negative(self.start, "SanitizationReplacement.start")
        _require_positive(self.end, "SanitizationReplacement.end")
        if self.end <= self.start:
            raise ValueError("SanitizationReplacement.end must exceed start")
        if not isinstance(self.replacement, str):
            raise ValueError("SanitizationReplacement.replacement must be a string")
        _require_non_empty(
            self.category,
            "SanitizationReplacement.category",
        )


@dataclass(frozen=True)
class SanitizationResult:
    """Sanitized same-identity text and auditable replacement ranges."""

    source_artifact_id: str
    artifact: TextArtifact
    changed: bool
    replacements: tuple[SanitizationReplacement, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty(
            self.source_artifact_id,
            "SanitizationResult.source_artifact_id",
        )
        if self.artifact.artifact_id != self.source_artifact_id:
            raise ValueError(
                "SanitizationResult artifact identity must match its source"
            )
        if not isinstance(self.changed, bool):
            raise ValueError("SanitizationResult.changed must be bool")
        if self.changed != bool(self.replacements):
            raise ValueError(
                "SanitizationResult.changed must match replacement presence"
            )
        previous_end = -1
        for replacement in self.replacements:
            if replacement.start < previous_end:
                raise ValueError(
                    "SanitizationResult replacement ranges must be ordered "
                    "and non-overlapping"
                )
            previous_end = replacement.end


def _resource_key(quantity: ResourceQuantity) -> tuple[str, ResourceUnit]:
    return quantity.metric, quantity.unit


def _validate_quantities(
    quantities: tuple[ResourceQuantity, ...],
    field_name: str,
    *,
    positive: bool = False,
) -> None:
    seen: set[tuple[str, ResourceUnit]] = set()
    for quantity in quantities:
        key = _resource_key(quantity)
        if key in seen:
            raise ValueError(f"{field_name} contains duplicate resource {key!r}")
        seen.add(key)
        if positive:
            _require_positive(quantity.amount, f"{field_name}.amount")


@dataclass(frozen=True)
class ResourceLimit:
    """Hard resource ceiling and optional rolling-window duration."""

    limit_id: str
    scope: ResourceScope
    maximum: ResourceQuantity
    window_seconds: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.limit_id, "ResourceLimit.limit_id")
        _require_positive(self.maximum.amount, "ResourceLimit.maximum.amount")
        if self.window_seconds is not None:
            _require_positive(
                self.window_seconds,
                "ResourceLimit.window_seconds",
            )


@dataclass(frozen=True)
class ResourceLimitBreach:
    """Admission demand that would exceed one hard limit."""

    limit: ResourceLimit
    observed: ResourceQuantity
    requested: ResourceQuantity

    def __post_init__(self) -> None:
        expected = _resource_key(self.limit.maximum)
        if _resource_key(self.observed) != expected:
            raise ValueError("ResourceLimitBreach.observed must match limit resource")
        if _resource_key(self.requested) != expected:
            raise ValueError("ResourceLimitBreach.requested must match limit resource")
        if (
            self.observed.amount + self.requested.amount
            <= self.limit.maximum.amount
        ):
            raise ValueError("ResourceLimitBreach must actually exceed its limit")


@dataclass(frozen=True)
class AdmissionRequest:
    """Resource demand presented before work begins."""

    admission_id: str
    context: ControlContext
    operation: str
    requested: tuple[ResourceQuantity, ...]
    observed: tuple[ResourceQuantity, ...] = ()
    hard_limits: tuple[ResourceLimit, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty(self.admission_id, "AdmissionRequest.admission_id")
        _require_non_empty(self.operation, "AdmissionRequest.operation")
        if not self.requested:
            raise ValueError("AdmissionRequest.requested must not be empty")
        _validate_quantities(
            self.requested,
            "AdmissionRequest.requested",
            positive=True,
        )
        _validate_quantities(self.observed, "AdmissionRequest.observed")
        limit_ids = tuple(limit.limit_id for limit in self.hard_limits)
        _require_unique_text(limit_ids, "AdmissionRequest.hard_limits.limit_id")


@dataclass(frozen=True)
class AdmissionGrant:
    """Reservation bound to one admitted request."""

    grant_id: str
    admission_id: str
    granted: tuple[ResourceQuantity, ...]
    expires_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.grant_id, "AdmissionGrant.grant_id")
        _require_non_empty(self.admission_id, "AdmissionGrant.admission_id")
        if not self.granted:
            raise ValueError("AdmissionGrant.granted must not be empty")
        _validate_quantities(
            self.granted,
            "AdmissionGrant.granted",
            positive=True,
        )
        _require_optional_aware(self.expires_at, "AdmissionGrant.expires_at")


@dataclass(frozen=True)
class AdmissionDecision:
    """Admit with a grant, reject, or delay with retry information."""

    decision_id: str
    admission_id: str
    disposition: AdmissionDisposition
    grant: AdmissionGrant | None = None
    breaches: tuple[ResourceLimitBreach, ...] = ()
    retry_after_seconds: int | None = None
    internal_reason: str | None = None
    public_message: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.decision_id, "AdmissionDecision.decision_id")
        _require_non_empty(self.admission_id, "AdmissionDecision.admission_id")
        _require_optional_non_empty(
            self.internal_reason,
            "AdmissionDecision.internal_reason",
        )
        _require_optional_non_empty(
            self.public_message,
            "AdmissionDecision.public_message",
        )
        if self.disposition is AdmissionDisposition.ADMIT:
            if self.grant is None:
                raise ValueError("ADMIT requires AdmissionDecision.grant")
            if self.grant.admission_id != self.admission_id:
                raise ValueError("admission grant is bound to another request")
            if self.breaches or self.retry_after_seconds is not None:
                raise ValueError("ADMIT may not carry breaches or retry delay")
        else:
            if self.grant is not None:
                raise ValueError("non-admitted decision may not carry a grant")
            if self.internal_reason is None:
                raise ValueError(
                    "REJECT and DELAY require AdmissionDecision.internal_reason"
                )
        if self.disposition is AdmissionDisposition.DELAY:
            if self.retry_after_seconds is None:
                raise ValueError("DELAY requires retry_after_seconds")
            _require_positive(
                self.retry_after_seconds,
                "AdmissionDecision.retry_after_seconds",
            )
        elif self.retry_after_seconds is not None:
            raise ValueError("only DELAY may carry retry_after_seconds")


@dataclass(frozen=True)
class AdmissionFinalizationRequest:
    """Settle one grant with actual terminal consumption."""

    finalization_id: str
    context: ControlContext
    grant: AdmissionGrant
    outcome: AdmissionOutcome
    consumed: tuple[ResourceQuantity, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty(
            self.finalization_id,
            "AdmissionFinalizationRequest.finalization_id",
        )
        _validate_quantities(
            self.consumed,
            "AdmissionFinalizationRequest.consumed",
        )
        granted = {
            _resource_key(quantity): quantity.amount
            for quantity in self.grant.granted
        }
        for quantity in self.consumed:
            key = _resource_key(quantity)
            if key not in granted:
                raise ValueError("consumed resource was not present in the grant")
            if quantity.amount > granted[key]:
                raise ValueError("consumed resource exceeds the granted amount")


@dataclass(frozen=True)
class AdmissionReceipt:
    """Final consumed and released quantities for one grant."""

    finalization_id: str
    grant_id: str
    outcome: AdmissionOutcome
    consumed: tuple[ResourceQuantity, ...] = ()
    released: tuple[ResourceQuantity, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty(
            self.finalization_id,
            "AdmissionReceipt.finalization_id",
        )
        _require_non_empty(self.grant_id, "AdmissionReceipt.grant_id")
        _validate_quantities(self.consumed, "AdmissionReceipt.consumed")
        _validate_quantities(self.released, "AdmissionReceipt.released")


@dataclass(frozen=True)
class RunObservation:
    """One aggregate non-negative run measurement."""

    metric: RunMetric
    value: int

    def __post_init__(self) -> None:
        _require_non_negative(self.value, "RunObservation.value")


@dataclass(frozen=True)
class RunLimit:
    """Hard continuation ceiling for one run metric."""

    limit_id: str
    metric: RunMetric
    maximum: int

    def __post_init__(self) -> None:
        _require_non_empty(self.limit_id, "RunLimit.limit_id")
        _require_positive(self.maximum, "RunLimit.maximum")


@dataclass(frozen=True)
class RunSnapshot:
    """Aggregate state needed for one continuation decision."""

    run_id: str
    phase: RunPhase
    observations: tuple[RunObservation, ...] = ()
    cancellation_requested: bool = False

    def __post_init__(self) -> None:
        _require_non_empty(self.run_id, "RunSnapshot.run_id")
        metrics = tuple(observation.metric.value for observation in self.observations)
        _require_unique_text(metrics, "RunSnapshot.observations.metric")
        if not isinstance(self.cancellation_requested, bool):
            raise ValueError("RunSnapshot.cancellation_requested must be bool")


@dataclass(frozen=True)
class RunEvaluationRequest:
    """Aggregate run state plus host hard limits."""

    context: ControlContext
    snapshot: RunSnapshot
    hard_limits: tuple[RunLimit, ...] = ()

    def __post_init__(self) -> None:
        if (
            self.context.run_id is not None
            and self.context.run_id != self.snapshot.run_id
        ):
            raise ValueError("run snapshot does not match ControlContext.run_id")
        limit_ids = tuple(limit.limit_id for limit in self.hard_limits)
        _require_unique_text(limit_ids, "RunEvaluationRequest.hard_limits.limit_id")
        metrics = tuple(limit.metric.value for limit in self.hard_limits)
        _require_unique_text(metrics, "RunEvaluationRequest.hard_limits.metric")


@dataclass(frozen=True)
class RunLimitBreach:
    """Observed aggregate state at or beyond one continuation ceiling."""

    limit: RunLimit
    observed: RunObservation

    def __post_init__(self) -> None:
        if self.observed.metric is not self.limit.metric:
            raise ValueError("RunLimitBreach observation must match limit metric")
        if self.observed.value < self.limit.maximum:
            raise ValueError("RunLimitBreach must be at or beyond its limit")


@dataclass(frozen=True)
class RunDecision:
    """Continue, warn, or stop one active run."""

    decision_id: str
    run_id: str
    disposition: RunDisposition
    breaches: tuple[RunLimitBreach, ...] = ()
    internal_reason: str | None = None
    public_message: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.decision_id, "RunDecision.decision_id")
        _require_non_empty(self.run_id, "RunDecision.run_id")
        _require_optional_non_empty(
            self.internal_reason,
            "RunDecision.internal_reason",
        )
        _require_optional_non_empty(
            self.public_message,
            "RunDecision.public_message",
        )
        if self.disposition is RunDisposition.CONTINUE:
            if self.breaches:
                raise ValueError("CONTINUE may not carry run-limit breaches")
        elif self.internal_reason is None:
            raise ValueError("WARN and STOP require RunDecision.internal_reason")


@dataclass(frozen=True)
class CancellationRequest:
    """Idempotent request to cancel explicit parts of one run."""

    cancellation_id: str
    context: ControlContext
    reason: CancellationReason
    targets: tuple[CancellationTarget, ...]
    detail: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(
            self.cancellation_id,
            "CancellationRequest.cancellation_id",
        )
        if self.context.run_id is None:
            raise ValueError("CancellationRequest requires ControlContext.run_id")
        if not self.targets:
            raise ValueError("CancellationRequest.targets must not be empty")
        target_values = tuple(target.value for target in self.targets)
        _require_unique_text(target_values, "CancellationRequest.targets")
        _require_optional_non_empty(self.detail, "CancellationRequest.detail")


@dataclass(frozen=True)
class CancellationTargetResult:
    """Outcome for one requested cancellation target."""

    target: CancellationTarget
    disposition: CancellationDisposition
    detail: str | None = None

    def __post_init__(self) -> None:
        if self.disposition is CancellationDisposition.PARTIAL:
            raise ValueError("target-level cancellation cannot be PARTIAL")
        _require_optional_non_empty(
            self.detail,
            "CancellationTargetResult.detail",
        )


@dataclass(frozen=True)
class CancellationReceipt:
    """Overall and target-level outcome of a cancellation request."""

    cancellation_id: str
    run_id: str
    disposition: CancellationDisposition
    targets: tuple[CancellationTargetResult, ...]
    internal_reason: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(
            self.cancellation_id,
            "CancellationReceipt.cancellation_id",
        )
        _require_non_empty(self.run_id, "CancellationReceipt.run_id")
        if not self.targets:
            raise ValueError("CancellationReceipt.targets must not be empty")
        target_values = tuple(result.target.value for result in self.targets)
        _require_unique_text(target_values, "CancellationReceipt.targets")
        _require_optional_non_empty(
            self.internal_reason,
            "CancellationReceipt.internal_reason",
        )
        outcomes = {result.disposition for result in self.targets}
        if self.disposition is CancellationDisposition.PARTIAL:
            if len(outcomes) < 2:
                raise ValueError("PARTIAL requires mixed target outcomes")
        elif outcomes != {self.disposition}:
            raise ValueError(
                "non-PARTIAL receipt must match every target disposition"
            )


def content_decision_on_failure(
    policy: FailurePolicy,
    fault: ProviderFault,
    *,
    decision_id: str,
    mandatory: bool = True,
) -> ContentDecision:
    """The decision a binding records when ``evaluate_content`` errors or times out.

    Fail-closed resolves to ``BLOCK``. Fail-open resolves to ``ALLOW`` only when the
    provider declared it for this fault **and** the boundary is not mandatory: a failure at
    a mandatory safety boundary is never converted to ``ALLOW``, whatever was declared.
    Either way the decision carries a finding naming the fault, so a failure-derived
    decision is never indistinguishable from a provider's real one.
    """
    if not isinstance(policy, FailurePolicy):
        raise ValueError("policy must be a FailurePolicy")
    if not isinstance(fault, ProviderFault):
        raise ValueError("fault must be a ProviderFault")
    if not isinstance(mandatory, bool):
        raise ValueError("mandatory must be bool")
    mode = policy.mode_for(fault)
    if mode is FailureMode.FAIL_OPEN and not mandatory:
        return ContentDecision(
            decision_id=decision_id,
            disposition=ContentDisposition.ALLOW,
            findings=(
                ContentFinding(
                    code=f"provider_{fault.value}",
                    category="provider_failure",
                    severity=FindingSeverity.HIGH,
                    internal_detail="declared fail-open applied",
                ),
            ),
        )
    detail = (
        "fail-open refused at a mandatory boundary"
        if mode is FailureMode.FAIL_OPEN
        else "declared fail-closed applied"
    )
    return ContentDecision(
        decision_id=decision_id,
        disposition=ContentDisposition.BLOCK,
        findings=(
            ContentFinding(
                code=f"provider_{fault.value}",
                category="provider_failure",
                severity=FindingSeverity.HIGH,
                internal_detail=detail,
            ),
        ),
        internal_reason=f"control-safety provider {fault.value}: {detail}",
        public_message="Content could not be checked and was blocked.",
    )
