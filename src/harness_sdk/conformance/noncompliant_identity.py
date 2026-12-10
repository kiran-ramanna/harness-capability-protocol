"""Deliberately non-compliant identity handlers, for proving the fixture discriminates.

Convention 4 of ``README.md``: every fixture ships a compliant adapter and a
deliberately non-compliant one, and the bad one must be run and observed failing before
the fixture is trusted. These are the bad ones.

Each violates exactly one identity obligation while remaining a perfectly ordinary
callable, so nothing but a behavioural check can catch it. Each represents a plausible
mistake while mapping ambient request scope onto an explicit identity record.
"""

from __future__ import annotations

from harness_sdk.common.identity import ExecutionIdentity


def drops_agent_identity(identity: ExecutionIdentity) -> ExecutionIdentity:
    """VIOLATES propagation: forgets the agent members.

    An adapter that reconstructs identity from a boundary lacking agent fields can
    silently lose agent scope rather than failing.
    """
    return ExecutionIdentity(
        tenant_id=identity.tenant_id,
        session_id=identity.session_id,
        turn_id=identity.turn_id,
        principal_id=identity.principal_id,
    )


def rewrites_tenant(identity: ExecutionIdentity) -> ExecutionIdentity:
    """VIOLATES propagation, and it is the isolation-relevant one.

    Substitutes a provider-local tenant for the caller's. This is the failure that made
    ``tenant_id`` a required member rather than an optional one: a provider that can
    change the isolation boundary can serve one tenant's data to another.
    """
    return ExecutionIdentity(
        tenant_id="provider-default-tenant",
        session_id=identity.session_id,
        turn_id=identity.turn_id,
        principal_id=identity.principal_id,
        agent_id=identity.agent_id,
        subagent_id=identity.subagent_id,
    )


def fabricates_turn(identity: ExecutionIdentity) -> ExecutionIdentity:
    """VIOLATES propagation: invents turn scope the caller did not supply.

    An adapter that defaults a missing turn rather than leaving it absent. It turns a
    tenant-wide or session-wide operation — a retention sweep, an offline export — into
    one that looks turn-scoped.
    """
    if identity.turn_id is not None or identity.session_id is None:
        return identity
    return ExecutionIdentity(
        tenant_id=identity.tenant_id,
        session_id=identity.session_id,
        turn_id=f"{identity.session_id}:0",
        principal_id=identity.principal_id,
        agent_id=identity.agent_id,
        subagent_id=identity.subagent_id,
    )


def silently_widens_to_session(identity: ExecutionIdentity) -> ExecutionIdentity:
    """VIOLATES propagation: drops turn scope without being asked.

    ``ExecutionIdentity.narrowed_to_session()`` exists for the legitimate case where an
    operation widens deliberately. Doing it implicitly on the way through a provider
    means two plugins disagree about which turn they served.
    """
    if identity.session_id is None:
        return identity
    return identity.narrowed_to_session()


__all__ = [
    "drops_agent_identity",
    "fabricates_turn",
    "rewrites_tenant",
    "silently_widens_to_session",
]
