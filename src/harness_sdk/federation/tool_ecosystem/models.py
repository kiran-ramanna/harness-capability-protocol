"""Data models for the tool-ecosystem capability.

See the package docstring (``harness_sdk.federation.tool_ecosystem``)
for the normative contract. This module holds the recursive JSON aliases, validators,
closed classifications, immutable records, and typed exceptions the protocol operates
on; it defines no ``Protocol`` and declares no ``CAPABILITY_*`` value.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeAlias

from harness_sdk.common.artifact import ArtifactLifetime, ArtifactReference
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.remote import RemoteAuthHeaders as RemoteAuthHeaders
from harness_sdk.common.remote import RemoteAuthReason as RemoteAuthReason
from harness_sdk.common.remote import RemoteAuthRequest as RemoteAuthRequest
from harness_sdk.common.remote import RemoteAuthState as RemoteAuthState
from harness_sdk.common.remote import RemoteAuthTarget as RemoteAuthTarget
from harness_sdk.common.remote import RemoteEndpoint
from harness_sdk.model.message import ToolResultMessage

JsonScalar: TypeAlias = None | bool | int | float | str
JsonValue: TypeAlias = (
    "JsonScalar | tuple[JsonValue, ...] | Mapping[str, JsonValue]"
)
JsonObject: TypeAlias = "Mapping[str, JsonValue]"


def _require_non_empty(value: object, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")


def _require_optional_non_empty(value: str | None, field_name: str) -> None:
    if value is not None:
        _require_non_empty(value, field_name)


def _require_positive(value: object, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


def _require_non_negative(value: object, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field_name} must be a non-negative integer")


def _require_object_schema(schema: JsonObject, field_name: str) -> None:
    if not isinstance(schema, Mapping):
        raise ValueError(f"{field_name} must be a JSON object")
    if schema.get("type") != "object":
        raise ValueError(f"{field_name} must declare a JSON object root")


class ToolSourceKind(StrEnum):
    LOCAL = "local"
    REMOTE = "remote"
    CLIENT = "client"
    SUB_AGENT = "sub_agent"


class ToolExecutionMode(StrEnum):
    SEQUENTIAL = "sequential"
    PARALLEL = "parallel"


class ToolAvailability(StrEnum):
    ACTIVE = "active"
    DEFERRED = "deferred"
    UNAVAILABLE = "unavailable"


class CatalogChangeKind(StrEnum):
    SNAPSHOT = "snapshot"
    DELTA = "delta"


class RemoteSessionMode(StrEnum):
    TRANSIENT = "transient"
    POOLED = "pooled"


class NativeContentKind(StrEnum):
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"
    RESOURCE = "resource"
    STRUCTURED = "structured"


class ToolPolicyDisposition(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"
    DEFER = "defer"


class ApprovalDisposition(StrEnum):
    APPROVED = "approved"
    DENIED = "denied"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class ToolFailureKind(StrEnum):
    TOOL = "tool"
    TRANSPORT = "transport"
    POLICY = "policy"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    UNSUPPORTED = "unsupported"


class ToolExecutionTerminalDisposition(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    DELEGATED = "delegated"
    DENIED = "denied"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class ToolProjectionDisposition(StrEnum):
    INLINE = "inline"
    TRUNCATED = "truncated"
    OFFLOADED = "offloaded"


class ToolDiagnosticAction(StrEnum):
    PRESERVED = "preserved"
    TEXTUALIZED = "textualized"
    TRUNCATED = "truncated"
    OFFLOADED = "offloaded"


@dataclass(frozen=True)
class ToolScope:
    """Live catalog and call scope, reduced to the embedded execution identity.

    Every member this record carried is now an identity member, so it holds exactly one
    field. It is kept as a named record rather than replaced by a bare
    ``ExecutionIdentity`` so that each operation's signature still names *what* it scopes,
    and so a later tool-specific member has somewhere to go.
    ``harness_sdk/substitution/memory_management.py:UserMemoryScope`` is the
    precedent and has the same shape.

    The previous field names survive as read-only delegating properties: every existing
    reader keeps working, and nothing can set a session id on a scope independently of
    the identity it belongs to.

    Presence of turn and agent is still required here, unlike on ``ExecutionIdentity``
    where both are optional. Both operations that take a scope — catalog
    contribution and a tool call — happen inside one turn served by one agent, so the
    dimension's own invariant is retained rather than widened by the migration.
    """

    identity: ExecutionIdentity

    def __post_init__(self) -> None:
        if not self.identity.is_turn_scoped:
            raise ValueError("ToolScope.identity must name a session and a turn")
        agent_id = self.identity.agent_id
        if agent_id is None:
            raise ValueError("ToolScope.identity.agent_id must be a non-empty string")
        _require_non_empty(agent_id, "ToolScope.identity.agent_id")

    @property
    def session_id(self) -> str | None:
        return self.identity.session_id

    @property
    def turn_id(self) -> str | None:
        return self.identity.turn_id

    @property
    def agent_id(self) -> str | None:
        return self.identity.agent_id

    @property
    def principal_id(self) -> str | None:
        return self.identity.principal_id

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id


@dataclass(frozen=True)
class ToolEffectHints:
    read_only: bool = False
    destructive: bool = False
    open_world: bool = False
    mutable: bool = False


@dataclass(frozen=True)
class ToolRoute:
    kind: ToolSourceKind
    binding_id: str

    def __post_init__(self) -> None:
        _require_non_empty(self.binding_id, "ToolRoute.binding_id")


@dataclass(frozen=True)
class ToolDeclaration:
    tool_id: str
    name: str
    description: str
    input_schema: JsonObject
    route: ToolRoute
    execution_mode: ToolExecutionMode
    availability: ToolAvailability
    effects: ToolEffectHints
    display_name: str | None = None
    group: str = ""
    strict_arguments: bool = False
    result_limit_chars: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.tool_id, "ToolDeclaration.tool_id")
        _require_non_empty(self.name, "ToolDeclaration.name")
        _require_optional_non_empty(
            self.display_name,
            "ToolDeclaration.display_name",
        )
        _require_object_schema(
            self.input_schema,
            "ToolDeclaration.input_schema",
        )
        if self.result_limit_chars is not None:
            _require_positive(
                self.result_limit_chars,
                "ToolDeclaration.result_limit_chars",
            )


@dataclass(frozen=True)
class ToolCatalogRequest:
    scope: ToolScope
    known_revision: str | None = None
    include_deferred: bool = False

    def __post_init__(self) -> None:
        _require_optional_non_empty(
            self.known_revision,
            "ToolCatalogRequest.known_revision",
        )


@dataclass(frozen=True)
class ToolCatalogContribution:
    source_id: str
    change_kind: CatalogChangeKind
    revision: str
    base_revision: str | None = None
    upserted: tuple[ToolDeclaration, ...] = ()
    removed_tool_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty(
            self.source_id,
            "ToolCatalogContribution.source_id",
        )
        _require_non_empty(
            self.revision,
            "ToolCatalogContribution.revision",
        )
        if self.change_kind is CatalogChangeKind.SNAPSHOT:
            if self.base_revision is not None:
                raise ValueError("a catalog snapshot must not carry base_revision")
            if self.removed_tool_ids:
                raise ValueError("a catalog snapshot must not carry removals")
        elif self.base_revision is None:
            raise ValueError("a catalog delta requires base_revision")
        else:
            _require_non_empty(
                self.base_revision,
                "ToolCatalogContribution.base_revision",
            )
            if self.base_revision == self.revision:
                raise ValueError("a catalog delta must advance the revision")

        tool_ids = [item.tool_id for item in self.upserted]
        normalized_names = [item.name.casefold() for item in self.upserted]
        if len(tool_ids) != len(set(tool_ids)):
            raise ValueError("catalog upserts contain duplicate tool_id values")
        if len(normalized_names) != len(set(normalized_names)):
            raise ValueError("catalog upserts contain colliding tool names")
        for tool_id in self.removed_tool_ids:
            _require_non_empty(
                tool_id,
                "ToolCatalogContribution.removed_tool_ids item",
            )
        if len(self.removed_tool_ids) != len(set(self.removed_tool_ids)):
            raise ValueError("catalog removals contain duplicate tool ids")
        if set(tool_ids) & set(self.removed_tool_ids):
            raise ValueError("a catalog delta cannot upsert and remove the same tool")


@dataclass(frozen=True)
class RemoteToolEndpoint(RemoteEndpoint):
    """An MCP server, addressed. See :class:`~harness_sdk.common.remote.RemoteEndpoint`.

    Specialises the shared record with this dimension's protocol token. The definition
    was hoisted once a second dimension needed to address a remote provider; the name and
    the three members are unchanged, so every existing import still resolves.
    """

    protocol: str = "mcp"


@dataclass(frozen=True)
class RemoteToolDiscoveryRequest:
    endpoint: RemoteToolEndpoint
    auth_headers: RemoteAuthHeaders
    timeout_ms: int

    def __post_init__(self) -> None:
        _require_positive(
            self.timeout_ms,
            "RemoteToolDiscoveryRequest.timeout_ms",
        )


@dataclass(frozen=True)
class RemoteToolDescriptor:
    remote_name: str
    description: str
    input_schema: JsonObject
    effects: ToolEffectHints
    title: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(
            self.remote_name,
            "RemoteToolDescriptor.remote_name",
        )
        _require_optional_non_empty(
            self.title,
            "RemoteToolDescriptor.title",
        )
        _require_object_schema(
            self.input_schema,
            "RemoteToolDescriptor.input_schema",
        )


@dataclass(frozen=True)
class RemoteToolDiscoveryResult:
    endpoint_id: str
    tools: tuple[RemoteToolDescriptor, ...]

    def __post_init__(self) -> None:
        _require_non_empty(
            self.endpoint_id,
            "RemoteToolDiscoveryResult.endpoint_id",
        )
        names = [tool.remote_name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("remote discovery contains duplicate tool names")


@dataclass(frozen=True)
class RemoteSessionPolicy:
    mode: RemoteSessionMode
    scope: str = ""


@dataclass(frozen=True)
class RemoteToolInvocationRequest:
    endpoint: RemoteToolEndpoint
    auth_headers: RemoteAuthHeaders
    remote_name: str
    arguments: JsonObject
    timeout_ms: int
    session: RemoteSessionPolicy

    def __post_init__(self) -> None:
        _require_non_empty(
            self.remote_name,
            "RemoteToolInvocationRequest.remote_name",
        )
        _require_positive(
            self.timeout_ms,
            "RemoteToolInvocationRequest.timeout_ms",
        )
        if not isinstance(self.arguments, Mapping):
            raise ValueError(
                "RemoteToolInvocationRequest.arguments must be a JSON object"
            )


@dataclass(frozen=True)
class RemoteSessionCloseRequest:
    endpoint_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for endpoint_id in self.endpoint_ids:
            _require_non_empty(
                endpoint_id,
                "RemoteSessionCloseRequest.endpoint_ids item",
            )
        if len(self.endpoint_ids) != len(set(self.endpoint_ids)):
            raise ValueError("session close request contains duplicate endpoint ids")


@dataclass(frozen=True)
class RemoteSessionCloseResult:
    closed_sessions: int
    failed_endpoint_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_non_negative(
            self.closed_sessions,
            "RemoteSessionCloseResult.closed_sessions",
        )
        for endpoint_id in self.failed_endpoint_ids:
            _require_non_empty(
                endpoint_id,
                "RemoteSessionCloseResult.failed_endpoint_ids item",
            )


@dataclass(frozen=True)
class NativeToolContent:
    kind: NativeContentKind
    text: str = ""
    data: str = ""
    media_type: str = ""
    uri: str = ""
    structured: JsonValue = None

    def __post_init__(self) -> None:
        if self.kind in {NativeContentKind.IMAGE, NativeContentKind.AUDIO}:
            _require_non_empty(self.data, "NativeToolContent.data")
            _require_non_empty(
                self.media_type,
                "NativeToolContent.media_type",
            )
        elif self.kind is NativeContentKind.RESOURCE:
            _require_non_empty(self.uri, "NativeToolContent.uri")


@dataclass(frozen=True)
class NativeToolResult:
    content: tuple[NativeToolContent, ...] = ()
    structured_content: JsonValue = None
    is_error: bool = False
    source_status: str = ""


@dataclass(frozen=True)
class ToolCall:
    invocation_id: str
    tool_id: str
    tool_name: str
    arguments: JsonObject
    scope: ToolScope
    catalog_revision: str

    def __post_init__(self) -> None:
        _require_non_empty(self.invocation_id, "ToolCall.invocation_id")
        _require_non_empty(self.tool_id, "ToolCall.tool_id")
        _require_non_empty(self.tool_name, "ToolCall.tool_name")
        _require_non_empty(
            self.catalog_revision,
            "ToolCall.catalog_revision",
        )
        if not isinstance(self.arguments, Mapping):
            raise ValueError("ToolCall.arguments must be a parsed JSON object")


@dataclass(frozen=True)
class ToolCallValidationRequest:
    declaration: ToolDeclaration
    call: ToolCall


@dataclass(frozen=True)
class ToolArgumentIssue:
    path: str
    code: str
    message: str

    def __post_init__(self) -> None:
        _require_non_empty(self.path, "ToolArgumentIssue.path")
        _require_non_empty(self.code, "ToolArgumentIssue.code")
        _require_non_empty(self.message, "ToolArgumentIssue.message")


@dataclass(frozen=True)
class ValidatedToolCall:
    call: ToolCall
    normalized_arguments: JsonObject
    adjustments: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.normalized_arguments, Mapping):
            raise ValueError(
                "ValidatedToolCall.normalized_arguments must be a JSON object"
            )
        for adjustment in self.adjustments:
            _require_non_empty(
                adjustment,
                "ValidatedToolCall.adjustments item",
            )


@dataclass(frozen=True)
class ToolPolicyContext:
    interactive: bool
    autonomous: bool
    channel: str
    labels: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_non_empty(self.channel, "ToolPolicyContext.channel")
        for name, value in self.labels.items():
            _require_non_empty(name, "ToolPolicyContext label name")
            if not isinstance(value, str):
                raise ValueError("ToolPolicyContext label values must be strings")


@dataclass(frozen=True)
class ToolApprovalRequest:
    approval_id: str
    invocation_id: str
    prompt: str
    expires_at_ms: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty(
            self.approval_id,
            "ToolApprovalRequest.approval_id",
        )
        _require_non_empty(
            self.invocation_id,
            "ToolApprovalRequest.invocation_id",
        )
        _require_non_empty(self.prompt, "ToolApprovalRequest.prompt")
        if self.expires_at_ms is not None:
            _require_positive(
                self.expires_at_ms,
                "ToolApprovalRequest.expires_at_ms",
            )


@dataclass(frozen=True)
class ToolApprovalResponse:
    approval_id: str
    invocation_id: str
    disposition: ApprovalDisposition
    principal_id: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(
            self.approval_id,
            "ToolApprovalResponse.approval_id",
        )
        _require_non_empty(
            self.invocation_id,
            "ToolApprovalResponse.invocation_id",
        )
        _require_optional_non_empty(
            self.principal_id,
            "ToolApprovalResponse.principal_id",
        )


@dataclass(frozen=True)
class ToolAuthorization:
    decision_id: str
    invocation_id: str
    tool_id: str
    tool_name: str
    catalog_revision: str
    effective_arguments: JsonObject
    approved_by: str | None = None
    expires_at_ms: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty(
            self.decision_id,
            "ToolAuthorization.decision_id",
        )
        _require_non_empty(
            self.invocation_id,
            "ToolAuthorization.invocation_id",
        )
        _require_non_empty(self.tool_id, "ToolAuthorization.tool_id")
        _require_non_empty(self.tool_name, "ToolAuthorization.tool_name")
        _require_non_empty(
            self.catalog_revision,
            "ToolAuthorization.catalog_revision",
        )
        if not isinstance(self.effective_arguments, Mapping):
            raise ValueError(
                "ToolAuthorization.effective_arguments must be a JSON object"
            )
        _require_optional_non_empty(
            self.approved_by,
            "ToolAuthorization.approved_by",
        )
        if self.expires_at_ms is not None:
            _require_positive(
                self.expires_at_ms,
                "ToolAuthorization.expires_at_ms",
            )


@dataclass(frozen=True)
class ToolPolicyRequest:
    declaration: ToolDeclaration
    call: ValidatedToolCall
    context: ToolPolicyContext
    approval: ToolApprovalResponse | None = None


@dataclass(frozen=True)
class ToolPolicyDecision:
    disposition: ToolPolicyDisposition
    reason: str
    authorization: ToolAuthorization | None = None
    approval_request: ToolApprovalRequest | None = None
    retry_after_ms: int | None = None

    def __post_init__(self) -> None:
        _require_non_empty(self.reason, "ToolPolicyDecision.reason")
        if self.retry_after_ms is not None:
            _require_non_negative(
                self.retry_after_ms,
                "ToolPolicyDecision.retry_after_ms",
            )
            if self.disposition is not ToolPolicyDisposition.DEFER:
                raise ValueError("only a defer decision may carry retry_after_ms")
        if self.disposition is ToolPolicyDisposition.ALLOW:
            if self.authorization is None or self.approval_request is not None:
                raise ValueError(
                    "an allow decision requires authorization and no approval request"
                )
        elif self.disposition is ToolPolicyDisposition.REQUIRE_APPROVAL:
            if self.approval_request is None or self.authorization is not None:
                raise ValueError(
                    "a require_approval decision requires an approval request "
                    "and no authorization"
                )
        elif self.authorization is not None or self.approval_request is not None:
            raise ValueError(
                "deny and defer decisions carry neither authorization nor approval request"
            )


@dataclass(frozen=True)
class ToolExecutionRequest:
    declaration: ToolDeclaration
    authorization: ToolAuthorization
    timeout_ms: int

    def __post_init__(self) -> None:
        _require_positive(
            self.timeout_ms,
            "ToolExecutionRequest.timeout_ms",
        )
        if (
            self.authorization.tool_id != self.declaration.tool_id
            or self.authorization.tool_name != self.declaration.name
        ):
            raise ValueError(
                "execution authorization does not match the declaration"
            )


@dataclass(frozen=True)
class ToolExecutionStarted:
    invocation_id: str
    sequence: int
    source: ToolSourceKind

    def __post_init__(self) -> None:
        _require_non_empty(
            self.invocation_id,
            "ToolExecutionStarted.invocation_id",
        )
        _require_non_negative(
            self.sequence,
            "ToolExecutionStarted.sequence",
        )


@dataclass(frozen=True)
class ToolProgressUpdate:
    invocation_id: str
    sequence: int
    text: str
    progress_id: str | None = None

    def __post_init__(self) -> None:
        _require_non_empty(
            self.invocation_id,
            "ToolProgressUpdate.invocation_id",
        )
        _require_non_negative(
            self.sequence,
            "ToolProgressUpdate.sequence",
        )
        _require_non_empty(self.text, "ToolProgressUpdate.text")
        _require_optional_non_empty(
            self.progress_id,
            "ToolProgressUpdate.progress_id",
        )


@dataclass(frozen=True)
class ToolPartialResult:
    invocation_id: str
    sequence: int
    result: NativeToolResult

    def __post_init__(self) -> None:
        _require_non_empty(
            self.invocation_id,
            "ToolPartialResult.invocation_id",
        )
        _require_non_negative(
            self.sequence,
            "ToolPartialResult.sequence",
        )


@dataclass(frozen=True)
class ToolFailure:
    kind: ToolFailureKind
    code: str
    message: str
    retryable: bool = False

    def __post_init__(self) -> None:
        _require_non_empty(self.code, "ToolFailure.code")
        _require_non_empty(self.message, "ToolFailure.message")


@dataclass(frozen=True)
class ClientToolRequest:
    client_id: str
    invocation_id: str
    tool_name: str
    arguments: JsonObject
    input_schema: JsonObject

    def __post_init__(self) -> None:
        _require_non_empty(self.client_id, "ClientToolRequest.client_id")
        _require_non_empty(
            self.invocation_id,
            "ClientToolRequest.invocation_id",
        )
        _require_non_empty(self.tool_name, "ClientToolRequest.tool_name")
        if not isinstance(self.arguments, Mapping):
            raise ValueError("ClientToolRequest.arguments must be a JSON object")
        _require_object_schema(
            self.input_schema,
            "ClientToolRequest.input_schema",
        )


@dataclass(frozen=True)
class ToolExecutionTerminal:
    invocation_id: str
    sequence: int
    disposition: ToolExecutionTerminalDisposition
    result: NativeToolResult | None = None
    failure: ToolFailure | None = None
    delegation: ClientToolRequest | None = None

    def __post_init__(self) -> None:
        _require_non_empty(
            self.invocation_id,
            "ToolExecutionTerminal.invocation_id",
        )
        _require_non_negative(
            self.sequence,
            "ToolExecutionTerminal.sequence",
        )
        if self.disposition is ToolExecutionTerminalDisposition.COMPLETED:
            if (
                self.result is None
                or self.failure is not None
                or self.delegation is not None
            ):
                raise ValueError(
                    "a completed terminal event requires only a native result"
                )
        elif self.disposition is ToolExecutionTerminalDisposition.DELEGATED:
            if (
                self.delegation is None
                or self.result is not None
                or self.failure is not None
            ):
                raise ValueError(
                    "a delegated terminal event requires only a client request"
                )
        elif self.failure is None or self.delegation is not None:
            raise ValueError(
                "a non-completed terminal event requires a failure and no delegation"
            )
        elif (
            self.disposition is not ToolExecutionTerminalDisposition.FAILED
            and self.result is not None
        ):
            raise ValueError("only failed terminal events may retain a partial result")


ToolExecutionEvent: TypeAlias = (
    ToolExecutionStarted
    | ToolProgressUpdate
    | ToolPartialResult
    | ToolExecutionTerminal
)


@dataclass(frozen=True)
class ToolResultLimit:
    max_inline_chars: int
    preview_chars: int
    offload_allowed: bool

    def __post_init__(self) -> None:
        _require_positive(
            self.max_inline_chars,
            "ToolResultLimit.max_inline_chars",
        )
        _require_non_negative(
            self.preview_chars,
            "ToolResultLimit.preview_chars",
        )
        if self.preview_chars > self.max_inline_chars:
            raise ValueError(
                "ToolResultLimit.preview_chars cannot exceed max_inline_chars"
            )


@dataclass(frozen=True)
class ToolArtifactReference:
    """Where an offloaded tool result went, and how long it stays there.

    ``lifetime`` defaults to the *narrowest* value rather than the most convenient
    one. A consumer that assumes an artifact lasts longer than it does stores a
    locator that later fails to resolve, at a point far from the cause; a consumer
    that assumes it lasts less long copies content it need not have copied. The
    second is wasteful, the first is a bug, so silence means ``TURN`` and a provider
    that retains artifacts longer says so explicitly.
    """

    artifact_id: str
    locator: str
    media_type: str
    original_characters: int
    lifetime: ArtifactLifetime = ArtifactLifetime.TURN

    def as_reference(self) -> ArtifactReference:
        """Project onto the shared core in :mod:`harness_sdk.common.artifact`."""
        return ArtifactReference(
            artifact_id=self.artifact_id,
            locator=self.locator,
            media_type=self.media_type,
            lifetime=self.lifetime,
        )

    def __post_init__(self) -> None:
        _require_non_empty(
            self.artifact_id,
            "ToolArtifactReference.artifact_id",
        )
        _require_non_empty(
            self.locator,
            "ToolArtifactReference.locator",
        )
        _require_non_empty(
            self.media_type,
            "ToolArtifactReference.media_type",
        )
        _require_non_negative(
            self.original_characters,
            "ToolArtifactReference.original_characters",
        )
        lifetime: object = self.lifetime
        if not isinstance(lifetime, ArtifactLifetime):
            raise ValueError(
                "ToolArtifactReference.lifetime must be an ArtifactLifetime"
            )


@dataclass(frozen=True)
class ToolResultDiagnostic:
    code: str
    action: ToolDiagnosticAction
    detail: str

    def __post_init__(self) -> None:
        _require_non_empty(self.code, "ToolResultDiagnostic.code")
        _require_non_empty(self.detail, "ToolResultDiagnostic.detail")


@dataclass(frozen=True)
class ToolResultProjectionRequest:
    declaration: ToolDeclaration
    call: ValidatedToolCall
    terminal: ToolExecutionTerminal
    limit: ToolResultLimit

    def __post_init__(self) -> None:
        invocation_id = self.call.call.invocation_id
        if self.terminal.invocation_id != invocation_id:
            raise ValueError(
                "projection terminal invocation does not match the validated call"
            )
        if (
            self.call.call.tool_id != self.declaration.tool_id
            or self.call.call.tool_name != self.declaration.name
        ):
            raise ValueError(
                "projection declaration does not match the validated call"
            )


@dataclass(frozen=True)
class ToolResultProjection:
    invocation_id: str
    message: ToolResultMessage
    disposition: ToolProjectionDisposition
    original_characters: int
    retained_characters: int
    artifact: ToolArtifactReference | None = None
    diagnostics: tuple[ToolResultDiagnostic, ...] = ()

    def __post_init__(self) -> None:
        _require_non_empty(
            self.invocation_id,
            "ToolResultProjection.invocation_id",
        )
        _require_non_negative(
            self.original_characters,
            "ToolResultProjection.original_characters",
        )
        _require_non_negative(
            self.retained_characters,
            "ToolResultProjection.retained_characters",
        )
        if self.retained_characters > self.original_characters:
            raise ValueError(
                "retained result characters cannot exceed original characters"
            )
        if (
            self.disposition is ToolProjectionDisposition.OFFLOADED
            and self.artifact is None
        ):
            raise ValueError("an offloaded projection requires an artifact reference")
        if (
            self.disposition is not ToolProjectionDisposition.OFFLOADED
            and self.artifact is not None
        ):
            raise ValueError(
                "only an offloaded projection may carry an artifact reference"
            )
        self.message.validate()


class ToolEcosystemError(RuntimeError):
    """Base error for normalized tool-ecosystem boundary failures."""


class ToolCatalogError(ToolEcosystemError):
    """Base error for catalog merge, identity, and revision failures."""


class ToolCatalogConflictError(ToolCatalogError):
    """A contribution collides with an existing declaration."""


class ToolCatalogRevisionError(ToolCatalogError):
    """A delta's base revision does not match host state."""


class ToolCallIdentityError(ToolEcosystemError):
    """A call does not match its declaration or catalog revision."""


class ToolArgumentValidationError(ToolEcosystemError, ValueError):
    """A parsed argument object does not satisfy the declaration schema."""

    def __init__(
        self,
        *,
        invocation_id: str,
        issues: tuple[ToolArgumentIssue, ...],
    ) -> None:
        _require_non_empty(
            invocation_id,
            "ToolArgumentValidationError.invocation_id",
        )
        if not issues:
            raise ValueError(
                "ToolArgumentValidationError requires at least one issue"
            )
        self.invocation_id = invocation_id
        self.issues = issues
        detail = "; ".join(
            f"{issue.path}: {issue.message}" for issue in issues
        )
        super().__init__(f"invalid arguments for {invocation_id}: {detail}")


class ToolAuthorizationError(ToolEcosystemError):
    """Execution was attempted without a valid matching authorization."""


class ToolFederationError(ToolEcosystemError):
    """Base for classified remote transport failures."""

    def __init__(
        self,
        message: str,
        *,
        endpoint_id: str,
        status_code: int,
        retryable: bool,
    ) -> None:
        _require_non_empty(message, "ToolFederationError.message")
        _require_non_empty(endpoint_id, "ToolFederationError.endpoint_id")
        _require_positive(status_code, "ToolFederationError.status_code")
        super().__init__(message)
        self.message = message
        self.endpoint_id = endpoint_id
        self.status_code = status_code
        self.retryable = retryable


class RemoteAuthenticationError(ToolFederationError):
    def __init__(
        self,
        message: str,
        *,
        endpoint_id: str,
        status_code: int = 401,
    ) -> None:
        super().__init__(
            message,
            endpoint_id=endpoint_id,
            status_code=status_code,
            retryable=False,
        )


class RemoteConnectionError(ToolFederationError):
    def __init__(self, message: str, *, endpoint_id: str) -> None:
        super().__init__(
            message,
            endpoint_id=endpoint_id,
            status_code=503,
            retryable=True,
        )


class RemoteTimeoutError(ToolFederationError):
    def __init__(self, message: str, *, endpoint_id: str) -> None:
        super().__init__(
            message,
            endpoint_id=endpoint_id,
            status_code=504,
            retryable=True,
        )


class RemoteProtocolError(ToolFederationError):
    def __init__(
        self,
        message: str,
        *,
        endpoint_id: str,
        status_code: int = 500,
        retryable: bool = False,
    ) -> None:
        super().__init__(
            message,
            endpoint_id=endpoint_id,
            status_code=status_code,
            retryable=retryable,
        )
