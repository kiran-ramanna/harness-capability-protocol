"""The JSON codec for this package's shared model types, and nothing dimension-specific.

``ExecutionIdentity``, ``Message`` and ``ContentBlock`` belong to no single dimension —
they are the vocabulary every dimension is written in. So the moment any capability is
served over a process boundary, the bytes for those three have to be agreed, and agreed
*identically*, or two services will conform to the same contract and still fail to talk.

This module exists because that agreement was very nearly made in the wrong place. It was
written first inside ``substitution.memory_management``'s HTTP binding, where roughly a
third of the file turned out to be encoding types memory does not own. Left there, the
second dimension to go remote would have had two options — import from another
dimension's binding, or copy — and copying is the dangerous one, because the divergence it
produces is invisible: both sides still satisfy the contract, and only the bytes disagree.

**Fidelity is exact but deliberately asymmetric, and callers need to know which half they
are in.** ``JsonValue``'s only sequence arm is ``tuple``, so :func:`decode_json_value`
rebuilds arrays as tuples and a typed payload round-trips exactly. ``Any``-typed fields —
``ToolCallBlock.arguments``, ``Message.metadata`` — have no such arm, so
:func:`decode_open` rebuilds arrays as ``list``, and a tuple written into one of those
returns as a list. That is not a defect to be fixed by tagging types into the payload:
``Message.metadata`` is opaque by contract, and a codec inventing a type tag inside it
would be adding meaning to a field the contract says belongs to the caller. It is
asserted rather than hidden — see ``test_memory_wire.py``.

A value with no JSON representation raises rather than being dropped. A silently dropped
tool argument is a wrong answer a model then acts on, which is strictly worse than a
failed call the caller can see.

Nothing here imports a dimension. That direction is enforced by a test, not by convention.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.model.message import (
    AssistantMessage,
    ContentBlock,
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

__all__ = [
    "CodecError",
    "decode_block",
    "decode_identity",
    "decode_json_value",
    "decode_message",
    "decode_open",
    "encode_block",
    "encode_identity",
    "encode_json_value",
    "encode_message",
    "encode_open",
    "optional_integer",
    "optional_number",
    "optional_string",
    "require_boolean",
    "require_integer",
    "require_mapping",
    "require_sequence",
    "require_string",
]


class CodecError(ValueError):
    """A payload this codec cannot read, or a value it cannot write.

    A ``ValueError`` because that is what the model types themselves raise for a bad
    value, so a caller that already handles malformed input keeps working. A binding that
    wants its own dimension's error family catches this at its public boundary and
    re-raises — which is what ``memory_management``'s binding does, so a wire fault
    reaches a caller as a ``MemoryManagementError`` rather than as a stray ``ValueError``
    from a module they never imported.
    """


# ---------------------------------------------------------------------------
# Readers. Every decode path goes through these, so a malformed payload raises
# CodecError with the offending field named rather than KeyError/TypeError
# from somewhere three frames in.
# ---------------------------------------------------------------------------


def require_mapping(value: object, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CodecError(f"{where} must be an object, got {type(value).__name__}")
    for key in value:
        if not isinstance(key, str):
            raise CodecError(f"{where} keys must be strings")
    return value


def require_sequence(value: object, where: str) -> Sequence[Any]:
    # `str` is a Sequence and would iterate character-by-character into a silently
    # wrong result, so it is excluded explicitly rather than by hoping nobody sends one.
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise CodecError(f"{where} must be an array, got {type(value).__name__}")
    return value


def require_string(payload: Mapping[str, Any], field: str, where: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise CodecError(f"{where}.{field} must be a non-empty string")
    return value


def optional_string(payload: Mapping[str, Any], field: str, where: str) -> str | None:
    value = payload.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise CodecError(f"{where}.{field} must be a non-empty string or null")
    return value


def require_integer(payload: Mapping[str, Any], field: str, where: str, default: int) -> int:
    value = payload.get(field, default)
    # `bool` is an `int` in Python and would pass silently; excluded, because a
    # `consecutive_failures` of `True` is not a count and must not be read as 1.
    if not isinstance(value, int) or isinstance(value, bool):
        raise CodecError(f"{where}.{field} must be an integer")
    return value


def optional_integer(payload: Mapping[str, Any], field: str, where: str) -> int | None:
    value = payload.get(field)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise CodecError(f"{where}.{field} must be an integer or null")
    return value


def optional_number(payload: Mapping[str, Any], field: str, where: str) -> float | None:
    value = payload.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CodecError(f"{where}.{field} must be a number or null")
    return float(value)


def require_boolean(payload: Mapping[str, Any], field: str, where: str, default: bool) -> bool:
    value = payload.get(field, default)
    if not isinstance(value, bool):
        raise CodecError(f"{where}.{field} must be a boolean")
    return value


# ---------------------------------------------------------------------------
# The two untyped escape hatches, and the one typed payload. See the module
# docstring's fidelity section: these three differ deliberately, not by accident.
# ---------------------------------------------------------------------------


def encode_open(value: object, where: str) -> Any:
    """Encode an untyped (``Any``) value, refusing anything JSON cannot carry.

    Refusing loudly is the point. A silently dropped tool argument is a wrong answer the
    model then acts on, which is strictly worse than a failed call the caller can see.
    """
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, Mapping):
        encoded: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CodecError(f"{where} keys must be strings")
            encoded[key] = encode_open(item, f"{where}.{key}")
        return encoded
    if isinstance(value, (list, tuple)):
        return [encode_open(item, f"{where}[]") for item in value]
    raise CodecError(
        f"{where} holds {type(value).__name__}, which this binding cannot carry; "
        "untyped fields must be JSON-native"
    )


def decode_open(value: object) -> Any:
    """Decode an untyped value. Arrays become ``list`` — JSON's own answer.

    A tuple written into ``ToolCallBlock.arguments`` or ``Message.metadata`` therefore
    returns as a list. Documented in the module docstring rather than papered over,
    because the field's declared type (``Any``) genuinely does not say which it was.
    """
    if isinstance(value, Mapping):
        return {key: decode_open(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_open(item) for item in value]
    return value


def encode_json_value(value: object, where: str) -> Any:
    """Encode a ``JsonValue``. Same wire form as an open value; a different *type*."""
    return encode_open(value, where)


def decode_json_value(value: object) -> Any:
    """Decode a ``JsonValue``. Arrays become ``tuple``, because ``JsonValue`` says so.

    ``JsonValue``'s sequence arm is ``tuple[JsonValue, ...]`` and there is no ``list``
    arm, so an array is unambiguous here in a way it is not for ``Any``. This is what
    makes ``ContinuationState.payload`` round-trip exactly.
    """
    if isinstance(value, Mapping):
        return {key: decode_json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return tuple(decode_json_value(item) for item in value)
    return value


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def encode_identity(identity: ExecutionIdentity) -> dict[str, Any]:
    """Every member, including the optional ones that are ``None``.

    Emitted rather than omitted-when-absent so the wire form is a fixed shape a service
    can validate against, and so "the caller sent no principal" and "the caller sent a
    field this binding does not know" stay distinguishable.
    """
    return {
        "tenant_id": identity.tenant_id,
        "session_id": identity.session_id,
        "turn_id": identity.turn_id,
        "principal_id": identity.principal_id,
        "agent_id": identity.agent_id,
        "subagent_id": identity.subagent_id,
    }


def decode_identity(payload: object, where: str) -> ExecutionIdentity:
    body = require_mapping(payload, where)
    try:
        return ExecutionIdentity(
            tenant_id=require_string(body, "tenant_id", where),
            session_id=optional_string(body, "session_id", where),
            turn_id=optional_string(body, "turn_id", where),
            principal_id=optional_string(body, "principal_id", where),
            agent_id=optional_string(body, "agent_id", where),
            subagent_id=optional_string(body, "subagent_id", where),
        )
    except ValueError as error:
        # ExecutionIdentity's own structural invariants (a turn requires a session, a
        # subagent requires an agent). Re-raised as a wire error so the caller sees one
        # exception family from this module, with the origin chained rather than lost.
        raise CodecError(f"{where} is not a valid identity: {error}") from error

# ---------------------------------------------------------------------------
# Messages and content blocks
# ---------------------------------------------------------------------------

#: Role -> the arm to rebuild. A message whose role is not canonical rebuilds as the
#: open ``Message`` base, which is exactly what that base is for: the role set is open
#: (``model/message.py``), so a wire form that could only carry four roles would lose
#: the very messages the base class exists to represent.
#:
#: Typed ``Callable[..., Message]`` rather than ``type[Message]``: each arm fixes ``role``
#: as a *defaulted* field, so ``arm(content=...)`` is correct at runtime while
#: ``type[Message]`` advertises ``role`` as required and a checker rejects the call.
_MESSAGE_ARMS: Final[Mapping[str, Callable[..., Message]]] = {
    SystemMessage.CANONICAL_ROLE or "system": SystemMessage,
    AssistantMessage.CANONICAL_ROLE or "assistant": AssistantMessage,
    ToolResultMessage.CANONICAL_ROLE or "tool_result": ToolResultMessage,
}

#: ``UserMessage`` is looked up separately below rather than listed here, because its
#: canonical role is needed as the fallback for the open base too.
_USER_ROLE: Final = UserMessage.CANONICAL_ROLE or "user"
_MESSAGE_ARMS_ALL: Final[Mapping[str, Callable[..., Message]]] = {
    **_MESSAGE_ARMS,
    _USER_ROLE: UserMessage,
}


def encode_block(block: ContentBlock, where: str) -> dict[str, Any]:
    """One content block, tagged by ``kind``.

    Tagged rather than structurally inferred: ``{"text": ...}`` and ``{"thinking": ...}``
    happen to be distinguishable today, and a structural decoder would silently start
    guessing wrong the day a block gains a field. The tag is cheap and total.
    """
    if isinstance(block, TextBlock):
        return {"kind": "text", "text": block.text}
    if isinstance(block, ImageBlock):
        return {"kind": "image", "data": block.data, "mime_type": block.mime_type}
    if isinstance(block, ThinkingBlock):
        return {"kind": "thinking", "thinking": block.thinking}
    if isinstance(block, ToolCallBlock):
        return {
            "kind": "tool_call",
            "id": block.id,
            "name": block.name,
            "arguments": encode_open(block.arguments, f"{where}.arguments"),
        }
    if isinstance(block, ToolResultBlock):
        return {
            "kind": "tool_result",
            "tool_call_id": block.tool_call_id,
            "tool_name": block.tool_name,
            "is_error": block.is_error,
            # Nested, and bounded by ToolResultBlock.PERMITTED_BLOCKS to text and image.
            # No recursion guard is needed here because that bound is enforced by the
            # block's own validate() on the way back in.
            "content": [
                encode_block(nested, f"{where}.content[{index}]")
                for index, nested in enumerate(block.content)
            ],
        }
    raise CodecError(
        f"{where} holds {type(block).__name__}, which this binding does not carry; "
        "a new content block arm needs a wire tag before it can cross a process boundary"
    )


def decode_block(payload: object, where: str) -> ContentBlock:
    body = require_mapping(payload, where)
    kind = require_string(body, "kind", where)
    if kind == "text":
        return TextBlock(text=require_string(body, "text", where))
    if kind == "image":
        return ImageBlock(
            data=require_string(body, "data", where),
            mime_type=require_string(body, "mime_type", where),
        )
    if kind == "thinking":
        return ThinkingBlock(thinking=require_string(body, "thinking", where))
    if kind == "tool_call":
        arguments = decode_open(require_mapping(body.get("arguments", {}), f"{where}.arguments"))
        return ToolCallBlock(
            id=require_string(body, "id", where),
            name=require_string(body, "name", where),
            arguments=dict(arguments),
        )
    if kind == "tool_result":
        nested = require_sequence(body.get("content", []), f"{where}.content")
        try:
            return ToolResultBlock(
                tool_call_id=require_string(body, "tool_call_id", where),
                tool_name=require_string(body, "tool_name", where),
                is_error=require_boolean(body, "is_error", where, False),
                content=[
                    decode_block(item, f"{where}.content[{index}]")
                    for index, item in enumerate(nested)
                ],
            )
        except ValueError as error:
            # ToolResultBlock.validate rejects a non-text/image nested block. Surfaced
            # rather than swallowed: the contract's anti-recursion bound is a real
            # invariant and a wire form that quietly relaxed it would let a remote
            # service hand back a structure no in-process provider could produce.
            raise CodecError(f"{where} is not a valid tool result: {error}") from error
    raise CodecError(f"{where}.kind {kind!r} is not a content block this binding carries")


def encode_message(message: Message) -> dict[str, Any]:
    """One ``Message``, losslessly for every typed field.

    ``role`` is carried as the string it is, not as an enum: the role set is open by
    construction, and an enum here would make a ``Message(role="human")`` — a case
    ``model/message.py``'s own docstring names — unsendable.
    """
    return {
        "role": message.role,
        "author": message.author,
        "content": [
            encode_block(block, f"message.content[{index}]")
            for index, block in enumerate(message.content)
        ],
        "metadata": encode_open(message.metadata, "message.metadata"),
    }


def decode_message(payload: object, where: str = "message") -> Message:
    """Rebuild a ``Message`` as a **fresh** object, on the canonical arm when there is one.

    Freshness is not incidental. The dimension requires that "results contain fresh
    ``Message`` and content-block objects", and decoding from a payload satisfies that
    unconditionally rather than as a copy step a later edit could drop — the same
    property ``load_session`` gets from going through a codec at all.
    """
    body = require_mapping(payload, where)
    role = require_string(body, "role", where)
    blocks = [
        decode_block(item, f"{where}.content[{index}]")
        for index, item in enumerate(require_sequence(body.get("content", []), f"{where}.content"))
    ]
    metadata = decode_open(require_mapping(body.get("metadata", {}), f"{where}.metadata"))
    author = optional_string(body, "author", where)

    arm = _MESSAGE_ARMS_ALL.get(role)
    try:
        if arm is None:
            return Message(role=role, content=blocks, author=author, metadata=dict(metadata))
        # The arms fix `role` as a defaulted field, so it is not passed again — an arm
        # constructed with a role argument would be rejected by its own validate() for
        # any value, including the correct one, on some construction paths.
        return arm(content=blocks, author=author, metadata=dict(metadata))
    except ValueError as error:
        # Covers MessageInvariantError (a ValueError subclass): an author that encodes a
        # role, a metadata key shadowing a modelled field, a block an arm does not
        # permit. All of these are the contract's invariants, and a remote service must
        # not be able to smuggle a message past them.
        raise CodecError(f"{where} is not a valid message: {error}") from error


