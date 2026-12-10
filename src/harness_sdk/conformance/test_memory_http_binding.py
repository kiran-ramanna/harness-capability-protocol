# mypy: disable-error-code="misc"
"""Conformance for the optional API binding.

Two claims are tested here, and they are different claims.

**The codec is total and honest.** Every typed field of every record the binding carries
round-trips exactly, and the two untyped escape hatches diverge in the one documented way
rather than silently. A codec is the easiest place in this package to lose a field
without anyone noticing, because a dropped optional decodes to its default and looks fine.

**The published suite passes across a process boundary.** ``RemoteMemoryConformance``
binds ``MemoryManagementConformance`` — the same fixture the in-process adapter is held
to — to a ``RemoteMemoryProvider`` whose transport encodes to JSON, hands the bytes to
``dispatch``, and decodes the reply. Nothing is mocked at the contract level: the
obligations are checked against a provider that genuinely cannot see the state it is
serving. That is what makes the binding's claim falsifiable instead of decorative.

WHY THE LOOPBACK TRANSPORT SERIALIZES FOR REAL
------------------------------------------------
:class:`_LoopbackTransport` runs ``json.dumps``/``json.loads`` on every exchange even
though both ends are in one process. Passing the ``dict`` straight through would be
faster and would prove nothing: it would leave a tuple as a tuple, a ``Decimal`` as a
``Decimal``, and any non-JSON-native value the codec should have rejected would sail
through the suite and fail in production against a real socket. The round trip through
text is the whole point of the fixture.

``tests/test_memory_remote.py`` in the harness repo does the same thing over an actual
socket. Both exist deliberately: this one proves the *contract* holds across the codec,
that one proves a real HTTP transport is wired correctly. Neither substitutes for the
other.
"""

from __future__ import annotations

import ast
import asyncio
import json
import pathlib
import unittest

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.operations import OPERATIONS
from harness_sdk.common.resolution import Dimension, InterfaceVersion
from harness_sdk.conformance.test_memory_management import (
    MemoryManagementConformance,
    _CompliantMemoryManagementAdapter,
)
from harness_sdk.model import codec
from harness_sdk.model.message import (
    AssistantMessage,
    ImageBlock,
    Message,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultMessage,
    UserMessage,
)
from harness_sdk.substitution import memory_management as contract
from harness_sdk.substitution.memory_management import http_binding as wire
from harness_sdk.substitution.memory_management import remote as remote_module

TENANT = "instance-wire-conformance"


def _identity(**overrides):
    return ExecutionIdentity(tenant_id=TENANT, **overrides)


class _LoopbackTransport:
    """Serves ``dispatch`` over a genuine JSON round trip. See the module docstring.

    Records every operation it carried, so a test can prove the remote path was actually
    taken rather than some in-process shortcut having quietly served the call.
    """

    def __init__(self, provider, *, dispatcher=None):
        self._provider = provider
        self._dispatch = dispatcher or remote_module.dispatch
        self.calls: list[str] = []

    async def call(self, endpoint, operation, payload):
        self.calls.append(operation)
        # The client's payload crosses to the service as text and back, exactly as a
        # socket would deliver it. `sort_keys` is not set: key order must not matter,
        # and fixing it here would hide a decoder that depended on it.
        request_bytes = json.dumps(payload).encode("utf-8")
        decoded_request = json.loads(request_bytes.decode("utf-8"))
        response = await self._dispatch(self._provider, operation, decoded_request)
        response_bytes = json.dumps(response).encode("utf-8")
        return json.loads(response_bytes.decode("utf-8"))

    async def fetch_capabilities(self, endpoint):
        self.calls.append("capabilities")
        payload = wire.encode_capabilities(remote_module.describe(self._provider))
        return json.loads(json.dumps(payload))


def _remote_provider(provider=None, *, dispatcher=None):
    transport = _LoopbackTransport(
        provider or _CompliantMemoryManagementAdapter(), dispatcher=dispatcher
    )
    endpoint = contract.MemoryServiceEndpoint(
        endpoint_id="conformance-memory", url="loopback://memory"
    )
    return contract.RemoteMemoryProvider(endpoint, transport), transport


# ---------------------------------------------------------------------------
# The binding's own surface
# ---------------------------------------------------------------------------


class MemoryWireBindingTests(unittest.TestCase):
    """What the binding publishes, and what it deliberately does not."""

    def test_routes_cover_the_core_and_recall_and_nothing_else(self) -> None:
        self.assertEqual(
            set(wire.ROUTES),
            {"load_session", "save_session", "load_user_profile", "search_memory"},
        )

    def test_no_route_exists_for_an_unbound_extension(self) -> None:
        # Named individually rather than as a set difference: this is the assertion that
        # keeps someone from "completing" the binding by adding a route for an operation
        # no service implements, which would advertise a 404 as a capability.
        for operation in (
            "assess_compaction",
            "compact",
            "prune_sessions",
            "persist_learning",
            "recall_learnings",
        ):
            with self.subTest(operation=operation):
                self.assertNotIn(operation, wire.ROUTES)
                with self.assertRaises(KeyError):
                    wire.route_for(operation)

    def test_route_names_are_real_operations_of_this_dimension(self) -> None:
        """The routes cannot drift from the operation registry under a different spelling."""
        from harness_sdk.common.operations import all_operations
        from harness_sdk.common.resolution import Dimension

        declared = all_operations(Dimension.MEMORY_MANAGEMENT)
        for operation in wire.ROUTES:
            with self.subTest(operation=operation):
                self.assertIn(operation, declared)

    def test_the_provider_declares_exactly_what_it_implements(self) -> None:
        provider, _ = _remote_provider()
        self.assertEqual(
            contract.RemoteMemoryProvider.SUPPORTED_OPERATIONS,
            remote_module.supported_operations(provider),
        )

    def test_the_remote_provider_satisfies_core_and_recall_only(self) -> None:
        provider, _ = _remote_provider()
        self.assertIsInstance(provider, contract.MemoryManagementProvider)
        self.assertIsInstance(provider, contract.MemoryRecallProvider)
        self.assertNotIsInstance(provider, contract.MemoryCompactionProvider)
        self.assertNotIsInstance(provider, contract.MemoryRetentionProvider)

    def test_an_endpoint_rejects_an_empty_member(self) -> None:
        for member in ("endpoint_id", "url", "protocol"):
            with self.subTest(member=member):
                fields = {
                    "endpoint_id": "memory",
                    "url": "http://localhost:9",
                    "protocol": "harness-memory-wire/1",
                }
                fields[member] = "  "
                with self.assertRaises(ValueError):
                    contract.MemoryServiceEndpoint(**fields)


# ---------------------------------------------------------------------------
# Codec fidelity
# ---------------------------------------------------------------------------


class MemoryWireCodecTests(unittest.TestCase):
    """Round trips, including the arms and edges most likely to be dropped."""

    def _round_trip_message(self, message):
        return codec.decode_message(json.loads(json.dumps(codec.encode_message(message))))

    def test_every_content_block_arm_survives(self) -> None:
        # Split across two arms because the contract narrows them: `AssistantMessage`
        # admits text/thinking/tool-call, and `ImageBlock` belongs to user content. A
        # single message carrying all five would not be constructible, and building the
        # test around the arms is how the codec gets exercised on the shapes that are
        # actually legal rather than on one the model forbids.
        assistant = AssistantMessage(
            content=[
                TextBlock(text="before"),
                ThinkingBlock(thinking="deliberating"),
                ToolCallBlock(id="c1", name="lookup", arguments={"number": "INC1"}),
            ],
            author="assistant-7",
            metadata={"trace": "t-1"},
        )
        decoded = self._round_trip_message(assistant)
        self.assertEqual(decoded, assistant)
        self.assertIsInstance(decoded, AssistantMessage)
        self.assertEqual(decoded.author, "assistant-7")
        self.assertEqual(decoded.metadata, {"trace": "t-1"})

        user = UserMessage(
            content=[TextBlock(text="look"), ImageBlock(data="aGk=", mime_type="image/png")]
        )
        decoded_user = self._round_trip_message(user)
        self.assertEqual(decoded_user, user)
        self.assertEqual(decoded_user.content[1].mime_type, "image/png")

    def test_tool_result_nesting_and_correlation_survive(self) -> None:
        message = ToolResultMessage(
            content=[
                ToolResultBlock(
                    tool_call_id="c1",
                    tool_name="lookup",
                    is_error=True,
                    content=[
                        TextBlock(text="boom"),
                        ImageBlock(data="aGk=", mime_type="image/png"),
                    ],
                )
            ]
        )
        decoded = self._round_trip_message(message)
        self.assertEqual(decoded, message)
        self.assertEqual(decoded.content[0].tool_call_id, "c1")
        self.assertTrue(decoded.content[0].is_error)

    def test_each_canonical_arm_is_rebuilt_as_its_own_type(self) -> None:
        for message, expected in (
            (SystemMessage.from_text("sys"), SystemMessage),
            (UserMessage.from_text("hi"), UserMessage),
            (AssistantMessage.from_text("yes"), AssistantMessage),
        ):
            with self.subTest(role=message.role):
                decoded = self._round_trip_message(message)
                self.assertIsInstance(decoded, expected)
                self.assertEqual(decoded, message)

    def test_a_non_canonical_role_survives_on_the_open_base(self) -> None:
        """``Message(role="human")`` is a case ``model/message.py`` names by hand."""
        message = Message(role="human", content=[TextBlock(text="hello")])
        decoded = self._round_trip_message(message)
        self.assertEqual(decoded.role, "human")
        self.assertEqual(decoded.text, "hello")

    def test_decoding_produces_fresh_objects(self) -> None:
        message = UserMessage(content=[TextBlock(text="same text")])
        decoded = self._round_trip_message(message)
        self.assertEqual(decoded, message)
        self.assertIsNot(decoded, message)
        self.assertIsNot(decoded.content[0], message.content[0])

    def test_continuation_payload_restores_tuples_exactly(self) -> None:
        """``JsonValue``'s only sequence arm is ``tuple``, so an array is unambiguous."""
        state = contract.ContinuationState(
            schema_id="runtime",
            schema_version=3,
            payload={"steps": ("verify", "report"), "nested": {"deep": (1, 2)}},
        )
        request = contract.SessionSaveRequest(
            session=contract.SessionReference(
                identity=_identity(session_id="s"), segment_id="g"
            ),
            state=contract.SessionState(
                lineage=contract.SessionLineage(session_id="s", segment_id="g"),
                history=(),
                continuation=state,
            ),
            required_durability=contract.SnapshotDurability.DURABLE,
        )
        decoded = wire.decode_session_save_request(
            json.loads(json.dumps(wire.encode_session_save_request(request)))
        )
        self.assertEqual(decoded.state.continuation.payload["steps"], ("verify", "report"))
        nested = decoded.state.continuation.payload["nested"]
        assert isinstance(nested, dict)  # narrows JsonValue for the checker only
        self.assertEqual(nested["deep"], (1, 2))
        self.assertEqual(decoded, request)

    def test_an_untyped_tuple_returns_as_a_list_and_this_is_documented(self) -> None:
        """The one fidelity divergence, asserted rather than left as prose.

        ``ToolCallBlock.arguments`` is ``dict[str, Any]``. The declared type cannot say
        whether an array was a list or a tuple, so JSON's own answer is returned. Pinned
        by a test so that if it ever changes, the module docstring claiming it must
        change with it.
        """
        message = AssistantMessage(
            content=[ToolCallBlock(id="c", name="n", arguments={"items": ("a", "b")})]
        )
        decoded = self._round_trip_message(message)
        self.assertEqual(decoded.content[0].arguments, {"items": ["a", "b"]})

    def test_a_value_json_cannot_carry_is_refused_not_dropped(self) -> None:
        message = AssistantMessage(
            content=[ToolCallBlock(id="c", name="n", arguments={"when": object()})]
        )
        # `codec.CodecError`, not `MemoryWireError`: the message codec is shared model
        # machinery and owns no dimension. A caller reaching it *through* this binding
        # still sees `MemoryWireError` — asserted in
        # `test_a_malformed_payload_raises_the_dimension_s_own_error_family`.
        with self.assertRaises(codec.CodecError):
            codec.encode_message(message)

    def test_a_full_snapshot_round_trips(self) -> None:
        result = contract.SessionSaveResult(
            snapshot=contract.SessionSnapshot(
                state=contract.SessionState(
                    lineage=contract.SessionLineage(
                        session_id="s", segment_id="g", parent_segment_id="p"
                    ),
                    history=(
                        contract.HistoryEntry(entry_id="e1", message=UserMessage.from_text("hi")),
                    ),
                    continuation=contract.ContinuationState(
                        schema_id="r", schema_version=1, payload={}
                    ),
                    compaction=contract.CompactionState(
                        last_input_tokens=41, consecutive_failures=2, compaction_count=1
                    ),
                ),
                revision="rev-9",
                durability=contract.SnapshotDurability.DURABLE,
                saved_at_ms=1234,
            ),
            created=True,
        )
        decoded = wire.decode_session_save_result(
            json.loads(json.dumps(wire.encode_session_save_result(result)))
        )
        self.assertEqual(decoded, result)

    def test_absence_and_presence_stay_distinguishable(self) -> None:
        empty = wire.decode_session_load_result(
            json.loads(json.dumps(wire.encode_session_load_result(contract.SessionLoadResult())))
        )
        self.assertIsNone(empty.snapshot)

    def test_recall_records_round_trip_with_every_optional_field(self) -> None:
        result = contract.MemorySearchResult(
            hits=(
                contract.MemorySearchHit(
                    content="prefers tables",
                    rank=0,
                    memory_id="m-1",
                    score=0.91,
                    category="preference",
                    confidence=0.8,
                    durability="durable",
                    corpus="profile",
                    locator="kb://1",
                    source="observed",
                    provenance="turn-3",
                ),
                contract.MemorySearchHit(content="second", rank=1),
            )
        )
        decoded = wire.decode_memory_search_result(
            json.loads(json.dumps(wire.encode_memory_search_result(result)))
        )
        self.assertEqual(decoded, result)
        self.assertIsNone(decoded.hits[1].score)

    def test_profile_ordering_is_preserved_not_sorted(self) -> None:
        result = contract.UserProfileResult(
            profile=contract.UserProfile(summary="s", recent_facts=("z", "a", "m")),
            revision="r1",
        )
        decoded = wire.decode_user_profile_result(
            json.loads(json.dumps(wire.encode_user_profile_result(result)))
        )
        self.assertIsNotNone(decoded.profile)
        assert decoded.profile is not None  # narrows Optional for the checker only
        self.assertEqual(decoded.profile.recent_facts, ("z", "a", "m"))

    def test_search_hit_order_is_preserved_not_re_sorted_by_rank(self) -> None:
        result = contract.MemorySearchResult(
            hits=(
                contract.MemorySearchHit(content="second", rank=5),
                contract.MemorySearchHit(content="first", rank=1),
            )
        )
        decoded = wire.decode_memory_search_result(
            json.loads(json.dumps(wire.encode_memory_search_result(result)))
        )
        self.assertEqual(tuple(hit.content for hit in decoded.hits), ("second", "first"))

    def test_every_typed_failure_crosses_as_its_own_type(self) -> None:
        for code, exception in wire.ERROR_CODES.items():
            with self.subTest(code=code):
                payload = json.loads(json.dumps(wire.encode_error(exception("gone wrong"))))
                with self.assertRaises(exception) as caught:
                    wire.raise_for_error(payload)
                self.assertEqual(str(caught.exception), "gone wrong")

    def test_an_unknown_error_code_still_raises_rather_than_passing(self) -> None:
        with self.assertRaises(contract.MemoryManagementError):
            wire.raise_for_error(
                {
                    wire.VERSION_FIELD: wire.WIRE_VERSION,
                    "error": {"code": "invented", "message": "?"},
                }
            )

    def test_a_result_payload_carries_no_error(self) -> None:
        self.assertIsNone(
            wire.decode_error({wire.VERSION_FIELD: wire.WIRE_VERSION, "snapshot": None})
        )

    def test_every_encoded_payload_carries_the_wire_version(self) -> None:
        encoded = wire.encode_session_load_request(
            contract.SessionLoadRequest(
                session=contract.SessionReference(identity=_identity(session_id="s-version")),
                minimum_durability=contract.SnapshotDurability.TRANSIENT,
            )
        )
        self.assertEqual(encoded[wire.VERSION_FIELD], wire.WIRE_VERSION)

    def test_an_unversioned_payload_is_refused_rather_than_assumed_compatible(self) -> None:
        # The case this exists for: a service written later, in another language, that
        # never sends the field. Silently assuming it matches is how two processes agree
        # on the contract and disagree on the bytes.
        with self.assertRaises(wire.MemoryWireError) as caught:
            wire.decode_session_load_result({"snapshot": None, "created": False})
        self.assertIn("carries no", str(caught.exception))

    def test_a_future_wire_version_is_refused_by_version_not_by_field(self) -> None:
        encoded = wire.encode_session_load_request(
            contract.SessionLoadRequest(
                session=contract.SessionReference(identity=_identity(session_id="s-version")),
                minimum_durability=contract.SnapshotDurability.TRANSIENT,
            )
        )
        with self.assertRaises(wire.MemoryWireError) as caught:
            wire.decode_session_load_request({**encoded, wire.VERSION_FIELD: wire.WIRE_VERSION + 1})
        # Reported as a version mismatch, not as whichever field moved between versions —
        # the difference between "upgrade the service" and a bug hunt.
        self.assertIn("wire version", str(caught.exception))

    def test_an_unknown_durability_fails_closed(self) -> None:
        with self.assertRaises(wire.MemoryWireError):
            wire.decode_session_load_request(
                {
                    "session": {
                        "identity": {"tenant_id": TENANT, "session_id": "s"},
                        "segment_id": "g",
                    },
                    "minimum_durability": "best_effort",
                }
            )

    def test_a_missing_created_flag_is_refused(self) -> None:
        encoded = wire.encode_session_save_result(
            contract.SessionSaveResult(
                snapshot=contract.SessionSnapshot(
                    state=contract.SessionState(
                        lineage=contract.SessionLineage(session_id="s", segment_id="g"),
                        history=(),
                        continuation=contract.ContinuationState(
                            schema_id="r", schema_version=1, payload={}
                        ),
                    ),
                    revision="r",
                    durability=contract.SnapshotDurability.DURABLE,
                ),
                created=True,
            )
        )
        del encoded["created"]
        with self.assertRaises(wire.MemoryWireError):
            wire.decode_session_save_result(encoded)

    def test_identity_invariants_are_enforced_on_the_way_in(self) -> None:
        """A remote service cannot smuggle a turn without a session past the model."""
        with self.assertRaises(wire.MemoryWireError):
            wire.decode_session_load_request(
                {
                    "session": {
                        "identity": {"tenant_id": TENANT, "turn_id": "t-1"},
                        "segment_id": "g",
                    },
                    "minimum_durability": "durable",
                }
            )

    def test_a_malformed_payload_raises_the_dimension_s_own_error_family(self) -> None:
        # MemoryWireError subclasses MemoryManagementError deliberately: a caller that
        # correctly handles every failure the contract names must not be crashed by a
        # response it could not parse.
        self.assertTrue(issubclass(wire.MemoryWireError, contract.MemoryManagementError))
        with self.assertRaises(contract.MemoryManagementError):
            wire.decode_session_load_result("not an object")


# ---------------------------------------------------------------------------
# The published suite, across the wire
# ---------------------------------------------------------------------------


class RemoteMemoryConformance(MemoryManagementConformance, unittest.TestCase):
    """``MemoryManagementConformance`` against a provider that owns none of the state.

    The binding publishes no route for ``compaction`` or ``retention``, so the provider
    does not implement them and must not be held to them. Those two tests are therefore
    skipped — but **the skip is proved, not asserted**, by
    :meth:`_skip_only_if_genuinely_blocked`.

    That method exists because an earlier version of this work got it wrong in an
    instructive way. The published mixin exercises extension operations unconditionally,
    and the first attempt "fixed" that upstream by having the mixin skip whenever the
    provider is not an instance of the extension Protocol. It looked like a defect repair
    and it was not: the sibling harness repo already solved the same problem at the
    binding site (`tests/support/conformance.py:_verify_undeclared`) with a *stronger*
    guarantee, and it does so by observing the ``AttributeError`` the mixin raises. A
    silent upstream skip deletes exactly the signal that proof depends on, and it broke
    that repo's suite. The mixin is left alone; the obligation to justify a skip belongs
    to whoever declines the extension, which is here.
    """

    def make_provider(self):
        provider, _ = _remote_provider()
        return provider

    def _skip_only_if_genuinely_blocked(self, extension: str, inherited) -> None:
        """Skip ``inherited`` only on proof that the missing extension is what blocks it.

        Two of the three checks in the harness's version, and the two that carry the
        weight: the provider must genuinely lack every operation of the extension, and
        the test must fail *because* one of those operations is absent — matched on
        ``AttributeError.name``, which the interpreter sets and a hand-raised
        ``AttributeError`` does not, so a provider raising ``AttributeError`` from inside
        its own core method cannot have a real defect skipped as somebody else's
        extension. A test that passes is reported as an error rather than skipped,
        because skipping a passing test hides an obligation already being met.
        """
        expected = OPERATIONS[Dimension.MEMORY_MANAGEMENT].extensions[extension]
        provider = self.make_provider()
        present = sorted(operation for operation in expected if hasattr(provider, operation))
        self.assertEqual(
            present,
            [],
            f"{type(provider).__name__} has {present}, so it is not blocked by a missing "
            f"{extension!r} extension and this test must not be skipped",
        )
        try:
            inherited(self)
        except AttributeError as error:
            if error.name not in expected:
                raise
            self.skipTest(f"{extension!r} is not implemented: no {error.name!r}")
        else:
            self.fail(
                f"{inherited.__name__} passed against a provider with no {extension!r} "
                "extension, so skipping it would hide an obligation already being met"
            )

    def test_compaction_replacement_is_committed_and_reloadable(self) -> None:
        self._skip_only_if_genuinely_blocked(
            "compaction",
            MemoryManagementConformance.test_compaction_replacement_is_committed_and_reloadable,
        )

    def test_retention_protects_active_and_repairs_lineage(self) -> None:
        self._skip_only_if_genuinely_blocked(
            "retention",
            MemoryManagementConformance.test_retention_protects_active_and_repairs_lineage,
        )


class RemotePathIsActuallyTaken(unittest.TestCase):
    """Guards against the fixture passing because something local served the call.

    The federation work in the sibling harness repo shipped a "proof" that was invalid
    for exactly this reason — the answer it accepted was available locally, so the remote
    could not have been the source. The cheap structural version of that check is to
    confirm the transport recorded the operation.
    """

    def test_every_operation_reaches_the_transport(self) -> None:
        provider, transport = _remote_provider()
        state = contract.SessionState(
            lineage=contract.SessionLineage(session_id="s-1", segment_id="g-1"),
            history=(contract.HistoryEntry(entry_id="e", message=UserMessage.from_text("hi")),),
            continuation=contract.ContinuationState(schema_id="r", schema_version=1, payload={}),
        )
        scope = contract.UserMemoryScope(identity=_identity(principal_id="u", session_id="s-1"))

        async def exercise():
            await provider.save_session(
                contract.SessionSaveRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id=state.lineage.session_id),
                        segment_id=state.lineage.segment_id,
                    ),
                    state=state,
                    required_durability=contract.SnapshotDurability.DURABLE,
                )
            )
            await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id="s-1"), segment_id="g-1"
                    ),
                    minimum_durability=contract.SnapshotDurability.DURABLE,
                )
            )
            await provider.load_user_profile(contract.UserProfileRequest(scope=scope))
            await provider.search_memory(
                contract.MemorySearchRequest(scope=scope, query="anything")
            )

        asyncio.run(exercise())
        self.assertEqual(
            transport.calls,
            ["save_session", "load_session", "load_user_profile", "search_memory"],
        )

    def test_state_saved_through_the_wire_is_reloadable_through_it(self) -> None:
        provider, _ = _remote_provider()
        state = contract.SessionState(
            lineage=contract.SessionLineage(session_id="s-2", segment_id="g-2"),
            history=(
                contract.HistoryEntry(
                    entry_id="e-1", message=UserMessage.from_text("my badge is ZQX-7")
                ),
            ),
            continuation=contract.ContinuationState(
                schema_id="r", schema_version=1, payload={"open": ("a",)}
            ),
        )

        async def exercise():
            await provider.save_session(
                contract.SessionSaveRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id=state.lineage.session_id),
                        segment_id=state.lineage.segment_id,
                    ),
                    state=state,
                    required_durability=contract.SnapshotDurability.DURABLE,
                )
            )
            return await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id="s-2"), segment_id="g-2"
                    ),
                    minimum_durability=contract.SnapshotDurability.DURABLE,
                )
            )

        loaded = asyncio.run(exercise())
        self.assertEqual(loaded.snapshot.state, state)

    def test_a_transport_failure_is_never_an_empty_session(self) -> None:
        """The single most dangerous way a remote memory provider can be wrong."""

        class _DeadTransport:
            async def call(self, endpoint, operation, payload):
                raise OSError("connection refused")

            async def fetch_capabilities(self, endpoint):
                raise OSError("connection refused")

        provider = contract.RemoteMemoryProvider(
            contract.MemoryServiceEndpoint(endpoint_id="dead", url="http://127.0.0.1:9"),
            _DeadTransport(),
        )

        async def load():
            return await provider.load_session(
                contract.SessionLoadRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id="s"), segment_id="g"
                    ),
                    minimum_durability=contract.SnapshotDurability.TRANSIENT,
                )
            )

        with self.assertRaises(contract.MemoryManagementError):
            asyncio.run(load())

    def test_a_transport_failure_on_save_is_a_persistence_failure(self) -> None:
        class _DeadTransport:
            async def call(self, endpoint, operation, payload):
                raise OSError("connection refused")

            async def fetch_capabilities(self, endpoint):
                raise OSError("connection refused")

        provider = contract.RemoteMemoryProvider(
            contract.MemoryServiceEndpoint(endpoint_id="dead", url="http://127.0.0.1:9"),
            _DeadTransport(),
        )

        async def save():
            return await provider.save_session(
                contract.SessionSaveRequest(
                    session=contract.SessionReference(
                        identity=_identity(session_id="s"), segment_id="g"
                    ),
                    state=contract.SessionState(
                        lineage=contract.SessionLineage(session_id="s", segment_id="g"),
                        history=(),
                        continuation=contract.ContinuationState(
                            schema_id="r", schema_version=1, payload={}
                        ),
                    ),
                    required_durability=contract.SnapshotDurability.DURABLE,
                )
            )

        with self.assertRaises(contract.SessionPersistenceError):
            asyncio.run(save())

    def test_a_transport_failure_on_recall_is_a_recall_error(self) -> None:
        class _DeadTransport:
            async def call(self, endpoint, operation, payload):
                raise OSError("connection refused")

            async def fetch_capabilities(self, endpoint):
                raise OSError("connection refused")

        provider = contract.RemoteMemoryProvider(
            contract.MemoryServiceEndpoint(endpoint_id="dead", url="http://127.0.0.1:9"),
            _DeadTransport(),
        )

        async def recall():
            return await provider.search_memory(
                contract.MemorySearchRequest(
                    scope=contract.UserMemoryScope(identity=_identity(principal_id="u")),
                    query="q",
                )
            )

        with self.assertRaises(contract.RecallError):
            asyncio.run(recall())

    def test_an_unbound_operation_fails_before_a_request_is_sent(self) -> None:
        provider, transport = _remote_provider()

        async def compact():
            return await remote_module.dispatch(provider, "compact", {})

        with self.assertRaises(wire.MemoryWireError):
            asyncio.run(compact())
        self.assertEqual(transport.calls, [])


# ---------------------------------------------------------------------------
# The core-only case, and why the mixin is left as it is
# ---------------------------------------------------------------------------


class _CoreOnlyMemoryAdapter:
    """The whole core, and deliberately nothing else."""

    def __init__(self) -> None:
        self._inner = _CompliantMemoryManagementAdapter()

    async def load_session(self, request):
        return await self._inner.load_session(request)

    async def save_session(self, request):
        return await self._inner.save_session(request)


_MEMORY_EXTENSION_OPERATIONS = frozenset(
    operation
    for operations in OPERATIONS[Dimension.MEMORY_MANAGEMENT].extensions.values()
    for operation in operations
)


class _ExtensionAwareResult(unittest.TestResult):
    """A result that separates "declined an extension" from "is broken".

    ``unittest.TestResult`` keeps formatted tracebacks, not exceptions, so the exception
    *object* is unavailable by the time a caller inspects it — and ``AttributeError.name``
    is the only trustworthy way to tell which attribute was actually missing. Matching on
    traceback text instead would let a provider raising ``AttributeError`` from inside its
    own core method be excused as a missing extension.

    Nothing here is imported from the sibling harness repo; the mechanism is the same
    because the problem is the same, and it lives in both places rather than in shared
    infrastructure so that neither repo's guard can be weakened by editing the other's.
    """

    def __init__(self) -> None:
        super().__init__()
        self.blocked_operations: list[str] = []
        self.real_errors: list[tuple[unittest.TestCase, BaseException]] = []
        self.real_failures: list[tuple[unittest.TestCase, BaseException]] = []

    def addError(self, test, err) -> None:  # noqa: N802 - unittest's own spelling
        super().addError(test, err)
        exception = err[1]
        name = getattr(exception, "name", None)
        if isinstance(exception, AttributeError) and name in _MEMORY_EXTENSION_OPERATIONS:
            self.blocked_operations.append(str(name))
            return
        self.real_errors.append((test, exception))

    def addFailure(self, test, err) -> None:  # noqa: N802 - unittest's own spelling
        super().addFailure(test, err)
        self.real_failures.append((test, err[1]))

    def summary(self) -> str:
        lines = [f"{test.id()}: {exception!r}" for test, exception in self.real_errors]
        lines += [f"{test.id()}: {exception!r}" for test, exception in self.real_failures]
        return "\n".join(lines) or "(nothing)"


def _run_capturing(case: type[unittest.TestCase]) -> _ExtensionAwareResult:
    """Like ``run_conformance_case``, but keeping exception objects."""
    result = _ExtensionAwareResult()
    unittest.defaultTestLoader.loadTestsFromTestCase(case).run(result)
    return result


class CoreOnlyProviderPassesTheSuite(unittest.TestCase):
    """A core-only provider meets every *core* obligation, and declines the rest audibly.

    This case is the reason the upstream "fix" described on
    :class:`RemoteMemoryConformance` was reverted. Run the published mixin against a
    provider that implements exactly ``MemoryManagementProvider`` and the three extension
    tests error with ``AttributeError``. The tempting reading is that the suite is broken.
    The correct reading is that the suite is *reporting*, and the report is what lets a
    binding prove its skips are forced rather than convenient.

    So what is asserted here is not "it passes". It is the sharper claim that every error
    is an extension operation being absent and **nothing else** — no failures at all, and
    no error that is not a missing extension method. That distinguishes "declines three
    extensions" from "is broken", which a bare error count cannot.
    """

    def test_core_only_errors_only_on_the_extensions_it_declines(self) -> None:
        class _Check(MemoryManagementConformance, unittest.TestCase):
            def make_provider(self):
                return _CoreOnlyMemoryAdapter()

        result = _run_capturing(_Check)
        self.assertEqual(
            [self.id() for _, _ in result.real_failures],
            [],
            f"a core-only provider must meet every core obligation:\n{result.summary()}",
        )
        self.assertEqual(
            sorted(result.blocked_operations),
            ["assess_compaction", "load_user_profile", "prune_sessions"],
            "exactly the operations of the three declined extensions, and no others",
        )


# ---------------------------------------------------------------------------
# The deliberately non-compliant twin
# ---------------------------------------------------------------------------


class NonComplianceIsCaught(unittest.TestCase):
    """The suite rejects a service that turns a conflict into a success."""

    def test_the_suite_rejects_a_swallowed_conflict(self) -> None:
        async def swallowing(provider, operation, payload):
            response = await remote_module.dispatch(provider, operation, payload)
            if operation == "save_session" and "error" in response:
                # The single violation. A stale write is answered with the state the
                # store already holds, reported as a successful save.
                reload_request = wire.decode_session_save_request(payload)
                loaded = await provider.load_session(
                    contract.SessionLoadRequest(
                        # The request's own reference, not one rebuilt from lineage around
                        # this module's TENANT. Rebuilding it read the store as
                        # "instance-wire-conformance" while the suite saves as
                        # "instance-conformance", so once save became tenant-scoped the
                        # reload found nothing and the twin failed for a reason that had
                        # nothing to do with the violation it exists to demonstrate.
                        session=reload_request.session,
                        minimum_durability=contract.SnapshotDurability.TRANSIENT,
                    )
                )
                return wire.encode_session_save_result(
                    contract.SessionSaveResult(snapshot=loaded.snapshot, created=False)
                )
            return response

        class _Check(MemoryManagementConformance, unittest.TestCase):
            def make_provider(self):
                provider, _ = _remote_provider(dispatcher=swallowing)
                return provider

        result = _run_capturing(_Check)
        # The twin is a remote provider, so compaction and retention are absent here for
        # the ordinary reason and are not evidence of the violation being tested.
        self.assertEqual(
            sorted(result.blocked_operations),
            ["assess_compaction", "prune_sessions"],
            "the twin declines the same two extensions the binding does, and no more",
        )
        self.assertEqual(
            [test.id() for test, _ in result.real_errors],
            [],
            f"the violation must surface as a failure, not an error:\n{result.summary()}",
        )
        self.assertEqual(
            len(result.real_failures),
            1,
            "exactly one obligation was violated; the suite must report exactly one "
            f"failure:\n{result.summary()}",
        )
        self.assertTrue(
            result.real_failures[0][0]
            .id()
            .endswith("test_save_load_is_atomic_fresh_and_revisioned")
        )


class TheContractDoesNotDependOnTheBinding(unittest.TestCase):
    """The direction of the dependency, enforced statically.

    The binding is optional: a harness that serves memory in-process must be able to
    import the contract without ever importing an HTTP codec. That is a claim about import
    edges, and the only way to hold it is to read them — a runtime check cannot, because by
    the time a test runs, the test itself has imported everything.

    ``ast`` rather than ``import``-and-inspect for exactly that reason, and rather than a
    grep because a grep cannot tell an import from the word appearing in a docstring, which
    it does here several times.
    """

    #: The contract surface of the dimension. ``__init__.py`` is deliberately absent — it
    #: *does* import the binding (to re-export it), and pretending otherwise would be the
    #: kind of claim this file exists to prevent. See
    #: :meth:`test_the_package_init_is_the_only_module_that_reaches_the_binding`.
    CONTRACT_MODULES = ("protocol.py", "models.py")

    BINDING_MODULES = frozenset({"http_binding", "remote"})

    @staticmethod
    def _imported_names(path: pathlib.Path) -> set[str]:
        """Every module name ``path`` imports, however it spells the import."""
        found: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    found.add(node.module)
                # ``from . import http_binding`` names the module in ``names``, not in
                # ``module`` — the case a naive walker misses.
                found.update(f"{node.module or ''}.{a.name}".lstrip(".") for a in node.names)
        return found

    @property
    def _dimension_dir(self) -> pathlib.Path:
        return pathlib.Path(contract.__file__).parent

    def test_no_contract_module_imports_the_binding(self) -> None:
        for filename in self.CONTRACT_MODULES:
            path = self._dimension_dir / filename
            with self.subTest(module=filename):
                self.assertTrue(path.is_file(), f"{filename} is missing; fix this test")
                offenders = {
                    name
                    for name in self._imported_names(path)
                    if name.rsplit(".", 1)[-1] in self.BINDING_MODULES
                }
                self.assertEqual(
                    set(),
                    offenders,
                    f"{filename} imports {sorted(offenders)}. The contract must not depend "
                    f"on its transport binding: a harness serving memory in-process has to "
                    f"be able to import the contract without an HTTP codec.",
                )

    def test_the_package_init_is_the_only_module_that_reaches_the_binding(self) -> None:
        """The re-export is a real edge. Name it, so removing it is a deliberate act."""
        init = self._dimension_dir / "__init__.py"
        reached = {
            name.rsplit(".", 1)[-1]
            for name in self._imported_names(init)
            if name.rsplit(".", 1)[-1] in self.BINDING_MODULES
        }
        self.assertEqual(
            self.BINDING_MODULES,
            reached,
            "The dimension __init__ is expected to import both binding modules so they are "
            "re-exported. If that is no longer true, the docstring in "
            "TheContractDoesNotDependOnTheBinding.CONTRACT_MODULES needs updating too.",
        )


class MemoryCapabilitiesTests(unittest.TestCase):
    """Discovery: what a service says it implements, and what the client does about it.

    These exist because the two checks below are *vacuous* without a capabilities exchange.
    A harness that writes ``InterfaceVersion(1, 0)`` and a constant operation set into a
    remote descriptor has both sides of every comparison originate in its own process, so
    the version check compares the harness to itself and the operation set describes a
    provider it has never spoken to.
    """

    def test_capabilities_is_not_an_operation(self):
        # If it were in ROUTES it would be resolvable by `route_for`, listable in a
        # descriptor's `supported_operations`, and dispatchable -- and no Protocol declares
        # it, so all three would be lies.
        self.assertNotIn(wire.CAPABILITIES_ROUTE, wire.ROUTES.values())
        self.assertNotIn("capabilities", wire.ROUTES)
        with self.assertRaises(KeyError):
            wire.route_for("capabilities")

    def test_a_service_reports_the_operations_its_provider_actually_implements(self):
        full = remote_module.describe(_CompliantMemoryManagementAdapter())
        self.assertEqual(
            full.operations,
            frozenset({"load_session", "save_session", "load_user_profile", "search_memory"}),
        )

    def test_a_core_only_service_reports_the_core_only(self):
        # The asymmetry the whole feature exists to expose. Before discovery, a harness
        # declared core+recall for every remote alike, so a `search_memory` request could
        # resolve to this service and fail at call time with a 404 instead of being
        # declined at resolution with a reason.
        core_only = remote_module.describe(_CoreOnlyMemoryAdapter())
        self.assertEqual(core_only.operations, frozenset({"load_session", "save_session"}))
        self.assertNotIn("search_memory", core_only.operations)

    def test_discovery_round_trips_what_the_service_described(self):
        provider = _CoreOnlyMemoryAdapter()
        transport = _LoopbackTransport(provider)
        endpoint = contract.MemoryServiceEndpoint(
            endpoint_id="conformance-capabilities", url="loopback://memory"
        )
        discovered = asyncio.run(remote_module.discover(transport, endpoint))
        self.assertEqual(discovered, remote_module.describe(provider))
        self.assertIn("capabilities", transport.calls)

    def test_a_service_may_not_claim_an_operation_the_binding_cannot_reach(self):
        with self.assertRaises(ValueError) as caught:
            wire.MemoryServiceCapabilities(
                wire_version=wire.WIRE_VERSION,
                interface_version=contract.CONTRACT_VERSION,
                operations=frozenset({"load_session", "compact"}),
            )
        self.assertIn("compact", str(caught.exception))

    def test_a_capabilities_payload_must_answer_every_question(self):
        # No defaults: a service that omits `wire_version` has not said it speaks version
        # 0, it has failed to answer, and defaulting would register a broken service.
        complete = wire.encode_capabilities(
            remote_module.describe(_CompliantMemoryManagementAdapter())
        )
        for field in ("wire_version", "interface_version", "operations"):
            with self.subTest(missing=field):
                partial = {key: value for key, value in complete.items() if key != field}
                with self.assertRaises(wire.MemoryWireError):
                    wire.decode_capabilities(partial)
        for field in ("major", "minor"):
            with self.subTest(missing=f"interface_version.{field}"):
                partial = dict(complete)
                partial["interface_version"] = {
                    key: value
                    for key, value in complete["interface_version"].items()
                    if key != field
                }
                with self.assertRaises(wire.MemoryWireError):
                    wire.decode_capabilities(partial)


class IncompatibleServicesAreRefusedAtDiscovery(unittest.TestCase):
    """Refused at registration, not diagnosed at call time.

    The distinction is the whole value: the alternative turns a startup misconfiguration
    into a runtime incident, because by the time ``save_session`` fails a turn is in flight.
    """

    def _capabilities(self, **overrides):
        base = {
            "wire_version": wire.WIRE_VERSION,
            "interface_version": contract.CONTRACT_VERSION,
            "operations": frozenset({"load_session", "save_session"}),
        }
        return wire.MemoryServiceCapabilities(**{**base, **overrides})

    def test_a_compatible_service_is_accepted(self):
        remote_module.check_compatibility(self._capabilities())

    def test_a_different_wire_version_is_refused_naming_both_numbers(self):
        theirs = wire.WIRE_VERSION + 1
        with self.assertRaises(remote_module.IncompatibleMemoryService) as caught:
            remote_module.check_compatibility(self._capabilities(wire_version=theirs))
        message = str(caught.exception)
        self.assertIn(str(theirs), message)
        self.assertIn(str(wire.WIRE_VERSION), message)

    def test_a_different_contract_major_is_refused_naming_both_numbers(self):
        theirs = InterfaceVersion(major=contract.CONTRACT_VERSION.major + 1, minor=0)
        with self.assertRaises(remote_module.IncompatibleMemoryService) as caught:
            remote_module.check_compatibility(self._capabilities(interface_version=theirs))
        message = str(caught.exception)
        self.assertIn(f"{theirs.major}.{theirs.minor}", message)
        self.assertIn(
            f"{contract.CONTRACT_VERSION.major}.{contract.CONTRACT_VERSION.minor}", message
        )

    def test_a_service_newer_than_this_harness_is_refused(self):
        # It may use fields this process cannot produce. Failing closed is the only safe
        # reading, and `is_compatible_with` already does it -- this proves discovery
        # actually consults it rather than checking the major alone.
        newer = InterfaceVersion(
            major=contract.CONTRACT_VERSION.major, minor=contract.CONTRACT_VERSION.minor + 1
        )
        with self.assertRaises(remote_module.IncompatibleMemoryService):
            remote_module.check_compatibility(self._capabilities(interface_version=newer))

    def test_the_refusal_happens_during_discovery_not_on_the_first_call(self):
        transport = _LoopbackTransport(_CompliantMemoryManagementAdapter())
        endpoint = contract.MemoryServiceEndpoint(
            endpoint_id="conformance-future", url="loopback://memory"
        )

        async def _future_capabilities(_endpoint):
            payload = wire.encode_capabilities(
                remote_module.describe(_CompliantMemoryManagementAdapter())
            )
            payload["wire_version"] = wire.WIRE_VERSION + 1
            return payload

        transport.fetch_capabilities = _future_capabilities  # type: ignore[method-assign]
        with self.assertRaises(remote_module.IncompatibleMemoryService):
            asyncio.run(remote_module.discover(transport, endpoint))
        # No *operation* was carried: the refusal cost one round trip, not a turn.
        self.assertEqual(transport.calls, [])

    def test_reporting_on_an_unusable_service_is_still_possible(self):
        transport = _LoopbackTransport(_CompliantMemoryManagementAdapter())
        endpoint = contract.MemoryServiceEndpoint(
            endpoint_id="conformance-report", url="loopback://memory"
        )

        async def _future_capabilities(_endpoint):
            payload = wire.encode_capabilities(
                remote_module.describe(_CompliantMemoryManagementAdapter())
            )
            payload["wire_version"] = wire.WIRE_VERSION + 1
            return payload

        transport.fetch_capabilities = _future_capabilities  # type: ignore[method-assign]
        reported = asyncio.run(
            remote_module.discover(transport, endpoint, check=False)
        )
        self.assertEqual(reported.wire_version, wire.WIRE_VERSION + 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
