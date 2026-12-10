"""Conformance checks for Message obligations that static types cannot enforce.

Structural obligations describe a Message value: per-role content narrowing,
authorship rules, and metadata-key constraints. ``Message.validate()`` enforces
those obligations, and ``test_message.py`` proves that invalid constructions
are rejected.

Behavioral obligations describe implementations that transform Messages. A
dataclass cannot verify that a transform preserves authorship, roles, content,
or output validity. Each check below raises ``ConformanceViolation`` and is
callable directly so tests can prove that it rejects a deliberately violating
implementation.
"""

import json
from abc import abstractmethod
from collections.abc import Callable
from typing import Any

from harness_sdk.conformance.base import _ConformanceMixinBase
from harness_sdk.model.message import (
    AssistantMessage,
    Message,
    MessageInvariantError,
    TextBlock,
    ToolCallBlock,
    UserMessage,
)


class ConformanceViolation(AssertionError):
    """An implementation violated a stated behavioural obligation.

    An AssertionError subclass so that it reads naturally inside unittest,
    while still being catchable as a distinct type by the meta-tests that
    prove these checks reject bad implementations.
    """


# A content-preserving transformation: takes messages, returns messages, and
# claims not to change their text.  Compaction that DROPS messages is not
# content-preserving and these checks do not apply to it.
Transform = Callable[[list[Message]], list[Message]]

# An adapter that turns a harness's raw tool-argument payload into the parsed
# dict `ToolCallBlock.arguments` requires.
ArgumentParser = Callable[[str], dict[str, Any]]


def _sample() -> list[Message]:
    """The sample every transform obligation is checked against.

    Deliberately exercises author (present on one message, absent on another),
    a tool call inside assistant content, and more than one text block.
    """
    return [
        UserMessage(content=[TextBlock("what is 2+2")], author="operator-1"),
        AssistantMessage(
            content=[
                TextBlock("let me compute that"),
                ToolCallBlock(id="call_1", name="calc", arguments={"expr": "2+2"}),
            ],
            author="solver-agent",
        ),
    ]


# --------------------------------------------------------------------------
# Behavioural obligations
# --------------------------------------------------------------------------


def check_content_preserved(transform: Transform) -> None:
    """Precondition for the rest: the transform really does preserve content.

    Not itself an obligation of the model -- it is what makes "a
    transformation that preserves content" a testable category at all.  A
    transform that fails this check is out of scope for the obligations below
    rather than in violation of them, and the caller is told so.
    """
    given = _sample()
    got = transform(list(given))
    if len(got) != len(given):
        raise ConformanceViolation(
            f"not a content-preserving transform: {len(given)} messages in, "
            f"{len(got)} out. The obligations in this fixture apply only to "
            "transforms that preserve content."
        )
    for index, (before, after) in enumerate(zip(given, got, strict=True)):
        if before.text != after.text:
            raise ConformanceViolation(
                f"not a content-preserving transform: message {index} text changed "
                f"from {before.text!r} to {after.text!r}"
            )


def check_author_preserved(transform: Transform) -> None:
    """OBLIGATION: `author` MUST survive a content-preserving transform.

    A compaction or reformatting step that rebuilds messages and silently drops
    ``author`` destroys the field that distinguishes participants sharing a role.
    """
    given = _sample()
    got = transform(list(given))
    # Length changes are checked separately; this obligation compares surviving pairs.
    for index, (before, after) in enumerate(zip(given, got, strict=False)):
        if before.author != after.author:
            raise ConformanceViolation(
                f"author not preserved on message {index}: "
                f"{before.author!r} became {after.author!r}"
            )


def check_role_preserved(transform: Transform) -> None:
    """OBLIGATION: role MUST survive a content-preserving transform.

    A transform that rewrites a role has changed what the message is, not merely
    how it is carried.
    """
    given = _sample()
    got = transform(list(given))
    # Length changes are checked separately; this obligation compares surviving pairs.
    for index, (before, after) in enumerate(zip(given, got, strict=False)):
        if before.role != after.role:
            raise ConformanceViolation(
                f"role not preserved on message {index}: "
                f"{before.role!r} became {after.role!r}"
            )


def check_output_validates(transform: Transform) -> None:
    """OBLIGATION: every message a transform emits MUST satisfy its invariants.

    This is the check that catches post-construction mutation.  These are plain
    These records remain mutable, so a transform can construct a valid message
    and then break it by adding a modeled key to ``metadata`` or appending a
    block its role does not admit. Construction cannot see that; this check can.
    """
    got = transform(_sample())
    for index, message in enumerate(got):
        try:
            message.validate()
        except MessageInvariantError as exc:
            raise ConformanceViolation(
                f"message {index} emitted by this transform does not satisfy its own "
                f"invariants: {exc}"
            ) from exc


#: The behavioural obligations on a content-preserving transformation, in the
#: order a conformance run should apply them.  `check_content_preserved` comes
#: first because it establishes that the others are in scope.
TRANSFORM_OBLIGATIONS = (
    ("content_preserved", check_content_preserved),
    ("author_preserved", check_author_preserved),
    ("role_preserved", check_role_preserved),
    ("output_validates", check_output_validates),
)


def check_tool_arguments_error_surfaced(parse: ArgumentParser) -> None:
    """OBLIGATION: unparseable tool arguments MUST surface as an error.

    ``ToolCallBlock.arguments`` contains a parsed mapping, which cannot preserve
    malformed serialized input. An adapter that cannot parse the input must
    raise so the failure remains visible. Returning an empty mapping turns a
    broken tool call into a different, plausible-looking request.
    """
    malformed = '{"expr": "2+2"'  # truncated on purpose -- no closing brace
    try:
        result = parse(malformed)
    except Exception:
        return  # surfaced, as required
    raise ConformanceViolation(
        f"unparseable tool arguments were not surfaced as an error: parse({malformed!r}) "
        f"returned {result!r} instead of raising. A silently emptied argument dict is a "
        "different tool call, not a failed one."
    )


# --------------------------------------------------------------------------
# unittest mixins
# --------------------------------------------------------------------------
#
# PLAIN CLASSES, not `unittest.TestCase` subclasses -- implementers
# multiply-inherit `(MessageTransformConformance, unittest.TestCase)`.  This is
# This convention prevents unittest discovery from instantiating abstract
# mixins directly.


class MessageTransformConformance(_ConformanceMixinBase):
    """Conformance suite for a content-preserving Message transformation."""

    @abstractmethod
    def transform(self, messages: list[Message]) -> list[Message]:
        """Return the transformed messages.  Must preserve content."""
        raise NotImplementedError

    def test_transform_obligations(self) -> None:
        for name, check in TRANSFORM_OBLIGATIONS:
            with self.subTest(obligation=name):
                check(self.transform)


class ToolArgumentAdapterConformance(_ConformanceMixinBase):
    """Conformance suite for an adapter that parses raw tool arguments."""

    @abstractmethod
    def parse_tool_arguments(self, raw: str) -> dict[str, Any]:
        """Return the parsed arguments, or raise if `raw` cannot be parsed."""
        raise NotImplementedError

    def test_unparseable_arguments_surface(self) -> None:
        check_tool_arguments_error_surfaced(self.parse_tool_arguments)


# --------------------------------------------------------------------------
# A conforming reference implementation
# --------------------------------------------------------------------------


def identity_transform(messages: list[Message]) -> list[Message]:
    """Rebuild every message faithfully.  Conforms to all four obligations.

    Rebuilds rather than returning the input list, so that it exercises the
    same code path a real compaction adapter would -- a transform that merely
    returned its argument would pass the obligations without demonstrating that
    they are satisfiable by something that actually constructs messages.
    """
    return [
        type(message)(
            role=message.role,
            content=list(message.content),
            author=message.author,
            metadata=dict(message.metadata),
        )
        for message in messages
    ]


def strict_argument_parser(raw: str) -> dict[str, Any]:
    """Parse raw tool arguments, raising on anything unparseable.

    The reference behaviour `check_tool_arguments_error_surfaced` demands.
    """
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"tool arguments must decode to an object, got {parsed!r}")
    return parsed
