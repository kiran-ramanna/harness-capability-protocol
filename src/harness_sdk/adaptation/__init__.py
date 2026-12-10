"""Adaptation — an external caller selects the representation in both directions.

The measured dimensions do not cover this family, so it has no mapping row.
``protocol_adaptation`` now carries the completed Pass 2 model and Python binding:
an accepted profile pins ordered inbound/outbound dialect layers, and an explicit
cursor preserves correlation, event provenance, sequence, and terminal state while
core remains dialect-agnostic.
"""

from __future__ import annotations

from harness_sdk.adaptation.protocol_adaptation import (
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
    ProtocolAdaptationProvider,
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
