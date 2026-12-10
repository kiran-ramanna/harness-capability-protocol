# mypy: disable-error-code="misc"
"""Conformance fixture for the typed memory-management contract."""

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
    Message,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultMessage,
    UserMessage,
)
from harness_sdk.substitution import memory_management as contract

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
    "CompactionArtifact",
    "CompactionAssessment",
    "CompactionAssessmentRequest",
    "CompactionDisposition",
    "CompactionError",
    "CompactionPolicy",
    "CompactionRequest",
    "CompactionResult",
    "CompactionState",
    "CompactionTrigger",
    "ContinuationState",
    "HistoryEntry",
    "JsonValue",
    "LineageRepair",
    "MemoryManagementError",
    "MemoryManagementProvider",
    "MemorySearchHit",
    "MemorySearchRequest",
    "MemorySearchResult",
    "PrunedSession",
    "RecallError",
    "RetentionCause",
    "RetentionError",
    "RetentionSweepRequest",
    "RetentionSweepResult",
    "SessionConflictError",
    "SessionLineage",
    "SessionLoadRequest",
    "SessionLoadResult",
    "SessionPersistenceError",
    "SessionReference",
    "SessionRetentionPolicy",
    "SessionSaveRequest",
    "SessionSaveResult",
    "SessionSnapshot",
    "SessionState",
    "SessionStateError",
    "SnapshotDurability",
    "TokenCountSource",
    "TokenPressure",
    "UserMemoryScope",
    "UserProfile",
    "UserProfileRequest",
    "UserProfileResult",
)

_BINDING_READY = all(hasattr(contract, name) for name in REQUIRED_BINDING_NAMES)


class MemoryManagementBindingTests(unittest.TestCase):
    """The module publishes the model that shapes every provider operation."""

    def test_required_model_types_are_published(self) -> None:
        missing = [name for name in REQUIRED_BINDING_NAMES if not hasattr(contract, name)]
        self.assertEqual(missing, [], f"missing memory-management binding types: {missing}")

    @unittest.skipUnless(_BINDING_READY, "typed memory-management binding not implemented")
    def test_session_reference_is_frozen(self) -> None:
        reference = contract.SessionReference(identity=_identity(session_id="session"))
        with self.assertRaises(FrozenInstanceError):
            reference.identity = _identity(session_id="other")

    @unittest.skipUnless(_BINDING_READY, "typed memory-management binding not implemented")
    def test_identity_members_are_readable_and_not_settable(self) -> None:
        """The previous field names survive as read-only delegating properties, so
        nothing can set a session id independently of the identity it belongs to."""
        reference = contract.SessionReference(
            identity=_identity(session_id="session", agent_id="agent-1")
        )
        self.assertEqual(reference.session_id, "session")
        self.assertEqual(reference.agent_id, "agent-1")
        self.assertEqual(reference.tenant_id, TENANT)
        with self.assertRaises(AttributeError):
            reference.session_id = "other"

    @unittest.skipUnless(_BINDING_READY, "typed memory-management binding not implemented")
    def test_protocol_signatures_have_no_any_or_kwargs(self) -> None:
        # The surface is now a core Protocol plus three extension Protocols, so the
        # operations are looked up across all four rather than on one class.
        providers = (
            contract.MemoryManagementProvider,
            contract.MemoryCompactionProvider,
            contract.MemoryRecallProvider,
            contract.MemoryRetentionProvider,
        )
        method_names = (
            "load_session",
            "save_session",
            "assess_compaction",
            "compact",
            "load_user_profile",
            "search_memory",
            "prune_sessions",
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
    Without them the split is four class names and no guarantee.
    """

    class _CoreOnly:
        """Implements exactly the core. Nothing else."""

        async def load_session(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def save_session(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    class _CoreAndCompaction(_CoreOnly):
        def assess_compaction(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

        async def compact(self, request):  # noqa: ANN001, ANN201
            raise NotImplementedError

    def test_core_only_satisfies_the_core_protocol(self) -> None:
        self.assertIsInstance(self._CoreOnly(), contract.MemoryManagementProvider)

    def test_core_only_does_not_satisfy_an_extension(self) -> None:
        """The load-bearing half. If an extension Protocol accepted a core-only adapter,
        declaring extensions would carry no information at all."""
        for protocol in (
            contract.MemoryCompactionProvider,
            contract.MemoryRecallProvider,
            contract.MemoryRetentionProvider,
        ):
            with self.subTest(extension=protocol.__name__):
                self.assertNotIsInstance(self._CoreOnly(), protocol)

    def test_an_extension_implementation_satisfies_core_and_that_extension_only(self) -> None:
        adapter = self._CoreAndCompaction()
        self.assertIsInstance(adapter, contract.MemoryManagementProvider)
        self.assertIsInstance(adapter, contract.MemoryCompactionProvider)
        self.assertNotIsInstance(adapter, contract.MemoryRecallProvider)
        self.assertNotIsInstance(adapter, contract.MemoryRetentionProvider)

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
            plugin_id="core-and-compaction",
            harness=HarnessReference(name="reference", version="1"),
            dimension=Dimension.MEMORY_MANAGEMENT,
            interface_version=InterfaceVersion(1, 0),
            supported_operations=frozenset(
                {"load_session", "save_session", "assess_compaction", "compact"}
            ),
        )
        self.assertEqual(descriptor.extensions, frozenset({"compaction"}))


class MemoryManagementConformance(ProviderConformanceMixin):
    """Behavioral obligations for one memory-management provider."""

    provider_protocol = getattr(contract, "MemoryManagementProvider", object)

    def sample_lineage(
        self,
        *,
        session_id="conformance-session",
        segment_id="segment-1",
        parent_segment_id=None,
    ):
        return contract.SessionLineage(
            session_id=session_id,
            segment_id=segment_id,
            parent_segment_id=parent_segment_id,
        )

    def sample_history(self):
        return (
            contract.HistoryEntry(
                entry_id="old-user",
                message=UserMessage.from_text("Earlier request"),
            ),
            contract.HistoryEntry(
                entry_id="assistant-call",
                message=AssistantMessage(
                    content=[
                        ToolCallBlock(
                            id="call-1",
                            name="lookup",
                            arguments={"number": "INC001"},
                        )
                    ]
                ),
            ),
            contract.HistoryEntry(
                entry_id="tool-result",
                message=ToolResultMessage(
                    content=[
                        ToolResultBlock(
                            tool_call_id="call-1",
                            tool_name="lookup",
                            content=[TextBlock("found")],
                        )
                    ]
                ),
            ),
            contract.HistoryEntry(
                entry_id="recent-user",
                message=UserMessage.from_text("Continue from that result"),
            ),
        )

    def sample_state(
        self,
        *,
        session_id="conformance-session",
        segment_id="segment-1",
        parent_segment_id=None,
    ):
        return contract.SessionState(
            lineage=self.sample_lineage(
                session_id=session_id,
                segment_id=segment_id,
                parent_segment_id=parent_segment_id,
            ),
            history=self.sample_history(),
            continuation=contract.ContinuationState(
                schema_id="conformance.runtime",
                schema_version=1,
                payload={
                    "active_task": "investigate",
                    "pending_steps": ("verify", "report"),
                },
            ),
            compaction=contract.CompactionState(
                last_input_tokens=40,
                consecutive_failures=0,
                compaction_count=0,
            ),
        )

    def sample_pressure(self):
        return contract.TokenPressure(
            trigger=contract.CompactionTrigger.PROACTIVE,
            observed_input_tokens=120,
            estimated_input_tokens=95,
        )

    def sample_policy(self):
        return contract.CompactionPolicy(
            max_context_tokens=100,
            trigger_tokens=80,
            target_tokens=50,
            preserve_recent_tokens=30,
            max_consecutive_failures=3,
            allow_summarization=True,
            allow_offload=True,
        )

    def reference_for(self, state, *, tenant_id=TENANT):
        """The :class:`SessionReference` naming ``state``'s session.

        ``SessionSaveRequest`` requires the reference and requires its session id to match
        the state's lineage, so deriving one from the other here keeps every call site from
        restating the pair — and restating it is how they would drift apart.
        """
        return contract.SessionReference(
            identity=ExecutionIdentity(
                tenant_id=tenant_id,
                session_id=state.lineage.session_id,
            ),
            segment_id=state.lineage.segment_id,
        )

    def save_request(self, state, **overrides):
        """A save request for ``state``, with its reference derived rather than passed."""
        overrides.setdefault("session", self.reference_for(state))
        overrides.setdefault("required_durability", contract.SnapshotDurability.DURABLE)
        return contract.SessionSaveRequest(state=state, **overrides)

    async def save_sample_state(self, provider, state=None):
        return await provider.save_session(self.save_request(state or self.sample_state()))

    def test_save_load_is_atomic_fresh_and_revisioned(self) -> None:
        async def exercise():
            provider = self.make_provider()
            state = self.sample_state()
            snapshot_before = copy.deepcopy(state)
            saved = await self.save_sample_state(provider, state)
            loaded = await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id=state.lineage.session_id),
                        segment_id=state.lineage.segment_id,
                    ),
                    minimum_durability=contract.SnapshotDurability.DURABLE,
                )
            )
            return provider, state, snapshot_before, saved, loaded

        provider, state, state_before, saved, loaded = asyncio.run(exercise())
        self.assertEqual(state, state_before, "save_session() mutated the input graph")
        self.assertTrue(saved.created)
        self.assertIsNotNone(loaded.snapshot)
        self.assertEqual(loaded.snapshot.revision, saved.snapshot.revision)
        self.assertEqual(loaded.snapshot.state, state)
        for returned, supplied in zip(
            loaded.snapshot.state.history,
            state.history,
            strict=True,
        ):
            self.assertIsInstance(returned.message, Message)
            self.assertIsNot(returned.message, supplied.message)

        async def stale_write():
            with self.assertRaises(contract.SessionConflictError):
                await provider.save_session(
                    self.save_request(state, expected_revision="stale-revision")
                )

        asyncio.run(stale_write())

    def test_a_save_is_scoped_to_the_tenant_that_authored_it(self) -> None:
        """Two tenants writing the same session id must not see each other's state.

        This is the obligation that makes ``SessionSaveRequest.session`` mean something.
        Before that member existed a save carried no tenant at all, so a provider could not
        scope a write however much it wanted to, and isolation rested on a deployment
        assumption — one store instance per tenant — that cannot be asked of an
        independently written service without requiring a process per tenant.

        The check is deliberately expressed through the published interface only: write as
        one tenant, read as another, and require the second read not to observe the first
        write. A provider is free to isolate by any mechanism it likes, including separate
        physical stores; what it may not do is ignore the tenant and let ``session_id``
        alone decide, because ``session_id`` is minted per tenant and collides across them.
        """

        async def exercise():
            provider = self.make_provider()
            state = self.sample_state(session_id="shared-session-id")

            await provider.save_session(
                contract.SessionSaveRequest(
                    session=self.reference_for(state, tenant_id="tenant-alpha"),
                    state=state,
                    required_durability=contract.SnapshotDurability.DURABLE,
                )
            )

            return await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=ExecutionIdentity(
                            tenant_id="tenant-beta",
                            session_id=state.lineage.session_id,
                        ),
                        segment_id=state.lineage.segment_id,
                    ),
                    minimum_durability=contract.SnapshotDurability.DURABLE,
                )
            )

        other_tenant = asyncio.run(exercise())
        self.assertIsNone(
            other_tenant.snapshot,
            "a session saved by tenant-alpha was readable by tenant-beta under the same "
            "session id. save_session() must scope the write by "
            "request.session.tenant_id; keying on session_id alone lets two tenants "
            "collide, because session ids are minted per tenant.",
        )

    def test_a_save_may_not_be_ambiguous_about_which_session_it_writes(self) -> None:
        """The request's session id and the state's lineage must agree.

        Permitting them to differ would force every provider to choose which to trust, and
        a provider that keys on one while validating the other is a confused deputy. The
        contract removes the choice instead of documenting a preference.
        """
        state = self.sample_state(session_id="the-real-session")
        with self.assertRaises(ValueError) as caught:
            contract.SessionSaveRequest(
                session=contract.SessionReference(
                    identity=_identity(session_id="a-different-session"),
                    segment_id=state.lineage.segment_id,
                ),
                state=state,
                required_durability=contract.SnapshotDurability.DURABLE,
            )
        self.assertIn("the-real-session", str(caught.exception))
        self.assertIn("a-different-session", str(caught.exception))

    def test_compaction_replacement_is_committed_and_reloadable(self) -> None:
        async def exercise():
            provider = self.make_provider()
            saved = await self.save_sample_state(provider)
            request = contract.CompactionRequest(
                snapshot=saved.snapshot,
                pressure=self.sample_pressure(),
                policy=self.sample_policy(),
            )
            request_before = copy.deepcopy(request)
            assessment = provider.assess_compaction(
                contract.CompactionAssessmentRequest(
                    snapshot=saved.snapshot,
                    pressure=request.pressure,
                    policy=request.policy,
                )
            )
            compacted = await provider.compact(request)
            committed = await provider.save_session(
                self.save_request(
                    compacted.replacement_state,
                    expected_revision=compacted.base_revision,
                )
            )
            loaded = await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id=committed.snapshot.state.lineage.session_id),
                        segment_id=committed.snapshot.state.lineage.segment_id,
                    ),
                    minimum_durability=contract.SnapshotDurability.DURABLE,
                )
            )
            return request, request_before, assessment, compacted, loaded

        request, request_before, assessment, compacted, loaded = asyncio.run(exercise())
        self.assertEqual(request, request_before, "compact() mutated its input graph")
        self.assertTrue(assessment.should_compact)
        self.assertIs(assessment.count_source, contract.TokenCountSource.OBSERVED)
        self.assertEqual(assessment.evaluated_tokens, 120)
        self.assertIs(
            compacted.disposition,
            contract.CompactionDisposition.COMPACTED,
        )
        self.assertLess(compacted.tokens_after, compacted.tokens_before)
        self.assertEqual(
            compacted.replacement_state.lineage.session_id,
            request.snapshot.state.lineage.session_id,
        )
        self.assertEqual(
            compacted.replacement_state.compaction.compaction_count,
            request.snapshot.state.compaction.compaction_count + 1,
        )
        self.assertEqual(
            compacted.replacement_state.compaction.consecutive_failures,
            0,
        )

        replacement_ids = tuple(
            entry.entry_id for entry in compacted.replacement_state.history
        )
        self.assertNotIn("old-user", replacement_ids)
        self.assertIn(compacted.summary_entry_id, replacement_ids)
        self.assertEqual(
            tuple(entry.entry_id for entry in loaded.snapshot.state.history),
            replacement_ids,
            "load_session() did not return the committed compaction artifact",
        )

        call_index = replacement_ids.index("assistant-call")
        result_index = replacement_ids.index("tool-result")
        self.assertEqual(result_index, call_index + 1)
        call_block = compacted.replacement_state.history[call_index].message.content[0]
        result_block = compacted.replacement_state.history[result_index].message.content[0]
        self.assertEqual(call_block.id, result_block.tool_call_id)
        self.assertEqual(replacement_ids[-1], "recent-user")

    def test_profile_and_search_keep_structured_recall(self) -> None:
        async def exercise():
            provider = self.make_provider()
            scope = contract.UserMemoryScope(
                identity=_identity(
                    principal_id="user-1",
                    agent_id="agent-1",
                    session_id="conformance-session",
                )
            )
            profile = await provider.load_user_profile(
                contract.UserProfileRequest(scope=scope)
            )
            search = await provider.search_memory(
                contract.MemorySearchRequest(
                    scope=scope,
                    query="preferred report format",
                    max_results=2,
                )
            )
            return profile, search

        profile, search = asyncio.run(exercise())
        self.assertIsNotNone(profile.profile)
        self.assertTrue(profile.profile.summary)
        self.assertTrue(profile.profile.recent_facts)
        self.assertEqual(tuple(hit.rank for hit in search.hits), (0, 1))
        self.assertTrue(all(hit.content for hit in search.hits))
        self.assertIsNotNone(search.hits[0].score)
        self.assertIsNotNone(search.hits[0].provenance)

    def test_retention_protects_active_and_repairs_lineage(self) -> None:
        async def exercise():
            provider = self.make_provider()
            parent = self.sample_state(
                session_id="lineage-session",
                segment_id="parent",
            )
            child = self.sample_state(
                session_id="lineage-session",
                segment_id="child",
                parent_segment_id="parent",
            )
            active = self.sample_state(
                session_id="active-session",
                segment_id="active",
            )
            await self.save_sample_state(provider, active)
            await self.save_sample_state(provider, parent)
            await self.save_sample_state(provider, child)
            result = await provider.prune_sessions(
                contract.RetentionSweepRequest(
                    policy=contract.SessionRetentionPolicy(
                        older_than_seconds=2,
                    ),
                    active_sessions=(
                        contract.SessionReference(
                        identity=_identity(session_id="active-session"),
                        segment_id="active",
                    ),
                    ),
                    protected_sessions=(),
                    now_ms=5_000,
                )
            )
            parent_load = await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id="lineage-session"),
                        segment_id="parent",
                    ),
                    minimum_durability=contract.SnapshotDurability.DURABLE,
                )
            )
            child_load = await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id="lineage-session"),
                        segment_id="child",
                    ),
                    minimum_durability=contract.SnapshotDurability.DURABLE,
                )
            )
            active_load = await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id="active-session"),
                        segment_id="active",
                    ),
                    minimum_durability=contract.SnapshotDurability.DURABLE,
                )
            )
            return result, parent_load, child_load, active_load

        result, parent_load, child_load, active_load = asyncio.run(exercise())
        self.assertIsNone(parent_load.snapshot)
        self.assertIsNotNone(child_load.snapshot)
        self.assertIsNotNone(active_load.snapshot)
        self.assertEqual(
            child_load.snapshot.state.lineage.parent_segment_id,
            None,
        )
        self.assertEqual(
            tuple(item.lineage.segment_id for item in result.removed),
            ("parent",),
        )
        self.assertEqual(len(result.lineage_repairs), 1)
        self.assertEqual(result.lineage_repairs[0].segment_id, "child")
        self.assertEqual(
            result.lineage_repairs[0].previous_parent_segment_id,
            "parent",
        )


class _CompliantMemoryManagementAdapter:
    """Deterministic in-memory implementation used to prove the fixture."""

    def __init__(self) -> None:
        self._snapshots = {}
        self._revision = 0
        self._clock_ms = 0

    @staticmethod
    def _key(request):
        """Storage key: tenant first, then session and segment.

        The tenant is load-bearing, not decoration. ``session_id`` is minted per tenant, so
        two tenants can and do mint the same one; keying without the tenant lets the second
        writer overwrite the first and lets either read the other's state. This provider
        could not key this way until ``SessionSaveRequest`` carried a session reference —
        before that, the save path had no tenant to key on.
        """
        return (
            request.session.tenant_id,
            request.state.lineage.session_id,
            request.state.lineage.segment_id,
        )

    @staticmethod
    def _is_at_least(actual, required):
        if actual is contract.SnapshotDurability.DURABLE:
            return True
        return required is contract.SnapshotDurability.TRANSIENT

    @staticmethod
    def _is_protected(reference, state):
        if reference.session_id != state.lineage.session_id:
            return False
        return (
            reference.segment_id is None
            or reference.segment_id == state.lineage.segment_id
        )

    async def load_session(self, request):
        candidates = [
            snapshot
            for (tenant_id, session_id, segment_id), snapshot in self._snapshots.items()
            if tenant_id == request.session.tenant_id
            and session_id == request.session.session_id
            and (
                request.session.segment_id is None
                or request.session.segment_id == segment_id
            )
            and self._is_at_least(
                snapshot.durability,
                request.minimum_durability,
            )
        ]
        if not candidates:
            return contract.SessionLoadResult()
        snapshot = max(
            candidates,
            key=lambda item: (
                item.saved_at_ms if item.saved_at_ms is not None else -1,
                item.revision,
            ),
        )
        return contract.SessionLoadResult(snapshot=copy.deepcopy(snapshot))

    async def save_session(self, request):
        key = self._key(request)
        current = self._snapshots.get(key)
        if request.expected_revision is not None and (
            current is None or current.revision != request.expected_revision
        ):
            raise contract.SessionConflictError("snapshot revision changed")

        self._revision += 1
        self._clock_ms += 1_000
        snapshot = contract.SessionSnapshot(
            state=copy.deepcopy(request.state),
            revision=f"revision-{self._revision}",
            durability=request.required_durability,
            saved_at_ms=self._clock_ms,
        )
        self._snapshots[key] = snapshot
        return contract.SessionSaveResult(
            snapshot=copy.deepcopy(snapshot),
            created=current is None,
        )

    def assess_compaction(self, request):
        pressure = request.pressure
        if pressure.observed_input_tokens is not None:
            source = contract.TokenCountSource.OBSERVED
            evaluated = pressure.observed_input_tokens
        else:
            source = contract.TokenCountSource.ESTIMATED
            evaluated = pressure.estimated_input_tokens
        blocked = (
            request.snapshot.state.compaction.consecutive_failures
            >= request.policy.max_consecutive_failures
            and pressure.trigger is not contract.CompactionTrigger.CONTEXT_REJECTION
            and not request.force
        )
        should_compact = (
            not blocked
            and (
                request.force
                or pressure.trigger is contract.CompactionTrigger.CONTEXT_REJECTION
                or evaluated > request.policy.trigger_tokens
            )
        )
        reason = (
            "circuit breaker"
            if blocked
            else "pressure exceeds trigger"
            if should_compact
            else "below trigger"
        )
        return contract.CompactionAssessment(
            snapshot_revision=request.snapshot.revision,
            should_compact=should_compact,
            count_source=source,
            evaluated_tokens=evaluated,
            trigger_tokens=request.policy.trigger_tokens,
            reason=reason,
        )

    async def compact(self, request):
        assessment = self.assess_compaction(
            contract.CompactionAssessmentRequest(
                snapshot=request.snapshot,
                pressure=request.pressure,
                policy=request.policy,
                force=request.force,
            )
        )
        current = request.snapshot.state
        if not assessment.should_compact:
            return contract.CompactionResult(
                base_revision=request.snapshot.revision,
                replacement_state=copy.deepcopy(current),
                disposition=contract.CompactionDisposition.NOT_NEEDED,
                strategy=None,
                tokens_before=assessment.evaluated_tokens,
                tokens_after=assessment.evaluated_tokens,
                reason=assessment.reason,
            )

        summary = contract.HistoryEntry(
            entry_id=f"summary-{current.compaction.compaction_count + 1}",
            message=UserMessage.from_text("Summary of earlier context"),
        )
        preserved = tuple(copy.deepcopy(entry) for entry in current.history[1:])
        replacement = contract.SessionState(
            lineage=copy.deepcopy(current.lineage),
            history=(summary, *preserved),
            continuation=copy.deepcopy(current.continuation),
            compaction=contract.CompactionState(
                last_input_tokens=assessment.evaluated_tokens,
                consecutive_failures=0,
                compaction_count=current.compaction.compaction_count + 1,
            ),
        )
        return contract.CompactionResult(
            base_revision=request.snapshot.revision,
            replacement_state=replacement,
            disposition=contract.CompactionDisposition.COMPACTED,
            strategy="summary",
            tokens_before=assessment.evaluated_tokens,
            tokens_after=request.policy.target_tokens,
            removed_entry_ids=(current.history[0].entry_id,),
            preserved_tail_entry_ids=tuple(entry.entry_id for entry in preserved),
            summary_entry_id=summary.entry_id,
            artifacts=(),
            reason="pressure exceeds trigger",
        )

    async def load_user_profile(self, request):
        return contract.UserProfileResult(
            profile=contract.UserProfile(
                summary=f"Profile for {request.scope.user_id}",
                recent_facts=("Prefers concise reports",),
            ),
            revision="profile-1",
        )

    async def search_memory(self, request):
        return contract.MemorySearchResult(
            hits=(
                contract.MemorySearchHit(
                    content="Prefers PDF reports",
                    rank=0,
                    memory_id="memory-1",
                    score=0.96,
                    category="preference",
                    confidence=0.9,
                    durability="long_term",
                    corpus="user_memory",
                    locator="memory://memory-1",
                    source="profile",
                    provenance="conformance",
                ),
                contract.MemorySearchHit(
                    content="Uses a weekly reporting cadence",
                    rank=1,
                    memory_id="memory-2",
                    score=0.82,
                    category="workflow",
                    confidence=0.8,
                    durability="long_term",
                    corpus="user_memory",
                    locator="memory://memory-2",
                    source="history",
                    provenance="conformance",
                ),
            )
        )

    async def prune_sessions(self, request):
        now_ms = request.now_ms if request.now_ms is not None else self._clock_ms
        cutoff = (
            now_ms - request.policy.older_than_seconds * 1_000
            if request.policy.older_than_seconds is not None
            else None
        )
        protected = (*request.active_sessions, *request.protected_sessions)
        removed = []
        removed_keys = set()
        for key, snapshot in sorted(
            self._snapshots.items(),
            key=lambda item: item[1].saved_at_ms or 0,
        ):
            if any(self._is_protected(ref, snapshot.state) for ref in protected):
                continue
            if cutoff is not None and (snapshot.saved_at_ms or 0) < cutoff:
                removed.append(
                    contract.PrunedSession(
                        lineage=snapshot.state.lineage,
                        causes=(contract.RetentionCause.AGE,),
                    )
                )
                removed_keys.add(key)

        for key in removed_keys:
            del self._snapshots[key]

        repairs = []
        removed_segments = {
            (item.lineage.session_id, item.lineage.segment_id) for item in removed
        }
        for key, snapshot in tuple(self._snapshots.items()):
            lineage = snapshot.state.lineage
            parent_key = (lineage.session_id, lineage.parent_segment_id)
            if lineage.parent_segment_id is None or parent_key not in removed_segments:
                continue
            repairs.append(
                contract.LineageRepair(
                    session_id=lineage.session_id,
                    segment_id=lineage.segment_id,
                    previous_parent_segment_id=lineage.parent_segment_id,
                    new_parent_segment_id=None,
                )
            )
            repaired_lineage = replace(lineage, parent_segment_id=None)
            repaired_state = replace(snapshot.state, lineage=repaired_lineage)
            self._revision += 1
            self._snapshots[key] = replace(
                snapshot,
                state=repaired_state,
                revision=f"revision-{self._revision}",
            )

        return contract.RetentionSweepResult(
            removed=tuple(removed),
            lineage_repairs=tuple(repairs),
        )


class _ProjectionOnlyMemoryAdapter(_CompliantMemoryManagementAdapter):
    """Returns compaction but discards it when the caller commits the update."""

    async def save_session(self, request):
        key = self._key(request)
        current = self._snapshots.get(key)
        if current is not None and request.expected_revision is not None:
            request = replace(request, state=current.state)
        return await super().save_session(request)


class _RetentionBlindMemoryAdapter(_CompliantMemoryManagementAdapter):
    """Applies retention without honoring active or protected references."""

    async def prune_sessions(self, request):
        return await super().prune_sessions(
            replace(
                request,
                active_sessions=(),
                protected_sessions=(),
            )
        )


@unittest.skipUnless(_BINDING_READY, "typed memory-management binding not implemented")
class CompliantMemoryManagementConformance(
    MemoryManagementConformance,
    unittest.TestCase,
):
    """Runs the fixture against the compliant in-memory adapter."""

    def make_provider(self):
        return _CompliantMemoryManagementAdapter()


@unittest.skipUnless(_BINDING_READY, "typed memory-management binding not implemented")
class _TenantBlindMemoryAdapter(_CompliantMemoryManagementAdapter):
    """Keys saved state by session and segment alone, ignoring the tenant.

    Exactly one violation, and it is the one the contract could not express before
    ``SessionSaveRequest`` carried a session reference: the tenant is *available* on the
    request and this provider drops it. That makes it the honest twin for the new
    obligation — it is not broken in any other way, so a suite that rejects it is rejecting
    tenant-blindness specifically and not incidental damage.
    """

    #: One bucket for every tenant. The violation, in one constant.
    _ONE_BUCKET = "tenant-blind"

    @classmethod
    def _key(cls, request):
        return (
            cls._ONE_BUCKET,
            request.state.lineage.session_id,
            request.state.lineage.segment_id,
        )

    async def load_session(self, request):
        # Reads have to match the writes above, or the provider fails every test rather
        # than the one under examination, and the twin would prove nothing.
        return await super().load_session(
            replace(
                request,
                session=contract.SessionReference(
                    identity=replace(
                        request.session.identity, tenant_id=self._ONE_BUCKET
                    ),
                    segment_id=request.session.segment_id,
                ),
            )
        )


class _NonComplianceIsCaught(unittest.TestCase):
    """The fixture rejects request-only compaction that is not reloadable."""

    def test_fixture_rejects_projection_only_compaction(self) -> None:
        class _Check(MemoryManagementConformance, unittest.TestCase):
            def make_provider(self):
                return _ProjectionOnlyMemoryAdapter()

        result = run_conformance_case(_Check)
        failed_test_ids = [test.id() for test, _ in result.failures]
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertTrue(
            any(
                test_id.endswith(
                    "test_compaction_replacement_is_committed_and_reloadable"
                )
                for test_id in failed_test_ids
            )
        )

    def test_fixture_rejects_retention_that_ignores_active_sessions(self) -> None:
        class _Check(MemoryManagementConformance, unittest.TestCase):
            def make_provider(self):
                return _RetentionBlindMemoryAdapter()

        result = run_conformance_case(_Check)
        failed_test_ids = [test.id() for test, _ in result.failures]
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertTrue(
            any(
                test_id.endswith(
                    "test_retention_protects_active_and_repairs_lineage"
                )
                for test_id in failed_test_ids
            )
        )


    def test_fixture_rejects_a_save_that_ignores_the_tenant(self) -> None:
        """The obligation added with ``SessionSaveRequest.session``, observed rejecting.

        Without this, the tenant on the save request is *expressible* and *unenforced* —
        which is the weaker half of the original defect, since every provider would remain
        free to drop it.
        """

        class _Check(MemoryManagementConformance, unittest.TestCase):
            def make_provider(self):
                return _TenantBlindMemoryAdapter()

        result = run_conformance_case(_Check)
        failed_test_ids = [test.id() for test, _ in result.failures]
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1, failed_test_ids)
        self.assertTrue(
            any(
                test_id.endswith("test_a_save_is_scoped_to_the_tenant_that_authored_it")
                for test_id in failed_test_ids
            ),
            failed_test_ids,
        )


if __name__ == "__main__":
    unittest.main()
