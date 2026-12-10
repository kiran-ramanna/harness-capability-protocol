"""Data models for the observability capability.

See the package docstring (``harness_sdk.substitution.observability``)
for the normative contract. This module holds the capability constant, schema version,
validators, closed classifications, typed exceptions, and immutable records the protocol
operates on; it defines no ``Protocol``.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import TypeAlias

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.trace import TraceContext as SharedTraceContext
from harness_sdk.common.trace import require_span_id, require_trace_id
from harness_sdk.common.usage import (
    METRIC_CACHE_READ_TOKENS,
    METRIC_CACHE_WRITE_TOKENS,
    METRIC_COST,
    METRIC_INPUT_TOKENS,
    METRIC_OUTPUT_TOKENS,
    METRIC_REASONING_TOKENS,
    METRIC_REQUESTS,
    UsageQuantity,
    UsageUnit,
    to_micro_currency_units,
)
from harness_sdk.substitution.model_selection import (
    AttemptOutcome,
    ModelReference,
)

CAPABILITY_OBSERVABILITY = "observability"
OBSERVATION_SCHEMA_VERSION = "observability.v1"

_MAX_ATTRIBUTES = 32
_MAX_DIMENSIONS = 8
_MAX_BATCH_SIZE = 256
_MAX_REPLAY_LIMIT = 1_000
_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
_MAX_SUMMARY_LENGTH = 256
_MAX_ATTRIBUTE_STRING_LENGTH = 256
_MAX_IDENTIFIER_LENGTH = 160

_STABLE_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:/-]{0,127}\Z")
_OPAQUE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}\Z")
_LOW_CARDINALITY_VALUE_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}\Z"
)

_FORBIDDEN_ATTRIBUTE_KEYS = frozenset(
    {
        "access_token",
        "agent_id",
        "api_key",
        "apikey",
        "authorization",
        "batch_id",
        "bearer_token",
        "call_id",
        "client_secret",
        "conversation_id",
        "credential",
        "credentials",
        "customer_id",
        "endpoint",
        "execution_id",
        "instance_id",
        "instance_keys",
        "input_messages",
        "jwt_token",
        "messages",
        "observation_id",
        "output_messages",
        "password",
        "principal_id",
        "prompt",
        "refresh_token",
        "request_headers",
        "response",
        "response_headers",
        "run_id",
        "secret",
        "session_id",
        "span_id",
        "subagent_id",
        "tenant_id",
        "token",
        "token_hashcode",
        "tool_input",
        "tool_output",
        "trace_id",
        "turn_id",
        "url",
        "user_id",
    }
)

_FORBIDDEN_METRIC_DIMENSION_KEYS = _FORBIDDEN_ATTRIBUTE_KEYS | frozenset(
    {
        "api_request_id",
        "request_id",
        "tool_call_id",
    }
)

_FORBIDDEN_ATTRIBUTE_KEY_TERMS = frozenset(
    {
        "authorization",
        "credential",
        "credentials",
        "customer",
        "endpoint",
        "header",
        "headers",
        "jwt",
        "key",
        "keys",
        "message",
        "messages",
        "password",
        "prompt",
        "response",
        "secret",
        "tenant",
        "token",
        "url",
        "user",
    }
)

_TOOL_CONTENT_KEY_TERMS = frozenset(
    {
        "argument",
        "arguments",
        "input",
        "output",
        "result",
        "results",
    }
)


AttributeValue: TypeAlias = str | int | float | bool


def _canonical_key(value: str) -> str:
    separated = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value)
    return re.sub(r"[^a-z0-9]+", "_", separated.lower()).strip("_")


def _is_forbidden_key(value: str, exact: frozenset[str]) -> bool:
    canonical = _canonical_key(value)
    terms = frozenset(canonical.split("_"))
    return (
        canonical in exact
        or bool(terms & _FORBIDDEN_ATTRIBUTE_KEY_TERMS)
        or ("tool" in terms and bool(terms & _TOOL_CONTENT_KEY_TERMS))
    )


def _require_aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _require_optional_aware(value: datetime | None, name: str) -> None:
    if value is not None:
        _require_aware(value, name)


def _require_bounded_text(
    value: object,
    name: str,
    *,
    max_length: int,
    single_line: bool = True,
) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty")
    if len(value) > max_length:
        raise ValueError(f"{name} exceeds {max_length} characters")
    if single_line and ("\n" in value or "\r" in value):
        raise ValueError(f"{name} must be single-line")


def _require_optional_bounded_text(
    value: str | None,
    name: str,
    *,
    max_length: int,
) -> None:
    if value is not None:
        _require_bounded_text(value, name, max_length=max_length)


def _require_stable_token(value: object, name: str) -> None:
    if not isinstance(value, str) or _STABLE_TOKEN_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be a stable token")


def _require_optional_stable_token(value: str | None, name: str) -> None:
    if value is not None:
        _require_stable_token(value, name)


def _require_opaque_id(value: object, name: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) > _MAX_IDENTIFIER_LENGTH
        or _OPAQUE_ID_RE.fullmatch(value) is None
    ):
        raise ValueError(f"{name} must be a bounded opaque identifier")


def _require_optional_opaque_id(value: str | None, name: str) -> None:
    if value is not None:
        _require_opaque_id(value, name)


def _require_non_negative_int(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _require_positive_int(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def _require_optional_non_negative_int(value: int | None, name: str) -> None:
    if value is not None:
        _require_non_negative_int(value, name)


def _require_enum(value: object, enum_type: type[StrEnum], name: str) -> None:
    if not isinstance(value, enum_type):
        raise TypeError(f"{name} must be {enum_type.__name__}")


def _require_finite_number(value: float, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    if not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")


def _require_optional_non_negative_number(
    value: float | None,
    name: str,
) -> None:
    if value is None:
        return
    _require_finite_number(value, name)
    if value < 0:
        raise ValueError(f"{name} must be non-negative")


_require_trace_id = require_trace_id
_require_span_id = require_span_id


def _require_optional_span_id(value: str | None, name: str) -> None:
    if value is not None:
        _require_span_id(value, name)


def _validate_attribute_value(value: AttributeValue) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("observation attribute numbers must be finite")
        return
    if isinstance(value, str):
        _require_bounded_text(
            value,
            "observation attribute string",
            max_length=_MAX_ATTRIBUTE_STRING_LENGTH,
        )
        return
    raise TypeError("observation attributes must be scalar values")


def _validate_attributes(
    attributes: tuple[ObservationAttribute, ...],
) -> None:
    if not isinstance(attributes, tuple):
        raise TypeError("attributes must be an immutable ordered sequence")
    if len(attributes) > _MAX_ATTRIBUTES:
        raise ValueError(f"at most {_MAX_ATTRIBUTES} attributes are allowed")
    if not all(isinstance(item, ObservationAttribute) for item in attributes):
        raise TypeError("attributes must contain ObservationAttribute values")
    keys = tuple(item.key for item in attributes)
    if len(keys) != len(set(keys)):
        raise ValueError("observation attribute keys must be unique")


def _validate_dimensions(
    dimensions: tuple[MetricDimension, ...],
) -> None:
    if not isinstance(dimensions, tuple):
        raise TypeError("dimensions must be an immutable ordered sequence")
    if len(dimensions) > _MAX_DIMENSIONS:
        raise ValueError(f"at most {_MAX_DIMENSIONS} metric dimensions are allowed")
    if not all(isinstance(item, MetricDimension) for item in dimensions):
        raise TypeError("dimensions must contain MetricDimension values")
    keys = tuple(item.key for item in dimensions)
    if len(keys) != len(set(keys)):
        raise ValueError("metric dimension keys must be unique")


class ObservationKind(StrEnum):
    LOG = "log"
    SPAN = "span"
    EVENT = "event"
    METRIC = "metric"
    MODEL_CALL = "model_call"


class LogSeverity(StrEnum):
    TRACE = "trace"
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"


class SpanKind(StrEnum):
    INTERNAL = "internal"
    WORKFLOW = "workflow"
    TASK = "task"
    MODEL = "model"
    TOOL = "tool"


class SpanStatus(StrEnum):
    UNSET = "unset"
    OK = "ok"
    ERROR = "error"


class MetricKind(StrEnum):
    COUNTER = "counter"
    GAUGE = "gauge"
    HISTOGRAM = "histogram"


class CostStatus(StrEnum):
    ACTUAL = "actual"
    ESTIMATED = "estimated"
    INCLUDED = "included"
    UNKNOWN = "unknown"


class CostSource(StrEnum):
    PROVIDER_API = "provider_api"
    PROVIDER_CATALOG = "provider_catalog"
    CONFIGURED = "configured"
    STATIC_SNAPSHOT = "static_snapshot"
    CUSTOM_CONTRACT = "custom_contract"
    NONE = "none"


class PublicationStatus(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    DROPPED = "dropped"


class DropReason(StrEnum):
    DISABLED = "disabled"
    CAPACITY = "capacity"
    SAMPLED = "sampled"
    UNAVAILABLE = "unavailable"
    POLICY = "policy"


class FlushStatus(StrEnum):
    DRAINED = "drained"
    PARTIAL = "partial"
    TIMED_OUT = "timed_out"


@dataclass(frozen=True, slots=True)
class ObservationScope:
    """Which unit of work one observation describes.

    Identity is embedded rather than restated. ``turn_id``, ``agent_id`` and
    ``subagent_id`` remain readable as properties, so every existing reader keeps working
    and only construction sites moved; ``tenant_id`` and ``session_id`` become readable
    for the first time. They are read-only by consequence: nothing can set a turn id on a
    scope independently of the identity it belongs to, which is the invariant the change
    exists to establish.

    ``execution_id`` is **retained, not folded into identity.** The identity inventory
    recorded its mapping to the reference
    harness's ``execution_plan_id`` as *unconfirmed*, and folding an unconfirmed mapping
    into the join key would make every correlation depend on a guess. It stays here until
    someone confirms the semantics. ``stage`` also stays — it names one pipeline stage of
    this dimension's own model, and no other dimension has it.

    ``TraceContext`` is **not** part of identity. ``trace_id`` / ``span_id`` /
    ``trace_flags`` are W3C propagation values with a different lifetime from work
    identity — a trace begins and ends inside one request, and a sampled-out trace has no
    values at all — so they are deliberately **not** part of ``ExecutionIdentity`` and not
    reachable through it (``harness_sdk/common/identity.py``, "what is deliberately
    not here"). It now lives in ``common.trace`` -- promoted so that
    ``protocol_adaptation``, which also carries a trace id, agrees on the format rather
    than accepting values this dimension would reject. That promotion is about the
    *format* being shared; it does not put trace context on ``ExecutionIdentity`` and
    does not oblige any dimension to trace.

    One consequence worth naming: the baseline observation schema now carries a
    ``tenant_id``, reachable as ``scope.identity.tenant_id``. It is a typed isolation
    boundary on a structured member, not free-form content, and the
    ``_FORBIDDEN_ATTRIBUTE_KEYS`` ban on ``tenant_id`` as an *attribute key* is unchanged.
    """

    identity: ExecutionIdentity
    execution_id: str
    stage: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.identity, ExecutionIdentity):
            raise TypeError("identity must be ExecutionIdentity")
        _require_opaque_id(self.execution_id, "execution_id")
        _require_optional_opaque_id(self.turn_id, "turn_id")
        _require_optional_opaque_id(self.agent_id, "agent_id")
        _require_optional_opaque_id(self.subagent_id, "subagent_id")
        _require_optional_stable_token(self.stage, "stage")

    @property
    def turn_id(self) -> str | None:
        return self.identity.turn_id

    @property
    def agent_id(self) -> str | None:
        return self.identity.agent_id

    @property
    def subagent_id(self) -> str | None:
        return self.identity.subagent_id

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id


# Promoted to `common.trace` so `protocol_adaptation` can agree on the format. An
# explicit assignment rather than `import as`, which mypy does not treat as a
# re-export when the names differ.
TraceContext = SharedTraceContext


@dataclass(frozen=True, slots=True)
class ObservationAttribute:
    key: str
    value: AttributeValue

    def __post_init__(self) -> None:
        _require_stable_token(self.key, "observation attribute key")
        if _is_forbidden_key(self.key, _FORBIDDEN_ATTRIBUTE_KEYS):
            raise ValueError(f"forbidden observation attribute key: {self.key}")
        _validate_attribute_value(self.value)


@dataclass(frozen=True, slots=True)
class MetricDimension:
    key: str
    value: str

    def __post_init__(self) -> None:
        _require_stable_token(self.key, "metric dimension key")
        if _is_forbidden_key(self.key, _FORBIDDEN_METRIC_DIMENSION_KEYS):
            raise ValueError(f"forbidden metric dimension key: {self.key}")
        value: object = self.value
        if (
            not isinstance(value, str)
            or _LOW_CARDINALITY_VALUE_RE.fullmatch(value) is None
        ):
            raise ValueError(
                "metric dimension value must be a low-cardinality token"
            )


@dataclass(frozen=True, slots=True)
class LogObservation:
    severity: LogSeverity
    code: str
    summary: str
    attributes: tuple[ObservationAttribute, ...] = ()
    kind: ObservationKind = field(
        default=ObservationKind.LOG,
        init=False,
    )

    def __post_init__(self) -> None:
        _require_enum(self.severity, LogSeverity, "severity")
        _require_stable_token(self.code, "log code")
        _require_bounded_text(
            self.summary,
            "log summary",
            max_length=_MAX_SUMMARY_LENGTH,
        )
        _validate_attributes(self.attributes)


@dataclass(frozen=True, slots=True)
class EventObservation:
    name: str
    attributes: tuple[ObservationAttribute, ...] = ()
    kind: ObservationKind = field(
        default=ObservationKind.EVENT,
        init=False,
    )

    def __post_init__(self) -> None:
        _require_stable_token(self.name, "event name")
        _validate_attributes(self.attributes)


@dataclass(frozen=True, slots=True)
class SpanObservation:
    name: str
    span_kind: SpanKind
    started_at: datetime
    ended_at: datetime
    status: SpanStatus = SpanStatus.UNSET
    parent_span_id: str | None = None
    attributes: tuple[ObservationAttribute, ...] = ()
    error_category: str | None = None
    kind: ObservationKind = field(
        default=ObservationKind.SPAN,
        init=False,
    )

    def __post_init__(self) -> None:
        _require_stable_token(self.name, "span name")
        _require_enum(self.span_kind, SpanKind, "span_kind")
        _require_enum(self.status, SpanStatus, "status")
        _require_aware(self.started_at, "started_at")
        _require_aware(self.ended_at, "ended_at")
        if self.ended_at < self.started_at:
            raise ValueError("ended_at cannot precede started_at")
        _require_optional_span_id(self.parent_span_id, "parent_span_id")
        _validate_attributes(self.attributes)
        _require_optional_stable_token(
            self.error_category,
            "error_category",
        )
        if self.status is SpanStatus.ERROR:
            if self.error_category is None:
                raise ValueError("error span requires error_category")
        elif self.error_category is not None:
            raise ValueError("only an error span may carry error_category")

    @property
    def duration_ms(self) -> float:
        return (self.ended_at - self.started_at).total_seconds() * 1_000


@dataclass(frozen=True, slots=True)
class MetricSample:
    name: str
    metric_kind: MetricKind
    value: float
    unit: str | None = None
    dimensions: tuple[MetricDimension, ...] = ()
    kind: ObservationKind = field(
        default=ObservationKind.METRIC,
        init=False,
    )

    def __post_init__(self) -> None:
        _require_stable_token(self.name, "metric name")
        _require_enum(self.metric_kind, MetricKind, "metric_kind")
        _require_finite_number(self.value, "metric value")
        _require_optional_stable_token(self.unit, "metric unit")
        _validate_dimensions(self.dimensions)
        if (
            self.metric_kind in {MetricKind.COUNTER, MetricKind.HISTOGRAM}
            and self.value < 0
        ):
            raise ValueError(
                "counter and histogram metric values must be non-negative"
            )


@dataclass(frozen=True, slots=True)
class ModelUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    request_count: int = 1

    def __post_init__(self) -> None:
        for name in (
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "reasoning_tokens",
        ):
            _require_non_negative_int(getattr(self, name), name)
        _require_positive_int(self.request_count, "request_count")
        if self.reasoning_tokens > self.output_tokens:
            raise ValueError(
                "reasoning_tokens cannot exceed output_tokens"
            )

    @property
    def total_tokens(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )

    def quantities(self) -> tuple[UsageQuantity, ...]:
        """This observation in ``control_safety``'s vocabulary.

        The bridge that lets an admission grant be settled against what was actually
        observed. Before it existed the two dimensions each had a complete answer to
        "how much did this cost" and no way to compare them, so a host wiring a budget
        to a usage record had to decide for itself what a token was.

        ``reasoning_tokens`` **is** emitted, and it is emitted knowing it is a subset of
        ``output_tokens``, not a sixth bucket beside it. Dropping it would lose the one
        number a reasoning-aware budget needs; summing it would double-count. Callers
        totalling tokens filter by
        :data:`~harness_sdk.common.usage.BILLABLE_TOKEN_METRICS`, which is exactly the
        set :attr:`total_tokens` adds up.
        """
        return (
            UsageQuantity(METRIC_INPUT_TOKENS, self.input_tokens, UsageUnit.TOKEN),
            UsageQuantity(METRIC_OUTPUT_TOKENS, self.output_tokens, UsageUnit.TOKEN),
            UsageQuantity(
                METRIC_CACHE_READ_TOKENS, self.cache_read_tokens, UsageUnit.TOKEN
            ),
            UsageQuantity(
                METRIC_CACHE_WRITE_TOKENS, self.cache_write_tokens, UsageUnit.TOKEN
            ),
            UsageQuantity(
                METRIC_REASONING_TOKENS, self.reasoning_tokens, UsageUnit.TOKEN
            ),
            UsageQuantity(METRIC_REQUESTS, self.request_count, UsageUnit.COUNT),
        )


@dataclass(frozen=True, slots=True)
class CostObservation:
    status: CostStatus
    source: CostSource
    amount: Decimal | None = None
    currency: str | None = None
    pricing_version: str | None = None

    def __post_init__(self) -> None:
        _require_enum(self.status, CostStatus, "status")
        _require_enum(self.source, CostSource, "source")
        _require_optional_stable_token(self.currency, "currency")
        _require_optional_bounded_text(
            self.pricing_version,
            "pricing_version",
            max_length=128,
        )
        if self.pricing_version is not None and (
            "://" in self.pricing_version
            or self.pricing_version.lower().startswith("www.")
        ):
            raise ValueError("pricing_version cannot be a URL")
        amount: object = self.amount
        if amount is not None:
            if not isinstance(amount, Decimal) or not amount.is_finite():
                raise ValueError("amount must be a finite decimal")
            if amount < 0:
                raise ValueError("amount must be non-negative")
            if self.currency is None:
                raise ValueError("currency is required when amount is present")

        if self.status is CostStatus.UNKNOWN:
            if self.amount is not None:
                raise ValueError("unknown cost cannot carry an amount")
        else:
            if self.amount is None:
                raise ValueError("known cost status requires an amount")

        if self.status is CostStatus.INCLUDED and self.amount != Decimal("0"):
            raise ValueError("included cost must have amount zero")
        if self.status in {CostStatus.ACTUAL, CostStatus.ESTIMATED} and (
            self.source is CostSource.NONE
        ):
            raise ValueError("actual or estimated cost requires a source")

    def as_quantity(self) -> UsageQuantity | None:
        """This cost in ``control_safety``'s vocabulary, or ``None`` if unknown.

        ``None`` rather than zero. A cost nobody established is not a cost of nothing,
        and a budget that treats the two alike spends an unknown amount for free -- which
        is the reason :class:`CostStatus` distinguishes them in the first place.

        The ``Decimal`` becomes whole micro-currency units, rounding up. See
        :func:`~harness_sdk.common.usage.to_micro_currency_units` for why that direction
        and why the choice is made once, centrally, rather than by each host wiring an
        observation to a limit.

        The currency itself does not survive the conversion, because
        :class:`~harness_sdk.common.usage.UsageQuantity` carries a unit and not a
        denomination. Comparing quantities across currencies is therefore the caller's
        error to avoid, exactly as it already was when the two dimensions shared nothing
        -- this bridge does not introduce that hazard and deliberately does not pretend
        to solve it, since doing so would require an exchange rate and a date, neither of
        which belongs in a capability contract.
        """
        if self.amount is None:
            return None
        return UsageQuantity(
            metric=METRIC_COST,
            amount=to_micro_currency_units(self.amount),
            unit=UsageUnit.MICRO_CURRENCY_UNIT,
        )


@dataclass(frozen=True, slots=True)
class ModelCallObservation:
    call_id: str
    model: ModelReference
    started_at: datetime
    ended_at: datetime
    outcome: AttemptOutcome
    usage: ModelUsage
    cost: CostObservation
    request_bytes: int | None = None
    response_bytes: int | None = None
    time_to_first_byte_ms: float | None = None
    kind: ObservationKind = field(
        default=ObservationKind.MODEL_CALL,
        init=False,
    )

    def __post_init__(self) -> None:
        _require_opaque_id(self.call_id, "call_id")
        if not isinstance(self.model, ModelReference):
            raise TypeError("model must be a ModelReference")
        _require_aware(self.started_at, "started_at")
        _require_aware(self.ended_at, "ended_at")
        if self.ended_at < self.started_at:
            raise ValueError("ended_at cannot precede started_at")
        if not isinstance(self.outcome, AttemptOutcome):
            raise TypeError("outcome must be an AttemptOutcome")
        if not isinstance(self.usage, ModelUsage):
            raise TypeError("usage must be ModelUsage")
        if not isinstance(self.cost, CostObservation):
            raise TypeError("cost must be CostObservation")
        _require_optional_non_negative_int(self.request_bytes, "request_bytes")
        _require_optional_non_negative_int(self.response_bytes, "response_bytes")
        _require_optional_non_negative_number(
            self.time_to_first_byte_ms,
            "time_to_first_byte_ms",
        )
        if (
            self.time_to_first_byte_ms is not None
            and self.time_to_first_byte_ms > self.duration_ms
        ):
            raise ValueError("time_to_first_byte_ms cannot exceed duration")

    @property
    def duration_ms(self) -> float:
        return (self.ended_at - self.started_at).total_seconds() * 1_000


ObservationPayload: TypeAlias = (
    LogObservation
    | SpanObservation
    | EventObservation
    | MetricSample
    | ModelCallObservation
)

_OBSERVATION_PAYLOAD_TYPES = (
    LogObservation,
    SpanObservation,
    EventObservation,
    MetricSample,
    ModelCallObservation,
)


@dataclass(frozen=True, slots=True)
class Observation:
    observation_id: str
    occurred_at: datetime
    scope: ObservationScope
    payload: ObservationPayload
    trace: TraceContext | None = None
    schema_version: str = OBSERVATION_SCHEMA_VERSION

    def __post_init__(self) -> None:
        _require_opaque_id(self.observation_id, "observation_id")
        _require_aware(self.occurred_at, "occurred_at")
        if not isinstance(self.scope, ObservationScope):
            raise TypeError("scope must be ObservationScope")
        if not isinstance(self.payload, _OBSERVATION_PAYLOAD_TYPES):
            raise TypeError("payload must be an observability payload")
        if self.trace is not None and not isinstance(self.trace, TraceContext):
            raise TypeError("trace must be TraceContext or None")
        if self.schema_version != OBSERVATION_SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {OBSERVATION_SCHEMA_VERSION}"
            )
        if isinstance(self.payload, SpanObservation):
            if self.trace is None or self.trace.span_id is None:
                raise ValueError(
                    "span observation requires trace context with span_id"
                )
            if self.payload.parent_span_id == self.trace.span_id:
                raise ValueError("span cannot be its own parent")

    @property
    def kind(self) -> ObservationKind:
        return self.payload.kind


@dataclass(frozen=True, slots=True)
class ObservationBatch:
    batch_id: str
    observations: tuple[Observation, ...]

    def __post_init__(self) -> None:
        _require_opaque_id(self.batch_id, "batch_id")
        if not isinstance(self.observations, tuple):
            raise TypeError("observations must be an immutable ordered sequence")
        if not self.observations:
            raise ValueError("observation batch cannot be empty")
        if len(self.observations) > _MAX_BATCH_SIZE:
            raise ValueError(
                f"observation batch cannot exceed {_MAX_BATCH_SIZE} records"
            )
        if not all(
            isinstance(item, Observation) for item in self.observations
        ):
            raise TypeError("observation batch contains a non-Observation value")
        ids = tuple(item.observation_id for item in self.observations)
        if len(ids) != len(set(ids)):
            raise ValueError("observation ids must be unique within a batch")


@dataclass(frozen=True, slots=True, order=True)
class ObservationCursor:
    sequence: int

    def __post_init__(self) -> None:
        _require_positive_int(self.sequence, "sequence")


@dataclass(frozen=True, slots=True)
class PublicationDisposition:
    observation_id: str
    status: PublicationStatus
    cursor: ObservationCursor | None = None
    drop_reason: DropReason | None = None

    def __post_init__(self) -> None:
        _require_opaque_id(self.observation_id, "observation_id")
        _require_enum(self.status, PublicationStatus, "status")
        if self.cursor is not None and not isinstance(
            self.cursor,
            ObservationCursor,
        ):
            raise TypeError("cursor must be ObservationCursor or None")
        if self.drop_reason is not None:
            _require_enum(self.drop_reason, DropReason, "drop_reason")
        if self.status in {
            PublicationStatus.ACCEPTED,
            PublicationStatus.DUPLICATE,
        }:
            if self.cursor is None:
                raise ValueError(
                    "accepted or duplicate disposition requires a cursor"
                )
            if self.drop_reason is not None:
                raise ValueError(
                    "accepted or duplicate disposition cannot carry drop_reason"
                )
        else:
            if self.cursor is not None:
                raise ValueError("dropped disposition cannot carry a cursor")
            if self.drop_reason is None:
                raise ValueError("dropped disposition requires drop_reason")


@dataclass(frozen=True, slots=True)
class PublicationReceipt:
    batch_id: str
    dispositions: tuple[PublicationDisposition, ...]
    completed_at: datetime

    def __post_init__(self) -> None:
        _require_opaque_id(self.batch_id, "batch_id")
        _require_aware(self.completed_at, "completed_at")
        if not isinstance(self.dispositions, tuple):
            raise TypeError("dispositions must be an immutable ordered sequence")
        if not self.dispositions:
            raise ValueError("publication receipt cannot be empty")
        if not all(
            isinstance(item, PublicationDisposition)
            for item in self.dispositions
        ):
            raise TypeError("receipt contains a non-disposition value")
        ids = tuple(item.observation_id for item in self.dispositions)
        if len(ids) != len(set(ids)):
            raise ValueError("receipt disposition ids must be unique")

    @property
    def accepted_count(self) -> int:
        return sum(
            item.status is PublicationStatus.ACCEPTED
            for item in self.dispositions
        )

    @property
    def duplicate_count(self) -> int:
        return sum(
            item.status is PublicationStatus.DUPLICATE
            for item in self.dispositions
        )

    @property
    def dropped_count(self) -> int:
        return sum(
            item.status is PublicationStatus.DROPPED
            for item in self.dispositions
        )


@dataclass(frozen=True, slots=True)
class RecordedObservation:
    """One admitted observation at its provider cursor.

    ``digest`` and ``previous_digest`` are optional and travel together. When present they
    make the provider's record a hash chain: ``digest`` covers this record and
    ``previous_digest``, which is the ``digest`` of the record admitted immediately before
    it (or ``GENESIS_DIGEST`` for the first). A reader verifies a chain with
    ``observability.chain.verify_record_chain``. Records without digests are valid and
    simply make no integrity claim.
    """

    cursor: ObservationCursor
    observation: Observation
    admitted_at: datetime
    digest: str | None = None
    previous_digest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.cursor, ObservationCursor):
            raise TypeError("cursor must be ObservationCursor")
        if not isinstance(self.observation, Observation):
            raise TypeError("observation must be Observation")
        _require_aware(self.admitted_at, "admitted_at")
        if (self.digest is None) != (self.previous_digest is None):
            raise ValueError("digest and previous_digest must be set together")
        for name in ("digest", "previous_digest"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, str) or _DIGEST_PATTERN.fullmatch(value) is None
            ):
                raise ValueError(f"{name} must be 64 lowercase hexadecimal characters")


@dataclass(frozen=True, slots=True)
class ReplayRequest:
    after: ObservationCursor | None = None
    limit: int = 100

    def __post_init__(self) -> None:
        if self.after is not None and not isinstance(
            self.after,
            ObservationCursor,
        ):
            raise TypeError("after must be ObservationCursor or None")
        _require_positive_int(self.limit, "limit")
        if self.limit > _MAX_REPLAY_LIMIT:
            raise ValueError(f"limit cannot exceed {_MAX_REPLAY_LIMIT}")


@dataclass(frozen=True, slots=True)
class ReplayGap:
    requested_after: ObservationCursor | None
    oldest_available: ObservationCursor

    def __post_init__(self) -> None:
        if self.requested_after is not None and not isinstance(
            self.requested_after,
            ObservationCursor,
        ):
            raise TypeError("requested_after must be ObservationCursor or None")
        if not isinstance(self.oldest_available, ObservationCursor):
            raise TypeError("oldest_available must be ObservationCursor")
        if self.requested_after is None:
            if self.oldest_available.sequence <= 1:
                raise ValueError("replay gap requires an evicted earlier record")
        elif (
            self.requested_after.sequence
            >= self.oldest_available.sequence - 1
        ):
            raise ValueError(
                "replay gap requires missing records after requested cursor"
            )


@dataclass(frozen=True, slots=True)
class ReplayPage:
    records: tuple[RecordedObservation, ...]
    next_cursor: ObservationCursor | None
    oldest_available: ObservationCursor | None
    gap: ReplayGap | None
    end_of_stream: bool

    def __post_init__(self) -> None:
        if not isinstance(self.end_of_stream, bool):
            raise TypeError("end_of_stream must be boolean")
        if not isinstance(self.records, tuple):
            raise TypeError("records must be an immutable ordered sequence")
        if not all(
            isinstance(item, RecordedObservation) for item in self.records
        ):
            raise TypeError("replay page contains a non-record value")
        sequences = tuple(item.cursor.sequence for item in self.records)
        if sequences != tuple(sorted(sequences)):
            raise ValueError("replay records must be in ascending cursor order")
        if len(sequences) != len(set(sequences)):
            raise ValueError("replay records cannot repeat a cursor")
        if self.next_cursor is not None and not isinstance(
            self.next_cursor,
            ObservationCursor,
        ):
            raise TypeError("next_cursor must be ObservationCursor or None")
        if self.oldest_available is not None and not isinstance(
            self.oldest_available,
            ObservationCursor,
        ):
            raise TypeError(
                "oldest_available must be ObservationCursor or None"
            )
        if self.records:
            if self.next_cursor != self.records[-1].cursor:
                raise ValueError(
                    "next_cursor must equal the last returned record cursor"
                )
            if self.oldest_available is None:
                raise ValueError(
                    "records require an oldest_available cursor"
                )
            if (
                self.oldest_available.sequence
                > self.records[0].cursor.sequence
            ):
                raise ValueError(
                    "oldest_available cannot follow the first returned record"
                )
        if self.gap is not None:
            if not isinstance(self.gap, ReplayGap):
                raise TypeError("gap must be ReplayGap or None")
            if self.oldest_available != self.gap.oldest_available:
                raise ValueError(
                    "gap and page must agree on oldest_available"
                )


@dataclass(frozen=True, slots=True)
class FlushRequest:
    deadline: datetime | None = None

    def __post_init__(self) -> None:
        _require_optional_aware(self.deadline, "deadline")


@dataclass(frozen=True, slots=True)
class FlushResult:
    status: FlushStatus
    completed_at: datetime
    exported_count: int
    pending_count: int
    dropped_count: int
    through: ObservationCursor | None = None

    def __post_init__(self) -> None:
        _require_enum(self.status, FlushStatus, "status")
        _require_aware(self.completed_at, "completed_at")
        _require_non_negative_int(self.exported_count, "exported_count")
        _require_non_negative_int(self.pending_count, "pending_count")
        _require_non_negative_int(self.dropped_count, "dropped_count")
        if self.through is not None and not isinstance(
            self.through,
            ObservationCursor,
        ):
            raise TypeError("through must be ObservationCursor or None")
        if self.status is FlushStatus.DRAINED and self.pending_count:
            raise ValueError("drained flush cannot have pending records")
        if self.status is FlushStatus.TIMED_OUT and not self.pending_count:
            raise ValueError("timed-out flush requires pending records")
        if self.status is FlushStatus.PARTIAL and not (
            self.pending_count or self.dropped_count
        ):
            raise ValueError(
                "partial flush requires pending or dropped records"
            )


@dataclass(frozen=True, slots=True)
class CloseRequest:
    deadline: datetime | None = None
    drain: bool = True

    def __post_init__(self) -> None:
        _require_optional_aware(self.deadline, "deadline")
        if not isinstance(self.drain, bool):
            raise TypeError("drain must be boolean")


@dataclass(frozen=True, slots=True)
class CloseResult:
    completed_at: datetime
    already_closed: bool
    flush: FlushResult

    def __post_init__(self) -> None:
        _require_aware(self.completed_at, "completed_at")
        if not isinstance(self.already_closed, bool):
            raise TypeError("already_closed must be boolean")
        if not isinstance(self.flush, FlushResult):
            raise TypeError("flush must be FlushResult")


class ObservabilityError(RuntimeError):
    """Base failure for observability provider lifecycle operations."""


class ProviderClosedError(ObservabilityError):
    """Publication was attempted after the provider reached terminal close."""
