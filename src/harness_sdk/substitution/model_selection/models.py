"""Data models for the model-selection capability.

See the package docstring (``harness_sdk.substitution.model_selection``)
for the normative contract. This module holds the validators, closed classifications,
typed exceptions, and immutable records the protocol operates on; it defines no
``Protocol``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.remote import (
    AUTH_NONE,
    RemoteAuthReason,
    RemoteAuthState,
    RemoteAuthTarget,
)


def _require_text(value: str, name: str) -> None:
    if not value or not value.strip():
        raise ValueError(f"{name} must be non-empty")


def _require_optional_text(value: str | None, name: str) -> None:
    if value is not None:
        _require_text(value, name)


def _require_positive(value: int | None, name: str) -> None:
    if value is not None and value <= 0:
        raise ValueError(f"{name} must be positive")


def _require_non_negative(value: Decimal | None, name: str) -> None:
    if value is not None and value < 0:
        raise ValueError(f"{name} must be non-negative")


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _require_optional_aware(value: datetime | None, name: str) -> None:
    if value is not None:
        _require_aware(value, name)


class Modality(StrEnum):
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    VIDEO = "video"


class SupportLevel(StrEnum):
    UNKNOWN = "unknown"
    UNSUPPORTED = "unsupported"
    SUPPORTED = "supported"


class ModelLifecycle(StrEnum):
    UNKNOWN = "unknown"
    PREVIEW = "preview"
    STABLE = "stable"
    DEPRECATED = "deprecated"
    RETIRED = "retired"


class AvailabilityState(StrEnum):
    UNKNOWN = "unknown"
    AVAILABLE = "available"
    COOLDOWN = "cooldown"
    UNAVAILABLE = "unavailable"


class ResolutionStatus(StrEnum):
    RESOLVED = "resolved"
    UNKNOWN = "unknown"
    AMBIGUOUS = "ambiguous"


class SelectionOrigin(StrEnum):
    REQUEST = "request"
    TASK = "task"
    SESSION = "session"
    AGENT = "agent"
    SUBAGENT = "subagent"
    STAGE = "stage"
    GLOBAL = "global"


class FailureCategory(StrEnum):
    AUTHENTICATION = "authentication"
    BILLING = "billing"
    RATE_LIMIT = "rate_limit"
    OVERLOAD = "overload"
    SERVER = "server"
    TIMEOUT = "timeout"
    CONTEXT_OR_PAYLOAD = "context_or_payload"
    MISSING_MODEL = "missing_model"
    POLICY = "policy"
    FORMAT = "format"
    EMPTY_RESPONSE = "empty_response"
    UNKNOWN = "unknown"


class ReasoningEffort(StrEnum):
    OFF = "off"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"
    ADAPTIVE = "adaptive"
    MAX = "max"


class ReasoningSource(StrEnum):
    REQUEST = "request"
    SCOPE_DEFAULT = "scope_default"
    MODEL_DEFAULT = "model_default"
    DISABLED = "disabled"


class RejectionReason(StrEnum):
    NOT_ALLOWED = "not_allowed"
    NOT_ENTITLED = "not_entitled"
    CAPABILITY_UNKNOWN = "capability_unknown"
    CAPABILITY_UNSUPPORTED = "capability_unsupported"
    CONTEXT_LIMIT_UNKNOWN = "context_limit_unknown"
    CONTEXT_LIMIT_TOO_LOW = "context_limit_too_low"
    OUTPUT_LIMIT_UNKNOWN = "output_limit_unknown"
    OUTPUT_LIMIT_TOO_LOW = "output_limit_too_low"
    PRICE_UNKNOWN = "price_unknown"
    PRICE_EXCEEDS_LIMIT = "price_exceeds_limit"
    DEPRECATED = "deprecated"
    RETIRED = "retired"
    AVAILABILITY_UNOBSERVED = "availability_unobserved"


@dataclass(frozen=True, slots=True)
class ModelReference:
    provider: str
    model: str

    def __post_init__(self) -> None:
        _require_text(self.provider, "provider")
        _require_text(self.model, "model")


@dataclass(frozen=True, slots=True)
class ModelSelector:
    value: str
    provider_hint: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.value, "value")
        _require_optional_text(self.provider_hint, "provider_hint")


@dataclass(frozen=True, slots=True)
class SelectionScope:
    """What a selection, catalog query, or configured chain is being scoped to.

    Identity is embedded rather than restated. ``session_id``, ``agent_id`` and
    ``subagent_id`` remain readable as properties, so every existing reader keeps working
    and only construction sites moved. They are read-only by consequence: nothing can set
    a session id on a scope independently of the identity it belongs to, which is the
    invariant the change exists to establish.

    ``task_id`` is RETAINED, not folded into the identity. The identity inventory
    recorded its mapping to the reference
    harness's ``task_id`` as *unconfirmed* — the same name, with semantics nobody has
    confirmed — and folding an unconfirmed mapping into the join key would make every
    correlation depend on a guess. It stays here until someone confirms the semantics.

    ``stage`` also stays — it is this dimension's own concept, naming which pipeline
    stage's configuration and requirements are in force, and no identity member
    corresponds to it.
    """

    identity: ExecutionIdentity
    task_id: str | None = None
    stage: str | None = None

    def __post_init__(self) -> None:
        # The identity validates its own members, so only the retained members need the
        # local check.
        for name in ("task_id", "stage"):
            _require_optional_text(getattr(self, name), name)

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    @property
    def agent_id(self) -> str | None:
        return self.identity.agent_id

    @property
    def subagent_id(self) -> str | None:
        return self.identity.subagent_id

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id


@dataclass(frozen=True, slots=True)
class AccessContext:
    subject: str | None = None
    tier: str | None = None
    entitlements: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        _require_optional_text(self.subject, "subject")
        _require_optional_text(self.tier, "tier")
        for entitlement in self.entitlements:
            _require_text(entitlement, "entitlement")


@dataclass(frozen=True, slots=True)
class PriceCeiling:
    currency: str
    input_per_million: Decimal | None = None
    output_per_million: Decimal | None = None

    def __post_init__(self) -> None:
        _require_text(self.currency, "currency")
        _require_non_negative(self.input_per_million, "input_per_million")
        _require_non_negative(self.output_per_million, "output_per_million")
        if self.input_per_million is None and self.output_per_million is None:
            raise ValueError("at least one price ceiling must be supplied")


@dataclass(frozen=True, slots=True)
class ModelRequirements:
    input_modalities: frozenset[Modality] = field(default_factory=frozenset)
    output_modalities: frozenset[Modality] = field(default_factory=frozenset)
    requires_tools: bool = False
    requires_structured_output: bool = False
    requires_reasoning: bool = False
    minimum_context_tokens: int | None = None
    minimum_output_tokens: int | None = None
    price_ceiling: PriceCeiling | None = None
    require_observed_available: bool = False
    allow_deprecated: bool = False

    def __post_init__(self) -> None:
        _require_positive(self.minimum_context_tokens, "minimum_context_tokens")
        _require_positive(self.minimum_output_tokens, "minimum_output_tokens")


@dataclass(frozen=True, slots=True)
class ReasoningTransport:
    effort: ReasoningEffort
    value: str

    def __post_init__(self) -> None:
        if self.effort is ReasoningEffort.OFF:
            raise ValueError("off cannot have an enabled transport mapping")
        _require_text(self.value, "value")


@dataclass(frozen=True, slots=True)
class ReasoningProfile:
    support: SupportLevel
    supported_efforts: frozenset[ReasoningEffort] = field(
        default_factory=frozenset
    )
    default_effort: ReasoningEffort | None = None
    transport_labels: tuple[ReasoningTransport, ...] = ()

    def __post_init__(self) -> None:
        if ReasoningEffort.OFF in self.supported_efforts:
            raise ValueError("off is not an enabled supported effort")
        if self.support is not SupportLevel.SUPPORTED and (
            self.supported_efforts
            or self.default_effort is not None
            or self.transport_labels
        ):
            raise ValueError(
                "unknown or unsupported reasoning cannot assert efforts or mappings"
            )
        if (
            self.default_effort is not None
            and self.default_effort not in self.supported_efforts
        ):
            raise ValueError("default_effort must be supported")
        mapped_efforts = tuple(item.effort for item in self.transport_labels)
        if len(mapped_efforts) != len(set(mapped_efforts)):
            raise ValueError("transport mapping efforts must be unique")
        if not set(mapped_efforts).issubset(self.supported_efforts):
            raise ValueError("transport mappings must name supported efforts")


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    input_modalities: frozenset[Modality] = field(default_factory=frozenset)
    output_modalities: frozenset[Modality] = field(default_factory=frozenset)
    tools: SupportLevel = SupportLevel.UNKNOWN
    structured_output: SupportLevel = SupportLevel.UNKNOWN
    reasoning: ReasoningProfile = field(
        default_factory=lambda: ReasoningProfile(SupportLevel.UNKNOWN)
    )


@dataclass(frozen=True, slots=True)
class ModelLimits:
    context_tokens: int | None = None
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None

    def __post_init__(self) -> None:
        _require_positive(self.context_tokens, "context_tokens")
        _require_positive(self.max_input_tokens, "max_input_tokens")
        _require_positive(self.max_output_tokens, "max_output_tokens")


@dataclass(frozen=True, slots=True)
class ModelPricing:
    currency: str | None = None
    input_per_million: Decimal | None = None
    output_per_million: Decimal | None = None
    cache_read_per_million: Decimal | None = None
    cache_write_per_million: Decimal | None = None

    def __post_init__(self) -> None:
        _require_optional_text(self.currency, "currency")
        rates = (
            self.input_per_million,
            self.output_per_million,
            self.cache_read_per_million,
            self.cache_write_per_million,
        )
        for name, rate in zip(
            (
                "input_per_million",
                "output_per_million",
                "cache_read_per_million",
                "cache_write_per_million",
            ),
            rates,
            strict=True,
        ):
            _require_non_negative(rate, name)
        if any(rate is not None for rate in rates) and self.currency is None:
            raise ValueError("currency is required when a price rate is supplied")


@dataclass(frozen=True, slots=True)
class ModelDescriptor:
    reference: ModelReference
    display_name: str
    capabilities: ModelCapabilities
    limits: ModelLimits
    pricing: ModelPricing
    lifecycle: ModelLifecycle
    family: str | None = None
    aliases: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.display_name, "display_name")
        _require_optional_text(self.family, "family")
        for alias in self.aliases:
            _require_text(alias, "alias")
        if len(self.aliases) != len(set(self.aliases)):
            raise ValueError("aliases must be unique within a descriptor")


@dataclass(frozen=True, slots=True)
class ConfiguredCandidate:
    selector: ModelSelector
    origin: SelectionOrigin

    def __post_init__(self) -> None:
        if self.origin is SelectionOrigin.REQUEST:
            raise ValueError("configured candidate cannot have request origin")


@dataclass(frozen=True, slots=True)
class ConfiguredCandidates:
    revision: str
    scope: SelectionScope
    primary: ConfiguredCandidate | None = None
    fallbacks: tuple[ConfiguredCandidate, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.revision, "revision")
        candidates = (
            (() if self.primary is None else (self.primary,)) + self.fallbacks
        )
        if any(item.origin is SelectionOrigin.REQUEST for item in candidates):
            raise ValueError("configured candidates cannot have request origin")
        keys = tuple(
            (item.selector.provider_hint, item.selector.value) for item in candidates
        )
        if len(keys) != len(set(keys)):
            raise ValueError("configured candidates must be de-duplicated")


@dataclass(frozen=True, slots=True)
class Eligibility:
    allowlisted: bool
    entitled: bool
    requirements_met: bool
    lifecycle_allowed: bool
    reasons: tuple[RejectionReason, ...] = ()

    def __post_init__(self) -> None:
        if len(self.reasons) != len(set(self.reasons)):
            raise ValueError("eligibility reasons must be unique")
        if self.eligible and self.reasons:
            raise ValueError("eligible models cannot carry rejection reasons")
        if not self.eligible and not self.reasons:
            raise ValueError("ineligible models require a rejection reason")

    @property
    def eligible(self) -> bool:
        return (
            self.allowlisted
            and self.entitled
            and self.requirements_met
            and self.lifecycle_allowed
        )


@dataclass(frozen=True, slots=True)
class Availability:
    state: AvailabilityState
    observed_at: datetime | None = None
    retry_at: datetime | None = None
    reason: FailureCategory | None = None
    detail: str | None = None

    def __post_init__(self) -> None:
        _require_optional_aware(self.observed_at, "observed_at")
        _require_optional_aware(self.retry_at, "retry_at")
        _require_optional_text(self.detail, "detail")
        if (
            self.state is not AvailabilityState.UNKNOWN
            and self.observed_at is None
        ):
            raise ValueError("known availability requires observed_at")
        if self.state is AvailabilityState.COOLDOWN:
            if self.retry_at is None:
                raise ValueError("cooldown availability requires retry_at")
        elif self.retry_at is not None:
            raise ValueError("retry_at is valid only for cooldown")
        if self.state is AvailabilityState.AVAILABLE and (
            self.reason is not None or self.detail is not None
        ):
            raise ValueError("available state cannot carry failure diagnostics")


@dataclass(frozen=True, slots=True)
class CatalogQuery:
    scope: SelectionScope
    access: AccessContext
    requirements: ModelRequirements


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    descriptor: ModelDescriptor
    eligibility: Eligibility
    availability: Availability

    @property
    def selectable(self) -> bool:
        return self.eligibility.eligible and self.availability.state in {
            AvailabilityState.AVAILABLE,
            AvailabilityState.UNKNOWN,
        }


@dataclass(frozen=True, slots=True)
class CatalogSnapshot:
    revision: str
    observed_at: datetime
    query: CatalogQuery
    entries: tuple[CatalogEntry, ...]

    def __post_init__(self) -> None:
        _require_text(self.revision, "revision")
        _require_aware(self.observed_at, "observed_at")
        references = tuple(item.descriptor.reference for item in self.entries)
        if len(references) != len(set(references)):
            raise ValueError("catalog references must be unique")


@dataclass(frozen=True, slots=True)
class ModelResolution:
    selector: ModelSelector
    status: ResolutionStatus
    descriptor: ModelDescriptor | None = None
    matched_alias: str | None = None
    alternatives: tuple[ModelReference, ...] = ()

    def __post_init__(self) -> None:
        _require_optional_text(self.matched_alias, "matched_alias")
        if len(self.alternatives) != len(set(self.alternatives)):
            raise ValueError("resolution alternatives must be unique")
        if self.status is ResolutionStatus.RESOLVED:
            if self.descriptor is None or self.alternatives:
                raise ValueError(
                    "resolved status requires one descriptor and no alternatives"
                )
        elif self.status is ResolutionStatus.UNKNOWN:
            if (
                self.descriptor is not None
                or self.matched_alias is not None
                or self.alternatives
            ):
                raise ValueError("unknown status cannot carry a match")
        elif self.status is ResolutionStatus.AMBIGUOUS:
            if (
                self.descriptor is not None
                or self.matched_alias is not None
                or len(self.alternatives) < 2
            ):
                raise ValueError(
                    "ambiguous status requires at least two alternatives"
                )


@dataclass(frozen=True, slots=True)
class SelectionRequest:
    scope: SelectionScope
    access: AccessContext
    requirements: ModelRequirements
    requested: ModelSelector | None = None
    excluded: frozenset[ModelReference] = field(default_factory=frozenset)


@dataclass(frozen=True, slots=True)
class InvocationTarget:
    provider_route: str
    model_route: str

    def __post_init__(self) -> None:
        _require_text(self.provider_route, "provider_route")
        _require_text(self.model_route, "model_route")


@dataclass(frozen=True, slots=True)
class SelectedModel:
    descriptor: ModelDescriptor
    target: InvocationTarget


@dataclass(frozen=True, slots=True)
class SelectionDecision:
    request: SelectionRequest
    selected: SelectedModel
    selector: ModelSelector
    origin: SelectionOrigin
    candidate_index: int
    catalog_revision: str
    decided_at: datetime
    considered: tuple[CatalogEntry, ...]

    def __post_init__(self) -> None:
        if self.candidate_index < 0:
            raise ValueError("candidate_index must be non-negative")
        _require_text(self.catalog_revision, "catalog_revision")
        _require_aware(self.decided_at, "decided_at")
        reference = self.selected.descriptor.reference
        if reference in self.request.excluded:
            raise ValueError("selected model is excluded by the request")
        matching_indexes = tuple(
            index
            for index, entry in enumerate(self.considered)
            if entry.descriptor.reference == reference
        )
        if len(matching_indexes) != 1:
            raise ValueError("selected model must occur exactly once in considered")
        selected_index = matching_indexes[0]
        selected_entry = self.considered[selected_index]
        if selected_entry.descriptor != self.selected.descriptor:
            raise ValueError("selected descriptor must equal its catalog entry")
        if not selected_entry.selectable:
            raise ValueError("selected catalog entry must be selectable")
        if any(entry.selectable for entry in self.considered[:selected_index]):
            raise ValueError("an earlier selectable candidate was skipped")


@dataclass(frozen=True, slots=True)
class ModelAuthRequest:
    """Ask for the credential that authenticates to an already-selected deployment.

    Carries the whole :class:`SelectedModel` rather than a bare route, because the
    obligation this exists to make checkable is that the credential returned belongs to
    *this* deployment. Given only a route string, a provider that returned the wrong
    tenant's key would produce a request that succeeds against the wrong account, and
    nothing in the exchange would record which deployment was actually asked about.
    """

    scope: SelectionScope
    selected: SelectedModel
    reason: RemoteAuthReason = RemoteAuthReason.INITIAL
    current_token: str = ""

    def __post_init__(self) -> None:
        _require_optional_text(self.current_token or None, "current_token")


@dataclass(frozen=True, slots=True)
class ModelCredential:
    """A credential story bound to the deployment it authenticates to.

    The target and its resolved state travel together and are validated together. Kept
    as one record rather than two returns because the pair is only meaningful jointly:
    a state without its target cannot be checked against the model that was selected,
    which is the one thing worth checking here.
    """

    target: RemoteAuthTarget
    state: RemoteAuthState

    @property
    def is_anonymous(self) -> bool:
        """``AUTH_NONE`` is an answer, not an absence.

        A deployment that needs no credential says so. The alternative -- returning
        nothing, or raising -- makes "no credential needed" indistinguishable from
        "nobody looked", and only one of those is safe to proceed on.
        """
        return self.target.auth_type == AUTH_NONE


@dataclass(frozen=True, slots=True)
class FallbackCandidate:
    selected: SelectedModel
    selector: ModelSelector
    origin: SelectionOrigin
    rank: int

    def __post_init__(self) -> None:
        if self.rank < 0:
            raise ValueError("fallback rank must be non-negative")


@dataclass(frozen=True, slots=True)
class FallbackPlan:
    request: SelectionRequest
    catalog_revision: str
    generated_at: datetime
    candidates: tuple[FallbackCandidate, ...]

    def __post_init__(self) -> None:
        _require_text(self.catalog_revision, "catalog_revision")
        _require_aware(self.generated_at, "generated_at")
        if not self.candidates:
            raise ValueError("fallback plan must contain at least one candidate")
        ranks = tuple(item.rank for item in self.candidates)
        if ranks != tuple(range(len(self.candidates))):
            raise ValueError("fallback ranks must be contiguous from zero")
        references = tuple(
            item.selected.descriptor.reference for item in self.candidates
        )
        if len(references) != len(set(references)):
            raise ValueError("fallback candidates must be unique")
        if set(references) & self.request.excluded:
            raise ValueError("fallback candidates cannot include request exclusions")


@dataclass(frozen=True, slots=True)
class AttemptOutcome:
    succeeded: bool
    category: FailureCategory | None = None
    retryable: bool = False
    retry_at: datetime | None = None
    detail: str | None = None

    def __post_init__(self) -> None:
        _require_optional_aware(self.retry_at, "retry_at")
        _require_optional_text(self.detail, "detail")
        if self.succeeded:
            if (
                self.category is not None
                or self.retryable
                or self.retry_at is not None
                or self.detail is not None
            ):
                raise ValueError("successful outcome cannot carry failure fields")
        elif self.category is None:
            raise ValueError("failed outcome requires a failure category")
        if self.retry_at is not None and not self.retryable:
            raise ValueError("retry_at requires retryable=True")


@dataclass(frozen=True, slots=True)
class SelectionAttempt:
    selected: SelectedModel
    catalog_revision: str
    occurred_at: datetime
    outcome: AttemptOutcome

    def __post_init__(self) -> None:
        _require_text(self.catalog_revision, "catalog_revision")
        _require_aware(self.occurred_at, "occurred_at")


@dataclass(frozen=True, slots=True)
class OutcomeReceipt:
    reference: ModelReference
    availability: Availability
    recorded_at: datetime

    def __post_init__(self) -> None:
        _require_aware(self.recorded_at, "recorded_at")


@dataclass(frozen=True, slots=True)
class ReasoningRequest:
    requested_effort: ReasoningEffort | None = None
    scope_default: ReasoningEffort | None = None
    required: bool = False


@dataclass(frozen=True, slots=True)
class ReasoningDecision:
    reference: ModelReference
    enabled: bool
    effort: ReasoningEffort | None
    transport_value: str | None
    source: ReasoningSource

    def __post_init__(self) -> None:
        _require_optional_text(self.transport_value, "transport_value")
        if self.enabled:
            if self.effort is None or self.effort is ReasoningEffort.OFF:
                raise ValueError("enabled reasoning requires a non-off effort")
            if self.transport_value is None:
                raise ValueError("enabled reasoning requires a transport value")
            if self.source is ReasoningSource.DISABLED:
                raise ValueError("enabled reasoning cannot have disabled source")
        elif (
            self.effort is not None
            or self.transport_value is not None
            or self.source is not ReasoningSource.DISABLED
        ):
            raise ValueError(
                "disabled reasoning has no effort/value and uses disabled source"
            )


class ModelSelectionError(RuntimeError):
    """Base failure for model-selection operations."""


class InvalidSelectionRequestError(ModelSelectionError, ValueError):
    """The request has no valid candidate source or violates an operation rule."""


class NoEligibleModelError(ModelSelectionError):
    """No resolved candidate is selectable under the request."""

    def __init__(self, evaluations: tuple[CatalogEntry, ...]) -> None:
        self.evaluations = evaluations
        super().__init__(
            f"no eligible model among {len(evaluations)} evaluated candidates"
        )


class FallbackExhaustedError(ModelSelectionError):
    """No unattempted selectable fallback remains."""

    def __init__(self, attempted: tuple[ModelReference, ...]) -> None:
        self.attempted = attempted
        super().__init__(
            f"no fallback remains after {len(attempted)} attempted/excluded models"
        )


class OutcomeRejectedError(ModelSelectionError):
    """The provider cannot safely attribute or accept an outcome report."""


class ModelCredentialError(ModelSelectionError):
    """A credential could not be resolved for the selected deployment.

    Distinct from :class:`NoEligibleModelError`: the model was selectable, and the
    failure is in authenticating to it. Collapsing the two would tell a caller to pick a
    different model when the right response is to fix a credential.
    """


class UnsupportedReasoningError(ModelSelectionError):
    """The selected model cannot satisfy the requested reasoning setting."""

    def __init__(
        self,
        reference: ModelReference,
        effort: ReasoningEffort | None,
    ) -> None:
        self.reference = reference
        self.effort = effort
        rendered = "required reasoning" if effort is None else effort.value
        super().__init__(
            f"{reference.provider}/{reference.model} does not support {rendered}"
        )
