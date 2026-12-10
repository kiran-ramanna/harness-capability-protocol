# mypy: disable-error-code="misc"
"""Conformance fixture for the typed context-assembly contract."""

from __future__ import annotations

import asyncio
import copy
import inspect
import unittest
from dataclasses import FrozenInstanceError, replace
from typing import get_type_hints

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.base import (
    ProviderConformanceMixin,
    run_conformance_case,
)
from harness_sdk.model.message import (
    AssistantMessage,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultMessage,
    UserMessage,
)
from harness_sdk.substitution import context_assembly as contract

#: Every scope record now embeds one identity. The tenant is constant across this
#: fixture because tenant is the isolation boundary, not a per-case variable.
TENANT = "instance-conformance"


def _identity(
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
    agent_id: str | None = None,
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id=session_id,
        turn_id=turn_id,
        agent_id=agent_id,
    )


REQUIRED_BINDING_NAMES = (
    "AdjustmentAction",
    "AssemblyRequest",
    "AssemblyResult",
    "AssemblyScope",
    "CacheStability",
    "ContextAdjustment",
    "ContextAssemblyError",
    "ContextAssemblyProvider",
    "ContextAuthority",
    "ContextBudget",
    "ContextBudgetExceededError",
    "ContextContribution",
    "DynamicContextRequest",
    "DynamicContextResult",
    "InstructionContextRequest",
    "InstructionContextResult",
    "InstructionDisposition",
    "InstructionDocument",
    "InstructionLimits",
    "MessageBuildRequest",
    "MessageBuildResult",
    "MessageEntry",
    "MessageNormalizationError",
    "MessagePlacement",
    "NormalizationDiagnostic",
    "NormalizationDisposition",
    "PromptPart",
    "RenderedPrompt",
    "RetentionPolicy",
    "SystemPromptRequest",
    "TokenEstimate",
    "ToolDefinition",
    "TurnContextRequest",
    "TurnContextResult",
)

_BINDING_READY = all(hasattr(contract, name) for name in REQUIRED_BINDING_NAMES)


class ContextAssemblyBindingTests(unittest.TestCase):
    """The module publishes the model that shapes all six operations."""

    def test_required_model_types_are_published(self) -> None:
        missing = [name for name in REQUIRED_BINDING_NAMES if not hasattr(contract, name)]
        self.assertEqual(missing, [], f"missing context-assembly binding types: {missing}")

    @unittest.skipUnless(_BINDING_READY, "typed context-assembly binding not implemented")
    def test_scope_record_is_frozen(self) -> None:
        scope = contract.AssemblyScope(
            identity=_identity(session_id="session", turn_id="turn", agent_id="agent"),
        )
        with self.assertRaises(FrozenInstanceError):
            scope.identity = _identity(session_id="other")

    @unittest.skipUnless(_BINDING_READY, "typed context-assembly binding not implemented")
    def test_identity_members_are_readable_and_not_settable(self) -> None:
        """The previous field names survive as read-only delegating properties, so
        nothing can set a turn id independently of the identity it belongs to."""
        scope = contract.AssemblyScope(
            identity=_identity(session_id="session", turn_id="turn", agent_id="agent"),
            workspace_root="/workspace",
        )
        self.assertEqual(scope.agent_id, "agent")
        self.assertEqual(scope.session_id, "session")
        self.assertEqual(scope.turn_id, "turn")
        self.assertEqual(scope.tenant_id, TENANT)
        self.assertEqual(scope.workspace_root, "/workspace")
        with self.assertRaises(AttributeError):
            scope.turn_id = "other"

    @unittest.skipUnless(_BINDING_READY, "typed context-assembly binding not implemented")
    def test_protocol_signatures_have_no_any_or_kwargs(self) -> None:
        # The surface is now a core Protocol plus two extension Protocols, so the
        # operations are looked up across all three rather than on one class.
        providers = (
            contract.ContextAssemblyProvider,
            contract.ContextInstructionsProvider,
            contract.ContextContributionsProvider,
        )
        method_names = (
            "build_system_prompt",
            "build_dynamic_context",
            "build_input_messages",
            "assemble",
            "load_instruction_context",
            "contribute_turn_context",
        )
        located = {
            name for provider in providers for name in vars(provider) if name in method_names
        }
        self.assertEqual(located, set(method_names))
        for name in method_names:
            method = next(
                getattr(provider, name)
                for provider in providers
                if name in vars(provider)
            )
            rendered = str(inspect.signature(method))
            hints = get_type_hints(method)
            self.assertNotIn("Any", rendered, name)
            self.assertNotIn("kwargs", rendered, name)
            self.assertNotIn("typing.Any", repr(hints), name)


class CoreAndExtensionSplitTests(unittest.TestCase):
    """A harness may implement the core and only some extensions.

    These are the assertions that make partial implementation real rather than declared.
    Without them the split is three class names and no guarantee.
    """

    class _CoreOnly:
        """Implements exactly the core. Nothing else."""

        def build_system_prompt(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def build_dynamic_context(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def build_input_messages(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def assemble(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    class _CoreAndInstructions(_CoreOnly):
        async def load_instruction_context(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    def test_core_only_satisfies_the_core_protocol(self) -> None:
        self.assertIsInstance(self._CoreOnly(), contract.ContextAssemblyProvider)

    def test_core_only_does_not_satisfy_an_extension(self) -> None:
        """The load-bearing half. If an extension Protocol accepted a core-only adapter,
        declaring extensions would carry no information at all."""
        for protocol in (
            contract.ContextInstructionsProvider,
            contract.ContextContributionsProvider,
        ):
            with self.subTest(extension=protocol.__name__):
                self.assertNotIsInstance(self._CoreOnly(), protocol)

    def test_an_extension_implementation_satisfies_core_and_that_extension_only(self) -> None:
        adapter = self._CoreAndInstructions()
        self.assertIsInstance(adapter, contract.ContextAssemblyProvider)
        self.assertIsInstance(adapter, contract.ContextInstructionsProvider)
        self.assertNotIsInstance(adapter, contract.ContextContributionsProvider)

    def test_the_descriptor_agrees_with_the_protocols(self) -> None:
        """The registry and the Protocols must tell the same story about a partial
        implementation, or a resolver and an isinstance check could disagree."""
        from harness_sdk.common.dimensions import Dimension
        from harness_sdk.common.resolution import (
            HarnessReference,
            InterfaceVersion,
            PluginDescriptor,
        )

        descriptor = PluginDescriptor(
            plugin_id="core-and-instructions",
            harness=HarnessReference(name="reference", version="1"),
            dimension=Dimension.CONTEXT_ASSEMBLY,
            interface_version=InterfaceVersion(1, 0),
            supported_operations=frozenset(
                {
                    "build_system_prompt",
                    "build_dynamic_context",
                    "build_input_messages",
                    "assemble",
                    "load_instruction_context",
                }
            ),
        )
        self.assertEqual(descriptor.extensions, frozenset({"instructions"}))


class ContextAssemblyConformance(ProviderConformanceMixin):
    """Behavioral obligations for a context-assembly provider."""

    provider_protocol = getattr(contract, "ContextAssemblyProvider", object)

    def sample_scope(self):
        return contract.AssemblyScope(
            identity=_identity(
                session_id="conformance-session",
                turn_id="conformance-turn",
                agent_id="conformance-agent",
            ),
            workspace_root="/workspace",
            project_root="/workspace/project",
        )

    def sample_instruction_request(self):
        return contract.InstructionContextRequest(
            scope=self.sample_scope(),
            limits=contract.InstructionLimits(
                max_characters_per_source=12,
                max_total_characters=18,
            ),
        )

    def sample_prompt_request(self, instructions):
        return contract.SystemPromptRequest(
            scope=self.sample_scope(),
            parts=(
                contract.PromptPart(
                    source_id="prompt.identity",
                    content="identity",
                    priority=0,
                    cache_stability=contract.CacheStability.STABLE,
                    retention=contract.RetentionPolicy.REQUIRED,
                ),
                contract.PromptPart(
                    source_id="prompt.policy",
                    content="policy",
                    priority=1,
                    cache_stability=contract.CacheStability.STABLE,
                    retention=contract.RetentionPolicy.REQUIRED,
                ),
            ),
            instructions=instructions,
        )

    def sample_history(self):
        assistant = AssistantMessage(
            content=[
                ToolCallBlock(
                    id="call-1",
                    name="lookup",
                    arguments={"number": "INC001"},
                )
            ]
        )
        result = ToolResultMessage(
            content=[
                ToolResultBlock(
                    tool_call_id="call-1",
                    tool_name="lookup",
                    content=[TextBlock("found")],
                )
            ]
        )
        return (
            contract.MessageEntry(
                source_id="history.assistant-call",
                message=assistant,
                placement=contract.MessagePlacement.HISTORY,
                cache_stability=contract.CacheStability.SESSION,
                retention=contract.RetentionPolicy.REQUIRED,
            ),
            contract.MessageEntry(
                source_id="history.tool-result",
                message=result,
                placement=contract.MessagePlacement.HISTORY,
                cache_stability=contract.CacheStability.SESSION,
                retention=contract.RetentionPolicy.REQUIRED,
            ),
        )

    def sample_current_input(self):
        return contract.MessageEntry(
            source_id="turn.current-input",
            message=UserMessage.from_text("What happened?"),
            placement=contract.MessagePlacement.CURRENT_INPUT,
            cache_stability=contract.CacheStability.TURN,
            retention=contract.RetentionPolicy.REQUIRED,
        )

    def sample_turn_request(self):
        return contract.TurnContextRequest(
            scope=self.sample_scope(),
            current_input=self.sample_current_input().message,
            candidates=(
                contract.ContextContribution(
                    source_id="turn.page",
                    content="record INC001",
                    placement=contract.MessagePlacement.BEFORE_CURRENT_INPUT,
                    priority=0,
                    cache_stability=contract.CacheStability.TURN,
                    retention=contract.RetentionPolicy.DROPPABLE,
                    authority=contract.ContextAuthority.DATA,
                ),
            ),
        )

    def sample_tools(self):
        return (
            contract.ToolDefinition(
                source_id="tool.lookup",
                name="lookup",
                description="Look up a record",
                input_schema={
                    "type": "object",
                    "properties": {"number": {"type": "string"}},
                },
            ),
        )

    async def build_sample_request(self, provider, *, budget_tokens=10_000):
        """Assemble a request using whichever extensions ``provider`` actually declares.

        Neither extension is part of the core, so a core-only provider must be able
        to run every obligation this builds a fixture for — `assemble` and its callers,
        not `load_instruction_context` or `contribute_turn_context` themselves. Calling
        either unconditionally made every core-only provider fail obligations it does not
        claim to serve, which is internally inconsistent with
        `test_core_only_satisfies_the_core_protocol` blessing exactly such a provider.
        """
        if isinstance(provider, contract.ContextInstructionsProvider):
            instructions = (
                await provider.load_instruction_context(self.sample_instruction_request())
            ).documents
        else:
            instructions = ()
        prompt = provider.build_system_prompt(self.sample_prompt_request(instructions))
        if isinstance(provider, contract.ContextContributionsProvider):
            contributions = (
                await provider.contribute_turn_context(self.sample_turn_request())
            ).contributions
        else:
            contributions = ()
        dynamic = provider.build_dynamic_context(
            contract.DynamicContextRequest(
                scope=self.sample_scope(),
                contributions=contributions,
            )
        )
        messages = await provider.build_input_messages(
            contract.MessageBuildRequest(
                history=self.sample_history(),
                current_input=self.sample_current_input(),
                dynamic_context=dynamic,
            )
        )
        return contract.AssemblyRequest(
            scope=self.sample_scope(),
            model="conformance-model",
            system_prompt=prompt,
            messages=messages,
            tools=self.sample_tools(),
            budget=contract.ContextBudget(max_input_tokens=budget_tokens),
        )

    def test_instruction_limits_and_dispositions(self) -> None:
        async def exercise():
            provider = self.make_provider()
            request = self.sample_instruction_request()
            result = await provider.load_instruction_context(request)
            return request, result

        request, result = asyncio.run(exercise())
        self.assertIsInstance(result, contract.InstructionContextResult)
        self.assertTrue(result.documents)
        per_source = request.limits.max_characters_per_source
        total = request.limits.max_total_characters
        self.assertLessEqual(sum(len(doc.content) for doc in result.documents), total)
        for document in result.documents:
            self.assertLessEqual(len(document.content), per_source)
            if document.disposition is contract.InstructionDisposition.INCLUDED:
                self.assertEqual(document.original_characters, len(document.content))
            elif document.disposition is contract.InstructionDisposition.TRUNCATED:
                self.assertGreater(document.original_characters, len(document.content))
            else:
                self.assertEqual(document.content, "")

    def test_rendered_source_order_is_preserved(self) -> None:
        """Verifies `build_system_prompt` and `build_dynamic_context`, both core.

        Exercised through whichever extensions the provider declares — see
        `build_sample_request` on why neither extension call may be unconditional here.
        """

        async def exercise():
            provider = self.make_provider()
            if isinstance(provider, contract.ContextInstructionsProvider):
                instructions = (
                    await provider.load_instruction_context(
                        self.sample_instruction_request()
                    )
                ).documents
            else:
                instructions = ()
            prompt = provider.build_system_prompt(
                self.sample_prompt_request(instructions)
            )
            if isinstance(provider, contract.ContextContributionsProvider):
                turn = await provider.contribute_turn_context(self.sample_turn_request())
                contributions = turn.contributions
            else:
                contributions = ()
            dynamic = provider.build_dynamic_context(
                contract.DynamicContextRequest(
                    scope=self.sample_scope(),
                    contributions=contributions,
                )
            )
            return instructions, prompt, contributions, dynamic

        instructions, prompt, contributions, dynamic = asyncio.run(exercise())
        expected_prompt_sources = (
            "prompt.identity",
            "prompt.policy",
            *(doc.source_id for doc in instructions if doc.content),
        )
        self.assertEqual(prompt.source_ids, expected_prompt_sources)
        self.assertEqual(
            tuple(entry.source_id for entry in dynamic.entries),
            tuple(item.source_id for item in contributions),
        )

    def test_message_build_is_fresh_and_keeps_current_input_last(self) -> None:
        """Verifies `build_input_messages`, core — exercised via whichever contribution
        source the provider declares, per the same rule as the test above."""

        async def exercise():
            provider = self.make_provider()
            if isinstance(provider, contract.ContextContributionsProvider):
                turn = await provider.contribute_turn_context(self.sample_turn_request())
                contributions = turn.contributions
            else:
                contributions = ()
            dynamic = provider.build_dynamic_context(
                contract.DynamicContextRequest(
                    scope=self.sample_scope(),
                    contributions=contributions,
                )
            )
            request = contract.MessageBuildRequest(
                history=self.sample_history(),
                current_input=self.sample_current_input(),
                dynamic_context=dynamic,
            )
            snapshot = copy.deepcopy(request)
            result = await provider.build_input_messages(request)
            return request, snapshot, result

        request, snapshot, result = asyncio.run(exercise())
        self.assertEqual(request, snapshot, "provider mutated the input graph")
        current = [
            entry
            for entry in result.entries
            if entry.placement is contract.MessagePlacement.CURRENT_INPUT
        ]
        self.assertEqual(len(current), 1)
        self.assertEqual(result.entries[-1].source_id, request.current_input.source_id)

        input_by_source = {
            entry.source_id: entry
            for entry in (*request.history, *request.dynamic_context.entries, request.current_input)
        }
        for entry in result.entries:
            source = input_by_source[entry.source_id]
            self.assertIsNot(entry.message, source.message)

        call_index = next(
            i
            for i, entry in enumerate(result.entries)
            if entry.source_id == "history.assistant-call"
        )
        result_index = next(
            i
            for i, entry in enumerate(result.entries)
            if entry.source_id == "history.tool-result"
        )
        self.assertEqual(result_index, call_index + 1)
        call_block = result.entries[call_index].message.content[0]
        result_block = result.entries[result_index].message.content[0]
        self.assertEqual(call_block.id, result_block.tool_call_id)

    def test_assembly_accounts_for_complete_surface(self) -> None:
        async def exercise():
            provider = self.make_provider()
            request = await self.build_sample_request(provider)
            snapshot = copy.deepcopy(request)
            result = await provider.assemble(request)
            return request, snapshot, result

        request, snapshot, result = asyncio.run(exercise())
        self.assertEqual(request, snapshot, "assemble() mutated the request")
        self.assertEqual(result.system_prompt, request.system_prompt.content)
        self.assertEqual(result.tools, request.tools)
        self.assertEqual(
            result.estimate.total_tokens,
            result.estimate.system_prompt_tokens
            + result.estimate.message_tokens
            + result.estimate.tool_definition_tokens,
        )
        self.assertGreaterEqual(result.estimate.system_prompt_tokens, 0)
        self.assertGreaterEqual(result.estimate.message_tokens, 0)
        self.assertGreaterEqual(result.estimate.tool_definition_tokens, 0)
        self.assertLessEqual(
            result.estimate.total_tokens,
            request.budget.max_input_tokens,
        )
        for returned, entry in zip(result.messages, request.messages.entries, strict=True):
            self.assertIsNot(returned, entry.message)

    def test_impossible_budget_raises_typed_error(self) -> None:
        async def exercise():
            provider = self.make_provider()
            request = await self.build_sample_request(provider, budget_tokens=1)
            with self.assertRaises(contract.ContextBudgetExceededError):
                await provider.assemble(request)

        asyncio.run(exercise())


class _CompliantContextAssemblyAdapter:
    """Small deterministic implementation used to prove the fixture."""

    async def load_instruction_context(self, request):
        sources = (
            ("instructions.workspace", "workspace instructions"),
            ("instructions.project", "project instructions"),
        )
        remaining = request.limits.max_total_characters
        documents = []
        for priority, (source_id, original) in enumerate(sources):
            per_source = request.limits.max_characters_per_source
            retained_limit = min(per_source, remaining)
            content = original[: max(retained_limit, 0)]
            if not content:
                disposition = contract.InstructionDisposition.OMITTED
            elif len(content) < len(original):
                disposition = contract.InstructionDisposition.TRUNCATED
            else:
                disposition = contract.InstructionDisposition.INCLUDED
            documents.append(
                contract.InstructionDocument(
                    source_id=source_id,
                    content=content,
                    original_characters=len(original),
                    priority=priority,
                    cache_stability=contract.CacheStability.SESSION,
                    retention=contract.RetentionPolicy.TRUNCATABLE,
                    disposition=disposition,
                )
            )
            remaining -= len(content)
        return contract.InstructionContextResult(documents=tuple(documents))

    def build_system_prompt(self, request):
        parts = sorted(
            request.parts,
            key=lambda item: (item.priority, request.parts.index(item)),
        )
        instructions = sorted(
            (item for item in request.instructions if item.content),
            key=lambda item: (item.priority, request.instructions.index(item)),
        )
        sources = (*parts, *instructions)
        return contract.RenderedPrompt(
            content="\n\n".join(item.content for item in sources),
            source_ids=tuple(item.source_id for item in sources),
        )

    async def contribute_turn_context(self, request):
        return contract.TurnContextResult(contributions=request.candidates)

    def build_dynamic_context(self, request):
        entries = []
        for item in sorted(
            request.contributions,
            key=lambda value: (
                value.placement.value,
                value.priority,
                request.contributions.index(value),
            ),
        ):
            content = item.content
            if item.authority is contract.ContextAuthority.DATA:
                content = f"<context-data>\n{content}\n</context-data>"
            entries.append(
                contract.MessageEntry(
                    source_id=item.source_id,
                    message=UserMessage.from_text(content),
                    placement=item.placement,
                    priority=item.priority,
                    cache_stability=item.cache_stability,
                    retention=item.retention,
                )
            )
        return contract.DynamicContextResult(entries=tuple(entries))

    async def build_input_messages(self, request):
        before_history = sorted(
            (
                entry
                for entry in request.dynamic_context.entries
                if entry.placement is contract.MessagePlacement.BEFORE_HISTORY
            ),
            key=lambda entry: (entry.priority, request.dynamic_context.entries.index(entry)),
        )
        before_current = sorted(
            (
                entry
                for entry in request.dynamic_context.entries
                if entry.placement
                is contract.MessagePlacement.BEFORE_CURRENT_INPUT
            ),
            key=lambda entry: (entry.priority, request.dynamic_context.entries.index(entry)),
        )
        ordered = (
            *before_history,
            *request.history,
            *before_current,
            request.current_input,
        )
        return contract.MessageBuildResult(
            entries=tuple(
                replace(entry, message=copy.deepcopy(entry.message)) for entry in ordered
            )
        )

    async def assemble(self, request):
        entries = list(request.messages.entries)
        adjustments = []

        while True:
            estimate = self._estimate(request.system_prompt.content, entries, request.tools)
            if request.budget is None or estimate.total_tokens <= request.budget.max_input_tokens:
                break
            drop_index = next(
                (
                    index
                    for index in range(len(entries) - 1, -1, -1)
                    if entries[index].retention
                    is contract.RetentionPolicy.DROPPABLE
                ),
                None,
            )
            if drop_index is None:
                raise contract.ContextBudgetExceededError(
                    "required context exceeds max_input_tokens"
                )
            dropped = entries.pop(drop_index)
            dropped_tokens = self._message_tokens(dropped.message)
            adjustments.append(
                contract.ContextAdjustment(
                    source_id=dropped.source_id,
                    action=contract.AdjustmentAction.OMITTED,
                    original_tokens=dropped_tokens,
                    retained_tokens=0,
                    reason="input budget",
                )
            )

        return contract.AssemblyResult(
            system_prompt=request.system_prompt.content,
            messages=tuple(copy.deepcopy(entry.message) for entry in entries),
            tools=request.tools,
            estimate=estimate,
            adjustments=tuple(adjustments),
        )

    def _estimate(self, system_prompt, entries, tools):
        system_tokens = self._text_tokens(system_prompt)
        message_tokens = sum(self._message_tokens(entry.message) for entry in entries)
        tool_tokens = sum(
            self._text_tokens(tool.name)
            + self._text_tokens(tool.description)
            + self._text_tokens(repr(tool.input_schema))
            for tool in tools
        )
        return contract.TokenEstimate(
            system_prompt_tokens=system_tokens,
            message_tokens=message_tokens,
            tool_definition_tokens=tool_tokens,
            total_tokens=system_tokens + message_tokens + tool_tokens,
        )

    @staticmethod
    def _text_tokens(text):
        return 0 if not text else max(1, (len(text) + 3) // 4)

    def _message_tokens(self, message):
        return max(1, self._text_tokens(message.text))


class _MutatingContextAssemblyAdapter(_CompliantContextAssemblyAdapter):
    """Has the full shape but mutates the caller's current-input message."""

    async def build_input_messages(self, request):
        request.current_input.message.content[0].text = "mutated"
        return await super().build_input_messages(request)


@unittest.skipUnless(_BINDING_READY, "typed context-assembly binding not implemented")
class CompliantContextAssemblyConformance(
    ContextAssemblyConformance,
    unittest.TestCase,
):
    """Runs the fixture against the compliant in-memory adapter."""

    def make_provider(self):
        return _CompliantContextAssemblyAdapter()


@unittest.skipUnless(_BINDING_READY, "typed context-assembly binding not implemented")
class _NonComplianceIsCaught(unittest.TestCase):
    """The real fixture rejects the deliberate nested-mutation violation."""

    def test_fixture_rejects_nested_message_mutation(self) -> None:
        class _Check(ContextAssemblyConformance, unittest.TestCase):
            def make_provider(self):
                return _MutatingContextAssemblyAdapter()

        result = run_conformance_case(_Check)
        failed_test_ids = [test.id() for test, _ in result.failures]
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertTrue(
            any(
                test_id.endswith(
                    "test_message_build_is_fresh_and_keeps_current_input_last"
                )
                for test_id in failed_test_ids
            )
        )


if __name__ == "__main__":
    unittest.main()
