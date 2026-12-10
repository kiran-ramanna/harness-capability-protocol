"""Data models for the protocol-adaptation capability.

See the package docstring (``harness_sdk.adaptation.protocol_adaptation``)
for the normative contract. This module holds the capability constant, closed
classifications, typed exceptions, and immutable records the protocol operates
on; it defines no ``Protocol``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeAlias

from harness_sdk.common.trace import TraceContext, is_trace_id
from harness_sdk.model.message import Message

CAPABILITY_ADAPTATION = "adaptation"


JsonValue: TypeAlias = (
    "str"
    " | int"
    " | float"
    " | bool"
    " | None"
    " | Mapping[str, JsonValue]"
    " | tuple[JsonValue, ...]"
)

EventPayload: TypeAlias = "Message | JsonValue"


class TransportKind(StrEnum):
    """Generic carrier already accepted and owned by the host."""

    HTTP = "http"
    WEBSOCKET = "websocket"
    STDIO = "stdio"
    OTHER = "other"


class ResponseMode(StrEnum):
    """Permitted lifecycle for the bound outbound response."""

    SINGLE = "single"
    STREAM = "stream"


class TurnIntent(StrEnum):
    """Small core-facing classification of a dialect-native operation."""

    START = "start"
    CONTINUE = "continue"
    CANCEL = "cancel"
    CLIENT_RESULT = "client_result"
    INTERRUPT = "interrupt"
    RESUME = "resume"
    OTHER = "other"


class AdaptationEventKind(StrEnum):
    """Broad semantic class of one client-visible core event."""

    MESSAGE = "message"
    MESSAGE_DELTA = "message_delta"
    PROGRESS = "progress"
    TOOL = "tool"
    UI = "ui"
    CONTROL = "control"
    ERROR = "error"


class ProtocolAdaptationError(Exception):
    """Base error for inbound decoding, state validation, and rendering."""


class UnsupportedAdaptationProfileError(ProtocolAdaptationError):
    """The selected transport, dialect stack, or response mode is unsupported."""


class MalformedWireRequestError(ProtocolAdaptationError):
    """Inbound bytes cannot be decoded without guessing or changing semantics."""


class UnsupportedTurnOperationError(ProtocolAdaptationError):
    """A well-formed dialect-native operation is unsupported by the profile."""


class AdaptationStateError(ProtocolAdaptationError):
    """Binding, sequence, response-mode, or terminal state is invalid."""


class OutboundRenderingError(ProtocolAdaptationError):
    """A core event cannot be represented without losing required semantics."""


@dataclass(frozen=True)
class HeaderField:
    """One ordered wire header; duplicate names remain representable."""

    name: str
    value: str


@dataclass(frozen=True)
class DialectLayer:
    """One named representation layer, ordered outermost to innermost."""

    name: str
    version: str | None = None
    media_type: str | None = None


@dataclass(frozen=True)
class AdaptationProfile:
    """Host-selected inbound/outbound dialect and response-mode binding."""

    profile_id: str
    inbound_layers: tuple[DialectLayer, ...]
    outbound_layers: tuple[DialectLayer, ...]
    transport: TransportKind
    response_mode: ResponseMode


@dataclass(frozen=True)
class WireRequest:
    """Generic transport capture presented for dialect-specific acceptance."""

    exchange_id: str
    profile: AdaptationProfile
    method: str
    target: str
    body: bytes
    headers: tuple[HeaderField, ...] = ()
    content_type: str | None = None


@dataclass(frozen=True)
class ExtensionField:
    """One explicitly namespaced dialect value without a common record field."""

    namespace: str
    name: str
    value: JsonValue


@dataclass(frozen=True)
class TurnCorrelation:
    """Stable inbound identities that must survive every outbound frame.

    ``trace_id`` is deliberately **unvalidated**. This dimension normalizes foreign
    protocol dialects, and a caller correlating with a UUID or an opaque vendor string
    is not malformed -- it is the case adaptation exists to handle. The value is
    preserved verbatim so it can be echoed back to whoever sent it.

    That is a different question from whether ``observability`` can use it, which is
    what :meth:`as_trace_context` answers. Before this bridge existed the two questions
    shared one field, so a trace id could survive adaptation and then be rejected by
    the dimension that exists to observe it.
    """

    conversation_id: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    message_id: str | None = None
    response_to_message_id: str | None = None
    trace_id: str | None = None

    def as_trace_context(self) -> TraceContext | None:
        """The inbound trace id as W3C trace context, or ``None`` if it is not one.

        ``None`` rather than an exception, following ``CostObservation.as_quantity``:
        a value that cannot be expressed in the shared vocabulary crosses as ``None``,
        not as a guess and not as a crash. A foreign correlation value is still a
        perfectly good correlation value -- it is just not a trace.
        """
        if not is_trace_id(self.trace_id):
            return None
        assert self.trace_id is not None
        return TraceContext(trace_id=self.trace_id)


@dataclass(frozen=True)
class CallerContext:
    """Normalized caller presentation and application-scope facts."""

    user_id: str | None = None
    locale: str | None = None
    applications: tuple[str, ...] = ()
    client_context: tuple[ExtensionField, ...] = ()


@dataclass(frozen=True)
class TargetContext:
    """Normalized agent, deployment, instance, and domain target."""

    agent_id: str | None = None
    deployment_id: str | None = None
    instance_id: str | None = None
    instance_url: str | None = None
    domain: str | None = None


@dataclass(frozen=True)
class TurnBinding:
    """Immutable reply authority established by one accepted exchange."""

    binding_id: str
    profile: AdaptationProfile
    correlation: TurnCorrelation


@dataclass(frozen=True)
class RenderCursor:
    """Explicit functional state for event order, frame order, and closure."""

    binding_id: str
    next_event_sequence: int = 0
    next_frame_sequence: int = 0
    closed: bool = False


@dataclass(frozen=True)
class AcceptedTurn:
    """Normalized core input plus its immutable outbound binding and cursor."""

    binding: TurnBinding
    cursor: RenderCursor
    intent: TurnIntent
    native_operation: str
    current_input: Message | None = None
    history: tuple[Message, ...] = ()
    attachment_ids: tuple[str, ...] = ()
    caller: CallerContext = field(default_factory=CallerContext)
    target: TargetContext = field(default_factory=TargetContext)
    extensions: tuple[ExtensionField, ...] = ()


@dataclass(frozen=True)
class AdaptationEvent:
    """One ordered, client-visible semantic event emitted by core."""

    event_id: str
    sequence: int
    kind: AdaptationEventKind
    payload: EventPayload = None
    message_id: str | None = None
    stop_reason: str | None = None
    terminal: bool = False


@dataclass(frozen=True)
class RenderRequest:
    """Exact binding/cursor plus the next semantic event to render."""

    binding: TurnBinding
    cursor: RenderCursor
    event: AdaptationEvent


@dataclass(frozen=True)
class WireFrame:
    """One fresh dialect frame with complete provenance sidecars."""

    binding_id: str
    source_event_id: str
    sequence: int
    layers: tuple[DialectLayer, ...]
    correlation: TurnCorrelation
    media_type: str
    body: bytes
    event_name: str | None = None
    headers: tuple[HeaderField, ...] = ()
    terminal: bool = False


@dataclass(frozen=True)
class RenderResult:
    """Complete frame batch for one event and the advanced render cursor."""

    frames: tuple[WireFrame, ...]
    cursor: RenderCursor
