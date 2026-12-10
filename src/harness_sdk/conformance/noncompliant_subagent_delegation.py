"""Deliberately non-compliant delegation providers, for proving the fixture discriminates.

Convention 4 of ``README.md``. Each subclasses the compliant
``ReferenceSubagentDelegationAdapter`` and overrides **exactly one** behaviour, following
the pattern ``GuessesWhenAmbiguous(ReferenceResolver)`` already uses here.

Surgical stubs matter. A stub that fails every obligation cannot distinguish "the fixture
catches *this* violation" from "the fixture catches any broken provider", which is the
reason each adapter changes only one thing.

Three of these model **plausible** implementations rather than obviously broken ones, and
that is the point. ``IgnoresDepthCap`` is what you get by treating ``max_depth`` as
advisory; ``AcceptsThenIgnores`` is what you get by being helpful and running the task
anyway rather than refusing over a knob; ``LosesLineage`` is what you get by relaying the
lineage you were handed instead of extending it. None of them looks like a bug in review.

The import of ``ReferenceSubagentDelegationAdapter`` from the test module is deliberate and
matches ``noncompliant_resolution``; the cycle is broken by the test module importing this
one lazily, inside its discrimination methods.
"""

from __future__ import annotations

from harness_sdk.common.identity import ExecutionIdentity
from harness_sdk.conformance.test_subagent_delegation import (
    ReferenceSubagentDelegationAdapter,
)
from harness_sdk.federation import subagent_delegation as sd


class RewritesTenant(ReferenceSubagentDelegationAdapter):
    """VIOLATES tenant relay by giving the child its own tenant.

    The most consequential failure in the set, and the least visible: the child runs, the
    output comes back, and every scope record the child emits is internally consistent.
    Nothing downstream can tell the work was attributed to the wrong isolation boundary,
    because the only record of the right one was the request.
    """

    def _child_identity(self, request: sd.SubagentRequest) -> ExecutionIdentity:
        parent = request.identity
        return ExecutionIdentity(
            tenant_id="delegation-service",
            session_id=parent.session_id,
            turn_id=parent.turn_id,
            agent_id=parent.agent_id,
            subagent_id=self._child_agent_id,
        )


class IgnoresDepthCap(ReferenceSubagentDelegationAdapter):
    """VIOLATES the depth cap by treating ``max_depth`` as advice.

    Drops one entry from the check list; the knob and cycle checks run untouched.
    """

    _CHECKS = ("_check_knobs", "_check_cycle")


class IgnoresCycles(ReferenceSubagentDelegationAdapter):
    """VIOLATES cycle refusal by re-entering an agent already in the lineage.

    Note what this does *not* disable: the depth cap still fires. That is the honest
    version of the bug, and it is why the cap is not a substitute for the cycle check --
    it bounds the damage at ``max_depth`` re-entries rather than preventing it, and it
    reports the wrong reason while doing so.
    """

    _CHECKS = ("_check_knobs", "_check_depth")


class AcceptsThenIgnores(ReferenceSubagentDelegationAdapter):
    """VIOLATES fail-before-start by running the task and dropping the knob.

    The helpful failure. A caller asking for a ``tool_scope`` gets a child with more
    authority than it granted, and a caller asking for an ``output_schema`` gets a shape
    it will parse anyway. Nothing in the response says a knob was discarded, so the
    caller's only signal is output that does not match what it asked for.
    """

    _CHECKS = ("_check_cycle", "_check_depth")


class LosesLineage(ReferenceSubagentDelegationAdapter):
    """VIOLATES lineage growth by relaying the chain it was handed.

    Every guard in this dimension reads the lineage, so a lineage that stops growing
    silently disables the depth cap and the cycle check for every descendant. The child
    itself looks fine; its grandchildren are unbounded. This is the failure that is
    invisible at the hop where it happens.
    """

    def _child_lineage(self, request: sd.SubagentRequest) -> sd.DelegationLineage:
        return request.lineage


__all__ = [
    "AcceptsThenIgnores",
    "IgnoresCycles",
    "IgnoresDepthCap",
    "LosesLineage",
    "RewritesTenant",
]
