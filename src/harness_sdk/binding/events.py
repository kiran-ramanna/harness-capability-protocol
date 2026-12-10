"""Binding events: the six intervention points and what a harness reports at each.

``SPEC.md`` §2. An adapter turns a harness hook into one of these events and hands it to
:class:`~harness_sdk.binding.runtime.Binding`; the binding never sees harness-specific
types. Each event carries only what the provider calls of its point need, already in the
dimension contracts' own types.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum

from harness_sdk.binding.decisions import Decision, DecisionKind
from harness_sdk.common.resolution import HarnessReference
from harness_sdk.federation.tool_ecosystem import (
    ToolApprovalResponse,
    ToolCall,
    ToolDeclaration,
    ToolExecutionTerminal,
    ToolPolicyContext,
    ToolResultLimit,
    ValidatedToolCall,
)
from harness_sdk.substitution.control_safety import ContentArtifact
from harness_sdk.substitution.model_selection import SelectionAttempt, SelectionRequest

#: The version of ``SPEC.md`` this binding implements, recorded on every event ([V-3]).
SPEC_VERSION = "1.0-rc"


class Point(StrEnum):
    """The six intervention points of ``SPEC.md`` §2."""

    BEFORE_TOOL = "before_tool"
    AFTER_TOOL = "after_tool"
    BEFORE_MODEL = "before_model"
    AFTER_MODEL = "after_model"
    SESSION_START = "session_start"
    SESSION_RESUME = "session_resume"


class Mode(StrEnum):
    """Enforce delivers the resolved decision; shadow records it and delivers allow (§4)."""

    ENFORCE = "enforce"
    SHADOW = "shadow"


def _is_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _require_harness_decision(decision: Decision | None, *, defer_allowed: bool) -> None:
    if decision is None:
        return
    if not isinstance(decision, Decision):
        raise ValueError("harness_decision must be a Decision")
    if decision.kind is DecisionKind.DEFER and not defer_allowed:
        raise ValueError("defer is defined only at before_tool ([D-4])")


@dataclass(frozen=True, slots=True)
class SessionStart:
    """A new session begins, before its first model request.

    The harness and adapter identity are recorded with the start, as is the
    specification version (``SPEC.md`` §2, [V-3]).
    """

    harness: HarnessReference
    adapter_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.harness, HarnessReference):
            raise ValueError("SessionStart.harness must be a HarnessReference")
        if not _is_text(self.adapter_version):
            raise ValueError("SessionStart.adapter_version must be non-empty")


#: Asked on resume for each journaled side effect that has an intent and no outcome.
#: Returning ``True`` confirms the effect did not happen ([J-7]); anything else leaves it
#: indeterminate.
ConfirmNotRun = Callable[[str], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class SessionResume:
    """An interrupted session resumes. The journal is replayed first ([P-6])."""

    harness: HarnessReference
    adapter_version: str
    confirm_not_run: ConfirmNotRun | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.harness, HarnessReference):
            raise ValueError("SessionResume.harness must be a HarnessReference")
        if not _is_text(self.adapter_version):
            raise ValueError("SessionResume.adapter_version must be non-empty")


@dataclass(frozen=True, slots=True)
class BeforeTool:
    """A proposed tool call that has not run.

    ``side_effecting`` decides whether the call is journaled ([J-3]). Left as ``None`` it
    follows the declaration: anything not declared read-only is side-effecting.
    ``harness_decision`` is the harness's own verdict, if it has one; it is combined with
    the providers' decisions ([D-5]).
    """

    declaration: ToolDeclaration
    call: ToolCall
    context: ToolPolicyContext
    approval: ToolApprovalResponse | None = None
    side_effecting: bool | None = None
    harness_decision: Decision | None = None

    def __post_init__(self) -> None:
        _require_harness_decision(self.harness_decision, defer_allowed=True)

    @property
    def effectful(self) -> bool:
        if self.side_effecting is not None:
            return self.side_effecting
        return not self.declaration.effects.read_only


@dataclass(frozen=True, slots=True)
class AfterTool:
    """A tool has run and its result has not reached the model.

    A deny or rewrite here changes only what the model sees ([P-4]).
    """

    declaration: ToolDeclaration
    call: ValidatedToolCall
    terminal: ToolExecutionTerminal
    limit: ToolResultLimit
    harness_decision: Decision | None = None

    def __post_init__(self) -> None:
        _require_harness_decision(self.harness_decision, defer_allowed=False)


@dataclass(frozen=True, slots=True)
class BeforeModel:
    """A model request has been assembled and not sent.

    ``artifact`` is the content to be sent, evaluated at ``MODEL_INPUT`` ([M-4]).
    ``selection`` asks model selection for a target; leave it ``None`` when the harness
    chooses the model itself.
    """

    artifact: ContentArtifact
    selection: SelectionRequest | None = None
    harness_decision: Decision | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.artifact, ContentArtifact):
            raise ValueError("BeforeModel.artifact must be a ContentArtifact")
        _require_harness_decision(self.harness_decision, defer_allowed=False)


@dataclass(frozen=True, slots=True)
class AfterModel:
    """A model response has arrived and has not been acted on.

    ``artifact`` is the response, evaluated at ``MODEL_OUTPUT`` ([M-4]). ``attempt``
    reports how the call went to model selection, so later selection can react ([M-3]).
    """

    artifact: ContentArtifact
    attempt: SelectionAttempt | None = None
    harness_decision: Decision | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.artifact, ContentArtifact):
            raise ValueError("AfterModel.artifact must be a ContentArtifact")
        _require_harness_decision(self.harness_decision, defer_allowed=False)


Event = SessionStart | SessionResume | BeforeTool | AfterTool | BeforeModel | AfterModel


__all__ = [
    "SPEC_VERSION",
    "AfterModel",
    "AfterTool",
    "BeforeModel",
    "BeforeTool",
    "ConfirmNotRun",
    "Event",
    "Mode",
    "Point",
    "SessionResume",
    "SessionStart",
]
