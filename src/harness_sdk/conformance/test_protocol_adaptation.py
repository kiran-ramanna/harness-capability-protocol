# mypy: disable-error-code="arg-type,misc"
"""Conformance fixture for the typed protocol-adaptation contract."""

from __future__ import annotations

import copy
import inspect
import json
import unittest
from dataclasses import FrozenInstanceError, replace
from typing import get_type_hints

from harness_sdk.adaptation import protocol_adaptation as contract
from harness_sdk.conformance.base import (
    ProviderConformanceMixin,
    run_conformance_case,
)
from harness_sdk.model.message import Message, UserMessage

REQUIRED_BINDING_NAMES = (
    "AcceptedTurn",
    "AdaptationEvent",
    "AdaptationEventKind",
    "AdaptationProfile",
    "AdaptationStateError",
    "CallerContext",
    "DialectLayer",
    "ExtensionField",
    "HeaderField",
    "MalformedWireRequestError",
    "OutboundRenderingError",
    "ProtocolAdaptationError",
    "ProtocolAdaptationProvider",
    "RenderCursor",
    "RenderRequest",
    "RenderResult",
    "ResponseMode",
    "TargetContext",
    "TransportKind",
    "TurnBinding",
    "TurnCorrelation",
    "TurnIntent",
    "UnsupportedAdaptationProfileError",
    "UnsupportedTurnOperationError",
    "WireFrame",
    "WireRequest",
)

_BINDING_READY = all(hasattr(contract, name) for name in REQUIRED_BINDING_NAMES)


class ProtocolAdaptationBindingTests(unittest.TestCase):
    """The module publishes the model that shapes both provider operations."""

    def test_required_model_types_are_published(self) -> None:
        missing = [name for name in REQUIRED_BINDING_NAMES if not hasattr(contract, name)]
        self.assertEqual(missing, [], f"missing protocol-adaptation binding types: {missing}")

    @unittest.skipUnless(_BINDING_READY, "typed protocol-adaptation binding not implemented")
    def test_capability_and_profile_record(self) -> None:
        self.assertEqual(contract.CAPABILITY_ADAPTATION, "adaptation")
        profile = contract.AdaptationProfile(
            profile_id="conformance.example-stream",
            inbound_layers=(
                contract.DialectLayer(
                    name="host_envelope",
                    version="1",
                    media_type="application/json",
                ),
            ),
            outbound_layers=(
                contract.DialectLayer(
                    name="host_envelope",
                    version="1",
                    media_type="application/json",
                ),
                contract.DialectLayer(
                    name="stream_event",
                    media_type="application/json",
                ),
            ),
            transport=contract.TransportKind.HTTP,
            response_mode=contract.ResponseMode.STREAM,
        )
        with self.assertRaises(FrozenInstanceError):
            profile.profile_id = "other"

    @unittest.skipUnless(_BINDING_READY, "typed protocol-adaptation binding not implemented")
    def test_protocol_signatures_have_no_any_or_kwargs(self) -> None:
        provider = contract.ProtocolAdaptationProvider
        method_names = ("accept_turn", "render_event")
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


class ProtocolAdaptationConformance(ProviderConformanceMixin):
    """Behavioral obligations for a protocol-adaptation provider."""

    provider_protocol = getattr(contract, "ProtocolAdaptationProvider", object)

    def sample_profile(self, *, response_mode=None):
        return contract.AdaptationProfile(
            profile_id="conformance.example-stream",
            inbound_layers=(
                contract.DialectLayer(
                    name="host_envelope",
                    version="1",
                    media_type="application/json",
                ),
            ),
            outbound_layers=(
                contract.DialectLayer(
                    name="host_envelope",
                    version="1",
                    media_type="application/json",
                ),
                contract.DialectLayer(
                    name="stream_event",
                    media_type="application/json",
                ),
            ),
            transport=contract.TransportKind.HTTP,
            response_mode=response_mode or contract.ResponseMode.STREAM,
        )

    def sample_wire_request(self, *, operation="turn.start", response_mode=None):
        body = {
            "operation": operation,
            "conversation_id": "conversation-1",
            "session_id": "session-1",
            "request_id": "request-1",
            "message_id": "message-1",
            "response_to_message_id": "prior-message",
            "trace_id": "trace-1",
            "message": "Hello",
            "history": ["Earlier"],
            "attachments": ["attachment-1"],
            "user_id": "user-1",
            "locale": "en-US",
            "applications": ["app-1"],
            "client_context": {"table": "incident"},
            "agent_id": "agent-1",
            "deployment_id": "deployment-1",
            "instance_id": "instance-1",
            "instance_url": "https://example.invalid",
            "domain": "global",
        }
        return contract.WireRequest(
            exchange_id="exchange-1",
            profile=self.sample_profile(response_mode=response_mode),
            method="POST",
            target="/conversations/conversation-1/turn/",
            body=json.dumps(body, sort_keys=True).encode("utf-8"),
            headers=(
                contract.HeaderField(name="X-Request-Id", value="request-1"),
            ),
            content_type="application/json",
        )

    def sample_event(self, *, sequence=0, terminal=False):
        return contract.AdaptationEvent(
            event_id=f"event-{sequence}",
            sequence=sequence,
            kind=(
                contract.AdaptationEventKind.MESSAGE
                if terminal
                else contract.AdaptationEventKind.MESSAGE_DELTA
            ),
            payload=(
                UserMessage.from_text("Complete")
                if terminal
                else "partial"
            ),
            message_id="assistant-1",
            stop_reason="complete" if terminal else None,
            terminal=terminal,
        )

    def test_acceptance_preserves_profile_correlation_and_messages(self) -> None:
        provider = self.make_provider()
        request = self.sample_wire_request()
        snapshot = copy.deepcopy(request)

        accepted = provider.accept_turn(request)
        second = provider.accept_turn(request)

        self.assertEqual(request, snapshot, "accept_turn() mutated the wire request")
        self.assertEqual(accepted, second)
        self.assertEqual(accepted.binding.binding_id, request.exchange_id)
        self.assertEqual(accepted.binding.profile, request.profile)
        self.assertEqual(accepted.cursor.binding_id, request.exchange_id)
        self.assertEqual(accepted.cursor.next_event_sequence, 0)
        self.assertEqual(accepted.cursor.next_frame_sequence, 0)
        self.assertFalse(accepted.cursor.closed)
        self.assertEqual(accepted.intent, contract.TurnIntent.START)
        self.assertEqual(accepted.native_operation, "turn.start")
        self.assertEqual(accepted.binding.correlation.conversation_id, "conversation-1")
        self.assertEqual(accepted.binding.correlation.session_id, "session-1")
        self.assertEqual(accepted.binding.correlation.request_id, "request-1")
        self.assertEqual(accepted.binding.correlation.message_id, "message-1")
        self.assertEqual(
            accepted.binding.correlation.response_to_message_id,
            "prior-message",
        )
        self.assertEqual(accepted.binding.correlation.trace_id, "trace-1")
        self.assertIsInstance(accepted.current_input, Message)
        self.assertEqual(accepted.current_input.text, "Hello")
        self.assertEqual(tuple(message.text for message in accepted.history), ("Earlier",))
        self.assertIsNot(accepted.current_input, second.current_input)
        self.assertIsNot(accepted.history[0], second.history[0])
        self.assertEqual(accepted.attachment_ids, ("attachment-1",))
        self.assertEqual(accepted.caller.user_id, "user-1")
        self.assertEqual(accepted.target.agent_id, "agent-1")

    def test_render_preserves_profile_correlation_and_provenance(self) -> None:
        provider = self.make_provider()
        accepted = provider.accept_turn(self.sample_wire_request())
        request = contract.RenderRequest(
            binding=accepted.binding,
            cursor=accepted.cursor,
            event=self.sample_event(),
        )
        snapshot = copy.deepcopy(request)

        result = provider.render_event(request)

        self.assertEqual(request, snapshot, "render_event() mutated its input graph")
        self.assertTrue(result.frames)
        self.assertEqual(result.cursor.binding_id, accepted.binding.binding_id)
        self.assertEqual(result.cursor.next_event_sequence, 1)
        self.assertEqual(
            result.cursor.next_frame_sequence,
            len(result.frames),
        )
        self.assertFalse(result.cursor.closed)
        self.assertEqual(
            tuple(frame.sequence for frame in result.frames),
            tuple(range(len(result.frames))),
        )
        for frame in result.frames:
            self.assertEqual(frame.binding_id, accepted.binding.binding_id)
            self.assertEqual(frame.source_event_id, request.event.event_id)
            self.assertEqual(frame.layers, accepted.binding.profile.outbound_layers)
            self.assertEqual(frame.correlation, accepted.binding.correlation)
            self.assertFalse(frame.terminal)
            self.assertIsInstance(frame.body, bytes)

    def test_terminal_closes_once_and_rejects_later_events(self) -> None:
        provider = self.make_provider()
        accepted = provider.accept_turn(self.sample_wire_request())
        update = provider.render_event(
            contract.RenderRequest(
                binding=accepted.binding,
                cursor=accepted.cursor,
                event=self.sample_event(),
            )
        )
        terminal = provider.render_event(
            contract.RenderRequest(
                binding=accepted.binding,
                cursor=update.cursor,
                event=self.sample_event(sequence=1, terminal=True),
            )
        )

        self.assertTrue(terminal.cursor.closed)
        self.assertEqual(terminal.cursor.next_event_sequence, 2)
        self.assertEqual(
            terminal.cursor.next_frame_sequence,
            update.cursor.next_frame_sequence + len(terminal.frames),
        )
        self.assertTrue(terminal.frames[-1].terminal)
        self.assertTrue(all(not frame.terminal for frame in terminal.frames[:-1]))

        with self.assertRaises(contract.AdaptationStateError):
            provider.render_event(
                contract.RenderRequest(
                    binding=accepted.binding,
                    cursor=terminal.cursor,
                    event=self.sample_event(sequence=2),
                )
            )

    def test_single_response_profile_rejects_nonterminal_event(self) -> None:
        provider = self.make_provider()
        accepted = provider.accept_turn(
            self.sample_wire_request(response_mode=contract.ResponseMode.SINGLE)
        )
        with self.assertRaises(contract.AdaptationStateError):
            provider.render_event(
                contract.RenderRequest(
                    binding=accepted.binding,
                    cursor=accepted.cursor,
                    event=self.sample_event(),
                )
            )

    def test_unsupported_native_operation_is_typed_failure(self) -> None:
        provider = self.make_provider()
        with self.assertRaises(contract.UnsupportedTurnOperationError):
            provider.accept_turn(self.sample_wire_request(operation="turn.unknown"))

    def test_malformed_wire_bytes_are_typed_failure(self) -> None:
        provider = self.make_provider()
        request = replace(self.sample_wire_request(), body=b"{not-json")
        with self.assertRaises(contract.MalformedWireRequestError):
            provider.accept_turn(request)

    def test_event_sequence_gap_is_typed_failure(self) -> None:
        provider = self.make_provider()
        accepted = provider.accept_turn(self.sample_wire_request())
        with self.assertRaises(contract.AdaptationStateError):
            provider.render_event(
                contract.RenderRequest(
                    binding=accepted.binding,
                    cursor=accepted.cursor,
                    event=self.sample_event(sequence=1),
                )
            )

    def test_unsupported_profile_is_typed_failure(self) -> None:
        provider = self.make_provider()
        profile = replace(
            self.sample_profile(),
            profile_id="unsupported.profile",
        )
        with self.assertRaises(contract.UnsupportedAdaptationProfileError):
            provider.accept_turn(
                replace(self.sample_wire_request(), profile=profile)
            )


class _CompliantProtocolAdaptationAdapter:
    """Small deterministic implementation used to prove the fixture."""

    _INTENTS = {
        "turn.start": "START",
        "turn.continue": "CONTINUE",
        "turn.cancel": "CANCEL",
        "turn.client_result": "CLIENT_RESULT",
        "turn.interrupt": "INTERRUPT",
        "turn.resume": "RESUME",
    }

    def accept_turn(self, request):
        if (
            request.profile.profile_id != "conformance.example-stream"
            or request.profile.transport is not contract.TransportKind.HTTP
        ):
            raise contract.UnsupportedAdaptationProfileError(
                request.profile.profile_id
            )
        try:
            body = json.loads(request.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise contract.MalformedWireRequestError(str(exc)) from exc
        if not isinstance(body, dict):
            raise contract.MalformedWireRequestError("body must be a JSON object")

        operation = body.get("operation")
        intent_name = self._INTENTS.get(str(operation))
        if intent_name is None:
            raise contract.UnsupportedTurnOperationError(str(operation))
        intent = getattr(contract.TurnIntent, intent_name)

        correlation = contract.TurnCorrelation(
            conversation_id=body.get("conversation_id"),
            session_id=body.get("session_id"),
            request_id=body.get("request_id"),
            message_id=body.get("message_id"),
            response_to_message_id=body.get("response_to_message_id"),
            trace_id=body.get("trace_id"),
        )
        binding = contract.TurnBinding(
            binding_id=request.exchange_id,
            profile=request.profile,
            correlation=correlation,
        )
        client_context = tuple(
            contract.ExtensionField(
                namespace="client_context",
                name=name,
                value=value,
            )
            for name, value in sorted((body.get("client_context") or {}).items())
        )
        current_input = (
            UserMessage.from_text(body["message"])
            if isinstance(body.get("message"), str)
            else None
        )
        history = tuple(
            UserMessage.from_text(text)
            for text in body.get("history", [])
            if isinstance(text, str)
        )
        return contract.AcceptedTurn(
            binding=binding,
            cursor=contract.RenderCursor(binding_id=request.exchange_id),
            intent=intent,
            native_operation=operation,
            current_input=current_input,
            history=history,
            attachment_ids=tuple(body.get("attachments") or ()),
            caller=contract.CallerContext(
                user_id=body.get("user_id"),
                locale=body.get("locale"),
                applications=tuple(body.get("applications") or ()),
                client_context=client_context,
            ),
            target=contract.TargetContext(
                agent_id=body.get("agent_id"),
                deployment_id=body.get("deployment_id"),
                instance_id=body.get("instance_id"),
                instance_url=body.get("instance_url"),
                domain=body.get("domain"),
            ),
        )

    def render_event(self, request):
        if request.cursor.binding_id != request.binding.binding_id:
            raise contract.AdaptationStateError("binding/cursor mismatch")
        if request.cursor.closed:
            raise contract.AdaptationStateError("binding already closed")
        if request.event.sequence != request.cursor.next_event_sequence:
            raise contract.AdaptationStateError("event sequence mismatch")
        if (
            request.binding.profile.response_mode is contract.ResponseMode.SINGLE
            and (request.event.sequence != 0 or not request.event.terminal)
        ):
            raise contract.AdaptationStateError(
                "single response requires one terminal event"
            )

        payload = (
            request.event.payload.text
            if isinstance(request.event.payload, Message)
            else request.event.payload
        )
        body = json.dumps(
            {
                "event_id": request.event.event_id,
                "kind": request.event.kind.value,
                "message_id": request.event.message_id,
                "payload": payload,
                "stop_reason": request.event.stop_reason,
                "terminal": request.event.terminal,
            },
            sort_keys=True,
        ).encode("utf-8")
        frame_count = 2 if request.event.terminal else 1
        frames = tuple(
            contract.WireFrame(
                binding_id=request.binding.binding_id,
                source_event_id=request.event.event_id,
                sequence=request.cursor.next_frame_sequence + index,
                layers=request.binding.profile.outbound_layers,
                correlation=request.binding.correlation,
                event_name=request.event.kind.value,
                media_type="application/json",
                body=body,
                terminal=request.event.terminal and index == frame_count - 1,
            )
            for index in range(frame_count)
        )
        return contract.RenderResult(
            frames=frames,
            cursor=contract.RenderCursor(
                binding_id=request.binding.binding_id,
                next_event_sequence=request.cursor.next_event_sequence + 1,
                next_frame_sequence=request.cursor.next_frame_sequence + len(frames),
                closed=request.event.terminal,
            ),
        )


class _WrongProvenanceProtocolAdaptationAdapter(
    _CompliantProtocolAdaptationAdapter
):
    """Has the full shape but severs frame-to-event provenance."""

    def render_event(self, request):
        result = super().render_event(request)
        frames = tuple(
            replace(frame, source_event_id="wrong-event")
            for frame in result.frames
        )
        return replace(result, frames=frames)


@unittest.skipUnless(_BINDING_READY, "typed protocol-adaptation binding not implemented")
class CompliantProtocolAdaptationConformance(
    ProtocolAdaptationConformance,
    unittest.TestCase,
):
    """Runs the fixture against the compliant in-memory adapter."""

    def make_provider(self):
        return _CompliantProtocolAdaptationAdapter()


@unittest.skipUnless(_BINDING_READY, "typed protocol-adaptation binding not implemented")
class _NonComplianceIsCaught(unittest.TestCase):
    """The real fixture rejects a frame that loses source-event provenance."""

    def test_fixture_rejects_wrong_source_event(self) -> None:
        class _Check(ProtocolAdaptationConformance, unittest.TestCase):
            def make_provider(self):
                return _WrongProvenanceProtocolAdaptationAdapter()

        result = run_conformance_case(_Check)
        failed_test_ids = [test.id() for test, _ in result.failures]
        self.assertEqual(result.errors, [])
        self.assertEqual(len(result.failures), 1)
        self.assertTrue(
            any(
                test_id.endswith(
                    "test_render_preserves_profile_correlation_and_provenance"
                )
                for test_id in failed_test_ids
            )
        )


if __name__ == "__main__":
    unittest.main()
