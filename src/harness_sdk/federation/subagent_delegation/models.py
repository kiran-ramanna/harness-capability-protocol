"""Data models for the subagent-delegation capability.

See the package docstring (``harness_sdk.federation.subagent_delegation``) for the
normative contract. This module holds the frozen dataclasses, ``StrEnum``
classifications and typed exceptions; the ``Protocol`` definitions live in ``.protocol``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from harness_sdk.common.identity import ExecutionIdentity

CAPABILITY_SUBAGENT_DELEGATION = "subagent_delegation"


def _require_identifier(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


# ---------------------------------------------------------------------------
# Lineage — depth and cycles, from one field
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DelegationLineage:
    """The root-to-caller chain of agent ids. **Depth and cycle detection both read it.**

    Two guards are usually built separately — a depth counter and a seen-set — and two
    separately-maintained structures can disagree. Here they cannot: depth is
    ``len(chain)`` and a cycle is membership in ``chain``. One field, both properties, no
    way for them to drift apart.

    It also removes the persistence requirement. A depth *counter* must be stored
    somewhere durable or a resumed session silently restarts at zero, which is the
    failure a persisted depth field in one surveyed harness exists to prevent. A lineage
    is carried on the request instead, so a resumed run cannot forget it: there is nothing to
    resume *from*. Losing the lineage loses the request.

    The chain names agents, not turns or sessions. A single agent appearing twice is a
    cycle whatever the session boundaries look like around it.
    """

    #: Root first, immediate caller last. Empty for a top-level turn that has not
    #: delegated yet.
    chain: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.chain, tuple):
            raise ValueError("DelegationLineage.chain must be a tuple")
        for entry in self.chain:
            _require_identifier(entry, "DelegationLineage.chain entry")
        if len(set(self.chain)) != len(self.chain):
            raise ValueError(
                "DelegationLineage.chain already contains a cycle; an agent cannot "
                "appear twice in its own ancestry"
            )

    @property
    def depth(self) -> int:
        """How many delegations deep the caller already is. A root turn is 0."""
        return len(self.chain)

    def would_cycle(self, agent_id: str) -> bool:
        """Whether delegating to ``agent_id`` would re-enter an agent already running."""
        return agent_id in self.chain

    def extend(self, agent_id: str) -> DelegationLineage:
        """The child's lineage. Raises rather than producing a cyclic chain."""
        _require_identifier(agent_id, "agent_id")
        if self.would_cycle(agent_id):
            raise ValueError(
                f"{agent_id} is already in the delegation lineage; extending would "
                "create a cycle"
            )
        return DelegationLineage(chain=(*self.chain, agent_id))

    def __str__(self) -> str:
        return " > ".join(self.chain) if self.chain else "(root)"


# ---------------------------------------------------------------------------
# Capabilities — advertised, not discovered by failing
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SubagentCapabilities:
    """Which optional request knobs a backend can honour.

    **Every knob defaults to unsupported.** A backend that says nothing supports
    nothing, so a new knob added in a later version does not silently read as supported
    on an implementation written before it existed.

    Advertised per backend, not per dimension: one surveyed harness's out-of-process
    backend advertises none of these while its in-process backends advertise all of
    them, so "delegation supports personas" is not a statement any harness can make.
    Only a backend can.
    """

    #: The caller may demand the child's output conform to a named schema.
    output_schema: bool = False

    #: The caller may restrict which tools the child may use.
    tool_scope: bool = False

    #: The caller may select a named persona or system-prompt profile for the child.
    persona: bool = False

    #: The caller may bound the child's wall-clock run.
    deadline: bool = False

    def supports(self, knob: str) -> bool:
        """Whether ``knob`` is honoured. Raises for a knob that is not a member."""
        if knob not in _CAPABILITY_KNOBS:
            raise ValueError(
                f"{knob!r} is not a delegation capability; known knobs are "
                + ", ".join(sorted(_CAPABILITY_KNOBS))
            )
        value: bool = getattr(self, knob)
        return value


_CAPABILITY_KNOBS = frozenset({"output_schema", "tool_scope", "persona", "deadline"})

#: The honest advertisement for a backend that accepts a task and nothing else. Named
#: because "all false" is a deliberate, supported position rather than an unfinished one.
NO_CAPABILITIES = SubagentCapabilities()


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SubagentRequest:
    """One delegation: a task in, a child agent's result out.

    Fresh-child only. The child starts with this task and nothing else — no parent
    conversation prefix, no token state. That is what keeps delegation inside the
    federation family's stated limit of "a name, arguments, and a result".
    """

    #: Who the delegation is on behalf of. ``tenant_id`` is the isolation boundary and a
    #: provider must return it unchanged.
    identity: ExecutionIdentity

    #: What the child is being asked to do. Opaque to the contract.
    task: str

    #: The caller's ancestry. Supplied by the caller, because only the caller knows it.
    lineage: DelegationLineage = field(default_factory=DelegationLineage)

    #: The deepest lineage the caller will allow. A child at exactly ``max_depth`` is
    #: permitted; one below it is declined.
    max_depth: int = 1

    #: Optional knobs. Each requires the matching capability, and a provider that cannot
    #: honour one **declines before starting** rather than ignoring it.
    output_schema: str | None = None
    tool_scope: frozenset[str] | None = None
    persona: str | None = None
    deadline_ms: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.identity, ExecutionIdentity):
            raise ValueError("SubagentRequest.identity must be an ExecutionIdentity")
        if self.identity.agent_id is None:
            raise ValueError(
                "SubagentRequest.identity requires agent_id; the delegating agent is "
                "the parent of the child this produces, and a child with no parent is "
                "not a shape a harness can produce"
            )
        _require_identifier(self.task, "SubagentRequest.task")
        if not isinstance(self.lineage, DelegationLineage):
            raise ValueError("SubagentRequest.lineage must be a DelegationLineage")
        depth: object = self.max_depth
        if not isinstance(depth, int) or isinstance(depth, bool):
            raise ValueError("SubagentRequest.max_depth must be an int")
        if self.max_depth < 1:
            raise ValueError(
                "SubagentRequest.max_depth must be at least 1; a cap of 0 forbids the "
                "call being made, which is expressed by not making it"
            )
        _require_optional(self.output_schema, "SubagentRequest.output_schema")
        _require_optional(self.persona, "SubagentRequest.persona")
        if self.tool_scope is not None:
            if not isinstance(self.tool_scope, frozenset):
                raise ValueError("SubagentRequest.tool_scope must be a frozenset")
            for tool in self.tool_scope:
                _require_identifier(tool, "SubagentRequest.tool_scope entry")
        if self.deadline_ms is not None:
            ms: object = self.deadline_ms
            if not isinstance(ms, int) or isinstance(ms, bool):
                raise ValueError("SubagentRequest.deadline_ms must be an int")
            if self.deadline_ms <= 0:
                raise ValueError("SubagentRequest.deadline_ms must be positive")

    @property
    def requested_knobs(self) -> frozenset[str]:
        """The optional knobs this request actually uses.

        A provider checks its own capabilities against exactly this set. Deriving it
        here rather than in each provider is what stops one implementation forgetting a
        knob and accepting-then-ignoring it.
        """
        used = set()
        if self.output_schema is not None:
            used.add("output_schema")
        if self.tool_scope is not None:
            used.add("tool_scope")
        if self.persona is not None:
            used.add("persona")
        if self.deadline_ms is not None:
            used.add("deadline")
        return frozenset(used)

    @property
    def child_depth(self) -> int:
        """How deep the child would be. Never stored, always derived."""
        return self.lineage.depth + 1

    def exceeds_depth(self) -> bool:
        """Whether starting this child would break ``max_depth``."""
        return self.child_depth > self.max_depth


def _require_optional(value: object, name: str) -> None:
    if value is None:
        return
    _require_identifier(value, name)


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


class SubagentDisposition(StrEnum):
    """How far a delegation got. Reported before any output is read.

    ``DECLINED`` is structurally different from the rest: it means **no work began**.
    Everything else means a child ran. A caller retrying a ``DECLINED`` with different
    knobs is safe; a caller retrying a ``FAILED`` may be running the task twice.
    """

    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    DECLINED = "declined"


class DelegationDecline(StrEnum):
    """Why a start was refused before any work began.

    Classified so a caller can tell "ask differently" from "do not ask again". A bare
    exception string would leave a router guessing which of the two it had.
    """

    #: A requested knob is not honoured by this backend. Retry without it.
    CAPABILITY_UNSUPPORTED = "capability_unsupported"

    #: The child would sit deeper than ``max_depth``.
    DEPTH_EXCEEDED = "depth_exceeded"

    #: The child agent already appears in the caller's lineage.
    CYCLE_DETECTED = "cycle_detected"

    #: The named persona or output schema is not known to this backend.
    SELECTOR_UNKNOWN = "selector_unknown"

    #: Policy refused the delegation. Not a capability question.
    NOT_PERMITTED = "not_permitted"


@dataclass(frozen=True, slots=True)
class SubagentRun:
    """The outcome of one delegation, declined or run.

    Disposition first, output second — the same shape ``evaluation_reward`` uses, and for
    the same reason: a caller must be able to tell "there is no answer" from "the answer
    is empty" without inspecting a payload.
    """

    disposition: SubagentDisposition

    #: The child's identity. ``subagent_id`` is set, ``agent_id`` is the caller's, and
    #: ``tenant_id`` is the caller's unchanged.
    identity: ExecutionIdentity

    #: The child's ancestry, including the child. One longer than the request's.
    lineage: DelegationLineage

    #: What the child produced. Present only when ``COMPLETED``.
    output: str | None = None

    #: Why the start was refused. Present only when ``DECLINED``.
    decline: DelegationDecline | None = None

    #: Human-readable detail. Never parsed.
    detail: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.disposition, SubagentDisposition):
            raise ValueError("SubagentRun.disposition must be a SubagentDisposition")
        if not isinstance(self.identity, ExecutionIdentity):
            raise ValueError("SubagentRun.identity must be an ExecutionIdentity")
        if not isinstance(self.lineage, DelegationLineage):
            raise ValueError("SubagentRun.lineage must be a DelegationLineage")

        declined = self.disposition is SubagentDisposition.DECLINED
        if declined and self.decline is None:
            raise ValueError(
                "a DECLINED run must classify the decline; an unexplained refusal "
                "cannot be retried intelligently"
            )
        if not declined and self.decline is not None:
            raise ValueError(
                "only a DECLINED run carries a decline reason; a child that ran was "
                "not refused"
            )
        if self.disposition is SubagentDisposition.COMPLETED and self.output is None:
            raise ValueError("a COMPLETED run must carry the child's output")
        if declined and self.output is not None:
            raise ValueError(
                "a DECLINED run has no output; no work began, so there is nothing to "
                "have produced"
            )
        if self.identity.subagent_id is None:
            raise ValueError(
                "SubagentRun.identity must name the child in subagent_id, including "
                "when declined — a refusal that names no child cannot be correlated"
            )

    @property
    def started(self) -> bool:
        """Whether a child ran at all. ``False`` only for ``DECLINED``."""
        return self.disposition is not SubagentDisposition.DECLINED


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class SubagentDelegationError(RuntimeError):
    """A delegation could not be attempted or its outcome could not be determined.

    Refusals are **not** errors: a provider that will not start returns a ``DECLINED``
    run, because a decline is an answer. This is raised only when the provider cannot
    produce an answer at all.
    """


class SubagentBackendUnavailableError(SubagentDelegationError):
    """The backend that would run the child cannot be reached."""


__all__ = [
    "CAPABILITY_SUBAGENT_DELEGATION",
    "NO_CAPABILITIES",
    "DelegationDecline",
    "DelegationLineage",
    "SubagentBackendUnavailableError",
    "SubagentCapabilities",
    "SubagentDelegationError",
    "SubagentDisposition",
    "SubagentRequest",
    "SubagentRun",
]
