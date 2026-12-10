"""Conformance for ``ExecutionIdentity`` — the record and the propagation obligation.

Three parts, following the convention the other nine fixtures use:

1. **Structural** — every identity invariant is shown to reject a violating construction.
2. **Behavioural** — ``IdentityPropagationConformance`` is a reusable mixin. Identity
   must survive a provider call unchanged, which is the property that lets two plugins
   from different harnesses agree they served the same work. A dimension fixture can mix
   this in whenever its request and result carry identity.
3. **Discrimination** — four deliberately non-compliant handlers are run and observed
   failing. A fixture that has never rejected anything is not evidence of anything.

This module has no ``provider_protocol``, so it does not use
``base.ProviderConformanceMixin``: the propagation obligation binds *every* dimension
provider rather than one Protocol of its own, and is therefore parameterised by a
callable instead.
"""

from __future__ import annotations

import unittest
from abc import abstractmethod
from collections.abc import Callable
from dataclasses import FrozenInstanceError

from harness_sdk.common.identity import TURN_ID_SEPARATOR, ExecutionIdentity
from harness_sdk.conformance.base import _ConformanceMixinBase, run_conformance_case
from harness_sdk.conformance.noncompliant_identity import (
    drops_agent_identity,
    fabricates_turn,
    rewrites_tenant,
    silently_widens_to_session,
)

IdentityHandler = Callable[[ExecutionIdentity], ExecutionIdentity]


def _turn_scoped() -> ExecutionIdentity:
    return ExecutionIdentity(
        tenant_id="instance-alpha",
        session_id="conv-1",
        turn_id="conv-1:3",
        principal_id="user-7",
        agent_id="agent-main",
        subagent_id="agent-child",
    )


def _session_scoped() -> ExecutionIdentity:
    return ExecutionIdentity(tenant_id="instance-alpha", session_id="conv-1")


def _tenant_scoped() -> ExecutionIdentity:
    return ExecutionIdentity(tenant_id="instance-alpha")


# ---------------------------------------------------------------------------
# 1. Structural invariants
# ---------------------------------------------------------------------------


class ExecutionIdentityStructureTests(unittest.TestCase):
    def test_tenant_is_required(self) -> None:
        with self.assertRaises(TypeError):
            ExecutionIdentity()  # type: ignore[call-arg]

    def test_tenant_must_be_non_empty(self) -> None:
        for bad in ("", "   "):
            with self.subTest(tenant_id=bad):
                with self.assertRaises(ValueError):
                    ExecutionIdentity(tenant_id=bad)

    def test_optional_members_must_be_non_empty_when_present(self) -> None:
        for member in ("session_id", "principal_id", "agent_id"):
            with self.subTest(member=member):
                with self.assertRaises(ValueError):
                    ExecutionIdentity(tenant_id="t", **{member: "  "})

    def test_turn_requires_session(self) -> None:
        """A turn outside a session cannot be correlated to anything."""
        with self.assertRaises(ValueError):
            ExecutionIdentity(tenant_id="t", turn_id="t:1")

    def test_subagent_requires_agent(self) -> None:
        """A child agent carries an ordinary agent_id, so a parentless subagent is not
        a valid execution identity."""
        with self.assertRaises(ValueError):
            ExecutionIdentity(tenant_id="t", subagent_id="child")

    def test_tenant_only_is_valid(self) -> None:
        """Retention sweeps, catalog lookups and provider-wide flushes are not
        turn-scoped."""
        identity = _tenant_scoped()
        self.assertIsNone(identity.session_id)
        self.assertFalse(identity.is_turn_scoped)

    def test_fully_populated_is_valid(self) -> None:
        self.assertTrue(_turn_scoped().is_turn_scoped)

    def test_record_is_immutable(self) -> None:
        identity = _tenant_scoped()
        with self.assertRaises(FrozenInstanceError):
            identity.tenant_id = "other"  # type: ignore[misc]

    def test_equality_is_by_value(self) -> None:
        """Equality is what makes the propagation check possible at all."""
        self.assertEqual(_turn_scoped(), _turn_scoped())
        self.assertNotEqual(_turn_scoped(), _session_scoped())


class CountedTurnTests(unittest.TestCase):
    """Counted turns compose their stable identifiers in one place."""

    def test_composes_a_turn_id_from_an_ordinal(self) -> None:
        identity = ExecutionIdentity.with_counted_turn(
            tenant_id="instance-alpha", session_id="conv-1", turn_ordinal=3
        )
        self.assertEqual(identity.turn_id, f"conv-1{TURN_ID_SEPARATOR}3")
        self.assertTrue(identity.is_turn_scoped)

    def test_distinct_turns_get_distinct_ids(self) -> None:
        first = ExecutionIdentity.with_counted_turn(
            tenant_id="t", session_id="conv-1", turn_ordinal=1
        )
        second = ExecutionIdentity.with_counted_turn(
            tenant_id="t", session_id="conv-1", turn_ordinal=2
        )
        self.assertNotEqual(first.turn_id, second.turn_id)

    def test_separator_in_a_session_id_does_not_collide(self) -> None:
        """The ordinal is an integer, so the rightmost separator always splits
        correctly — a safeguard, not an invitation to parse."""
        composed = {
            ExecutionIdentity.with_counted_turn(
                tenant_id="t", session_id=session, turn_ordinal=ordinal
            ).turn_id
            for session, ordinal in (("a:1", 2), ("a", 12), ("a:1:2", 0), ("a:12", 0))
        }
        self.assertEqual(len(composed), 4)

    def test_rejects_a_negative_or_non_integer_ordinal(self) -> None:
        for bad in (-1, "1", 1.0, True):
            with self.subTest(turn_ordinal=bad):
                with self.assertRaises(ValueError):
                    ExecutionIdentity.with_counted_turn(
                        tenant_id="t", session_id="conv-1", turn_ordinal=bad  # type: ignore[arg-type]
                    )

    def test_zero_is_a_valid_ordinal(self) -> None:
        identity = ExecutionIdentity.with_counted_turn(
            tenant_id="t", session_id="conv-1", turn_ordinal=0
        )
        self.assertEqual(identity.turn_id, "conv-1:0")


class NarrowingTests(unittest.TestCase):
    def test_narrowing_drops_turn_and_keeps_actors(self) -> None:
        """Widening the unit of work does not change who is acting."""
        narrowed = _turn_scoped().narrowed_to_session()
        self.assertIsNone(narrowed.turn_id)
        self.assertEqual(narrowed.agent_id, "agent-main")
        self.assertEqual(narrowed.subagent_id, "agent-child")
        self.assertEqual(narrowed.tenant_id, "instance-alpha")

    def test_narrowing_without_a_session_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            _tenant_scoped().narrowed_to_session()

    def test_narrowing_is_idempotent(self) -> None:
        once = _turn_scoped().narrowed_to_session()
        self.assertEqual(once, once.narrowed_to_session())


# ---------------------------------------------------------------------------
# 2. The reusable propagation obligation
# ---------------------------------------------------------------------------


class IdentityPropagationConformance(_ConformanceMixinBase):
    """Identity must survive a provider call unchanged.

    A plain class, not a ``unittest.TestCase`` subclass — discovery would otherwise
    instantiate the unbound mixin (convention 1).

    Implementers supply ``make_identity_handler()``. A dimension fixture returns a
    handler that extracts identity from a request and returns the identity carried by
    its result.
    """

    @abstractmethod
    def make_identity_handler(self) -> IdentityHandler:
        """Return a fresh handler that maps an identity to the identity it propagates."""
        raise NotImplementedError

    def test_identity_survives_unchanged(self) -> None:
        handler = self.make_identity_handler()
        for label, given in (
            ("turn", _turn_scoped()),
            ("session", _session_scoped()),
            ("tenant", _tenant_scoped()),
        ):
            with self.subTest(scope=label):
                got = handler(given)
                self.assertEqual(
                    got,
                    given,
                    "identity must cross a provider unchanged; two plugins that "
                    "disagree about identity cannot be correlated to one turn "
                    f"({label} scope: {given} became {got})",
                )

    def test_tenant_is_never_rewritten(self) -> None:
        """Named separately from the equality check because this one is the isolation
        boundary: a provider that can change it can serve the wrong tenant's data."""
        handler = self.make_identity_handler()
        for label, given in (("turn", _turn_scoped()), ("tenant", _tenant_scoped())):
            with self.subTest(scope=label):
                self.assertEqual(
                    handler(given).tenant_id,
                    given.tenant_id,
                    "tenant_id must never be rewritten by a provider",
                )


class CompliantPropagationCase(IdentityPropagationConformance, unittest.TestCase):
    """The reference handler: propagate identity untouched."""

    def make_identity_handler(self) -> IdentityHandler:
        return lambda identity: identity


class RebuildingPropagationCase(IdentityPropagationConformance, unittest.TestCase):
    """Also compliant, and the more useful case to prove.

    Rebuilds the record field by field rather than passing the same object through, so
    the fixture is shown to accept a handler that genuinely reconstructs identity — which
    is what a real adapter crossing a plugin boundary does.
    """

    def make_identity_handler(self) -> IdentityHandler:
        def rebuild(identity: ExecutionIdentity) -> ExecutionIdentity:
            return ExecutionIdentity(
                tenant_id=identity.tenant_id,
                session_id=identity.session_id,
                turn_id=identity.turn_id,
                principal_id=identity.principal_id,
                agent_id=identity.agent_id,
                subagent_id=identity.subagent_id,
            )

        return rebuild


# ---------------------------------------------------------------------------
# 3. Discrimination — the fixture is shown to reject each violating handler
# ---------------------------------------------------------------------------


class IdentityDiscriminationTests(unittest.TestCase):
    """The load-bearing tests. If the fixture is toothless, only these fail."""

    def _run_against(self, handler: IdentityHandler) -> unittest.TestResult:
        class _KnownBadCase(IdentityPropagationConformance, unittest.TestCase):
            def make_identity_handler(self) -> IdentityHandler:
                return handler

        return run_conformance_case(_KnownBadCase)

    def test_dropping_agent_identity_is_rejected(self) -> None:
        result = self._run_against(drops_agent_identity)
        self.assertEqual(result.errors, [])
        failed = [test.id() for test, _ in result.failures]
        self.assertTrue(
            any("test_identity_survives_unchanged" in t for t in failed),
            f"expected the propagation check to fail; failures were {failed}",
        )

    def test_rewriting_tenant_is_rejected_by_both_checks(self) -> None:
        """The isolation case must fail the equality check *and* the named tenant
        check, so it cannot be missed by a reader scanning for one test."""
        result = self._run_against(rewrites_tenant)
        self.assertEqual(result.errors, [])
        failed = [test.id() for test, _ in result.failures]
        self.assertTrue(
            any("test_identity_survives_unchanged" in t for t in failed), failed
        )
        self.assertTrue(
            any("test_tenant_is_never_rewritten" in t for t in failed), failed
        )
        self.assertIn(
            "tenant_id must never be rewritten",
            "".join(message for _, message in result.failures),
        )

    def test_fabricating_a_turn_is_rejected(self) -> None:
        result = self._run_against(fabricates_turn)
        self.assertEqual(result.errors, [])
        failed = [test.id() for test, _ in result.failures]
        self.assertTrue(
            any("test_identity_survives_unchanged" in t for t in failed), failed
        )

    def test_silently_widening_scope_is_rejected(self) -> None:
        result = self._run_against(silently_widens_to_session)
        self.assertEqual(result.errors, [])
        failed = [test.id() for test, _ in result.failures]
        self.assertTrue(
            any("test_identity_survives_unchanged" in t for t in failed), failed
        )

    def test_the_compliant_handler_passes_everything(self) -> None:
        result = self._run_against(lambda identity: identity)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.failures, [])
        self.assertTrue(result.wasSuccessful())


if __name__ == "__main__":
    unittest.main()
