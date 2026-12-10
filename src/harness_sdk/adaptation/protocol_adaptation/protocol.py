"""Protocol surface for the protocol-adaptation capability.

See the package docstring (``harness_sdk.adaptation.protocol_adaptation``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.adaptation.protocol_adaptation.models import (
    AcceptedTurn,
    RenderRequest,
    RenderResult,
    WireRequest,
)


@runtime_checkable
class ProtocolAdaptationProvider(Protocol):
    """Python structural interface for bidirectional protocol adaptation."""

    def accept_turn(
        self,
        request: WireRequest,
    ) -> AcceptedTurn:
        """Decode one selected inbound profile and bind its reply dialect.

        The operation preserves the native operation and correlation, returns
        fresh normalized messages, and performs no I/O or host-state lookup.
        The selected profile remains fixed for the exchange. Unsupported
        operations raise typed adaptation errors instead of being reinterpreted.
        """
        ...

    def render_event(
        self,
        request: RenderRequest,
    ) -> RenderResult:
        """Render one ordered core event and advance explicit terminal state.

        Every returned frame retains the binding, source event, exact outbound
        layers, correlation, and contiguous frame sequence. Delivery remains
        outside the operation. Rendering returns a complete frame batch and
        advanced cursor or raises before returning; a closed cursor cannot
        render another event.
        """
        ...
