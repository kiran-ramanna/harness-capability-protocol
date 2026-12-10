"""The binding runtime: resolve providers, decide at each point, deliver, record, journal.

``SPEC.md`` §2 to §6. One :class:`Binding` serves one session. For every event it

1. resolves each dimension it needs through a :class:`PluginResolver`, on the run path,
   and instantiates through the host's factory once per ``Resolution.instance_key``;
2. calls the providers of the point (§2) under their declared failure semantics (§4);
3. combines their decisions with the harness's own, if any ([D-5]);
4. delivers the resolved decision in enforce mode, or allow in shadow mode (§4);
5. journals side-effecting tool calls before they run and after they return ([J-3]);
6. records the event as one observation ([R-9], [F-7], [V-3]).

It contains no harness-specific code; adapters turn harness hooks into events.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Generic, TypeVar, cast

from harness_sdk.binding.decisions import (
    Decision,
    DecisionKind,
    ProviderFailure,
    combine,
)
from harness_sdk.binding.events import (
    SPEC_VERSION,
    AfterModel,
    AfterTool,
    BeforeModel,
    BeforeTool,
    Mode,
    Point,
    SessionResume,
    SessionStart,
)
from harness_sdk.binding.journal import (
    INTENT,
    JOURNAL_TABLE,
    JournalState,
    intent_entry,
    journal_unit,
    outcome_entry,
    replay,
    resolution_entry,
)
from harness_sdk.common.failure import (
    DEFAULT_FAILURE_POLICY,
    FailureMode,
    FailurePolicy,
    ProviderFault,
    declared_failure_policy,
)
from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.common.resolution import (
    Dimension,
    HarnessReference,
    InterfaceVersion,
    PluginResolver,
    ProviderInstanceKey,
    Resolution,
    ResolutionError,
    ResolutionRequest,
)
from harness_sdk.common.rewrite import RewriteMode, to_replacement
from harness_sdk.federation.tool_ecosystem import (
    ToolArgumentValidationError,
    ToolAuthorization,
    ToolCallValidationRequest,
    ToolPolicyDecision,
    ToolPolicyDisposition,
    ToolPolicyRequest,
    ToolResultProjection,
    ToolResultProjectionRequest,
    ValidatedToolCall,
)
from harness_sdk.model import TextBlock, ToolResultBlock
from harness_sdk.substitution.control_safety import (
    ContentArtifact,
    ContentBoundary,
    ContentDecision,
    ContentDisposition,
    ContentEvaluationRequest,
    ControlContext,
    ControlScopeKind,
    content_decision_on_failure,
)
from harness_sdk.substitution.durable_storage import journal_key
from harness_sdk.substitution.model_selection import (
    ModelSelectionError,
    SelectionDecision,
)
from harness_sdk.substitution.observability import (
    EventObservation,
    Observation,
    ObservationAttribute,
    ObservationBatch,
    ObservationScope,
    PublicationReceipt,
    PublicationStatus,
)

#: Builds a provider for a resolution. Called once per ``Resolution.instance_key``.
ProviderFactory = Callable[[Resolution], object]

#: The deadline applied to a provider that declares no ``timeout_ms``.
DEFAULT_TIMEOUT_MS = 5000

DEFAULT_DIMENSIONS = frozenset(
    {
        Dimension.CONTROL_SAFETY,
        Dimension.DURABLE_STORAGE,
        Dimension.MODEL_SELECTION,
        Dimension.OBSERVABILITY,
        Dimension.TOOL_ECOSYSTEM,
    }
)

_TOOL_POLICY_OPERATIONS = frozenset({"validate_tool_call", "authorize_tool_call"})
_TOOL_PROJECTION_OPERATIONS = frozenset({"project_tool_result"})
_CONTENT_OPERATIONS = frozenset({"evaluate_content"})
_SELECT_OPERATIONS = frozenset({"select_model"})
_REPORT_OPERATIONS = frozenset({"report_outcome"})
_STORAGE_OPERATIONS = frozenset({"open_unit", "load_all", "put_record", "close_unit"})
_RECORD_OPERATIONS = frozenset({"publish"})

R = TypeVar("R")


def _has_session(identity: object) -> bool:
    return isinstance(identity, ExecutionIdentity) and bool(identity.session_id)


class _State(StrEnum):
    NEW = "new"
    OPEN = "open"
    CLOSED = "closed"


class _InvalidAnswer(Exception):
    """A provider answered with something that is not a valid decision (§4)."""


@dataclass(slots=True)
class _Answer:
    value: Any = None
    failure: ProviderFailure | None = None
    policy: FailurePolicy = DEFAULT_FAILURE_POLICY
    refused: BaseException | None = None


@dataclass(frozen=True, slots=True)
class Outcome:
    """What the binding decided for one event, and what it delivered.

    ``decision`` is the resolved decision; ``delivered`` is what the harness must act on,
    which differs only in shadow mode. ``failures`` lists every provider failure that
    produced or changed the decision ([F-5], [F-7]). ``recorded`` says whether the
    observation for the event was accepted. When the delivered decision does not proceed,
    ``arguments``, ``authorization``, ``projection``, ``content`` and ``selection`` are
    ``None``: the harness gets nothing to forward.
    """

    point: Point
    mode: Mode
    decision: Decision
    delivered: Decision
    mandatory: bool
    sequence: int
    failures: tuple[ProviderFailure, ...] = ()
    recorded: bool = False
    arguments: Mapping[str, object] | None = None
    authorization: ToolAuthorization | None = None
    projection: ToolResultProjection | None = None
    content: ContentArtifact | None = None
    selection: SelectionDecision | None = None
    indeterminate: tuple[str, ...] = ()

    @property
    def shadow(self) -> bool:
        return self.mode is Mode.SHADOW

    @property
    def failed(self) -> bool:
        return bool(self.failures)

    @property
    def proceeds(self) -> bool:
        return self.delivered.proceeds

    @property
    def side_effect_prevented(self) -> bool:
        """True only for a ``before_tool`` that did not proceed.

        A deny at ``after_tool`` changes what the model sees and nothing else, so it is
        never reported as having prevented the side effect ([P-4]).
        """
        return self.point is Point.BEFORE_TOOL and not self.delivered.proceeds


@dataclass(frozen=True, slots=True)
class ToolRun(Generic[R]):
    """The result of :meth:`Binding.run_tool`: the decision, and the tool's result if it ran."""

    outcome: Outcome
    ran: bool
    result: R | None = None
    journaled: bool = True


def _projection_text(projection: ToolResultProjection) -> str:
    parts: list[str] = []
    for block in projection.message.content:
        if isinstance(block, ToolResultBlock):
            parts.extend(item.text for item in block.content if isinstance(item, TextBlock))
        elif isinstance(block, TextBlock):
            parts.append(block.text)
    return "\n".join(parts)


def _from_content(decision: object) -> Decision:
    if not isinstance(decision, ContentDecision):
        raise _InvalidAnswer("not a ContentDecision")
    if decision.disposition is ContentDisposition.ALLOW:
        return Decision.allow("content_allowed")
    if decision.disposition is ContentDisposition.BLOCK:
        return Decision.deny(
            "content_blocked",
            public_message=decision.public_message,
            internal_reason=decision.internal_reason,
        )
    if decision.replacement is None:
        raise _InvalidAnswer("a replace decision without a replacement")
    return Decision.rewrite(decision.replacement, "content_replaced")


def _from_tool_policy(
    decision: object, validated: ValidatedToolCall
) -> tuple[Decision, ToolAuthorization | None]:
    if not isinstance(decision, ToolPolicyDecision):
        raise _InvalidAnswer("not a ToolPolicyDecision")
    disposition = decision.disposition
    if disposition is ToolPolicyDisposition.DENY:
        return Decision.deny("tool_denied", internal_reason=decision.reason), None
    if disposition is ToolPolicyDisposition.REQUIRE_APPROVAL:
        return (
            Decision.defer("approval_required", approval_request=decision.approval_request),
            None,
        )
    if disposition is ToolPolicyDisposition.DEFER:
        return Decision.defer("tool_deferred", retry_after_ms=decision.retry_after_ms), None
    authorization = decision.authorization
    call = validated.call
    if authorization is None or (
        authorization.invocation_id,
        authorization.tool_id,
        authorization.tool_name,
        authorization.catalog_revision,
    ) != (call.invocation_id, call.tool_id, call.tool_name, call.catalog_revision):
        # [P-2]: an allow that is not bound to this call authorizes nothing.
        raise _InvalidAnswer("authorization is not bound to the call")
    if dict(authorization.effective_arguments) != dict(validated.normalized_arguments):
        replacement = to_replacement(
            validated.normalized_arguments,
            authorization.effective_arguments,
            RewriteMode.REPLACE,
        )
        return Decision.rewrite(replacement, "arguments_rewritten"), authorization
    return Decision.allow("tool_allowed"), authorization


class Binding:
    """Binds one session's events to the providers that decide on them.

    ``resolver`` and ``factory`` are the host's: the binding resolves each dimension per
    event and keeps one provider per ``Resolution.instance_key``. ``dimensions`` lists the
    dimensions this deployment binds; observability is always required, because every
    event is recorded ([R-9]). A point is mandatory unless listed in ``non_mandatory``;
    declared fail-open is honoured only off a mandatory point ([F-3]). ``point_modes``
    overrides ``mode`` per point. ``after_tool_boundary`` is the content boundary a tool
    result is evaluated at; it defaults to ``MODEL_INPUT`` because the result is about to
    reach the model.
    """

    def __init__(
        self,
        resolver: PluginResolver,
        factory: ProviderFactory,
        *,
        identity: ExecutionIdentity,
        dimensions: Iterable[Dimension] = DEFAULT_DIMENSIONS,
        mode: Mode = Mode.ENFORCE,
        point_modes: Mapping[Point, Mode] | None = None,
        non_mandatory: Iterable[Point] = (),
        default_timeout_ms: int = DEFAULT_TIMEOUT_MS,
        after_tool_boundary: ContentBoundary = ContentBoundary.MODEL_INPUT,
        host_interface_version: InterfaceVersion | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not _has_session(identity):
            raise ValueError("a binding serves one session: identity needs a session_id")
        self._dimensions = frozenset(dimensions) | {Dimension.OBSERVABILITY}
        if not isinstance(mode, Mode):
            raise ValueError("mode must be a Mode")
        if type(default_timeout_ms) is not int or default_timeout_ms <= 0:
            raise ValueError("default_timeout_ms must be a positive integer")
        self._resolver = resolver
        self._factory = factory
        self._identity = identity
        self._mode = mode
        self._point_modes = dict(point_modes or {})
        self._non_mandatory = frozenset(non_mandatory)
        self._default_timeout_ms = default_timeout_ms
        self._after_tool_boundary = after_tool_boundary
        self._host_version = host_interface_version or InterfaceVersion(1, 0)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._monotonic = monotonic
        self._instances: dict[ProviderInstanceKey, object] = {}
        self._state = _State.NEW
        self._journal = JournalState()
        self._journal_handle: str | None = None
        self._journal_lock = asyncio.Lock()
        self._in_flight: set[str] = set()
        session_id = cast(str, identity.session_id)
        self._unit = journal_unit(session_id)
        self._prefix = f"binding-{uuid.uuid4().hex[:16]}"
        self._execution_id = (
            "session-" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:16]
        )
        self._sequence = 0
        self._harness: HarnessReference | None = None
        self._adapter_version: str | None = None

    # -- read-only state ---------------------------------------------------------------

    @property
    def is_open(self) -> bool:
        """Whether a session start or resume has been delivered as allow."""
        return self._state is _State.OPEN

    @property
    def indeterminate(self) -> tuple[str, ...]:
        """Journaled side effects with an intent and no outcome or resolution ([J-7])."""
        return self._journal.pending

    def mode_for(self, point: Point) -> Mode:
        return self._point_modes.get(point, self._mode)

    def is_mandatory(self, point: Point) -> bool:
        return point not in self._non_mandatory

    # -- the six points ----------------------------------------------------------------

    async def session_start(self, event: SessionStart) -> Outcome:
        """Open the session's journal; a journal that already holds entries is a resume."""
        point = Point.SESSION_START
        failures: list[ProviderFailure] = []
        decisions: list[Decision] = []
        self._harness, self._adapter_version = event.harness, event.adapter_version
        loaded: JournalState | None = None
        if self._state is not _State.NEW:
            decisions.append(Decision.deny("session_already_open"))
        else:
            opened, state = await self._open_journal(point, failures)
            decisions.append(opened)
            if state is not None and state.next_sequence > 0:
                # A start never takes over a journal it did not write: that is a resume.
                decisions.append(Decision.deny("journal_not_empty"))
            else:
                loaded = state
        return await self._open_session(point, decisions, failures, (), loaded)

    async def session_resume(self, event: SessionResume) -> Outcome:
        """Replay the journal before anything else is delivered ([P-6], [J-4], [J-7])."""
        point = Point.SESSION_RESUME
        failures: list[ProviderFailure] = []
        decisions: list[Decision] = []
        self._harness, self._adapter_version = event.harness, event.adapter_version
        indeterminate: tuple[str, ...] = ()
        loaded: JournalState | None = None
        if self._state is not _State.NEW:
            decisions.append(Decision.deny("session_already_open"))
        else:
            opened, state = await self._open_journal(point, failures)
            decisions.append(opened)
            if state is not None:
                loaded = self._journal = state
                for invocation in state.pending:
                    if event.confirm_not_run is None:
                        continue
                    try:
                        confirmed = await event.confirm_not_run(invocation)
                    except Exception:
                        confirmed = False
                    if confirmed is True:
                        written = await self._append(resolution_entry(invocation), point, failures)
                        if written is not None:
                            decisions.append(written)
                indeterminate = self._journal.pending
        return await self._open_session(point, decisions, failures, indeterminate, loaded)

    async def before_tool(self, event: BeforeTool) -> Outcome:
        """Decide on a proposed tool call before it runs ([P-1], [P-2], [D-4], [J-3]).

        The invocation id is reserved before the first await and stays reserved until the
        call's outcome is known: a concurrent proposal of the same id is denied
        (``invocation_in_flight``), so one id never runs twice. The reservation ends here
        when the call does not proceed, otherwise at ``after_tool`` or when
        :meth:`run_tool` finishes.
        """
        invocation = event.call.invocation_id
        if self._state is not _State.OPEN or invocation in self._in_flight:
            return await self._decide_tool(event, reserved=False)
        self._in_flight.add(invocation)
        try:
            outcome = await self._decide_tool(event, reserved=True)
        except BaseException:
            self._in_flight.discard(invocation)
            raise
        if not outcome.proceeds:
            self._in_flight.discard(invocation)
        return outcome

    async def _decide_tool(self, event: BeforeTool, *, reserved: bool) -> Outcome:
        point = Point.BEFORE_TOOL
        failures: list[ProviderFailure] = []
        decisions: list[Decision] = []
        validated: ValidatedToolCall | None = None
        authorization: ToolAuthorization | None = None
        invocation = event.call.invocation_id
        if self._state is not _State.OPEN:
            decisions.append(Decision.deny("session_not_open"))
        elif not reserved:
            decisions.append(Decision.deny("invocation_in_flight"))
        elif not self._journal.may_run(invocation):
            reason = (
                "indeterminate_side_effect"
                if invocation in self._journal.pending
                else "already_journaled"
            )
            decisions.append(Decision.deny(reason))
        elif Dimension.TOOL_ECOSYSTEM in self._dimensions:
            validation = ToolCallValidationRequest(declaration=event.declaration, call=event.call)
            answer = await self._invoke(
                Dimension.TOOL_ECOSYSTEM,
                _TOOL_POLICY_OPERATIONS,
                "validate_tool_call",
                lambda provider: provider.validate_tool_call(validation),
                refusals=(ToolArgumentValidationError,),
            )
            if answer.refused is not None:
                decisions.append(Decision.deny("invalid_arguments"))
            elif answer.failure is None and not (
                isinstance(answer.value, ValidatedToolCall)
                and answer.value.call.invocation_id == invocation
            ):
                answer.failure = ProviderFailure(
                    Dimension.TOOL_ECOSYSTEM,
                    "validate_tool_call",
                    ProviderFault.ERROR,
                    "invalid_answer",
                )
            if answer.failure is not None:
                decisions.append(self._failure_decision(answer, point, failures))
            elif answer.refused is None:
                validated = answer.value
        if validated is not None:
            policy_request = ToolPolicyRequest(
                declaration=event.declaration,
                call=validated,
                context=event.context,
                approval=event.approval,
            )
            answer = await self._invoke(
                Dimension.TOOL_ECOSYSTEM,
                _TOOL_POLICY_OPERATIONS,
                "authorize_tool_call",
                lambda provider: provider.authorize_tool_call(policy_request),
            )
            if answer.failure is None:
                try:
                    decision, authorization = _from_tool_policy(answer.value, validated)
                    decisions.append(decision)
                except _InvalidAnswer as invalid:
                    answer.failure = ProviderFailure(
                        Dimension.TOOL_ECOSYSTEM,
                        "authorize_tool_call",
                        ProviderFault.ERROR,
                        str(invalid),
                    )
            if answer.failure is not None:
                decisions.append(self._failure_decision(answer, point, failures))
        if event.harness_decision is not None:
            decisions.append(event.harness_decision)
        resolved = combine(decisions)
        delivered = self._deliver(point, resolved)
        intent_written = False
        if (
            delivered.proceeds
            and event.effectful
            and self._state is _State.OPEN
            and self._journal_handle is not None
        ):
            written = await self._append(intent_entry(event.call), point, failures)
            intent_written = written is None
            if written is not None:
                resolved = combine((resolved, written))
                delivered = self._deliver(point, resolved)
        if delivered.kind is DecisionKind.REWRITE:
            arguments = cast(Mapping[str, object], delivered.replacement)
        elif validated is not None:
            arguments = MappingProxyType(dict(validated.normalized_arguments))
        else:
            arguments = MappingProxyType(dict(event.call.arguments))
        outcome = await self._conclude(
            point,
            resolved,
            failures,
            extra={"binding.tool": event.call.tool_name},
            arguments=arguments,
            authorization=authorization,
        )
        if intent_written and not outcome.proceeds:
            # The record failed after the intent was written: the call will not run, and
            # the journal says so rather than leaving it indeterminate.
            await self._append(resolution_entry(invocation), point, [])
        return outcome

    async def after_tool(self, event: AfterTool) -> Outcome:
        """Decide what the model sees of a tool result. The tool has already run ([P-4])."""
        try:
            return await self._after_tool(event)
        finally:
            self._in_flight.discard(event.call.call.invocation_id)

    async def _after_tool(self, event: AfterTool) -> Outcome:
        point = Point.AFTER_TOOL
        failures: list[ProviderFailure] = []
        decisions: list[Decision] = []
        projection: ToolResultProjection | None = None
        content: ContentArtifact | None = None
        invocation = event.call.call.invocation_id
        if self._state is not _State.OPEN:
            decisions.append(Decision.deny("session_not_open"))
        else:
            if self._awaits_outcome(invocation):
                written = await self._append(
                    outcome_entry(invocation, event.terminal.disposition.value), point, failures
                )
                if written is not None:
                    decisions.append(written)
            if Dimension.TOOL_ECOSYSTEM in self._dimensions:
                request = ToolResultProjectionRequest(
                    declaration=event.declaration,
                    call=event.call,
                    terminal=event.terminal,
                    limit=event.limit,
                )
                answer = await self._invoke(
                    Dimension.TOOL_ECOSYSTEM,
                    _TOOL_PROJECTION_OPERATIONS,
                    "project_tool_result",
                    lambda provider: provider.project_tool_result(request),
                )
                if answer.failure is None and not (
                    isinstance(answer.value, ToolResultProjection)
                    and answer.value.invocation_id == invocation
                ):
                    answer.failure = ProviderFailure(
                        Dimension.TOOL_ECOSYSTEM,
                        "project_tool_result",
                        ProviderFault.ERROR,
                        "invalid_answer",
                    )
                if answer.failure is not None:
                    decisions.append(self._failure_decision(answer, point, failures))
                else:
                    projection = answer.value
            if projection is not None:
                content = ContentArtifact(
                    artifact_id=f"{self._prefix}.{self._sequence}.result",
                    text=_projection_text(projection),
                )
                evaluated = await self._evaluate(
                    point, self._after_tool_boundary, content, failures
                )
                if evaluated is not None:
                    decisions.append(evaluated)
        if event.harness_decision is not None:
            decisions.append(event.harness_decision)
        resolved = combine(decisions)
        delivered = self._deliver(point, resolved)
        if delivered.kind is DecisionKind.REWRITE and isinstance(
            delivered.replacement, ContentArtifact
        ):
            content = delivered.replacement
        return await self._conclude(
            point,
            resolved,
            failures,
            extra={"binding.tool": event.declaration.name},
            projection=projection,
            content=content,
        )

    async def before_model(self, event: BeforeModel) -> Outcome:
        """Evaluate a model request at ``MODEL_INPUT``, then select its model ([M-4])."""
        point = Point.BEFORE_MODEL
        failures: list[ProviderFailure] = []
        decisions: list[Decision] = []
        selection: SelectionDecision | None = None
        if self._state is not _State.OPEN:
            decisions.append(Decision.deny("session_not_open"))
        else:
            evaluated = await self._evaluate(
                point, ContentBoundary.MODEL_INPUT, event.artifact, failures
            )
            if evaluated is not None:
                decisions.append(evaluated)
            selection_request = event.selection
            if selection_request is not None and Dimension.MODEL_SELECTION in self._dimensions:
                answer = await self._invoke(
                    Dimension.MODEL_SELECTION,
                    _SELECT_OPERATIONS,
                    "select_model",
                    lambda provider: provider.select_model(selection_request),
                    refusals=(ModelSelectionError,),
                )
                if answer.refused is not None:
                    # [M-2]: a typed failure is reported, never replaced by another model.
                    decisions.append(
                        Decision.deny("no_model", internal_reason=type(answer.refused).__name__)
                    )
                elif answer.failure is None and not isinstance(answer.value, SelectionDecision):
                    answer.failure = ProviderFailure(
                        Dimension.MODEL_SELECTION,
                        "select_model",
                        ProviderFault.ERROR,
                        "invalid_answer",
                    )
                if answer.failure is not None:
                    decisions.append(self._failure_decision(answer, point, failures))
                elif answer.refused is None:
                    selection = answer.value
        return await self._finish_content_point(
            point, event.artifact, event.harness_decision, decisions, failures, selection
        )

    async def after_model(self, event: AfterModel) -> Outcome:
        """Evaluate a model response at ``MODEL_OUTPUT``, then report the attempt ([M-4])."""
        point = Point.AFTER_MODEL
        failures: list[ProviderFailure] = []
        decisions: list[Decision] = []
        if self._state is not _State.OPEN:
            decisions.append(Decision.deny("session_not_open"))
        else:
            evaluated = await self._evaluate(
                point, ContentBoundary.MODEL_OUTPUT, event.artifact, failures
            )
            if evaluated is not None:
                decisions.append(evaluated)
            attempt = event.attempt
            if attempt is not None and Dimension.MODEL_SELECTION in self._dimensions:
                answer = await self._invoke(
                    Dimension.MODEL_SELECTION,
                    _REPORT_OPERATIONS,
                    "report_outcome",
                    lambda provider: provider.report_outcome(attempt),
                    refusals=(ModelSelectionError,),
                )
                if answer.refused is not None:
                    decisions.append(
                        Decision.deny(
                            "outcome_rejected", internal_reason=type(answer.refused).__name__
                        )
                    )
                elif answer.failure is not None:
                    decisions.append(self._failure_decision(answer, point, failures))
        return await self._finish_content_point(
            point, event.artifact, event.harness_decision, decisions, failures, None
        )

    # -- running a tool in process -----------------------------------------------------

    async def run_tool(
        self,
        event: BeforeTool,
        execute: Callable[[Mapping[str, object]], Awaitable[R]],
    ) -> ToolRun[R]:
        """Deliver ``before_tool`` and run the tool only on allow or rewrite ([P-1]).

        For a harness that runs tools in process. The intent entry is written by
        :meth:`before_tool`, before ``execute`` is called; the outcome entry is written
        when ``execute`` returns or raises ([J-3]). The tool runs with the delivered
        arguments, which are the replacement on a rewrite.
        """
        outcome = await self.before_tool(event)
        if not outcome.proceeds:
            return ToolRun(outcome=outcome, ran=False)
        assert outcome.arguments is not None
        invocation = event.call.invocation_id
        try:
            result = await execute(outcome.arguments)
        except BaseException:
            await self.journal_tool_outcome(invocation, "raised")
            raise
        journaled = await self.journal_tool_outcome(invocation, "completed")
        return ToolRun(outcome=outcome, ran=True, result=result, journaled=journaled)

    async def journal_tool_outcome(self, invocation_id: str, status: str) -> bool:
        """Write the outcome entry of a journaled call; true when nothing is left pending.

        This also ends the call's in-flight reservation.
        """
        try:
            if not self._awaits_outcome(invocation_id):
                return True
            failures: list[ProviderFailure] = []
            await self._append(outcome_entry(invocation_id, status), Point.AFTER_TOOL, failures)
            return not failures
        finally:
            self._in_flight.discard(invocation_id)

    async def close(self) -> None:
        """Close the journal unit. Later events are denied as outside a session."""
        handle, self._journal_handle = self._journal_handle, None
        self._state = _State.CLOSED
        if handle is not None:
            await self._invoke(
                Dimension.DURABLE_STORAGE,
                _STORAGE_OPERATIONS,
                "close_unit",
                lambda provider: provider.close_unit(handle),
            )

    # -- providers and failure semantics -----------------------------------------------

    def _provider(self, dimension: Dimension, operations: frozenset[str]) -> object:
        resolution = self._resolver.resolve(
            ResolutionRequest(
                dimension=dimension,
                identity=self._identity,
                required_operations=operations,
                host_interface_version=self._host_version,
            )
        )
        key = resolution.instance_key
        if key not in self._instances:
            self._instances[key] = self._factory(resolution)
        return self._instances[key]

    async def _invoke(
        self,
        dimension: Dimension,
        operations: frozenset[str],
        operation: str,
        call: Callable[[Any], object],
        *,
        refusals: tuple[type[BaseException], ...] = (),
    ) -> _Answer:
        """Call one provider operation under its declared deadline (§4).

        A raise is an error. Not answering within the deadline is a timeout; for a
        synchronous operation, which cannot be interrupted, an answer that arrives after
        the deadline is a timeout too. ``refusals`` are typed outcomes of the contract,
        not failures. A provider that cannot be resolved, or whose failure declaration is
        malformed ([F-4]), fails as an error under the fail-closed default.
        """
        try:
            provider = self._provider(dimension, operations)
        except ResolutionError as error:
            failure = ProviderFailure(
                dimension, "resolve", ProviderFault.ERROR, error.failure.value
            )
            return _Answer(failure=failure)
        except Exception as error:
            # A resolver or host factory that raises is a failure too, never an escape ([F-7]).
            failure = ProviderFailure(
                dimension, "resolve", ProviderFault.ERROR, type(error).__name__
            )
            return _Answer(failure=failure)
        try:
            policy = declared_failure_policy(provider)
        except Exception:
            failure = ProviderFailure(
                dimension, operation, ProviderFault.ERROR, "malformed_failure_policy"
            )
            return _Answer(failure=failure)
        timeout_ms = (
            policy.timeout_ms if policy.timeout_ms is not None else self._default_timeout_ms
        )
        started = self._monotonic()
        synchronous = True
        try:
            result = call(provider)
            if inspect.isawaitable(result):
                synchronous = False
                result = await asyncio.wait_for(result, timeout_ms / 1000)
        except refusals as refused:
            return _Answer(policy=policy, refused=refused)
        except TimeoutError:
            failure = ProviderFailure(dimension, operation, ProviderFault.TIMEOUT, "deadline")
            return _Answer(failure=failure, policy=policy)
        except Exception as error:
            failure = ProviderFailure(
                dimension, operation, ProviderFault.ERROR, type(error).__name__
            )
            return _Answer(failure=failure, policy=policy)
        if synchronous and (self._monotonic() - started) * 1000 > timeout_ms:
            failure = ProviderFailure(dimension, operation, ProviderFault.TIMEOUT, "late_answer")
            return _Answer(failure=failure, policy=policy)
        return _Answer(value=result, policy=policy)

    def _failure_decision(
        self, answer: _Answer, point: Point, failures: list[ProviderFailure]
    ) -> Decision:
        """Resolve a failure: deny, unless declared fail-open off a mandatory point (§4)."""
        failure = answer.failure
        assert failure is not None
        failures.append(failure)
        mandatory = self.is_mandatory(point)
        if failure.source is Dimension.CONTROL_SAFETY:
            content = content_decision_on_failure(
                answer.policy,
                failure.fault,
                decision_id=f"{self._prefix}.{self._sequence}.failure",
                mandatory=mandatory,
            )
            if content.disposition is ContentDisposition.ALLOW:
                return Decision.allow(failure.reason_code)
            return Decision.deny(failure.reason_code, internal_reason=failure.detail or None)
        if answer.policy.mode_for(failure.fault) is FailureMode.FAIL_OPEN and not mandatory:
            return Decision.allow(failure.reason_code)
        return Decision.deny(failure.reason_code, internal_reason=failure.detail or None)

    async def _evaluate(
        self,
        point: Point,
        boundary: ContentBoundary,
        artifact: ContentArtifact,
        failures: list[ProviderFailure],
    ) -> Decision | None:
        if Dimension.CONTROL_SAFETY not in self._dimensions:
            return None
        decision_id = f"{self._prefix}.{self._sequence}.content"
        request = ContentEvaluationRequest(
            context=ControlContext(
                identity=self._identity,
                request_id=decision_id,
                scope=ControlScopeKind.SESSION,
            ),
            boundary=boundary,
            artifact=artifact,
        )
        answer = await self._invoke(
            Dimension.CONTROL_SAFETY,
            _CONTENT_OPERATIONS,
            "evaluate_content",
            lambda provider: provider.evaluate_content(request),
        )
        if answer.failure is None:
            try:
                return _from_content(answer.value)
            except _InvalidAnswer as invalid:
                answer.failure = ProviderFailure(
                    Dimension.CONTROL_SAFETY,
                    "evaluate_content",
                    ProviderFault.ERROR,
                    str(invalid),
                )
        return self._failure_decision(answer, point, failures)

    # -- journal -----------------------------------------------------------------------

    async def _open_journal(
        self, point: Point, failures: list[ProviderFailure]
    ) -> tuple[Decision, JournalState | None]:
        if Dimension.DURABLE_STORAGE not in self._dimensions:
            return Decision.allow("no_journal"), JournalState()
        unit = self._unit
        opened = await self._invoke(
            Dimension.DURABLE_STORAGE,
            _STORAGE_OPERATIONS,
            "open_unit",
            lambda provider: provider.open_unit(unit),
        )
        if opened.failure is not None:
            return self._failure_decision(opened, point, failures), None
        handle = opened.value
        self._journal_handle = handle
        loaded = await self._invoke(
            Dimension.DURABLE_STORAGE,
            _STORAGE_OPERATIONS,
            "load_all",
            lambda provider: provider.load_all(handle),
        )
        if loaded.failure is None:
            try:
                return Decision.allow("journal_replayed"), replay(loaded.value)
            except (ValueError, AttributeError) as error:
                loaded.failure = ProviderFailure(
                    Dimension.DURABLE_STORAGE,
                    "journal_entries",
                    ProviderFault.ERROR,
                    type(error).__name__,
                )
        return self._failure_decision(loaded, point, failures), None

    def _awaits_outcome(self, invocation_id: str) -> bool:
        return (
            self._journal_handle is not None
            and invocation_id in self._journal.intents
            and invocation_id not in self._journal.outcomes
            and invocation_id not in self._journal.resolutions
        )

    async def _append(
        self, entry: dict[str, Any], point: Point, failures: list[ProviderFailure]
    ) -> Decision | None:
        """Append one journal entry; ``None`` once it is durable, else the failure's decision."""
        # Held from reading the next sequence until it is applied, so concurrent appends
        # never write the same key ([J-3]).
        async with self._journal_lock:
            handle = self._journal_handle
            if handle is None:
                return None
            journal = self._journal
            invocation = entry.get("invocation_id")
            # Checked again under the lock: an early after_tool can end the reservation
            # while this call was still being decided, so the id may have run meanwhile.
            if (
                entry.get("kind") == INTENT
                and isinstance(invocation, str)
                and not journal.may_run(invocation)
            ):
                return Decision.deny("already_journaled")
            sequence = journal.next_sequence
            key = journal_key(sequence)
            answer = await self._invoke(
                Dimension.DURABLE_STORAGE,
                _STORAGE_OPERATIONS,
                "put_record",
                lambda provider: provider.put_record(handle, JOURNAL_TABLE, key, entry),
            )
            if answer.failure is not None:
                return self._failure_decision(answer, point, failures)
            journal.apply(sequence, entry)
            return None

    # -- delivery and record -----------------------------------------------------------

    def _deliver(self, point: Point, resolved: Decision) -> Decision:
        if self.mode_for(point) is Mode.SHADOW:
            return Decision.allow("shadow")
        return resolved

    async def _open_session(
        self,
        point: Point,
        decisions: list[Decision],
        failures: list[ProviderFailure],
        indeterminate: tuple[str, ...],
        loaded: JournalState | None,
    ) -> Outcome:
        """Open the session only over a journal state loaded from its unit.

        ``loaded`` is the replayed state (empty for a fresh start), or ``None`` when the
        journal could not be opened, loaded or replayed, or belongs to an earlier run. Mode
        changes only what the harness receives: without a loaded state the session stays
        unopened in shadow mode too, its unit is closed, and nothing is ever appended, so
        later points are denied as outside a session (shadow delivers allow and writes
        nothing).
        """
        if self._state is _State.NEW and loaded is None:
            decisions = [*decisions, Decision.deny("journal_unavailable")]
        resolved = combine(decisions)
        outcome = await self._conclude(point, resolved, failures, indeterminate=indeterminate)
        if self._state is not _State.NEW:
            return outcome
        if outcome.proceeds and loaded is not None:
            self._journal = loaded
            self._state = _State.OPEN
            return outcome
        self._journal = JournalState()
        handle, self._journal_handle = self._journal_handle, None
        if handle is not None:
            await self._invoke(
                Dimension.DURABLE_STORAGE,
                _STORAGE_OPERATIONS,
                "close_unit",
                lambda provider: provider.close_unit(handle),
            )
        return outcome

    async def _finish_content_point(
        self,
        point: Point,
        artifact: ContentArtifact,
        harness_decision: Decision | None,
        decisions: list[Decision],
        failures: list[ProviderFailure],
        selection: SelectionDecision | None,
    ) -> Outcome:
        if harness_decision is not None:
            decisions.append(harness_decision)
        resolved = combine(decisions)
        delivered = self._deliver(point, resolved)
        content = artifact
        if delivered.kind is DecisionKind.REWRITE and isinstance(
            delivered.replacement, ContentArtifact
        ):
            content = delivered.replacement
        extra: dict[str, str] = {}
        if selection is not None:
            reference = selection.selected.descriptor.reference
            extra["binding.model"] = f"{reference.provider}/{reference.model}"
        return await self._conclude(
            point, resolved, failures, extra=extra, content=content, selection=selection
        )

    async def _conclude(
        self,
        point: Point,
        resolved: Decision,
        failures: list[ProviderFailure],
        *,
        extra: Mapping[str, str] | None = None,
        **payload: Any,
    ) -> Outcome:
        """Record the event, then build its outcome.

        A record that is not accepted is a failure of the observability provider: in
        enforce mode it turns the delivered decision into a deny unless observability
        declared fail-open and the point is not mandatory ([F-7], [R-9]).
        """
        mode = self.mode_for(point)
        mandatory = self.is_mandatory(point)
        sequence = self._sequence
        self._sequence += 1
        delivered = self._deliver(point, resolved)
        answer = await self._record(point, mode, mandatory, resolved, delivered, failures, extra)
        recorded = answer.failure is None
        if not recorded:
            fallback = self._failure_decision(answer, point, failures)
            if mode is Mode.ENFORCE and not fallback.proceeds:
                resolved = combine((resolved, Decision.deny("record_failed")))
                delivered = resolved
        if not delivered.proceeds:
            # Nothing a deny withholds is handed back, so an adapter cannot forward it.
            for name in ("arguments", "authorization", "content", "projection", "selection"):
                payload.pop(name, None)
        return Outcome(
            point=point,
            mode=mode,
            decision=resolved,
            delivered=delivered,
            mandatory=mandatory,
            sequence=sequence,
            failures=tuple(failures),
            recorded=recorded,
            **payload,
        )

    def _attributes(
        self,
        point: Point,
        mode: Mode,
        mandatory: bool,
        resolved: Decision,
        delivered: Decision,
        failures: list[ProviderFailure],
        extra: Mapping[str, str] | None,
    ) -> tuple[ObservationAttribute, ...]:
        values: dict[str, str | bool] = {
            "binding.point": point.value,
            "binding.decision": resolved.kind.value,
            "binding.reason_code": resolved.reason_code,
            "binding.delivered": delivered.kind.value,
            "binding.failure": bool(failures),
            "binding.shadow": mode is Mode.SHADOW,
            "binding.mode": mode.value,
            "binding.mandatory": mandatory,
            "binding.side_effect_prevented": (
                point is Point.BEFORE_TOOL and not delivered.proceeds
            ),
            "binding.spec_version": SPEC_VERSION,
        }
        if failures:
            values["binding.fault"] = ",".join(failure.fault.value for failure in failures)
            values["binding.failure_source"] = ",".join(
                f"{failure.source.value}:{failure.operation}" for failure in failures
            )
        if point in (Point.SESSION_START, Point.SESSION_RESUME) and self._harness is not None:
            values["binding.harness_name"] = self._harness.name
            values["binding.harness_version"] = self._harness.version
            values["binding.adapter_version"] = self._adapter_version or "unknown"
        for name, value in (extra or {}).items():
            values[name] = value
        return tuple(ObservationAttribute(key=key, value=value) for key, value in values.items())

    async def _record(
        self,
        point: Point,
        mode: Mode,
        mandatory: bool,
        resolved: Decision,
        delivered: Decision,
        failures: list[ProviderFailure],
        extra: Mapping[str, str] | None,
    ) -> _Answer:
        observation_id = f"{self._prefix}.{self._sequence - 1}"
        batch = ObservationBatch(
            batch_id=f"{observation_id}.batch",
            observations=(
                Observation(
                    observation_id=observation_id,
                    occurred_at=self._clock(),
                    scope=ObservationScope(
                        identity=self._identity, execution_id=self._execution_id
                    ),
                    payload=EventObservation(
                        name=f"binding.{point.value}",
                        attributes=self._attributes(
                            point, mode, mandatory, resolved, delivered, failures, extra
                        ),
                    ),
                ),
            ),
        )
        answer = await self._invoke(
            Dimension.OBSERVABILITY,
            _RECORD_OPERATIONS,
            "publish",
            lambda provider: provider.publish(batch),
        )
        if answer.failure is None:
            receipt = answer.value
            if (
                not isinstance(receipt, PublicationReceipt)
                or not receipt.dispositions
                or (receipt.dispositions[0].status is not PublicationStatus.ACCEPTED)
            ):
                answer.failure = ProviderFailure(
                    Dimension.OBSERVABILITY, "publish", ProviderFault.ERROR, "not_accepted"
                )
        return answer


__all__ = [
    "DEFAULT_DIMENSIONS",
    "DEFAULT_TIMEOUT_MS",
    "Binding",
    "Outcome",
    "ProviderFactory",
    "ToolRun",
]
