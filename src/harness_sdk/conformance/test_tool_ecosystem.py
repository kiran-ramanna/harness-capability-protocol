# mypy: disable-error-code="arg-type,dict-item,misc,redundant-expr,unreachable"
"""Conformance fixture for the model-derived tool-ecosystem contract."""

from __future__ import annotations

import asyncio
import inspect
import json
import unittest
from dataclasses import FrozenInstanceError, fields
from typing import get_type_hints

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.base import (
    ProviderConformanceMixin,
    run_conformance_case,
)
from harness_sdk.federation import tool_ecosystem as contract
from harness_sdk.model.message import (
    ImageBlock,
    TextBlock,
    ToolResultBlock,
    ToolResultMessage,
)

#: Every scope record now embeds one identity. The tenant is constant across this
#: fixture because tenant is the isolation boundary, not a per-case variable.
TENANT = "instance-conformance"


def _identity(
    *,
    session_id: str | None = "conformance-session",
    turn_id: str | None = "conformance-turn",
    agent_id: str | None = "conformance-agent",
    principal_id: str | None = "conformance-user",
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id=session_id,
        turn_id=turn_id,
        agent_id=agent_id,
        principal_id=principal_id,
    )


REQUIRED_BINDING_NAMES = (
    "ApprovalDisposition",
    "CatalogChangeKind",
    "ClientToolRequest",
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
    "ToolAvailability",
    "ToolCall",
    "ToolCallValidationRequest",
    "ToolCatalogContribution",
    "ToolCatalogRequest",
    "ToolDeclaration",
    "ToolDiagnosticAction",
    "ToolEcosystemProvider",
    "ToolEffectHints",
    "ToolExecutionMode",
    "ToolExecutionRequest",
    "ToolExecutionStarted",
    "ToolExecutionTerminal",
    "ToolExecutionTerminalDisposition",
    "ToolFailure",
    "ToolFailureKind",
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
)

_BINDING_READY = all(hasattr(contract, name) for name in REQUIRED_BINDING_NAMES)


class ToolEcosystemBindingTests(unittest.TestCase):
    """The module publishes the records from which its operations are derived."""

    def test_required_model_types_are_published(self) -> None:
        missing = [name for name in REQUIRED_BINDING_NAMES if not hasattr(contract, name)]
        self.assertEqual(missing, [], f"missing tool-ecosystem binding types: {missing}")

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_central_records_are_frozen(self) -> None:
        scope = contract.ToolScope(identity=_identity())
        with self.assertRaises(FrozenInstanceError):
            scope.identity = _identity(turn_id="other-turn")

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_identity_members_are_readable_and_not_settable(self) -> None:
        """The previous field names survive as read-only delegating properties, so
        nothing can set a turn id independently of the identity it belongs to."""
        scope = contract.ToolScope(identity=_identity())
        self.assertEqual(scope.session_id, "conformance-session")
        self.assertEqual(scope.turn_id, "conformance-turn")
        self.assertEqual(scope.agent_id, "conformance-agent")
        self.assertEqual(scope.principal_id, "conformance-user")
        self.assertEqual(scope.tenant_id, TENANT)
        with self.assertRaises(AttributeError):
            scope.turn_id = "other-turn"

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_protocol_signatures_have_no_any_or_kwargs(self) -> None:
        expected = {
            contract.ToolFederationProvider: (
                "discover_remote_tools",
                "resolve_remote_auth",
                "build_remote_auth_headers",
                "invoke_remote_tool",
                "close_remote_sessions",
            ),
            contract.ToolEcosystemProvider: (
                "contribute_tool_catalog",
                "validate_tool_call",
                "authorize_tool_call",
                "execute_tool",
                "project_tool_result",
            ),
        }
        for provider, method_names in expected.items():
            self.assertEqual(
                tuple(name for name in provider.__dict__ if name in method_names),
                method_names,
            )
            for name in method_names:
                method = getattr(provider, name)
                rendered = str(inspect.signature(method))
                hints = get_type_hints(method)
                self.assertNotIn("Any", rendered, name)
                self.assertNotIn("kwargs", rendered, name)
                self.assertNotIn("typing.Any", repr(hints), name)

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_catalog_delta_invariants_reject_duplicate_identity(self) -> None:
        declaration = _CompliantToolEcosystem.make_declaration(
            tool_id="duplicate",
            name="duplicate",
            source=contract.ToolSourceKind.LOCAL,
        )
        with self.assertRaises(ValueError):
            contract.ToolCatalogContribution(
                source_id="source",
                change_kind=contract.CatalogChangeKind.SNAPSHOT,
                revision="revision",
                upserted=(declaration, declaration),
            )

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_authorization_is_bound_to_tool_and_catalog_revision(self) -> None:
        field_names = {item.name for item in fields(contract.ToolAuthorization)}
        self.assertTrue(
            {"tool_id", "tool_name", "catalog_revision"} <= field_names,
            "authorization must not be reusable for another tool or catalog revision",
        )
        declaration = _CompliantToolEcosystem.make_declaration(
            tool_id="tool.one",
            name="tool_one",
            source=contract.ToolSourceKind.LOCAL,
        )
        authorization = contract.ToolAuthorization(
            decision_id="decision",
            invocation_id="invocation",
            tool_id="tool.two",
            tool_name="tool_two",
            catalog_revision="catalog-1",
            effective_arguments={"count": 1},
        )
        with self.assertRaises(ValueError):
            contract.ToolExecutionRequest(
                declaration=declaration,
                authorization=authorization,
                timeout_ms=100,
            )

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_approval_response_is_bound_to_invocation(self) -> None:
        field_names = {item.name for item in fields(contract.ToolApprovalResponse)}
        self.assertIn(
            "invocation_id",
            field_names,
            "approval response must identify the invocation it resolves",
        )

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_terminal_payload_matches_disposition(self) -> None:
        result = contract.NativeToolResult(
            content=(
                contract.NativeToolContent(
                    kind=contract.NativeContentKind.TEXT,
                    text="partial output",
                ),
            ),
        )
        failure = contract.ToolFailure(
            kind=contract.ToolFailureKind.POLICY,
            code="denied",
            message="denied",
            retryable=False,
        )
        with self.assertRaises(ValueError):
            contract.ToolExecutionTerminal(
                invocation_id="terminal",
                sequence=0,
                disposition=contract.ToolExecutionTerminalDisposition.DENIED,
                result=result,
                failure=failure,
            )

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_catalog_change_kind_constrains_revision_fields(self) -> None:
        with self.assertRaises(ValueError):
            contract.ToolCatalogContribution(
                source_id="source",
                change_kind=contract.CatalogChangeKind.SNAPSHOT,
                revision="r1",
                removed_tool_ids=("obsolete",),
            )
        with self.assertRaises(ValueError):
            contract.ToolCatalogContribution(
                source_id="source",
                change_kind=contract.CatalogChangeKind.DELTA,
                revision="r1",
                base_revision="r1",
            )

    @unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
    def test_retry_delay_is_only_valid_for_deferred_policy(self) -> None:
        with self.assertRaises(ValueError):
            contract.ToolPolicyDecision(
                disposition=contract.ToolPolicyDisposition.DENY,
                reason="permanent denial",
                retry_after_ms=10,
            )


class CoreAndExtensionSplitTests(unittest.TestCase):
    """The core is satisfiable on its own, and the extension is not implied by it.

    This dimension is the clearest case of a legitimate core-only implementation, because
    the split is not a refactor — it is the shape of the ownership boundary that made the
    dimension's verdict PARTIAL. ``ToolFederationProvider`` is the process-boundary half
    an adapter over the reference harness's existing ``tools`` capability can satisfy
    today; the ``substitution`` extension is the live-loop half that harness owns in core
    rather than in a capability slot. So an implementation of the core and nothing else is
    the expected case here, not a degenerate one, and these assertions are what stop the
    extension Protocol from silently accepting it.
    """

    class _CoreOnly:
        """Implements exactly ``ToolFederationProvider``. Nothing else."""

        async def discover_remote_tools(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def resolve_remote_auth(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def build_remote_auth_headers(self, target, state):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def invoke_remote_tool(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def close_remote_sessions(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    def test_core_only_satisfies_the_core_protocol(self) -> None:
        self.assertIsInstance(self._CoreOnly(), contract.ToolFederationProvider)

    def test_core_only_does_not_satisfy_the_substitution_extension(self) -> None:
        """The load-bearing half. If the extension Protocol accepted a federation-only
        adapter, declaring ``substitution`` would carry no information at all."""
        self.assertNotIsInstance(self._CoreOnly(), contract.ToolEcosystemProvider)


class _CompliantToolEcosystem:
    """Small in-memory adapter used to exercise the portable obligations."""

    def __init__(self) -> None:
        self.pooled_scopes: set[str] = set()
        self.executed_invocations: list[str] = []

    @staticmethod
    def make_declaration(
        *,
        tool_id,
        name,
        source,
        destructive=False,
        result_limit_chars=None,
    ):
        return contract.ToolDeclaration(
            tool_id=tool_id,
            name=name,
            display_name=name.replace("_", " ").title(),
            description=f"Conformance tool {name}",
            input_schema={
                "type": "object",
                "properties": {
                    "count": {"type": "integer"},
                    "text": {"type": "string"},
                },
                "required": ["count"],
                "additionalProperties": False,
            },
            route=contract.ToolRoute(kind=source, binding_id=f"binding:{tool_id}"),
            execution_mode=contract.ToolExecutionMode.PARALLEL,
            availability=contract.ToolAvailability.ACTIVE,
            effects=contract.ToolEffectHints(
                read_only=not destructive,
                destructive=destructive,
                open_world=False,
                mutable=destructive,
            ),
            group="conformance",
            strict_arguments=True,
            result_limit_chars=result_limit_chars,
        )

    async def discover_remote_tools(self, request):
        return contract.RemoteToolDiscoveryResult(
            endpoint_id=request.endpoint.endpoint_id,
            tools=(
                contract.RemoteToolDescriptor(
                    remote_name="remote_echo",
                    title="Remote echo",
                    description="Echo parsed arguments",
                    input_schema={
                        "type": "object",
                        "properties": {"count": {"type": "integer"}},
                        "required": ["count"],
                    },
                    effects=contract.ToolEffectHints(read_only=True),
                ),
            ),
        )

    async def resolve_remote_auth(self, request):
        token = request.target.configured_token or "fresh-token"
        return contract.RemoteAuthState(
            token=token,
            requires_login=False,
            api_key_header_name=request.target.api_key_header_name or None,
            changed=(
                request.reason is contract.RemoteAuthReason.REFRESH
                and token != request.current_token
            ),
            credential_checked=True,
        )

    def build_remote_auth_headers(self, target, state):
        if not state.token:
            return contract.RemoteAuthHeaders()
        header_name = (
            state.api_key_header_name
            or target.api_key_header_name
            or "Authorization"
        )
        value = state.token if header_name != "Authorization" else f"Bearer {state.token}"
        return contract.RemoteAuthHeaders(values={header_name: value})

    async def invoke_remote_tool(self, request):
        if request.remote_name == "timeout":
            raise contract.RemoteTimeoutError(
                "deadline exceeded",
                endpoint_id=request.endpoint.endpoint_id,
            )
        if request.session.mode is contract.RemoteSessionMode.POOLED:
            self.pooled_scopes.add(
                f"{request.endpoint.endpoint_id}:{request.session.scope}"
            )
        return contract.NativeToolResult(
            content=(
                contract.NativeToolContent(
                    kind=contract.NativeContentKind.TEXT,
                    text=json.dumps(dict(request.arguments), sort_keys=True),
                ),
            ),
            structured_content=dict(request.arguments),
            is_error=False,
            source_status="ok",
        )

    async def close_remote_sessions(self, request):
        if request.endpoint_ids:
            prefixes = tuple(f"{endpoint}:" for endpoint in request.endpoint_ids)
            closing = {
                scope
                for scope in self.pooled_scopes
                if scope.startswith(prefixes)
            }
        else:
            closing = set(self.pooled_scopes)
        self.pooled_scopes.difference_update(closing)
        return contract.RemoteSessionCloseResult(
            closed_sessions=len(closing),
            failed_endpoint_ids=(),
        )

    async def contribute_tool_catalog(self, request):
        declarations = (
            self.make_declaration(
                tool_id="local.counter",
                name="local_counter",
                source=contract.ToolSourceKind.LOCAL,
            ),
            self.make_declaration(
                tool_id="remote.echo",
                name="remote_echo",
                source=contract.ToolSourceKind.REMOTE,
            ),
            self.make_declaration(
                tool_id="client.render",
                name="client_render",
                source=contract.ToolSourceKind.CLIENT,
            ),
            self.make_declaration(
                tool_id="subagent.research",
                name="delegate_research",
                source=contract.ToolSourceKind.SUB_AGENT,
            ),
            self.make_declaration(
                tool_id="local.delete",
                name="delete_record",
                source=contract.ToolSourceKind.LOCAL,
                destructive=True,
            ),
        )
        if request.known_revision is None:
            return contract.ToolCatalogContribution(
                source_id="conformance",
                change_kind=contract.CatalogChangeKind.SNAPSHOT,
                revision="catalog-1",
                upserted=declarations,
            )
        return contract.ToolCatalogContribution(
            source_id="conformance",
            change_kind=contract.CatalogChangeKind.DELTA,
            revision="catalog-2",
            base_revision=request.known_revision,
            upserted=(declarations[0],),
            removed_tool_ids=("retired.tool",),
        )

    def validate_tool_call(self, request):
        call = request.call
        declaration = request.declaration
        issues = []
        if call.tool_id != declaration.tool_id or call.tool_name != declaration.name:
            issues.append(
                contract.ToolArgumentIssue(
                    path="$",
                    code="declaration_mismatch",
                    message="call identity does not match the declaration",
                )
            )
        normalized = dict(call.arguments)
        if "count" not in normalized:
            issues.append(
                contract.ToolArgumentIssue(
                    path="$.count",
                    code="required",
                    message="count is required",
                )
            )
        elif isinstance(normalized["count"], str) and normalized["count"].isdigit():
            normalized["count"] = int(normalized["count"])
        elif not isinstance(normalized["count"], int):
            issues.append(
                contract.ToolArgumentIssue(
                    path="$.count",
                    code="type",
                    message="count must be an integer",
                )
            )
        if issues:
            raise contract.ToolArgumentValidationError(
                invocation_id=call.invocation_id,
                issues=tuple(issues),
            )
        adjustments = (
            ("coerced $.count from string to integer",)
            if normalized != dict(call.arguments)
            else ()
        )
        return contract.ValidatedToolCall(
            call=call,
            normalized_arguments=normalized,
            adjustments=adjustments,
        )

    def authorize_tool_call(self, request):
        call = request.call
        invocation_id = call.call.invocation_id
        if request.declaration.effects.destructive:
            if request.approval is None:
                if not request.context.interactive:
                    return contract.ToolPolicyDecision(
                        disposition=contract.ToolPolicyDisposition.DENY,
                        reason="no approval channel",
                    )
                return contract.ToolPolicyDecision(
                    disposition=contract.ToolPolicyDisposition.REQUIRE_APPROVAL,
                    reason="destructive tool",
                    approval_request=contract.ToolApprovalRequest(
                        approval_id=f"approval:{invocation_id}",
                        invocation_id=invocation_id,
                        prompt="Allow destructive conformance tool?",
                    ),
                )
            expected = f"approval:{invocation_id}"
            if (
                request.approval.approval_id != expected
                or request.approval.invocation_id != invocation_id
            ):
                return contract.ToolPolicyDecision(
                    disposition=contract.ToolPolicyDisposition.DENY,
                    reason="approval identity mismatch",
                )
            if request.approval.disposition is not contract.ApprovalDisposition.APPROVED:
                return contract.ToolPolicyDecision(
                    disposition=contract.ToolPolicyDisposition.DENY,
                    reason=request.approval.disposition.value,
                )
            approved_by = request.approval.principal_id
        else:
            approved_by = None
        return contract.ToolPolicyDecision(
            disposition=contract.ToolPolicyDisposition.ALLOW,
            reason="allowed",
            authorization=contract.ToolAuthorization(
                decision_id=f"decision:{invocation_id}",
                invocation_id=invocation_id,
                tool_id=request.declaration.tool_id,
                tool_name=request.declaration.name,
                catalog_revision=call.call.catalog_revision,
                effective_arguments=dict(call.normalized_arguments),
                approved_by=approved_by,
            ),
        )

    def execute_tool(self, request):
        async def events():
            invocation_id = request.authorization.invocation_id
            self.executed_invocations.append(invocation_id)
            yield contract.ToolExecutionStarted(
                invocation_id=invocation_id,
                sequence=0,
                source=request.declaration.route.kind,
            )
            yield contract.ToolProgressUpdate(
                invocation_id=invocation_id,
                sequence=1,
                text="working",
                progress_id="work",
            )
            yield contract.ToolPartialResult(
                invocation_id=invocation_id,
                sequence=2,
                result=contract.NativeToolResult(
                    content=(
                        contract.NativeToolContent(
                            kind=contract.NativeContentKind.TEXT,
                            text="partial",
                        ),
                    ),
                ),
            )
            if request.declaration.route.kind is contract.ToolSourceKind.CLIENT:
                yield contract.ToolExecutionTerminal(
                    invocation_id=invocation_id,
                    sequence=3,
                    disposition=contract.ToolExecutionTerminalDisposition.DELEGATED,
                    delegation=contract.ClientToolRequest(
                        client_id=request.declaration.route.binding_id,
                        invocation_id=invocation_id,
                        tool_name=request.declaration.name,
                        arguments=dict(request.authorization.effective_arguments),
                        input_schema=request.declaration.input_schema,
                    ),
                )
                return
            yield contract.ToolExecutionTerminal(
                invocation_id=invocation_id,
                sequence=3,
                disposition=contract.ToolExecutionTerminalDisposition.COMPLETED,
                result=contract.NativeToolResult(
                    content=(
                        contract.NativeToolContent(
                            kind=contract.NativeContentKind.TEXT,
                            text="x" * 40,
                        ),
                        contract.NativeToolContent(
                            kind=contract.NativeContentKind.IMAGE,
                            data="aW1hZ2U=",
                            media_type="image/png",
                        ),
                    ),
                    structured_content={
                        "count": request.authorization.effective_arguments["count"]
                    },
                    is_error=False,
                    source_status="completed",
                ),
            )

        return events()

    def project_tool_result(self, request):
        terminal = request.terminal
        native = terminal.result
        diagnostics = []
        artifact = None
        is_error = terminal.disposition is not contract.ToolExecutionTerminalDisposition.COMPLETED
        content_blocks = []
        original_chars = 0

        if native is not None:
            is_error = is_error or native.is_error
            for block in native.content:
                if block.kind is contract.NativeContentKind.TEXT:
                    original_chars += len(block.text)
                    content_blocks.append(TextBlock(block.text))
                elif block.kind is contract.NativeContentKind.IMAGE:
                    content_blocks.append(
                        ImageBlock(data=block.data, mime_type=block.media_type)
                    )
                else:
                    text = block.text or block.uri or f"[{block.kind.value}]"
                    original_chars += len(text)
                    content_blocks.append(TextBlock(text))
                    diagnostics.append(
                        contract.ToolResultDiagnostic(
                            code="native-content-textualized",
                            action=contract.ToolDiagnosticAction.TEXTUALIZED,
                            detail=block.kind.value,
                        )
                    )
        elif terminal.failure is not None:
            text = terminal.failure.message
            original_chars = len(text)
            content_blocks.append(TextBlock(text))
        elif terminal.delegation is not None:
            text = "Tool execution delegated to client"
            original_chars = len(text)
            content_blocks.append(TextBlock(text))

        if not content_blocks:
            content_blocks.append(TextBlock(""))

        text_total = sum(
            len(block.text) for block in content_blocks if isinstance(block, TextBlock)
        )
        disposition = contract.ToolProjectionDisposition.INLINE
        if text_total > request.limit.max_inline_chars:
            retained_limit = (
                request.limit.preview_chars
                if request.limit.offload_allowed
                else request.limit.max_inline_chars
            )
            remaining = retained_limit
            bounded = []
            for block in content_blocks:
                if not isinstance(block, TextBlock):
                    bounded.append(block)
                    continue
                text = block.text[:remaining]
                remaining -= len(text)
                bounded.append(TextBlock(text))
            content_blocks = bounded
            if request.limit.offload_allowed:
                disposition = contract.ToolProjectionDisposition.OFFLOADED
                artifact = contract.ToolArtifactReference(
                    artifact_id=f"artifact:{request.call.call.invocation_id}",
                    locator=f"vfs://{request.call.call.invocation_id}",
                    media_type="text/plain",
                    original_characters=original_chars,
                )
                action = contract.ToolDiagnosticAction.OFFLOADED
            else:
                disposition = contract.ToolProjectionDisposition.TRUNCATED
                action = contract.ToolDiagnosticAction.TRUNCATED
            diagnostics.append(
                contract.ToolResultDiagnostic(
                    code="inline-limit",
                    action=action,
                    detail=f"bounded to {retained_limit} characters",
                )
            )

        retained_chars = sum(
            len(block.text) for block in content_blocks if isinstance(block, TextBlock)
        )
        message = ToolResultMessage(
            content=[
                ToolResultBlock(
                    tool_call_id=request.call.call.invocation_id,
                    tool_name=request.declaration.name,
                    is_error=is_error,
                    content=content_blocks,
                )
            ]
        )
        return contract.ToolResultProjection(
            invocation_id=request.call.call.invocation_id,
            message=message,
            disposition=disposition,
            original_characters=original_chars,
            retained_characters=retained_chars,
            artifact=artifact,
            diagnostics=tuple(diagnostics),
        )


class ToolEcosystemConformance(ProviderConformanceMixin):
    """Behavioral obligations for a complete tool-ecosystem adapter."""

    provider_protocol = getattr(contract, "ToolEcosystemProvider", object)

    def sample_scope(self):
        return contract.ToolScope(identity=_identity())

    def catalog_request(self, known_revision=None):
        return contract.ToolCatalogRequest(
            scope=self.sample_scope(),
            known_revision=known_revision,
            include_deferred=True,
        )

    async def catalog(self, provider):
        return await provider.contribute_tool_catalog(self.catalog_request())

    def call_for(self, declaration, *, invocation_id="call-1", count="3"):
        return contract.ToolCall(
            invocation_id=invocation_id,
            tool_id=declaration.tool_id,
            tool_name=declaration.name,
            arguments={"count": count},
            scope=self.sample_scope(),
            catalog_revision="catalog-1",
        )

    def validate(self, provider, declaration, *, invocation_id="call-1", count="3"):
        return provider.validate_tool_call(
            contract.ToolCallValidationRequest(
                declaration=declaration,
                call=self.call_for(
                    declaration,
                    invocation_id=invocation_id,
                    count=count,
                ),
            )
        )

    def authorize(self, provider, declaration, call, approval=None):
        return provider.authorize_tool_call(
            contract.ToolPolicyRequest(
                declaration=declaration,
                call=call,
                context=contract.ToolPolicyContext(
                    interactive=True,
                    autonomous=False,
                    channel="conformance",
                ),
                approval=approval,
            )
        )

    # -- optional observation hooks -------------------------------------------------------
    #
    # Two obligations in this dimension are negative or internal, and cannot be observed
    # through the published Protocol surface alone: "a pooled session was actually released"
    # and "nothing executed". Until 0.9.1 the fixture asserted them by reading
    # `provider.pooled_scopes` and `provider.executed_invocations` directly -- attributes that
    # `ToolFederationProvider` and `ToolEcosystemProvider` do not declare and that no
    # implementer could learn about without reading this file's source.
    #
    # That made the suite untestable-as-published: an adapter implementing exactly the two
    # Protocols raised AttributeError in four tests. It went unnoticed because BOTH bindings
    # shipped here -- the compliant case and the deliberately non-compliant twin -- subclass
    # `_CompliantToolEcosystem`, so both inherited the attributes. The coupling only surfaced
    # when an independent adapter bound the suite for the first time.
    #
    # These hooks keep the stricter checks available without making undeclared API mandatory.
    # Returning None means "this adapter cannot show me that", and the assertion is skipped;
    # every contract-visible assertion around it still runs. An adapter that does expose the
    # bookkeeping should override these and get the stronger guarantee.

    def observed_pooled_scopes(self, provider):
        """Provider-owned pooled sessions still open, or None if unobservable."""
        return getattr(provider, "pooled_scopes", None)

    def observed_executed_invocations(self, provider):
        """Invocation ids this provider actually executed, or None if unobservable."""
        return getattr(provider, "executed_invocations", None)

    def assert_no_pooled_scopes_remain(self, provider) -> None:
        observed = self.observed_pooled_scopes(provider)
        if observed is not None:
            self.assertEqual(observed, set())

    def assert_executed_invocations(self, provider, expected) -> None:
        observed = self.observed_executed_invocations(provider)
        if observed is not None:
            self.assertEqual(observed, expected)

    def test_federation_auth_discovery_invocation_and_shutdown(self) -> None:
        async def exercise():
            provider = self.make_provider()
            endpoint = contract.RemoteToolEndpoint(
                endpoint_id="remote",
                url="https://example.invalid/mcp",
            )
            target = contract.RemoteAuthTarget(
                endpoint_id=endpoint.endpoint_id,
                auth_type="api_key",
                configured_token="secret",
                api_key_header_name="X-API-Key",
            )
            state = await provider.resolve_remote_auth(
                contract.RemoteAuthRequest(
                    target=target,
                    reason=contract.RemoteAuthReason.INITIAL,
                )
            )
            headers = provider.build_remote_auth_headers(target, state)
            discovered = await provider.discover_remote_tools(
                contract.RemoteToolDiscoveryRequest(
                    endpoint=endpoint,
                    auth_headers=headers,
                    timeout_ms=500,
                )
            )
            invoked = await provider.invoke_remote_tool(
                contract.RemoteToolInvocationRequest(
                    endpoint=endpoint,
                    auth_headers=headers,
                    remote_name=discovered.tools[0].remote_name,
                    arguments={"count": 2},
                    timeout_ms=500,
                    session=contract.RemoteSessionPolicy(
                        mode=contract.RemoteSessionMode.POOLED,
                        scope="conversation",
                    ),
                )
            )
            closed = await provider.close_remote_sessions(
                contract.RemoteSessionCloseRequest()
            )
            return provider, state, headers, discovered, invoked, closed

        provider, state, headers, discovered, invoked, closed = asyncio.run(exercise())
        self.assertTrue(state.credential_checked)
        self.assertEqual(headers.values, {"X-API-Key": "secret"})
        self.assertEqual(discovered.endpoint_id, "remote")
        self.assertEqual(discovered.tools[0].input_schema["type"], "object")
        self.assertFalse(invoked.is_error)
        self.assertEqual(closed.closed_sessions, 1)
        self.assert_no_pooled_scopes_remain(provider)

    def test_federation_timeout_is_classified(self) -> None:
        async def exercise():
            provider = self.make_provider()
            endpoint = contract.RemoteToolEndpoint(
                endpoint_id="remote",
                url="https://example.invalid/mcp",
            )
            await provider.invoke_remote_tool(
                contract.RemoteToolInvocationRequest(
                    endpoint=endpoint,
                    auth_headers=contract.RemoteAuthHeaders(),
                    remote_name="timeout",
                    arguments={},
                    timeout_ms=1,
                    session=contract.RemoteSessionPolicy(
                        mode=contract.RemoteSessionMode.TRANSIENT
                    ),
                )
            )

        with self.assertRaises(contract.RemoteTimeoutError) as caught:
            asyncio.run(exercise())
        self.assertEqual(caught.exception.status_code, 504)
        self.assertTrue(caught.exception.retryable)

    def test_catalog_supports_sources_and_revisioned_delta(self) -> None:
        async def exercise():
            provider = self.make_provider()
            snapshot = await provider.contribute_tool_catalog(self.catalog_request())
            delta = await provider.contribute_tool_catalog(
                self.catalog_request(snapshot.revision)
            )
            return snapshot, delta

        snapshot, delta = asyncio.run(exercise())
        self.assertIs(snapshot.change_kind, contract.CatalogChangeKind.SNAPSHOT)
        self.assertEqual(
            {item.route.kind for item in snapshot.upserted},
            {
                contract.ToolSourceKind.LOCAL,
                contract.ToolSourceKind.REMOTE,
                contract.ToolSourceKind.CLIENT,
                contract.ToolSourceKind.SUB_AGENT,
            },
        )
        self.assertIs(delta.change_kind, contract.CatalogChangeKind.DELTA)
        self.assertEqual(delta.base_revision, snapshot.revision)
        self.assertTrue(delta.removed_tool_ids)

    def test_validation_normalizes_without_mutating_and_rejects_invalid(self) -> None:
        async def get_declaration():
            provider = self.make_provider()
            catalog = await self.catalog(provider)
            return provider, catalog.upserted[0]

        provider, declaration = asyncio.run(get_declaration())
        call = self.call_for(declaration, count="7")
        validated = provider.validate_tool_call(
            contract.ToolCallValidationRequest(
                declaration=declaration,
                call=call,
            )
        )
        self.assertEqual(call.arguments["count"], "7")
        self.assertEqual(validated.normalized_arguments["count"], 7)
        self.assertTrue(validated.adjustments)

        invalid = self.call_for(declaration, invocation_id="invalid", count=[])
        with self.assertRaises(contract.ToolArgumentValidationError) as caught:
            provider.validate_tool_call(
                contract.ToolCallValidationRequest(
                    declaration=declaration,
                    call=invalid,
                )
            )
        self.assertEqual(caught.exception.invocation_id, "invalid")
        self.assertEqual(caught.exception.issues[0].path, "$.count")
        self.assert_executed_invocations(provider, [])

    def test_approval_blocks_authorization_until_matching_approval(self) -> None:
        async def get_declaration():
            provider = self.make_provider()
            catalog = await self.catalog(provider)
            destructive = next(
                item for item in catalog.upserted if item.effects.destructive
            )
            return provider, destructive

        provider, declaration = asyncio.run(get_declaration())
        validated = self.validate(provider, declaration, invocation_id="danger")
        pending = self.authorize(provider, declaration, validated)
        self.assertIs(
            pending.disposition,
            contract.ToolPolicyDisposition.REQUIRE_APPROVAL,
        )
        self.assertIsNone(pending.authorization)
        self.assert_executed_invocations(provider, [])

        approved = self.authorize(
            provider,
            declaration,
            validated,
            approval=contract.ToolApprovalResponse(
                approval_id=pending.approval_request.approval_id,
                invocation_id="danger",
                disposition=contract.ApprovalDisposition.APPROVED,
                principal_id="approver",
            ),
        )
        self.assertIs(approved.disposition, contract.ToolPolicyDisposition.ALLOW)
        self.assertEqual(approved.authorization.approved_by, "approver")

        denied = self.authorize(
            provider,
            declaration,
            validated,
            approval=contract.ToolApprovalResponse(
                approval_id=pending.approval_request.approval_id,
                invocation_id="danger",
                disposition=contract.ApprovalDisposition.DENIED,
            ),
        )
        self.assertIs(denied.disposition, contract.ToolPolicyDisposition.DENY)
        self.assertIsNone(denied.authorization)

    def test_execution_stream_has_one_terminal_event_and_terminal_is_last(self) -> None:
        async def exercise():
            provider = self.make_provider()
            catalog = await self.catalog(provider)
            declaration = catalog.upserted[0]
            validated = self.validate(provider, declaration, invocation_id="stream")
            decision = self.authorize(provider, declaration, validated)
            request = contract.ToolExecutionRequest(
                declaration=declaration,
                authorization=decision.authorization,
                timeout_ms=500,
            )
            events = [event async for event in provider.execute_tool(request)]
            return provider, events

        provider, events = asyncio.run(exercise())
        self.assertIsInstance(events[0], contract.ToolExecutionStarted)
        self.assertEqual([event.sequence for event in events], list(range(len(events))))
        self.assertEqual({event.invocation_id for event in events}, {"stream"})
        terminals = [
            event for event in events if isinstance(event, contract.ToolExecutionTerminal)
        ]
        self.assertEqual(len(terminals), 1)
        self.assertIs(events[-1], terminals[0], "no update may follow terminal")
        self.assertIs(
            terminals[0].disposition,
            contract.ToolExecutionTerminalDisposition.COMPLETED,
        )
        self.assert_executed_invocations(provider, ["stream"])

    def test_client_route_returns_typed_delegation(self) -> None:
        async def exercise():
            provider = self.make_provider()
            catalog = await self.catalog(provider)
            declaration = next(
                item
                for item in catalog.upserted
                if item.route.kind is contract.ToolSourceKind.CLIENT
            )
            validated = self.validate(provider, declaration, invocation_id="client")
            decision = self.authorize(provider, declaration, validated)
            events = [
                event
                async for event in provider.execute_tool(
                    contract.ToolExecutionRequest(
                        declaration=declaration,
                        authorization=decision.authorization,
                        timeout_ms=500,
                    )
                )
            ]
            return events

        terminal = asyncio.run(exercise())[-1]
        self.assertIs(
            terminal.disposition,
            contract.ToolExecutionTerminalDisposition.DELEGATED,
        )
        self.assertEqual(terminal.delegation.invocation_id, "client")
        self.assertEqual(terminal.delegation.arguments["count"], 3)

    def test_result_projection_reuses_message_and_enforces_limit(self) -> None:
        async def exercise():
            provider = self.make_provider()
            catalog = await self.catalog(provider)
            declaration = catalog.upserted[0]
            validated = self.validate(provider, declaration, invocation_id="project")
            decision = self.authorize(provider, declaration, validated)
            events = [
                event
                async for event in provider.execute_tool(
                    contract.ToolExecutionRequest(
                        declaration=declaration,
                        authorization=decision.authorization,
                        timeout_ms=500,
                    )
                )
            ]
            projection = provider.project_tool_result(
                contract.ToolResultProjectionRequest(
                    declaration=declaration,
                    call=validated,
                    terminal=events[-1],
                    limit=contract.ToolResultLimit(
                        max_inline_chars=12,
                        preview_chars=8,
                        offload_allowed=True,
                    ),
                )
            )
            return projection

        projection = asyncio.run(exercise())
        self.assertIsInstance(projection.message, ToolResultMessage)
        self.assertEqual(projection.message.role, "toolResult")
        self.assertEqual(projection.message.metadata, {})
        result_block = projection.message.content[0]
        self.assertIsInstance(result_block, ToolResultBlock)
        self.assertEqual(result_block.tool_call_id, "project")
        self.assertFalse(result_block.is_error)
        self.assertLessEqual(projection.retained_characters, 8)
        self.assertGreater(
            projection.original_characters,
            projection.retained_characters,
        )
        self.assertIs(
            projection.disposition,
            contract.ToolProjectionDisposition.OFFLOADED,
        )
        self.assertIsNotNone(projection.artifact)
        self.assertTrue(
            any(isinstance(block, ImageBlock) for block in result_block.content),
            "non-text blocks must survive text-size control",
        )


@unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
class CompliantToolEcosystemConformance(
    ToolEcosystemConformance,
    unittest.TestCase,
):
    """Executable conformance case using a fresh in-memory adapter per test."""

    def make_provider(self):
        return _CompliantToolEcosystem()

    def test_runtime_federation_protocol_conformance(self) -> None:
        self.assertIsInstance(self.make_provider(), contract.ToolFederationProvider)


@unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
class ContractOnlyAdapterTests(unittest.TestCase):
    """The fixture must hold an adapter to the *contract*, not to this file's reference class.

    Regression test for a defect that survived because both bindings shipped here --
    ``CompliantToolEcosystemConformance`` and the non-compliant twin -- subclass
    ``_CompliantToolEcosystem``. Four tests read ``provider.pooled_scopes`` and
    ``provider.executed_invocations``, which neither Protocol declares, so both bindings
    inherited them and the coupling was invisible. An independent adapter implementing exactly
    the published interface raised ``AttributeError`` in those four tests.

    Hiding the two attributes simulates such an adapter without writing a second reference
    implementation. Every contract-visible assertion must still run and pass; the suite may
    only lose the two optional observations.
    """

    def test_an_adapter_without_undeclared_attributes_still_conforms(self) -> None:
        class _ContractOnlyAdapter:
            """Exposes the two Protocols' operations and nothing else.

            A delegating wrapper rather than a subclass on purpose: subclassing would
            re-inherit the very attributes this test exists to do without, and hiding them
            with ``__getattribute__`` would also hide them from the delegate's own internals,
            which need them. Forwarding is the only shape that isolates the *published
            surface* from the reference class's bookkeeping.
            """

            def __init__(self) -> None:
                self._inner = _CompliantToolEcosystem()

            async def discover_remote_tools(self, request):
                return await self._inner.discover_remote_tools(request)

            async def resolve_remote_auth(self, request):
                return await self._inner.resolve_remote_auth(request)

            def build_remote_auth_headers(self, target, state):
                return self._inner.build_remote_auth_headers(target, state)

            async def invoke_remote_tool(self, request):
                return await self._inner.invoke_remote_tool(request)

            async def close_remote_sessions(self, request):
                return await self._inner.close_remote_sessions(request)

            async def contribute_tool_catalog(self, request):
                return await self._inner.contribute_tool_catalog(request)

            def validate_tool_call(self, request):
                return self._inner.validate_tool_call(request)

            def authorize_tool_call(self, request):
                return self._inner.authorize_tool_call(request)

            def execute_tool(self, request):
                return self._inner.execute_tool(request)

            def project_tool_result(self, request):
                return self._inner.project_tool_result(request)

        self.assertIsInstance(_ContractOnlyAdapter(), contract.ToolEcosystemProvider)

        class _ContractOnlyCase(ToolEcosystemConformance, unittest.TestCase):
            def make_provider(self):
                return _ContractOnlyAdapter()

        result = run_conformance_case(_ContractOnlyCase)
        self.assertEqual(result.errors, [], "no test may require undeclared attributes")
        self.assertEqual(result.failures, [])


@unittest.skipUnless(_BINDING_READY, "typed tool-ecosystem binding not implemented")
class ToolEcosystemDiscriminationTests(unittest.TestCase):
    """Prove the lifecycle fixture rejects an adapter with post-terminal output."""

    def test_known_bad_adapter_is_rejected(self) -> None:
        from harness_sdk.conformance.noncompliant_tool_ecosystem import (
            NonCompliantToolEcosystemAdapter,
        )

        class _KnownBadCase(ToolEcosystemConformance, unittest.TestCase):
            def make_provider(self):
                return NonCompliantToolEcosystemAdapter()

        result = run_conformance_case(_KnownBadCase)
        failed_test_ids = [test.id() for test, _ in result.failures]
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertTrue(
            any(
                test_id.endswith(
                    "test_execution_stream_has_one_terminal_event_and_terminal_is_last"
                )
                for test_id in failed_test_ids
            )
        )
        self.assertIn("no update may follow terminal", result.failures[0][1])


if __name__ == "__main__":
    unittest.main()
