"""Subagent delegation — hand a whole unit of work to a child agent.

This dimension answers "can this harness run another agent on my behalf and give me
back what it produced?" It is the only capability in the set whose absence a third party
could not work around: before it existed, a harness that wraps another coding agent had
no dimension to register against, no operation to declare, and no result type to return.
``ExecutionIdentity.subagent_id`` was the only trace of the idea anywhere in the
contract, and nothing produced it.

SCOPE — FRESH CHILD ONLY, AND THIS IS A DELIBERATE LIMIT
--------------------------------------------------------

A child receives a task and nothing else. It does not inherit the caller's conversation
prefix, token state, or scratch context.

This is what keeps delegation inside the federation family as that family already
defines itself: "What crosses that boundary is narrow: a name, arguments, and a result.
Substitution seams cannot be expressed this way, because they would have to send the
loop's live history and token state across instead." A fork-shaped delegation — one that
seeds the child with the parent's completed-turn prefix — *is* history transfer, and
admitting it here would silently widen a family docstring that three dimensions inherit.

So fork is **excluded, not overlooked**. It is recorded as a known exclusion rather than
left to an implementer who reaches for fork semantics and finds nothing forbidding them.
Two independently-built harnesses were examined and both delegate fresh; one offers fork
as one backend among several. If a concrete requirement for context inheritance arrives,
widening the family definition is the honest way to admit it, and that is a decision with
three inheritors — not a detail of this dimension.

Normative contract
------------------

Two core operations, and the pairing is load-bearing.

``describe_subagent_capabilities`` reports which optional knobs a backend honours. It
takes no identity and starts nothing, because it describes a backend rather than a run.
**Every knob defaults to unsupported**, so a backend written before a knob existed
reports it as unsupported rather than appearing to honour it.

``start_subagent`` runs one child to completion and returns a ``SubagentRun``. Four
obligations sit on it:

**Fail before start.** A provider that cannot honour a requested knob returns a
``DECLINED`` run before any work begins. It never accepts-then-ignores. Silently
dropping a ``tool_scope`` runs the child with more authority than the caller granted;
silently dropping an ``output_schema`` returns a shape the caller parses anyway. Both are
worse than a refusal and neither is visible from the outside.

**Depth is bounded, from the request.** ``SubagentRequest.lineage`` carries the
root-to-caller chain of agent ids, and the depth cap is checked against it.

**Cycles are refused, from the same field.** A child agent already present in the lineage
is declined with ``CYCLE_DETECTED``.

Depth and cycles reading one field is the design, not an economy. The usual construction
is a depth counter plus a separate seen-set, and two separately-maintained structures can
disagree. Here depth is ``len(chain)`` and a cycle is membership in ``chain``; they
cannot. It also removes the persistence requirement that a persisted depth field in one
surveyed harness exists to satisfy — a stored counter must survive resume or a resumed
session silently restarts at zero, whereas a lineage travels on the request and cannot be
forgotten without losing the request itself.

**Identity is relayed, never rewritten.** The returned identity carries the caller's
``tenant_id`` unchanged and names the child in ``subagent_id`` under the caller's
``agent_id``. A provider that alters ``tenant_id`` has moved work across the isolation
boundary invisibly: every scope the child emits would be internally consistent and
attributed to the wrong tenant.

A refusal is an answer, so it is **returned, not raised**. ``SubagentDelegationError``
and ``SubagentBackendUnavailableError`` are for the case where no answer can be produced
at all. This follows ``evaluation_reward``'s disposition-first shape for the same reason
it does: a caller must distinguish "there is no answer" from "the answer is empty"
without inspecting a payload.

Python binding
--------------

This capability is a package: ``models`` carries the frozen dataclasses, ``StrEnum``
classifications and typed exceptions; ``protocol`` carries the ``@runtime_checkable``
Protocol definitions. This module re-exports both in full, so every import path
(``harness_sdk.federation.subagent_delegation.X``) resolves here.

``SubagentDelegationProvider`` is a structural ``Protocol``. Implementations need not
inherit from it, and ``@runtime_checkable`` proves member presence only.

Coroutines, dataclasses, frozensets, exceptions, enum and method spellings are Python
choices. Another language may use promises, records, sets, tagged errors and ordered
collections while preserving the same lineage, capability, disposition, decline and
identity-relay rules.
"""

from __future__ import annotations

from harness_sdk.federation.subagent_delegation.models import (
    CAPABILITY_SUBAGENT_DELEGATION,
    NO_CAPABILITIES,
    DelegationDecline,
    DelegationLineage,
    SubagentBackendUnavailableError,
    SubagentCapabilities,
    SubagentDelegationError,
    SubagentDisposition,
    SubagentRequest,
    SubagentRun,
)
from harness_sdk.federation.subagent_delegation.protocol import (
    SubagentDelegationProvider,
)

__all__ = [
    "CAPABILITY_SUBAGENT_DELEGATION",
    "NO_CAPABILITIES",
    "DelegationDecline",
    "DelegationLineage",
    "SubagentBackendUnavailableError",
    "SubagentCapabilities",
    "SubagentDelegationError",
    "SubagentDelegationProvider",
    "SubagentDisposition",
    "SubagentRequest",
    "SubagentRun",
]
