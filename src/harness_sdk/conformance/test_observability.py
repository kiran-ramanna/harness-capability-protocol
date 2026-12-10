# mypy: disable-error-code="arg-type,misc"
"""Conformance fixture for the model-derived observability contract."""

from __future__ import annotations

import copy
import inspect
import unittest
from dataclasses import FrozenInstanceError, fields
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import get_type_hints

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.base import (
    ProviderConformanceMixin,
    run_conformance_case,
)
from harness_sdk.substitution import observability as contract

#: Every scope record now embeds one identity. The tenant is constant across this
#: fixture because tenant is the isolation boundary, not a per-case variable.
TENANT = "instance-conformance"


def _identity(
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
    agent_id: str | None = None,
    subagent_id: str | None = None,
) -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id=TENANT,
        session_id=session_id,
        turn_id=turn_id,
        agent_id=agent_id,
        subagent_id=subagent_id,
    )


REQUIRED_BINDING_NAMES = (
    "AttributeValue",
    "AttemptOutcome",
    "CAPABILITY_OBSERVABILITY",
    "OBSERVATION_SCHEMA_VERSION",
    "CloseRequest",
    "CloseResult",
    "CostObservation",
    "CostSource",
    "CostStatus",
    "DropReason",
    "EventObservation",
    "FlushRequest",
    "FlushResult",
    "FlushStatus",
    "LogObservation",
    "LogSeverity",
    "MetricDimension",
    "MetricKind",
    "MetricSample",
    "ModelCallObservation",
    "ModelReference",
    "ModelUsage",
    "Observation",
    "ObservationAttribute",
    "ObservationBatch",
    "ObservationCursor",
    "ObservationKind",
    "ObservationPayload",
    "ObservationScope",
    "ObservabilityError",
    "ObservabilityProvider",
    "ProviderClosedError",
    "PublicationDisposition",
    "PublicationReceipt",
    "PublicationStatus",
    "RecordedObservation",
    "ReplayGap",
    "ReplayPage",
    "ReplayRequest",
    "SpanKind",
    "SpanObservation",
    "SpanStatus",
    "TraceContext",
)

_BINDING_READY = all(hasattr(contract, name) for name in REQUIRED_BINDING_NAMES)


class ObservabilityBindingTests(unittest.TestCase):
    """The module publishes the records that shape every provider operation."""

    def test_required_model_types_are_published(self) -> None:
        missing = [
            name for name in REQUIRED_BINDING_NAMES if not hasattr(contract, name)
        ]
        self.assertEqual(missing, [], f"missing observability binding types: {missing}")

    @unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
    def test_protocol_signatures_have_no_any_or_kwargs(self) -> None:
        # The surface is now a core Protocol plus two extension Protocols, so the
        # operations are looked up across all three rather than on one class.
        providers = (
            contract.ObservabilityProvider,
            contract.ObservabilityLifecycleProvider,
            contract.ObservabilityReplayProvider,
        )
        method_names = ("publish", "replay", "flush", "close")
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

    @unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
    def test_records_are_frozen_and_reject_sensitive_dimensions(self) -> None:
        scope = contract.ObservationScope(
            identity=_identity(session_id="session", turn_id="turn-1"),
            execution_id="run-binding",
        )
        with self.assertRaises(FrozenInstanceError):
            scope.execution_id = "other"

        # The previous field names survive as read-only delegating properties, so
        # nothing can set a turn id on a scope independently of the identity it belongs to.
        self.assertEqual(scope.turn_id, "turn-1")
        self.assertEqual(scope.session_id, "session")
        self.assertEqual(scope.tenant_id, TENANT)
        # The rejection is asserted as a pair rather than as ``AttributeError`` alone,
        # which is what the memory dimension asserts. This record is
        # ``frozen=True, slots=True``, and a frozen slotted dataclass rebuilds the class,
        # so its generated ``__setattr__`` reaches a stale ``super()`` cell for any
        # non-field name and the assignment is refused with ``TypeError`` before the
        # setter-less property is ever consulted. Either exception means the same thing:
        # a delegate cannot be assigned.
        with self.assertRaises((AttributeError, TypeError)):
            scope.turn_id = "turn-2"

        with self.assertRaisesRegex(ValueError, "forbidden observation attribute"):
            contract.ObservationAttribute(key="api_key", value="not-a-real-key")
        for sensitive_key in (
            "accessToken",
            "customer.email",
            "endpoint_url",
            "tool.arguments",
        ):
            with self.subTest(sensitive_key=sensitive_key):
                with self.assertRaisesRegex(
                    ValueError,
                    "forbidden observation attribute",
                ):
                    contract.ObservationAttribute(
                        key=sensitive_key,
                        value="redacted",
                    )
        with self.assertRaisesRegex(ValueError, "forbidden metric dimension"):
            contract.MetricDimension(key="session_id", value="session")
        with self.assertRaisesRegex(ValueError, "low-cardinality token"):
            contract.MetricDimension(key="outcome", value="customer supplied prose")
        with self.assertRaisesRegex(ValueError, "pricing_version cannot be a URL"):
            contract.CostObservation(
                status=contract.CostStatus.ESTIMATED,
                source=contract.CostSource.CONFIGURED,
                amount=Decimal("0.01"),
                currency="USD",
                pricing_version="https://pricing.example",
            )
        with self.assertRaisesRegex(ValueError, "reasoning_tokens"):
            contract.ModelUsage(output_tokens=1, reasoning_tokens=2)

    @unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
    def test_all_six_identity_fields_are_forbidden_as_free_form_keys(self) -> None:
        """`common/identity.py`'s `ExecutionIdentity` has six fields. Before this
        fix, `_FORBIDDEN_ATTRIBUTE_KEYS` rejected only three of them (`tenant_id`,
        `session_id`, `turn_id`) and silently accepted `principal_id`, `agent_id`, and
        `subagent_id` as free-form attribute/dimension keys -- identity belongs in the
        typed `ObservationScope`, not duplicated as an untyped key on either record.
        """
        for identity_field in (
            "tenant_id",
            "session_id",
            "turn_id",
            "principal_id",
            "agent_id",
            "subagent_id",
        ):
            with self.subTest(identity_field=identity_field, record="ObservationAttribute"):
                with self.assertRaisesRegex(ValueError, "forbidden observation attribute"):
                    contract.ObservationAttribute(key=identity_field, value="x")
            with self.subTest(identity_field=identity_field, record="MetricDimension"):
                with self.assertRaisesRegex(ValueError, "forbidden metric dimension"):
                    contract.MetricDimension(key=identity_field, value="x")

    @unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
    def test_records_enforce_closed_classifications_and_member_types(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        invalid = (
            lambda: contract.LogObservation(
                severity="info",
                code="run.started",
                summary="run started",
            ),
            lambda: contract.SpanObservation(
                name="stage.execute",
                span_kind="task",
                started_at=now,
                ended_at=now,
            ),
            lambda: contract.SpanObservation(
                name="stage.execute",
                span_kind=contract.SpanKind.TASK,
                started_at=now,
                ended_at=now,
                status="ok",
            ),
            lambda: contract.MetricSample(
                name="stage.duration",
                metric_kind="histogram",
                value=1.0,
            ),
            lambda: contract.CostObservation(
                status="actual",
                source=contract.CostSource.CONFIGURED,
                amount=Decimal("0.01"),
                currency="USD",
            ),
            lambda: contract.CostObservation(
                status=contract.CostStatus.ACTUAL,
                source="configured",
                amount=Decimal("0.01"),
                currency="USD",
            ),
            lambda: contract.PublicationDisposition(
                observation_id="obs-1",
                status="dropped",
                drop_reason=contract.DropReason.POLICY,
            ),
            lambda: contract.PublicationDisposition(
                observation_id="obs-1",
                status=contract.PublicationStatus.DROPPED,
                drop_reason="policy",
            ),
            lambda: contract.PublicationDisposition(
                observation_id="obs-1",
                status=contract.PublicationStatus.ACCEPTED,
                cursor="cursor-1",
            ),
            lambda: contract.FlushResult(
                status="drained",
                completed_at=now,
                exported_count=0,
                pending_count=0,
                dropped_count=0,
            ),
            lambda: contract.EventObservation(
                name="run.started",
                attributes=("not-an-attribute",),
            ),
            lambda: contract.MetricSample(
                name="stage.duration",
                metric_kind=contract.MetricKind.HISTOGRAM,
                value=1.0,
                dimensions=("not-a-dimension",),
            ),
            lambda: contract.ReplayPage(
                records=(),
                next_cursor=None,
                oldest_available=None,
                gap=None,
                end_of_stream=1,
            ),
        )
        for make_invalid in invalid:
            with self.subTest(make_invalid=make_invalid):
                with self.assertRaises(TypeError):
                    make_invalid()

    @unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
    def test_model_call_reuses_selection_outcome_without_content_fields(self) -> None:
        call = contract.ModelCallObservation(
            call_id="call-binding",
            model=contract.ModelReference(provider="provider", model="model"),
            started_at=datetime(2026, 1, 1, tzinfo=UTC),
            ended_at=datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC),
            outcome=contract.AttemptOutcome(succeeded=True),
            usage=contract.ModelUsage(input_tokens=3, output_tokens=2),
            cost=contract.CostObservation(
                status=contract.CostStatus.ESTIMATED,
                source=contract.CostSource.CONFIGURED,
                amount=Decimal("0.01"),
                currency="USD",
                pricing_version="pricing-v1",
            ),
        )
        self.assertIsInstance(call.outcome, contract.AttemptOutcome)
        field_names = {item.name for item in fields(contract.ModelCallObservation)}
        self.assertTrue(
            {
                "prompt",
                "response",
                "messages",
                "tool_input",
                "tool_output",
            }.isdisjoint(field_names),
            "operational model-call records must not carry trajectory content",
        )


class CoreAndExtensionSplitTests(unittest.TestCase):
    """A harness may implement the core and only some extensions.

    These are the assertions that make partial implementation real rather than declared.
    Without them the split is three class names and no guarantee.
    """

    class _CoreOnly:
        """Implements exactly the core. Nothing else — the shape of a plain sink."""

        def publish(self, batch):  # noqa: ANN001, ANN201
            raise NotImplementedError

    class _CoreAndLifecycle(_CoreOnly):
        def flush(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        def close(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    def test_core_only_satisfies_the_core_protocol(self) -> None:
        self.assertIsInstance(self._CoreOnly(), contract.ObservabilityProvider)

    def test_core_only_does_not_satisfy_an_extension(self) -> None:
        """The load-bearing half. If an extension Protocol accepted a core-only adapter,
        declaring extensions would carry no information at all."""
        for protocol in (
            contract.ObservabilityLifecycleProvider,
            contract.ObservabilityReplayProvider,
        ):
            with self.subTest(extension=protocol.__name__):
                self.assertNotIsInstance(self._CoreOnly(), protocol)

    def test_an_extension_implementation_satisfies_core_and_that_extension_only(self) -> None:
        adapter = self._CoreAndLifecycle()
        self.assertIsInstance(adapter, contract.ObservabilityProvider)
        self.assertIsInstance(adapter, contract.ObservabilityLifecycleProvider)
        self.assertNotIsInstance(adapter, contract.ObservabilityReplayProvider)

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
            plugin_id="core-and-lifecycle",
            harness=HarnessReference(name="reference", version="1"),
            dimension=Dimension.OBSERVABILITY,
            interface_version=InterfaceVersion(1, 0),
            supported_operations=frozenset({"publish", "flush", "close"}),
        )
        self.assertEqual(descriptor.extensions, frozenset({"lifecycle"}))


class ObservabilityConformance(ProviderConformanceMixin):
    """Behavioral obligations for one observability provider."""

    provider_protocol = getattr(contract, "ObservabilityProvider", object)

    #: Whether *this concrete test case* means to exercise the replay/lifecycle extensions.
    #: Declared by whoever writes ``make_provider()`` for their own case, defaulting to
    #: True so any existing or future full-implementation case keeps the original,
    #: stricter behaviour with no change needed.
    #:
    #: Deliberately NOT inferred from ``isinstance(provider, ObservabilityReplayProvider)``
    #: -- a structural check cannot distinguish "this provider
    #: legitimately does not implement replay" (the core-only case these flags exist to let
    #: through) from "this provider's registration claims replay support it does not
    #: actually have" (a real defect an earlier `AttributeError` used to catch by
    #: accident, and that a structural skip would catch nothing). A provider missing the
    #: method it was told to have looks, from the outside, identical to one that never
    #: claimed it. The person who wrote *this test case* is the one party who genuinely
    #: knows which one it is, so this is the seam that gets that fact, rather than trying to
    #: rediscover it from the object's shape.
    exercises_replay = True
    exercises_lifecycle = True
    #: Whether this case's provider chains its retained records. Defaults to False so a
    #: provider written before chaining existed keeps passing; a provider that claims the
    #: Record conformance level sets it True.
    exercises_record_chain = False

    def sample_observation(self, index: int):
        occurred_at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(
            seconds=index
        )
        return contract.Observation(
            observation_id=f"observation-{index}",
            occurred_at=occurred_at,
            scope=contract.ObservationScope(
                identity=_identity(
                    session_id="conformance-session",
                    turn_id="turn-1",
                ),
                execution_id="run-conformance",
                stage="execute",
            ),
            trace=contract.TraceContext(
                trace_id="1" * 32,
                span_id=f"{index:016x}",
                trace_flags="01",
            ),
            payload=contract.EventObservation(
                name="conformance.event",
                attributes=(
                    contract.ObservationAttribute(key="index", value=index),
                ),
            ),
        )

    def test_publication_is_ordered_idempotent_and_input_fresh(self) -> None:
        provider = self.make_provider()
        observations = (self.sample_observation(1), self.sample_observation(2))
        batch = contract.ObservationBatch(
            batch_id="batch-first",
            observations=observations,
        )
        before = copy.deepcopy(batch)

        first = provider.publish(batch)
        duplicate = provider.publish(
            contract.ObservationBatch(
                batch_id="batch-duplicate",
                observations=observations,
            )
        )

        self.assertEqual(batch, before, "publish() mutated its input graph")
        self.assertEqual(
            tuple(item.status for item in first.dispositions),
            (
                contract.PublicationStatus.ACCEPTED,
                contract.PublicationStatus.ACCEPTED,
            ),
        )
        first_sequences = tuple(
            item.cursor.sequence for item in first.dispositions
        )
        self.assertEqual(first_sequences, (1, 2))
        self.assertEqual(
            tuple(item.status for item in duplicate.dispositions),
            (
                contract.PublicationStatus.DUPLICATE,
                contract.PublicationStatus.DUPLICATE,
            ),
        )
        self.assertEqual(
            tuple(item.cursor.sequence for item in duplicate.dispositions),
            first_sequences,
            "duplicate observations must resolve to their original cursors",
        )

    def test_replay_preserves_order_and_reports_retention_gap(self) -> None:
        if not self.exercises_replay:
            self.skipTest("this case does not exercise the replay extension")
        provider = self.make_provider()
        provider.publish(
            contract.ObservationBatch(
                batch_id="batch-replay",
                observations=tuple(
                    self.sample_observation(index) for index in range(1, 6)
                ),
            )
        )

        page = provider.replay(
            contract.ReplayRequest(
                after=contract.ObservationCursor(sequence=1),
                limit=10,
            )
        )
        sequences = tuple(item.cursor.sequence for item in page.records)
        self.assertEqual(
            sequences,
            tuple(sorted(sequences)),
            "replay() must preserve ascending provider sequence",
        )
        self.assertEqual(sequences, (3, 4, 5))
        self.assertEqual(
            tuple(item.observation.observation_id for item in page.records),
            ("observation-3", "observation-4", "observation-5"),
        )
        self.assertIsNotNone(page.gap)
        assert page.gap is not None  # narrows Optional for the checker only
        self.assertEqual(page.gap.oldest_available.sequence, 3)
        assert page.next_cursor is not None  # narrows Optional for the checker only
        self.assertEqual(page.next_cursor.sequence, 5)
        self.assertTrue(page.end_of_stream)

    def test_retained_records_are_hash_chained(self) -> None:
        if not self.exercises_record_chain:
            self.skipTest("this case does not exercise record chaining")
        provider = self.make_provider()
        provider.publish(
            contract.ObservationBatch(
                batch_id="batch-chain",
                observations=tuple(self.sample_observation(index) for index in (1, 2)),
            )
        )
        page = provider.replay(contract.ReplayRequest(after=None, limit=10))
        self.assertTrue(page.records)
        self.assertTrue(
            all(record.digest is not None for record in page.records),
            "a chaining provider returned an unchained record",
        )
        verification = contract.verify_record_chain(
            page.records, anchor=contract.GENESIS_DIGEST
        )
        self.assertTrue(
            verification.valid,
            f"retained records do not form a hash chain: {verification.reason}",
        )
        self.assertEqual(verification.verified_count, len(page.records))

    def test_flush_and_close_are_explicit_and_idempotent(self) -> None:
        if not self.exercises_lifecycle:
            self.skipTest("this case does not exercise the lifecycle extension")
        provider = self.make_provider()
        provider.publish(
            contract.ObservationBatch(
                batch_id="batch-close",
                observations=(self.sample_observation(1),),
            )
        )

        flushed = provider.flush(contract.FlushRequest())
        self.assertIs(flushed.status, contract.FlushStatus.DRAINED)
        self.assertEqual(flushed.exported_count, 1)
        self.assertEqual(flushed.pending_count, 0)

        first_close = provider.close(contract.CloseRequest())
        second_close = provider.close(contract.CloseRequest())
        self.assertFalse(first_close.already_closed)
        self.assertTrue(second_close.already_closed)
        self.assertEqual(second_close.flush.pending_count, 0)
        with self.assertRaises(contract.ProviderClosedError):
            provider.publish(
                contract.ObservationBatch(
                    batch_id="batch-after-close",
                    observations=(self.sample_observation(2),),
                )
            )

        no_drain_provider = self.make_provider()
        no_drain_provider.publish(
            contract.ObservationBatch(
                batch_id="batch-no-drain",
                observations=(self.sample_observation(3),),
            )
        )
        no_drain_close = no_drain_provider.close(
            contract.CloseRequest(drain=False)
        )
        self.assertIs(no_drain_close.flush.status, contract.FlushStatus.PARTIAL)
        self.assertEqual(no_drain_close.flush.pending_count, 1)


class _CompliantObservabilityAdapter:
    """Deterministic in-memory provider used to prove the fixture."""

    def __init__(self, retention_capacity=3) -> None:
        self._retention_capacity = retention_capacity
        self._records = []
        self._cursor_by_id = {}
        self._next_sequence = 0
        self._pending = 0
        self._closed = False
        self._last_digest = contract.GENESIS_DIGEST

    @staticmethod
    def _now():
        return datetime(2026, 1, 2, tzinfo=UTC)

    def publish(self, batch):
        if self._closed:
            raise contract.ProviderClosedError("observability provider is closed")

        dispositions = []
        for observation in batch.observations:
            existing = self._cursor_by_id.get(observation.observation_id)
            if existing is not None:
                dispositions.append(
                    contract.PublicationDisposition(
                        observation_id=observation.observation_id,
                        status=contract.PublicationStatus.DUPLICATE,
                        cursor=existing,
                    )
                )
                continue

            self._next_sequence += 1
            cursor = contract.ObservationCursor(sequence=self._next_sequence)
            admitted = contract.chain_record(
                cursor,
                copy.deepcopy(observation),
                self._now(),
                self._last_digest,
            )
            assert admitted.digest is not None
            self._last_digest = admitted.digest
            self._records.append(admitted)
            if len(self._records) > self._retention_capacity:
                self._records.pop(0)
            self._cursor_by_id[observation.observation_id] = cursor
            self._pending += 1
            dispositions.append(
                contract.PublicationDisposition(
                    observation_id=observation.observation_id,
                    status=contract.PublicationStatus.ACCEPTED,
                    cursor=cursor,
                )
            )

        return contract.PublicationReceipt(
            batch_id=batch.batch_id,
            dispositions=tuple(dispositions),
            completed_at=self._now(),
        )

    def replay(self, request):
        after_sequence = request.after.sequence if request.after is not None else 0
        oldest = self._records[0].cursor if self._records else None
        gap = None
        if oldest is not None and after_sequence < oldest.sequence - 1:
            gap = contract.ReplayGap(
                requested_after=request.after,
                oldest_available=oldest,
            )
        candidates = [
            item
            for item in self._records
            if item.cursor.sequence > after_sequence
        ]
        selected = tuple(candidates[: request.limit])
        next_cursor = selected[-1].cursor if selected else request.after
        remaining = candidates[request.limit :]
        return contract.ReplayPage(
            records=selected,
            next_cursor=next_cursor,
            oldest_available=oldest,
            gap=gap,
            end_of_stream=not remaining,
        )

    def flush(self, request):
        exported = self._pending
        self._pending = 0
        through = (
            contract.ObservationCursor(sequence=self._next_sequence)
            if self._next_sequence
            else None
        )
        return contract.FlushResult(
            status=contract.FlushStatus.DRAINED,
            completed_at=self._now(),
            exported_count=exported,
            pending_count=0,
            dropped_count=0,
            through=through,
        )

    def close(self, request):
        already_closed = self._closed
        flush = (
            self.flush(contract.FlushRequest(deadline=request.deadline))
            if request.drain and not already_closed
            else contract.FlushResult(
                status=(
                    contract.FlushStatus.PARTIAL
                    if self._pending
                    else contract.FlushStatus.DRAINED
                ),
                completed_at=self._now(),
                exported_count=0,
                pending_count=self._pending,
                dropped_count=0,
                through=(
                    contract.ObservationCursor(sequence=self._next_sequence)
                    if self._next_sequence
                    else None
                ),
            )
        )
        self._closed = True
        return contract.CloseResult(
            completed_at=self._now(),
            already_closed=already_closed,
            flush=flush,
        )


@unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
class CompliantObservabilityConformance(
    ObservabilityConformance,
    unittest.TestCase,
):
    """Run the fixture against the deterministic in-memory provider."""

    exercises_record_chain = True

    def make_provider(self):
        return _CompliantObservabilityAdapter()


class _CoreOnlyObservabilityAdapter:
    """Implements exactly the core `publish` operation -- no replay, flush, or close.

    The shape of a plain sink: legitimate under `ObservabilityProvider` alone, and the
    contract's own core/extension split (`common/operations.py`) says a provider like this
    must be conformance-testable without the two extensions it never declared.
    """

    def __init__(self) -> None:
        self._next_sequence = 0
        self._cursor_by_id: dict[str, contract.ObservationCursor] = {}

    @staticmethod
    def _now():
        return datetime(2026, 1, 2, tzinfo=UTC)

    def publish(self, batch):
        dispositions = []
        for observation in batch.observations:
            existing = self._cursor_by_id.get(observation.observation_id)
            if existing is not None:
                dispositions.append(
                    contract.PublicationDisposition(
                        observation_id=observation.observation_id,
                        status=contract.PublicationStatus.DUPLICATE,
                        cursor=existing,
                    )
                )
                continue
            self._next_sequence += 1
            cursor = contract.ObservationCursor(sequence=self._next_sequence)
            self._cursor_by_id[observation.observation_id] = cursor
            dispositions.append(
                contract.PublicationDisposition(
                    observation_id=observation.observation_id,
                    status=contract.PublicationStatus.ACCEPTED,
                    cursor=cursor,
                )
            )
        return contract.PublicationReceipt(
            batch_id=batch.batch_id,
            dispositions=tuple(dispositions),
            completed_at=self._now(),
        )


@unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
class CoreOnlyObservabilityConformance(unittest.TestCase):
    """A core-only provider must be able to run this suite. An earlier version of
    `test_replay_preserves_order_and_reports_retention_gap` and
    `test_flush_and_close_are_explicit_and_idempotent` called `provider.replay`/
    `provider.flush`/`provider.close` unconditionally and raised `AttributeError` against
    exactly this adapter ("observability: failures=0 errors=2").

    A later fix inferred the skip from
    ``isinstance(provider, ObservabilityReplayProvider)`` -- structural, so it could not
    tell "this provider legitimately does not implement replay" apart from "this
    provider's registration claims replay support the object does not actually have."
    The second shape is a real defect a conformance suite exists to catch, and the
    original ``AttributeError`` caught it by accident; the structural guard caught
    nothing. `exercises_replay`/`exercises_lifecycle` are now explicit, test-author-set
    flags (default ``True``) rather than inferred from the object, so only a case that
    positively declares itself core-only skips -- a case that says nothing, or says
    False dishonestly while its own object is broken, still gets the real
    ``AttributeError`` it always did.
    """

    def test_core_only_provider_runs_the_core_suite_without_error(self) -> None:
        class _Case(ObservabilityConformance, unittest.TestCase):
            exercises_replay = False
            exercises_lifecycle = False

            def make_provider(self):
                return _CoreOnlyObservabilityAdapter()

        result = run_conformance_case(_Case)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.failures, [])
        skipped_names = {test.id().rsplit(".", 1)[-1] for test, _ in result.skipped}
        self.assertEqual(
            skipped_names,
            {
                "test_replay_preserves_order_and_reports_retention_gap",
                "test_flush_and_close_are_explicit_and_idempotent",
                "test_retained_records_are_hash_chained",
            },
        )
        # Five tests total (the three above, plus the core publish test and the inherited
        # runtime-protocol-conformance check) -- three skip, and the other two must have
        # actually run and passed, not been silently dropped by the loader.
        self.assertEqual(result.testsRun, 5)


@unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
class RecordChainTests(unittest.TestCase):
    """The chain detects alteration, removal and reordering, and nothing else."""

    def _chain(self, count: int):
        adapter = _CompliantObservabilityAdapter(retention_capacity=count)
        adapter.publish(
            contract.ObservationBatch(
                batch_id="batch-chain-unit",
                observations=tuple(
                    ObservabilityConformance.sample_observation(None, index)
                    for index in range(1, count + 1)
                ),
            )
        )
        return tuple(adapter._records)

    def test_an_untouched_chain_verifies_from_genesis(self) -> None:
        records = self._chain(4)
        result = contract.verify_record_chain(records, anchor=contract.GENESIS_DIGEST)
        self.assertTrue(result.valid)
        self.assertEqual(result.verified_count, 4)

    def test_the_digest_is_deterministic(self) -> None:
        first, second = self._chain(2), self._chain(2)
        self.assertEqual([r.digest for r in first], [r.digest for r in second])

    def test_an_altered_record_is_detected(self) -> None:
        records = list(self._chain(3))
        other = ObservabilityConformance.sample_observation(None, 9)
        records[1] = contract.RecordedObservation(
            cursor=records[1].cursor,
            observation=other,
            admitted_at=records[1].admitted_at,
            digest=records[1].digest,
            previous_digest=records[1].previous_digest,
        )
        result = contract.verify_record_chain(records)
        self.assertFalse(result.valid)
        self.assertEqual(result.first_invalid_sequence, 2)

    def test_a_removed_record_is_detected(self) -> None:
        records = self._chain(3)
        result = contract.verify_record_chain((records[0], records[2]))
        self.assertFalse(result.valid)
        self.assertEqual(result.first_invalid_sequence, 3)

    def test_reordering_is_detected(self) -> None:
        records = self._chain(3)
        result = contract.verify_record_chain((records[0], records[2], records[1]))
        self.assertFalse(result.valid)

    def test_a_page_cut_at_its_end_is_detected_only_against_a_published_head(self) -> None:
        records = self._chain(5)
        head = records[-1].digest
        cut = records[:3]
        self.assertTrue(
            contract.verify_record_chain(cut, anchor=contract.GENESIS_DIGEST).valid
        )
        result = contract.verify_record_chain(
            cut, anchor=contract.GENESIS_DIGEST, expected_head=head
        )
        self.assertFalse(result.valid)
        self.assertEqual(result.first_invalid_sequence, 3)
        self.assertFalse(
            contract.verify_record_chain(
                (), anchor=contract.GENESIS_DIGEST, expected_head=head
            ).valid
        )
        self.assertTrue(
            contract.verify_record_chain(
                records, anchor=contract.GENESIS_DIGEST, expected_head=head
            ).valid
        )

    def test_a_rewritten_history_is_detected_against_a_published_head(self) -> None:
        records = self._chain(3)
        head = records[-1].digest
        rebuilt = []
        previous = contract.GENESIS_DIGEST
        for index, record in enumerate(records, start=1):
            observation = (
                ObservabilityConformance.sample_observation(None, 9)
                if index == 2
                else record.observation
            )
            item = contract.chain_record(
                record.cursor, observation, record.admitted_at, previous
            )
            rebuilt.append(item)
            assert item.digest is not None
            previous = item.digest
        self.assertTrue(
            contract.verify_record_chain(rebuilt, anchor=contract.GENESIS_DIGEST).valid
        )
        self.assertFalse(
            contract.verify_record_chain(
                rebuilt, anchor=contract.GENESIS_DIGEST, expected_head=head
            ).valid
        )

    def test_a_page_after_a_gap_verifies_against_a_trusted_anchor_only(self) -> None:
        records = self._chain(4)
        self.assertTrue(contract.verify_record_chain(records[2:]).valid)
        self.assertTrue(
            contract.verify_record_chain(records[2:], anchor=records[1].digest).valid
        )
        self.assertFalse(
            contract.verify_record_chain(records[2:], anchor=contract.GENESIS_DIGEST).valid
        )

    def test_an_unchained_record_makes_no_claim_and_fails_verification(self) -> None:
        record = self._chain(1)[0]
        unchained = contract.RecordedObservation(
            cursor=record.cursor,
            observation=record.observation,
            admitted_at=record.admitted_at,
        )
        self.assertIsNone(unchained.digest)
        self.assertFalse(contract.verify_record_chain((unchained,)).valid)

    def test_digest_fields_are_set_together_and_well_formed(self) -> None:
        record = self._chain(1)[0]
        with self.assertRaises(ValueError):
            contract.RecordedObservation(
                cursor=record.cursor,
                observation=record.observation,
                admitted_at=record.admitted_at,
                digest=record.digest,
            )
        with self.assertRaises(ValueError):
            contract.RecordedObservation(
                cursor=record.cursor,
                observation=record.observation,
                admitted_at=record.admitted_at,
                digest="NOT-HEX",
                previous_digest=contract.GENESIS_DIGEST,
            )

    def test_a_provider_claiming_chaining_with_unchained_records_is_rejected(self) -> None:
        class _Unchained(_CompliantObservabilityAdapter):
            def replay(self, request):
                page = super().replay(request)
                return contract.ReplayPage(
                    records=tuple(
                        contract.RecordedObservation(
                            cursor=r.cursor,
                            observation=r.observation,
                            admitted_at=r.admitted_at,
                        )
                        for r in page.records
                    ),
                    next_cursor=page.next_cursor,
                    oldest_available=page.oldest_available,
                    gap=page.gap,
                    end_of_stream=page.end_of_stream,
                )

        class _Case(ObservabilityConformance, unittest.TestCase):
            exercises_record_chain = True

            def make_provider(self):
                return _Unchained()

        result = run_conformance_case(_Case)
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertTrue(
            result.failures[0][0].id().endswith("test_retained_records_are_hash_chained")
        )


@unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
class CanonicalFormTests(unittest.TestCase):
    """The canonical form is fixed by value rules, so other bindings can reproduce it."""

    def test_a_fixed_record_has_a_fixed_digest(self) -> None:
        # Reproduced independently with an RFC 8785 serialiser in JavaScript.
        digest = contract.record_digest(
            contract.ObservationCursor(sequence=1),
            ObservabilityConformance.sample_observation(None, 1),
            datetime(2026, 1, 1, 0, 0, 5, tzinfo=UTC),
            contract.GENESIS_DIGEST,
        )
        self.assertEqual(
            digest, "1d35e6bdf5e7dbaf1467d0edf0e7c8f435fdaef6adff8f56809f2d2050512244"
        )

    def test_numbers_use_the_rfc_8785_form(self) -> None:
        from harness_sdk.substitution.observability.chain import _format_float

        vectors = {
            5.0: "5",
            -0.0: "0",
            0.1: "0.1",
            -1.5: "-1.5",
            1e-6: "0.000001",
            1e-7: "1e-7",
            1e16: "10000000000000000",
            1e21: "1e+21",
            5e-324: "5e-324",
            333333333.3333333: "333333333.3333333",
            1.7976931348623157e308: "1.7976931348623157e+308",
        }
        for value, expected in vectors.items():
            with self.subTest(value=value):
                self.assertEqual(_format_float(value), expected)
        with self.assertRaises(TypeError):
            _format_float(float("nan"))

    def test_timestamps_and_decimals_have_one_spelling(self) -> None:
        from harness_sdk.substitution.observability.chain import _canonical

        offset = timezone(timedelta(hours=2))
        self.assertEqual(
            _canonical(datetime(2026, 1, 1, 2, 0, tzinfo=offset)),
            "2026-01-01T00:00:00.000000Z",
        )
        self.assertEqual(
            _canonical(datetime(999, 1, 1, tzinfo=UTC)), "0999-01-01T00:00:00.000000Z"
        )
        with self.assertRaises(TypeError):
            _canonical(datetime(2026, 1, 1))
        self.assertEqual(_canonical(Decimal("1E+2")), "100")
        self.assertEqual(_canonical(Decimal("1.50")), "1.50")

    def test_keys_sort_by_utf16_code_units(self) -> None:
        from harness_sdk.substitution.observability.chain import _serialise

        self.assertEqual(
            _serialise({"\U0001f600": 2, "\uff61": 1, "a": 0}),
            '{"a":0,"\U0001f600":2,"\uff61":1}',
        )


@unittest.skipUnless(_BINDING_READY, "typed observability binding not implemented")
class ObservabilityDiscriminationTests(unittest.TestCase):
    """Prove the fixture rejects a provider that reorders replay."""

    def test_known_bad_adapter_is_rejected_for_replay_order(self) -> None:
        from harness_sdk.conformance.noncompliant_observability import (
            NonCompliantObservabilityAdapter,
        )

        class _KnownBadCase(ObservabilityConformance, unittest.TestCase):
            def make_provider(self):
                return NonCompliantObservabilityAdapter()

        result = run_conformance_case(_KnownBadCase)
        failed_test_ids = [test.id() for test, _ in result.failures]
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertTrue(
            any(
                test_id.endswith(
                    "test_replay_preserves_order_and_reports_retention_gap"
                )
                for test_id in failed_test_ids
            )
        )
        self.assertIn(
            "replay() must preserve ascending provider sequence",
            result.failures[0][1],
        )


if __name__ == "__main__":
    unittest.main()
