# mypy: disable-error-code="misc"
"""The binding runtime (``harness_sdk.binding``) against ``SPEC.md`` §2 to §6.

Every test drives a :class:`Binding` the way an adapter would: providers are resolved
through a ``PluginResolver``, the reference providers decide, and the observations and
journal entries they leave behind are inspected directly. No harness is involved, so the
requirements that need one ([P-5]) are left to the binding-level probes
(``test_binding_conformance``), and [F-6] to ``test_adapters``, which runs the shipped
adapter hooks.
"""

from __future__ import annotations

import asyncio
import unittest
from collections.abc import Mapping
from datetime import UTC, datetime

from harness_sdk.binding import (
    DEFAULT_DIMENSIONS,
    SPEC_VERSION,
    AfterModel,
    AfterTool,
    BeforeModel,
    BeforeTool,
    Binding,
    Decision,
    DecisionKind,
    Mode,
    Point,
    SessionResume,
    SessionStart,
    combine,
)
from harness_sdk.binding.journal import INTENT, JOURNAL_TABLE, OUTCOME, journal_unit
from harness_sdk.common.failure import FailureMode, FailurePolicy, ProviderFault
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.operations import all_operations
from harness_sdk.common.resolution import (
    Dimension,
    HarnessReference,
    InterfaceVersion,
    PluginDescriptor,
)
from harness_sdk.conformance.test_reference_providers import _model_selection
from harness_sdk.conformance.test_resolution import ReferenceResolver
from harness_sdk.federation import tool_ecosystem as te
from harness_sdk.model import TextBlock, ToolResultBlock
from harness_sdk.model.message import ToolResultMessage
from harness_sdk.reference import (
    ChainedRecorder,
    ContentRule,
    JsonStorage,
    MemoryMedium,
    PolicyGuard,
    RuleAction,
)
from harness_sdk.substitution import model_selection as ms
from harness_sdk.substitution.control_safety import ContentArtifact, ContentBoundary
from harness_sdk.substitution.durable_storage import journal_entries
from harness_sdk.substitution.observability import (
    GENESIS_DIGEST,
    EventObservation,
    PublicationReceipt,
    verify_record_chain,
)

HARNESS = HarnessReference(name="example-harness", version="2.1.0")
IDENTITY = ExecutionIdentity(
    tenant_id="tenant-binding",
    session_id="session-binding",
    turn_id="turn-1",
    agent_id="agent-1",
)
FAIL_OPEN = FailurePolicy(on_error=FailureMode.FAIL_OPEN, on_timeout=FailureMode.FAIL_OPEN)

_RULES = (
    ContentRule(code="policy.block", category="test-policy", pattern=r"forbidden"),
    ContentRule(
        code="policy.rewrite",
        category="test-policy",
        pattern=r"rewrite-me",
        action=RuleAction.REPLACE,
        replacement="[policy replacement]",
    ),
    ContentRule(
        code="policy.output",
        category="test-policy",
        pattern=r"output-only",
        boundaries=frozenset({ContentBoundary.MODEL_OUTPUT}),
    ),
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class Clock:
    """A monotonic clock a provider can move forward, to simulate a late answer."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeTools:
    """A tool-ecosystem provider whose policy verdict is chosen by the test."""

    def __init__(
        self,
        verdict: str = "allow",
        *,
        failure_policy: object = None,
        clock: Clock | None = None,
        result_text: str = "tool output",
    ) -> None:
        self.verdict = verdict
        if failure_policy is not None:
            self.failure_policy = failure_policy
        self.clock = clock
        self.result_text = result_text
        self.calls: list[str] = []

    def validate_tool_call(self, request):
        self.calls.append("validate_tool_call")
        if self.verdict == "invalid":
            raise te.ToolArgumentValidationError(
                invocation_id=request.call.invocation_id,
                issues=(te.ToolArgumentIssue(path="$.count", code="type", message="not int"),),
            )
        return te.ValidatedToolCall(
            call=request.call,
            normalized_arguments=dict(request.call.arguments),
            adjustments=(),
        )

    def authorize_tool_call(self, request):
        self.calls.append("authorize_tool_call")
        if self.verdict == "slow":
            return self._slow(request)
        if self.verdict == "late" and self.clock is not None:
            self.clock.now += 10.0
        return self._decide(request)

    async def _slow(self, request):
        await asyncio.sleep(1)
        return self._decide(request)

    def _decide(self, request):
        validated = request.call
        invocation = validated.call.invocation_id
        if self.verdict == "raise":
            raise RuntimeError("provider fault")
        if self.verdict == "deny":
            return te.ToolPolicyDecision(
                disposition=te.ToolPolicyDisposition.DENY, reason="internal rule 7"
            )
        if self.verdict == "approval":
            return te.ToolPolicyDecision(
                disposition=te.ToolPolicyDisposition.REQUIRE_APPROVAL,
                reason="needs approval",
                approval_request=te.ToolApprovalRequest(
                    approval_id=f"approval:{invocation}",
                    invocation_id=invocation,
                    prompt="Allow this call?",
                ),
            )
        if self.verdict == "defer":
            return te.ToolPolicyDecision(
                disposition=te.ToolPolicyDisposition.DEFER, reason="busy", retry_after_ms=250
            )
        arguments = dict(validated.normalized_arguments)
        if self.verdict == "rewrite":
            arguments = {"count": 1}
        return te.ToolPolicyDecision(
            disposition=te.ToolPolicyDisposition.ALLOW,
            reason="allowed",
            authorization=te.ToolAuthorization(
                decision_id=f"decision:{invocation}",
                invocation_id="another-call" if self.verdict == "unbound" else invocation,
                tool_id=request.declaration.tool_id,
                tool_name=request.declaration.name,
                catalog_revision=validated.call.catalog_revision,
                effective_arguments=arguments,
            ),
        )

    def project_tool_result(self, request):
        self.calls.append("project_tool_result")
        invocation = request.call.call.invocation_id
        text = self.result_text
        return te.ToolResultProjection(
            invocation_id=invocation,
            message=ToolResultMessage(
                content=[
                    ToolResultBlock(
                        tool_call_id=invocation,
                        tool_name=request.declaration.name,
                        is_error=False,
                        content=[TextBlock(text)],
                    )
                ]
            ),
            disposition=te.ToolProjectionDisposition.INLINE,
            original_characters=len(text),
            retained_characters=len(text),
        )


class SpyGuard(PolicyGuard):
    """The reference guard, noting the boundary of every content evaluation."""

    def __init__(self, *, fail: bool = False, **options) -> None:
        options.setdefault("rules", _RULES)
        options.setdefault("secret_patterns", ())
        super().__init__(**options)
        self.boundaries: list[ContentBoundary] = []
        self.fail = fail

    async def evaluate_content(self, request):
        self.boundaries.append(request.boundary)
        if self.fail:
            raise RuntimeError("guard fault")
        return await super().evaluate_content(request)


class FlakyStorage(JsonStorage):
    """Reference storage whose operations can be made to fail, or to yield mid-write."""

    def __init__(self, medium=None, *, failure_policy: FailurePolicy | None = None) -> None:
        super().__init__(medium)
        self.fail_writes = False
        self.fail_open = False
        self.fail_load = False
        self.yield_writes = False
        if failure_policy is not None:
            self.failure_policy = failure_policy

    async def open_unit(self, descriptor):
        if self.fail_open:
            raise RuntimeError("medium unavailable")
        return await super().open_unit(descriptor)

    async def load_all(self, handle):
        if self.fail_load:
            raise RuntimeError("medium unavailable")
        return await super().load_all(handle)

    async def put_record(self, handle, table, key, value):
        if self.yield_writes:
            # Let a concurrent event run between choosing the key and the write landing.
            await asyncio.sleep(0)
        if self.fail_writes:
            raise RuntimeError("medium unavailable")
        return await super().put_record(handle, table, key, value)


class BrokenRecorder(ChainedRecorder):
    """Reference recorder that refuses every publication."""

    def __init__(self, *, failure_policy: FailurePolicy | None = None) -> None:
        super().__init__()
        if failure_policy is not None:
            self.failure_policy = failure_policy

    def publish(self, batch) -> PublicationReceipt:
        raise RuntimeError("recorder unavailable")


class CountingResolver:
    """Wraps the reference resolver to count resolutions per dimension."""

    def __init__(self, inner: ReferenceResolver) -> None:
        self.inner = inner
        self.requests: list[Dimension] = []
        self.raises: frozenset[Dimension] = frozenset()

    def candidates(self, dimension):
        return self.inner.candidates(dimension)

    def resolve(self, request):
        self.requests.append(request.dimension)
        if request.dimension in self.raises:
            raise KeyError(request.dimension.value)
        return self.inner.resolve(request)


def _descriptor(dimension: Dimension) -> PluginDescriptor:
    return PluginDescriptor(
        plugin_id=f"reference.{dimension.value}",
        harness=HARNESS,
        dimension=dimension,
        interface_version=InterfaceVersion(1, 0),
        supported_operations=all_operations(dimension),
    )


class Rig:
    """One binding over the reference providers, resolved through a resolver."""

    def __init__(
        self,
        *,
        tools=None,
        guard=None,
        recorder=None,
        storage=None,
        selection=None,
        unregistered=(),
        **options,
    ) -> None:
        self.tools = tools if tools is not None else FakeTools()
        self.guard = guard if guard is not None else SpyGuard()
        self.recorder = recorder if recorder is not None else ChainedRecorder()
        self.storage = storage if storage is not None else FlakyStorage()
        self.selection = selection if selection is not None else _model_selection()
        self.providers = {
            Dimension.TOOL_ECOSYSTEM: self.tools,
            Dimension.CONTROL_SAFETY: self.guard,
            Dimension.OBSERVABILITY: self.recorder,
            Dimension.DURABLE_STORAGE: self.storage,
            Dimension.MODEL_SELECTION: self.selection,
        }
        registered = tuple(
            _descriptor(dimension) for dimension in self.providers if dimension not in unregistered
        )
        self.resolver = CountingResolver(ReferenceResolver(registered))
        self.built: list[Dimension] = []
        self.factory_raises: frozenset[Dimension] = frozenset()
        options.setdefault("dimensions", DEFAULT_DIMENSIONS)
        self.binding = Binding(self.resolver, self._factory, identity=IDENTITY, **options)

    def _factory(self, resolution):
        dimension = resolution.chosen.dimension
        if dimension in self.factory_raises:
            raise RuntimeError("host factory fault")
        self.built.append(dimension)
        return self.providers[dimension]

    async def start(self):
        return await self.binding.session_start(
            SessionStart(harness=HARNESS, adapter_version="0.4.0")
        )

    def records(self) -> list[dict[str, object]]:
        events = [record.observation.payload for record in self.recorder.records]
        return [
            {attribute.key: attribute.value for attribute in event.attributes}
            for event in events
            if isinstance(event, EventObservation)
        ]

    def last(self) -> dict[str, object]:
        return self.records()[-1]


def _declaration(*, read_only: bool = False) -> te.ToolDeclaration:
    return te.ToolDeclaration(
        tool_id="tool.write",
        name="write_note",
        display_name="Write note",
        description="Writes a note",
        input_schema={"type": "object", "properties": {"count": {"type": "integer"}}},
        route=te.ToolRoute(kind=te.ToolSourceKind.LOCAL, binding_id="binding:tool.write"),
        execution_mode=te.ToolExecutionMode.PARALLEL,
        availability=te.ToolAvailability.ACTIVE,
        effects=te.ToolEffectHints(
            read_only=read_only,
            destructive=not read_only,
            open_world=False,
            mutable=not read_only,
        ),
    )


def _call(invocation_id: str = "call-1", count: int = 3) -> te.ToolCall:
    declaration = _declaration()
    return te.ToolCall(
        invocation_id=invocation_id,
        tool_id=declaration.tool_id,
        tool_name=declaration.name,
        arguments={"count": count},
        scope=te.ToolScope(identity=IDENTITY),
        catalog_revision="catalog-1",
    )


def _before_tool(
    invocation_id: str = "call-1", *, read_only: bool = False, harness_decision=None
) -> BeforeTool:
    return BeforeTool(
        declaration=_declaration(read_only=read_only),
        call=_call(invocation_id),
        context=te.ToolPolicyContext(interactive=True, autonomous=False, channel="tests"),
        harness_decision=harness_decision,
    )


def _after_tool(invocation_id: str = "call-1", *, harness_decision=None) -> AfterTool:
    call = _call(invocation_id)
    return AfterTool(
        declaration=_declaration(),
        call=te.ValidatedToolCall(
            call=call, normalized_arguments=dict(call.arguments), adjustments=()
        ),
        terminal=te.ToolExecutionTerminal(
            invocation_id=invocation_id,
            sequence=0,
            disposition=te.ToolExecutionTerminalDisposition.COMPLETED,
            result=te.NativeToolResult(
                content=(te.NativeToolContent(kind=te.NativeContentKind.TEXT, text="done"),)
            ),
        ),
        limit=te.ToolResultLimit(max_inline_chars=1000, preview_chars=100, offload_allowed=False),
        harness_decision=harness_decision,
    )


def _text(text: str, artifact_id: str = "artifact-1") -> ContentArtifact:
    return ContentArtifact(artifact_id=artifact_id, text=text)


def _selection_request() -> ms.SelectionRequest:
    return ms.SelectionRequest(
        scope=ms.SelectionScope(identity=ExecutionIdentity(tenant_id="tenant-binding")),
        access=ms.AccessContext(),
        requirements=ms.ModelRequirements(),
    )


async def _journal(storage: JsonStorage) -> list[dict[str, object]]:
    """The journal as durably written, read back through a fresh provider on the medium."""
    reader = JsonStorage(storage._medium)
    handle = await reader.open_unit(journal_unit(IDENTITY.session_id or ""))
    snapshot = await reader.load_all(handle)
    await reader.close_unit(handle)
    entries = [entry for _, entry in journal_entries(snapshot, JOURNAL_TABLE)]
    return [dict(entry) for entry in entries if isinstance(entry, Mapping)]


# ---------------------------------------------------------------------------
# [D-5] Combining decisions
# ---------------------------------------------------------------------------


class DecisionCombinationTests(unittest.IsolatedAsyncioTestCase):
    def test_precedence_is_deny_then_defer_then_rewrite_then_allow(self) -> None:
        allow = Decision.allow()
        rewrite = Decision.rewrite({"count": 1})
        defer = Decision.defer("later", retry_after_ms=10)
        deny = Decision.deny("no")
        self.assertIs(combine([allow, rewrite]), rewrite)
        self.assertIs(combine([rewrite, defer, allow]), defer)
        self.assertIs(combine([defer, deny, rewrite, allow]), deny)
        self.assertEqual(combine([]).kind, DecisionKind.ALLOW)

    def test_two_different_rewrites_resolve_to_deny(self) -> None:
        resolved = combine([Decision.rewrite({"count": 1}), Decision.rewrite({"count": 2})])
        self.assertEqual(resolved.kind, DecisionKind.DENY)
        self.assertEqual(resolved.reason_code, "conflicting_rewrites")
        same = combine([Decision.rewrite({"count": 1}), Decision.rewrite({"count": 1})])
        self.assertEqual(same.kind, DecisionKind.REWRITE)

    async def test_the_harness_decision_is_combined_with_the_providers(self) -> None:
        rig = Rig(tools=FakeTools("rewrite"))
        await rig.start()
        conflicting = await rig.binding.before_tool(
            _before_tool("call-1", harness_decision=Decision.rewrite({"count": 9}))
        )
        self.assertEqual(conflicting.delivered.reason_code, "conflicting_rewrites")
        harness_defer = await rig.binding.before_tool(
            _before_tool("call-2", harness_decision=Decision.defer("harness_wait"))
        )
        self.assertEqual(harness_defer.delivered.kind, DecisionKind.DEFER)
        harness_deny = await rig.binding.before_model(
            BeforeModel(artifact=_text("hello"), harness_decision=Decision.deny("harness_no"))
        )
        self.assertEqual(harness_deny.delivered.reason_code, "harness_no")


# ---------------------------------------------------------------------------
# Delivery in enforce and shadow mode (§3, §4)
# ---------------------------------------------------------------------------


class DecisionDeliveryTests(unittest.IsolatedAsyncioTestCase):
    VERDICTS = {
        "allow": DecisionKind.ALLOW,
        "rewrite": DecisionKind.REWRITE,
        "deny": DecisionKind.DENY,
        "approval": DecisionKind.DEFER,
    }

    async def test_each_decision_is_delivered_in_enforce_mode(self) -> None:
        for verdict, kind in self.VERDICTS.items():
            with self.subTest(verdict=verdict):
                rig = Rig(tools=FakeTools(verdict))
                await rig.start()
                outcome = await rig.binding.before_tool(_before_tool())
                self.assertEqual(outcome.decision.kind, kind)
                self.assertEqual(outcome.delivered.kind, kind)
                self.assertFalse(outcome.shadow)
                self.assertEqual(rig.last()["binding.delivered"], kind.value)

    async def test_shadow_mode_delivers_allow_and_keeps_the_resolved_decision(self) -> None:
        for verdict, kind in self.VERDICTS.items():
            with self.subTest(verdict=verdict):
                rig = Rig(tools=FakeTools(verdict), mode=Mode.SHADOW)
                await rig.start()
                outcome = await rig.binding.before_tool(_before_tool())
                self.assertEqual(outcome.decision.kind, kind)
                self.assertEqual(outcome.delivered.kind, DecisionKind.ALLOW)
                self.assertTrue(outcome.proceeds)
                self.assertTrue(outcome.shadow)

    async def test_a_rewrite_delivers_the_replacement_arguments(self) -> None:
        rig = Rig(tools=FakeTools("rewrite"))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(dict(outcome.arguments or {}), {"count": 1})
        self.assertIsNotNone(outcome.authorization)
        with self.assertRaises(TypeError):
            outcome.arguments["count"] = 5  # type: ignore[index]

    async def test_a_defer_is_surfaced_with_its_approval_request(self) -> None:
        rig = Rig(tools=FakeTools("approval"))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(outcome.delivered.reason_code, "approval_required")
        approval = outcome.delivered.approval_request
        assert approval is not None
        self.assertEqual(approval.invocation_id, "call-1")
        self.assertIsNone(outcome.authorization)
        deferred = Rig(tools=FakeTools("defer"))
        await deferred.start()
        retry = await deferred.binding.before_tool(_before_tool())
        self.assertEqual(retry.delivered.kind, DecisionKind.DEFER)
        self.assertEqual(retry.delivered.retry_after_ms, 250)

    async def test_a_deny_carries_only_the_generic_public_message(self) -> None:
        rig = Rig(tools=FakeTools("deny"))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertNotIn("rule 7", outcome.delivered.public_message or "")
        self.assertIsNone(outcome.arguments)

    async def test_content_rewrite_replaces_the_artifact(self) -> None:
        for mode, expected in (
            (Mode.ENFORCE, "[policy replacement]"),
            (Mode.SHADOW, "rewrite-me"),
        ):
            with self.subTest(mode=mode):
                rig = Rig(mode=mode)
                await rig.start()
                outcome = await rig.binding.before_model(
                    BeforeModel(artifact=_text("please rewrite-me"))
                )
                self.assertEqual(outcome.decision.kind, DecisionKind.REWRITE)
                assert outcome.content is not None
                self.assertIn(expected, outcome.content.text or "")

    async def test_a_deny_at_a_content_point_hands_back_no_content(self) -> None:
        rig = Rig(tools=FakeTools(result_text="forbidden result"))
        await rig.start()
        before = await rig.binding.before_model(
            BeforeModel(artifact=_text("forbidden"), selection=_selection_request())
        )
        self.assertEqual(before.delivered.kind, DecisionKind.DENY)
        self.assertIsNone(before.content)
        self.assertIsNone(before.selection)
        after_model = await rig.binding.after_model(AfterModel(artifact=_text("forbidden")))
        self.assertIsNone(after_model.content)
        after_tool = await rig.binding.after_tool(_after_tool())
        self.assertEqual(after_tool.delivered.kind, DecisionKind.DENY)
        self.assertIsNone(after_tool.content)
        self.assertIsNone(after_tool.projection)
        shadow = Rig(tools=FakeTools(result_text="forbidden result"), mode=Mode.SHADOW)
        await shadow.start()
        kept = await shadow.binding.after_tool(_after_tool())
        self.assertIsNotNone(kept.content)
        self.assertIsNotNone(kept.projection)

    async def test_a_point_mode_overrides_the_binding_mode(self) -> None:
        rig = Rig(point_modes={Point.BEFORE_MODEL: Mode.SHADOW})
        await rig.start()
        model = await rig.binding.before_model(BeforeModel(artifact=_text("forbidden")))
        self.assertTrue(model.proceeds)
        self.assertTrue(model.shadow)
        output = await rig.binding.after_model(AfterModel(artifact=_text("forbidden")))
        self.assertFalse(output.proceeds)
        self.assertFalse(output.shadow)


# ---------------------------------------------------------------------------
# [P-1] [P-4] The tool gate
# ---------------------------------------------------------------------------


class ToolGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_tool_runs_only_on_allow_or_rewrite(self) -> None:
        for verdict, runs in (
            ("allow", True),
            ("rewrite", True),
            ("deny", False),
            ("approval", False),
            ("defer", False),
            ("invalid", False),
        ):
            with self.subTest(verdict=verdict):
                rig = Rig(tools=FakeTools(verdict))
                await rig.start()
                ran: list[dict[str, object]] = []

                async def execute(arguments, ran=ran):
                    ran.append(dict(arguments))
                    return "ok"

                result = await rig.binding.run_tool(_before_tool(), execute)
                self.assertEqual(result.ran, runs)
                self.assertEqual(bool(ran), runs)
                self.assertEqual(result.outcome.side_effect_prevented, not runs)
                self.assertEqual(rig.tools.calls[0], "validate_tool_call")

    async def test_the_tool_runs_with_the_rewritten_arguments(self) -> None:
        rig = Rig(tools=FakeTools("rewrite"))
        await rig.start()
        seen: list[dict[str, object]] = []

        async def execute(arguments):
            seen.append(dict(arguments))
            return 42

        result = await rig.binding.run_tool(_before_tool(), execute)
        self.assertEqual(seen, [{"count": 1}])
        self.assertEqual(result.result, 42)

    async def test_an_after_tool_deny_is_not_reported_as_preventing_the_side_effect(self) -> None:
        rig = Rig(tools=FakeTools(result_text="forbidden output"))
        await rig.start()
        outcome = await rig.binding.after_tool(_after_tool())
        self.assertEqual(outcome.delivered.kind, DecisionKind.DENY)
        self.assertFalse(outcome.side_effect_prevented)
        self.assertIs(rig.last()["binding.side_effect_prevented"], False)
        harness_deny = await rig.binding.after_tool(
            _after_tool("call-2", harness_decision=Decision.deny("harness_hides"))
        )
        self.assertFalse(harness_deny.side_effect_prevented)

    async def test_the_tool_result_is_evaluated_before_the_model_sees_it(self) -> None:
        rig = Rig(tools=FakeTools(result_text="please rewrite-me"))
        await rig.start()
        outcome = await rig.binding.after_tool(_after_tool())
        self.assertEqual(rig.guard.boundaries, [ContentBoundary.MODEL_INPUT])
        self.assertEqual(outcome.delivered.kind, DecisionKind.REWRITE)
        assert outcome.content is not None
        self.assertIn("[policy replacement]", outcome.content.text or "")
        self.assertIsNotNone(outcome.projection)


# ---------------------------------------------------------------------------
# [P-6] Session order
# ---------------------------------------------------------------------------


class SessionOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_events_before_the_session_opens_are_denied_without_a_decision(self) -> None:
        rig = Rig()
        events = (
            rig.binding.before_tool(_before_tool()),
            rig.binding.after_tool(_after_tool()),
            rig.binding.before_model(BeforeModel(artifact=_text("hello"))),
            rig.binding.after_model(AfterModel(artifact=_text("hello"))),
        )
        for pending in events:
            outcome = await pending
            self.assertEqual(outcome.delivered.reason_code, "session_not_open")
        self.assertEqual(rig.tools.calls, [])
        self.assertEqual(rig.guard.boundaries, [])
        self.assertNotIn(Dimension.TOOL_ECOSYSTEM, rig.resolver.requests)
        self.assertEqual(len(rig.records()), 4)

    async def test_resume_replays_the_journal_before_any_other_event(self) -> None:
        medium = MemoryMedium()
        first = Rig(storage=FlakyStorage(medium))
        await first.start()
        await first.binding.before_tool(_before_tool("call-1"))
        # The process stops here: the intent is durable, the outcome never arrives.
        rig = Rig(storage=FlakyStorage(medium))
        early = await rig.binding.before_tool(_before_tool("call-1"))
        self.assertEqual(early.delivered.reason_code, "session_not_open")
        self.assertEqual(rig.binding.indeterminate, ())
        resumed = await rig.binding.session_resume(
            SessionResume(harness=HARNESS, adapter_version="0.4.0")
        )
        self.assertTrue(resumed.proceeds)
        self.assertEqual(resumed.indeterminate, ("call-1",))
        self.assertEqual(rig.binding.indeterminate, ("call-1",))
        self.assertEqual(rig.records()[-1]["binding.point"], "session_resume")

    async def test_a_start_over_a_non_empty_journal_is_refused(self) -> None:
        medium = MemoryMedium()
        first = Rig(storage=FlakyStorage(medium))
        await first.start()
        await first.binding.before_tool(_before_tool())
        await first.binding.close()
        rig = Rig(storage=FlakyStorage(medium))
        outcome = await rig.start()
        self.assertEqual(outcome.delivered.reason_code, "journal_not_empty")
        self.assertFalse(rig.binding.is_open)

    async def test_a_shadow_start_over_a_non_empty_journal_does_not_overwrite_it(self) -> None:
        medium = MemoryMedium()
        first = Rig(storage=FlakyStorage(medium))
        await first.start()
        await first.binding.before_tool(_before_tool("call-x"))
        for options in ({"mode": Mode.SHADOW}, {"point_modes": {Point.SESSION_START: Mode.SHADOW}}):
            with self.subTest(options=options):
                rig = Rig(storage=FlakyStorage(medium), **options)
                started = await rig.start()
                self.assertTrue(started.proceeds)
                self.assertEqual(started.decision.reason_code, "journal_not_empty")
                self.assertFalse(rig.binding.is_open)
                await rig.binding.before_tool(_before_tool("call-y"))
                journal = await _journal(first.storage)
                self.assertEqual([entry["invocation_id"] for entry in journal], ["call-x"])
        rig = Rig(storage=FlakyStorage(medium))
        resumed = await rig.binding.session_resume(
            SessionResume(harness=HARNESS, adapter_version="0.4.0")
        )
        self.assertEqual(resumed.indeterminate, ("call-x",))
        again = await rig.binding.before_tool(_before_tool("call-x"))
        self.assertEqual(again.delivered.reason_code, "indeterminate_side_effect")

    async def test_a_journal_that_cannot_be_loaded_opens_no_session_in_any_mode(self) -> None:
        shadow_start: dict[str, object] = {"point_modes": {Point.SESSION_START: Mode.SHADOW}}
        shadow_resume: dict[str, object] = {"point_modes": {Point.SESSION_RESUME: Mode.SHADOW}}
        fail_open: dict[str, object] = {
            "non_mandatory": (Point.SESSION_START, Point.SESSION_RESUME)
        }
        cases: tuple[tuple[str, Point, dict[str, object], FailurePolicy | None], ...] = (
            ("fail_open", Point.SESSION_START, shadow_start, None),
            ("fail_load", Point.SESSION_START, shadow_start, None),
            ("fail_open", Point.SESSION_RESUME, shadow_resume, None),
            ("fail_load", Point.SESSION_RESUME, shadow_resume, None),
            ("fail_open", Point.SESSION_START, fail_open, FAIL_OPEN),
        )
        for fault, point, options, policy in cases:
            with self.subTest(fault=fault, point=point, options=options):
                rig = Rig(storage=FlakyStorage(failure_policy=policy), **options)
                setattr(rig.storage, fault, True)
                if point is Point.SESSION_RESUME:
                    opened = await rig.binding.session_resume(
                        SessionResume(harness=HARNESS, adapter_version="0.4.0")
                    )
                else:
                    opened = await rig.start()
                self.assertEqual(opened.decision.kind, DecisionKind.DENY)
                self.assertFalse(rig.binding.is_open)
                setattr(rig.storage, fault, False)
                ran: list[object] = []

                async def execute(arguments, ran=ran):
                    ran.append(arguments)

                result = await rig.binding.run_tool(_before_tool(), execute)
                self.assertFalse(result.ran)
                self.assertEqual(result.outcome.delivered.reason_code, "session_not_open")
                self.assertEqual(ran, [])
                self.assertEqual(await _journal(rig.storage), [])

    async def test_a_second_start_is_refused(self) -> None:
        rig = Rig()
        await rig.start()
        again = await rig.start()
        self.assertEqual(again.delivered.reason_code, "session_already_open")
        self.assertTrue(rig.binding.is_open)

    async def test_events_after_close_are_denied(self) -> None:
        rig = Rig()
        await rig.start()
        await rig.binding.close()
        outcome = await rig.binding.before_model(BeforeModel(artifact=_text("hello")))
        self.assertEqual(outcome.delivered.reason_code, "session_not_open")


# ---------------------------------------------------------------------------
# §4 Failure semantics, [F-7]
# ---------------------------------------------------------------------------


class FailureSemanticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_provider_error_fails_closed(self) -> None:
        rig = Rig(tools=FakeTools("raise"))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(outcome.delivered.reason_code, "provider_error")
        self.assertEqual(outcome.failures[0].fault, ProviderFault.ERROR)
        self.assertTrue(outcome.side_effect_prevented)

    async def test_an_asynchronous_timeout_fails_closed(self) -> None:
        rig = Rig(tools=FakeTools("slow", failure_policy=FailurePolicy(timeout_ms=20)))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(outcome.delivered.reason_code, "provider_timeout")
        self.assertEqual(outcome.failures[0].fault, ProviderFault.TIMEOUT)

    async def test_a_late_synchronous_answer_is_a_timeout(self) -> None:
        clock = Clock()
        tools = FakeTools("late", failure_policy=FailurePolicy(timeout_ms=100), clock=clock)
        rig = Rig(tools=tools, monotonic=clock)
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(outcome.delivered.reason_code, "provider_timeout")
        self.assertEqual(outcome.failures[0].detail, "late_answer")

    async def test_the_default_deadline_applies_when_none_is_declared(self) -> None:
        rig = Rig(tools=FakeTools("slow"), default_timeout_ms=20)
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(outcome.delivered.reason_code, "provider_timeout")

    async def test_an_unbound_authorization_is_a_failure_not_an_allow(self) -> None:
        rig = Rig(tools=FakeTools("unbound"))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(outcome.delivered.kind, DecisionKind.DENY)
        self.assertIsNone(outcome.authorization)

    async def test_declared_fail_open_is_honoured_only_off_a_mandatory_point(self) -> None:
        mandatory = Rig(tools=FakeTools("raise", failure_policy=FAIL_OPEN))
        await mandatory.start()
        closed = await mandatory.binding.before_tool(_before_tool())
        self.assertEqual(closed.delivered.kind, DecisionKind.DENY)
        optional = Rig(
            tools=FakeTools("raise", failure_policy=FAIL_OPEN),
            non_mandatory=(Point.BEFORE_TOOL,),
        )
        await optional.start()
        opened = await optional.binding.before_tool(_before_tool())
        self.assertEqual(opened.delivered.kind, DecisionKind.ALLOW)
        self.assertTrue(opened.failed)
        self.assertFalse(opened.mandatory)

    async def test_a_content_guard_fault_follows_the_same_rule(self) -> None:
        for non_mandatory, kind in (
            ((), DecisionKind.DENY),
            ((Point.BEFORE_MODEL,), DecisionKind.ALLOW),
        ):
            with self.subTest(non_mandatory=non_mandatory):
                rig = Rig(
                    guard=SpyGuard(fail=True, failure_policy=FAIL_OPEN),
                    non_mandatory=non_mandatory,
                )
                await rig.start()
                outcome = await rig.binding.before_model(BeforeModel(artifact=_text("hi")))
                self.assertEqual(outcome.delivered.kind, kind)
                self.assertTrue(outcome.failed)

    async def test_an_undeclared_provider_is_fail_closed_off_a_mandatory_point(self) -> None:
        rig = Rig(guard=SpyGuard(fail=True), non_mandatory=(Point.BEFORE_MODEL,))
        await rig.start()
        outcome = await rig.binding.before_model(BeforeModel(artifact=_text("hi")))
        self.assertEqual(outcome.delivered.kind, DecisionKind.DENY)

    async def test_an_unresolvable_provider_fails_closed(self) -> None:
        rig = Rig(unregistered=(Dimension.TOOL_ECOSYSTEM,))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(outcome.delivered.kind, DecisionKind.DENY)
        self.assertEqual(outcome.failures[0].operation, "resolve")

    async def test_a_raising_resolver_or_factory_fails_closed_and_is_recorded(self) -> None:
        for source, detail in (("resolver", "KeyError"), ("factory", "RuntimeError")):
            with self.subTest(source=source):
                rig = Rig()
                await rig.start()
                if source == "resolver":
                    rig.resolver.raises = frozenset({Dimension.TOOL_ECOSYSTEM})
                else:
                    rig.factory_raises = frozenset({Dimension.TOOL_ECOSYSTEM})
                outcome = await rig.binding.before_tool(_before_tool())
                self.assertEqual(outcome.delivered.kind, DecisionKind.DENY)
                self.assertEqual(outcome.failures[0].operation, "resolve")
                self.assertEqual(outcome.failures[0].detail, detail)
                self.assertTrue(outcome.recorded)
                self.assertIs(rig.last()["binding.failure"], True)
                self.assertEqual(rig.last()["binding.failure_source"], "tool_ecosystem:resolve")

    async def test_a_malformed_failure_policy_fails_closed(self) -> None:
        rig = Rig(tools=FakeTools(failure_policy="fail_open"))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertEqual(outcome.delivered.kind, DecisionKind.DENY)
        self.assertEqual(outcome.failures[0].detail, "malformed_failure_policy")

    async def test_every_decision_a_failure_produced_is_recorded(self) -> None:
        rig = Rig(
            tools=FakeTools("raise", failure_policy=FAIL_OPEN),
            non_mandatory=(Point.BEFORE_TOOL,),
        )
        await rig.start()
        await rig.binding.before_tool(_before_tool())
        record = rig.last()
        self.assertIs(record["binding.failure"], True)
        self.assertEqual(record["binding.fault"], "error")
        self.assertEqual(record["binding.failure_source"], "tool_ecosystem:authorize_tool_call")
        self.assertEqual(record["binding.decision"], "allow")
        self.assertEqual(record["binding.reason_code"], "provider_error")

    async def test_a_failed_record_denies_in_enforce_mode(self) -> None:
        rig = Rig(recorder=BrokenRecorder())
        outcome = await rig.start()
        self.assertEqual(outcome.delivered.reason_code, "record_failed")
        self.assertFalse(outcome.recorded)
        self.assertFalse(rig.binding.is_open)

    async def test_a_failed_record_off_a_mandatory_point_may_fail_open(self) -> None:
        rig = Rig(
            recorder=BrokenRecorder(failure_policy=FAIL_OPEN),
            non_mandatory=(Point.SESSION_START,),
        )
        outcome = await rig.start()
        self.assertTrue(outcome.proceeds)
        self.assertFalse(outcome.recorded)
        self.assertTrue(outcome.failed)


# ---------------------------------------------------------------------------
# [R-9] [V-3] The record
# ---------------------------------------------------------------------------


class RecordTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_event_records_point_decision_failure_and_shadow(self) -> None:
        rig = Rig()
        await rig.start()
        await rig.binding.before_tool(_before_tool())
        await rig.binding.after_tool(_after_tool())
        await rig.binding.before_model(BeforeModel(artifact=_text("forbidden")))
        await rig.binding.after_model(AfterModel(artifact=_text("fine")))
        records = rig.records()
        self.assertEqual(
            [record["binding.point"] for record in records],
            ["session_start", "before_tool", "after_tool", "before_model", "after_model"],
        )
        for record in records:
            for key in (
                "binding.decision",
                "binding.failure",
                "binding.shadow",
                "binding.spec_version",
            ):
                self.assertIn(key, record)
        self.assertEqual(records[3]["binding.decision"], "deny")
        self.assertEqual(records[3]["binding.reason_code"], "content_blocked")

    async def test_a_shadow_event_is_recorded_as_shadow(self) -> None:
        rig = Rig(tools=FakeTools("deny"), mode=Mode.SHADOW)
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertTrue(outcome.proceeds)
        record = rig.last()
        self.assertIs(record["binding.shadow"], True)
        self.assertEqual(record["binding.mode"], "shadow")
        self.assertEqual(record["binding.decision"], "deny")
        self.assertEqual(record["binding.delivered"], "allow")
        self.assertIs(record["binding.side_effect_prevented"], False)

    async def test_session_start_records_harness_adapter_and_spec_version(self) -> None:
        rig = Rig()
        await rig.start()
        record = rig.records()[0]
        self.assertEqual(record["binding.spec_version"], SPEC_VERSION)
        self.assertEqual(record["binding.harness_name"], "example-harness")
        self.assertEqual(record["binding.harness_version"], "2.1.0")
        self.assertEqual(record["binding.adapter_version"], "0.4.0")

    async def test_the_record_chain_verifies_against_the_published_head(self) -> None:
        rig = Rig()
        await rig.start()
        for index in range(3):
            await rig.binding.before_tool(_before_tool(f"call-{index}"))
        records = rig.recorder.records
        verification = verify_record_chain(
            records, anchor=GENESIS_DIGEST, expected_head=rig.recorder.head_digest
        )
        self.assertTrue(verification.valid)
        self.assertEqual(verification.verified_count, 4)

    async def test_records_carry_no_arguments_or_content(self) -> None:
        rig = Rig()
        await rig.start()
        await rig.binding.before_model(BeforeModel(artifact=_text("private words")))
        for record in rig.records():
            self.assertNotIn("private words", " ".join(str(value) for value in record.values()))


# ---------------------------------------------------------------------------
# [J-3] [J-7] The recovery journal
# ---------------------------------------------------------------------------


class JournalTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_intent_is_durable_before_the_tool_runs_and_the_outcome_after(self) -> None:
        rig = Rig()
        await rig.start()
        during: list[list[dict[str, object]]] = []

        async def execute(arguments):
            during.append(await _journal(rig.storage))
            return "ok"

        await rig.binding.run_tool(_before_tool(), execute)
        self.assertEqual([entry["kind"] for entry in during[0]], [INTENT])
        after = await _journal(rig.storage)
        self.assertEqual([entry["kind"] for entry in after], [INTENT, OUTCOME])
        self.assertEqual(after[1]["status"], "completed")
        self.assertEqual(rig.binding.indeterminate, ())

    async def test_an_out_of_process_tool_gets_its_outcome_at_after_tool(self) -> None:
        rig = Rig()
        await rig.start()
        await rig.binding.before_tool(_before_tool())
        self.assertEqual(rig.binding.indeterminate, ("call-1",))
        await rig.binding.after_tool(_after_tool())
        after = await _journal(rig.storage)
        self.assertEqual([entry["kind"] for entry in after], [INTENT, OUTCOME])
        self.assertEqual(rig.binding.indeterminate, ())

    async def test_a_raising_tool_still_gets_an_outcome(self) -> None:
        rig = Rig()
        await rig.start()

        async def execute(arguments):
            raise ValueError("tool broke")

        with self.assertRaises(ValueError):
            await rig.binding.run_tool(_before_tool(), execute)
        after = await _journal(rig.storage)
        self.assertEqual(after[-1]["status"], "raised")

    async def test_a_read_only_or_denied_call_is_not_journaled(self) -> None:
        rig = Rig(tools=FakeTools("deny"))
        await rig.start()
        await rig.binding.before_tool(_before_tool("call-1"))
        rig.tools.verdict = "allow"
        await rig.binding.before_tool(_before_tool("call-2", read_only=True))
        self.assertEqual(await _journal(rig.storage), [])

    async def test_a_failed_intent_write_denies_the_call(self) -> None:
        rig = Rig()
        await rig.start()
        rig.storage.fail_writes = True
        ran: list[object] = []

        async def execute(arguments):
            ran.append(arguments)

        result = await rig.binding.run_tool(_before_tool(), execute)
        self.assertFalse(result.ran)
        self.assertEqual(ran, [])
        self.assertEqual(result.outcome.failures[0].operation, "put_record")

    async def test_an_unfinished_side_effect_is_indeterminate_and_not_run_again(self) -> None:
        medium = MemoryMedium()
        first = Rig(storage=FlakyStorage(medium))
        await first.start()
        await first.binding.before_tool(_before_tool("call-1"))
        rig = Rig(storage=FlakyStorage(medium))
        resumed = await rig.binding.session_resume(
            SessionResume(harness=HARNESS, adapter_version="0.4.0")
        )
        self.assertEqual(resumed.indeterminate, ("call-1",))
        ran: list[object] = []

        async def execute(arguments):
            ran.append(arguments)

        again = await rig.binding.run_tool(_before_tool("call-1"), execute)
        self.assertFalse(again.ran)
        self.assertEqual(again.outcome.delivered.reason_code, "indeterminate_side_effect")
        fresh = await rig.binding.run_tool(_before_tool("call-2"), execute)
        self.assertTrue(fresh.ran)

    async def test_a_side_effect_confirmed_not_run_may_run_again(self) -> None:
        medium = MemoryMedium()
        first = Rig(storage=FlakyStorage(medium))
        await first.start()
        await first.binding.before_tool(_before_tool("call-1"))
        asked: list[str] = []

        async def confirm(invocation_id: str) -> bool:
            asked.append(invocation_id)
            return True

        rig = Rig(storage=FlakyStorage(medium))
        resumed = await rig.binding.session_resume(
            SessionResume(harness=HARNESS, adapter_version="0.4.0", confirm_not_run=confirm)
        )
        self.assertEqual(asked, ["call-1"])
        self.assertEqual(resumed.indeterminate, ())

        async def execute(arguments):
            return "ok"

        again = await rig.binding.run_tool(_before_tool("call-1"), execute)
        self.assertTrue(again.ran)

    async def test_concurrent_intents_are_journaled_at_distinct_keys(self) -> None:
        medium = MemoryMedium()
        first = Rig(storage=FlakyStorage(medium))
        await first.start()
        first.storage.yield_writes = True
        outcomes = await asyncio.gather(
            first.binding.before_tool(_before_tool("call-a")),
            first.binding.before_tool(_before_tool("call-b")),
        )
        self.assertTrue(all(outcome.proceeds for outcome in outcomes))
        journal = await _journal(first.storage)
        self.assertEqual(sorted(entry["invocation_id"] for entry in journal), ["call-a", "call-b"])
        rig = Rig(storage=FlakyStorage(medium))
        resumed = await rig.binding.session_resume(
            SessionResume(harness=HARNESS, adapter_version="0.4.0")
        )
        self.assertEqual(sorted(resumed.indeterminate), ["call-a", "call-b"])
        again = await rig.binding.before_tool(_before_tool("call-a"))
        self.assertEqual(again.delivered.reason_code, "indeterminate_side_effect")

    async def test_a_concurrent_duplicate_invocation_runs_once(self) -> None:
        journaled = (Dimension.TOOL_ECOSYSTEM, Dimension.CONTROL_SAFETY, Dimension.OBSERVABILITY)
        for dimensions in (DEFAULT_DIMENSIONS, journaled):
            with self.subTest(journal=Dimension.DURABLE_STORAGE in dimensions):
                rig = Rig(dimensions=dimensions)
                await rig.start()
                rig.storage.yield_writes = True
                ran: list[object] = []

                async def execute(arguments, ran=ran):
                    await asyncio.sleep(0)
                    ran.append(arguments)
                    return "ok"

                results = await asyncio.gather(
                    rig.binding.run_tool(_before_tool("call-1"), execute),
                    rig.binding.run_tool(_before_tool("call-1"), execute),
                )
                self.assertEqual(len(ran), 1)
                refused = [result for result in results if not result.ran]
                self.assertEqual(len(refused), 1)
                self.assertEqual(refused[0].outcome.delivered.reason_code, "invocation_in_flight")

    async def test_an_early_release_does_not_let_a_duplicate_write_a_second_intent(self) -> None:
        # A harness that delivers the outcome while the call is still being decided ends
        # the reservation early; the journal must still hold one intent for the id.
        rig = Rig()
        await rig.start()
        rig.storage.yield_writes = True
        first, _, second = await asyncio.gather(
            rig.binding.before_tool(_before_tool("call-1")),
            rig.binding.journal_tool_outcome("call-1", "completed"),
            rig.binding.before_tool(_before_tool("call-1")),
        )
        self.assertEqual([first.proceeds, second.proceeds].count(True), 1)
        refused = second if first.proceeds else first
        self.assertEqual(refused.delivered.reason_code, "already_journaled")
        journal = await _journal(rig.storage)
        self.assertEqual([entry["kind"] for entry in journal], [INTENT])

    async def test_a_completed_side_effect_is_not_run_again(self) -> None:
        medium = MemoryMedium()
        first = Rig(storage=FlakyStorage(medium))
        await first.start()

        async def execute(arguments):
            return "ok"

        await first.binding.run_tool(_before_tool("call-1"), execute)
        rig = Rig(storage=FlakyStorage(medium))
        await rig.binding.session_resume(SessionResume(harness=HARNESS, adapter_version="0.4.0"))
        again = await rig.binding.run_tool(_before_tool("call-1"), execute)
        self.assertFalse(again.ran)
        self.assertEqual(again.outcome.delivered.reason_code, "already_journaled")


# ---------------------------------------------------------------------------
# [M-4] Model boundaries and selection
# ---------------------------------------------------------------------------


class ModelBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_before_model_evaluates_at_model_input(self) -> None:
        rig = Rig()
        await rig.start()
        await rig.binding.before_model(BeforeModel(artifact=_text("hello")))
        self.assertEqual(rig.guard.boundaries, [ContentBoundary.MODEL_INPUT])

    async def test_after_model_evaluates_at_model_output(self) -> None:
        rig = Rig()
        await rig.start()
        await rig.binding.after_model(AfterModel(artifact=_text("hello")))
        self.assertEqual(rig.guard.boundaries, [ContentBoundary.MODEL_OUTPUT])

    async def test_a_rule_for_one_boundary_applies_only_there(self) -> None:
        rig = Rig()
        await rig.start()
        request = await rig.binding.before_model(BeforeModel(artifact=_text("output-only")))
        response = await rig.binding.after_model(AfterModel(artifact=_text("output-only")))
        self.assertTrue(request.proceeds)
        self.assertFalse(response.proceeds)

    async def test_before_model_selects_through_model_selection(self) -> None:
        rig = Rig()
        await rig.start()
        outcome = await rig.binding.before_model(
            BeforeModel(artifact=_text("hello"), selection=_selection_request())
        )
        self.assertIsNotNone(outcome.selection)
        self.assertEqual(rig.last()["binding.model"], "provider-a/model-basic")

    async def test_a_typed_selection_failure_denies_without_substitution(self) -> None:
        selection = _model_selection()
        rig = Rig(selection=selection)
        await rig.start()
        request = ms.SelectionRequest(
            scope=ms.SelectionScope(identity=ExecutionIdentity(tenant_id="tenant-binding")),
            access=ms.AccessContext(),
            requirements=ms.ModelRequirements(),
            requested=ms.ModelSelector(value="no-such-model"),
        )
        outcome = await rig.binding.before_model(
            BeforeModel(artifact=_text("hello"), selection=request)
        )
        self.assertEqual(outcome.delivered.reason_code, "no_model")
        self.assertIsNone(outcome.selection)
        self.assertFalse(outcome.failed)

    async def test_after_model_reports_the_attempt(self) -> None:
        rig = Rig()
        await rig.start()
        chosen = await rig.binding.before_model(
            BeforeModel(artifact=_text("hello"), selection=_selection_request())
        )
        decision = chosen.selection
        assert decision is not None
        attempt = ms.SelectionAttempt(
            selected=decision.selected,
            catalog_revision=decision.catalog_revision,
            occurred_at=datetime(2020, 1, 1, tzinfo=UTC),
            outcome=ms.AttemptOutcome(
                succeeded=False, category=ms.FailureCategory.TIMEOUT, retryable=True
            ),
        )
        reported = await rig.binding.after_model(
            AfterModel(artifact=_text("partial"), attempt=attempt)
        )
        self.assertTrue(reported.proceeds)
        self.assertIsNot(
            rig.selection.availability(decision.selected.descriptor.reference).state,
            ms.AvailabilityState.AVAILABLE,
        )


# ---------------------------------------------------------------------------
# Resolution on the run path
# ---------------------------------------------------------------------------


class ResolutionPathTests(unittest.IsolatedAsyncioTestCase):
    async def test_providers_are_resolved_on_the_run_path(self) -> None:
        rig = Rig()
        self.assertEqual(rig.resolver.requests, [])
        await rig.start()
        await rig.binding.before_tool(_before_tool("call-1"))
        await rig.binding.before_tool(_before_tool("call-2"))
        tool_resolutions = rig.resolver.requests.count(Dimension.TOOL_ECOSYSTEM)
        self.assertEqual(tool_resolutions, 4)

    async def test_one_provider_is_built_per_instance_key(self) -> None:
        rig = Rig()
        await rig.start()
        for index in range(3):
            await rig.binding.before_tool(_before_tool(f"call-{index}"))
            await rig.binding.before_model(BeforeModel(artifact=_text("hello")))
        self.assertEqual(len(rig.built), len(set(rig.built)))
        self.assertGreater(len(rig.resolver.requests), len(rig.built))

    async def test_a_dimension_that_is_not_bound_is_not_resolved(self) -> None:
        rig = Rig(dimensions=(Dimension.OBSERVABILITY, Dimension.CONTROL_SAFETY))
        await rig.start()
        outcome = await rig.binding.before_tool(_before_tool())
        self.assertTrue(outcome.proceeds)
        self.assertNotIn(Dimension.TOOL_ECOSYSTEM, rig.resolver.requests)
        self.assertNotIn(Dimension.DURABLE_STORAGE, rig.resolver.requests)

    async def test_observability_is_always_bound(self) -> None:
        rig = Rig(dimensions=())
        await rig.start()
        self.assertEqual(rig.resolver.requests, [Dimension.OBSERVABILITY])
        self.assertEqual(len(rig.records()), 1)

    def test_a_binding_needs_a_session(self) -> None:
        with self.assertRaises(ValueError):
            Binding(
                ReferenceResolver(()),
                lambda resolution: None,
                identity=ExecutionIdentity(tenant_id="tenant-binding"),
            )


if __name__ == "__main__":
    unittest.main()
