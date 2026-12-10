"""Tool ecosystem combines remote federation with loop-local substitution.

``ToolFederationProvider`` covers the process boundary. The harness selects a
remote endpoint, discovers declarations, resolves authentication, invokes a
named tool with arguments, and receives a native result. It does not own the
live catalog or decisions made inside the agent loop.

``ToolEcosystemProvider`` inherits that boundary and adds revisioned catalog
contribution, argument validation, authorization, ordered execution, and result
projection. Those operations use live turn state and therefore remain
loop-local substitution concerns.

Normative contract
------------------

The language-neutral model is defined in this docstring. A declaration
contains stable
identity, JSON schema, source route, availability, scheduling and effect
hints; it never contains an in-process callable. A catalog contribution is a
revisioned snapshot or delta. A call is parsed before construction, validated
before policy, authorized before side effects, executed as an ordered stream,
and projected into the shared conversation Message model only at the final
normalization boundary.

Federation keeps protocol mechanics outside the loop. Initial and refresh
authentication are phases of one auth request. Transient and pooled invocation
are session policies on one remote invocation. Tool-level error results remain
native results; authentication, connection, timeout, and protocol failures are
classified federation errors.

Substitution owns the live decisions. Invalid, denied, pending, cancelled,
timed-out, or failed policy outcomes never authorize execution. Execution
emits one start event, zero or more progress/partial events, then exactly one
terminal event, with nothing after terminal. Client-hosted execution ends in a
typed delegation request. Result projection preserves call correlation and
error/media state, enforces the effective inline limit, and reports
truncation/offload rather than silently changing content.

``harness_sdk.model.message.ToolResultMessage`` is reused.
Protocol-native tool roles, serialized arguments, and execution sidecars
require an explicit adapter;
``harness_sdk/model/wire.py:to_wire`` starts after that
normalization and cannot replace it.

Python binding
--------------

This capability is a package: ``models`` carries the recursive JSON aliases,
frozen dataclasses, ``StrEnum`` classifications, and classified exceptions;
``protocol`` carries the ``@runtime_checkable`` Protocol definitions. This
module re-exports both in full, so every existing import path
(``harness_sdk.federation.tool_ecosystem.X``) continues to
resolve exactly as it did when this capability was one file. Recursive JSON
aliases contain no ``Any``. These are Python representations, not
requirements that another language use dataclasses, exceptions, tuples, or
structural typing.

Both Protocols are ``@runtime_checkable``. Runtime membership checks only
attribute presence; the conformance fixture checks signatures, lifecycle
ordering, policy enforcement, result projection, and a known-bad adapter.

This module deliberately declares no ``CAPABILITY_*`` value. The two Protocols
expose the process-boundary half and the complete dimension directly.
"""

from __future__ import annotations

from harness_sdk.federation.tool_ecosystem.models import (
    ApprovalDisposition,
    CatalogChangeKind,
    ClientToolRequest,
    JsonObject,
    JsonScalar,
    JsonValue,
    NativeContentKind,
    NativeToolContent,
    NativeToolResult,
    RemoteAuthenticationError,
    RemoteAuthHeaders,
    RemoteAuthReason,
    RemoteAuthRequest,
    RemoteAuthState,
    RemoteAuthTarget,
    RemoteConnectionError,
    RemoteProtocolError,
    RemoteSessionCloseRequest,
    RemoteSessionCloseResult,
    RemoteSessionMode,
    RemoteSessionPolicy,
    RemoteTimeoutError,
    RemoteToolDescriptor,
    RemoteToolDiscoveryRequest,
    RemoteToolDiscoveryResult,
    RemoteToolEndpoint,
    RemoteToolInvocationRequest,
    ToolApprovalRequest,
    ToolApprovalResponse,
    ToolArgumentIssue,
    ToolArgumentValidationError,
    ToolArtifactReference,
    ToolAuthorization,
    ToolAuthorizationError,
    ToolAvailability,
    ToolCall,
    ToolCallIdentityError,
    ToolCallValidationRequest,
    ToolCatalogConflictError,
    ToolCatalogContribution,
    ToolCatalogError,
    ToolCatalogRequest,
    ToolCatalogRevisionError,
    ToolDeclaration,
    ToolDiagnosticAction,
    ToolEcosystemError,
    ToolEffectHints,
    ToolExecutionEvent,
    ToolExecutionMode,
    ToolExecutionRequest,
    ToolExecutionStarted,
    ToolExecutionTerminal,
    ToolExecutionTerminalDisposition,
    ToolFailure,
    ToolFailureKind,
    ToolFederationError,
    ToolPartialResult,
    ToolPolicyContext,
    ToolPolicyDecision,
    ToolPolicyDisposition,
    ToolPolicyRequest,
    ToolProgressUpdate,
    ToolProjectionDisposition,
    ToolResultDiagnostic,
    ToolResultLimit,
    ToolResultProjection,
    ToolResultProjectionRequest,
    ToolRoute,
    ToolScope,
    ToolSourceKind,
    ValidatedToolCall,
)
from harness_sdk.federation.tool_ecosystem.protocol import (
    ToolEcosystemProvider,
    ToolFederationProvider,
)

__all__ = [
    "ApprovalDisposition",
    "CatalogChangeKind",
    "ClientToolRequest",
    "JsonObject",
    "JsonScalar",
    "JsonValue",
    "NativeContentKind",
    "NativeToolContent",
    "NativeToolResult",
    "RemoteAuthHeaders",
    "RemoteAuthReason",
    "RemoteAuthRequest",
    "RemoteAuthState",
    "RemoteAuthTarget",
    "RemoteAuthenticationError",
    "RemoteConnectionError",
    "RemoteProtocolError",
    "RemoteSessionCloseRequest",
    "RemoteSessionCloseResult",
    "RemoteSessionMode",
    "RemoteSessionPolicy",
    "RemoteTimeoutError",
    "RemoteToolDescriptor",
    "RemoteToolDiscoveryRequest",
    "RemoteToolDiscoveryResult",
    "RemoteToolEndpoint",
    "RemoteToolInvocationRequest",
    "ToolApprovalRequest",
    "ToolApprovalResponse",
    "ToolArgumentIssue",
    "ToolArgumentValidationError",
    "ToolArtifactReference",
    "ToolAuthorization",
    "ToolAuthorizationError",
    "ToolAvailability",
    "ToolCall",
    "ToolCallIdentityError",
    "ToolCallValidationRequest",
    "ToolCatalogConflictError",
    "ToolCatalogContribution",
    "ToolCatalogError",
    "ToolCatalogRequest",
    "ToolCatalogRevisionError",
    "ToolDeclaration",
    "ToolDiagnosticAction",
    "ToolEcosystemError",
    "ToolEcosystemProvider",
    "ToolEffectHints",
    "ToolExecutionEvent",
    "ToolExecutionMode",
    "ToolExecutionRequest",
    "ToolExecutionStarted",
    "ToolExecutionTerminal",
    "ToolExecutionTerminalDisposition",
    "ToolFailure",
    "ToolFailureKind",
    "ToolFederationError",
    "ToolFederationProvider",
    "ToolPartialResult",
    "ToolPolicyContext",
    "ToolPolicyDecision",
    "ToolPolicyDisposition",
    "ToolPolicyRequest",
    "ToolProgressUpdate",
    "ToolProjectionDisposition",
    "ToolResultDiagnostic",
    "ToolResultLimit",
    "ToolResultProjection",
    "ToolResultProjectionRequest",
    "ToolRoute",
    "ToolScope",
    "ToolSourceKind",
    "ValidatedToolCall",
]
