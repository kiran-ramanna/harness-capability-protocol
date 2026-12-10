"""Protocol surface for the tool-ecosystem capability.

See the package docstring (``harness_sdk.federation.tool_ecosystem``)
for the normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from harness_sdk.federation.tool_ecosystem.models import (
    NativeToolResult,
    RemoteAuthHeaders,
    RemoteAuthRequest,
    RemoteAuthState,
    RemoteAuthTarget,
    RemoteSessionCloseRequest,
    RemoteSessionCloseResult,
    RemoteToolDiscoveryRequest,
    RemoteToolDiscoveryResult,
    RemoteToolInvocationRequest,
    ToolCallValidationRequest,
    ToolCatalogContribution,
    ToolCatalogRequest,
    ToolExecutionEvent,
    ToolExecutionRequest,
    ToolPolicyDecision,
    ToolPolicyRequest,
    ToolResultProjection,
    ToolResultProjectionRequest,
    ValidatedToolCall,
)


@runtime_checkable
class ToolFederationProvider(Protocol):
    """Process-boundary operations for harness-selected remote tools."""

    async def discover_remote_tools(
        self,
        request: RemoteToolDiscoveryRequest,
    ) -> RemoteToolDiscoveryResult:
        """Fetch protocol declarations without assigning catalog identity.

        Descriptors retain remote names and schemas. Stable catalog identity
        is assigned later by loop-side catalog assembly.
        """
        ...

    async def resolve_remote_auth(
        self,
        request: RemoteAuthRequest,
    ) -> RemoteAuthState:
        """Resolve initial or refresh authentication as one lifecycle.

        Both reasons return the same explicit credential and login state, so a
        provider can preserve authentication continuity across retries.
        """
        ...

    def build_remote_auth_headers(
        self,
        target: RemoteAuthTarget,
        state: RemoteAuthState,
    ) -> RemoteAuthHeaders:
        """Project resolved auth into transport headers.

        Header projection is a transport concern. It does not select an
        endpoint, refresh credentials, or perform network I/O.
        """
        ...

    async def invoke_remote_tool(
        self,
        request: RemoteToolInvocationRequest,
    ) -> NativeToolResult:
        """Invoke transiently or through a provider-owned pooled session.

        The request selects the session policy. Tool-level error results remain
        native results; transport failures raise classified federation errors.
        """
        ...

    async def close_remote_sessions(
        self,
        request: RemoteSessionCloseRequest,
    ) -> RemoteSessionCloseResult:
        """Close provider-owned pooled sessions and report the outcome.

        The result reports the number closed and identifies endpoints that
        failed, so partial shutdown remains visible to the host.
        """
        ...


@runtime_checkable
class ToolEcosystemProvider(ToolFederationProvider, Protocol):
    """Complete dimension: federation plus live-loop substitution operations."""

    async def contribute_tool_catalog(
        self,
        request: ToolCatalogRequest,
    ) -> ToolCatalogContribution:
        """Contribute a revisioned source snapshot or delta.

        A snapshot replaces one source's declarations. A delta advances its
        declared base revision. Catalog merging remains host-owned.
        """
        ...

    def validate_tool_call(
        self,
        request: ToolCallValidationRequest,
    ) -> ValidatedToolCall:
        """Validate and normalize parsed arguments before policy or execution.

        Validation applies the selected declaration's schema and records any
        normalization adjustments without authorizing or invoking the tool.
        """
        ...

    def authorize_tool_call(
        self,
        request: ToolPolicyRequest,
    ) -> ToolPolicyDecision:
        """Return allow, deny, require-approval, or defer before side effects.

        Only an allow decision carries authorization. Approval-required,
        denied, and deferred outcomes cannot authorize execution.
        """
        ...

    def execute_tool(
        self,
        request: ToolExecutionRequest,
    ) -> AsyncIterator[ToolExecutionEvent]:
        """Execute an authorized route as an ordered event stream.

        The stream starts once, remains contiguous, and ends with exactly one
        terminal event. No event may follow terminal.
        """
        ...

    def project_tool_result(
        self,
        request: ToolResultProjectionRequest,
    ) -> ToolResultProjection:
        """Normalize a terminal result into the shared Message model and limit.

        Projection preserves invocation correlation and error and media state,
        applies the effective inline limit, and reports truncation or offload.
        """
        ...
