"""Map each harness's native tool-hook payload to one harness-neutral tool event.

A harness adapter forwards its hook payload unchanged, as ``{"harness", "event",
"payload"}``; this module is the only place that knows each harness's field names. The
decision service turns a :class:`ToolEvent` into a binding ``BeforeTool`` or ``AfterTool``,
and a :class:`ModelInputEvent` (a harness's model-request hook) into a ``BeforeModel``.

A payload that cannot be mapped raises :class:`EventError`. The service answers that with
a deny, so a renamed field fails closed instead of letting a call through unchecked.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum


class Phase(StrEnum):
    """Whether the call is proposed (``before``) or has run (``after``)."""

    BEFORE = "before"
    AFTER = "after"


class CallStatus(StrEnum):
    """How a call ended, as the harness reported it. ``BLOCKED`` means it never ran."""

    COMPLETED = "completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class EventError(ValueError):
    """The payload is not a tool event this module can read."""


@dataclass(frozen=True, slots=True)
class ToolEvent:
    """One tool call at one phase, in harness-neutral form."""

    harness: str
    event: str
    phase: Phase
    tool_name: str
    call_id: str
    arguments: Mapping[str, object] = field(default_factory=dict)
    status: CallStatus = CallStatus.COMPLETED
    output: str = ""

    @property
    def ran(self) -> bool:
        """Whether the call ran, so its ``after_tool`` is owed to the binding."""
        return self.phase is Phase.AFTER and self.status is not CallStatus.BLOCKED


@dataclass(frozen=True, slots=True)
class HookFields:
    """Where one harness keeps the tool name, call id, arguments and result."""

    tool: str
    call_id: str
    arguments: str
    output: str
    error: str = ""
    status: str = ""


#: Native hook names per harness, and the phase each one reports.
HOOK_EVENTS: Mapping[str, Mapping[str, Phase]] = {
    "openclaw": {
        "before_tool_call": Phase.BEFORE,
        "after_tool_call": Phase.AFTER,
    },
    "hermes": {
        "pre_tool_call": Phase.BEFORE,
        "post_tool_call": Phase.AFTER,
        "transform_tool_result": Phase.AFTER,
    },
    "codex": {"PreToolUse": Phase.BEFORE, "PostToolUse": Phase.AFTER},
    "gemini": {"BeforeTool": Phase.BEFORE, "AfterTool": Phase.AFTER},
    "opencode": {"tool.execute.before": Phase.BEFORE, "tool.execute.after": Phase.AFTER},
    "strands": {"BeforeToolCall": Phase.BEFORE, "AfterToolCall": Phase.AFTER},
    "langgraph": {"before_tool": Phase.BEFORE, "after_tool": Phase.AFTER},
    "mini_swe_agent": {"before_execute": Phase.BEFORE, "after_execute": Phase.AFTER},
    "crush": {
        "PreToolUse": Phase.BEFORE,
        "PostToolUse": Phase.AFTER,
        "PostToolUseFailure": Phase.AFTER,
    },
}


@dataclass(frozen=True, slots=True)
class ModelHookFields:
    """Where one harness's model-request hook keeps the new user input and the turn id."""

    text: str
    turn_id: str = ""
    session_id: str = ""


#: Native hooks that report a model request about to be sent, per harness. The service
#: delivers them to the binding as ``before_model``. Hermes's ``pre_llm_call`` cannot block
#: or replace the request, so on Hermes that delivery is observe-only.
MODEL_HOOK_EVENTS: Mapping[str, Mapping[str, ModelHookFields]] = {
    "hermes": {
        "pre_llm_call": ModelHookFields(
            text="user_message", turn_id="turn_id", session_id="session_id"
        ),
    },
}


@dataclass(frozen=True, slots=True)
class ModelInputEvent:
    """One model request's new user input, in harness-neutral form."""

    harness: str
    event: str
    artifact_id: str
    text: str


#: Payload field names per harness.
HOOK_FIELDS: Mapping[str, HookFields] = {
    "openclaw": HookFields(
        tool="toolName", call_id="toolCallId", arguments="params", output="result", error="error"
    ),
    "hermes": HookFields(
        tool="tool_name",
        call_id="tool_call_id",
        arguments="args",
        output="result",
        error="error_message",
        status="status",
    ),
    "codex": HookFields(
        tool="tool_name", call_id="tool_use_id", arguments="tool_input", output="tool_response"
    ),
    # Gemini CLI's payload has no call id; its hook adds ``tool_call_id`` (see the adapter).
    "gemini": HookFields(
        tool="tool_name", call_id="tool_call_id", arguments="tool_input", output="tool_response"
    ),
    "opencode": HookFields(tool="tool", call_id="callID", arguments="args", output="output"),
    "strands": HookFields(tool="tool", call_id="toolUseId", arguments="input", output="result"),
    "langgraph": HookFields(tool="name", call_id="id", arguments="args", output="content"),
    "mini_swe_agent": HookFields(
        tool="tool", call_id="tool_call_id", arguments="args", output="output"
    ),
    "crush": HookFields(
        tool="tool_name",
        call_id="tool_use_id",
        arguments="tool_input",
        output="tool_response",
        error="error",
    ),
}

_STATUS_WORDS: Mapping[str, CallStatus] = {
    "ok": CallStatus.COMPLETED,
    "success": CallStatus.COMPLETED,
    "completed": CallStatus.COMPLETED,
    "error": CallStatus.FAILED,
    "failed": CallStatus.FAILED,
    "blocked": CallStatus.BLOCKED,
    "denied": CallStatus.BLOCKED,
    "cancelled": CallStatus.CANCELLED,
    "canceled": CallStatus.CANCELLED,
    "timeout": CallStatus.TIMED_OUT,
    "timed_out": CallStatus.TIMED_OUT,
}

#: Longest tool output carried into an event; the rest is cut.
MAX_OUTPUT_CHARS = 200_000


def output_text(value: object) -> str:
    """Flatten a native tool result into text: a string, text blocks, or JSON.

    A result object whose ``llmContent`` is a string (Gemini CLI) is that string."""
    if value is None:
        return ""
    if isinstance(value, Mapping) and isinstance(value.get("llmContent"), str):
        text = str(value["llmContent"])
    elif isinstance(value, str):
        text = value
    else:
        blocks = value.get("content") if isinstance(value, Mapping) else None
        texts = (
            [b["text"] for b in blocks if isinstance(b, Mapping) and isinstance(b.get("text"), str)]
            if isinstance(blocks, list)
            else []
        )
        text = "\n".join(texts) if texts else json.dumps(value, default=str, sort_keys=True)
    return text[:MAX_OUTPUT_CHARS]


def _status(fields: HookFields, payload: Mapping[str, object]) -> CallStatus:
    if fields.status:
        word = payload.get(fields.status)
        if word is None or word == "":
            return CallStatus.COMPLETED
        if not isinstance(word, str) or word.lower() not in _STATUS_WORDS:
            raise EventError(f"unknown call status {word!r}")
        return _STATUS_WORDS[word.lower()]
    if fields.error and payload.get(fields.error):
        return CallStatus.FAILED
    return CallStatus.COMPLETED


def map_event(harness: str, event: str, payload: object) -> ToolEvent:
    """Read one native hook payload. Raises :class:`EventError` on anything unexpected."""
    phases = HOOK_EVENTS.get(harness)
    if phases is None:
        raise EventError(f"unknown harness {harness!r}")
    phase = phases.get(event)
    if phase is None:
        raise EventError(f"{harness} has no tool hook named {event!r}")
    if not isinstance(payload, Mapping):
        raise EventError("payload must be a JSON object")
    fields = HOOK_FIELDS[harness]
    tool = payload.get(fields.tool)
    if not isinstance(tool, str) or not tool:
        raise EventError("payload has no tool name")
    call_id = payload.get(fields.call_id)
    if not isinstance(call_id, str) or not call_id:
        raise EventError("payload has no call id")
    arguments = payload.get(fields.arguments)
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        raise EventError("tool arguments must be a JSON object")
    if phase is Phase.BEFORE:
        return ToolEvent(harness, event, phase, tool, call_id, dict(arguments))
    status = _status(fields, payload)
    output = output_text(payload.get(fields.output))
    if status is CallStatus.FAILED and not output and fields.error:
        output = output_text(payload.get(fields.error))
    return ToolEvent(harness, event, phase, tool, call_id, dict(arguments), status, output)


def is_model_hook(harness: object, event: object) -> bool:
    """Whether ``event`` is ``harness``'s model-request hook (see :data:`MODEL_HOOK_EVENTS`)."""
    hooks = MODEL_HOOK_EVENTS.get(harness) if isinstance(harness, str) else None
    return hooks is not None and isinstance(event, str) and event in hooks


def map_model_input(harness: str, event: str, payload: object) -> ModelInputEvent:
    """Read one model-request hook payload. Raises :class:`EventError` on anything unexpected.

    The artifact id is ``<harness>:<session>:<turn>`` from the payload (``-`` for a missing
    part). A user input that is not a string (a list of content parts, say) is carried as
    JSON; a missing one is empty."""
    fields = MODEL_HOOK_EVENTS.get(harness, {}).get(event)
    if fields is None:
        raise EventError(f"{harness} has no model hook named {event!r}")
    if not isinstance(payload, Mapping):
        raise EventError("payload must be a JSON object")
    value = payload.get(fields.text)
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, default=str, sort_keys=True)
    parts = [harness]
    for name in (fields.session_id, fields.turn_id):
        part = payload.get(name) if name else None
        parts.append(str(part) if part not in (None, "") else "-")
    return ModelInputEvent(harness, event, ":".join(parts), text[:MAX_OUTPUT_CHARS])


__all__ = [
    "HOOK_EVENTS",
    "HOOK_FIELDS",
    "MAX_OUTPUT_CHARS",
    "MODEL_HOOK_EVENTS",
    "CallStatus",
    "EventError",
    "HookFields",
    "ModelHookFields",
    "ModelInputEvent",
    "Phase",
    "ToolEvent",
    "is_model_hook",
    "map_event",
    "map_model_input",
    "output_text",
]
