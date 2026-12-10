# mypy: disable-error-code="dict-item"
"""Proof that the Message invariants and conformance fixture both discriminate.

This file exercises three parts:

  1. STRUCTURAL -- every invariant is shown to reject a violating construction.
  2. BEHAVIOURAL -- six stubs, each satisfying every type and violating exactly
     one stated obligation, are each shown to be caught.
  3. PROJECTION -- the lossy wire projection loses exactly what it says it does.

A test that asserts a violating stub IS caught is worth more than a test that
asserts a conforming one passes, because only the former can fail when the
fixture is toothless.  Both are here; the first kind is the point.
"""

import unittest

from harness_sdk.conformance.message_conformance import (
    TRANSFORM_OBLIGATIONS,
    ConformanceViolation,
    MessageTransformConformance,
    ToolArgumentAdapterConformance,
    check_author_preserved,
    check_content_preserved,
    check_output_validates,
    check_role_preserved,
    check_tool_arguments_error_surfaced,
    identity_transform,
    strict_argument_parser,
)
from harness_sdk.model.message import (
    ROLE_ASSISTANT,
    AssistantMessage,
    ImageBlock,
    Message,
    MessageInvariantError,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    ToolResultMessage,
    UserMessage,
)
from harness_sdk.model.wire import to_wire

# --------------------------------------------------------------------------
# 1. Structural invariants -- each shown to reject a violating construction
# --------------------------------------------------------------------------


class TestPerArmContentNarrowing(unittest.TestCase):
    """Each message role admits only its declared content-block types."""

    def test_user_message_rejects_tool_call(self):
        with self.assertRaises(MessageInvariantError):
            UserMessage(content=[ToolCallBlock(id="c1", name="calc")])

    def test_user_message_rejects_thinking(self):
        with self.assertRaises(MessageInvariantError):
            UserMessage(content=[ThinkingBlock(thinking="hmm")])

    def test_assistant_message_rejects_tool_result_block(self):
        with self.assertRaises(MessageInvariantError):
            AssistantMessage(
                content=[ToolResultBlock(tool_call_id="c1", tool_name="calc")]
            )

    def test_assistant_message_rejects_image(self):
        with self.assertRaises(MessageInvariantError):
            AssistantMessage(content=[ImageBlock(data="aGk=", mime_type="image/png")])

    def test_tool_result_message_rejects_plain_text(self):
        with self.assertRaises(MessageInvariantError):
            ToolResultMessage(content=[TextBlock("4")])

    def test_system_message_rejects_image(self):
        """System messages accept text content only."""
        with self.assertRaises(MessageInvariantError):
            SystemMessage(content=[ImageBlock(data="aGk=", mime_type="image/png")])

    def test_permitted_blocks_are_accepted(self):
        UserMessage(content=[TextBlock("hi"), ImageBlock(data="aGk=", mime_type="image/png")])
        AssistantMessage(
            content=[
                TextBlock("thinking about it"),
                ThinkingBlock(thinking="2+2=4"),
                ToolCallBlock(id="c1", name="calc", arguments={"expr": "2+2"}),
            ]
        )
        ToolResultMessage(
            content=[ToolResultBlock(tool_call_id="c1", tool_name="calc")]
        )


class TestToolResultBlockRecursionBound(unittest.TestCase):
    """Tool-result payloads admit text and images without recursive tool blocks."""

    def test_rejects_nested_tool_result(self):
        with self.assertRaises(MessageInvariantError):
            ToolResultBlock(
                tool_call_id="c1",
                tool_name="calc",
                content=[ToolResultBlock(tool_call_id="c2", tool_name="inner")],
            )

    def test_rejects_nested_tool_call(self):
        with self.assertRaises(MessageInvariantError):
            ToolResultBlock(
                tool_call_id="c1",
                tool_name="calc",
                content=[ToolCallBlock(id="c2", name="inner")],
            )

    def test_rejects_uncorrelatable_result(self):
        """A tool result with no call id cannot be matched to its call."""
        with self.assertRaises(MessageInvariantError):
            ToolResultBlock(tool_call_id="", tool_name="calc")

    def test_accepts_text_and_image_payload(self):
        ToolResultBlock(
            tool_call_id="c1",
            tool_name="screenshot",
            content=[
                TextBlock("captured"),
                ImageBlock(data="aGk=", mime_type="image/png"),
            ],
        )


class TestAuthorObligations(unittest.TestCase):
    """Author identifies the participant; role identifies the message kind."""

    def test_author_may_not_be_a_role_value(self):
        """A role value does not identify a specific participant."""
        for role_value in ("user", "assistant", "system", "toolResult"):
            with self.subTest(author=role_value):
                with self.assertRaises(MessageInvariantError):
                    UserMessage(content=[TextBlock("hi")], author=role_value)

    def test_author_may_be_a_participant_name(self):
        message = UserMessage(content=[TextBlock("hi")], author="solver-agent")
        self.assertEqual(message.author, "solver-agent")

    def test_author_may_be_absent(self):
        """Inputs without authorship information map losslessly to ``None``."""
        self.assertIsNone(UserMessage(content=[TextBlock("hi")]).author)

    def test_author_may_not_be_empty(self):
        with self.assertRaises(MessageInvariantError):
            UserMessage(content=[TextBlock("hi")], author="")


class TestMetadataObligations(unittest.TestCase):
    """Metadata is extensible but cannot shadow modeled fields."""

    def test_obligation_1_rejects_modelled_keys(self):
        for key in ("role", "content", "author", "tool_call_id", "arguments"):
            with self.subTest(key=key):
                with self.assertRaises(MessageInvariantError):
                    UserMessage(content=[TextBlock("hi")], metadata={key: "x"})

    def test_obligation_4_rejects_gap_register_keys(self):
        """Metadata cannot become a back door for separately modeled concerns."""
        for key in ("usage", "stopReason", "provider", "timestamp", "executionMode"):
            with self.subTest(key=key):
                with self.assertRaises(MessageInvariantError):
                    UserMessage(content=[TextBlock("hi")], metadata={key: "x"})

    def test_legitimate_metadata_is_accepted(self):
        """Unmodeled application metadata remains available to adapters."""
        message = UserMessage(
            content=[TextBlock("hi")],
            metadata={"session_id": "s-1", "token_budget": 4096},
        )
        self.assertEqual(message.metadata["session_id"], "s-1")

    def test_non_string_keys_rejected(self):
        with self.assertRaises(MessageInvariantError):
            UserMessage(content=[TextBlock("hi")], metadata={1: "x"})


class TestOpenRoleSet(unittest.TestCase):
    """The base Message role set remains open to non-canonical values."""

    def test_base_message_accepts_non_canonical_role(self):
        for role_value in ("human", "gpt", "bashExecution", "branchSummary"):
            with self.subTest(role=role_value):
                message = Message(role=role_value, content=[TextBlock("x")])
                self.assertEqual(message.role, role_value)

    def test_base_message_narrows_nothing(self):
        """The base is the carrier for roles the four arms do not cover, so it
        cannot impose an arm's narrowing."""
        Message(
            role="bashExecution",
            content=[ToolCallBlock(id="c1", name="bash")],
        )

    def test_arm_rejects_a_role_that_is_not_its_own(self):
        with self.assertRaises(MessageInvariantError):
            UserMessage(role=ROLE_ASSISTANT, content=[TextBlock("hi")])

    def test_empty_role_rejected(self):
        with self.assertRaises(MessageInvariantError):
            Message(role="", content=[TextBlock("x")])


class TestTextProjectionAndConstructor(unittest.TestCase):
    """Content is block-based; the string form is a projection."""

    def test_text_joins_text_blocks_and_drops_the_rest(self):
        message = AssistantMessage(
            content=[
                TextBlock("first"),
                ThinkingBlock(thinking="invisible to the projection"),
                TextBlock("second"),
                ToolCallBlock(id="c1", name="calc"),
            ]
        )
        self.assertEqual(message.text, "first\nsecond")

    def test_from_text_builds_one_text_block(self):
        message = UserMessage.from_text("hello", author="operator-1")
        self.assertEqual(len(message.content), 1)
        self.assertEqual(message.text, "hello")
        self.assertEqual(message.author, "operator-1")

    def test_from_text_on_base_requires_a_role(self):
        with self.assertRaises(MessageInvariantError):
            Message.from_text("hello")

    def test_from_text_on_base_accepts_an_explicit_role(self):
        self.assertEqual(Message.from_text("hi", role="gpt").role, "gpt")


# --------------------------------------------------------------------------
# 2. Behavioural obligations -- six violating stubs, each shown to be caught
# --------------------------------------------------------------------------


def _drops_author(messages):
    """VIOLATES author_preserved. Type-satisfying: every message is valid."""
    return [
        type(m)(role=m.role, content=list(m.content), metadata=dict(m.metadata))
        for m in messages
    ]


def _changes_role(messages):
    """VIOLATES role_preserved. Rewrites every message onto the open-role base,
    which is a legal construction -- so nothing but the fixture catches it."""
    return [
        Message(role="human", content=list(m.content), author=m.author,
                metadata=dict(m.metadata))
        for m in messages
    ]


def _shadows_model_in_metadata(messages):
    """VIOLATES output_validates via metadata obligation 1.

    Constructs valid messages, then mutates. This is the realistic failure
    mode: these are plain dataclasses, so construction-time checks cannot see
    a later write.
    """
    out = identity_transform(messages)
    for message in out:
        message.metadata["role"] = message.role
    return out


def _hides_provider_fields_in_metadata(messages):
    """VIOLATES output_validates via metadata obligation 4.

    This is exactly the mistake made while designing this model -- proposing
    that the hatch "carries the provider fields in the interim for
    round-tripping", which makes it load-bearing and voids obligation 3. The
    stub is a real error, not a contrived one.
    """
    out = identity_transform(messages)
    for message in out:
        if message.role == ROLE_ASSISTANT:
            message.metadata["usage"] = {"input_tokens": 12}
            message.metadata["stopReason"] = "end_turn"
    return out


def _injects_disallowed_block(messages):
    """VIOLATES output_validates via per-arm narrowing, by mutating after
    construction so that __post_init__ never sees it."""
    out = identity_transform(messages)
    for message in out:
        if isinstance(message, UserMessage):
            message.content.append(ToolCallBlock(id="smuggled", name="calc"))
    return out


def _drops_messages(messages):
    """VIOLATES content_preserved. Not a violation of the model's obligations --
    it is out of scope for them, and the fixture must say so rather than
    silently pass or misattribute the failure."""
    return identity_transform(messages)[:1]


#: (stub, the obligation it violates, every check expected to fire)
VIOLATING_STUBS = (
    ("drops_author", _drops_author, check_author_preserved),
    ("changes_role", _changes_role, check_role_preserved),
    ("shadows_model_in_metadata", _shadows_model_in_metadata, check_output_validates),
    (
        "hides_provider_fields_in_metadata",
        _hides_provider_fields_in_metadata,
        check_output_validates,
    ),
    ("injects_disallowed_block", _injects_disallowed_block, check_output_validates),
    ("drops_messages", _drops_messages, check_content_preserved),
)


class TestFixtureRejectsViolatingStubs(unittest.TestCase):
    """The load-bearing test in this file.

    If the fixture is toothless, these fail. Nothing else here can detect that.
    """

    def test_each_stub_is_caught_by_its_own_obligation(self):
        for name, stub, expected_check in VIOLATING_STUBS:
            with self.subTest(stub=name):
                with self.assertRaises(ConformanceViolation):
                    expected_check(stub)

    def test_each_stub_is_caught_by_a_full_conformance_run(self):
        """A violating implementation must not slip through the suite as a
        whole, whichever obligation happens to catch it first."""
        for name, stub, _ in VIOLATING_STUBS:
            with self.subTest(stub=name):
                violations = []
                for obligation_name, check in TRANSFORM_OBLIGATIONS:
                    try:
                        check(stub)
                    except ConformanceViolation:
                        violations.append(obligation_name)
                self.assertTrue(
                    violations,
                    f"stub {name!r} passed every obligation -- the fixture does not bite",
                )

    def test_conforming_transform_passes_every_obligation(self):
        for obligation_name, check in TRANSFORM_OBLIGATIONS:
            with self.subTest(obligation=obligation_name):
                check(identity_transform)


class TestToolArgumentAdapterObligation(unittest.TestCase):
    """Adapters must surface failures when parsing serialized tool arguments."""

    def test_lenient_parser_is_rejected(self):
        def lenient(raw):
            try:
                import json

                return json.loads(raw)
            except Exception:
                return {}

        with self.assertRaises(ConformanceViolation):
            check_tool_arguments_error_surfaced(lenient)

    def test_strict_parser_conforms(self):
        check_tool_arguments_error_surfaced(strict_argument_parser)

    def test_strict_parser_rejects_non_object_payloads(self):
        with self.assertRaises(ValueError):
            strict_argument_parser("[1, 2, 3]")


# --------------------------------------------------------------------------
# The mixins, used the way an implementer would use them
# --------------------------------------------------------------------------


class IdentityTransformConformance(MessageTransformConformance, unittest.TestCase):
    def transform(self, messages):
        return identity_transform(messages)


class StrictArgumentAdapterConformance(
    ToolArgumentAdapterConformance, unittest.TestCase
):
    def parse_tool_arguments(self, raw):
        return strict_argument_parser(raw)


# --------------------------------------------------------------------------
# 3. The wire projection loses exactly what it claims to lose
# --------------------------------------------------------------------------


class TestWireProjection(unittest.TestCase):
    """The wire form is a lossy adapter with explicitly tested losses."""

    def test_shape_matches_the_published_return_type(self):
        """The projection contains string ``role`` and ``content`` keys."""
        wire = to_wire([UserMessage.from_text("hi")])
        self.assertEqual(wire, [{"role": "user", "content": "hi"}])

    def test_ordering_is_list_position(self):
        wire = to_wire(
            [UserMessage.from_text("first"), AssistantMessage.from_text("second")]
        )
        self.assertEqual([element["content"] for element in wire], ["first", "second"])

    def test_enumerated_loss_actually_occurs(self):
        """Not a defect -- the documented consequence of `dict[str, str]`. The
        test exists so the loss cannot silently change."""
        message = AssistantMessage(
            content=[
                TextBlock("here"),
                ThinkingBlock(thinking="reasoning"),
                ToolCallBlock(id="c1", name="calc", arguments={"expr": "2+2"}),
            ],
            author="solver-agent",
            metadata={"session_id": "s-1"},
        )
        wire = to_wire([message])[0]
        self.assertEqual(sorted(wire), ["content", "role"])
        self.assertEqual(wire["content"], "here")
        self.assertNotIn("solver-agent", str(wire))
        self.assertNotIn("reasoning", str(wire))
        self.assertNotIn("calc", str(wire))

    def test_image_only_message_projects_to_empty_content(self):
        """An image-only user message becomes an empty string on the wire. This
        is the sharpest form of the documented projection loss."""
        wire = to_wire(
            [UserMessage(content=[ImageBlock(data="aGk=", mime_type="image/png")])]
        )
        self.assertEqual(wire, [{"role": "user", "content": ""}])


if __name__ == "__main__":
    unittest.main()
