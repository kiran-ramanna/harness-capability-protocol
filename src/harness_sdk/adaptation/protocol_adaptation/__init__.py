"""Protocol adaptation — something else calls in, and the capability fixes
the wire format in both directions.

An adaptation capability receives a request initiated outside the harness. It
decodes the selected inbound dialect into normalized turn data and binds the
outbound dialect for every reply. The same capability renders ordered core
events back into that bound format. It does not choose the caller or translate
only one leg of the exchange.

Federation has the opposite direction. There, the harness selects and calls a
peer, and only a narrow name, arguments, and result cross the boundary.
Adaptation serves a peer that selected and called the harness, so it must
preserve operation, correlation, layer, sequence, and terminal-state facts
across both wire directions.

Normative contract
------------------

Adaptation is a pure, bidirectional translation boundary. The host captures
generic transport facts, assigns an exchange identifier, and selects an
``AdaptationProfile``. The profile fixes ordered inbound and outbound dialect
layers plus single or streamed response mode. The provider may reject that
profile but may not silently substitute another. Layer order is outermost to
innermost, so nested envelopes and payloads keep every representation layer
visible.

``accept_turn`` decodes body bytes, preserves the dialect-native operation,
classifies its core intent, normalizes carried messages into the ratified
``Message`` model, extracts correlation/caller/target/attachment/extension
records, and returns an immutable ``TurnBinding`` plus open ``RenderCursor``.
It does not load history, retrieve attachments, call core, or access global
request state.

Core carries the binding and cursor beside one turn and emits ordered
``AdaptationEvent`` records. ``render_event`` converts one event into one or
more fresh ``WireFrame`` records in the exact outbound layer stack and returns
the advanced cursor. Every frame retains binding, source-event, correlation,
layer, and sequence provenance. A stream has zero or more update events and
exactly one terminal event. A single response has exactly one event and it is
terminal. Rendering after closure, sequence gaps, and binding/cursor mismatch
are typed state errors.

The provider performs no network, queue, cache, filesystem, clock, random,
``ContextVar``, or ``ExecutionContext`` I/O. Inputs and nested message objects
are read-only; outputs are fresh. Rendering returns a complete frame batch or
raises before returning. Delivery, retry, disconnect, backpressure, HTTP,
SSE, WebSocket, and stdio lifecycle, authentication, orchestration, model
selection, safety, memory, tool execution, persistence, and observability
remain outside.

Python binding
--------------

This capability is a package: ``models`` carries the frozen dataclasses,
tuples, ``StrEnum`` classifications, and typed exceptions; ``protocol`` carries
the ``@runtime_checkable`` Protocol definitions. This module re-exports both in
full, so every existing import path (``harness_sdk.adaptation.protocol_adaptation.X``)
continues to resolve exactly as it did when this capability was one file.
``@dataclass(frozen=True)`` records and tuples express immutable ordered record
boundaries; ``StrEnum`` expresses normative classifications; ``bytes`` carries
the undecoded wire body; and recursive ``JsonValue`` supplies a bounded value
type only inside named extension and event fields. The enclosed ratified
``Message`` remains mutable, so deep non-mutation is a behavioral provider
obligation rather than a property conferred by a frozen wrapper.

``ProtocolAdaptationProvider`` is structural; implementations need not inherit
from it. ``@runtime_checkable`` checks member presence only. The conformance
fixture checks profile pinning, correlation and source-event provenance,
sequence advancement, terminal closure, typed rejection, and nested
non-mutation.

Synchronous methods, tuple, dataclass, enum, exception, module, and class names
are Python binding choices. Another language may use equivalent records,
ordered collections, tagged failures, and effects. Profile fields, layer
order, ownership, normalization, immutable binding/cursor lifecycle,
provenance, terminal rules, and failure distinctions are normative.
"""

from __future__ import annotations

from harness_sdk.adaptation.protocol_adaptation.models import (
    CAPABILITY_ADAPTATION,
    AcceptedTurn,
    AdaptationEvent,
    AdaptationEventKind,
    AdaptationProfile,
    AdaptationStateError,
    CallerContext,
    DialectLayer,
    EventPayload,
    ExtensionField,
    HeaderField,
    JsonValue,
    MalformedWireRequestError,
    OutboundRenderingError,
    ProtocolAdaptationError,
    RenderCursor,
    RenderRequest,
    RenderResult,
    ResponseMode,
    TargetContext,
    TransportKind,
    TurnBinding,
    TurnCorrelation,
    TurnIntent,
    UnsupportedAdaptationProfileError,
    UnsupportedTurnOperationError,
    WireFrame,
    WireRequest,
)
from harness_sdk.adaptation.protocol_adaptation.protocol import (
    ProtocolAdaptationProvider,
)

__all__ = [
    "CAPABILITY_ADAPTATION",
    "AcceptedTurn",
    "AdaptationEvent",
    "AdaptationEventKind",
    "AdaptationProfile",
    "AdaptationStateError",
    "CallerContext",
    "DialectLayer",
    "EventPayload",
    "ExtensionField",
    "HeaderField",
    "JsonValue",
    "MalformedWireRequestError",
    "OutboundRenderingError",
    "ProtocolAdaptationError",
    "ProtocolAdaptationProvider",
    "RenderCursor",
    "RenderRequest",
    "RenderResult",
    "ResponseMode",
    "TargetContext",
    "TransportKind",
    "TurnBinding",
    "TurnCorrelation",
    "TurnIntent",
    "UnsupportedAdaptationProfileError",
    "UnsupportedTurnOperationError",
    "WireFrame",
    "WireRequest",
]
