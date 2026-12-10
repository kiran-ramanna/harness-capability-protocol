"""``ExecutionIdentity`` — the one identity record every dimension scope embeds.

Nine dimension contracts each grew their own scope record, and no two agree: seven
different names are used for the unit of work (``run_id``, ``turn_id``,
``source_run_id``, ``request_id``, ``task_id``, ``execution_id``, ``exchange_id``) and
the principal is variously ``user_id``, ``principal_id`` or ``subject``. Two plugins
extracted from different harnesses therefore cannot establish that they are serving the
same work. This record is the join key that makes that possible.

AUTHORED DESIGN. The decisions reconcile identity shapes observed across reference
harnesses. This module defines the neutral record and does not depend on a specific
implementation.

WHAT IS DELIBERATELY NOT HERE
-----------------------------
* **Trace context.** ``common.trace.TraceContext`` owns ``trace_id`` / ``span_id`` /
  ``trace_flags``. W3C trace propagation has a different lifetime and folding it in
  would make every dimension carry tracing. It sits beside this record in ``common``
  rather than inside it: sharing a *format* between the dimensions that trace is not
  the same as putting a trace on the identity of the work, and only the second was
  ever refused.
* **Harness identity.** Which harness a plugin came from belongs on the plugin
  descriptor, not on the identity of the work. One turn may be served by plugins from
  two harnesses, and the identity must be *the same* for both — that is exactly the
  property that makes it a join key.
* **A turn ordinal beside the turn id.** Those would be two harnesses' declarations of
  the same thing, which is the reconciliation shape that design rule R3 (no union of
  divergent declarations) bars. See ``with_counted_turn`` for how a counting harness
  supplies a turn.
* **Dimension-specific scope members.** ``segment_id``, ``stage``,
  ``parent_episode_id`` and ``isolation`` stay on the records that invented them. This
  record carries what is common; it is not a bag for anything scope-shaped.

VERIFICATION COVERAGE
---------------------
This module sits outside ``substitution/``, ``federation/`` and ``adaptation/``, so no
dimension kit covers it. It is covered instead by
``harness_sdk/conformance/test_identity.py``, which runs in the project's test
count.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Separator used when a counting harness composes a turn id from a session id and an
#: ordinal. Nothing parses a ``turn_id`` back apart — it is opaque by contract —
#: but the format is deliberately unambiguous anyway: because the ordinal is an integer,
#: the rightmost separator always splits correctly even when a session id contains one.
#: That is a safeguard against accidental collision between two ``(session, ordinal)``
#: pairs, not an invitation to parse.
TURN_ID_SEPARATOR = ":"


def _require_identifier(value: object, name: str) -> None:
    """Identifiers are non-empty and opaque.

    Empty or whitespace-only is a bug at the boundary rather than a representable
    state, so it is rejected at construction. Nothing here inspects the *shape* of an
    identifier: a harness may use a UUID, a database record id, or a composed string.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _require_optional_identifier(value: object, name: str) -> None:
    if value is not None:
        _require_identifier(value, name)


@dataclass(frozen=True, slots=True)
class ExecutionIdentity:
    """Who and what one provider call is being made on behalf of.

    Embedded by every dimension's scope record rather than replacing it: a scope keeps
    the members it invented and adds this one, so correlation across plugins becomes
    checkable without flattening the dimensions into each other.

    Only ``tenant_id`` is required, because **not every operation is turn-scoped** —
    ``memory_management.prune_sessions`` sweeps many sessions,
    ``training_bridge.export_training_records`` runs offline over sealed episodes, and
    ``model_selection.catalog`` is tenant-wide. Requiring a session or a turn would
    force those callers to pass a sentinel, which is worse than an optional field.

    ``tenant_id`` stays required because it is the isolation boundary. An optional
    isolation scope invites serving one tenant's data to another, and that class of bug
    is not worth the convenience. A harness with a single implicit tenant supplies its
    own stable identifier rather than an empty string.

    ADAPTER OBLIGATION
        Map host-specific instance, conversation, turn, principal and agent identifiers
        into these neutral fields. A counting harness composes ``turn_id`` through
        :meth:`with_counted_turn`. A child agent's own identifier maps to
        ``subagent_id``; a parent-child link name does not create a separate id space.

        Leave unsupported optional identities as ``None`` rather than fabricating
        values. The required ``tenant_id`` must always come from a stable isolation
        boundary.
    """

    #: The isolation boundary. Required — see the class docstring for why.
    tenant_id: str

    #: The conversation or session this work belongs to. Absent for tenant-wide and
    #: provider-wide operations.
    session_id: str | None = None

    #: One turn within ``session_id``. Opaque. A harness that counts turns rather than
    #: naming them builds this with :meth:`with_counted_turn`.
    turn_id: str | None = None

    #: The acting user or service principal. Optional when the host does not expose a
    #: principal at the provider boundary.
    principal_id: str | None = None

    #: The agent serving this work.
    agent_id: str | None = None

    #: A child agent spawned by ``agent_id``. Requires ``agent_id``.
    subagent_id: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.tenant_id, "ExecutionIdentity.tenant_id")
        for name in ("session_id", "turn_id", "principal_id", "agent_id", "subagent_id"):
            _require_optional_identifier(
                getattr(self, name), f"ExecutionIdentity.{name}"
            )

        # Two structural invariants, enforced rather than documented.
        if self.turn_id is not None and self.session_id is None:
            raise ValueError(
                "ExecutionIdentity.turn_id requires session_id; a turn outside a "
                "session cannot be correlated to anything"
            )
        if self.subagent_id is not None and self.agent_id is None:
            raise ValueError(
                "ExecutionIdentity.subagent_id requires agent_id; a child agent "
                "carries an ordinary agent_id, so a subagent without a parent is not "
                "a shape a harness can produce"
            )

    @classmethod
    def with_counted_turn(
        cls,
        *,
        tenant_id: str,
        session_id: str,
        turn_ordinal: int,
        principal_id: str | None = None,
        agent_id: str | None = None,
        subagent_id: str | None = None,
    ) -> ExecutionIdentity:
        """Build an identity for a harness that counts turns rather than naming them.

        Use this when a harness supplies a session identifier and turn ordinal but no
        standalone turn identifier.

        The composition lives here, once, rather than in every adapter — which is the
        answer to the obvious objection against choosing an opaque ``turn_id`` over an
        ordinal. The resulting value is still opaque: nothing parses it back.
        """
        _require_identifier(session_id, "session_id")
        ordinal: object = turn_ordinal
        if not isinstance(ordinal, int) or isinstance(ordinal, bool):
            raise ValueError("turn_ordinal must be an int")
        if turn_ordinal < 0:
            raise ValueError("turn_ordinal must be non-negative")
        return cls(
            tenant_id=tenant_id,
            session_id=session_id,
            turn_id=f"{session_id}{TURN_ID_SEPARATOR}{turn_ordinal}",
            principal_id=principal_id,
            agent_id=agent_id,
            subagent_id=subagent_id,
        )

    @property
    def is_turn_scoped(self) -> bool:
        """True when this identity names one turn, rather than a session or a tenant.

        Lets a provider distinguish per-turn work from a retention sweep or an offline
        export without inspecting identifier shapes.
        """
        return self.turn_id is not None

    def narrowed_to_session(self) -> ExecutionIdentity:
        """The same identity with turn scope dropped.

        For an operation that legitimately widens from one turn to its whole session —
        a compaction assessment reading session history, say. Agent members are kept:
        widening the unit of work does not change who is acting.
        """
        if self.session_id is None:
            raise ValueError(
                "cannot narrow to session: this identity carries no session_id"
            )
        return ExecutionIdentity(
            tenant_id=self.tenant_id,
            session_id=self.session_id,
            turn_id=None,
            principal_id=self.principal_id,
            agent_id=self.agent_id,
            subagent_id=self.subagent_id,
        )


__all__ = [
    "TURN_ID_SEPARATOR",
    "ExecutionIdentity",
]
