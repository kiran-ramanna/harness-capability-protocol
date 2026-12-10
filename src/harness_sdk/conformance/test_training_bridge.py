# mypy: disable-error-code="attr-defined,misc"
"""Conformance fixture for the typed training-bridge contract."""

from __future__ import annotations

import asyncio
import copy
import inspect
import unittest
from collections.abc import AsyncIterator
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from typing import get_type_hints

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.base import (
    ProviderConformanceMixin,
    run_conformance_case,
)
from harness_sdk.model.message import (
    AssistantMessage,
    Message,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultMessage,
    UserMessage,
)
from harness_sdk.substitution import training_bridge as contract
from harness_sdk.substitution.context_assembly import (
    NormalizationDiagnostic,
    NormalizationDisposition,
    ToolDefinition,
)
from harness_sdk.substitution.model_selection import (
    InvocationTarget,
    ModelReference,
)

#: Every scope record now embeds one identity. The tenant is constant across this
#: fixture because tenant is the isolation boundary, not a per-case variable.
TENANT = "instance-conformance"


def _identity(
    *,
    session_id: str | None = None,
    agent_id: str | None = None,
    principal_id: str | None = None,
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id=session_id,
        agent_id=agent_id,
        principal_id=principal_id,
    )


REQUIRED_BINDING_NAMES = (
    "AnnotationConflictError",
    "AnnotationKind",
    "AnnotationProvenance",
    "AnnotationReceipt",
    "AnnotationSnapshot",
    "AnnotationTarget",
    "AnnotationWriteRequest",
    "CaptureNotAuthorizedError",
    "CapturePolicy",
    "EpisodeDescriptor",
    "EpisodeEvent",
    "EpisodeHandle",
    "EpisodeNotFoundError",
    "EpisodeOpenRequest",
    "EpisodeOutcome",
    "EpisodeOutcomeStatus",
    "EpisodeReference",
    "EpisodeScope",
    "EpisodeSealReceipt",
    "EpisodeSealRequest",
    "EpisodeSealedError",
    "EpisodeStateError",
    "EpisodeTrainingRecord",
    "EventReceipt",
    "EventWriteRequest",
    "ExportNotAuthorizedError",
    "ExportSelection",
    "ExportView",
    "ExportWarning",
    "FailureSummary",
    "HarnessReference",
    "MessageSidecar",
    "ModelOutcomeEvent",
    "ModelOutcomeStatus",
    "ModelRequestEvent",
    "ModelRequestParameters",
    "ModelTrainingSample",
    "ReasoningDisposition",
    "RecordedEvent",
    "RecordedMessage",
    "RetentionExpiredError",
    "SealConflictError",
    "SequenceConflictError",
    "TokenUsage",
    "ToolInvocationEvent",
    "ToolOutcomeEvent",
    "ToolOutcomeStatus",
    "TrainingAnnotation",
    "TrainingBridgeError",
    "TrainingBridgeProvider",
    "TrainingExportRequest",
    "TrainingRecord",
    "TrainingSchema",
)

_BINDING_READY = all(hasattr(contract, name) for name in REQUIRED_BINDING_NAMES)

_START = datetime(2030, 1, 1, tzinfo=UTC)
_EXPIRY = datetime(2030, 2, 1, tzinfo=UTC)
_PURPOSE = "research-training"


async def _collect_records(
    records: AsyncIterator[contract.TrainingRecord],
) -> list[contract.TrainingRecord]:
    return [record async for record in records]


class TrainingBridgeBindingTests(unittest.TestCase):
    """The module publishes the nouns from which provider methods are derived."""

    def test_required_model_types_are_published(self) -> None:
        missing = [name for name in REQUIRED_BINDING_NAMES if not hasattr(contract, name)]
        self.assertEqual(missing, [], f"missing training-bridge binding types: {missing}")

    @unittest.skipUnless(_BINDING_READY, "typed training-bridge binding not implemented")
    def test_episode_reference_is_frozen(self) -> None:
        reference = contract.EpisodeReference(episode_id="episode-1")
        with self.assertRaises(FrozenInstanceError):
            reference.episode_id = "episode-2"

    @unittest.skipUnless(_BINDING_READY, "typed training-bridge binding not implemented")
    def test_episode_scope_identity_members_are_readable_and_not_settable(self) -> None:
        """The previous field names survive as read-only delegating properties, so
        nothing can set a session id independently of the identity it belongs to."""
        scope = contract.EpisodeScope(
            identity=_identity(session_id="session-1", agent_id="agent-1"),
            source_run_id="run-1",
        )
        self.assertEqual(scope.session_id, "session-1")
        self.assertEqual(scope.agent_id, "agent-1")
        self.assertEqual(scope.tenant_id, TENANT)
        self.assertEqual(scope.source_run_id, "run-1")
        # The delegate has no setter, which is the invariant. The exception *type* on
        # assignment differs from ``memory_management``'s because this module uses
        # ``slots=True``: the slots rebuild leaves the generated frozen ``__setattr__``
        # delegating through a stale ``super(cls, self)``, so a non-field name raises
        # ``TypeError`` where a non-slots frozen record raises ``AttributeError``.
        self.assertIsNone(type(scope).session_id.fset)
        with self.assertRaises((AttributeError, TypeError)):
            scope.session_id = "session-2"

    @unittest.skipUnless(_BINDING_READY, "typed training-bridge binding not implemented")
    def test_protocol_signatures_are_noun_derived(self) -> None:
        # The surface is now a core Protocol plus two extension Protocols, so the
        # operations are looked up across all three rather than on one class.
        providers = (
            contract.TrainingBridgeProvider,
            contract.TrainingAnnotationsProvider,
            contract.TrainingExportProvider,
        )
        method_names = (
            "open_episode",
            "record_event",
            "seal_episode",
            "write_annotations",
            "export_training_records",
        )
        located = {
            name
            for provider in providers
            for name in vars(provider)
            if name in method_names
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

    @unittest.skipUnless(_BINDING_READY, "typed training-bridge binding not implemented")
    def test_recorded_message_reuses_message_and_keeps_sidecars_out_of_metadata(
        self,
    ) -> None:
        message = UserMessage.from_text("normalized prompt")
        sidecar = contract.MessageSidecar(
            observed_at=_START,
            invocation_id="invocation-1",
            provider_response_id="response-1",
            replay_of_message_id="message-previous",
            reasoning_disposition=contract.ReasoningDisposition.NOT_APPLICABLE,
            diagnostic_codes=("normalized-role",),
        )
        recorded = contract.RecordedMessage(
            message_id="message-1",
            message=message,
            sidecar=sidecar,
            normalization_diagnostics=(
                NormalizationDiagnostic(
                    source_id="message-1",
                    field="role",
                    disposition=NormalizationDisposition.TRANSFORMED,
                    detail="foreign user role normalized",
                ),
            ),
        )

        self.assertIs(recorded.message, message)
        self.assertEqual(recorded.sidecar.invocation_id, "invocation-1")
        self.assertEqual(recorded.message.metadata, {})


class CoreAndExtensionSplitTests(unittest.TestCase):
    """A harness may implement the episode lifecycle and neither extension.

    These are the assertions that make partial implementation real rather than declared.
    Without them the split is three class names and no guarantee.
    """

    class _CoreOnly:
        """Implements exactly the core episode lifecycle. Nothing else."""

        async def open_episode(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def record_event(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def seal_episode(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    class _CoreAndAnnotations(_CoreOnly):
        async def write_annotations(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    def test_core_only_satisfies_the_core_protocol(self) -> None:
        self.assertIsInstance(self._CoreOnly(), contract.TrainingBridgeProvider)

    def test_core_only_does_not_satisfy_an_extension(self) -> None:
        """The load-bearing half. If an extension Protocol accepted a core-only adapter,
        declaring extensions would carry no information at all."""
        for protocol in (
            contract.TrainingAnnotationsProvider,
            contract.TrainingExportProvider,
        ):
            with self.subTest(extension=protocol.__name__):
                self.assertNotIsInstance(self._CoreOnly(), protocol)

    def test_an_extension_implementation_satisfies_core_and_that_extension_only(
        self,
    ) -> None:
        adapter = self._CoreAndAnnotations()
        self.assertIsInstance(adapter, contract.TrainingBridgeProvider)
        self.assertIsInstance(adapter, contract.TrainingAnnotationsProvider)
        self.assertNotIsInstance(adapter, contract.TrainingExportProvider)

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
            plugin_id="core-and-annotations",
            harness=HarnessReference(name="reference", version="1"),
            dimension=Dimension.TRAINING_BRIDGE,
            interface_version=InterfaceVersion(1, 0),
            supported_operations=frozenset(
                {
                    "open_episode",
                    "record_event",
                    "seal_episode",
                    "write_annotations",
                }
            ),
        )
        self.assertEqual(descriptor.extensions, frozenset({"annotations"}))


class TrainingBridgeConformance(ProviderConformanceMixin):
    """Behavioral obligations for one durable training-bridge provider."""

    provider_protocol = getattr(contract, "TrainingBridgeProvider", object)

    def sample_schema(
        self,
        *,
        schema_id: str = "training.episode",
    ):
        return contract.TrainingSchema(schema_id=schema_id, version=1)

    def sample_policy(
        self,
        *,
        expires_at: datetime = _EXPIRY,
        capture_authorized: bool = True,
    ):
        return contract.CapturePolicy(
            authorization_reference="authorization-1",
            policy_version="policy-v1",
            capture_authorized=capture_authorized,
            consent_scope=frozenset({"conversation-content", "tool-results"}),
            allowed_export_purposes=frozenset({_PURPOSE}),
            redaction_profile="redaction-v1",
            retention_expires_at=expires_at,
        )

    def sample_open_request(
        self,
        *,
        idempotency_key: str = "open-1",
        policy=None,
    ):
        return contract.EpisodeOpenRequest(
            descriptor=contract.EpisodeDescriptor(
                scope=contract.EpisodeScope(
                    identity=_identity(session_id="session-1", agent_id="agent-1"),
                    source_run_id="run-1",
                ),
                schema=self.sample_schema(),
                harness=contract.HarnessReference(
                    name="conformance-harness",
                    version="1",
                ),
                governance=policy or self.sample_policy(),
                started_at=_START,
            ),
            idempotency_key=idempotency_key,
        )

    def sample_message(
        self,
        *,
        message_id: str,
        message: Message,
        observed_at: datetime,
        invocation_id: str | None = None,
        provider_response_id: str | None = None,
        reasoning_disposition=None,
    ):
        return contract.RecordedMessage(
            message_id=message_id,
            message=message,
            sidecar=contract.MessageSidecar(
                observed_at=observed_at,
                invocation_id=invocation_id,
                provider_response_id=provider_response_id,
                reasoning_disposition=(
                    reasoning_disposition
                    or contract.ReasoningDisposition.NOT_APPLICABLE
                ),
            ),
        )

    def sample_events(self):
        request_message = self.sample_message(
            message_id="message-user",
            message=UserMessage.from_text("Look up the incident"),
            observed_at=_START,
        )
        assistant_message = self.sample_message(
            message_id="message-assistant",
            message=AssistantMessage(
                content=[
                    TextBlock("I will inspect it."),
                    ToolCallBlock(
                        id="call-1",
                        name="lookup",
                        arguments={"number": "INC001"},
                    ),
                ]
            ),
            observed_at=_START + timedelta(seconds=2),
            invocation_id="invocation-1",
            provider_response_id="response-1",
            reasoning_disposition=contract.ReasoningDisposition.OMITTED,
        )
        result_message = self.sample_message(
            message_id="message-tool",
            message=ToolResultMessage(
                content=[
                    ToolResultBlock(
                        tool_call_id="call-1",
                        tool_name="lookup",
                        content=[TextBlock("incident found")],
                    )
                ]
            ),
            observed_at=_START + timedelta(seconds=4),
            invocation_id="invocation-1",
        )
        return (
            contract.ModelRequestEvent(
                invocation_id="invocation-1",
                model=ModelReference(provider="provider", model="model"),
                target=InvocationTarget(
                    provider_route="provider-route",
                    model_route="model-route",
                ),
                system_prompt="Follow the tool protocol.",
                messages=(request_message,),
                tools=(
                    ToolDefinition(
                        source_id="tool-lookup",
                        name="lookup",
                        description="Look up an incident",
                        input_schema={
                            "type": "object",
                            "properties": {
                                "number": {"type": "string"},
                            },
                        },
                    ),
                ),
                parameters=contract.ModelRequestParameters(
                    max_output_tokens=100,
                    temperature=0.0,
                    reasoning_effort="low",
                    tool_choice="auto",
                    parallel_tool_calls=False,
                    timeout_ms=5_000,
                    stream=True,
                ),
                submitted_at=_START + timedelta(seconds=1),
            ),
            contract.ModelOutcomeEvent(
                invocation_id="invocation-1",
                status=contract.ModelOutcomeStatus.COMPLETED,
                completed_at=_START + timedelta(seconds=2),
                message=assistant_message,
                stop_reason="tool_calls",
                usage=contract.TokenUsage(
                    input_tokens=3,
                    output_tokens=2,
                ),
                response_model=ModelReference(provider="provider", model="model"),
                latency_ms=1_000,
            ),
            contract.ToolInvocationEvent(
                tool_call_id="call-1",
                origin_invocation_id="invocation-1",
                tool_name="lookup",
                arguments={"number": "INC001"},
                started_at=_START + timedelta(seconds=3),
            ),
            contract.ToolOutcomeEvent(
                tool_call_id="call-1",
                tool_name="lookup",
                status=contract.ToolOutcomeStatus.SUCCEEDED,
                completed_at=_START + timedelta(seconds=4),
                result=result_message,
                duration_ms=1_000,
            ),
        )

    def sample_outcome(self):
        return contract.EpisodeOutcome(
            status=contract.EpisodeOutcomeStatus.COMPLETED,
            stop_reason="finished",
            usage=contract.TokenUsage(
                input_tokens=3,
                output_tokens=2,
                model_requests=1,
                tool_calls=1,
            ),
            ended_at=_START + timedelta(seconds=5),
            final_message_id="message-tool",
        )

    async def open_sample(self, provider):
        return await provider.open_episode(self.sample_open_request())

    async def record_sample_events(self, provider, handle):
        receipts = []
        for sequence, event in enumerate(self.sample_events()):
            receipts.append(
                await provider.record_event(
                    contract.EventWriteRequest(
                        episode=handle.reference,
                        event_id=f"event-{sequence}",
                        idempotency_key=f"event-write-{sequence}",
                        expected_sequence=sequence,
                        event=event,
                    )
                )
            )
        return tuple(receipts)

    async def seal_sample(self, provider, handle, *, idempotency_key="seal-1"):
        return await provider.seal_episode(
            contract.EpisodeSealRequest(
                episode=handle.reference,
                expected_last_sequence=len(self.sample_events()) - 1,
                outcome=self.sample_outcome(),
                idempotency_key=idempotency_key,
            )
        )

    def sample_export_request(
        self,
        episode,
        *,
        view=None,
        purpose: str = _PURPOSE,
        requested_at: datetime = _START + timedelta(days=1),
    ):
        return contract.TrainingExportRequest(
            selection=contract.ExportSelection(
                episodes=(episode,),
                maximum_records=10,
            ),
            schema=self.sample_schema(
                schema_id=(
                    "training.model-sample"
                    if view is contract.ExportView.MODEL_SAMPLE
                    else "training.episode"
                )
            ),
            view=view or contract.ExportView.EPISODE,
            purpose=purpose,
            requested_at=requested_at,
            include_annotations=True,
        )

    def test_open_episode_is_versioned_and_idempotent(self) -> None:
        async def exercise():
            provider = self.make_provider()
            request = self.sample_open_request()
            request_before = copy.deepcopy(request)
            first = await provider.open_episode(request)
            second = await provider.open_episode(request)
            return request, request_before, first, second

        request, request_before, first, second = asyncio.run(exercise())
        self.assertEqual(request, request_before, "open_episode() mutated its request")
        self.assertEqual(first, second, "open_episode() did not honor its idempotency key")
        self.assertTrue(first.reference.episode_id)
        self.assertEqual(first.schema, request.descriptor.schema)
        self.assertEqual(first.next_sequence, 0)
        self.assertTrue(first.storage_revision)

    def test_record_event_returns_contiguous_idempotent_receipts(self) -> None:
        async def exercise():
            provider = self.make_provider()
            handle = await self.open_sample(provider)
            event = self.sample_events()[0]
            request = contract.EventWriteRequest(
                episode=handle.reference,
                event_id="event-0",
                idempotency_key="event-write-0",
                expected_sequence=0,
                event=event,
            )
            request_before = copy.deepcopy(request)
            first = await provider.record_event(request)
            repeated = await provider.record_event(request)
            second = await provider.record_event(
                contract.EventWriteRequest(
                    episode=handle.reference,
                    event_id="event-1",
                    idempotency_key="event-write-1",
                    expected_sequence=1,
                    event=self.sample_events()[1],
                )
            )
            return request, request_before, first, repeated, second

        request, request_before, first, repeated, second = asyncio.run(exercise())
        self.assertEqual(request, request_before, "record_event() mutated its request")
        self.assertEqual(first, repeated)
        self.assertEqual((first.sequence, second.sequence), (0, 1))
        self.assertEqual((first.next_sequence, second.next_sequence), (1, 2))
        self.assertNotEqual(first.storage_revision, second.storage_revision)

    def test_seal_episode_is_idempotent(self) -> None:
        async def exercise():
            provider = self.make_provider()
            handle = await self.open_sample(provider)
            await self.record_sample_events(provider, handle)
            request = contract.EpisodeSealRequest(
                episode=handle.reference,
                expected_last_sequence=len(self.sample_events()) - 1,
                outcome=self.sample_outcome(),
                idempotency_key="seal-1",
            )
            first = await provider.seal_episode(request)
            try:
                second = await provider.seal_episode(request)
            except Exception as exc:  # noqa: BLE001 - any repeat failure violates idempotence
                failure = (
                    f"seal_episode() raised {exc!r} when repeated; "
                    "the contract requires idempotent sealing"
                )
                raise self.failureException(failure) from None
            return first, second

        first, second = asyncio.run(exercise())
        self.assertEqual(first, second, "repeated seal_episode() changed its receipt")

    def test_sealed_episode_rejects_late_events(self) -> None:
        async def exercise():
            provider = self.make_provider()
            handle = await self.open_sample(provider)
            await self.record_sample_events(provider, handle)
            await self.seal_sample(provider, handle)
            with self.assertRaises(contract.EpisodeSealedError):
                await provider.record_event(
                    contract.EventWriteRequest(
                        episode=handle.reference,
                        event_id="late-event",
                        idempotency_key="late-event",
                        expected_sequence=len(self.sample_events()),
                        event=self.sample_events()[0],
                    )
                )

        asyncio.run(exercise())

    def test_annotations_are_post_seal_and_revisioned(self) -> None:
        async def exercise():
            provider = self.make_provider()
            handle = await self.open_sample(provider)
            annotation = contract.TrainingAnnotation(
                annotation_id="annotation-1",
                kind=contract.AnnotationKind.REWARD,
                schema=self.sample_schema(schema_id="annotation.reward"),
                value={"reward": 1},
                target=contract.AnnotationTarget(),
                provenance=contract.AnnotationProvenance(
                    producer="external-grader",
                    producer_version="1",
                    source_run_id="grade-run-1",
                    created_at=_START + timedelta(seconds=6),
                ),
            )
            request = contract.AnnotationWriteRequest(
                episode=handle.reference,
                expected_revision=0,
                annotations=(annotation,),
                idempotency_key="annotation-write-1",
            )
            with self.assertRaises(contract.EpisodeStateError):
                await provider.write_annotations(request)

            await self.record_sample_events(provider, handle)
            await self.seal_sample(provider, handle)
            first = await provider.write_annotations(request)
            repeated = await provider.write_annotations(request)
            with self.assertRaises(contract.AnnotationConflictError):
                await provider.write_annotations(
                    replace(
                        request,
                        idempotency_key="annotation-write-stale",
                    )
                )
            return first, repeated

        first, repeated = asyncio.run(exercise())
        self.assertEqual(first, repeated)
        self.assertEqual(first.revision, 1)
        self.assertEqual(first.annotation_ids, ("annotation-1",))

    def test_export_preserves_selected_episode_and_event_order(self) -> None:
        async def exercise():
            provider = self.make_provider()
            handle = await self.open_sample(provider)
            events = self.sample_events()
            receipts = []
            for sequence, event in enumerate(events):
                receipts.append(
                    await provider.record_event(
                        contract.EventWriteRequest(
                            episode=handle.reference,
                            event_id=f"event-{sequence}",
                            idempotency_key=f"event-write-{sequence}",
                            expected_sequence=sequence,
                            event=event,
                        )
                    )
                )
            await self.seal_sample(provider, handle)
            stream = provider.export_training_records(
                self.sample_export_request(handle.reference)
            )
            self.assertIsInstance(
                stream,
                AsyncIterator,
                "export_training_records() must return an AsyncIterator",
            )
            return handle, tuple(receipts), events, await _collect_records(stream)

        handle, receipts, supplied_events, records = asyncio.run(exercise())
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertIsInstance(record, contract.EpisodeTrainingRecord)
        self.assertEqual(record.episode, handle.reference)
        self.assertEqual(
            tuple(item.sequence for item in record.events),
            tuple(receipt.sequence for receipt in receipts),
        )
        self.assertEqual(
            tuple(type(item.event) for item in record.events),
            tuple(type(event) for event in self.sample_events()),
        )
        exported_message = record.events[0].event.messages[0].message
        supplied_message = supplied_events[0].messages[0].message
        self.assertIsInstance(exported_message, Message)
        self.assertEqual(exported_message, supplied_message)
        self.assertIsNot(exported_message, supplied_message)

    def test_model_sample_export_pairs_request_and_outcome(self) -> None:
        async def exercise():
            provider = self.make_provider()
            handle = await self.open_sample(provider)
            await self.record_sample_events(provider, handle)
            await self.seal_sample(provider, handle)
            return await _collect_records(
                provider.export_training_records(
                    self.sample_export_request(
                        handle.reference,
                        view=contract.ExportView.MODEL_SAMPLE,
                    )
                )
            )

        records = asyncio.run(exercise())
        self.assertEqual(len(records), 1)
        sample = records[0]
        self.assertIsInstance(sample, contract.ModelTrainingSample)
        self.assertEqual(sample.invocation_id, "invocation-1")
        self.assertEqual(sample.request.invocation_id, sample.outcome.invocation_id)
        self.assertEqual(sample.episode_outcome.status, contract.EpisodeOutcomeStatus.COMPLETED)

    def test_export_enforces_purpose_and_retention(self) -> None:
        async def exercise():
            provider = self.make_provider()
            handle = await self.open_sample(provider)
            await self.record_sample_events(provider, handle)
            await self.seal_sample(provider, handle)

            with self.assertRaises(contract.ExportNotAuthorizedError):
                await _collect_records(
                    provider.export_training_records(
                        self.sample_export_request(
                            handle.reference,
                            purpose="unapproved-purpose",
                        )
                    )
                )
            with self.assertRaises(contract.RetentionExpiredError):
                await _collect_records(
                    provider.export_training_records(
                        self.sample_export_request(
                            handle.reference,
                            requested_at=_EXPIRY + timedelta(seconds=1),
                        )
                    )
                )

        asyncio.run(exercise())


class _CompliantTrainingBridgeAdapter:
    """Deterministic in-memory implementation used to prove the fixture."""

    def __init__(self) -> None:
        self._episodes = {}
        self._open_keys = {}
        self._revision = 0

    def _next_revision(self) -> str:
        self._revision += 1
        return f"storage-revision-{self._revision}"

    def _episode(self, reference):
        episode = self._episodes.get(reference.episode_id)
        if episode is None:
            raise contract.EpisodeNotFoundError(reference.episode_id)
        return episode

    async def open_episode(self, request):
        if not request.descriptor.governance.capture_authorized:
            raise contract.CaptureNotAuthorizedError(
                request.descriptor.governance.authorization_reference
            )
        existing_id = self._open_keys.get(request.idempotency_key)
        if existing_id is not None:
            episode = self._episodes[existing_id]
            if episode["open_request"] != request:
                raise contract.EpisodeStateError(
                    "open idempotency key was reused with different content"
                )
            return copy.deepcopy(episode["handle"])

        episode_id = f"episode-{len(self._episodes) + 1}"
        handle = contract.EpisodeHandle(
            reference=contract.EpisodeReference(episode_id=episode_id),
            schema=request.descriptor.schema,
            opened_at=request.descriptor.started_at,
            next_sequence=0,
            storage_revision=self._next_revision(),
        )
        self._open_keys[request.idempotency_key] = episode_id
        self._episodes[episode_id] = {
            "open_request": copy.deepcopy(request),
            "descriptor": copy.deepcopy(request.descriptor),
            "handle": copy.deepcopy(handle),
            "events": [],
            "event_writes": {},
            "seal_request": None,
            "seal_receipt": None,
            "annotation_revision": 0,
            "annotations": [],
            "annotation_writes": {},
        }
        return copy.deepcopy(handle)

    async def record_event(self, request):
        episode = self._episode(request.episode)
        if episode["seal_receipt"] is not None:
            raise contract.EpisodeSealedError(request.episode.episode_id)

        existing = episode["event_writes"].get(request.idempotency_key)
        if existing is not None:
            prior_request, receipt = existing
            if prior_request != request:
                raise contract.SequenceConflictError(
                    "event idempotency key was reused with different content"
                )
            return copy.deepcopy(receipt)

        sequence = len(episode["events"])
        if request.expected_sequence != sequence:
            raise contract.SequenceConflictError(
                f"expected sequence {request.expected_sequence}, next is {sequence}"
            )
        recorded = contract.RecordedEvent(
            event_id=request.event_id,
            sequence=sequence,
            event=copy.deepcopy(request.event),
        )
        revision = self._next_revision()
        receipt = contract.EventReceipt(
            episode=request.episode,
            event_id=request.event_id,
            sequence=sequence,
            next_sequence=sequence + 1,
            storage_revision=revision,
            recorded_at=_START + timedelta(milliseconds=self._revision),
        )
        episode["events"].append(recorded)
        episode["event_writes"][request.idempotency_key] = (
            copy.deepcopy(request),
            copy.deepcopy(receipt),
        )
        return copy.deepcopy(receipt)

    async def seal_episode(self, request):
        episode = self._episode(request.episode)
        if episode["seal_receipt"] is not None:
            if episode["seal_request"] != request:
                raise contract.SealConflictError(
                    "sealed episode received a different terminal outcome"
                )
            return copy.deepcopy(episode["seal_receipt"])

        actual_last = len(episode["events"]) - 1
        if request.expected_last_sequence != actual_last:
            raise contract.SequenceConflictError(
                f"expected last sequence {request.expected_last_sequence}, "
                f"actual is {actual_last}"
            )
        receipt = contract.EpisodeSealReceipt(
            episode=request.episode,
            last_sequence=actual_last,
            outcome=copy.deepcopy(request.outcome),
            storage_revision=self._next_revision(),
            sealed_at=request.outcome.ended_at,
        )
        episode["seal_request"] = copy.deepcopy(request)
        episode["seal_receipt"] = copy.deepcopy(receipt)
        return copy.deepcopy(receipt)

    async def write_annotations(self, request):
        episode = self._episode(request.episode)
        if episode["seal_receipt"] is None:
            raise contract.EpisodeStateError("annotations require a sealed episode")

        existing = episode["annotation_writes"].get(request.idempotency_key)
        if existing is not None:
            prior_request, receipt = existing
            if prior_request != request:
                raise contract.AnnotationConflictError(
                    "annotation idempotency key was reused with different content"
                )
            return copy.deepcopy(receipt)

        if request.expected_revision != episode["annotation_revision"]:
            raise contract.AnnotationConflictError(
                "annotation revision changed"
            )
        revision = episode["annotation_revision"] + 1
        episode["annotation_revision"] = revision
        episode["annotations"].extend(
            (revision, copy.deepcopy(annotation))
            for annotation in request.annotations
        )
        receipt = contract.AnnotationReceipt(
            episode=request.episode,
            revision=revision,
            annotation_ids=tuple(
                annotation.annotation_id for annotation in request.annotations
            ),
            storage_revision=self._next_revision(),
            recorded_at=max(
                annotation.provenance.created_at for annotation in request.annotations
            ),
        )
        episode["annotation_writes"][request.idempotency_key] = (
            copy.deepcopy(request),
            copy.deepcopy(receipt),
        )
        return copy.deepcopy(receipt)

    def export_training_records(self, request):
        async def iterate():
            yielded = 0
            for reference in request.selection.episodes:
                episode = self._episode(reference)
                governance = episode["descriptor"].governance
                if request.purpose not in governance.allowed_export_purposes:
                    raise contract.ExportNotAuthorizedError(request.purpose)
                if request.requested_at > governance.retention_expires_at:
                    raise contract.RetentionExpiredError(reference.episode_id)
                seal = episode["seal_receipt"]
                if seal is None:
                    raise contract.EpisodeStateError(
                        "only sealed episodes can be exported"
                    )

                annotation_revision = (
                    episode["annotation_revision"]
                    if request.annotation_revision is None
                    else request.annotation_revision
                )
                if annotation_revision > episode["annotation_revision"]:
                    raise contract.AnnotationConflictError(
                        "requested annotation revision does not exist"
                    )
                annotations = tuple(
                    copy.deepcopy(annotation)
                    for revision, annotation in episode["annotations"]
                    if request.include_annotations
                    and revision <= annotation_revision
                )
                snapshot = contract.AnnotationSnapshot(
                    revision=annotation_revision,
                    annotations=annotations,
                )

                if request.view is contract.ExportView.EPISODE:
                    if yielded >= request.selection.maximum_records:
                        return
                    yielded += 1
                    yield contract.EpisodeTrainingRecord(
                        schema=request.schema,
                        episode=reference,
                        descriptor=copy.deepcopy(episode["descriptor"]),
                        events=tuple(copy.deepcopy(episode["events"])),
                        outcome=copy.deepcopy(seal.outcome),
                        annotations=snapshot,
                        exported_at=request.requested_at,
                    )
                    continue

                requests = {
                    item.event.invocation_id: item.event
                    for item in episode["events"]
                    if isinstance(item.event, contract.ModelRequestEvent)
                }
                outcomes = {
                    item.event.invocation_id: item.event
                    for item in episode["events"]
                    if isinstance(item.event, contract.ModelOutcomeEvent)
                }
                for invocation_id, model_request in requests.items():
                    model_outcome = outcomes.get(invocation_id)
                    if model_outcome is None:
                        continue
                    if yielded >= request.selection.maximum_records:
                        return
                    yielded += 1
                    yield contract.ModelTrainingSample(
                        schema=request.schema,
                        episode=reference,
                        invocation_id=invocation_id,
                        request=copy.deepcopy(model_request),
                        outcome=copy.deepcopy(model_outcome),
                        episode_outcome=copy.deepcopy(seal.outcome),
                        annotations=snapshot,
                        exported_at=request.requested_at,
                    )

        return iterate()


class _NonCompliantTrainingBridgeAdapter(_CompliantTrainingBridgeAdapter):
    """Has the full Protocol shape but rejects an idempotent seal retry."""

    async def seal_episode(self, request):
        episode = self._episode(request.episode)
        if episode["seal_receipt"] is not None:
            raise RuntimeError("episode already sealed")
        return await super().seal_episode(request)


class _LoopBoundExportAdapter(_CompliantTrainingBridgeAdapter):
    """Valid adapter whose export stream must stay on its creation loop."""

    def export_training_records(self, request):
        creation_loop = asyncio.get_running_loop()
        records = super().export_training_records(request)

        async def iterate():
            if asyncio.get_running_loop() is not creation_loop:
                raise RuntimeError("export stream consumed on a different event loop")
            async for record in records:
                yield record

        return iterate()


@unittest.skipUnless(_BINDING_READY, "typed training-bridge binding not implemented")
class CompliantTrainingBridgeConformance(
    TrainingBridgeConformance,
    unittest.TestCase,
):
    """Runs the fixture against the compliant in-memory adapter."""

    def make_provider(self):
        return _CompliantTrainingBridgeAdapter()


@unittest.skipUnless(_BINDING_READY, "typed training-bridge binding not implemented")
class _FixtureLoopCompatibility(unittest.TestCase):
    """The fixture must consume a loop-bound export on its creation loop."""

    def test_export_stream_is_consumed_on_its_creation_loop(self) -> None:
        class _Check(TrainingBridgeConformance, unittest.TestCase):
            def make_provider(self):
                return _LoopBoundExportAdapter()

        result = run_conformance_case(_Check)
        self.assertTrue(
            result.wasSuccessful(),
            "the fixture moved an export stream across event loops",
        )


@unittest.skipUnless(_BINDING_READY, "typed training-bridge binding not implemented")
class _NonComplianceIsCaught(unittest.TestCase):
    """Proves the fixture rejects the deliberate seal-idempotence violation."""

    def test_fixture_rejects_non_idempotent_sealing_for_the_exact_reason(self) -> None:
        class _Check(TrainingBridgeConformance, unittest.TestCase):
            def make_provider(self):
                return _NonCompliantTrainingBridgeAdapter()

        result = run_conformance_case(_Check)
        self.assertEqual(result.errors, [])
        self.assertEqual(
            len(result.failures),
            1,
            "the deliberately bad adapter should fail exactly the sealing "
            "idempotence check",
        )
        failed_test, failure_text = result.failures[0]
        self.assertTrue(
            failed_test.id().endswith("test_seal_episode_is_idempotent"),
            "the fixture failed the bad adapter for the wrong test",
        )
        self.assertIn(
            "seal_episode() raised RuntimeError('episode already sealed') when "
            "repeated; the contract requires idempotent sealing",
            failure_text,
            "the fixture failed for a reason other than the deliberate "
            "idempotence violation",
        )


if __name__ == "__main__":
    unittest.main()
