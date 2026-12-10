"""Protocol surface for the subagent-delegation capability.

See the package docstring (``harness_sdk.federation.subagent_delegation``) for the
normative contract. This module holds only the ``@runtime_checkable`` Protocol
definitions; the data models they operate on live in ``.models``.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from harness_sdk.federation.subagent_delegation.models import (
    SubagentCapabilities,
    SubagentRequest,
    SubagentRun,
)


@runtime_checkable
class SubagentDelegationProvider(Protocol):
    """Core: hand a whole unit of work to a child agent and take its result back.

    Two operations, and the pairing is the point. ``start_subagent`` alone would force a
    caller to discover support by submitting a task and being refused — which is a
    round trip, a payload, and a policy decision spent to learn something the backend
    knew before it was asked. ``describe_subagent_capabilities`` alone does nothing.

    The core is what a caller cannot do without, not what a harness happens to
    implement. A backend that runs a task and returns text, honouring no optional knobs
    at all, satisfies this core completely — that is what ``NO_CAPABILITIES`` is for.
    """

    async def describe_subagent_capabilities(self) -> SubagentCapabilities:
        """Which optional request knobs this backend honours.

        Must be answerable without starting anything and without an identity: it
        describes the backend, not a run. A caller uses it to choose a backend before
        committing a task to one.

        Every knob defaults to unsupported, so a backend written before a knob existed
        reports it as unsupported rather than appearing to honour it.

        The honest answer for a backend that accepts a task and nothing else is
        ``NO_CAPABILITIES``. Advertising a knob this provider does not honour is the
        specific failure the fail-before-start rule exists to prevent, and it is caught
        by the conformance fixture.
        """
        ...

    async def start_subagent(self, request: SubagentRequest) -> SubagentRun:
        """Run one child agent to completion and return its outcome.

        FRESH CHILD ONLY
            The child receives ``request.task`` and nothing else. It does not inherit
            the caller's conversation, token state, or scratch context. Seeding a child
            with the parent's history is a different capability and is deliberately not
            in this contract — see the package docstring.

        FAIL BEFORE START
            A provider that cannot honour a requested knob returns a ``DECLINED`` run
            **before any work begins**, never accepts-then-ignores. Silently dropping a
            ``tool_scope`` runs the child with more authority than the caller granted;
            silently dropping an ``output_schema`` returns a shape the caller will
            parse anyway. Both are worse than a refusal, and both are invisible.

            ``request.requested_knobs`` is derived on the request precisely so a
            provider checks a set rather than remembering four fields.

        DEPTH AND CYCLES ARE THE PROVIDER'S OBLIGATION, NOT ITS DISCRETION
            Decline with ``DEPTH_EXCEEDED`` when ``request.exceeds_depth()``, and with
            ``CYCLE_DETECTED`` when the child agent already appears in
            ``request.lineage``. Both are computed from the lineage carried on the
            request, so neither depends on provider-side state that a restart could
            lose.

        DECLINE PRECEDENCE IS FIXED, NOT THE PROVIDER'S CHOICE
            More than one rule can fire on one request. The order is
            **capability, then cycle, then depth**, and the first that applies is the
            one reported. Left unspecified, two conforming providers would classify the
            same request differently and a caller's retry logic would work against one
            and not the next: raising ``max_depth`` is a sensible response to
            ``DEPTH_EXCEEDED`` and a pointless one to a cycle.

            Capability is first because it needs no lineage, so it is answerable
            without reference to the caller's ancestry. Cycle precedes depth because a
            cycle can never be made to work, whereas a depth cap is the caller's own
            policy and the caller may raise it.

        IDENTITY IS RELAYED, NOT REWRITTEN
            The returned ``identity`` carries the caller's ``tenant_id`` unchanged and
            names the child in ``subagent_id`` under the caller's ``agent_id``. A
            provider that alters ``tenant_id`` has moved work across the isolation
            boundary, and no downstream record would show it: every scope the child
            emits would look internally consistent and be attributed to the wrong
            tenant.

        A refusal is an answer, so it is returned rather than raised. Raise
        ``SubagentBackendUnavailableError`` when the backend cannot be reached at all,
        and ``SubagentDelegationError`` when the outcome of a started child cannot be
        determined.
        """
        ...


__all__ = ["SubagentDelegationProvider"]
